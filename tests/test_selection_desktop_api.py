from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event, Lock
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient

from fuckclassroom.core.config import AppConfig
from fuckclassroom.core.plugins import ServiceContainer
from fuckclassroom.core.settings import SettingsStore
from fuckclassroom.core.tasks import TaskState
from fuckclassroom.course_selection import CourseSelectionApiError, SELECTION_INFO_VIEWS
from fuckclassroom.course_selection.automation import AutoSelectionService
from fuckclassroom.course_selection.models import SelectionInfoCache, WebVpnSessionStatus
from fuckclassroom.course_selection.proxy import Hy2ProxyError, Hy2ProxyStatus
from fuckclassroom.desktop_runtime import _DesktopBoundary
from fuckclassroom.plugins.course_selection import worker
from fuckclassroom.plugins.course_selection.plugin import build_plugin as course_plugin
from fuckclassroom.plugins.course_selection.services import AutoSelectionProcessProxy
from fuckclassroom.plugins.lab_selection.client import LabClient, LabSubmissionUncertain
from fuckclassroom.plugins.lab_selection.plugin import build_plugin as lab_plugin
from fuckclassroom.plugins.rpc import PluginRpcInvalidParams, PluginRpcRegistry

COURSE = "/api/v1/plugins/course_selection"
LAB = "/api/v1/plugins/lab_selection"
SECRET = "raw-selection-secret"
STAMP = "2026-11-01T10:00:00+08:00"


class RecordedTasks:
    def __init__(self):
        self.workers = {}
        self.snapshots = {}

    def start(self, title, worker):
        task_id = f"task-{len(self.workers) + 1}"
        self.workers[task_id] = worker
        state = TaskState(task_id, title, "running", 0, "开始", None, SECRET, STAMP, STAMP)
        self.snapshots[task_id] = {
            "id": state.id,
            "title": state.title,
            "status": state.status,
            "progress": state.progress,
            "message": state.message,
            "error": state.error,
        }
        return state

    def as_dict(self, task_id):
        return self.snapshots.get(task_id)

    def run(self, payload):
        return self.workers[payload["task"]["id"]](lambda *_: None)


class SelectionTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = AppConfig(data_dir=Path(directory.name))
        self.services = ServiceContainer()
        self.rpc = self.services.add("plugin_rpc", PluginRpcRegistry())
        self.tasks = self.services.add("task_manager", RecordedTasks())
        self.settings = self.services.add("settings_store", SettingsStore(self.config.data_dir / "settings.json"))
        self.services.add("templates", Mock())
        self.context = SimpleNamespace(config=self.config, services=self.services)
        self.app = FastAPI()
        self.session = self.services.add("academic_session", Mock())
        self.session.get_session_status.return_value = WebVpnSessionStatus(
            True, "教务会话有效", STAMP, "https://example.test/?token=" + SECRET, True, STAMP,
        )
        self.deferred = 0
        self.session.defer_hy2_start = self.defer_hy2_start

    @contextmanager
    def defer_hy2_start(self):
        self.deferred += 1
        yield

    def create_client(self, app=None, headers=None):
        client = TestClient(app or self.app, base_url="http://127.0.0.1:42300",
                            headers=headers, follow_redirects=False)
        self.addCleanup(client.close)
        return client

    def invoke_rpc(self, method, params=None):
        return asyncio.run(self.rpc.call(
            plugin_id=method.split(".")[0], permissions=[method], method=method, params=params,
        ))

    def assert_task(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(SECRET, response.text)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertIn(payload["task"]["id"], self.tasks.workers)
        return payload


class CourseSelectionDesktopApiTests(SelectionTestCase):
    def setUp(self):
        super().setUp()
        self.session.session_dir = self.config.data_dir / "webvpn"
        self.session.verify_saved_session.return_value = self.session.get_session_status.return_value
        self.session.login_for_web.return_value = "/accounts"
        self.session.refresh_selection_info_for_web.side_effect = lambda **kwargs: kwargs["result_url"]
        self.session.get_selection_info.side_effect = self.info
        self.proxy = self.services.add("hy2_proxy", Mock())
        self.proxy.get_status.return_value = Hy2ProxyStatus(False, False, "Hy2 代理未启用")
        self.auto = AutoSelectionService(self.session, self.config.data_dir / "auto.json")
        self.courses = [
            {"lesson_id": n, "course_name": "Algorithms", "lesson_name": "算法",
             "lesson_code": f"CLS-{n}", "course_property": "必修", "credits": 3,
             "teachers": "郑老师", "time": "1~16周 星期一 1~2节 花江校区；周三 3~4节",
             "campus": "花江校区", "department": "计算机学院",
             "selected_count": 50 - n % 50, "max_count": 50, "available_count": n % 50}
            for n in range(1, 5202)
        ]
        self.courses[-1] = {
            **self.courses[-1], "course_name": "Physics", "teachers": "李老师",
            "department": "物理学院", "campus": "金鸡岭校区", "time": "星期日 3~4节 金鸡岭校区",
        }
        self.session.query_whole_school_courses.side_effect = self.catalog_page
        plugin = course_plugin()
        plugin.service_factory(self.context)
        self.enterContext(patch.object(worker, "_state", return_value=(self.session, self.auto)))
        host = self.services.get("course_selection_process_host")
        self.enterContext(patch.object(host, "call_sync", side_effect=self.call_worker))
        self.app.include_router(plugin.route_factory(self.context))
        self.client = self.create_client()

    def call_worker(self, method, params, *, progress=None, timeout=None):
        return worker.handle_call(method, params, self.context, progress)

    def info(self, view):
        batches = [
            {"student_id": 7, "turn_id": n, "label": f"批次{n}", "is_open": True,
             "start_at": "2040-01-01T10:00:00+08:00", "end_at": "2040-01-01T12:00:00+08:00",
             "url": "https://example.test/?token=" + SECRET}
            for n in (101, 202)
        ]
        sections = {
            "major-plan": [self.courses[0], {**self.courses[1], "course_property": "专业限选"}],
            "all": [self.courses[0]], "retake": [self.courses[1]], "selected": [self.courses[2]],
        }
        return SelectionInfoCache(STAMP, "选课批次", 101, 7, sections[view], sections, view, batches, batches[0])

    def catalog_page(self, filters, *, page, page_size, timeout_ms):
        start = (page - 1) * page_size
        return {
            "courses": self.courses[start:start + page_size],
            "pagination": {"page": page, "page_size": page_size, "total": len(self.courses),
                           "pages": (len(self.courses) + page_size - 1) // page_size},
            "options": {
                "departments": [{"label": "计算机学院", "value": "12"}],
                "campuses": [{"label": "花江校区", "value": "3"}],
                "weekdays": [{"label": "星期一", "value": "1"}],
            },
            "semester_id": "321",
            "updated_at": STAMP,
        }

    def refresh_catalog(self):
        return self.tasks.run(self.assert_task(self.client.post(COURSE + "/catalog/refresh")))

    def test_online_filter_and_capture_records(self):
        response = self.client.get(COURSE + "/catalog/search?teacher_id=99&periods=2&periods=5&week_start=1")
        self.assertEqual(response.status_code, 200, response.text[:150])
        self.assertNotIn(SECRET, response.text)
        self.assertEqual(response.json()["pagination"]["total"], len(self.courses))
        self.assertEqual(self.client.get(COURSE + "/catalog/search?page_size=1000").status_code, 400)
        self.session.list_captures.return_value = [SimpleNamespace(name="sample", request_count=2, updated_at=STAMP)]
        self.session.read_capture_markdown.return_value = "# Sample"
        self.assertEqual(self.client.get(COURSE + "/captures").json()[0]["request_count"], 2)
        self.assertEqual(self.client.get(COURSE + "/captures/sample").json()["content"], "# Sample")
        self.assertEqual(self.client.get(COURSE + "/captures/other").status_code, 404)
        self.assertEqual(self.client.post(COURSE + "/captures?duration_seconds=1").status_code, 422)

    def test_overview_and_every_saved_info_view(self):
        response = self.client.get(COURSE + "/overview")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(SECRET, response.text)
        data = response.json()
        self.assertTrue(data["session"]["is_valid"])
        self.assertFalse(data["hy2"]["enabled"])
        self.assertEqual([batch["turn_id"] for batch in data["batches"]], [101, 202])
        self.assertEqual(data["info"]["views"][0], {"key": "major-plan", "label": "培养方案", "count": 2})
        self.assertEqual(data["auto_selection"], {"running": False, "active": 0, "total": 0})
        self.assertEqual(self.deferred, 1)
        for key in SELECTION_INFO_VIEWS:
            with self.subTest(view=key):
                response = self.client.get(COURSE + f"/info/{key}")
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(SECRET, response.text)
                self.assertEqual(response.json()["info"]["active_view"], key)
                self.assertTrue(response.json()["info"]["courses"])
                if key == "selected":
                    self.assertEqual(response.json()["timetable"][0]["lesson_id"], 3)
                if key == "major-plan":
                    groups = response.json()["course_sections"]
                    self.assertEqual([g["label"] for g in groups], ["必修", "专业限选"])
        self.assertEqual(self.client.get(COURSE + "/info/missing").status_code, 404)

    def test_login_verify_logout_and_batch_refresh(self):
        login = self.client.post(COURSE + "/auth/login", json={"force_interactive": False})
        self.assertEqual(self.tasks.run(self.assert_task(login)), "/accounts#selection-session")
        self.assertFalse(self.session.login_for_web.call_args.kwargs["force_interactive"])
        self.assertEqual(self.session.refresh_selection_info_for_web.call_args.kwargs["result_url"], "/accounts")

        verify = self.client.post(COURSE + "/auth/verify")
        self.assertEqual(self.tasks.run(self.assert_task(verify)), "/accounts#selection-session")
        self.session.verify_saved_session.assert_called_once_with(auto_relogin=True)
        refresh = self.client.post(COURSE + "/info/refresh", json={"view": "retake", "batch_key": "7:202"})
        self.assertEqual(self.tasks.run(self.assert_task(refresh)), "/selection/info/retake")
        self.assertEqual(self.session.refresh_selection_info_for_web.call_args.kwargs["turn_id"], 202)
        self.assertEqual(self.client.post(COURSE + "/info/refresh", json={"batch_key": "bad"}).status_code, 400)
        self.assertEqual(self.client.post(COURSE + "/auth/logout").status_code, 200)
        self.session.clear_session.assert_called_once()

        legacy = self.client.post("/selection/login")
        self.assertEqual(legacy.status_code, 303)
        self.tasks.workers[legacy.headers["location"].rsplit("/", 1)[-1]](lambda *_: None)
        self.assertTrue(self.session.login_for_web.call_args.kwargs["force_interactive"])

    def test_catalog_paginates_after_filtering_and_sorts_across_upstream_pages(self):
        self.assertEqual(self.client.get(COURSE + "/catalog").json()["items"], [])
        self.assertEqual(self.refresh_catalog(), "/selection/catalog")
        self.assertEqual(self.session.query_whole_school_courses.call_count, 53)
        self.assertEqual(self.session.query_whole_school_courses.call_args.args[0], {"semester_id": "321"})
        response = self.client.get(COURSE + "/catalog", params={
            "q": "ALGORITHMS 郑老师", "department": "12", "campus": "3", "weekday": "三",
            "only_available": True, "sort_by": "available_count", "sort_dir": "desc",
            "page": 2, "page_size": 2,
        })
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual([row["lesson_id"] for row in data["items"]], [149, 199])
        self.assertEqual((data["page"], data["page_size"], data["total"]), (2, 2, 5096))
        self.assertEqual(data["facets"]["campuses"][0]["label"], "花江校区")
        self.assertEqual(data["updated_at"], STAMP)
        sunday = self.client.get(COURSE + "/catalog", params={"weekday": "7"}).json()
        self.assertEqual([row["lesson_id"] for row in sunday["items"]], [5201])
        self.assertEqual(self.client.get(COURSE + "/catalog", params={"sort_by": "unknown"}).status_code, 400)
        self.assertEqual(self.client.get(COURSE + "/catalog", params={"page_size": 1000}).status_code, 422)
        self.assertEqual(self.session.query_whole_school_courses.call_count, 53)

    def test_failed_refresh_preserves_catalog_and_new_router_can_load_it(self):
        self.refresh_catalog()
        self.session.query_whole_school_courses.side_effect = CourseSelectionApiError("token=" + SECRET)
        response = self.client.post(COURSE + "/catalog/refresh")
        with self.assertRaisesRegex(RuntimeError, "刷新失败"):
            self.tasks.run(self.assert_task(response))
        self.assertEqual(self.client.get(COURSE + "/catalog").json()["total"], len(self.courses))

        app = FastAPI()
        app.include_router(course_plugin().route_factory(self.context))
        self.assertEqual(self.create_client(app).get(COURSE + "/catalog").json()["total"], len(self.courses))

    def test_auto_job_lifecycle_uses_exact_catalog_batch(self):
        self.refresh_catalog()
        payload = {"lesson_id": 5201, "batch_key": "7:202"}
        created = self.client.post(COURSE + "/auto-selection", json=payload)
        self.assertEqual(created.status_code, 200)
        self.assertTrue(created.json()["created"])
        self.assertNotIn(SECRET, created.text)
        job = created.json()["job"]
        self.assertEqual(job["turn_id"], 202)
        job_id = job["id"]
        self.assertFalse(self.client.post(COURSE + "/auto-selection", json=payload).json()["created"])
        self.assertEqual(self.client.post(COURSE + "/auto-selection", json={
            "lesson_id": 5201, "batch_key": "7:999",
        }).status_code, 400)
        listing = self.client.get(COURSE + "/auto-selection").json()
        self.assertEqual(listing["scheduler"]["active"], 1)
        self.assertEqual(listing["jobs"][0]["id"], job_id)

        url = COURSE + f"/auto-selection/{job_id}"
        self.assertEqual(self.client.delete(url).status_code, 409)
        self.assertEqual(self.client.post(url + "/stop").json()["job"]["status"], "cancelled")
        self.assertEqual(self.client.post(url + "/start").json()["job"]["status"], "scheduled")
        self.assertEqual(self.client.post(url + "/stop").status_code, 200)
        self.assertEqual(self.client.delete(url).json(), {"ok": True})
        self.assertEqual(self.client.post(url + "/start").status_code, 404)
        self.assertEqual(self.client.get("/api/selection/auto/jobs").json()["jobs"], [])

        from_info = self.client.post(COURSE + "/auto-selection", json={"lesson_id": 1})
        self.assertEqual(from_info.json()["job"]["turn_id"], 101)
        pending = self.client.post(COURSE + "/auto-selection", json={"lesson_id": 2, "batch_key": "pending"})
        self.assertEqual(pending.json()["job"]["status"], "waiting_batch")
        self.assertEqual(self.client.post(COURSE + "/auto-selection", json={
            "lesson_id": 3, "batch_key": "pending",
        }).status_code, 400)
        self.session.get_available_catalog_batch.side_effect = CourseSelectionApiError(SECRET)
        self.assertTrue(self.auto.run_due_once())
        self.assertIn(SECRET, self.client.get("/api/selection/auto/jobs").text)
        self.assertNotIn(SECRET, self.client.get(COURSE + "/auto-selection").text)

    def test_reload_waits_for_in_flight_submission_and_reloads_final_jobs(self):
        now = datetime.fromisoformat(STAMP)
        path = self.config.data_dir / "handoff.json"
        entered, complete = Event(), Event()
        assistant = Mock()

        def submit(*args, **kwargs):
            entered.set()
            if not complete.wait(10):
                raise AssertionError("Timed out waiting for simulated submit response")

        assistant.select_lesson_for_batch_once.side_effect = submit
        old_auto = AutoSelectionService(assistant, path, now_provider=lambda: now)
        job, _ = old_auto.add_job(1, {"lesson_id": 1}, {
            "student_id": 7, "turn_id": 202,
            "start_at": STAMP, "end_at": (now + timedelta(hours=1)).isoformat(),
        })
        old_context, new_context = object(), object()

        def proxy(context):
            host = Mock()
            host.call_sync.side_effect = lambda method, params, **kwargs: worker.handle_call(
                method, params, context, progress=None,
            )
            return AutoSelectionProcessProxy(host)

        old, new = proxy(old_context), proxy(new_context)
        with patch.object(worker, "_state") as state, patch(
            "fuckclassroom.course_selection.automation._STOP_TIMEOUT_SECONDS", 0.05,
            create=True,
        ):
            state.side_effect = lambda context: (assistant, old_auto if context is old_context else new_auto)
            try:
                old.start()
                self.assertTrue(entered.wait(5))
                new_auto = AutoSelectionService(assistant, path, now_provider=lambda: now)
                new.start()
                self.assertIs(old.stop(), False)
                new.host.call_sync.assert_not_called()
                assistant.select_lesson_for_batch_once.assert_called_once()
                complete.set()
                old_auto._thread.join(5)
                self.assertIs(old.stop(), True)
                self.assertIs(new.stop(), True)
                new.host.call_sync.assert_any_call("selection.auto.start", {}, timeout=60.0)
                self.assertEqual(new_auto.list_jobs()[0]["status"], "selected")
                self.assertEqual(new_auto.list_jobs()[0]["id"], job.id)
                persisted = json.loads(path.read_text(encoding="utf-8"))["jobs"][0]
                self.assertEqual((persisted["status"], persisted["attempts"]), ("selected", 1))
                assistant.select_lesson_for_batch_once.assert_called_once()
            finally:
                complete.set()
                if old_auto._thread is not None:
                    old_auto._thread.join(5)
                old.stop()
                new.stop()

    def test_recovered_attempt_verifies_enrollment_before_resubmitting(self):
        now = datetime.fromisoformat(STAMP)
        path = self.config.data_dir / "recovered.json"
        assistant = Mock()
        assistant._selection_action_lock = Lock()
        assistant._selection_http_client.return_value = (Mock(), Mock())
        assistant._request_selection_json.side_effect = [
            CourseSelectionApiError("请求超时"), {"data": [{"lessonId": 1}]},
        ]
        initial = AutoSelectionService(assistant, path, now_provider=lambda: now)
        initial.add_job(1, {"lesson_id": 1}, {
            "student_id": 7, "turn_id": 202,
            "start_at": STAMP, "end_at": (now + timedelta(hours=1)).isoformat(),
        })
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["jobs"][0].update(status="attempting", attempts=1, next_attempt_at=None)
        path.write_text(json.dumps(payload), encoding="utf-8")

        recovered = AutoSelectionService(assistant, path, now_provider=lambda: now)
        self.assertTrue(recovered.run_due_once())
        assistant.select_lesson_for_batch_once.assert_not_called()
        self.assertEqual(recovered.list_jobs()[0]["status"], "attempting")
        now += timedelta(seconds=30)
        self.assertTrue(recovered.run_due_once())
        assistant.select_lesson_for_batch_once.assert_not_called()
        self.assertEqual(recovered.list_jobs()[0]["status"], "selected")
        self.assertEqual(recovered.list_jobs()[0]["attempts"], 1)
        self.assertEqual(assistant._request_selection_json.call_args.args[2], "/selected-lessons/202/7")

    def test_hy2_status_and_diagnostic_hide_proxy_url(self):
        response = self.client.post(COURSE + "/hy2/check")
        self.assertFalse(response.json()["healthy"])
        self.proxy.ensure_started.assert_not_called()
        self.proxy.get_status.return_value = Hy2ProxyStatus(
            True, True, "Hy2 代理正在运行", f"http://user:{SECRET}@127.0.0.1:9999",
        )
        with patch("fuckclassroom.plugins.course_selection.desktop._probe_proxy") as probe:
            response = self.client.get(COURSE + "/hy2/status")
            self.assertEqual(response.json()["port"], 9999)
            self.assertTrue(response.json()["healthy"])
            self.assertNotIn(SECRET, response.text)
            probe.assert_called_once_with(9999, upstream=False)
            response = self.client.post(COURSE + "/hy2/check")
            self.assertTrue(response.json()["healthy"])
            probe.assert_called_with(9999, upstream=True)
            self.proxy.ensure_started.assert_called_once()

            probe.side_effect = OSError(SECRET)
            response = self.client.post(COURSE + "/hy2/check")
            self.assertFalse(response.json()["healthy"])
            self.assertNotIn(SECRET, response.text)
        self.proxy.ensure_started.side_effect = Hy2ProxyError(SECRET)
        self.assertEqual(self.client.post(COURSE + "/hy2/check").json()["message"], "Hy2 代理启动失败")

    def test_rpcs_share_overview_refresh_and_settings(self):
        self.assertEqual(self.invoke_rpc("course_selection.status"), self.client.get(COURSE + "/overview").json())
        payload = self.invoke_rpc("course_selection.refresh_info", {"view": "selected", "batch_key": "7:202"})
        self.assertEqual(self.tasks.run(payload), "/selection/info/selected")
        with self.assertRaises(PluginRpcInvalidParams):
            self.invoke_rpc("course_selection.refresh_info", {"batch_key": "bad"})
        self.invoke_rpc("course_selection.toggle_hy2", {"enabled": True})
        self.assertTrue(self.settings.load().hy2_enabled)
        self.assertEqual(self.session.invalidate_access_mode.call_count, 2)  # Host and worker.
        self.invoke_rpc("course_selection.toggle_hy2", {"enabled": False})
        self.assertFalse(self.settings.load().hy2_enabled)
        self.proxy.stop.assert_called_once()

    def test_scoped_task_status_and_clean_worker_errors(self):
        from fuckclassroom.plugins.process_runtime import ProcessPluginError

        refresh = self.client.post(COURSE + "/info/refresh", json={"view": "major-plan"})
        task_id = self.assert_task(refresh)["task"]["id"]

        # Running task does not expose error details and is scoped to course_selection tasks
        running = self.client.get(f"{COURSE}/tasks/{task_id}")
        self.assertEqual(running.status_code, 200)
        self.assertNotIn(SECRET, running.text)
        self.assertEqual(running.json()["status"], "running")
        self.assertIsNone(running.json()["error"])

        # Failed task strips raw RuntimeError prefix into clean Chinese message
        self.tasks.snapshots[task_id].update(
            status="failed",
            progress=100,
            message="任务失败",
            error="RuntimeError: 选课接口没有返回可用的学生记录",
        )
        failed = self.client.get(f"{COURSE}/tasks/{task_id}")
        self.assertEqual(failed.status_code, 200)
        self.assertEqual(failed.json()["status"], "failed")
        self.assertEqual(failed.json()["error"], "选课接口没有返回可用的学生记录")

        raw = f"RuntimeError: WebVPN https://example.test/api?token={SECRET}"
        self.tasks.snapshots[task_id].update(error=raw, message=raw)
        response = self.client.get(f"{COURSE}/tasks/{task_id}")
        self.assertEqual(response.status_code, 200)
        for fragment in ("WebVPN", "example.test", SECRET):
            self.assertNotIn(fragment, response.text)

        # Unrelated task IDs outside course_selection tracker are rejected with 404
        self.tasks.snapshots["foreign-task"] = {
            "id": "foreign-task",
            "title": "其他插件任务",
            "status": "failed",
            "progress": 100,
            "message": "任务失败",
            "error": SECRET,
        }
        self.assertEqual(self.client.get(f"{COURSE}/tasks/foreign-task").status_code, 404)

        # CourseSelectionProcessFacade strips RuntimeError prefix from ProcessPluginError
        facade = self.services.get("course_selection")
        host = self.services.get("course_selection_process_host")
        with patch.object(
            host,
            "call_sync",
            side_effect=ProcessPluginError("RuntimeError: 选课接口没有返回可用的学生记录"),
        ):
            with self.assertRaises(CourseSelectionApiError) as raised:
                facade.refresh_selection_info_for_web()
        self.assertEqual(str(raised.exception), "选课接口没有返回可用的学生记录")

        # public_session strips legacy WebVPN prefix from desktop overview
        self.session.get_session_status.return_value = WebVpnSessionStatus(
            True, "WebVPN/选课接口会话有效", STAMP, "https://example.test", True, STAMP,
        )
        overview = self.client.get(COURSE + "/overview").json()
        self.assertEqual(overview["session"]["message"], "选课接口会话有效")


class LabSelectionDesktopApiTests(SelectionTestCase):
    def setUp(self):
        super().setUp()
        plugin = lab_plugin()
        plugin.service_factory(self.context)
        self.lab = self.services.get("lab_selection")
        self.app.include_router(plugin.route_factory(self.context))
        self.client = self.create_client()
        self.remote = Mock(account_id="student-7")
        self.remote.request.side_effect = self.lab_reply

    @contextmanager
    def lab_client(self, session):
        self.assertIs(session, self.session)
        yield self.remote

    def lab_reply(self, operation, **params):
        if operation == "semesters":
            return [{"value": "semester1", "label": "第一学期"}]
        if operation == "courses":
            return {"total": 31, "records": [{"id": "task1", "courseName": "实验课", "cookie": SECRET}]}
        if operation == "subjects":
            return [{"needComplete": 1, "selectCount": 0, "list": [{"id": "subject1", "stuId": "private-id"}]}]
        if operation == "slots":
            return [{"list": [{"id": "item1", "weekNum": 5, "accessToken": SECRET}]}]
        raise AssertionError(f"Unexpected operation {operation}: {params}")

    def test_status_and_rpc_defer_hy2_and_hide_session_metadata(self):
        response = self.client.get(LAB + "/status")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(SECRET, response.text)
        status = response.json()
        self.assertTrue(status["session"]["is_valid"])
        self.assertEqual(status["waitlist"], {"total": 0, "selected": 0, "active": 0})
        self.assertEqual(self.invoke_rpc("lab_selection.status"), status)
        self.assertEqual(self.deferred, 2)

    def test_courses_subjects_and_slots_keep_legacy_behavior_and_hide_secrets_in_v1(self):
        with patch("fuckclassroom.plugins.lab_selection.services.connect", side_effect=self.lab_client):
            response = self.client.get(LAB + "/courses", params={"semester": "semester1", "page": 2})
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(SECRET, response.text)
            self.assertEqual(response.json()["page"], 2)
            self.assertEqual(response.json()["total"], 31)
            self.assertEqual(response.json()["courses"][0]["id"], "task1")
            self.remote.request.assert_called_with("courses", teacherCalendarId="semester1", pageNo=2, pageSize=30)
            legacy = self.client.get("/api/lab-selection/courses").json()
            self.assertEqual(legacy["courses"][0]["cookie"], SECRET)

            subjects = self.client.get(LAB + "/subjects", params={"task_id": "task1"})
            self.assertEqual(subjects.json()[0]["list"][0]["id"], "subject1")
            self.assertNotIn("private-id", subjects.text)
            slots = self.client.get(LAB + "/slots", params={"task_id": "task1", "subject_id": "subject1"})
            self.assertEqual(slots.status_code, 200)
            self.assertEqual(slots.json()[0]["item_ids"], "item1")
            self.assertNotIn(SECRET, slots.text)
        self.assertEqual(self.client.get(LAB + "/slots", params={"task_id": "task1"}).status_code, 422)

    def test_waitlist_and_select_accept_desktop_origins_and_keep_legacy_origin_check(self):
        boundary = _DesktopBoundary(self.app, None, None, "host-token", None, None)
        desktop = self.create_client(boundary, headers={"Authorization": "Bearer host-token"})
        self.assertEqual(self.create_client(boundary).get(LAB + "/status").status_code, 401)
        remote_state = {"status": "waiting", "message": "已满", "account_id": "private-account"}
        target = {"task_id": "task1", "group_id": "group1"}
        tauri = {"Origin": "http://tauri.localhost"}
        vite = {"Origin": "http://localhost:5173"}
        with (
            patch.object(self.lab, "target_state", return_value=remote_state),
            patch.object(self.lab, "select", return_value={"verified": True, "message": "选课成功"}) as select,
        ):
            entry = desktop.post(LAB + "/waitlist", json=target, headers=tauri)
            self.assertEqual(entry.status_code, 200)
            self.assertTrue(entry.json()["created"])
            entry_id = entry.json()["id"]
            self.assertFalse(desktop.post(LAB + "/waitlist", json=target, headers=vite).json()["created"])
            response = desktop.get(LAB + "/waitlist", headers=tauri)
            self.assertNotIn("private-account", response.text)
            self.assertEqual(response.json()[0]["id"], entry_id)
            self.assertEqual(desktop.get(LAB + "/status").json()["waitlist"]["active"], 1)
            self.assertEqual(desktop.delete(LAB + f"/waitlist/{entry_id}", headers=vite).status_code, 200)
            self.assertEqual(self.client.get("/api/lab-selection/waitlist").json()[0]["status"], "cancelled")

            self.assertEqual(self.client.post("/api/lab-selection/select", json=target, headers=tauri).status_code, 403)
            self.assertTrue(desktop.post(LAB + "/select", json=target, headers=vite).json()["verified"])
            select.assert_called_once_with(task_id="task1", group_id="group1", subject_id="", item_ids="")
            self.assertEqual(select.call_count, 1)

    def test_drop_validates_selection_and_uses_documented_group_and_subject_requests(self):
        remote = LabClient(self.session, object(), "https://example.test", SECRET)

        @contextmanager
        def connection(_session):
            yield remote

        def reply(result):
            return json.dumps({"success": True, "result": result}).encode(), "application/json", ""

        group = [{"groupInfo": {"id": "group1"}, "hasSelect": True}]
        subject = [{"list": [{"id": "subject1", "stuId": "official-student", "selectItemString": "周五"}]}]
        cases = (
            ({"group_id": "group1"}, group, [{**group[0], "hasSelect": False}],
             "stuDropCourseByGroup", {"groupId": ["group1"]}),
            ({"subject_id": "subject1", "stuId": "untrusted"}, subject,
             [{"list": [{"id": "subject1", "selectItemString": ""}]}],
             "stuDropCourse", {"subjectId": ["subject1"], "stuId": ["official-student"]}),
        )
        with patch("fuckclassroom.plugins.lab_selection.services.connect", connection):
            for target, before, after, path, params in cases:
                with self.subTest(path=path):
                    transport = self.session._request_selection_bytes
                    transport.reset_mock()
                    transport.side_effect = [reply(before), reply(None), reply(after)]
                    response = self.client.post(LAB + "/drop", json={"task_id": "task1", **target})
                    self.assertEqual(response.status_code, 200)
                    self.assertTrue(response.json()["verified"])
                    self.assertNotIn(SECRET, response.text)
                    request_url = urlsplit(transport.call_args_list[1].args[1])
                    self.assertTrue(request_url.path.endswith("/ScheduleItemBySubject/" + path))
                    self.assertEqual(parse_qs(request_url.query), {"taskId": ["task1"], **params})
                    self.assertEqual(transport.call_count, 3)

    def test_drop_unselected_target_does_not_submit_and_lost_response_is_not_retried(self):
        body = {"task_id": "task1", "group_id": "group1"}
        with patch("fuckclassroom.plugins.lab_selection.services.connect", side_effect=self.lab_client):
            self.remote.request.side_effect = [[{"groupInfo": {"id": "group1"}, "hasSelect": False}]]
            self.assertEqual(self.client.post(LAB + "/drop", json=body).status_code, 400)
            self.remote.request.assert_called_once_with("subjects", taskId="task1")
            self.remote.request.reset_mock()
            self.remote.request.side_effect = [
                [{"groupInfo": {"id": "group1"}, "hasSelect": True}],
                TimeoutError("token=" + SECRET),
            ]
            result = self.client.post(LAB + "/drop", json=body)
            self.assertEqual(result.status_code, 409)
            self.assertNotIn(SECRET, result.text)
            self.assertEqual(self.remote.request.call_count, 2)

    def test_lab_login_and_uncertain_submission(self):
        response = self.client.post(LAB + "/auth/login")
        self.assertEqual(self.tasks.run(self.assert_task(response)), "/lab-selection")
        self.assertTrue(self.session.login_for_web.call_args.kwargs["force_interactive"])
        self.assertEqual(self.client.post("/lab-selection/login").status_code, 303)
        with patch.object(self.lab, "select", side_effect=LabSubmissionUncertain("token=" + SECRET)):
            response = self.client.post(LAB + "/select", json={"task_id": "task1", "group_id": "group1"})
        self.assertEqual(response.status_code, 409)
        self.assertIn("提交未确认", response.json()["detail"])
        self.assertNotIn(SECRET, response.text)

    def test_waitlist_hides_saved_upstream_failure_details_in_desktop_response(self):
        waitlist = self.services.get("lab_waitlist")
        with patch.object(self.lab, "target_state", side_effect=[
            {"status": "waiting", "message": "已满", "account_id": "student"},
            LabSubmissionUncertain(SECRET),
        ]):
            waitlist.add(task_id="task1", group_id="group1")
            self.assertTrue(waitlist.run_due_once())
        self.assertIn(SECRET, self.client.get("/api/lab-selection/waitlist").text)
        response = self.client.get(LAB + "/waitlist")
        self.assertNotIn(SECRET, response.text)
        self.assertEqual(response.json()[0]["status"], "paused")


if __name__ == "__main__":
    unittest.main()

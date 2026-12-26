from __future__ import annotations

import asyncio
import io
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from email.message import Message
from http.cookiejar import CookieJar
from pathlib import Path
from threading import Event, RLock, Thread
from unittest.mock import Mock, patch
from urllib.request import HTTPSHandler, ProxyHandler, build_opener
from urllib.response import addinfourl

from fastapi.testclient import TestClient

from fuckclassroom.auth.session import LoginRunStatus, SessionStatus
from fuckclassroom.classroom import (
    ClassroomClient, ClassroomClientError, Course, CourseDetail, Lesson, LessonResource,
    LiveLesson, LiveLessonInfo, LivePptSlide, Term,
)
from fuckclassroom.classroom.client import format_term_name
from fuckclassroom.classroom.semester_sync import SemesterSnapshot, SemesterSyncService
from fuckclassroom.core.config import AppConfig
from fuckclassroom.core.plugins import PluginRegistry
from fuckclassroom.desktop_runtime import create_desktop_runtime_app
from fuckclassroom.plugins.classroom.desktop import _is_lock_held, register_rpc
from fuckclassroom.plugins.classroom.lifecycle import startup as classroom_startup
from fuckclassroom.plugins.classroom.plugin import build_plugin as classroom_plugin
from fuckclassroom.plugins.classroom.queries import AUTH_TASK_TITLES
from fuckclassroom.plugins.classroom.recording import recording_key, save_recording
from fuckclassroom.plugins.core_ui.plugin import build_plugin as core_plugin
from fuckclassroom.plugins.rpc import PluginRpcInvalidParams, PluginRpcPermissionError
from fuckclassroom.web.app import create_app


PREFIX = "/api/v1/plugins/classroom"
LESSON = "/courses/course-1/lessons/lesson-1"
PLAYLIST = "https://classroom.guet.edu.cn/pgc/live/master.m3u8"
SLIDE = "https://classroom.guet.edu.cn/play/ppt/7.png"


class ClassroomDesktopApiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = AppConfig(data_dir=self.root)
        self.registry = PluginRegistry([
            core_plugin(), replace(classroom_plugin(), startup=None, shutdown=None),
        ])
        self.enterContext(patch("fuckclassroom.web.app.build_plugin_registry", return_value=self.registry))
        app = create_app(self.config)
        self.client = self.enterContext(TestClient(app))
        self.rpc = app.state.plugin_rpc
        self.runtime = app.state.plugin_runtime
        self.services = self.runtime.services
        self.auth = self.services.get("auth_service")
        self.classroom = self.services.get("classroom_client")
        self.tasks = self.services.get("task_manager")
        self.sessions = self.enterContext(patch.object(
            self.auth, "get_session_status", return_value=SessionStatus(True, "saved", "private-url", "today", 2),
        ))
        self.login_run = self.enterContext(patch.object(
            self.auth, "get_login_run_status", return_value=LoginRunStatus("idle", "", ""),
        ))
        self.term = Term("term-1", "Autumn", "2026", "fall", "", "", True, {"private": "raw"})
        self.semesters = self.enterContext(patch.object(
            self.services.get("semester_sync"), "sync",
            return_value=SemesterSnapshot((self.term,), self.term.id, datetime.now(timezone.utc), from_cache=True),
        ))
        self.course = Course("course-1", "Course", "Teacher", "", "", "", "", raw={"private": "raw"})
        self.lesson = Lesson(
            "lesson-1", "Lesson", "直播中", "", "", 120, "Teacher",
            [
                LessonResource("ppt", "Slides", "https://classroom.guet.edu.cn/export", token="export-secret"),
                LessonResource("transcript", "Transcript", "https://classroom.guet.edu.cn/export"),
                LessonResource("video", "Video", "https://classroom.guet.edu.cn/play/recording.mp4"),
            ],
            is_live=True, raw={"private": "raw"},
        )
        self.detail = CourseDetail(self.course, [self.lesson])
        self.list_courses = self.enterContext(patch.object(self.classroom, "list_courses", return_value=[self.course]))
        self.get_detail = self.enterContext(patch.object(self.classroom, "get_course_detail", return_value=self.detail))
        self.refresh_detail = self.enterContext(patch.object(self.classroom, "refresh_course_detail", return_value=self.detail))
        self.live_list = self.enterContext(patch.object(self.classroom, "list_current_live_lessons", return_value=[]))
        self.workers = []
        self.enterContext(patch.object(self.tasks, "start", side_effect=self.capture_task))

    def capture_task(self, title, worker, **kwargs):
        self.workers.append(worker)
        return self.tasks.create_external(title, **kwargs)

    def api(self, method, path, code=200, **kwargs):
        response = self.client.request(method, PREFIX + path, **kwargs)
        self.assertEqual(response.status_code, code, response.text)
        return response

    def call(self, method, params=None, permissions=None):
        return asyncio.run(self.rpc.call(
            plugin_id="classroom", permissions=(method,) if permissions is None else permissions,
            method=method, params=params,
        ))

    def file(self, name, content=b"data"):
        path = self.config.downloads_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def test_overview_includes_session_terms_courses_live_files_and_tasks(self):
        self.file("Course/Lesson/export.pptx")
        recent = self.tasks.create_external("Download")
        self.tasks.log_external(recent.id, "internal-task-log")
        self.live_list.return_value = [LiveLesson("course-1", "Course", "lesson-1", "Lesson", "", "", "", "")]
        overview = self.api("GET", "/overview?term_id=term-1&refresh=true").json()
        self.assertTrue(overview["session"]["is_logged_in"])
        self.assertNotIn("final_url", overview["session"])
        self.assertEqual(overview["default_term_id"], "term-1")
        self.assertEqual(overview["selected_term_id"], "term-1")
        self.assertEqual(overview["courses"][0]["id"], "course-1")
        self.assertNotIn("raw", overview["courses"][0])
        self.assertEqual(overview["live_lessons"][0]["lesson_id"], "lesson-1")
        self.assertEqual(overview["file_summary"], {"count": 1, "size_bytes": 4})
        self.assertEqual(overview["recent_tasks"][0]["id"], recent.id)
        self.assertNotIn("logs", overview["recent_tasks"][0])
        self.semesters.assert_called_once_with(force=True)
        self.assertTrue(self.list_courses.call_args.kwargs["force_refresh"])

    def test_session_poll_reads_only_local_task_and_login_state(self):
        task = self.tasks.create_external("Download")
        self.tasks.log_external(task.id, "internal-task-log")
        for _ in range(3):
            snapshot = self.api("GET", "/session").json()
            self.assertEqual(snapshot["recent_tasks"][0]["id"], task.id)
            self.assertNotIn("logs", snapshot["recent_tasks"][0])
            self.assertNotIn("final_url", snapshot["session"])
            self.assertGreaterEqual(snapshot["running_task_count"], 1)
        self.semesters.assert_not_called()
        self.list_courses.assert_not_called()
        self.live_list.assert_not_called()

    def test_signed_out_overview_and_session_conflict(self):
        self.sessions.return_value = SessionStatus(False, "signed out")
        overview = self.api("GET", "/overview").json()
        self.assertFalse(overview["session"]["is_logged_in"])
        self.assertEqual(overview["terms"], [])
        self.assertEqual(overview["courses"], [])
        self.semesters.assert_not_called()
        self.list_courses.assert_not_called()
        for path in ("/terms", "/courses", "/courses/course-1", LESSON + "/live"):
            self.api("GET", path, 409)
        self.api("POST", LESSON + "/download", 409)

    def test_explicit_all_terms_and_resource_identity(self):
        self.assertIsNone(self.api("GET", "/overview?term_id=__all__").json()["selected_term_id"])
        self.assertIsNone(self.list_courses.call_args.kwargs["term"])
        data = self.api("GET", "/courses/course-1").json()
        video = next(row for row in data["lessons"][0]["resources"] if row["kind"] == "video")
        self.assertRegex(video["recording_key"], r"^[0-9a-f]{24}$")
        self.assertEqual(video["url"], "https://classroom.guet.edu.cn/play/recording.mp4")
        with patch.object(self.classroom, "download_lesson_export", return_value=Mock(content=b"slides")):
            self.assertEqual(self.api("GET", LESSON + "/ppt").content, b"slides")

    def test_bulk_delete_validates_every_path_before_removing_files(self):
        path = self.file("Course/Lesson/slide.pptx")
        name = "Course/Lesson/slide.pptx"
        self.api("POST", "/downloads/delete-many", 400, json={"relative_paths": [name, "../other"]})
        self.assertTrue(path.exists())
        self.file("Course/Lesson/app.exe")
        self.api("POST", "/downloads/local/open", 400, json={"relative_path": "Course/Lesson/app.exe"})
        result = self.api("POST", "/downloads/delete-many", json={"relative_paths": [name, name]})
        self.assertEqual(result.json()["deleted"], 1)
        self.assertFalse(path.exists())

    def test_terms_courses_pagination_and_errors(self):
        terms = self.api("GET", "/terms").json()
        self.assertEqual(terms["terms"][0]["name"], "Autumn")
        self.assertNotIn("raw", terms["terms"][0])
        self.assertTrue(terms["from_cache"])
        self.semesters.assert_called_with(force=False)
        self.assertEqual(self.api("GET", "/overview?term_id=").json()["selected_term_id"], "term-1")
        self.assertEqual(self.api("GET", "/courses?term_id=").json()["term_id"], "term-1")
        courses = self.api("GET", "/courses?term_id=term-1&page=2&page_size=33&refresh=true").json()
        self.assertEqual((courses["term_id"], courses["page"], courses["page_size"]), ("term-1", 2, 33))
        self.list_courses.assert_called_with(page=2, page_size=33, term=self.term, term_id=None, force_refresh=True)
        for query in ("page=0", "page=abc", "page_size=101", "refresh=wrong"):
            self.api("GET", f"/courses?{query}", 400)
        self.api("GET", "/courses?term_id=unknown", 404)
        self.list_courses.side_effect = ClassroomClientError("network unavailable")
        self.api("GET", "/courses", 502)
        self.api("GET", "/overview", 502)
        self.assertEqual(self.client.get("/classroom").status_code, 200)
        self.semesters.side_effect = ClassroomClientError("登录会话已失效，请重新登录")
        self.api("GET", "/terms?refresh=true", 409)

    def test_course_detail_reconciles_live_status_and_hides_export_token(self):
        response = self.api("GET", "/courses/course-1?refresh=true")
        self.refresh_detail.assert_called_once_with("course-1")
        lesson = response.json()["lessons"][0]
        self.assertFalse(lesson["is_live"])
        self.assertEqual(lesson["status_label"], "录播已生成")
        self.assertEqual(lesson["resources"][0]["id"], "0")
        self.assertEqual(lesson["actions"][0]["rpc_method"], "classroom.download_lesson")
        self.assertNotIn("export-secret", response.text)
        self.live_list.return_value = [LiveLesson("course-1", "Course", "lesson-1", "Lesson", "", "", "", "")]
        self.assertTrue(self.api("GET", "/courses/course-1").json()["lessons"][0]["is_live"])
        self.get_detail.assert_called_once_with("course-1")
        self.api("GET", "/courses/missing", 404)
        self.api("GET", "/courses/bad%3Aid", 400)

    def test_legacy_jinja_routes_keep_their_templates_and_refresh_redirect(self):
        for path, template in (
            ("/classroom", "classroom/login.html"),
            ("/courses", "classroom/courses.html"),
            ("/courses/course-1", "classroom/course_detail.html"),
            ("/downloads", "classroom/downloads.html"),
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.template.name, template)
        redirect = self.client.post("/courses/course-1/refresh", follow_redirects=False)
        self.assertEqual((redirect.status_code, redirect.headers["location"]), (303, "/courses/course-1?refreshed=1"))

    def test_live_metadata_slides_nested_playlists_and_media(self):
        info = LiveLessonInfo("course-1", "lesson-1", "Course", "Lesson", "", "", "", "", True,
                              {"original": PLAYLIST, "high": PLAYLIST}, True, "https://classroom.guet.edu.cn/")
        with (
            patch.object(self.classroom, "get_live_lesson_info", return_value=info),
            patch.object(self.classroom, "list_live_ppt_slides", return_value=[LivePptSlide(7, SLIDE, "", "", 0)]) as slides,
            patch.object(self.classroom, "get_live_playlist_url", return_value=PLAYLIST) as url,
            patch.object(self.classroom, "download_live_media", side_effect=[
                (b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key"\nchild.m3u8\n', "application/vnd.apple.mpegurl"),
                (b"#EXTM3U\nsegment.ts\n", "application/vnd.apple.mpegurl"),
                (b"segment", "video/mp2t"),
            ]),
            patch.object(self.classroom, "download_live_ppt_image", return_value=(b"png", "image/png")) as image,
        ):
            data = self.api("GET", LESSON + "/live?after_id=6").json()
            self.assertEqual([quality["id"] for quality in data["qualities"]], ["original", "high"])
            self.assertEqual(data["last_id"], 7)
            slides.assert_called_once_with("course-1", "lesson-1", after_id=6)
            playlist = self.client.get(data["playlist_url"])
            self.assertEqual(playlist.status_code, 200, playlist.text)
            self.assertEqual(playlist.headers["content-type"], "application/vnd.apple.mpegurl")
            self.assertIn(f'URI="{PREFIX}/live/media?', playlist.text)
            url.assert_called_once_with("course-1", "lesson-1", "original")
            child = self.client.get(playlist.text.splitlines()[-1])
            self.assertEqual(child.status_code, 200, child.text)
            self.assertEqual(self.client.get(child.text.splitlines()[-1]).content, b"segment")
            self.assertEqual(self.client.get(data["slides"][0]["image_url"]).content, b"png")
            image.assert_called_once_with(SLIDE)
        self.api("GET", LESSON + "/live?after_id=-1", 400)
        self.api("GET", LESSON + "/live/playlist?quality=invalid", 400)
        for route in ("/live/media", "/live/ppt-image"):
            self.api("GET", route, 400, params={"url": "https://elsewhere.invalid/secret"})
        with patch.object(self.classroom, "get_live_lesson_info", side_effect=ClassroomClientError("直播课次信息不匹配")):
            self.api("GET", LESSON + "/live", 404)

    def test_live_assets_validate_each_redirect_before_opening_it(self):
        client = ClassroomClient(self.config)
        for download, start, allowed, wrong_path in (
            (client.download_live_media, PLAYLIST, "/pgc/live/next.m3u8", "/play/private"),
            (client.download_live_ppt_image, SLIDE, "/play/ppt/next.png", "/pgc/private"),
        ):
            allowed_url = "https://classroom.guet.edu.cn" + allowed
            for target in (None, wrong_path, "https://elsewhere.invalid/private"):
                with self.subTest(start=start, target=target):
                    requests = []

                    class FakeHTTPSHandler(HTTPSHandler):
                        def https_open(self, request):
                            requests.append(request.full_url)
                            headers = Message()
                            if request.full_url == start:
                                headers["Location"] = allowed
                            elif request.full_url == allowed_url and target:
                                headers["Location"] = target
                            headers["Content-Type"] = "application/octet-stream"
                            status = 302 if headers["Location"] else 200
                            response = addinfourl(io.BytesIO(b"asset"), headers, request.full_url, status)
                            response.msg = "Found" if status == 302 else "OK"
                            return response

                    def make_opener(*handlers):
                        return build_opener(ProxyHandler({}), FakeHTTPSHandler(), *handlers)

                    with (
                        patch("fuckclassroom.classroom.client.build_opener", side_effect=make_opener),
                        patch.object(client, "_cookie_jar", return_value=CookieJar()),
                    ):
                        if target:
                            with self.assertRaisesRegex(ClassroomClientError, "不允许跳转"):
                                download(start)
                        else:
                            self.assertEqual(download(start), (b"asset", "application/octet-stream"))
                    self.assertEqual(requests, [start, allowed_url])

    def test_download_selection_all_and_failures(self):
        with (
            patch.object(self.classroom, "save_lesson_export") as export,
            patch.object(self.classroom, "save_recording") as recording,
        ):
            data = self.api("POST", LESSON + "/download", json={"resource_kind": "transcript", "resource_id": "1"}).json()
            self.assertTrue(data["ok"])
            self.assertIsNotNone(self.tasks.get(data["task"]["id"]))
            self.assertEqual(self.workers[-1](Mock()), "/downloads")
            export.assert_called_once_with("course-1", "lesson-1", "transcript")
            recording.assert_not_called()
            export.reset_mock()
            self.api("POST", LESSON + "/download", json={"download_all": True})
            progress = Mock()
            self.workers[-1](progress)
            self.assertEqual([call.args[-1] for call in export.call_args_list], ["ppt", "transcript"])
            recording.assert_called_once_with("course-1", "lesson-1", 2, progress)
        for options in ({"resource_kind": "junk"}, {"resource_id": "../x"}, {"download_all": "true"},
                        {"download_all": True, "resource_kind": "ppt"}):
            self.api("POST", LESSON + "/download", 400, json=options)
        self.api("POST", LESSON + "/download", 404, json={"resource_id": "99"})
        self.api("POST", LESSON.replace("lesson-1", "missing") + "/download", 404)

    def test_download_library_paths_and_safe_delete(self):
        path = self.file("Course/Lesson/课堂.pptx", b"123456")
        self.file("Course/Lesson/in-progress.part")
        outside = self.root / "keep.txt"
        outside.write_text("keep", encoding="utf-8")
        payload = self.api("GET", "/downloads").json()
        row, = payload["files"]
        self.assertEqual(row["relative_path"], "Course/Lesson/课堂.pptx")
        self.assertEqual(row["size_bytes"], 6)
        self.assertEqual(row["root"], "downloads")
        self.assertEqual(payload["groups"][0]["lesson_title"], "Lesson")
        self.assertIn("modified_at", row)
        for unsafe in ("../keep.txt", "Course/../keep.txt", "Course\\Lesson\\课堂.pptx",
                       outside.as_posix(), "C:keep.txt", "Course/Lesson/in-progress.part", "a\x00b"):
            self.api("POST", "/downloads/delete", 400, json={"relative_path": unsafe})
        self.assertEqual(outside.read_text(encoding="utf-8"), "keep")
        self.api("POST", "/downloads/delete", json={"relative_path": row["relative_path"]})
        self.assertFalse(path.exists())
        self.api("POST", "/downloads/delete", 404, json={"relative_path": row["relative_path"]})

    def test_recording_stream_is_committed_only_after_a_complete_response(self):
        client = ClassroomClient(self.config)
        progress = Mock()

        def response(size):
            stream = io.BytesIO(b"video data")
            stream.headers = Message()
            stream.headers["Content-Type"] = "video/mp4"
            stream.headers["Content-Length"] = str(size)
            return stream

        with (
            patch.object(client, "get_course_detail", return_value=self.detail),
            patch.object(client, "_cookie_jar", return_value=CookieJar()),
            patch("fuckclassroom.plugins.classroom.recording.build_opener") as build,
        ):
            opener = build.return_value
            opener.open.side_effect = [response(20), response(10)]
            with self.assertRaises(ClassroomClientError):
                save_recording(client, "course-1", "lesson-1", 2, progress)
            self.assertEqual(list(self.config.downloads_dir.rglob("*.part")), [])
            self.assertEqual(list(self.config.downloads_dir.rglob("*.mp4")), [])
            path = save_recording(client, "course-1", "lesson-1", 2, progress)
            self.assertEqual(path.read_bytes(), b"video data")
            self.assertEqual(save_recording(client, "course-1", "lesson-1", 2, progress), path)
            self.assertEqual(opener.open.call_count, 2)

    def test_recordings_with_identical_titles_use_distinct_files(self):
        client = ClassroomClient(self.config)
        other = CourseDetail(
            replace(self.detail.course, id="course-2"),
            [replace(self.detail.lessons[0], id="lesson-2")],
        )

        def response(data):
            stream = io.BytesIO(data)
            stream.headers = Message()
            stream.headers["Content-Type"] = "video/mp4"
            return stream

        with (
            patch.object(client, "get_course_detail", side_effect=lambda course_id: {
                "course-1": self.detail, "course-2": other,
            }[course_id]),
            patch.object(client, "_cookie_jar", return_value=CookieJar()),
            patch("fuckclassroom.plugins.classroom.recording.build_opener") as build,
        ):
            opener = build.return_value
            opener.open.side_effect = [response(b"first"), response(b"second")]
            first = save_recording(client, "course-1", "lesson-1", 2, None)
            second = save_recording(client, "course-2", "lesson-2", 2, None)
            self.assertNotEqual(first, second)
            self.assertEqual(first.read_bytes(), b"first")
            self.assertEqual(second.read_bytes(), b"second")
            self.assertEqual(save_recording(client, "course-1", "lesson-1", 2, None), first)
            self.assertEqual(opener.open.call_count, 2)

    def test_lock_probe_recognizes_current_rlock_owner(self):
        lock = RLock()
        with lock:
            self.assertTrue(_is_lock_held(lock))
        self.assertFalse(_is_lock_held(lock))

    def test_auth_conflicts_while_login_rlock_is_held(self):
        login_lock = self.services.get("login_lock")
        self.assertIsInstance(login_lock, type(RLock()))
        held = Event()
        release = Event()

        def hold_login_lock():
            with login_lock:
                held.set()
                release.wait()

        worker = Thread(target=hold_login_lock)
        worker.start()
        try:
            self.assertTrue(held.wait(5), "Background thread did not acquire the login lock")
            for endpoint in ("login", "verify", "logout"):
                with self.subTest(endpoint=endpoint):
                    response = self.api("POST", f"/auth/{endpoint}", 409)
                    self.assertEqual(response.json()["detail"], "登录正在进行")
        finally:
            release.set()
            worker.join(timeout=5)
        self.assertFalse(worker.is_alive())

        for endpoint in ("login", "verify"):
            payload = self.api("POST", f"/auth/{endpoint}").json()
            self.assertTrue(payload["ok"])
            self.tasks.complete_external(payload["task"]["id"])
        with patch.object(self.auth, "clear_session") as clear:
            self.assertTrue(self.api("POST", "/auth/logout").json()["ok"])
            clear.assert_called_once_with()

    def test_auth_tasks_logout_and_legacy_redirects(self):
        with patch.object(self.auth, "login_for_web") as login, patch.object(self.auth, "verify_for_web") as verify:
            progress = Mock()
            for endpoint, service in (("login", login), ("verify", verify)):
                payload = self.api("POST", f"/auth/{endpoint}").json()
                self.assertTrue(payload["ok"])
                self.assertEqual(self.workers[-1](progress), "/accounts#classroom-session")
                service.assert_called_once_with(progress)
                self.api("POST", "/auth/logout", 409)
                self.tasks.complete_external(payload["task"]["id"])
            old = self.client.post("/auth/start", follow_redirects=False)
            self.assertEqual(old.status_code, 303)
            self.assertTrue(old.headers["location"].startswith("/tasks/"))
        self.api("POST", "/auth/login", 409)
        self.api("POST", "/auth/verify", 409)
        self.tasks.complete_external(old.headers["location"].rsplit("/", 1)[-1])
        self.login_run.return_value = LoginRunStatus("running", "", "")
        with patch.object(self.auth, "clear_session") as clear:
            self.sessions.return_value = SessionStatus(False, "signed out")
            self.assertFalse(self.api("POST", "/auth/logout").json()["session"]["is_logged_in"])
            old = self.client.post("/auth/logout", follow_redirects=False)
            self.assertEqual((old.status_code, old.headers["location"]), (303, "/accounts#classroom-session"))
            self.assertEqual(clear.call_count, 2)

    def test_rpc_methods_validate_params_and_are_generation_local(self):
        register_rpc(self.runtime._context("classroom"))
        self.assertEqual(self.call("classroom.overview")["courses"][0]["id"], "course-1")
        self.assertTrue(self.call("classroom.download_lesson", {
            "course_id": "course-1", "lesson_id": "lesson-1", "resource_kind": "ppt",
        })["ok"])
        with self.assertRaises(PluginRpcInvalidParams):
            self.call("classroom.download_lesson", {"course_id": "course-1"})
        with self.assertRaises(PluginRpcInvalidParams):
            self.call("classroom.overview", {"refresh": "yes"})
        with self.assertRaises(PluginRpcPermissionError):
            self.call("classroom.overview", permissions=())
        fresh = create_app(self.config).state.plugin_rpc
        self.assertIsNot(fresh, self.rpc)
        self.assertIn("classroom.download_lesson", fresh.methods)

    def test_desktop_host_and_scoped_bearer_dispatch(self):
        plugin_root = self.config.plugins_dir / "classroom"
        (plugin_root / "ui").mkdir(parents=True)
        (plugin_root / "ui" / "index.html").write_text("<title>Classroom</title>", encoding="utf-8")
        (plugin_root / "plugin.py").touch()
        manifest = Path(__file__).resolve().parents[1] / "fuckclassroom/plugins/classroom/plugin.json"
        (plugin_root / "plugin.json").write_bytes(manifest.read_bytes())
        app = create_desktop_runtime_app(self.config, session_token="test-host-token")
        origin = "http://127.0.0.1:18181"
        with TestClient(app, base_url=origin) as client:
            host = {"Authorization": "Bearer test-host-token", "Origin": "http://tauri.localhost"}
            view = client.post("/api/v1/host/plugins/classroom/view", headers=host)
            self.assertEqual(view.status_code, 200, view.text)
            child = {"Authorization": f"Bearer {view.json()['scoped_plugin_token']}", "Origin": origin}
            self.assertEqual(client.get(PREFIX + "/downloads", headers=host).status_code, 200)
            self.assertEqual(client.get(PREFIX + "/downloads", headers=child).status_code, 200)
            self.assertEqual(client.get(PREFIX + "/downloads").status_code, 401)
            self.assertEqual(client.get("/api/v1/plugins/processing/status", headers=child).status_code, 403)
            file = self.file("Course/Lesson/recording.mp4", b"video")
            listing = client.get(PREFIX + "/downloads", headers=child).json()
            sign = client.post("/api/v1/media/sign", headers=child, json={
                "root": "downloads", "path": listing["files"][0]["relative_path"], "purpose": "video",
            })
            self.assertEqual(sign.status_code, 200, sign.text)
            self.assertTrue(file.exists())

    def test_semester_name_normalization_handles_compact_guet_formats(self):
        cases = (
            (("2026-20271", "2026-2027", "1"), "2026-2027 第 1 学期"),
            (("2025-20263", "2025-2026", "3"), "2025-2026 第 3 学期"),
            (("2026-2027-2", "", ""), "2026-2027 第 2 学期"),
            (("20271", "", ""), "2027 第 1 学期"),
            (("20271", "2027", "1"), "2027 第 1 学期"),
            (("", "2026-2027", "1"), "2026-2027 第 1 学期"),
            (("Autumn", "2026", "fall"), "Autumn"),
            (("2026-2027 第 1 学期", "2026-2027", "1"), "2026-2027 第 1 学期"),
        )
        for args, expected in cases:
            with self.subTest(args=args):
                self.assertEqual(format_term_name(*args), expected)

        parsed = ClassroomClient._term_from_row({
            "id": 22, "term_name": "2026-20271", "year": "2026-2027", "season": "1", "current": True,
        })
        self.assertEqual(parsed.name, "2026-2027 第 1 学期")

        cache_path = self.root / "legacy_semesters.json"
        cache_path.write_text(
            '{"updated_at":"2099-01-01T00:00:00+00:00","current_term_id":"22","terms":['
            '{"id":"22","name":"2026-20271","year":"2026-2027","season":"1","begin_date":"","end_date":"","current":true},'
            '{"id":"23","name":"20271","year":"2027","season":"1","begin_date":"","end_date":"","current":false}'
            ']}',
            encoding="utf-8",
        )
        sync_service = SemesterSyncService(self.classroom, cache_path)
        cached = sync_service.sync(force=False)
        self.assertEqual([t.name for t in cached.terms], ["2026-2027 第 1 学期", "2027 第 1 学期"])

        self.semesters.return_value = SemesterSnapshot(
            (Term("22", "2026-20271", "2026-2027", "1", "", "", True),
             Term("23", "20271", "2027", "1", "", "", False)),
            "22",
            datetime.now(timezone.utc),
            from_cache=True,
        )
        terms = self.api("GET", "/terms").json()["terms"]
        self.assertEqual([t["name"] for t in terms], ["2026-2027 第 1 学期", "2027 第 1 学期"])
        overview = self.api("GET", "/overview").json()
        self.assertEqual([t["name"] for t in overview["terms"]], ["2026-2027 第 1 学期", "2027 第 1 学期"])

    def test_session_endpoint_and_overview_expose_is_logging_in_state(self):
        self.assertFalse(self.api("GET", "/session").json()["session"]["is_logging_in"])
        self.assertFalse(self.api("GET", "/overview").json()["session"]["is_logging_in"])

        startup_task = self.tasks.create_external(AUTH_TASK_TITLES["startup"])
        try:
            self.assertTrue(self.api("GET", "/session").json()["session"]["is_logging_in"])
            self.assertTrue(self.api("GET", "/overview").json()["session"]["is_logging_in"])
            self.api("POST", "/auth/login", 409)
        finally:
            self.tasks.complete_external(startup_task.id)

        self.assertFalse(self.api("GET", "/session").json()["session"]["is_logging_in"])
        self.assertFalse(self.api("GET", "/overview").json()["session"]["is_logging_in"])

        login_lock = self.services.get("login_lock")
        held = Event()
        release = Event()

        def hold():
            with login_lock:
                held.set()
                release.wait()

        worker = Thread(target=hold)
        worker.start()
        try:
            self.assertTrue(held.wait(5))
            self.assertTrue(self.api("GET", "/session").json()["session"]["is_logging_in"])
            self.assertTrue(self.api("GET", "/overview").json()["session"]["is_logging_in"])
        finally:
            release.set()
            worker.join(timeout=5)
        self.assertFalse(self.api("GET", "/session").json()["session"]["is_logging_in"])

    def test_startup_tracks_session_recovery_in_task_center_only_when_saved(self):
        context = self.runtime._context("classroom")

        with patch.object(self.auth, "verify_saved_session", return_value=SessionStatus(True, "登录会话有效")) as verify:
            async def run_empty():
                await classroom_startup(context)
                await asyncio.sleep(0.05)

            asyncio.run(run_empty())
            self.assertEqual(self.workers, [])
            verify.assert_called_once_with(auto_relogin=True)

        self.config.storage_state_path.parent.mkdir(parents=True, exist_ok=True)
        self.config.storage_state_path.write_text('{"cookies":[]}', encoding="utf-8")
        with patch.object(self.auth, "verify_saved_session", return_value=SessionStatus(True, "登录会话有效")) as verify:
            async def run_saved():
                await classroom_startup(context)
                await asyncio.sleep(0.05)

            asyncio.run(run_saved())
            self.assertEqual(len(self.workers), 1)
            matching_tasks = [
                t for t in self.tasks.list_for_overview()
                if t.title == AUTH_TASK_TITLES["startup"] and t.status == "running"
            ]
            self.assertEqual(len(matching_tasks), 1)
            self.assertTrue(self.api("GET", "/session").json()["session"]["is_logging_in"])
            progress = Mock()
            self.assertEqual(self.workers[-1](progress), "/accounts#classroom-session")
            verify.assert_called_once_with(auto_relogin=True, progress=progress)
            self.tasks.complete_external(matching_tasks[0].id)
            self.assertFalse(self.api("GET", "/session").json()["session"]["is_logging_in"])

    def test_downloads_resolves_course_and_lesson_ids_from_meta_and_cache(self):
        ppt = self.file("Course/Lesson/slides.pptx", b"ppt")
        ppt.with_suffix(".pptx.meta.json").write_text(
            '{"schema":3,"course_id":"course-9","lesson_id":"lesson-9"}',
            encoding="utf-8",
        )
        key = recording_key("course-1", "lesson-1", 0)
        self.file(f"Course/Lesson/录像_1_{key}.mp4", b"mp4")
        self.file("Other/Unknown/note.txt", b"txt")
        ClassroomClient(self.config).cache.set("course_detail_course-1", {
            "params": {"result": {
                "id": "course-1", "title": "Course",
                "subject": [{"id": "lesson-1", "title": "Lesson", "content": {"file_list": [{"file_name": "a.mp4"}]}}],
            }},
        })
        payload = self.api("GET", "/downloads").json()
        by_name = {row["name"]: row for row in payload["files"]}
        self.assertEqual((by_name["slides.pptx"]["course_id"], by_name["slides.pptx"]["lesson_id"]), ("course-9", "lesson-9"))
        self.assertEqual((by_name[f"录像_1_{key}.mp4"]["course_id"], by_name[f"录像_1_{key}.mp4"]["lesson_id"]), ("course-1", "lesson-1"))
        self.assertEqual((by_name["note.txt"]["course_id"], by_name["note.txt"]["lesson_id"]), (None, None))

    def test_signed_out_browses_cached_terms_courses_detail_and_ppt_without_network(self):
        self.sessions.return_value = SessionStatus(False, "signed out")
        semesters_path = self.config.cache_dir / "classroom" / "semesters.json"
        semesters_path.parent.mkdir(parents=True, exist_ok=True)
        semesters_path.write_text(
            '{"updated_at":"2026-10-01T00:00:00+00:00","current_term_id":"term-1","terms":['
            '{"id":"term-1","name":"2026-20271","year":"2026-2027","season":"1","begin_date":"2026-09-01","end_date":"2027-01-31","current":true},'
            '{"id":"term-2","name":"2025-20262","year":"2025-2026","season":"2","begin_date":"2026-02-01","end_date":"2026-07-01","current":false}'
            ']}',
            encoding="utf-8",
        )
        cache = ClassroomClient(self.config).cache
        cache.set("courses_page_1_size_100", {
            "params": {"result": {"data": [
                {
                    "id": "course-1",
                    "title": "Course",
                    "teacher": "Teacher",
                    "start_at": int(datetime(2026, 9, 10, 8, 0, tzinfo=timezone.utc).timestamp()),
                    "end_at": int(datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc).timestamp()),
                },
                {
                    "id": "course-old",
                    "title": "Old Course",
                    "teacher": "Teacher",
                    "start_at": int(datetime(2026, 3, 1, 8, 0, tzinfo=timezone.utc).timestamp()),
                    "end_at": int(datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc).timestamp()),
                },
            ]}},
        })
        cache.set("course_detail_course-1", {
            "params": {"result": {
                "id": "course-1",
                "title": "Course",
                "teacher": "Teacher",
                "subject": [{
                    "id": "lesson-1",
                    "title": "Lesson",
                    "status_label": "直播中",
                    "content": {
                        "api_pass": {"ppt": "secret-token", "ppt_status": "running"},
                        "file_list": [
                            {"file_name": "https://classroom.guet.edu.cn/play/recording.mp4", "file_type": "mp4"},
                        ],
                    },
                }],
            }},
        })
        self.file("Course/Lesson/Course_Lesson_课件.pptx", b"offline-pptx-bytes")

        overview = self.api("GET", "/overview").json()
        self.assertFalse(overview["session"]["is_logged_in"])
        self.assertTrue(overview["from_cache"])
        self.assertIsNotNone(overview["cache_updated_at"])
        self.assertEqual(overview["live_lessons"], [])
        self.assertEqual(overview["selected_term_id"], "term-1")
        self.assertEqual([c["id"] for c in overview["courses"]], ["course-1"])
        self.assertEqual([t["name"] for t in overview["terms"]], ["2026-2027 第 1 学期", "2025-2026 第 2 学期"])

        all_overview = self.api("GET", "/overview?term_id=__all__").json()
        self.assertIsNone(all_overview["selected_term_id"])
        self.assertEqual([c["id"] for c in all_overview["courses"]], ["course-1", "course-old"])
        self.api("GET", "/overview?term_id=unknown", 404)

        terms = self.api("GET", "/terms").json()
        self.assertTrue(terms["from_cache"])
        self.assertEqual([t["id"] for t in terms["terms"]], ["term-1", "term-2"])

        courses = self.api("GET", "/courses?term_id=term-1").json()
        self.assertTrue(courses["from_cache"])
        self.assertEqual([c["id"] for c in courses["courses"]], ["course-1"])

        detail = self.api("GET", "/courses/course-1").json()
        self.assertTrue(detail["from_cache"])
        self.assertFalse(detail["needs_refresh"])
        self.assertFalse(detail["lessons"][0]["is_live"])
        self.assertEqual(detail["lessons"][0]["status_label"], "录播已生成")
        self.api("GET", "/courses/course-uncached", 409)

        with patch.object(self.classroom, "download_lesson_export") as export_mock:
            ppt_resp = self.api("GET", LESSON + "/ppt")
            self.assertEqual(ppt_resp.content, b"offline-pptx-bytes")
            export_mock.assert_not_called()
            self.api("GET", "/courses/course-1/lessons/lesson-missing/ppt", 409)

        self.semesters.assert_not_called()
        self.list_courses.assert_not_called()
        self.get_detail.assert_not_called()
        self.refresh_detail.assert_not_called()
        self.live_list.assert_not_called()

        for path in (
            "/overview?refresh=true",
            "/terms?refresh=true",
            "/courses?refresh=true",
            "/courses/course-1?refresh=true",
            LESSON + "/live",
        ):
            self.api("GET", path, 409)
        self.api("POST", LESSON + "/download", 409)

    def test_signed_out_falls_back_to_cached_course_details_when_course_list_cache_missing(self):
        self.sessions.return_value = SessionStatus(False, "signed out")
        ClassroomClient(self.config).cache.set("course_detail_course-1", {
            "params": {"result": {
                "id": "course-1",
                "title": "Fallback Course",
                "teacher": "Teacher",
                "subject": [{"id": "lesson-1", "title": "Lesson 1", "content": {"file_list": []}}],
            }},
        })
        overview = self.api("GET", "/overview").json()
        self.assertTrue(overview["from_cache"])
        self.assertEqual([c["id"] for c in overview["courses"]], ["course-1"])
        self.assertEqual(overview["courses"][0]["title"], "Fallback Course")
        self.assertEqual(overview["live_lessons"], [])

        courses = self.api("GET", "/courses").json()
        self.assertTrue(courses["from_cache"])
        self.assertEqual([c["id"] for c in courses["courses"]], ["course-1"])
        self.semesters.assert_not_called()
        self.list_courses.assert_not_called()
        self.live_list.assert_not_called()

    def _seed_local_classroom_cache(self):
        semesters_path = self.config.cache_dir / "classroom" / "semesters.json"
        semesters_path.parent.mkdir(parents=True, exist_ok=True)
        semesters_path.write_text(
            '{"updated_at":"2026-10-01T00:00:00+00:00","current_term_id":"term-1","terms":['
            '{"id":"term-1","name":"2026-20271","year":"2026-2027","season":"1","begin_date":"2026-09-01","end_date":"2027-01-31","current":true}'
            ']}',
            encoding="utf-8",
        )
        cache = ClassroomClient(self.config).cache
        cache.set("courses_page_1_size_100", {
            "params": {"result": {"data": [{
                "id": "course-1",
                "title": "Cached Course",
                "teacher": "Teacher",
                "start_at": int(datetime(2026, 9, 10, 8, 0, tzinfo=timezone.utc).timestamp()),
                "end_at": int(datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc).timestamp()),
            }]}},
        })
        cache.set("course_detail_course-1", {
            "params": {"result": {
                "id": "course-1",
                "title": "Cached Course",
                "teacher": "Teacher",
                "subject": [{
                    "id": "lesson-1",
                    "title": "Cached Lesson",
                    "status_label": "直播中",
                    "content": {
                        "file_list": [
                            {"file_name": "https://classroom.guet.edu.cn/play/recording.mp4", "file_type": "mp4"},
                        ],
                    },
                }],
            }},
        })

    def test_startup_auth_task_serves_cached_overview_and_course_without_network(self):
        self._seed_local_classroom_cache()
        startup_task = self.tasks.create_external(AUTH_TASK_TITLES["startup"])
        try:
            for logged_in in (True, False):
                with self.subTest(logged_in=logged_in):
                    self.sessions.return_value = SessionStatus(logged_in, "recovering")
                    overview = self.api("GET", "/overview").json()
                    self.assertEqual(overview["session"]["is_logged_in"], logged_in)
                    self.assertTrue(overview["session"]["is_logging_in"])
                    self.assertTrue(overview["from_cache"])
                    self.assertIsNotNone(overview["cache_updated_at"])
                    self.assertEqual([c["id"] for c in overview["courses"]], ["course-1"])
                    self.assertEqual(overview["courses"][0]["title"], "Cached Course")
                    self.assertEqual(overview["live_lessons"], [])
                    self.assertIsNone(overview["course_error"])
                    self.assertIsNone(overview["live_error"])

                    detail = self.api("GET", "/courses/course-1").json()
                    self.assertTrue(detail["from_cache"])
                    self.assertFalse(detail["needs_refresh"])
                    self.assertEqual(detail["course"]["title"], "Cached Course")
                    self.assertFalse(detail["lessons"][0]["is_live"])
        finally:
            self.tasks.complete_external(startup_task.id)

        self.semesters.assert_not_called()
        self.list_courses.assert_not_called()
        self.get_detail.assert_not_called()
        self.refresh_detail.assert_not_called()
        self.live_list.assert_not_called()

    def test_logged_in_overview_and_course_fall_back_to_cache_on_network_error(self):
        self._seed_local_classroom_cache()
        self.sessions.return_value = SessionStatus(True, "saved", "private-url", "today", 2)
        self.list_courses.side_effect = ClassroomClientError("network unavailable")
        self.get_detail.side_effect = ClassroomClientError("network unavailable")
        self.refresh_detail.side_effect = ClassroomClientError("network unavailable")

        overview = self.api("GET", "/overview").json()
        self.assertTrue(overview["session"]["is_logged_in"])
        self.assertTrue(overview["from_cache"])
        self.assertIsNotNone(overview["cache_updated_at"])
        self.assertEqual([c["id"] for c in overview["courses"]], ["course-1"])
        self.assertEqual(overview["courses"][0]["title"], "Cached Course")
        self.assertEqual(overview["live_lessons"], [])
        self.assertIsNone(overview["course_error"])
        self.assertIsNone(overview["live_error"])

        self.api("GET", "/overview?refresh=true", 502)

        detail = self.api("GET", "/courses/course-1").json()
        self.assertTrue(detail["from_cache"])
        self.assertFalse(detail["needs_refresh"])
        self.assertIsNotNone(detail["cache_updated_at"])
        self.assertEqual(detail["course"]["title"], "Cached Course")
        self.assertFalse(detail["lessons"][0]["is_live"])

        self.api("GET", "/courses/course-1?refresh=true", 502)
        self.api("GET", "/courses/uncached-course", 502)


if __name__ == "__main__":
    unittest.main()

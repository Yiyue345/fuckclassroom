from __future__ import annotations

import json
import os
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from fuckclassroom.core.config import AppConfig
from fuckclassroom.core.dev_source import (
    academic_storage_root,
    call_mock_admin,
    is_mock_academic_active,
    load_dev_source,
    probe_mock_server,
    save_dev_source,
)
from fuckclassroom.course_selection import CourseSelectionApiError, CourseSelectionAssistant
from fuckclassroom.course_selection.automation import AutoSelectionService
from fuckclassroom.desktop_runtime import create_desktop_runtime_app
from fuckclassroom.plugins.course_selection.catalog import CatalogSnapshot
from fuckclassroom.plugins.lab_selection.services import LabSelectionService
from fuckclassroom.plugins.lab_selection.waitlist import LabWaitlist

BASE_URL = "http://127.0.0.1:18181"
TOKEN = "test-dev-source-token"
AUTH = {"Authorization": f"Bearer {TOKEN}", "Origin": "http://tauri.localhost"}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _mock_binary_path() -> Path | None:
    repo = Path(__file__).resolve().parents[1]
    name = "fc-mock-academic-server.exe" if os.name == "nt" else "fc-mock-academic-server"
    for profile in ("release", "debug"):
        candidate = repo / "target" / profile / name
        if candidate.is_file():
            return candidate
    return None


class DevSourceReleaseGuardTests(unittest.TestCase):
    def test_release_mode_hides_dev_routes_and_locks_real_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            data_dir.mkdir(parents=True)
            # Even if dev_source.json is manually written on disk, release mode ignores it.
            (data_dir / "dev_source.json").write_text(
                json.dumps({"academic_source": "mock", "mock_base_url": "http://127.0.0.1:18765"}),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("FC_DEV_MODE", None)
                self.assertFalse(is_mock_academic_active(data_dir))
                self.assertEqual(load_dev_source(data_dir).academic_source, "real")
                self.assertEqual(academic_storage_root(data_dir), data_dir)
                with self.assertRaises(RuntimeError):
                    save_dev_source(data_dir, academic_source="mock")

                config = AppConfig(
                    data_dir=data_dir,
                    plugins_dir_override=root / "plugins",
                    models_dir_override=root / "models",
                    logs_dir_override=root / "logs",
                    uv_cache_dir_override=root / "uv",
                )
                app = create_desktop_runtime_app(config, session_token=TOKEN)
                with TestClient(app, base_url=BASE_URL) as client:
                    resp = client.get("/api/v1/dev/data-source", headers=AUTH)
                    self.assertEqual(resp.status_code, 404)
                    put_resp = client.put(
                        "/api/v1/dev/data-source",
                        headers=AUTH,
                        json={"academic_source": "mock"},
                    )
                    self.assertEqual(put_resp.status_code, 404)


class RustMockAcademicEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        binary = _mock_binary_path()
        if binary is None:
            raise unittest.SkipTest("fc-mock-academic-server binary is not built yet")
        cls.port = _free_port()
        cls.mock_url = f"http://127.0.0.1:{cls.port}"
        cls.proc = subprocess.Popen(
            [str(binary), "--host", "127.0.0.1", "--port", str(cls.port)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if probe_mock_server(cls.mock_url, timeout=0.5)["reachable"]:
                return
            if cls.proc.poll() is not None:
                raise RuntimeError(f"Mock server exited prematurely: {cls.proc.returncode}")
            time.sleep(0.05)
        cls.proc.kill()
        raise RuntimeError("Mock server did not become ready in time")

    @classmethod
    def tearDownClass(cls) -> None:
        proc = getattr(cls, "proc", None)
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

    def setUp(self) -> None:
        call_mock_admin(self.mock_url, "POST", "/reset")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / "data"
        self.data_dir.mkdir(parents=True)
        # Seed a sentinel real session file to verify mock mode NEVER overwrites real data.
        real_webvpn = self.data_dir / "webvpn"
        real_webvpn.mkdir(parents=True)
        self.real_sentinel = real_webvpn / "storage_state.json"
        self.real_sentinel.write_text('{"sentinel":"real-school-session"}', encoding="utf-8")

        self.env_patch = patch.dict(os.environ, {"FC_DEV_MODE": "1"}, clear=False)
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        save_dev_source(self.data_dir, academic_source="mock", mock_base_url=self.mock_url)
        self.config = AppConfig(
            data_dir=self.data_dir,
            plugins_dir_override=self.root / "plugins",
            models_dir_override=self.root / "models",
            logs_dir_override=self.root / "logs",
            uv_cache_dir_override=self.root / "uv",
        )

    def test_course_selection_catalog_and_auto_waitlist_against_rust_mock(self) -> None:
        assistant = CourseSelectionAssistant(self.config)
        self.assertEqual(assistant.session_dir, self.data_dir / "dev_mock" / "webvpn")

        # 1. Instant mock login & verify (no Playwright)
        self.assertEqual(assistant.login_for_web(force_interactive=True), "/selection")
        status = assistant.verify_saved_session(auto_relogin=False)
        self.assertTrue(status.is_valid)
        self.assertIn("开发模拟源", status.message)

        # 2. Refresh selection info across batches and categories
        assistant.refresh_selection_info_for_web()
        info = assistant.get_selection_info("major-plan")
        self.assertEqual(len(info.batches), 3)
        self.assertEqual(info.turn_id, 9101)
        self.assertGreaterEqual(len(info.courses), 8)
        selected_ids = {row["lesson_id"] for row in assistant.get_selection_info("selected").courses}
        self.assertIn(900101, selected_ids)

        # 3. Live counts + select + drop
        counts_before = assistant.get_live_selection_counts()
        self.assertEqual(counts_before["courses"]["900103"]["selected_count"], 55)
        assistant.select_cached_lesson_for_web(900103)
        counts_after_select = assistant.get_live_selection_counts()
        self.assertEqual(counts_after_select["courses"]["900103"]["selected_count"], 56)
        assistant.drop_cached_lesson_for_web(900103)
        counts_after_drop = assistant.get_live_selection_counts()
        self.assertEqual(counts_after_drop["courses"]["900103"]["selected_count"], 55)

        # 4. Time conflict rejection
        with self.assertRaisesRegex(RuntimeError, "冲突"):
            assistant.select_cached_lesson_for_web(900108)

        # 5. Full course waitlist -> release seat -> auto-selection succeeds
        auto = AutoSelectionService(
            assistant,
            assistant.session_dir / "auto_selection_jobs.json",
            retry_seconds=5,
            session_retry_seconds=15,
            capacity_retry_seconds=15,
        )
        full_course = next(c for c in info.courses if c["lesson_id"] == 900105)
        job, created = auto.add_job(900105, full_course, info.current_batch)
        self.assertTrue(created)
        self.assertEqual(job.status, "waiting_capacity")
        self.assertTrue(auto.run_due_once())
        self.assertEqual(auto.list_jobs()[0]["status"], "waiting_capacity")

        # Release one seat via mock admin endpoint and fast-forward next_attempt_at
        call_mock_admin(self.mock_url, "POST", "/course/900105/capacity", {"selected_count": 59})
        auto._jobs[job.id].next_attempt_at = "2020-01-01T00:00:00+08:00"
        self.assertTrue(auto.run_due_once())
        self.assertEqual(auto.list_jobs()[0]["status"], "selected")

        # 6. Multi-page whole-school catalog & teacher search
        snapshot = CatalogSnapshot(assistant.session_dir / "catalog_desktop.json")
        # Bind fetch_catalog_page compat for direct assistant
        assistant.fetch_catalog_page = assistant.query_whole_school_courses  # type: ignore[attr-defined]
        snapshot.refresh(assistant, lambda *_: None)
        queried = snapshot.query(
            q="数据结构",
            department="",
            campus="花江校区",
            weekday="",
            only_available=False,
            sort_by="lesson_id",
            sort_dir="asc",
            page=1,
            page_size=20,
        )
        self.assertGreaterEqual(queried["total"], 2)
        teachers = assistant.query_course_catalog_teachers("张伟")
        self.assertTrue(any(t["name"] == "张伟" for t in teachers))

        # Real session sentinel must remain completely untouched
        self.assertEqual(
            self.real_sentinel.read_text(encoding="utf-8"),
            '{"sentinel":"real-school-session"}',
        )

    def test_lab_selection_and_waitlist_against_rust_mock(self) -> None:
        assistant = CourseSelectionAssistant(self.config)
        assistant.login_for_web(force_interactive=True)
        lab = LabSelectionService(assistant)

        # 1. Courses & semesters
        courses_data = lab.courses()
        self.assertEqual(courses_data["semester"], "321")
        self.assertEqual(len(courses_data["semesters"]), 2)
        self.assertEqual(len(courses_data["courses"]), 3)

        # 2. Group mode select & drop
        groups = lab.subjects("lab-task-101")
        self.assertEqual(len(groups), 4)
        self.assertEqual(groups[0]["unavailable_reason"], "")
        self.assertEqual(groups[1]["unavailable_reason"], "已满")
        self.assertEqual(groups[2]["unavailable_reason"], "尚未开始")
        self.assertEqual(groups[3]["unavailable_reason"], "已结束")

        sel_res = lab.select("lab-task-101", group_id="grp-101-a")
        self.assertTrue(sel_res["verified"])
        drop_res = lab.drop("lab-task-101", group_id="grp-101-a")
        self.assertTrue(drop_res["verified"])

        # 3. Individual subject multi-item bundle select & drop
        slots = lab.slots("lab-task-102", "subj-203")
        self.assertEqual(slots[0]["item_ids"], "item-203-1a,item-203-1b")
        sel_item = lab.select("lab-task-102", subject_id="subj-203", item_ids="item-203-1a,item-203-1b")
        self.assertTrue(sel_item["verified"])
        drop_item = lab.drop("lab-task-102", subject_id="subj-203")
        self.assertTrue(drop_item["verified"])

        # 4. Lab waitlist on full group grp-101-b -> release seat -> auto-selected!
        waitlist = LabWaitlist(lab, academic_storage_root(self.data_dir) / "lab_selection" / "waitlist.json")
        added = waitlist.add(task_id="lab-task-101", group_id="grp-101-b", label="物理实验B组", interval=15)
        self.assertTrue(added["created"])
        self.assertTrue(waitlist.run_due_once())
        self.assertEqual(waitlist.list_jobs()[0]["status"], "waiting")

        call_mock_admin(self.mock_url, "POST", "/lab/group/grp-101-b/capacity", {"select_count": 29})
        waitlist._jobs[added["id"]]["next_check"] = 0
        self.assertTrue(waitlist.run_due_once())
        self.assertEqual(waitlist.list_jobs()[0]["status"], "selected")

    def test_desktop_api_dev_source_routes_in_dev_mode(self) -> None:
        app = create_desktop_runtime_app(self.config, session_token=TOKEN)
        with TestClient(app, base_url=BASE_URL) as client:
            res = client.get("/api/v1/dev/data-source", headers=AUTH)
            self.assertEqual(res.status_code, 200, res.text)
            payload = res.json()
            self.assertTrue(payload["dev_mode"])
            self.assertEqual(payload["academic_source"], "mock")
            self.assertTrue(payload["mock_server"]["reachable"])

            state_res = client.get("/api/v1/dev/mock/state", headers=AUTH)
            self.assertEqual(state_res.status_code, 200)
            self.assertGreater(state_res.json()["total_lessons"], 100)

            switch_real = client.put(
                "/api/v1/dev/data-source",
                headers=AUTH,
                json={"academic_source": "real", "mock_base_url": self.mock_url},
            )
            self.assertEqual(switch_real.status_code, 200)
            self.assertEqual(switch_real.json()["academic_source"], "real")
            self.assertTrue(switch_real.json()["reloading"])


if __name__ == "__main__":
    unittest.main()

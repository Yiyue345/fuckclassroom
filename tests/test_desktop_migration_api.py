from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from fuckclassroom.core.config import AppConfig
from fuckclassroom.core.plugins import PLUGIN_API_VERSION
from fuckclassroom.core.settings import SettingsStore
from fuckclassroom.desktop_migration import BACKUP_PREFIX, RECEIPT_NAME, DesktopDataMigrator
from fuckclassroom.desktop_runtime import create_desktop_runtime_app


BASE_URL = "http://127.0.0.1:18181"
TOKEN = "migration-test"
AUTH = {"Authorization": f"Bearer {TOKEN}", "Origin": "http://tauri.localhost"}
API = "/api/v1/migration"


class DesktopMigrationApiTests(unittest.TestCase):
    def setUp(self):
        root = Path(tempfile.gettempdir()).resolve() / f"fc-migration-api-{uuid4().hex}"
        root.mkdir()
        self.addCleanup(shutil.rmtree, root)
        self.source = root / "legacy"
        self.source.mkdir()
        self.target = root / "managed"
        self.config = AppConfig(
            data_dir=self.target / "data",
            plugins_dir_override=self.target / "plugins",
            models_dir_override=self.target / "models",
            logs_dir_override=self.target / "logs",
            uv_cache_dir_override=self.target / "cache" / "uv",
        )
        self.receipt = self.config.data_dir / RECEIPT_NAME
        self.enterContext(patch.dict("os.environ", {
            "FUCKCLASSROOM_PLUGINS": "core_ui", "FC_UV_BIN": "", "FC_INSTALLER_MODE": "",
        }))
        self.client = self.start(self.config)

    def start(self, config):
        app = create_desktop_runtime_app(config, session_token=TOKEN)
        return self.enterContext(TestClient(app, base_url=BASE_URL))

    def write(self, root, name, content):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def request(self, method, route, expected=200, **kwargs):
        response = self.client.request(method, API + route, headers=AUTH, **kwargs)
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def run_migration(self, **options):
        return self.request("POST", "/run", json={"source_dir": str(self.source), **options})

    def wait_for_task(self, task_id, expected="succeeded"):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            overview = self.client.get("/api/v1/tasks", headers=AUTH).json()
            task = next(item for item in overview["tasks"] if item["id"] == task_id)
            if task["status"] != "running":
                self.assertEqual(task["status"], expected, task)
                return task
            time.sleep(0.02)
        self.fail(f"Migration task {task_id} did not finish")

    def test_completion_during_receipt_read_keeps_client_polling(self):
        running = {"id": "migration", "status": "running"}
        receipt = {"state": "in_progress"}

        def read_receipt(*args):
            snapshot = receipt.copy()
            receipt["state"] = "complete"
            return snapshot

        with patch("fuckclassroom.desktop_api._migration_receipt_summary", side_effect=read_receipt), patch(
            "fuckclassroom.desktop_api._active_migration",
            side_effect=lambda _: running if receipt["state"] == "in_progress" else None,
        ):
            first = self.request("GET", "/status")
            self.assertEqual(first["active_task"], running)
            last = self.request("GET", "/status")
            self.assertIsNone(last["active_task"])
            self.assertEqual(last["receipt"]["state"], "complete")

    def test_status_without_receipt_and_missing_rollback(self):
        self.assertEqual(self.request("GET", "/status"), {
            "has_receipt": False, "receipt_path": str(self.receipt), "receipt": None, "active_task": None,
            "target_root": str(self.target),
            "paths": {
                "data_dir": str(self.config.data_dir), "plugins_dir": str(self.config.plugins_dir),
                "models_dir": str(self.config.models_dir), "logs_dir": str(self.config.logs_dir),
                "uv_cache_dir": str(self.config.uv_cache_dir),
            },
        })
        self.request("POST", "/rollback", expected=404)

    def test_all_routes_require_the_host_token(self):
        plugin_dir = self.config.plugins_dir / "hello-desktop"
        example = Path(__file__).resolve().parents[1] / "examples" / "hello-desktop-plugin"
        shutil.copytree(example, plugin_dir)
        manifest = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
        manifest["entry"] = "plugin.py"
        (plugin_dir / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
        (plugin_dir / "plugin.py").write_text(
            "from fuckclassroom.core.plugins import PluginSpec\n"
            "def build_plugin():\n"
            "    return PluginSpec(id='hello-desktop', name='Hello Desktop')\n",
            encoding="utf-8",
        )
        with patch.dict("os.environ", {"FUCKCLASSROOM_PLUGINS": "core_ui,hello-desktop"}):
            self.client = self.start(self.config)
        view = self.client.post("/api/v1/host/plugins/hello-desktop/view", headers=AUTH)
        self.assertEqual(view.status_code, 200, view.text)
        scoped = {"Authorization": f"Bearer {view.json()['scoped_plugin_token']}", "Origin": BASE_URL}
        for method, route in (("GET", "/status"), ("POST", "/plan"), ("POST", "/run"), ("POST", "/rollback")):
            with self.subTest(route=route):
                self.assertEqual(self.client.request(method, API + route).status_code, 401)
                for headers in ({"Authorization": "Bearer wrong"}, {**AUTH, "Origin": BASE_URL}, scoped):
                    response = self.client.request(method, API + route, headers=headers)
                    self.assertEqual(response.status_code, 403, response.text)

    def test_plan_counts_conflicts_and_legacy_plugins_without_writing(self):
        self.write(self.source, "downloads/new.mp4", b"new")
        self.write(self.source, "downloads/same.mp4", b"same")
        self.write(self.source, "downloads/conflict.mp4", b"clash")
        self.write(self.source, "plugins/legacy/README", b"Legacy plugin")
        self.write(self.config.data_dir, "downloads/same.mp4", b"same")
        conflict = self.write(self.config.data_dir, "downloads/conflict.mp4", b"local")
        request = {"source_dir": str(self.source)}
        plan = self.request("POST", "/plan", json=request)
        self.assertEqual(plan["estimated_actions"], {"copy": 1, "skip": 1, "conflict": 1, "overwrite": 0})
        self.assertEqual(plan["file_count"], 3)
        self.assertEqual(plan["directory_count"], 2)
        self.assertEqual(plan["total_bytes"], 12)
        self.assertEqual(plan["conflicts"][0]["target"], "data/downloads/conflict.mp4")
        self.assertEqual(plan["skipped_legacy_plugins"], plan["plugin_notes"])
        self.assertEqual(plan["skipped_legacy_plugins"][0]["path"], "plugins/legacy")
        plan = self.request("POST", "/plan", json={**request, "overwrite": True})
        self.assertEqual(plan["conflicts"][0]["action"], "overwrite")
        self.assertEqual(conflict.read_bytes(), b"local")
        self.assertFalse((self.config.downloads_dir / "new.mp4").exists())
        self.assertFalse(self.receipt.exists())

    def test_plan_and_run_reject_invalid_or_overlapping_sources(self):
        self.config.data_dir.mkdir(parents=True, exist_ok=True)
        source_file = self.write(self.source, "file.txt", b"file")
        for route in ("/plan", "/run"):
            for path in ("", " \t", "x\0y", str(self.source / "missing"), str(source_file)):
                with self.subTest(route=route, source=path):
                    self.request("POST", route, expected=400, json={"source_dir": path})
            for path in (self.target, self.target.parent, self.config.data_dir):
                with self.subTest(route=route, source=path):
                    self.request("POST", route, expected=409, json={"source_dir": str(path)})
            self.request("POST", route, expected=400, json={"source_dir": str(self.source), "overwrite": "false"})

    def test_mutations_reject_a_mismatched_runtime_layout(self):
        self.client = self.start(replace(self.config, models_dir_override=self.config.data_dir / "models"))
        self.request("POST", "/plan", expected=409, json={"source_dir": str(self.source)})
        self.request("POST", "/run", expected=409, json={"source_dir": str(self.source)})
        self.request("POST", "/rollback", expected=409)
        self.assertEqual(self.request("GET", "/status")["paths"]["models_dir"], str(self.config.data_dir / "models"))

    def test_background_run_deduplicates_and_blocks_rollback(self):
        self.write(self.source, "downloads/clip.mp4", b"clip")
        entered, release = threading.Event(), threading.Event()
        migrate = DesktopDataMigrator.migrate

        def blocked(migrator):
            entered.set()
            if not release.wait(10):
                raise TimeoutError("Test did not release migration")
            return migrate(migrator)

        with patch.object(DesktopDataMigrator, "migrate", autospec=True, side_effect=blocked) as migration:
            started = self.run_migration()
            try:
                self.assertFalse(started["already_running"])
                self.assertTrue(entered.wait(5))
                task_id = started["task"]["id"]
                status = self.request("GET", "/status")
                self.assertEqual(status["active_task"]["id"], task_id)
                activities = self.client.get("/api/v1/tasks", headers=AUTH).json()["background_activities"]
                self.assertIn(task_id, {activity["id"] for activity in activities})
                duplicate = self.run_migration()
                self.assertTrue(duplicate["already_running"])
                self.assertEqual(duplicate["task"]["id"], task_id)
                self.request("POST", "/rollback", expected=409)
                self.assertEqual(migration.call_count, 1)
            finally:
                release.set()
                task = self.wait_for_task(started["task"]["id"])
        self.assertEqual(task["progress"], 100)
        self.assertTrue(any("已复制 1" in entry["message"] for entry in task["logs"]))
        self.assertIsNone(self.request("GET", "/status")["active_task"])

    def test_run_waits_for_a_rollback_already_mutating_files(self):
        self.write(self.source, "downloads/clip.mp4", b"clip")
        self.wait_for_task(self.run_migration()["task"]["id"])
        entered, release = threading.Event(), threading.Event()
        rollback = DesktopDataMigrator.rollback

        def blocked(receipt):
            entered.set()
            if not release.wait(10):
                raise TimeoutError("Test did not release rollback")
            return rollback(receipt)

        with ThreadPoolExecutor(max_workers=2) as executor:
            with patch.object(DesktopDataMigrator, "rollback", side_effect=blocked):
                previous = executor.submit(self.request, "POST", "/rollback")
                try:
                    self.assertTrue(entered.wait(5))
                    next_run = executor.submit(self.run_migration)
                    self.assertFalse(next_run.done())
                    self.assertIsNone(self.request("GET", "/status")["active_task"])
                    activities = self.client.get("/api/v1/tasks", headers=AUTH).json()["background_activities"]
                    self.assertIn("migration_rollback", {activity["kind"] for activity in activities})
                finally:
                    release.set()
                self.assertEqual(previous.result(timeout=5)["result"]["rolled_back_files"], 1)
                self.wait_for_task(next_run.result(timeout=5)["task"]["id"])

    def test_migration_waits_for_in_flight_settings_save(self):
        legacy = {"ai_model": "legacy-model", "ocr_cache_enabled": True}
        self.write(self.source, "settings.json", json.dumps(legacy).encode())
        self.write(self.config.data_dir, "settings.json", b'{"ai_model": "local-model"}')
        entered, release, preflight = threading.Event(), threading.Event(), threading.Event()
        load = SettingsStore.load
        plan = DesktopDataMigrator.plan

        def blocked_load(store):
            snapshot = load(store)
            if not entered.is_set():
                entered.set()
                if not release.wait(10):
                    raise TimeoutError("Test did not release the settings save")
            return snapshot

        def observed_plan(migrator):
            preflight.set()
            return plan(migrator)

        with (
            ThreadPoolExecutor(max_workers=2) as executor,
            patch.object(SettingsStore, "load", autospec=True, side_effect=blocked_load),
            patch.object(DesktopDataMigrator, "plan", autospec=True, side_effect=observed_plan),
        ):
            save = executor.submit(self.client.put, "/api/v1/settings", headers=AUTH,
                                   json={"ocr_cache_enabled": False})
            try:
                self.assertTrue(entered.wait(5))
                run = executor.submit(self.run_migration, overwrite=True)
                self.assertFalse(preflight.wait(0.25), "Migration started while settings were being saved")
            finally:
                release.set()
            self.assertEqual(save.result(timeout=5).status_code, 200)
            self.wait_for_task(run.result(timeout=5)["task"]["id"])
        self.assertEqual(json.loads((self.config.data_dir / "settings.json").read_bytes()), legacy)

    def test_plugin_list_preserves_migrated_state_and_runtime_reloads_after_each_change(self):
        with patch.dict("os.environ") as environment:
            environment.pop("FUCKCLASSROOM_PLUGINS")
            self.client = self.start(self.config)
            state = b'{"selected": ["core_ui", "incompatible_legacy", "future_demo", "ready_demo"]}\n'
            self.write(self.source, "plugin_state.json", state)
            for root, plugin_id, api_version in (
                (self.config.plugins_dir, "future_demo", PLUGIN_API_VERSION + 1),
                (self.source / "plugins", "ready_demo", PLUGIN_API_VERSION),
                (self.source / "plugins", "incompatible_legacy", PLUGIN_API_VERSION + 1),
            ):
                self.write(root / plugin_id, "plugin.json", json.dumps({
                    "id": plugin_id, "name": plugin_id, "version": "1.0.0", "entry": "plugin.py",
                    "api_version": api_version, "ui_modes": ["desktop"],
                }).encode())
                self.write(root / plugin_id, "plugin.py", (
                    "from fuckclassroom.core.plugins import PluginSpec\n"
                    "def build_plugin():\n"
                    f"    return PluginSpec(id={plugin_id!r}, name={plugin_id!r})\n"
                ).encode())
            generation_url = "/api/v1/health"
            before = self.client.get(generation_url, headers=AUTH).json()["runtime_generation"]
            self.wait_for_task(self.run_migration()["task"]["id"])
            plugins = self.client.get("/api/v1/plugins", headers=AUTH)
            self.assertEqual(plugins.status_code, 200, plugins.text)
            rows = {row["id"]: row for row in plugins.json()["status_rows"]}
            self.assertTrue(rows["ready_demo"]["current_enabled"])
            self.assertNotIn("incompatible_legacy", rows)
            self.assertFalse(rows["future_demo"]["desired_enabled"])
            self.assertEqual(self.client.get(generation_url, headers=AUTH).json()["runtime_generation"], before + 1)
            migrated = self.config.data_dir / "plugin_state.json"
            self.assertEqual(migrated.read_bytes(), state)
            self.request("POST", "/rollback")
            plugins = self.client.get("/api/v1/plugins", headers=AUTH)
            self.assertEqual(plugins.status_code, 200)
            self.assertNotIn("ready_demo", {row["id"] for row in plugins.json()["status_rows"]})
            self.assertEqual(self.client.get(generation_url, headers=AUTH).json()["runtime_generation"], before + 2)
            self.assertFalse(migrated.exists())

    def test_running_migration_rejects_task_cancellation_through_both_routes(self):
        from fuckclassroom import desktop_migration

        self.write(self.source, "settings.json", b'{"ai_model": "legacy-model"}')
        entered, release = threading.Event(), threading.Event()
        atomic_json = desktop_migration._atomic_json

        def blocked_commit(path, receipt):
            if receipt["state"] == "complete":
                entered.set()
                if not release.wait(10):
                    raise TimeoutError("Test did not release the migration commit")
            return atomic_json(path, receipt)

        with patch.object(desktop_migration, "_atomic_json", side_effect=blocked_commit):
            task_id = self.run_migration()["task"]["id"]
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(json.loads(self.receipt.read_bytes())["state"], "in_progress")
                for prefix in ("/api/v1/tasks", "/api/tasks"):
                    response = self.client.post(f"{prefix}/{task_id}/cancel", headers=AUTH)
                    self.assertEqual(response.status_code, 409, response.text)
                response = self.client.put("/api/v1/settings", headers=AUTH, json={"ai_model": "local"})
                self.assertEqual(response.status_code, 409, response.text)
            finally:
                release.set()
            self.wait_for_task(task_id)
        self.assertEqual(json.loads(self.receipt.read_bytes())["state"], "complete")

    def test_rollback_rejects_outside_and_unrelated_receipts(self):
        outside = self.write(self.target, RECEIPT_NAME, b"{}")
        for path in (str(outside), f"../{RECEIPT_NAME}", "different.json", "", "x\0y"):
            with self.subTest(path=path):
                self.request("POST", "/rollback", expected=400, json={"receipt_path": path})
        self.assertEqual(outside.read_bytes(), b"{}")

    def test_rollback_rejects_receipt_for_another_root(self):
        self.write(self.config.data_dir, RECEIPT_NAME, json.dumps({
            "version": 1, "source_root": str(self.source), "target_root": str(self.target.parent),
            "state": "complete", "files": [], "created_directories": [],
        }).encode())
        self.request("POST", "/rollback", expected=409)

    def test_real_roundtrip_restores_overwritten_files_and_removes_new_ones(self):
        old = self.write(self.config.data_dir, "downloads/clip.mp4", b"local")
        self.write(self.source, "downloads/clip.mp4", b"legacy")
        self.write(self.source, "models/model.bin", b"model")
        self.wait_for_task(self.run_migration(overwrite=True)["task"]["id"])
        model = self.config.models_dir / "model.bin"
        self.assertEqual(old.read_bytes(), b"legacy")
        self.assertEqual(model.read_bytes(), b"model")
        status = self.request("GET", "/status")
        self.assertTrue(status["has_receipt"])
        self.assertEqual(status["receipt"]["state"], "complete")
        self.assertEqual(status["receipt"]["file_count"], 2)
        self.assertEqual(self.request("POST", "/rollback"), {"ok": True, "result": {"rolled_back_files": 2}})
        self.assertEqual(old.read_bytes(), b"local")
        self.assertFalse(model.exists())
        self.assertEqual((self.source / "downloads" / "clip.mp4").read_bytes(), b"legacy")
        self.assertEqual(self.request("GET", "/status")["receipt"]["state"], "rolled_back")
        self.assertEqual(self.request("POST", "/rollback", json={"receipt_path": str(self.receipt)})["result"],
                         {"rolled_back_files": 0})

    def test_rolls_back_an_archived_receipt_relative_to_data(self):
        self.write(self.source, "first.txt", b"first")
        self.wait_for_task(self.run_migration()["task"]["id"])
        self.write(self.source, "second.txt", b"second")
        self.wait_for_task(self.run_migration()["task"]["id"])
        archive, = list(self.config.data_dir.glob(f"{BACKUP_PREFIX}*/previous-receipt.json"))
        self.request("POST", "/rollback")
        result = self.request("POST", "/rollback", json={
            "receipt_path": str(archive.relative_to(self.config.data_dir)),
        })
        self.assertEqual(result["result"]["rolled_back_files"], 1)
        self.assertFalse((self.config.data_dir / "first.txt").exists())


if __name__ == "__main__":
    unittest.main()

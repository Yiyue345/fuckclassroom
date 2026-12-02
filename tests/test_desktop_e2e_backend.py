"""Exercise the desktop API across the runtime, plugin, and media boundaries."""

from __future__ import annotations

import hashlib
import importlib
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
from starlette.routing import compile_path

from fuckclassroom.classroom import Course, CourseDetail, Lesson
from fuckclassroom.core.config import AppConfig
from fuckclassroom.core.plugins import PLUGIN_API_VERSION
from fuckclassroom.desktop_migration import DesktopDataMigrator, RECEIPT_NAME
from fuckclassroom.desktop_runtime import create_desktop_runtime_app
from fuckclassroom.plugins.registry_client import PluginRegistryClient
from scripts import desktop_benchmark as bench


ORIGIN = "http://127.0.0.1:18181"
HOST_TOKEN = "desktop-e2e-host"
HOST_HEADERS = {"Authorization": f"Bearer {HOST_TOKEN}", "Origin": "http://tauri.localhost"}
HOST = "/api/v1/host"
PLUGINS = "/api/v1/plugins"
ALPHA = "desktop_e2e"
BETA = "registry"
MEDIA = "/api/v1/media/sign"
SLOT = "classroom.lesson.actions"
VIDEO = bytes(range(64))

PLUGIN_SOURCE = """
import time
from pathlib import Path

from fastapi import APIRouter
from fuckclassroom.core.plugins import PluginSpec

def configure(ctx):
    def echo(call, params):
        return {"caller": call.plugin_id, "params": params}
    ctx.services.get("plugin_rpc").register(PLUGIN_ID + ".echo", echo)

def routes(ctx):
    router = APIRouter(prefix="/api/v1/plugins/" + PLUGIN_ID)

    @router.get("/info")
    async def info():
        return {"id": PLUGIN_ID}

    @router.post("/work")
    async def work():
        def worker(progress):
            deadline = time.monotonic() + 10
            release = Path(__file__).with_name("release-task")
            while not release.is_file():
                progress.raise_if_cancelled()
                if time.monotonic() >= deadline:
                    raise TimeoutError("Test did not release the task")
                time.sleep(.01)
            progress(100, "Finished")
        return {"task_id": ctx.services.get("task_manager").start("Plugin work", worker).id}

    return router

def build_plugin():
    return PluginSpec(id=PLUGIN_ID, name=PLUGIN_ID, route_factory=routes, service_factory=configure)
"""


def write_file(path: Path, content: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def write_plugin(directory: Path, plugin_id: str, *, requires=(), source=PLUGIN_SOURCE) -> Path:
    root = directory / plugin_id
    manifest = {
        "id": plugin_id, "name": plugin_id, "version": "1.0.0", "api_version": PLUGIN_API_VERSION,
        "requires": list(requires), "entry": "plugin.py", "ui": {
            "api_version": 1, "page": {"entry": "ui/index.html", "media_capabilities": ["video"]},
            "micro_slots": [{"id": "echo", "slot": SLOT, "label": "Echo", "rpc_method": plugin_id + ".echo"}],
        },
    }
    write_file(root / "plugin.json", json.dumps(manifest).encode())
    write_file(root / "plugin.py", (f"PLUGIN_ID = {plugin_id!r}\n" + source).encode())
    write_file(root / "ui/index.html", f"<title>{plugin_id}</title>".encode())
    return root


def child_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Origin": ORIGIN}


class DesktopBackendE2ETests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "FUCKCLASSROOM_PLUGINS": f"core_ui,{ALPHA},{BETA}", "FC_CLIENT_MODE": "", "FC_SESSION_TOKEN": "",
        }))

    def runtime(self, config=None):
        app = create_desktop_runtime_app(config, session_token=HOST_TOKEN)
        return self.enterContext(TestClient(app, base_url=ORIGIN, follow_redirects=False))

    def local_runtime(self):
        config = AppConfig(data_dir=self.root / "data", plugins_dir_override=self.root / "plugins")
        plugin = write_plugin(config.plugins_dir, ALPHA)
        write_plugin(config.plugins_dir, BETA)
        write_file(config.downloads_dir / "course/clip.mp4", VIDEO)
        return self.runtime(config), plugin

    def open_view(self, client, plugin_id):
        view = client.post(f"{HOST}/plugins/{plugin_id}/view", headers=HOST_HEADERS)
        self.assertEqual(view.status_code, 200, view.text)
        payload = view.json()
        url = urlsplit(payload["plugin_ui_url"])
        self.assertEqual(f"{url.scheme}://{url.netloc}", ORIGIN)
        self.assertEqual(client.get(url.path).text, f"<title>{plugin_id}</title>")
        ticket, = parse_qs(url.fragment)["child"]
        self.assertEqual(ticket, payload["view_id"])
        return ticket, payload["runtime_generation"]

    def await_value(self, read, predicate):
        deadline = time.monotonic() + 5
        while True:
            value = read()
            if predicate(value):
                return value
            if time.monotonic() >= deadline:
                self.fail(f"Timed out waiting for runtime state: {value!r}")
            time.sleep(.02)

    def assert_range(self, client, url, start, end, range_header):
        response = client.get(url, headers={"Range": range_header})
        self.assertEqual(response.status_code, 206, response.text)
        self.assertEqual(response.headers["Content-Range"], f"bytes {start}-{end}/{len(VIDEO)}")
        self.assertEqual(response.headers["Accept-Ranges"], "bytes")
        self.assertEqual(response.headers["Content-Length"], str(end - start + 1))
        self.assertEqual(response.content, VIDEO[start:end + 1])

    def test_child_routes_rpc_native_media_and_running_task_across_reload(self):
        client, plugin = self.local_runtime()
        ticket, generation = self.open_view(client, ALPHA)
        bridge_path = f"/desktop-bridge/plugins/{ALPHA}"
        theme = {"theme": "dark", "tokens": {"--fc-bg": "#141414"}}
        configured = client.put(f"{HOST}/plugins/{ALPHA}/views/{ticket}", headers=HOST_HEADERS, json=theme)
        self.assertEqual(configured.status_code, 204, configured.text)
        bridge = client.get(bridge_path, headers=child_headers(ticket))
        self.assertEqual(bridge.status_code, 200, bridge.text)
        token = bridge.json()["scopedToken"]
        self.assertNotIn(token, {ticket, HOST_TOKEN})
        self.assertEqual(bridge.json(), {
            **theme, "pluginId": ALPHA, "runtimeGeneration": generation, "scopedToken": token,
        })
        scoped = child_headers(token)
        plugin_api = f"{PLUGINS}/{ALPHA}"
        self.assertEqual(client.get(plugin_api + "/info", headers=scoped).json(), {"id": ALPHA})

        method = ALPHA + ".echo"
        params = {"lesson": 12}
        result = {"caller": ALPHA, "params": params}
        rpc = client.post(plugin_api + "/_rpc", headers=scoped, json={"method": method, "params": params})
        self.assertEqual(rpc.status_code, 200, rpc.text)
        self.assertEqual(rpc.json(), {"ok": True, "result": result})
        self.assertEqual(client.get(f"{PLUGINS}/{BETA}/info", headers=scoped).status_code, 403)
        self.assertEqual(client.post(f"{PLUGINS}/{BETA}/_rpc", headers=scoped,
                                     json={"method": method}).status_code, 403)

        options = {"root": "downloads", "path": "course/clip.mp4", "purpose": "video", "ttl_seconds": 60}
        signed = client.post(MEDIA, headers=scoped, json=options)
        self.assertEqual(signed.status_code, 200, signed.text)
        media = signed.json()
        self.assertEqual(media["url"], f"/api/v1/media/stream/{media['token']}")
        self.assertEqual((media["content_type"], media["size"], media["purpose"]), ("video/mp4", 64, "video"))
        self.assertGreater(media["expires_at"], time.time())
        self.assert_range(client, media["url"], 3, 9, "bytes=3-9")
        self.assert_range(client, media["url"], 56, 63, "bytes=-8")

        extensions = client.get(f"{HOST}/ui-extensions", headers=HOST_HEADERS).json()
        self.assertIn({"id": "echo", "slot": SLOT, "label": "Echo", "rpc_method": method, "plugin_id": ALPHA},
                      extensions["micro_slots"][SLOT])
        invoke = f"{HOST}/plugins/{ALPHA}/micro-slots/echo/invoke"
        self.assertEqual(client.post(invoke, headers=scoped, json={"params": params}).status_code, 403)
        self.assertEqual(client.post(invoke, headers=HOST_HEADERS, json={"params": params}).json(), {
            "ok": True, "plugin_id": ALPHA, "slot_id": "echo", "method": method, "result": result,
        })

        started = client.post(plugin_api + "/work", headers=scoped)
        self.assertEqual(started.status_code, 200, started.text)
        task_id = started.json()["task_id"]

        def task_status():
            tasks = client.get("/api/v1/tasks", headers=HOST_HEADERS).json()["tasks"]
            return next(task["status"] for task in tasks if task["id"] == task_id)

        try:
            self.assertEqual(task_status(), "running")
            self.assertEqual(client.post("/api/v1/runtime/reload", headers=HOST_HEADERS).status_code, 200)
            runtime = self.await_value(
                lambda: client.get("/api/v1/runtime/info", headers=HOST_HEADERS).json(),
                lambda info: info["runtime_generation"] > generation and not info["reloading"],
            )
            self.assertEqual(runtime["last_reload_error"], "")
            self.assertEqual(client.get(bridge_path, headers=child_headers(ticket)).status_code, 403)
            self.assertEqual(client.get(plugin_api + "/info", headers=scoped).status_code, 403)
            self.assertEqual(client.post(MEDIA, headers=scoped, json=options).status_code, 403)
            self.assert_range(client, media["url"], 24, 31, "bytes=24-31")
            self.assertEqual(task_status(), "running")
            new_ticket, new_generation = self.open_view(client, ALPHA)
            self.assertNotEqual(new_ticket, ticket)
            self.assertEqual(new_generation, runtime["runtime_generation"])
            renewed = client.get(bridge_path, headers=child_headers(new_ticket)).json()["scopedToken"]
            self.assertNotEqual(renewed, token)
            self.assertEqual(client.get(plugin_api + "/info", headers=child_headers(renewed)).status_code, 200)
        finally:
            (plugin / "release-task").touch()
        self.await_value(task_status, lambda status: status == "succeeded")

    def test_scoped_credentials_are_rejected_at_every_plugin_management_endpoint(self):
        client, _ = self.local_runtime()
        for plugin_id in (ALPHA, BETA):
            ticket, _ = self.open_view(client, plugin_id)
            bridge = client.get(f"/desktop-bridge/plugins/{plugin_id}", headers=child_headers(ticket))
            scoped = child_headers(bridge.json()["scopedToken"])
            self.assertEqual(client.get(f"{PLUGINS}/{plugin_id}/info", headers=scoped).status_code, 200)
            for method, path in (
                ("GET", PLUGINS),
                ("POST", f"{PLUGINS}/{plugin_id}/enabled"),
                ("POST", f"{PLUGINS}/{plugin_id}/enabled/"),
                ("POST", f"{PLUGINS}/{plugin_id}/dependencies/install"),
                ("DELETE", f"{PLUGINS}/{plugin_id}"),
                ("GET", f"{PLUGINS}/registry"),
                ("POST", f"{PLUGINS}/registry/preferences"),
                ("POST", f"{PLUGINS}/registry/install"),
                ("GET", "/api/v1/tasks"),
                ("GET", "/api/v1/settings"),
                ("POST", "/api/v1/runtime/reload"),
                ("POST", f"{HOST}/plugins/{plugin_id}/view"),
            ):
                with self.subTest(plugin=plugin_id, method=method, path=path):
                    response = client.request(method, path, headers=scoped)
                    self.assertEqual(response.status_code, 403, response.text)

    def test_registry_catalog_uses_desktop_compatibility_without_sidecar_environment(self):
        client, _ = self.local_runtime()
        base = "https://registry.example/api/v1/"
        records = {
            "registry.json": {"schema_version": 1, "index": "index.json"},
            "index.json": {"schema_version": 1, "plugins": [{"id": "desktop_only", "detail": "detail.json"}]},
            "detail.json": {"id": "desktop_only", "versions": [
                {"version": "1.0.0", "channel": "stable", "detail": "version.json"},
            ]},
            "version.json": {"plugin_id": "desktop_only", "version": "1.0.0", "channel": "stable", "runtime": {
                "api_version": PLUGIN_API_VERSION, "ui_api_version": 1, "ui_modes": ["desktop"],
            }},
        }
        with (
            patch.dict(os.environ, {"FUCKCLASSROOM_PLUGIN_REGISTRY_URL": base + "registry.json"}),
            patch.object(PluginRegistryClient, "_fetch_json",
                         side_effect={base + key: value for key, value in records.items()}.__getitem__),
        ):
            catalog = client.get(f"{PLUGINS}/registry", headers=HOST_HEADERS)
        self.assertEqual(catalog.status_code, 200, catalog.text)
        row, = catalog.json()["plugins"]
        self.assertEqual((row["action"], row["target_version"], row["ui_support"]), ("install", "1.0.0", "desktop"))

    def test_official_business_routes_are_registered_without_host_path_collisions(self):
        plugins = ("classroom", "processing", "transcription", "ocr", "ai_summary",
                   "attendance", "course_selection", "lab_selection")
        config = AppConfig(data_dir=self.root / "data", plugins_dir_override=self.root / "plugins")
        for plugin_id in plugins:
            module = importlib.import_module(f"fuckclassroom.plugins.{plugin_id}.plugin")
            write_plugin(config.plugins_dir, plugin_id, requires=module.build_plugin().requires, source=f"""
from dataclasses import replace
from {module.__name__} import build_plugin as build_business_plugin

def build_plugin():
    plugin = build_business_plugin()
    return plugin if plugin.id == "ocr" else replace(plugin, startup=None, shutdown=None)
""")
        self.enterContext(patch.dict(os.environ, {
            "FUCKCLASSROOM_PLUGINS": ",".join(("core_ui", *plugins)), "FUCKCLASSROOM_HY2_ENABLED": "0",
        }))
        course = Course("course-1", "Course", "", "", "", "", "", "")
        lesson = Lesson("lesson-1", "Lesson", "", "", "", 120, "", [])
        self.enterContext(patch(
            "fuckclassroom.plugins.classroom.services.ClassroomClientProcessProxy.get_course_detail",
            return_value=CourseDetail(course, [lesson]),
        ))
        client = self.runtime(config)
        spec = client.get("/openapi.json", headers=HOST_HEADERS)
        self.assertEqual(spec.status_code, 200, spec.text)
        paths = {path for path in spec.json()["paths"] if path.startswith(PLUGINS + "/")}
        self.assertEqual({path.split("/")[4] for path in paths}, set(plugins))
        for path in sorted(paths):
            with self.subTest(path=path):
                plugin_id = path.split("/")[4]
                pattern, _, _ = compile_path(path)
                for reserved in (
                    "", "/enabled", "/dependencies/install", "/_rpc",
                ):
                    self.assertIsNone(pattern.fullmatch(f"{PLUGINS}/{plugin_id}{reserved}"))
                for reserved in ("", "/preferences", "/install"):
                    self.assertIsNone(pattern.fullmatch(f"{PLUGINS}/registry{reserved}"))

        for plugin_id, suffix in (
            ("classroom", "downloads"), ("processing", "courses/course-1/lessons/lesson-1/outputs"),
            ("transcription", "status"), ("ocr", "status"),
            ("ai_summary", "status"), ("attendance", "status"), ("course_selection", "hy2/status"),
            ("lab_selection", "status"),
        ):
            with self.subTest(plugin=plugin_id):
                ticket, _ = self.open_view(client, plugin_id)
                bridge = client.get(f"/desktop-bridge/plugins/{plugin_id}", headers=child_headers(ticket))
                self.assertEqual(bridge.status_code, 200, bridge.text)
                headers = child_headers(bridge.json()["scopedToken"])
                response = client.get(f"{PLUGINS}/{plugin_id}/{suffix}", headers=headers)
                self.assertEqual(response.status_code, 200, response.text)
                if plugin_id == "processing":
                    self.assertEqual(response.json()["lesson_id"], lesson.id)
                if plugin_id == "ocr":
                    rpc = client.post(f"{PLUGINS}/ocr/_rpc", headers=headers, json={"method": "ocr.status"})
                    self.assertEqual(rpc.status_code, 200, rpc.text)
                    self.assertEqual(rpc.json()["result"], response.json())

    def test_migrated_plugin_and_media_load_then_rollback_restores_destination(self):
        legacy, managed = self.root / "legacy", self.root / "managed"
        write_plugin(legacy / "plugins", ALPHA)
        old_settings = b'{"theme":"dark"}'
        new_settings = b'{"theme":"light"}'
        write_file(legacy / "settings.json", old_settings)
        write_file(legacy / "downloads/course/clip.mp4", VIDEO)
        target = write_file(managed / "data/settings.json", new_settings)
        migrator = DesktopDataMigrator(legacy, managed, overwrite=True)
        plan = migrator.plan()
        self.assertEqual(plan.file_count, 5)
        self.assertEqual(target.read_bytes(), new_settings)
        self.assertFalse((managed / "plugins").exists())
        migrator.migrate()
        receipt_path = managed / "data" / RECEIPT_NAME
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        self.assertEqual(receipt["state"], "complete")
        self.assertEqual(len(receipt["files"]), plan.file_count)
        for entry in receipt["files"]:
            source = (legacy / entry["source"]).read_bytes()
            destination = (managed / entry["target"]).read_bytes()
            with self.subTest(file=entry["target"]):
                self.assertEqual(destination, source)
                self.assertEqual(entry["sha256"], hashlib.sha256(source).hexdigest())
        self.assertEqual(target.read_bytes(), old_settings)

        with patch.dict(os.environ, {
            "FUCKCLASSROOM_PLUGINS": f"core_ui,{ALPHA}", "FC_DATA_DIR": str(managed / "data"),
            "FC_PLUGINS_DIR": str(managed / "plugins"), "FC_MODELS_DIR": str(managed / "models"),
            "FC_LOGS_DIR": str(managed / "logs"), "FC_UV_CACHE_DIR": str(managed / "cache/uv"),
        }):
            app = create_desktop_runtime_app(session_token=HOST_TOKEN)
            with TestClient(app, base_url=ORIGIN) as client:
                self.open_view(client, ALPHA)
                signed = client.post(MEDIA, headers=HOST_HEADERS, json={
                    "root": "downloads", "path": "course/clip.mp4", "purpose": "video",
                })
                self.assertEqual(signed.status_code, 200, signed.text)
                self.assert_range(client, signed.json()["url"], 0, 7, "bytes=0-7")

        self.assertEqual(migrator.rollback(receipt_path), plan.file_count)
        self.assertEqual(target.read_bytes(), new_settings)
        self.assertFalse((managed / "plugins" / ALPHA / "plugin.json").exists())
        self.assertFalse((managed / "data/downloads/course/clip.mp4").exists())
        self.assertEqual((legacy / "downloads/course/clip.mp4").read_bytes(), VIDEO)
        self.assertEqual((legacy / "settings.json").read_bytes(), old_settings)


class DesktopBenchmarkE2ETests(unittest.TestCase):
    def test_headless_sidecar_cli_produces_baseline_comparison_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            json_path, markdown_path = root / "bench.json", root / "bench.md"
            result = subprocess.run([
                sys.executable, "-B", str(bench.PROJECT_ROOT / "scripts/desktop_benchmark.py"),
                "--mode", "sidecar", "--iterations", "2", "--settle-seconds", ".1",
                "--idle-seconds", ".15", "--startup-timeout", "30",
                "--json-out", str(json_path), "--markdown-out", str(markdown_path),
            ], cwd=root, capture_output=True, text=True, timeout=45)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((result.stdout, result.stderr), ("", ""))
            report = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(report["mode"], "sidecar")
            self.assertEqual(report["gate_scope"], "partial measurement")
            self.assertGreaterEqual(report["idle_cpu_percent"], 0)
            self.assertEqual(set(report["route_latency_ms"]), set(bench.ROUTES))
            self.assertIn("Host Bridge", report["event_scope"])
            for timing in [*report["route_latency_ms"].values(), report["event_delivery_ms"]]:
                self.assertTrue(0 <= timing["p50"] <= timing["p95"] <= timing["max"] < math.inf, timing)
            self.assertEqual(report["baseline"]["cold_start_ms"], 650.32)
            for metric in ("cold_start_ms", "idle_working_set_mib", "idle_cpu_percent"):
                self.assertAlmostEqual(report["delta_percent"][metric],
                                       100 * (report[metric] / report["baseline"][metric] - 1))
            self.assertGreater(report["cold_start_ms"], 0)
            self.assertGreater(report["idle_working_set_mib"], 0)
            self.assertEqual(set(report["gates"]), {
                "cold_start", "idle_working_set", "idle_cpu", "api_route_switch", "event_delivery",
            })
            self.assertIn(report["overall"], {"PASS", "WARN", "FAIL"})
            processes = report["idle_memory_tree"]["processes"]
            pid = report["root_pid"]
            self.assertIn(pid, {process["pid"] for process in processes})
            self.assertEqual(report["idle_memory_tree"]["working_set_bytes"],
                             sum(process["working_set_bytes"] for process in processes))
            self.assertIn("0.3.0 performance benchmark", markdown_path.read_text(encoding="utf-8"))
            if os.name == "nt":
                with self.assertRaisesRegex(RuntimeError, "root process exited"):
                    bench.LiveTree(pid).sample()
            elif sys.platform.startswith("linux"):
                self.assertFalse(Path(f"/proc/{pid}").exists())

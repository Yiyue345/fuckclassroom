from __future__ import annotations

import asyncio
import json
import os
import queue
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient

from fuckclassroom import __version__
from fuckclassroom.core.config import PROJECT_ROOT, AppConfig
from fuckclassroom.core.tasks import TaskManager
from fuckclassroom.desktop_runtime import HostBridgePublisher, create_desktop_runtime_app
from fuckclassroom.web.app import create_app
from fuckclassroom.web.reloadable import ReloadableApplication


BASE_URL = "http://127.0.0.1:18181"
DESKTOP_ORIGIN = "http://tauri.localhost"
SESSION_TOKEN = "test-session-token"
BRIDGE_TOKEN = "test-bridge-token"
AUTH_HEADERS = {"Authorization": f"Bearer {SESSION_TOKEN}", "Origin": DESKTOP_ORIGIN}
SUMMARY_FIELDS = {
    "title", "status", "progress", "message", "detail_progress", "detail_message",
    "result_url", "error", "cancel_requested", "created_at", "updated_at",
    "auto_open_result", "notify",
}


class DesktopConfigTest(unittest.TestCase):
    def test_environment_paths_and_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = {
                "FC_DATA_DIR": root / "data",
                "FC_PLUGINS_DIR": root / "plugins",
                "FC_MODELS_DIR": root / "models",
                "FC_LOGS_DIR": root / "logs",
                "FC_UV_CACHE_DIR": root / "uv-cache",
                "FUCKCLASSROOM_DATA_DIR": root / "legacy",
            }
            with patch.dict(os.environ, {key: str(value) for key, value in paths.items()}, clear=True):
                config = AppConfig.from_env()
                self.assertEqual(config.data_dir, paths["FC_DATA_DIR"])
                self.assertEqual(config.plugins_dir, paths["FC_PLUGINS_DIR"])
                self.assertEqual(config.models_dir, paths["FC_MODELS_DIR"])
                self.assertEqual(config.logs_dir, paths["FC_LOGS_DIR"])
                self.assertEqual(config.uv_cache_dir, paths["FC_UV_CACHE_DIR"])
                self.assertEqual(config.asr_models_dir, paths["FC_MODELS_DIR"] / "faster-whisper")
                self.assertEqual(AppConfig().data_dir, PROJECT_ROOT / "data")

            with patch.dict(os.environ, {
                "FC_DATA_DIR": "",
                "FUCKCLASSROOM_DATA_DIR": str(paths["FUCKCLASSROOM_DATA_DIR"]),
                "FC_PLUGINS_DIR": "",
                "FC_MODELS_DIR": "",
                "FC_LOGS_DIR": "",
                "FC_UV_CACHE_DIR": "",
            }, clear=True):
                config = AppConfig.from_env()
                self.assertEqual(config.data_dir, paths["FUCKCLASSROOM_DATA_DIR"])
                self.assertEqual(config.plugins_dir, config.data_dir / "plugins")
                self.assertEqual(config.models_dir, config.data_dir / "models")
                self.assertEqual(config.logs_dir, config.data_dir / "logs")
                self.assertEqual(config.uv_cache_dir, config.data_dir / "cache" / "uv")

            with patch.dict(os.environ, clear=True):
                self.assertEqual(AppConfig.from_env(), AppConfig())

    def test_headless_app_starts_without_static_or_templates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = AppConfig(data_dir=root / "data", plugins_dir_override=root / "plugins")
            with (
                patch("fuckclassroom.web.app.PROJECT_ROOT", root),
                patch("fuckclassroom.core.plugins.PluginRegistry.template_directories",
                      return_value=[str(root / "templates")]),
            ):
                app = create_app(config, enabled_plugins=("core_ui",), headless=True)
                self.assertEqual(app.state.plugin_manager.plugin_dir, config.plugins_dir)
                self.assertFalse(any(route.path == "/static" for route in app.routes))
                with TestClient(app) as client:
                    self.assertEqual(client.get("/api/tasks/unknown").status_code, 404)

    def test_bridge_rejects_non_loopback_endpoints(self):
        for url in (
            "https://127.0.0.1:5000/events", "http://localhost:5000/events",
            "http://127.0.0.1/events", "http://127.0.0.1:5000",
            "http://127.0.0.1:0/events", "http://user@127.0.0.1:5000/events",
            "http://127.0.0.1:5000/events#fragment", "http://127.0.0.1:70000/events",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                HostBridgePublisher("test", url, BRIDGE_TOKEN)


class ReloadGenerationTest(unittest.TestCase):
    def test_plugin_update_increments_generation_and_notifies(self):
        def factory(_reload_callback, _reload_status):
            app = FastAPI()
            app.state.plugin_registry = SimpleNamespace(plugin_ids=("demo",))
            app.state.plugin_manager = SimpleNamespace(desired_enabled=lambda: {"demo"})
            return app

        with tempfile.TemporaryDirectory() as directory:
            plugin_dir = Path(directory)
            (plugin_dir / "demo").mkdir()
            notifications = []
            shell = ReloadableApplication(
                factory, plugin_dir=plugin_dir,
                on_reloaded=lambda generation, error: notifications.append((generation, error)),
            )
            with TestClient(shell):
                self.assertEqual(shell.runtime_generation, 1)
                self.assertEqual(shell.update_plugin_from_worker("demo", lambda: "updated"), "updated")
                self.assertEqual(shell.runtime_generation, 2)
                self.assertEqual(notifications, [(2, "")])
                self.assertFalse(shell.runtime_summary()["reloading"])


class TaskObserverTest(unittest.TestCase):
    def test_external_events_are_ordered_and_listener_failures_are_isolated(self):
        manager = TaskManager()
        events = []

        def observe(event):
            # Exercise reentrant reads from inside each callback.
            self.assertIsNotNone(manager.as_dict(event["task_id"]))
            events.append(event)

        def broken_listener(_event):
            raise RuntimeError("listener failed")

        unsubscribe_broken = manager.add_listener(broken_listener)
        unsubscribe = manager.add_listener(observe)
        with self.assertLogs("fuckclassroom.tasks", level="ERROR"):
            state = manager.create_external("External task")
        unsubscribe_broken()

        manager.update_external(state.id, progress=20, message="Working")
        manager.log_external(state.id, "Explicit log")
        manager.log_external(state.id, "Explicit log")
        manager.cancel(state.id)
        manager.cancel(state.id)
        manager.cancel_external(state.id)
        unsubscribe()
        another = manager.create_external("Another task")
        manager.complete_external(another.id)

        self.assertEqual([event["type"] for event in events], [
            "task.created", "task.log", "task.progress", "task.log", "task.progress",
            "task.log", "task.cancelled",
        ])
        self.assertSetEqual(set(events[0]["payload"]), SUMMARY_FIELDS)
        self.assertFalse(events[0]["payload"]["notify"])
        self.assertTrue(events[4]["payload"]["cancel_requested"])
        self.assertEqual(events[-1]["payload"]["status"], "cancelled")


class _BridgeHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        event = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.received.put((self.path, self.headers.get("X-FC-Host-Bridge-Token"), event))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_args):
        pass


class DesktopRuntimeTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = AppConfig(
            data_dir=root / "data",
            plugins_dir_override=root / "plugins",
            models_dir_override=root / "models",
            logs_dir_override=root / "logs",
            uv_cache_dir_override=root / "uv-cache",
        )
        self.enterContext(patch.dict(os.environ, {
            "FUCKCLASSROOM_PLUGINS": "core_ui",
            "FC_UV_BIN": "",
            "FC_INSTALLER_MODE": "",
        }))
        self.bridge = ThreadingHTTPServer(("127.0.0.1", 0), _BridgeHandler)
        self.bridge.received = queue.Queue()
        self.addCleanup(self.bridge.server_close)
        thread = threading.Thread(target=self.bridge.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.bridge.shutdown)
        self.events = []
        self.session_id = None

    def client(self):
        self.app = create_desktop_runtime_app(
            self.config,
            session_token=SESSION_TOKEN,
            host_bridge_url=f"http://127.0.0.1:{self.bridge.server_port}/events",
            host_bridge_token=BRIDGE_TOKEN,
        )
        client = self.enterContext(TestClient(self.app, base_url=BASE_URL))
        response = client.get("/api/v1/health", headers=AUTH_HEADERS)
        self.assertEqual(response.status_code, 200)
        self.session_id = response.json()["session_id"]
        return client

    def wait_for_event(self, event_type, task_id=None):
        timeout_at = time.monotonic() + 5
        while True:
            try:
                path, token, event = self.bridge.received.get(timeout=max(0, timeout_at - time.monotonic()))
            except queue.Empty:
                self.fail(f"Timed out waiting for {event_type}. Received {[e['type'] for e in self.events]}")
            self.assertEqual(path, "/events")
            self.assertEqual(token, BRIDGE_TOKEN)
            self.assertSetEqual(set(event), {
                "schema_version", "session_id", "sequence", "source", "runtime_generation",
                "type", "task_id", "timestamp", "payload",
            })
            self.assertEqual(event["schema_version"], 1)
            self.assertEqual(event["session_id"], self.session_id)
            self.assertIsInstance(event["sequence"], int)
            self.assertGreater(event["sequence"], self.events[-1]["sequence"] if self.events else 0)
            self.assertIsInstance(event["runtime_generation"], int)
            self.assertIsInstance(event["payload"], dict)
            self.assertTrue(event["timestamp"].endswith("Z"))
            self.assertEqual(datetime.fromisoformat(event["timestamp"]).utcoffset(), timedelta(0))
            if event["type"].startswith("task."):
                self.assertEqual(event["source"], "task_manager")
                self.assertEqual(UUID(event["task_id"]).version, 4)
            else:
                self.assertEqual(event["source"], "plugin_runtime")
                self.assertIsNone(event["task_id"])
            self.events.append(event)
            if event["type"] == event_type and event["task_id"] == task_id:
                return event

    def test_auth_origin_host_preflight_and_forwarded_routes(self):
        client = self.client()
        health = "/api/v1/health"
        for headers, status in (
            ({}, 401),
            ({"Authorization": "Bearer incorrect", "Origin": DESKTOP_ORIGIN}, 403),
            ({**AUTH_HEADERS, "Origin": "https://example.invalid"}, 403),
            ({**AUTH_HEADERS, "Host": "localhost:18181"}, 400),
            (AUTH_HEADERS, 200),
            ({**AUTH_HEADERS, "Host": "127.0.0.1"}, 200),
        ):
            with self.subTest(headers=headers):
                response = client.get(health, headers=headers)
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(client.get(health, headers=AUTH_HEADERS).headers["access-control-allow-origin"], DESKTOP_ORIGIN)

        preflight = {
            "Origin": DESKTOP_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization, Content-Type, Range",
        }
        response = client.options("/api/v1/runtime/reload", headers=preflight)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["access-control-allow-origin"], DESKTOP_ORIGIN)
        self.assertEqual(
            {method.strip() for method in response.headers["access-control-allow-methods"].split(",")},
            {"GET", "HEAD", "POST", "PUT", "DELETE"},
        )
        for header in ("authorization", "content-type", "range"):
            self.assertIn(header, response.headers["access-control-allow-headers"].lower())
        self.assertEqual(client.options(health, headers={**preflight, "Origin": "null"}).status_code, 403)
        self.assertEqual(client.options(health, headers={**preflight, "Access-Control-Request-Method": "PATCH"}).status_code, 400)

        forwarded_route = "/api/tasks/unknown"
        self.assertEqual(client.get(forwarded_route).status_code, 401)
        self.assertEqual(client.get(forwarded_route, headers=AUTH_HEADERS).status_code, 404)

    def test_media_stream_is_the_only_public_media_route_and_keeps_host_origin_checks(self):
        client = self.client()
        self.config.downloads_dir.mkdir(parents=True, exist_ok=True)
        (self.config.downloads_dir / "sample.mp4").write_bytes(b"desktop media")
        sign_path = "/api/v1/media/sign"
        body = {"root": "downloads", "path": "sample.mp4", "purpose": "video"}
        self.assertEqual(client.post(sign_path, json=body).status_code, 401)
        self.assertEqual(client.post(sign_path, headers={**AUTH_HEADERS, "Origin": "null"}, json=body).status_code, 403)
        signed = client.post(sign_path, headers=AUTH_HEADERS, json=body)
        self.assertEqual(signed.status_code, 200, signed.text)
        url = signed.json()["url"]

        for method in ("POST", "PUT", "DELETE"):
            self.assertEqual(client.request(method, url).status_code, 401)
        for path in (sign_path, "/api/v1/media/stream", url.replace("/stream/", "/stream-extra/")):
            self.assertEqual(client.get(path).status_code, 401)
        self.assertEqual(client.get(url + "/extra").status_code, 404)
        self.assertEqual(client.get(url, headers={"Origin": "https://example.invalid"}).status_code, 403)

        async def request_without_host():
            messages = asyncio.Queue()
            await self.app({"type": "http", "method": "GET", "path": url, "headers": []}, messages.get, messages.put)
            return messages.get_nowait()["status"]

        self.assertEqual(asyncio.run(request_without_host()), 400)

        response = client.get(url, headers={"Origin": DESKTOP_ORIGIN, "Range": "bytes=0-2"})
        self.assertEqual((response.status_code, response.content), (206, b"des"))
        self.assertEqual(response.headers["access-control-allow-origin"], DESKTOP_ORIGIN)
        self.assertIn("Content-Range", response.headers["access-control-expose-headers"])
        self.assertEqual(client.options(url, headers={
            "Origin": DESKTOP_ORIGIN, "Access-Control-Request-Method": "HEAD", "Access-Control-Request-Headers": "Range",
        }).status_code, 200)

        self.assertEqual(client.post("/api/v1/runtime/reload", headers=AUTH_HEADERS).status_code, 200)
        self.assertEqual(self.wait_for_event("runtime.reloaded")["runtime_generation"], 2)
        self.assertEqual(client.get(url).content, b"desktop media")

    def test_reload_drains_rpc_calls_while_media_streaming_continues(self):
        rpc_entered = threading.Event()
        release_rpc = threading.Event()
        stream_entered = threading.Event()
        release_stream = threading.Event()

        def build_app(*args, **kwargs):
            app = create_app(*args, **kwargs)

            async def wait_rpc(_context, _params):
                rpc_entered.set()
                return await asyncio.to_thread(release_rpc.wait, 10)

            app.state.plugin_rpc.register("core_ui.wait", wait_rpc)
            return app

        self.enterContext(patch("fuckclassroom.web.reloadable.create_app", side_effect=build_app))
        client = self.client()
        self.config.cache_dir.mkdir(parents=True, exist_ok=True)
        (self.config.cache_dir / "clip.mp4").write_bytes(b"clip")
        response = client.post("/api/v1/media/sign", headers=AUTH_HEADERS, json={
            "root": "cache", "path": "clip.mp4", "purpose": "video",
        })
        url = response.json()["url"]

        async def hold_stream():
            messages = asyncio.Queue()

            async def send(message):
                if message.get("more_body"):
                    stream_entered.set()
                    await asyncio.to_thread(release_stream.wait, 10)

            await self.app({
                "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}, "http_version": "1.1",
                "scheme": "http", "method": "GET", "path": url, "query_string": b"",
                "headers": [(b"host", b"127.0.0.1:18181")],
            }, messages.get, send)

        with ThreadPoolExecutor(max_workers=2) as requests:
            stream = requests.submit(client.portal.call, hold_stream)
            rpc = requests.submit(client.post, "/api/v1/plugins/core_ui/_rpc", headers=AUTH_HEADERS, json={
                "method": "core_ui.wait",
            })
            try:
                self.assertTrue(stream_entered.wait(5))
                self.assertTrue(rpc_entered.wait(5))
                self.assertEqual(client.post("/api/v1/runtime/reload", headers=AUTH_HEADERS).status_code, 200)
                status = client.get("/api/v1/runtime/info", headers=AUTH_HEADERS).json()
                self.assertTrue(status["reloading"])
                self.assertFalse(rpc.done())
                release_rpc.set()
                self.assertEqual(rpc.result(timeout=5).json(), {"ok": True, "result": True})
                self.assertEqual(self.wait_for_event("runtime.reloaded")["runtime_generation"], 2)
                self.assertFalse(stream.done())
            finally:
                release_rpc.set()
                release_stream.set()
            stream.result(timeout=5)

    def test_health_runtime_info_and_empty_task_list(self):
        client = self.client()
        health = client.get("/api/v1/health", headers=AUTH_HEADERS).json()
        self.assertSetEqual(set(health), {"ok", "session_id", "runtime_generation", "pid", "uptime_seconds", "mode"})
        self.assertTrue(health["ok"])
        self.assertEqual(UUID(health["session_id"]).version, 4)
        self.assertEqual(health["runtime_generation"], 1)
        self.assertEqual(health["mode"], "desktop")
        self.assertEqual(health["pid"], os.getpid())
        self.assertGreaterEqual(health["uptime_seconds"], 0)

        response = client.get("/api/v1/runtime/info", headers=AUTH_HEADERS)
        self.assertEqual(response.status_code, 200)
        info = response.json()
        self.assertEqual(info["app_version"], __version__)
        self.assertTrue(info["python_version"])
        self.assertTrue(info["python_executable"])
        self.assertEqual(info["installer_mode"], "pip")
        self.assertIsNone(info["uv_path"])
        self.assertEqual(info["paths"], {
            attribute: str(getattr(self.config, attribute))
            for attribute in ("data_dir", "plugins_dir", "models_dir", "logs_dir", "uv_cache_dir")
        })
        self.assertEqual(info["runtime_generation"], 1)
        self.assertFalse(info["reloading"])
        self.assertEqual(info["last_reload_error"], "")
        self.assertEqual(info["plugins_summary"], {"total": 1, "enabled": 1, "external": 0})
        self.assertEqual(info["tasks_summary"], {"running": 0, "succeeded": 0, "failed": 0, "cancelled": 0})
        self.assertEqual(client.get("/api/v1/tasks", headers=AUTH_HEADERS).json(), {
            "tasks": [], "background_activities": [],
        })

    def test_task_list_reports_active_scheduler_submissions(self):
        client = self.client()
        services = self.app._reloadable._current.app.state.plugin_runtime.services
        services.add("auto_selection", SimpleNamespace(list_jobs=lambda: [
            {"id": "course-attempt", "status": "attempting"},
            {"id": "course-waiting", "status": "waiting"},
        ]))
        services.add("lab_waitlist", SimpleNamespace(list_jobs=lambda: [
            {"id": "lab-submit", "status": "submitting"},
            {"id": "lab-check", "status": "checking"},
        ]))
        overview = client.get("/api/v1/tasks", headers=AUTH_HEADERS).json()
        self.assertEqual(overview["tasks"], [])
        self.assertCountEqual([activity["kind"] for activity in overview["background_activities"]],
                              ["course_selection", "lab_selection"])
        self.assertEqual({activity["status"] for activity in overview["background_activities"]}, {"running"})
        self.assertTrue(all(activity["id"] and activity["label"] for activity in overview["background_activities"]))

    def test_demo_task_cancellation_and_host_bridge_envelopes(self):
        client = self.client()
        path = "/api/v1/diagnostics/demo-task"
        self.assertEqual(client.post(path, headers=AUTH_HEADERS, json={"steps": 0}).status_code, 422)
        self.assertEqual(client.post(path, headers=AUTH_HEADERS, json={"step_delay_ms": 2001}).status_code, 422)
        response = client.post(path, headers=AUTH_HEADERS, json={"title": "Cancellable", "steps": 20})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        task = response.json()["task"]
        task_id = task["id"]
        created = self.wait_for_event("task.created", task_id)
        self.assertEqual(created["sequence"], 1)
        self.assertEqual(created["runtime_generation"], 1)
        self.assertEqual(created["payload"]["title"], "Cancellable")
        self.assertTrue(created["payload"]["notify"])
        self.assertSetEqual(set(created["payload"]), SUMMARY_FIELDS)
        self.wait_for_event("task.progress", task_id)
        logged = self.wait_for_event("task.log", task_id)
        self.assertSetEqual(set(logged["payload"]["entry"]), {"timestamp", "level", "message"})

        response = client.post(f"/api/v1/tasks/{task_id}/cancel", headers=AUTH_HEADERS)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertTrue(response.json()["task"]["cancel_requested"])
        cancelled = self.wait_for_event("task.cancelled", task_id)
        self.assertEqual(cancelled["payload"]["status"], "cancelled")
        self.assertTrue(any(
            event["type"] == "task.progress" and event["payload"]["cancel_requested"]
            for event in self.events
        ))
        self.assertEqual(client.post("/api/v1/tasks/unknown/cancel", headers=AUTH_HEADERS).status_code, 404)

        overview = client.get("/api/v1/tasks", headers=AUTH_HEADERS).json()["tasks"]
        self.assertEqual(overview[0]["id"], task_id)
        self.assertEqual(overview[0]["status"], "cancelled")
        info = client.get("/api/v1/runtime/info", headers=AUTH_HEADERS).json()
        self.assertEqual(info["tasks_summary"]["cancelled"], 1)
        self.assertEqual(info["tasks_summary"]["running"], 0)

    def test_demo_success_and_failure_terminal_events(self):
        client = self.client()
        for should_fail, event_type, status in (
            (False, "task.completed", "succeeded"),
            (True, "task.failed", "failed"),
        ):
            with self.subTest(event_type=event_type):
                response = client.post("/api/v1/diagnostics/demo-task", headers=AUTH_HEADERS, json={
                    "steps": 1, "step_delay_ms": 10, "should_fail": should_fail, "notify": False,
                })
                self.assertEqual(response.status_code, 200)
                task_id = response.json()["task"]["id"]
                event = self.wait_for_event(event_type, task_id)
                self.assertEqual(event["payload"]["status"], status)
                self.assertFalse(event["payload"]["notify"])
                self.assertEqual(event["payload"]["error"], "Demo task failed" if should_fail else None)
                self.assertEqual(event["payload"]["progress"], 100)

    def test_reload_drains_forwarded_requests_and_delivers_events(self):
        entered = threading.Event()
        release = threading.Event()

        def build_app(*args, **kwargs):
            app = create_app(*args, **kwargs)

            @app.get("/test/active-request")
            async def active_request():
                entered.set()
                return {"released": await asyncio.to_thread(release.wait, 10)}

            return app

        self.enterContext(patch("fuckclassroom.web.reloadable.create_app", side_effect=build_app))
        client = self.client()
        with ThreadPoolExecutor(max_workers=1) as requests:
            active = requests.submit(client.get, "/test/active-request", headers=AUTH_HEADERS)
            try:
                self.assertTrue(entered.wait(5))
                reload_response = client.post("/api/v1/runtime/reload", headers=AUTH_HEADERS)
                self.assertEqual(reload_response.status_code, 200)
                self.assertEqual(reload_response.json(), {
                    "ok": True, "runtime_generation": 1, "reloading": True,
                })
                info = client.get("/api/v1/runtime/info", headers=AUTH_HEADERS).json()
                self.assertTrue(info["reloading"])
                self.assertFalse(active.done())

                demo = client.post("/api/v1/diagnostics/demo-task", headers=AUTH_HEADERS, json={
                    "steps": 1, "step_delay_ms": 10,
                })
                task_id = demo.json()["task"]["id"]
                self.wait_for_event("task.completed", task_id)
                self.assertFalse(active.done())
                self.assertFalse(any(event["type"] == "runtime.reloaded" for event in self.events))
            finally:
                release.set()

            self.assertEqual(active.result(timeout=5).json(), {"released": True})
            reloaded = self.wait_for_event("runtime.reloaded")
            self.assertEqual(reloaded["runtime_generation"], 2)
            self.assertEqual(reloaded["payload"]["last_error"], "")
            info = client.get("/api/v1/runtime/info", headers=AUTH_HEADERS).json()
            self.assertEqual(info["runtime_generation"], 2)
            self.assertFalse(info["reloading"])
            self.assertEqual(client.get(f"/api/tasks/{task_id}", headers=AUTH_HEADERS).status_code, 200)

    def test_failed_reload_keeps_generation_and_reports_error(self):
        def factory(*args, **kwargs):
            if build_app.call_count > 1:
                raise RuntimeError("diagnostic reload failure")
            return create_app(*args, **kwargs)

        build_app = self.enterContext(patch("fuckclassroom.web.reloadable.create_app", side_effect=factory))
        client = self.client()
        with self.assertLogs("fuckclassroom.web.reloadable", level="ERROR"):
            client.post("/api/v1/runtime/reload", headers=AUTH_HEADERS)
            event = self.wait_for_event("runtime.reloaded")
        self.assertEqual(event["runtime_generation"], 1)
        self.assertEqual(event["payload"]["last_error"], "RuntimeError: diagnostic reload failure")
        info = client.get("/api/v1/runtime/info", headers=AUTH_HEADERS).json()
        self.assertEqual(info["last_reload_error"], event["payload"]["last_error"])
        self.assertFalse(info["reloading"])
        self.assertEqual(client.get("/api/tasks/unknown", headers=AUTH_HEADERS).status_code, 404)


if __name__ == "__main__":
    unittest.main()

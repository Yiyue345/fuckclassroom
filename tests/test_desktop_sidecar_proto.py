"""Exercise the Phase 0 sidecar over real loopback HTTP."""

import io
import json
import os
from pathlib import Path
import queue
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen
from uuid import UUID, uuid4
import wave

from fastapi import HTTPException, Request as ApiRequest

from fuckclassroom.desktop_sidecar import DEFAULT_PLUGIN_DIR, Lab


ROOT = Path(__file__).resolve().parents[1]
HOST = "/api/v1/host"
VIEWS = f"{HOST}/plugins/hello-desktop/views"
PLUGIN = "/api/v1/plugins/hello-desktop"
DEV_ORIGIN = "http://127.0.0.1:5173"


class BridgeHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        envelope = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.received.put((self.path, self.headers.get("X-FC-Host-Bridge-Token"), envelope))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_args):
        pass


class DesktopSidecarTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.handshake_file = Path(directory.name) / "handshake.json"
        cls.log_file = Path(directory.name) / "sidecar.log"
        cls.host_token = uuid4().hex
        cls.bridge_token = uuid4().hex

        bridge = ThreadingHTTPServer(("127.0.0.1", 0), BridgeHandler)
        bridge.received = cls.events = queue.Queue()
        thread = threading.Thread(target=bridge.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join, 3)
        cls.addClassCleanup(bridge.server_close)
        cls.addClassCleanup(bridge.shutdown)

        with cls.log_file.open("wb") as log:
            cls.process = subprocess.Popen(
                [sys.executable, "-m", "fuckclassroom.desktop_sidecar",
                 "--handshake-file", str(cls.handshake_file), "--port", "0"],
                cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                env={
                    **os.environ,
                    "FC_SESSION_TOKEN": cls.host_token,
                    "FC_HOST_BRIDGE_URL": f"http://127.0.0.1:{bridge.server_port}/events",
                    "FC_HOST_BRIDGE_TOKEN": cls.bridge_token,
                },
            )
        cls.addClassCleanup(cls.stop_sidecar)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and cls.process.poll() is None:
            if cls.handshake_file.exists():
                cls.handshake = json.loads(cls.handshake_file.read_text(encoding="utf-8"))
                cls.base = f"http://127.0.0.1:{cls.handshake['port']}"
                try:
                    if cls.request("/api/v1/health", cls.host_token)[0] == 200:
                        return
                except (OSError, URLError):
                    pass
            time.sleep(0.025)
        raise RuntimeError(cls.log_file.read_text(encoding="utf-8", errors="replace"))

    @classmethod
    def stop_sidecar(cls):
        # The Windows venv redirector is a different process from the server.
        handshake = getattr(cls, "handshake", None)
        if os.name == "nt" and handshake and cls.process.poll() is None:
            try:
                os.kill(handshake["pid"], signal.SIGTERM)
                cls.process.wait(timeout=3)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                pass
        if cls.process.poll() is None:
            cls.process.terminate()
        cls.process.wait(timeout=5)

    @classmethod
    def request(cls, path, token=None, *, method="GET", data=None, headers=None):
        headers = dict(headers or {})
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = Request(
            urljoin(cls.base, path), None if data is None else json.dumps(data).encode(),
            headers, method=method,
        )
        try:
            response = urlopen(request, timeout=3)
        except HTTPError as error:
            response = error
        with response:
            return response.status, response.headers, response.read()

    def bootstrap(self):
        status, _, body = self.request(f"{HOST}/bootstrap", self.host_token)
        self.assertEqual(status, 200)
        return json.loads(body)

    def test_handshake_reports_process_and_listening_port(self):
        self.assertEqual(set(self.handshake), {"pid", "port", "session_id"})
        self.assertGreater(self.handshake["pid"], 0)
        if os.name != "nt":
            self.assertEqual(self.handshake["pid"], self.process.pid)
        self.assertEqual(UUID(self.handshake["session_id"]).version, 4)
        with socket.socket() as second_socket:
            with self.assertRaises(OSError):
                second_socket.bind(("127.0.0.1", self.handshake["port"]))
        status, _, body = self.request("/api/v1/health", self.host_token)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["session_id"], self.handshake["session_id"])

    def test_origin_and_token_scopes(self):
        self.assertEqual(self.request("/api/v1/health")[0], 401)
        self.assertEqual(self.request("/api/v1/health", "wrong")[0], 403)
        view = self.bootstrap()
        self.assertEqual(view["manifest"]["ui"]["micro_slots"][0]["rpc_method"], "tasks.demo")
        self.assertTrue(view["manifest"]["version"])
        self.assertTrue(view["plugin_ui_url"].endswith("/plugin-ui/hello-desktop/index.html"))
        token = view["scoped_plugin_token"]
        self.assertNotEqual(token, self.host_token)
        for path in ("/api/v1/health", f"{HOST}/bootstrap", f"{HOST}/secret-check", "/api/v1/plugins/other/secret"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path, token)[0], 403)
        self.assertEqual(self.request("/api/v1/plugins/other/secret", self.host_token)[0], 200)
        self.assertEqual(self.request(f"{HOST}/secret-check", self.host_token)[0], 200)
        for bearer in (token, self.host_token):
            status, _, body = self.request(f"{PLUGIN}/ping", bearer)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["plugin_id"], "hello-desktop")
        status, headers, _ = self.request(f"{HOST}/secret-check", token, headers={"Origin": "null"})
        self.assertEqual(status, 403)
        self.assertEqual(headers["Access-Control-Allow-Origin"], "null")
        self.assertEqual(self.request(f"{HOST}/secret-check", self.host_token, headers={"Origin": "null"})[0], 403)
        status, headers, _ = self.request(f"{PLUGIN}/ping", method="OPTIONS", headers={
            "Origin": "null", "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        })
        self.assertEqual(status, 204)
        self.assertEqual(headers["Access-Control-Allow-Origin"], "null")
        status, headers, _ = self.request("/api/v1/health", self.host_token, headers={"Origin": DEV_ORIGIN})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Access-Control-Allow-Origin"], DEV_ORIGIN)
        self.assertEqual(self.request("/api/v1/health", self.host_token, headers={"Origin": "http://evil.test"})[0], 403)
        self.assertEqual(self.request(f"{VIEWS}/{view['view_id']}", self.host_token, method="DELETE")[0], 204)
        self.assertEqual(self.request(f"{PLUGIN}/ping", token)[0], 403)

    def test_static_files_and_child_bridge(self):
        view = self.bootstrap()
        status, headers, body = self.request(view["plugin_ui_url"], headers={"Origin": "null"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Access-Control-Allow-Origin"], "null")
        self.assertIn("frame-ancestors", headers["Content-Security-Policy"])
        self.assertIn(b"Hello Desktop", body)
        for path in ("%2e%2e/plugin.json", "%2e%2e%2fplugin.json", "x%5c..%5cplugin.json"):
            self.assertEqual(self.request(f"/plugin-ui/hello-desktop/{path}")[0], 404)

        child = "/desktop-bridge/hello"
        view_path = f"{VIEWS}/{view['view_id']}"
        config = {"theme": "dark", "tokens": {"--text": "#ffffff"}}
        self.assertEqual(self.request(child, view["scoped_plugin_token"])[0], 403)
        self.assertEqual(self.request(view_path, self.host_token, method="PUT", data=config)[0], 200)
        status, _, body = self.request(child, view["view_id"])
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {**config, "scopedToken": view["scoped_plugin_token"]})
        report = {"checks": {"no_tauri_internals": False}, "commandBlocked": True}
        self.assertEqual(self.request(child, view["view_id"], method="POST", data=report)[0], 200)
        self.assertEqual(json.loads(self.request(view_path, self.host_token)[2]), {"report": report})
        self.assertEqual(self.request(view_path, self.host_token, method="DELETE")[0], 204)
        self.assertEqual(self.request(child, view["view_id"])[0], 403)

    def test_signed_media_url_is_reusable_and_path_bound(self):
        status, _, body = self.request(
            f"{HOST}/media-token", self.host_token, method="POST", data={"asset_id": "demo-wav"},
        )
        self.assertEqual(status, 200)
        media = json.loads(body)
        status, _, complete = self.request(media["url"])
        self.assertEqual(status, 200)
        with wave.open(io.BytesIO(complete)) as tone:
            self.assertEqual(tone.getnframes(), tone.getframerate() * 3)
            self.assertEqual(tone.getnchannels(), 1)
        self.assertEqual(media["size"], len(complete))
        for start, stop in ((0, 1023), (1024, 2047)):
            status, headers, body = self.request(media["url"], headers={
                "Range": f"bytes={start}-{stop}", "Origin": DEV_ORIGIN,
            })
            self.assertEqual(status, 206)
            self.assertEqual(headers["Content-Range"], f"bytes {start}-{stop}/{len(complete)}")
            self.assertEqual(headers["Content-Length"], "1024")
            self.assertEqual(headers["Accept-Ranges"], "bytes")
            self.assertEqual(body, complete[start:stop + 1])
        self.assertEqual(self.request(media["url"], headers={"Range": "bytes=-16"})[2], complete[-16:])
        self.assertEqual(self.request(media["url"], headers={"Range": "bytes=262144000-"})[0], 416)
        self.assertEqual(self.request(media["url"].replace("/stream/demo-wav", "/stream/demo-hls"))[0], 403)
        self.assertEqual(self.request(media["url"].split("?")[0], self.host_token)[0], 403)

        # Sign an already expired URL with the real key to test expiration
        # independently of signature verification, with no ticking-clock wait.
        lab = Lab(DEFAULT_PLUGIN_DIR, str(uuid4()), self.host_token, None, None)
        path = "/api/v1/media/stream/demo-wav"
        def signed_request(expires):
            query = urlsplit(lab.signed_path(path, expires)).query.encode()
            return ApiRequest({"type": "http", "path": path, "query_string": query, "headers": []})

        with self.assertRaises(HTTPException) as error:
            lab.verify_media(signed_request(int(time.time()) - 60))
        self.assertEqual(error.exception.status_code, 403)
        valid_until = int(time.time()) + 60
        self.assertEqual(lab.verify_media(signed_request(valid_until)), valid_until)

    def test_hls_bearer_and_signed_segments(self):
        playlist_path = "/api/v1/media/hls/demo-hls/index.m3u8"
        self.assertEqual(self.request(playlist_path)[0], 403)
        status, headers, playlist = self.request(playlist_path, self.host_token, headers={"Origin": DEV_ORIGIN})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/vnd.apple.mpegurl")
        self.assertTrue(playlist.startswith(b"#EXTM3U\n"))
        self.assertIn(b"#EXT-X-ENDLIST", playlist)
        raw_segment = urljoin(playlist_path, "seg-0.ts")
        self.assertEqual(self.request(raw_segment, self.bootstrap()["scoped_plugin_token"])[0], 403)
        status, headers, segment = self.request(raw_segment, self.host_token)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "video/mp2t")
        self.assertEqual(len(segment) % 188, 0)
        self.assertEqual(segment[0::188], bytes([0x47]) * (len(segment) // 188))
        self.assertEqual(self.request(raw_segment, self.host_token, headers={"Range": "bytes=0-187"})[0], 206)
        status, _, body = self.request(
            f"{HOST}/media-token", self.host_token, method="POST", data={"asset_id": "demo-hls"},
        )
        self.assertEqual(status, 200)
        signed_playlist = json.loads(body)["url"]
        status, _, content = self.request(signed_playlist)
        self.assertEqual(status, 200)
        [signed_segment, *_] = [line for line in content.decode().splitlines() if line.startswith("/")]
        self.assertEqual(self.request(signed_segment)[2], segment)
        self.assertEqual(self.request(signed_segment.replace("/seg-0.ts", "/seg-1.ts"))[0], 403)
        self.assertEqual(self.request(raw_segment + "?" + urlsplit(signed_playlist).query)[0], 403)

    def test_task_events_continue_across_reload(self):
        view = self.bootstrap()
        token = view["scoped_plugin_token"]
        status, _, response = self.request(f"{PLUGIN}/tasks/demo", token, method="POST")
        self.assertEqual(status, 200)
        task_id = json.loads(response)["task_id"]
        self.assertEqual(UUID(task_id).version, 4)
        status, _, response = self.request(f"{HOST}/plugins/hello-desktop/reload", self.host_token, method="POST")
        self.assertEqual(status, 200)
        generation = json.loads(response)["runtime_generation"]
        self.assertEqual(generation, view["runtime_generation"] + 1)
        self.assertEqual(self.request(f"{PLUGIN}/ping", token)[0], 403)
        self.assertEqual(self.bootstrap()["runtime_generation"], generation)

        received = []
        for _ in range(7):
            path, bridge_token, envelope = self.events.get(timeout=4)
            self.assertEqual(path, "/events")
            self.assertEqual(bridge_token, self.bridge_token)
            self.assertEqual(set(envelope), {
                "schema_version", "session_id", "sequence", "source", "runtime_generation",
                "type", "task_id", "timestamp", "payload",
            })
            self.assertEqual(envelope["schema_version"], 1)
            self.assertEqual(envelope["session_id"], self.handshake["session_id"])
            self.assertEqual(datetime.fromisoformat(envelope["timestamp"]).tzinfo, timezone.utc)
            received.append(envelope)
        self.assertEqual([e["sequence"] for e in received], list(range(1, 8)))
        reload_event, = [e for e in received if e["type"] == "runtime.reloaded"]
        self.assertEqual(reload_event["source"], "plugin_runtime")
        self.assertEqual(reload_event["runtime_generation"], generation)
        self.assertIsNone(reload_event["task_id"])
        self.assertEqual(reload_event["payload"]["plugin_id"], "hello-desktop")
        events = [e for e in received if e["task_id"] == task_id]
        self.assertEqual([e["payload"]["progress"] for e in events], [0, 25, 50, 75, 100, 100])
        self.assertEqual([e["type"] for e in events], ["task.progress"] * 5 + ["task.completed"])
        self.assertTrue(all(e["source"] == "task_manager" and e["runtime_generation"] == generation - 1 for e in events))
        self.assertLess(reload_event["sequence"], events[-1]["sequence"])


if __name__ == "__main__":
    unittest.main()

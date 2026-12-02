"""Regression coverage for optional startup imports and live desktop snapshots."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from fuckclassroom.core.config import AppConfig
from fuckclassroom.core.plugins import PLUGIN_API_VERSION
from fuckclassroom.core.settings import SettingsStore
from fuckclassroom.desktop_runtime import create_desktop_runtime_app
from fuckclassroom.plugins.manager import PluginManager


class DesktopStartupPerfTests(unittest.TestCase):
    def test_cold_start_defers_optional_imports(self):
        code = """
import asyncio
import sys
import tempfile
from pathlib import Path

import fuckclassroom.desktop_runtime as runtime

optional = {
    "cryptography", "playwright", "faster_whisper", "rapidocr_onnxruntime", "jinja2",
    "fuckclassroom.desktop_media", "fuckclassroom.desktop_migration",
    "fuckclassroom.plugins.registry_client", "fuckclassroom.plugins.dependency_resolver",
    "fuckclassroom.auth.webvpn", "fuckclassroom.auth.cas", "fuckclassroom.auth.credentials",
}

def check(stage, names):
    loaded = sorted(name for name in names if name in sys.modules)
    assert not loaded, (stage, loaded)

check("import", optional | {"uvicorn", "fuckclassroom.desktop_api"})

async def start(root):
    app = runtime.create_desktop_runtime_app(
        runtime.AppConfig(data_dir=root), session_token="startup-test",
    )
    messages = iter(({"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}))
    received = []

    async def receive():
        return next(messages)

    async def send(message):
        received.append(message["type"])
        if message["type"] == "lifespan.startup.complete":
            check("headless startup", optional)

    await app({"type": "lifespan", "state": {}}, receive, send)
    assert received == ["lifespan.startup.complete", "lifespan.shutdown.complete"], received

with tempfile.TemporaryDirectory() as directory:
    asyncio.run(start(Path(directory)))
"""
        env = dict(os.environ)
        env.pop("FUCKCLASSROOM_PLUGINS", None)
        result = subprocess.run(
            [sys.executable, "-B", "-c", code],
            cwd=Path(__file__).resolve().parents[1], env=env,
            capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_snapshots_follow_mutations_and_reload(self):
        config = AppConfig(data_dir=Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("FUCKCLASSROOM_PLUGINS", None)
        # Avoid storing real passwords or depending on the platform's DPAPI.
        self.enterContext(patch("fuckclassroom.auth.credentials._protect_with_dpapi", lambda value: value))
        self.enterContext(patch("fuckclassroom.auth.credentials._unprotect_with_dpapi", lambda value: value))
        plugin = config.plugins_dir / "demo"
        plugin.mkdir(parents=True)
        manifest = plugin / "plugin.json"
        descriptor = {
            "id": "demo", "name": "Demo", "version": "1.0", "api_version": PLUGIN_API_VERSION,
        }
        manifest.write_text(json.dumps(descriptor), encoding="utf-8")
        (plugin / "plugin.py").write_text(
            "from fuckclassroom.core.plugins import PluginSpec\n"
            "def build_plugin():\n"
            "    return PluginSpec(id='demo', name='Demo')\n",
            encoding="utf-8",
        )
        app = create_desktop_runtime_app(config, session_token="startup-test")
        with TestClient(app, base_url="http://127.0.0.1", headers={
            "Authorization": "Bearer startup-test",
        }) as client:
            def request(method, path, **kwargs):
                response = client.request(method, "/api/v1" + path, **kwargs)
                self.assertEqual(response.status_code, 200, response.text)
                return response.json()

            request("GET", "/settings")
            request("PUT", "/settings", json={"asr_model": "test-model"})
            self.assertEqual(request("GET", "/settings")["values"]["asr_model"], "test-model")

            account = request("GET", "/accounts")
            self.assertFalse(account["has_credentials"])
            self.assertEqual(account["sessions"]["webvpn"]["state"], "login_required")
            webvpn = config.data_dir / "webvpn"
            webvpn.mkdir()
            (webvpn / "session_generation.json").write_text(
                json.dumps({"generation": "external-logout", "logged_out": True}), encoding="utf-8",
            )
            self.assertEqual(request("GET", "/accounts")["sessions"]["webvpn"]["state"], "logged_out")
            request("PUT", "/accounts/credentials", json={"username": "test-user", "password": "test-value"})
            self.assertEqual(request("GET", "/accounts")["username"], "test-user")
            request("DELETE", "/accounts/credentials")
            account = request("GET", "/accounts")
            self.assertFalse(account["has_credentials"])
            self.assertEqual(account["username"], "")

            def demo_status():
                return next(row for row in request("GET", "/plugins")["status_rows"] if row["id"] == "demo")

            with patch.object(PluginManager, "descriptors", autospec=True, side_effect=PluginManager.descriptors) as scan:
                self.assertFalse(demo_status()["current_enabled"])
                scan.assert_called_once()
            descriptor["description"] = "Updated on disk"
            manifest.write_text(json.dumps(descriptor), encoding="utf-8")
            self.assertEqual(demo_status()["description"], "Updated on disk")
            for enabled in (True, False):
                request("POST", "/plugins/demo/enabled", json={"enabled": enabled})
                row = demo_status()
                self.assertEqual((row["desired_enabled"], row["current_enabled"]), (enabled, enabled))

            before = request("GET", "/runtime/info")
            SettingsStore(config.data_dir / "settings.json").update_from_form({"asr_model": "reloaded-model"})
            request("POST", "/runtime/reload")
            self.assertEqual(request("GET", "/settings")["values"]["asr_model"], "reloaded-model")
            after = request("GET", "/runtime/info")
            self.assertEqual(after["runtime_generation"], before["runtime_generation"] + 1)
            self.assertFalse(after["reloading"])

            legacy = client.get("/settings")
            self.assertEqual(legacy.status_code, 200)
            self.assertIn("text/html", legacy.headers["Content-Type"])


if __name__ == "__main__":
    unittest.main()

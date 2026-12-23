from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from fuckclassroom.auth.credentials import SelectionCredentialStore
from fuckclassroom.core.config import AppConfig
from fuckclassroom.core.plugins import PLUGIN_API_VERSION, PluginRuntime
from fuckclassroom.core.settings import SettingsStore
from fuckclassroom.desktop_runtime import create_desktop_runtime_app
from fuckclassroom.plugins.manager import PluginManager
from fuckclassroom.plugins.registry_client import PluginRegistryClient, PluginRegistryError
from fuckclassroom.plugins.registry_preferences import RegistryPreferences


BASE_URL = "http://127.0.0.1:18181"
TOKEN = "test-desktop-session"
AUTH = {"Authorization": f"Bearer {TOKEN}", "Origin": "http://tauri.localhost"}
API = "/api/v1"


class DesktopCoreApiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = AppConfig(
            data_dir=self.root / "data",
            plugins_dir_override=self.root / "installed",
            models_dir_override=self.root / "models",
            logs_dir_override=self.root / "logs",
            uv_cache_dir_override=self.root / "uv-cache",
        )
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("FUCKCLASSROOM_PLUGINS", None)
        os.environ.pop("FUCKCLASSROOM_PLUGIN_REGISTRY_URL", None)

    def start(self):
        self.app = create_desktop_runtime_app(self.config, session_token=TOKEN)
        self.client = self.enterContext(TestClient(self.app, base_url=BASE_URL))

    def request(self, method, route, **kwargs):
        return self.client.request(method, API + route, headers=AUTH, **kwargs)

    def write_plugin(self, plugin_id, *, version="1.0.0", spec_args=""):
        directory = self.config.plugins_dir / plugin_id
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "plugin.json").write_text(json.dumps({
            "id": plugin_id, "name": plugin_id, "version": version, "entry": "plugin.py",
            "api_version": PLUGIN_API_VERSION, "app_requires": ">=0", "requires": [],
        }), encoding="utf-8")
        (directory / "plugin.py").write_text(
            "from fuckclassroom.core.plugins import PluginSpec, SettingsPanel\n"
            "def build_plugin():\n"
            f"    return PluginSpec(id={plugin_id!r}, name={plugin_id!r}{spec_args})\n",
            encoding="utf-8",
        )
        return directory

    def wait_for_task(self, task_id):
        expires = time.monotonic() + 5
        while time.monotonic() < expires:
            tasks = self.request("GET", "/tasks").json()["tasks"]
            task = next(item for item in tasks if item["id"] == task_id)
            if task["status"] != "running":
                return task
            time.sleep(0.01)
        self.fail(f"Task {task_id} did not finish")

    def wait_for_generation(self, wanted):
        expires = time.monotonic() + 5
        while time.monotonic() < expires:
            revision = self.request("GET", "/health").json()["runtime_generation"]
            if revision >= wanted:
                return
            time.sleep(0.01)
        self.fail(f"Runtime did not reach generation {wanted}")

    def test_maintenance_actions_and_local_zip(self):
        import io
        import zipfile
        self.start()
        for route in ("/settings/cache/clear", "/accounts/sessions/clear"):
            response = self.request("POST", route)
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.request("POST", "/plugins/install-upload", content=b"").status_code, 400)
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as package:
            package.writestr("plugin.json", json.dumps({
                "id":"sample_zip", "name":"Sample", "version":"1.0.0", "entry":"plugin.py",
                "api_version": PLUGIN_API_VERSION, "app_requires":">=0", "requires":[],
            }))
            package.writestr("plugin.py", "from fuckclassroom.core.plugins import PluginSpec")
        installed = self.request("POST", "/plugins/install-upload", content=archive.getvalue())
        self.assertEqual(installed.status_code, 200, installed.text)
        self.assertEqual(installed.json()["plugin_id"], "sample_zip")

    def test_boundary_applies_to_every_new_route(self):
        self.start()
        routes = (
            ("POST", "/settings/cache/clear"), ("POST", "/accounts/sessions/clear"),
            ("POST", "/plugins/install-upload"),
            ("GET", "/plugins"), ("POST", "/plugins/demo/enabled"),
            ("POST", "/plugins/demo/dependencies/install"), ("DELETE", "/plugins/demo"),
            ("GET", "/plugins/registry"), ("POST", "/plugins/registry/preferences"),
            ("POST", "/plugins/registry/install"), ("GET", "/settings"), ("PUT", "/settings"),
            ("GET", "/accounts"), ("PUT", "/accounts/credentials"), ("DELETE", "/accounts/credentials"),
            ("GET", "/auth/challenge"), ("POST", "/auth/challenge/missing/send"),
            ("POST", "/auth/challenge/missing/verify"), ("POST", "/auth/challenge/missing/cancel"),
        )
        for method, route in routes:
            for headers, expected in (
                ({}, 401),
                ({"Authorization": "Bearer wrong"}, 403),
                ({**AUTH, "Origin": "https://untrusted.invalid"}, 403),
                ({**AUTH, "Host": "untrusted.invalid"}, 400),
            ):
                with self.subTest(method=method, route=route, expected=expected):
                    response = self.client.request(method, API + route, headers=headers)
                    self.assertEqual(response.status_code, expected)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    self.assertIsInstance(response.json()["detail"], str)

    def test_plugin_overview_and_mutations_follow_current_generation(self):
        external = self.write_plugin("isolated_demo")
        ignored = self.config.data_dir / "plugins"
        ignored.mkdir(parents=True)
        (ignored / "isolated_demo").mkdir()
        self.start()
        overview = self.request("GET", "/plugins").json()
        rows = {item["id"]: item for item in overview["status_rows"]}
        self.assertEqual(set(rows), {"core_ui", "isolated_demo"})
        self.assertTrue(rows["core_ui"]["builtin"])
        self.assertFalse(rows["isolated_demo"]["current_enabled"])
        self.assertEqual(overview["selection_source"], "default")
        self.assertTrue(overview["mutable"])
        self.assertTrue(overview["hot_reload_available"])
        self.assertFalse(overview["restart_required"])
        self.assertEqual(overview["api_version"], PLUGIN_API_VERSION)
        self.assertTrue(overview["app_version"])
        self.assertEqual(overview["reload_status"], {"reloading": False, "last_error": ""})

        missing = self.request("POST", "/plugins/unknown/enabled", json={"enabled": True})
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(self.request("DELETE", "/plugins/core_ui").status_code, 409)
        enabled = self.request("POST", "/plugins/isolated_demo/enabled", json={"enabled": True})
        self.assertEqual(enabled.status_code, 200, enabled.text)
        self.assertTrue(enabled.json()["reloading"])
        self.assertTrue(enabled.json()["restart_required"])
        self.assertIn("isolated_demo", enabled.json()["desired_enabled"])
        current = self.request("GET", "/plugins").json()
        self.assertFalse(current["restart_required"])
        self.assertEqual(self.request("DELETE", "/plugins/isolated_demo").status_code, 409)

        disabled = self.request("POST", "/plugins/isolated_demo/enabled", json={"enabled": False})
        self.assertTrue(disabled.json()["reloading"])
        deleted = self.request("DELETE", "/plugins/isolated_demo")
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(deleted.json()["plugin_id"], "isolated_demo")
        self.assertTrue(deleted.json()["reloading"])
        self.assertFalse(external.exists())
        self.assertTrue((ignored / "isolated_demo").is_dir())
        self.wait_for_generation(4)

    def test_dependency_install_deduplicates_and_reloads(self):
        self.write_plugin("isolated_demo")
        self.start()
        entered = threading.Event()
        release = threading.Event()

        def install(_manager, plugin_id, *, progress):
            self.assertEqual(plugin_id, "isolated_demo")
            progress(20, "Installing test dependencies")
            entered.set()
            self.assertTrue(release.wait(5))

        with patch.object(PluginManager, "install_dependencies", autospec=True, side_effect=install) as install_mock:
            first = self.request("POST", "/plugins/isolated_demo/dependencies/install")
            self.assertEqual(first.status_code, 200, first.text)
            task_id = first.json()["task"]["id"]
            try:
                self.assertTrue(entered.wait(5))
                second = self.request("POST", "/plugins/isolated_demo/dependencies/install")
                self.assertFalse(first.json()["already_running"])
                self.assertTrue(second.json()["already_running"])
                self.assertEqual(second.json()["task"]["id"], task_id)
                self.assertEqual(self.request("DELETE", "/plugins/isolated_demo").status_code, 409)
            finally:
                release.set()
            self.assertEqual(self.wait_for_task(task_id)["status"], "succeeded")
            install_mock.assert_called_once()
        self.wait_for_generation(2)

    def test_settings_schema_validation_and_partial_save(self):
        self.write_plugin("ai_summary", spec_args=(
            ", settings_panels=(SettingsPanel(key='ai', label='AI', template='settings.html', order=70),)"
        ))
        PluginManager(self.config).enable("ai_summary")
        store = SettingsStore(self.config.data_dir / "settings.json")
        secret = "test-placeholder-api-key"
        store.update_from_form({"ai_api_key": secret})
        self.start()

        response = self.request("GET", "/settings")
        self.assertEqual(response.status_code, 200, response.text)
        snapshot = response.json()
        groups = {group["id"]: group for group in snapshot["schema"]}
        self.assertIn("storage", groups)
        self.assertNotIn("network", groups)
        fields = {field["name"]: field for field in groups["ai"]["fields"]}
        self.assertEqual(fields["ai_model"]["plugin_id"], "ai_summary")
        self.assertTrue(fields["ai_api_key"]["secret"])
        self.assertTrue(fields["ai_api_key"]["has_value"])
        self.assertEqual(snapshot["values"]["ai_api_key"], "")
        self.assertNotIn(secret, response.text)

        for payload in (
            {"ai_model": 14}, {"unknown_field": True}, {"ocr_workers": 17}, {"ocr_cache_enabled": 1},
        ):
            with self.subTest(payload=payload):
                invalid = self.request("PUT", "/settings", json=payload)
                self.assertEqual(invalid.status_code, 400, invalid.text)
                self.assertIsInstance(invalid.json()["detail"], str)
        self.assertEqual(store.load().ai_model, snapshot["values"]["ai_model"])

        for values in (
            {"ai_model": "test-model", "ocr_cache_enabled": False},
            {"ai_model": "test-model", "ai_api_key": ""},
            {"ai_api_key": None},
        ):
            saved = self.request("PUT", "/settings", json={"values": values})
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertFalse(saved.json()["reloading"])
            self.assertEqual(saved.json()["values"]["ai_model"], "test-model")
            self.assertEqual(saved.json()["values"]["ai_api_key"], "")
            self.assertNotIn(secret, saved.text)
            self.assertEqual(store.load().ai_api_key, secret)
        self.assertFalse(store.load().ocr_cache_enabled)

    def test_settings_reload_is_scheduled_when_live_hook_fails(self):
        self.start()
        with patch.object(PluginRuntime, "notify_settings_saved", return_value=("plugin hook failed",)) as notify:
            response = self.request("PUT", "/settings", json={"ocr_cache_enabled": False})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.json()["reloading"])
            self.assertFalse(response.json()["values"]["ocr_cache_enabled"])
            notify.assert_awaited_once()
            self.assertEqual(notify.call_args.args[1], {"ocr_cache_enabled": ""})
        self.wait_for_generation(2)
        self.assertFalse(self.request("GET", "/settings").json()["values"]["ocr_cache_enabled"])

    def test_credentials_are_saved_and_cleared_without_leaking_password(self):
        # Use a reversible test double for platform-specific DPAPI.
        self.enterContext(patch(
            "fuckclassroom.auth.credentials._protect_with_dpapi", side_effect=lambda data: data[::-1],
        ))
        self.enterContext(patch(
            "fuckclassroom.auth.credentials._unprotect_with_dpapi", side_effect=lambda data: data[::-1],
        ))
        self.start()
        initial = self.request("GET", "/accounts").json()
        self.assertFalse(initial["has_credentials"])
        self.assertEqual(set(initial["sessions"]), {"classroom", "selection", "webvpn", "plugins"})
        self.assertIsNone(initial["active_challenge"])

        password = "test-placeholder-password"
        invalid = self.request(
            "PUT", "/accounts/credentials", json={"username": {}, "password": password},
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertNotIn(password, invalid.text)
        saved = self.request(
            "PUT", "/accounts/credentials", json={"username": " test-user ", "password": password},
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertTrue(saved.json()["has_credentials"])
        self.assertEqual(saved.json()["username"], "test-user")
        store = SelectionCredentialStore(self.config.data_dir / "account" / "credentials.json")
        self.assertEqual(store.load().password, password)
        overview = self.request("GET", "/accounts")
        self.assertTrue(overview.json()["has_credentials"])
        deleted = self.request("DELETE", "/accounts/credentials")
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertFalse(deleted.json()["has_credentials"])
        self.assertIsNone(store.load())
        for response in (saved, overview, deleted):
            self.assertNotIn("password", response.json())
            self.assertNotIn(password, response.text)

    def test_challenge_snapshot_and_actions(self):
        self.start()
        response = self.request("GET", "/auth/challenge")
        self.assertEqual(response.json(), {"challenge": None})
        for action, kwargs in (
            ("send", {}), ("verify", {"json": {"code": "123456"}}), ("cancel", {}),
        ):
            response = self.request("POST", f"/auth/challenge/missing/{action}", **kwargs)
            self.assertEqual(response.status_code, 409)
            self.assertIsInstance(response.json()["detail"], str)

        services = self.app._reloadable._current.app.state.plugin_runtime.services
        broker = services.get("verification_broker")
        challenge_id = broker.begin("classroom")
        try:
            challenge = self.request("GET", "/auth/challenge").json()["challenge"]
            self.assertEqual(challenge["id"], challenge_id)
            self.assertEqual(self.request("GET", "/accounts").json()["active_challenge"], challenge)
            for action, kwargs, expected in (
                ("send", {}, ("send", "")),
                ("verify", {"json": {"code": "123456"}}, ("verify", "123456")),
                ("cancel", {}, ("cancel", "")),
            ):
                response = self.request("POST", f"/auth/challenge/{challenge_id}/{action}", **kwargs)
                self.assertEqual(response.json(), {"ok": True})
                self.assertEqual(broker.wait_for_action(challenge_id, 0), expected)
        finally:
            broker.finish(challenge_id)

    def test_mocked_registry_preferences_refresh_and_install_task(self):
        self.start()
        catalog_rows = [{"id": "market_demo", "target_version": "1.2.0", "action": "install"}]
        with patch.object(PluginRegistryClient, "catalog", autospec=True, return_value=catalog_rows) as catalog:
            first = self.request("GET", "/plugins/registry")
            self.assertEqual(first.json()["plugins"], catalog_rows)
            self.assertFalse(first.json()["include_beta"])
            self.assertEqual(catalog.call_args.kwargs["channels"], ("stable",))
            original_client = catalog.call_args.args[0]

            selected = self.request("POST", "/plugins/registry/preferences", json={"include_beta": True})
            self.assertEqual(selected.json(), {"include_beta": True})
            self.assertTrue(RegistryPreferences(self.config.data_dir).include_beta())
            self.assertTrue(self.request("GET", "/plugins/registry").json()["include_beta"])
            self.assertEqual(catalog.call_args.kwargs["channels"], ("stable", "beta"))

            response = self.request("GET", "/plugins/registry?include_beta=false&refresh=true")
            self.assertFalse(response.json()["include_beta"])
            self.assertIsNot(catalog.call_args.args[0], original_client)
            self.assertTrue(RegistryPreferences(self.config.data_dir).include_beta())

            entered = threading.Event()
            release = threading.Event()

            def install(_registry, plugin_id, *, current_enabled, channels, progress, update_transaction):
                self.assertEqual(plugin_id, "market_demo")
                self.assertIn("core_ui", current_enabled)
                self.assertEqual(channels, ("stable", "beta"))
                self.assertTrue(callable(update_transaction))
                entered.set()
                self.assertTrue(release.wait(5))
                return SimpleNamespace(id=plugin_id), "install", False

            with patch.object(PluginRegistryClient, "install", autospec=True, side_effect=install) as installer:
                first = self.request("POST", "/plugins/registry/install", json={"plugin_id": "market_demo"})
                self.assertEqual(first.status_code, 200, first.text)
                task_id = first.json()["task"]["id"]
                try:
                    self.assertTrue(entered.wait(5))
                    second = self.request("POST", "/plugins/registry/install", json={"plugin_id": "market_demo"})
                    self.assertTrue(second.json()["already_running"])
                    self.assertEqual(second.json()["task"]["id"], task_id)
                    active = self.request("GET", "/plugins/registry").json()["install_tasks"]
                    self.assertEqual(active["market_demo"]["id"], task_id)
                finally:
                    release.set()
                self.assertEqual(self.wait_for_task(task_id)["status"], "succeeded")
                installer.assert_called_once()
            self.wait_for_generation(2)
            self.assertEqual(self.request("GET", "/plugins/registry").json()["install_tasks"], {})

        with patch.object(PluginRegistryClient, "catalog", side_effect=PluginRegistryError("offline")):
            response = self.request("GET", "/plugins/registry")
            self.assertEqual(response.status_code, 502)
            self.assertEqual(response.json(), {"detail": "offline"})

    def test_registry_install_pins_the_requested_release(self):
        self.start()
        runtime = {
            "api_version": PLUGIN_API_VERSION, "app_requires": ">=0",
            "execution": "in_process", "entry": "plugin.py",
        }
        archive = self.root / "pinned.zip"
        with zipfile.ZipFile(archive, "w") as package:
            package.writestr("plugin.json", json.dumps({
                "id": "market_demo", "name": "Registry demo", "version": "1.2.0", **runtime,
            }))
            package.writestr("plugin.py", (
                "from fuckclassroom.core.plugins import PluginSpec\n"
                "def build_plugin():\n"
                "    return PluginSpec(id='market_demo', name='Registry demo')\n"
            ))
        detail = {
            "id": "market_demo",
            "versions": [
                {"version": version, "channel": "stable", "detail": f"{version}.json"}
                for version in ("2.0.0", "1.2.0")
            ],
        }
        records = {
            "detail.json": detail,
            "1.2.0.json": {
                "plugin_id": "market_demo", "version": "1.2.0",
                "channel": "stable", "runtime": runtime, "artifact": {},
            },
        }

        def fetch(_client, url, *, progress=None):
            return records[url.rsplit("/", 1)[-1]]

        with (
            patch.object(PluginRegistryClient, "_index", return_value={
                "plugins": [{"id": "market_demo", "detail": "detail.json"}],
            }),
            patch.object(PluginRegistryClient, "_fetch_json", autospec=True, side_effect=fetch),
            patch.object(PluginRegistryClient, "_download_artifact", return_value=archive) as download,
        ):
            response = self.request(
                "POST", "/plugins/registry/install", json={"plugin_id": "market_demo", "version": "1.2.0"},
            )
            self.assertEqual(response.status_code, 200, response.text)
            task = self.wait_for_task(response.json()["task"]["id"])
            self.assertEqual(task["status"], "succeeded", task)
            self.assertEqual(download.call_args.kwargs["version"], "1.2.0")
            self.wait_for_generation(2)
            rows = self.request("GET", "/plugins").json()["status_rows"]
            installed = next(row for row in rows if row["id"] == "market_demo")
            self.assertEqual(installed["version"], "1.2.0")
            self.assertFalse(installed["desired_enabled"])

    def test_desktop_keeps_legacy_views_available(self):
        self.start()
        for route in ("/plugins", "/plugins/registry", "/settings", "/accounts"):
            with self.subTest(route=route):
                response = self.client.get(route, headers=AUTH)
                self.assertEqual(response.status_code, 200, response.text[:200])
                self.assertIn("text/html", response.headers["content-type"])

    def test_active_registry_update_allows_api_to_wait_for_new_generation(self):
        self.write_plugin("market_demo")
        PluginManager(self.config).enable("market_demo")
        self.start()
        entered = threading.Event()
        release = threading.Event()

        def install(_registry, plugin_id, *, current_enabled, channels, progress, update_transaction):
            def replace():
                entered.set()
                self.assertTrue(release.wait(5))
                self.write_plugin(plugin_id, version="2.0.0")
            update_transaction(plugin_id, replace)
            return SimpleNamespace(id=plugin_id), "update", False

        with patch.object(PluginRegistryClient, "install", autospec=True, side_effect=install):
            response = self.request("POST", "/plugins/registry/install", json={"plugin_id": "market_demo"})
            self.assertEqual(response.status_code, 200, response.text)
            task_id = response.json()["task"]["id"]
            with ThreadPoolExecutor(max_workers=1) as executor:
                try:
                    self.assertTrue(entered.wait(5))
                    pending = executor.submit(self.request, "GET", "/plugins")
                    self.assertTrue(self.request("GET", "/runtime/info").json()["reloading"])
                    with self.assertRaises(TimeoutError):
                        pending.result(timeout=0.1)
                finally:
                    release.set()
                response = pending.result(5)
            self.assertEqual(response.status_code, 200, response.text)
            row = next(item for item in response.json()["status_rows"] if item["id"] == "market_demo")
            self.assertEqual(row["version"], "2.0.0")
            self.assertTrue(row["current_enabled"])
            self.assertEqual(self.wait_for_task(task_id)["status"], "succeeded")
            self.assertEqual(self.request("GET", "/health").json()["runtime_generation"], 2)


if __name__ == "__main__":
    unittest.main()

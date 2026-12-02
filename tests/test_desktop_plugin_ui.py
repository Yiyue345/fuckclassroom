from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi.testclient import TestClient

from fuckclassroom.core.config import AppConfig
from fuckclassroom.core.plugins import PLUGIN_API_VERSION
from fuckclassroom.desktop_runtime import create_desktop_runtime_app


ORIGIN = "http://127.0.0.1:18181"
HOST_TOKEN = "test-desktop-host-token"
HOST_HEADERS = {"Authorization": f"Bearer {HOST_TOKEN}", "Origin": "http://tauri.localhost"}
HOST = "/api/v1/host"
ALPHA = "alpha-demo"
BETA = "beta-demo"
DISABLED = "disabled-demo"
PROCESS = "process_demo"
SLOT = "classroom.lesson.actions"


def child_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Origin": ORIGIN}


class DesktopPluginUiTests(unittest.TestCase):
    def setUp(self):
        # Inherit the temp directory ACL so Windows sandbox runs can clean up fixtures.
        self.root = Path(tempfile.gettempdir()) / f"fc-plugin-ui-{uuid4().hex}"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)
        self.config = AppConfig(data_dir=self.root / "data", plugins_dir_override=self.root / "plugins")
        self.enterContext(patch.dict(os.environ, {
            "FUCKCLASSROOM_PLUGINS": f"core_ui,{ALPHA},{BETA},nav-only,bad-ui",
        }))
        self.alpha = self.write_plugin(ALPHA, keep_alive=True)
        self.write_plugin(BETA)
        self.write_plugin(DISABLED)
        self.write_plugin("nav-only", page=False)
        self.write_plugin("bad-ui", entry="ui/../outside.html")
        app = create_desktop_runtime_app(self.config, session_token=HOST_TOKEN)
        self.client = self.enterContext(TestClient(app, base_url=ORIGIN))

    def write_plugin(self, plugin_id, *, page=True, entry="ui/index.html", keep_alive=False, permissions=None):
        root = self.config.plugins_dir / plugin_id
        (root / "ui").mkdir(parents=True)
        ui = {
            "api_version": 1,
            "nav_items": [{"id": "main", "label": plugin_id}],
            "micro_slots": [
                {"id": slot_id, "slot": SLOT, "label": plugin_id, "rpc_method": method}
                for slot_id, method in (
                    ("open", f"{plugin_id}.open"), ("foreign", f"{BETA}.open" if plugin_id == ALPHA else "core.plugins.enabled"),
                    ("missing", f"{plugin_id}.missing"), ("invalid", f"{plugin_id}.invalid"),
                    ("conflict", f"{plugin_id}.conflict"), ("allowed", "core.storage.get"),
                )
            ],
            "settings_sections": [{"id": "general", "label": plugin_id, "fields": [{"type": "text"}]}],
        }
        if page:
            ui["page"] = {"entry": entry, "keep_alive": keep_alive, "media_capabilities": ["audio"]}
        manifest = {
            "id": plugin_id, "name": plugin_id, "version": "1.0.0", "api_version": PLUGIN_API_VERSION,
            "requires": [], "entry": "plugin.py", "ui": ui,
        }
        if permissions is not None:
            manifest.update(execution="process", rpc_permissions=permissions)
        (root / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
        (root / "plugin.py").write_text(
            "from fastapi import APIRouter\n"
            "from fuckclassroom.core.plugins import PluginSpec\n"
            "from fuckclassroom.plugins.process_api import json_response\n"
            "from fuckclassroom.plugins.rpc import PluginRpcError, PluginRpcInvalidParams\n"
            "def handle_request(request, context):\n"
            "    return json_response({'plugin_id': context.plugin_id})\n"
            "def services(ctx):\n"
            "    rpc = ctx.services.get('plugin_rpc')\n"
            "    def echo(call, params):\n"
            "        return {'caller': call.plugin_id, 'params': params}\n"
            "    def invalid(call, params):\n"
            "        raise PluginRpcInvalidParams('Missing test argument')\n"
            "    def conflict(call, params):\n"
            "        raise PluginRpcError('Test RPC conflict')\n"
            f"    rpc.register('{plugin_id}.open', echo)\n"
            f"    rpc.register('{plugin_id}.invalid', invalid)\n"
            f"    rpc.register('{plugin_id}.conflict', conflict)\n"
            "def routes(ctx):\n"
            "    router = APIRouter()\n"
            f"    @router.api_route('/api/v1/plugins/{plugin_id}/ping', methods=['GET', 'POST'])\n"
            "    async def ping():\n"
            f"        return {{'plugin_id': {plugin_id!r}}}\n"
            f"    @router.get('/desktop-bridge/plugins/{plugin_id}/fallback')\n"
            f"    @router.get('/plugin-ui/{plugin_id}')\n"
            f"    @router.post('/api/v1/plugins/{plugin_id}/_rpc')\n"
            "    async def runtime_route():\n"
            "        return {'runtime_only': True}\n"
            "    return router\n"
            "def build_plugin():\n"
            f"    return PluginSpec(id={plugin_id!r}, name={plugin_id!r}, route_factory=routes, service_factory=services)\n",
            encoding="utf-8",
        )
        (root / "ui" / "index.html").write_text(f"<title>{plugin_id}</title>", encoding="utf-8")
        (root / "outside.html").write_text("Private plugin file", encoding="utf-8")
        return root

    def create_view(self, plugin_id=ALPHA):
        response = self.client.post(f"{HOST}/plugins/{plugin_id}/view", headers=HOST_HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def bridge(self, plugin_id, token):
        return self.client.get(f"/desktop-bridge/plugins/{plugin_id}", headers=child_headers(token))

    def ping(self, plugin_id, token):
        return self.client.post(f"/api/v1/plugins/{plugin_id}/ping", headers=child_headers(token))

    def assert_revoked(self, view):
        self.assertEqual(self.bridge(view["plugin_id"], view["view_id"]).status_code, 403)
        self.assertEqual(self.ping(view["plugin_id"], view["scoped_plugin_token"]).status_code, 403)

    def test_discovers_enabled_level_one_and_level_two_extensions(self):
        self.assertEqual(self.client.get(f"{HOST}/ui-extensions").status_code, 401)
        response = self.client.get(f"{HOST}/ui-extensions", headers=HOST_HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        extensions = response.json()
        self.assertEqual([item["plugin_id"] for item in extensions["nav_items"]], [ALPHA, BETA, "nav-only"])
        self.assertEqual(set(extensions["micro_slots"]), {SLOT})
        self.assertEqual(extensions["micro_slots"][SLOT][0], {
            "id": "open", "slot": SLOT, "label": ALPHA, "rpc_method": f"{ALPHA}.open", "plugin_id": ALPHA,
        })
        self.assertEqual(
            [item["plugin_id"] for item in extensions["micro_slots"][SLOT] if item["id"] == "open"],
            [ALPHA, BETA, "nav-only"],
        )
        self.assertEqual(extensions["pages"], [
            {"plugin_id": ALPHA, "entry": "ui/index.html", "keep_alive": True, "media_capabilities": ["audio"]},
            {"plugin_id": BETA, "entry": "ui/index.html", "keep_alive": False, "media_capabilities": ["audio"]},
        ])
        self.assertEqual(extensions["settings_sections"], [
            {"plugin_id": plugin_id, "id": "general", "label": plugin_id, "fields": [{"type": "text"}]}
            for plugin_id in (ALPHA, BETA, "nav-only")
        ])
        for plugin_id in (DISABLED, "nav-only", "bad-ui", "unknown"):
            with self.subTest(plugin_id=plugin_id):
                self.assertEqual(self.client.post(f"{HOST}/plugins/{plugin_id}/view", headers=HOST_HEADERS).status_code, 404)

    def test_invokes_only_declared_micro_slots_with_host_authorization(self):
        base = f"{HOST}/plugins/{ALPHA}/micro-slots"
        url = f"{base}/open/invoke"
        self.assertEqual(self.client.post(url).status_code, 401)
        child = self.create_view()["scoped_plugin_token"]
        self.assertEqual(self.client.post(url, headers=child_headers(child)).status_code, 403)
        response = self.client.post(url, headers=HOST_HEADERS, json={
            "params": {"lesson": 12}, "method": f"{BETA}.open", "plugin_id": BETA,
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {
            "ok": True, "plugin_id": ALPHA, "slot_id": "open", "method": f"{ALPHA}.open",
            "result": {"caller": ALPHA, "params": {"lesson": 12}},
        })
        self.assertEqual(self.client.post(url, headers=HOST_HEADERS).json()["result"]["params"], {})
        self.assertEqual(self.client.post(url, headers=HOST_HEADERS, json={"params": []}).status_code, 400)
        for slot_id, status in (("foreign", 403), ("missing", 404), ("undeclared", 404), ("invalid", 400), ("conflict", 409)):
            with self.subTest(slot_id=slot_id):
                response = self.client.post(f"{base}/{slot_id}/invoke", headers=HOST_HEADERS, json={})
                self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(self.client.post(url.replace(ALPHA, DISABLED), headers=HOST_HEADERS).status_code, 404)

    def test_page_rpc_uses_scoped_identity_and_permissions(self):
        url = f"/api/v1/plugins/{ALPHA}/_rpc"
        body = {"method": f"{ALPHA}.open", "params": {"item": [1, None]}}
        self.assertEqual(self.client.post(url, json=body).status_code, 401)
        view = self.create_view()
        scoped = child_headers(view["scoped_plugin_token"])
        for headers in (scoped, HOST_HEADERS):
            response = self.client.post(url, headers=headers, json=body)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), {"ok": True, "result": {"caller": ALPHA, "params": body["params"]}})
            self.assertEqual(self.client.post(url, headers=headers, json={"method": f"{BETA}.open"}).status_code, 403)
        self.assertEqual(self.client.post(url, headers=scoped, json={"method": f"{ALPHA}.missing"}).status_code, 404)
        self.assertEqual(self.client.post(url, headers=scoped, json={**body, "params": None}).status_code, 400)
        self.assertEqual(self.client.post(url.replace(ALPHA, BETA), headers=scoped, json=body).status_code, 403)
        self.assertEqual(self.client.post(url, headers=child_headers(view["view_id"]), json=body).status_code, 403)
        self.assertEqual(self.client.put(url, headers=scoped, json=body).status_code, 403)
        self.create_view()
        self.assertEqual(self.client.post(url, headers=scoped, json=body).status_code, 403)

    def test_process_plugins_require_declared_permissions_for_both_rpc_routes(self):
        self.write_plugin(PROCESS, permissions=["core.storage.get", f"{PROCESS}.missing"])
        with patch.dict(os.environ, {"FUCKCLASSROOM_PLUGINS": f"core_ui,{PROCESS}"}):
            app = create_desktop_runtime_app(self.config, session_token=HOST_TOKEN)
            with TestClient(app, base_url=ORIGIN) as client:
                rpc_registry = app._reloadable._current.app.state.plugin_rpc
                rpc_registry.register(f"{PROCESS}.open", lambda _context, _params: "registered")
                host_base = f"{HOST}/plugins/{PROCESS}"
                view = client.post(f"{host_base}/view", headers=HOST_HEADERS).json()
                scoped = child_headers(view["scoped_plugin_token"])
                bridge = f"/api/v1/plugins/{PROCESS}/_rpc"
                for slot, method, status in (
                    ("allowed", "core.storage.get", 200), ("foreign", "core.plugins.enabled", 403),
                    ("open", f"{PROCESS}.open", 403), ("missing", f"{PROCESS}.missing", 404),
                ):
                    with self.subTest(slot=slot):
                        params = {"key": "missing", "default": 7}
                        invoke = client.post(f"{host_base}/micro-slots/{slot}/invoke", headers=HOST_HEADERS, json={"params": params})
                        rpc = client.post(bridge, headers=scoped, json={"method": method, "params": params})
                        self.assertEqual(invoke.status_code, status, invoke.text)
                        self.assertEqual(rpc.status_code, status, rpc.text)
                        if status == 200:
                            self.assertEqual(invoke.json()["result"], 7)
                            self.assertEqual(rpc.json(), {"ok": True, "result": 7})

    def test_serves_ui_assets_with_csp_and_blocks_traversal(self):
        url = urlsplit(self.create_view()["plugin_ui_url"])
        response = self.client.get(url.path)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.text, f"<title>{ALPHA}</title>")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        csp = response.headers["Content-Security-Policy"].split("; ")
        self.assertEqual(set(csp), {
            "default-src 'none'", f"script-src {ORIGIN}", f"style-src {ORIGIN} 'unsafe-inline'",
            f"connect-src {ORIGIN}", f"img-src {ORIGIN} data: blob:", f"media-src {ORIGIN} blob:",
            "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'",
        })
        self.assertEqual(self.client.head(url.path).content, b"")
        for path in (
            "%2e%2e/outside.html", "%2e%2e%5coutside.html", "%2foutside.html",
            "subdir/%2e%2e/%2e%2e/outside.html", "%252e%252e/outside.html", "index.html%3a%24DATA",
        ):
            with self.subTest(path=path):
                self.assertIn(self.client.get(f"/plugin-ui/{ALPHA}/{path}").status_code, (403, 404))
        self.assertEqual(self.client.get(f"/plugin-ui/{DISABLED}/index.html").status_code, 404)
        self.assertEqual(self.client.get(url.path, headers={"Host": "untrusted.test"}).status_code, 400)

    def test_rejects_a_symlink_to_another_directory(self):
        outside = self.root / "private"
        outside.mkdir()
        (outside / "hidden.html").write_text("private", encoding="utf-8")
        link = self.alpha / "ui" / "escaped"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            if os.name != "nt":
                raise
            # NTFS junctions test the same resolution boundary without a symlink privilege.
            try:
                result = subprocess.run(
                    ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True,
                )
            except OSError:
                self.skipTest(f"Directory links are unavailable: {exc}")
            if result.returncode:
                self.skipTest(f"Directory links are unavailable: {exc}")
        self.assertIn(self.client.get(f"/plugin-ui/{ALPHA}/escaped/hidden.html").status_code, (403, 404))

    def test_view_theme_and_credentials_are_scoped_to_the_exact_view(self):
        alpha = self.create_view()
        beta = self.create_view(BETA)
        self.assertTrue(alpha["keep_alive"])
        self.assertFalse(beta["keep_alive"])
        self.assertEqual(alpha["plugin_id"], ALPHA)
        self.assertRegex(alpha["view_id"], r"^[0-9a-f]{64}$")
        self.assertRegex(alpha["scoped_plugin_token"], r"^[0-9a-f]{64}$")
        self.assertEqual(len({alpha["view_id"], alpha["scoped_plugin_token"], beta["view_id"], beta["scoped_plugin_token"]}), 4)
        self.assertEqual(alpha["plugin_ui_url"], f"{ORIGIN}/plugin-ui/{ALPHA}/index.html#child={alpha['view_id']}")

        config = {"theme": "dark", "tokens": {"--bg": "#000000"}}
        url = f"{HOST}/plugins/{ALPHA}/views/{alpha['view_id']}"
        self.assertEqual(self.client.put(url, json=config, headers=HOST_HEADERS).status_code, 204)
        self.assertEqual(self.bridge(ALPHA, alpha["view_id"]).json(), {
            **config, "scopedToken": alpha["scoped_plugin_token"], "pluginId": ALPHA,
            "runtimeGeneration": alpha["runtime_generation"],
        })
        self.assertEqual(self.bridge(BETA, beta["view_id"]).json()["theme"], "light")
        self.assertEqual(self.bridge(BETA, alpha["view_id"]).status_code, 403)
        self.assertEqual(self.bridge(ALPHA, alpha["scoped_plugin_token"]).status_code, 403)
        self.assertEqual(self.bridge(ALPHA, HOST_TOKEN).status_code, 403)
        self.assertEqual(self.client.put(url, json=config, headers=child_headers(alpha["view_id"])).status_code, 403)

    def test_child_endpoints_cannot_fall_through_to_runtime_routes(self):
        view = self.create_view()
        response = self.client.get(f"/desktop-bridge/plugins/{ALPHA}/fallback", headers=child_headers(view["view_id"]))
        self.assertEqual(response.status_code, 404)
        self.assertIn(self.client.get(f"/plugin-ui/{ALPHA}").status_code, (403, 404))

    def test_scoped_api_excludes_other_plugins_and_host_routes(self):
        view = self.create_view()
        token = view["scoped_plugin_token"]
        response = self.ping(ALPHA, token)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"plugin_id": ALPHA})
        self.assertEqual(self.ping(ALPHA, view["view_id"]).status_code, 403)
        self.assertEqual(self.ping(BETA, token).status_code, 403)
        for path in ("/api/v1/settings", "/api/v1/accounts", f"{HOST}/ui-extensions", "/api/v1/plugins/registry"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path, headers=child_headers(token)).status_code, 403)
        self.assertEqual(self.client.get(f"{HOST}/ui-extensions", headers=child_headers(HOST_TOKEN)).status_code, 403)
        self.assertEqual(self.client.post(
            f"/api/v1/plugins/{ALPHA}/enabled", headers=child_headers(token), json={"enabled": False},
        ).status_code, 403)
        self.assertEqual(self.ping(ALPHA, token).status_code, 200)

    def test_rotation_and_revocation_only_invalidate_the_target_view(self):
        first = self.create_view()
        beta = self.create_view(BETA)
        rotated = self.create_view()
        self.assert_revoked(first)
        old_url = f"{HOST}/plugins/{ALPHA}/views/{first['view_id']}"
        self.assertEqual(self.client.delete(old_url, headers=HOST_HEADERS).status_code, 404)
        self.assertEqual(self.ping(ALPHA, rotated["scoped_plugin_token"]).status_code, 200)

        url = f"{HOST}/plugins/{ALPHA}/views/{rotated['view_id']}"
        self.assertEqual(self.client.delete(url, headers=HOST_HEADERS).status_code, 204)
        self.assert_revoked(rotated)
        self.assertEqual(self.ping(BETA, beta["scoped_plugin_token"]).status_code, 200)

    def test_runtime_reload_revokes_all_views(self):
        alpha = self.create_view()
        beta = self.create_view(BETA)
        self.assertEqual(self.client.post("/api/v1/runtime/reload", headers=HOST_HEADERS).status_code, 200)
        generation = alpha["runtime_generation"]
        deadline = time.monotonic() + 5
        while generation == alpha["runtime_generation"] and time.monotonic() < deadline:
            generation = self.client.get("/api/v1/health", headers=HOST_HEADERS).json()["runtime_generation"]
            if generation == alpha["runtime_generation"]:
                time.sleep(0.01)
        self.assertGreater(generation, alpha["runtime_generation"])
        self.assert_revoked(alpha)
        self.assert_revoked(beta)
        fresh = self.create_view()
        self.assertEqual(fresh["runtime_generation"], generation)
        self.assertEqual(self.ping(ALPHA, fresh["scoped_plugin_token"]).status_code, 200)


if __name__ == "__main__":
    unittest.main()

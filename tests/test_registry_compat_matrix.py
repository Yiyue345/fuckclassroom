from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from fuckclassroom.core.config import AppConfig, PROJECT_ROOT
from fuckclassroom.core.plugins import PLUGIN_API_VERSION
from fuckclassroom.plugins.manager import PluginManager
from fuckclassroom.plugins.registry_client import PluginRegistryClient, PluginRegistryError


REGISTRY_BASE = "https://registry.example/api/v1/"
LEGACY = {}
DUAL_MODE = {"ui_api_version": 1, "ui_modes": ["web", "desktop"]}
DESKTOP_ONLY = {"ui_api_version": 1, "ui_modes": ["desktop"]}
DESKTOP_ONLY_V2 = {"ui_api_version": 2, "desktop_only": True}


class RegistryCompatibilityTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.manager = PluginManager(AppConfig(data_dir=Path(temp.name)))

    def client(self, mode: str = "auto", **kwargs) -> PluginRegistryClient:
        return PluginRegistryClient(self.manager, REGISTRY_BASE + "registry.json", client_mode=mode, **kwargs)

    def test_metadata_redirect_checks_every_hop_before_contacting_the_target(self):
        received = []
        origin_paths = []

        class Target(BaseHTTPRequestHandler):
            def do_GET(self):
                received.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *_args):
                pass

        def serve(handler):
            server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), handler))
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            self.addCleanup(thread.join, 2)
            self.addCleanup(server.shutdown)
            return f"http://127.0.0.1:{server.server_port}"

        target = serve(Target)

        class Origin(Target):
            def do_GET(self):
                origin_paths.append(self.path)
                self.send_response(302)
                destination = "/next" if self.path == "/registry.json" else f"{target}/disallowed"
                self.send_header("Location", destination)
                self.end_headers()

        client = PluginRegistryClient(self.manager, serve(Origin) + "/registry.json")
        with self.assertRaisesRegex(PluginRegistryError, "Origin"):
            client._fetch_json(client.registry_url)
        self.assertEqual(origin_paths, ["/registry.json", "/next"])
        self.assertEqual(received, [])
        # Substitute only the initial GitHub URL check to exercise the real
        # artifact redirect handler over a local connection.
        with (
            patch.object(client, "_validate_artifact_url"),
            self.assertRaisesRegex(PluginRegistryError, "Artifact 重定向"),
        ):
            client._download_artifact(
                plugin_id="demo", version="1.0.0", publisher="publisher",
                artifact={"filename": "demo-1.0.0.zip", "url": client.registry_url.replace("registry.json", "demo.zip"),
                          "size": 1, "sha256": "0" * 64},
            )
        self.assertEqual(origin_paths[-1], "/demo.zip")
        self.assertEqual(received, [])

    def registry(self, *versions: tuple[str, dict]) -> dict:
        records = {
            "registry.json": {"schema_version": 1, "index": "index.json"},
            "index.json": {
                "schema_version": 1,
                "plugins": [{"id": "demo", "detail": "plugins/demo.json"}],
            },
            "plugins/demo.json": {"id": "demo", "versions": []},
        }
        for version, capabilities in versions:
            detail = f"plugins/demo/{version}.json"
            records["plugins/demo.json"]["versions"].append({
                "version": version, "channel": "stable", "detail": detail,
            })
            records[detail] = {
                "plugin_id": "demo", "version": version, "channel": "stable",
                "runtime": {"api_version": PLUGIN_API_VERSION, **capabilities},
            }
        return {REGISTRY_BASE + path: record for path, record in records.items()}

    def test_bidirectional_web_and_desktop_matrix(self) -> None:
        cases = (
            (LEGACY, ("compatible", "web"), ("web_only_headless", "headless_only")),
            (DUAL_MODE, ("compatible", "web"), ("compatible", "desktop")),
            (DESKTOP_ONLY, ("desktop_only_incompatible", "none"), ("compatible", "desktop")),
            (DESKTOP_ONLY_V2, ("desktop_only_incompatible", "none"), ("ui_api_incompatible", "none")),
        )
        for capabilities, web, desktop in cases:
            compatibility_states = {
                "desktop_only_incompatible": ("error", "✕ 仅支持桌面端"),
                "ui_api_incompatible": ("error", "✕ 插件 UI API 不兼容"),
                "web_only_headless": ("warning", "⚠ 仅无头服务（无桌面 UI）"),
                "compatible": ("success", "✓ 兼容"),
            }
            for client_mode, (state, support) in (("web", web), ("desktop", desktop)):
                with self.subTest(mode=client_mode, capabilities=capabilities):
                    client = self.client(client_mode)
                    runtime = {"api_version": PLUGIN_API_VERSION, **capabilities}
                    self.assertEqual(client._runtime_compatibility(runtime)["compatible"], support != "none")
                    with patch.object(client, "_fetch_json", side_effect=self.registry(
                        ("1.0.0", capabilities),
                    ).__getitem__):
                        plan = client.resolve_install_plan("demo")
                        catalog_row, = client.catalog()
                    expected_action = "unavailable" if support == "none" else "install"
                    self.assertEqual(plan.action, expected_action)
                    self.assertEqual(plan.compatibility_state, state)
                    self.assertEqual(plan.ui_support, support)
                    self.assertEqual(plan.to_public_dict(), catalog_row)
                    self.assertEqual(
                        (plan.compatibility_severity, plan.compatibility_label),
                        compatibility_states[state],
                    )
                    if state == "web_only_headless":
                        self.assertEqual(
                            plan.compatibility_message,
                            "该版本仅含旧版 Web 界面，在桌面端仅可运行后台服务/RPC 能力",
                        )
                    if state == "desktop_only_incompatible":
                        self.assertIn("0.2.0 Web 客户端", plan.compatibility_message)

    def test_web_selects_older_web_release_and_desktop_prefers_highest_supported_ui(self) -> None:
        records = self.registry(
            ("3.0.0", DESKTOP_ONLY_V2), ("2.0.0", DESKTOP_ONLY), ("1.0.0", DUAL_MODE),
        )
        for mode, expected in (("web", "1.0.0"), ("desktop", "2.0.0")):
            with self.subTest(mode=mode):
                client = self.client(mode)
                with patch.object(client, "_fetch_json", side_effect=records.__getitem__):
                    self.assertEqual(client.resolve_install_plan("demo").target_version, expected)

    def test_desktop_prefers_supported_ui_over_newer_headless_and_falls_back_if_needed(self) -> None:
        client = self.client("desktop")
        for lower, version, support in (
            (DUAL_MODE, "1.0.0", "desktop"),
            (LEGACY, "2.0.0", "headless_only"),
        ):
            with self.subTest(lower=lower):
                records = self.registry(
                    ("3.0.0", DESKTOP_ONLY_V2), ("2.0.0", LEGACY), ("1.0.0", lower),
                )
                with patch.object(client, "_fetch_json", side_effect=records.__getitem__):
                    plan = client.resolve_install_plan("demo")
                self.assertEqual((plan.target_version, plan.ui_support), (version, support))

    def test_explicit_web_only_mode_takes_precedence_over_desktop_api_metadata(self) -> None:
        runtime = {"api_version": PLUGIN_API_VERSION, "ui_modes": ["web"], "ui_api_version": 1}
        self.assertEqual(self.client("web")._runtime_compatibility(runtime)["ui_support"], "web")
        self.assertEqual(
            self.client("desktop")._runtime_compatibility(runtime)["ui_support"], "headless_only"
        )

    def test_backend_api_gates_desktop_ui_and_configured_ui_version_is_used(self) -> None:
        client = self.client("desktop", supported_ui_api_version=2)
        runtime = {"api_version": PLUGIN_API_VERSION, **DESKTOP_ONLY_V2}
        self.assertEqual(client._runtime_compatibility(runtime)["ui_support"], "desktop")
        runtime["api_version"] += 1
        self.assertEqual(client._runtime_compatibility(runtime)["state"], "plugin_api_incompatible")

    def test_auto_mode_detects_environment_and_explicit_mode_overrides(self) -> None:
        with patch.dict(os.environ):
            os.environ.pop("FC_CLIENT_MODE", None)
            os.environ.pop("FC_SESSION_TOKEN", None)
            self.assertEqual(self.client().client_mode, "web")
            with patch.dict(os.environ, {"FC_CLIENT_MODE": "desktop"}):
                self.assertEqual(self.client().client_mode, "desktop")
                self.assertEqual(self.client("web").client_mode, "web")
            with patch.dict(os.environ, {"FC_SESSION_TOKEN": "test-token"}):
                self.assertEqual(self.client().client_mode, "desktop")


class RegistryArtifactTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        script = PROJECT_ROOT / "examples" / "plugin-template" / "scripts" / "build_registry_artifact.py"
        spec = importlib.util.spec_from_file_location("template_build_registry_artifact", script)
        self.builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.builder)
        self.builder.ROOT = self.root
        (self.root / "plugin.py").write_text("VALUE = 1\n", encoding="utf-8")
        self.manifest = {
            "id": "demo", "version": "1.0.0", "api_version": 1, "execution": "in_process",
            "entry": "plugin.py", "rpc_permissions": [], "requires": ["core_ui"],
        }
        self.html = self.root / "ui" / "pages" / "index.html"
        self.html.parent.mkdir(parents=True)
        self.html.write_text("<!doctype html>", encoding="utf-8")

    def build(self) -> tuple[Path, Path]:
        (self.root / "plugin.json").write_text(json.dumps(self.manifest), encoding="utf-8")
        archive, checksum = self.builder.build("1.0.0-beta.1")
        self.assertEqual(
            checksum.read_text(encoding="utf-8"),
            f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n",
        )
        return archive, checksum

    def test_manifest_without_ui_still_packages_exactly_two_files(self) -> None:
        archive, _ = self.build()
        with zipfile.ZipFile(archive) as zf:
            self.assertEqual(zf.namelist(), ["plugin.json", "plugin.py"])

    def test_ui_manifest_packages_nested_assets_and_declared_entry(self) -> None:
        self.manifest["ui"] = {"api_version": 1, "page": {"entry": "ui/pages/index.html"}}
        self.manifest.update(ui_modes=["desktop", "web"], desktop_only=False)
        (self.root / "ui" / "app.js").write_text("export {};", encoding="utf-8")
        archive, _ = self.build()
        with zipfile.ZipFile(archive) as zf:
            self.assertEqual(set(zf.namelist()), {
                "plugin.json", "plugin.py", "ui/pages/index.html", "ui/app.js",
            })
            self.assertEqual(zf.read("ui/pages/index.html"), b"<!doctype html>")
            self.assertEqual(json.loads(zf.read("plugin.json"))["version"], "1.0.0-beta.1")
        manager = PluginManager(AppConfig(data_dir=self.root / "data"))
        manifest = manager._read_external_manifest(self.root)
        self.assertEqual(manifest.ui_api_version, 1)
        self.assertEqual(manifest.ui_modes, ("desktop", "web"))
        self.assertFalse(manifest.desktop_only)

    def test_missing_or_outside_page_entry_is_rejected(self) -> None:
        for entry in ("ui/missing.html", "plugin.py", "ui/pages/../pages/index.html"):
            with self.subTest(entry=entry):
                self.manifest["ui"] = {"api_version": 1, "page": {"entry": entry}}
                with self.assertRaisesRegex(ValueError, r"ui\.page\.entry"):
                    self.build()

    def test_symlinks_and_symlinked_directories_are_not_packaged(self) -> None:
        self.manifest["ui"] = {"api_version": 1, "page": {"entry": "ui/pages/index.html"}}
        linked_file = self.root / "ui" / "linked.html"
        linked_dir = self.root / "ui" / "linked-dir"
        try:
            linked_file.symlink_to(self.html)
            linked_dir.symlink_to(self.html.parent, target_is_directory=True)
        except OSError:
            # Windows may disallow symlink creation for the test process.
            if not linked_file.is_symlink():
                linked_file.touch()
            if not linked_dir.is_symlink():
                linked_dir.mkdir()
                (linked_dir / "excluded.css").touch()
            is_symlink = Path.is_symlink
            with patch.object(Path, "is_symlink", lambda path: (
                path in (linked_file, linked_dir) or is_symlink(path)
            )):
                archive, _ = self.build()
        else:
            archive, _ = self.build()
        with zipfile.ZipFile(archive) as zf:
            self.assertEqual(set(zf.namelist()), {"plugin.json", "plugin.py", "ui/pages/index.html"})

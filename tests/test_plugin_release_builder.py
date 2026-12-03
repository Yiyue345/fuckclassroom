from __future__ import annotations

import hashlib
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fuckclassroom.core.config import AppConfig
from fuckclassroom.core.plugins import PluginRegistry
from fuckclassroom.desktop_plugin_ui import _discover, _UI_SPEC
from fuckclassroom.plugins.core_ui.plugin import build_plugin as build_core
from fuckclassroom.plugins.core_ui.services import _SETTINGS_FIELDS
from fuckclassroom.plugins.manager import PluginManager
from fuckclassroom.plugins.process_worker import _load_module
from fuckclassroom.web.app import create_app
from scripts import build_all_plugins as batch_release
from scripts import build_plugin_release as release
from tests.test_protocol_schemas import _errors


ROOT = Path(__file__).resolve().parents[1]
OFFICIAL = ROOT / "fuckclassroom" / "plugins"
SCHEMA = json.loads((ROOT / "schemas/plugin-ui/v1/manifest.schema.json").read_text(encoding="utf-8"))
PLUGINS = {
    "classroom": (
        [("课程录播", "book-open", "/classroom"), ("文件管理", "folder", "/downloads")],
        True, ["video", "audio", "hls", "download"],
        {"classroom.download_lesson": "classroom.lesson.actions"},
    ),
    "processing": (
        [("文字提取与输出", "file-text", "/outputs")], False, [],
        {"processing.extract_lesson": "classroom.lesson.actions"},
    ),
    "transcription": (
        [("本地语音转写", "mic", "/transcription")], False, [],
        {"transcription.status": "transcription.actions",
         "transcription.download_model": "transcription.actions"},
    ),
    "ocr": (
        [("PPT 文字识别", "scan-text", "/ocr")], False, ["image"],
        {"ocr.status": "ocr.actions"},
    ),
    "ai_summary": (
        [("AI 课程总结", "sparkles", "/ai-summary")], False, [],
        {"ai_summary.summarize_lesson": "processing.output.actions"},
    ),
    "attendance": (
        [("签到与课堂派", "qr-code", "/attendance")], False, ["image"],
        {"attendance.verify_ketangpai": "accounts.actions"},
    ),
    "course_selection": (
        [("选课中心", "calendar-check", "/course-selection")], True, [],
        {"course_selection.refresh_info": "course_selection.actions",
         "course_selection.toggle_hy2": "course_selection.actions"},
    ),
    "lab_selection": (
        [("实验课选课", "flask-conical", "/lab-selection")], False, [],
        {"lab_selection.status": "lab_selection.actions"},
    ),
}


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


class ReleaseTestCase(unittest.TestCase):
    def setUp(self):
        # Inherit the parent ACL on Windows so sandbox runs can clean up the files.
        self.root = Path(tempfile.gettempdir()) / f"fc-plugin-release-test-{uuid4().hex}"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)


class OfficialManifestTests(ReleaseTestCase):
    def test_manifests_match_schema_runtime_and_plugin_specs(self):
        manager = PluginManager(AppConfig(data_dir=self.root))
        for plugin_id, (navigation, keep_alive, media, slots) in PLUGINS.items():
            with self.subTest(plugin=plugin_id):
                source = OFFICIAL / plugin_id
                manifest = read_json(source / "plugin.json")
                self.assertEqual(list(_errors(manifest, SCHEMA, SCHEMA)), [])
                ui = manifest["ui"]
                self.assertEqual(_UI_SPEC.validate_python(ui, strict=True), ui)
                descriptor = manager._read_external_manifest(source)
                module = importlib.import_module(f"fuckclassroom.plugins.{plugin_id}.plugin")
                spec = module.build_plugin()
                self.assertEqual(
                    (descriptor.id, descriptor.name, descriptor.order, descriptor.requires, descriptor.api_version),
                    (spec.id, spec.name, spec.order, spec.requires, spec.api_version),
                )
                self.assertEqual(
                    [(item["label"], item["icon"], item["route"]) for item in ui["nav_items"]],
                    navigation,
                )
                self.assertEqual(ui["page"], {
                    "entry": "ui/index.html", "keep_alive": keep_alive, "media_capabilities": media,
                })
                self.assertEqual(
                    {item["rpc_method"]: item["slot"] for item in ui["micro_slots"]}, slots,
                )
                self.assertEqual(len({item["id"] for item in ui["micro_slots"]}), len(slots))
                self.assertEqual(ui["settings_sections"], [
                    {"id": panel.key, "label": panel.label, "fields": list(_SETTINGS_FIELDS[key])}
                    for panel in spec.settings_panels if (key := (plugin_id, panel.key)) in _SETTINGS_FIELDS
                ])

    def test_packaged_manifests_are_discovered_and_slots_are_registered(self):
        config = AppConfig(data_dir=self.root / "app")
        manager = PluginManager(config)
        vite = self.root / "vite"
        vite.mkdir()
        (vite / "index.html").write_text("<main>Plugin UI</main>", encoding="utf-8")
        specs = [build_core()]
        for plugin_id in PLUGINS:
            with self.subTest(plugin=plugin_id):
                source = self.root / "source" / plugin_id
                shutil.copytree(OFFICIAL / plugin_id, source, ignore=shutil.ignore_patterns("__pycache__"))
                archive, _, record = release.build(
                    source, "0.1.0-beta.1", self.root / "releases" / plugin_id,
                    ui_dist=vite, channel="beta",
                )
                installed = config.plugins_dir / plugin_id
                installed.mkdir(parents=True)
                manager._safe_extract_zip(archive, installed)
                descriptor = manager._read_external_manifest(installed)
                fragment = read_json(record)
                manager._validate_registry_expectations(
                    descriptor, expected_id=fragment["plugin_id"], expected_version=fragment["version"],
                    expected_runtime=fragment["runtime"],
                )
                specs.append(manager.load_spec(descriptor))
                if (installed / "worker.py").is_file():
                    worker = _load_module(plugin_id, installed, "worker.py")
                    self.assertTrue(callable(worker.handle_call))

        # Use the actual service factories and registrations without starting
        # the workers or requiring optional inference packages on this machine.
        with patch("fuckclassroom.web.app.build_plugin_registry", return_value=PluginRegistry(specs)):
            state = create_app(config, headless=True).state
        installed_ui = _discover(state)
        self.assertEqual(set(installed_ui), set(PLUGINS))
        for plugin_id, plugin in installed_ui.items():
            with self.subTest(plugin=plugin_id):
                self.assertTrue((plugin.root / plugin.spec["page"]["entry"]).is_file())
                for slot in plugin.spec["micro_slots"]:
                    method = slot["rpc_method"]
                    self.assertTrue(method.startswith(f"{plugin_id}."))
                    self.assertIn(method, state.plugin_rpc.methods)


class BatchReleaseTests(ReleaseTestCase):
    def test_index_swap_failure_preserves_existing_artifacts(self):
        plugins = ["attendance", "classroom"]
        output = self.root / "releases"
        for plugin_id in plugins:
            shutil.copytree(OFFICIAL / plugin_id, self.root / "fuckclassroom/plugins" / plugin_id,
                            ignore=shutil.ignore_patterns("__pycache__"))
            dist = self.root / "plugins-ui" / plugin_id / "dist"
            dist.mkdir(parents=True)
            (dist / "index.html").write_text("<main>Existing plugin UI</main>", encoding="utf-8")

        with patch.object(batch_release, "ROOT", self.root):
            index = batch_release.build_all("0.3.0", output, plugins=plugins)
            original_index = index.read_bytes()
            entries = json.loads(original_index)["releases"]
            original_files = {
                output / entry[key]: (output / entry[key]).read_bytes()
                for entry in entries for key in ("archive", "checksum", "release_record")
            }
            for plugin_id in plugins:
                page = self.root / "plugins-ui" / plugin_id / "dist/index.html"
                page.write_text("<main>Changed plugin UI</main>", encoding="utf-8")

            original_replace = Path.replace

            def fail_index_swap(source, destination):
                if destination == index:
                    raise OSError("injected index swap failure")
                return original_replace(source, destination)

            with patch.object(Path, "replace", fail_index_swap):
                with self.assertRaisesRegex(OSError, "injected index swap failure"):
                    batch_release.build_all("0.3.0", output, plugins=plugins)

            self.assertEqual(index.read_bytes(), original_index)
            self.assertEqual({path: path.read_bytes() for path in original_files}, original_files)
            for entry in entries:
                archive = output / entry["archive"]
                digest = hashlib.sha256(archive.read_bytes()).hexdigest()
                self.assertEqual(read_json(output / entry["release_record"])["artifact"]["sha256"], digest)
                self.assertEqual((output / entry["checksum"]).read_text(encoding="ascii"),
                                 f"{digest}  {archive.name}\n")

            # A retry can reuse the complete batch left by the failed index swap.
            self.assertEqual(batch_release.build_all("0.3.0", output, plugins=plugins), index)
            new_entries = read_json(index)["releases"]
            self.assertEqual([entry["plugin_id"] for entry in new_entries], plugins)
            self.assertTrue(all(output / entry["archive"] not in original_files for entry in new_entries))
            self.assertEqual({path: path.read_bytes() for path in original_files}, original_files)


class ReleaseBuilderTests(ReleaseTestCase):
    def setUp(self):
        super().setUp()
        self.plugin = self.root / "plugin"
        self.plugin.mkdir()
        self.out = self.plugin / "release"
        self.vite = self.root / "vite-dist"
        self.manifest = {
            "id": "sample_plugin",
            "name": "Sample Plugin",
            "version": "0.1.0",
            "api_version": 1,
            "app_requires": ">=0.3",
            "requires": ["core_ui"],
            "python_requires": [{"requirement": "Pillow>=10", "import": "PIL", "optional": True}],
            "execution": "in_process",
            "entry": "plugin.py",
            "rpc_permissions": [],
            "ui_modes": ["desktop", "web"],
            "ui": {"api_version": 1, "page": {"entry": "ui/index.html"}},
        }
        self.write_manifest()
        (self.plugin / "plugin.py").write_text("def build_plugin():\n    pass\n", encoding="utf-8")

    def write_manifest(self, **overrides):
        (self.plugin / "plugin.json").write_text(
            json.dumps({**self.manifest, **overrides}), encoding="utf-8",
        )

    def write_asset(self, name, content, *, dist=False):
        directory = self.vite if dist else self.plugin / "ui"
        asset = directory / name
        asset.parent.mkdir(parents=True, exist_ok=True)
        asset.write_text(content, encoding="utf-8")
        return asset

    def build(self, version="0.1.0", **options):
        return release.build(self.plugin, version, self.out, **options)

    def test_cli_merges_vite_dist_and_builds_reproducible_outputs(self):
        self.vite = self.plugin / "vite-dist"
        self.write_asset("assets/common.css", "body { color: black; }")
        self.write_asset("index.html", "old page")
        self.write_asset("index.html", '<script type="module" src="./assets/app.js"></script>', dist=True)
        script = self.write_asset("assets/app.js", 'fetch("https://api.example.invalid/info");', dist=True)
        version = "1.2.3-beta.1+build.01"
        command = [
            sys.executable, "-B", str(ROOT / "scripts" / "build_plugin_release.py"),
            "--plugin-dir", str(self.plugin), "--version", version,
            "--out-dir", str(self.out), "--ui-dist", str(self.vite), "--channel", "beta",
        ]
        result = subprocess.run(command, cwd=self.root, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        archive = self.out / f"sample_plugin-{version}.zip"
        checksum = archive.with_name(archive.name + ".sha256")
        record = self.out / "release-record.json"
        paths = (archive, checksum, record)
        original = [path.read_bytes() for path in paths]
        os.utime(script, (123456789, 123456789))
        self.assertEqual(self.build(version, channel="beta", ui_dist=self.vite), paths)
        self.assertEqual([path.read_bytes() for path in paths], original)
        with zipfile.ZipFile(archive) as bundle:
            self.assertIsNone(bundle.testzip())
            self.assertEqual(bundle.namelist(), [
                "plugin.json", "plugin.py", "ui/assets/app.js", "ui/assets/common.css", "ui/index.html",
            ])
            self.assertEqual({entry.date_time for entry in bundle.infolist()}, {(1980, 1, 1, 0, 0, 0)})
            self.assertIn(b"./assets/app.js", bundle.read("ui/index.html"))
            self.assertEqual(json.loads(bundle.read("plugin.json"))["version"], version)
        self.assertEqual(read_json(self.plugin / "plugin.json"), self.manifest)
        digest = hashlib.sha256(original[0]).hexdigest()
        self.assertEqual(original[1], f"{digest}  {archive.name}\n".encode())
        self.assertEqual(read_json(record), {
            "plugin_id": "sample_plugin", "version": version, "channel": "beta",
            "runtime": {
                "api_version": 1, "app_requires": ">=0.3", "requires": ["core_ui"],
                "execution": "in_process", "entry": "plugin.py",
                "python_requires": self.manifest["python_requires"],
                "ui_api_version": 1, "ui_modes": ["desktop", "web"],
            },
            "artifact": {"filename": archive.name, "sha256": digest, "size_bytes": len(original[0])},
        })

    def test_missing_page_and_headless_fallback(self):
        self.write_asset("assets/old.js", "export {};")
        with self.assertRaisesRegex(release.ReleaseError, "ui.page.entry is missing"):
            self.build()
        self.write_asset("assets/new.js", "export {};", dist=True)
        with self.assertRaisesRegex(release.ReleaseError, "ui.page.entry is missing"):
            self.build(ui_dist=self.vite, allow_headless_only=True)
        archive, _, record = self.build(allow_headless_only=True)
        with zipfile.ZipFile(archive) as bundle:
            self.assertEqual(bundle.namelist(), ["plugin.json", "plugin.py"])
            packaged = json.loads(bundle.read("plugin.json"))
        self.assertNotIn("ui", packaged)
        self.assertEqual(packaged["ui_modes"], ["web"])
        self.assertEqual(read_json(self.plugin / "plugin.json"), self.manifest)
        runtime = read_json(record)["runtime"]
        self.assertIsNone(runtime["ui_api_version"])
        self.assertEqual(runtime["ui_modes"], ["web"])

        self.write_asset("index.html", "<main>Local UI</main>")
        archive, _, record = self.build(allow_headless_only=True)
        with zipfile.ZipFile(archive) as bundle:
            self.assertIn("ui/index.html", bundle.namelist())
        self.assertEqual(read_json(record)["runtime"]["ui_api_version"], 1)

    def test_no_page_and_no_ui_manifests_are_supported(self):
        self.write_manifest(ui={"api_version": 1, "nav_items": [{"id": "main", "label": "Main"}]})
        _, _, record = self.build()
        self.assertEqual(read_json(record)["runtime"]["ui_api_version"], 1)
        self.manifest.pop("ui")
        self.manifest.pop("ui_modes")
        self.write_manifest()
        self.assertEqual(read_json(self.build()[2])["runtime"]["ui_modes"], [])

    def test_rejects_external_styles_scripts_and_fonts(self):
        cases = [
            ("index.html", "<SCRIPT\ntype=module SRC='HTTPS://assets.invalid/loader'></SCRIPT>"),
            ("index.html", '<link rel="stylesheet" href="&#x68;ttps://assets.invalid/styles">'),
            ("index.html", "<link rel=modulepreload href=//assets.invalid/bundle>"),
            ("index.html", '<style>@import "https://assets.invalid/theme";</style>'),
            ("style.css", "@import url( 'http://assets.invalid/theme' );"),
            ("style.css", '@import /* theme */ "https://assets.invalid/theme";'),
            ("style.css", '@font-face {src: url("https://assets.invalid/font")}'),
            ("main.mjs", 'import("https://assets.invalid/module")'),
            ("main.mjs", 'export * from "http://assets.invalid/module"'),
            ("main.js", 'const url = "https://assets.invalid/font.woff2";'),
            ("main.js", 'const url = "https://unpkg.com/package";'),
            ("main.js", 'const url = "https://cdn.jsdelivr.net/npm/package";'),
            ("main.js", 'const url = "https://cdnjs.cloudflare.com/ajax/libs/package";'),
            ("main.js", 'const url = "https://fonts.googleapis.com/css2";'),
        ]
        for name, content in cases:
            with self.subTest(name=name, content=content):
                self.write_asset("index.html", "<main>Local UI</main>")
                asset = self.write_asset(name, content)
                with self.assertRaisesRegex(release.ReleaseError, f"External UI resource.*{name}"):
                    self.build()
                asset.unlink()
        self.assertFalse(list(self.out.glob("*.zip")))

    def test_failed_rebuild_keeps_existing_release(self):
        page = self.write_asset("index.html", "<main>Local UI</main>")
        original = {path: path.read_bytes() for path in self.build()}
        page.write_text('<script src="https://assets.invalid/main"></script>', encoding="utf-8")
        with self.assertRaisesRegex(release.ReleaseError, "External UI resource"):
            self.build()
        self.assertEqual({path: path.read_bytes() for path in original}, original)
        self.assertEqual(set(self.out.iterdir()), set(original))

    def test_semver_rejection(self):
        for version in ("1.2", "v1.2.3", "01.2.3", "0.1.0-beta.01", "01.0.0+abc",
                        "1.2.٣", "1.2.3-alpha..1", "1.2.3\n", "1.2.3+"):
            with self.subTest(version=version), self.assertRaisesRegex(release.ReleaseError, "SemVer"):
                self.build(version)

    def test_rejects_manifest_errors(self):
        cases = [
            ({"id": "Invalid"}, r"plugin.json.id"),
            ({"api_version": True}, r"plugin.json.api_version"),
            ({"name": " "}, r"plugin.json.name"),
            ({"app_requires": "no version"}, "app_requires"),
            ({"requires": "core_ui"}, "requires"),
            ({"python_requires": ["thing @ https://example.invalid/wheel.whl"]}, "python_requires"),
            ({"entry": "../plugin.py"}, "Unsafe archive path"),
            ({"entry": r"sub\plugin.py"}, "Unsafe archive path"),
            ({"entry": "missing.py"}, "included Python file"),
            ({"execution": "worker"}, "execution"),
            ({"rpc_api_version": 1}, "rpc_api_version"),
            ({"rpc_permissions": ["core.plugins.enabled"]}, "rpc_permissions"),
            ({"execution": "process", "route_prefix": "/api/{dynamic}"}, "route_prefix"),
            ({"execution": "process", "rpc_api_version": 2}, "rpc_api_version"),
            ({"execution": "process", "rpc_permissions": ["internal.worker.call"]}, "internal.worker.call"),
            ({"ui": {"api_version": True}}, "ui_api_version"),
            ({"ui": {"api_version": 2}}, "ui.api_version"),
            ({"ui": {"api_version": 1, "page": {"entry": "ui/../index.html"}}}, "ui.page.entry"),
            ({"ui": {"api_version": 1, "page": {"entry": "ui/index.html", "keep_alive": 1}}}, "keep_alive"),
        ]
        self.write_asset("index.html", "<main>Local UI</main>")
        for overrides, message in cases:
            with self.subTest(overrides=overrides), self.assertRaisesRegex(release.ReleaseError, message):
                self.write_manifest(**overrides)
                self.build()

    def test_process_runtime_defaults_match_plugin_manager(self):
        self.write_manifest(execution="process", rpc_permissions=["core.plugins.enabled"])
        self.write_asset("index.html", "<main>Local UI</main>")
        runtime = read_json(self.build()[2])["runtime"]
        self.assertEqual(runtime["execution"], "process")
        self.assertEqual(runtime["route_prefix"], "/plugins-runtime/sample_plugin")
        self.assertEqual(runtime["rpc_api_version"], 1)
        self.assertEqual(runtime["rpc_permissions"], ["core.plugins.enabled"])

    def test_compiles_nested_python_sources(self):
        self.write_asset("index.html", "<main>Local UI</main>")
        nested = self.plugin / "helpers"
        nested.mkdir()
        (nested / "invalid.py").write_text("if :\n    pass\n", encoding="utf-8")
        with self.assertRaisesRegex(release.ReleaseError, "Invalid Python source helpers/invalid.py"):
            self.build()

    def test_rejects_generated_junk(self):
        self.write_asset("index.html", "<main>Local UI</main>")
        for name in ("node_modules", "__pycache__", "helper.pyc", ".git", ".env"):
            with self.subTest(name=name):
                path = self.plugin / name
                path.touch()
                with self.assertRaisesRegex(release.ReleaseError, "junk"):
                    self.build()
                path.unlink()

    def test_existing_python_cache_is_omitted(self):
        self.write_asset("index.html", "<main>Local UI</main>")
        cache = self.plugin / "__pycache__"
        cache.mkdir()
        (cache / "plugin.cpython-312.pyc").write_bytes(b"cached bytecode")
        archive, _, _ = self.build()
        with zipfile.ZipFile(archive) as bundle:
            self.assertEqual(bundle.namelist(), ["plugin.json", "plugin.py", "ui/index.html"])

    def test_rejects_symlinks_in_inputs(self):
        self.write_asset("index.html", "<main>Local UI</main>", dist=True)
        target = self.root / "external"
        target.mkdir()
        link = self.vite / "linked"
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError:
            if sys.platform != "win32":
                raise
            # Windows can permit directory junctions even when symlinks require elevation.
            from _winapi import CreateJunction
            CreateJunction(str(target), str(link))
        with self.assertRaisesRegex(release.ReleaseError, "Symlinks"):
            self.build(ui_dist=self.vite)
        with self.assertRaisesRegex(release.ReleaseError, "Symlinks"):
            self.build(ui_dist=link)

    def test_rejects_conflicting_merged_paths(self):
        self.write_asset("index.html", "<main>Local UI</main>")
        self.write_asset("Assets/common.css", "body {}")
        self.write_asset("assets/bundle.js", "export {};", dist=True)
        with self.assertRaisesRegex(release.ReleaseError, "Conflicting archive paths"):
            self.build(ui_dist=self.vite)

    def test_rejects_oversize_and_abnormal_compression_ratio(self):
        self.write_asset("index.html", "<main>Local UI</main>")
        asset = self.plugin / "payload.dat"
        with asset.open("wb") as stream:
            stream.truncate(release.MAX_ARTIFACT_BYTES + 1)
        with self.assertRaisesRegex(release.ReleaseError, "exceeds 100 MiB"):
            self.build()
        asset.write_bytes(bytes(1024 * 1024))
        with self.assertRaisesRegex(release.ReleaseError, "compression ratio"):
            self.build()


if __name__ == "__main__":
    unittest.main()

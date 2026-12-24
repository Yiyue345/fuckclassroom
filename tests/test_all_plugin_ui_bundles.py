"""Package the real official Vue builds and exercise them through the desktop runtime."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from fuckclassroom.classroom import ClassroomClient
from fuckclassroom.core.config import AppConfig
from fuckclassroom.desktop_runtime import create_desktop_runtime_app
from fuckclassroom.plugins.manager import PluginManager
from scripts.build_all_plugins import ROOT, build_all


VERSION = "0.3.0"
ORIGIN = "http://127.0.0.1:18181"
HOST = "/api/v1/host"
HOST_TOKEN = "official-plugin-ui-qa-host"
HOST_HEADERS = {"Authorization": f"Bearer {HOST_TOKEN}", "Origin": "http://tauri.localhost"}
PLUGIN_ROUTES = {
    "ai_summary": "/status",
    "attendance": "/status",
    "classroom": "/overview",
    "course_selection": "/overview",
    "lab_selection": "/status",
    "ocr": "/status",
    "processing": "/courses/qa-course/lessons/qa-lesson/outputs",
    "transcription": "/status",
}
CSP = {
    "default-src 'none'", f"script-src {ORIGIN}", f"style-src {ORIGIN} 'unsafe-inline'",
    f"connect-src {ORIGIN}", f"img-src {ORIGIN} data: blob:", f"media-src {ORIGIN} blob:",
    "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'",
}


def ui_dir(plugin_id: str) -> Path:
    return ROOT / "plugins-ui" / plugin_id


def child_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Origin": ORIGIN}


class EntryAssets(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__()
        self.references: set[str] = set()
        self.feed(html)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "script" and (src := attributes.get("src")):
            self.references.add(src)
        if tag == "link" and attributes.get("rel") in {"modulepreload", "stylesheet"}:
            if href := attributes.get("href"):
                self.references.add(href)


class OfficialPluginUiSourcesTests(unittest.TestCase):
    def test_all_eight_vite_entry_points_exist(self):
        for plugin_id in PLUGIN_ROUTES:
            with self.subTest(plugin=plugin_id):
                self.assertTrue((ui_dir(plugin_id) / "index.html").is_file())
                self.assertTrue((ui_dir(plugin_id) / "vite.config.ts").is_file())


class OfficialPluginUiBundleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = [plugin_id for plugin_id in PLUGIN_ROUTES if not (ui_dir(plugin_id) / "dist").exists()]
        if missing:
            raise unittest.SkipTest(f"Build the official plugin UIs first (--build-ui). Missing dist: {', '.join(missing)}")
        cls.root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.index = build_all(VERSION, cls.root / "releases")
        cls.metadata = json.loads(cls.index.read_bytes())

    def test_all_eight_packages_are_complete_and_deterministic(self):
        self.assertEqual(self.metadata["schema_version"], 1)
        self.assertEqual(self.metadata["version"], VERSION)
        self.assertEqual([item["plugin_id"] for item in self.metadata["releases"]], sorted(PLUGIN_ROUTES))
        rebuilt = build_all(VERSION, self.root / "rebuilt")
        self.assertEqual(self.index.read_bytes(), rebuilt.read_bytes())
        for item in self.metadata["releases"]:
            plugin_id = item["plugin_id"]
            with self.subTest(plugin=plugin_id):
                for key in ("archive", "checksum", "release_record"):
                    self.assertEqual((self.index.parent / item[key]).read_bytes(),
                                     (rebuilt.parent / item[key]).read_bytes())
                archive = self.index.parent / item["archive"]
                record = json.loads((self.index.parent / item["release_record"]).read_bytes())
                self.assertEqual((record["plugin_id"], record["version"], record["channel"]),
                                 (plugin_id, VERSION, "stable"))
                self.assertEqual(record["runtime"]["api_version"], 1)
                self.assertEqual(record["runtime"]["ui_api_version"], 1)
                digest = hashlib.sha256(archive.read_bytes()).hexdigest()
                self.assertEqual(record["artifact"], {
                    "filename": archive.name, "sha256": digest, "size_bytes": archive.stat().st_size,
                })
                self.assertEqual((self.index.parent / item["checksum"]).read_text(encoding="ascii"),
                                 f"{digest}  {archive.name}\n")
                dist = ui_dir(plugin_id) / "dist"
                with zipfile.ZipFile(archive) as bundle:
                    self.assertIsNone(bundle.testzip())
                    manifest = json.loads(bundle.read("plugin.json"))
                    self.assertEqual(manifest["version"], VERSION)
                    self.assertIn(manifest["entry"], bundle.namelist())
                    self.assertIn(manifest["ui"]["page"]["entry"], bundle.namelist())
                    for file in dist.rglob("*"):
                        if file.is_file():
                            self.assertEqual(bundle.read(f"ui/{file.relative_to(dist).as_posix()}"), file.read_bytes())

    def test_live_runtime_serves_all_eight_bundles_and_isolates_scoped_tokens(self):
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("FUCKCLASSROOM_PLUGINS", None)
        os.environ.update({
            "FUCKCLASSROOM_AI_BASE_URL": "https://example.invalid",
            "FUCKCLASSROOM_AI_MODEL": "qa-model",
            "FUCKCLASSROOM_AI_API_KEY": "qa-placeholder",
        })
        config = AppConfig(data_dir=self.root / "data")
        ClassroomClient(config).cache.set("course_detail_qa-course", {"data": {
            "id": "qa-course", "title": "QA course", "subject": [{"id": "qa-lesson", "title": "QA lesson"}],
        }})
        manager = PluginManager(config)
        manifests = {}
        for item in self.metadata["releases"]:
            plugin_id = item["plugin_id"]
            with self.subTest(install=plugin_id):
                record = json.loads((self.index.parent / item["release_record"]).read_bytes())
                plugin = manager.install_from_path(
                    str(self.index.parent / item["archive"]), expected_id=plugin_id,
                    expected_version=VERSION, expected_runtime=record["runtime"],
                )
                self.assertFalse(plugin.builtin)
                self.assertTrue(manager.compatibility_status(plugin)["compatible"])
                manifests[plugin_id] = json.loads((plugin.root / "plugin.json").read_bytes())["ui"]
        self.assertEqual(set(manifests), set(PLUGIN_ROUTES))
        for plugin_id in manifests:
            manager.enable(plugin_id)

        app = create_desktop_runtime_app(config, session_token=HOST_TOKEN)
        client = self.enterContext(TestClient(app, base_url=ORIGIN, follow_redirects=False))
        self.assert_extensions(client, manifests)
        tokens = {}
        for plugin_id, manifest in manifests.items():
            with self.subTest(view=plugin_id):
                tokens[plugin_id] = self.open_view(client, plugin_id, manifest["page"])
        self.assertEqual(len(set(tokens.values())), len(PLUGIN_ROUTES))

        for plugin_id, token in tokens.items():
            scoped = child_headers(token)
            self.assertEqual(client.get(f"{HOST}/ui-extensions", headers=scoped).status_code, 403)
            for target, route in PLUGIN_ROUTES.items():
                with self.subTest(caller=plugin_id, target=target):
                    api = client.get(f"/api/v1/plugins/{target}{route}", headers=scoped)
                    self.assertEqual(api.status_code, 200 if plugin_id == target else 403, api.text)
                    host = client.post(f"{HOST}/plugins/{target}/view", headers=scoped)
                    self.assertEqual(host.status_code, 403, host.text)

        classroom_headers = child_headers(tokens["classroom"])
        prefix = "/api/v1/plugins/classroom/"
        context = {"course_id":"qa-course", "lesson_id":"qa-lesson"}
        for target, code in (("processing", 200), ("ai_summary", 200), ("classroom", 403), ("ocr", 422)):
            response = client.post(prefix + "_navigate", headers=classroom_headers, json={**context, "target":target})
            self.assertEqual(response.status_code, code, response.text)
        invalid = client.post(prefix + "_rpc", headers=classroom_headers, json={
            "method":"classroom.extract_lesson", "params":{"course_id":"../invalid"},
        })
        self.assertEqual(invalid.status_code, 400, invalid.text)
        forbidden = client.post(prefix + "_rpc", headers=classroom_headers, json={
            "method":"processing.extract_lesson", "params":context,
        })
        self.assertEqual(forbidden.status_code, 403)
        for target, expected in (("classroom", 200), ("ai_summary", 400)):
            navigation = client.post(
                "/api/v1/plugins/processing/_navigate", headers=child_headers(tokens["processing"]),
                json={**context, "target": target, "tab": "downloads"},
            )
            self.assertEqual(navigation.status_code, expected, navigation.text)
        for body, expected in (
            ({"target": "classroom"}, 200),
            ({"target": "classroom", "course_id": "", "lesson_id": ""}, 200),
            ({"target": "classroom", "course_id": "course"}, 422),
            ({"target": "classroom", "tab": "downloads"}, 422),
            ({"target": "ai_summary"}, 422),
            ({"target": "classroom", "lesson_id": "../invalid"}, 422),
        ):
            with self.subTest(body=body):
                response = client.post(
                    "/api/v1/plugins/processing/_navigate", headers=child_headers(tokens["processing"]), json=body,
                )
                self.assertEqual(response.status_code, expected, response.text)
        invalid_summary = client.post(
            "/api/v1/plugins/processing/_rpc", headers=child_headers(tokens["processing"]),
            json={"method": "processing.summarize_lesson", "params": {"course_id": "../invalid"}},
        )
        self.assertEqual(invalid_summary.status_code, 400, invalid_summary.text)
        missing_source = client.post(
            "/api/v1/plugins/ai_summary/courses/qa-course/lessons/qa-lesson/summarize",
            headers=child_headers(tokens["ai_summary"]),
        )
        self.assertEqual(missing_source.status_code, 409, missing_source.text)
        self.assertEqual(missing_source.json()["detail"], "请先提取文字，再生成总结")

    def assert_extensions(self, client: TestClient, manifests: dict):
        response = client.get(f"{HOST}/ui-extensions", headers=HOST_HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        actual = response.json()
        slots = [item for items in actual["micro_slots"].values() for item in items]
        for slot, items in actual["micro_slots"].items():
            self.assertTrue(all(item["slot"] == slot for item in items))
        for key, entries in (("nav_items", actual["nav_items"]), ("micro_slots", slots),
                             ("settings_sections", actual["settings_sections"])):
            expected = [{**entry, "plugin_id": plugin_id} for plugin_id, ui in manifests.items()
                        for entry in ui.get(key, [])]
            self.assertCountEqual(entries, expected)
            if key != "settings_sections":
                self.assertEqual({entry["plugin_id"] for entry in entries}, set(PLUGIN_ROUTES))
        self.assertEqual({entry["plugin_id"] for entry in actual["settings_sections"]},
                         set(PLUGIN_ROUTES) - {"attendance", "lab_selection"})
        self.assertCountEqual(actual["pages"], [
            {**ui["page"], "plugin_id": plugin_id, "keep_alive": ui["page"].get("keep_alive", False)}
            for plugin_id, ui in manifests.items()
        ])

    def open_view(self, client: TestClient, plugin_id: str, page: dict) -> str:
        response = client.post(f"{HOST}/plugins/{plugin_id}/view", headers=HOST_HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        view = response.json()
        self.assertEqual(view["plugin_id"], plugin_id)
        self.assertEqual(view["keep_alive"], page.get("keep_alive", False))
        url = urlsplit(view["plugin_ui_url"])
        self.assertEqual(f"{url.scheme}://{url.netloc}", ORIGIN)
        asset_root = f"/plugin-ui/{plugin_id}/"
        self.assertEqual(url.path, asset_root + "index.html")
        self.assertEqual(parse_qs(url.fragment), {"child": [view["view_id"]]})

        dist = ui_dir(plugin_id) / "dist"
        html = self.get_asset(client, url.path, dist / "index.html")
        assets = EntryAssets(html).references
        self.assertEqual({Path(ref).suffix for ref in assets}, {".js", ".css"})
        for ref in assets:
            self.assertTrue(ref.startswith("./assets/"), ref)
            self.assertTrue((dist / ref).is_file(), ref)
        for file in sorted((dist / "assets").rglob("*")):
            if file.is_file() and file.suffix in {".js", ".css"}:
                self.get_asset(client, asset_root + file.relative_to(dist).as_posix(), file)

        bridge = client.get(f"/desktop-bridge/plugins/{plugin_id}", headers=child_headers(view["view_id"]))
        self.assertEqual(bridge.status_code, 200)
        payload = bridge.json()
        self.assertEqual(payload["pluginId"], plugin_id)
        self.assertEqual(payload["runtimeGeneration"], view["runtime_generation"])
        token = payload["scopedToken"]
        self.assertTrue(token and token == view["scoped_plugin_token"])
        self.assertTrue(token not in {HOST_TOKEN, view["view_id"]})
        return token

    def get_asset(self, client: TestClient, path: str, source: Path) -> str:
        response = client.get(path)
        self.assertEqual(response.status_code, 200, path)
        self.assertEqual(response.content, source.read_bytes(), path)
        expected = set(CSP)
        if "/plugin-ui/classroom/" in path:
            expected.remove(f"media-src {ORIGIN} blob:")
            expected.add(f"media-src {ORIGIN} blob: https://classroom.guet.edu.cn/play/ https://classroom.guet.edu.cn/pgc/")
        self.assertCountEqual(response.headers["Content-Security-Policy"].split("; "), expected, path)
        self.assertEqual(response.headers["Cache-Control"], "no-store", path)
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff", path)
        return response.text

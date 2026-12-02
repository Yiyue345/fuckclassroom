from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from scripts.audit_legacy_web_surface import REPO_ROOT, audit_repository, classify_route, main, render_markdown


class LegacyWebAuditTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def write(self, relative: str, content: str = "") -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(content), encoding="utf-8")

    def test_route_classification_keeps_legacy_web_and_desktop_separate(self):
        cases = (
            ("/courses", {"uses_html": True}, "legacy_html"),
            ("/api/v1/form", {"uses_form": True}, "legacy_form"),
            ("/api/v1/plugins/classroom/overview", {}, "desktop_api_v1"),
            ("/api/v1/plugins/classroom/live/media", {"serves_media": True}, "desktop_media_v1"),
            ("/api/v1/settings", {}, "desktop_api_v1"),
            ("/api/v10/settings", {}, "legacy_web_api"),
            ("/api/courses", {}, "legacy_web_api"),
            ("/downloads/file/example", {}, "legacy_web"),
            ("/health", {}, "other"),
        )
        for path, flags, expected in cases:
            with self.subTest(path=path):
                self.assertEqual(classify_route(path, **flags), expected)

    def test_audit_traces_registered_routers_without_importing_plugins(self):
        plugin = "fuckclassroom/plugins/classroom"
        self.write(f"{plugin}/plugin.py", """
            from .routes import build_router

            raise RuntimeError('The auditor must not import plugin code')

            def build_plugin():
                return PluginSpec(id='classroom', route_factory=build_router)
        """)
        self.write(f"{plugin}/routes.py", """
            from fastapi import APIRouter as Router
            from .desktop import build_api

            def build_router(context):
                web = Router()
                orphan = Router(prefix='/api/v1/plugins/classroom')

                @orphan.get('/unused')
                def unused():
                    return {}

                @web.get('/courses', response_class=HTMLResponse)
                def courses():
                    return templates.TemplateResponse('courses.html')

                @web.post('/settings')
                async def save(request):
                    return await request.form()

                web.include_router(build_api(context), prefix='/api/v1/plugins')
                return web
        """)
        self.write(f"{plugin}/desktop.py", """
            from fastapi import APIRouter

            PREFIX = '/classroom'

            def summary():
                return {}

            def register_extra(router, prefix):
                if prefix:
                    @router.get(f'{prefix}/captions')
                    def captions():
                        return Response('subtitles', media_type='text/vtt')

            def build_api(context):
                api = APIRouter(prefix=PREFIX)
                api.add_api_route(path='/summary', endpoint=summary, methods=['GET', 'POST'])
                register_extra(api, prefix='/video')

                @api.get('/html', response_class=HTMLResponse)
                def html():
                    return HTMLResponse('page')

                return api
        """)
        classroom = audit_repository(self.root)["plugins"]["classroom"]
        routes = {(route["method"], route["path"]): route["kind"] for route in classroom["routes"]}
        self.assertEqual(routes, {
            ("GET", "/courses"): "legacy_html",
            ("POST", "/settings"): "legacy_form",
            ("GET", "/api/v1/plugins/classroom/summary"): "desktop_api_v1",
            ("POST", "/api/v1/plugins/classroom/summary"): "desktop_api_v1",
            ("GET", "/api/v1/plugins/classroom/video/captions"): "desktop_media_v1",
            ("GET", "/api/v1/plugins/classroom/html"): "legacy_html",
        })
        self.assertTrue(classroom["has_desktop_api"])
        self.assertEqual(classroom["desktop_api_count"], 2)

    def test_discovers_legacy_files_and_manifest_bundle_independently(self):
        plugin = "fuckclassroom/plugins/classroom"
        paths = {
            "templates": [f"{plugin}/templates/课次/page.html", "templates/shared/base.html"],
            "static": [f"{plugin}/static/images/cover.png", "static/vendor/LICENSE.txt"],
        }
        for path in paths["templates"] + paths["static"]:
            self.write(path)
        self.write("templates/shared/notes.txt")
        self.write(f"{plugin}/plugin.json", json.dumps({
            "id": "classroom", "ui": {"api_version": 1, "page": {"entry": "ui/pages/start.html"}},
        }))
        self.write(f"{plugin}/ui/index.html")

        report = audit_repository(self.root)
        classroom = report["plugins"]["classroom"]
        self.assertEqual(report["phase4_deletion_candidates"], paths)
        self.assertEqual(classroom["templates"], paths["templates"][:1])
        self.assertEqual(report["shared"]["static"], paths["static"][1:])
        self.assertTrue(classroom["has_plugin_manifest"])
        self.assertFalse(classroom["has_ui_bundle"])
        self.assertEqual(classroom["ui_status"], "page_bundle_missing")
        self.write(f"{plugin}/ui/pages/start.html")
        self.assertTrue(audit_repository(self.root)["plugins"]["classroom"]["has_ui_bundle"])

    def test_reports_are_utf8_and_gate_fails_when_required_api_is_missing(self):
        self.write("templates/共享.html")
        self.write("static/legacy.js")
        self.write("fuckclassroom/plugins/classroom/plugin.json", json.dumps({
            "ui": {"api_version": 1, "nav_items": [{"id": "classroom", "label": "课程"}]},
        }))
        self.write("fuckclassroom/plugins/classroom/routes.py", """
            from fastapi import APIRouter

            router = APIRouter(prefix='/api/v1/plugins/classroom')

            @router.get('/video')
            def video():
                return StreamingResponse(iterator)
        """)
        self.write("fuckclassroom/plugins/ocr/routes.py", """
            from fastapi import APIRouter

            router = APIRouter(prefix='/api/v1/plugins/ocr_other')

            @router.get('/status')
            def status():
                return {}
        """)
        report = audit_repository(self.root)
        self.assertFalse(report["plugins"]["classroom"]["has_desktop_api"])
        self.assertFalse(report["plugins"]["ocr"]["has_desktop_api"])
        self.assertEqual(report["plugins"]["classroom"]["ui_status"], "declarative_v1")
        markdown_path = self.root / "audit.md"
        json_path = self.root / "audit.json"
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
            args = ["--root", str(self.root), "--json-out", str(json_path), "--markdown-out", str(markdown_path)]
            self.assertEqual(main(args), 0)
            self.assertEqual(main([*args, "--require-backend-api-ready"]), 1)
        self.assertIn("core_ui", stderr.getvalue())
        self.assertEqual(json.loads(json_path.read_text(encoding="utf-8")), report)
        markdown = markdown_path.read_text(encoding="utf-8")
        self.assertEqual(markdown, render_markdown(report))
        self.assertIn("| 插件 | 桌面后端 API", markdown)
        self.assertIn("## Phase 4 完成后的删除候选", markdown)
        self.assertIn("- `templates/共享.html`", markdown)
        self.assertIn("- `static/legacy.js`", markdown)

    def test_real_repository_passes_required_backend_gate(self):
        json_path = self.root / "audit.json"
        markdown_path = self.root / "audit.md"
        result = subprocess.run([
            sys.executable, "-B", "-X", "utf8", str(REPO_ROOT / "scripts/audit_legacy_web_surface.py"),
            "--require-backend-api-ready", "--json-out", str(json_path), "--markdown-out", str(markdown_path),
        ], cwd=self.root, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("9/9", result.stdout)
        report = json.loads(json_path.read_text(encoding="utf-8"))
        required = {"classroom", "processing", "transcription", "ocr", "ai_summary", "attendance",
                    "course_selection", "lab_selection", "core_ui"}
        self.assertEqual(set(report["required_backend_plugins"]), required)
        self.assertEqual(report["missing_backend_api"], [])
        for name in required:
            self.assertGreater(report["plugins"][name]["desktop_api_count"], 0, name)

        samples = (
            ("core_ui", "GET", "/settings", "legacy_html"),
            ("core_ui", "GET", "/api/v1/plugins/registry", "desktop_api_v1"),
            ("core_ui", "GET", "/api/v1/tasks", "desktop_api_v1"),
            ("classroom", "GET", "/downloads", "legacy_html"),
            ("course_selection", "GET", "/selection/info", "legacy_html"),
            ("lab_selection", "POST", "/lab-selection/login", "legacy_form"),
            ("attendance", "POST", "/api/v1/plugins/attendance/live/{course_id}/{lesson_id}/ppt/{slide_id}/qr", "desktop_api_v1"),
        )
        for name, method, path, kind in samples:
            with self.subTest(path=path):
                routes = report["plugins"][name]["routes"]
                self.assertIn((method, path, kind), {(route["method"], route["path"], route["kind"]) for route in routes})
        markdown = markdown_path.read_text(encoding="utf-8")
        self.assertIn("- `templates/base.html`", markdown)
        self.assertIn("- `static/vendor/hls.LICENSE.txt`", markdown)


if __name__ == "__main__":
    unittest.main()

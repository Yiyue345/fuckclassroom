from __future__ import annotations

import unittest
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader

from tests.legacy_plugin_registry import build_legacy_business_registry


class SidebarNavigationTests(unittest.TestCase):
    def test_navigation_is_registered_by_plugins(self) -> None:
        registry = build_legacy_business_registry({"classroom", "course_selection", "processing", "transcription", "ocr", "ai_summary", "attendance"})
        groups = {group.aria_label: group for group in registry.navigation_groups}

        self.assertEqual(
            set(groups),
            {"课程录播导航", "本科选课导航", "通用导航"},
        )
        hrefs = {
            item.href
            for group in registry.navigation_groups
            for item in group.items
        }
        self.assertEqual(
            hrefs,
            {
                "/classroom",
                "/courses",
                "/tasks",
                "/downloads",
                "/selection/info",
                "/selection/catalog",
                "/selection/info/selected",
                "/selection/auto",
                "/selection/captures",
                "/accounts",
                "/plugins",
                "/settings",
                "/about",
            },
        )

        by_key = {group.key: group for group in registry.navigation_groups}
        self.assertIn("/tasks", {item.href for item in by_key["common"].items})
        self.assertNotIn("/tasks", {item.href for item in by_key["classroom"].items})

        template = Path("templates/base.html").read_text(encoding="utf-8")
        self.assertIn("plugin_registry.navigation_groups", template)
        self.assertNotIn('aria-label="课程录播导航"', template)
        self.assertNotIn('aria-label="本科选课导航"', template)

    def test_settings_panels_and_plugin_templates_are_registered(self) -> None:
        registry = build_legacy_business_registry({"classroom", "course_selection", "processing", "transcription", "ocr", "ai_summary", "attendance"})
        panel_keys = [panel.key for panel in registry.settings_panels]

        self.assertEqual(
            panel_keys,
            [
                "appearance",
                "courses",
                "processing",
                "auto-selection",
                "selection-network",
                "network",
                "transcription",
                "ocr",
                "ai",
                "settings-actions",
                "storage",
            ],
        )

        settings = Path("fuckclassroom/plugins/core_ui/templates/core/settings.html").read_text(encoding="utf-8")
        base = Path("templates/base.html").read_text(encoding="utf-8")
        environment = Environment(
            loader=FileSystemLoader(
                registry.template_directories(Path("templates"))
            )
        )

        environment.get_template("base.html")
        environment.get_template("core/settings.html")
        environment.get_template("core/plugin_manager.html")
        environment.get_template("core/about.html")
        for panel in registry.settings_panels:
            environment.get_template(panel.template)

        self.assertIn('{% set active_system = "common" %}', settings)
        self.assertIn("settings_panels", settings)
        self.assertNotIn("plugin_registry.settings_panels", settings)

        panels = {panel.key: panel for panel in registry.settings_panels}
        self.assertIsNotNone(panels["courses"].context_factory)
        self.assertIsNotNone(panels["selection-network"].context_factory)
        self.assertIsNotNone(panels["network"].context_factory)
        self.assertIsNotNone(panels["storage"].context_factory)
        self.assertIn("plugin_registry.system_label(active_system)", base)
        self.assertEqual(registry.system_label("selection"), "本科选课")

    def test_account_panels_are_registered_by_plugins(self) -> None:
        registry = build_legacy_business_registry({"classroom", "course_selection", "processing", "transcription", "ocr", "ai_summary", "attendance"})
        panels = {panel.key: panel for panel in registry.account_panels}

        self.assertEqual(
            list(panels),
            ["classroom", "course_selection", "attendance"],
        )
        self.assertEqual(panels["classroom"].template, "classroom/account_panel.html")
        self.assertEqual(panels["course_selection"].template, "selection/account_panel.html")
        self.assertEqual(panels["attendance"].template, "attendance/account_panel.html")

        environment = Environment(
            loader=FileSystemLoader(registry.template_directories(Path("templates")))
        )
        for panel in registry.account_panels:
            environment.get_template(panel.template)

        classroom_only = build_legacy_business_registry({"classroom"})
        self.assertEqual(
            [panel.key for panel in classroom_only.account_panels],
            ["classroom"],
        )

    def test_plugin_removal_controls(self) -> None:
        class RemovalButtons(HTMLParser):
            def __init__(self):
                super().__init__()
                self.disabled = []

            def handle_starttag(self, tag, attrs):
                attributes = dict(attrs)
                if tag == "button" and attributes.get("data-plugin-remove") == "demo":
                    self.disabled.append("disabled" in attributes)

        registry = build_legacy_business_registry(set())
        env = Environment(loader=FileSystemLoader(registry.template_directories(Path("templates"))))
        template = env.get_template("core/plugin_manager.html")
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(plugin_registry=registry)))
        # The list and detail panel must agree about removal.
        for mutable, flags, expected in [
            (True, {}, [False, False]),
            (False, {}, [True, True]),
            (True, {"builtin": True}, []),
            (True, {"current_enabled": True}, [True, True]),
            (True, {"desired_enabled": True}, [True, True]),
            (True, {"dependents": ["other"]}, [True, True]),
        ]:
            with self.subTest(mutable=mutable, flags=flags):
                plugin = dict(id="demo", name="Demo", compatible=True, **flags)
                buttons = RemovalButtons()
                buttons.feed(template.render(
                    request=request, plugins=[plugin], plugin_config_mutable=mutable, reload_status={},
                ))
                self.assertEqual(buttons.disabled, expected)

    def test_plugin_manager_api_and_registry_notices(self) -> None:
        core = Path("fuckclassroom/plugins/core_ui/templates/core")
        template = (core / "plugin_manager.html").read_text(encoding="utf-8")
        registry_results_template = (core / "plugin_registry_results.html").read_text(encoding="utf-8")
        self.assertIn("method: 'DELETE'", template)
        self.assertIn("'/api/plugins/' + encodeURIComponent(id)", template)
        self.assertIn("payload.cleanup_warning", template)
        self.assertIn("pageFetch('/api/plugins/runtime-status'", template)
        self.assertIn("signal: pageSignal", template)
        self.assertIn("error?.name === 'AbortError'", template)
        self.assertNotIn('action="/plugins/{{ plugin.id }}/remove"', template)
        self.assertIn("含 Ed25519 签名", registry_results_template)
        self.assertIn("安装时仍会执行 SHA-256 与 Ed25519 验证", registry_results_template)
        self.assertNotIn(">已签名</span>", registry_results_template)
        self.assertIn("plugin.missing_plugin_dependencies", registry_results_template)
        self.assertIn("补齐依赖前不能启用", registry_results_template)

    def test_plugin_ui_assets_are_registered_by_enabled_plugins(self) -> None:
        registry = build_legacy_business_registry({"classroom", "course_selection", "processing", "transcription", "ocr", "ai_summary", "attendance"})

        self.assertIn(
            "/plugins/core_ui/static/core_ui.css?v=20261019-4",
            registry.stylesheets,
        )
        self.assertIn(
            "/plugins/classroom/static/classroom.css?v=20260922-1",
            registry.stylesheets,
        )
        self.assertIn(
            "/plugins/attendance/static/attendance.css?v=20260922-1",
            registry.stylesheets,
        )
        self.assertIn(
            "/plugins/processing/static/processing.css?v=20260922-1",
            registry.stylesheets,
        )
        self.assertIn(
            "/plugins/course_selection/static/selection.css?v=20260930-1",
            registry.stylesheets,
        )
        self.assertIn(
            "/plugins/classroom/static/downloads.js?v=20260928-1",
            registry.page_assets("downloads", "script") + registry.page_assets("selection_info", "script"),
        )
        self.assertIn(
            "/plugins/course_selection/static/selection_ui.js?v=20260927-2",
            registry.page_assets("downloads", "script") + registry.page_assets("selection_info", "script"),
        )

        classroom_only = build_legacy_business_registry({"classroom"})
        self.assertIn(
            "/plugins/classroom/static/classroom.css?v=20260922-1",
            classroom_only.stylesheets,
        )
        self.assertNotIn(
            "/plugins/course_selection/static/selection.css?v=20260930-1",
            classroom_only.stylesheets,
        )
        self.assertNotIn(
            "/plugins/course_selection/static/selection_ui.js?v=20260927-2",
            classroom_only.scripts,
        )

        base = Path("templates/base.html").read_text(encoding="utf-8")
        self.assertIn('plugin_registry.page_assets(ui_page, "style")', base)
        self.assertIn('plugin_registry.page_assets(ui_page, "script")', base)

    def test_plugin_static_mounts_are_isolated(self) -> None:
        registry = build_legacy_business_registry({"classroom", "course_selection", "processing", "transcription", "ocr", "ai_summary", "attendance"})
        mounts = {mount.plugin_id: mount for mount in registry.static_mounts}

        self.assertEqual(
            mounts["classroom"].path,
            "/plugins/classroom/static",
        )
        self.assertEqual(
            mounts["course_selection"].path,
            "/plugins/course_selection/static",
        )
        self.assertEqual(
            mounts["attendance"].path,
            "/plugins/attendance/static",
        )
        self.assertEqual(
            mounts["core_ui"].path,
            "/plugins/core_ui/static",
        )

    def test_shell_uses_partial_navigation_and_preserves_sidebar(self) -> None:
        shell = Path("static/shell.js").read_text(encoding="utf-8")
        app = Path("static/app.js").read_text(encoding="utf-8")
        styles = Path("static/app.css").read_text(encoding="utf-8")
        base = Path("templates/base.html").read_text(encoding="utf-8")

        self.assertIn("async function navigate(url, options = {})", shell)
        self.assertIn("fetch(destination.href", shell)
        self.assertIn("history.pushState", shell)
        self.assertIn("window.addEventListener('popstate'", shell)
        self.assertIn("sidebarNav.scrollTop = sidebarScroll", shell)
        self.assertIn("document.startViewTransition", shell)
        self.assertIn("academic:page-before-swap", shell)
        self.assertIn("academic:page-load", shell)
        self.assertIn("function beginIntervalCapture()", shell)
        self.assertIn("clearPageIntervals()", shell)
        self.assertIn("function createPageRuntime()", shell)
        self.assertIn("window.FuckClassroomPage = Object.freeze", shell)
        self.assertIn("currentPageRuntime?.dispose()", shell)
        self.assertIn("fuckClassroomHistoryIndex", shell)
        self.assertIn("function allowNavigation()", shell)
        self.assertIn("restoringHistory = true", shell)
        self.assertIn("history.go(historyIndex - targetHistoryIndex)", shell)
        self.assertIn("function replaceUrl(url, state = {})", shell)
        self.assertIn("displayedUrl = window.location.href", shell)
        self.assertIn("window.FuckClassroomShell = Object.freeze({ navigate, initPage, replaceUrl })", shell)
        self.assertIn("window.FuckClassroomUI?.initPage?.(pageRoot)", shell)
        self.assertIn("function initPage(rootNode = document)", app)
        self.assertIn("data-inline-task", app)
        self.assertIn("view-transition-name: page-content", styles)
        self.assertIn("body.pjax-loading", styles)
        self.assertIn("/static/app.css?v=20260927-1", base)
        self.assertIn("/static/app.js?v=20260927-2", base)
        self.assertIn("/static/shell.js?v=20260928-1", base)

    def test_selection_async_flows_share_pjax_page_lifecycle(self) -> None:
        selection_ui = Path(
            "fuckclassroom/plugins/course_selection/static/selection_ui.js"
        ).read_text(encoding="utf-8")
        catalog = Path(
            "fuckclassroom/plugins/course_selection/static/selection_catalog.js"
        ).read_text(encoding="utf-8")
        plugin = Path(
            "fuckclassroom/plugins/course_selection/plugin.py"
        ).read_text(encoding="utf-8")

        for script in (selection_ui, catalog):
            self.assertIn("window.FuckClassroomPage?.current?.()", script)
            self.assertIn("signal: pageSignal", script)
            self.assertIn("function disposed()", script)
            self.assertIn('error?.name === "AbortError"', script)

        self.assertIn("while (!disposed())", selection_ui)
        self.assertIn("while (!disposed())", catalog)
        self.assertIn("window.FuckClassroomShell?.replaceUrl", catalog)
        self.assertIn("window.FuckClassroomShell.replaceUrl(visibleUrl", catalog)
        self.assertIn("selection_ui.js?v=20260927-2", plugin)
        self.assertIn("selection_catalog.js?v=20260930-1", plugin)

    def test_course_media_async_flows_share_pjax_page_lifecycle(self) -> None:
        media = Path(
            "fuckclassroom/plugins/classroom/static/course_media.js"
        ).read_text(encoding="utf-8")
        plugin = Path(
            "fuckclassroom/plugins/classroom/plugin.py"
        ).read_text(encoding="utf-8")

        self.assertIn("window.FuckClassroomPage?.current?.()", media)
        self.assertIn("function pageFetch(input, init = {})", media)
        self.assertIn("signal: pageSignal", media)
        self.assertIn("pageRuntime?.onDispose?.(cleanupPage)", media)
        self.assertIn("pptLoadToken += 1", media)
        self.assertIn("videoLoadToken += 1", media)
        self.assertIn("if (disposed() || token !== pptLoadToken)", media)
        self.assertIn("if (disposed() || token !== videoLoadToken)", media)
        self.assertNotIn("const pageController = new AbortController()", media)
        self.assertNotIn("await fetch(", media)
        self.assertIn("course_media.js?v=20260928-1", plugin)

    def test_auxiliary_async_pages_share_pjax_page_lifecycle(self) -> None:
        downloads = Path(
            "fuckclassroom/plugins/classroom/static/downloads.js"
        ).read_text(encoding="utf-8")
        classroom_plugin = Path(
            "fuckclassroom/plugins/classroom/plugin.py"
        ).read_text(encoding="utf-8")
        lab = Path(
            "fuckclassroom/plugins/lab_selection/static/lab_selection.js"
        ).read_text(encoding="utf-8")
        lab_plugin = Path(
            "fuckclassroom/plugins/lab_selection/plugin.py"
        ).read_text(encoding="utf-8")
        qr = Path(
            "fuckclassroom/plugins/attendance/static/qr_assistant.js"
        ).read_text(encoding="utf-8")
        attendance_plugin = Path(
            "fuckclassroom/plugins/attendance/plugin.py"
        ).read_text(encoding="utf-8")

        self.assertIn("window.FuckClassroomPage?.current?.()", downloads)
        self.assertIn("const pageFetch = (input, init = {}) => window.fetch(input, { ...init, signal: pageSignal })", downloads)
        self.assertIn('error?.name === "AbortError"', downloads)
        self.assertIn("if (disposed()) return;", downloads)
        self.assertNotIn("await fetch(", downloads)
        self.assertIn("downloads.js?v=20260928-1", classroom_plugin)

        self.assertIn("window.FuckClassroomPage?.current?.()", lab)
        self.assertIn("signal: pageSignal", lab)
        self.assertIn('error?.name === "AbortError"', lab)
        self.assertIn("function scheduleWaitlistRefresh()", lab)
        self.assertNotIn("window.setInterval(", lab)
        self.assertIn("lab_selection.js?v=20260928-1", lab_plugin)

        self.assertIn("window.FuckClassroomPage?.current?.()", qr)
        self.assertIn("const pageFetch = (input, init = {}) => window.fetch(input, { ...init, signal: pageSignal })", qr)
        self.assertIn('error?.name === "AbortError"', qr)
        self.assertIn("pageRuntime?.onDispose?.(cleanupPage)", qr)
        self.assertIn("if (disposed() || currentLiveEndpoint(item.slideId) !== item.endpoint) return;", qr)
        self.assertNotIn("await fetch(", qr)
        self.assertIn("qr_assistant.js?v=20260928-1", attendance_plugin)


if __name__ == "__main__":
    unittest.main()

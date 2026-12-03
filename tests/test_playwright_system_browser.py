from __future__ import annotations

import os
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from fuckclassroom.auth import browser_launcher
from fuckclassroom.core.config import AppConfig
from fuckclassroom.plugins.manager import DependencySpec, PluginDescriptor, PluginManager


class SystemBrowserTests(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("FC_BROWSER_CHANNEL", None)
        os.environ.pop("FC_FORCE_PLAYWRIGHT_DOWNLOAD", None)

    def test_detects_edge_and_chrome_in_windows_install_locations(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pf, pf86, local = root / "pf", root / "pf86", root / "local"
            edge = pf86 / "Microsoft/Edge/Application/msedge.exe"
            chrome = local / "Google/Chrome/Application/chrome.exe"
            for executable in (edge, chrome):
                executable.parent.mkdir(parents=True)
                executable.touch()
            with (
                patch.object(browser_launcher.sys, "platform", "win32"),
                patch.dict(os.environ, {
                    "ProgramFiles": str(pf), "ProgramFiles(x86)": str(pf86), "LocalAppData": str(local),
                }),
            ):
                self.assertEqual(browser_launcher.detect_system_chromium_browser(), ("msedge", edge))
                edge.unlink()
                self.assertEqual(browser_launcher.detect_system_chromium_browser(), ("chrome", chrome))
                chrome.unlink()
                self.assertIsNone(browser_launcher.detect_system_chromium_browser())

    def test_detects_chrome_and_edge_in_macos_applications(self) -> None:
        for channel, name in (("chrome", "Google Chrome"), ("msedge", "Microsoft Edge")):
            app = Path("/Applications") / f"{name}.app" / "Contents" / "MacOS" / name
            with (
                self.subTest(channel=channel),
                patch.object(browser_launcher.sys, "platform", "darwin"),
                patch.object(Path, "is_file", autospec=True, side_effect=lambda path: path == app),
            ):
                self.assertEqual(browser_launcher.detect_system_chromium_browser(), (channel, app))

    def test_detects_linux_browsers_on_path(self) -> None:
        for channel, binary in (("msedge", "microsoft-edge-stable"), ("chrome", "google-chrome")):
            executable = Path("/usr/bin") / binary
            with (
                self.subTest(channel=channel),
                patch.object(browser_launcher.sys, "platform", "linux"),
                patch.object(
                    browser_launcher.shutil, "which",
                    side_effect=lambda command: str(executable) if command == binary else None,
                ),
            ):
                self.assertEqual(browser_launcher.detect_system_chromium_browser(), (channel, executable))

    def test_resolve_auto_explicit_channels_environment_and_bundled_chromium(self) -> None:
        with patch.object(
            browser_launcher, "detect_system_chromium_browser", return_value=("msedge", Path("edge")),
        ) as detect:
            self.assertEqual(browser_launcher.resolve_browser_channel(), "msedge")
            self.assertEqual(browser_launcher.resolve_browser_channel("auto"), "msedge")
            with patch.dict(os.environ, {"FC_BROWSER_CHANNEL": " Chrome "}):
                self.assertEqual(browser_launcher.resolve_browser_channel(), "chrome")
                self.assertEqual(browser_launcher.resolve_browser_channel("msedge"), "msedge")
                self.assertIsNone(browser_launcher.resolve_browser_channel("chromium"))
            self.assertEqual(detect.call_count, 2)

    def test_default_without_system_browser_preserves_headless_only_launcher(self) -> None:
        def launch(*, headless):
            return headless

        with patch.object(browser_launcher, "detect_system_chromium_browser", return_value=None):
            self.assertFalse(browser_launcher.launch_chromium(
                SimpleNamespace(chromium=SimpleNamespace(launch=launch)), headless=False
            ))

    def test_system_launch_success_and_fallback_preserve_ordinary_options(self) -> None:
        self.enterContext(patch.object(browser_launcher, "detect_system_chromium_browser", return_value=None))
        launch = Mock()
        chromium = SimpleNamespace(launch=launch)
        playwright = SimpleNamespace(chromium=chromium)
        proxy = {"server": "http://localhost:8000"}
        browser = browser_launcher.launch_chromium(
            playwright, headless=True, browser_preference="chrome", proxy=proxy
        )
        self.assertIs(browser, launch.return_value)
        launch.assert_called_once_with(channel="chrome", headless=True, proxy=proxy)

        for error in (TypeError("unexpected channel"), RuntimeError("browser missing")):
            with self.subTest(error=error):
                launch.reset_mock()
                launch.side_effect = [error, browser]
                self.assertIs(browser_launcher.launch_chromium(
                    chromium, headless=False, browser_preference="msedge", proxy=proxy
                ), browser)
                self.assertEqual(launch.call_args_list, [
                    call(channel="msedge", headless=False, proxy=proxy),
                    call(headless=False, proxy=proxy),
                ])

    def test_post_install_with_system_browser_and_overrides(self) -> None:
        executable = Path("System Edge/msedge.exe")
        for command in (
            ("{python}", "-m", "playwright", "install", "chromium"),
            ("playwright", "install", "chromium"),
        ):
            for environment, downloaded in (
                ({}, False),
                ({"FC_FORCE_PLAYWRIGHT_DOWNLOAD": "1"}, True),
                ({"FC_BROWSER_CHANNEL": "chromium"}, True),
            ):
                with (
                    self.subTest(command=command, environment=environment),
                    tempfile.TemporaryDirectory() as temp,
                    patch.dict(os.environ, {"FC_INSTALLER_MODE": "pip", **environment}),
                    patch.object(
                        browser_launcher, "detect_system_chromium_browser",
                        return_value=("msedge", executable),
                    ),
                ):
                    manager = PluginManager(AppConfig(data_dir=Path(temp)))
                    dependency = DependencySpec("playwright>=1", "playwright", post_install=(command,))
                    plugin = PluginDescriptor(
                        "demo", "Demo", "", "1.0.0", 0, (), True, python_requirements=(dependency,)
                    )
                    progress = Mock()
                    with (
                        patch.object(manager, "descriptors", return_value=(plugin,)),
                        patch.object(manager, "dependency_status", side_effect=[
                            [{"installed": False}], [{"installed": True}],
                        ]),
                        patch.object(manager, "_run_install_command") as run,
                    ):
                        manager.install_dependencies("demo", progress)
                    if downloaded:
                        self.assertEqual(run.call_count, 2)
                        self.assertEqual(run.call_args.args[0], [
                            sys.executable if arg == "{python}" else arg for arg in command
                        ])
                        progress.log.assert_not_called()
                    else:
                        run.assert_called_once()
                        progress.log.assert_called_once_with(
                            f"检测到系统已安装浏览器（msedge: {executable}），跳过下载内置 Chromium",
                            "info",
                        )

    def test_post_install_is_kept_when_no_browser_exists(self) -> None:
        with patch.object(browser_launcher, "detect_system_chromium_browser", return_value=None):
            self.assertFalse(PluginManager._skip_playwright_download(
                ("playwright", "install", "chromium"), None
            ))

    def test_edge_only_with_chrome_preference_works_for_probe_and_launcher(self) -> None:
        manager = PluginManager(AppConfig())
        edge = Mock()

        def launch(*, channel=None, headless):
            if channel != "msedge":
                raise RuntimeError("Chrome and bundled Chromium are unavailable")
            return edge

        chromium = SimpleNamespace(launch=Mock(side_effect=launch))
        playwright = SimpleNamespace(chromium=chromium)
        sync_api = SimpleNamespace(sync_playwright=lambda: nullcontext(playwright))

        def run_probe(command, **_kwargs):
            try:
                exec(command[2], {})
            except RuntimeError:
                return SimpleNamespace(returncode=1)
            return SimpleNamespace(returncode=0)

        with (
            patch.dict(os.environ, {"FC_BROWSER_CHANNEL": "chrome"}),
            patch.object(browser_launcher, "detect_system_chromium_browser", return_value=("msedge", Path("edge"))),
            patch.dict(sys.modules, {"playwright.sync_api": sync_api}),
            patch("fuckclassroom.plugins.manager.subprocess.run", side_effect=run_probe),
        ):
            self.assertTrue(manager._probe_dependency("playwright_chromium"))
            self.assertIs(browser_launcher.launch_chromium(playwright, headless=True), edge)
        self.assertEqual(chromium.launch.call_args_list, [
            call(channel="chrome", headless=True), call(channel="msedge", headless=True),
        ] * 2)
        edge.close.assert_called_once_with()

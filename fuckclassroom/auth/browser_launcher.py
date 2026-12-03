"""Prefer an installed Chromium browser, with Playwright Chromium as fallback."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any


def detect_system_chromium_browser() -> tuple[str, Path] | None:
    if sys.platform == "win32":
        roots = (
            os.getenv("ProgramFiles"),
            os.getenv("ProgramFiles(x86)"),
            os.getenv("LocalAppData"),
        )
        for channel, executable in (
            ("msedge", "Microsoft/Edge/Application/msedge.exe"),
            ("chrome", "Google/Chrome/Application/chrome.exe"),
        ):
            for root in roots:
                if root and (path := Path(root) / executable).is_file():
                    return channel, path
    elif sys.platform == "darwin":
        for channel, app in (("msedge", "Microsoft Edge"), ("chrome", "Google Chrome")):
            path = Path("/Applications") / f"{app}.app" / "Contents" / "MacOS" / app
            if path.is_file():
                return channel, path
    elif sys.platform.startswith("linux"):
        for channel, commands in (
            ("msedge", ("microsoft-edge", "microsoft-edge-stable", "msedge")),
            ("chrome", ("google-chrome", "google-chrome-stable", "chrome")),
        ):
            for command in commands:
                if executable := shutil.which(command):
                    return channel, Path(executable)
    return None


def _browser_preference(preference: str | None) -> str:
    choice = (preference if preference is not None else os.getenv("FC_BROWSER_CHANNEL", "auto"))
    return choice.strip().lower()


def resolve_browser_channel(preference: str | None = None) -> str | None:
    choice = _browser_preference(preference)
    if choice in {"msedge", "chrome"}:
        return choice
    if choice == "auto" and (detected := detect_system_chromium_browser()) is not None:
        return detected[0]
    return None


def _browser_channel_candidates(preference: str | None) -> tuple[str | None, ...]:
    choice = _browser_preference(preference)
    if choice not in {"auto", "msedge", "chrome"}:
        return (None,)
    detected = detect_system_chromium_browser()
    candidates = [choice] if choice != "auto" else []
    if detected is not None and detected[0] not in candidates:
        candidates.append(detected[0])
    return (*candidates, None)


def launch_chromium(
    playwright_or_chromium: Any, *, headless: bool,
    browser_preference: str | None = None, **kwargs: Any,
) -> Any:
    chromium = getattr(playwright_or_chromium, "chromium", playwright_or_chromium)
    for channel in _browser_channel_candidates(browser_preference):
        if channel is None:
            break
        try:
            return chromium.launch(channel=channel, headless=headless, **kwargs)
        except Exception:
            # System browsers may be unavailable to Playwright despite detection.
            continue
    return chromium.launch(headless=headless, **kwargs)

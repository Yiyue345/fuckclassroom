"""Dev-only academic data source switcher (real GUET upstream vs local Rust mock server).

In production / release builds, ``FC_DEV_MODE`` is never set, so every helper
in this module unconditionally locks the application to the ``real`` source.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from .atomic import atomic_write_text

DEFAULT_MOCK_ACADEMIC_URL = "http://127.0.0.1:18765"
DEV_SOURCE_FILENAME = "dev_source.json"
AcademicSource = Literal["real", "mock"]


def is_dev_mode() -> bool:
    """Return True only when explicitly launched in development mode."""
    return os.getenv("FC_DEV_MODE", "").strip().lower() in {"1", "true", "yes", "on"}


def validate_mock_url(url: str) -> str:
    """Restrict mock backend URLs to explicit HTTP loopback endpoints."""
    raw = str(url or "").strip().rstrip("/")
    if not raw:
        return DEFAULT_MOCK_ACADEMIC_URL
    if any(ch.isspace() or ord(ch) < 32 for ch in raw):
        raise ValueError("模拟后端地址格式无效")
    parsed = urlsplit(raw)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("模拟后端地址仅允许 http://127.0.0.1:<端口> 或 http://localhost:<端口>")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("模拟后端端口无效") from exc
    if port is None or not (1 <= port <= 65535):
        raise ValueError("模拟后端必须指定有效端口（1–65535）")
    host = "127.0.0.1" if parsed.hostname == "localhost" else parsed.hostname
    return f"http://{host}:{port}"


@dataclass(frozen=True)
class DevSourceConfig:
    academic_source: AcademicSource = "real"
    mock_base_url: str = DEFAULT_MOCK_ACADEMIC_URL

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def dev_source_path(data_dir: Path) -> Path:
    return Path(data_dir) / DEV_SOURCE_FILENAME


def load_dev_source(data_dir: Path) -> DevSourceConfig:
    if not is_dev_mode():
        return DevSourceConfig()
    path = dev_source_path(data_dir)
    if not path.exists():
        return DevSourceConfig()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return DevSourceConfig()
    if not isinstance(payload, dict):
        return DevSourceConfig()
    raw_source = str(payload.get("academic_source") or "real").strip().lower()
    source: AcademicSource = "mock" if raw_source == "mock" else "real"
    raw_url = str(payload.get("mock_base_url") or DEFAULT_MOCK_ACADEMIC_URL)
    try:
        mock_url = validate_mock_url(raw_url)
    except ValueError:
        mock_url = DEFAULT_MOCK_ACADEMIC_URL
    return DevSourceConfig(academic_source=source, mock_base_url=mock_url)


def save_dev_source(
    data_dir: Path,
    *,
    academic_source: str,
    mock_base_url: str | None = None,
) -> DevSourceConfig:
    if not is_dev_mode():
        raise RuntimeError("当前不是开发模式，不允许切换数据源")
    normalized = str(academic_source or "").strip().lower()
    if normalized not in {"real", "mock"}:
        raise ValueError("数据源必须是 real 或 mock")
    current = load_dev_source(data_dir)
    resolved_url = (
        validate_mock_url(mock_base_url)
        if mock_base_url is not None
        else current.mock_base_url
    )
    updated = DevSourceConfig(
        academic_source="mock" if normalized == "mock" else "real",
        mock_base_url=resolved_url,
    )
    atomic_write_text(
        dev_source_path(data_dir),
        json.dumps(updated.to_dict(), ensure_ascii=False, indent=2),
    )
    return updated


def is_mock_academic_active(data_dir: Path) -> bool:
    return is_dev_mode() and load_dev_source(data_dir).academic_source == "mock"


def active_mock_base_url(data_dir: Path) -> str | None:
    if not is_dev_mode():
        return None
    cfg = load_dev_source(data_dir)
    return cfg.mock_base_url if cfg.academic_source == "mock" else None


def academic_storage_root(data_dir: Path) -> Path:
    """Isolate mock sessions, caches, and waitlists from real school data."""
    root = Path(data_dir)
    return root / "dev_mock" if is_mock_academic_active(root) else root


def _loopback_opener():
    # Never route local mock server traffic through system HTTP proxies.
    return build_opener(ProxyHandler({}))


def call_mock_admin(
    base_url: str,
    method: str,
    subpath: str,
    body: dict[str, Any] | None = None,
    *,
    timeout: float = 2.0,
) -> dict[str, Any]:
    validated = validate_mock_url(base_url)
    clean_subpath = "/" + subpath.lstrip("/")
    url = f"{validated}/__mock{clean_subpath}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=headers, method=method.upper())
    try:
        with _loopback_opener().open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            payload = json.loads(raw) if raw.strip() else {}
            return payload if isinstance(payload, dict) else {"ok": True, "data": payload}
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"模拟后端返回 HTTP {exc.code}：{detail}") from exc
    except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"无法连接本地模拟后端（{validated}）：{exc}") from exc


def probe_mock_server(base_url: str, *, timeout: float = 1.0) -> dict[str, Any]:
    validated = validate_mock_url(base_url)
    try:
        health = call_mock_admin(validated, "GET", "/health", timeout=timeout)
        return {
            "reachable": bool(health.get("ok")),
            "url": validated,
            "service": str(health.get("service") or "fc-mock-academic-server"),
            "version": str(health.get("version") or ""),
            "error": "",
        }
    except RuntimeError as exc:
        return {
            "reachable": False,
            "url": validated,
            "service": "fc-mock-academic-server",
            "version": "",
            "error": str(exc),
        }

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .atomic import atomic_write_text


@dataclass(frozen=True)
class CacheInfo:
    file_count: int
    total_bytes: int


class JsonCache:
    def __init__(self, root: Path) -> None:
        self.root = root

    def get(self, name: str) -> dict[str, Any] | None:
        return self.get_with_age(name)[0]

    def get_with_age(self, name: str) -> tuple[dict[str, Any] | None, float]:
        """Treat legacy, invalid and future timestamps as stale but keep readable data."""
        path = self._path(name)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, float("inf")
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
            return None, float("inf")
        try:
            updated = datetime.fromisoformat(payload["updated_at"])
            age = (datetime.now(updated.tzinfo) - updated).total_seconds()
        except (KeyError, TypeError, ValueError):
            age = float("inf")
        return payload["data"], age if age >= 0 else float("inf")

    def set(self, name: str, data: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        payload = {
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "data": data,
        }
        atomic_write_text(
            self._path(name),
            json.dumps(payload, ensure_ascii=False, indent=2),
        )

    def clear(self) -> None:
        if self.root.exists():
            shutil.rmtree(self.root)

    def info(self) -> CacheInfo:
        if not self.root.exists():
            return CacheInfo(0, 0)
        files = [path for path in self.root.rglob("*.json") if path.is_file()]
        return CacheInfo(
            file_count=len(files),
            total_bytes=sum(path.stat().st_size for path in files),
        )

    def _path(self, name: str) -> Path:
        safe_name = "".join(char if char.isalnum() or char in "._-" else "_" for char in name)
        return self.root / f"{safe_name}.json"

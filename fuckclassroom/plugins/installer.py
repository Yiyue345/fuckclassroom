"""Select and build the package installer command for plugin dependencies."""

from __future__ import annotations

import logging
import os
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

from ..core.config import AppConfig

logger = logging.getLogger(__name__)


def resolve_uv_binary(config: AppConfig | None = None) -> str | None:
    explicit_path = os.getenv("FC_UV_BIN")
    if explicit_path:
        candidate = Path(explicit_path)
        if candidate.is_file():
            return str(candidate.absolute())

    if config is not None:
        binary_name = "uv.exe" if os.name == "nt" else "uv"
        candidate = config.data_dir.parent / "runtime" / "uv" / binary_name
        if candidate.is_file():
            return str(candidate.absolute())

    if os.getenv("FC_INSTALLER_MODE", "").strip().lower() == "uv":
        path_binary = shutil.which("uv")
        if path_binary:
            candidate = Path(path_binary)
            if candidate.is_file():
                return str(candidate.absolute())

    return None


class PackageInstallerStrategy:
    def __init__(
        self, config: AppConfig, python_executable: str | None = None
    ) -> None:
        self.config = config
        self.python_executable = (
            sys.executable if python_executable is None else python_executable
        )
        requested_mode = os.getenv("FC_INSTALLER_MODE", "").strip().lower()
        self.uv_path = None if requested_mode == "pip" else resolve_uv_binary(config)
        self.mode = "uv" if self.uv_path is not None else "pip"
        if requested_mode == "uv" and self.uv_path is None:
            logger.warning("FC_INSTALLER_MODE requests uv, but uv is unavailable. Using pip.")

    def build_install_command(
        self, targets: Sequence[str], *, constraints_file: str | Path | None = None,
        dry_run: bool = False,
    ) -> list[str]:
        if self.uv_path is None:
            command = [self.python_executable, "-m", "pip", "install"]
        else:
            command = [
                self.uv_path,
                "pip",
                "install",
                "--python",
                self.python_executable,
                "--cache-dir",
                str(self.config.uv_cache_dir),
            ]
            if index_url := os.getenv("FC_UV_INDEX_URL"):
                command.extend(["--index-url", index_url])
            if find_links := os.getenv("FC_UV_FIND_LINKS"):
                command.extend(["--find-links", find_links])
        if constraints_file is not None:
            command.extend(["-c", str(constraints_file)])
        if dry_run:
            command.append("--dry-run")
        return [*command, *targets]

    def describe(self) -> dict[str, object]:
        return {
            "installer_mode": self.mode,
            "uv_path": self.uv_path,
            "python_executable": self.python_executable,
            "uv_cache_dir": str(self.config.uv_cache_dir),
        }


def describe_installer(config: AppConfig) -> dict[str, object]:
    return PackageInstallerStrategy(config).describe()

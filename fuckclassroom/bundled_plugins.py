"""Apply a one-time NSIS selection in the managed desktop environment."""

import hashlib
import importlib
import json
import subprocess
import sys
from pathlib import Path

from .core.config import AppConfig
from .plugins import PluginManager


def selected_plugins(packages, selection):
    ordered = []
    visiting = set()

    def add(name):
        if name in ordered:
            return
        if name not in packages or name in visiting or not name.isidentifier():
            raise ValueError(f"Invalid bundled plugin: {name}")
        visiting.add(name)
        for dependency in packages[name]["requires"]:
            add(dependency)
        visiting.remove(name)
        ordered.append(name)

    for name in selection:
        add(name)
    return ordered


def install(runtime: Path, app_root: Path) -> None:
    payload = runtime / "official"
    pending = payload / "pending.txt"
    if not pending.is_file():
        return
    packages = json.loads((payload / "index.json").read_bytes())
    config = AppConfig(data_dir=app_root / "data", plugins_dir_override=app_root / "plugins")
    manager = PluginManager(config)
    existing = {name for name in packages if (config.plugins_dir / name).exists()}
    requested = pending.read_text(encoding="ascii").split()
    if requested == ["auto"]:
        requested = [] if existing or manager.state_path.exists() else list(packages)
    # A new core environment also needs dependencies for plugins retained on upgrade.
    ordered = selected_plugins(packages, requested)
    needed = selected_plugins(packages, [*ordered, *sorted(existing)])
    for name in ordered:
        archive = payload / f"{name}.zip"
        if hashlib.sha256(archive.read_bytes()).hexdigest() != packages[name]["sha256"]:
            raise ValueError(f"Invalid plugin archive: {name}")
    requirements = {dep for name in needed for dep in packages[name]["dependencies"]}
    if requirements:
        subprocess.run([
            str(runtime / "uv/uv.exe"), "--no-config", "--offline", "pip", "install",
            "--python", sys.executable, "--no-index", "--find-links", str(payload / "wheels"),
            "--cache-dir", str(app_root / "cache/uv"), *sorted(requirements),
        ], check=True, timeout=600, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        importlib.invalidate_caches()
    for name in ordered:
        if name in existing:
            continue
        manager.install_from_path(str(payload / f"{name}.zip"), expected_id=name,
                                  expected_version=packages[name]["version"])
        manager.enable(name)
    pending.unlink()


if __name__ == "__main__":
    install(Path(sys.argv[1]), Path(sys.argv[2]))

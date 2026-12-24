"""Build and verify the offline plugin payload for the Windows installer."""

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.build_all_plugins import build_all
from scripts.prepare_desktop_runtime import (
    DEFAULT_CACHE, DEFAULT_OUTPUT, REPO_ROOT, copy_dependency_wheels,
    _replace_runtime_path, download_wheels, file_sha256, python_version, run_command,
)


def _publish_plugins(payload: Path, target: Path) -> None:
    previous = payload.parent / "previous"
    if target.exists():
        try:
            _replace_runtime_path(target, previous)
        except PermissionError:
            # Windows may lock a directory while still allowing file replacement.
            # Only use this fallback when no entries need adding or deleting.
            def entries(root):
                return {p.relative_to(root) for p in root.rglob("*") if p.is_file()}

            files = entries(payload)
            if files != entries(target):
                raise
            replaced = []
            try:
                for name in sorted(files, key=lambda p: (p.name == "index.json", p)):
                    if file_sha256(target / name) == file_sha256(payload / name):
                        continue
                    (previous / name).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(target / name, previous / name)
                    _replace_runtime_path(payload / name, target / name)
                    replaced.append(name)
            except OSError:
                for name in reversed(replaced):
                    _replace_runtime_path(previous / name, target / name)
                raise
            return
    try:
        _replace_runtime_path(payload, target)
    except OSError:
        if previous.exists():
            _replace_runtime_path(previous, target)
        raise


def stage(*, offline: bool, build_ui: bool) -> None:
    runtime = DEFAULT_OUTPUT
    python = runtime / "python/python.exe"
    cache = DEFAULT_CACHE / "plugin-wheels"
    index = build_all("0.3.0", REPO_ROOT / "output/plugin-releases", build_ui=build_ui)
    with tempfile.TemporaryDirectory(dir=runtime) as scratch:
        payload = Path(scratch) / "official"
        wheels = payload / "wheels"
        wheels.mkdir(parents=True)
        if offline:
            if not copy_dependency_wheels(cache, wheels):
                raise RuntimeError("No cached plugin wheels")
        else:
            download_wheels(python, python_version(python).removeprefix("Python "),
                            REPO_ROOT / "requirements/all.txt", wheels, DEFAULT_CACHE)
            cache.mkdir(parents=True, exist_ok=True)
            copy_dependency_wheels(wheels, cache)

        packages = {}
        requirements = set()
        for release in json.loads(index.read_bytes())["releases"]:
            plugin_id = release["plugin_id"]
            archive = payload / f"{plugin_id}.zip"
            shutil.copyfile(index.parent / release["archive"], archive)
            digest = file_sha256(archive).hex()
            if digest != (index.parent / release["checksum"]).read_text().split()[0]:
                raise ValueError(f"Checksum mismatch for {plugin_id}")
            with ZipFile(archive) as package:
                spec = json.loads(package.read("plugin.json"))
            deps = [item if isinstance(item, str) else item["requirement"]
                    for item in spec.get("python_requires", [])]
            requirements.update(deps)
            packages[plugin_id] = dict(sha256=digest, requires=spec.get("requires", []),
                                       dependencies=deps, version=spec["version"])
        probe = Path(scratch) / "probe"
        uv = [runtime / "uv/uv.exe", "--no-config", "--offline", "--no-cache"]
        run_command([*uv, "venv", "--python", python, probe])
        run_command([*uv, "pip", "install", "--dry-run", "--python", probe / "Scripts/python.exe", "--no-index",
                     "--find-links", wheels, *sorted(requirements)])
        (payload / "index.json").write_text(json.dumps(packages, indent=2), encoding="utf-8")
        target = runtime / "official"
        _publish_plugins(payload, target)
        print(f"Staged {len(packages)} official plugins at {target}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--skip-ui", action="store_true")
    args = parser.parse_args()
    stage(offline=args.offline, build_ui=not args.skip_ui)

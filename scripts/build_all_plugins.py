"""Build Registry v1 release fragments and Plugin UI v1 bundles for official plugins."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.build_plugin_release import (
    ROOT,
    ReleaseError,
    _check_version,
    _file_sha256,
    _json_bytes,
    _OFFICIAL_PLUGINS,
    build,
)


def _node_tool(package: Path, entry: str, *args: str) -> None:
    for directory in (package, ROOT / "apps/desktop", ROOT):
        executable = directory / "node_modules" / entry
        if executable.is_file():
            subprocess.run(["node", str(executable), *args], cwd=package, check=True)
            return
    raise ReleaseError(f"Node tool {entry} is missing. Install the frontend workspace dependencies first.")


def _build_uis(plugin_ids: list[str]) -> None:
    _node_tool(ROOT / "packages/plugin-ui-sdk", "typescript/bin/tsc", "-p", "tsconfig.json")
    subprocess.run(["node", str(ROOT / "packages/ui-kit/scripts/build.mjs")], cwd=ROOT, check=True)
    for plugin_id in plugin_ids:
        package = ROOT / "plugins-ui" / plugin_id
        _node_tool(package, "vue-tsc/bin/vue-tsc.js", "--noEmit")
        _node_tool(package, "vite/bin/vite.js", "build")


def build_all(
    version: str, out_dir: Path, *, build_ui: bool = False, plugins: list[str] | None = None,
) -> Path:
    """Publish an immutable batch of plugin releases and return the local manifest index."""
    _check_version(version)
    selected = set(_OFFICIAL_PLUGINS if plugins is None else plugins)
    if not selected or selected - _OFFICIAL_PLUGINS:
        raise ReleaseError(f"Select official plugin IDs from: {', '.join(sorted(_OFFICIAL_PLUGINS))}")
    plugin_ids = sorted(selected)
    if build_ui:
        _build_uis(plugin_ids)

    for plugin_id in plugin_ids:
        if not (ROOT / "plugins-ui" / plugin_id / "dist/index.html").is_file():
            raise ReleaseError(f"Missing plugins-ui/{plugin_id}/dist/index.html. Run with --build-ui.")

    output = out_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    index = output / "manifest-index.json"
    with tempfile.TemporaryDirectory(prefix=".plugin-releases-", dir=output) as temp:
        stage = Path(temp) / "batch"
        releases = []
        digests = {}
        for plugin_id in plugin_ids:
            archive, checksum, record = build(
                ROOT / "fuckclassroom/plugins" / plugin_id,
                version,
                stage / plugin_id,
                ui_dist=ROOT / "plugins-ui" / plugin_id / "dist",
            )
            metadata = json.loads(record.read_bytes())
            if metadata["plugin_id"] != plugin_id:
                raise ReleaseError(f"Unexpected plugin ID in {plugin_id}/plugin.json: {metadata['plugin_id']!r}")
            releases.append({
                "plugin_id": plugin_id,
                "archive": archive.relative_to(stage).as_posix(),
                "checksum": checksum.relative_to(stage).as_posix(),
                "release_record": record.relative_to(stage).as_posix(),
            })
            for path in (archive, checksum, record):
                digests[path.relative_to(stage).as_posix()] = _file_sha256(path)

        batch = Path("batches") / hashlib.sha256(_json_bytes(digests)).hexdigest()
        destination = output / batch
        destination.parent.mkdir(exist_ok=True)
        try:
            stage.rename(destination)
        except OSError:
            # A retry or concurrent build may already have published identical files.
            # Reuse them only if all referenced artifacts still match.
            if not destination.is_dir() or any(
                not (destination / name).is_file() or _file_sha256(destination / name) != digest
                for name, digest in digests.items()
            ):
                raise

        for item in releases:
            for key in ("archive", "checksum", "release_record"):
                item[key] = (batch / item[key]).as_posix()
        staged_index = Path(temp) / index.name
        staged_index.write_bytes(_json_bytes({"schema_version": 1, "version": version, "releases": releases}))
        staged_index.replace(index)
    return index


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--build-ui", action="store_true", help="Type-check and build the selected Vue UIs first")
    parser.add_argument("--plugins", nargs="+", choices=sorted(_OFFICIAL_PLUGINS), help="Default: all official plugins")
    args = parser.parse_args(argv)
    try:
        print(build_all(**vars(args)))
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"error: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

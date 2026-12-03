"""Build a Registry v1 release from a plugin directory and optional Vite output.

The record is a local fragment. Registry import supplies publication metadata
and computes its own artifact size and checksum from the uploaded ZIP.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import ntpath
import re
import stat
import sys
import tempfile
import tokenize
import zipfile
from html.parser import HTMLParser
from importlib.util import resolve_name
from pathlib import Path, PurePosixPath, PureWindowsPath


ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from fuckclassroom.core.config import AppConfig
from fuckclassroom.desktop_plugin_ui import _UI_SPEC
from fuckclassroom.plugins.manager import (
    _MAX_PLUGIN_ZIP_COMPRESSION_RATIO,
    _MAX_PLUGIN_ZIP_FILES,
    _ZIP_RATIO_CHECK_MIN_BYTES,
    PluginManager,
    PluginManagerError,
    read_ui_capabilities,
)
from fuckclassroom.plugins.registry_client import MAX_ARTIFACT_BYTES


_SEMVER = re.compile(
    r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-(?P<pre>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)
_PLUGIN_ID = re.compile(r"[a-z][a-z0-9_-]{1,63}")
_UI_SCHEMA = ROOT / "schemas/plugin-ui/v1/manifest.schema.json"
_OFFICIAL_PLUGINS = frozenset({
    "ai_summary", "attendance", "classroom", "course_selection",
    "lab_selection", "ocr", "processing", "transcription",
})
_UI_TEXT_SUFFIXES = {".html", ".css", ".js", ".mjs"}
_EXTERNAL_URL = re.compile(r"^(?:https?:)?//", re.IGNORECASE)
_CDN = re.compile(
    r"(?<![\w.-])(?:cdn\.jsdelivr\.net|unpkg\.com|cdnjs\.cloudflare\.com|"
    r"fonts\.(?:googleapis|gstatic)\.com)(?![\w.-])",
    re.IGNORECASE,
)
_CSS_REFERENCE = re.compile(
    r"""(?:@import\s+(?:url\s*\(\s*)?|url\s*\(\s*)['"]?((?:https?:)?//[^\s'")]+)""",
    re.IGNORECASE,
)
_CSS_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_JS_MODULE = re.compile(
    r"""(?:\b(?:import\s*(?:\(\s*)?|from\s+|importScripts\s*\(\s*|new\s+URL\s*\(\s*)|"""
    r"""\.(?:src|href)\s*=\s*)['"]((?:https?:)?//[^\s'"]+)""",
    re.IGNORECASE,
)
_JS_ASSET = re.compile(
    r"""['"\x60]((?:https?:)?//[^\s'"\x60?#]+\.(?:[mc]?js|css|woff2?|ttf|otf|eot)"""
    r"""(?:[?#][^\s'"\x60]*)?)['"\x60]""",
    re.IGNORECASE,
)
_IMPORT_MAP_URL = re.compile(r"""["']((?:https?:)?//[^\s"']+)""", re.IGNORECASE)


class ReleaseError(ValueError):
    """Invalid release inputs or artifact."""


def _check_version(version: str) -> None:
    match = _SEMVER.fullmatch(version) if isinstance(version, str) else None
    if not match or any(
        part.isdigit() and len(part) > 1 and part.startswith("0")
        for part in (match["pre"] or "").split(".")
    ):
        raise ReleaseError(f"Version must be strict SemVer: {version!r}")


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True)
            + "\n").encode("utf-8")


def _file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _json_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for name, value in pairs:
        if name in result:
            raise ReleaseError(f"plugin.json contains duplicate field {name!r}")
        result[name] = value
    return result


def _validate_schema(value, schema: dict, document: dict, path: str = "plugin.json") -> None:
    """Validate the keywords used by the checked-in Plugin UI v1 manifest schema."""
    known = {
        "$schema", "$id", "$defs", "$ref", "title", "description", "type",
        "const", "pattern", "minLength", "minimum", "items", "properties", "required",
    }
    if unknown := schema.keys() - known:
        raise ReleaseError(f"Unsupported manifest schema keywords: {sorted(unknown)}")
    if reference := schema.get("$ref"):
        prefix = "#/$defs/"
        if not reference.startswith(prefix):
            raise ReleaseError(f"Unsupported manifest schema reference: {reference}")
        _validate_schema(value, document["$defs"][reference.removeprefix(prefix)], document, path)
    json_types = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool}
    if (kind := schema.get("type")) is not None and type(value) is not json_types[kind]:
        raise ReleaseError(f"{path} must be of type {kind}")
    if "const" in schema and (type(value) is not type(schema["const"]) or value != schema["const"]):
        raise ReleaseError(f"{path} must be {schema['const']!r}")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            raise ReleaseError(f"{path} must not be empty")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            raise ReleaseError(f"{path} has an invalid value: {value!r}")
    if "minimum" in schema and value < schema["minimum"]:
        raise ReleaseError(f"{path} must be at least {schema['minimum']}")
    if isinstance(value, dict):
        for name in schema.get("required", []):
            if name not in value:
                raise ReleaseError(f"{path}.{name} is required")
        for name, child in schema.get("properties", {}).items():
            if name in value:
                _validate_schema(value[name], child, document, f"{path}.{name}")
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            _validate_schema(item, schema["items"], document, f"{path}[{index}]")


def _check_archive_path(name: str) -> None:
    for part in name.split("/"):
        reserved = (
            ntpath.isreserved(part) if hasattr(ntpath, "isreserved") else PureWindowsPath(part).is_reserved()
        )
        if (not part or part in {".", ".."} or part.endswith((".", " "))
                or any(char in '\\:*?"<>|' or ord(char) < 32 for char in part)
                or reserved):
            raise ReleaseError(f"Unsafe archive path: {name!r}")
        if (part.startswith(".") or part.casefold() in {"__pycache__", "node_modules"}
                or Path(part).suffix.lower() in {".pyc", ".pyo"}):
            raise ReleaseError(f"Hidden or generated junk is not allowed in a release: {name!r}")


def _file_stat(path: Path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ReleaseError(f"Symlinks and reparse points are not allowed: {path}")
    return info


def _input_root(path: Path) -> Path:
    if ".." in path.parts:
        raise ReleaseError(f"Input directory contains path traversal ('..'): {path}")
    path = path.absolute()
    try:
        for directory in (*reversed(path.parents), path):
            if not stat.S_ISDIR(_file_stat(directory).st_mode):
                raise ReleaseError(f"Input must be a directory: {directory}")
    except FileNotFoundError as exc:
        raise ReleaseError(f"Input directory does not exist: {path}") from exc
    return path


def _collect(
    root: Path, *, prefix: str = "", exclude: tuple[Path, ...] = (),
    skip_python_cache: bool = False,
) -> dict[str, Path]:
    files = {}
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            name = prefix + path.relative_to(root).as_posix()
            mode = _file_stat(path).st_mode
            if skip_python_cache and path.name == "__pycache__" and stat.S_ISDIR(mode):
                continue
            _check_archive_path(name)
            if path in exclude and stat.S_ISDIR(mode):
                continue
            if stat.S_ISDIR(mode):
                pending.append(path)
            elif stat.S_ISREG(mode):
                files[name] = path
                if len(files) > _MAX_PLUGIN_ZIP_FILES:
                    raise ReleaseError(f"Release exceeds {_MAX_PLUGIN_ZIP_FILES} files")
            else:
                raise ReleaseError(f"Release inputs must be regular files or directories: {path}")
    return files


def _check_layout(files: dict[str, Path]) -> None:
    if len(files) > _MAX_PLUGIN_ZIP_FILES:
        raise ReleaseError(f"Release exceeds {_MAX_PLUGIN_ZIP_FILES} files")
    seen = {}
    for name in files:
        path = PurePosixPath(name)
        for item in (path, *path.parents):
            part = item.as_posix()
            key = part.casefold()
            if seen.setdefault(key, part) != part or (item != path and part in files):
                raise ReleaseError(f"Conflicting archive paths: {name!r} and {seen[key]!r}")


def _read_file(path: Path, limit: int) -> bytes:
    info = _file_stat(path)
    if not stat.S_ISREG(info.st_mode):
        raise ReleaseError(f"Release input must be a regular file: {path}")
    if info.st_size <= limit:
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) <= limit:
            return data
    raise ReleaseError(f"Uncompressed release exceeds 100 MiB: {path}")


def _external_reference(url: str, name: str) -> None:
    raise ReleaseError(f"External UI resource is not allowed in {name}: {url[:200]}")


def _scan_text(source: str, name: str, *patterns: re.Pattern) -> None:
    for pattern in patterns:
        text = _CSS_COMMENT.sub(" ", source) if pattern is _CSS_REFERENCE else source
        if match := pattern.search(text):
            _external_reference(match[1] if pattern.groups else match[0], name)


class _UiHtml(HTMLParser):
    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name
        self.inline = ()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.inline = ()
        for key, value in attrs:
            if value is None:
                continue
            if (tag, key) in {("script", "src"), ("link", "href"), ("base", "href")}:
                url = re.sub(r"[\t\r\n]", "", value).strip().replace("\\", "/")
                if _EXTERNAL_URL.match(url):
                    _external_reference(url, self.name)
            if key == "style":
                _scan_text(value, self.name, _CSS_REFERENCE)
        if tag == "style":
            self.inline = (_CSS_REFERENCE,)
        elif tag == "script":
            self.inline = (_JS_MODULE, _JS_ASSET)
            if dict(attrs).get("type") == "importmap":
                self.inline = (_IMPORT_MAP_URL,)

    def handle_endtag(self, tag: str) -> None:
        self.inline = ()

    def handle_data(self, data: str) -> None:
        _scan_text(data, self.name, *self.inline)


def _scan_ui(name: str, source: bytes) -> None:
    suffix = PurePosixPath(name).suffix.lower()
    if not name.startswith("ui/") or suffix not in _UI_TEXT_SUFFIXES:
        return
    try:
        content = source.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ReleaseError(f"UI text assets must be UTF-8: {name}") from exc
    _scan_text(content, name, _CDN)
    if suffix == ".html":
        parser = _UiHtml(name)
        parser.feed(content)
        parser.close()
    elif suffix == ".css":
        _scan_text(content, name, _CSS_REFERENCE)
    else:
        _scan_text(content, name, _JS_MODULE, _JS_ASSET)


def _official_python(source: bytes, name: str, plugin_id: str) -> bytes:
    """Adapt in-tree official snapshots to the external loader's package root."""
    canonical = f"fuckclassroom.plugins.{plugin_id}"
    subpackages = PurePosixPath(name).parent.parts
    package = ".".join((canonical, *subpackages))
    encoding, _ = tokenize.detect_encoding(io.BytesIO(source).readline)
    lines = source.decode(encoding).encode("utf-8").splitlines(keepends=True)
    imports = sorted(
        (node for node in ast.walk(ast.parse(source, filename=name)) if isinstance(node, ast.ImportFrom)),
        key=lambda node: (node.lineno, node.col_offset),
        reverse=True,
    )
    for node in imports:
        module = "." * node.level + (node.module or "")
        resolved = resolve_name(module, package)
        if node.level and (resolved == canonical or resolved.startswith(canonical + ".")):
            continue
        if not node.level and not resolved.startswith(canonical + "."):
            continue
        replacement = resolved
        if not node.level:
            replacement = "." * (len(subpackages) + 1) + resolved.removeprefix(canonical + ".")
        index = node.lineno - 1
        start = node.col_offset
        # Match the import target only, so aliases, comments and line numbers survive.
        target = re.match(rb"from[ \t]+([.\w]+)", lines[index][start:])
        if target is None or target[1] != module.encode("utf-8"):
            raise ReleaseError(f"Cannot relocate import in {name}:{node.lineno}: {module!r}")
        left, right = target.span(1)
        lines[index] = lines[index][:start + left] + replacement.encode() + lines[index][start + right:]
    return b"".join(lines).decode("utf-8").encode(encoding)


def _runtime(manifest: dict, entry: str, stage: Path) -> dict:
    # The manager reads the exact manifest that will go into the ZIP. It checks
    # entry existence only, so the staged marker avoids copying or importing code.
    package = stage / "manifest-check"
    package.mkdir()
    (package / "plugin.json").write_bytes(_json_bytes(manifest))
    (package / entry).parent.mkdir(parents=True, exist_ok=True)
    (package / entry).touch()
    try:
        descriptor = PluginManager(AppConfig(data_dir=stage))._read_external_manifest(package)
    except PluginManagerError as exc:
        raise ReleaseError(f"Invalid plugin.json: {exc}") from exc
    ui_modes = descriptor.ui_modes
    if ui_modes is None:
        ui_modes = ("desktop",) if "ui" in manifest else ()
    runtime = {
        "api_version": descriptor.api_version,
        "app_requires": descriptor.app_requires,
        "requires": list(descriptor.requires),
        "execution": descriptor.execution,
        "entry": descriptor.entry,
        "python_requires": [
            {"requirement": dependency.requirement, "import": dependency.import_name,
             "optional": dependency.optional}
            for dependency in descriptor.python_requirements
        ],
        "ui_api_version": descriptor.ui_api_version,
        "ui_modes": list(ui_modes),
    }
    if descriptor.desktop_only:
        runtime["desktop_only"] = True
    if descriptor.execution == "process":
        if descriptor.rpc_api_version != 1:
            raise ReleaseError("plugin.json.rpc_api_version must be 1 for process releases")
        runtime.update(
            route_prefix=descriptor.route_prefix,
            rpc_api_version=descriptor.rpc_api_version,
            rpc_permissions=list(descriptor.rpc_permissions),
        )
    return runtime


def _write_zip(
    archive: Path, manifest: dict, files: dict[str, Path], *, official: bool,
) -> None:
    total = 0
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
        for name in sorted(files):
            source = (_json_bytes(manifest) if name == "plugin.json"
                      else _read_file(files[name], MAX_ARTIFACT_BYTES - total))
            if PurePosixPath(name).suffix.lower() == ".py":
                try:
                    if official:
                        source = _official_python(source, name, manifest["id"])
                    compile(source, name, "exec", dont_inherit=True)
                except (ImportError, SyntaxError, UnicodeError) as exc:
                    raise ReleaseError(f"Invalid Python source {name}: {exc}") from exc
            _scan_ui(name, source)
            total += len(source)
            if total > MAX_ARTIFACT_BYTES:
                raise ReleaseError("Uncompressed release exceeds 100 MiB")
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | 0o644) << 16
            bundle.writestr(entry, source, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            if (entry.file_size >= _ZIP_RATIO_CHECK_MIN_BYTES
                    and entry.file_size > max(1, entry.compress_size) * _MAX_PLUGIN_ZIP_COMPRESSION_RATIO):
                raise ReleaseError(f"Abnormal ZIP compression ratio: {name}")
    if archive.stat().st_size > MAX_ARTIFACT_BYTES:
        raise ReleaseError("Release ZIP exceeds 100 MiB")


def build(
    plugin_dir: Path,
    version: str,
    out_dir: Path,
    *,
    ui_dist: Path | None = None,
    channel: str = "stable",
    allow_headless_only: bool = False,
) -> tuple[Path, Path, Path]:
    """Return the ZIP, SHA-256 file and release record for a validated build.

    A missing page may fall back to a backend-only package when explicitly
    allowed. A supplied UI dist must always produce a usable page.
    """
    _check_version(version)
    if channel not in {"stable", "beta"}:
        raise ReleaseError(f"Channel must be stable or beta: {channel!r}")
    root = _input_root(Path(plugin_dir))
    dist = _input_root(Path(ui_dist)) if ui_dist is not None else None
    output = Path(out_dir).resolve()
    if output == root or (dist is not None and (dist == root or output.is_relative_to(dist))):
        raise ReleaseError("The output directory and UI dist must not overlap the input roots")

    excluded = (output,) if dist is None or dist == root / "ui" else (output, dist)
    files = _collect(root, exclude=excluded, skip_python_cache=True)
    if "plugin.json" not in files:
        raise ReleaseError("Plugin directory is missing plugin.json")
    try:
        manifest = json.loads(_read_file(files["plugin.json"], MAX_ARTIFACT_BYTES),
                              object_pairs_hook=_json_object)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ReleaseError(f"Invalid plugin.json: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ReleaseError("plugin.json must be an object")
    try:
        read_ui_capabilities(manifest)
    except PluginManagerError as exc:
        raise ReleaseError(f"Invalid plugin.json: {exc}") from exc
    plugin_id = manifest.get("id")
    if not isinstance(plugin_id, str) or not _PLUGIN_ID.fullmatch(plugin_id):
        raise ReleaseError("plugin.json.id must be a valid plugin ID")
    if type(manifest.get("api_version")) is not int or manifest["api_version"] != 1:
        raise ReleaseError("plugin.json.api_version must be 1")
    if not isinstance(manifest.get("name"), str) or not manifest["name"].strip():
        raise ReleaseError("plugin.json.name must be a non-empty string")
    if not isinstance(manifest.get("version"), str) or not manifest["version"].strip():
        raise ReleaseError("plugin.json.version must be a non-empty string")
    entry = manifest.get("entry", "plugin.py")
    if not isinstance(entry, str):
        raise ReleaseError("plugin.json.entry must be a relative Python file path")
    _check_archive_path(entry)
    if PurePosixPath(entry).suffix != ".py" or entry not in files:
        raise ReleaseError(f"plugin.json.entry must name an included Python file: {entry!r}")
    page = None
    if "ui" in manifest:
        schema = json.loads(_UI_SCHEMA.read_text(encoding="utf-8"))
        _validate_schema(manifest, schema, schema)
        try:
            _UI_SPEC.validate_python(manifest["ui"], strict=True)
        except ValueError as exc:
            raise ReleaseError(f"Invalid desktop UI in plugin.json: {exc}") from exc
        page = manifest["ui"].get("page")
    if dist is not None:
        if page is None:
            raise ReleaseError("--ui-dist requires a ui.page declaration in plugin.json")
        files.update(_collect(dist, prefix="ui/"))
    _check_layout(files)
    if page is not None and page["entry"] not in files:
        if not allow_headless_only or dist is not None:
            raise ReleaseError(f"ui.page.entry is missing from the release: {page['entry']!r}")
        if entry.startswith("ui/"):
            raise ReleaseError("Cannot omit ui/ because it contains the Python entry")
        files = {name: path for name, path in files.items() if not name.startswith("ui/")}
        for key in ("ui", "ui_api_version", "desktop_only"):
            manifest.pop(key, None)
        modes = manifest.get("ui_modes")
        if isinstance(modes, list):
            manifest["ui_modes"] = [mode for mode in modes if mode != "desktop"]
    manifest["version"] = version

    official = plugin_id in _OFFICIAL_PLUGINS
    filename = f"{plugin_id}-{version}.zip"
    checksum_name = f"{filename}.sha256"
    record_name = "release-record.json"
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".plugin-release-", dir=output) as temp:
        stage = Path(temp)
        runtime = _runtime(manifest, entry, stage)
        archive = stage / filename
        _write_zip(archive, manifest, files, official=official)
        sha256 = _file_sha256(archive)
        (stage / checksum_name).write_bytes(f"{sha256}  {filename}\n".encode("ascii"))
        (stage / record_name).write_bytes(_json_bytes({
            "plugin_id": plugin_id,
            "version": version,
            "channel": channel,
            "runtime": runtime,
            "artifact": {"filename": filename, "sha256": sha256, "size_bytes": archive.stat().st_size},
        }))
        for name in (filename, checksum_name, record_name):
            (stage / name).replace(output / name)
    return output / filename, output / checksum_name, output / record_name


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plugin-dir", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--ui-dist", type=Path, help="Merge built Vite assets into the archive's ui/ directory")
    parser.add_argument("--channel", choices=("stable", "beta"), default="stable")
    parser.add_argument("--allow-headless-only", action="store_true",
                        help="Package the backend if the declared UI page has not been built")
    args = parser.parse_args(argv)
    try:
        paths = build(**vars(args))
    except (ValueError, OSError) as exc:
        parser.exit(1, f"error: {exc}\n")
    for path in paths:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

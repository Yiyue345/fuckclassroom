"""Stage and validate the Windows x64 offline runtime bundled by Tauri."""

from __future__ import annotations

import argparse
import ast
import base64
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

if __package__:
    from .generate_updater_manifest import _SEMVER
else:
    from generate_updater_manifest import _SEMVER


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = REPO_ROOT / "apps/desktop/src-tauri/resources/runtime"
DEFAULT_CACHE = REPO_ROOT / ".cache/desktop-runtime"
RUNTIME_PATHS = {
    "python_relpath": "python/python.exe",
    "uv_relpath": "uv/uv.exe",
    "wheelhouse_relpath": "wheelhouse",
    "requirements_relpath": "requirements-core.txt",
}
APP_WHEEL = re.compile(r"fuckclassroom-(?P<version>[^-]+)-py3-none-any\.whl")
VERSION = re.compile(
    r"\s*v?(?:(?P<epoch>[0-9]+)!)?(?P<release>[0-9]+(?:\.[0-9]+)*)"
    r"(?:[-_.]?(?P<pre>alpha|beta|preview|pre|rc|a|b|c)[-_.]?(?P<pre_num>[0-9]+)?)?"
    r"(?:-(?P<post_dash>[0-9]+)|[-_.]?(?P<post>post|rev|r)[-_.]?(?P<post_num>[0-9]+)?)?"
    r"(?:[-_.]?(?P<dev>dev)[-_.]?(?P<dev_num>[0-9]+)?)?"
    r"(?:\+(?P<local>[a-z0-9]+(?:[-_.][a-z0-9]+)*))?\s*",
    re.IGNORECASE | re.ASCII,
)


def normalize_version(value: str) -> str:
    """Normalize PEP 440 spellings without importing a build backend."""
    match = VERSION.fullmatch(value)
    if match is None:
        raise ValueError(f"__version__ is not a PEP 440 version: {value!r}")
    parts = match.groupdict()
    release = ".".join(str(int(piece)) for piece in parts["release"].split("."))
    epoch = int(parts["epoch"] or 0)
    version = f"{epoch}!{release}" if epoch else release
    if parts["pre"]:
        aliases = {"alpha": "a", "beta": "b", "c": "rc", "pre": "rc", "preview": "rc"}
        pre = parts["pre"].lower()
        version += f"{aliases.get(pre, pre)}{int(parts['pre_num'] or 0)}"
    if parts["post"] or parts["post_dash"]:
        version += f".post{int(parts['post_num'] or parts['post_dash'] or 0)}"
    if parts["dev"]:
        version += f".dev{int(parts['dev_num'] or 0)}"
    if parts["local"]:
        segments = re.split(r"[-_.]", parts["local"].lower())
        version += "+" + ".".join(str(int(part)) if part.isdigit() else part for part in segments)
    return version


def read_app_version(package_dir: Path) -> str:
    source = package_dir / "__init__.py"
    for node in ast.parse(source.read_bytes(), filename=str(source)).body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(target, ast.Name) and target.id == "__version__" for target in targets):
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    return normalize_version(node.value.value)
                break
    raise ValueError(f"Define __version__ as a string literal in {source}")


def check_release_tag(tag: str, package_dir: Path) -> str:
    """Return the Tauri version after checking the Python wheel version."""
    version = tag.removeprefix("v")
    if version == tag or not _SEMVER.fullmatch(version):
        raise ValueError(f"Release tag {tag!r} must be v followed by a SemVer version")
    try:
        expected = normalize_version(version)
    except ValueError as exc:
        raise ValueError(f"Release tag {tag!r} must also represent a PEP 440 version") from exc
    actual = read_app_version(package_dir)
    if actual != expected:
        raise ValueError(f"Release tag {tag!r} maps to {expected!r}, but fuckclassroom.__version__ is {actual!r}")
    return version


def build_app_wheel(package_dir: Path, wheelhouse: Path) -> Path:
    version = read_app_version(package_dir)
    dist_info = f"fuckclassroom-{version}.dist-info"
    wheelhouse.mkdir(parents=True, exist_ok=True)
    wheel = wheelhouse / f"fuckclassroom-{version}-py3-none-any.whl"
    for old_wheel in wheelhouse.glob("fuckclassroom-*.whl"):
        old_wheel.unlink()

    record = io.StringIO(newline="")
    rows = csv.writer(record, lineterminator="\n")
    with zipfile.ZipFile(wheel, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        def add_file(name: str, data: bytes) -> None:
            # Fixed timestamps and file modes keep the wheel reproducible.
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, data)
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
            rows.writerow((name, f"sha256={digest.decode('ascii')}", len(data)))

        for path in sorted(package_dir.rglob("*")):
            relative = path.relative_to(package_dir)
            if "__pycache__" not in relative.parts and path.suffix.lower() not in {".pyc", ".pyo"}:
                if path.is_file():
                    add_file(f"fuckclassroom/{relative.as_posix()}", path.read_bytes())
        add_file(f"{dist_info}/METADATA", (
            f"Metadata-Version: 2.1\nName: fuckclassroom\nVersion: {version}\n\n"
        ).encode("utf-8"))
        add_file(f"{dist_info}/WHEEL", (
            b"Wheel-Version: 1.0\nGenerator: prepare_desktop_runtime\n"
            b"Root-Is-Purelib: true\nTag: py3-none-any\n\n"
        ))
        add_file(f"{dist_info}/top_level.txt", b"fuckclassroom\n")
        record_name = f"{dist_info}/RECORD"
        rows.writerow((record_name, "", ""))
        archive.writestr(zipfile.ZipInfo(record_name), record.getvalue().encode("utf-8"))
    return wheel


def run_command(args, *, cwd=None, env=None, timeout=120) -> str:
    command = [os.fspath(arg) for arg in args]
    try:
        result = subprocess.run(
            command, cwd=cwd, env=env, check=True, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip() or exc.stdout.strip() or f"exit code {exc.returncode}"
        raise RuntimeError(f"{subprocess.list2cmdline(command)} failed:\n{detail}") from exc
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise RuntimeError(f"Could not run {subprocess.list2cmdline(command)}: {exc}") from exc
    return (result.stdout or result.stderr).strip()


def python_version(python: Path) -> str:
    version = run_command([python, "-I", "-B", "--version"])
    platform = run_command([
        python, "-I", "-B", "-c", "import sysconfig; print(sysconfig.get_platform())",
    ])
    if platform != "win-amd64" or not re.fullmatch(r"Python [0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError(f"Expected standalone Windows x64 CPython at {python}, got {version} ({platform})")
    return version


def has_standalone_layout(directory: Path) -> bool:
    return (
        (directory / "python.exe").is_file()
        and (directory / "Lib").is_dir()
        and any(dll.is_file() for dll in directory.glob("python3[0-9]*.dll"))
    )


def select_python(args: argparse.Namespace, uv: Path, output: Path, cache: Path) -> Path:
    install_root = cache / "python"
    if args.python_dir is not None:
        candidates = [args.python_dir.resolve()]
    else:
        if not args.skip_download:
            install_root.mkdir(parents=True, exist_ok=True)
            env = {**os.environ, "UV_PYTHON_PREFERENCE": "only-managed", "UV_CACHE_DIR": str(cache / "uv")}
            run_command([
                uv, "python", "install", args.python_version, "--install-dir", install_root, "--no-bin",
            ], env=env, timeout=600)
        managed = []
        for path in install_root.glob("cpython-*"):
            match = re.match(r"cpython-(\d+)\.(\d+)\.(\d+)-", path.name)
            if match is not None:
                managed.append((tuple(map(int, match.groups())), path))
        candidates = [install_root]
        for _, path in sorted(managed, reverse=True):
            candidates.extend((path, path / "install", path / "python"))
        if args.skip_download:
            candidates.insert(0, output / "python")

    requested = args.python_version.split(".")
    for candidate in candidates:
        if not has_standalone_layout(candidate):
            continue
        try:
            version = python_version(candidate / "python.exe")
        except (RuntimeError, ValueError):
            if args.python_dir is not None:
                raise
            continue
        if version.removeprefix("Python ").split(".")[:len(requested)] == requested:
            return candidate
    raise ValueError(
        f"No standalone Windows x64 CPython {args.python_version} with python.exe, python3*.dll and Lib/ "
        f"found at {args.python_dir or install_root}. Supply --python-dir or run without --skip-download."
    )


def copy_python(source: Path, destination: Path) -> None:
    if destination.is_relative_to(source):
        raise ValueError(f"Staging directory must be outside the supplied Python directory: {source}")

    def ignore(directory: str, names: list[str]) -> set[str]:
        ignored = set(shutil.ignore_patterns("*.pyc", "*.pyo", "__pycache__")(directory, names))
        relative = Path(directory).relative_to(source)
        if relative == Path("Lib"):
            ignored.add("test")
        if relative == Path("."):
            ignored.update({"Doc", "Tools"})
        return ignored

    shutil.copytree(source, destination, ignore=ignore, copy_function=shutil.copyfile)


def copy_dependency_wheels(source: Path, destination: Path) -> bool:
    found = False
    for wheel in source.glob("*.whl"):
        if wheel.is_file() and not wheel.name.lower().startswith("fuckclassroom-"):
            shutil.copyfile(wheel, destination / wheel.name)
            found = True
    return found


def download_wheels(python: Path, version: str, requirements: Path, wheelhouse: Path, cache: Path,
                    *, native: bool = False) -> None:
    download = ["-m", "pip", "download", "--only-binary=:all:"]
    destinations = ["--dest", wheelhouse, "-r", requirements]
    env = {**os.environ, "PIP_CACHE_DIR": str(cache / "pip")}
    if not native:
        run_command([
            sys.executable, *download, "--platform", "win_amd64", "--python-version", version,
            "--implementation", "cp", *destinations,
        ], env=env, timeout=600)
        return

    # Resolve with the target interpreter when host pip is missing, rejects
    # the target flags, or evaluates a dependency marker for the host Python.
    with tempfile.TemporaryDirectory(prefix="fc-pip-", dir=cache) as temp:
        venv = Path(temp) / "venv"
        run_command([python, "-I", "-B", "-m", "venv", venv])
        run_command([venv / "Scripts/python.exe", *download, *destinations], env=env, timeout=600)


def probe_wheelhouse(uv: Path, python: Path, wheelhouse: Path, requirements: Path, app_wheel: Path) -> None:
    """Resolve with the actual staged interpreter and a fresh offline cache."""
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("UV_", "PYTHON")) and key.upper() != "VIRTUAL_ENV"}
    env.update(UV_OFFLINE="true", PYTHONDONTWRITEBYTECODE="1")
    with tempfile.TemporaryDirectory(prefix="fc-wheelhouse-") as temp:
        work = Path(temp)
        env["UV_CACHE_DIR"] = str(work / "cache")
        venv = work / "venv"
        command = [uv, "--no-config"]
        run_command([*command, "venv", "--python", python, "--clear", venv], cwd=work, env=env)
        install = [
            *command, "pip", "install", "--python", venv / "Scripts/python.exe",
            "--no-index", "--find-links", wheelhouse, "--dry-run",
        ]
        run_command([*install, "-r", requirements], cwd=work, env=env)
        run_command([*install, "--no-deps", app_wheel], cwd=work, env=env)


def validate_wheelhouse(wheelhouse: Path, app_wheel: Path) -> None:
    for path in wheelhouse.iterdir():
        if not path.is_file() or path.suffix.lower() != ".whl" or not path.resolve().is_relative_to(wheelhouse):
            raise ValueError(f"Invalid wheelhouse entry: {path}")
        if path.name.lower().startswith("fuckclassroom-") and path != app_wheel:
            raise ValueError(f"Unexpected second app wheel: {path}")


def file_sha256(path: Path) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.digest()


def runtime_stamp(app_version: str, requirements: Path, app_wheel: Path, uv: Path, version: str) -> str:
    digest = hashlib.sha256()
    inputs = [app_version.encode("utf-8"), requirements.read_bytes(), file_sha256(uv), version.encode("utf-8")]
    for wheel in sorted(app_wheel.parent.iterdir(), key=lambda path: path.name):
        if wheel.is_file() and wheel.suffix.lower() == ".whl":
            inputs.extend((wheel.name.encode("utf-8"), file_sha256(wheel)))
    for value in inputs:
        digest.update(len(value).to_bytes(8, "big"))
        digest.update(value)
    return digest.hexdigest()


def read_manifest(output_dir: Path) -> dict:
    path = output_dir / "manifest.json"
    if not path.is_file():
        raise FileNotFoundError(f"Missing staged runtime manifest: {path}")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"Invalid manifest.json at {path}: {exc}") from exc
    if not isinstance(manifest, dict) or not isinstance(manifest.get("stamp"), str) or not manifest["stamp"]:
        raise ValueError(f"manifest.json must contain a nonempty stamp: {path}")
    return manifest


def verify_staged_runtime(output_dir: Path) -> dict:
    output_dir = output_dir.resolve()
    manifest = read_manifest(output_dir)
    for key, relative in RUNTIME_PATHS.items():
        if manifest.get(key) != relative:
            raise ValueError(f"manifest.json must set {key} to {relative!r}")
    filename = manifest.get("app_wheel")
    name = APP_WHEEL.fullmatch(filename) if isinstance(filename, str) else None
    if name is None or any(char in filename for char in "/\\:"):
        raise ValueError("manifest.json must name a fuckclassroom-<version>-py3-none-any.whl app_wheel")
    python, uv, wheelhouse, requirements = (output_dir / path for path in RUNTIME_PATHS.values())
    app_wheel = wheelhouse / filename
    for path in (python, uv, requirements, wheelhouse, app_wheel):
        if not path.resolve().is_relative_to(output_dir):
            raise ValueError(f"Staged resource resolves outside the runtime directory: {path}")
        if not (path.is_dir() if path == wheelhouse else path.is_file()):
            raise FileNotFoundError(f"Missing staged runtime resource: {path}")
    validate_wheelhouse(wheelhouse, app_wheel)

    version = python_version(python)
    expected = runtime_stamp(name["version"], requirements, app_wheel, uv, version)
    if manifest["stamp"] != expected:
        raise ValueError(f"Runtime stamp mismatch in {output_dir / 'manifest.json'}")
    probe_wheelhouse(uv, python, wheelhouse, requirements, app_wheel)
    return manifest


def write_manifest(path: Path, manifest: dict) -> None:
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", newline="\n", delete=False) as file:
        pending = Path(file.name)
        try:
            json.dump(manifest, file, indent=2)
            file.write("\n")
            file.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def _replace_runtime_path(source: Path, target: Path) -> None:
    # Windows may briefly hold an executable open after the offline probe exits.
    for delay in (0.1, 0.2, 0.4, 0.8, 1.6):
        try:
            source.replace(target)
            return
        except OSError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            time.sleep(delay)
    source.replace(target)


def _same_runtime_tree(source: Path, target: Path) -> bool:
    if not source.is_dir() or not target.is_dir() or target.is_symlink():
        return False
    def contents(root: Path):
        return {p.relative_to(root): file_sha256(p) for p in root.rglob("*") if p.is_file()}

    return contents(source) == contents(target)


def publish_runtime(candidate: Path, output: Path, manifest: dict) -> None:
    backup = candidate.parent / "previous"
    backup.mkdir()
    saved = []
    published = []
    try:
        for name in ("python", "uv", "wheelhouse", "requirements-core.txt"):
            target = output / name
            if name in {"python", "uv"} and _same_runtime_tree(candidate / name, target):
                continue
            if target.exists() or target.is_symlink():
                _replace_runtime_path(target, backup / name)
                saved.append(name)
            _replace_runtime_path(candidate / name, target)
            published.append(name)
        write_manifest(output / "manifest.json", manifest)
    except OSError:
        for name in reversed(published):
            _replace_runtime_path(output / name, candidate / name)
        for name in reversed(saved):
            _replace_runtime_path(backup / name, output / name)
        raise


def prepare_runtime(args: argparse.Namespace) -> dict:
    if not re.fullmatch(r"3\.[0-9]+(?:\.[0-9]+)?", args.python_version):
        raise ValueError("--python-version must be a CPython version such as 3.12 or 3.12.10")
    uv_source = args.uv_bin or shutil.which("uv")
    if uv_source is None or not Path(uv_source).is_file():
        raise FileNotFoundError("uv.exe not found. Install uv and add it to PATH, or pass --uv-bin PATH.")
    output = args.output_dir.resolve()
    cache = args.cache_dir.resolve()
    if cache.is_relative_to(output) or output.is_relative_to(cache):
        raise ValueError("--output-dir and --cache-dir must be separate directories")
    output.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix=".prepare-", dir=output) as temp:
        stage = Path(temp) / "runtime"
        uv = stage / RUNTIME_PATHS["uv_relpath"]
        uv.parent.mkdir(parents=True)
        shutil.copyfile(uv_source, uv)
        python = stage / RUNTIME_PATHS["python_relpath"]
        copy_python(select_python(args, uv, output, cache), python.parent)
        version = python_version(python)
        target_version = version.removeprefix("Python ")

        requirements = stage / RUNTIME_PATHS["requirements_relpath"]
        shutil.copyfile(REPO_ROOT / "requirements/core.txt", requirements)
        wheelhouse = stage / RUNTIME_PATHS["wheelhouse_relpath"]
        app_wheel = build_app_wheel(REPO_ROOT / "fuckclassroom", wheelhouse)
        cached_wheels = cache / "wheelhouse"
        reused = False
        if args.skip_download:
            cached = copy_dependency_wheels(cached_wheels, wheelhouse)
            reused = copy_dependency_wheels(output / "wheelhouse", wheelhouse) or cached
        if not reused:
            try:
                download_wheels(python, target_version, requirements, wheelhouse, cache)
                probe_wheelhouse(uv, python, wheelhouse, requirements, app_wheel)
            except RuntimeError as exc:
                print(f"Host pip did not produce a usable wheelhouse: {exc}\nRetrying with staged Python.",
                      file=sys.stderr)
                for wheel in wheelhouse.glob("*.whl"):
                    if wheel != app_wheel:
                        wheel.unlink()
                download_wheels(python, target_version, requirements, wheelhouse, cache, native=True)
                probe_wheelhouse(uv, python, wheelhouse, requirements, app_wheel)
            validate_wheelhouse(wheelhouse, app_wheel)
            cached_wheels.mkdir(parents=True, exist_ok=True)
            copy_dependency_wheels(wheelhouse, cached_wheels)
        else:
            validate_wheelhouse(wheelhouse, app_wheel)
            probe_wheelhouse(uv, python, wheelhouse, requirements, app_wheel)
        manifest = {
            "stamp": runtime_stamp(APP_WHEEL.fullmatch(app_wheel.name)["version"], requirements,
                                   app_wheel, uv, version),
            **RUNTIME_PATHS,
            "app_wheel": app_wheel.name,
        }
        publish_runtime(stage, output, manifest)
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--python-version", default="3.12")
    parser.add_argument("--python-dir", type=Path)
    parser.add_argument("--uv-bin", type=Path)
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--skip-download", action="store_true",
                        help="Reuse standalone Python and dependency wheels. Download wheels if none exist.")
    parser.add_argument("--verify-only", action="store_true", help="Validate an existing staged runtime.")
    args = parser.parse_args(argv)
    try:
        manifest = verify_staged_runtime(args.output_dir) if args.verify_only else prepare_runtime(args)
    except (OSError, ValueError, RuntimeError, SyntaxError) as exc:
        print(f"Runtime {'verification' if args.verify_only else 'staging'} failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

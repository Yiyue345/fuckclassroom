"""Copy offline legacy desktop state and keep a verified, reversible receipt.

Use --source <legacy-data> --target <app-root> --dry-run to inspect the plan.
Use the same command without --dry-run to apply. --rollback accepts the
receipt created for a migration run, including a previously archived receipt.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
from typing import Iterator, Literal
from uuid import uuid4

from packaging.specifiers import SpecifierSet

from .core.config import AppConfig
from .plugins.manager import PluginManager, PluginManagerError


RECEIPT_NAME = ".migration-receipt.json"
LOCK_NAME = ".migration.lock"
BACKUP_PREFIX = ".migration-backup-"
Action = Literal["copy", "skip", "conflict", "overwrite"]


class MigrationError(RuntimeError):
    pass


@dataclass(frozen=True)
class MigrationFile:
    source: str
    target: str
    size: int
    sha256: str
    action: Action
    previous_sha256: str | None = None


@dataclass(frozen=True)
class PluginNote:
    path: str
    compatible: bool
    detail: str


@dataclass(frozen=True)
class MigrationPlan:
    source_root: str
    target_root: str
    files: tuple[MigrationFile, ...]
    directories: tuple[str, ...]
    plugin_notes: tuple[PluginNote, ...]

    @property
    def file_count(self) -> int:
        return len(self.files)

    @property
    def total_bytes(self) -> int:
        return sum(file.size for file in self.files)

    @property
    def conflicts(self) -> tuple[MigrationFile, ...]:
        return tuple(file for file in self.files if file.action in {"conflict", "overwrite"})

    @property
    def estimated_actions(self) -> dict[str, int]:
        return {action: sum(file.action == action for file in self.files)
                for action in ("copy", "skip", "conflict", "overwrite")}

    def to_dict(self) -> dict:
        return asdict(self) | {
            "file_count": self.file_count,
            "total_bytes": self.total_bytes,
            "conflicts": [asdict(file) for file in self.conflicts],
            "estimated_actions": self.estimated_actions,
        }


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _target_path(root: Path, name: str) -> Path:
    relative = Path(name)
    if not relative.parts or relative.anchor or ".." in relative.parts:
        raise MigrationError(f"Invalid destination path: {name}")
    path = root
    for index, part in enumerate(relative.parts):
        # Windows also interprets a colon as an alternate data stream.
        windows_reserved = getattr(os.path, "isreserved", lambda value: Path(value).is_reserved())
        if ":" in part or (os.name == "nt" and (part.rstrip(" .") != part or windows_reserved(part))):
            raise MigrationError(f"Invalid destination component: {part}")
        path /= part
        info = _lstat(path)
        if info is None:
            continue
        reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        if reparse or stat.S_ISLNK(info.st_mode):
            raise MigrationError(f"Linked destination is unsafe: {path}")
        if index < len(relative.parts) - 1 and not stat.S_ISDIR(info.st_mode):
            raise MigrationError(f"Destination parent is not a directory: {path}")
    return path


def _existing_hash(path: Path) -> str | None:
    info = _lstat(path)
    if info is None:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise MigrationError(f"Destination is not a regular file: {path}")
    return _sha256(path)


def _receipt_target(root: Path, name: str, *, directory: bool = False) -> Path:
    parts = Path(name).parts
    if (not parts or parts[0] not in {"data", "models", "plugins", "logs"}
            or (len(parts) == 1 and not directory)):
        raise MigrationError(f"Invalid receipt destination: {name}")
    if parts[0] == "data" and len(parts) > 1:
        top = parts[1].casefold()
        if top in {RECEIPT_NAME, LOCK_NAME} or top.startswith(BACKUP_PREFIX):
            raise MigrationError(f"Reserved receipt destination: {name}")
    return _target_path(root, name)


def _atomic_json(destination: Path, value: dict) -> None:
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False, mode="w", encoding="utf-8") as stream:
        temporary = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def _copy_verified(source: Path, destination: Path, expected: str, replace_hash: str | None = None) -> None:
    fd, temporary_name = tempfile.mkstemp(dir=destination.parent)
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        shutil.copyfile(source, temporary)
        with temporary.open("rb+") as stream:
            os.fsync(stream.fileno())
        if _sha256(temporary) != expected:
            raise MigrationError(f"Source changed while copying: {source}")
        shutil.copystat(source, temporary)
        if replace_hash is None:
            # Publish atomically without replacing an unexpectedly occupied name.
            if os.name == "nt":
                temporary.rename(destination)
            else:
                os.link(temporary, destination)
        else:
            if _existing_hash(destination) != replace_hash:
                raise MigrationError(f"Destination changed while copying: {destination}")
            # Windows refuses to replace a read-only file even after its backup is committed.
            attributes = destination.stat()
            mode = attributes.st_mode
            read_only = os.name == "nt" and not mode & stat.S_IWRITE
            if read_only:
                if attributes.st_nlink > 1:
                    raise MigrationError(f"Cannot change permissions on a read-only hard link: {destination}")
                destination.chmod(mode | stat.S_IWRITE)
            try:
                temporary.replace(destination)
            except OSError:
                if read_only:
                    destination.chmod(mode)
                raise
        if _sha256(destination) != expected:
            raise MigrationError(f"Destination verification failed: {destination}")
    finally:
        if os.name == "nt" and temporary.exists():
            temporary.chmod(stat.S_IWRITE | stat.S_IREAD)
        temporary.unlink(missing_ok=True)


@contextmanager
def _migration_lock(root: Path) -> Iterator[None]:
    data = _target_path(root, "data")
    data.mkdir(parents=True, exist_ok=True)
    lock = _target_path(root, f"data/{LOCK_NAME}")
    with lock.open("a+b") as stream:
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise MigrationError("Another migration or rollback is running") from error
        yield


class DesktopDataMigrator:
    """Migrate an offline 0.2.0 data directory into an offline managed desktop root."""

    def __init__(self, source_root: Path | str, target_root: Path | str, *, overwrite: bool = False):
        self.source_root = Path(source_root).resolve()
        self.target_root = Path(target_root).absolute()
        self.overwrite = overwrite
        resolved_target = self.target_root.resolve()
        if resolved_target != self.target_root:
            raise MigrationError("Use the real, unlinked target root")
        if resolved_target.is_relative_to(self.source_root) or self.source_root.is_relative_to(resolved_target):
            raise MigrationError("Source and target must be separate directory trees")
        self.config = AppConfig(
            data_dir=self.target_root / "data",
            plugins_dir_override=self.target_root / "plugins",
            models_dir_override=self.target_root / "models",
            logs_dir_override=self.target_root / "logs",
            uv_cache_dir_override=self.target_root / "cache" / "uv",
        )

    def _source_path(self, path: Path) -> Path:
        try:
            resolved = path.resolve(strict=True)
        except (RuntimeError, OSError) as error:
            raise MigrationError(f"Cannot resolve source path: {path}") from error
        if not resolved.is_relative_to(self.source_root):
            raise MigrationError(f"Source link escapes the source root: {path}")
        return resolved

    def _walk(self, path: Path, ancestors: frozenset[Path] = frozenset()) -> Iterator[tuple[Path, bool]]:
        resolved = self._source_path(path)
        if resolved.is_dir():
            if resolved in ancestors:
                raise MigrationError(f"Source directory link is recursive: {path}")
            yield path, True
            for child in sorted(path.iterdir()):
                yield from self._walk(child, ancestors | {resolved})
        elif resolved.is_file():
            yield path, False
        else:
            raise MigrationError(f"Unsupported source file type: {path}")

    def _plugin_note(self, path: Path) -> PluginNote:
        def note(compatible: bool, detail: str) -> PluginNote:
            return PluginNote(path.relative_to(self.source_root).as_posix(), compatible, detail)

        manager = PluginManager(self.config)
        if not path.is_dir() or path.name.startswith(".") or not (path / "plugin.json").is_file():
            return note(False, "Not an installed external plugin")
        try:
            descriptor = manager._read_external_manifest(path)
            manifest = json.loads((path / "plugin.json").read_text(encoding="utf-8"))
            compatibility = manager.compatibility_status(descriptor)
        except (PluginManagerError, OSError, ValueError, AttributeError, TypeError) as error:
            return note(False, f"Invalid plugin manifest: {error}")
        if descriptor.id != path.name or descriptor.id in {item.id for item in manager.builtin_descriptors}:
            return note(False, "Plugin ID must match its directory and be distinct from built-ins")
        if not compatibility["compatible"]:
            return note(False, str(compatibility["message"]))
        modes = descriptor.ui_modes
        if modes is not None and "desktop" not in modes:
            return note(False, "Manifest declares web-only UI")
        if descriptor.ui_api_version is None and modes is None and not descriptor.desktop_only:
            return note(False, "Legacy plugin has no declared desktop support")
        if descriptor.ui_api_version not in {None, 1}:
            return note(False, "Unsupported desktop UI API version")
        if "ui" in manifest:
            from fastapi import HTTPException

            from .desktop_plugin_ui import _UI_SPEC, _ui_file

            try:
                spec = _UI_SPEC.validate_python(manifest["ui"], strict=True)
                if "page" in spec:
                    _ui_file(path, spec["page"]["entry"].removeprefix("ui/"))
            except (HTTPException, OSError, ValueError) as error:
                return note(False, f"Invalid desktop UI: {error}")
        if descriptor.app_requires and not SpecifierSet(descriptor.app_requires).contains("0.3.0", prereleases=True):
            return note(False, f"App requirement {descriptor.app_requires} excludes 0.3.0")
        return note(True, "Desktop-compatible manifest")

    def plan(self) -> MigrationPlan:
        if not self.source_root.is_dir():
            raise MigrationError(f"Legacy data directory does not exist: {self.source_root}")
        if self.target_root.exists() and not self.target_root.is_dir():
            raise MigrationError(f"Target root is not a directory: {self.target_root}")
        mappings = {
            "auth": self.config.auth_dir, "downloads": self.config.downloads_dir,
            "outputs": self.config.outputs_dir, "cache": self.config.cache_dir,
            "models": self.config.models_dir, "plugins": self.config.plugins_dir, "logs": self.config.logs_dir,
        }
        files: list[MigrationFile] = []
        directories: list[str] = []
        notes: list[PluginNote] = []
        destinations: set[str] = set()

        def record(path: Path, directory: bool, destination: Path) -> None:
            name = destination.relative_to(self.target_root).as_posix()
            key = os.path.normcase(name)
            if key in destinations:
                raise MigrationError(f"Multiple source entries map to {name}")
            destinations.add(key)
            target = _target_path(self.target_root, name)
            if directory:
                if target.exists() and not target.is_dir():
                    raise MigrationError(f"Destination is not a directory: {target}")
                directories.append(name)
                return
            source = self._source_path(path)
            digest = _sha256(source)
            previous = _existing_hash(target)
            action: Action = "copy"
            if previous is not None:
                action = "skip" if previous == digest else "overwrite" if self.overwrite else "conflict"
            files.append(MigrationFile(
                path.relative_to(self.source_root).as_posix(), name, source.stat().st_size,
                digest, action, previous,
            ))

        for top in sorted(self.source_root.iterdir()):
            if top.name.casefold() in {RECEIPT_NAME, LOCK_NAME} or top.name.casefold().startswith(BACKUP_PREFIX):
                raise MigrationError(f"Legacy data contains a reserved migration name: {top.name}")
            target = mappings.get(top.name, self.config.data_dir / top.name)
            if top.name == "plugins" and self._source_path(top).is_dir():
                record(top, True, target)
                for plugin in sorted(top.iterdir()):
                    entries = list(self._walk(plugin, frozenset({self.source_root, top.resolve()})))
                    note = self._plugin_note(plugin)
                    notes.append(note)
                    if note.compatible:
                        for path, directory in entries:
                            record(path, directory, target / path.relative_to(top))
                continue
            for path, directory in self._walk(top, frozenset({self.source_root})):
                record(path, directory, target / path.relative_to(top))
        return MigrationPlan(str(self.source_root), str(self.target_root), tuple(files), tuple(directories), tuple(notes))

    def migrate(self) -> MigrationPlan:
        # Check links and source types before creating any target state.
        for _ in self._walk(self.source_root):
            pass
        with _migration_lock(self.target_root):
            plan = self.plan()
            changes = [file for file in plan.files if file.action in {"copy", "overwrite"}]
            directories = [name for name in plan.directories if not (self.target_root / name).exists()]
            receipt_path = _target_path(self.target_root, f"data/{RECEIPT_NAME}")
            backup_name = BACKUP_PREFIX + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid4().hex
            backup_root = self.target_root / "data" / backup_name
            if receipt_path.exists():
                previous = json.loads(receipt_path.read_text(encoding="utf-8"))
                if previous.get("state") in {"in_progress", "rolling_back"}:
                    raise MigrationError(f"Roll back the interrupted migration first: {receipt_path}")
            if not changes and not directories:
                return plan
            if receipt_path.exists():
                backup_root.mkdir()
                shutil.copy2(receipt_path, backup_root / "previous-receipt.json")
            receipt = {
                "version": 1, "source_root": str(self.source_root), "target_root": str(self.target_root),
                "state": "in_progress", "files": [], "created_directories": directories,
                "plugin_notes": [asdict(note) for note in plan.plugin_notes],
            }
            for file in changes:
                backup_name_for_file = None
                if file.previous_sha256 is not None:
                    target = _target_path(self.target_root, file.target)
                    backup = backup_root / "files" / file.target
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    _copy_verified(target, backup, file.previous_sha256)
                    backup_name_for_file = backup.relative_to(self.target_root).as_posix()
                receipt["files"].append(asdict(file) | {"backup": backup_name_for_file})
            # Backups and the full rollback plan are committed before publishing any file.
            _atomic_json(receipt_path, receipt)
            for name in directories:
                _target_path(self.target_root, name).mkdir()
            for file in changes:
                source = self._source_path(self.source_root / file.source)
                target = _target_path(self.target_root, file.target)
                _copy_verified(source, target, file.sha256, file.previous_sha256)
            receipt["state"] = "complete"
            _atomic_json(receipt_path, receipt)
            return plan

    @staticmethod
    def rollback(receipt_path: Path | str) -> int:
        path = Path(receipt_path).absolute()
        receipt = json.loads(path.read_text(encoding="utf-8"))
        root = Path(receipt["target_root"])
        if receipt.get("version") != 1 or not root.is_absolute() or root.resolve() != root:
            raise MigrationError("Invalid migration receipt")
        if not path.is_relative_to(root):
            raise MigrationError("Receipt is outside its managed root")
        relative = path.relative_to(root)
        parts = relative.parts
        archived = (len(parts) == 3 and parts[0] == "data" and parts[1].startswith(BACKUP_PREFIX)
                    and parts[2] == "previous-receipt.json")
        if parts != ("data", RECEIPT_NAME) and not archived:
            raise MigrationError("Use the migration receipt from the managed root's data or backup directory")
        _target_path(root, relative.as_posix())
        with _migration_lock(root):
            receipt = json.loads(path.read_text(encoding="utf-8"))
            if receipt["target_root"] != str(root) or receipt.get("version") != 1:
                raise MigrationError("Migration receipt changed before rollback")
            if receipt["state"] == "rolled_back":
                return 0
            operations = []
            for file in reversed(receipt["files"]):
                name = file["target"]
                target = _receipt_target(root, name)
                current = _existing_hash(target)
                previous = file["previous_sha256"]
                if current == previous:
                    continue
                if current != file["sha256"]:
                    raise MigrationError(f"Rollback would affect a changed file: {target}")
                backup = None
                if previous is not None:
                    backup_parts = Path(file["backup"]).parts
                    if (len(backup_parts) < 4 or backup_parts[0] != "data"
                            or not backup_parts[1].startswith(BACKUP_PREFIX) or backup_parts[2] != "files"
                            or backup_parts[3:] != Path(name).parts):
                        raise MigrationError(f"Invalid backup path for {name}")
                    backup = _target_path(root, file["backup"])
                    if _existing_hash(backup) != previous:
                        raise MigrationError(f"Backup verification failed: {backup}")
                operations.append((target, current, backup, previous))
            directories = [_receipt_target(root, name, directory=True) for name in receipt["created_directories"]]
            receipt["state"] = "rolling_back"
            _atomic_json(path, receipt)
            for target, current, backup, previous in operations:
                if _existing_hash(target) != current:
                    raise MigrationError(f"File changed during rollback: {target}")
                if backup is None:
                    attributes = target.stat()
                    if os.name == "nt" and not attributes.st_mode & stat.S_IWRITE:
                        if attributes.st_nlink > 1:
                            raise MigrationError(f"Cannot change permissions on a read-only hard link: {target}")
                        target.chmod(stat.S_IREAD | stat.S_IWRITE)
                    target.unlink()
                else:
                    _copy_verified(backup, target, previous, current)
            for target in reversed(directories):
                if target != root / "data" and target.is_dir() and not any(target.iterdir()):
                    target.rmdir()
            receipt["state"] = "rolled_back"
            _atomic_json(path, receipt)
            return len(operations)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, epilog="Close both app versions before applying or rolling back.")
    parser.add_argument("--source", type=Path, help="Legacy 0.2.0 data directory")
    parser.add_argument("--target", type=Path, help="Managed 0.3.0 root")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--overwrite", action="store_true", help="Back up differing target files and replace them")
    parser.add_argument("--rollback", type=Path, metavar="RECEIPT")
    args = parser.parse_args()
    try:
        if args.rollback:
            if args.source or args.target or args.dry_run or args.overwrite:
                parser.error("--rollback cannot be combined with migration options")
            print(json.dumps({"rolled_back_files": DesktopDataMigrator.rollback(args.rollback)}))
            return 0
        if not args.source or not args.target:
            parser.error("--source and --target are required")
        migrator = DesktopDataMigrator(args.source, args.target, overwrite=args.overwrite)
        plan = migrator.plan() if args.dry_run else migrator.migrate()
        print(json.dumps(plan.to_dict(), ensure_ascii=True, indent=2))
        return int(not args.dry_run and bool(plan.estimated_actions["conflict"]))
    except (MigrationError, OSError, ValueError, KeyError) as error:
        parser.exit(1, f"Migration failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())

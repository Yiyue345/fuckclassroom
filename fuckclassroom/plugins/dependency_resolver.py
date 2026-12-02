"""Collect and check the constraints that protect the shared Python environment."""

from __future__ import annotations

import importlib.metadata
import os
import re
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

if TYPE_CHECKING:
    from .manager import DependencySpec, PluginDescriptor


Constraint = tuple[str, str, SpecifierSet, bool]
JointConstraints = dict[str, list[Constraint]]
_NATIVE_SUFFIXES = {".pyd", ".so", ".dll"}


@dataclass(frozen=True, slots=True)
class DependencyConflict:
    package: str
    constraints: list[tuple[str, str]]
    message: str


def add_constraint(
    constraints: JointConstraints, source: str, requirement: str, *, optional: bool = False,
) -> None:
    parsed = Requirement(requirement)
    if parsed.marker is None or parsed.marker.evaluate():
        name = canonicalize_name(parsed.name)
        constraints.setdefault(name, []).append((source, requirement, parsed.specifier, optional))


def collect_joint_constraints(
    core_requirements: Path, descriptors: Iterable[PluginDescriptor],
    *, target_plugin_id: str, target_requirements: Iterable[DependencySpec],
) -> JointConstraints:
    constraints: JointConstraints = {}
    try:
        core_lines = core_requirements.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        core_lines = []
    for line in core_lines:
        requirement = re.split(r"\s+#", line, maxsplit=1)[0].strip()
        if requirement and not requirement.startswith(("#", "-")):
            add_constraint(constraints, "core", requirement)

    def collect(source: str, dependencies: Iterable[DependencySpec]) -> None:
        for dependency in dependencies:
            if dependency.requirement:
                add_constraint(
                    constraints, source, dependency.requirement, optional=dependency.optional
                )

    for descriptor in descriptors:
        if descriptor.id != target_plugin_id:
            collect(descriptor.id, descriptor.python_requirements)
    collect(target_plugin_id, target_requirements)
    return constraints


def _has_empty_intersection(specifier: SpecifierSet) -> bool:
    if hasattr(specifier, "is_unsatisfiable"):
        return specifier.is_unsatisfiable()

    # packaging 24/25 do not expose intersection checks. Handle exact pins
    # and ordinary bounds there, leaving other cases to the package resolver.
    pins = [
        Version(spec.version) for spec in specifier
        if spec.operator == "==" and not spec.version.endswith(".*")
    ]
    if pins:
        return not any(specifier.contains(pin, prereleases=True) for pin in pins)
    lower = max(
        ((Version(spec.version), spec.operator == ">") for spec in specifier
         if spec.operator in {">", ">="}),
        default=None,
    )
    upper = min(
        ((Version(spec.version), spec.operator == "<=") for spec in specifier
         if spec.operator in {"<", "<="}),
        default=None,
    )
    if lower is None or upper is None:
        return False
    lower_version, lower_exclusive = lower
    upper_version, upper_inclusive = upper
    return lower_version > upper_version or (
        lower_version == upper_version
        and (
            lower_exclusive or not upper_inclusive
            or not specifier.contains(lower_version, prereleases=True)
        )
    )


def check_joint_constraints(constraints: Mapping[str, list[Constraint]]) -> list[DependencyConflict]:
    conflicts = []
    for package, entries in sorted(constraints.items()):
        required = [
            (source, text, spec)
            for source, text, spec, optional in entries
            if not optional and spec
        ]
        combined = SpecifierSet(",".join(str(spec) for _, _, spec in required), prereleases=True)
        if _has_empty_intersection(combined):
            sources = list(dict.fromkeys((source, text) for source, text, _ in required))
            details = "、".join(f"{source}（{text}）" for source, text in sources)
            conflicts.append(DependencyConflict(
                package, sources, f"Python 依赖 {package} 版本冲突：{details}"
            ))
    return conflicts


def write_joint_constraints(path: Path, constraints: Mapping[str, list[Constraint]]) -> Path:
    lines = []
    for package, entries in sorted(constraints.items()):
        combined = SpecifierSet(
            ",".join(str(spec) for _, _, spec, optional in entries if not optional and spec)
        )
        if combined:
            # Constraints apply to the base distribution, without extras.
            lines.append(f"{package}{combined}\n")
    path.write_text("".join(lines), encoding="utf-8")
    return path


def detect_loaded_native_extensions(dependencies: Iterable[DependencySpec]) -> set[str]:
    """Find target distributions whose imported code uses native extensions."""
    loaded_files = _loaded_module_files()
    loaded_native_files = {
        os.path.normcase(os.path.abspath(filename))
        for filename in loaded_files.values()
        if Path(filename).suffix.lower() in _NATIVE_SUFFIXES
    }
    affected = set()
    for dependency in dependencies:
        target = dependency.install_target or dependency.requirement
        try:
            requirement = Requirement(target)
        except InvalidRequirement:
            # An explicit wheel path may still have a declared distribution name.
            try:
                requirement = Requirement(dependency.requirement)
            except InvalidRequirement:
                continue
        package = canonicalize_name(requirement.name)
        import_name = dependency.import_name
        imported_paths = [
            filename for name, filename in loaded_files.items()
            if name == import_name or name.startswith(f"{import_name}.")
        ]
        if any(Path(path).suffix.lower() in _NATIVE_SUFFIXES for path in imported_paths):
            affected.add(package)
            continue
        try:
            distribution = importlib.metadata.distribution(requirement.name)
        except importlib.metadata.PackageNotFoundError:
            continue
        for file in distribution.files or ():
            suffix = file.suffix.lower()
            if suffix not in _NATIVE_SUFFIXES:
                continue
            installed_path = os.path.normcase(os.path.abspath(distribution.locate_file(file)))
            if installed_path in loaded_native_files:
                affected.add(package)
                break
            # DLLs loaded via ctypes/FFI do not get their own sys.modules entry.
            if suffix == ".dll" and imported_paths:
                affected.add(package)
                break
    return affected


def _loaded_module_files() -> dict[str, Path]:
    return {
        name: Path(filename) for name, module in sys.modules.copy().items()
        if isinstance(filename := getattr(module, "__file__", None), (str, Path))
    }


def _native_file_state(path: Path) -> tuple[int, int, int] | None:
    try:
        status = path.stat()
    except OSError:
        return None
    return status.st_ino, status.st_mtime_ns, status.st_size


def snapshot_loaded_native_files() -> dict[Path, tuple[int, int, int] | None]:
    return {
        path: _native_file_state(path) for path in set(_loaded_module_files().values())
        if path.suffix.lower() in _NATIVE_SUFFIXES
    }


def loaded_native_files_changed(
    before: Mapping[Path, tuple[int, int, int] | None],
) -> bool:
    # A resolver can also replace extensions owned by transitive dependencies.
    return any(_native_file_state(path) != state for path, state in before.items())


def native_distribution_state(package: str) -> tuple[object, ...] | None:
    """Read enough installation metadata to distinguish replacement from a no-op."""
    try:
        distribution = importlib.metadata.distribution(package)
    except importlib.metadata.PackageNotFoundError:
        return None
    files = []
    for file in distribution.files or ():
        if file.name != "METADATA" and file.suffix.lower() not in _NATIVE_SUFFIXES:
            continue
        path = Path(distribution.locate_file(file))
        if (state := _native_file_state(path)) is not None:
            files.append((str(path), state))
    return distribution.version, tuple(sorted(files))

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

from fuckclassroom.core.config import AppConfig
from fuckclassroom.plugins.dependency_resolver import (
    add_constraint,
    check_joint_constraints,
    collect_joint_constraints,
    detect_loaded_native_extensions,
)
from fuckclassroom.plugins.manager import DependencySpec, PluginDescriptor, PluginManager, PluginManagerError


def descriptor(plugin_id: str, *dependencies: DependencySpec) -> PluginDescriptor:
    return PluginDescriptor(
        plugin_id, plugin_id, "", "1.0.0", 0, (), True, python_requirements=dependencies
    )


class DependencyConflictDefenseTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.manager = PluginManager(AppConfig(data_dir=self.root / "data"))
        self.core = self.root / "requirements" / "core.txt"
        self.core.parent.mkdir()
        self.enterContext(patch("fuckclassroom.plugins.manager.PROJECT_ROOT", self.root))
        self.enterContext(patch.dict(os.environ, {"FC_INSTALLER_MODE": "pip"}))
        os.environ.pop("FC_SKIP_UV_DRY_RUN", None)

    def use_descriptors(self, *descriptors: PluginDescriptor) -> None:
        self.enterContext(patch.object(self.manager, "descriptors", return_value=descriptors))

    def mock_dependency_status(self, *, optional: tuple[bool, ...] = (False,)) -> None:
        self.enterContext(patch.object(
            self.manager, "dependency_status",
            side_effect=[
                [{"installed": installed, "optional": flag, "label": "dep"} for flag in optional]
                for installed in (False, True)
            ],
        ))

    def use_uv(self) -> None:
        binary = self.root / "uv"
        binary.touch()
        os.environ.update(FC_INSTALLER_MODE="uv", FC_UV_BIN=str(binary))

    def test_disjoint_ranges_exact_pins_and_exclusions(self) -> None:
        for left, right in (
            ("<0.27", ">=0.28"),
            ("<=1.5", ">1.5"),
            ("==1.0.0", ">=2.0.0"),
            ("==1.0.0", "==2.0.0"),
            ("==1.2.0", "!=1.2.0"),
        ):
            with self.subTest(left=left, right=right):
                constraints = {}
                add_constraint(constraints, "first", f"Foo_Bar{left}")
                add_constraint(constraints, "second", f"foo.bar{right}")
                conflict, = check_joint_constraints(constraints)
                self.assertEqual(conflict.package, "foo-bar")
                self.assertEqual(
                    conflict.constraints, [("first", f"Foo_Bar{left}"), ("second", f"foo.bar{right}")]
                )
                self.assertIn("版本冲突", conflict.message)

    def test_compatible_intersection_ignores_inactive_and_optional_requirements(self) -> None:
        self.core.write_text(
            "# base deps\n\n-r extra.txt\nSome_Pkg[extra]>=1 # comment\n", encoding="utf-8"
        )
        target = descriptor("target", DependencySpec("Some.Pkg>=5", "some_pkg"))
        other = descriptor(
            "other",
            DependencySpec("some-pkg<=2", "some_pkg"),
            DependencySpec("some-pkg>=9", "some_pkg", optional=True),
            DependencySpec('some-pkg==99; python_version < "0"', "some_pkg"),
        )
        constraints = collect_joint_constraints(
            self.core, [target, other], target_plugin_id=target.id,
            target_requirements=[DependencySpec("some-pkg==2", "some_pkg")],
        )
        self.assertEqual(
            [(source, optional) for source, _, _, optional in constraints["some-pkg"]],
            [("core", False), ("other", False), ("other", True), ("target", False)],
        )
        self.assertEqual(check_joint_constraints(constraints), [])

    def test_core_conflict_reports_sources_before_starting_installer(self) -> None:
        self.core.write_text("Shared_Pkg<2\n", encoding="utf-8")
        self.use_descriptors(descriptor("target", DependencySpec("shared-pkg>=2", "shared_pkg")))
        self.mock_dependency_status()
        with patch("fuckclassroom.plugins.manager.subprocess.Popen") as run:
            with self.assertRaisesRegex(PluginManagerError, r"shared-pkg.*core.*<2.*target.*>=2"):
                self.manager.install_dependencies("target")
        run.assert_not_called()
        self.assertFalse(self.manager.config.data_dir.exists())

    def test_joint_file_contains_core_and_required_versions_of_all_plugins(self) -> None:
        self.core.write_text("Shared-Pkg<3\nJinja2>=3.1\n", encoding="utf-8")
        self.use_descriptors(
            descriptor("target", DependencySpec("shared-pkg>=2", "shared_pkg")),
            descriptor("disabled", DependencySpec("Shared_Pkg!=2.1", "shared_pkg")),
            descriptor(
                "other",
                DependencySpec("Another[extra]>=4", "another"),
                DependencySpec("shared-pkg>=9", "shared_pkg", optional=True),
            ),
        )
        self.mock_dependency_status()
        files = []

        def check_command(command, *_):
            self.assertEqual(command[:4], [sys.executable, "-m", "pip", "install"])
            path = Path(command[command.index("-c") + 1])
            files.append(path)
            self.assertEqual(set(path.read_text(encoding="utf-8").splitlines()), {
                "shared-pkg!=2.1,<3,>=2", "jinja2>=3.1", "another>=4",
            })
            self.assertEqual(command[-1], "shared-pkg>=2")

        with patch.object(self.manager, "_run_install_command", side_effect=check_command) as run:
            self.manager.install_dependencies("target")
        run.assert_called_once()
        self.assertFalse(files[0].exists())

    def test_uv_failure_in_optional_preflight_leaves_environment_untouched(self) -> None:
        self.use_uv()
        self.use_descriptors(descriptor(
            "target", DependencySpec("dep>=2", "dep"),
            DependencySpec("addon>=1", "addon", optional=True),
        ))
        self.mock_dependency_status(optional=(False, True))
        sentinel = self.root / "venv" / "installed.txt"
        sentinel.parent.mkdir()
        sentinel.write_text("dep==1", encoding="utf-8")
        processes = [Mock(returncode=0), Mock(returncode=1)]
        processes[0].communicate.return_value = ("Would install dep==2", None)
        processes[1].communicate.return_value = ("No solution found for addon", None)
        with patch("fuckclassroom.plugins.manager.subprocess.Popen", side_effect=processes) as run:
            with self.assertRaisesRegex(PluginManagerError, "未修改共享环境.*No solution found"):
                self.manager.install_dependencies("target")
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            command = call.args[0]
            self.assertIn("--dry-run", command)
            self.assertFalse(Path(command[command.index("-c") + 1]).exists())
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "dep==1")
        self.assertEqual(self.manager.sidecar_restart_required_plugins, set())

    def test_skip_uv_preflight_only_runs_real_install(self) -> None:
        self.use_uv()
        os.environ["FC_SKIP_UV_DRY_RUN"] = "1"
        self.use_descriptors(descriptor("target", DependencySpec("dep>=2", "dep")))
        self.mock_dependency_status()
        with patch.object(self.manager, "_run_install_command") as run:
            self.manager.install_dependencies("target")
        run.assert_called_once()
        self.assertNotIn("--dry-run", run.call_args.args[0])
        self.assertIn("-c", run.call_args.args[0])

    def test_loaded_native_extensions_set_restart_flag_after_install(self) -> None:
        deps = (DependencySpec("native-win>=2", "native_win"), DependencySpec("native-linux>=2", "native_linux"))
        target = descriptor("target", *deps)
        self.use_descriptors(target, descriptor("other"))
        loaded = {}
        for name, suffix in (("native_win._core", ".pyd"), ("native_linux._core", ".so")):
            module = ModuleType(name)
            module.__file__ = str(self.root / f"_core{suffix}")
            loaded[name] = module
        progress = Mock()
        with (
            patch.dict(sys.modules, loaded),
            patch.object(self.manager, "dependency_status", side_effect=[
                [{"installed": False}, {"installed": False}],
                [{"installed": True}, {"installed": True}],
                [],
                [{"installed": True}, {"installed": True}],
            ]),
            patch.object(self.manager, "_run_install_command"),
            patch.object(self.manager, "desired_enabled", return_value=set()),
        ):
            self.assertEqual(detect_loaded_native_extensions(deps), {"native-win", "native-linux"})
            self.manager.install_dependencies("target", progress)
            rows = {row["id"]: row for row in self.manager.status_rows(())}
        self.assertEqual(self.manager.sidecar_restart_required_plugins, {"target"})
        restarted_runtime = PluginManager(self.manager.config)
        self.assertEqual(restarted_runtime.sidecar_restart_required_plugins, {"target"})
        self.assertTrue(rows["target"]["sidecar_restart_required"])
        self.assertFalse(rows["other"]["sidecar_restart_required"])
        self.assertFalse(rows["target"]["restart_required"])
        progress.log.assert_called_once_with(
            "检测到已加载的原生扩展被更新，建议重启后台服务以生效", "warning"
        )

    def test_detection_uses_distribution_files_when_import_name_differs(self) -> None:
        dependency = DependencySpec("some-distribution>=2", "some_wrapper")
        module = ModuleType("_separate_native_module")
        native = Path("_separate_native_module.so")
        module.__file__ = str(self.root / native)
        distribution = Mock(files=[native])
        distribution.locate_file.return_value = self.root / native
        with (
            patch.dict(sys.modules, {module.__name__: module}),
            patch(
                "fuckclassroom.plugins.dependency_resolver.importlib.metadata.distribution",
                return_value=distribution,
            ),
        ):
            self.assertEqual(detect_loaded_native_extensions([dependency]), {"some-distribution"})

    def test_native_distribution_no_op_and_reinstall_are_distinguished(self) -> None:
        dependency = DependencySpec("native-pkg>=1", "native_pkg")
        self.use_descriptors(descriptor("target", dependency))
        native = self.root / "native_pkg.pyd"
        native.write_bytes(b"extension")
        module = ModuleType("native_pkg")
        module.__file__ = str(native)
        distribution = Mock(version="1.0.0", files=[Path(native.name)])
        distribution.locate_file.return_value = native
        pending, installed = [{"installed": False}], [{"installed": True}]
        with (
            patch.dict(sys.modules, {module.__name__: module}),
            patch(
                "fuckclassroom.plugins.dependency_resolver.importlib.metadata.distribution",
                return_value=distribution,
            ),
            patch.object(self.manager, "dependency_status", side_effect=[
                pending, installed, pending, installed,
            ]),
            patch.object(self.manager, "_run_install_command") as run,
        ):
            self.manager.install_dependencies("target")
            self.assertFalse(self.manager.sidecar_restart_required_plugins)
            run.side_effect = lambda *_: native.write_bytes(b"reinstalled extension")
            with self.assertLogs("fuckclassroom.plugins.manager", level="WARNING"):
                self.manager.install_dependencies("target")
        self.assertEqual(self.manager.sidecar_restart_required_plugins, {"target"})

    def test_dll_from_an_imported_distribution_requires_a_restart_check(self) -> None:
        dependency = DependencySpec("native-wrapper>=2", "native_wrapper")
        module = ModuleType("native_wrapper")
        module.__file__ = str(self.root / "native_wrapper.py")
        distribution = Mock(files=[Path("runtime.dll")])
        distribution.locate_file.return_value = self.root / "runtime.dll"
        with (
            patch.dict(sys.modules, {module.__name__: module}),
            patch(
                "fuckclassroom.plugins.dependency_resolver.importlib.metadata.distribution",
                return_value=distribution,
            ),
        ):
            self.assertEqual(detect_loaded_native_extensions([dependency]), {"native-wrapper"})

    def test_replacing_loaded_transitive_extension_requires_sidecar_restart(self) -> None:
        self.use_descriptors(descriptor("target", DependencySpec("wrapper>=2", "wrapper")))
        self.mock_dependency_status()
        native = self.root / "transitive.so"
        native.write_bytes(b"old")
        module = ModuleType("transitive")
        module.__file__ = str(native)
        with (
            patch.dict(sys.modules, {module.__name__: module}),
            patch.object(
                self.manager, "_run_install_command", side_effect=lambda *_: native.unlink()
            ),
            self.assertLogs("fuckclassroom.plugins.manager", level="WARNING"),
        ):
            self.manager.install_dependencies("target")
        self.assertEqual(self.manager.sidecar_restart_required_plugins, {"target"})

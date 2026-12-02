from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fuckclassroom.core.config import AppConfig
from fuckclassroom.plugins.installer import (
    PackageInstallerStrategy,
    describe_installer,
    resolve_uv_binary,
)
from fuckclassroom.plugins.manager import DependencySpec, PluginDescriptor, PluginManager


class PluginInstallerStrategyTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.config = AppConfig(
            data_dir=self.root / "data",
            plugins_dir_override=self.root / "custom-plugins",
            uv_cache_dir_override=self.root / "cache" / "uv",
        )
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in (
            "FC_INSTALLER_MODE",
            "FC_UV_BIN",
            "FC_UV_INDEX_URL",
            "FC_UV_FIND_LINKS",
            "FC_SKIP_UV_DRY_RUN",
        ):
            os.environ.pop(name, None)
        self.binary_name = "uv.exe" if os.name == "nt" else "uv"
        self.uv_bin = self.root / self.binary_name
        self.uv_bin.touch()

    def test_explicit_uv_builds_install_command(self) -> None:
        os.environ["FC_UV_BIN"] = str(self.uv_bin)
        strategy = PackageInstallerStrategy(self.config, python_executable="custom-python")

        self.assertEqual(strategy.mode, "uv")
        self.assertEqual(strategy.build_install_command(["package>=1", "addon"]), [
            str(self.uv_bin), "pip", "install", "--python", "custom-python",
            "--cache-dir", str(self.config.uv_cache_dir), "package>=1", "addon",
        ])

    def test_uv_index_and_find_links_are_separate_arguments(self) -> None:
        os.environ["FC_UV_BIN"] = str(self.uv_bin)
        index_url = "https://packages.example.invalid/simple"
        find_links = str(self.root / "wheel storage")
        os.environ.update(FC_UV_INDEX_URL=index_url, FC_UV_FIND_LINKS=find_links)

        command = PackageInstallerStrategy(self.config).build_install_command(["package"])
        self.assertEqual(command[7:], [
            "--index-url", index_url, "--find-links", find_links, "package",
        ])

    def test_constraints_and_dry_run_arguments_in_both_modes(self) -> None:
        constraints_file = self.root / "joint constraints.txt"
        os.environ["FC_UV_BIN"] = str(self.uv_bin)
        for mode in ("pip", "uv"):
            with self.subTest(mode=mode):
                os.environ["FC_INSTALLER_MODE"] = mode
                strategy = PackageInstallerStrategy(self.config)
                self.assertEqual(strategy.mode, mode)
                self.assertEqual(strategy.build_install_command(
                    ["package"], constraints_file=constraints_file, dry_run=True,
                )[-4:], ["-c", str(constraints_file), "--dry-run", "package"])

    def test_forced_pip_overrides_explicit_uv(self) -> None:
        os.environ.update(FC_INSTALLER_MODE=" PiP ", FC_UV_BIN=str(self.uv_bin))
        strategy = PackageInstallerStrategy(self.config)

        self.assertEqual(strategy.mode, "pip")
        self.assertIsNone(strategy.uv_path)
        self.assertEqual(strategy.build_install_command(["package"]), [
            sys.executable, "-m", "pip", "install", "package",
        ])

    def test_development_defaults_to_pip_without_searching_path(self) -> None:
        with patch(
            "fuckclassroom.plugins.installer.shutil.which", return_value=str(self.uv_bin)
        ) as which:
            strategy = PackageInstallerStrategy(self.config)

        which.assert_not_called()
        self.assertEqual(strategy.mode, "pip")
        self.assertIsNone(strategy.uv_path)

    def test_requested_uv_falls_back_and_warns_if_unavailable(self) -> None:
        os.environ["FC_INSTALLER_MODE"] = "uv"
        for path_result in (None, str(self.root / "missing-uv")):
            with (
                self.subTest(path_result=path_result),
                patch(
                    "fuckclassroom.plugins.installer.shutil.which", return_value=path_result
                ) as which,
                self.assertLogs("fuckclassroom.plugins.installer", level="WARNING") as logs,
            ):
                strategy = PackageInstallerStrategy(self.config)

            which.assert_called_once_with("uv")
            self.assertEqual(strategy.mode, "pip")
            self.assertIsNone(strategy.uv_path)
            self.assertIn("Using pip", logs.output[0])

    def test_managed_uv_precedes_path_and_accepts_only_files(self) -> None:
        managed_uv = self.root / "runtime" / "uv" / self.binary_name
        managed_uv.parent.mkdir(parents=True)
        managed_uv.touch()
        os.environ["FC_UV_BIN"] = str(self.root)

        self.assertEqual(PackageInstallerStrategy(self.config).mode, "uv")

        os.environ["FC_INSTALLER_MODE"] = " UV "
        with patch(
            "fuckclassroom.plugins.installer.shutil.which", return_value=str(self.uv_bin)
        ) as which:
            self.assertEqual(resolve_uv_binary(self.config), str(managed_uv))
            which.assert_not_called()

            os.environ["FC_UV_BIN"] = str(self.uv_bin)
            self.assertEqual(resolve_uv_binary(self.config), str(self.uv_bin))
            which.assert_not_called()

            del os.environ["FC_UV_BIN"]
            managed_uv.unlink()
            self.assertEqual(resolve_uv_binary(self.config), str(self.uv_bin))
            which.assert_called_once_with("uv")

    def test_describe_installer_contract(self) -> None:
        os.environ["FC_UV_BIN"] = str(self.uv_bin)
        self.assertEqual(describe_installer(self.config), {
            "installer_mode": "uv",
            "uv_path": str(self.uv_bin),
            "python_executable": sys.executable,
            "uv_cache_dir": str(self.config.uv_cache_dir),
        })
        self.assertFalse(self.config.uv_cache_dir.exists())

    def test_manager_runs_required_and_optional_uv_installs_in_data_dir(self) -> None:
        index_url = "https://packages.example.invalid/simple"
        os.environ.update(FC_UV_BIN=str(self.uv_bin), FC_UV_INDEX_URL=index_url)
        manager = PluginManager(self.config)
        progress = Mock()
        self.assertEqual(manager.plugin_dir, self.config.plugins_dir)
        self.assertFalse(self.config.data_dir.exists())
        self.assertFalse(self.config.uv_cache_dir.exists())

        descriptor = PluginDescriptor(
            id="demo",
            name="Demo",
            description="",
            version="1.0.0",
            order=0,
            requires=(),
            builtin=True,
            python_requirements=(
                DependencySpec("required>=1", "required"),
                DependencySpec(
                    "addon>=1", "addon", optional=True, install_target="addon==2"
                ),
            ),
        )
        pending = [{"installed": False, "optional": flag} for flag in (False, True)]
        installed = [{"installed": True, "optional": flag} for flag in (False, True)]
        constraints_paths = {}

        def start_process(command, **kwargs):
            self.assertTrue(self.config.data_dir.is_dir())
            self.assertTrue(self.config.uv_cache_dir.is_dir())
            path = Path(command[command.index("-c") + 1])
            constraints_paths[command[-1]] = path
            constraints = path.read_text(encoding="utf-8").splitlines()
            self.assertIn("required>=1", constraints)
            if command[-1] == "addon==2":
                self.assertIn("addon==2,>=1", constraints)
            process = Mock(returncode=0)
            process.communicate.return_value = ("", None)
            return process

        with (
            patch.object(manager, "descriptor_map", return_value={"demo": descriptor}),
            patch.object(manager, "dependency_status", side_effect=[pending, installed]),
            patch(
                "fuckclassroom.plugins.manager.subprocess.Popen", side_effect=start_process
            ) as popen,
        ):
            manager.install_dependencies("demo", progress)

        prefix = [
            str(self.uv_bin), "pip", "install", "--python", sys.executable,
            "--cache-dir", str(self.config.uv_cache_dir), "--index-url", index_url,
        ]
        self.assertEqual(
            [call.args[0] for call in popen.call_args_list],
            [
                [*prefix, "-c", str(constraints_paths[target]), *dry_run, target]
                for dry_run in (["--dry-run"], [])
                for target in ("required>=1", "addon==2")
            ],
        )
        for call in popen.call_args_list:
            self.assertEqual(call.kwargs["cwd"], str(self.config.data_dir))
        self.assertEqual(progress.log.call_count, 4)
        for call in progress.log.call_args_list:
            self.assertIn("--index-url <redacted>", call.args[0])
            self.assertNotIn(index_url, call.args[0])


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import base64
from contextlib import redirect_stderr, redirect_stdout
import csv
from email import message_from_string
import hashlib
from io import StringIO
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zipfile

from scripts import prepare_desktop_runtime as prepare
from scripts import stage_desktop_plugins as stage
from scripts import verify_clean_windows_bundle as verify


def make_package(root: Path) -> Path:
    package = root / "fuckclassroom"
    (package / "__pycache__").mkdir(parents=True)
    (package / "__init__.py").write_text('__version__ = "v1.02-Beta_03+Win_001"\n', encoding="utf-8")
    (package / "desktop_runtime.py").write_text("def main():\n    pass\n", encoding="utf-8")
    (package / "__pycache__" / "cached.pyc").write_bytes(b"ignored")
    (package / "cached.pyo").write_bytes(b"ignored")
    (package / "template.html").write_text("<p>data file</p>", encoding="utf-8")
    return package


class RuntimePublishTests(unittest.TestCase):
    def test_windows_file_lock_retries_then_publishes(self):
        source = Mock()
        locked = PermissionError("busy")
        locked.winerror = 5
        source.replace.side_effect = [locked, None]
        with patch.object(prepare.time, "sleep") as sleep:
            prepare._replace_runtime_path(source, Path("uv"))
        sleep.assert_called_once()
        self.assertEqual(source.replace.call_count, 2)

    def test_locked_plugin_directory_rolls_back_if_index_cannot_be_published(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old, new = root / "official", root / "candidate"
            for folder, content in ((old, b"old"), (new, b"new")):
                folder.mkdir()
                for name in ("test.zip", "index.json"):
                    (folder / name).write_bytes(content)

            def replace(source, target):
                if source in (old, new / "index.json"):
                    raise PermissionError("locked")
                source.replace(target)

            with patch.object(stage, "_replace_runtime_path", side_effect=replace), self.assertRaises(PermissionError):
                stage._publish_plugins(new, old)
            self.assertEqual((old / "test.zip").read_bytes(), b"old")
            self.assertEqual((old / "index.json").read_bytes(), b"old")

    def test_incomplete_candidate_restores_previous_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output, stage = root / "runtime", root / "candidate"
            for folder in (output, stage):
                (folder / "python").mkdir(parents=True)
            (output / "python/old").touch()
            (output / "uv").mkdir()
            with self.assertRaises(FileNotFoundError):
                prepare.publish_runtime(stage, output, {})
            self.assertTrue((output / "python/old").exists())
            self.assertTrue((output / "uv").is_dir())


class AppWheelTests(unittest.TestCase):
    def test_valid_deterministic_wheel_and_record(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            package = make_package(root)
            wheelhouse = root / "wheelhouse"
            wheelhouse.mkdir()
            stale = wheelhouse / "fuckclassroom-0.1-py3-none-any.whl"
            stale.touch()
            wheel = prepare.build_app_wheel(package, wheelhouse)
            self.assertEqual(wheel.name, "fuckclassroom-1.2b3+win.1-py3-none-any.whl")
            self.assertEqual(list(wheelhouse.iterdir()), [wheel])
            dist = "fuckclassroom-1.2b3+win.1.dist-info"
            record = f"{dist}/RECORD"
            with zipfile.ZipFile(wheel) as archive:
                self.assertIsNone(archive.testzip())
                self.assertIn("fuckclassroom/desktop_runtime.py", archive.namelist())
                self.assertIn("fuckclassroom/template.html", archive.namelist())
                self.assertFalse(any("__pycache__" in name or name.endswith((".pyc", ".pyo"))
                                     for name in archive.namelist()))
                metadata = message_from_string(archive.read(f"{dist}/METADATA").decode())
                self.assertEqual(metadata["Metadata-Version"], "2.1")
                self.assertEqual(metadata["Name"], "fuckclassroom")
                self.assertEqual(metadata["Version"], "1.2b3+win.1")
                wheel_metadata = message_from_string(archive.read(f"{dist}/WHEEL").decode())
                self.assertEqual(wheel_metadata["Wheel-Version"], "1.0")
                self.assertEqual(wheel_metadata["Root-Is-Purelib"], "true")
                self.assertEqual(wheel_metadata["Tag"], "py3-none-any")
                self.assertEqual(archive.read(f"{dist}/top_level.txt"), b"fuckclassroom\n")
                rows = list(csv.reader(archive.read(record).decode().splitlines()))
                self.assertCountEqual([row[0] for row in rows], archive.namelist())
                for name, digest, size in rows:
                    if name == record:
                        self.assertEqual((digest, size), ("", ""))
                    else:
                        data = archive.read(name)
                        expected = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
                        self.assertEqual((digest, size), (f"sha256={expected}", str(len(data))))
            original = wheel.read_bytes()
            (package / "desktop_runtime.py").touch()
            self.assertEqual(prepare.build_app_wheel(package, wheelhouse).read_bytes(), original)


class ReleaseVersionTests(unittest.TestCase):
    def test_tag_matches_pep440_version_used_by_the_wheel(self):
        with tempfile.TemporaryDirectory() as temp:
            package = make_package(Path(temp))
            init = package / "__init__.py"
            init.write_text('__version__ = "0.3.0a1"\n', encoding="utf-8")
            self.assertEqual(prepare.check_release_tag("v0.3.0-alpha.1", package), "0.3.0-alpha.1")
            with self.assertRaisesRegex(ValueError, r"v0\.3\.0.*fuckclassroom\.__version__.*0\.3\.0a1"):
                prepare.check_release_tag("v0.3.0", package)
            with self.assertRaisesRegex(ValueError, "SemVer"):
                prepare.check_release_tag("v0.3.0a1", package)
            with self.assertRaisesRegex(ValueError, "PEP 440"):
                prepare.check_release_tag("v0.3.0-preview-build", package)
            init.write_text('__version__ = "0.3.0"\n', encoding="utf-8")
            self.assertEqual(prepare.check_release_tag("v0.3.0", package), "0.3.0")


class StagedRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.runtime = self.root / "runtime"
        self.python = self.runtime / "python/python.exe"
        self.uv = self.runtime / "uv/uv.exe"
        for executable in (self.python, self.uv):
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"mock executable")
        self.wheelhouse = self.runtime / "wheelhouse"
        self.wheel = prepare.build_app_wheel(make_package(self.root), self.wheelhouse)
        self.requirements = self.runtime / "requirements-core.txt"
        self.requirements.write_bytes(b"fastapi>=0.115\n")
        version = "Python 3.12.10"
        self.manifest = {
            **prepare.RUNTIME_PATHS,
            "stamp": prepare.runtime_stamp("1.2b3+win.1", self.requirements, self.wheel, self.uv, version),
            "app_wheel": self.wheel.name,
        }
        self.manifest_path = self.runtime / "manifest.json"
        self.manifest_path.write_text(json.dumps(self.manifest), encoding="utf-8")
        self.enterContext(patch.object(prepare, "python_version", return_value=version))
        self.probe = self.enterContext(patch.object(prepare, "probe_wheelhouse"))

    def test_valid_layout_checks_wheelhouse_with_staged_interpreter(self):
        self.assertEqual(prepare.verify_staged_runtime(self.runtime), self.manifest)
        self.probe.assert_called_once_with(self.uv, self.python, self.wheelhouse, self.requirements, self.wheel)

    def test_missing_manifest(self):
        self.manifest_path.unlink()
        with self.assertRaisesRegex(FileNotFoundError, r"manifest\.json"):
            prepare.verify_staged_runtime(self.runtime)

    def test_missing_app_wheel(self):
        self.wheel.unlink()
        with self.assertRaisesRegex(FileNotFoundError, r"fuckclassroom-.*\.whl"):
            prepare.verify_staged_runtime(self.runtime)

    def test_missing_python(self):
        self.python.unlink()
        with self.assertRaisesRegex(FileNotFoundError, r"python\.exe"):
            prepare.verify_staged_runtime(self.runtime)

    def test_edited_requirements_invalidate_stamp(self):
        self.requirements.write_bytes(b"fastapi>=2.0\n")
        with self.assertRaisesRegex(ValueError, "stamp mismatch"):
            prepare.verify_staged_runtime(self.runtime)

    def test_replaced_dependency_wheel_invalidates_stamp_without_requirements_change(self):
        dependency = self.wheelhouse / "fastapi-0.115.0-py3-none-any.whl"
        dependency.write_bytes(b"original dependency")
        requirements = self.requirements.read_bytes()
        args = ("1.2b3+win.1", self.requirements, self.wheel, self.uv, "Python 3.12.10")
        self.manifest["stamp"] = prepare.runtime_stamp(*args)
        self.manifest_path.write_text(json.dumps(self.manifest), encoding="utf-8")
        self.assertEqual(prepare.verify_staged_runtime(self.runtime), self.manifest)

        dependency.write_bytes(b"replaced dependency")
        self.assertEqual(self.requirements.read_bytes(), requirements)
        self.assertNotEqual(prepare.runtime_stamp(*args), self.manifest["stamp"])
        with self.assertRaisesRegex(ValueError, "stamp mismatch"):
            prepare.verify_staged_runtime(self.runtime)


class CleanBundleTests(unittest.TestCase):
    def test_strict_bundle_flag_rejects_missing_adjacent_runtime_without_backfill(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            exe = root / verify.EXE_NAME
            exe.touch()
            source = root / "source-runtime"
            source.mkdir()
            (source / "manifest.json").write_text('{"stamp": "source"}', encoding="utf-8")
            work = root / "work"
            work.mkdir()
            staged, manifest = verify.stage_executable(exe, source, work)
            self.assertEqual(staged, work / "installed" / exe.name)
            self.assertEqual(manifest["stamp"], "source")

            stdout, stderr = StringIO(), StringIO()
            with (patch.object(verify, "os", SimpleNamespace(name="nt")),
                  patch.object(verify.shutil, "copytree") as copy_runtime,
                  redirect_stdout(stdout), redirect_stderr(stderr)):
                exit_code = verify.main(["--strict-bundle", "--exe", str(exe), "--runtime-dir", str(source)])
            self.assertEqual(exit_code, 1)
            self.assertFalse(json.loads(stdout.getvalue())["passed"])
            self.assertIn("Strict bundle mode requires an adjacent", stderr.getvalue())
            copy_runtime.assert_not_called()

    def test_strict_bundle_rejects_incomplete_adjacent_runtime(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            adjacent = root / "resources/runtime"
            adjacent.mkdir(parents=True)
            (adjacent / "manifest.json").write_text(json.dumps({
                **prepare.RUNTIME_PATHS, "app_wheel": "fuckclassroom-0.3.0-py3-none-any.whl", "stamp": "bundled",
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"strict bundle mode: .*python\.exe"):
                verify.stage_executable(root / verify.EXE_NAME, root / "source", root, strict_bundle=True)

    def test_environment_whitelists_only_windows_vars_and_bundle_settings(self):
        app_root = Path("test-app")
        env = verify.build_clean_environment(app_root, {
            "SystemRoot": r"C:\Windows",
            "TEMP": r"C:\Temp",
            "Path": r"C:\Python312;C:\tools\uv;C:\Program Files\nodejs;C:\Windows",
            "PYTHONHOME": r"C:\Python312",
            "pythonPath": r"C:\Dev",
            "PYTHONUTF8": "1",
            "VIRTUAL_ENV": r"C:\.venv",
            "UV_CACHE_DIR": r"C:\uv-cache",
            "FC_PYTHON_EXE": r"C:\Python312\python.exe",
            "FC_UV_BIN": r"C:\tools\uv\uv.exe",
            "CONDA_PREFIX": r"C:\conda",
            "FC_APP_ROOT": "previous-app",
            "FC_RUNTIME_MODE": "workspace",
        })
        self.assertEqual(env, {
            "SYSTEMROOT": r"C:\Windows",
            "TEMP": r"C:\Temp",
            "PATH": r"C:\Windows\System32;C:\Windows;C:\Windows\System32\Wbem",
            "FC_APP_ROOT": str(app_root),
            "FC_RUNTIME_MODE": "bundled",
        })

    def test_venv_tree_tracks_base_python_outside_app_root(self):
        venv = verify.Process(20, 10, r"\\?\c:\temp\fc\app\environments\core\Scripts\python.exe")
        base = verify.Process(30, 20, r"C:\temp\fc\installed\resources\runtime\python\python.exe")
        unrelated = verify.Process(40, 10, r"C:\temp\fc\app-other\python.exe")
        processes = [base, venv, unrelated]
        under_app = verify.processes_under(processes, Path(r"C:\temp\fc\app"))
        self.assertEqual(under_app, [venv])
        self.assertCountEqual(verify.process_tree(processes, {venv.pid}), [venv, base])
        self.assertEqual(verify.process_tree([base, unrelated], {venv.pid}), [base])

    def test_startup_log_requires_uvicorn_completion(self):
        with tempfile.TemporaryDirectory() as temp:
            logs = Path(temp)
            log = logs / "startup-1.log"
            log.write_text("startup log created\n", encoding="utf-8")
            self.assertIsNone(verify.completed_startup_log(logs))
            log.write_text("INFO uvicorn.error Application startup complete.\n", encoding="utf-8")
            self.assertEqual(verify.completed_startup_log(logs), log)

    def test_crash_fails_if_base_python_survives(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            core = root / "environments/core"
            core.mkdir(parents=True)
            (core / ".fc-runtime-stamp.json").write_text('{"stamp": "stamp"}', encoding="utf-8")
            logs = root / "logs"
            logs.mkdir()
            (logs / "startup-1.log").write_text("Application startup complete.\n", encoding="utf-8")
            desktop = Mock(pid=10)
            desktop.poll.return_value = None
            launcher = verify.Process(20, 10, str(core / "Scripts/python.exe"))
            base = verify.Process(30, 20, r"C:\other\bundled-runtime\python\python.exe")
            api = Mock()
            api.snapshot.side_effect = [[launcher, base], [base]]
            report = {"checks": {}}
            with patch.object(verify, "CRASH_TIMEOUT", 0):
                with self.assertRaisesRegex(TimeoutError, "survived the desktop crash"):
                    verify.verify_launch(api, desktop, root, "stamp", 1, report)
            api.terminate_main.assert_called_once_with(desktop.pid)
            self.assertEqual(report["remaining_processes"], [{"pid": base.pid, "image": base.image}])


if __name__ == "__main__":
    unittest.main()

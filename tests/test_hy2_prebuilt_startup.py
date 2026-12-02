from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fuckclassroom.config import AppConfig
from fuckclassroom.course_selection.hy2_prebuilt import source_fingerprint
from fuckclassroom.course_selection.proxy import Hy2ProxyManager


class Hy2PrebuiltStartupTests(unittest.TestCase):
    def test_source_fingerprint_ignores_checkout_line_endings_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            (source / "src").mkdir()
            files = {
                source / "Cargo.toml": b"[package]\nname = 'hy2-test'\n",
                source / "Cargo.lock": b"version = 4\n",
                source / "rust-toolchain.toml": b"[toolchain]\nchannel = 'stable'\n",
                source / "build.rs": b"fn main() {}\n",
                source / "src" / "main.rs": b"fn main() {\n}\n",
            }
            for path, content in files.items():
                path.write_bytes(content)
            fingerprint = source_fingerprint(source)

            for path, content in files.items():
                path.write_bytes(content.replace(b"\n", b"\r\n"))
            self.assertEqual(source_fingerprint(source), fingerprint)

            (source / "src" / "main.rs").write_bytes(b"fn main() { panic!() }\r\n")
            self.assertNotEqual(source_fingerprint(source), fingerprint)

    def test_enabled_hy2_uses_verified_prebuilt_without_cargo(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            data_dir = Path(directory)
            runner_name = "hy2_serve.exe" if os.name == "nt" else "hy2_serve"
            expected_runner = data_dir / "hy2" / runner_name

            with (
                patch.dict(os.environ, {"FUCKCLASSROOM_HY2_ENABLED": "1"}),
                patch("fuckclassroom.course_selection.proxy.shutil.which", return_value=None),
                patch("fuckclassroom.course_selection.proxy.subprocess", wraps=subprocess) as processes,
                patch.object(Hy2ProxyManager, "_compile_runner", autospec=True) as compile_runner,
            ):
                manager = Hy2ProxyManager(AppConfig(data_dir=data_dir))
                self.assertTrue(manager.wait_for_auto_build(1.0))
                status = manager.get_status()

            self.assertTrue(expected_runner.is_file())
            processes.Popen.assert_not_called()
            compile_runner.assert_not_called()
            self.assertFalse(status.building)
            self.assertIn("已就绪", status.message)


if __name__ == "__main__":
    unittest.main()

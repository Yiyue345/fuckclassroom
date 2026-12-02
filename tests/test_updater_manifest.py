from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

from scripts.generate_updater_manifest import generate_manifest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "generate_updater_manifest.py"
VERSION = "0.3.0-alpha.2+ci.7"
DATE = "2026-12-02T10:12:00+08:00"
WINDOWS_URL = "https://github.com/user/repo/releases/download/v0.3.0/App-setup.exe"
DARWIN_URL = "https://github.com/user/repo/releases/download/v0.3.0/App.app.tar.gz"


def _signature(marker: bytes) -> str:
    # The same container structure as a Tauri .sig, with fixed test bytes.
    return base64.b64encode(b"\n".join([
        b"untrusted comment: signature from tauri secret key",
        base64.b64encode(b"ED" + marker * 72),
        b"trusted comment: timestamp:0",
        base64.b64encode(marker * 64),
        b"",
    ])).decode("ascii")


SIGNATURE = _signature(b"a")
OTHER_SIGNATURE = _signature(b"b")


class UpdaterManifestTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.gettempdir()) / f"fc-updater-manifest-{uuid4().hex}"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)
        self.out = self.root / "latest.json"

    def generate(self, **overrides):
        options = {"version": VERSION, "platform": "windows-x86_64", "url": WINDOWS_URL, "signature": SIGNATURE}
        return generate_manifest(**(options | overrides))

    def invoke(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--out", str(self.out), *map(str, args)],
            capture_output=True, text=True, encoding="utf-8", timeout=15,
        )

    def test_single_platform_and_default_timestamp(self):
        started = datetime.now(timezone.utc).replace(microsecond=0)
        manifest = self.generate()
        self.assertLessEqual(started, datetime.fromisoformat(manifest["pub_date"]))
        self.assertLessEqual(datetime.fromisoformat(manifest["pub_date"]), datetime.now(timezone.utc))
        self.assertTrue(manifest["pub_date"].endswith("Z"))
        self.assertEqual(manifest, {
            "version": VERSION, "notes": "", "pub_date": manifest["pub_date"],
            "platforms": {"windows-x86_64": {"url": WINDOWS_URL, "signature": SIGNATURE}},
        })

    def test_cli_creates_latest_json_and_merges_in_place(self):
        sig_file = self.root / "app.exe.sig"
        sig_file.write_text(SIGNATURE + "\n", encoding="utf-8")
        notes_file = self.root / "release-notes.md"
        notes = "## 更新\n\n- 新的桌面安装包\n"
        notes_file.write_text(notes, encoding="utf-8")
        result = self.invoke(
            "--version", VERSION, "--notes-file", notes_file, "--pub-date", DATE,
            "--platform", "windows-x86_64", "--url", WINDOWS_URL, "--sig-file", sig_file,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        first = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(first, self.generate(notes=notes, pub_date=DATE))

        result = self.invoke(
            "--version", VERSION, "--platform", "darwin-aarch64", "--url", DARWIN_URL,
            "--signature", OTHER_SIGNATURE, "--merge-existing", self.out,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        merged = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(merged, {
            **first, "platforms": {
                **first["platforms"], "darwin-aarch64": {"url": DARWIN_URL, "signature": OTHER_SIGNATURE},
            },
        })
        replaced = self.generate(existing=merged, signature=OTHER_SIGNATURE, notes="Rebuilt installer")
        self.assertEqual(replaced["notes"], "Rebuilt installer")
        self.assertEqual(replaced["platforms"]["windows-x86_64"]["signature"], OTHER_SIGNATURE)
        self.assertEqual(replaced["platforms"]["darwin-aarch64"], merged["platforms"]["darwin-aarch64"])
        self.assertEqual(merged["platforms"]["windows-x86_64"]["signature"], SIGNATURE)

    def test_bad_merge_leaves_existing_output_intact(self):
        self.out.write_text(json.dumps(self.generate(version="0.3.1")), encoding="utf-8")
        before = self.out.read_bytes()
        result = self.invoke(
            "--version", VERSION, "--platform", "windows-x86_64", "--url", WINDOWS_URL,
            "--signature", SIGNATURE, "--merge-existing", self.out,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("same release version", result.stderr)
        self.assertEqual(self.out.read_bytes(), before)

    def test_invalid_existing_platform_entry_is_rejected(self):
        existing = self.generate()
        existing["platforms"]["darwin-aarch64"] = {"url": DARWIN_URL}
        with self.assertRaisesRegex(ValueError, "Signature"):
            self.generate(existing=existing)

    def test_invalid_semver(self):
        for version in ("1.2", "v1.2.3", "01.2.3", "1.2.3-rc.01", "1.2.3+", "1.2.3 foo"):
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, "SemVer"):
                self.generate(version=version)

    def test_invalid_url(self):
        for url in (
            "http://github.com/app.exe", "https:///app.exe", "https://user:pass@github.com/app.exe",
            "https://@github.com/app.exe", "https://git\thub.com/app.exe", "https://github.com/a\nb",
            "https://github.com/a\x7fb", "https://git hub.com/app.exe", "https://github.com\\evil/app.exe",
            "https://github.com:abc/app.exe", "https://github.com:65536/app.exe",
            "https://[::1]junk/app.exe", "https://github.com/bad%2", "https://github.com/app.exe#part",
        ):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "HTTPS"):
                self.generate(url=url)

    def test_invalid_signature(self):
        for signature in ("", "  ", "a==", "$bad", SIGNATURE[:10] + " " + SIGNATURE[10:],
                          base64.b64encode(b"x" * 64).decode("ascii")):
            with self.subTest(signature=signature), self.assertRaisesRegex(ValueError, "Signature"):
                self.generate(signature=signature)

    def test_rfc3339_date_checks_calendar_time_and_offset(self):
        for date in (
            "2026-12-02", "2026-12-02 10:00:00Z", "2026-02-29T00:00:00Z", "2026-12-02T24:00:00Z",
            "2026-12-02T00:00:00+01:60", "2026-12-02T00:00:00+24:00", "2026-12-02T00:00:00",
        ):
            with self.subTest(date=date), self.assertRaisesRegex(ValueError, "RFC 3339"):
                self.generate(pub_date=date)
        for date in (DATE, "2024-02-29T12:34:00.125Z", "2016-12-31T23:59:60Z"):
            with self.subTest(date=date):
                self.assertEqual(self.generate(pub_date=date)["pub_date"], date)


if __name__ == "__main__":
    unittest.main()

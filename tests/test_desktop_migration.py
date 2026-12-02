"""Tests for the offline 0.2.0 to 0.3.0 migration."""

import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from fuckclassroom import desktop_migration
from fuckclassroom.core.config import AppConfig
from fuckclassroom.desktop_migration import DesktopDataMigrator, MigrationError, RECEIPT_NAME


class DesktopDataMigratorTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / "legacy" / "data"
        self.source.mkdir(parents=True)
        self.target = self.root / "managed"
        self.receipt = self.target / "data" / RECEIPT_NAME
        self.migrator = DesktopDataMigrator(self.source, self.target)

    def write(self, root, path, data):
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
        return file

    def plugin(self, plugin_id, **options):
        root = self.source / "plugins" / plugin_id
        manifest = {"id": plugin_id, "entry": "plugin.py", **options}
        self.write(root, "plugin.json", json.dumps(manifest).encode())
        self.write(root, "plugin.py", b"raise AssertionError('Migration must not import plugin code')\n")
        return root

    def test_dry_run_does_not_touch_target_and_reports_file_counts_and_conflicts(self):
        self.write(self.source, "settings.json", b'{"theme":"dark"}')
        self.write(self.source, "outputs/course/lesson.txt", b"transcript")
        self.write(self.target, "data/settings.json", b'{"theme":"light"}')
        (self.source / "downloads").mkdir()
        before = sorted(self.target.rglob("*"))
        plan = self.migrator.plan()
        self.assertEqual(plan.file_count, 2)
        self.assertEqual(plan.total_bytes, 26)
        self.assertEqual(plan.estimated_actions, {"copy": 1, "skip": 0, "conflict": 1, "overwrite": 0})
        self.assertEqual(plan.conflicts[0].target, "data/settings.json")
        self.assertIn("data/downloads", plan.directories)
        self.assertEqual(sorted(self.target.rglob("*")), before)
        self.assertEqual((self.target / "data/settings.json").read_bytes(), b'{"theme":"light"}')

    def test_lossless_copy_and_idempotent_receipt(self):
        files = {
            "settings.json": b'{ "unrecognized_field": 2, "theme": "dark" }\r\n',
            "auth/storage_state.json": b'{"cookies":[]}',
            "account/credentials.dpapi": b"\x01\x00\xa4\xff",
            "webvpn/storage_state.json": b'{"origins":[]}',
            "downloads/math/lesson.mp4": b"\x00\xfevideo",
            "outputs/math/transcript.txt": "你好".encode(),
            "models/faster-whisper/model.bin": bytes(range(256)),
            "cache/result.db": b"cache",
            "logs/old.log": b"old log",
            "plugin_state.json": b'{"enabled":["desktop_plugin"]}',
            "custom/nested.bin": b"additional app state",
        }
        for name, data in files.items():
            self.write(self.source, name, data)
        plugin = self.plugin("desktop_plugin", ui={"api_version": 1, "page": {"entry": "ui/home.html"}},
                             app_requires=">=0.3,<0.4")
        self.write(plugin, "ui/home.html", b"<main>desktop</main>")
        self.plugin("old_plugin", ui_modes=["web"])
        self.plugin("unsupported", ui={"api_version": 2})
        self.plugin("missing_ui", ui={"api_version": 1, "page": {"entry": "ui/missing.html"}})
        self.plugin("old_requirement", ui_modes=["desktop"], app_requires="<0.3")
        (self.source / "outputs/empty").mkdir()

        plan = self.migrator.migrate()
        notes = {Path(note.path).name: note for note in plan.plugin_notes}
        self.assertTrue(notes["desktop_plugin"].compatible)
        for plugin_id in ("old_plugin", "unsupported", "missing_ui", "old_requirement"):
            self.assertFalse(notes[plugin_id].compatible)
            self.assertFalse((self.target / "plugins" / plugin_id).exists())
            self.assertTrue((self.source / "plugins" / plugin_id / "plugin.py").is_file())
        receipt = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual(receipt["state"], "complete")
        self.assertEqual(len(receipt["files"]), len(files) + 3)
        for entry in receipt["files"]:
            with self.subTest(file=entry["source"]):
                source = (self.source / entry["source"]).read_bytes()
                destination = (self.target / entry["target"]).read_bytes()
                self.assertEqual(source, destination)
                self.assertEqual(entry["sha256"], hashlib.sha256(destination).hexdigest())
        self.assertEqual((self.target / "data/account/credentials.dpapi").read_bytes(), files["account/credentials.dpapi"])
        self.assertEqual((self.target / "data/webvpn/storage_state.json").read_bytes(), files["webvpn/storage_state.json"])
        self.assertTrue((self.target / "data/outputs/empty").is_dir())
        self.assertEqual((self.target / "logs/old.log").read_bytes(), b"old log")
        before = self.receipt.read_bytes()
        again = self.migrator.migrate()
        self.assertEqual(again.estimated_actions["skip"], len(receipt["files"]))
        self.assertEqual(self.receipt.read_bytes(), before)

    def test_destination_conflict_is_preserved_then_backed_up_and_rolled_back(self):
        legacy = self.write(self.source, "settings.json", b"legacy")
        target = self.write(self.target, "data/settings.json", b"local configuration")
        new = self.write(self.source, "downloads/video.mp4", b"video")
        dry = self.migrator.plan()
        self.assertEqual(len(dry.conflicts), 1)
        plan = self.migrator.migrate()
        self.assertEqual(plan.conflicts[0].action, "conflict")
        self.assertEqual(target.read_bytes(), b"local configuration")
        self.assertEqual(DesktopDataMigrator.rollback(self.receipt), 1)

        overwrite = DesktopDataMigrator(self.source, self.target, overwrite=True)
        plan = overwrite.migrate()
        self.assertEqual(plan.conflicts[0].action, "overwrite")
        self.assertEqual(target.read_bytes(), legacy.read_bytes())
        receipt = json.loads(self.receipt.read_text(encoding="utf-8"))
        saved = next(file for file in receipt["files"] if file["target"] == "data/settings.json")
        backup = self.target / saved["backup"]
        self.assertTrue(backup.is_relative_to(self.target / "data"))
        self.assertTrue(backup.relative_to(self.target / "data").parts[0].startswith(".migration-backup-"))
        self.assertEqual(backup.read_bytes(), b"local configuration")
        self.assertEqual(DesktopDataMigrator.rollback(self.receipt), 2)
        self.assertEqual(target.read_bytes(), b"local configuration")
        self.assertFalse((self.target / "data/downloads").exists())
        self.assertEqual(new.read_bytes(), b"video")
        self.assertEqual(DesktopDataMigrator.rollback(self.receipt), 0)

    def test_rollback_preserves_files_edited_after_migration(self):
        self.write(self.source, "settings.json", b"old")
        self.write(self.source, "outputs/task.txt", b"task")
        self.migrator.migrate()
        self.write(self.target, "data/settings.json", b"edited later")
        with self.assertRaisesRegex(MigrationError, "changed file"):
            DesktopDataMigrator.rollback(self.receipt)
        self.assertEqual((self.target / "data/settings.json").read_bytes(), b"edited later")
        self.assertTrue((self.target / "data/outputs/task.txt").exists())

    def test_multiple_runs_archive_the_earlier_rollback_receipt(self):
        self.write(self.source, "settings.json", b"old")
        self.migrator.migrate()
        self.write(self.source, "outputs/later.txt", b"task")
        self.migrator.migrate()
        [archived] = (self.target / "data").glob(".migration-backup-*/previous-receipt.json")
        self.assertEqual(DesktopDataMigrator.rollback(self.receipt), 1)
        self.assertTrue((self.target / "data/settings.json").exists())
        self.assertEqual(DesktopDataMigrator.rollback(archived), 1)
        self.assertFalse((self.target / "data/settings.json").exists())

    def test_readonly_files_can_be_overwritten_and_restored(self):
        legacy = self.write(self.source, "settings.json", b"legacy")
        target = self.write(self.target, "data/settings.json", b"original")
        legacy.chmod(stat.S_IREAD)
        target.chmod(stat.S_IREAD)
        DesktopDataMigrator(self.source, self.target, overwrite=True).migrate()
        self.assertEqual(target.read_bytes(), b"legacy")
        self.assertFalse(target.stat().st_mode & stat.S_IWRITE)
        self.assertEqual(DesktopDataMigrator.rollback(self.receipt), 1)
        self.assertEqual(target.read_bytes(), b"original")
        self.assertFalse(target.stat().st_mode & stat.S_IWRITE)

    def test_interrupt_after_first_copy_leaves_rollback_receipt(self):
        self.write(self.source, "settings.json", b"settings")
        self.write(self.source, "outputs/first.txt", b"result")
        original = desktop_migration._copy_verified

        def interrupted(source, destination, *args):
            if destination.name == "settings.json":
                raise OSError("simulated copy failure")
            original(source, destination, *args)

        with patch.object(desktop_migration, "_copy_verified", interrupted):
            with self.assertRaisesRegex(OSError, "simulated"):
                self.migrator.migrate()
        self.assertTrue((self.target / "data/outputs/first.txt").is_file())
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["state"], "in_progress")
        with self.assertRaisesRegex(MigrationError, "interrupted"):
            self.migrator.migrate()
        self.assertEqual(DesktopDataMigrator.rollback(self.receipt), 1)
        self.assertFalse((self.target / "data/outputs").exists())

    def symlink(self, target, link):
        try:
            link.symlink_to(target, target_is_directory=target.is_dir())
        except OSError as error:
            if os.name != "nt" or not target.is_dir() or error.winerror != 1314:
                raise
            # NTFS junctions cover equivalent directory reparse behavior without symlink privilege.
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
                           capture_output=True, check=True)

    def test_symlink_escape_is_rejected_even_in_skipped_plugin(self):
        outside = self.write(self.root, "outside/secret.bin", b"outside").parent
        old = self.plugin("web_only", ui_modes=["web"])
        self.symlink(outside, old / "escape")
        for operation in (self.migrator.plan, self.migrator.migrate):
            with self.assertRaisesRegex(MigrationError, "escapes"):
                operation()
        self.assertFalse(self.target.exists())

    def test_safe_symlinks_are_copied_as_files_and_linked_destinations_are_rejected(self):
        real = self.write(self.source, "downloads/real/file.bin", b"inside").parent
        self.symlink(real, self.source / "downloads/alias")
        self.migrator.migrate()
        copied = self.target / "data/downloads/alias/file.bin"
        self.assertEqual(copied.read_bytes(), b"inside")
        self.assertEqual(copied.parent.resolve(), copied.parent)
        external = self.write(self.root, "other/file.txt", b"keep")
        self.symlink(external.parent, self.target / "data/outputs")
        self.write(self.source, "outputs/file.txt", b"could overwrite")
        with self.assertRaisesRegex(MigrationError, "Linked destination"):
            self.migrator.plan()
        self.assertEqual(external.read_bytes(), b"keep")

    def test_appconfig_uses_desktop_runtime_overrides(self):
        env = {"FC_DATA_DIR": str(self.target / "data"), "FC_PLUGINS_DIR": str(self.target / "plugins"),
               "FC_MODELS_DIR": str(self.target / "models"), "FC_LOGS_DIR": str(self.target / "logs"),
               "FC_UV_CACHE_DIR": str(self.target / "cache/uv")}
        with patch.dict(os.environ, env, clear=True):
            expected = AppConfig.from_env()
        self.assertEqual(self.migrator.config, expected)
        self.write(self.source, "models/faster-whisper/model.bin", b"data")
        self.plugin("desktop_plugin", ui_modes=["desktop"])
        self.migrator.migrate()
        self.assertTrue((expected.asr_models_dir / "model.bin").is_file())
        self.assertTrue((expected.plugins_dir / "desktop_plugin/plugin.json").is_file())


if __name__ == "__main__":
    unittest.main()

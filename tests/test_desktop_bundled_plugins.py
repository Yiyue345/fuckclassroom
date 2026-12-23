import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fuckclassroom.bundled_plugins import install, selected_plugins


class BundledPluginTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.payload = self.root / "official"
        self.payload.mkdir()
        self.pending = self.payload / "pending.txt"
        self.packages = {
            "classroom": {"requires": [], "dependencies": [], "sha256": "invalid"},
            "processing": {"requires": ["classroom"]},
            "ocr": {"requires": ["processing"]},
        }
        (self.payload / "index.json").write_text(json.dumps(self.packages))

    def test_order_and_invalid_selection(self):
        self.assertEqual(selected_plugins(self.packages, ["ocr", "classroom"]),
                         ["classroom", "processing", "ocr"])
        with self.assertRaises(ValueError):
            selected_plugins(self.packages, ["../other"])
        self.packages["classroom"]["requires"] = ["ocr"]
        with self.assertRaises(ValueError):
            selected_plugins(self.packages, ["ocr"])

    def test_empty_selection_and_second_launch(self):
        self.pending.write_text("")
        install(self.root, self.root)
        self.assertFalse(self.pending.exists())
        install(self.root, self.root)
        self.assertFalse((self.root / "plugins").exists())

    def test_unattended_upgrade_preserves_disabled_plugin(self):
        (self.root / "plugins/classroom").mkdir(parents=True)
        (self.root / "data").mkdir()
        state = self.root / "data/plugin_state.json"
        state.write_text('{"selected":["core_ui"]}')
        self.pending.write_text("auto")
        with patch("fuckclassroom.bundled_plugins.PluginManager.enable") as enable:
            install(self.root, self.root)
            enable.assert_not_called()
        self.assertEqual(json.loads(state.read_bytes())["selected"], ["core_ui"])

    def test_invalid_archive_keeps_request_for_retry(self):
        self.pending.write_text("classroom")
        (self.payload / "classroom.zip").write_bytes(b"invalid")
        with self.assertRaisesRegex(ValueError, "Invalid plugin archive"):
            install(self.root, self.root)
        self.assertTrue(self.pending.is_file())
        self.assertFalse((self.root / "plugins").exists())

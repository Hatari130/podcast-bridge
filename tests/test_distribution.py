"""Ensure the installable skill matches the repository and excludes local state."""

import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

import build_skill
import transcribe as app


class DistributionTests(unittest.TestCase):
    def test_packaged_sources_are_current_and_contain_no_local_state(self):
        with ZipFile(build_skill.ROOT / "podcast-bridge.skill") as bundle:
            self.assertCountEqual(bundle.namelist(), build_skill.FILES)
            for name in bundle.namelist():
                with self.subTest(file=name):
                    parts = Path(name).parts
                    self.assertFalse({"config.json", "subscriptions.json", "podcast_library", "__pycache__"} & set(parts))
                    self.assertFalse(name.endswith((".sqlite3", ".pyc")))
                    expected = (build_skill.ROOT / name).read_text(encoding="utf-8")
                    self.assertEqual(bundle.read(name).decode("utf-8"), expected, "Run python build_skill.py")

    def test_init_uses_defaults_and_preserves_an_existing_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data" / "config.json"
            self.assertEqual(app.init_config(str(path)), 0)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), app.CONFIG_TEMPLATE)
            path.write_text('{"library_dir": "custom"}', encoding="utf-8")
            self.assertNotEqual(app.init_config(str(path)), 0)
            config, loaded_path = app.load_config(str(path))
            self.assertEqual(app.library_root(config, None, loaded_path), (path.parent / "custom").resolve())

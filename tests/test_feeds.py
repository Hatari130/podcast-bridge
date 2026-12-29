"""Feed catalog tests use temporary JSON files and simulated HTTP responses."""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "podcast-bridge-feeds"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    import import_feeds
    import resolve_feeds


class FeedTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.catalog = self.root / "ai.json"
        self.target = self.root / "subscriptions.json"
        self.entry = {"name": "Show", "rss_url": "https://example.org/A"}
        self.catalog.write_text(json.dumps([self.entry]), encoding="utf-8")

    def run_cli(self, module, *args):
        self.stdout = io.StringIO()
        with redirect_stdout(self.stdout), patch.object(sys, "argv", [module.__name__, *args]):
            return module.main()

    def test_import_normalizes_text_keeps_url_case_and_preserves_custom_feed(self):
        same_name = {"name": "show", "rss_url": "https://example.org/A"}
        self.target.write_text(json.dumps([same_name]), encoding="utf-8-sig")
        replacement = dict(self.entry, rss_url="https://example.org/new")
        other = {"name": " Other ", "rss_url": " https://example.org/a "}
        self.catalog.write_text(json.dumps([replacement, other]), encoding="utf-8")
        args = ("--category", "ai", "--target", str(self.target))
        with patch.object(import_feeds, "FEEDS_DIR", self.root):
            self.assertEqual(self.run_cli(import_feeds, *args, "--dry-run"), 0)
            self.assertIn("同名但 RSS 不同", self.stdout.getvalue())
            self.assertEqual(import_feeds.load_json_array(self.target), [same_name])
            self.assertEqual(self.run_cli(import_feeds, *args), 0)
            self.assertEqual(self.run_cli(import_feeds, *args), 0)
        first, second = import_feeds.load_json_array(self.target)
        self.assertEqual(first, same_name)
        self.assertEqual(second["name"], "Other")
        self.assertEqual(second["rss_url"], "https://example.org/a")

    def test_invalid_rows_are_reported_before_writing(self):
        self.catalog.write_text('[{"name":"bad","rss_url":" "}]', encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "rss_url"):
            self.run_cli(resolve_feeds, "validate", str(self.catalog))

    def test_failed_replace_does_not_damage_existing_catalog(self):
        with patch.object(Path, "replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            import_feeds.write_json_array(self.catalog, [])
        self.assertEqual(import_feeds.load_json_array(self.catalog), [self.entry])
        self.assertEqual(list(self.root.iterdir()), [self.catalog])

    def test_match_must_be_unambiguous(self):
        exact = {"collectionName": "Show", "feedUrl": "https://example.org/A"}
        short = {"collectionName": "Show: subtitle", "feedUrl": "https://example.org/B"}
        duplicate = dict(exact, feedUrl="https://example.org/C")
        self.assertIsNone(resolve_feeds.best_match("Other", [exact]))
        self.assertIsNone(resolve_feeds.best_match("Show", [exact, duplicate]))
        self.assertIs(resolve_feeds.best_match("SHOW", [short, exact]), exact)
        self.assertIs(resolve_feeds.best_match("Show", [short]), short)

    def test_upgrade_never_replaces_with_a_partial_match(self):
        old = dict(self.entry, source="typlog")
        self.catalog.write_text(json.dumps([old]), encoding="utf-8")
        result = {"collectionName": "Show: subtitle", "feedUrl": "https://example.org/B"}
        with patch.object(resolve_feeds, "itunes_search", return_value=[result]), patch("time.sleep"):
            self.assertNotEqual(self.run_cli(resolve_feeds, "upgrade", str(self.catalog)), 0)
        self.assertEqual(import_feeds.load_json_array(self.catalog), [old])

    def test_validation_checks_root_and_exit_status(self):
        cases = [
            (b'<rss version="2.0"><channel>', 0),
            (b'<feed xmlns="http://www.w3.org/2005/Atom">', 0),
            (b'<?xml version="1.0"?><Error>Denied</Error>', 1),
            (b'<html><body><rss/></body></html>', 1),
        ]
        for body, status in cases:
            with self.subTest(body=body), patch("urllib.request.urlopen", return_value=io.BytesIO(body)):
                self.assertEqual(self.run_cli(resolve_feeds, "validate", str(self.catalog)), status)
        self.assertFalse(resolve_feeds.check_feed("invalid URL")[0])

    def test_failed_bootstrap_returns_nonzero(self):
        with patch.object(resolve_feeds, "itunes_search", side_effect=TimeoutError), patch("time.sleep"):
            status = self.run_cli(resolve_feeds, "bootstrap", "--only", "health", "--dry-run")
        self.assertNotEqual(status, 0)


if __name__ == "__main__":
    unittest.main()

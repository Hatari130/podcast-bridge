"""Regression tests for the public RSS commands. No live feeds or audio uploads."""

import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import transcribe as app


FEED = """<rss version="2.0"><channel><title>测试</title>
<item><guid>one</guid><title>第69期 风景</title>
<description>雪山</description><enclosure url="https://example.org/1.mp3" type="audio/mpeg"/></item>
<item><guid>two</guid><title>第1期 日出</title><description>雪山</description></item>
</channel></rss>"""


class RssTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = self.root / "config.json"
        self.config.write_text("{}", encoding="utf-8")
        self.subs = self.root / "subscriptions.json"
        self.library = self.root / "podcast_library"
        self.catalog = self.root / "feeds"
        self.catalog.mkdir()
        self.entry = {"name": "测试", "rss_url": "https://example.org/rss", "category": "健康"}
        (self.catalog / "health.json").write_text(json.dumps([self.entry]), encoding="utf-8")
        fetch = patch.object(app, "fetch_text", return_value=FEED)
        self.fetch = fetch.start()
        self.addCleanup(fetch.stop)

    def cli(self, *args, status=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = app.rss_main(["--config", str(self.config), *args])
        self.assertEqual(result, status, out.getvalue() + err.getvalue())
        return out.getvalue() + err.getvalue()

    def sync(self):
        self.subs.write_text(json.dumps([self.entry]), encoding="utf-8")
        self.cli("sync", "测试")

    def test_imported_json_can_be_browsed_synced_and_searched(self):
        self.subs.write_text(json.dumps([self.entry]), encoding="utf-8")
        self.assertIn("测试", self.cli("subs"))
        listing = self.cli("browse-feeds", "--feeds-dir", str(self.catalog))
        self.assertIn("[已订阅] 测试", listing)
        self.fetch.assert_not_called()
        self.assertIn("新增: 2", self.cli("sync", "测试"))
        self.assertIn("新增: 0", self.cli("sync", "测试"))
        self.assertIn("0/2", self.cli("subs"))
        self.assertIn("[#1] 第69期", self.cli("list", "测试"))
        self.assertIn("仅标题/简介命中: 2", self.cli("search", "测试", "雪山"))
        self.assertEqual(len(json.loads(self.subs.read_text(encoding="utf-8"))), 1)

    def test_selector_hash_only_matches_database_id(self):
        self.sync()
        with closing(app.open_library(self.library)) as db:
            sid = app.get_required_subscription(db, "测试")["id"]
            self.assertEqual(app.find_episode_by_selector(db, sid, "#1")["guid"], "one")
            self.assertEqual(app.find_episode_by_selector(db, sid, "1")["guid"], "two")
            self.assertIsNone(app.find_episode_by_selector(db, sid, "#69"))
            self.assertIsNone(app.find_episode_by_selector(db, sid, ""))
            self.assertIsNone(app.find_episode_by_selector(db, sid, "%"))
        self.assertIn("没有 audio", self.cli("transcribe", "测试", "#2", "--skip-preflight", status=1))

    def test_body_hits_take_priority_and_limit_is_global(self):
        self.sync()
        with closing(sqlite3.connect(self.library / "library.sqlite3")) as db:
            db.execute("UPDATE episodes SET transcript_text='日出', status='indexed' WHERE guid='one'")
            db.commit()
        result = self.cli("search", "测试", "雪山")
        self.assertIn("已转录，正文未命中", result)
        self.assertIn("仅标题/简介命中: 2", result)
        result = self.cli("search", "测试", "日出 雪山", "--limit", "1")
        self.assertIn("在已转录全文里找到 1 期", result)
        self.assertIn("命中: 日出\n", result)
        self.assertIn("[#1]", result)
        self.assertNotIn("[#2]", result)
        self.assertIn("仅显示前 1 条", result)
        self.cli("search", "测试", "  ", status=1)

    def test_cached_transcript_only_requires_a_second_file_for_split_output(self):
        self.sync()
        first = self.root / "访谈_上集.md"
        second = self.root / "访谈_下集.md"
        first.write_text("# 原标题_上集", encoding="utf-8")
        with closing(app.open_library(self.library)) as db:
            db.execute(
                "UPDATE episodes SET status='indexed', transcript_path=?, transcript_text='正文' WHERE id=1",
                (str(first),),
            )
            db.commit()
        args = ("transcribe", "测试", "#1", "--asr-provider", "local")
        with (
            patch.object(app, "transcribe_episode") as transcribe,
            patch.object(app, "run_preflight", side_effect=AssertionError("cached transcript needs no ASR")),
        ):
            self.assertIn(str(first), self.cli(*args))
            first.write_text("# 访谈（上集）\n- **片段**: 00:00 - 02:30:00", encoding="utf-8")
            self.assertIn("--force", self.cli(*args, status=1))
            second.write_text("正文", encoding="utf-8")
            self.assertIn(str(second), self.cli(*args))
            transcribe.assert_not_called()

    def test_category_file_name_and_library_override(self):
        other = self.root / "other"
        self.cli("--library-dir", str(other), "sync-feeds", "--category", "health",
                 "--feeds-dir", str(self.catalog))
        self.assertFalse(self.library.exists())
        self.assertIn("0/2", self.cli("--library-dir", str(other), "subs"))
        self.assertIn("0/2", self.cli("subs", "--library-dir", str(other)))
        self.fetch.assert_called_once_with(self.entry["rss_url"])

    def test_batch_fails_for_html_instead_of_claiming_success(self):
        self.fetch.return_value = "<!doctype html><html><title>403</title></html>"
        output = self.cli("sync-feeds", "--category", "健康", "--feeds-dir", str(self.catalog), status=1)
        self.assertIn("HTML", output)
        self.assertIn("失败 1 个", output)
        self.assertIn("还没有添加", self.cli("subs"))

    def test_catalog_keeps_custom_url_and_skips_existing_data(self):
        custom = "https://example.org/my-feed"
        self.cli("add", "测试", custom)
        self.cli("add-from-feeds", "测试", "--feeds-dir", str(self.catalog))
        self.cli("sync-feeds", "--all", "--feeds-dir", str(self.catalog))
        self.fetch.assert_called_once_with(custom)
        self.assertIn(custom, self.cli("subs"))
        self.assertEqual(json.loads(self.subs.read_text(encoding="utf-8"))[0]["rss_url"], custom)

    def test_exact_catalog_name_beats_longer_partial_match(self):
        self.entry["name"] = "专访"
        entries = [self.entry, dict(self.entry, name="专访精选", rss_url="https://example.org/other")]
        (self.catalog / "health.json").write_text(json.dumps(entries), encoding="utf-8")
        self.cli("add-from-feeds", "专访", "--feeds-dir", str(self.catalog))
        self.fetch.assert_called_once_with(self.entry["rss_url"])

    def test_malformed_subscriptions_are_never_overwritten(self):
        self.subs.write_text("[", encoding="utf-8")
        self.cli("add", "测试", self.entry["rss_url"], status=1)
        self.assertEqual(self.subs.read_text(encoding="utf-8"), "[")
        with closing(app.open_library(self.library)) as db:
            self.assertIsNone(app.get_subscription(db, "测试"))

    def test_atom_metadata_and_media(self):
        _, episodes = app.parse_rss_feed(
            '<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>id</id>'
            '<title>Title</title><link rel="enclosure" href="https://example.org/audio.m4a"/>'
            '<updated>2026-06-30T01:00:00+08:00</updated></entry></feed>'
        )
        self.assertEqual(episodes[0].published_at, "2026-06-29T17:00:00+00:00")
        self.assertEqual(episodes[0].audio_url, "https://example.org/audio.m4a")

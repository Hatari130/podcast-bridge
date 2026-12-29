"""Offline tests for episode parsing, provider selection and transcript output."""

import argparse
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import transcribe as app


class TranscriptContentTests(unittest.TestCase):
    def test_episode_preserves_audio_query_and_decodes_html(self):
        meta = app.parse_episode(
            '<meta property="og:title" content="Art &amp; Science">'
            '<meta property="og:site_name" content="Q &amp; A">'
            '<audio src="https://media.xyzcdn.net/ep.m4a?t=1&amp;part=2"></audio>'
        )
        self.assertEqual(meta.title, "Art & Science")
        self.assertEqual(meta.podcast, "Q & A")
        self.assertEqual(meta.audio_url, "https://media.xyzcdn.net/ep.m4a?t=1&part=2")

    def test_chapter_title_comes_from_the_transcript(self):
        text = "今天讨论传统文学的审美价值。"
        title = app.infer_chapter_title(text)
        self.assertTrue(title)
        self.assertIn(title, text)

    def test_cleanup_preserves_ordinary_english(self):
        text = "This meal is superb!"
        self.assertEqual(app.clean_transcript_text(text), text)


class TranscriptionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name) / "episode.md"
        args = argparse.Namespace(
            asr_provider="bcut", segment_seconds=None, keep_audio=None,
            output=None, audio_bitrate=None, long_audio_threshold_minutes=240,
        )
        self.settings = app.build_settings(args, {})

    def test_bcut_failure_does_not_send_audio_to_another_provider(self):
        with (
            patch.object(app, "transcribe_with_bcut_long_parts", side_effect=RuntimeError("offline")),
            patch.object(app, "transcribe_with_jianying") as jianying,
        ):
            with self.assertRaises(RuntimeError):
                app.transcribe_with_provider(
                    self.settings, self.output.with_suffix(".mp3"), 60, self.output.parent
                )
            jianying.assert_not_called()

    def transcribe(self, segments, duration):
        with (
            patch.object(app, "download"),
            patch.object(app, "probe_duration", return_value=duration),
            patch.object(app, "transcode_mono"),
            patch.object(app, "transcribe_with_provider", return_value=(segments, "bcut")),
        ):
            return app.transcribe_episode(
                self.settings,
                "https://example.invalid/episode",
                preflight_meta=app.EpisodeMeta("访谈", "https://example.invalid/audio.mp3"),
                output_path=self.output,
                chapters_enabled=True,
            )

    def test_empty_asr_result_does_not_create_a_transcript(self):
        for segments in ([], [(0, 1, "   ")]):
            with self.subTest(segments=segments):
                with self.assertRaises(RuntimeError):
                    self.transcribe(segments, duration=60)
                self.assertFalse(self.output.exists())

    def test_long_episode_writes_both_halves_with_original_timestamps(self):
        result = self.transcribe(
            [(0, 8, "开场介绍"), (9000, 9008, "听众问答")], duration=18000
        )
        first = self.output.with_name("episode_上集.md")
        second = self.output.with_name("episode_下集.md")
        self.assertEqual(result.output_paths, (first, second))
        self.assertFalse(self.output.exists())
        first_text = first.read_text(encoding="utf-8")
        second_text = second.read_text(encoding="utf-8")
        self.assertIn("开场介绍", first_text)
        self.assertNotIn("听众问答", first_text)
        self.assertIn("[02:30:00 - 02:30:08]", second_text)
        self.assertIn("听众问答", second_text)
        self.assertNotIn("开场介绍", second_text)
        self.assertIn("开场介绍", result.transcript_text)
        self.assertIn("听众问答", result.transcript_text)

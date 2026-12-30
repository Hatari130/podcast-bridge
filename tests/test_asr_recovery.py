"""Rejections and offline recovery must never trigger real network or model requests."""
import argparse
import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
from concurrent.futures import Future
from concurrent.futures.process import BrokenProcessPool
from contextlib import closing, redirect_stderr
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import transcribe as app


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.audio = self.root / "audio.mp3"
        self.audio.write_bytes(b"fake audio")
        self.args = argparse.Namespace(segment_seconds=None, output=None, keep_audio=None, audio_bitrate=None)
        self.settings = app.build_settings(self.args, {})
        self.model = Mock()
        self.model.transcribe.return_value = [(1.25, 4, "local")]
        self.load = self.enter_patch(patch.object(app, "LocalWhisper", return_value=self.model))
        self.urlopen = self.enter_patch(patch.object(app.urllib.request, "urlopen", side_effect=AssertionError("network")))
        self.jianying = self.enter_patch(patch.object(app, "transcribe_with_jianying", side_effect=AssertionError("cloud")))
        self.stderr = io.StringIO()
        logs = redirect_stderr(self.stderr)
        logs.__enter__()
        self.addCleanup(logs.__exit__, None, None, None)

    def enter_patch(self, patcher):
        obj = patcher.start()
        self.addCleanup(patcher.stop)
        return obj

    def recognize(self, duration=8, **overrides):
        return app.transcribe_with_provider(replace(self.settings, **overrides), self.audio, duration, self.root)

    def chunks(self, count):
        return [app.Chunk(self.audio, i * 590, 600) for i in range(count)]

    def test_default_fails_fast_even_with_many_pending_chunks(self):
        self.assertEqual(self.settings.free_asr_workers, 1)
        self.assertFalse(self.settings.fallback_local)
        self.urlopen.side_effect = urllib.error.HTTPError(
            "https://example.org/?token=PRIVATE", 412, "blocked", {}, io.BytesIO(b"SECRET")
        )
        with patch.object(app, "slice_with_overlap", return_value=self.chunks(8)):
            with self.assertRaisesRegex(app.AsrRequestError, "HTTP 412.*--asr-provider local") as exc:
                self.recognize(duration=4730)
        self.urlopen.assert_called_once()
        self.load.assert_not_called()
        self.jianying.assert_not_called()
        combined = self.stderr.getvalue() + str(exc.exception)
        self.assertNotIn("PRIVATE", combined)
        self.assertNotIn("SECRET", combined)

    def test_http_or_network_failure_can_fall_back(self):
        for error in (
            urllib.error.HTTPError("https://example.org", 429, "rate limit", {}, io.BytesIO()),
            urllib.error.URLError("offline"), TimeoutError(),
        ):
            with self.subTest(error=error):
                self.urlopen.side_effect = error
                segments, provider = self.recognize(fallback_local=True)
                self.assertEqual(provider, "local")
                self.assertEqual(segments, [(1.25, 4, "local")])
        self.assertEqual(self.urlopen.call_count, 3)

    def test_rejected_or_missing_poll_state_never_loops(self):
        for response in ({"code": -412}, {"code": "-352"}, {"code": 0, "data": {}}):
            with self.subTest(response=response):
                replies = [
                    ({"data": {"upload_urls": ["https://example.org/put"]}}, {}),
                    ({"data": {"download_url": "https://example.org/audio"}}, {}),
                    ({"data": {"task_id": "fake"}}, {}),
                    (response, {}),
                ]
                with (
                    patch.object(app, "http_json_request", side_effect=replies) as request,
                    patch.object(app, "http_request", return_value=(b"", {"ETag": "tag"})),
                ):
                    with self.assertRaises(app.AsrRequestError):
                        self.recognize()
                self.assertEqual(request.call_count, 4)

    def test_invalid_upload_addresses_never_leak_or_start_upload(self):
        for invalid in (1, "bad?token=PRIVATE", "https://[bad?token=PRIVATE", "file:///tmp/local"):
            with self.subTest(address=invalid), patch.object(
                app, "http_json_request", return_value=({"data": {"upload_urls": [invalid]}}, {})
            ):
                _, provider = self.recognize(fallback_local=True)
                self.assertEqual(provider, "local")
                self.assertNotIn("PRIVATE", self.stderr.getvalue())
        self.urlopen.assert_not_called()

    def test_successful_bcut_stays_cloud_and_preserves_times(self):
        data = {"utterances": [{"start_time": 560, "end_time": 2500, "transcript": "intro"}]}
        replies = [
            ({"data": {"upload_urls": ["https://example.org/put"]}}, {}),
            ({"data": {"download_url": "https://example.org/audio"}}, {}),
            ({"data": {"task_id": "fake"}}, {}),
            ({"data": {"state": 4, "result": json.dumps(data)}}, {}),
        ]
        with (patch.object(app, "http_json_request", side_effect=replies),
              patch.object(app, "http_request", return_value=(b"", {"ETag": "tag"}))):
            segments, provider = self.recognize(fallback_local=True)
        self.assertEqual((provider, segments), ("bcut", [(0.56, 2.5, "intro")]))
        self.load.assert_not_called()

    def test_recovery_reuses_successes_and_offsets_across_long_parts(self):
        parts = [app.Chunk(self.audio, 0, 1200), app.Chunk(self.audio, 1180, 1200)]
        with (
            patch.object(app, "slice_long_audio_parts_by_count", return_value=parts),
            patch.object(app, "slice_with_overlap", return_value=self.chunks(2)),
            patch.object(app, "transcribe_with_bcut", side_effect=[
                [(2, 4, "cloud")], app.AsrRequestError("HTTP 412")
            ]) as cloud,
        ):
            segments, provider = self.recognize(duration=2380, long_audio_threshold_minutes=20, fallback_local=True)
        self.assertEqual(cloud.call_count, 2)
        self.assertEqual(provider, "bcut+local")
        self.assertEqual([s[0] for s in segments], [2, 591.25, 1181.25, 1771.25])
        self.assertEqual(segments[0][2], "cloud")
        self.load.assert_called_once_with("small")
        self.assertEqual(self.model.transcribe.call_count, 3)

    def test_inflight_upload_stops_before_commit_and_no_more_chunks_start(self):
        put_started = threading.Event()
        first = threading.Lock()
        stop_seen = []
        original = app.transcribe_with_bcut

        def capture_stop(*args, **kwargs):
            stop_seen.append(kwargs["stop"])
            return original(*args, **kwargs)

        def reject_second(url, **kwargs):
            self.assertEqual(url, app.BCUT_API_REQ_UPLOAD)
            if first.acquire(blocking=False):
                return {"data": {"upload_urls": ["https://example.org/put"]}}, {}
            self.assertTrue(put_started.wait(3))
            raise app.AsrRequestError("HTTP 412")

        def finish_put(*args, **kwargs):
            put_started.set()
            self.assertTrue(stop_seen[0].wait(3))
            return b"", {"ETag": "tag"}

        with (
            patch.object(app, "slice_with_overlap", return_value=self.chunks(8)),
            patch.object(app, "transcribe_with_bcut", side_effect=capture_stop) as cloud,
            patch.object(app, "http_json_request", side_effect=reject_second) as request,
            patch.object(app, "http_request", side_effect=finish_put) as put,
        ):
            with self.assertRaisesRegex(app.AsrRequestError, "412"):
                self.recognize(duration=4730, free_asr_workers=2)
        self.assertEqual(cloud.call_count, 2)
        self.assertEqual(request.call_count, 2)
        put.assert_called_once()

    def test_local_only_never_calls_cloud_even_if_model_fails(self):
        self.load.side_effect = RuntimeError("no model")
        with self.assertRaisesRegex(RuntimeError, "no model"):
            self.recognize(asr_provider="local")
        self.urlopen.assert_not_called()
        self.jianying.assert_not_called()

    def test_empty_cloud_result_uses_local_recovery_when_requested(self):
        with patch.object(app, "transcribe_with_bcut", return_value=[]):
            segments, provider = self.recognize(fallback_local=True)
        self.assertEqual((segments, provider), ([(1.25, 4, "local")], "local"))

    def test_local_uses_language_and_one_model_for_all_chunks(self):
        with patch.object(app, "slice_with_overlap", return_value=self.chunks(2)):
            segments, provider = self.recognize(duration=1190, asr_provider="local", whisper_language="zh")
        self.assertEqual(provider, "local")
        self.assertEqual([s[0] for s in segments], [1.25, 591.25])
        self.load.assert_called_once()
        self.assertEqual(self.model.transcribe.call_args.kwargs["language"], "zh")
        self.model.close.assert_called_once_with()
        self.urlopen.assert_not_called()

    def test_ordinary_local_processing_errors_do_not_switch_providers(self):
        with patch.object(app, "slice_with_overlap", side_effect=RuntimeError("ffmpeg failed")):
            with self.assertRaisesRegex(RuntimeError, "ffmpeg failed"):
                self.recognize(fallback_local=True)
        self.load.assert_not_called()

    def test_cli_overrides_config_and_can_disable_recovery(self):
        config = {"fallback_local": True, "whisper_model": "tiny", "whisper_language": "zh"}
        self.assertTrue(app.build_settings(self.args, config).fallback_local)
        self.args.fallback_local = False
        self.args.whisper_language = "auto"
        settings = app.build_settings(self.args, config)
        self.assertFalse(settings.fallback_local)
        self.assertIsNone(settings.whisper_language)
        self.assertEqual(settings.whisper_model, "tiny")
        self.args.asr_provider = "local"
        self.args.fallback_local = True
        with self.assertRaisesRegex(ValueError, "bcut"):
            app.build_settings(self.args, config)

    def test_prepare_only_loads_model_and_preflight_never_downloads_it(self):
        with (
            patch.object(app, "load_config", return_value=({}, None)),
            patch.object(app, "whisper_model_class") as dependency,
            patch.object(app, "check_command", return_value=None),
            patch.object(sys, "argv", ["transcribe.py", "--asr-provider", "local", "--preflight-only"]),
        ):
            self.assertEqual(app.main(), 0)
            dependency.assert_called_once()
            self.load.assert_not_called()
            sys.argv = ["transcribe.py", "--prepare-local", "--whisper-model", "tiny"]
            self.assertEqual(app.main(), 0)
            self.load.assert_called_once_with("tiny")
            self.model.transcribe.assert_called_once_with(None)
            self.model.close.assert_called_once_with()
        self.urlopen.assert_not_called()

class ModelLoadingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.download = Mock()
        self.model_cls = Mock()
        self.runtime = Mock()
        self.runtime.get_cuda_device_count.return_value = 0
        deps = patch.dict(sys.modules, {
            "faster_whisper": SimpleNamespace(WhisperModel=self.model_cls),
            "faster_whisper.utils": SimpleNamespace(download_model=self.download),
            "ctranslate2": self.runtime,
        })
        deps.start()
        self.addCleanup(deps.stop)
        for file in ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt"):
            (self.root / file).touch()

    def test_explicit_model_is_local_even_if_incomplete(self):
        app.LocalWhisper(str(self.root))
        self.runtime.get_supported_compute_types.assert_not_called()
        self.model_cls.assert_called_once_with(
            str(self.root.resolve()), device="cpu", compute_type="int8", local_files_only=True
        )
        (self.root / "tokenizer.json").unlink()
        with self.assertRaisesRegex(RuntimeError, "tokenizer.json"):
            app.LocalWhisper(str(self.root))
        with self.assertRaisesRegex(RuntimeError, "找不到"):
            app.LocalWhisper(str(self.root / "missing"))
        self.download.assert_not_called()

    def test_device_probe_failure_uses_cpu(self):
        self.runtime.get_cuda_device_count.side_effect = RuntimeError("driver unavailable")
        app.LocalWhisper(str(self.root))
        self.assertEqual(self.model_cls.call_args.kwargs["device"], "cpu")

    def fake_gpu(self, types=("float16", "float32")):
        """Run the worker function inline so tests don't require CUDA, NumPy or a model."""
        self.runtime.get_cuda_device_count.return_value = 1
        self.runtime.get_supported_compute_types.return_value = set(types)
        self.addCleanup(app._cuda_model.cache_clear)
        executor = patch.object(app.concurrent.futures, "ProcessPoolExecutor")
        worker = executor.start().return_value
        self.addCleanup(executor.stop)

        def submit(fn, *args):
            future = Future()
            try:
                future.set_result(fn(*args))
            except Exception as exc:
                future.set_exception(exc)
            return future

        worker.submit.side_effect = submit
        return worker

    def test_cuda_uses_fp16_and_reuses_one_model(self):
        worker = self.fake_gpu()
        gpu = self.model_cls.return_value
        gpu.transcribe.side_effect = lambda *a, **kw: (
            iter([SimpleNamespace(start=1, end=2, text=" speech ")]), None
        )
        with closing(app.LocalWhisper(str(self.root))) as model:
            for name in ("first", "second"):
                self.assertEqual(model.transcribe(name, language="zh"), [(1, 2, "speech")])
                gpu.transcribe.assert_called_with(name, language="zh", vad_filter=True)
            self.assertEqual(model.device_label, "CUDA / float16")
        self.model_cls.assert_called_once_with(
            str(self.root.resolve()), device="cuda", compute_type="float16", local_files_only=True
        )
        worker.shutdown.assert_called_once()
        self.download.assert_not_called()

    def test_prepare_checks_inference_without_vad_even_on_older_gpu(self):
        self.fake_gpu(types=("float32",))
        numpy = Mock()
        segments = iter([SimpleNamespace(start=0, end=1, text="")])
        self.model_cls.return_value.transcribe.return_value = (segments, None)
        with patch.dict(sys.modules, {"numpy": numpy}), closing(app.LocalWhisper(str(self.root))) as model:
            model.transcribe(None)
        self.assertEqual(self.model_cls.call_args.kwargs["compute_type"], "auto")
        numpy.zeros.assert_called_once_with(16000, dtype=numpy.float32)
        self.model_cls.return_value.transcribe.assert_called_once_with(
            numpy.zeros.return_value, language="en", beam_size=1, vad_filter=False
        )
        self.assertEqual(list(segments), [])

    def test_cuda_load_failure_reuses_same_cached_path_on_cpu(self):
        self.fake_gpu()
        self.download.return_value = str(self.root)
        cpu = Mock()
        cpu.transcribe.return_value = (iter([]), None)
        self.model_cls.side_effect = [OSError("missing CUDA library"), cpu]
        with closing(app.LocalWhisper("small")) as model:
            self.assertEqual(model.transcribe("audio"), [])
            self.assertEqual(model.device_label, "CPU / int8")
        self.download.assert_called_once_with("small", local_files_only=True)
        self.assertEqual(self.model_cls.call_args_list, [
            call(str(self.root.resolve()), device="cuda", compute_type="float16", local_files_only=True),
            call(str(self.root.resolve()), device="cpu", compute_type="int8", local_files_only=True),
        ])

    def test_unsupported_cuda_compute_type_or_allocation_failure_uses_cpu(self):
        self.fake_gpu()
        for error in (ValueError("unsupported compute type"), MemoryError()):
            with self.subTest(error=error):
                cpu = Mock()
                cpu.transcribe.return_value = (iter([]), None)
                self.model_cls.side_effect = [error, cpu]
                with closing(app.LocalWhisper(str(self.root))) as model:
                    model.transcribe("audio")
                    self.assertEqual(model.device_label, "CPU / int8")

    def test_invalid_language_propagates_without_retrying_on_cpu(self):
        worker = self.fake_gpu()
        self.model_cls.return_value.transcribe.side_effect = ValueError("invalid language")
        with closing(app.LocalWhisper(str(self.root))) as model, self.assertRaisesRegex(ValueError, "language"):
            model.transcribe("audio", language="zz")
        self.model_cls.assert_called_once()
        worker.shutdown.assert_called_once()

    def test_cuda_failure_during_iteration_retries_only_unfinished_chunks(self):
        worker = self.fake_gpu()
        gpu, cpu = Mock(), Mock()
        self.model_cls.side_effect = [gpu, cpu]

        def partial():
            yield SimpleNamespace(start=1, end=2, text="discard me")
            raise RuntimeError("CUDA out of memory")

        gpu.transcribe.side_effect = [
            (iter([SimpleNamespace(start=1, end=2, text="GPU")]), None), (partial(), None)
        ]
        cpu.transcribe.side_effect = lambda *a, **kw: (
            iter([SimpleNamespace(start=1, end=2, text="CPU")]), None
        )
        args = argparse.Namespace(segment_seconds=None, output=None, keep_audio=None, audio_bitrate=None)
        settings = app.build_settings(args, {"fallback_local": True, "whisper_model": str(self.root)})
        chunks = [app.Chunk(self.root / str(i), i * 590, 600) for i in range(4)]
        with (
            patch.object(app, "slice_with_overlap", return_value=chunks),
            patch.object(app, "transcribe_with_bcut", side_effect=[
                [(1, 2, "cloud")], app.AsrRequestError("HTTP 412")
            ]) as cloud,
        ):
            rows, provider = app.transcribe_with_provider(settings, self.root / "episode", 2370, self.root)
        self.assertEqual(provider, "bcut+local")
        self.assertEqual(rows, [(1, 2, "cloud"), (591, 592, "GPU"), (1181, 1182, "CPU"), (1771, 1772, "CPU")])
        self.assertEqual(cloud.call_count, 2)
        self.assertEqual(gpu.transcribe.call_count, 2)
        self.assertEqual([c.args[0] for c in cpu.transcribe.call_args_list], [str(c.path) for c in chunks[2:]])
        worker.shutdown.assert_called_once()

    def test_native_worker_exit_retries_once_and_propagates_cpu_failure(self):
        worker = self.fake_gpu()
        worker.submit.side_effect = BrokenProcessPool("CUDA abort")
        self.model_cls.return_value.transcribe.side_effect = RuntimeError("CPU failed")
        with closing(app.LocalWhisper(str(self.root))) as model, self.assertRaisesRegex(RuntimeError, "CPU failed"):
            model.transcribe("audio")
        worker.shutdown.assert_called_once()
        self.model_cls.return_value.transcribe.assert_called_once()

    def test_named_model_reuses_cache(self):
        self.download.return_value = str(self.root)
        app.LocalWhisper("small")
        self.download.assert_called_once_with("small", local_files_only=True)

    def test_incomplete_vocabulary_is_detected_before_loading_model(self):
        (self.root / "vocabulary.txt").unlink()
        with self.assertRaisesRegex(RuntimeError, "vocabulary"):
            app.LocalWhisper(str(self.root))
        self.model_cls.assert_not_called()
        (self.root / "vocabulary.json").touch()
        app.LocalWhisper(str(self.root))
        self.model_cls.assert_called_once()

    def test_download_missing_or_interrupted_snapshot(self):
        for miss in (FileNotFoundError(), str(self.root / "partial")):
            with self.subTest(miss=miss):
                self.download.reset_mock()
                self.download.side_effect = [miss, str(self.root)]
                app.LocalWhisper("small")
                self.assertEqual(self.download.call_args_list, [call("small", local_files_only=True), call("small")])

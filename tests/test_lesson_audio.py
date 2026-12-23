import tempfile
import threading
import time
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from fuckclassroom.core.config import AppConfig
from fuckclassroom.plugins.transcription import engine, lesson_audio as audio
from fuckclassroom.plugins.transcription.engine import LocalTranscriptionService
from fuckclassroom.plugins.transcription.errors import LocalTranscriptionError


class LessonAudioTests(unittest.TestCase):
    def test_real_http_audio_and_truncation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            with wave.open(str(path / "input.wav"), "wb") as wav:
                wav.setparams((2, 2, 8000, 0, "NONE", ""))
                wav.writeframes(bytes(32000))
            handler = partial(SimpleHTTPRequestHandler, directory=folder)
            with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
                threading.Thread(target=server.serve_forever, daemon=True).start()
                url = f"http://127.0.0.1:{server.server_port}/input.wav"
                target = path / "output.wav"
                try:
                    audio._attempt(url, target, 1, lambda: None, print)
                    with wave.open(str(target)) as result:
                        self.assertEqual(result.getnframes(), 16000)
                        self.assertEqual(result.getnchannels(), 1)
                    with self.assertRaisesRegex(OSError, "长度不足"):
                        audio._attempt(url, target, 50, lambda: None, print)
                finally:
                    server.shutdown()

    def test_paused_decoder_stops_writing_and_resumes_same_stream(self):
        requests = []

        class SlowAudio(SimpleHTTPRequestHandler):
            def copyfile(self, source, outputfile):
                requests.append(self.path)
                while block := source.read(16384):
                    outputfile.write(block)
                    time.sleep(0.008)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with wave.open(str(root / "slow.wav"), "wb") as source:
                source.setparams((1, 2, 16000, 0, "NONE", ""))
                source.writeframes(bytes(6_400_000))
            target = root / "output.wav"
            handler = partial(SlowAudio, directory=folder)
            held, resume = threading.Event(), threading.Event()

            def check():
                if target.exists() and target.stat().st_size > 65536 and not resume.is_set():
                    held.set()
                    self.assertTrue(resume.wait(10))

            with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server, ThreadPoolExecutor(1) as pool:
                threading.Thread(target=server.serve_forever, daemon=True).start()
                url = f"http://127.0.0.1:{server.server_port}/slow.wav"
                try:
                    future = pool.submit(audio._attempt, url, target, 200, check, lambda _: None)
                    try:
                        self.assertTrue(held.wait(6))
                        time.sleep(1)
                        size = target.stat().st_size
                        time.sleep(1)
                        self.assertEqual(target.stat().st_size, size)
                        self.assertLess(size, 6_400_000)
                    finally:
                        resume.set()
                    future.result(timeout=12)
                    self.assertEqual(requests, ["/slow.wav"])
                    with wave.open(str(target)) as result:
                        self.assertEqual(result.getnframes(), 3_200_000)
                finally:
                    server.shutdown()

    def test_timeout_cleanup_and_retry_limit(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
            audio.subprocess, "Popen"
        ) as popen, patch.object(audio, "_IDLE", 0), patch.object(audio.time, "sleep"):
            child = popen.return_value.__enter__.return_value
            child.poll.return_value = None
            child.wait.side_effect = [audio.subprocess.TimeoutExpired("decoder", 3), 0] * 3
            path = Path(folder) / "partial.wav"
            path.write_bytes(b"incomplete")
            with self.assertRaisesRegex(LocalTranscriptionError, "超时"):
                audio.download("https://example.test/v", path, 10, lambda: None, lambda m: None)
            self.assertEqual(child.kill.call_count, 3)
            self.assertFalse(path.exists())

    def test_cached_model_load_does_not_query_network(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("config.json", "model.bin", "vocabulary.json", "tokenizer.json"):
                (root / name).touch()
            service = LocalTranscriptionService(AppConfig(data_dir=root))
            with patch("huggingface_hub.snapshot_download", return_value=folder) as fetch:
                self.assertEqual(service._ensure_model_files(), folder)
                self.assertEqual(fetch.call_count, 1)
                self.assertTrue(fetch.call_args.kwargs["local_files_only"])

    def test_cancel_releases_queue(self):
        with self.assertRaises(InterruptedError):
            with audio.download_turn(lambda: (_ for _ in ()).throw(InterruptedError())):
                self.fail()
        self.assertFalse(audio._turns)

    def test_cancel_on_slot_entry_releases_slot(self):
        def cancelled(*args):
            raise InterruptedError()

        with self.assertRaises(InterruptedError):
            with engine._transcription_slot(1, cancelled):
                self.fail()
        self.assertEqual(engine._ACTIVE_TRANSCRIPTIONS, 0)

    def test_retry_recovers_after_timeout(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
            audio, "_attempt", side_effect=[TimeoutError(), None]
        ) as attempt, patch.object(audio.time, "sleep"):
            audio.download("https://example.test/v", Path(folder) / "a.wav", 10,
                           lambda: None, lambda message: None)
            self.assertEqual(attempt.call_count, 2)

    def test_one_lookahead_during_inference(self):
        started, staged, resume = (threading.Event() for _ in range(3))
        calls = []

        def prepare(url, path, *args):
            calls.append(url)
            path.touch()
            if len(calls) == 2:
                staged.set()

        def infer(model, filename, *args):
            self.assertTrue(Path(filename).is_file())
            started.set()
            self.assertTrue(resume.wait(5))
            return ["ok"], 10

        with tempfile.TemporaryDirectory() as folder, patch.object(audio, "download", prepare):
            root = Path(folder)
            (root / "settings.json").write_text('{"asr_max_concurrent_tasks":1}')
            service = LocalTranscriptionService(AppConfig(data_dir=root))
            service._get_model = lambda progress: object()
            service._transcribe_with_model = infer
            service._export_transcript = lambda *args: None
            with ThreadPoolExecutor(3) as pool:
                jobs = []
                for i in range(3):
                    jobs.append(pool.submit(service.transcribe_url, f"https://example.test/{i}",
                                            root / f"{i}.txt", stage_audio=True))
                    if not i:
                        self.assertTrue(started.wait(5))
                self.assertTrue(staged.wait(5))
                self.assertEqual(len(calls), 2)
                resume.set()
                for job in jobs:
                    self.assertEqual(job.result().text, "ok")

    def test_download_turn_respects_max_concurrent(self):
        entered = threading.Barrier(2, timeout=3)
        release = threading.Event()
        third_entered = threading.Event()

        def hold_turn():
            with audio.download_turn(lambda: None, max_concurrent=2):
                entered.wait()
                self.assertTrue(release.wait(5))

        def third_turn():
            with audio.download_turn(lambda: None, max_concurrent=2):
                third_entered.set()

        with ThreadPoolExecutor(3) as pool:
            f1 = pool.submit(hold_turn)
            f2 = pool.submit(hold_turn)
            time.sleep(0.1)
            f3 = pool.submit(third_turn)
            try:
                self.assertFalse(third_entered.wait(0.25))
            finally:
                release.set()
            f1.result(timeout=5)
            f2.result(timeout=5)
            f3.result(timeout=5)
            self.assertTrue(third_entered.is_set())

import sys
import tempfile
import unittest
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fuckclassroom.core.tasks import TaskCancelledError
from fuckclassroom.plugins.ocr import engine
from fuckclassroom.plugins.processing.extraction import LessonExtractionService, _run_ocr_jobs
from fuckclassroom.plugins.processing.services import ProcessingTaskTracker, start_batch_extraction
from fuckclassroom.plugins.transcription import lesson_audio


class PipelineLifecycleTests(unittest.TestCase):
    def test_terminal_lesson_ignores_delayed_stage_snapshots(self):
        tracker = ProcessingTaskTracker()
        tracker.init_batch("task", [("course", "lesson", "title")])
        tracker.update_batch_item("task", 0, status="succeeded", progress=100, message="done")
        before = tracker.get_batch("task")
        for status in ("running", None):
            tracker.update_batch_item("task", 0, status=status, progress=40, asr_status="running")
            self.assertEqual(tracker.get_batch("task"), before)

    def test_crashing_stage_releases_paused_peer_and_log_lock(self):
        tracker = ProcessingTaskTracker()
        config = SimpleNamespace(batch_audio_prefetch_count=0)
        service = LessonExtractionService(config)
        manager = Mock()
        manager.start.return_value = SimpleNamespace(id="batch")
        services = {"extraction_service": service, "task_manager": manager, "processing_task_tracker": tracker}
        context = SimpleNamespace(config=config, services=SimpleNamespace(get=services.get, maybe=services.get))
        start_batch_extraction(context, [("course", "lesson", "label")], run_ocr=True)
        worker = manager.start.call_args.args[1]
        paused = tracker.controls["batch"]
        entered = Event()
        paused_peer = Event()
        errors = []

        def asr(*args, progress, **kwargs):
            entered.set()
            self.assertTrue(paused.wait(3))
            paused_peer.set()
            progress.raise_if_cancelled()

        def ocr(*args, **kwargs):
            self.assertTrue(entered.wait(3))
            paused.set()
            self.assertTrue(paused_peer.wait(3))
            raise RuntimeError("unexpected OCR failure")

        def run():
            try:
                worker(Mock(cancel_requested=False))
            except Exception as error:
                errors.append(error)

        service.extract_transcript_stage = asr
        service.extract_ppt_stage = ocr
        thread = Thread(target=run, daemon=True)
        thread.start()
        try:
            thread.join(6)
            self.assertFalse(thread.is_alive())
        finally:
            paused.clear()
            thread.join(3)
        self.assertEqual([str(error) for error in errors], ["unexpected OCR failure"])
        self.assertEqual(tracker.get_batch("batch")["items"][0]["status"], "failed")

    def test_ocr_cancellation_escapes_image_warning_handler(self):
        with self.assertRaises(TaskCancelledError):
            _run_ocr_jobs([(0, "page.png", b"image")], Mock(side_effect=TaskCancelledError()),
                          max_workers=1, progress=None, cancel_check=None)

    def test_cancelled_audio_removes_partial_without_retry(self):
        def interrupted(url, path, *args):
            path.write_bytes(b"partial")
            raise TaskCancelledError()

        with tempfile.TemporaryDirectory() as tmp, patch.object(
            lesson_audio, "_attempt", side_effect=interrupted
        ) as attempt:
            path = Path(tmp) / "partial.wav"
            with self.assertRaises(TaskCancelledError):
                lesson_audio.download("unused", path, 0, lambda: None, lambda _: None)
            self.assertFalse(path.exists())
            attempt.assert_called_once()

    def test_old_ocr_lease_cannot_return_after_config_round_trip(self):
        factory = Mock(side_effect=lambda **kw: object())
        module = SimpleNamespace(RapidOCR=factory)
        with patch.dict(sys.modules, {"rapidocr_onnxruntime": module}), patch.object(engine, "_RAPID_OCR_POOL", {}):
            original = engine._checkout_rapidocr(1, 1600)
            engine._checkout_rapidocr(2, 1600)
            current = engine._checkout_rapidocr(1, 1600)
            engine._checkin_rapidocr(*current)
            engine._checkin_rapidocr(*original)
            self.assertIs(engine._checkout_rapidocr(1, 1600)[2], current[2])
            self.assertEqual(factory.call_count, 3)

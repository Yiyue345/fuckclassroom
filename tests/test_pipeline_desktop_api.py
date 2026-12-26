from __future__ import annotations

import asyncio
import io
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from threading import Barrier, Event, Lock
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from fastapi.testclient import TestClient

from fuckclassroom.classroom import ClassroomClientError, Course, CourseDetail, Lesson, LessonResource, Term
from fuckclassroom.core.cache import JsonCache
from fuckclassroom.core.tasks import TaskCancelledError
from fuckclassroom.plugins.processing.extraction import ExtractionError
from fuckclassroom.core.config import AppConfig
from fuckclassroom.core.plugins import PluginRegistry
from fuckclassroom.plugins.ai_summary.client import AIClient
from fuckclassroom.plugins.ai_summary.errors import AIClientError
from fuckclassroom.plugins.ai_summary.plugin import build_plugin as ai_plugin
from fuckclassroom.plugins.ai_summary.routes import register_rpc as register_ai_rpc
from fuckclassroom.plugins.classroom.plugin import build_plugin as classroom_plugin
from fuckclassroom.plugins.core_ui.plugin import build_plugin as core_plugin
from fuckclassroom.plugins.ocr.plugin import build_plugin as ocr_plugin
from fuckclassroom.plugins.ocr.routes import register_rpc as register_ocr_rpc
from fuckclassroom.plugins.ocr.services import OcrService
from fuckclassroom.plugins.ocr.worker import handle_call as ocr_worker
from fuckclassroom.plugins.processing.desktop import register_rpc as register_processing_rpc
from fuckclassroom.plugins.processing.plugin import build_plugin as processing_plugin
from fuckclassroom.plugins.rpc import PluginRpcError, PluginRpcInvalidParams
from fuckclassroom.plugins.transcription.engine import LocalTranscriptionService
from fuckclassroom.plugins.transcription.environment import AsrRuntimeCapabilities
from fuckclassroom.plugins.transcription.errors import LocalTranscriptionError
from fuckclassroom.plugins.transcription.plugin import build_plugin as transcription_plugin
from fuckclassroom.plugins.transcription.routes import register_rpc as register_transcription_rpc
from fuckclassroom.web.app import create_app


PREFIX = "/api/v1/plugins"
LESSON = "/courses/course-1/lessons/lesson-1"
OUTPUT_URL = LESSON + "/outputs"
SECRET = "test-api-key-must-never-be-returned"


class PipelineDesktopApiTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = AppConfig(data_dir=root)
        self.enterContext(patch.dict(os.environ, {
            "FUCKCLASSROOM_AI_API_KEY": SECRET,
            "FUCKCLASSROOM_AI_BASE_URL": f"https://example.invalid/{SECRET}",
            "FUCKCLASSROOM_AI_MODEL": "test-ai",
            "FUCKCLASSROOM_OCR_ENGINE": "auto",
            "FUCKCLASSROOM_OCR_CACHE_ENABLED": "1",
            "FUCKCLASSROOM_ASR_MODEL": "small",
            "FUCKCLASSROOM_ASR_DEVICE": "cuda",
            "FUCKCLASSROOM_ASR_COMPUTE_TYPE": "float16",
        }))
        self.registry = PluginRegistry([
            core_plugin(), *(
                replace(build(), startup=None, shutdown=None)
                for build in (classroom_plugin, processing_plugin, transcription_plugin, ocr_plugin, ai_plugin)
            ),
        ])
        self.enterContext(patch("fuckclassroom.web.app.build_plugin_registry", return_value=self.registry))
        self.app = create_app(self.config, headless=True)
        self.client = self.enterContext(TestClient(self.app))
        self.rpc = self.app.state.plugin_rpc
        self.runtime = self.app.state.plugin_runtime
        self.services = self.runtime.services
        self.extraction = self.services.get("extraction_service")
        self.tasks = self.services.get("task_manager")
        self.transcription = self.services.get("transcription_service")
        self.auth_status = self.enterContext(patch.object(
            self.services.get("auth_service"),
            "get_session_status",
            return_value=Mock(is_logged_in=True),
        ))
        self.detail = CourseDetail(
            Course("course-1", "Course", "Teacher", "", "", "", ""),
            [Lesson("lesson-1", "Lesson", "", "", "", 120, "Teacher", [
                LessonResource("video", "录像", "https://example.invalid/lesson.mp4"),
            ])],
        )
        self.classroom = self.enterContext(patch.object(
            self.services.get("classroom_client"), "get_course_detail", return_value=self.detail,
        ))
        self.outputs = self.config.outputs_dir / "Course" / "Lesson"
        self.workers = []
        self.enterContext(patch.object(self.tasks, "start", side_effect=self.capture_task))

    def capture_task(self, title, worker, **kwargs):
        self.workers.append(worker)
        return self.tasks.create_external(title, **kwargs)

    def api(self, method, plugin, path, code=200, **kwargs):
        response = self.client.request(method, f"{PREFIX}/{plugin}{path}", **kwargs)
        self.assertEqual(response.status_code, code, response.text)
        self.assertNotIn(SECRET, response.text)
        return response.json()

    def call(self, method, params=None):
        return asyncio.run(self.rpc.call(
            plugin_id=method.split(".", 1)[0], permissions=(method,), method=method, params=params,
        ))

    def lesson_params(self, **extra):
        return {"course_id": "course-1", "lesson_id": "lesson-1", **extra}

    def output(self, name, text):
        self.outputs.mkdir(parents=True, exist_ok=True)
        output = self.outputs / name
        output.write_text(text, encoding="utf-8")
        return output

    def test_recording_release_unblocks_lesson_with_placeholder(self):
        resources = self.detail.lessons[0].resources
        video = resources.pop()
        resources.append(LessonResource("video", "录像"))
        self.api("POST", "processing", LESSON + "/extract", 409)
        self.api("POST", "processing", "/batch/extract", 409, json={"items": [self.lesson_params()]})
        self.assertEqual(self.client.post(LESSON + "/extract").status_code, 409)
        self.assertFalse(self.workers)
        with self.assertRaises(ExtractionError):
            self.extraction.extract_lesson("course-1", "lesson-1")
        self.assertFalse(self.outputs.exists())
        self.assertFalse(self.api("GET", "processing", OUTPUT_URL)["has_video"])
        self.output("combined.md", "旧输出")
        auth = self.services.get("auth_service")
        with patch.object(auth, "get_session_status", return_value=Mock(is_logged_in=True)):
            def lesson():
                return self.api("GET", "processing", "/courses/course-1/lessons")["lessons"][0]

            for marker in ("", "（无内容）", "（本课次暂无可用的可信转写）"):
                self.output("transcript.md", f"# 语音转写\n\n{marker}")
                self.assertFalse(lesson()["has_transcript"])
            with patch("fuckclassroom.plugins.classroom.desktop.ClassroomDesktopService._course_detail",
                       return_value=self.detail):
                self.assertFalse(self.api("GET", "classroom", "/courses/course-1")["lessons"][0]["transcribed"])
            resources.append(video)
            self.assertTrue(lesson()["has_video"])
            self.assertFalse(lesson()["has_transcript"])
            self.api("POST", "processing", LESSON + "/extract")
            with patch.object(self.transcription, "transcribe_url", return_value=Mock(text="课堂正文")):
                self.workers[-1](Mock())
            self.assertTrue(lesson()["has_transcript"])
            with patch("fuckclassroom.plugins.classroom.desktop.ClassroomDesktopService._course_detail",
                       return_value=self.detail):
                self.assertTrue(self.api("GET", "classroom", "/courses/course-1")["lessons"][0]["transcribed"])

    def test_empty_speech_result_does_not_replace_existing_transcript(self):
        path = self.output("transcript.md", "已有正文")
        with patch.object(self.transcription, "transcribe_url", return_value=Mock(text="  ")):
            with self.assertRaisesRegex(ExtractionError, "未识别到语音"):
                self.extraction.extract_lesson("course-1", "lesson-1")
        self.assertEqual(path.read_text(encoding="utf-8"), "已有正文")

    def test_processing_extract_and_outputs_use_the_existing_pipeline(self):
        self.assertEqual(self.api("GET", "processing", OUTPUT_URL)["outputs"], {})
        payload = self.api("POST", "processing", LESSON + "/extract", json={"run_ocr": False})
        self.assertTrue(payload["ok"])
        self.assertIn("id", payload["task"])
        self.assertEqual(payload["task"]["title"], "提取文字 · Course · Lesson")
        with patch.object(self.transcription, "transcribe_url", return_value=Mock(text="课堂正文")):
            self.assertEqual(self.workers[-1](Mock()), OUTPUT_URL)
        self.output("local_transcript.txt", "Plain transcript")
        self.output("summary.md", "# Summary")
        result = self.api("GET", "processing", OUTPUT_URL)
        self.assertEqual(result["course_title"], "Course")
        self.assertEqual(result["lesson_id"], "lesson-1")
        outputs = result["outputs"]
        self.assertIn("课堂正文", outputs["transcript.md"]["markdown"])
        self.assertIn("OCR", outputs["ppt_ocr.md"]["markdown"])
        self.assertIn("Course", outputs["combined.md"]["markdown"])
        self.assertEqual(outputs["summary.md"]["markdown"], "# Summary")
        self.assertEqual(outputs["local_transcript.txt"]["text"], "Plain transcript")
        self.assertEqual(outputs["transcript.md"]["relative_path"], "Course/Lesson/transcript.md")
        self.assertEqual(outputs["transcript.md"]["root"], "outputs")
        self.assertTrue(outputs["transcript.md"]["modified_at"].endswith("+00:00"))
        self.assertGreater(outputs["transcript.md"]["size_bytes"], 0)
        self.assertEqual(result, self.call("processing.get_outputs", self.lesson_params()))
        legacy = self.client.get(OUTPUT_URL)
        self.assertEqual(legacy.status_code, 200)
        self.assertEqual(legacy.template.name, "processing/lesson_outputs.html")

    def test_processing_validation_ocr_selection_and_rpc(self):
        self.api("POST", "processing", LESSON + "/extract", 400, json={"run_ocr": "false"})
        self.api("GET", "processing", OUTPUT_URL.replace("lesson-1", "missing"), 404)
        self.api("POST", "processing", LESSON.replace("lesson-1", "missing") + "/extract", 404)
        with patch.object(self.registry, "is_enabled", return_value=False):
            self.api("POST", "processing", LESSON + "/extract", 409, json={"run_ocr": True})
        with patch.object(self.extraction, "extract_lesson") as extract:
            progress = Mock()
            self.assertTrue(self.call("processing.extract_lesson", self.lesson_params(run_ocr=True))["ok"])
            self.workers[-1](progress)
            self.assertTrue(extract.call_args.kwargs["run_ocr"])
            legacy = self.client.post(LESSON + "/extract", follow_redirects=False)
            self.assertEqual(legacy.status_code, 303)
            self.assertTrue(legacy.headers["location"].startswith("/tasks/"))
        with self.assertRaises(PluginRpcInvalidParams):
            self.call("processing.get_outputs", self.lesson_params(course_id="../x"))
        self.classroom.side_effect = ClassroomClientError("provider offline")
        self.api("GET", "processing", OUTPUT_URL, 502)
        self.classroom.side_effect = ClassroomClientError("尚未保存登录会话，请先登录")
        self.api("GET", "processing", OUTPUT_URL, 409)

    def test_start_paused_and_cancel_never_starts_download(self):
        response = self.api("POST", "processing", "/batch/extract", json={
            "items": [self.lesson_params()], "start_paused": True,
        })
        self.assertTrue(response["task"]["paused"])
        task_id = response["task"]["id"]
        self.assertTrue(self.api("GET", "processing", "/batch/active")["task"]["paused"])
        started, cancel = Event(), Event()

        def check():
            started.set()
            if cancel.is_set():
                raise TaskCancelledError("cancelled")

        with patch.object(self.extraction, "extract_lesson") as extract, ThreadPoolExecutor(1) as pool:
            pending = pool.submit(self.workers[-1], Mock(raise_if_cancelled=check))
            try:
                self.assertTrue(started.wait(2))
                self.assertFalse(pending.done())
            finally:
                cancel.set()
            with self.assertRaises(TaskCancelledError):
                pending.result(timeout=2)
            extract.assert_not_called()
        self.assertEqual(self.api("GET", "processing", f"/tasks/{task_id}")["batch"]["items"][0]["status"], "cancelled")

    def test_pause_blocks_worker_ack_and_next_lesson_download(self):
        self.detail.lessons.append(replace(self.detail.lessons[0], id="lesson-2", title="Second"))
        response = self.api("POST", "processing", "/batch/extract", json={
            "items": [self.lesson_params(), self.lesson_params(lesson_id="lesson-2")],
            "run_ocr": False,
        })
        route = f"/tasks/{response['task']['id']}/pause?paused="
        ready, paused = Event(), Event()
        ack, read = Event(), Event()

        def download(url, path, duration, check, report):
            ready.set()
            self.assertTrue(paused.wait(5))
            check()
            read.set()
            path.write_bytes(b"audio")

        def transcribe(source, cache, progress, **kwargs):
            progress(4, "准备模型")
            self.assertTrue(paused.wait(5))
            self.assertFalse(progress.cancel_requested)
            ack.set()
            return Mock(text="正文")

        with patch.object(self.transcription, "prefetch_audio", side_effect=download), \
             patch.object(self.transcription, "transcribe_url", side_effect=transcribe), \
             ThreadPoolExecutor(1) as pool:
            job = pool.submit(self.workers[-1], Mock(cancel_requested=False))
            try:
                self.assertTrue(ready.wait(3))
                self.api("POST", "processing", route + "true")
                paused.set()
                self.assertFalse(read.wait(0.3))
                self.assertFalse(ack.is_set())
            finally:
                paused.set()
                self.api("POST", "processing", route + "false")
            job.result(timeout=5)
            self.assertTrue(read.is_set() and ack.is_set())

    def test_batch_prefetch_is_consumed_once_and_pause_resumes(self):
        second = replace(self.detail.lessons[0], id="lesson-2", title="Second")
        self.detail.lessons.append(second)
        task_id = self.api("POST", "processing", "/batch/extract", json={
            "items": [self.lesson_params(), self.lesson_params(lesson_id=second.id)],
            "run_ocr": False,
        })["task"]["id"]
        route = f"/tasks/{task_id}/pause?paused="
        self.assertTrue(self.api("POST", "processing", route + "true")["task"]["paused"])
        downloaded = Event()
        sources = []

        def download(url, path, duration, check, report):
            check()
            path.write_bytes(b"audio")
            downloaded.set()

        def transcribe(source, cache, progress, **kwargs):
            sources.append(source)
            progress(4, "准备模型")
            progress(5, "转写")
            self.assertTrue(downloaded.wait(3))
            if not str(source).startswith("http"):
                self.assertEqual(Path(source).read_bytes(), b"audio")
            return Mock(text="课堂正文")

        with patch.object(self.transcription, "prefetch_audio", side_effect=download) as prefetch, \
             patch.object(self.transcription, "transcribe_url", side_effect=transcribe), \
             ThreadPoolExecutor(1) as pool:
            pending = pool.submit(self.workers[-1], Mock(cancel_requested=False))
            try:
                self.assertFalse(downloaded.wait(0.2))
                self.assertFalse(sources)
            finally:
                self.api("POST", "processing", route + "false")
            pending.result(timeout=6)
            prefetch.assert_called_once()
        self.assertEqual(len(sources), 2)
        self.assertFalse(Path(sources[1]).exists())

    def test_processing_courses_lessons_and_batch_extract(self):
        auth = self.services.get("auth_service")
        with patch.object(auth, "get_session_status", return_value=Mock(is_logged_in=False)):
            signed_out = self.api("GET", "processing", "/courses")
            self.assertFalse(signed_out["logged_in"])
            self.assertEqual(signed_out["courses"], [])
            self.api("GET", "processing", "/courses/course-1/lessons", 409)

        term = Term("term-1", "2026 秋季", "2026", "秋", "2026-09-01", "2027-01-20", True)
        snapshot = Mock(terms=[term], current_term_id="term-1")
        lesson_two = Lesson(
            "lesson-2", "Lesson 2", "录播已生成", "2026-09-02 10:00", "", 2400, "Teacher",
            [LessonResource("video", "录像", "https://example.invalid/v.mp4", True)],
        )
        detail = CourseDetail(
            Course("course-1", "Course", "Teacher", "", "", "", "", lesson_count=2),
            [self.detail.lessons[0], lesson_two],
        )
        self.output("transcript.md", "# T")
        self.output("summary.md", "# S")

        with (
            patch.object(auth, "get_session_status", return_value=Mock(is_logged_in=True)),
            patch.object(self.services.get("semester_sync"), "sync", return_value=snapshot),
            patch.object(self.services.get("classroom_client"), "list_courses", return_value=[detail.course]),
            patch.object(self.services.get("classroom_client"), "get_course_detail", return_value=detail),
        ):
            courses_resp = self.api("GET", "processing", "/courses")
            self.assertTrue(courses_resp["logged_in"])
            self.assertEqual(courses_resp["selected_term_id"], "term-1")
            self.assertEqual(courses_resp["courses"][0]["id"], "course-1")

            all_resp = self.api("GET", "processing", "/courses?term_id=__all__")
            self.assertEqual(all_resp["selected_term_id"], "__all__")

            lessons_resp = self.api("GET", "processing", "/courses/course-1/lessons")
            self.assertEqual(lessons_resp["course_title"], "Course")
            self.assertEqual(len(lessons_resp["lessons"]), 2)
            self.assertTrue(lessons_resp["lessons"][0]["has_outputs"])
            self.assertTrue(lessons_resp["lessons"][0]["has_summary"])
            self.assertFalse(lessons_resp["lessons"][1]["has_outputs"])
            self.assertTrue(lessons_resp["lessons"][1]["has_video"])

            # Empty / invalid batch payloads
            self.api("POST", "processing", "/batch/extract", 400, json={"items": []})
            self.api("POST", "processing", "/batch/extract", 404, json={
                "items": [{"course_id": "course-1", "lesson_id": "missing"}],
            })

            # Deduplicated batch extract + partial failure resilience
            batch = self.api("POST", "processing", "/batch/extract", json={
                "items": [
                    {"course_id": "course-1", "lesson_id": "lesson-1"},
                    {"course_id": "course-1", "lesson_id": "lesson-1"},
                    {"course_id": "course-1", "lesson_id": "lesson-2"},
                ],
                "run_ocr": False,
            })
            self.assertTrue(batch["ok"])
            self.assertEqual(batch["count"], 2)
            self.assertEqual(len(batch["items"]), 2)
            task_id = batch["task"]["id"]

            # Task lookup scoped strictly to processing-owned tasks + includes per-lesson batch state
            fetched = self.api("GET", "processing", f"/tasks/{task_id}")
            self.assertEqual(fetched["task"]["id"], task_id)
            self.assertEqual(fetched["task"]["title"], "批量提取文字 · Course · Lesson、Course · Lesson 2")
            self.assertEqual(fetched["batch"]["total"], 2)
            self.assertEqual([item["status"] for item in fetched["batch"]["items"]], ["queued", "queued"])
            active = self.api("GET", "processing", "/batch/active")
            self.assertEqual(active["task"]["id"], task_id)
            self.assertEqual(active["batch"]["total"], 2)
            other_task = self.tasks.create_external("unrelated")
            self.api("GET", "processing", f"/tasks/{other_task.id}", 404)

            progress = Mock()
            with patch.object(self.extraction, "extract_lesson", side_effect=[None, ExtractionError("no media")]) as mock_ex:
                result_url = self.workers[-1](progress)
                self.assertEqual(mock_ex.call_count, 2)
                self.assertEqual(result_url, OUTPUT_URL)
                self.assertIn("成功 1，失败 1", progress.call_args_list[-1].args[1])

            after = self.api("GET", "processing", f"/tasks/{task_id}")["batch"]
            self.assertEqual((after["succeeded"], after["failed"], after["completed"]), (1, 1, 2))
            self.assertEqual([item["status"] for item in after["items"]], ["succeeded", "failed"])
            self.assertEqual(after["items"][1]["error"], "no media")

            # Cancellation stops batch immediately
            rpc_batch = self.call("processing.batch_extract", {
                "items": [
                    {"course_id": "course-1", "lesson_id": "lesson-1"},
                    {"course_id": "course-1", "lesson_id": "lesson-2"},
                ],
                "run_ocr": False,
            })
            self.assertEqual(rpc_batch["count"], 2)
            cancel_progress = Mock()
            cancel_progress.raise_if_cancelled.side_effect = [None, TaskCancelledError("cancelled")]
            with patch.object(self.extraction, "extract_lesson") as mock_ex:
                with self.assertRaises(TaskCancelledError):
                    self.workers[-1](cancel_progress)
                self.assertEqual(mock_ex.call_count, 0)

    def test_asr_status_download_delete_and_rpc(self):
        runtime = AsrRuntimeCapabilities(
            ("int8",), ("float16",), True, "", 1, "cuda", "test-version",
        )
        with (
            patch("fuckclassroom.plugins.transcription.environment.detect_asr_runtime", return_value=runtime),
            patch.object(self.transcription, "model_statuses", return_value=[
                {"model": "small", "installed": True, "size_bytes": 123},
            ]),
            patch.object(self.transcription, "download_model") as download,
            patch.object(self.transcription, "delete_model", return_value={"deleted": True, "model": "small"}) as delete,
        ):
            status = self.api("GET", "transcription", "/status")
            self.assertTrue(status["cpu_available"])
            self.assertTrue(status["cuda_available"])
            self.assertEqual((status["model"], status["device"], status["compute_type"]), ("small", "cuda", "float16"))
            self.assertEqual(status["installed_models"], ["small"])
            self.assertEqual(status, self.call("transcription.status"))
            task = self.api("POST", "transcription", "/models/download")["task"]
            progress = Mock()
            self.assertEqual(self.workers[-1](progress), "/settings#transcription")
            download.assert_called_once_with("small", progress=progress)
            active = self.api("GET", "transcription", "/status")["active_download_tasks"]
            self.assertEqual(active[0]["id"], task["id"])
            self.assertTrue(self.call("transcription.download_model", {"model": "small"})["ok"])
            self.assertTrue(self.api("DELETE", "transcription", "/models/small")["deleted"])
            delete.assert_called_once_with("small")
            delete.return_value = {"deleted": False}
            self.api("DELETE", "transcription", "/models/small", 404)
            delete.side_effect = LocalTranscriptionError("正在转写")
            self.api("DELETE", "transcription", "/models/small", 409)
            for operation in ("download", "delete"):
                legacy = self.client.post(f"/settings/transcription/models/small/{operation}", follow_redirects=False)
                self.assertEqual(legacy.status_code, 303)
        for name in ("unknown", "%2e%2e%2Fsmall", "D%3A%5Csmall"):
            self.api("DELETE", "transcription", f"/models/{name}", 400)
        self.api("POST", "transcription", "/models/download", 400, json={"model": "../small"})
        self.api("POST", "transcription", "/models/download", 400, json={"model": 123})
        with self.assertRaises(PluginRpcInvalidParams):
            self.call("transcription.download_model", {"model": "../small"})

    def test_asr_cache_delete_rejects_redirected_lock_directory(self):
        root = self.config.asr_models_dir
        root.mkdir(parents=True)
        outside = self.config.data_dir / "outside"
        model_dir = outside / "models--test--small"
        model_dir.mkdir(parents=True)
        sentinel = model_dir / "keep.txt"
        sentinel.write_text("keep", encoding="utf-8")
        resolve = type(root).resolve
        locks = root / ".locks"

        def redirect(path, *args, **kwargs):
            if path.is_relative_to(locks):
                return outside / path.relative_to(locks)
            return resolve(path, *args, **kwargs)

        with (
            patch.object(type(root), "resolve", redirect),
            patch.object(LocalTranscriptionService, "_model_repo_id", return_value="test/small"),
        ):
            with self.assertRaises(LocalTranscriptionError):
                LocalTranscriptionService(self.config).delete_model("small")
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")

    def test_ocr_status_and_cache_clear_use_worker_and_preserve_other_files(self):
        local = OcrService(self.config, ai_ocr=Mock(), ai_available=lambda: True)
        cache = local._rapidocr_cache_path(b"slide")
        cache.parent.mkdir(parents=True)
        cache.write_bytes(b"abc")
        temporary = cache.with_suffix(".tmp")
        temporary.write_text("uncommitted", encoding="utf-8")
        unrelated = self.config.cache_dir / "keep.txt"
        unrelated.write_text("keep", encoding="utf-8")
        host = self.services.get("ocr_process_host")
        with (
            patch("fuckclassroom.plugins.ocr.worker._get_service", return_value=local),
            patch.object(host, "call_sync", side_effect=lambda method, params, **_: ocr_worker(method, params, None, None)),
            patch.object(local, "_can_use_rapidocr", return_value=True),
            patch("fuckclassroom.plugins.ocr.services.shutil.which", return_value="tesseract"),
        ):
            status = self.api("GET", "ocr", "/status")
            self.assertEqual(status, self.call("ocr.status"))
            self.assertTrue(status["rapidocr_available"])
            self.assertTrue(status["tesseract_available"])
            self.assertTrue(status["ai_available"])
            self.assertEqual(status["cache"], {"enabled": True, "entries": 1, "size_bytes": 3})
            self.assertEqual(self.api("POST", "ocr", "/cache/clear"), {"ok": True, "deleted": 1})
            self.assertEqual(self.api("GET", "ocr", "/status")["cache"]["entries"], 0)
            self.assertEqual(self.api("POST", "ocr", "/cache/clear")["deleted"], 0)
        self.assertFalse(cache.exists())
        self.assertTrue(temporary.exists())
        self.assertTrue(unrelated.exists())
        with self.assertRaises(PluginRpcInvalidParams):
            self.call("ocr.status", {"path": str(unrelated)})

    def test_ai_configuration_summary_task_and_summary_read(self):
        status = self.api("GET", "ai_summary", "/status")
        self.assertEqual(status, {
            "configured": True, "api_key_configured": True, "endpoint_configured": True, "model_configured": True,
        })
        self.api("GET", "ai_summary", LESSON + "/summary", 404)
        self.api("POST", "ai_summary", LESSON + "/summarize", 409)
        self.output("combined.md", "Lecture text")
        with patch.dict(os.environ, {"FUCKCLASSROOM_AI_API_KEY": ""}):
            self.assertFalse(self.api("GET", "ai_summary", "/status")["api_key_configured"])
            self.api("POST", "ai_summary", LESSON + "/summarize", 409)
        ai = self.services.get("ai_summary_service")
        with patch.object(ai, "summarize_course_text", return_value="Class notes") as summarize:
            task = self.api("POST", "ai_summary", LESSON + "/summarize")
            self.assertTrue(task["ok"])
            self.assertEqual(self.workers[-1](Mock()), OUTPUT_URL)
            summarize.assert_called_once_with("Lecture text")
            self.assertTrue(self.call("ai_summary.summarize_lesson", self.lesson_params())["ok"])
        result = self.api("GET", "ai_summary", LESSON + "/summary")
        self.assertEqual(result["lesson_id"], "lesson-1")
        self.assertIn("Class notes", result["markdown"])
        self.assertEqual(result["relative_path"], "Course/Lesson/summary.md")
        self.output("summary.md", f"Previous provider response {SECRET}")
        self.assertIn("[已隐藏]", self.api("GET", "ai_summary", LESSON + "/summary")["markdown"])
        self.api("GET", "ai_summary", LESSON.replace("lesson-1", "missing") + "/summary", 404)
        self.api("POST", "ai_summary", LESSON.replace("lesson-1", "bad%3Aid") + "/summarize", 400)
        legacy = self.client.post(LESSON + "/summarize", follow_redirects=False)
        self.assertEqual(legacy.status_code, 303)
        self.classroom.side_effect = ClassroomClientError("provider offline")
        self.api("POST", "ai_summary", LESSON + "/summarize", 502)
        with self.assertRaises(PluginRpcError):
            self.call("ai_summary.summarize_lesson", self.lesson_params())

    def test_summary_redacts_initial_snapshot_and_nested_poll_logs(self):
        self.output("combined.md", "test")
        snapshot = {"id": "placeholder", "error": SECRET, "message": SECRET,
                    "detail_message": SECRET, "logs": [{"message": "trace " + SECRET}]}
        original = self.tasks.as_dict

        def failed(task_id):
            return {**original(task_id), **snapshot, "id": task_id}

        with patch.object(self.tasks, "as_dict", side_effect=failed):
            started = self.api("POST", "ai_summary", LESSON + "/summarize")["task"]
            polled = self.api("GET", "ai_summary", "/tasks/" + started["id"])["task"]
        for task in (started, polled):
            self.assertEqual(task["detail_message"], "[已隐藏]")
            self.assertEqual(task["logs"][0]["message"], "trace [已隐藏]")
        self.assertEqual(snapshot["logs"][0]["message"], "trace " + SECRET)

    def test_identical_merge_keeps_summary_and_source_version(self):
        transcript = self.output("transcript.md", "lecture")
        with patch.dict(os.environ, {"FUCKCLASSROOM_AUTO_SUMMARIZE_AFTER_EXTRACT": "0"}):
            result = self.extraction.finalize_lesson_outputs("course-1", "lesson-1")
        summary = self.output("summary.md", "previous")
        before = result.combined_path.stat().st_mtime_ns
        ai = self.services.get("ai_summary_service")
        with patch.dict(os.environ, {"FUCKCLASSROOM_AUTO_SUMMARIZE_AFTER_EXTRACT": "1"}), patch.object(
            ai, "summarize_course_text"
        ) as summarize:
            self.extraction.finalize_lesson_outputs("course-1", "lesson-1")
            summarize.assert_not_called()
        self.assertEqual(summary.read_text(), "previous")
        self.assertEqual(before, result.combined_path.stat().st_mtime_ns)
        transcript.write_text("updated", encoding="utf-8")
        with patch.dict(os.environ, {"FUCKCLASSROOM_AUTO_SUMMARIZE_AFTER_EXTRACT": "0"}):
            self.extraction.finalize_lesson_outputs("course-1", "lesson-1")
        self.assertFalse(summary.exists())

    def test_new_extraction_supersedes_an_in_flight_summary(self):
        combined = self.output("combined.md", "Older lecture text")
        entered = Event()
        release = Event()

        def summarize(text):
            if text == "Older lecture text":
                entered.set()
                if not release.wait(10):
                    raise AssertionError("Timed out waiting for newer extraction")
                return "Stale summary"
            return "Current summary"

        ai = self.services.get("ai_summary_service")
        with patch.object(ai, "summarize_course_text", side_effect=summarize), ThreadPoolExecutor(1) as pool:
            self.api("POST", "ai_summary", LESSON + "/summarize")
            old_summary = pool.submit(self.workers[-1], Mock())
            try:
                self.assertTrue(entered.wait(5))
                self.api("POST", "processing", LESSON + "/extract", json={"run_ocr": False})
                with patch.object(self.transcription, "transcribe_url", return_value=Mock(text="新课堂正文")):
                    self.assertEqual(self.workers[-1](Mock()), OUTPUT_URL)
                self.assertNotEqual(combined.read_text(encoding="utf-8"), "Older lecture text")
                self.api("POST", "ai_summary", LESSON + "/summarize")
                self.assertEqual(self.workers[-1](Mock()), OUTPUT_URL)
            finally:
                release.set()
            with self.assertRaisesRegex(RuntimeError, "合并文本已更新"):
                old_summary.result(timeout=5)

        self.assertEqual(
            self.api("GET", "ai_summary", LESSON + "/summary")["markdown"],
            "# AI 课程总结\n\nCurrent summary\n",
        )

    def test_ai_provider_echoes_are_redacted_before_entering_task_logs_or_outputs(self):
        error = HTTPError(
            self.config.ai_base_url, 400, "error", None, io.BytesIO(f"upstream echoed {SECRET}".encode()),
        )
        client = AIClient(self.config)
        with patch("fuckclassroom.plugins.ai_summary.client.urlopen", side_effect=error):
            with self.assertRaises(AIClientError) as raised:
                client.summarize_course_text("Lecture text")
        self.assertNotIn(SECRET, str(raised.exception))
        self.assertIn("[已隐藏]", str(raised.exception))
        response = Mock()
        response.read.return_value = (
            '{"choices":[{"message":{"content":"echo ' + SECRET + '"}}]}'
        ).encode()
        manager = Mock()
        manager.__enter__ = Mock(return_value=response)
        manager.__exit__ = Mock(return_value=False)
        with patch("fuckclassroom.plugins.ai_summary.client.urlopen", return_value=manager):
            self.assertEqual(client.summarize_course_text("Lecture text"), "echo [已隐藏]")

    def test_rpc_registration_is_idempotent_and_repeated_in_a_fresh_app(self):
        registrations = {
            "processing": register_processing_rpc, "transcription": register_transcription_rpc,
            "ocr": register_ocr_rpc, "ai_summary": register_ai_rpc,
        }
        methods = {
            "processing.extract_lesson", "processing.get_outputs", "transcription.status",
            "transcription.download_model", "ocr.status", "ai_summary.summarize_lesson",
        }
        for plugin, register in registrations.items():
            register(self.runtime._context(plugin))
        self.assertTrue(methods.issubset(self.rpc.methods))
        fresh = create_app(self.config, headless=True).state.plugin_rpc
        self.assertIsNot(fresh, self.rpc)
        self.assertTrue(methods.issubset(fresh.methods))

    def test_parallel_batch_runs_lesson2_asr_concurrently_with_lesson1_ocr(self):
        l1 = Lesson(
            "lesson-1", "Lesson 1", "", "", "", 120, "Teacher",
            [
                LessonResource("video", "录像", "https://example.invalid/l1.mp4"),
                LessonResource("ppt", "课件", "https://example.invalid/l1.pptx"),
            ],
        )
        l2 = Lesson(
            "lesson-2", "Lesson 2", "", "", "", 120, "Teacher",
            [
                LessonResource("video", "录像", "https://example.invalid/l2.mp4"),
                LessonResource("ppt", "课件", "https://example.invalid/l2.pptx"),
            ],
        )
        self.detail.lessons[:] = [l1, l2]

        # Barrier requires lesson-1 OCR AND lesson-2 ASR to be running simultaneously.
        overlap_barrier = Barrier(2, timeout=5)
        l1_ocr_reached = Event()
        l2_asr_reached = Event()

        def fake_transcribe(source, cache, progress, **kwargs):
            progress(4, "模型就绪")
            if "Lesson 2" in str(cache):
                l2_asr_reached.set()
                overlap_barrier.wait()
            progress(100, "转写完成")
            return Mock(text=f"转写内容 {cache.parent.name}")

        def fake_download_export(cid, lid, kind, work_dir):
            ppt = work_dir / f"{lid}.pptx"
            ppt.parent.mkdir(parents=True, exist_ok=True)
            ppt.write_bytes(b"fake")
            return ppt, True

        def fake_extract_pptx(path, *args, **kwargs):
            if path.stem == "lesson-1":
                l1_ocr_reached.set()
                overlap_barrier.wait()
            return f"课件内容 {path.stem}", []

        with (
            patch.dict(os.environ, {
                "FUCKCLASSROOM_ASR_MAX_CONCURRENT_TASKS": "2",
                "FUCKCLASSROOM_OCR_MAX_CONCURRENT_TASKS": "2",
                "FUCKCLASSROOM_BATCH_AUDIO_PREFETCH_COUNT": "0",
                "FUCKCLASSROOM_AUTO_SUMMARIZE_AFTER_EXTRACT": "0",
            }),
            patch.object(self.transcription, "transcribe_url", side_effect=fake_transcribe),
            patch.object(self.extraction, "_download_export", side_effect=fake_download_export),
            patch("fuckclassroom.plugins.processing.extraction.extract_pptx_text", side_effect=fake_extract_pptx),
        ):
            batch = self.api("POST", "processing", "/batch/extract", json={
                "items": [
                    self.lesson_params(lesson_id="lesson-1"),
                    self.lesson_params(lesson_id="lesson-2"),
                ],
                "run_ocr": True,
            })
            task_id = batch["task"]["id"]
            self.workers[-1](Mock(cancel_requested=False))

        self.assertTrue(l1_ocr_reached.is_set())
        self.assertTrue(l2_asr_reached.is_set())
        snap = self.api("GET", "processing", f"/tasks/{task_id}")["batch"]
        self.assertEqual((snap["succeeded"], snap["failed"], snap["completed"]), (2, 0, 2))
        self.assertEqual([item["asr_status"] for item in snap["items"]], ["succeeded", "succeeded"])
        self.assertEqual([item["ocr_status"] for item in snap["items"]], ["succeeded", "succeeded"])

    def test_batch_prefetch_zero_disables_prefetch_and_bounded_buffer_limits_wavs(self):
        # 1) batch_audio_prefetch_count = 0 must never call prefetch_audio.
        lessons = [
            Lesson(f"lesson-{i}", f"Lesson {i}", "", "", "", 120, "Teacher", [
                LessonResource("video", "录像", f"https://example.invalid/l{i}.mp4"),
            ])
            for i in range(1, 5)
        ]
        self.detail.lessons[:] = lessons
        with (
            patch.dict(os.environ, {
                "FUCKCLASSROOM_BATCH_AUDIO_PREFETCH_COUNT": "0",
                "FUCKCLASSROOM_ASR_MAX_CONCURRENT_TASKS": "2",
                "FUCKCLASSROOM_AUTO_SUMMARIZE_AFTER_EXTRACT": "0",
            }),
            patch.object(self.transcription, "prefetch_audio") as prefetch_zero,
            patch.object(self.transcription, "transcribe_url", return_value=Mock(text="正文")),
        ):
            self.api("POST", "processing", "/batch/extract", json={
                "items": [self.lesson_params(lesson_id=f"lesson-{i}") for i in range(1, 5)],
                "run_ocr": False,
            })
            self.workers[-1](Mock(cancel_requested=False))
            prefetch_zero.assert_not_called()

        # 2) batch_audio_prefetch_count = 2 bounds prefetched .wav files on disk to <= 2
        #    with strictly 1-stream sequential prefetch, and cleans up .wav after ASR.
        lessons2 = [
            Lesson(f"lesson-{i}", f"Fresh {i}", "", "", "", 120, "Teacher", [
                LessonResource("video", "录像", f"https://example.invalid/f{i}.mp4"),
            ])
            for i in range(1, 6)
        ]
        self.detail.lessons[:] = lessons2
        lock = Lock()
        active_downloads = 0
        max_concurrent_downloads = 0
        prefetched_wavs: list[Path] = []
        max_wavs_on_disk = 0
        two_buffered = Event()
        release_first_asr = Event()

        def fake_prefetch(url, path, duration, check, report):
            nonlocal active_downloads, max_concurrent_downloads, max_wavs_on_disk
            with lock:
                active_downloads += 1
                max_concurrent_downloads = max(max_concurrent_downloads, active_downloads)
            try:
                check()
                path.write_bytes(b"wav-data")
                with lock:
                    prefetched_wavs.append(path)
                    alive = sum(1 for p in prefetched_wavs if p.exists())
                    max_wavs_on_disk = max(max_wavs_on_disk, alive)
                    if len(prefetched_wavs) == 2:
                        two_buffered.set()
            finally:
                with lock:
                    active_downloads -= 1

        def fake_transcribe(source, cache, progress, **kwargs):
            progress(4, "模型就绪")
            if "Fresh 1" in str(cache):
                self.assertTrue(two_buffered.wait(5))
                # Give prefetcher a brief window to prove it stops at K=2 before ASR releases slot.
                release_first_asr.wait(0.15)
                with lock:
                    self.assertEqual(len(prefetched_wavs), 2)
            return Mock(text="课堂转写")

        with (
            patch.dict(os.environ, {
                "FUCKCLASSROOM_BATCH_AUDIO_PREFETCH_COUNT": "2",
                "FUCKCLASSROOM_ASR_MAX_CONCURRENT_TASKS": "1",
                "FUCKCLASSROOM_AUTO_SUMMARIZE_AFTER_EXTRACT": "0",
            }),
            patch.object(self.transcription, "prefetch_audio", side_effect=fake_prefetch),
            patch.object(self.transcription, "transcribe_url", side_effect=fake_transcribe),
        ):
            self.api("POST", "processing", "/batch/extract", json={
                "items": [self.lesson_params(lesson_id=f"lesson-{i}") for i in range(1, 6)],
                "run_ocr": False,
            })
            self.workers[-1](Mock(cancel_requested=False))

        self.assertEqual(max_concurrent_downloads, 1)
        self.assertEqual(len(prefetched_wavs), 4)
        self.assertLessEqual(max_wavs_on_disk, 2)
        for wav_path in prefetched_wavs:
            self.assertFalse(wav_path.exists())

    def test_batch_reuses_existing_partial_outputs_without_rerunning_completed_stage(self):
        l1 = Lesson(
            "lesson-1", "ReuseOcr", "", "", "", 120, "Teacher",
            [
                LessonResource("video", "录像", "https://example.invalid/r1.mp4"),
                LessonResource("ppt", "课件", "https://example.invalid/r1.pptx"),
            ],
        )
        l2 = Lesson(
            "lesson-2", "ReuseAsr", "", "", "", 120, "Teacher",
            [
                LessonResource("video", "录像", "https://example.invalid/r2.mp4"),
                LessonResource("ppt", "课件", "https://example.invalid/r2.pptx"),
            ],
        )
        self.detail.lessons[:] = [l1, l2]

        # Lesson 1 already has real ppt_ocr.md -> should skip OCR, run ASR only.
        l1_dir = self.config.outputs_dir / "Course" / "ReuseOcr"
        l1_dir.mkdir(parents=True, exist_ok=True)
        (l1_dir / "ppt_ocr.md").write_text("# 课件 OCR\n\n## 图片 1: slide1.png\n已有课件识别内容\n", encoding="utf-8")

        # Lesson 2 already has real transcript.md -> should skip ASR & prefetch, run OCR only.
        l2_dir = self.config.outputs_dir / "Course" / "ReuseAsr"
        l2_dir.mkdir(parents=True, exist_ok=True)
        (l2_dir / "transcript.md").write_text("# 本地语音转写\n\n已有真实语音转写内容\n", encoding="utf-8")

        transcribed_lessons: list[str] = []
        ocred_lessons: list[str] = []

        def fake_transcribe(source, cache, progress, **kwargs):
            transcribed_lessons.append(cache.parent.name)
            progress(4, "模型就绪")
            return Mock(text="新转写文本")

        def fake_download_export(cid, lid, kind, work_dir):
            ppt = work_dir / f"{lid}.pptx"
            ppt.parent.mkdir(parents=True, exist_ok=True)
            ppt.write_bytes(b"fake")
            return ppt, True

        def fake_extract_pptx(path, *args, **kwargs):
            ocred_lessons.append(path.stem)
            return "新识别课件文本", []

        with (
            patch.dict(os.environ, {
                "FUCKCLASSROOM_BATCH_AUDIO_PREFETCH_COUNT": "2",
                "FUCKCLASSROOM_AUTO_SUMMARIZE_AFTER_EXTRACT": "0",
            }),
            patch.object(self.transcription, "prefetch_audio") as prefetch_mock,
            patch.object(self.transcription, "transcribe_url", side_effect=fake_transcribe),
            patch.object(self.extraction, "_download_export", side_effect=fake_download_export),
            patch("fuckclassroom.plugins.processing.extraction.extract_pptx_text", side_effect=fake_extract_pptx),
        ):
            self.api("POST", "processing", "/batch/extract", json={
                "items": [
                    self.lesson_params(lesson_id="lesson-1"),
                    self.lesson_params(lesson_id="lesson-2"),
                ],
                "run_ocr": True,
            })
            self.workers[-1](Mock(cancel_requested=False))
            # Lesson 2 already had transcript.md so prefetch must skip it.
            prefetch_mock.assert_not_called()

        self.assertEqual(transcribed_lessons, ["ReuseOcr"])
        self.assertEqual(ocred_lessons, ["lesson-2"])
        self.assertIn("已有课件识别内容", (l1_dir / "combined.md").read_text(encoding="utf-8"))
        self.assertIn("新转写文本", (l1_dir / "combined.md").read_text(encoding="utf-8"))
        self.assertIn("已有真实语音转写内容", (l2_dir / "combined.md").read_text(encoding="utf-8"))
        self.assertIn("新识别课件文本", (l2_dir / "combined.md").read_text(encoding="utf-8"))

    def test_pause_resume_and_cancel_apply_to_ocr_stage(self):
        l1 = Lesson(
            "lesson-1", "PauseOcr", "", "", "", 120, "Teacher",
            [
                LessonResource("video", "录像", "https://example.invalid/p1.mp4"),
                LessonResource("ppt", "课件", "https://example.invalid/p1.pptx"),
            ],
        )
        self.detail.lessons[:] = [l1]
        # Reuse existing transcript so test focuses cleanly on OCR pause/resume & cancel.
        l1_dir = self.config.outputs_dir / "Course" / "PauseOcr"
        l1_dir.mkdir(parents=True, exist_ok=True)
        (l1_dir / "transcript.md").write_text("# 本地语音转写\n\n已有转写\n", encoding="utf-8")

        ocr_entered = Event()
        ocr_paused_done = Event()
        ocr_calls = 0

        def fake_download_export(cid, lid, kind, work_dir):
            ppt = work_dir / f"{lid}.pptx"
            ppt.parent.mkdir(parents=True, exist_ok=True)
            ppt.write_bytes(b"fake")
            return ppt, True

        def fake_extract_pptx(path, ocr_cb, max_images, *, progress=None, ocr_workers=1, cancel_check=None, event_log=None):
            nonlocal ocr_calls
            ocr_entered.set()
            if cancel_check:
                cancel_check()
            ocr_calls += 1
            ocr_paused_done.set()
            return "OCR 完成文本", []

        # Pause then resume unblocks OCR.
        with (
            patch.dict(os.environ, {"FUCKCLASSROOM_AUTO_SUMMARIZE_AFTER_EXTRACT": "0"}),
            patch.object(self.extraction, "_download_export", side_effect=fake_download_export),
            patch("fuckclassroom.plugins.processing.extraction.extract_pptx_text", side_effect=fake_extract_pptx),
            ThreadPoolExecutor(1) as pool,
        ):
            batch = self.api("POST", "processing", "/batch/extract", json={
                "items": [self.lesson_params(lesson_id="lesson-1")],
                "run_ocr": True,
                "start_paused": True,
            })
            task_id = batch["task"]["id"]
            job = pool.submit(self.workers[-1], Mock(cancel_requested=False))
            try:
                self.assertFalse(ocr_entered.wait(0.25))
            finally:
                self.api("POST", "processing", f"/tasks/{task_id}/pause?paused=false")
            job.result(timeout=5)
            self.assertEqual(ocr_calls, 1)
            self.assertTrue(ocr_paused_done.is_set())

        # Remove ppt_ocr.md and test cancellation during OCR stage.
        (l1_dir / "ppt_ocr.md").unlink(missing_ok=True)
        cancel_flag = Event()
        ocr_started_2 = Event()

        def cancel_check():
            if cancel_flag.is_set():
                raise TaskCancelledError("cancelled")

        def fake_extract_pptx_cancel(path, *args, cancel_check=None, **kwargs):
            ocr_started_2.set()
            for _ in range(50):
                if cancel_check:
                    cancel_check()
                Event().wait(0.05)
            return "should not finish", []

        with (
            patch.dict(os.environ, {"FUCKCLASSROOM_AUTO_SUMMARIZE_AFTER_EXTRACT": "0"}),
            patch.object(self.extraction, "_download_export", side_effect=fake_download_export),
            patch("fuckclassroom.plugins.processing.extraction.extract_pptx_text", side_effect=fake_extract_pptx_cancel),
            ThreadPoolExecutor(1) as pool,
        ):
            batch2 = self.api("POST", "processing", "/batch/extract", json={
                "items": [self.lesson_params(lesson_id="lesson-1")],
                "run_ocr": True,
            })
            task_id2 = batch2["task"]["id"]
            job2 = pool.submit(self.workers[-1], Mock(cancel_requested=False, raise_if_cancelled=cancel_check))
            self.assertTrue(ocr_started_2.wait(3))
            cancel_flag.set()
            with self.assertRaises(TaskCancelledError):
                job2.result(timeout=5)
            snap2 = self.api("GET", "processing", f"/tasks/{task_id2}")["batch"]
            self.assertEqual(snap2["items"][0]["status"], "cancelled")
            self.assertEqual(snap2["items"][0]["ocr_status"], "cancelled")

    def test_processing_offline_empty_cache_and_cached_browsing(self):
        auth = self.services.get("auth_service")

        # 1) Signed out with empty cache
        with patch.object(auth, "get_session_status", return_value=Mock(is_logged_in=False)):
            empty = self.api("GET", "processing", "/courses")
            self.assertFalse(empty["logged_in"])
            self.assertFalse(empty["from_cache"])
            self.assertEqual(empty["terms"], [])
            self.assertEqual(empty["courses"], [])
            self.api("GET", "processing", "/courses?refresh=true", 409)
            self.api("GET", "processing", "/courses/course-1/lessons", 409)
            self.api("POST", "processing", LESSON + "/extract", 409)
            self.api("POST", "processing", "/batch/extract", 409, json={"items": [self.lesson_params()]})

        # 2) Signed out with cached semesters, course list, course detail, and local transcript
        semesters_path = self.services.get("semester_sync").cache_path
        semesters_path.parent.mkdir(parents=True, exist_ok=True)
        semesters_path.write_text(json.dumps({
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "current_term_id": "term-1",
            "terms": [{
                "id": "term-1",
                "name": "2026-20271",
                "year": "2026-2027",
                "season": "1",
                "begin_date": "2026-09-01",
                "end_date": "2027-01-20",
                "current": True,
                "raw": {},
            }],
        }, ensure_ascii=False), encoding="utf-8")

        course_start = int(datetime(2026, 9, 5, 8, 0, tzinfo=timezone.utc).timestamp())
        course_end = int(datetime(2027, 1, 10, 18, 0, tzinfo=timezone.utc).timestamp())
        classroom_cache = JsonCache(self.config.cache_dir / "classroom")
        classroom_cache.set("courses_page_1_size_100", {
            "params": {
                "result": {
                    "data": [{
                        "Id": "course-1",
                        "Title": "Course",
                        "Teacher": "Teacher",
                        "StartAt": course_start,
                        "EndAt": course_end,
                    }],
                },
            },
        })
        classroom_cache.set("course_detail_course-1", {
            "params": {
                "result": {
                    "Id": "course-1",
                    "Title": "Course",
                    "Teacher": "Teacher",
                    "StartAt": course_start,
                    "EndAt": course_end,
                    "subject": [{
                        "id": "lesson-1",
                        "title": "Lesson",
                        "status_label": "直播中",
                        "start_at": "2026-09-10 08:00:00",
                        "end_at": "2026-09-10 09:40:00",
                        "duration": 120,
                        "lecturer_name": "Teacher",
                        "content": {
                            "file_list": [
                                {"file_name": "https://example.invalid/lesson.mp4", "file_type": "mp4"},
                            ],
                            "api_pass": {"ppt_status": "running"},
                        },
                    }],
                },
            },
        })
        self.output("transcript.md", "# 本地语音转写\n\n离线可读转写正文\n")

        with (
            patch.object(auth, "get_session_status", return_value=Mock(is_logged_in=False)),
            patch.object(self.services.get("classroom_client"), "list_courses", side_effect=AssertionError("offline must not call list_courses")),
            patch.object(self.services.get("classroom_client"), "get_course_detail", side_effect=AssertionError("offline must not call get_course_detail")),
        ):
            cached_courses = self.api("GET", "processing", "/courses")
            self.assertFalse(cached_courses["logged_in"])
            self.assertTrue(cached_courses["from_cache"])
            self.assertEqual(cached_courses["selected_term_id"], "term-1")
            self.assertEqual(cached_courses["terms"][0]["name"], "2026-2027 第 1 学期")
            self.assertEqual(len(cached_courses["courses"]), 1)
            self.assertEqual(cached_courses["courses"][0]["id"], "course-1")

            self.api("GET", "processing", "/courses?term_id=missing-term", 404)
            self.api("GET", "processing", "/courses?refresh=true", 409)

            cached_lessons = self.api("GET", "processing", "/courses/course-1/lessons")
            self.assertFalse(cached_lessons["logged_in"])
            self.assertTrue(cached_lessons["from_cache"])
            self.assertEqual(cached_lessons["course_title"], "Course")
            self.assertEqual(len(cached_lessons["lessons"]), 1)
            self.assertFalse(cached_lessons["lessons"][0]["is_live"])
            self.assertTrue(cached_lessons["lessons"][0]["has_transcript"])
            self.assertTrue(cached_lessons["lessons"][0]["has_outputs"])
            self.api("GET", "processing", "/courses/course-1/lessons?refresh=true", 409)
            self.api("GET", "processing", "/courses/missing-course/lessons", 409)

            cached_outputs = self.api("GET", "processing", OUTPUT_URL)
            self.assertEqual(cached_outputs["course_title"], "Course")
            self.assertEqual(cached_outputs["lesson_id"], "lesson-1")
            self.assertIn("离线可读转写正文", cached_outputs["outputs"]["transcript.md"]["markdown"])

            self.api("POST", "processing", LESSON + "/extract", 409)
            self.api("POST", "processing", "/batch/extract", 409, json={"items": [self.lesson_params()]})

    def test_processing_auth_busy_and_network_error_fall_back_to_cache(self):
        auth = self.services.get("auth_service")
        semesters_path = self.services.get("semester_sync").cache_path
        semesters_path.parent.mkdir(parents=True, exist_ok=True)
        semesters_path.write_text(json.dumps({
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "current_term_id": "term-1",
            "terms": [{
                "id": "term-1",
                "name": "2026-20271",
                "year": "2026-2027",
                "season": "1",
                "begin_date": "2026-09-01",
                "end_date": "2027-01-20",
                "current": True,
                "raw": {},
            }],
        }, ensure_ascii=False), encoding="utf-8")

        course_start = int(datetime(2026, 9, 5, 8, 0, tzinfo=timezone.utc).timestamp())
        course_end = int(datetime(2027, 1, 10, 18, 0, tzinfo=timezone.utc).timestamp())
        classroom_cache = JsonCache(self.config.cache_dir / "classroom")
        classroom_cache.set("courses_page_1_size_100", {
            "params": {
                "result": {
                    "data": [{
                        "Id": "course-1",
                        "Title": "Cached Course",
                        "Teacher": "Teacher",
                        "StartAt": course_start,
                        "EndAt": course_end,
                    }],
                },
            },
        })
        classroom_cache.set("course_detail_course-1", {
            "params": {
                "result": {
                    "Id": "course-1",
                    "Title": "Cached Course",
                    "Teacher": "Teacher",
                    "StartAt": course_start,
                    "EndAt": course_end,
                    "subject": [{
                        "id": "lesson-1",
                        "title": "Cached Lesson",
                        "status_label": "直播中",
                        "start_at": "2026-09-10 08:00:00",
                        "end_at": "2026-09-10 09:40:00",
                        "duration": 120,
                        "lecturer_name": "Teacher",
                        "content": {
                            "file_list": [
                                {"file_name": "https://example.invalid/lesson.mp4", "file_type": "mp4"},
                            ],
                        },
                    }],
                },
            },
        })

        # 1) While startup auth recovery task is running, return cache immediately with zero network calls.
        startup_task = self.tasks.create_external("恢复课程录播登录")
        try:
            with (
                patch.object(auth, "get_session_status", return_value=Mock(is_logged_in=True)),
                patch.object(self.services.get("semester_sync"), "sync", side_effect=AssertionError("must not sync while auth busy")),
                patch.object(self.services.get("classroom_client"), "list_courses", side_effect=AssertionError("must not call list_courses while auth busy")),
                patch.object(self.services.get("classroom_client"), "get_course_detail", side_effect=AssertionError("must not call get_course_detail while auth busy")),
            ):
                courses = self.api("GET", "processing", "/courses")
                self.assertTrue(courses["logged_in"])
                self.assertTrue(courses["from_cache"])
                self.assertEqual([c["id"] for c in courses["courses"]], ["course-1"])
                self.assertEqual(courses["courses"][0]["title"], "Cached Course")

                lessons = self.api("GET", "processing", "/courses/course-1/lessons")
                self.assertTrue(lessons["logged_in"])
                self.assertTrue(lessons["from_cache"])
                self.assertEqual(lessons["course_title"], "Cached Course")
                self.assertEqual(lessons["lessons"][0]["title"], "Cached Lesson")
        finally:
            self.tasks.complete_external(startup_task.id)

        # 2) When logged in and network raises ClassroomClientError, refresh=False falls back to cache; refresh=True fails.
        with (
            patch.object(auth, "get_session_status", return_value=Mock(is_logged_in=True)),
            patch.object(self.services.get("classroom_client"), "list_courses", side_effect=ClassroomClientError("network unavailable")),
            patch.object(self.services.get("classroom_client"), "get_course_detail", side_effect=ClassroomClientError("network unavailable")),
            patch.object(self.services.get("classroom_client"), "refresh_course_detail", side_effect=ClassroomClientError("network unavailable")),
        ):
            courses = self.api("GET", "processing", "/courses")
            self.assertTrue(courses["logged_in"])
            self.assertTrue(courses["from_cache"])
            self.assertEqual([c["id"] for c in courses["courses"]], ["course-1"])

            lessons = self.api("GET", "processing", "/courses/course-1/lessons")
            self.assertTrue(lessons["logged_in"])
            self.assertTrue(lessons["from_cache"])
            self.assertEqual(lessons["course_title"], "Cached Course")
            self.assertFalse(lessons["lessons"][0]["is_live"])

            self.api("GET", "processing", "/courses?refresh=true", 502)
            self.api("GET", "processing", "/courses/course-1/lessons?refresh=true", 502)
            self.api("GET", "processing", "/courses/uncached-course/lessons", 502)

    def test_settings_and_config_bound_prefetch_and_ocr_concurrency(self):
        from fuckclassroom.core.settings import AppSettings, SettingsStore

        store = SettingsStore(self.config.data_dir / "settings.json")
        saved = store.update_from_form({
            "batch_audio_prefetch_count": "99",
            "ocr_max_concurrent_tasks": "99",
        })
        self.assertEqual(saved.batch_audio_prefetch_count, 8)
        self.assertEqual(saved.ocr_max_concurrent_tasks, 4)

        saved_low = store.update_from_form({
            "batch_audio_prefetch_count": "-5",
            "ocr_max_concurrent_tasks": "0",
        })
        self.assertEqual(saved_low.batch_audio_prefetch_count, 0)
        self.assertEqual(saved_low.ocr_max_concurrent_tasks, 1)

        with patch.dict(os.environ, {
            "FUCKCLASSROOM_BATCH_AUDIO_PREFETCH_COUNT": "3",
            "FUCKCLASSROOM_OCR_MAX_CONCURRENT_TASKS": "3",
        }):
            self.assertEqual(self.config.batch_audio_prefetch_count, 3)
            self.assertEqual(self.config.ocr_max_concurrent_tasks, 3)
        self.assertEqual(AppSettings().ocr_workers, 4)
        self.assertEqual(AppSettings().batch_audio_prefetch_count, 2)
        self.assertEqual(AppSettings().ocr_max_concurrent_tasks, 2)


if __name__ == "__main__":
    unittest.main()

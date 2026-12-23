from __future__ import annotations

import asyncio
import base64
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from fuckclassroom.core.config import AppConfig
from fuckclassroom.core.plugins import PluginRegistry
from fuckclassroom.plugins.ai_summary.plugin import build_plugin as ai_plugin
from fuckclassroom.plugins.ai_summary.services import AiSummaryProcessProxy
from fuckclassroom.plugins.classroom.plugin import build_plugin as classroom_plugin
from fuckclassroom.plugins.core_ui.plugin import build_plugin as core_plugin
from fuckclassroom.plugins.processing.plugin import build_plugin as processing_plugin
from fuckclassroom.web.app import create_app


class _Host:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    def call_sync(self, method, params=None, **_kwargs):
        payload = dict(params or {})
        self.calls.append((method, payload))
        return "识别结果"


class AiSummaryServiceTests(unittest.TestCase):
    def test_ocr_proxy_encodes_binary_payload(self) -> None:
        host = _Host()
        proxy = AiSummaryProcessProxy(host)  # type: ignore[arg-type]

        result = proxy.ocr_image(b"image-bytes", "image/png")

        self.assertEqual(result, "识别结果")
        self.assertEqual(host.calls[0][0], "ai_summary.ocr")
        self.assertEqual(
            host.calls[0][1]["image_b64"],
            base64.b64encode(b"image-bytes").decode("ascii"),
        )
        self.assertEqual(host.calls[0][1]["media_type"], "image/png")


class AiSummaryLessonsAndTasksApiTests(unittest.TestCase):
    SECRET = "ai-summary-secret-key"

    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = AppConfig(data_dir=root)
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "FUCKCLASSROOM_AI_API_KEY": self.SECRET,
                    "FUCKCLASSROOM_AI_BASE_URL": "https://example.invalid/v1",
                    "FUCKCLASSROOM_AI_MODEL": "test-model",
                },
            )
        )
        self.registry = PluginRegistry(
            [
                core_plugin(),
                *(
                    replace(build(), startup=None, shutdown=None)
                    for build in (classroom_plugin, processing_plugin, ai_plugin)
                ),
            ]
        )
        self.enterContext(
            patch("fuckclassroom.web.app.build_plugin_registry", return_value=self.registry)
        )
        self.app = create_app(self.config, headless=True)
        self.client = self.enterContext(TestClient(self.app))
        self.services = self.app.state.plugin_runtime.services
        self.rpc = self.app.state.plugin_rpc
        self.tasks = self.services.get("task_manager")
        self.workers = []
        self.enterContext(patch.object(self.tasks, "start", side_effect=self._capture_task))

    def _capture_task(self, title, worker, **kwargs):
        self.workers.append(worker)
        return self.tasks.create_external(title, **kwargs)

    def _write_output(self, course_dir: str, lesson_dir: str, filename: str, content: str) -> Path:
        target = self.config.outputs_dir / course_dir / lesson_dir / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def test_lessons_lists_cached_and_offline_outputs_and_rpc(self) -> None:
        from fuckclassroom.core.cache import JsonCache

        classroom_cache = JsonCache(self.config.cache_dir / "classroom")
        classroom_cache.set(
            "course_detail_c-101",
            {
                "params": {
                    "result": {
                        "id": "c-101",
                        "title": "高等数学",
                        "teacher": "王老师",
                        "subject": [
                            {
                                "id": "l-201",
                                "title": "第1讲 极限",
                                "lecturer": "王老师",
                                "duration": 2700,
                            }
                        ],
                    }
                }
            },
        )

        self._write_output("高等数学", "第1讲 极限", "combined.md", "# 合并内容\n极限定义")
        self._write_output("高等数学", "第1讲 极限", "transcript.md", "# 本地语音转写\n\n极限定义正文")
        self._write_output("离线课程", "第2讲 导数", "transcript.md", "# 本地语音转写\n\n导数讲解")
        self._write_output("离线课程", "第2讲 导数", "summary.md", f"# AI 课程总结\n\n要点 {self.SECRET}")
        # Empty placeholder transcript with no other outputs should be ignored
        self._write_output("空课程", "空白课次", "transcript.md", "# 语音转写\n\n（无内容）")

        response = self.client.get("/api/v1/plugins/ai_summary/lessons")
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        rpc_payload = asyncio.run(
            self.rpc.call(
                plugin_id="ai_summary",
                permissions=("ai_summary.list_lessons",),
                method="ai_summary.list_lessons",
                params={},
            )
        )
        self.assertEqual(payload, rpc_payload)

        self.assertEqual(payload["total"], 2)
        self.assertEqual(payload["summarized_count"], 1)
        self.assertEqual(payload["pending_count"], 1)

        by_dir = {item["relative_dir"]: item for item in payload["lessons"]}
        matched = by_dir["高等数学/第1讲 极限"]
        self.assertEqual(matched["course_id"], "c-101")
        self.assertEqual(matched["lesson_id"], "l-201")
        self.assertTrue(matched["has_combined"])
        self.assertTrue(matched["has_transcript"])
        self.assertFalse(matched["has_summary"])
        self.assertTrue(matched["can_summarize"])

        offline = by_dir["离线课程/第2讲 导数"]
        self.assertIsNone(offline["course_id"])
        self.assertIsNone(offline["lesson_id"])
        self.assertEqual(offline["course_title"], "离线课程")
        self.assertEqual(offline["lesson_title"], "第2讲 导数")
        self.assertTrue(offline["has_transcript"])
        self.assertFalse(offline["has_combined"])
        self.assertTrue(offline["has_summary"])

        # Offline local summary read redacts API key and rejects path traversal
        local_summary = self.client.get(
            "/api/v1/plugins/ai_summary/local/summary",
            params={"relative_dir": "离线课程/第2讲 导数"},
        )
        self.assertEqual(local_summary.status_code, 200, local_summary.text)
        self.assertNotIn(self.SECRET, local_summary.text)
        self.assertIn("[已隐藏]", local_summary.json()["markdown"])
        self.assertEqual(
            self.client.get(
                "/api/v1/plugins/ai_summary/local/summary",
                params={"relative_dir": "../outside/x"},
            ).status_code,
            400,
        )

    def test_local_summarize_and_scoped_task_polling(self) -> None:
        self._write_output("离线课程", "第3讲 积分", "transcript.md", "# 本地语音转写\n\n积分讲解内容")
        ai = self.services.get("ai_summary_service")
        with patch.object(ai, "summarize_course_text", return_value="积分核心总结") as summarize:
            started = self.client.post(
                "/api/v1/plugins/ai_summary/local/summarize",
                json={"relative_dir": "离线课程/第3讲 积分"},
            )
            self.assertEqual(started.status_code, 200, started.text)
            task_id = started.json()["task"]["id"]

            # Scoped task status works for ai_summary tasks and rejects unrelated tasks
            polled = self.client.get(f"/api/v1/plugins/ai_summary/tasks/{task_id}")
            self.assertEqual(polled.status_code, 200, polled.text)
            self.assertEqual(polled.json()["task"]["id"], task_id)

            unrelated = self.tasks.create_external("unrelated task")
            self.assertEqual(
                self.client.get(f"/api/v1/plugins/ai_summary/tasks/{unrelated.id}").status_code,
                404,
            )

            self.workers[-1](Mock())
            summarize.assert_called_once()

        read_back = self.client.get(
            "/api/v1/plugins/ai_summary/local/summary",
            params={"relative_dir": "离线课程/第3讲 积分"},
        )
        self.assertEqual(read_back.status_code, 200, read_back.text)
        self.assertIn("积分核心总结", read_back.json()["markdown"])


if __name__ == "__main__":
    unittest.main()

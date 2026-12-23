import json
import tempfile
import unittest
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fuckclassroom.classroom import ClassroomClient, ClassroomClientError
from fuckclassroom.core.config import AppConfig
from fuckclassroom.plugins.classroom.queries import _reconcile_live_status
from fuckclassroom.plugins.classroom.services import _course_detail


class ClassroomCacheTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.client = ClassroomClient(AppConfig(data_dir=root))
        self.fetch = self.enterContext(patch.object(self.client, "_get_json"))

    def seed(self, key, result, age):
        root = self.client.cache.root
        root.mkdir(parents=True, exist_ok=True)
        (root / f"{key}.json").write_text(json.dumps({
            "updated_at": (datetime.now() - timedelta(seconds=age)).isoformat(),
            "data": {"params": {"result": result}},
        }), encoding="utf8")

    def test_stale_detail_survives_worker_and_refresh_fills_recording(self):
        lesson = {"id": "42", "content": {}}
        course = {"id": "7", "subject": [lesson]}
        self.seed("course_detail_7", course, 120)
        cached = self.client.get_course_detail("7")
        self.fetch.assert_not_called()
        detail = _reconcile_live_status(_course_detail(asdict(cached)), set())
        self.assertTrue(detail.needs_refresh)
        self.assertEqual(detail.lessons[0].resources, [])
        self.fetch.side_effect = ClassroomClientError("offline")
        with self.assertRaises(ClassroomClientError):
            self.client.refresh_course_detail("7")
        self.assertEqual(self.client.get_course_detail("7"), cached)
        lesson["content"]["file_list"] = [{"file_name": "https://classroom.guet.edu.cn/play/test.mp4"}]
        self.fetch.side_effect = None
        self.fetch.return_value = {"params": {"result": course}}
        fresh = self.client.refresh_course_detail("7")
        self.assertFalse(fresh.needs_refresh)
        self.assertEqual(fresh.lessons[0].resources[0].kind, "video")
        self.assertEqual(self.client.get_course_detail("7"), fresh)
        self.assertEqual(self.fetch.call_count, 2)

    def test_recent_empty_recording_is_rechecked_only_for_ended_lessons(self):
        for seconds, expected in [(-3600, True), (3600, False)]:
            end = (datetime.now() + timedelta(seconds=seconds)).timestamp()
            self.seed("course_detail_7", {"id": "7", "subject": [{"id": "42", "end_at": int(end)}]}, 2)
            self.assertEqual(self.client.get_course_detail("7").needs_refresh, expected)

    def test_cold_detail_and_expired_list_fetch_only_once(self):
        self.fetch.return_value = {"params": {"result": {"id": "7", "subject": []}}}
        self.assertFalse(self.client.get_course_detail("7").needs_refresh)
        self.fetch.assert_called_once()
        self.seed("courses_page_1_size_100", {"data": []}, 601)
        self.fetch.return_value = {"params": {"result": {"data": [{"id": "7"}]}}}
        for _ in range(2):
            self.assertEqual(self.client.list_courses(page_size=100)[0].id, "7")
        self.assertEqual(self.fetch.call_count, 2)

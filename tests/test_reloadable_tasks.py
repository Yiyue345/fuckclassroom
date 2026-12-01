from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from fuckclassroom.core.config import AppConfig
from fuckclassroom.core.tasks import TaskManager
from fuckclassroom.web.app import create_app
from fuckclassroom.web.reloadable import create_reloadable_app


class ReloadableTaskTests(unittest.TestCase):
    def test_generations_share_the_same_task_manager(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            shell = create_reloadable_app(
                AppConfig(data_dir=Path(directory)),
                enabled_plugins=("core_ui",),
            )

            first = shell._app_factory(lambda: True, lambda: {})
            second = shell._app_factory(lambda: True, lambda: {})
            first_manager = first.state.plugin_runtime.services.get("task_manager")
            second_manager = second.state.plugin_runtime.services.get("task_manager")

            self.assertIs(first_manager, second_manager)
            task = first_manager.create_external("跨代任务")
            self.assertIs(second_manager.get(task.id), task)

    def test_task_center_keeps_unfinished_tasks_visible(self) -> None:
        manager = TaskManager()
        first = manager.create_external("正在转写的任务")
        manager.update_external(first.id, progress=16, message="正在转写音频块 1/11")
        waiting = []
        for index in range(21):
            task = manager.create_external(f"排队任务 {index}")
            manager.update_external(task.id, progress=14, message="正在等待本地转写槽位")
            waiting.append(task)

        finished = []
        for index in range(22):
            task = manager.create_external(f"已结束的任务 {index}")
            manager.complete_external(task.id)
            finished.append(task)

        with tempfile.TemporaryDirectory() as directory:
            app = create_app(
                AppConfig(data_dir=Path(directory)),
                enabled_plugins=("core_ui",),
                shared_task_manager=manager,
            )
            with TestClient(app) as client:
                response = client.get("/tasks")

        self.assertEqual(response.status_code, 200)
        visible_ids = re.findall(r'href="/tasks/([0-9a-f]+)"', response.text)
        self.assertEqual(visible_ids[:22], [first.id, *(task.id for task in waiting)])
        self.assertEqual(visible_ids[22:], [task.id for task in reversed(finished[2:])])


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

from contextlib import ExitStack
import os
import secrets
import signal
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fuckclassroom.cli.daemon import daemon_start, daemon_status, daemon_stop
from fuckclassroom.cli.tasks import extract_task_id, handle_task_response, wait_for_task
from fuckclassroom.cli.transport import (
    DAEMON_STATE_FILENAME,
    CliRuntimeOptions,
    DaemonStateStore,
    LoopbackHttpTransport,
    api_json,
    is_pid_alive,
    open_transport,
)


def _clean_up_test_daemon(store: DaemonStateStore, token: str) -> None:
    state = store.load()
    if state is None or state.get("token") != token:
        return
    pid = state.get("pid")
    if not isinstance(pid, int) or not is_pid_alive(pid):
        return
    # Clean up our daemon even if daemon_stop itself failed under test.
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + 5
    while is_pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)


class DaemonStateStoreTest(unittest.TestCase):
    def test_stop_refuses_reused_pid(self):
        from fuckclassroom.cli.protocol import CliError

        state = {"pid": 1234, "session_id": "old"}
        health = {"pid": 1234, "session_id": "new"}
        with patch.object(DaemonStateStore, "probe", return_value=(state, health)), \
                patch("fuckclassroom.cli.daemon.is_pid_alive", return_value=True), \
                patch("fuckclassroom.cli.daemon._terminate_pid") as kill:
            with self.assertRaises(CliError) as error:
                daemon_stop(CliRuntimeOptions())
            self.assertEqual(error.exception.code, "daemon_identity_mismatch")
            kill.assert_not_called()

    @patch("fuckclassroom.cli.transport.is_pid_alive", return_value=False)
    def test_save_load_clear_and_stale_cleanup(self, is_pid_alive) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data_dir = root / "data"
            store = DaemonStateStore(data_dir)

            self.assertIsNone(store.load())
            self.assertEqual(store.probe(timeout=0.5), (None, None))

            payload = {
                "pid": 99999999,
                "host": "127.0.0.1",
                "port": 54321,
                "session_id": "test-session",
                "token": "test-token",
            }
            store.save(payload)
            self.assertTrue(store.path.is_file())
            self.assertEqual(store.load(), payload)

            # Dead PID should probe as unhealthy (state returned, health is None)
            probed_state, probed_health = store.probe(timeout=0.5)
            self.assertEqual(probed_state, payload)
            self.assertIsNone(probed_health)

            # daemon_status should detect and clean up stale state file
            options = CliRuntimeOptions(
                data_dir=data_dir,
                plugins_dir=root / "plugins",
                models_dir=root / "models",
                logs_dir=root / "logs",
            )
            status = daemon_status(options)
            self.assertFalse(status["running"])
            self.assertTrue(status.get("stale_cleaned"))
            self.assertEqual(status.get("stale_pid"), 99999999)
            is_pid_alive.assert_called_with(payload["pid"])
            self.assertFalse(store.path.exists())
            self.assertIsNone(store.load())

            # Save again and explicitly clear
            store.save(payload)
            self.assertIsNotNone(store.load())
            store.clear()
            self.assertFalse(store.path.exists())
            self.assertIsNone(store.load())

            # Corrupted or incomplete state files are ignored safely
            data_dir.mkdir(parents=True, exist_ok=True)
            store.path.write_text("{not valid json", encoding="utf-8")
            self.assertIsNone(store.load())
            store.path.write_text('{"pid": 123}', encoding="utf-8")
            self.assertIsNone(store.load())


class DaemonSubprocessLifecycleTest(unittest.TestCase):
    def test_start_status_auto_transport_idempotency_and_stop(self) -> None:
        with tempfile.TemporaryDirectory() as directory, ExitStack() as cleanup:
            root = Path(directory)
            data_dir = root / "data"
            plugins_dir = root / "plugins"
            models_dir = root / "models"
            logs_dir = root / "logs"

            start_options = CliRuntimeOptions(
                data_dir=data_dir,
                plugins_dir=plugins_dir,
                models_dir=models_dir,
                logs_dir=logs_dir,
                plugins=("core_ui",),
            )
            auto_options = CliRuntimeOptions(
                mode="auto",
                data_dir=data_dir,
                plugins_dir=plugins_dir,
                models_dir=models_dir,
                logs_dir=logs_dir,
            )

            token = secrets.token_hex(32)
            cleanup.enter_context(patch.dict(os.environ, {
                "FC_UV_CACHE_DIR": str(root / "uv-cache"),
                "FC_CLI_DAEMON_TOKEN": token,
            }))
            cleanup.callback(_clean_up_test_daemon, DaemonStateStore(data_dir), token)

            try:
                started = daemon_start(start_options, port=0, startup_timeout=25.0)
                self.assertTrue(started["running"])
                self.assertFalse(started["already_running"])
                self.assertIsInstance(started["pid"], int)
                self.assertGreater(started["pid"], 0)
                self.assertIsInstance(started["port"], int)
                self.assertGreater(started["port"], 0)
                self.assertNotIn("token", started)
                self.assertTrue((data_dir / DAEMON_STATE_FILENAME).is_file())

                # Status without token
                status = daemon_status(start_options)
                self.assertTrue(status["running"])
                self.assertEqual(status["pid"], started["pid"])
                self.assertEqual(status["port"], started["port"])
                self.assertIsInstance(status.get("health"), dict)
                self.assertTrue(status["health"].get("ok"))
                self.assertNotIn("token", status)

                # Status with show_token=True
                status_with_token = daemon_status(start_options, show_token=True)
                self.assertTrue(status_with_token["running"])
                self.assertIsInstance(status_with_token.get("token"), str)
                self.assertTrue(len(status_with_token["token"]) > 0)

                # Auto mode must attach to the running daemon over LoopbackHttpTransport
                with open_transport(auto_options) as transport:
                    self.assertIsInstance(transport, LoopbackHttpTransport)
                    self.assertEqual(transport.mode, "daemon")

                    health_resp = transport.request("GET", "/api/v1/health")
                    self.assertEqual(health_resp.status, 200)
                    self.assertTrue(health_resp.json().get("ok"))

                    # Start demo task and verify wait=False works in daemon mode
                    start_payload = api_json(
                        transport,
                        "POST",
                        "/api/v1/diagnostics/demo-task",
                        json_body={"steps": 2, "step_delay_ms": 20},
                    )
                    no_wait_result = handle_task_response(
                        transport,
                        start_payload,
                        wait=False,
                        timeout=15.0,
                        poll_interval=0.05,
                        stream=False,
                        renderer=None,
                        non_interactive=True,
                    )
                    task_id = extract_task_id(no_wait_result)
                    self.assertIsNotNone(task_id)
                    assert task_id is not None

                    # Now wait for the task to reach succeeded
                    final_task = wait_for_task(
                        transport,
                        task_id,
                        timeout=15.0,
                        poll_interval=0.05,
                        non_interactive=True,
                    )
                    self.assertEqual(final_task.get("status"), "succeeded")

                # Second daemon_start should be idempotent
                second_start = daemon_start(start_options, port=0, startup_timeout=10.0)
                self.assertTrue(second_start["running"])
                self.assertTrue(second_start["already_running"])
                self.assertEqual(second_start["pid"], started["pid"])
                self.assertEqual(second_start["port"], started["port"])
            finally:
                stopped = daemon_stop(start_options)

            self.assertTrue(stopped["stopped"])
            self.assertTrue(stopped["was_running"])
            self.assertFalse((data_dir / DAEMON_STATE_FILENAME).exists())

            after_status = daemon_status(start_options)
            self.assertFalse(after_status["running"])


if __name__ == "__main__":
    unittest.main()

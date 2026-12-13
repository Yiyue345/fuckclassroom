from __future__ import annotations

import io
import json
import logging
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fuckclassroom.cli.protocol import (
    CliError,
    ExitCode,
    classify_http_error,
    redact_sensitive,
)
from fuckclassroom.cli.render import (
    OutputRenderer,
    configure_cli_logging,
    resolve_format,
)
from fuckclassroom.cli.tasks import (
    extract_task_id,
    handle_task_response,
    wait_for_task,
)
from fuckclassroom.cli.transport import (
    EmbeddedAsgiTransport,
    LoopbackHttpTransport,
    api_json,
    parse_loopback_server,
)
from fuckclassroom.core.config import AppConfig


def _build_isolated_config(root: Path) -> AppConfig:
    return AppConfig(
        data_dir=root / "data",
        plugins_dir_override=root / "plugins",
        models_dir_override=root / "models",
        logs_dir_override=root / "logs",
        uv_cache_dir_override=root / "uv-cache",
    )


class EmbeddedAsgiTransportTest(unittest.TestCase):
    def test_early_lifespan_failure_restores_environment(self):
        import os

        async def broken_app(scope, receive, send):
            await receive()
            raise RuntimeError("worker unavailable")

        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"FUCKCLASSROOM_PLUGINS": "original"}):
            config = _build_isolated_config(Path(directory))
            with patch("fuckclassroom.desktop_runtime.create_desktop_runtime_app", return_value=broken_app):
                with self.assertRaisesRegex(CliError, "worker unavailable"):
                    with EmbeddedAsgiTransport(config, enabled_plugins=("core_ui",)):
                        self.fail("startup should fail")
            self.assertEqual(os.environ["FUCKCLASSROOM_PLUGINS"], "original")

    def test_health_runtime_info_and_demo_task_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = _build_isolated_config(Path(directory))
            with EmbeddedAsgiTransport(config, enabled_plugins=("core_ui",)) as transport:
                self.assertEqual(transport.mode, "embedded")

                health_resp = transport.request("GET", "/api/v1/health")
                self.assertEqual(health_resp.status, 200)
                health_data = health_resp.json()
                self.assertIsInstance(health_data, dict)
                self.assertTrue(health_data.get("ok"))

                info_resp = transport.request("GET", "/api/v1/runtime/info")
                self.assertEqual(info_resp.status, 200)
                info_data = info_resp.json()
                self.assertIsInstance(info_data, dict)
                self.assertIn("runtime_generation", info_data)
                self.assertIn("plugins_summary", info_data)

                # Demo task success flow
                start_payload = api_json(
                    transport,
                    "POST",
                    "/api/v1/diagnostics/demo-task",
                    json_body={"steps": 2, "step_delay_ms": 10},
                )
                task_id = extract_task_id(start_payload)
                self.assertIsNotNone(task_id)
                assert task_id is not None

                # Direct GET /api/v1/tasks/{task_id}
                task_resp = transport.request("GET", f"/api/v1/tasks/{task_id}")
                self.assertEqual(task_resp.status, 200)
                self.assertEqual(task_resp.json()["task"]["id"], task_id)

                # Wait until succeeded and verify logs are captured
                final_task = wait_for_task(
                    transport,
                    task_id,
                    timeout=15.0,
                    poll_interval=0.05,
                    non_interactive=True,
                )
                self.assertEqual(final_task.get("status"), "succeeded")
                logs = final_task.get("logs") or []
                self.assertIsInstance(logs, list)
                joined_logs = "\n".join(str(entry) for entry in logs)
                self.assertIn("Finished demo step 1", joined_logs)
                self.assertIn("Finished demo step 2", joined_logs)

                # handle_task_response with wait=False in embedded mode must raise INVALID_USAGE
                with self.assertRaises(CliError) as no_wait_ctx:
                    handle_task_response(
                        transport,
                        {"task": {"id": task_id}},
                        wait=False,
                        timeout=15.0,
                        poll_interval=0.05,
                        stream=False,
                        renderer=None,
                        non_interactive=True,
                    )
                self.assertEqual(no_wait_ctx.exception.exit_code, ExitCode.INVALID_USAGE)
                self.assertEqual(no_wait_ctx.exception.code, "embedded_no_wait_unsupported")

                # Demo task failure flow
                fail_payload = api_json(
                    transport,
                    "POST",
                    "/api/v1/diagnostics/demo-task",
                    json_body={"steps": 1, "step_delay_ms": 10, "should_fail": True},
                )
                fail_task_id = extract_task_id(fail_payload)
                self.assertIsNotNone(fail_task_id)
                assert fail_task_id is not None

                with self.assertRaises(CliError) as fail_ctx:
                    wait_for_task(
                        transport,
                        fail_task_id,
                        timeout=15.0,
                        poll_interval=0.05,
                        non_interactive=True,
                    )
                self.assertEqual(fail_ctx.exception.exit_code, ExitCode.TASK_FAILED)
                self.assertEqual(fail_ctx.exception.code, "task_failed")


class LoopbackValidationTest(unittest.TestCase):
    def test_loopback_transport_rejects_non_loopback_hosts(self) -> None:
        for host in ("192.168.1.1", "example.com", "0.0.0.0", "localhost", "::1"):
            with self.subTest(host=host):
                with self.assertRaises(CliError) as ctx:
                    LoopbackHttpTransport(host, 8765, "secret-token")
                self.assertEqual(ctx.exception.exit_code, ExitCode.INVALID_USAGE)
                self.assertEqual(ctx.exception.code, "invalid_server_url")

    def test_parse_loopback_server_accepts_valid_and_rejects_invalid(self) -> None:
        self.assertEqual(parse_loopback_server("http://127.0.0.1:8765"), ("127.0.0.1", 8765))
        self.assertEqual(parse_loopback_server("http://127.0.0.1:8765/"), ("127.0.0.1", 8765))

        invalid_urls = [
            "http://192.168.1.1:8765",
            "http://example.com:8765",
            "http://localhost:8765",
            "http://127.0.0.1",
            "https://127.0.0.1:8765",
            "http://127.0.0.1:8765/api",
            "http://user:pass@127.0.0.1:8765",
            "http://127.0.0.1:8765?foo=bar",
            "",
        ]
        for url in invalid_urls:
            with self.subTest(url=url):
                with self.assertRaises(CliError) as ctx:
                    parse_loopback_server(url)
                self.assertEqual(ctx.exception.exit_code, ExitCode.INVALID_USAGE)


class ProtocolAndRenderTest(unittest.TestCase):
    def test_classify_http_error_mappings(self) -> None:
        for status in (400, 422):
            err = classify_http_error(status, "bad input")
            self.assertEqual(err.exit_code, ExitCode.INVALID_USAGE)
            self.assertEqual(err.http_status, status)

        for status in (401, 403):
            err = classify_http_error(status, "unauthorized")
            self.assertEqual(err.exit_code, ExitCode.AUTH_ERROR)
            self.assertEqual(err.http_status, status)

        disabled_err = classify_http_error(
            404,
            "Not Found",
            path="/api/v1/plugins/classroom/courses",
            enabled_plugins=("core_ui",),
        )
        self.assertEqual(disabled_err.exit_code, ExitCode.CONFLICT)
        self.assertEqual(disabled_err.code, "plugin_not_enabled")

        not_found_err = classify_http_error(
            404,
            "Task not found",
            path="/api/v1/tasks/nonexistent",
            enabled_plugins=("core_ui",),
        )
        self.assertEqual(not_found_err.exit_code, ExitCode.NOT_FOUND)
        self.assertEqual(not_found_err.code, "not_found")

        auth_conflict_err = classify_http_error(409, "会话已失效，请重新登录")
        self.assertEqual(auth_conflict_err.exit_code, ExitCode.AUTH_ERROR)
        self.assertEqual(auth_conflict_err.code, "auth_required")

        normal_conflict_err = classify_http_error(409, "已有相同任务正在运行")
        self.assertEqual(normal_conflict_err.exit_code, ExitCode.CONFLICT)
        self.assertEqual(normal_conflict_err.code, "conflict")

        upstream_err = classify_http_error(502, "Bad Gateway")
        self.assertEqual(upstream_err.exit_code, ExitCode.UPSTREAM_ERROR)
        self.assertEqual(upstream_err.code, "upstream_error")

    def test_redact_sensitive_recursively_masks_secrets(self) -> None:
        payload = {
            "username": "2200100101",
            "password": "my-secret-password",
            "empty_password": "",
            "none_token": None,
            "nested": {
                "access_token": "tok_12345",
                "openai_api_key": "sk-secret",
                "safe_field": "visible",
            },
            "items": [
                {"token": "abc", "label": "first"},
                ("plain", {"api_key": "xyz"}),
            ],
        }
        redacted = redact_sensitive(payload)
        self.assertEqual(redacted["username"], "2200100101")
        self.assertEqual(redacted["password"], "***")
        self.assertEqual(redacted["empty_password"], "")
        self.assertIsNone(redacted["none_token"])
        self.assertEqual(redacted["nested"]["access_token"], "***")
        self.assertEqual(redacted["nested"]["openai_api_key"], "***")
        self.assertEqual(redacted["nested"]["safe_field"], "visible")
        self.assertEqual(redacted["items"][0]["token"], "***")
        self.assertEqual(redacted["items"][0]["label"], "first")
        self.assertEqual(redacted["items"][1][0], "plain")
        self.assertEqual(redacted["items"][1][1]["api_key"], "***")
        # Ensure original dict was not mutated
        self.assertEqual(payload["password"], "my-secret-password")

    def test_output_renderer_and_logging_keep_stdout_single_json(self) -> None:
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        self.assertEqual(resolve_format("auto", stdout_buf), "json")

        root_logger = logging.getLogger()
        orig_handlers = list(root_logger.handlers)
        orig_level = root_logger.level
        for name in ("uvicorn", "uvicorn.access", "uvicorn.error", "httpx", "httpcore"):
            logger = logging.getLogger(name)
            self.addCleanup(logger.setLevel, logger.level)
        try:
            with patch.object(sys, "stderr", stderr_buf):
                configure_cli_logging(verbose=True)
                logging.getLogger("fuckclassroom.test_cli_transport").warning("diagnostic warning message")

                renderer = OutputRenderer(fmt="auto", stdout=stdout_buf, stderr=stderr_buf)
                self.assertEqual(renderer.format, "json")
                renderer.emit_success("core health", {"ok": True}, meta={"mode": "embedded"})
        finally:
            root_logger.handlers.clear()
            for handler in orig_handlers:
                root_logger.addHandler(handler)
            root_logger.setLevel(orig_level)

        stdout_text = stdout_buf.getvalue()
        parsed = json.loads(stdout_text)
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["command"], "core health")
        self.assertEqual(parsed["data"], {"ok": True})
        self.assertEqual(parsed["meta"], {"mode": "embedded"})
        self.assertNotIn("diagnostic warning message", stdout_text)
        self.assertIn("diagnostic warning message", stderr_buf.getvalue())


if __name__ == "__main__":
    unittest.main()

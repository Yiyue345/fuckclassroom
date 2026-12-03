from __future__ import annotations

import base64
from collections import deque
from contextlib import nullcontext
import io
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Mapping, NamedTuple
import unittest
from unittest.mock import patch

from fuckclassroom.cli import app
from fuckclassroom.cli.protocol import ExitCode
from fuckclassroom.cli.transport import ApiResponse, CliRuntimeOptions, CliTransport, open_transport


PLUGIN_API = "/api/v1/plugins"
CLASSROOM_API = f"{PLUGIN_API}/classroom"
PROCESSING_API = f"{PLUGIN_API}/processing"
ASR_API = f"{PLUGIN_API}/transcription"
SELECTION_API = f"{PLUGIN_API}/course_selection"
LAB_API = f"{PLUGIN_API}/lab_selection"
ATTENDANCE_API = f"{PLUGIN_API}/attendance"
PASSWORD_ENV = "FC_CLI_TEST_PASSWORD"
TEST_PASSWORD = "sample-password-for-cli-tests"


class Request(NamedTuple):
    method: str
    path: str
    query: Mapping[str, Any] | None = None
    json_body: Any = None
    form_body: Mapping[str, Any] | None = None
    headers: Mapping[str, str] | None = None


def json_response(data: Any, *, status: int = 200) -> ApiResponse:
    return ApiResponse(status, {"content-type": "application/json"}, json.dumps(data).encode("utf-8"))


class FakeTransport(CliTransport):
    mode = "embedded"

    def __init__(self, *responses: ApiResponse) -> None:
        self.responses = deque(responses)
        self.requests: list[Request] = []

    def request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, Any] | None = None,
        json_body: Any = None,
        form_body: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> ApiResponse:
        self.requests.append(Request(method, path, query, json_body, form_body, headers))
        if not self.responses:
            raise AssertionError(f"Unexpected request: {method} {path}")
        return self.responses.popleft()


class TerminalOutput(io.StringIO):
    def isatty(self) -> bool:
        return True


class CliTestCase(unittest.TestCase):
    def invoke(self, *args: str, terminal: bool = False) -> tuple[int, str, str]:
        stdout = TerminalOutput() if terminal else io.StringIO()
        stderr = io.StringIO()
        code = app.run_cli(list(args), stdout=stdout, stderr=stderr)
        return code, stdout.getvalue(), stderr.getvalue()

    def assert_success(self, result: tuple[int, str, str]) -> Any:
        code, stdout, stderr = result
        self.assertEqual(code, ExitCode.OK, f"stdout={stdout!r}\nstderr={stderr!r}")
        envelope = json.loads(stdout)
        self.assertIs(envelope["ok"], True)
        self.assertIsInstance(envelope["meta"], dict)
        self.assertTrue(envelope["command"])
        return envelope["data"]

    def assert_cli_error(
        self, result: tuple[int, str, str], expected_exit: ExitCode, expected_code: str
    ) -> dict[str, Any]:
        code, stdout, stderr = result
        self.assertEqual(code, expected_exit, f"stdout={stdout!r}\nstderr={stderr!r}")
        envelope = json.loads(stdout)
        self.assertIs(envelope["ok"], False)
        self.assertIsInstance(envelope["meta"], dict)
        error = envelope["error"]
        self.assertEqual(error["code"], expected_code)
        self.assertEqual(error["exit_code"], expected_exit)
        self.assertTrue(error["message"])
        return error


class CliSchemaTest(CliTestCase):
    def test_schema_lists_all_command_groups_and_exit_codes(self) -> None:
        schema = self.assert_success(self.invoke("schema", "--json"))
        self.assertEqual(schema["cli_schema_version"], 1)
        self.assertEqual(set(schema["exit_codes"]), {str(int(code)) for code in ExitCode})
        commands = schema["commands"]
        self.assertEqual(schema["command_count"], len(commands))
        groups = {"core", "classroom", "processing", "ai", "ocr", "asr", "selection", "lab", "attendance"}
        self.assertEqual(groups - {command["group"] for command in commands}, set())
        self.assertEqual(len({command["path"] for command in commands}), len(commands))

    def test_schema_filters_by_command_group(self) -> None:
        full = self.assert_success(self.invoke("schema", "--json"))
        filtered = self.assert_success(self.invoke("schema", "classroom", "--json"))
        self.assertEqual(filtered["cli_schema_version"], 1)
        self.assertEqual(
            filtered["commands"],
            [command for command in full["commands"] if command["group"] == "classroom"],
        )
        self.assertIn("classroom courses", {command["path"] for command in filtered["commands"]})
        self.assertEqual(filtered["command_count"], len(filtered["commands"]))

    def test_json_flag_before_and_after_command(self) -> None:
        before = self.assert_success(self.invoke("--json", "schema", terminal=True))
        after = self.assert_success(self.invoke("schema", "--json", terminal=True))
        self.assertEqual(before, after)

    def test_invalid_arguments_are_json_on_stdout(self) -> None:
        for args in (
            ("--json", "unknown-command"),
            ("classroom", "courses", "--page", "not-a-number", "--json"),
        ):
            with self.subTest(args=args):
                self.assert_cli_error(self.invoke(*args, terminal=True), ExitCode.INVALID_USAGE, "invalid_arguments")


class EmbeddedCoreCommandsTest(CliTestCase):
    def setUp(self) -> None:
        directory = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(directory)
        self.options = CliRuntimeOptions(
            mode="embedded",
            plugins=("core_ui",),
            data_dir=root / "data",
            plugins_dir=root / "plugins",
            models_dir=root / "models",
            logs_dir=root / "logs",
        )
        self.enterContext(patch.dict(os.environ, {"FC_UV_CACHE_DIR": str(root / "uv-cache")}))
        self.flags = (
            "--mode", "embedded", "--plugins", "core_ui",
            "--data-dir", str(self.options.data_dir),
            "--plugins-dir", str(self.options.plugins_dir),
            "--models-dir", str(self.options.models_dir),
            "--logs-dir", str(self.options.logs_dir),
            "--non-interactive",
        )

    def embedded(self, *args: str) -> tuple[int, str, str]:
        return self.invoke(*self.flags, *args, "--json")

    def test_core_read_commands(self) -> None:
        checks = (
            (("health",), "ok", True),
            (("info",), "runtime_generation", int),
            (("plugins", "list"), "status_rows", list),
            (("settings", "get"), "values", dict),
            (("accounts", "status"), "sessions", dict),
            (("tasks", "list"), "tasks", []),
        )
        for args, key, expected in checks:
            with self.subTest(args=args):
                data = self.assert_success(self.embedded(*args))
                if isinstance(expected, type):
                    self.assertIsInstance(data[key], expected)
                else:
                    self.assertEqual(data[key], expected)

    def test_credentials_from_environment_and_confirmed_clear(self) -> None:
        username = "cli-test-user"
        # Keep the runtime and on-disk credential store real. Replace the Windows
        # encryption calls so the CLI test does not depend on a loaded user profile.
        protect = self.enterContext(patch(
            "fuckclassroom.auth.credentials._protect_with_dpapi", side_effect=base64.b64encode,
        ))
        self.enterContext(patch(
            "fuckclassroom.auth.credentials._unprotect_with_dpapi", side_effect=base64.b64decode,
        ))
        with patch.dict(os.environ, {PASSWORD_ENV: TEST_PASSWORD}):
            result = self.embedded(
                "accounts", "set-credentials", "--username", username, "--password-env", PASSWORD_ENV
            )
        self.assertEqual(self.assert_success(result)["username"], username)
        protect.assert_called_once()
        self.assertEqual(json.loads(protect.call_args.args[0]), {"username": username, "password": TEST_PASSWORD})
        self.assertNotIn(TEST_PASSWORD, result[1])
        self.assertNotIn(TEST_PASSWORD, result[2])

        self.assert_cli_error(
            self.embedded("accounts", "clear-credentials"),
            ExitCode.INVALID_USAGE,
            "confirmation_required",
        )
        status = self.assert_success(self.embedded("accounts", "status"))
        self.assertEqual(status["username"], username)
        self.assertIs(status["has_credentials"], True)

        cleared = self.assert_success(self.embedded("accounts", "clear-credentials", "--yes"))
        self.assertIs(cleared["has_credentials"], False)
        status = self.assert_success(self.embedded("accounts", "status"))
        self.assertIs(status["has_credentials"], False)
        self.assertEqual(status["username"], "")

    def test_demo_task_can_be_queried_and_waited_for(self) -> None:
        # Tasks live in the current embedded runtime. Keep it open across CLI calls.
        with open_transport(self.options) as transport:
            with patch.object(app, "open_transport", side_effect=lambda options: nullcontext(transport)):
                started = self.assert_success(self.embedded(
                    "api", "POST", "/api/v1/diagnostics/demo-task",
                    "--body", '{"steps":2,"step_delay_ms":10}',
                ))
                task_id = started["task"]["id"]
                self.assertIsInstance(task_id, str)
                self.assertTrue(task_id)
                snapshot = self.assert_success(self.embedded("tasks", "get", task_id))["task"]
                self.assertEqual(snapshot["id"], task_id)
                finished = self.assert_success(self.embedded(
                    "tasks", "wait", task_id, "--task-timeout", "5", "--poll-interval", "0.05"
                ))["task"]

        self.assertEqual(finished["id"], task_id)
        self.assertEqual(finished["status"], "succeeded")
        self.assertIn("Finished demo step 2", str(finished["logs"]))

    def test_disabled_plugin_returns_conflict_and_recovery_command(self) -> None:
        error = self.assert_cli_error(
            self.embedded("classroom", "courses"), ExitCode.CONFLICT, "plugin_not_enabled"
        )
        self.assertIn("plugins enable classroom", error["hint"])


class PluginCommandsTest(CliTestCase):
    def invoke_with_transport(
        self,
        args: tuple[str, ...],
        *,
        requests: tuple[Request, ...] = (),
        responses: tuple[ApiResponse, ...] = (),
    ) -> tuple[int, str, str]:
        transport = FakeTransport(*responses)
        with patch.object(app, "open_transport", return_value=transport):
            result = self.invoke("--mode", "embedded", "--non-interactive", *args, "--json")
        self.assertEqual(transport.requests, list(requests), result)
        self.assertFalse(transport.responses, result)
        return result

    def assert_routes(self, cases: tuple[tuple[tuple[str, ...], Request], ...]) -> None:
        for args, request in cases:
            with self.subTest(args=args):
                payload = {"received": request.path}
                result = self.invoke_with_transport(
                    args, requests=(request,), responses=(json_response(payload),)
                )
                self.assertEqual(self.assert_success(result), payload)

    def test_classroom_queries_and_download_management(self) -> None:
        self.assert_routes((
            (
                ("classroom", "overview", "--term", "fall", "--refresh"),
                Request("GET", f"{CLASSROOM_API}/overview", query={"term_id": "fall", "refresh": True}),
            ),
            (
                ("classroom", "terms", "--refresh"),
                Request("GET", f"{CLASSROOM_API}/terms", query={"refresh": True}),
            ),
            (
                ("classroom", "courses", "--term", "fall", "--page", "2", "--page-size", "12"),
                Request("GET", f"{CLASSROOM_API}/courses", query={
                    "term_id": "fall", "page": 2, "page_size": 12, "refresh": False,
                }),
            ),
            (
                ("classroom", "course", "course/7", "--refresh"),
                Request("GET", f"{CLASSROOM_API}/courses/course%2F7", query={"refresh": True}),
            ),
            (
                ("classroom", "live", "course/7", "lesson 2", "--after-id", "14"),
                Request("GET", f"{CLASSROOM_API}/courses/course%2F7/lessons/lesson%202/live", query={"after_id": 14}),
            ),
            (("classroom", "downloads", "list"), Request("GET", f"{CLASSROOM_API}/downloads")),
            (
                ("classroom", "downloads", "delete", "course/lesson.mp4", "--yes"),
                Request("POST", f"{CLASSROOM_API}/downloads/delete", json_body={"relative_path": "course/lesson.mp4"}),
            ),
        ))

    def test_classroom_download_waits_for_task(self) -> None:
        task = {"id": "download-1", "status": "succeeded"}
        result = self.invoke_with_transport(
            ("classroom", "download", "course/7", "lesson 2", "--kind", "video", "--resource-id", "7", "--wait"),
            requests=(
                Request("POST", f"{CLASSROOM_API}/courses/course%2F7/lessons/lesson%202/download", json_body={
                    "resource_kind": "video", "resource_id": "7", "download_all": False,
                }),
                Request("GET", "/api/v1/tasks/download-1"),
            ),
            responses=(json_response({"task_id": "download-1"}), json_response({"task": task})),
        )
        self.assertEqual(self.assert_success(result), {"task_id": "download-1", "task": task, "waited": True})

    def test_classroom_download_no_wait_is_rejected_before_submission(self) -> None:
        result = self.invoke_with_transport(("classroom", "download", "course", "lesson", "--all", "--no-wait"))
        self.assert_cli_error(result, ExitCode.INVALID_USAGE, "embedded_no_wait_unsupported")

    def test_processing_ocr_and_asr_requests(self) -> None:
        self.assert_routes((
            (
                ("processing", "extract", "course", "lesson", "--no-ocr"),
                Request(
                    "POST", f"{PROCESSING_API}/courses/course/lessons/lesson/extract",
                    json_body={"run_ocr": False},
                ),
            ),
            (("ocr", "status"), Request("GET", f"{PLUGIN_API}/ocr/status")),
            (("ocr", "clear-cache"), Request("POST", f"{PLUGIN_API}/ocr/cache/clear")),
            (("asr", "status"), Request("GET", f"{ASR_API}/status")),
            (
                ("asr", "download", "--model", "small"),
                Request("POST", f"{ASR_API}/models/download", json_body={"model": "small"}),
            ),
            (
                ("asr", "delete", "example/model v2", "--yes"),
                Request("DELETE", f"{ASR_API}/models/example/model%20v2"),
            ),
        ))

    def test_processing_outputs_raw_prints_only_requested_markdown(self) -> None:
        markdown = "# Combined\n\nLesson text.\n"
        code, stdout, stderr = self.invoke_with_transport(
            ("processing", "outputs", "course", "lesson", "--file", "combined.md", "--raw"),
            requests=(Request("GET", f"{PROCESSING_API}/courses/course/lessons/lesson/outputs"),),
            responses=(json_response({"outputs": {
                "transcript.md": {"markdown": "Other output"},
                "combined.md": {"markdown": markdown},
            }}),),
        )
        self.assertEqual(code, ExitCode.OK, stderr)
        self.assertEqual(stdout, markdown)

    def test_processing_outputs_raw_requires_file_before_request(self) -> None:
        result = self.invoke_with_transport(("processing", "outputs", "course", "lesson", "--raw"))
        error = self.assert_cli_error(result, ExitCode.INVALID_USAGE, "invalid_arguments")
        self.assertIn("--file", error["hint"])

    def test_ai_summary_raw_prints_only_markdown(self) -> None:
        markdown = "## Summary\n\n- Example point\n"
        code, stdout, stderr = self.invoke_with_transport(
            ("ai", "summary", "course", "lesson", "--raw"),
            requests=(Request("GET", f"{PLUGIN_API}/ai_summary/courses/course/lessons/lesson/summary"),),
            responses=(json_response({"markdown": markdown, "model": "test-model"}),),
        )
        self.assertEqual(code, ExitCode.OK, stderr)
        self.assertEqual(stdout, markdown)

    def test_selection_queries_and_actions(self) -> None:
        self.assert_routes((
            (("selection", "overview"), Request("GET", f"{SELECTION_API}/overview")),
            (("selection", "info", "all"), Request("GET", f"{SELECTION_API}/info/all")),
            (
                ("selection", "drop", "42"),
                Request("POST", f"{SELECTION_API}/info/drop", json_body={"lesson_id": 42, "view": "selected"}),
            ),
            (
                (
                    "selection", "catalog", "--q", "networks", "--department", "engineering", "--campus", "north",
                    "--weekday", "3", "--only-available", "--sort-by", "name", "--sort-dir", "desc",
                    "--page", "2", "--page-size", "20",
                ),
                Request("GET", f"{SELECTION_API}/catalog", query={
                    "q": "networks", "department": "engineering", "campus": "north", "weekday": "3",
                    "only_available": True, "sort_by": "name", "sort_dir": "desc", "page": 2, "page_size": 20,
                }),
            ),
            (("selection", "auto", "list"), Request("GET", f"{SELECTION_API}/auto-selection")),
            (
                ("selection", "auto", "add", "42", "--batch", "test-batch"),
                Request(
                    "POST", f"{SELECTION_API}/auto-selection",
                    json_body={"lesson_id": 42, "batch_key": "test-batch"},
                ),
            ),
            (
                ("selection", "auto", "start", "job/1"),
                Request("POST", f"{SELECTION_API}/auto-selection/job%2F1/start"),
            ),
            (
                ("selection", "auto", "stop", "job/1"),
                Request("POST", f"{SELECTION_API}/auto-selection/job%2F1/stop"),
            ),
            (
                ("selection", "auto", "delete", "job/1", "--yes"),
                Request("DELETE", f"{SELECTION_API}/auto-selection/job%2F1"),
            ),
            (("selection", "hy2", "status"), Request("GET", f"{SELECTION_API}/hy2/status")),
            (("selection", "hy2", "check"), Request("POST", f"{SELECTION_API}/hy2/check")),
        ))

    def test_selection_info_views(self) -> None:
        self.assert_routes((
            (("selection", "info", "all"), Request("GET", f"{SELECTION_API}/info/all")),
            (("selection", "info", "retake"), Request("GET", f"{SELECTION_API}/info/retake")),
        ))

    def test_selection_counts_uses_v1_or_falls_back_on_404(self) -> None:
        primary = Request("GET", f"{SELECTION_API}/counts")
        legacy = Request("GET", "/api/selection/counts", headers={"Accept": "application/json"})
        for use_legacy in (False, True):
            with self.subTest(use_legacy=use_legacy):
                payload = {"counts": {"42": 3 if use_legacy else 5}}
                response = json_response(payload)
                result = self.invoke_with_transport(
                    ("selection", "counts"),
                    requests=(primary, legacy) if use_legacy else (primary,),
                    responses=(json_response({"detail": "Not Found"}, status=404), response)
                    if use_legacy else (response,),
                )
                self.assertEqual(self.assert_success(result), payload)

    def test_selection_select_uses_v1_json_or_legacy_form_on_404(self) -> None:
        primary = Request("POST", f"{SELECTION_API}/info/select", json_body={"lesson_id": 42, "view": "all"})
        legacy = Request(
            "POST", "/selection/info/select", form_body={"lesson_id": "42", "view": "all"},
            headers={"Accept": "application/json"},
        )
        for use_legacy in (False, True):
            with self.subTest(use_legacy=use_legacy):
                payload = {"selected": 42, "source": "legacy" if use_legacy else "v1"}
                response = json_response(payload)
                result = self.invoke_with_transport(
                    ("selection", "select", "42", "--view", "all"),
                    requests=(primary, legacy) if use_legacy else (primary,),
                    responses=(json_response({"detail": "Not Found"}, status=404), response)
                    if use_legacy else (response,),
                )
                self.assertEqual(self.assert_success(result), payload)

    def test_selection_select_does_not_retry_conflict_on_legacy_route(self) -> None:
        result = self.invoke_with_transport(
            ("selection", "select", "42", "--view", "all"),
            requests=(Request(
                "POST", f"{SELECTION_API}/info/select", json_body={"lesson_id": 42, "view": "all"},
            ),),
            responses=(json_response({"detail": "Course is full"}, status=409),),
        )
        self.assert_cli_error(result, ExitCode.CONFLICT, "conflict")

    def test_lab_queries_and_waitlist(self) -> None:
        task = ("--task-id", "lab-task")
        subject = ("--subject-id", "subject-2")
        group = ("--group-id", "group-3")
        items = ("--item-ids", "slot-1,slot-2")
        selection = {"task_id": "lab-task", "subject_id": "subject-2", "group_id": "group-3"}
        self.assert_routes((
            (("lab", "status"), Request("GET", f"{LAB_API}/status")),
            (
                ("lab", "courses", "--semester", "fall", "--page", "2"),
                Request("GET", f"{LAB_API}/courses", query={"semester": "fall", "page": 2}),
            ),
            (("lab", "subjects", *task), Request("GET", f"{LAB_API}/subjects", query={"task_id": "lab-task"})),
            (
                ("lab", "slots", *task, *subject),
                Request("GET", f"{LAB_API}/slots", query={"task_id": "lab-task", "subject_id": "subject-2"}),
            ),
            (
                ("lab", "select", *task, *subject, *group, *items),
                Request("POST", f"{LAB_API}/select", json_body={**selection, "item_ids": "slot-1,slot-2"}),
            ),
            (("lab", "drop", *task, *subject, *group), Request("POST", f"{LAB_API}/drop", json_body=selection)),
            (("lab", "waitlist", "list"), Request("GET", f"{LAB_API}/waitlist")),
            (
                ("lab", "waitlist", "add", *task, *subject, *group, *items, "--label", "Evening", "--interval", "45"),
                Request("POST", f"{LAB_API}/waitlist", json_body={
                    **selection, "item_ids": "slot-1,slot-2", "label": "Evening", "interval": 45,
                }),
            ),
            (("lab", "waitlist", "cancel", "entry/1"), Request("DELETE", f"{LAB_API}/waitlist/entry%2F1")),
        ))

    def test_attendance_status_and_sms_requests(self) -> None:
        self.assert_routes((
            (("attendance", "status"), Request("GET", f"{ATTENDANCE_API}/status")),
            (("attendance", "qr-status"), Request("GET", f"{ATTENDANCE_API}/qr/status")),
            (
                ("attendance", "ketangpai", "sms-send", "--session-id", "session-1", "--captcha", "A1BC"),
                Request("POST", f"{ATTENDANCE_API}/ketangpai/sms/send", json_body={
                    "session_id": "session-1", "captcha": "A1BC",
                }),
            ),
            (
                ("attendance", "ketangpai", "sms-verify", "--session-id", "session-1", "--code", "012345"),
                Request("POST", f"{ATTENDANCE_API}/ketangpai/sms/verify", json_body={
                    "session_id": "session-1", "code": "012345",
                }),
            ),
        ))

    def test_attendance_ketangpai_login_reads_password_from_environment(self) -> None:
        with patch.dict(os.environ, {PASSWORD_ENV: TEST_PASSWORD}):
            result = self.invoke_with_transport(
                (
                    "attendance", "ketangpai", "login", "--account", "student@example.test",
                    "--password-env", PASSWORD_ENV,
                ),
                requests=(Request("POST", f"{ATTENDANCE_API}/ketangpai/login", json_body={
                    "account": "student@example.test", "password": TEST_PASSWORD,
                }),),
                responses=(json_response({"logged_in": True}),),
            )
        self.assertEqual(self.assert_success(result), {"logged_in": True})
        self.assertNotIn(TEST_PASSWORD, result[1])
        self.assertNotIn(TEST_PASSWORD, result[2])

    def test_attendance_sms_start_saves_captcha_bytes_and_reports_metadata(self) -> None:
        image = b"\x89PNG\r\n\x1a\n\x00\xff"
        initial = {"session_id": "session-1", "captcha_required": True}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "captcha" / "challenge.png"
            result = self.invoke_with_transport(
                ("attendance", "ketangpai", "sms-start", "--mobile", "13800000000", "--save-captcha", str(path)),
                requests=(
                    Request("POST", f"{ATTENDANCE_API}/ketangpai/sms/start", json_body={"mobile": "13800000000"}),
                    Request(
                        "GET", f"{ATTENDANCE_API}/ketangpai/sms/captcha", query={"session_id": "session-1"},
                        headers={"Accept": "image/*"},
                    ),
                ),
                responses=(json_response(initial), ApiResponse(200, {"content-type": "image/png"}, image)),
            )
            self.assertEqual(self.assert_success(result), {
                **initial, "captcha_file": str(path.resolve()),
                "captcha_content_type": "image/png", "captcha_size_bytes": len(image),
            })
            self.assertEqual(path.read_bytes(), image)


if __name__ == "__main__":
    unittest.main()

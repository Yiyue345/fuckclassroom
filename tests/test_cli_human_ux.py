from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import unittest
from unicodedata import east_asian_width
from unittest.mock import patch

from fuckclassroom.cli import app
from fuckclassroom.cli.protocol import ExitCode
from fuckclassroom.cli.render import OutputRenderer, render_text

from tests.test_cli_commands import (
    CLASSROOM_API,
    CliTestCase,
    FakeTransport,
    Request,
    TerminalOutput,
    json_response,
)


ANSI_ESCAPE = "\x1b["
TABLE_ROWS = [{"课程": "计算机网络", "Status": "Ready"}, {"课程": "Math", "Status": "完成"}]
PLUGINS = {"status_rows": [{"id": "classroom", "name": "课堂录播", "loaded": True}]}


class HumanOutputTest(unittest.TestCase):
    def test_cjk_table_columns_align_by_display_width(self) -> None:
        rendered = render_text(TABLE_ROWS, color=False)
        header, separator, chinese_row, english_row = rendered.splitlines()
        self.assertNotIn(ANSI_ESCAPE, rendered)

        first_rule, second_rule = separator.split("  ")
        self.assertEqual(first_rule, "-" * 10)
        self.assertEqual(second_rule, "-" * len("Status"))
        for line, cell in ((header, "Status"), (chinese_row, "Ready"), (english_row, "完成")):
            prefix = line[:line.index(cell)]
            width = sum(2 if east_asian_width(char) in {"F", "W"} else 1 for char in prefix)
            self.assertEqual(width, len(first_rule) + 2, rendered)
        self.assertTrue(chinese_row.startswith("计算机网络"), rendered)
        self.assertTrue(english_row.startswith("Math"), rendered)

    def test_json_and_explicitly_uncolored_text_have_no_ansi(self) -> None:
        # Use a terminal so these cases exercise the format and explicit opt-out.
        for fmt, color in (("json", True), ("text", False)):
            with self.subTest(fmt=fmt), patch.dict(os.environ, TERM="xterm"):
                os.environ.pop("NO_COLOR", None)
                stdout, stderr = TerminalOutput(), TerminalOutput()
                renderer = OutputRenderer(fmt=fmt, color=color, stdout=stdout, stderr=stderr)
                renderer.emit_success("plugins list", PLUGINS)
                self.assertNotIn(ANSI_ESCAPE, stdout.getvalue())
                self.assertEqual(stderr.getvalue(), "")
                if fmt == "json":
                    self.assertEqual(json.loads(stdout.getvalue())["data"], PLUGINS)
                else:
                    self.assertIn("课堂录播", stdout.getvalue())

    def test_no_color_environment_disables_terminal_color(self) -> None:
        with patch.dict(os.environ, TERM="xterm"):
            os.environ.pop("NO_COLOR", None)
            colored, plain = TerminalOutput(), TerminalOutput()
            OutputRenderer(fmt="text", stdout=colored).emit_success("plugins list", PLUGINS)
            os.environ["NO_COLOR"] = "1"
            OutputRenderer(fmt="text", stdout=plain).emit_success("plugins list", PLUGINS)
        self.assertIn(ANSI_ESCAPE, colored.getvalue())
        self.assertIn("课堂录播", plain.getvalue())
        self.assertNotIn(ANSI_ESCAPE, plain.getvalue())

    def test_redirected_text_has_no_ansi(self) -> None:
        with patch.dict(os.environ, TERM="xterm"):
            os.environ.pop("NO_COLOR", None)
            stdout = io.StringIO()
            renderer = OutputRenderer(fmt="text", stdout=stdout, stderr=io.StringIO())
            renderer.emit_success("plugins list", PLUGINS)
        self.assertIn("课堂录播", stdout.getvalue())
        self.assertNotIn(ANSI_ESCAPE, stdout.getvalue())


class HumanCommandsTest(CliTestCase):
    def test_no_args_in_terminal_shows_chinese_welcome(self) -> None:
        with patch.object(app, "open_transport") as open_transport:
            code, stdout, stderr = self.invoke(terminal=True)
        self.assertEqual(code, ExitCode.OK, stderr)
        self.assertIn("快速开始", stdout)
        self.assertIn("首次配置向导", stdout)
        open_transport.assert_not_called()

    def test_no_args_with_redirected_stdout_returns_json_error(self) -> None:
        self.assert_cli_error(self.invoke(), ExitCode.INVALID_USAGE, "invalid_arguments")

    def test_classroom_typo_suggests_canonical_command(self) -> None:
        error = self.assert_cli_error(
            self.invoke("clasroom", "--json"), ExitCode.INVALID_USAGE, "invalid_arguments"
        )
        self.assertIn("classroom", error["hint"])

    def test_short_alias_dispatches_to_classroom_courses(self) -> None:
        payload = {"courses": []}
        transport = FakeTransport(json_response(payload))
        with patch.object(app, "open_transport", return_value=transport):
            result = self.invoke("c", "courses", "--json")
        self.assertEqual(self.assert_success(result), payload)
        self.assertEqual(
            [(request.method, request.path) for request in transport.requests],
            [("GET", f"{CLASSROOM_API}/courses")],
        )

    def test_schema_uses_only_canonical_paths(self) -> None:
        schema = self.assert_success(self.invoke("schema", "--json"))
        paths = [command["path"] for command in schema["commands"]]
        self.assertIn("classroom courses", paths)
        self.assertEqual(len(set(paths)), len(paths))
        self.assertFalse({path.split()[0] for path in paths} & {"c", "p", "s", "l", "a", "t", "shell"})

    def test_powershell_completion_as_plain_text(self) -> None:
        code, stdout, stderr = self.invoke("completion", "powershell", "--format", "text")
        self.assertEqual(code, ExitCode.OK, stderr)
        self.assertIn("Register-ArgumentCompleter", stdout)
        self.assertNotIn(ANSI_ESCAPE, stdout)

    def test_completion_json_envelope_for_each_shell(self) -> None:
        for shell in ("powershell", "bash", "zsh"):
            with self.subTest(shell=shell):
                data = self.assert_success(self.invoke("completion", shell, "--json"))
                self.assertEqual(data["shell"], shell)

    def test_non_interactive_setup_reports_readiness_without_reading_stdin(self) -> None:
        accounts = {"has_credentials": True, "username": "test-user", "sessions": {}}
        plugins = {"status_rows": [{"id": "classroom", "desired_enabled": True, "loaded": True}]}
        transport = FakeTransport(json_response(accounts), json_response(plugins))
        with (
            patch.object(app, "open_transport", return_value=transport),
            patch("sys.stdin", wraps=TerminalOutput()) as stdin,
        ):
            result = self.invoke("setup", "--non-interactive", "--json")
        data = self.assert_success(result)
        self.assertEqual(data["accounts"], accounts)
        self.assertEqual(data["plugins"], plugins)
        self.assertIsInstance(data["next_steps"], list)
        self.assertTrue(data["next_steps"])
        self.assertCountEqual(transport.requests, [
            Request("GET", "/api/v1/accounts"),
            Request("GET", "/api/v1/plugins"),
        ])
        stdin.read.assert_not_called()
        stdin.readline.assert_not_called()

    def test_shell_and_repl_use_one_transport_per_session(self) -> None:
        for command, count in (("repl", 1), ("shell", 2)):
            with self.subTest(command=command):
                transport = FakeTransport(*(json_response({"ok": True}) for _ in range(count)))
                with (
                    patch.object(app, "open_transport", return_value=transport) as open_transport,
                    patch("sys.stdin", io.StringIO("health --json\n" * count + "exit\n")),
                ):
                    code, stdout, stderr = self.invoke(command, "--compact")
                self.assertEqual(code, ExitCode.OK, f"stdout={stdout!r}\nstderr={stderr!r}")
                open_transport.assert_called_once()
                self.assertEqual(transport.requests, [Request("GET", "/api/v1/health")] * count)
                envelopes = [json.loads(line) for line in stdout.splitlines()]
                self.assertEqual(len(envelopes), count)
                for envelope in envelopes:
                    self.assertEqual(envelope["command"], "health")
                    self.assertIs(envelope["ok"], True)

    def test_launcher_info_when_fc_exe_is_available(self) -> None:
        root = Path(__file__).resolve().parents[1]
        candidates = (root / "output/cli/fc.exe", root / "target/release/fc.exe")
        launcher = next((path for path in candidates if path.is_file()), None)
        if launcher is None:
            self.skipTest("fc.exe has not been built")
        result = subprocess.run(
            [str(launcher), "--launcher-info"], cwd=root, capture_output=True, encoding="utf-8", timeout=30
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIs(json.loads(result.stdout)["ok"], True)


if __name__ == "__main__":
    unittest.main()

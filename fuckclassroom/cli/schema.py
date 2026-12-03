"""Machine-readable CLI schema introspection for AI agents."""

from __future__ import annotations

import argparse
from typing import Any

from .. import __version__
from .protocol import CLI_SCHEMA_VERSION, EXIT_CODE_DESCRIPTIONS


def _action_type_name(action: argparse.Action) -> str:
    if isinstance(action, (argparse._StoreTrueAction, argparse._StoreFalseAction)):
        return "boolean"
    if isinstance(action, argparse._CountAction):
        return "integer"
    if action.type is int:
        return "integer"
    if action.type is float:
        return "number"
    return "string"


def _serialize_arguments(parser: argparse.ArgumentParser) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for action in parser._actions:
        if isinstance(action, (argparse._HelpAction, argparse._VersionAction, argparse._SubParsersAction)):
            continue
        if action.help is argparse.SUPPRESS:
            continue
        entry: dict[str, Any] = {
            "name": action.dest,
            "flags": list(action.option_strings),
            "positional": not bool(action.option_strings),
            "type": _action_type_name(action),
            "required": bool(action.required) if action.option_strings else (action.nargs not in ("?", "*")),
            "help": action.help or "",
        }
        if action.default not in (None, argparse.SUPPRESS):
            default = action.default
            entry["default"] = str(default) if not isinstance(default, (bool, int, float, str, list)) else default
        if action.choices is not None:
            entry["choices"] = list(action.choices)
        if action.nargs is not None:
            entry["nargs"] = action.nargs
        items.append(entry)
    return items


def _walk_commands(
    parser: argparse.ArgumentParser,
    prefix: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    commands: list[dict[str, Any]] = []
    sub_action = next(
        (action for action in parser._actions if isinstance(action, argparse._SubParsersAction)),
        None,
    )
    if sub_action is None:
        return commands

    help_by_name: dict[str, str] = {}
    for choice_action in getattr(sub_action, "_choices_actions", ()):
        help_by_name[choice_action.dest] = choice_action.help or ""

    seen_parsers: set[int] = set()
    for name, subparser in sub_action.choices.items():
        if id(subparser) in seen_parsers:
            continue
        seen_parsers.add(id(subparser))
        path_tuple = (*prefix, name)
        nested = _walk_commands(subparser, path_tuple)
        if nested:
            commands.extend(nested)
        else:
            defaults = getattr(subparser, "_defaults", {})
            commands.append(
                {
                    "path": " ".join(path_tuple),
                    "group": path_tuple[0],
                    "summary": help_by_name.get(name) or subparser.description or "",
                    "arguments": _serialize_arguments(subparser),
                    "supports_wait": bool(defaults.get("_supports_wait", False)),
                    "needs_transport": bool(defaults.get("_needs_transport", True)),
                    "plugin_dependency": defaults.get("_plugin_dependency"),
                }
            )
    return commands


def build_cli_schema(
    root_parser: argparse.ArgumentParser,
    *,
    filter_tokens: list[str] | None = None,
) -> dict[str, Any]:
    commands = _walk_commands(root_parser)
    if filter_tokens:
        prefix = " ".join(token.strip() for token in filter_tokens if token.strip())
        commands = [
            cmd
            for cmd in commands
            if cmd["path"] == prefix or cmd["path"].startswith(prefix + " ")
        ]
    return {
        "cli_schema_version": CLI_SCHEMA_VERSION,
        "app_version": __version__,
        "entrypoint": "python cli.py",
        "module_entrypoint": "python -m fuckclassroom",
        "exit_codes": EXIT_CODE_DESCRIPTIONS,
        "global_options": _serialize_arguments(root_parser),
        "command_count": len(commands),
        "commands": commands,
    }

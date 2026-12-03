"""Registration for all CLI command groups."""

from .attendance import register_attendance_commands
from .classroom import register_classroom_commands
from .core import register_core_commands
from .lab import register_lab_commands
from .processing import register_processing_commands
from .selection import register_selection_commands

__all__ = ["register_all_commands"]


def register_all_commands(subparsers) -> None:
    register_core_commands(subparsers)
    register_classroom_commands(subparsers)
    register_processing_commands(subparsers)
    register_selection_commands(subparsers)
    register_lab_commands(subparsers)
    register_attendance_commands(subparsers)

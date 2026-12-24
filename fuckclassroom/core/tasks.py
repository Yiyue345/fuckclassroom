from __future__ import annotations

import logging
import threading
import traceback
import uuid
from collections import deque
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Callable


class PluginTaskTracker:
    """Track a bounded set of task IDs for one plugin in one runtime."""

    def __init__(self, maxlen: int = 200) -> None:
        self._lock = threading.Lock()
        self._ids: deque[str] = deque(maxlen=maxlen)
        self._lookup: set[str] = set()

    def record(self, task_id: str) -> None:
        with self._lock:
            if task_id in self._lookup:
                return
            if self._ids.maxlen is not None and len(self._ids) >= self._ids.maxlen:
                evicted = self._ids.popleft()
                self._lookup.discard(evicted)
            self._ids.append(task_id)
            self._lookup.add(task_id)

    def contains(self, task_id: str) -> bool:
        with self._lock:
            return task_id in self._lookup


class TaskCancelledError(RuntimeError):
    """Raised cooperatively when a running background task is cancelled."""


@dataclass
class TaskLogEntry:
    timestamp: str
    level: str
    message: str


@dataclass
class TaskState:
    id: str
    title: str
    status: str
    progress: int
    message: str
    result_url: str | None
    error: str | None
    created_at: str
    updated_at: str
    auto_open_result: bool = False
    detail_progress: int | None = None
    detail_message: str | None = None
    cancel_requested: bool = False
    cancelled_at: str | None = None
    logs: list[TaskLogEntry] = field(default_factory=list)
    notify_on_complete: bool = False


_TASK_REGISTRY_LOCK = threading.Lock()
_TASK_OWNERS: dict[str, "TaskManager"] = {}
_MAX_LOG_ENTRIES = 800
_MAX_LOG_MESSAGE_LENGTH = 8000
_MAX_RETAINED_FINISHED_TASKS = 100
_TERMINAL_TASK_EVENTS = {
    "succeeded": "task.completed",
    "failed": "task.failed",
    "cancelled": "task.cancelled",
}
_TERMINAL_TASK_STATUSES = frozenset(_TERMINAL_TASK_EVENTS)
_TASK_LOGGER = logging.getLogger("fuckclassroom.tasks")
_TASK_LOGGER.setLevel(logging.DEBUG)
_TASK_LOG_LEVELS = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
}


class TaskProgressReporter:
    """Callable task reporter with detail progress, logs, and cooperative cancellation."""

    def __init__(self, manager: "TaskManager", task_id: str) -> None:
        self._manager = manager
        self._task_id = task_id

    def __call__(self, progress: int, message: str) -> None:
        self.raise_if_cancelled()
        self._manager._update(self._task_id, progress=progress, message=message)

    def detail(self, progress: int, message: str) -> None:
        self.raise_if_cancelled()
        self._manager._update(
            self._task_id,
            detail_progress=max(0, min(100, int(progress))),
            detail_message=message,
        )

    def clear_detail(self) -> None:
        self.raise_if_cancelled()
        self._manager._update(self._task_id, clear_detail=True)

    def log(self, message: str, level: str = "info") -> None:
        self.raise_if_cancelled()
        self._manager._append_log(self._task_id, level, message)

    @property
    def cancel_requested(self) -> bool:
        return self._manager.is_cancel_requested(self._task_id)

    def raise_if_cancelled(self) -> None:
        if self.cancel_requested:
            raise TaskCancelledError("任务已取消")


class NamedTaskCoordinator:
    """Deduplicate active keyed jobs and keep their last task for UI recovery.

    Owned by TaskManager so jobs and reservations survive app/router reloads.
    """

    def __init__(self, manager: "TaskManager") -> None:
        self._manager = manager
        self._lock = threading.Lock()
        self._latest: dict[str, str] = {}

    def start(
        self,
        key: str,
        title: str,
        worker: Callable[[TaskProgressReporter], str | None],
    ) -> tuple[TaskState, bool]:
        with self._lock:
            previous_id = self._latest.get(key)
            if previous_id is not None:
                previous = self._manager.get(previous_id)
                if previous is not None and previous.status == "running":
                    return previous, False
            state = self._manager.start(title, worker)
            self._latest[key] = state.id
            return state, True

    def snapshot(self, *, prefix: str = "") -> dict[str, dict[str, object]]:
        with self._lock:
            latest = dict(self._latest)
        result: dict[str, dict[str, object]] = {}
        for key, task_id in latest.items():
            if prefix and not key.startswith(prefix):
                continue
            state = self._manager.as_dict(task_id)
            if state is not None:
                result[key] = state
        return result


class TaskManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tasks: dict[str, TaskState] = {}
        self._listeners: list[Callable[[dict[str, object]], None]] = []
        self._pending_events: deque[dict[str, object]] = deque()
        self._emitting_events = False
        self.named_tasks = NamedTaskCoordinator(self)
        self._terminal_counts: dict[str, int] = {
            status: 0 for status in _TERMINAL_TASK_STATUSES
        }

    def add_listener(
        self, listener: Callable[[dict[str, object]], None],
    ) -> Callable[[], None]:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)
        return lambda: self.remove_listener(listener)

    def remove_listener(self, listener: Callable[[dict[str, object]], None]) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def _queue_event_locked(
        self, event_type: str, state: TaskState, payload: dict[str, object] | None = None,
    ) -> None:
        if not self._listeners:
            return
        if payload is None:
            payload = {
                "title": state.title,
                "status": state.status,
                "progress": state.progress,
                "message": state.message,
                "detail_progress": state.detail_progress,
                "detail_message": state.detail_message,
                "result_url": state.result_url,
                "error": state.error,
                "cancel_requested": state.cancel_requested,
                "created_at": state.created_at,
                "updated_at": state.updated_at,
                "auto_open_result": state.auto_open_result,
                "notify": state.notify_on_complete,
            }
        self._pending_events.append({"type": event_type, "task_id": state.id, "payload": payload})

    def _emit_events(self) -> None:
        # A single dispatcher preserves mutation order even when a listener
        # re-enters the manager or workers report from different threads.
        with self._lock:
            if self._emitting_events or not self._pending_events:
                return
            self._emitting_events = True
        while True:
            with self._lock:
                if not self._pending_events:
                    self._emitting_events = False
                    return
                event = self._pending_events.popleft()
                listeners = tuple(self._listeners)
            for listener in listeners:
                try:
                    listener(deepcopy(event))
                except Exception:
                    _TASK_LOGGER.exception("任务事件监听器执行失败")

    def start(
        self,
        title: str,
        worker: Callable[[TaskProgressReporter], str | None],
        *,
        auto_open_result: bool = False,
        notify_on_complete: bool = False,
    ) -> TaskState:
        state = self._create_task(title, auto_open_result, notify_on_complete, "任务已创建")
        thread = threading.Thread(target=self._run, args=(state.id, worker), daemon=True)
        thread.start()
        return state

    def create_external(
        self,
        title: str,
        *,
        auto_open_result: bool = False,
        notify_on_complete: bool = False,
    ) -> TaskState:
        return self._create_task(title, auto_open_result, notify_on_complete, "RPC 任务已创建")

    def _create_task(
        self, title: str, auto_open_result: bool, notify_on_complete: bool, log_message: str,
    ) -> TaskState:
        task_id = uuid.uuid4().hex
        now = _now()
        state = TaskState(
            id=task_id,
            title=title,
            status="running",
            progress=0,
            message="准备开始",
            result_url=None,
            error=None,
            created_at=now,
            updated_at=now,
            auto_open_result=bool(auto_open_result),
            notify_on_complete=bool(notify_on_complete),
        )
        with self._lock:
            with _TASK_REGISTRY_LOCK:
                _TASK_OWNERS[task_id] = self
            self._tasks[task_id] = state
            self._queue_event_locked("task.created", state)
        self._append_log(task_id, "info", log_message)
        return state

    def update_external(
        self,
        task_id: str,
        *,
        progress: int | None = None,
        message: str | None = None,
        detail_progress: int | None = None,
        detail_message: str | None = None,
        clear_detail: bool = False,
    ) -> TaskState:
        self._require_running_external(task_id)
        self._update(
            task_id,
            progress=progress,
            message=message,
            detail_progress=detail_progress,
            detail_message=detail_message,
            clear_detail=clear_detail,
        )
        state = self.get(task_id)
        assert state is not None
        return state

    def log_external(self, task_id: str, message: str, *, level: str = "info") -> None:
        self._require_running_external(task_id)
        self._append_log(task_id, level, message)

    def complete_external(
        self,
        task_id: str,
        *,
        result_url: str | None = None,
        message: str = "任务完成",
    ) -> TaskState:
        self._require_running_external(task_id)
        self._append_log(task_id, "info", message)
        self._update(
            task_id,
            status="succeeded",
            progress=100,
            message=message,
            result_url=result_url,
            clear_detail=True,
        )
        state = self.get(task_id)
        assert state is not None
        return state

    def fail_external(self, task_id: str, error: str) -> TaskState:
        state = self.get(task_id)
        if state is None:
            raise KeyError(task_id)
        if state.status != "running":
            return state
        self._append_log(task_id, "error", error)
        self._update(
            task_id,
            status="failed",
            progress=100,
            message="任务失败",
            error=error,
            clear_detail=True,
        )
        state = self.get(task_id)
        assert state is not None
        return state

    def cancel_external(self, task_id: str) -> TaskState:
        state = self.get(task_id)
        if state is None:
            raise KeyError(task_id)
        if state.status != "running":
            return state
        self._mark_cancelled(task_id)
        state = self.get(task_id)
        assert state is not None
        return state

    def _require_running_external(self, task_id: str) -> None:
        state = self.get(task_id)
        if state is None:
            raise KeyError(task_id)
        if state.status != "running":
            raise RuntimeError(f"任务已结束：{state.status}")

    def get(self, task_id: str) -> TaskState | None:
        with self._lock:
            return self._tasks.get(task_id)

    def as_dict(self, task_id: str) -> dict[str, object] | None:
        with self._lock:
            state = self._tasks.get(task_id)
            return asdict(state) if state else None

    def list_recent(self, limit: int = 20) -> list[TaskState]:
        with self._lock:
            tasks = sorted(self._tasks.values(), key=lambda state: state.created_at, reverse=True)
            return tasks[: max(0, limit)]

    def list_for_overview(self) -> list[TaskState]:
        with self._lock:
            unfinished: list[TaskState] = []
            finished: list[TaskState] = []
            for task in self._tasks.values():
                if task.status in _TERMINAL_TASK_STATUSES:
                    finished.append(task)
                else:
                    unfinished.append(task)
            return unfinished + finished[-20:][::-1]

    def list_recent_summaries(self, limit: int = 20) -> list[dict[str, object]]:
        """Return a compact, consistent snapshot for the live task overview.

        Avoid shipping full log histories to a page that only displays the
        latest message, percentage and log count. Copy while holding the
        manager lock so each row represents a single state.
        """
        with self._lock:
            recent = sorted(
                self._tasks.values(),
                key=lambda state: state.created_at,
                reverse=True,
            )[: max(0, limit)]
            return [
                {
                    "id": state.id,
                    "title": state.title,
                    "status": state.status,
                    "progress": state.progress,
                    "message": state.message,
                    "created_at": state.created_at,
                    "updated_at": state.updated_at,
                    "logs_count": len(state.logs),
                    "cancel_requested": state.cancel_requested,
                }
                for state in recent
            ]

    def count_by_status(self, status: str) -> int:
        with self._lock:
            if status in self._terminal_counts:
                return self._terminal_counts[status]
            return sum(state.status == status for state in self._tasks.values())

    def is_cancel_requested(self, task_id: str) -> bool:
        with self._lock:
            state = self._tasks.get(task_id)
            return bool(state and state.cancel_requested)

    def cancel(self, task_id: str) -> dict[str, object]:
        with self._lock:
            state = self._tasks.get(task_id)
            if state is None:
                raise KeyError(task_id)
            if state.status != "running" or state.cancel_requested:
                return asdict(state)
            state.cancel_requested = True
            state.message = "正在取消任务"
            state.updated_at = _now()
            self._append_log_locked(state, "warning", "收到取消请求，等待当前操作到达安全取消点")
            self._queue_event_locked("task.progress", state)
            snapshot = asdict(state)
        self._emit_events()
        return snapshot

    def _run(
        self,
        task_id: str,
        worker: Callable[[TaskProgressReporter], str | None],
    ) -> None:
        reporter = TaskProgressReporter(self, task_id)
        self._append_log(task_id, "info", "后台 Worker 已启动")

        try:
            reporter.raise_if_cancelled()
            result_url = worker(reporter)
            reporter.raise_if_cancelled()
        except TaskCancelledError:
            self._mark_cancelled(task_id)
            return
        except Exception as exc:  # noqa: BLE001 - task pages should show any worker failure.
            if self.is_cancel_requested(task_id):
                self._append_log(task_id, "debug", f"取消过程中 Worker 退出：{exc}")
                self._mark_cancelled(task_id)
                return
            stack = traceback.format_exc(limit=30).strip()
            self._append_log(task_id, "error", f"{type(exc).__name__}: {exc}")
            if stack:
                self._append_log(task_id, "debug", stack)
            self._update(
                task_id,
                status="failed",
                progress=100,
                message="任务失败",
                error=str(exc),
                clear_detail=True,
            )
            return

        self._append_log(task_id, "info", "任务执行完成")
        self._update(
            task_id,
            status="succeeded",
            progress=100,
            message="任务完成",
            result_url=result_url,
            clear_detail=True,
        )

    def _mark_cancelled(self, task_id: str) -> None:
        self._append_log(task_id, "warning", "任务已在安全取消点停止")
        self._update(
            task_id,
            status="cancelled",
            message="任务已取消",
            clear_detail=True,
            cancelled_at=_now(),
        )

    def _append_log(self, task_id: str, level: str, message: str) -> None:
        with self._lock:
            state = self._tasks.get(task_id)
            if state is None:
                return
            entry = self._append_log_locked(state, level, message)
            state.updated_at = _now()
            if entry is not None:
                self._queue_event_locked(
                    "task.log", state, {"title": state.title, "entry": asdict(entry)},
                )
        self._emit_events()

    @staticmethod
    def _append_log_locked(state: TaskState, level: str, message: str) -> TaskLogEntry | None:
        normalized_level = level if level in {"debug", "info", "warning", "error"} else "info"
        normalized_message = str(message or "").strip()
        if not normalized_message:
            return None
        if len(normalized_message) > _MAX_LOG_MESSAGE_LENGTH:
            normalized_message = normalized_message[:_MAX_LOG_MESSAGE_LENGTH] + "\n…（日志已截断）"
        if state.logs and state.logs[-1].level == normalized_level and state.logs[-1].message == normalized_message:
            return None
        entry = TaskLogEntry(_now(), normalized_level, normalized_message)
        state.logs.append(entry)
        if len(state.logs) > _MAX_LOG_ENTRIES:
            del state.logs[: len(state.logs) - _MAX_LOG_ENTRIES]
        _TASK_LOGGER.log(
            _TASK_LOG_LEVELS[normalized_level],
            "[任务 %s:%s] %s",
            state.title,
            state.id[:8],
            normalized_message,
        )
        return entry

    def _update(
        self,
        task_id: str,
        *,
        status: str | None = None,
        progress: int | None = None,
        message: str | None = None,
        result_url: str | None = None,
        error: str | None = None,
        detail_progress: int | None = None,
        detail_message: str | None = None,
        clear_detail: bool = False,
        cancelled_at: str | None = None,
    ) -> None:
        with self._lock:
            state = self._tasks.get(task_id)
            if state is None:
                return
            previous_status = state.status
            previous_message = state.message
            previous_detail_message = state.detail_message
            if status is not None:
                state.status = status
            if progress is not None:
                state.progress = max(0, min(100, int(progress)))
            if message is not None:
                state.message = message
            if result_url is not None:
                state.result_url = result_url
            if error is not None:
                state.error = error
            if cancelled_at is not None:
                state.cancelled_at = cancelled_at
            if clear_detail:
                state.detail_progress = None
                state.detail_message = None
            else:
                if detail_progress is not None:
                    state.detail_progress = max(0, min(100, int(detail_progress)))
                if detail_message is not None:
                    state.detail_message = detail_message

            if message is not None and message != previous_message:
                self._append_log_locked(state, "info", message)
            if detail_message is not None and detail_message != previous_detail_message:
                self._append_log_locked(state, "debug", detail_message)
            if error is not None:
                self._append_log_locked(state, "error", error)
            state.updated_at = _now()

            became_terminal = (
                previous_status not in _TERMINAL_TASK_STATUSES
                and state.status in _TERMINAL_TASK_STATUSES
            )
            event_type = "task.progress"
            if became_terminal:
                self._terminal_counts[state.status] += 1
                event_type = _TERMINAL_TASK_EVENTS[state.status]
            self._queue_event_locked(event_type, state)

        if became_terminal:
            self._finalize_task(task_id)
        self._emit_events()

    def _finalize_task(self, task_id: str) -> None:
        with _TASK_REGISTRY_LOCK:
            if _TASK_OWNERS.get(task_id) is self:
                _TASK_OWNERS.pop(task_id, None)

        with self._lock:
            finished = sorted(
                (
                    state
                    for state in self._tasks.values()
                    if state.status in _TERMINAL_TASK_STATUSES
                ),
                key=lambda state: (state.updated_at, state.created_at),
                reverse=True,
            )
            # Timestamps are intentionally human-readable and only have
            # second precision. Keep the task that just reached a terminal
            # state even when many tasks finish within the same second; a
            # later completion may evict it normally.
            keep_other = max(0, _MAX_RETAINED_FINISHED_TASKS - 1)
            others = [state for state in finished if state.id != task_id]
            for state in others[keep_other:]:
                self._tasks.pop(state.id, None)


def cancel_registered_task(task_id: str) -> dict[str, object]:
    """Cancel a task without requiring access to the owning TaskManager instance."""
    with _TASK_REGISTRY_LOCK:
        owner = _TASK_OWNERS.get(task_id)
    if owner is None:
        raise KeyError(task_id)
    return owner.cancel(task_id)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

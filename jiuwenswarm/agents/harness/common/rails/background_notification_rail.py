# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""BackgroundTaskNotificationRail — deliver finished background-task notices
and a turn-end disposition reminder for still-running tasks.

Two injected blocks, one ephemeral ``UserMessage`` before the current user
input on every model call:

1. ``<task-notification>`` — a task finished and was never consumed. Delivered
   until the model reads it (``bash_output`` sets ``read=True``) or stops it
   (``bash_kill``), so reliability does not depend on the model's memory.

2. ``<background-task-reminder>`` — tasks still running/detached. Because the
   rail runs before EVERY model call, the call that generates the final answer
   also carries this reminder: the model must explicitly dispose of each task
   before finishing — read the result, kill it, or state in the answer that it
   keeps running (server/watch tasks). No auto-cleanup happens at final time;
   the harness only cleans up at session delete/interrupt/abort.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from openjiuwen.core.foundation.llm import UserMessage
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.common.tools.background_notifier import build_notification
from jiuwenswarm.agents.harness.common.tools.background_tasks import (
    BackgroundTask,
    list_background_tasks,
    update_background_task,
)
from jiuwenswarm.agents.harness.common.tools.background_tools import _refresh_status

logger = logging.getLogger(__name__)

# Metadata markers, following the extension-reference-context pattern in
# RuntimePromptRail: stale marked messages are filtered out on every rebuild,
# so at most one notice message exists per window.
_NOTIFICATION_MESSAGE_MARKER = "jiuwenswarm_background_task_notification"
_NOTIFICATION_MUTATOR_MARKER = "_jiuwenswarm_background_notification_mutator"

# Statuses the rail delivers. "killed" is excluded: the model already acted on
# the task, so there is nothing to nudge about.
_DELIVERABLE_STATUSES = frozenset({"completed", "failed", "exited"})
# Statuses that belong in the turn-end disposition reminder instead.
_NON_TERMINAL_STATUSES = frozenset({"running", "detached", "background", "unknown"})


def collect_pending_notifications(session_id: str | None) -> list[str]:
    """Render one <task-notification> block per unconsumed finished task."""
    if not session_id:
        return []
    blocks: list[str] = []
    for task in list_background_tasks(session_id):
        if task.status not in _DELIVERABLE_STATUSES or task.read:
            continue
        blocks.append(build_notification(task))
        if not task.notified:
            update_background_task(task.task_id, notified=True)
    return blocks


def build_pending_task_reminder(tasks: list[BackgroundTask]) -> str | None:
    """Render the turn-end disposition reminder for still-running tasks."""
    if not tasks:
        return None
    now = time.time()
    lines = [
        "<background-task-reminder>",
        "Background tasks still running for this session "
        "(do not poll them with sleep loops):",
    ]
    for task in tasks:
        elapsed = max(0, int(now - task.started_at))
        lines.append(f"  - {task.task_id} [{task.status}, {elapsed}s] {task.command[:120]}")
    lines.extend(
        [
            "If you are about to finish your answer, you must explicitly dispose "
            "of each one:",
            "  1. Need the result now -> bash_output(task_id, wait_ms=...) and "
            "include it in your answer",
            "  2. No longer needed -> bash_kill(task_id)",
            "  3. Should keep running (server/watch/long build) -> say so "
            "explicitly in your answer",
            "</background-task-reminder>",
        ]
    )
    return "\n".join(lines)


def collect_session_task_context(
    session_id: str | None,
) -> tuple[list[str], str | None]:
    """Collect (completion notifications, turn-end reminder) for a session.

    Non-terminal tasks are refreshed from the live process first, so a task
    that finished without its monitor firing moves to the notification path
    within the same model call.
    """
    if not session_id:
        return [], None
    notifications: list[str] = []
    running: list[BackgroundTask] = []
    for task in list_background_tasks(session_id):
        status = task.status
        if status in _NON_TERMINAL_STATUSES:
            status = _refresh_status(task)
        if status in _DELIVERABLE_STATUSES:
            if not task.read:
                notifications.append(build_notification(task))
                if not task.notified:
                    update_background_task(task.task_id, notified=True)
        elif status in _NON_TERMINAL_STATUSES:
            running.append(task)
        # killed/lost: the model already acted or the state is unrecoverable;
        # nothing to deliver.
    return notifications, build_pending_task_reminder(running)


class BackgroundTaskNotificationRail(DeepAgentRail):
    """Inject <task-notification> blocks before the current user input."""

    # Lower runs first (AgentCallbackManager sorts ascending). 6 puts this rail
    # right after RuntimePromptRail (5) so the notice mutator is registered
    # last and lands closest to the current user input, before the generic
    # default-priority rails get a chance to add their own mutators.
    priority = 6

    def __init__(self, session_id: str | None = None) -> None:
        super().__init__()
        self._fallback_session_id = session_id

    @staticmethod
    def _resolve_session_id(ctx: AgentCallbackContext) -> str | None:
        session = getattr(ctx, "session", None)
        if session is not None:
            get_session_id = getattr(session, "get_session_id", None)
            if callable(get_session_id):
                try:
                    session_id = get_session_id()
                except Exception:
                    session_id = None
                if session_id:
                    return str(session_id)
            session_id = getattr(session, "session_id", None)
            if session_id:
                return str(session_id)
        return None

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        session_id = self._resolve_session_id(ctx) or self._fallback_session_id
        notifications, reminder = collect_session_task_context(session_id)
        blocks = list(notifications)
        if reminder:
            blocks.append(reminder)

        context = getattr(ctx, "context", None)
        mutators = getattr(context, "_window_mutators", None)
        if not isinstance(mutators, list):
            if blocks:
                logger.warning(
                    "[BackgroundTaskNotificationRail] context window mutators unavailable; "
                    "skip %d task notification(s) for session=%s",
                    len(blocks),
                    session_id,
                )
            return

        # Drop registrations from a previous pass, then re-add only if there
        # is something to deliver this call.
        mutators[:] = [
            mutator
            for mutator in mutators
            if not bool(getattr(mutator, _NOTIFICATION_MUTATOR_MARKER, False))
        ]
        if not blocks:
            return

        rendered = "\n\n".join(blocks)

        async def inject_notifications(_context: Any, window: Any) -> Any:
            messages = [
                message
                for message in list(getattr(window, "context_messages", []) or [])
                if not bool(
                    (getattr(message, "metadata", {}) or {}).get(
                        _NOTIFICATION_MESSAGE_MARKER
                    )
                )
            ]
            insert_at = len(messages)
            for index in range(len(messages) - 1, -1, -1):
                if isinstance(messages[index], UserMessage):
                    insert_at = index
                    break
            messages.insert(
                insert_at,
                UserMessage(
                    content=rendered,
                    metadata={_NOTIFICATION_MESSAGE_MARKER: True},
                ),
            )
            model_copy = getattr(window, "model_copy", None)
            if callable(model_copy):
                return model_copy(update={"context_messages": messages})
            window.context_messages = messages
            return window

        setattr(inject_notifications, _NOTIFICATION_MUTATOR_MARKER, True)
        mutators.insert(0, inject_notifications)
        logger.debug(
            "[BackgroundTaskNotificationRail] delivering %d task notification(s) "
            "for session=%s",
            len(blocks),
            session_id,
        )


__all__ = [
    "BackgroundTaskNotificationRail",
    "build_pending_task_reminder",
    "collect_pending_notifications",
    "collect_session_task_context",
]

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""BackgroundTaskNotificationRail — deliver finished background-task notices.

A background task that finishes while the agent is busy cannot push to the
frontend or wake the model. This rail delivers a Claude-Code-style
``<task-notification>`` at the next model-call boundary instead: a context
window mutator inserts one ephemeral ``UserMessage`` right before the current
user input, containing the notices of every session task that reached a
terminal state and has not been consumed yet.

Delivery repeats on every model call until the task is consumed — the model
reads it (``bash_output`` sets ``read=True``), stops it (``bash_kill``), or
dismisses the list (``bash_list``). Reliability therefore does not depend on
the model remembering that a detached task exists; the harness guarantees the
notice is in every window until it is resolved.
"""

from __future__ import annotations

import logging
from typing import Any

from openjiuwen.core.foundation.llm import UserMessage
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.common.tools.background_notifier import build_notification
from jiuwenswarm.agents.harness.common.tools.background_tasks import (
    list_background_tasks,
    update_background_task,
)

logger = logging.getLogger(__name__)

# Metadata markers, following the extension-reference-context pattern in
# RuntimePromptRail: stale marked messages are filtered out on every rebuild,
# so at most one notice message exists per window.
_NOTIFICATION_MESSAGE_MARKER = "jiuwenswarm_background_task_notification"
_NOTIFICATION_MUTATOR_MARKER = "_jiuwenswarm_background_notification_mutator"

# Statuses the rail delivers. "killed" is excluded: the model already acted on
# the task, so there is nothing to nudge about.
_DELIVERABLE_STATUSES = frozenset({"completed", "failed", "exited"})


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
        blocks = collect_pending_notifications(session_id)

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
    "collect_pending_notifications",
]

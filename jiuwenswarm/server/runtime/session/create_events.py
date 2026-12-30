# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Dispatch session.create after ID allocation and before the first metadata write."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from openjiuwen.core.events import Event, SessionContext

from jiuwenswarm.extensions_v2.event_types.session_create import (
    SESSION_CREATE_EVENT,
    SessionCreateDenied,
    SessionCreateEventInput,
)
from jiuwenswarm.runtime.session_provisioner import SessionCreateInput, SessionProvisionError


@dataclass(slots=True)
class CreationMetadata:
    """Changes bound to one session.create attempt before its first save."""

    context: SessionContext
    extension_data: dict[str, Any] = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    active: bool = True


_pending_metadata: ContextVar[CreationMetadata | None] = ContextVar("pending_session_metadata", default=None)


def pending_metadata(session_id: str) -> CreationMetadata | None:
    """Return only the current attempt, including across nested event dispatch."""
    pending = _pending_metadata.get()
    if pending is None or not pending.active or pending.context.session_id != session_id:
        return None
    return pending


def stage_metadata(session_id: str, fields: dict) -> bool:
    """Keep writes in this creation attempt until the entire handler chain agrees."""
    pending = pending_metadata(session_id)
    if pending is None:
        return False
    pending.extension_data.update(fields)
    return True


def select_create_handler(
    source: SessionCreateInput, mode: str, work_mode: str,
) -> Callable[[str, str], Awaitable[CreationMetadata]] | None:
    """Select matching subscriptions before claiming a new session ID."""
    from jiuwenswarm.extensions_v2.assembly import get_extension_bus

    bus = get_extension_bus()
    if bus is None or not bus.has_create_subscribers(mode, work_mode):
        return None

    async def before_create(session_id: str, project_dir: str) -> CreationMetadata:
        context = SessionContext(
            session_id=session_id,
            cwd=project_dir or None,
            metadata={"channel_id": source.channel_id, "user_id": source.user_id},
        )
        data = SessionCreateEventInput(mode, work_mode)
        pending = CreationMetadata(context)
        token = _pending_metadata.set(pending)
        try:
            decision = await bus.trigger(Event(SESSION_CREATE_EVENT, data), context)
        except Exception as exc:
            raise SessionProvisionError("session.create handler failed", code="SESSION_CREATE_FAILED") from exc
        finally:
            # A child task can retain a copy of the ContextVar after reset.
            pending.active = False
            _pending_metadata.reset(token)
        if isinstance(decision, SessionCreateDenied):
            raise SessionProvisionError(decision.deny, code="SESSION_CREATE_DENIED")
        if decision is not True:
            raise SessionProvisionError("invalid session.create result", code="SESSION_CREATE_FAILED")
        return pending

    return before_create

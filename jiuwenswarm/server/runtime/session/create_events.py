# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Dispatch session.create after ID allocation and before the first metadata write."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextvars import ContextVar

from openjiuwen.core.events import Event, SessionContext

from jiuwenswarm.extensions_v2.event_types.session_create import (
    SESSION_CREATE_EVENT,
    SessionCreateDenied,
    SessionCreateEventInput,
)
from jiuwenswarm.runtime.session_provisioner import SessionCreateInput, SessionProvisionError


_pending_metadata: ContextVar[tuple[str, dict] | None] = ContextVar("pending_session_metadata", default=None)


def stage_metadata(session_id: str, fields: dict) -> bool:
    """Keep writes in this creation attempt until the entire handler chain agrees."""
    pending = _pending_metadata.get()
    if pending is None or pending[0] != session_id:
        return False
    pending[1].update(fields)
    return True


def select_create_handler(
    source: SessionCreateInput, mode: str, work_mode: str,
) -> Callable[[str, str], Awaitable[dict]] | None:
    """Select matching subscriptions before claiming a new session ID."""
    from jiuwenswarm.extensions_v2.assembly import get_extension_bus

    bus = get_extension_bus()
    if bus is None or not bus.has_create_subscribers(mode, work_mode):
        return None

    async def before_create(session_id: str, project_dir: str) -> dict:
        context = SessionContext(
            session_id=session_id,
            cwd=project_dir or None,
            metadata={"channel_id": source.channel_id, "user_id": source.user_id},
        )
        data = SessionCreateEventInput(mode, work_mode)
        fields = {}
        token = _pending_metadata.set((session_id, fields))
        try:
            decision = await bus.trigger(Event(SESSION_CREATE_EVENT, data), context)
        except Exception as exc:
            raise SessionProvisionError("session.create handler failed", code="SESSION_CREATE_FAILED") from exc
        finally:
            _pending_metadata.reset(token)
        if isinstance(decision, SessionCreateDenied):
            raise SessionProvisionError(decision.deny, code="SESSION_CREATE_DENIED")
        if decision is not True:
            raise SessionProvisionError("invalid session.create result", code="SESSION_CREATE_FAILED")
        return fields

    return before_create

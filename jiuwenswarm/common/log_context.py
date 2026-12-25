# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Request-scoped ids used by jiuwenswarm log lines.

Bind on the task that handles the request. ``asyncio.create_task`` copies the
context at creation time, so a later bind or reset on the parent does not
change an already running child. Startup logs and logs before a session id
exists stay ``<nosid>`` in :func:`current_log_session_id`; the correlation
column of a log line (:func:`correlation_keys`) is simply empty there.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import NamedTuple

NO_SESSION_ID = "<nosid>"

# Trace id openjiuwen reports when no trace is bound to the context.
_OPENJIUWEN_DEFAULT_TRACE_ID = "default_trace_id"

log_session_id: ContextVar[str] = ContextVar("log_session_id", default="")
log_request_id: ContextVar[str] = ContextVar("log_request_id", default="")


def set_log_session_id(session_id: str | None) -> Token[str]:
    """Bind the session id that log filters should print. Empty becomes unbound."""
    return log_session_id.set(session_id or "")


def reset_log_session_id(token: Token[str]) -> None:
    """Restore the previous log session id."""
    log_session_id.reset(token)


def set_log_request_id(request_id: str | None) -> Token[str]:
    """Bind the id of the request being handled. Empty becomes unbound."""
    return log_request_id.set(str(request_id or "").strip())


def reset_log_request_id(token: Token[str]) -> None:
    """Restore the previous request id."""
    log_request_id.reset(token)


def current_log_session_id() -> str:
    """Return the bound session id, or ``<nosid>`` when unset/empty."""
    value = log_session_id.get()
    return value if value else NO_SESSION_ID


def bind_log_session(session_id: str | None) -> tuple[Token[str], str | None]:
    """Bind jiuwenswarm logs and, when non-empty, the openjiuwen trace id.

    The returned trace id is the previous openjiuwen value, or ``None`` when
    this call did not change it (empty session id).
    """
    sid = str(session_id or "").strip()
    token = set_log_session_id(sid)
    if not sid:
        return token, None
    from openjiuwen.core.common.logging import get_session_id, set_session_id

    previous = get_session_id() or _OPENJIUWEN_DEFAULT_TRACE_ID
    set_session_id(sid)
    return token, previous


def unbind_log_session(token: Token[str], previous_trace_id: str | None) -> None:
    """Restore both log contexts captured by ``bind_log_session``."""
    reset_log_session_id(token)
    if previous_trace_id is None:
        return
    from openjiuwen.core.common.logging import set_session_id

    set_session_id(previous_trace_id)


class LogRequestContext(NamedTuple):
    """What :func:`bind_log_request` bound, for :func:`unbind_log_request` to restore."""

    session_token: Token[str]
    request_token: Token[str]
    previous_trace_id: str | None


def bind_log_request(session_id: str | None, request_id: str | None = None) -> LogRequestContext:
    """Bind the ids of the request being handled to the logs written while handling it."""
    session_token, previous_trace_id = bind_log_session(session_id)
    return LogRequestContext(session_token, set_log_request_id(request_id), previous_trace_id)


def unbind_log_request(context: LogRequestContext) -> None:
    """Restore the log context as it was before :func:`bind_log_request`."""
    reset_log_request_id(context.request_token)
    unbind_log_session(context.session_token, context.previous_trace_id)


def correlation_keys() -> str:
    """Return the correlation column of a jiuwenswarm log line.

    Keys without a value are left out, so the column is empty outside a
    request: ``session_id=... request_id=...``. ``trace_id`` is added when
    openjiuwen's trace id is bound and differs from the session id, which
    happens while code runs on behalf of another member of a team.
    """
    keys = []
    session_id = log_session_id.get()
    request_id = log_request_id.get()
    if not session_id and not request_id:
        session_id, request_id = _gateway_log_ids()
    if session_id:
        keys.append(f"session_id={session_id}")
    if request_id:
        keys.append(f"request_id={request_id}")
    trace_id = _openjiuwen_trace_id()
    if trace_id and trace_id != session_id:
        keys.append(f"trace_id={trace_id}")
    return " ".join(keys)


def _openjiuwen_trace_id() -> str:
    """Return openjiuwen's trace id, or an empty string when none is bound.

    openjiuwen is only consulted when it is already loaded: importing this
    module and writing a log line must not load openjiuwen.
    """
    openjiuwen_logging = sys.modules.get("openjiuwen.core.common.logging")
    get_session_id = getattr(openjiuwen_logging, "get_session_id", None)
    if get_session_id is None:
        return ""
    trace_id = get_session_id()
    if not trace_id or trace_id == _OPENJIUWEN_DEFAULT_TRACE_ID:
        return ""
    return str(trace_id)


def _gateway_log_ids() -> tuple[str, str]:
    """Return the ids of the message the gateway package is handling, empty when there is none.

    The gateway package handles messages in consumer loops of its own and binds the ids of
    the current message itself (``agent_gateway.common.log_context``). It is only read when
    the package has been loaded, so no code has to import it for a log line.
    """
    gateway_context = sys.modules.get("agent_gateway.common.log_context")
    if gateway_context is None:
        return "", ""
    return gateway_context.current_log_ids()


@contextmanager
def log_request_scope(session_id: str | None, request_id: str | None = None) -> Iterator[None]:
    """Bind the ids of the request being handled to the logs written inside the block.

    For code that receives the ids with the data it handles (a frame to send, a push, a
    completion message) instead of running inside the request's own task. The ids are
    unbound when the block ends, also when it ends with an exception.
    """
    context = bind_log_request(session_id, request_id)
    try:
        yield
    finally:
        unbind_log_request(context)

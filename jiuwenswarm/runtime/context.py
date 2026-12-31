# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Task-local access to the Runtime currently executing an agent request."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import TYPE_CHECKING

from jiuwenswarm.common.schema.chat_params import ChatParamsSnapshot
from dataclasses import dataclass

from jiuwenswarm.common.request_ext import safe_ext_copy

if TYPE_CHECKING:
    from jiuwenswarm.runtime.service import AgentRuntime
    from jiuwenswarm.server.runtime.agent_manager import AgentManager


@dataclass(frozen=True, slots=True)
class RuntimeExecutionContext:
    """Runtime ownership inherited by child asyncio tasks for one execution."""

    runtime: AgentRuntime
    agent_manager: AgentManager


_CURRENT_RUNTIME_CONTEXT: ContextVar[RuntimeExecutionContext | None] = ContextVar(
    "jiuwenswarm_runtime_execution_context",
    default=None,
)


current_chat_params: ContextVar[ChatParamsSnapshot | None] = ContextVar("current_chat_params", default=None)
@dataclass(frozen=True, slots=True)
class RequestExtSnapshot:
    session_id: str
    request_id: str
    values: dict[str, str]


current_request_ext: ContextVar[RequestExtSnapshot | None] = ContextVar(
    "current_request_ext", default=None,
)


@contextmanager
def chat_params_scope(snapshot: ChatParamsSnapshot | None) -> Iterator[None]:
    """Restore the parent request on return, cancellation or a stream yield."""
    token = current_chat_params.set(snapshot)
    try:
        yield
    finally:
        current_chat_params.reset(token)


@contextmanager
def request_ext_scope(ext: object, *, session_id: str = "", request_id: str = "") -> Iterator[None]:
    """Bind one bounded, safe request-ext snapshot for the current task."""
    snapshot = RequestExtSnapshot(
        session_id=session_id,
        request_id=request_id,
        values=safe_ext_copy(ext if isinstance(ext, dict) else None),
    )
    token = current_request_ext.set(snapshot)
    try:
        yield
    finally:
        current_request_ext.reset(token)


def set_runtime_context(
    runtime: AgentRuntime,
    agent_manager: AgentManager,
) -> Token[RuntimeExecutionContext | None]:
    """Bind one Runtime execution and return the token required for reset."""

    return _CURRENT_RUNTIME_CONTEXT.set(
        RuntimeExecutionContext(runtime=runtime, agent_manager=agent_manager)
    )


def reset_runtime_context(token: Token[RuntimeExecutionContext | None]) -> None:
    """Restore the previous task-local Runtime execution."""

    _CURRENT_RUNTIME_CONTEXT.reset(token)


def get_runtime_context() -> RuntimeExecutionContext | None:
    """Return the current task-local Runtime execution, if one is active."""

    return _CURRENT_RUNTIME_CONTEXT.get()


def get_current_runtime() -> AgentRuntime | None:
    context = get_runtime_context()
    return context.runtime if context is not None else None


def get_current_agent_manager() -> AgentManager | None:
    """Return the Manager bound on the current Runtime execution slice.

    多租户下 Manager 由 ``AgentRuntime`` 局部持有，经 ``set_runtime_context``
    传给下游；不为 Manager 单独维护请求级 ContextVar。
    """

    context = get_runtime_context()
    return context.agent_manager if context is not None else None


__all__ = [
    "RuntimeExecutionContext",
    "chat_params_scope",
    "current_chat_params",
    "current_request_ext",
    "request_ext_scope",
    "get_current_agent_manager",
    "get_current_runtime",
    "get_runtime_context",
    "reset_runtime_context",
    "set_runtime_context",
]

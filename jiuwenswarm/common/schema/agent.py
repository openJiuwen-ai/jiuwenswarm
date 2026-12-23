# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Shared agent models with JiuwenSwarm-owned request methods."""

from __future__ import annotations

from dataclasses import dataclass, field

from e2a.agent_models import (  # noqa: F401
    AgentRef,
    AgentRequest as ProtocolAgentRequest,
    AgentResponse,
    AgentResponseChunk,
    PermissionContext,
)

from jiuwenswarm.common.schema.chat_params import ChatParamsSnapshot
from jiuwenswarm.common.schema.message import ReqMethod


@dataclass
class AgentRequest(ProtocolAgentRequest):
    """Shared request fields with the local method type used by dispatch."""

    req_method: ReqMethod | str | None = None
    # Server-local only. None for live dispatch, () for cold resume, (old, new) for a rotated Skill intent.
    approval_handoff: tuple[int, ...] | None = field(default=None, init=False, repr=False, compare=False)
    # Server-local only. Inbound transports populate params, never this lease.
    trusted_chat_params: ChatParamsSnapshot | None = field(default=None, repr=False, compare=False)


__all__ = [
    "AgentRef",
    "AgentRequest",
    "AgentResponse",
    "AgentResponseChunk",
    "PermissionContext",
    "ReqMethod",
]

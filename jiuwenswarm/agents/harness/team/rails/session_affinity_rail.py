# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Per-member session affinity for Team model calls.

The Team leader keeps the product-session header. Each teammate gets its own
member-scoped value: the context-overlap measurement shows that members do not
inherit the leader's conversation prefix, so pinning every member to the
leader's deployment adds load without a matching KV-cache benefit.
"""

from __future__ import annotations

import logging
from typing import Any

from openjiuwen.core.foundation.llm import Model
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.common.session_affinity import (
    SESSION_AFFINITY_HEADER,
    derive_session_affinity_value,
    pop_session_affinity_scope,
    push_session_affinity_scope,
    resolve_session_scope,
)

logger = logging.getLogger(__name__)


class SessionAffinityRail(DeepAgentRail):
    """Install a member-scoped ``x-workswarm-session-id`` before model calls."""

    # Before runtime model identity (5); after model planning (90).
    priority = 4

    def __init__(self, session_id: str, member_identity: str) -> None:
        super().__init__()
        self.session_id = session_id
        self.member_identity = member_identity
        self._scope = resolve_session_scope(
            f"{session_id}:member:{member_identity}"
        )
        self._header_value = derive_session_affinity_value(self._scope)
        self._tokens: list[Any] = []
        self._signature: tuple[int, int, str] | None = None

    async def before_model_call(self, ctx: Any) -> None:
        self._tokens.append(push_session_affinity_scope(self._scope))

        agent = getattr(ctx, "agent", None)
        if agent is None:
            return
        llm = agent.get_llm()
        model_client_config = getattr(llm, "model_client_config", None)
        if model_client_config is None or not hasattr(model_client_config, "model_copy"):
            return
        signature = (
            id(llm),
            id(llm.model_config),
            self._header_value,
        )
        if self._signature == signature:
            return
        # The Team spec may carry the leader's product-session header; the
        # member value must replace it, not be skipped as a user-supplied one.
        custom_headers = dict(
            getattr(model_client_config, "custom_headers", None) or {}
        )
        custom_headers[SESSION_AFFINITY_HEADER] = self._header_value
        updated_config = model_client_config.model_copy(
            update={"custom_headers": custom_headers}
        )
        updated_llm = Model(
            model_client_config=updated_config,
            model_config=llm.model_config,
        )
        self._signature = (
            id(updated_llm),
            id(updated_llm.model_config),
            self._header_value,
        )
        agent.set_llm(updated_llm)

    async def after_model_call(self, ctx: Any) -> None:
        if self._tokens:
            pop_session_affinity_scope(self._tokens.pop())


__all__ = ["SessionAffinityRail"]
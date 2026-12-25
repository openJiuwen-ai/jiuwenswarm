"""Adapter protocol base for Extensions V2 on dev-stable."""

from __future__ import annotations

import logging
from typing import Any, ClassVar

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse

logger = logging.getLogger(__name__)


def parse_int_param(
    params: dict[str, Any] | None,
    key: str,
    default: int,
    *,
    minimum: int,
    maximum: int,
) -> int:
    """Leniently parse an integer parameter and clamp it to [minimum, maximum]."""
    value = default
    raw = (params or {}).get(key)
    if isinstance(raw, int) and not isinstance(raw, bool):
        value = raw
    elif isinstance(raw, float) and raw.is_integer():
        value = int(raw)
    elif isinstance(raw, str) and raw.strip().isdigit():
        value = int(raw.strip())
    return max(minimum, min(value, maximum))


def build_error_response(
    request: AgentRequest,
    error: str,
    code: str = "INTERNAL_ERROR",
    *,
    ok: bool = False,
    extra: dict[str, Any] | None = None,
) -> AgentResponse:
    """Map an error/failure to a uniform failed AgentResponse."""
    payload: dict[str, Any] = {"error": str(error), "code": code}
    if extra:
        payload.update(extra)
    return AgentResponse(
        request_id=request.request_id,
        channel_id=request.channel_id,
        ok=ok,
        payload=payload,
        metadata=request.metadata,
    )


class GatewayAdapter:
    """Base class for a business-domain adapter."""

    methods: ClassVar[frozenset[str]] = frozenset()

    async def handle(self, request: AgentRequest) -> AgentResponse:
        raise NotImplementedError(f"{type(self).__name__} must implement handle(request)")


class AdapterRegistry:
    """method -> adapter registry."""

    def __init__(self) -> None:
        self._handlers: dict[str, GatewayAdapter] = {}

    def register(self, adapter: GatewayAdapter) -> None:
        for method in adapter.methods:
            self._handlers[method] = adapter

    def get(self, method: str | None) -> GatewayAdapter | None:
        return self._handlers.get(method) if method else None

    def contains(self, method: str | None) -> bool:
        return self.get(method) is not None

    def methods(self) -> frozenset[str]:
        return frozenset(self._handlers)

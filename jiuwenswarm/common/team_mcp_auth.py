# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""MCP authorization owned by an enterprise Team interaction round."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from jiuwenswarm.common.mcp_dynamic_token_patch import InstanceCredentials
    from jiuwenswarm.enterprise.config.config_provider import AgentConfigResult


@dataclass(frozen=True)
class TeamGateway:
    name: str
    url: str = field(repr=False)
    token_url: str
    ssl_verify: bool


@dataclass(frozen=True)
class TeamMcpTurn:
    gateways: tuple[TeamGateway, ...]
    user: str = field(repr=False)
    actor: InstanceCredentials | None = field(repr=False)
    tenant: str | None = None

    def gateway(self, name: str, url: str) -> TeamGateway | None:
        for gateway in self.gateways:
            if (gateway.name, gateway.url) == (name, url):
                return gateway
        return None


_worker_turn: ContextVar[Callable[[], TeamMcpTurn | None] | None] = ContextVar("team_mcp_worker", default=None)


def team_mcp_turn_from_config(
    resolved: AgentConfigResult,
    metadata: dict[str, Any] | None,
    *,
    tenant_key: str | None,
) -> TeamMcpTurn | None:
    """Trust only routed Manager templates. Local connectors cannot nominate a token endpoint."""
    from jiuwenswarm.common.mcp_dynamic_token_patch import (
        InstanceCredentials, apply_mcp_dynamic_token_patch, extract_dispatched_credentials,
        validated_user_authorization,
    )
    from jiuwenswarm.common.mcp_config import extract_enabled_mcp_server_entries, resolve_managed_mcp_url

    policy = getattr(resolved, "policy", None)
    if policy is None:
        return None
    gateways = []
    # This snapshot is taken before resolve_team_config merges user-selected connectors.
    for entry in extract_enabled_mcp_server_entries(resolved.config, use_config_snapshot=True):
        name = str(entry.get("name") or "").strip()
        url = str(entry.get("url") or "").strip()
        endpoint = str(entry.get("dynamic_token_url") or "").strip()
        transport = str(entry.get("transport") or "").strip().lower()
        if not endpoint or transport not in ("sse", "http", "streamable-http", "streamable_http"):
            continue
        server_url = resolve_managed_mcp_url(name, url)
        if server_url:
            gateways.append(TeamGateway(name, server_url, endpoint, entry.get("ssl_verify") is not False))
    if not gateways:
        return None
    apply_mcp_dynamic_token_patch()
    ext = (metadata or {}).get("ext")
    user = validated_user_authorization(ext.get("X-User-Token")) if isinstance(ext, dict) else ""
    pair = extract_dispatched_credentials(policy)
    actor = InstanceCredentials(pair["client_id"], pair["client_secret"]) if pair else None
    return TeamMcpTurn(tuple(gateways), user, actor, tenant_key)


def current_team_mcp_turn() -> TeamMcpTurn | None:
    resolver = _worker_turn.get()
    return resolver() if resolver is not None else None


def team_mcp_turn_source() -> Callable[[], TeamMcpTurn | None] | None:
    return _worker_turn.get()


@contextmanager
def team_mcp_worker(resolver: Callable[[], TeamMcpTurn | None] | None) -> Iterator[None]:
    """Let tasks started here follow their admitted round; discard the initial request snapshot."""
    worker_token = _worker_turn.set(resolver)
    try:
        yield
    finally:
        _worker_turn.reset(worker_token)

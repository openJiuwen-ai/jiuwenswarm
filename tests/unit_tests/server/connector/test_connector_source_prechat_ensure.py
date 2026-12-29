# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Enterprise connector sources must be visible before the first chat."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions.sdk.connector_source import (
    ConnectorSourceConfig,
    ConnectorSourceExtension,
    ConnectorSourceProvider,
)
from jiuwenswarm.extensions.swarm_connector_hub.constants import (
    OPENJIUWEN_HUB_PROVIDER_TYPE,
    OPENJIUWEN_HUB_SOURCE_ID,
)
from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module
from jiuwenswarm.server.runtime.connector.manager import ConnectorSourceManager
from jiuwenswarm.server.runtime.connector.registry import ConnectorSourceRegistry


def _source_request(method: ReqMethod, params: dict | None = None) -> AgentRequest:
    return AgentRequest(
        request_id="req-connector-prechat",
        channel_id="web",
        session_id="sess-prechat",
        req_method=method,
        params=params or {},
        is_stream=False,
        metadata={
            "routing": {
                "group_id": "g1",
                "bot_id": "bot-1",
                "user_id": "u1",
            }
        },
    )


def _bound_source_config() -> list[dict]:
    return [
        {
            "kind": "connector",
            "enabled": True,
            "source_entry": {
                "source_id": "rd-east",
                "provider_type": "openjiuwen-hub",
                "enabled": True,
            },
        }
    ]


def _disabled_source_config() -> list[dict]:
    return [
        {
            "kind": "connector",
            "enabled": False,
            "source_entry": {
                "source_id": "rd-east",
                "provider_type": "openjiuwen-hub",
                "enabled": True,
            },
        }
    ]


def _bound_connector_sources() -> list[dict]:
    return [
        {
            "source_id": "rd-east",
            "provider_type": "openjiuwen-hub",
            "enabled": True,
        }
    ]


def _mock_apply(
    manager: ConnectorSourceManager,
    monkeypatch: pytest.MonkeyPatch,
    *,
    source_count: int = 1,
):
    """Stub apply while still recording the fingerprint a real apply would write."""

    async def apply(extension_config):
        raw_sources: list[dict] = []
        present = False
        for record in extension_config or []:
            if not isinstance(record, dict):
                continue
            custom = record.get("custom_config")
            if not isinstance(custom, dict) or "connector_sources" not in custom:
                continue
            present = True
            configured = custom.get("connector_sources") or []
            raw_sources.extend(item for item in configured if isinstance(item, dict))
        if present:
            manager._enterprise_connector_source_fingerprint = (
                manager._connector_sources_fingerprint(raw_sources)
            )
        return {"applied": present, "source_count": source_count}

    mocked = AsyncMock(side_effect=apply)
    monkeypatch.setattr(manager, "apply_connector_source_configs", mocked)
    return mocked


class _StubProvider(ConnectorSourceProvider):
    def __init__(self, source_id: str, provider_type: str = "openjiuwen-hub") -> None:
        self.source_id = source_id
        self.provider_type = provider_type
        self.display_name = source_id
        self.capabilities = frozenset({"search", "get_artifact"})

    async def search(self, request, context):
        del request, context
        raise NotImplementedError

    async def get_artifact(self, connector_ref, version_id, context):
        del connector_ref, version_id, context
        raise NotImplementedError


class _StubExtension(ConnectorSourceExtension):
    def __init__(
        self,
        provider_type: str,
        *,
        default_source_id: str | None = None,
    ) -> None:
        self.provider_type = provider_type
        self._default_source_id = default_source_id

    async def initialize(self, config) -> None:
        del config
        return None

    async def shutdown(self) -> None:
        return None

    def create_provider(self, config: ConnectorSourceConfig) -> ConnectorSourceProvider:
        return _StubProvider(config.source_id, provider_type=config.provider_type)

    def default_source_config(self) -> ConnectorSourceConfig | None:
        if not self._default_source_id:
            return None
        return ConnectorSourceConfig(
            source_id=self._default_source_id,
            provider_type=self.provider_type,
            capabilities=frozenset({"search", "get_artifact"}),
        )


def _patch_hub_extension(monkeypatch: pytest.MonkeyPatch) -> None:
    hub_ext = _StubExtension(
        OPENJIUWEN_HUB_PROVIDER_TYPE,
        default_source_id=OPENJIUWEN_HUB_SOURCE_ID,
    )
    monkeypatch.setattr(
        ConnectorSourceManager,
        "_list_extensions",
        staticmethod(lambda: [hub_ext]),
    )
    monkeypatch.setattr(
        ConnectorSourceManager,
        "_get_extension",
        staticmethod(
            lambda provider_type: hub_ext
            if provider_type == OPENJIUWEN_HUB_PROVIDER_TYPE
            else None
        ),
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.connector.manager._is_enterprise",
        lambda: True,
    )


@pytest.mark.asyncio
async def test_ensure_applies_bound_sources_before_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = ConnectorSourceManager()
    apply = _mock_apply(manager, monkeypatch)
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.load_effective_enterprise_config",
        AsyncMock(return_value=SimpleNamespace(source_config=_bound_source_config())),
    )

    await manager.ensure_enterprise_connector_sources(
        _source_request(ReqMethod.MCP_SOURCES_PROVIDERS)
    )

    apply.assert_awaited_once_with(
        [
            {
                "custom_config": {
                    "connector_sources": [
                        {
                            "source_id": "rd-east",
                            "provider_type": "openjiuwen-hub",
                            "enabled": True,
                        }
                    ]
                }
            }
        ]
    )


@pytest.mark.asyncio
async def test_ensure_does_not_reapply_unchanged_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = ConnectorSourceManager()
    apply = _mock_apply(manager, monkeypatch)
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.load_effective_enterprise_config",
        AsyncMock(return_value=SimpleNamespace(source_config=_bound_source_config())),
    )
    request = _source_request(ReqMethod.MCP_LIST)

    await manager.ensure_enterprise_connector_sources(request)
    await manager.ensure_enterprise_connector_sources(request)

    apply.assert_awaited_once()


@pytest.mark.asyncio
async def test_ensure_clears_sources_when_connector_kind_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = ConnectorSourceManager()
    load = AsyncMock(
        side_effect=[
            SimpleNamespace(source_config=_bound_source_config()),
            SimpleNamespace(source_config=_disabled_source_config()),
            SimpleNamespace(source_config=_disabled_source_config()),
        ]
    )
    apply = _mock_apply(manager, monkeypatch, source_count=0)
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.load_effective_enterprise_config",
        load,
    )
    request = _source_request(ReqMethod.MCP_SOURCES_PROVIDERS)

    await manager.ensure_enterprise_connector_sources(request)
    await manager.ensure_enterprise_connector_sources(request)
    await manager.ensure_enterprise_connector_sources(request)

    assert apply.await_count == 2
    apply.assert_any_await([{"custom_config": {"connector_sources": []}}])


@pytest.mark.asyncio
async def test_ensure_leaves_registry_when_connector_kind_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = ConnectorSourceManager()
    apply = _mock_apply(manager, monkeypatch)
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.load_effective_enterprise_config",
        AsyncMock(
            return_value=SimpleNamespace(
                source_config=[{"kind": "skill", "enabled": True}]
            )
        ),
    )

    await manager.ensure_enterprise_connector_sources(
        _source_request(ReqMethod.MCP_SOURCES_PROVIDERS)
    )

    apply.assert_not_awaited()


@pytest.mark.asyncio
async def test_ensure_is_noop_outside_enterprise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = ConnectorSourceManager()
    load = AsyncMock()
    apply = _mock_apply(manager, monkeypatch)
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: False)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.load_effective_enterprise_config",
        load,
    )

    await manager.ensure_enterprise_connector_sources(
        _source_request(ReqMethod.MCP_SOURCES_PROVIDERS)
    )

    load.assert_not_awaited()
    apply.assert_not_awaited()


@pytest.mark.asyncio
async def test_mcp_sources_providers_hydrates_registry_before_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    swarm = interface_module.JiuWenSwarm()
    connector_manager = swarm._ensure_connector_source_manager()
    connector_manager.ensure_enterprise_connector_sources = AsyncMock()
    plaza_request = _source_request(ReqMethod.MCP_SOURCES_PROVIDERS)

    async def execute_after_hydrate(
        _method,
        *,
        services,
        params,
        metadata=None,
        manager=None,
        request=None,
    ):
        del _method, services, params, metadata, manager, request
        connector_manager.ensure_enterprise_connector_sources.assert_awaited_once_with(
            plaza_request
        )
        return True, {"type": "list", "providers": []}

    execute = AsyncMock(side_effect=execute_after_hydrate)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.mcp.ops_dispatch.execute_mcp_method",
        execute,
    )

    response = await swarm._handle_mcp_request(plaza_request)

    assert response is not None
    assert response.ok is True
    connector_manager.ensure_enterprise_connector_sources.assert_awaited_once_with(
        plaza_request
    )
    execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_ensure_skips_reapply_after_chat_path_apply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Chat apply must record the fingerprint so the first plaza RPC keeps Providers."""
    manager = ConnectorSourceManager()
    _patch_hub_extension(monkeypatch)
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.load_effective_enterprise_config",
        AsyncMock(return_value=SimpleNamespace(source_config=_bound_source_config())),
    )

    await manager.apply_connector_source_configs(
        [{"custom_config": {"connector_sources": _bound_connector_sources()}}]
    )
    registry_after_chat = manager.registry
    fingerprint_after_chat = manager._enterprise_connector_source_fingerprint

    await manager.ensure_enterprise_connector_sources(
        _source_request(ReqMethod.MCP_SOURCES_PROVIDERS)
    )

    assert fingerprint_after_chat == manager._connector_sources_fingerprint(
        _bound_connector_sources()
    )
    assert manager.registry is registry_after_chat
    listed = {item["source_id"] for item in manager.list_providers()}
    assert listed == {OPENJIUWEN_HUB_SOURCE_ID, "rd-east"}


@pytest.mark.asyncio
async def test_apply_without_connector_sources_keeps_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = ConnectorSourceManager()
    _patch_hub_extension(monkeypatch)

    await manager.apply_connector_source_configs(
        [{"custom_config": {"connector_sources": _bound_connector_sources()}}]
    )
    fingerprint = manager._enterprise_connector_source_fingerprint

    untouched = await manager.apply_connector_source_configs(
        [{"custom_config": {"other": True}}]
    )

    assert untouched["applied"] is False
    assert manager._enterprise_connector_source_fingerprint == fingerprint


@pytest.mark.asyncio
async def test_ensure_registers_bound_source_on_default_only_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = ConnectorSourceManager()
    _patch_hub_extension(monkeypatch)
    manager.register_default_sources()
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.load_effective_enterprise_config",
        AsyncMock(return_value=SimpleNamespace(source_config=_bound_source_config())),
    )

    assert {item["source_id"] for item in manager.list_providers()} == {
        OPENJIUWEN_HUB_SOURCE_ID
    }

    await manager.ensure_enterprise_connector_sources(
        _source_request(ReqMethod.MCP_SOURCES_PROVIDERS)
    )

    listed = {item["source_id"] for item in manager.list_providers()}
    assert listed == {OPENJIUWEN_HUB_SOURCE_ID, "rd-east"}
    assert isinstance(manager.registry, ConnectorSourceRegistry)

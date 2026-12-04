# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Facade-hosted ConnectorSourceManager injection and apply (D-20261126-2016)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from jiuwenswarm.server.runtime.connector import ConnectorSourceManager


@pytest.mark.asyncio
async def test_ensure_adapter_injects_same_connector_manager(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import interface as iface

    swarm = iface.JiuWenSwarm()
    manager = swarm._ensure_connector_source_manager()

    fake_adapter = MagicMock()
    fake_adapter.set_skill_manager = MagicMock()
    fake_adapter.set_connector_source_manager = MagicMock()
    fake_adapter.set_heartbeat_service = MagicMock()
    fake_adapter.set_personal_context_runtime_enabled = MagicMock()
    fake_adapter.set_permissions_changed_notifier = MagicMock()
    fake_adapter.set_permissions_external_input_context_builder = MagicMock()

    monkeypatch.setattr(iface, "resolve_sdk_choice", lambda: "harness")
    monkeypatch.setattr(iface, "create_adapter", lambda *a, **k: fake_adapter)

    adapter = swarm._ensure_adapter()
    assert adapter is fake_adapter
    fake_adapter.set_connector_source_manager.assert_called_once_with(manager)


@pytest.mark.asyncio
async def test_load_enterprise_config_applies_connector_sources_on_injected_manager(
    monkeypatch,
):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = JiuWenSwarmDeepAdapter()
    host = ConnectorSourceManager()
    adapter.set_connector_source_manager(host)

    applied = AsyncMock(return_value={"applied": True, "source_count": 1})
    monkeypatch.setattr(host, "apply_connector_source_configs", applied)

    extension_config = [
        {
            "custom_config": {
                "connector_sources": [
                    {
                        "source_id": "openjiuwen-hub",
                        "provider_type": "openjiuwen_hub",
                        "enabled": True,
                    }
                ]
            }
        }
    ]
    loaded = SimpleNamespace(
        extension_config=extension_config,
        models=None,
        embedding=None,
        mcp=None,
        resource_id="bot-1",
    )
    result = SimpleNamespace(policy=loaded, config={})

    async def fake_resolve(*_a, **_k):
        return result

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.config_provider.resolve_agent_config",
        fake_resolve,
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.is_enterprise",
        lambda: True,
    )

    await adapter._load_enterprise_config(None, base={})
    applied.assert_awaited_once()
    assert applied.await_args.args[0] is extension_config


@pytest.mark.asyncio
async def test_load_enterprise_config_skips_apply_when_manager_missing(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = JiuWenSwarmDeepAdapter()
    assert adapter._connector_source_manager is None

    loaded = SimpleNamespace(
        extension_config=[{"custom_config": {"connector_sources": []}}],
        models=None,
        embedding=None,
        mcp=None,
        resource_id="bot-1",
    )
    result = SimpleNamespace(policy=loaded, config={})

    async def fake_resolve(*_a, **_k):
        return result

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.config_provider.resolve_agent_config",
        fake_resolve,
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.is_enterprise",
        lambda: True,
    )

    # Must not raise / must not self-construct a manager.
    await adapter._load_enterprise_config(None, base={})
    assert adapter._connector_source_manager is None

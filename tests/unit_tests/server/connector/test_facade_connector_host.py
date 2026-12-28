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


def _patch_enterprise_resolve(monkeypatch, loaded):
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


@pytest.mark.asyncio
async def test_load_enterprise_config_ignores_extension_connector_sources(monkeypatch):
    """扩展配置里的 connector_sources 不应用，也不清空已有注册表。"""
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = JiuWenSwarmDeepAdapter()
    host = ConnectorSourceManager()
    adapter.set_connector_source_manager(host)

    applied = AsyncMock(return_value={"applied": True, "source_count": 1})
    monkeypatch.setattr(host, "apply_connector_source_configs", applied)

    loaded = SimpleNamespace(
        extension_config=[
            {
                "custom_config": {
                    "connector_sources": [
                        {
                            "source_id": "corp-connector-hub",
                            "provider_type": "corp-connector-hub",
                            "enabled": True,
                        }
                    ]
                }
            }
        ],
        source_config=[{"kind": "skill", "enabled": True, "source_entry": {"source_id": "corp-hub"}}],
        models=None,
        embedding=None,
        mcp=None,
        resource_id="bot-1",
    )
    _patch_enterprise_resolve(monkeypatch, loaded)

    await adapter._load_enterprise_config(None, base={})
    applied.assert_not_awaited()


@pytest.mark.asyncio
async def test_load_enterprise_config_applies_connector_source_slot(monkeypatch):
    """有 kind=connector 槽位时，只应用槽位条目。"""
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = JiuWenSwarmDeepAdapter()
    host = ConnectorSourceManager()
    adapter.set_connector_source_manager(host)

    applied = AsyncMock(return_value={"applied": True, "source_count": 1})
    monkeypatch.setattr(host, "apply_connector_source_configs", applied)

    entry = {
        "source_id": "corp-connector-hub",
        "provider_type": "corp-connector-hub",
        "enabled": True,
    }
    loaded = SimpleNamespace(
        extension_config=[{"custom_config": {"connector_sources": [{"source_id": "ignored"}]}}],
        source_config=[{"kind": "connector", "enabled": True, "source_entry": entry}],
        models=None,
        embedding=None,
        mcp=None,
        resource_id="bot-1",
    )
    _patch_enterprise_resolve(monkeypatch, loaded)

    await adapter._load_enterprise_config(None, base={})
    applied.assert_awaited_once_with([{"custom_config": {"connector_sources": [entry]}}])


@pytest.mark.asyncio
async def test_load_enterprise_config_ignores_extension_skill_sources(monkeypatch):
    """扩展配置里的 skill_sources 不应用。技能源槽位缺失时清空注册表。"""
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = JiuWenSwarmDeepAdapter()
    skill_manager = MagicMock()
    skill_manager.apply_skill_source_configs = AsyncMock()
    adapter.set_skill_manager(skill_manager)
    adapter.set_connector_source_manager(ConnectorSourceManager())

    entry = {"source_id": "corp-hub", "provider_type": "corp-hub"}
    loaded = SimpleNamespace(
        extension_config=[{"custom_config": {"skill_sources": [{"source_id": "from-extension"}]}}],
        source_config=[{"kind": "skill", "enabled": True, "source_entry": entry}],
        template_ref={"source_config": ["corp-hub"]},
        models=None,
        embedding=None,
        mcp=None,
        resource_id="bot-1",
    )
    _patch_enterprise_resolve(monkeypatch, loaded)

    await adapter._load_enterprise_config(None, base={})
    skill_manager.apply_skill_source_configs.assert_awaited_once_with(
        [{"custom_config": {"skill_sources": [entry]}}]
    )

    skill_manager.apply_skill_source_configs.reset_mock()
    loaded.source_config = None
    loaded.template_ref = {"default_model": ["m1"]}
    await adapter._load_enterprise_config(None, base={})
    skill_manager.apply_skill_source_configs.assert_awaited_once_with(
        [{"custom_config": {"skill_sources": []}}]
    )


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

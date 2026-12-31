# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Selection, discovery, isolation and the handoff to regular MCP registration."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.core.foundation.tool.mcp.base import McpServerConfig
from openjiuwen.harness.rails.progressive_tool_rail import ProgressiveToolRail

from jiuwenswarm.common import mcp_discovery_cache as cache
from jiuwenswarm.common import paths
from jiuwenswarm.server.runtime.agent_adapter import deferred_mcp as deferred


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_MCP_ON_DEMAND", "other, sample")
    monkeypatch.setenv("JIUWENSWARM_EDITION", "community")
    monkeypatch.setattr(paths, "get_profile_data_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "get_workspace_root_dir", lambda: tmp_path / "work")
    entry = {"name": "sample", "transport": "stdio", "enabled": False}
    monkeypatch.setattr(deferred, "get_mcp_server_config", lambda name: entry)
    cfg = McpServerConfig(server_name="sample", client_type="stdio", server_path="python",
                          params={"env": {"TOKEN": "secret-value"}})
    adapter = SimpleNamespace(
        _session_selected_mcp={"sample"}, _registered_mcp_servers={},
        _instance=SimpleNamespace(ability_manager=SimpleNamespace(list_tool_info=AsyncMock())),
        _build_mcp_server_config=Mock(return_value=cfg),
        unregister_mcp_by_name=AsyncMock(),
    )

    async def register(name):
        await asyncio.sleep(0)
        adapter._registered_mcp_servers[cfg.server_id] = cfg
        return True

    adapter.register_mcp_by_name = AsyncMock(side_effect=register)
    rail = deferred.DeferredMcpRail(SimpleNamespace(), adapter)
    return rail, adapter, cfg, entry


def _save(cfg):
    manager = SimpleNamespace(get_mcp_tool_infos=AsyncMock(return_value=[
        SimpleNamespace(name="identify", description="Read process ID", parameters={"type": "object"}),
    ]))
    asyncio.run(cache.remember(cfg, manager))


def test_schema_reused_without_credentials_or_runtime_id(server):
    rail, adapter, cfg, _ = server
    _save(cfg)
    assert "secret-value" not in cache._path("sample").read_text()
    cfg.server_id = "another-worker"
    assert asyncio.run(rail.defer("sample"))
    documents = rail._list_registered_deferred_tool_documents()
    assert [doc.tool_info.name for doc in documents] == ["mcp_sample_identify"]
    assert documents[0].tool_info.parameters == {"type": "object"}
    adapter.register_mcp_by_name.assert_not_called()
    cfg.params["env"]["TOKEN"] = "changed"
    assert asyncio.run(rail.defer("sample"))
    assert not rail.pending["sample"].tools


def test_missing_expired_corrupt_and_future_data_are_misses(server):
    _, _, cfg, _ = server
    recipe = cache.signature(cfg)
    assert not cache.read("sample", recipe)
    _save(cfg)
    file = cache._path("sample")
    data = json.loads(file.read_text())
    for value in (time.time() - 86401, time.time() + 100):
        file.write_text(json.dumps(dict(data, at=value)))
        assert not cache.read("sample", recipe)
    file.write_text("{")
    assert not cache.read("sample", recipe)


def test_no_cache_only_explicit_search_connects(server, monkeypatch):
    rail, adapter, _, _ = server
    monkeypatch.setattr(ProgressiveToolRail, "_search_tools", AsyncMock(return_value=[]))
    monkeypatch.setattr(cache, "remember", AsyncMock())

    async def run():
        assert await rail.defer("sample")
        await rail._search_tools("unrelated")
        adapter.register_mcp_by_name.assert_not_called()
        await rail._search_tools("mcp_sample")
        adapter.register_mcp_by_name.assert_awaited_once_with("sample")
        assert not rail.pending

    asyncio.run(run())


def test_cached_search_defers_connect_and_concurrent_callers_share_it(server, monkeypatch):
    rail, adapter, cfg, _ = server
    _save(cfg)
    monkeypatch.setattr(ProgressiveToolRail, "_search_tools", AsyncMock(return_value=[]))
    monkeypatch.setattr(cache, "remember", AsyncMock())

    async def run():
        assert await rail.defer("sample")
        await rail._search_tools("mcp_sample")
        adapter.register_mcp_by_name.assert_not_called()
        assert all(await asyncio.gather(rail._connect("sample"), rail._connect("sample")))
        adapter.register_mcp_by_name.assert_awaited_once_with("sample")

    asyncio.run(run())


def test_deselect_and_config_change_prevent_connect(server):
    rail, adapter, cfg, _ = server
    assert asyncio.run(rail.defer("sample"))
    adapter._session_selected_mcp.clear()
    assert not asyncio.run(rail._connect("sample"))
    adapter._session_selected_mcp.add("sample")
    cfg.server_path = "other"
    assert not asyncio.run(rail._connect("sample"))
    adapter.register_mcp_by_name.assert_not_called()


def test_failure_can_retry_and_unselected_never_joins(server, monkeypatch):
    rail, adapter, _, _ = server
    monkeypatch.setattr(cache, "remember", AsyncMock())
    assert asyncio.run(rail.defer("sample"))
    original = adapter.register_mcp_by_name.side_effect
    adapter.register_mcp_by_name.side_effect = OSError()
    assert not asyncio.run(rail._connect("sample"))
    adapter.register_mcp_by_name.side_effect = original
    assert asyncio.run(rail._connect("sample"))
    adapter._session_selected_mcp.clear()
    assert not asyncio.run(rail._connect("sample"))


def test_exclusions_and_default_off(server, monkeypatch):
    rail, _, cfg, entry = server
    entry["dynamic_token_url"] = "example"
    assert not asyncio.run(rail.defer("sample"))
    entry.clear()
    assert not asyncio.run(rail.defer("sample"))
    monkeypatch.delenv("JIUWENSWARM_MCP_ON_DEMAND")
    assert not cache.enabled(cfg.server_name)
    assert not asyncio.run(rail.defer("sample"))


@pytest.mark.asyncio
async def test_reconcile_rechecks_selection_without_reconnecting_or_refreshing_skills(server):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    rail, child, cfg, _ = server
    child._session_selected_mcp.clear()
    child._deferred_mcp_rail = rail
    child.refresh_skill_rails = AsyncMock()
    child.clear_pending_skill_scan_mcp_names = Mock()
    child.discard_transient_skill_retrieval_session_profile = Mock()
    parent = object.__new__(JiuWenSwarmDeepAdapter)
    parent._get_or_create_session_adapter = AsyncMock(return_value=child)
    await parent.reconcile_session_mcp("chat", ["sample"])
    assert child._session_selected_mcp == {"sample"}
    previous = rail.pending["sample"]
    cfg.server_path = "changed"
    await parent.reconcile_session_mcp("chat", ["sample"])
    assert previous.recipe != rail.pending["sample"].recipe
    child.refresh_skill_rails.assert_awaited_once()
    await parent.reconcile_session_mcp("chat", [])
    assert not child._session_selected_mcp
    assert not rail.pending
    child.register_mcp_by_name.assert_not_called()


@pytest.mark.asyncio
async def test_deselect_while_connecting_does_not_publish(server):
    rail, child, cfg, _ = server
    assert await rail.defer("sample")

    async def remove(name):
        child._registered_mcp_servers[cfg.server_id] = cfg
        child._session_selected_mcp.discard(name)
        return True

    child.register_mcp_by_name.side_effect = remove
    assert not await rail._connect("sample")
    child.unregister_mcp_by_name.assert_awaited_once_with("sample")


def test_tool_allowlist_is_applied_before_persisting(server):
    _, _, cfg, _ = server
    cfg.allowed_tools = []
    _save(cfg)
    assert json.loads(cache._path("sample").read_text())["tools"] == []


@pytest.mark.asyncio
async def test_unauthorized_dispatch_does_not_connect(server):
    rail, child, cfg, _ = server
    cache._write("sample", cache.signature(cfg), [
        {"name": "identify", "description": "ID", "parameters": {"type": "object"}},
    ])
    assert await rail.defer("sample")
    result = await rail._call_discovered_tool("mcp_sample_identify", {}, None, None)
    assert not result.success
    child.register_mcp_by_name.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
async def test_live_registration_rolled_back_when_tool_listing_fails(server, failure):
    rail, child, _, _ = server
    assert await rail.defer("sample")
    child._instance.ability_manager.list_tool_info.side_effect = failure
    if failure is asyncio.CancelledError:
        with pytest.raises(asyncio.CancelledError):
            await rail._connect("sample")
    else:
        assert not await rail._connect("sample")
    child.unregister_mcp_by_name.assert_awaited_once_with("sample")
    assert "sample" in rail.pending

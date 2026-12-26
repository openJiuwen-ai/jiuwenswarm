# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Lifecycle and concurrency of static MCPs on the Web chat path."""

import asyncio
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from openjiuwen.core.runner import Runner

from jiuwenswarm.common import mcp_config
from jiuwenswarm.runtime import kernel
from jiuwenswarm.server.runtime.agent_adapter import interface_deep


def _config():
    return mcp_config.build_mcp_server_config(
        {"name": "clock", "transport": "stdio", "command": sys.executable},
        server_id_scope="jiuwenswarm",
    )


def _child(identity):
    child = object.__new__(interface_deep.JiuWenSwarmDeepAdapter)
    child._instance = SimpleNamespace(ability_manager=Mock())
    child._kernel_identity = identity
    child._registered_mcp_server_ids = set()
    child._registered_mcp_servers = {}
    child._mcp_kernel_leases = {}
    return child


@pytest.mark.asyncio
@pytest.mark.parametrize("inflight", [False, True])
async def test_first_factory_adopts_warm_client_once_and_keeps_project_isolation(monkeypatch, inflight):
    service = kernel.ResourceKernel()
    monkeypatch.setattr(kernel, "process_kernel", lambda: service)
    identity = kernel.KernelIdentity("owner", "data", "project", "work", "agent", "caps", "cfg")
    first, second = _child(identity), _child(identity)
    other = _child(replace(identity, project_dir="other"))
    cfg = _config()
    started, finish = asyncio.Event(), asyncio.Event()
    clients = {}

    async def add(config, *, tag):
        if tag == "mcp.probe":
            started.set()
            await finish.wait()
        clients.setdefault(config.server_id, config)
        return True

    manager = SimpleNamespace(
        add_mcp_server=add, get_mcp_server_config=clients.get, remove_mcp_server=AsyncMock(),
    )
    with patch.object(Runner, "resource_mgr", manager):
        warm = asyncio.create_task(mcp_config._prewarm_static_mcp(cfg))
        await asyncio.wait_for(started.wait(), timeout=2)
        if not inflight:
            finish.set()
            assert await warm == (True, "")
        requests = [
            asyncio.create_task(child.register_mcp_server(cfg, tag="agent.mcp"))
            for child in (first, second)
        ]
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        if inflight:
            assert not clients
            finish.set()
        assert await warm == (True, "")
        assert await asyncio.gather(*requests) == [True, True]
        assert len(clients) == 1
        assert first._registered_mcp_server_ids == second._registered_mcp_server_ids == set(clients)
        await other.register_mcp_server(cfg, tag="agent.mcp")
        assert len(clients) == 2
        assert first._registered_mcp_server_ids.isdisjoint(other._registered_mcp_server_ids)
        for child in (first, second, other):
            child._instance.ability_manager.add.assert_called_once()
            for lease in child._mcp_kernel_leases.values():
                await lease.release()
        await service.close()
        assert manager.remove_mcp_server.await_count == 2


@pytest.mark.asyncio
async def test_mismatched_config_or_workspace_cannot_consume_warm_registration(monkeypatch):
    cfg = _config()
    changed = cfg.model_copy(update={"auth_headers": {"Authorization": "other"}})
    monkeypatch.setattr(mcp_config, "_probe_resolved_mcp", AsyncMock(return_value=(True, "")))
    await mcp_config._prewarm_static_mcp(cfg)
    assert await mcp_config.claim_prewarmed_mcp(changed) is None
    with patch("jiuwenswarm.common.paths.get_workspace_root_dir", return_value="other"):
        assert await mcp_config.claim_prewarmed_mcp(cfg) is None
    assert await mcp_config.claim_prewarmed_mcp(cfg)
    assert await mcp_config.claim_prewarmed_mcp(cfg) is None


@pytest.mark.asyncio
async def test_failed_or_cancelled_prewarm_unblocks_chat_and_allows_retry(monkeypatch):
    cfg = _config()
    started = asyncio.Event()

    async def stalled(config, *, private_probe):
        assert private_probe
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(mcp_config, "_probe_resolved_mcp", stalled)
    warm = asyncio.create_task(mcp_config._prewarm_static_mcp(cfg))
    await asyncio.wait_for(started.wait(), timeout=2)
    claim = asyncio.create_task(mcp_config.claim_prewarmed_mcp(cfg))
    await asyncio.sleep(0)
    assert not claim.done()
    warm.cancel()
    with pytest.raises(asyncio.CancelledError):
        await warm
    assert await asyncio.wait_for(claim, timeout=2) is None
    probe = AsyncMock(side_effect=[(False, "failed"), (True, "")])
    monkeypatch.setattr(mcp_config, "_probe_resolved_mcp", probe)
    assert await mcp_config._prewarm_static_mcp(cfg) == (False, "failed")
    assert await mcp_config.claim_prewarmed_mcp(cfg) is None
    assert await mcp_config._prewarm_static_mcp(cfg) == (True, "")
    assert await mcp_config.claim_prewarmed_mcp(cfg)


@pytest.mark.asyncio
async def test_replaced_warmup_only_removes_its_private_registration(monkeypatch):
    cfg = _config()
    changed = cfg.model_copy(update={"auth_headers": {"Authorization": "new"}})
    probe = AsyncMock(return_value=(True, ""))
    monkeypatch.setattr(mcp_config, "_probe_resolved_mcp", probe)
    manager = SimpleNamespace(remove_mcp_server=AsyncMock())
    with patch.object(Runner, "resource_mgr", manager):
        await mcp_config._prewarm_static_mcp(cfg)
        await mcp_config._prewarm_static_mcp(cfg)
        probe.assert_awaited_once()
        original_id = probe.await_args.args[0].server_id
        await mcp_config._prewarm_static_mcp(changed)
        manager.remove_mcp_server.assert_awaited_once_with(original_id, ignore_exception=True)
        assert await mcp_config.claim_prewarmed_mcp(cfg) is None
        assert await mcp_config.claim_prewarmed_mcp(changed) == probe.await_args.args[0].server_id


@pytest.mark.asyncio
async def test_cancelling_pending_sdk_warmup_never_removes_other_servers_by_name():
    cfg = _config()
    started = asyncio.Event()

    async def add(config, *, tag):
        started.set()
        await asyncio.Event().wait()

    manager = SimpleNamespace(add_mcp_server=AsyncMock(side_effect=add), remove_mcp_server=AsyncMock())
    with patch.object(Runner, "resource_mgr", manager):
        task = asyncio.create_task(mcp_config._prewarm_static_mcp(cfg))
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        warm_id = manager.add_mcp_server.await_args.args[0].server_id
        assert warm_id != cfg.server_id
        manager.remove_mcp_server.assert_awaited_once_with(warm_id, ignore_exception=True)
        assert await mcp_config.claim_prewarmed_mcp(cfg) is None


@pytest.mark.asyncio
async def test_parallel_additions_are_bounded_and_only_failed_name_retries(monkeypatch):
    monkeypatch.setattr(interface_deep, "_MCP_REGISTER_CONCURRENCY", 2)
    adapter = object.__new__(interface_deep.JiuWenSwarmDeepAdapter)
    active = set()
    both_running = asyncio.Event()
    finish = asyncio.Event()

    async def register(name):
        active.add(name)
        if len(active) == 2:
            both_running.set()
        await finish.wait()
        active.remove(name)
        if name == "b":
            raise RuntimeError("failed")
        return True

    child = SimpleNamespace(
        _instance=object(), _session_selected_mcp=set(), refresh_skill_rails=AsyncMock(),
        register_mcp_by_name=AsyncMock(side_effect=register), clear_pending_skill_scan_mcp_names=Mock(),
        discard_transient_skill_retrieval_session_profile=Mock(),
    )
    adapter._get_or_create_session_adapter = AsyncMock(return_value=child)
    names = ["a", "b", "c", "a"]
    turn = asyncio.create_task(adapter.reconcile_session_mcp("session", names))
    await asyncio.wait_for(both_running.wait(), timeout=2)
    assert len(active) == 2
    finish.set()
    with pytest.raises(RuntimeError, match="unavailable: b"):
        await turn
    assert child._session_selected_mcp == {"a", "c"}
    child.refresh_skill_rails.assert_awaited_once()
    child.register_mcp_by_name = AsyncMock(return_value=True)
    await adapter.reconcile_session_mcp("session", names)
    await adapter.reconcile_session_mcp("session", names)
    child.register_mcp_by_name.assert_awaited_once_with("b")
    assert child._session_selected_mcp == {"a", "b", "c"}


@pytest.mark.asyncio
async def test_failed_adoption_releases_only_the_claimed_registration(monkeypatch):
    service = kernel.ResourceKernel()
    monkeypatch.setattr(kernel, "process_kernel", lambda: service)
    child = _child(kernel.KernelIdentity("owner", "data", "project", "work", "agent", "caps", "cfg"))
    cfg = _config()
    manager = SimpleNamespace(
        add_mcp_server=AsyncMock(side_effect=[True, False]),
        get_mcp_server_config=Mock(return_value=cfg),
        remove_mcp_server=AsyncMock(),
    )
    with patch.object(Runner, "resource_mgr", manager):
        assert await mcp_config._prewarm_static_mcp(cfg) == (True, "")
        warm_id = manager.add_mcp_server.await_args.args[0].server_id
        with pytest.raises(RuntimeError, match="registration failed"):
            await child.register_mcp_server(cfg, tag="agent.mcp")
        manager.remove_mcp_server.assert_awaited_once_with(warm_id, ignore_exception=True)
        assert not child._mcp_kernel_leases
        assert await mcp_config.claim_prewarmed_mcp(cfg) is None
        await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, RuntimeError("partial registration")])
async def test_failed_private_probe_discards_only_its_id(failure):
    cfg = _config()
    manager = SimpleNamespace(
        add_mcp_server=AsyncMock(side_effect=[failure]),
        remove_mcp_server=AsyncMock(),
    )
    with patch.object(Runner, "resource_mgr", manager):
        ok, reason = await mcp_config._prewarm_static_mcp(cfg)
        assert not ok and reason
        private_id = manager.add_mcp_server.await_args.args[0].server_id
        assert private_id != cfg.server_id
        manager.remove_mcp_server.assert_awaited_once_with(private_id, ignore_exception=True)
        assert await mcp_config.claim_prewarmed_mcp(cfg) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted", [True, False])
async def test_adapter_without_kernel_claims_or_discards_private_id(accepted):
    cfg = _config()
    original_id = cfg.server_id
    child = _child(None)
    manager = SimpleNamespace(
        add_mcp_server=AsyncMock(side_effect=[True, accepted]),
        get_mcp_server_config=Mock(return_value=cfg),
        remove_mcp_server=AsyncMock(),
    )
    with patch.object(Runner, "resource_mgr", manager):
        assert await mcp_config._prewarm_static_mcp(cfg) == (True, "")
        private_id = manager.add_mcp_server.await_args.args[0].server_id
        assert private_id != original_id
        if accepted:
            assert await child.register_mcp_server(cfg, tag="agent.mcp")
            assert child._registered_mcp_server_ids == {private_id}
            manager.remove_mcp_server.assert_not_awaited()
        else:
            with pytest.raises(RuntimeError, match="register rejected"):
                await child.register_mcp_server(cfg, tag="agent.mcp")
            manager.remove_mcp_server.assert_awaited_once_with(private_id, ignore_exception=True)
            assert not child._registered_mcp_server_ids
        assert manager.add_mcp_server.await_args.args[0].server_id == private_id
        assert cfg.server_id == original_id
        assert await mcp_config.claim_prewarmed_mcp(cfg) is None


@pytest.mark.asyncio
async def test_duplicate_prewarm_propagates_the_first_failure_reason(monkeypatch):
    cfg = _config()
    started, finish = asyncio.Event(), asyncio.Event()

    async def failed_probe(config, *, private_probe):
        started.set()
        await finish.wait()
        return False, "handshake rejected"

    probe = AsyncMock(side_effect=failed_probe)
    monkeypatch.setattr(mcp_config, "_probe_resolved_mcp", probe)
    first = asyncio.create_task(mcp_config._prewarm_static_mcp(cfg))
    await asyncio.wait_for(started.wait(), timeout=2)
    second = asyncio.create_task(mcp_config._prewarm_static_mcp(cfg))
    await asyncio.sleep(0)
    finish.set()
    assert await asyncio.gather(first, second) == [(False, "handshake rejected")] * 2
    probe.assert_awaited_once()

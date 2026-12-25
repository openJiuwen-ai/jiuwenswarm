# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Tests for per-agent checkpoint setup in interface_deep."""

from __future__ import annotations

import asyncio
import gc
import warnings
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from weakref import ref

import pytest

warnings.filterwarnings(
    "ignore",
    message=r"Protobuf gencode version.*",
)

from jiuwenswarm.server.runtime.agent_adapter import interface_deep as iface
from jiuwenswarm.server.runtime.agent_adapter.deep import checkpoint_db as checkpoint_db
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter


@pytest.fixture(autouse=True)
def _reset_checkpoint_singleton():
    iface.reset_shared_checkpoint_for_tests()
    yield
    iface.reset_shared_checkpoint_for_tests()


def _make_adapter() -> JiuWenSwarmDeepAdapter:
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._checkpointer = None
    adapter._checkpoint_init_lock = asyncio.Lock()
    adapter._stream_event_rail = None
    adapter._env_service_id = "svc"
    adapter._env_agent_id = "agent"
    adapter._service_id = "svc"
    adapter._agent_id = "agent"
    return adapter


@pytest.mark.asyncio
async def test_set_checkpoint_initializes_once(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("CHECKPOINT_DB_TYPE", raising=False)
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    mock_checkpointer = MagicMock(name="checkpointer")
    adapter = _make_adapter()

    with patch.object(
        iface.CheckpointerFactory,
        "create",
        new=AsyncMock(return_value=mock_checkpointer),
    ) as create_mock, patch.object(
        iface.CheckpointerFactory,
        "set_default_checkpointer",
    ) as set_default_mock, patch.object(
        iface,
        "_build_mysql_async_engine",
        new=AsyncMock(),
    ) as mysql_mock, patch.object(
        iface,
        "get_checkpoint_dir",
        return_value=tmp_path,
    ):
        await adapter.set_checkpoint()
        await adapter.set_checkpoint()

    assert create_mock.await_count == 1
    assert adapter._checkpointer is mock_checkpointer
    # Per-agent checkpointers must not overwrite the process-wide default.
    set_default_mock.assert_not_called()
    mysql_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_owned_sqlite_registry_releases_retired_checkpointer(tmp_path):
    retired = await checkpoint_db.create_or_reuse_checkpointer(
        "persistence", {"db_path": str(tmp_path / "retired.db")},
    )
    live = await checkpoint_db.create_or_reuse_checkpointer(
        "persistence", {"db_path": str(tmp_path / "live.db")},
    )
    registry = checkpoint_db._OWNED_SQLITE_CHECKPOINTERS
    retired_id = id(retired)
    retired_ref = ref(retired)
    assert registry[retired_id] is retired
    assert registry[id(live)] is live

    del retired
    gc.collect()

    assert retired_ref() is None
    assert retired_id not in registry
    close = AsyncMock(wraps=live.close)
    with patch.object(live, "close", close):
        await checkpoint_db.close_owned_sqlite_checkpointers()
        await checkpoint_db.close_owned_sqlite_checkpointers()
    close.assert_awaited_once()
    assert not registry


@pytest.mark.asyncio
async def test_shutdown_drains_tenant_writers_before_closing_owned_sqlite(monkeypatch):
    from jiuwenswarm.server import agent_ws_server
    from jiuwenswarm.server.runtime.session import kv_cache_product_hooks

    calls = []

    def ordered(name):
        async def step(*_args, **_kwargs):
            calls.append(name)
        return step

    owned = SimpleNamespace(close=AsyncMock(side_effect=ordered("close-sqlite")))
    external = SimpleNamespace(close=AsyncMock())
    monkeypatch.setattr(
        checkpoint_db.CheckpointerFactory, "create", AsyncMock(side_effect=[owned, external]),
    )
    await checkpoint_db.create_or_reuse_checkpointer("persistence", {"db_type": "sqlite"})
    await checkpoint_db.create_or_reuse_checkpointer("persistence", {"db_type": "sqlite", "db_client": object()})
    server = object.__new__(agent_ws_server.AgentWebSocketServer)
    server._server = SimpleNamespace(close=lambda: None, wait_closed=ordered("wait-listener"))
    server._loop_lag_task = None
    server._session_stream_tasks = {}
    server._restore_runtime_push_host = lambda: None
    server._stop_scheduler = ordered("stop-scheduler")
    server._agent_manager = SimpleNamespace(cancel_all_inflight_work=ordered("cancel-shared"))
    server._jiuwenbox_runner = SimpleNamespace(stop=AsyncMock())
    tenant = SimpleNamespace(cancel_all_inflight_work=ordered("cancel-tenant"))
    monkeypatch.setattr(agent_ws_server.TenantAgentPool, "peek_instance", lambda: tenant)
    monkeypatch.setattr(agent_ws_server, "is_enterprise", lambda: True)
    monkeypatch.setattr(kv_cache_product_hooks, "cancel_pending_tasks", ordered("cancel-pending"))
    monkeypatch.setattr("jiuwenswarm.agents.harness.team.cancel_all_team_stream_tasks_across_managers",
                        ordered("cancel-team"))

    await server._stop_main_services()
    await checkpoint_db.close_owned_sqlite_checkpointers()

    assert calls == [
        "cancel-shared", "cancel-tenant", "stop-scheduler", "cancel-team", "wait-listener",
        "cancel-pending", "close-sqlite",
    ]
    external.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_set_checkpoint_reuses_mysql_engine(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("CHECKPOINT_DB_TYPE", "mysql")
    mock_engine = MagicMock(name="mysql_engine")
    mock_checkpointer = MagicMock(name="checkpointer")
    adapter = _make_adapter()

    with patch.object(
        iface,
        "_build_mysql_async_engine",
        new=AsyncMock(return_value=mock_engine),
    ) as mysql_mock, patch.object(
        iface.CheckpointerFactory,
        "create",
        new=AsyncMock(return_value=mock_checkpointer),
    ) as create_mock, patch.object(
        iface,
        "get_checkpoint_dir",
        return_value=tmp_path,
    ):
        await asyncio.gather(
            adapter.set_checkpoint(),
            adapter.set_checkpoint(),
            adapter.set_checkpoint(),
        )

    assert mysql_mock.await_count == 1
    assert create_mock.await_count == 1
    assert adapter._checkpointer is mock_checkpointer
    create_conf = create_mock.await_args_list[0].args[0].conf
    assert create_conf["db_client"] is mock_engine


def test_gateway_db_pool_kwargs_from_env(monkeypatch):
    monkeypatch.setenv("GATEWAY_DB_POOL_SIZE", "3")
    monkeypatch.setenv("GATEWAY_DB_MAX_OVERFLOW", "7")
    monkeypatch.setenv("GATEWAY_DB_POOL_TIMEOUT", "15")
    kwargs = iface._gateway_db_pool_kwargs()
    assert kwargs["pool_size"] == 3
    assert kwargs["max_overflow"] == 7
    assert kwargs["pool_timeout"] == 15
    assert kwargs["pool_pre_ping"] is True


def test_gateway_db_pool_kwargs_runtime_env_fallback(monkeypatch):
    monkeypatch.delenv("GATEWAY_DB_POOL_SIZE", raising=False)
    monkeypatch.delenv("GATEWAY_DB_MAX_OVERFLOW", raising=False)
    monkeypatch.delenv("GATEWAY_DB_POOL_TIMEOUT", raising=False)
    monkeypatch.setenv("RUNTIME_DB_POOL_SIZE", "4")
    monkeypatch.setenv("RUNTIME_DB_MAX_OVERFLOW", "8")
    monkeypatch.setenv("RUNTIME_DB_POOL_TIMEOUT", "12")
    kwargs = iface._gateway_db_pool_kwargs()
    assert kwargs["pool_size"] == 4
    assert kwargs["max_overflow"] == 8
    assert kwargs["pool_timeout"] == 12


@pytest.mark.asyncio
async def test_set_checkpoint_falls_back_to_shared_checkpointer(monkeypatch, tmp_path: Path):
    """Per-agent create failure must degrade to the process-wide singleton."""
    monkeypatch.delenv("CHECKPOINT_DB_TYPE", raising=False)
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    shared = MagicMock(name="shared_checkpointer")
    adapter = _make_adapter()

    with patch.object(
        iface.CheckpointerFactory,
        "create",
        new=AsyncMock(side_effect=RuntimeError("disk I/O error")),
    ), patch.object(
        iface,
        "ensure_persistent_checkpointer",
        new=AsyncMock(return_value=shared),
    ) as ensure_mock, patch.object(
        iface,
        "get_checkpoint_dir",
        return_value=tmp_path,
    ), patch.object(
        adapter,
        "_bind_checkpointer_to_rails",
    ) as bind_mock:
        await adapter.set_checkpoint()

    ensure_mock.assert_awaited_once()
    assert adapter._checkpointer is shared
    bind_mock.assert_called_once()


@pytest.mark.asyncio
async def test_build_mysql_engine_reuses_process_singleton(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("GATEWAY_DB_HOST", "db.example")
    mock_engine = MagicMock(name="mysql_engine")
    checkpoint_db._shared_mysql_checkpoint_engine = mock_engine

    with patch(
        "sqlalchemy.ext.asyncio.create_async_engine",
        new=MagicMock(),
    ) as create_engine:
        engine = await iface._build_mysql_async_engine()

    assert engine is mock_engine
    create_engine.assert_not_called()


@pytest.mark.asyncio
async def test_build_postgresql_engine_reuses_process_singleton(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("GATEWAY_DB_HOST", "db.example")
    mock_engine = MagicMock(name="pg_engine")
    checkpoint_db._shared_postgresql_checkpoint_engine = mock_engine

    with patch(
        "sqlalchemy.ext.asyncio.create_async_engine",
        new=MagicMock(),
    ) as create_engine:
        engine = await iface._build_postgresql_async_engine()

    assert engine is mock_engine
    create_engine.assert_not_called()

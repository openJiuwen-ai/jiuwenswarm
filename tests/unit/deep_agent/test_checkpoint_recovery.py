# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Recovery tests for reading a corrupt local SQLite checkpoint."""

from __future__ import annotations

import asyncio
import sqlite3
import warnings
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from sqlalchemy.exc import OperationalError

warnings.filterwarnings(
    "ignore",
    message=r"Protobuf gencode version.*",
)

from jiuwenswarm.server.runtime.agent_adapter import interface_deep as iface
from jiuwenswarm.server.runtime.agent_adapter.deep import checkpoint_db
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)


class _FakeSqliteIOError(sqlite3.OperationalError):
    sqlite_errorcode = 10
    sqlite_errorname = "SQLITE_IOERR"


def _sqlite_operational_error() -> OperationalError:
    return OperationalError("SELECT 1", {}, _FakeSqliteIOError("disk I/O error"))


@pytest.fixture(autouse=True)
def _reset_checkpoint_singleton():
    iface.reset_shared_checkpoint_for_tests()
    yield
    iface.reset_shared_checkpoint_for_tests()


def _make_adapter() -> JiuWenSwarmDeepAdapter:
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._instance = SimpleNamespace(
        card=SimpleNamespace(id="card-1"),
        start=AsyncMock(),
    )
    adapter._checkpointer = None
    adapter._stream_event_rail = SimpleNamespace(set_checkpointer=Mock())
    adapter._bind_request_env_overlay = lambda: (None, None, None)
    adapter._reset_request_env_bindings = Mock()
    return adapter


def test_classifier_requires_sqlite_error_code():
    assert checkpoint_db.is_sqlite_checkpoint_error(_sqlite_operational_error()) is True
    plain = sqlite3.OperationalError("disk I/O error in business text")
    assert checkpoint_db.is_sqlite_checkpoint_error(OperationalError("SELECT 1", {}, plain)) is False
    assert checkpoint_db.is_sqlite_checkpoint_error(
        RuntimeError("(sqlite3.OperationalError) disk I/O error")
    ) is False
    assert checkpoint_db.is_sqlite_checkpoint_error(asyncio.CancelledError()) is False


def test_quarantine_moves_db_and_sidecars(tmp_path: Path):
    db_path = tmp_path / "checkpoint.db"
    for suffix in ("", "-wal", "-shm"):
        Path(f"{db_path}{suffix}").write_bytes(b"broken")

    backups = checkpoint_db._quarantine_sqlite_checkpoint_files(db_path)

    assert len(backups) == 3
    assert not db_path.exists()
    assert not Path(f"{db_path}-wal").exists()
    assert not Path(f"{db_path}-shm").exists()
    for backup in backups:
        assert Path(backup).is_file()
        assert ".corrupt-" in Path(backup).name


@pytest.mark.asyncio
async def test_integrity_check_distinguishes_healthy_and_corrupt(tmp_path: Path):
    healthy = tmp_path / "healthy.db"
    connection = sqlite3.connect(str(healthy))
    try:
        connection.execute("CREATE TABLE kv_store (key TEXT PRIMARY KEY, value TEXT)")
        connection.execute("INSERT INTO kv_store VALUES ('k', 'v')")
        connection.commit()
    finally:
        connection.close()
    assert await checkpoint_db.check_sqlite_checkpoint_integrity(healthy) is True

    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"not a sqlite database" * 64)
    assert await checkpoint_db.check_sqlite_checkpoint_integrity(corrupt) is False
    assert await checkpoint_db.check_sqlite_checkpoint_integrity(tmp_path / "missing.db") is None


@pytest.mark.asyncio
async def test_startup_integrity_check_quarantines_corrupt_db(tmp_path: Path):
    db_path = tmp_path / "checkpoint.db"
    db_path.write_bytes(b"not a sqlite database" * 64)
    generation = checkpoint_db.get_checkpoint_generation()

    await checkpoint_db._quarantine_unhealthy_sqlite_checkpoint(
        "persistence",
        {"db_type": "sqlite", "db_path": str(db_path)},
    )

    assert not db_path.exists()
    assert list(tmp_path.glob("checkpoint.db.corrupt-*"))
    assert checkpoint_db.get_checkpoint_generation() == generation + 1


@pytest.mark.asyncio
async def test_rebuild_quarantines_once_and_creates_new_checkpointer(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("CHECKPOINT_TYPE", raising=False)
    monkeypatch.delenv("CHECKPOINT_DB_TYPE", raising=False)
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    db_path = tmp_path / "checkpoint.db"
    db_path.write_bytes(b"broken")
    created: list[Any] = []

    class _FakeCheckpointer:
        def __init__(self) -> None:
            self.closed = False

        async def close(self) -> None:
            self.closed = True

    async def _fake_create(_conf):
        checkpointer = _FakeCheckpointer()
        created.append(checkpointer)
        return checkpointer

    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: tmp_path)
    monkeypatch.setattr(checkpoint_db.CheckpointerFactory, "create", _fake_create)
    old = await checkpoint_db.create_or_reuse_checkpointer(
        "persistence", {"db_type": "sqlite", "db_path": str(db_path)},
    )
    generation = checkpoint_db.get_checkpoint_generation()

    rebuilt = await checkpoint_db.rebuild_local_sqlite_checkpoint(generation)

    assert rebuilt is not old
    assert old.closed is True
    assert checkpoint_db.get_checkpoint_generation() == generation + 1
    backups = list(tmp_path.glob("checkpoint.db.corrupt-*"))
    assert len(backups) == 1
    assert checkpoint_db.CheckpointerFactory.get_checkpointer() is rebuilt

    again = await checkpoint_db.rebuild_local_sqlite_checkpoint(generation)
    assert again is rebuilt
    assert len(list(tmp_path.glob("checkpoint.db.corrupt-*"))) == 1


@pytest.mark.asyncio
async def test_start_interaction_rebuilds_checkpoint_and_retries_session(monkeypatch):
    adapter = _make_adapter()
    failed_session = SimpleNamespace(pre_run=AsyncMock(side_effect=_sqlite_operational_error()))
    recovered_session = SimpleNamespace(pre_run=AsyncMock())
    created = Mock(side_effect=[failed_session, recovered_session])
    rebuilt_checkpointer = MagicMock(name="rebuilt_checkpointer")
    rebuild_mock = AsyncMock(return_value=rebuilt_checkpointer)

    monkeypatch.setattr(iface, "get_checkpoint_generation", lambda: 7)
    monkeypatch.setattr(iface, "check_sqlite_checkpoint_integrity", AsyncMock(return_value=False))
    monkeypatch.setattr(iface, "rebuild_local_sqlite_checkpoint", rebuild_mock)
    import openjiuwen.core.session.agent as agent_module

    monkeypatch.setattr(agent_module, "create_agent_session", created)

    await adapter.start_interaction("test-session-1")

    assert created.call_count == 2
    rebuild_mock.assert_awaited_once_with(7)
    assert adapter._checkpointer is rebuilt_checkpointer
    adapter._stream_event_rail.set_checkpointer.assert_called_once_with(rebuilt_checkpointer)
    adapter._instance.start.assert_awaited_once_with(session=recovered_session)


@pytest.mark.asyncio
async def test_start_interaction_retries_without_quarantine_when_db_healthy(monkeypatch):
    adapter = _make_adapter()
    failed_session = SimpleNamespace(pre_run=AsyncMock(side_effect=_sqlite_operational_error()))
    retry_session = SimpleNamespace(pre_run=AsyncMock())
    created = Mock(side_effect=[failed_session, retry_session])
    rebuild_mock = AsyncMock()

    monkeypatch.setattr(iface, "check_sqlite_checkpoint_integrity", AsyncMock(return_value=True))
    monkeypatch.setattr(iface, "rebuild_local_sqlite_checkpoint", rebuild_mock)
    import openjiuwen.core.session.agent as agent_module

    monkeypatch.setattr(agent_module, "create_agent_session", created)

    await adapter.start_interaction("test-session-healthy")

    assert created.call_count == 2
    rebuild_mock.assert_not_awaited()
    adapter._instance.start.assert_awaited_once_with(session=retry_session)


@pytest.mark.asyncio
async def test_start_interaction_propagates_non_checkpoint_error(monkeypatch):
    adapter = _make_adapter()
    failed_session = SimpleNamespace(pre_run=AsyncMock(side_effect=RuntimeError("synthetic failure")))
    created = Mock(side_effect=[failed_session])
    rebuild_mock = AsyncMock()

    monkeypatch.setattr(iface, "rebuild_local_sqlite_checkpoint", rebuild_mock)
    import openjiuwen.core.session.agent as agent_module

    monkeypatch.setattr(agent_module, "create_agent_session", created)

    with pytest.raises(RuntimeError, match="synthetic failure"):
        await adapter.start_interaction("test-session-2")

    assert created.call_count == 1
    rebuild_mock.assert_not_awaited()
    adapter._instance.start.assert_not_awaited()

# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Diagnostics and user-facing error tests for unreadable session checkpoints."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import warnings
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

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
from jiuwenswarm.server.utils.stream_utils import (
    build_chat_error_event,
    default_internal_error_code,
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
    adapter._stream_event_rail = None
    adapter._bind_request_env_overlay = lambda: (None, None, None)
    adapter._reset_request_env_bindings = Mock()
    return adapter


def legacy_checkpoint_path(tmp_path: Path) -> Path:
    return checkpoint_db.legacy_sqlite_path(tmp_path)


def _make_healthy_checkpoint(tmp_path: Path) -> Path:
    db_path = tmp_path / "checkpoint.db"
    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute("CREATE TABLE kv_store (key TEXT PRIMARY KEY, value TEXT)")
        connection.execute("INSERT INTO kv_store VALUES ('k', 'v')")
        connection.commit()
    finally:
        connection.close()
    return db_path


def test_classifier_requires_sqlite_error_code_and_excludes_cancellation():
    assert checkpoint_db.is_sqlite_checkpoint_error(_sqlite_operational_error()) is True

    plain = sqlite3.OperationalError("disk I/O error in business text")
    wrapped_plain = OperationalError("SELECT 1", {}, plain)
    assert checkpoint_db.is_sqlite_checkpoint_error(wrapped_plain) is False
    assert checkpoint_db.is_sqlite_checkpoint_error(
        RuntimeError("(sqlite3.OperationalError) disk I/O error")
    ) is False
    assert checkpoint_db.is_sqlite_checkpoint_error(asyncio.CancelledError()) is False

    cancelled_in_chain = _sqlite_operational_error()
    cancelled_in_chain.__context__ = asyncio.CancelledError()
    assert checkpoint_db.is_sqlite_checkpoint_error(cancelled_in_chain) is False


def test_sqlite_error_details_extract_driver_code_and_name():
    details = checkpoint_db.sqlite_error_details(_sqlite_operational_error())

    assert details["error_type"] == "_FakeSqliteIOError"
    assert details["sqlite_code"] == 10
    assert details["sqlite_name"] == "SQLITE_IOERR"
    assert details["error_message"] == "disk I/O error"


@pytest.mark.asyncio
async def test_diagnose_healthy_checkpoint_is_readonly_and_logged(monkeypatch, tmp_path, caplog):
    db_path = _make_healthy_checkpoint(tmp_path)
    before = db_path.read_bytes()
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: tmp_path)

    with caplog.at_level(logging.ERROR, logger=checkpoint_db.logger.name):
        diagnostic = await checkpoint_db.diagnose_sqlite_checkpoint_failure(
            "test-session-1", _sqlite_operational_error(),
        )

    assert diagnostic["integrity"] == "ok"
    assert diagnostic["path"] == str(db_path)
    assert diagnostic["db_bytes"] == len(before)
    assert diagnostic["sqlite_code"] == 10
    assert diagnostic["sqlite_name"] == "SQLITE_IOERR"
    assert db_path.read_bytes() == before
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "checkpoint storage read failed" in logged
    assert "test-session-1" in logged
    assert "integrity=ok" in logged


@pytest.mark.asyncio
async def test_diagnose_corrupt_checkpoint_reports_failure_without_modifying_file(
    monkeypatch, tmp_path,
):
    db_path = tmp_path / "checkpoint.db"
    damaged = b"not a sqlite database" * 64
    db_path.write_bytes(damaged)
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: tmp_path)

    diagnostic = await checkpoint_db.diagnose_sqlite_checkpoint_failure(
        "test-session-corrupt", _sqlite_operational_error(),
    )

    assert diagnostic["integrity"] == "corrupt"
    assert "quick_check failed" in diagnostic["integrity_detail"] or (
        "file is not a database" in diagnostic["integrity_detail"]
    )
    assert db_path.read_bytes() == damaged


@pytest.mark.asyncio
async def test_diagnose_missing_checkpoint_is_inconclusive(monkeypatch, tmp_path):
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: tmp_path)

    diagnostic = await checkpoint_db.diagnose_sqlite_checkpoint_failure(
        "test-session-missing", _sqlite_operational_error(),
    )

    assert diagnostic["integrity"] == "inconclusive"
    assert diagnostic["integrity_detail"] == "database file missing"


@pytest.mark.asyncio
async def test_start_interaction_corrupt_checkpoint_raises_clear_error_without_retry(monkeypatch):
    adapter = _make_adapter()
    original = _sqlite_operational_error()
    failed_session = SimpleNamespace(pre_run=AsyncMock(side_effect=original))
    created = Mock(return_value=failed_session)
    diagnose_mock = AsyncMock(return_value={
        "integrity": "corrupt",
        "integrity_detail": "quick_check failed: code=26 file is not a database",
    })

    monkeypatch.setattr(iface, "diagnose_sqlite_checkpoint_failure", diagnose_mock)
    monkeypatch.setattr(iface, "history_exists", lambda _sid: False)
    monkeypatch.setattr(iface, "build_recovery_checkpointer", AsyncMock(return_value=None))
    import openjiuwen.core.session.agent as agent_module

    monkeypatch.setattr(agent_module, "create_agent_session", created)

    with pytest.raises(checkpoint_db.CheckpointUnavailableError) as exc_info:
        await adapter.start_interaction("test-session-2")

    message = str(exc_info.value)
    assert message == checkpoint_db.resolve_checkpoint_unreadable_message()
    assert "新建会话" in message
    assert "稍后重试" not in message
    assert exc_info.value.__cause__ is original
    assert created.call_count == 1
    diagnose_mock.assert_awaited_once()
    adapter._instance.start.assert_not_awaited()


@pytest.mark.asyncio
async def test_start_interaction_retries_once_when_checkpoint_is_healthy(monkeypatch):
    adapter = _make_adapter()
    failed_session = SimpleNamespace(pre_run=AsyncMock(side_effect=_sqlite_operational_error()))
    retry_session = SimpleNamespace(pre_run=AsyncMock())
    created = Mock(side_effect=[failed_session, retry_session])
    diagnose_mock = AsyncMock(return_value={"integrity": "ok", "integrity_detail": "ok"})

    monkeypatch.setattr(iface, "diagnose_sqlite_checkpoint_failure", diagnose_mock)
    import openjiuwen.core.session.agent as agent_module

    monkeypatch.setattr(agent_module, "create_agent_session", created)

    await adapter.start_interaction("test-session-3")

    assert created.call_count == 2
    diagnose_mock.assert_awaited_once()
    adapter._instance.start.assert_awaited_once_with(session=retry_session)


@pytest.mark.asyncio
async def test_start_interaction_retry_failure_raises_clear_error(monkeypatch):
    adapter = _make_adapter()
    first = _sqlite_operational_error()
    second = _sqlite_operational_error()
    failed_sessions = [
        SimpleNamespace(pre_run=AsyncMock(side_effect=first)),
        SimpleNamespace(pre_run=AsyncMock(side_effect=second)),
    ]
    created = Mock(side_effect=failed_sessions)
    diagnose_mock = AsyncMock(return_value={"integrity": "ok", "integrity_detail": "ok"})

    monkeypatch.setattr(iface, "diagnose_sqlite_checkpoint_failure", diagnose_mock)
    monkeypatch.setattr(iface, "history_exists", lambda _sid: False)
    monkeypatch.setattr(iface, "build_recovery_checkpointer", AsyncMock(return_value=None))
    import openjiuwen.core.session.agent as agent_module

    monkeypatch.setattr(agent_module, "create_agent_session", created)

    with pytest.raises(checkpoint_db.CheckpointUnavailableError) as exc_info:
        await adapter.start_interaction("test-session-4")

    assert exc_info.value.__cause__ is second
    assert created.call_count == 2
    assert diagnose_mock.await_count == 2
    adapter._instance.start.assert_not_awaited()


@pytest.mark.asyncio
async def test_start_interaction_corrupt_checkpoint_recovers_from_history(monkeypatch):
    adapter = _make_adapter()
    original = _sqlite_operational_error()
    failed_session = SimpleNamespace(pre_run=AsyncMock(side_effect=original))
    recovered_session = SimpleNamespace(pre_run=AsyncMock())
    created = Mock(side_effect=[failed_session, recovered_session])
    diagnose_mock = AsyncMock(return_value={
        "integrity": "corrupt",
        "integrity_detail": "quick_check failed: code=26 file is not a database",
    })
    isolated = SimpleNamespace()

    monkeypatch.setattr(iface, "diagnose_sqlite_checkpoint_failure", diagnose_mock)
    monkeypatch.setattr(iface, "history_exists", lambda _sid: True)
    monkeypatch.setattr(iface, "build_recovery_checkpointer", AsyncMock(return_value=isolated))
    import openjiuwen.core.session.agent as agent_module

    monkeypatch.setattr(agent_module, "create_agent_session", created)

    await adapter.start_interaction("test-session-recover")

    assert created.call_count == 2
    assert iface.build_recovery_checkpointer.await_count == 1
    adapter._instance.start.assert_awaited_once_with(session=recovered_session)


@pytest.mark.asyncio
async def test_start_interaction_corrupt_checkpoint_raises_when_recovery_checkpointer_unavailable(monkeypatch):
    adapter = _make_adapter()
    original = _sqlite_operational_error()
    failed_session = SimpleNamespace(pre_run=AsyncMock(side_effect=original))
    created = Mock(return_value=failed_session)
    diagnose_mock = AsyncMock(return_value={"integrity": "corrupt", "integrity_detail": "x"})

    monkeypatch.setattr(iface, "diagnose_sqlite_checkpoint_failure", diagnose_mock)
    monkeypatch.setattr(iface, "history_exists", lambda _sid: True)
    monkeypatch.setattr(iface, "build_recovery_checkpointer", AsyncMock(return_value=None))
    import openjiuwen.core.session.agent as agent_module

    monkeypatch.setattr(agent_module, "create_agent_session", created)

    with pytest.raises(checkpoint_db.CheckpointUnavailableError) as exc_info:
        await adapter.start_interaction("test-session-no-checkpointer")

    assert exc_info.value.__cause__ is original
    assert created.call_count == 1
    adapter._instance.start.assert_not_awaited()


@pytest.mark.asyncio
async def test_start_interaction_retry_failure_recovers_from_history(monkeypatch):
    adapter = _make_adapter()
    first = _sqlite_operational_error()
    second = _sqlite_operational_error()
    failed_sessions = [
        SimpleNamespace(pre_run=AsyncMock(side_effect=first)),
        SimpleNamespace(pre_run=AsyncMock(side_effect=second)),
    ]
    recovered_session = SimpleNamespace(pre_run=AsyncMock())
    created = Mock(side_effect=[*failed_sessions, recovered_session])
    diagnose_mock = AsyncMock(return_value={"integrity": "ok", "integrity_detail": "ok"})

    monkeypatch.setattr(iface, "diagnose_sqlite_checkpoint_failure", diagnose_mock)
    monkeypatch.setattr(iface, "history_exists", lambda _sid: True)
    monkeypatch.setattr(iface, "build_recovery_checkpointer", AsyncMock(return_value=SimpleNamespace()))
    import openjiuwen.core.session.agent as agent_module

    monkeypatch.setattr(agent_module, "create_agent_session", created)

    await adapter.start_interaction("test-session-retry-recover")

    assert created.call_count == 3
    adapter._instance.start.assert_awaited_once_with(session=recovered_session)


def test_recovery_checkpoint_dir_is_deterministic_and_isolated(monkeypatch, tmp_path):
    shared = tmp_path / "checkpoint.db"
    monkeypatch.setattr(checkpoint_db, "local_sqlite_checkpoint_path", lambda: shared)

    first = checkpoint_db.recovery_checkpoint_dir("sess-123")
    second = checkpoint_db.recovery_checkpoint_dir("sess-123")

    assert first == second
    assert first.parent.name == "recovered"
    assert first != shared
    assert first.name == "sess-123"
    assert checkpoint_db.recovery_checkpoint_dir("sess-456") != first


def test_recovery_checkpoint_dir_none_for_non_sqlite_or_unsafe_id(monkeypatch):
    monkeypatch.setattr(checkpoint_db, "local_sqlite_checkpoint_path", lambda: None)
    assert checkpoint_db.recovery_checkpoint_dir("sess-1") is None

    monkeypatch.setattr(
        checkpoint_db, "local_sqlite_checkpoint_path", lambda: Path("/tmp/checkpoint.db"),
    )
    assert checkpoint_db.recovery_checkpoint_dir("") is None
    assert checkpoint_db.recovery_checkpoint_dir("..") is None
    unsafe = checkpoint_db.recovery_checkpoint_dir("a/b\\c")
    assert unsafe is not None
    assert "/" not in unsafe.name and "\\" not in unsafe.name


@pytest.mark.asyncio
async def test_start_interaction_propagates_non_checkpoint_error(monkeypatch):
    adapter = _make_adapter()
    failed_session = SimpleNamespace(pre_run=AsyncMock(side_effect=RuntimeError("synthetic failure")))
    created = Mock(return_value=failed_session)
    diagnose_mock = AsyncMock()

    monkeypatch.setattr(iface, "diagnose_sqlite_checkpoint_failure", diagnose_mock)
    import openjiuwen.core.session.agent as agent_module

    monkeypatch.setattr(agent_module, "create_agent_session", created)

    with pytest.raises(RuntimeError, match="synthetic failure"):
        await adapter.start_interaction("test-session-5")

    assert created.call_count == 1
    diagnose_mock.assert_not_awaited()
    adapter._instance.start.assert_not_awaited()


def test_quick_check_failure_code_classification():
    class _CodeError(sqlite3.OperationalError):
        def __init__(self, code: int, message: str) -> None:
            super().__init__(message)
            self.sqlite_errorcode = code

    for code in (5, 6, 8, 10):
        result = checkpoint_db._quick_check_failure(
            "quick_check failed", _CodeError(code, "disk I/O error"),
        )
        assert result["integrity"] == "inconclusive"
    corrupt = checkpoint_db._quick_check_failure(
        "quick_check failed", _CodeError(26, "file is not a database"),
    )
    assert corrupt["integrity"] == "corrupt"


@pytest.mark.asyncio
async def test_diagnose_quick_check_exception_does_not_mask_read_failure(
    monkeypatch, tmp_path,
):
    db_path = _make_healthy_checkpoint(tmp_path)
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: tmp_path)
    monkeypatch.setattr(
        checkpoint_db,
        "_sync_sqlite_quick_check",
        Mock(side_effect=OSError("synthetic stat failure")),
    )

    diagnostic = await checkpoint_db.diagnose_sqlite_checkpoint_failure(
        "test-session-stat-error", _sqlite_operational_error(),
    )

    assert diagnostic["integrity"] == "inconclusive"
    assert "quick_check raised" in diagnostic["integrity_detail"]
    assert diagnostic["db_bytes"] == db_path.stat().st_size


@pytest.mark.asyncio
async def test_diagnostic_path_keeps_initialized_default_after_tenant_context(monkeypatch, tmp_path):
    default_dir = tmp_path / "default_workspace"
    tenant_dir = tmp_path / "tenant_workspace"
    monkeypatch.setattr(checkpoint_db, "get_configured_checkpoint_type", lambda: "persistence")
    monkeypatch.setattr(checkpoint_db, "is_enterprise", lambda: False)
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: default_dir)
    monkeypatch.setattr(
        checkpoint_db.CheckpointerFactory,
        "create",
        AsyncMock(return_value=SimpleNamespace(close=AsyncMock())),
    )

    await checkpoint_db.ensure_persistent_checkpointer()
    expected = checkpoint_db.legacy_sqlite_path(default_dir)
    assert checkpoint_db.local_sqlite_checkpoint_path() == expected

    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: tenant_dir)
    assert checkpoint_db.local_sqlite_checkpoint_path() == expected


def test_diagnostic_path_matches_process_default_checkpointer(monkeypatch, tmp_path):
    monkeypatch.delenv("CHECKPOINT_TYPE", raising=False)
    monkeypatch.delenv("CHECKPOINT_DB_TYPE", raising=False)
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: tmp_path)

    conf = checkpoint_db.build_checkpointer_conf("persistence", tmp_path)

    assert checkpoint_db.local_sqlite_checkpoint_path() == Path(conf["db_path"])


def test_non_local_sqlite_backends_return_no_checkpoint_path(monkeypatch, tmp_path):
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: tmp_path)
    monkeypatch.setattr(checkpoint_db, "is_enterprise", lambda: False)
    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    assert checkpoint_db.local_sqlite_checkpoint_path() is None

    monkeypatch.setenv("CHECKPOINT_TYPE", "in_memory")
    assert checkpoint_db.local_sqlite_checkpoint_path() is None

    monkeypatch.setenv("CHECKPOINT_TYPE", "persistence")
    monkeypatch.setenv("CHECKPOINT_DB_TYPE", "mysql")
    monkeypatch.setattr(checkpoint_db, "is_enterprise", lambda: True)
    monkeypatch.delenv("GATEWAY_DB_HOST", raising=False)
    # 企业版配了 mysql 但缺 GATEWAY_DB_HOST 时 builder 返回 None，实际仍落本地 sqlite。
    assert checkpoint_db.local_sqlite_checkpoint_path() == legacy_checkpoint_path(tmp_path)
    monkeypatch.setenv("GATEWAY_DB_HOST", "db.example.internal")
    assert checkpoint_db.local_sqlite_checkpoint_path() is None


def test_checkpoint_unreadable_message_localizes(monkeypatch):
    monkeypatch.setattr(checkpoint_db, "get_config", lambda: {"preferred_language": "zh"})
    assert "新建会话" in checkpoint_db.resolve_checkpoint_unreadable_message()

    monkeypatch.setattr(checkpoint_db, "get_config", lambda: {"preferred_language": "en"})
    assert "create a new session" in checkpoint_db.resolve_checkpoint_unreadable_message()


@pytest.mark.asyncio
async def test_start_interaction_diagnostic_failure_does_not_mask_retry(monkeypatch):
    adapter = _make_adapter()
    failed_session = SimpleNamespace(pre_run=AsyncMock(side_effect=_sqlite_operational_error()))
    retry_session = SimpleNamespace(pre_run=AsyncMock())
    created = Mock(side_effect=[failed_session, retry_session])

    monkeypatch.setattr(
        iface,
        "diagnose_sqlite_checkpoint_failure",
        AsyncMock(side_effect=OSError("synthetic diagnostic failure")),
    )
    import openjiuwen.core.session.agent as agent_module

    monkeypatch.setattr(agent_module, "create_agent_session", created)

    await adapter.start_interaction("test-session-6")

    assert created.call_count == 2
    adapter._instance.start.assert_awaited_once_with(session=retry_session)


@pytest.mark.asyncio
async def test_start_interaction_diagnostic_failure_still_raises_clear_error(monkeypatch):
    adapter = _make_adapter()
    first = _sqlite_operational_error()
    second = _sqlite_operational_error()
    created = Mock(side_effect=[
        SimpleNamespace(pre_run=AsyncMock(side_effect=first)),
        SimpleNamespace(pre_run=AsyncMock(side_effect=second)),
    ])
    monkeypatch.setattr(
        iface,
        "diagnose_sqlite_checkpoint_failure",
        AsyncMock(side_effect=OSError("synthetic diagnostic failure")),
    )
    import openjiuwen.core.session.agent as agent_module

    monkeypatch.setattr(agent_module, "create_agent_session", created)

    with pytest.raises(checkpoint_db.CheckpointUnavailableError) as exc_info:
        await adapter.start_interaction("test-session-7")

    assert exc_info.value.__cause__ is second
    assert created.call_count == 2


def test_chat_error_event_forwards_checkpoint_read_code_and_message():
    error = checkpoint_db.CheckpointUnavailableError()
    message = str(error)
    event = build_chat_error_event(
        error,
        message,
        default_code=default_internal_error_code(message),
    )

    assert event["event_type"] == "chat.error"
    assert event["code"] == checkpoint_db.CHECKPOINT_UNREADABLE_ERROR_CODE
    assert event["error"] == checkpoint_db.resolve_checkpoint_unreadable_message()


def test_chat_error_event_for_exception_preserves_details():
    class _DetailedError(RuntimeError):
        code = "llm_first_chunk_timeout"

        def __init__(self, message: str) -> None:
            super().__init__(message)
            self.details = {"stage": "first_chunk", "error_code": "llm_first_chunk_timeout"}

    event = build_chat_error_event(
        _DetailedError("timeout"),
        "timeout",
        default_code=default_internal_error_code("timeout"),
    )

    assert event["error_details"]["stage"] == "first_chunk"
    assert "模型首包等待超时" in event["error"]

# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Recovery-path integration tests: real persistence checkpointer + real session.

Simulates the #8618 fingerprint — one session's shared SQLite archive read fails
with a SQLite IO error while other keys/sessions stay readable — and verifies the
recovery path rebuilds that session on a deterministic isolated checkpointer and
backfills its context from history, without touching the unreadable shared row.
"""

from __future__ import annotations

import asyncio
import base64
import pickle
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.exc import OperationalError

from openjiuwen.core.foundation.llm import (
    AssistantMessage,
    ModelClientConfig,
    ModelRequestConfig,
    UserMessage,
)
from openjiuwen.core.session.checkpointer import CheckpointerFactory
from openjiuwen.core.single_agent import AgentCard, create_agent_session
from openjiuwen.core.single_agent.agents.react_agent import ReActAgent, ReActAgentConfig

from jiuwenswarm.agents.harness.common import session_ops_service
from jiuwenswarm.server.runtime.agent_adapter import interface_deep
from jiuwenswarm.server.runtime.agent_adapter.deep import checkpoint_db
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

CARD = AgentCard(id="main_agent")
CID = "default_context_id"
HEALTHY_SID = "healthy_session"
BROKEN_SID = "broken_session"


class _SqliteIOError(sqlite3.OperationalError):
    sqlite_errorcode = 10
    sqlite_errorname = "SQLITE_IOERR"


def _io_operational_error() -> OperationalError:
    return OperationalError("SELECT 1", {}, _SqliteIOError("disk I/O error"))


def _round(user: str, assistant: str, identity: str) -> list:
    return [
        UserMessage(content=user, metadata={"context_message_id": f"{identity}-q"}),
        AssistantMessage(content=assistant, metadata={"context_message_id": f"{identity}-a"}),
    ]


def _full_state(messages: list, **state):
    return {
        "agent_state": {},
        "global_state": {**state, "context": {CID: {"messages": messages, "offload_messages": {}}}},
    }


def _sqlite_rows(conn: sqlite3.Connection, sessions: dict[str, list]) -> None:
    conn.execute("CREATE TABLE kv_store (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    for sid, messages in sessions.items():
        blob = base64.b64encode(pickle.dumps(_full_state(messages))).decode("ascii")
        prefix = f"{sid}:agent:{CARD.id}:agent_state_blobs"
        conn.executemany(
            "INSERT INTO kv_store VALUES (?, ?)",
            [(f"{prefix}_dump_type", "pickle"), (prefix, "__BYTES__:" + blob)],
        )
    conn.commit()


def _messages(session) -> list:
    return [m.content for m in session.get_state("context")[CID]["messages"]]


@pytest.fixture(autouse=True)
def _reset_singleton():
    checkpoint_db.reset_shared_checkpoint_for_tests()
    yield
    checkpoint_db.reset_shared_checkpoint_for_tests()


def _make_adapter() -> JiuWenSwarmDeepAdapter:
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._instance = SimpleNamespace(card=CARD, start=AsyncMock())
    adapter._checkpointer = None
    adapter._stream_event_rail = None
    adapter._bind_request_env_overlay = lambda: (None, None, None)
    adapter._reset_request_env_bindings = Mock()
    return adapter


@pytest.mark.asyncio
async def test_recovery_redirects_to_isolated_checkpointer_and_backfills_history(
    monkeypatch, tmp_path,
):
    monkeypatch.setenv("CHECKPOINT_TYPE", "persistence")
    monkeypatch.delenv("CHECKPOINT_DB_TYPE", raising=False)
    monkeypatch.delenv("CHECKPOINT_JSONL_ROOT", raising=False)
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: tmp_path)

    shared = await checkpoint_db.ensure_persistent_checkpointer()
    isolated = None
    try:
        # Healthy session's archive row + the broken session's row both live in the
        # same shared SQLite file; only the broken session's read is made to fail.
        with closing(sqlite3.connect(str(tmp_path / "checkpoint.db"))) as conn:
            _sqlite_rows(conn, {
                HEALTHY_SID: _round("q-healthy", "a-healthy", "healthy"),
                BROKEN_SID: _round("q-broken", "a-broken", "broken"),
            })

        original_pre = shared.pre_agent_execute

        async def failing_pre(session, inputs):
            if session.session_id() == BROKEN_SID:
                raise _io_operational_error()
            return await original_pre(session, inputs)

        monkeypatch.setattr(shared, "pre_agent_execute", failing_pre)

        # Recovery gate reads this session's history (separate, readable file).
        monkeypatch.setattr(interface_deep, "history_exists", lambda sid: sid == BROKEN_SID)

        adapter = _make_adapter()
        await adapter.start_interaction(BROKEN_SID)

        recovered = adapter._instance.start.await_args.kwargs["session"]
        # The recovered session must be bound to the isolated checkpointer, not the shared one.
        assert recovered._inner.checkpointer() is not shared
        isolated = recovered._inner.checkpointer()
        isolated_path = tmp_path / "recovered" / BROKEN_SID / "checkpoint.db"
        assert isolated_path.is_file()

        # The healthy session's row is untouched and still reads back.
        healthy = create_agent_session(session_id=HEALTHY_SID, card=CARD)
        await original_pre(healthy._inner, None)
        assert _messages(healthy) == ["q-healthy", "a-healthy"]

        # Simulate DeepAgent.start() binding the recovered session, then backfill
        # context from history exactly as the request flow's warmup does.
        adapter._instance._interaction_session = recovered
        agent, _ = _agent(monkeypatch)
        adapter._instance.react_agent = agent
        monkeypatch.setattr(session_ops_service, "history_exists", lambda sid: sid == BROKEN_SID)
        monkeypatch.setattr(session_ops_service, "load_history_records", lambda sid: [
            {"role": "user", "content": "old prompt", "request_id": "first"},
            {"role": "assistant", "content": "old reply", "event_type": "chat.final", "request_id": "first"},
        ])

        assert await session_ops_service.warmup_session_context(
            deep_agent=adapter._instance, session_id=BROKEN_SID,
        )
        assert _messages(recovered) == ["old prompt", "old reply"]
    finally:
        if isolated is not None:
            try:
                await isolated.close()
            except Exception:
                pass
        close = getattr(shared, "close", None)
        if close is not None:
            await close()


def _agent(monkeypatch):
    agent = ReActAgent(card=CARD).configure(ReActAgentConfig(
        model_config_obj=ModelRequestConfig(model_name="mock-model"),
        model_client_config=ModelClientConfig(
            client_provider="OpenAI", api_key="mock", api_base="http://mock.invalid", verify_ssl=False,
        ),
        prompt_template=[{"role": "system", "content": "Test assistant"}],
    ))
    invoke = AsyncMock(return_value=AssistantMessage(content="mock reply", finish_reason="stop"))
    monkeypatch.setattr(agent, "_get_llm", lambda: SimpleNamespace(invoke=invoke))
    return agent, invoke

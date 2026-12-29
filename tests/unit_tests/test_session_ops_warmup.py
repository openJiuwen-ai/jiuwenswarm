from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from openjiuwen.core.foundation.llm.schema.message import (
    AssistantMessage,
    SystemMessage,
    UserMessage,
)


@pytest.fixture(autouse=True)
def semantic_history_reader(monkeypatch, tmp_path):
    """These tests isolate message conversion; bounded disk I/O has its own suite."""
    from jiuwenswarm.agents.harness.common import session_ops_service as service

    def materialize_history(sid):
        path = tmp_path / "history.jsonl"
        path.write_text(
            "".join(json.dumps(row) + "\n" for row in service.load_history_records(sid)),
            encoding="utf-8",
        )
        return path

    monkeypatch.setattr(service, "get_read_history_path", materialize_history)
    monkeypatch.setattr(service, "read_history_replay", lambda sid, **_kwargs: SimpleNamespace(
        records=service.load_history_records(sid), prefix_cursor=None))


def _deep_agent_with_empty_context():
    context_engine = SimpleNamespace(
        get_context=lambda *, session_id: None,
        create_context=AsyncMock(),
    )
    react_agent = SimpleNamespace(
        context_engine=context_engine,
        _config=SimpleNamespace(context_processors=[]),
    )
    return SimpleNamespace(react_agent=react_agent), context_engine


@pytest.mark.asyncio
@pytest.mark.parametrize("refresh_existing", [False, True])
async def test_cron_followup_refreshes_cached_context_and_keeps_completed_tail(monkeypatch, refresh_existing):
    from jiuwenswarm.agents.harness.common import session_ops_service

    deep_agent, context_engine = _deep_agent_with_empty_context()
    existing_context = SimpleNamespace(
        context_id=lambda: "default_context_id", save_state=lambda: {}, load_state=MagicMock(),
        get_messages=lambda: [UserMessage(content="Cached task")],
    )
    context_engine.get_context = lambda **_kwargs: existing_context
    context_engine.clear_context = AsyncMock()
    load_history = MagicMock(return_value=[
        {"role": "user", "request_id": "cron-1", "content": "Research task"},
        {"role": "user", "request_id": "web-1", "content": "Hello"},
        {"role": "assistant", "request_id": "cron-1", "event_type": "chat.final", "content": "Completed report"},
        {"role": "user", "request_id": "web-2", "content": "Queued input"},
    ])
    monkeypatch.setattr(session_ops_service, "history_exists", lambda _sid: True)
    monkeypatch.setattr(session_ops_service, "load_history_records", load_history)
    monkeypatch.setattr(session_ops_service, "resolve_live_agent_session", lambda *_args: object())

    assert await session_ops_service.warmup_session_context(
        deep_agent=deep_agent,
        session_id="__cron__session",
        history_before_request_id="web-1",
        refresh_existing=refresh_existing,
    )

    if refresh_existing:
        restored = existing_context.load_state.call_args.args[0]["default_context_id"]["messages"]
        assert [message.content for message in restored] == ["Research task", "Completed report"]
        context_engine.create_context.assert_awaited_once()
    else:
        load_history.assert_not_called()
        existing_context.load_state.assert_not_called()
        context_engine.create_context.assert_not_awaited()
    context_engine.clear_context.assert_not_awaited()


@pytest.mark.asyncio
async def test_warmup_restores_history_into_existing_empty_sdk_context(monkeypatch):
    from openjiuwen.core.context_engine import ContextEngine
    from jiuwenswarm.agents.harness.common import session_ops_service

    session_id = "empty-context-session"
    session = SimpleNamespace(get_session_id=lambda: session_id, get_state=lambda _key: None)
    context_engine = ContextEngine()
    context = await context_engine.create_context(session=session)
    assert not context.get_messages()
    deep_agent = SimpleNamespace(react_agent=SimpleNamespace(context_engine=context_engine))
    monkeypatch.setattr(session_ops_service, "history_exists", lambda _sid: True)
    monkeypatch.setattr(session_ops_service, "load_history_records", lambda _sid: [
        {"role": "user", "request_id": "previous", "content": "Saved question"},
        {"role": "assistant", "request_id": "previous", "event_type": "chat.final", "content": "Saved answer"},
    ])
    monkeypatch.setattr(session_ops_service, "resolve_live_agent_session", lambda *_args: session)

    assert await session_ops_service.warmup_session_context(
        deep_agent=deep_agent, session_id=session_id,
    )
    assert context_engine.get_context(session_id=session_id) is context
    assert [message.content for message in context.get_messages()] == ["Saved question", "Saved answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_history", [False, True])
async def test_cron_refresh_keeps_existing_context_and_session_state(monkeypatch, invalid_history):
    from openjiuwen.core.context_engine import ContextEngine
    from jiuwenswarm.agents.harness.common import session_ops_service

    session_id = "__cron__session"
    state = {}
    session = SimpleNamespace(get_session_id=lambda: session_id, get_state=state.get)
    context_engine = ContextEngine()
    existing_context = await context_engine.create_context(
        session=session, history_messages=[UserMessage(content="Cached task")],
    )
    state["context"] = {existing_context.context_id(): existing_context.save_state()}
    deep_agent = SimpleNamespace(react_agent=SimpleNamespace(context_engine=context_engine))
    monkeypatch.setattr(session_ops_service, "history_exists", lambda _sid: True)
    monkeypatch.setattr(session_ops_service, "load_history_records", lambda _sid: [
        {"role": "user", "request_id": "cron-1", "content": "Research task"},
        {"role": "assistant", "request_id": "cron-1", "event_type": "chat.final", "content": "Completed report"},
    ])
    monkeypatch.setattr(session_ops_service, "resolve_live_agent_session", lambda *_args: session)
    if invalid_history:
        monkeypatch.setattr(session_ops_service, "_build_context_messages_from_history", lambda _records: ([object()], 0))

    if invalid_history:
        from jiuwenswarm.server.runtime.session.history_replay import HistoryReplayError

        with pytest.raises(HistoryReplayError):
            await session_ops_service.warmup_session_context(
                deep_agent=deep_agent, session_id=session_id, refresh_existing=True,
            )
    else:
        assert await session_ops_service.warmup_session_context(
            deep_agent=deep_agent, session_id=session_id, refresh_existing=True,
        )
    assert context_engine.get_context(session_id=session_id) is existing_context
    await context_engine.create_context(session=session)
    expected = ["Cached task"] if invalid_history else ["Research task", "Completed report"]
    assert [message.content for message in existing_context.get_messages()] == expected
    assert not existing_context.get_messages(with_history=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "history_records",
    [
        pytest.param(
            [
                {"role": "user", "request_id": "request-old", "content": "旧问题"},
                {
                    "role": "assistant",
                    "request_id": "request-old",
                    "event_type": "chat.final",
                    "content": "旧回答",
                },
                {"role": "user", "request_id": "request-current", "content": "你好"},
                {"role": "user", "request_id": "request-later", "content": "后续消息"},
            ],
            id="excludes-current-request",
        ),
        pytest.param(
            [
                {"role": "user", "request_id": "request-old", "content": "旧问题"},
                {
                    "role": "assistant",
                    "request_id": "request-old",
                    "event_type": "chat.final",
                    "content": "旧回答",
                },
            ],
            id="current-write-not-visible",
        ),
    ],
)
async def test_warmup_excludes_current_request_from_restored_history(monkeypatch, history_records):
    from jiuwenswarm.agents.harness.common import session_ops_service

    deep_agent, context_engine = _deep_agent_with_empty_context()
    monkeypatch.setattr(session_ops_service, "history_exists", lambda _session_id: True)
    monkeypatch.setattr(
        session_ops_service,
        "load_history_records",
        lambda _session_id: history_records,
    )
    monkeypatch.setattr(
        session_ops_service,
        "resolve_live_agent_session",
        lambda _deep_agent, _session_id: object(),
    )

    restored = await session_ops_service.warmup_session_context(
        deep_agent=deep_agent,
        session_id="session-1",
        history_before_request_id="request-current",
    )

    assert restored is True
    history_messages = context_engine.create_context.await_args.kwargs[
        "history_messages"
    ]
    assert [message.content for message in history_messages] == ["旧问题", "旧回答"]


@pytest.mark.asyncio
async def test_warmup_does_not_restore_first_current_user_message(monkeypatch):
    from jiuwenswarm.agents.harness.common import session_ops_service

    deep_agent, context_engine = _deep_agent_with_empty_context()
    monkeypatch.setattr(session_ops_service, "history_exists", lambda _session_id: True)
    monkeypatch.setattr(
        session_ops_service,
        "load_history_records",
        lambda _session_id: [
            {"role": "user", "request_id": "request-current", "content": "你好"},
        ],
    )

    restored = await session_ops_service.warmup_session_context(
        deep_agent=deep_agent,
        session_id="session-1",
        history_before_request_id="request-current",
    )

    assert restored is False
    context_engine.create_context.assert_not_awaited()


@pytest.mark.parametrize(("written", "pending", "has_prefix"), [
    (b"", ["current"], False),
    (b'{"role":"user","request_id":"current"}\n', ["current"], False),
    (b'{"role":"user","request_id":"current"}\n', ["previous", "current"], True),
    (b'{"role":"user","request_id":"previous"}\n', ["current"], True),
    (b'\n{"role":"user","request_id":"current"}\n', [], True),
    (b'{"role":\n"user","request_id":"current"}\n', [], True),
])
def test_recovery_prefix_fast_check_includes_pending_records(tmp_path, monkeypatch, written, pending, has_prefix):
    from contextlib import nullcontext

    from jiuwenswarm.agents.harness.common import session_ops_service as service
    from jiuwenswarm.server.runtime.session import session_history

    path = tmp_path / "history.jsonl"
    if written:
        path.write_bytes(written)
    monkeypatch.setattr(service, "get_read_history_path", lambda _sid: path)
    monkeypatch.setattr(service.lc, "resource_lock", lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(service.lc, "guard", lambda _sid: None)
    monkeypatch.setattr(session_history, "pending_history_records", lambda _sid: [
        {"role": "user", "request_id": rid} for rid in pending
    ])

    assert service._has_recovery_prefix("session-1", "current") is has_prefix


@pytest.mark.asyncio
async def test_fork_context_falls_back_to_copied_disk_history(monkeypatch):
    from jiuwenswarm.agents.harness.common import session_ops_service

    create_new_context_engine = AsyncMock()
    deep_agent = SimpleNamespace(
        get_current_context=MagicMock(side_effect=RuntimeError("source context missing")),
        create_new_context_engine=create_new_context_engine,
    )
    monkeypatch.setattr(
        session_ops_service,
        "load_history_records",
        lambda session_id: [
            {"role": "user", "content": "源问题"},
            {
                "role": "assistant",
                "event_type": "chat.final",
                "content": "源回答",
            },
        ] if session_id == "fork-target" else [],
    )

    copied = await session_ops_service.copy_session_context(
        deep_agent,
        "fork-source",
        "fork-target",
    )

    assert copied is True
    messages = create_new_context_engine.await_args.kwargs["messages"]
    assert [message.role for message in messages] == ["system", "user", "assistant"]
    assert "fork-source" in messages[0].content
    assert [message.content for message in messages[1:]] == ["源问题", "源回答"]


@pytest.mark.asyncio
async def test_fork_context_marks_live_source_history(monkeypatch):
    from jiuwenswarm.agents.harness.common import session_ops_service

    create_new_context_engine = AsyncMock()
    deep_agent = SimpleNamespace(
        get_current_context=MagicMock(return_value=[
            UserMessage(content="源问题"),
            AssistantMessage(content="源回答"),
        ]),
        create_new_context_engine=create_new_context_engine,
    )

    copied = await session_ops_service.copy_session_context(
        deep_agent,
        "fork-source",
        "fork-target",
    )

    assert copied is True
    messages = create_new_context_engine.await_args.kwargs["messages"]
    assert isinstance(messages[0], SystemMessage)
    assert "fork-source" in messages[0].content
    assert [message.content for message in messages[1:]] == ["源问题", "源回答"]


@pytest.mark.asyncio
async def test_warmup_restores_fork_origin_semantics_from_copied_history(monkeypatch):
    from jiuwenswarm.agents.harness.common import session_ops_service

    deep_agent, context_engine = _deep_agent_with_empty_context()
    monkeypatch.setattr(session_ops_service, "history_exists", lambda _session_id: True)
    monkeypatch.setattr(
        session_ops_service,
        "load_history_records",
        lambda _session_id: [
            {
                "role": "user",
                "request_id": "request-old",
                "content": "源问题",
                "forked_from": {"session_id": "fork-source"},
            },
            {
                "role": "assistant",
                "request_id": "request-old",
                "event_type": "chat.final",
                "content": "源回答",
                "forked_from": {"session_id": "fork-source"},
            },
        ],
    )
    monkeypatch.setattr(
        session_ops_service,
        "resolve_live_agent_session",
        lambda _deep_agent, _session_id: object(),
    )

    restored = await session_ops_service.warmup_session_context(
        deep_agent=deep_agent,
        session_id="fork-target",
    )

    assert restored is True
    history_messages = context_engine.create_context.await_args.kwargs[
        "history_messages"
    ]
    assert [message.role for message in history_messages] == [
        "system",
        "user",
        "assistant",
    ]
    assert "fork-source" in history_messages[0].content
    assert [message.content for message in history_messages[1:]] == ["源问题", "源回答"]


@pytest.mark.asyncio
async def test_warmup_restores_fork_origin_from_session_metadata(monkeypatch):
    from jiuwenswarm.agents.harness.common import session_ops_service
    from jiuwenswarm.server.runtime.session import session_metadata

    deep_agent, context_engine = _deep_agent_with_empty_context()
    monkeypatch.setattr(session_ops_service, "history_exists", lambda _session_id: True)
    monkeypatch.setattr(
        session_ops_service,
        "load_history_records",
        lambda _session_id: [
            {
                "role": "user",
                "request_id": "request-old",
                "content": "压缩后仍保留的问题",
            },
            {
                "role": "assistant",
                "request_id": "request-old",
                "event_type": "chat.final",
                "content": "压缩后仍保留的回答",
            },
        ],
    )
    monkeypatch.setattr(
        session_metadata,
        "get_session_metadata",
        lambda _session_id, **_kwargs: {"forked_from": "fork-source"},
    )
    monkeypatch.setattr(
        session_ops_service,
        "resolve_live_agent_session",
        lambda _deep_agent, _session_id: object(),
    )

    restored = await session_ops_service.warmup_session_context(
        deep_agent=deep_agent,
        session_id="fork-target",
    )

    assert restored is True
    history_messages = context_engine.create_context.await_args.kwargs[
        "history_messages"
    ]
    assert [message.role for message in history_messages] == [
        "system",
        "user",
        "assistant",
    ]
    assert "fork-source" in history_messages[0].content

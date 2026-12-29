"""A cross-session message sent with ``expect_reply`` gets the target's outcome back as a new message."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import sqlite3
import time
from types import SimpleNamespace
from uuid import UUID

import pytest

from jiuwenswarm.server.runtime.session import session_message_store
from jiuwenswarm.server.runtime.session.session_message_service import (
    SessionMessageExecutionResult,
    SessionMessageService,
    SessionMessageSource,
)
from jiuwenswarm.server.runtime.session.session_message_store import (
    SessionMessageIdempotencyConflict,
    SessionMessageStore,
)


class _Admission:
    def __init__(self) -> None:
        self.active: set[str] = set()

    async def begin_session_message(self, session_id: str, run_id: str) -> None:
        self.active.add(session_id)

    async def end_session_message(self, session_id: str, run_id: str) -> None:
        self.active.discard(session_id)

    def is_user_active(self, session_id: str) -> bool:
        return False

    def is_session_message_active(self, session_id: str) -> bool:
        return session_id in self.active


def _metadata(session_id: str) -> dict:
    return {
        "session_id": session_id,
        "title": session_id.title(),
        "user_id": "user-1",
        "channel_id": "web",
        "mode": "agent.code.normal",
    }


def _source(call: str) -> SessionMessageSource:
    return SessionMessageSource(
        session_id="source-1",
        request_id="request-1",
        tool_call_id=call,
        idempotency_key=call,
        user_id="user-1",
    )


class _InMilliseconds(str):
    """An answer saved with a millisecond timestamp, as a turn resumed after a task pane's tool call saves it."""


def _say(sessions_dir, session_id: str, *finals: str) -> None:
    """Append what the session's agent answered, as its history saves it."""
    path = sessions_dir / session_id / "history.jsonl"
    path.parent.mkdir(exist_ok=True)
    with path.open("a", encoding="utf-8") as history:
        for content in finals:
            now = time.time()
            history.write(
                json.dumps(
                    {
                        "role": "assistant",
                        "event_type": "chat.final",
                        "content": str(content),
                        "timestamp": now * 1000
                        if isinstance(content, _InMilliseconds)
                        else now,
                    }
                )
                + "\n"
            )


def _messages(store: SessionMessageStore) -> list[sqlite3.Row]:
    with sqlite3.connect(store.path) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(
            "SELECT * FROM session_messages ORDER BY sequence"
        ).fetchall()


async def _until(condition, timeout: float = 5.0) -> None:
    async def poll() -> None:
        while not condition():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(poll(), timeout)


@pytest.fixture
def mailbox(tmp_path, monkeypatch):
    """A service whose targets answer with ``outcomes[session_id]`` after saying ``answers[session_id]``."""
    from jiuwenswarm.server.runtime.session import session_history

    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    answers: dict[str, tuple[str, ...]] = {}
    outcomes: dict[str, SessionMessageExecutionResult] = {}
    ran: list[tuple[str, str]] = []

    async def execute(record):
        ran.append((record.target_session_id, record.content))
        _say(
            tmp_path,
            record.target_session_id,
            *answers.get(record.target_session_id, ()),
        )
        return outcomes.get(
            record.target_session_id, SessionMessageExecutionResult(status="succeeded")
        )

    store = SessionMessageStore(tmp_path / "messages.sqlite3")
    service = SessionMessageService(
        store=store, admission=_Admission(), execute=execute
    )
    monkeypatch.setattr(service, "_session_metadata", _metadata)
    yield service, store, answers, outcomes, ran, tmp_path


@pytest.mark.asyncio
async def test_the_targets_last_answer_of_the_turn_comes_back_to_the_source_and_runs_there(
    mailbox,
):
    service, store, answers, _, ran, sessions_dir = mailbox
    _say(sessions_dir, "target-1", "an answer from an earlier turn")
    answers["target-1"] = (
        "Reading the sheet first.",
        "Sheet B has 65 rows; March differs: 70 vs 75.",
    )
    try:
        sent = await service.send_message(
            _source("call-1"),
            target_session_id="target-1",
            message="read your sheet",
            reply_requested=True,
        )
        await _until(lambda: len(ran) == 2)
        await _until(
            lambda: all(row["status"] == "succeeded" for row in _messages(store))
        )
    finally:
        await service.stop()

    request, reply = _messages(store)
    assert sent["reply_requested"] is True
    assert (reply["source_session_id"], reply["target_session_id"]) == (
        "target-1",
        "source-1",
    )
    assert reply["content"] == (
        f"Result of your message {request['message_id']}: this session finished it. "
        "Its final answer:\n\nSheet B has 65 rows; March differs: 70 vs 75."
    )
    assert ran[1] == ("source-1", reply["content"])
    assert (reply["chain_id"], reply["parent_message_id"]) == (
        request["chain_id"],
        request["message_id"],
    )
    assert reply["hop_count"] == request["hop_count"]
    assert reply["reply_requested"] == 0


@pytest.mark.asyncio
async def test_an_answer_saved_in_milliseconds_after_a_pane_tool_call_is_the_one_that_comes_back(
    mailbox,
):
    service, store, answers, _, ran, _ = mailbox
    answers["target-1"] = (
        "Reading the sheet first.",
        _InMilliseconds("Sheet B has 65 rows."),
    )
    try:
        await service.send_message(
            _source("call-1"),
            target_session_id="target-1",
            message="read your sheet",
            reply_requested=True,
        )
        await _until(lambda: len(ran) == 2)
    finally:
        await service.stop()

    assert ran[1][1].endswith("Its final answer:\n\nSheet B has 65 rows.")


@pytest.mark.asyncio
async def test_a_message_sent_without_expect_reply_gets_none(mailbox):
    service, store, answers, _, ran, _ = mailbox
    answers["target-1"] = ("done",)
    try:
        await service.send_message(
            _source("call-1"), target_session_id="target-1", message="read your sheet"
        )
        await _until(lambda: _messages(store)[0]["status"] == "succeeded")
        await asyncio.sleep(0.05)
    finally:
        await service.stop()

    assert len(_messages(store)) == 1
    assert ran == [("target-1", "read your sheet")]


@pytest.mark.asyncio
async def test_a_target_that_did_not_finish_tells_the_source_why(mailbox):
    service, store, _, outcomes, ran, _ = mailbox
    outcomes["target-1"] = SessionMessageExecutionResult(
        status="failed",
        error_code="EXECUTION_FAILED",
        error="model quota exceeded",
    )
    try:
        await service.send_message(
            _source("call-1"),
            target_session_id="target-1",
            message="read your sheet",
            reply_requested=True,
        )
        await _until(lambda: len(ran) == 2)
    finally:
        await service.stop()

    request, reply = _messages(store)
    assert reply["content"] == (
        f"Your message {request['message_id']} did not finish in this session (failed: model quota exceeded). "
        "Read its history with session_read for what it did."
    )


@pytest.mark.asyncio
async def test_the_result_is_returned_once_however_often_the_outcome_is_announced(
    mailbox,
):
    service, store, answers, _, ran, _ = mailbox
    answers["target-1"] = ("done",)
    try:
        sent = await service.send_message(
            _source("call-1"),
            target_session_id="target-1",
            message="read your sheet",
            reply_requested=True,
        )
        await _until(lambda: len(ran) == 2)
        await service._notify(store.get(sent["message_id"]))
        await asyncio.sleep(0.05)
    finally:
        await service.stop()

    assert len(_messages(store)) == 2
    assert len(ran) == 2


@pytest.mark.asyncio
async def test_an_uncertain_outcome_resolved_as_succeeded_returns_the_answer_too(
    mailbox,
):
    service, store, answers, outcomes, ran, _ = mailbox
    outcomes["target-1"] = SessionMessageExecutionResult(
        status="unknown", error="the host restarted"
    )
    answers["target-1"] = ("Sheet B has 65 rows.",)
    try:
        sent = await service.send_message(
            _source("call-1"),
            target_session_id="target-1",
            message="read your sheet",
            reply_requested=True,
        )
        await _until(lambda: len(ran) == 2)
        await service._notify(
            dataclasses.replace(store.get(sent["message_id"]), status="succeeded")
        )
        await _until(lambda: len(ran) == 3)
    finally:
        await service.stop()

    replies = [row["content"] for row in _messages(store)[1:]]
    assert replies[0].startswith(
        f"Your message {sent['message_id']} did not finish in this session (unknown"
    )
    assert replies[1].endswith("Its final answer:\n\nSheet B has 65 rows.")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "refusal",
    [
        {
            "accepted": False,
            "code": "SESSION_SEND_DENIED",
            "error": "a policy hook refused it",
        },
        RuntimeError("the mailbox is gone"),
    ],
)
async def test_a_reply_that_cannot_be_sent_is_logged_and_never_breaks_the_status_push(
    mailbox,
    monkeypatch,
    caplog,
    refusal,
):
    service, store, *_ = mailbox
    # Keep the generated ID out of the phone-number masking rule without disabling log masking.
    fixed_id = UUID("abcdefab-cdef-4abc-8def-abcdefabcdef")
    monkeypatch.setattr(
        session_message_store, "uuid", SimpleNamespace(uuid4=lambda: fixed_id)
    )
    record, _ = store.enqueue(
        owner_scope_id="user-1",
        source_session_id="source-1",
        source_title_snapshot="Source",
        source_request_id="request-1",
        source_tool_call_id="call-1",
        idempotency_key="call-1",
        target_session_id="target-1",
        content="read your sheet",
        hop_count=1,
        reply_requested=True,
    )

    async def send_message(*_args, **_kwargs):
        if isinstance(refusal, Exception):
            raise refusal
        return refusal

    monkeypatch.setattr(service, "send_message", send_message)
    with caplog.at_level(logging.WARNING):
        await service._notify(dataclasses.replace(record, status="succeeded"))
    await service.stop()

    assert any(record.message_id in message for message in caplog.messages)


@pytest.mark.asyncio
async def test_a_message_that_expects_a_reply_runs_as_its_own_task(mailbox):
    service, store, _, _, ran, _ = mailbox
    try:
        sent = await service.send_message(
            _source("call-1"),
            target_session_id="target-1",
            message="read your sheet",
            input_mode="steer",
            reply_requested=True,
        )
        await _until(lambda: len(ran) == 2)
    finally:
        await service.stop()

    assert sent["input_mode"] == ""
    assert _messages(store)[0]["requested_input_mode"] == ""


def test_an_existing_mailbox_gains_the_reply_flag_and_a_retry_must_keep_it(
    tmp_path,
) -> None:
    path = tmp_path / "messages.sqlite3"
    SessionMessageStore(path).ensure_schema()
    with sqlite3.connect(path) as conn:
        conn.execute("ALTER TABLE session_messages DROP COLUMN reply_requested")
    store = SessionMessageStore(path)
    common = {
        "owner_scope_id": "user-1",
        "source_session_id": "source-1",
        "source_title_snapshot": "Source",
        "source_request_id": "request-1",
        "source_tool_call_id": "call-1",
        "idempotency_key": "call-1",
        "target_session_id": "target-1",
        "content": "read your sheet",
        "hop_count": 1,
    }

    record, created = store.enqueue(**common, reply_requested=True)
    again, created_again = store.enqueue(**common, reply_requested=True)

    assert (created, record.reply_requested) == (True, True)
    assert (created_again, again.message_id) == (False, record.message_id)
    with pytest.raises(SessionMessageIdempotencyConflict):
        store.enqueue(**common)


@pytest.mark.asyncio
async def test_the_tool_passes_expect_reply_on_and_offers_it_to_the_model() -> None:
    from jiuwenswarm.agents.harness.common.tools import (
        session_messaging_toolkit as toolkit_module,
    )

    received = []

    class _Service:
        async def send_message(self, source, **kwargs):
            received.append(kwargs["reply_requested"])
            return {"accepted": True}

    toolkit = toolkit_module.SessionMessagingToolkit(service=_Service())
    route = toolkit_module.bind_session_messaging_route(
        session_id="source-1", request_id="request-1", user_id="user-1"
    )
    call = toolkit_module._SESSION_MESSAGING_TOOL_CALL_ID.set("tool-call-1")
    try:
        for written in (True, "True", "true", 1, False, "false", None):
            await toolkit.send_message(
                "target-1", "read your sheet", expect_reply=written
            )
        await toolkit.send_message("target-1", "read your sheet")
    finally:
        toolkit_module._SESSION_MESSAGING_TOOL_CALL_ID.reset(call)
        toolkit_module.reset_session_messaging_route(route)

    send = next(
        tool for tool in toolkit.get_tools() if tool.card.name == "session_send_message"
    )
    assert received == [True, True, True, True, False, False, False, False]
    assert send.card.input_params["properties"]["expect_reply"]["type"] == "boolean"

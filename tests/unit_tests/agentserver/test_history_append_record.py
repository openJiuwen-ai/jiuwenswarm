"""Regression coverage for the cron failure-history append RPC."""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import Future
from types import SimpleNamespace

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.context import build_ws_request_context
from jiuwenswarm.server.handlers import session as session_handlers
from jiuwenswarm.server.transports import ws_sink


async def _append(request: AgentRequest) -> None:
    await session_handlers.handle_history_append_record(
        build_ws_request_context(SimpleNamespace(), _FakeWebSocket(), request, asyncio.Lock())
    )


class _FakeWebSocket:
    pass


def test_cron_failure_writer_deduplicates_by_request_without_modifying_new_turn(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.session import session_history

    history = tmp_path / "history.jsonl"
    original = [
        {"request_id": "first", "role": "assistant", "event_type": "chat.error", "content": "original error"},
        {"request_id": "next", "role": "user", "content": "followup"},
    ]
    history.write_text("".join(json.dumps(record) + "\n" for record in original), encoding="utf-8")
    monkeypatch.setattr(session_history, "use_legacy_history_json", lambda: False)
    monkeypatch.setattr(session_history, "_ensure_jsonl_bootstrap", lambda session_id: history)
    fallback = {"request_id": "first", "role": "assistant", "event_type": "chat.error", "content": "fallback", "cron_failure_record": True}
    session_history._write_item("session", fallback)
    assert [json.loads(line) for line in history.read_text(encoding="utf-8").splitlines()] == original
    fallback = {**fallback, "request_id": "another-run"}
    session_history._write_item("session", fallback)
    session_history._write_item("session", fallback)
    session_history._write_item("session", {
        "request_id": "another-run", "role": "assistant", "event_type": "chat.error", "content": "late primary",
    })
    assert [json.loads(line) for line in history.read_text(encoding="utf-8").splitlines()] == [*original, fallback]


@pytest.mark.asyncio
@pytest.mark.parametrize("cron_failure", [False, True])
async def test_history_append_record_persists_and_waits_for_completion(monkeypatch, cron_failure) -> None:
    appended: dict = {}
    sent: list[dict] = []
    receipt: Future[None] = Future()
    receipt.set_result(None)

    monkeypatch.setattr(
        session_handlers,
        "append_history_record",
        lambda **kwargs: appended.update(kwargs),
    )
    monkeypatch.setattr(
        session_handlers,
        "enqueue_history_request_completion",
        lambda *_args, **_kwargs: receipt,
    )
    monkeypatch.setattr(
        ws_sink,
        "encode_agent_response_for_wire",
        lambda response, *, response_id: {
            "response_id": response_id,
            "ok": response.ok,
            "payload": response.payload,
        },
    )

    async def _capture_send(_ws, wire):
        sent.append(wire)

    monkeypatch.setattr(ws_sink, "send_wire_payload", _capture_send)
    request = AgentRequest(
        request_id="rpc-1",
        channel_id="__cron__",
        session_id="cron-session",
        req_method=ReqMethod.HISTORY_APPEND_RECORD,
        timestamp=123.5,
        params={
            "request_id": "cron-request-1",
            "channel_id": "web",
            "role": "assistant",
            "event_type": "chat.error" if cron_failure else "chat.final",
            "cron_failure_record": cron_failure,
            "mode": "deep",
            "content": "[cron] task failed",
        },
    )

    await _append(request)

    assert appended == {
        "session_id": "cron-session",
        "request_id": "cron-request-1",
        "channel_id": "web",
        "role": "assistant",
        "content": "[cron] task failed",
        "timestamp": 123.5,
        "event_type": "chat.error" if cron_failure else "chat.final",
        "mode": "deep",
        "extra": {"cron_failure_record": True, "error": "[cron] task failed"} if cron_failure else None,
    }
    assert sent == [
        {
            "response_id": "rpc-1",
            "ok": True,
            "payload": {"persisted": True, "session_id": "cron-session"},
        }
    ]


@pytest.mark.asyncio
async def test_history_append_record_backfills_empty_title(monkeypatch) -> None:
    """cron 失败补写携带 title：空标题回填，已有标题不覆盖。"""
    receipt: Future[None] = Future()
    receipt.set_result(None)
    monkeypatch.setattr(
        session_handlers, "append_history_record", lambda **kwargs: None
    )
    monkeypatch.setattr(
        session_handlers,
        "enqueue_history_request_completion",
        lambda *_args, **_kwargs: receipt,
    )
    monkeypatch.setattr(
        ws_sink,
        "encode_agent_response_for_wire",
        lambda response, *, response_id: {
            "response_id": response_id,
            "ok": response.ok,
            "payload": response.payload,
        },
    )

    async def _capture_send(_ws, wire):
        pass

    monkeypatch.setattr(ws_sink, "send_wire_payload", _capture_send)
    # get_session_metadata 走会话处理模块的绑定；
    # update_session_metadata 是函数里临时导入的，要改原来那个模块。
    from jiuwenswarm.server.runtime.session import session_metadata

    stored = {"title": ""}
    updates: list[dict] = []
    monkeypatch.setattr(
        session_handlers, "get_session_metadata", lambda _sid, **_kw: dict(stored)
    )
    monkeypatch.setattr(
        session_metadata, "update_session_metadata", lambda **kw: updates.append(kw)
    )

    def _request(req_id: str) -> AgentRequest:
        return AgentRequest(
            request_id=req_id,
            channel_id="__cron__",
            session_id="cron-session",
            req_method=ReqMethod.HISTORY_APPEND_RECORD,
            timestamp=123.5,
            params={
                "request_id": "cron-request-1",
                "channel_id": "web",
                "role": "assistant",
                "content": "[cron] task failed",
                "title": "每日站会纪要",
            },
        )

    await _append(_request("rpc-title"))
    assert updates == [
        {
            "session_id": "cron-session",
            "title": "每日站会纪要",
            "touch_last_message_at": False,
        }
    ]

    stored["title"] = "已有标题"
    await _append(_request("rpc-title-keep"))
    assert len(updates) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("append_status", ["persisted", "duplicate", "rejected"])
async def test_history_append_record_closes_request_only_for_a_new_row(
    monkeypatch, append_status
) -> None:
    from unittest.mock import AsyncMock

    from jiuwenswarm.extensions_v2.event_types.session_history import SessionAppendResult

    completions: list[tuple] = []
    sent: list[dict] = []
    receipt: Future[None] = Future()
    receipt.set_result(None)
    monkeypatch.setattr(
        session_handlers,
        "run_history_io",
        AsyncMock(
            return_value=SessionAppendResult(
                append_status, "cron-session", "cron-request-1:assistant"
            )
        ),
    )
    monkeypatch.setattr(
        session_handlers,
        "enqueue_history_request_completion",
        lambda *args, **kwargs: completions.append((args, kwargs)) or receipt,
    )
    monkeypatch.setattr(
        ws_sink,
        "encode_agent_response_for_wire",
        lambda response, *, response_id: {
            "response_id": response_id,
            "ok": response.ok,
            "payload": response.payload,
        },
    )

    async def _capture_send(_ws, wire):
        sent.append(wire)

    monkeypatch.setattr(ws_sink, "send_wire_payload", _capture_send)
    request = AgentRequest(
        request_id="rpc-dedup",
        channel_id="__cron__",
        session_id="cron-session",
        req_method=ReqMethod.HISTORY_APPEND_RECORD,
        timestamp=123.5,
        params={
            "request_id": "cron-request-1",
            "channel_id": "web",
            "role": "assistant",
            "event_type": "chat.error",
            "cron_failure_record": True,
            "content": "[cron] task failed",
        },
    )

    await _append(request)

    if append_status == "persisted":
        assert completions == [
            (("cron-session", "cron-request-1"), {"terminal_status": "failed"})
        ]
        assert sent[-1]["ok"] is True
    elif append_status == "duplicate":
        assert completions == []
        assert sent[-1]["ok"] is True
    else:
        assert completions == []
        assert sent[-1]["ok"] is False


@pytest.mark.asyncio
async def test_history_append_record_rejects_missing_session_or_content(monkeypatch) -> None:
    sent: list[dict] = []
    monkeypatch.setattr(
        ws_sink,
        "encode_agent_response_for_wire",
        lambda response, *, response_id: {
            "response_id": response_id,
            "ok": response.ok,
            "payload": response.payload,
        },
    )

    async def _capture_send(_ws, wire):
        sent.append(wire)

    monkeypatch.setattr(ws_sink, "send_wire_payload", _capture_send)
    request = AgentRequest(
        request_id="rpc-missing",
        req_method=ReqMethod.HISTORY_APPEND_RECORD,
        params={},
    )

    await _append(request)

    assert sent == [
        {
            "response_id": "rpc-missing",
            "ok": False,
            "payload": {
                "error": "session_id and content required",
                "code": "BAD_REQUEST",
            },
        }
    ]


@pytest.mark.asyncio
async def test_history_append_record_rejects_invalid_session_id(monkeypatch) -> None:
    sent: list[dict] = []
    monkeypatch.setattr(
        ws_sink,
        "encode_agent_response_for_wire",
        lambda response, *, response_id: {
            "response_id": response_id,
            "ok": response.ok,
            "payload": response.payload,
        },
    )

    async def _capture_send(_ws, wire):
        sent.append(wire)

    monkeypatch.setattr(ws_sink, "send_wire_payload", _capture_send)
    request = AgentRequest(
        request_id="rpc-invalid-session",
        req_method=ReqMethod.HISTORY_APPEND_RECORD,
        params={"session_id": "../outside", "content": "must not be written"},
    )

    await _append(request)

    assert sent == [
        {
            "response_id": "rpc-invalid-session",
            "ok": False,
            "payload": {
                "error": "session_id and content required",
                "code": "BAD_REQUEST",
            },
        }
    ]

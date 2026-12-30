from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.server.handlers import session as session_handlers


class _Sink:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_wire(self, wire: dict) -> bool:
        self.sent.append(wire)
        return True


def _context(params: dict, *, is_stream: bool = False) -> tuple[RequestContext, _Sink]:
    sink = _Sink()
    request = AgentRequest(
        request_id="history-default",
        channel_id="web",
        req_method="history.get",
        params={"session_id": "web_default_1", **params},
        is_stream=is_stream,
    )
    return RequestContext(request, sink, "test", SimpleNamespace()), sink


@pytest.fixture
def _history(monkeypatch, tmp_path):
    captured: dict = {}

    def _get(session_id: str, page_idx: int, sessions_root: str | None = None):
        captured["page_idx"] = page_idx
        if page_idx <= 0:
            return None
        return {
            "messages": [{"role": "user", "content": "hello"}],
            "total_pages": 1,
            "page_idx": page_idx,
        }

    monkeypatch.setattr(session_handlers, "get_conversation_history", _get)
    monkeypatch.setattr(
        session_handlers, "_sessions_dir_for_request", lambda _request: tmp_path
    )
    monkeypatch.setattr(
        session_handlers,
        "encode_agent_response_for_wire",
        lambda resp, response_id: {"payload": resp.payload, "ok": resp.ok},
    )
    monkeypatch.setattr(
        session_handlers,
        "encode_agent_chunk_for_wire",
        lambda chunk, response_id, sequence: {"payload": chunk.payload},
    )
    return captured


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params,expected",
    [({}, 1), ({"page_idx": 2}, 2), ({"page_idx": "2"}, 2)],
)
async def test_unary_history_defaults_to_first_page(_history, params, expected):
    ctx, sink = _context(params)

    await session_handlers.handle_history_get(ctx)

    assert _history["page_idx"] == expected
    assert sink.sent[0]["payload"]["page_idx"] == expected


@pytest.mark.asyncio
async def test_unary_history_explicit_zero_page_is_rejected(_history):
    ctx, sink = _context({"page_idx": 0})

    await session_handlers.handle_history_get(ctx)

    assert _history["page_idx"] == 0
    assert sink.sent[0]["ok"] is False
    assert (
        sink.sent[0]["payload"]["error"]
        == "invalid page_idx or session history not found"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params,expected",
    [
        ({"page_idx": "abc"}, 0),
        ({"page_idx": -1}, -1),
        ({"page_idx": "-1"}, 0),
        ({"page_idx": ""}, 0),
    ],
)
async def test_unary_history_explicit_invalid_page_is_rejected(
    _history, params, expected
):
    ctx, sink = _context(params)

    await session_handlers.handle_history_get(ctx)

    assert _history["page_idx"] == expected
    assert sink.sent[0]["ok"] is False
    assert (
        sink.sent[0]["payload"]["error"]
        == "invalid page_idx or session history not found"
    )


@pytest.mark.asyncio
async def test_stream_history_defaults_to_first_page(_history, monkeypatch):
    async def _no_todos(_ctx, _session_id):
        return None

    monkeypatch.setattr(session_handlers, "_todo_snapshot_for_history", _no_todos)
    ctx, sink = _context({}, is_stream=True)

    await session_handlers.handle_history_get_stream(ctx)

    assert _history["page_idx"] == 1
    assert sink.sent[0]["payload"]["page_idx"] == 1


@pytest.mark.asyncio
async def test_stream_history_explicit_page_is_kept(_history):
    ctx, sink = _context({"page_idx": 2}, is_stream=True)

    await session_handlers.handle_history_get_stream(ctx)

    assert _history["page_idx"] == 2
    assert sink.sent[0]["payload"]["page_idx"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params,expected",
    [
        ({"page_idx": 0}, 0),
        ({"page_idx": "abc"}, 0),
        ({"page_idx": -1}, -1),
    ],
)
async def test_stream_history_explicit_invalid_page_is_rejected(
    _history, params, expected
):
    ctx, sink = _context(params, is_stream=True)

    await session_handlers.handle_history_get_stream(ctx)

    assert _history["page_idx"] == expected
    assert sink.sent[0]["payload"]["event_type"] == "chat.error"
    assert sink.sent[0]["payload"]["code"] == "session_history_not_found"

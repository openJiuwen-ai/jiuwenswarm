# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Deep 外层流增量按 100 毫秒合并，且不把不同来源拼进同一帧。"""

from __future__ import annotations

import pytest

import jiuwenswarm.server.handlers.stream_delta_coalesce as coalesce
from jiuwenswarm.common.schema.agent import AgentResponseChunk
from jiuwenswarm.server.handlers.stream_delta_coalesce import StreamDeltaCoalescer


def _clock(monkeypatch, start: float = 0.0):
    state = {"now": start}
    monkeypatch.setattr(coalesce.time, "monotonic", lambda: state["now"])
    return state


def _chunk(event_type: str, content: str, **payload) -> AgentResponseChunk:
    body = {"event_type": event_type, "content": content}
    body.update(payload)
    return AgentResponseChunk(request_id="r1", channel_id="test-channel", payload=body)


def _texts(chunks: list[AgentResponseChunk]) -> list[str]:
    return [str((item.payload or {}).get("content")) for item in chunks]


def test_first_reasoning_goes_out_and_later_text_waits(monkeypatch):
    clock = _clock(monkeypatch)
    merger = StreamDeltaCoalescer(enabled=True)
    sent = merger.push(_chunk("chat.reasoning", "你"))
    clock["now"] = 0.05
    sent.extend(merger.push(_chunk("chat.reasoning", "好")))
    assert _texts(sent) == ["你"]
    clock["now"] = 0.1
    sent.extend(merger.push(_chunk("chat.reasoning", "啊")))
    assert _texts(sent) == ["你", "好啊"]


def test_sources_do_not_share_a_bucket(monkeypatch):
    clock = _clock(monkeypatch)
    merger = StreamDeltaCoalescer(enabled=True)
    sent = merger.push(_chunk("chat.reasoning", "甲", stream_source_id="page-1"))
    sent.extend(merger.push(_chunk("chat.reasoning", "乙", stream_source_id="page-2")))
    clock["now"] = 0.05
    sent.extend(merger.push(_chunk("chat.reasoning", "1", stream_source_id="page-1")))
    clock["now"] = 0.1
    sent.extend(merger.push(_chunk("chat.reasoning", "2", stream_source_id="page-2")))
    assert _texts(sent) == ["甲", "乙", "1", "2"]
    assert [item.payload["stream_source_id"] for item in sent] == [
        "page-1", "page-2", "page-1", "page-2",
    ]
    assert merger.flush() == []


def test_task_event_flushes_pending_text_and_next_token_is_immediate(monkeypatch):
    clock = _clock(monkeypatch)
    merger = StreamDeltaCoalescer(enabled=True)
    sent = merger.push(_chunk("chat.reasoning", "先"))
    clock["now"] = 0.05
    sent.extend(merger.push(_chunk("chat.reasoning", "说")))
    sent.extend(merger.push(_chunk("task.update", "")))
    assert [item.payload["event_type"] for item in sent] == [
        "chat.reasoning",
        "chat.reasoning",
        "task.update",
    ]
    assert sent[1].payload["content"] == "说"
    clock["now"] = 0.3
    sent.extend(merger.push(_chunk("chat.reasoning", "下")))
    assert sent[-1].payload["content"] == "下"


def test_disabled_coalescer_does_not_hold(monkeypatch):
    _clock(monkeypatch)
    merger = StreamDeltaCoalescer(enabled=False)
    first = merger.push(_chunk("chat.reasoning", "你"))
    second = merger.push(_chunk("chat.reasoning", "好"))
    assert _texts(first + second) == ["你", "好"]
    assert merger.flush() == []


def test_not_congested_streams_each_delta_immediately():
    merger = StreamDeltaCoalescer(enabled=True, is_congested=lambda: False)
    sent = merger.push(_chunk("chat.reasoning", "你"))
    sent.extend(merger.push(_chunk("chat.reasoning", "好")))
    sent.extend(merger.push(_chunk("chat.reasoning", "啊")))
    assert _texts(sent) == ["你", "好", "啊"]
    assert merger.flush() == []


def test_congested_gate_merges_after_first_chunk(monkeypatch):
    clock = _clock(monkeypatch)
    merger = StreamDeltaCoalescer(enabled=True, is_congested=lambda: True)
    sent = merger.push(_chunk("chat.reasoning", "你"))
    clock["now"] = 0.05
    sent.extend(merger.push(_chunk("chat.reasoning", "好")))
    assert _texts(sent) == ["你"]
    clock["now"] = 0.1
    sent.extend(merger.push(_chunk("chat.reasoning", "啊")))
    assert _texts(sent) == ["你", "好啊"]


def test_recovery_flushes_held_delta_before_next_chunk(monkeypatch):
    clock = _clock(monkeypatch)
    state = {"congested": True}
    merger = StreamDeltaCoalescer(enabled=True, is_congested=lambda: state["congested"])
    sent = merger.push(_chunk("chat.reasoning", "你"))
    clock["now"] = 0.05
    sent.extend(merger.push(_chunk("chat.reasoning", "好")))
    assert _texts(sent) == ["你"]

    state["congested"] = False
    sent.extend(merger.push(_chunk("chat.reasoning", "啊")))
    assert _texts(sent) == ["你", "好", "啊"], "held text must flush before the direct chunk"
    assert merger.flush() == []


def test_recovery_within_a_second_returns_to_one_to_one(monkeypatch):
    clock = _clock(monkeypatch)
    state = {"congested": True}
    merger = StreamDeltaCoalescer(enabled=True, is_congested=lambda: state["congested"])
    sent = merger.push(_chunk("chat.reasoning", "你"))
    clock["now"] = 0.05
    sent.extend(merger.push(_chunk("chat.reasoning", "好")))
    assert _texts(sent) == ["你"]

    state["congested"] = False
    clock["now"] = 0.55  # half a second after the held chunk
    sent.extend(merger.push(_chunk("chat.reasoning", "啊")))
    assert _texts(sent) == ["你", "好", "啊"]

    clock["now"] = 0.6
    sent.extend(merger.push(_chunk("chat.reasoning", "！")))
    assert sent[-1].payload["content"] == "！", "recovered stream is direct again"


@pytest.mark.parametrize("event_type", ["chat.final", "task.update", "tool.result"])
def test_boundary_frames_flush_held_delta_without_crossing(monkeypatch, event_type):
    clock = _clock(monkeypatch)
    merger = StreamDeltaCoalescer(enabled=True, is_congested=lambda: True)
    merger.push(_chunk("chat.reasoning", "先"))
    clock["now"] = 0.05
    merger.push(_chunk("chat.reasoning", "说"))

    sent = merger.push(_chunk(event_type, "x"))

    assert [item.payload["event_type"] for item in sent] == ["chat.reasoning", event_type]
    assert sent[0].payload["content"] == "说"
    assert merger.flush() == []


def test_congested_merging_preserves_content_concatenation(monkeypatch):
    clock = _clock(monkeypatch)
    merger = StreamDeltaCoalescer(enabled=True, is_congested=lambda: True)
    pieces = ["你", "好", "啊", "世", "界", "！"]
    sent: list[AgentResponseChunk] = []
    for index, piece in enumerate(pieces):
        clock["now"] = index * 0.03
        sent.extend(merger.push(_chunk("chat.reasoning", piece)))
    sent.extend(merger.flush())

    assert "".join(_texts(sent)) == "".join(pieces)
    assert len(sent) < len(pieces), "congestion must reduce the frame count"


def test_congestion_gate_leaves_boundaries_untouched(monkeypatch):
    clock = _clock(monkeypatch)
    state = {"congested": True}
    merger = StreamDeltaCoalescer(enabled=True, is_congested=lambda: state["congested"])
    merger.push(_chunk("chat.reasoning", "先"))
    clock["now"] = 0.05
    merger.push(_chunk("chat.reasoning", "说"))

    state["congested"] = False
    sent = merger.push(_chunk("task.update", ""))
    assert [item.payload["event_type"] for item in sent] == ["chat.reasoning", "task.update"]
    assert sent[0].payload["content"] == "说"


def test_stream_end_flushes_tail(monkeypatch):
    clock = _clock(monkeypatch)
    merger = StreamDeltaCoalescer(enabled=True)
    merger.push(_chunk("chat.delta", "已"))
    clock["now"] = 0.05
    assert merger.push(_chunk("chat.delta", "发")) == []
    assert _texts(merger.flush()) == ["发"]


def test_reasoning_tail_goes_out_before_first_delta(monkeypatch):
    clock = _clock(monkeypatch)
    merger = StreamDeltaCoalescer(enabled=True)
    sent = merger.push(_chunk("chat.reasoning", "想"))
    clock["now"] = 0.05
    sent.extend(merger.push(_chunk("chat.reasoning", "完")))
    sent.extend(merger.push(_chunk("chat.delta", "答")))
    assert [(item.payload or {})["event_type"] for item in sent] == [
        "chat.reasoning",
        "chat.reasoning",
        "chat.delta",
    ]
    assert _texts(sent) == ["想", "完", "答"]


def test_type_switch_does_not_flush_another_source(monkeypatch):
    clock = _clock(monkeypatch)
    merger = StreamDeltaCoalescer(enabled=True)
    sent = merger.push(_chunk("chat.reasoning", "甲", stream_source_id="page-1"))
    clock["now"] = 0.05
    merger.push(_chunk("chat.reasoning", "尾", stream_source_id="page-1"))
    sent.extend(merger.push(_chunk("chat.delta", "乙", stream_source_id="page-2")))
    assert _texts(sent) == ["甲", "乙"]
    assert _texts(merger.flush()) == ["尾"]

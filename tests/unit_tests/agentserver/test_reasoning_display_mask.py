# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Reasoning frames and replayed history lose their secrets before they leave AgentServer."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.common.config import REASONING_SECRET_MASK_ENABLED_ENV_VAR
from jiuwenswarm.common.reasoning_secret_mask import MASK_STARS, reset_reasoning_secret_mask_cache
from jiuwenswarm.common.schema.agent import AgentResponseChunk
from jiuwenswarm.server.control.history_service import sanitize_history_messages
from jiuwenswarm.server.runtime.agent_adapter.execution_driver import ExecutionDriver
from jiuwenswarm.server.runtime.agent_adapter.history_committer import HistoryCommitter
from jiuwenswarm.server.runtime.agent_adapter.reasoning_display_mask import ReasoningDisplayMask
from jiuwenswarm.server.runtime.agent_adapter.stream_projection import StreamResponsePipeline
from jiuwenswarm.server.wire_truncate import split_history_record_for_stream

RAW_REASONING = "先登录，password: Abc12345xy，再查询。"
MASKED_REASONING = "先登录，password: " + MASK_STARS + "，再查询。"
IDENTITY_FIELDS = ("role", "member_name", "team_id", "team_name", "stream_source_id", "source_channel")


@pytest.fixture(autouse=True)
def fresh_switch_cache(monkeypatch):
    monkeypatch.delenv(REASONING_SECRET_MASK_ENABLED_ENV_VAR, raising=False)
    reset_reasoning_secret_mask_cache()
    yield
    reset_reasoning_secret_mask_cache()


def chunk(event_type: str, content: str = "", **extra):
    return AgentResponseChunk(
        request_id="req-1",
        channel_id="web",
        payload={"event_type": event_type, "content": content, **extra},
        is_complete=False,
    )


def reasoning_text(frames: list[AgentResponseChunk]) -> str:
    parts: list[str] = []
    for frame in frames:
        if frame.payload.get("event_type") == "chat.reasoning":
            parts.append(frame.payload["content"])
    return "".join(parts)


def make_pipeline(writes, *frames: AgentResponseChunk) -> StreamResponsePipeline:
    """Build a turn around the attributes ``run`` needs up to reasoning frames."""
    async def produce():
        for frame in frames:
            yield frame

    async def write(**record):
        writes.append(record)

    driver = ExecutionDriver(produce, capacity=8)
    pipeline = object.__new__(StreamResponsePipeline)
    pipeline.driver = driver
    pipeline.stream_queue = driver.queue
    pipeline.stream_done = driver.done
    pipeline.is_team_mode = False
    pipeline.rid = "req-1"
    pipeline.cid = "web"
    pipeline.session_id = "session"
    pipeline.request = SimpleNamespace(params={"mode": "agent"})
    pipeline.adapter = SimpleNamespace()
    pipeline.completion = SimpleNamespace(observe=lambda frame: None)
    pipeline.is_proactive_request = False
    pipeline.reasoning_mask = ReasoningDisplayMask(enabled=True)
    pipeline.projector = SimpleNamespace(team_a2ui_tasks={}, suppress_a2ui_stream=False, final_answer_chunks=[])
    pipeline.history_committer = HistoryCommitter(
        params={"mode": "agent"}, session_id="session", request_id="req-1", channel_id="web",
        write_record=write, decorate_web=lambda extra, *_args, **_kwargs: extra,
        decorate_heartbeat=lambda extra, *_args, **_kwargs: extra,
        decorate_cross_session=lambda extra, *_args, **_kwargs: extra,
        resolve_final_timestamp=lambda *, segment_started_at, extra_fields, **_kwargs: segment_started_at or 200.0,
    )
    pipeline.ports = SimpleNamespace(
        normalize_nested_stream_chunk=lambda data: data,
        with_web_agent_template_payload=lambda payload, *_args, **_kwargs: payload,
        should_probe_a2ui_stream=lambda **_kwargs: False,
        should_defer_a2ui_processing_status=lambda **_kwargs: False,
    )
    return pipeline


async def run_turn(pipeline: StreamResponsePipeline, *, frame_count: int | None = None) -> list[AgentResponseChunk]:
    """Run a turn until its held reasoning is released, or until ``frame_count`` frames.

    The turn is closed before it finalizes its answer, which needs the whole
    adapter. Closing still runs the part of ``run`` that writes history.
    """
    frames: list[AgentResponseChunk] = []
    stream = StreamResponsePipeline.run(pipeline)
    try:
        async for frame in stream:
            frames.append(frame)
            if frame_count is not None:
                if len(frames) >= frame_count:
                    break
            elif frame.payload.get("event_type") == "chat.reasoning" and frame.payload.get("content"):
                break
    finally:
        await stream.aclose()
    return frames


async def test_turn_masks_a_secret_split_across_reasoning_frames():
    raw = ["先登录，password: Abc", "c12345xy，再查询。"]
    writes: list[dict] = []
    pipeline = make_pipeline(writes, chunk("chat.reasoning", raw[0]), chunk("chat.reasoning", raw[1]))

    frames = await run_turn(pipeline)

    assert reasoning_text(frames) == MASKED_REASONING
    assert all("Abc12345xy" not in str(frame.payload) for frame in frames)
    assert frames[-1].request_id == "req-1" and frames[-1].channel_id == "web"
    assert frames[-1].is_complete is False
    # Durable history keeps the text the model actually produced.
    reasoning_contents = []
    for record in writes:
        if record["event_type"] == "chat.reasoning":
            reasoning_contents.append(record["extra"]["reasoning_content"])
    assert reasoning_contents == ["".join(raw)]


def forbid_config_reads(monkeypatch, message):
    def unexpected():
        raise AssertionError(message)

    monkeypatch.setattr("jiuwenswarm.common.config.get_config", unexpected)


async def test_turn_without_reasoning_does_not_read_the_config(monkeypatch):
    forbid_config_reads(monkeypatch, "the config must not be read for a turn without reasoning")
    pipeline = make_pipeline([], chunk("chat.moa_status", ""))
    pipeline.reasoning_mask = None

    frames = await run_turn(pipeline, frame_count=1)

    assert [frame.payload["event_type"] for frame in frames] == ["chat.moa_status"]


async def test_turn_masks_reasoning_when_the_environment_switch_is_on(monkeypatch):
    monkeypatch.setenv(REASONING_SECRET_MASK_ENABLED_ENV_VAR, "1")
    forbid_config_reads(monkeypatch, "the environment decides, so the config must not be read")
    pipeline = make_pipeline(
        [],
        chunk("chat.reasoning", "先登录，password: Abc"),
        chunk("chat.reasoning", "c12345xy，再查询。"),
    )
    pipeline.reasoning_mask = None

    frames = await run_turn(pipeline)

    assert reasoning_text(frames) == MASKED_REASONING


@pytest.mark.parametrize("event_type", ["chat.tool_call", "chat.error"])
def test_frame_that_ends_a_segment_is_preceded_by_the_held_reasoning(event_type):
    mask = ReasoningDisplayMask(enabled=True)
    [held] = mask.handle_chunk(chunk("chat.reasoning", "password: Abc"))
    assert held.payload["content"] == ""

    frames = mask.handle_chunk(chunk(event_type, "answer"))

    assert [frame.payload["event_type"] for frame in frames] == ["chat.reasoning", event_type]
    assert frames[0].payload["content"] == "password: " + MASK_STARS
    assert frames[1].payload["content"] == "answer"
    assert frames[0].request_id == "req-1" and frames[0].channel_id == "web"
    assert frames[0].is_complete is False


def test_event_inside_a_reasoning_segment_does_not_split_a_secret():
    mask = ReasoningDisplayMask(enabled=True)
    frames = [
        *mask.handle_chunk(chunk("chat.reasoning", "先登录，password: Abc")),
        *mask.handle_chunk(chunk("context.usage", "")),
        *mask.handle_chunk(chunk("chat.reasoning", "c12345xy，再查询。")),
        *mask.release_all(),
    ]

    assert reasoning_text(frames) == MASKED_REASONING
    assert mask.release_all() == []


def test_each_team_member_gets_its_own_masker():
    mask = ReasoningDisplayMask(enabled=True)
    member = {field: field.upper() for field in IDENTITY_FIELDS}
    member.update(role="teammate", member_name="researcher", tool_call_id="not-identity")
    frames = [
        *mask.handle_chunk(chunk("chat.reasoning", "leader sees password: Lea")),
        *mask.handle_chunk(chunk("chat.reasoning", "member sees password: Mem", **member)),
        *mask.handle_chunk(chunk("chat.tool_call", "", **member)),
        *mask.release_all(),
    ]

    kinds = [frame.payload["event_type"] for frame in frames]
    assert kinds == ["chat.reasoning", "chat.reasoning", "chat.reasoning", "chat.tool_call", "chat.reasoning"]
    assert frames[2].payload["content"] == "member sees password: " + MASK_STARS
    assert {field: frames[2].payload.get(field) for field in IDENTITY_FIELDS} == {
        field: member[field] for field in IDENTITY_FIELDS
    }
    assert "tool_call_id" not in frames[2].payload
    assert frames[4].payload["content"] == "leader sees password: " + MASK_STARS
    assert "member_name" not in frames[4].payload


def test_disabled_mask_passes_frames_through_unchanged():
    mask = ReasoningDisplayMask(enabled=False)
    frame = chunk("chat.reasoning", "password: Abc12345xy")

    assert mask.handle_chunk(frame) == [frame]
    assert mask.release_all() == []


def test_mask_follows_both_switches_and_stays_off_when_the_config_cannot_be_read(monkeypatch):
    config = {"value": {"reasoning_secret_mask": {"enabled": True}}}
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: config["value"])
    assert ReasoningDisplayMask.from_config().enabled is True
    config["value"] = {}
    assert ReasoningDisplayMask.from_config().enabled is False

    def broken_config():
        raise OSError("config unavailable")

    monkeypatch.setattr("jiuwenswarm.common.config.get_config", broken_config)
    assert ReasoningDisplayMask.from_config().enabled is False
    monkeypatch.setenv(REASONING_SECRET_MASK_ENABLED_ENV_VAR, "1")
    assert ReasoningDisplayMask.from_config().enabled is True


def test_replayed_history_masks_reasoning_and_nothing_else(monkeypatch):
    monkeypatch.setenv(REASONING_SECRET_MASK_ENABLED_ENV_VAR, "1")
    records = [
        {"role": "assistant", "event_type": "chat.reasoning", "content": RAW_REASONING},
        {"role": "assistant", "event_type": "chat.final", "content": RAW_REASONING, "reasoning_content": RAW_REASONING},
        {"role": "user", "content": RAW_REASONING},
    ]

    masked = sanitize_history_messages(records)

    assert masked[0]["content"] == MASKED_REASONING
    assert masked[1]["content"] == RAW_REASONING
    assert masked[1]["reasoning_content"] == MASKED_REASONING
    assert masked[2]["content"] == RAW_REASONING
    assert records[0]["content"] == RAW_REASONING
    assert sanitize_history_messages(masked) == masked


def test_split_final_record_masks_the_reasoning_of_every_part(monkeypatch):
    monkeypatch.setenv(REASONING_SECRET_MASK_ENABLED_ENV_VAR, "1")
    content = "很长的回答。" * 9000
    record = {
        "id": "record-1", "role": "assistant", "event_type": "chat.final",
        "content": content, "reasoning_content": RAW_REASONING,
    }

    parts = split_history_record_for_stream(record)

    assert len(parts) > 1
    assert "".join(part["content"] for part in parts) == content
    assert {part["reasoning_content"] for part in parts} == {MASKED_REASONING}

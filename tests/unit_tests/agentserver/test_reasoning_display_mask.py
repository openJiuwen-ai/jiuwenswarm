# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Reasoning shown to clients loses its secrets, both live and on history replay."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.common.config import REASONING_SECRET_MASK_ENABLED_ENV_VAR
from jiuwenswarm.common.reasoning_secret_mask import (
    MASK,
    ReasoningSecretStreamMasker,
    mask_reasoning_record,
    mask_reasoning_text,
    reset_reasoning_mask_cache,
)
from jiuwenswarm.common.schema.agent import AgentResponseChunk
from jiuwenswarm.server.control.history_service import sanitize_history_messages
from jiuwenswarm.server.runtime.agent_adapter.execution_driver import ExecutionDriver
from jiuwenswarm.server.runtime.agent_adapter.history_committer import HistoryCommitter
from jiuwenswarm.server.runtime.agent_adapter.reasoning_display_mask import ReasoningDisplayMask
from jiuwenswarm.server.runtime.agent_adapter.stream_projection import StreamResponsePipeline

PRIVATE_KEY = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA0Z3VS5Jcd2lu\n-----END RSA PRIVATE KEY-----"
STREAM_TEXT = (
    "先登录，password: Abc12345xy，再连 mysql://root:Root123456@db:3306/x。\n"
    "key:\n" + PRIVATE_KEY + "\n联系ops@example.com确认"
    "，然后 mysql://root:ab,cd12@db/x 和 密码是 'ef gh34'。"
)
STREAM_SECRETS = ("Abc12345xy", "Root123456", "MIIEowIBAAKCAQEA", "example", "ab,cd12", "ef gh34")


@pytest.fixture(autouse=True)
def switch_off(monkeypatch):
    monkeypatch.delenv(REASONING_SECRET_MASK_ENABLED_ENV_VAR, raising=False)
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: {})
    reset_reasoning_mask_cache()
    yield
    reset_reasoning_mask_cache()


@pytest.mark.parametrize(
    "source, expected",
    [
        ("password: Abc12345xy", "password: " + MASK),
        ("password：zAbc123", "password：" + MASK),
        ('"password": "P@ss w0rd!"', '"password": "' + MASK + '"'),
        ("登录密码是 Abc12345xy。", "登录密码是" + MASK + "。"),
        ("密码是用于登录的。", "密码是用于登录的。"),
        ("Authorization: Bearer opaqueToken123456", "Authorization: " + MASK + " " + MASK),
        ("Authorization: Basic dXNlcjpwYXNz", "Authorization: " + MASK + " " + MASK),
        ("basic authentication is supported", "basic authentication is supported"),
        ('password: "p@ss word"', "password: " + MASK),
        ("mysql://root:Root123456@db:3306/x", "mysql://root:" + MASK + "@db:3306/x"),
        ("联系ops@example.com确认", "联系" + MASK + "确认"),
        ("手机 13812345678。", "手机 " + MASK + "。"),
        ("token_count: 42", "token_count: 42"),
        ("先看 -----BEGIN OPENSSH PRIVATE KEY----- 然后讨论格式", "先看 " + MASK + " 然后讨论格式"),
        ("key:\n" + PRIVATE_KEY + "\nend", "key:\n" + MASK + "\n-----END RSA PRIVATE KEY-----\nend"),
    ],
)
def test_complete_text_hides_secrets_and_keeps_plain_text(source, expected):
    assert mask_reasoning_text(source) == expected


@pytest.mark.parametrize("size", [1, 7, 64])
def test_streamed_masking_hides_every_secret_at_any_chunk_size(size):
    masker = ReasoningSecretStreamMasker()
    released = [masker.push(STREAM_TEXT[index:index + size]) for index in range(0, len(STREAM_TEXT), size)]
    released.append(masker.finish())
    joined = "".join(released)
    for secret in STREAM_SECRETS:
        assert secret not in joined


def test_stream_holds_a_quoted_password_until_its_closing_quote():
    masker = ReasoningSecretStreamMasker()
    assert masker.push('password: "' + "A" * 60) == ""
    assert masker.push('" end') == "password: " + MASK + " "


def test_only_a_frame_that_ends_the_reasoning_releases_held_text():
    mask = ReasoningDisplayMask(enabled=True)
    mask.handle_chunk(chunk("chat.reasoning", "password: Abc"))

    usage = chunk("context.usage")
    assert mask.handle_chunk(usage) == [usage]
    frames = mask.handle_chunk(chunk("chat.tool_call"))
    assert [frame.payload["event_type"] for frame in frames] == ["chat.reasoning", "chat.tool_call"]
    assert frames[0].payload["content"] == "password: " + MASK


def test_switch_is_off_by_default_and_the_environment_wins(monkeypatch):
    on = {"reasoning_secret_mask": {"enabled": True}}
    record = {"event_type": "chat.reasoning", "content": "password: Abc12345xy"}
    assert mask_reasoning_record(record) is record
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: on)
    reset_reasoning_mask_cache()
    assert mask_reasoning_record(record)["content"] == "password: " + MASK
    monkeypatch.setenv(REASONING_SECRET_MASK_ENABLED_ENV_VAR, "0")
    reset_reasoning_mask_cache()
    assert mask_reasoning_record(record) is record
    monkeypatch.setenv(REASONING_SECRET_MASK_ENABLED_ENV_VAR, "1")
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: {})
    reset_reasoning_mask_cache()
    assert mask_reasoning_record(record)["content"] == "password: " + MASK


def test_replayed_history_masks_reasoning_and_nothing_else(monkeypatch):
    monkeypatch.setenv(REASONING_SECRET_MASK_ENABLED_ENV_VAR, "1")
    answer = "密码是 Abc12345xy。"
    records = [
        {"event_type": "chat.final", "content": answer, "reasoning_content": answer},
        {"role": "user", "content": answer},
    ]

    masked = sanitize_history_messages(records)

    assert masked[0]["content"] == answer
    assert masked[0]["reasoning_content"] == "密码是" + MASK + "。"
    assert masked[1]["content"] == answer


async def test_turn_masks_reasoning_frames_and_keeps_written_history_raw(monkeypatch):
    monkeypatch.setenv(REASONING_SECRET_MASK_ENABLED_ENV_VAR, "1")
    writes: list[dict] = []
    raw = ["先登录，password: Abc", "c12345xy。"]
    pipeline = make_pipeline(
        writes, chunk("chat.reasoning", raw[0]), chunk("chat.reasoning", raw[1]), chunk("chat.moa_status")
    )

    frames = await run_turn(pipeline)

    reasoning = ""
    for frame in frames:
        if frame.payload.get("event_type") == "chat.reasoning":
            reasoning += frame.payload["content"]
    assert reasoning == "先登录，password: " + MASK
    assert [write["extra"]["reasoning_content"] for write in writes] == ["".join(raw)]


def chunk(event_type: str, content: str = "") -> AgentResponseChunk:
    return AgentResponseChunk(
        request_id="req-1", channel_id="web", payload={"event_type": event_type, "content": content}
    )


def make_pipeline(writes: list[dict], *frames: AgentResponseChunk) -> StreamResponsePipeline:
    """Build a turn around the attributes ``run`` needs up to its reasoning frames."""
    async def produce():
        for frame in frames:
            yield frame

    async def write(**record):
        writes.append(record)

    def identity(extra, *_args, **_kwargs):
        return extra

    driver = ExecutionDriver(produce, capacity=8)
    pipeline = object.__new__(StreamResponsePipeline)
    pipeline.driver = driver
    pipeline.stream_queue = driver.queue
    pipeline.stream_done = driver.done
    pipeline.is_team_mode = False
    pipeline.is_proactive_request = False
    pipeline.rid, pipeline.cid, pipeline.session_id = "req-1", "web", "session"
    pipeline.request = SimpleNamespace(params={"mode": "agent"})
    pipeline.adapter = SimpleNamespace()
    pipeline.completion = SimpleNamespace(observe=lambda frame: None)
    pipeline.projector = SimpleNamespace(team_a2ui_tasks={}, suppress_a2ui_stream=False, final_answer_chunks=[])
    pipeline.history_committer = HistoryCommitter(
        params={"mode": "agent"}, session_id="session", request_id="req-1", channel_id="web", write_record=write,
        decorate_web=identity, decorate_heartbeat=identity, decorate_cross_session=identity,
        resolve_final_timestamp=lambda *, segment_started_at, extra_fields, **_kwargs: segment_started_at or 200.0,
    )
    pipeline.ports = SimpleNamespace(
        normalize_nested_stream_chunk=lambda data: data,
        with_web_agent_template_payload=lambda payload, *_args, **_kwargs: payload,
        should_probe_a2ui_stream=lambda **_kwargs: False,
        should_defer_a2ui_processing_status=lambda **_kwargs: False,
    )
    return pipeline


async def run_turn(pipeline: StreamResponsePipeline) -> list[AgentResponseChunk]:
    """Run a turn until the reasoning held at its end is released, then close it.

    A trailing ``chat.moa_status`` frame marks the end of the reasoning; the
    reasoning frame released after it is the last one. Closing skips finalizing
    the answer, which needs the whole adapter, but still runs the part of
    ``run`` that writes history.
    """
    frames: list[AgentResponseChunk] = []
    marker_seen = False
    stream = StreamResponsePipeline.run(pipeline)
    try:
        async for frame in stream:
            frames.append(frame)
            if frame.payload.get("event_type") == "chat.moa_status":
                marker_seen = True
            elif marker_seen and frame.payload.get("content"):
                break
    finally:
        await stream.aclose()
    return frames

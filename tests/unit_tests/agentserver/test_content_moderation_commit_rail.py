# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for delayed-commit content-moderation gate."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from jiuwenswarm.agents.harness.common import moderation_detection
from jiuwenswarm.agents.harness.common.rails import (
    content_moderation_commit_rail as rail_module,
)
from jiuwenswarm.agents.harness.common.rails.content_moderation_commit_rail import (
    MODERATION_COMMIT_NOTICE,
    ContentModerationCommitRail,
)
from jiuwenswarm.agents.harness.common.session_ops_service import (
    _build_context_messages_from_history,
)
from jiuwenswarm.server.runtime.session.moderation_state import (
    ModerationState,
    content_fingerprint,
    mark_content_excluded,
    mark_final_request_ids_excluded,
    mark_request_ids_excluded,
)

_CANNED = "作为一个人工智能语言模型，我还没学习如何回答这个问题，您可以向我问一些其它的问题。"
_LOAD_STATE = "jiuwenswarm.agents.harness.common.session_ops_service.load_moderation_state"


class _FakeSession:
    def __init__(self, session_id: str = "s1", *, team_scope: tuple[str, str] | None = None):
        self._session_id = session_id
        if team_scope is not None:
            self._team_cache_scope = team_scope

    def get_session_id(self) -> str:
        return self._session_id


class _FakeContext:
    def __init__(self, messages: list) -> None:
        self._messages = list(messages)

    def get_messages(self) -> list:
        return list(self._messages)

    def set_messages(self, messages: list) -> None:
        self._messages = list(messages)


class _Ctx:
    def __init__(self, messages: list, *, session: _FakeSession | None = None,
                 request_id: str = "", response=None) -> None:
        self.extra: dict = {}
        self.exception = None
        self.session = session or _FakeSession()
        self.context = _FakeContext(messages)
        self.inputs = SimpleNamespace(messages=list(messages), response=response)
        self.force_finish_calls: list[dict] = []
        self.retry_requested = 0
        if request_id:
            self.extra["run_context"] = SimpleNamespace(extra={"request_id": request_id})

    def request_force_finish(self, result: dict) -> None:
        self.force_finish_calls.append(dict(result))

    def request_retry(self, delay_seconds: float = 0.0) -> None:
        self.retry_requested += 1


def _obj(role: str | None, content, **kwargs):
    obj = SimpleNamespace(
        content=content,
        reasoning_content=kwargs.pop("reasoning_content", None),
        usage_metadata=kwargs.pop("usage_metadata", None),
        tool_calls=kwargs.pop("tool_calls", None),
        finish_reason=kwargs.pop("finish_reason", "stop"),
        metadata=kwargs.pop("metadata", None) or {},
    )
    if role is not None:
        obj.role = role
    if "tool_call_id" in kwargs:
        obj.tool_call_id = kwargs.pop("tool_call_id")
    return obj


def _msg(role: str, content, **kwargs):
    return _obj(role, content, **kwargs)


def _resp(content: str, **kwargs):
    return _obj(None, content, **kwargs)


class _Usage:
    def __init__(self, reasoning_tokens: int = 0, cache_read_tokens: int = 0) -> None:
        self.reasoning_tokens = reasoning_tokens
        self.cache_read_tokens = cache_read_tokens


@pytest.fixture
def state_store(monkeypatch):
    store: dict[str, ModerationState] = {}

    def _key(session_id: str, kwargs: dict) -> str:
        scope = str(kwargs.get("scope") or "").strip()
        return f"{session_id}::{scope}" if scope else session_id

    monkeypatch.setattr(
        rail_module, "load_moderation_state",
        lambda session_id, *a, **k: store.setdefault(_key(session_id, k), ModerationState()),
    )
    monkeypatch.setattr(
        rail_module, "save_moderation_state",
        lambda session_id, state, *a, **k: store.__setitem__(_key(session_id, k), state),
    )
    return store


def _run(coro):
    return asyncio.run(coro)


def _tag_ids(messages):
    for index, message in enumerate(messages):
        message.metadata.setdefault("context_message_id", f"m{index}")
    return messages


def _input_error(
    rail: ContentModerationCommitRail,
    ctx: _Ctx,
    text: str = "ModelArts.81011",
    status: int = 403,
) -> None:
    ctx.exception = RuntimeError(text)
    ctx.exception.status_code = status
    _run(rail.on_model_exception(ctx))


# ── detection / exception classification ───────────────────────────────────


def test_moderation_error_and_status_exclusions():
    class _Err(Exception):
        def __init__(self, text: str, status_code: int | None = None) -> None:
            super().__init__(text)
            self.status_code = status_code

    assert moderation_detection.is_moderation_error(
        _Err("Error code: 403 - Input text may contain sensitive information", 403)
    )
    assert moderation_detection.is_moderation_error(_Err("ModelArts.81011", 403))
    assert moderation_detection.is_moderation_error(_Err("data_inspection_failed", 400))
    assert not moderation_detection.is_moderation_error(_Err("ModelArts.81011", 429))
    assert not moderation_detection.is_moderation_error(_Err("ModelArts.81011", 502))
    assert not moderation_detection.is_moderation_error(
        _Err("ModelArts.81001 input token limit is 1048576", 400)
    )


def test_canned_refusal_requires_three_signals():
    assert moderation_detection.is_canned_moderation_refusal(_resp(_CANNED))
    assert not moderation_detection.is_canned_moderation_refusal(
        _resp(_CANNED, reasoning_content="先核查来源")
    )
    assert not moderation_detection.is_canned_moderation_refusal(
        _resp(_CANNED, usage_metadata=_Usage(reasoning_tokens=12))
    )
    assert not moderation_detection.is_canned_moderation_refusal(
        _resp(_CANNED, usage_metadata=_Usage(cache_read_tokens=64))
    )
    assert not moderation_detection.is_canned_moderation_refusal(_resp("正常回答"))


def test_output_block_finish_reasons():
    assert moderation_detection.is_output_moderation_block(_resp("", finish_reason="content_filter"))
    assert moderation_detection.is_output_moderation_block(_resp("", finish_reason="sensitive"))
    assert not moderation_detection.is_output_moderation_block(_resp("", finish_reason="stop"))


def test_wrapped_error_chain_status_and_output_priority():
    class _Inner(Exception):
        def __init__(self, text: str, status_code: int) -> None:
            super().__init__(text)
            self.status_code = status_code

    class _Outer(Exception):
        def __init__(self, cause: Exception) -> None:
            super().__init__("openAI API async stream error")
            self.__cause__ = cause

    assert moderation_detection.moderation_error_kind(
        _Outer(_Inner("ModelArts.81011", 429))
    ) is None
    assert moderation_detection.moderation_error_kind(
        _Outer(_Inner("ModelArts.81011", 502))
    ) is None
    assert moderation_detection.moderation_error_kind(
        _Outer(_Inner("ModelArts.81011", 403))
    ) == "input"
    assert moderation_detection.moderation_error_kind(
        _Outer(_Inner("ModelArts.81011 Output text May contain sensitive information", 403))
    ) == "output"


# ── rail behavior ──────────────────────────────────────────────────────────


def test_round_commit_normal_response_untouched_and_mapping_pruned(state_store):
    rail, session = ContentModerationCommitRail(), _FakeSession("s-commit")
    first = _Ctx([_msg("user", "u1")], session=session, request_id="req-1")
    _run(rail.before_model_call(first))
    first.inputs.response = _resp("a1")
    _run(rail.after_model_call(first))
    assert state_store["s-commit"].user_request_ids

    messages = _tag_ids([
        _msg("user", "u1"),
        _msg("assistant", "", tool_calls=[{"id": "tc1", "name": "web"}]),
        _msg("tool", "r1", tool_call_id="tc1"),
    ])
    ctx = _Ctx(messages, session=session, request_id="req-1")
    _run(rail.before_model_call(ctx))
    ctx.inputs.response = _resp(
        "normal answer", usage_metadata=_Usage(reasoning_tokens=5, cache_read_tokens=10)
    )
    before = ctx.context.get_messages()
    _run(rail.after_model_call(ctx))

    assert ctx.context.get_messages() == before
    assert ctx.force_finish_calls == [] and ctx.retry_requested == 0
    assert ctx.inputs.response.content == "normal answer"
    saved = state_store["s-commit"]
    assert saved.committed_count == 3 and saved.user_request_ids == {}


def test_input_moderation_drops_pending_and_tracks_requests(state_store):
    rail, session = ContentModerationCommitRail(), _FakeSession("s-drop")
    messages = _tag_ids([
        _msg("user", "q1"),
        _msg("assistant", "", tool_calls=[{"id": "tc1", "name": "web"}]),
        _msg("tool", "r1", tool_call_id="tc1"),
        _msg("assistant", "sensitive answer",
             metadata={"_moderation_request_id": "req-1"}),
        _msg("user", "next question"),
    ])
    state = state_store.setdefault("s-drop", ModerationState())
    state.initialized, state.committed_count = True, 3
    state.committed_last_fingerprint = content_fingerprint("tool", "r1")
    ctx = _Ctx(messages, session=session, request_id="req-1")
    _run(rail.before_model_call(ctx))
    _input_error(rail, ctx)

    assert [m.content for m in ctx.context.get_messages()] == ["q1", "", "r1"]
    assert ctx.force_finish_calls[0]["output"] == MODERATION_COMMIT_NOTICE
    assert ctx.retry_requested == 1
    saved = state_store["s-drop"]
    assert "req-1" in saved.excluded_request_ids
    assert content_fingerprint("assistant", "sensitive answer") in saved.excluded_hashes_by_request["req-1"]

    first = _Ctx([_msg("user", "u1")], session=_FakeSession("s-two"), request_id="req-1")
    _run(rail.before_model_call(first))
    first.inputs.response = _resp("a1")
    _run(rail.after_model_call(first))
    second = _Ctx(
        [_msg("user", "u1"), _msg("assistant", "a1"), _msg("user", "u2")],
        session=_FakeSession("s-two"), request_id="req-2",
    )
    _run(rail.before_model_call(second))
    _input_error(rail, second)
    assert second.context.get_messages() == []
    assert {"req-1", "req-2"} <= set(state_store["s-two"].excluded_request_ids)


def test_canned_refusal_drops_pending_and_replaces_response(state_store):
    rail, session = ContentModerationCommitRail(), _FakeSession("s-canned")
    messages = _tag_ids([
        _msg("user", "q1"), _msg("assistant", "sensitive answer"), _msg("user", "q2"),
    ])
    state = state_store.setdefault("s-canned", ModerationState())
    state.initialized, state.committed_count = True, 1
    state.committed_last_fingerprint = content_fingerprint("user", "q1")
    ctx = _Ctx(messages, session=session)
    _run(rail.before_model_call(ctx))
    ctx.inputs.response = _resp(_CANNED)
    _run(rail.after_model_call(ctx))

    assert [m.content for m in ctx.context.get_messages()] == ["q1"]
    assert ctx.inputs.response.content == MODERATION_COMMIT_NOTICE
    assert ctx.force_finish_calls
    assert ctx.extra["_content_moderation_commit_handled"] is True


def test_output_side_block_commits_pending_and_wins_over_canned(state_store):
    rail, session = ContentModerationCommitRail(), _FakeSession("s-output")
    ctx = _Ctx(
        _tag_ids([
            _msg("user", "q1"),
            _msg("assistant", "", tool_calls=[{"id": "tc1", "name": "web"}]),
            _msg("tool", "r1", tool_call_id="tc1"),
        ]),
        session=session,
    )
    _run(rail.before_model_call(ctx))
    ctx.inputs.response = _resp("partial...", finish_reason="content_filter")
    _run(rail.after_model_call(ctx))
    assert len(ctx.context.get_messages()) == 3
    assert state_store["s-output"].committed_count == 3
    assert ctx.force_finish_calls and ctx.inputs.response.content == MODERATION_COMMIT_NOTICE

    session2 = _FakeSession("s-priority")
    messages = _tag_ids([_msg("user", "q1"), _msg("assistant", "a1"), _msg("user", "q2")])
    state = state_store.setdefault("s-priority", ModerationState())
    state.initialized, state.committed_count = True, 1
    state.committed_last_fingerprint = content_fingerprint("user", "q1")
    ctx2 = _Ctx(messages, session=session2)
    _run(rail.before_model_call(ctx2))
    ctx2.inputs.response = _resp(_CANNED, finish_reason="content_filter")
    _run(rail.after_model_call(ctx2))
    assert len(ctx2.context.get_messages()) == 3
    assert ctx2.inputs.response.content == MODERATION_COMMIT_NOTICE
    assert state_store["s-priority"].committed_count == 2


def test_output_moderation_exception_keeps_verified_input(state_store):
    rail, session = ContentModerationCommitRail(), _FakeSession("s-out-exc")
    messages = _tag_ids([
        _msg("user", "q1"),
        _msg("assistant", "", tool_calls=[{"id": "tc1", "name": "web"}]),
        _msg("tool", "r1", tool_call_id="tc1"),
    ])
    ctx = _Ctx(messages, session=session, request_id="req-out")
    _run(rail.before_model_call(ctx))
    _input_error(
        rail, ctx,
        "Error code: 403 - ModelArts.81011 Output text May contain sensitive information",
    )

    assert len(ctx.context.get_messages()) == 3
    assert ctx.force_finish_calls
    saved = state_store["s-out-exc"]
    assert saved.committed_count == 3
    assert "req-out" in saved.excluded_final_request_ids


def test_non_moderation_errors_are_left_alone(state_store):
    rail, session = ContentModerationCommitRail(), _FakeSession("s-429")
    ctx = _Ctx([_msg("user", "q1")], session=session)
    _run(rail.before_model_call(ctx))
    _input_error(rail, ctx, "429 too many requests", status=429)

    assert ctx.force_finish_calls == [] and ctx.retry_requested == 0
    assert len(ctx.context.get_messages()) == 1


def test_cold_start_boundary_and_initialized_zero():
    messages = [_msg("user", "q1"), _msg("assistant", "a1"), _msg("user", "q2"), _msg("assistant", "a2")]
    assert ContentModerationCommitRail._resolve_committed_count(ModerationState(), messages) == 3
    assert ContentModerationCommitRail._resolve_committed_count(
        ModerationState(), messages[:3]
    ) == 1
    assert ContentModerationCommitRail._resolve_committed_count(
        ModerationState(initialized=True, committed_count=0), messages
    ) == 0


def test_team_members_isolate_state_by_member_scope(state_store):
    rail = ContentModerationCommitRail()
    for agent_id in ("team-1_leader", "team-1_teammate"):
        session = _FakeSession("shared-team", team_scope=("team-1", agent_id))
        ctx = _Ctx([_msg("user", f"q-{agent_id}")], session=session,
                   request_id=f"req-{agent_id}")
        _run(rail.before_model_call(ctx))
        _input_error(rail, ctx)

    leader = state_store["shared-team::team-1_leader"]
    teammate = state_store["shared-team::team-1_teammate"]
    assert leader is not teammate
    assert "req-team-1_leader" in leader.excluded_request_ids
    assert "req-team-1_teammate" in teammate.excluded_request_ids
    assert "req-team-1_teammate" not in leader.excluded_request_ids


# ── compression boundary relocation ────────────────────────────────────────


def test_compression_relocates_boundary_on_drop(state_store):
    rail, session = ContentModerationCommitRail(), _FakeSession("s-compress")
    committed = _tag_ids([
        _msg("user", "u1"), _msg("assistant", "a1"),
        _msg("tool", "r1", tool_call_id="tc1"), _msg("user", "u2"),
    ])
    pending = _tag_ids([
        _msg("user", "u3"), _msg("assistant", "a3"), _msg("tool", "r3", tool_call_id="tc3"),
    ])
    state = state_store.setdefault("s-compress", ModerationState())
    state.initialized, state.committed_count = True, len(committed)
    state.committed_last_fingerprint = content_fingerprint("user", "u2")
    ctx = _Ctx(committed + pending, session=session)
    _run(rail.before_model_call(ctx))
    summary = _msg("user", "summary of committed")
    compressed = [summary] + pending
    ctx.context.set_messages(compressed)
    _input_error(rail, ctx)

    assert ctx.context.get_messages() == [summary]
    assert state_store["s-compress"].committed_count == 1
    assert content_fingerprint("user", "u3") in state_store["s-compress"].excluded_hashes


def test_compression_without_pending_or_on_commit(state_store):
    rail, session = ContentModerationCommitRail(), _FakeSession("s-compress-all")
    ctx = _Ctx(_tag_ids([_msg("user", "u1"), _msg("assistant", "a1")]), session=session)
    _run(rail.before_model_call(ctx))
    ctx.context.set_messages([_msg("user", "summary")])
    _input_error(rail, ctx)
    assert ctx.context.get_messages() == []

    rail2, session2 = ContentModerationCommitRail(), _FakeSession("s-compress-commit")
    committed = _tag_ids([_msg("user", "u1"), _msg("assistant", "a1")])
    pending = [
        _msg("user", "u2", metadata={"context_message_id": "m2"}),
        _msg("assistant", "a2", metadata={"context_message_id": "m3"}),
    ]
    state2 = state_store.setdefault("s-compress-commit", ModerationState())
    state2.initialized, state2.committed_count = True, 2
    state2.committed_last_fingerprint = content_fingerprint("assistant", "a1")
    ctx2 = _Ctx(committed + pending, session=session2)
    _run(rail2.before_model_call(ctx2))
    compressed = [_msg("user", "summary")] + pending
    ctx2.context.set_messages(compressed)
    ctx2.inputs.response = _resp("normal answer")
    _run(rail2.after_model_call(ctx2))
    assert state_store["s-compress-commit"].committed_count == len(compressed)


# ── history rebuild ────────────────────────────────────────────────────────


def test_history_rebuild_basic_filters(monkeypatch):
    dropped = ModerationState()
    mark_content_excluded(dropped, [("assistant", "sensitive answer"), ("user", "next question")])
    monkeypatch.setattr(_LOAD_STATE, lambda *a, **k: dropped)
    records = [
        {"role": "user", "content": "q1"},
        {"role": "assistant", "event_type": "chat.final", "content": "sensitive answer"},
        {"role": "user", "content": "next question"},
    ]
    messages, skipped = _build_context_messages_from_history(records, session_id="s1")
    assert [m.content for m in messages] == ["q1"] and skipped == 2

    tool_state = ModerationState()
    tool_state.excluded_tool_call_ids = ["tc1"]
    monkeypatch.setattr(_LOAD_STATE, lambda *a, **k: tool_state)
    records = [
        {"role": "user", "content": "q1"},
        {"role": "assistant", "event_type": "chat.tool_call",
         "tool_call": {"name": "web", "tool_call_id": "tc1", "arguments": "{}"}},
        {"role": "assistant", "event_type": "chat.tool_result",
         "tool_call_id": "tc1", "result": "r1"},
    ]
    messages, _ = _build_context_messages_from_history(records, session_id="s1")
    assert [m.content for m in messages] == ["q1"]


def test_history_rebuild_request_scoped_same_text(monkeypatch):
    state = ModerationState()
    mark_content_excluded(
        state,
        [("user", "继续", "req-drop"), ("assistant", "继续", "req-drop"),
         ("assistant_reasoning", "思考", "req-drop")],
    )
    mark_request_ids_excluded(state, ["req-drop"])
    mark_final_request_ids_excluded(state, ["req-drop"])
    monkeypatch.setattr(_LOAD_STATE, lambda *a, **k: state)
    records = [
        {"role": "user", "content": "继续", "request_id": "req-keep-1"},
        {"role": "assistant", "event_type": "chat.final", "content": "继续", "request_id": "req-keep-1"},
        {"role": "user", "content": "继续", "request_id": "req-drop"},
        {"role": "assistant", "event_type": "chat.reasoning", "content": "思考", "request_id": "req-drop"},
        {"role": "assistant", "event_type": "chat.final", "content": "继续", "request_id": "req-drop"},
        {"role": "user", "content": "继续", "request_id": "req-keep-2"},
        {"role": "assistant", "event_type": "chat.final", "content": "继续", "request_id": "req-keep-2"},
    ]
    messages, skipped = _build_context_messages_from_history(records, session_id="s1")
    assert [m.content for m in messages] == ["继续"] * 4 and skipped == 2


def test_history_rebuild_user_display_mismatch_and_list_content(state_store, monkeypatch):
    rail, session = ContentModerationCommitRail(), _FakeSession("s-display")
    model_text = '你收到一条消息：\n{"content": "<file-content path=\\"a.txt\\">secret</file-content>"}'
    ctx = _Ctx([_msg("user", model_text)], session=session, request_id="req-1")
    _run(rail.before_model_call(ctx))
    _input_error(rail, ctx)
    saved = state_store["s-display"]
    monkeypatch.setattr(_LOAD_STATE, lambda *a, **k: saved)
    messages, skipped = _build_context_messages_from_history(
        [{"role": "user", "content": "@a.txt", "request_id": "req-1"}], session_id="s1"
    )
    assert messages == [] and skipped == 1

    parts = [{"type": "text", "text": "sensitive list part"}]
    ctx2 = _Ctx([_msg("user", parts)], session=_FakeSession("s-list"))
    _run(rail.before_model_call(ctx2))
    _input_error(rail, ctx2)
    list_state = state_store["s-list"]
    monkeypatch.setattr(_LOAD_STATE, lambda *a, **k: list_state)
    messages, skipped = _build_context_messages_from_history(
        [{"role": "user", "content": parts}], session_id="s1"
    )
    assert messages == [] and skipped == 1
    assert content_fingerprint("user", "sensitive list part") in list_state.excluded_hashes


def test_history_rebuild_reasoning_chunks_and_blocked_final(state_store, monkeypatch):
    rail, session = ContentModerationCommitRail(), _FakeSession("s-stream")
    messages = _tag_ids([
        _msg("user", "q1"),
        _msg("assistant", "", tool_calls=[{"id": "tc1", "name": "web"}]),
        _msg("tool", "r1", tool_call_id="tc1"),
    ])
    ctx = _Ctx(messages, session=session, request_id="req-final")
    _run(rail.before_model_call(ctx))
    ctx.inputs.response = _resp("", finish_reason="content_filter")
    _run(rail.after_model_call(ctx))
    saved = state_store["s-stream"]
    monkeypatch.setattr(_LOAD_STATE, lambda *a, **k: saved)
    records = [
        {"role": "user", "content": "q1", "request_id": "req-final"},
        {"role": "assistant", "event_type": "chat.tool_call", "request_id": "req-final",
         "tool_call": {"name": "web", "tool_call_id": "tc1", "arguments": "{}"}},
        {"role": "assistant", "event_type": "chat.tool_result", "request_id": "req-final",
         "tool_call_id": "tc1", "result": "r1"},
        {"role": "assistant", "event_type": "chat.reasoning", "request_id": "req-final",
         "content": "blocked reasoning"},
        {"role": "assistant", "event_type": "chat.final", "request_id": "req-final",
         "content": "streamed sensitive answer"},
    ]
    rebuilt, _ = _build_context_messages_from_history(records, session_id="s1")
    assert [m.content for m in rebuilt[:3]] == ["q1", "", "r1"]
    assert all(m.content != "streamed sensitive answer" for m in rebuilt)

    dropped = ModerationState()
    mark_content_excluded(dropped, [("assistant_reasoning", "first second")])
    monkeypatch.setattr(_LOAD_STATE, lambda *a, **k: dropped)
    messages, _ = _build_context_messages_from_history(
        [
            {"role": "user", "content": "q1"},
            {"role": "assistant", "event_type": "chat.reasoning", "content": "first "},
            {"role": "assistant", "event_type": "chat.reasoning", "content": "second"},
            {"role": "assistant", "event_type": "chat.final", "content": "answer"},
        ],
        session_id="s1",
    )
    assert [m.content for m in messages] == ["q1", "answer"]
    assert messages[1].reasoning_content is None


def test_history_rebuild_summary_latest_drop_and_identity(monkeypatch):
    from jiuwenswarm.server.runtime.session import moderation_state as state_module

    state = ModerationState()
    times = iter([100.0, 200.0])
    monkeypatch.setattr(state_module.time, "time", lambda: next(times, 300.0))
    mark_content_excluded(state, [("assistant", "first drop")])
    mark_content_excluded(state, [("assistant", "second drop")])
    monkeypatch.setattr(_LOAD_STATE, lambda *a, **k: state)
    messages, _ = _build_context_messages_from_history(
        [
            {"role": "user", "content": "q1"},
            {"role": "assistant", "event_type": "context.compact_summary",
             "content": "summary between drops", "timestamp": 150.0},
            {"role": "assistant", "event_type": "context.compact_summary",
             "content": "summary after second drop", "timestamp": 250.0},
        ],
        session_id="s1",
    )
    assert [m.content for m in messages] == ["q1", "summary after second drop"]

    state2 = ModerationState()
    mark_content_excluded(state2, [("user", "summary text")])
    state2.dropped_since_ts = 1.0
    monkeypatch.setattr(_LOAD_STATE, lambda *a, **k: state2)
    messages, skipped = _build_context_messages_from_history(
        [{"role": "assistant", "event_type": "context.compact_summary",
          "content": "summary text", "timestamp": 1000.0}],
        session_id="s1",
    )
    assert messages == [] and skipped == 1


def test_history_rebuild_degrades_and_keeps_legacy_content(monkeypatch):
    def _boom(*args, **kwargs):
        raise RuntimeError("corrupt sidecar")

    monkeypatch.setattr(_LOAD_STATE, _boom)
    messages, skipped = _build_context_messages_from_history(
        [{"role": "user", "content": "q1"}], session_id="s1"
    )
    assert [m.content for m in messages] == ["q1"] and skipped == 0

    monkeypatch.setattr(_LOAD_STATE, lambda *a, **k: ModerationState())
    messages, skipped = _build_context_messages_from_history(
        [
            {"role": "user", "content": ["hello", "world"]},
            {"role": "assistant", "event_type": "chat.reasoning", "content": "think "},
            {"role": "assistant", "event_type": "chat.reasoning", "content": "more"},
            {"role": "assistant", "event_type": "chat.final", "content": "answer"},
        ],
        session_id="s1",
    )
    assert messages[0].content == "hello world"
    assert messages[1].content == "answer" and messages[1].reasoning_content == "think more"
    assert skipped == 0

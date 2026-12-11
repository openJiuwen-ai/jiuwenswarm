# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for cold-start prior unanswered user query recovery (issue #7702)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.server.runtime.agent_adapter import team_helpers
from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
    _COLD_START_PRIOR_HISTORY_MAX_CHARS,
    _COLD_START_PRIOR_HISTORY_MAX_MESSAGES,
    _SUBSTANTIVE_AGENT_EVENT_TYPES,
    _extract_unanswered_prior_user_queries,
    _inject_prior_cold_start_user_queries,
    _load_unanswered_cold_start_user_queries,
    _should_recover_cold_start_prior_queries,
)
from jiuwenswarm.server.runtime.agent_adapter.user_turn import UserTurn


def test_extract_recovers_fast_paused_first_query():
    records = [
        {"role": "user", "request_id": "req-1", "content": "生成一个杭州旅行亲子计划，3岁小朋友2天一夜"},
        {"role": "assistant", "event_type": "chat.request_completed", "request_id": "req-1", "content": ""},
        {"role": "user", "request_id": "req-2", "content": "继续"},
    ]
    assert _extract_unanswered_prior_user_queries(
        records,
        current_request_id="req-2",
        current_query="继续",
    ) == ["生成一个杭州旅行亲子计划，3岁小朋友2天一夜"]


def test_extract_stops_at_cutoff_and_ignores_records_after_current_request():
    """Negative: records at or after current_request_id must never be read."""
    records = [
        {"role": "user", "request_id": "req-1", "content": "已中断的首条问题"},
        {"role": "assistant", "event_type": "chat.request_completed", "request_id": "req-1", "content": ""},
        {"role": "user", "request_id": "req-2", "content": "继续"},
        {"role": "user", "request_id": "req-3", "content": "后续其他请求不应被读取"},
    ]
    assert _extract_unanswered_prior_user_queries(
        records,
        current_request_id="req-2",
        current_query="继续",
    ) == ["已中断的首条问题"]


def test_extract_does_not_replay_answered_prompt_even_when_old_record_lacks_request_id():
    """Negative: missing request_id on older records cannot resurrect answered prompts."""
    records = [
        {"role": "user", "content": "没有 request_id 的旧问题"},
        {"role": "assistant", "event_type": "chat.final", "content": "旧回答"},
        {"role": "user", "request_id": "req-2", "content": "继续"},
    ]
    assert _extract_unanswered_prior_user_queries(
        records,
        current_request_id="req-2",
        current_query="继续",
    ) == []


def test_extract_clears_answered_turns_and_keeps_only_trailing_unanswered():
    records = [
        {"role": "user", "request_id": "req-1", "content": "旧问题"},
        {"role": "leader", "event_type": "chat.final", "request_id": "req-1", "content": "旧回答"},
        {"role": "user", "request_id": "req-2", "content": "新问题但启动期暂停了"},
        {"role": "assistant", "event_type": "chat.request_completed", "request_id": "req-2", "content": ""},
        {"role": "user", "request_id": "req-3", "content": "继续"},
    ]
    assert _extract_unanswered_prior_user_queries(
        records,
        current_request_id="req-3",
        current_query="继续",
    ) == ["新问题但启动期暂停了"]


@pytest.mark.parametrize("event_type", sorted(_SUBSTANTIVE_AGENT_EVENT_TYPES))
def test_extract_clears_pending_for_every_substantive_event_type(event_type: str):
    """Negative: every whitelisted substantive agent event clears unanswered prompts."""
    records = [
        {"role": "user", "request_id": "req-1", "content": "已进入执行的问题"},
        {"role": "leader", "event_type": event_type, "request_id": "req-1", "content": ""},
        {"role": "user", "request_id": "req-2", "content": "继续"},
    ]
    assert _extract_unanswered_prior_user_queries(
        records,
        current_request_id="req-2",
        current_query="继续",
    ) == []


@pytest.mark.parametrize("role", ["assistant", "leader", "teammate"])
def test_extract_clears_pending_for_non_empty_agent_text_without_event_type(role: str):
    """Negative: non-empty agent text clears unanswered prompts even without event_type."""
    records = [
        {"role": "user", "request_id": "req-1", "content": "已有回复的问题"},
        {"role": role, "request_id": "req-1", "content": "已回复"},
        {"role": "user", "request_id": "req-2", "content": "继续"},
    ]
    assert _extract_unanswered_prior_user_queries(
        records,
        current_request_id="req-2",
        current_query="继续",
    ) == []


def test_extract_deduplicates_identical_retry_prompt():
    retried = [
        {"role": "user", "request_id": "req-1", "content": "相同的问题"},
        {"role": "assistant", "event_type": "chat.request_completed", "request_id": "req-1", "content": ""},
        {"role": "user", "request_id": "req-2", "content": "相同的问题"},
    ]
    assert _extract_unanswered_prior_user_queries(
        retried,
        current_request_id="req-2",
        current_query="相同的问题",
    ) == []


def test_extract_enforces_max_messages_boundary():
    exact_records = [
        {"role": "user", "request_id": f"req-{idx}", "content": f"msg-{idx}"}
        for idx in range(1, _COLD_START_PRIOR_HISTORY_MAX_MESSAGES + 1)
    ] + [{"role": "user", "request_id": "req-now", "content": "继续"}]
    assert _extract_unanswered_prior_user_queries(
        exact_records,
        current_request_id="req-now",
        current_query="继续",
    ) == [f"msg-{idx}" for idx in range(1, _COLD_START_PRIOR_HISTORY_MAX_MESSAGES + 1)]

    overflow_records = [
        {"role": "user", "request_id": f"req-{idx}", "content": f"msg-{idx}"}
        for idx in range(1, _COLD_START_PRIOR_HISTORY_MAX_MESSAGES + 3)
    ] + [{"role": "user", "request_id": "req-now", "content": "继续"}]
    assert _extract_unanswered_prior_user_queries(
        overflow_records,
        current_request_id="req-now",
        current_query="继续",
    ) == [
        f"msg-{idx}"
        for idx in range(3, _COLD_START_PRIOR_HISTORY_MAX_MESSAGES + 3)
    ]


def test_extract_enforces_max_chars_single_exact_and_cumulative_boundaries():
    limit = _COLD_START_PRIOR_HISTORY_MAX_CHARS

    # Single message exactly at limit is preserved intact.
    exact_single = "a" * limit
    assert _extract_unanswered_prior_user_queries(
        [
            {"role": "user", "request_id": "req-1", "content": exact_single},
            {"role": "user", "request_id": "req-2", "content": "继续"},
        ],
        current_request_id="req-2",
        current_query="继续",
    ) == [exact_single]

    # Single message exceeding limit is truncated to exactly limit chars.
    oversized_single = "b" * (limit + 500)
    extracted_single = _extract_unanswered_prior_user_queries(
        [
            {"role": "user", "request_id": "req-1", "content": oversized_single},
            {"role": "user", "request_id": "req-2", "content": "继续"},
        ],
        current_request_id="req-2",
        current_query="继续",
    )
    assert len(extracted_single) == 1
    assert len(extracted_single[0]) == limit
    assert extracted_single[0] == oversized_single[:limit]

    # Multiple messages totaling exactly limit are all kept.
    half = limit // 2
    part_a = "c" * half
    part_b = "d" * (limit - half)
    assert _extract_unanswered_prior_user_queries(
        [
            {"role": "user", "request_id": "req-1", "content": part_a},
            {"role": "user", "request_id": "req-2", "content": part_b},
            {"role": "user", "request_id": "req-3", "content": "继续"},
        ],
        current_request_id="req-3",
        current_query="继续",
    ) == [part_a, part_b]

    # Multiple messages exceeding limit drop oldest while preserving newest in order.
    msg_old = "x" * 3000
    msg_mid = "y" * 4000
    msg_new = "z" * 4000
    assert _extract_unanswered_prior_user_queries(
        [
            {"role": "user", "request_id": "req-1", "content": msg_old},
            {"role": "user", "request_id": "req-2", "content": msg_mid},
            {"role": "user", "request_id": "req-3", "content": msg_new},
            {"role": "user", "request_id": "req-4", "content": "继续"},
        ],
        current_request_id="req-4",
        current_query="继续",
    ) == [msg_mid, msg_new]


def test_should_recover_cold_start_prior_queries_mutual_exclusion_guards():
    """Negative + positive coverage for cold-start recovery gate."""
    assert _should_recover_cold_start_prior_queries(
        group_input=None,
        is_bounded_round=False,
        is_heartbeat_request=False,
        query="继续",
    ) is True

    # Group chat input must never use cold-start recovery.
    assert _should_recover_cold_start_prior_queries(
        group_input=object(),
        is_bounded_round=False,
        is_heartbeat_request=False,
        query="继续",
    ) is False

    # Bounded (cron/scheduled) rounds must never use cold-start recovery.
    assert _should_recover_cold_start_prior_queries(
        group_input=None,
        is_bounded_round=True,
        is_heartbeat_request=False,
        query="继续",
    ) is False

    # Heartbeat requests must never use cold-start recovery.
    assert _should_recover_cold_start_prior_queries(
        group_input=None,
        is_bounded_round=False,
        is_heartbeat_request=True,
        query="继续",
    ) is False

    # Member-addressed messages (@member ...) must never use cold-start recovery.
    assert _should_recover_cold_start_prior_queries(
        group_input=None,
        is_bounded_round=False,
        is_heartbeat_request=False,
        query="@researcher 请继续查资料",
    ) is False

    # Empty/whitespace or non-string queries must be skipped.
    assert _should_recover_cold_start_prior_queries(
        group_input=None,
        is_bounded_round=False,
        is_heartbeat_request=False,
        query="   ",
    ) is False
    assert _should_recover_cold_start_prior_queries(
        group_input=None,
        is_bounded_round=False,
        is_heartbeat_request=False,
        query=["non-str-payload"],
    ) is False


@pytest.mark.asyncio
async def test_load_skips_when_team_checkpoint_or_paused_runtime_exists(monkeypatch):
    records = [
        {"role": "user", "request_id": "req-1", "content": "生成一个杭州旅行亲子计划"},
        {"role": "assistant", "event_type": "chat.request_completed", "request_id": "req-1", "content": ""},
        {"role": "user", "request_id": "req-2", "content": "继续"},
    ]
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_history.read_session_history_records",
        lambda _sid: records,
    )

    # Case 1: paused runner runtime exists -> skip
    paused_manager = SimpleNamespace(
        find_paused_runner_team_name=AsyncMock(return_value="team-1"),
    )
    assert await _load_unanswered_cold_start_user_queries(
        team_manager=paused_manager,
        session_id="sess-1",
        team_name="team-1",
        current_request_id="req-2",
        current_query="继续",
    ) == []

    # Case 2: checkpoint namespace already exists -> skip
    idle_manager = SimpleNamespace(
        find_paused_runner_team_name=AsyncMock(return_value=None),
    )
    fake_checkpoint = SimpleNamespace(pre_run=AsyncMock())
    monkeypatch.setattr(
        team_helpers, "create_agent_team_session", lambda session_id: fake_checkpoint,
    )
    monkeypatch.setattr(
        "openjiuwen.agent_teams.runtime.metadata.read_team_namespace",
        lambda _ckpt, _team: {"spec": {}},
    )
    assert await _load_unanswered_cold_start_user_queries(
        team_manager=idle_manager,
        session_id="sess-1",
        team_name="team-1",
        current_request_id="req-2",
        current_query="继续",
    ) == []

    # Case 3: checkpoint check error fails closed -> skip
    monkeypatch.setattr(
        team_helpers,
        "create_agent_team_session",
        lambda session_id: (_ for _ in ()).throw(RuntimeError("db error")),
    )
    assert await _load_unanswered_cold_start_user_queries(
        team_manager=idle_manager,
        session_id="sess-1",
        team_name="team-1",
        current_request_id="req-2",
        current_query="继续",
    ) == []

    # Case 4: no paused runtime and no checkpoint -> recover prior prompt
    monkeypatch.setattr(
        team_helpers, "create_agent_team_session", lambda session_id: fake_checkpoint,
    )
    monkeypatch.setattr(
        "openjiuwen.agent_teams.runtime.metadata.read_team_namespace",
        lambda _ckpt, _team: None,
    )
    assert await _load_unanswered_cold_start_user_queries(
        team_manager=idle_manager,
        session_id="sess-1",
        team_name="team-1",
        current_request_id="req-2",
        current_query="继续",
    ) == ["生成一个杭州旅行亲子计划"]


def test_inject_formats_zh_and_en_and_noop_on_empty():
    zh_turn = UserTurn(text="继续", channel="web", files=(), language="zh")
    assert _inject_prior_cold_start_user_queries(zh_turn, []) is zh_turn

    zh_out = _inject_prior_cold_start_user_queries(zh_turn, ["杭州亲子计划"])
    assert "1. 杭州亲子计划" in zh_out.text
    assert zh_out.text.endswith("继续")

    en_turn = UserTurn(text="continue", channel="web", files=(), language="en")
    en_out = _inject_prior_cold_start_user_queries(en_turn, ["Plan a Hangzhou trip"])
    assert "1. Plan a Hangzhou trip" in en_out.text
    assert en_out.text.endswith("continue")

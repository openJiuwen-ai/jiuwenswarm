# coding: utf-8
"""迭代预算耗尽帧的分流与成员兜底定时器生命周期。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from jiuwenswarm.server.runtime.agent_adapter import team_budget_guard
from jiuwenswarm.server.runtime.agent_adapter.team_budget_guard import (
    _cancel_member_exhaustion_fallbacks,
    _handle_budget_stop_frame,
    _maybe_arm_member_terminal_fallback,
    _terminal_model_error_code,
)


class _Arbiter:
    def __init__(self) -> None:
        self.proposals: list[dict] = []

    async def propose(self, proposal: dict) -> str:
        self.proposals.append(proposal)
        return "emitted_clean"


@pytest.fixture(autouse=True)
def _reset_total_wrap_up_state():
    """模块级 total 收尾态在用例间隔离。"""
    team_budget_guard._round_total_wrap_up.clear()
    yield
    team_budget_guard._round_total_wrap_up.clear()


@pytest.mark.asyncio
async def test_leader_max_rounds_proposes_iteration_exhausted() -> None:
    arb = _Arbiter()
    finish = await _handle_budget_stop_frame(
        parsed={"stop_reason": "max_rounds"},
        is_leader=True,
        chunk=SimpleNamespace(source_member=None),
        channel_id="ch",
        session_id="s1",
        arbiter=arb,
    )
    assert finish is True
    assert arb.proposals == [{
        "source": "iteration_exhausted",
        "scope": "leader",
    }]


@pytest.mark.asyncio
async def test_leader_total_scope() -> None:
    arb = _Arbiter()
    finish = await _handle_budget_stop_frame(
        parsed={"stop_reason": "budget_total"},
        is_leader=True,
        chunk=SimpleNamespace(source_member=None),
        channel_id="ch",
        session_id="s1",
        arbiter=arb,
    )
    assert finish is True
    assert arb.proposals[0]["scope"] == "total"


@pytest.mark.asyncio
async def test_leader_member_exhausted_wrap_up_proposal() -> None:
    """全员耗尽收尾轮：leader 帧提案软终态源并即时收流。"""
    arb = _Arbiter()
    finish = await _handle_budget_stop_frame(
        parsed={"stop_reason": "member_exhausted"},
        is_leader=True,
        chunk=SimpleNamespace(source_member=None),
        channel_id="ch",
        session_id="s1",
        arbiter=arb,
        round_id=7,
    )
    assert finish is True
    assert arb.proposals == [{"source": "member_exhausted_wrap_up"}]


@pytest.mark.asyncio
async def test_member_frame_arms_fallback_not_finish(monkeypatch) -> None:
    armed: list[tuple] = []

    def _fake_arm(
            channel_id, session_id, member_name, *, propose, round_id=None,
    ):
        armed.append((channel_id, session_id, member_name, round_id))

    monkeypatch.setattr(
        team_budget_guard, "_arm_member_exhaustion_fallback", _fake_arm,
    )
    arb = _Arbiter()
    finish = await _handle_budget_stop_frame(
        parsed={"stop_reason": "max_rounds"},
        is_leader=False,
        chunk=SimpleNamespace(source_member="m1"),
        channel_id="ch",
        session_id="s1",
        arbiter=arb,
        round_id=7,
    )
    assert finish is False
    assert armed == [("ch", "s1", "m1", 7)]
    assert arb.proposals == []


@pytest.mark.asyncio
async def test_non_budget_frame_is_ignored() -> None:
    arb = _Arbiter()
    finish = await _handle_budget_stop_frame(
        parsed={"stop_reason": None},
        is_leader=True,
        chunk=SimpleNamespace(source_member=None),
        channel_id="ch",
        session_id="s1",
        arbiter=arb,
    )
    assert finish is False
    assert arb.proposals == []


@pytest.mark.asyncio
async def test_leader_frame_cancels_member_fallbacks(monkeypatch) -> None:
    """leader 触顶帧 = 收尾边界，成员判死兜底立即撤表。

    收尾轮会把在途任务回池，600s 兜底会把“收尾自己造成的无主 PENDING”
    读成无人接棒；leader 帧到达即撤销，避免九连误提案。
    """
    cancelled: list[tuple] = []
    monkeypatch.setattr(
        team_budget_guard,
        "_cancel_member_exhaustion_fallbacks",
        lambda session_id, round_id=None: cancelled.append(
            (session_id, round_id)
        ),
    )
    arb = _Arbiter()
    finish = await _handle_budget_stop_frame(
        parsed={"stop_reason": "budget_total"},
        is_leader=True,
        chunk=SimpleNamespace(source_member=None),
        channel_id="ch",
        session_id="s1",
        arbiter=arb,
        round_id=7,
    )
    assert finish is True
    assert cancelled == [("s1", 7)]
    assert arb.proposals[0]["source"] == "iteration_exhausted"
    # total 收尾态随 leader 帧建立（成员链后段/迟到帧据此吞止）。
    assert team_budget_guard._in_round_total_wrap_up("s1", 7)


@pytest.mark.asyncio
async def test_member_frame_does_not_cancel_fallbacks(monkeypatch) -> None:
    cancelled: list[str] = []
    monkeypatch.setattr(
        team_budget_guard,
        "_cancel_member_exhaustion_fallbacks",
        lambda session_id, round_id=None: cancelled.append(session_id),
    )
    monkeypatch.setattr(
        team_budget_guard,
        "_arm_member_exhaustion_fallback",
        lambda *_args, **_kwargs: None,
    )
    arb = _Arbiter()
    finish = await _handle_budget_stop_frame(
        parsed={"stop_reason": "max_rounds"},
        is_leader=False,
        chunk=SimpleNamespace(source_member="m1"),
        channel_id="ch",
        session_id="s1",
        arbiter=arb,
    )
    assert finish is False
    assert cancelled == []


@pytest.mark.asyncio
async def test_cancel_member_exhaustion_fallbacks() -> None:
    async def _sleep_forever() -> None:
        await asyncio.sleep(3600)

    task = asyncio.create_task(_sleep_forever())
    other = asyncio.create_task(_sleep_forever())
    team_budget_guard._member_exhaustion_timers["s1:m1"] = task
    team_budget_guard._member_exhaustion_timers["s2:m2"] = other
    try:
        _cancel_member_exhaustion_fallbacks("s1")
        await asyncio.sleep(0)
        assert task.cancelled()
        assert not other.cancelled()
        assert "s1:m1" not in team_budget_guard._member_exhaustion_timers
        assert "s2:m2" in team_budget_guard._member_exhaustion_timers
    finally:
        team_budget_guard._member_exhaustion_timers.pop("s2:m2", None)
        other.cancel()


@pytest.mark.asyncio
async def test_cancel_member_exhaustion_fallbacks_is_round_scoped() -> None:
    """跨回合复用流时，旧回合的收尾不得撤掉新回合刚武装的兜底。"""

    async def _sleep_forever() -> None:
        await asyncio.sleep(3600)

    old_round = asyncio.create_task(_sleep_forever())
    new_round = asyncio.create_task(_sleep_forever())
    other_session = asyncio.create_task(_sleep_forever())
    team_budget_guard._member_exhaustion_timers["s1:1:m1"] = old_round
    team_budget_guard._member_exhaustion_timers["s1:2:m1"] = new_round
    team_budget_guard._member_exhaustion_timers["s2:1:m1"] = other_session
    try:
        _cancel_member_exhaustion_fallbacks("s1", round_id=1)
        await asyncio.sleep(0)
        assert old_round.cancelled()
        assert not new_round.cancelled()
        assert not other_session.cancelled()
        assert "s1:1:m1" not in team_budget_guard._member_exhaustion_timers
        assert "s1:2:m1" in team_budget_guard._member_exhaustion_timers
        assert "s2:1:m1" in team_budget_guard._member_exhaustion_timers
    finally:
        team_budget_guard._member_exhaustion_timers.pop("s1:2:m1", None)
        team_budget_guard._member_exhaustion_timers.pop("s2:1:m1", None)
        new_round.cancel()
        other_session.cancel()


@pytest.mark.asyncio
async def test_member_fallback_fires_and_proposes(monkeypatch) -> None:
    """走真实定时器：超时后向裁决器提案，并从注册表自清（不重复提案）。"""
    import jiuwenswarm.server.runtime.agent_adapter.team_stall_watchdog as watchdog

    monkeypatch.setattr(
        team_budget_guard, "_MEMBER_EXHAUSTED_KILL_FALLBACK_SEC", 0.01,
    )

    async def _count(_channel_id, _session_id):
        return 2

    monkeypatch.setattr(
        watchdog, "team_unassigned_pending_count_db", _count,
    )
    arb = _Arbiter()
    team_budget_guard._arm_member_exhaustion_fallback(
        "ch", "s1", "m1", propose=arb.propose, round_id=7,
    )
    key = "s1:7:m1"
    assert key in team_budget_guard._member_exhaustion_timers
    for _ in range(200):
        if arb.proposals:
            break
        await asyncio.sleep(0.01)
    assert arb.proposals == [{
        "source": "member_exhausted",
        "error": "成员 m1 耗尽后任务无人接棒",
    }]
    await asyncio.sleep(0.05)
    assert key not in team_budget_guard._member_exhaustion_timers
    assert len(arb.proposals) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("unassigned", [0, None])
async def test_member_fallback_silent_without_unassigned(
        monkeypatch, unassigned,
) -> None:
    """读数 0 / 不可得：不判死，定时器照常自清。"""
    import jiuwenswarm.server.runtime.agent_adapter.team_stall_watchdog as watchdog

    monkeypatch.setattr(
        team_budget_guard, "_MEMBER_EXHAUSTED_KILL_FALLBACK_SEC", 0.01,
    )

    async def _count(_channel_id, _session_id):
        return unassigned

    monkeypatch.setattr(
        watchdog, "team_unassigned_pending_count_db", _count,
    )
    arb = _Arbiter()
    team_budget_guard._arm_member_exhaustion_fallback(
        "ch", "s1", "m1", propose=arb.propose, round_id=7,
    )
    await asyncio.sleep(0.1)
    assert arb.proposals == []
    assert "s1:7:m1" not in team_budget_guard._member_exhaustion_timers


@pytest.mark.asyncio
async def test_repeated_arm_keeps_first_deadline(monkeypatch) -> None:
    """同一回合同一成员重复报错不得重置 600s。"""
    monkeypatch.setattr(
        team_budget_guard, "_MEMBER_EXHAUSTED_KILL_FALLBACK_SEC", 3600.0,
    )
    arb = _Arbiter()
    team_budget_guard._arm_member_exhaustion_fallback(
        "ch", "s-arm", "m1", propose=arb.propose, round_id=7,
    )
    key = "s-arm:7:m1"
    first = team_budget_guard._member_exhaustion_timers[key]
    team_budget_guard._arm_member_exhaustion_fallback(
        "ch", "s-arm", "m1", propose=arb.propose, round_id=7,
    )
    try:
        assert team_budget_guard._member_exhaustion_timers[key] is first
    finally:
        team_budget_guard._cancel_member_exhaustion_fallbacks(
            "s-arm", round_id=7,
        )


def test_terminal_model_error_code_uses_first_harness_prefix() -> None:
    parsed = {"error": "[181006] model stream truncated: upstream [500]"}
    assert _terminal_model_error_code(parsed) == 181006
    assert _terminal_model_error_code({"error": "no code here"}) is None


@pytest.mark.parametrize(
    "error",
    [
        "upstream returned [500123] boom",
        "tool output cites [123456]",
        "[ERROR][181006] not a harness prefix",
    ],
)
def test_terminal_model_error_code_requires_prefix(error) -> None:
    """方括号数字不在行首时不得当作 harness 错误码（防误武装）。"""
    assert _terminal_model_error_code({"error": error}) is None


def test_terminal_model_error_code_allows_leading_whitespace() -> None:
    assert _terminal_model_error_code({"error": "  [181006] boom"}) == 181006


@pytest.mark.parametrize("code", [181001, 181006, 181002])
def test_member_terminal_error_codes_arm_fallback(monkeypatch, code) -> None:
    armed: list[tuple] = []

    def _fake_arm(channel_id, session_id, member_name, *, propose, round_id=None):
        armed.append((channel_id, session_id, member_name, round_id))

    monkeypatch.setattr(
        team_budget_guard, "_arm_member_exhaustion_fallback", _fake_arm,
    )
    _maybe_arm_member_terminal_fallback(
        parsed={"error": f"[{code}] boom", "member_name": "m1"},
        is_leader=False,
        channel_id="ch",
        session_id="s1",
        arbiter=_Arbiter(),
        round_id=7,
    )
    assert armed == [("ch", "s1", "m1", 7)]


@pytest.mark.parametrize(
    "parsed,is_leader",
    [
        ({"error": "[181006] boom", "member_name": "m1"}, True),
        ({"error": "[181006] boom", "member_name": "m1",
          "retry_notice": True}, False),
        ({"error": "[181006] boom", "member_name": "m1",
          "degraded": True}, False),
        ({"error": "tool failed", "member_name": "m1"}, False),
    ],
)
def test_member_terminal_fallback_not_armed(monkeypatch, parsed, is_leader) -> None:
    armed: list[tuple] = []
    monkeypatch.setattr(
        team_budget_guard,
        "_arm_member_exhaustion_fallback",
        lambda *args, **kwargs: armed.append((args, kwargs)),
    )
    _maybe_arm_member_terminal_fallback(
        parsed=parsed,
        is_leader=is_leader,
        channel_id="ch",
        session_id="s1",
        arbiter=_Arbiter(),
        round_id=7,
    )
    assert armed == []


def test_cancel_fallbacks_only_on_terminal_emitted(monkeypatch) -> None:
    calls: list[tuple] = []
    monkeypatch.setattr(
        team_budget_guard,
        "_cancel_member_exhaustion_fallbacks",
        lambda session_id, round_id=None: calls.append(
            (session_id, round_id)
        ),
    )
    for outcome in ("deferred", "suppressed", None):
        team_budget_guard._cancel_member_exhaustion_fallbacks_if_terminal(
            outcome, "s1", 7,
        )
    assert calls == []
    team_budget_guard._cancel_member_exhaustion_fallbacks_if_terminal(
        "emitted_clean", "s1", 7,
    )
    team_budget_guard._cancel_member_exhaustion_fallbacks_if_terminal(
        "emitted_error", "s1", 7,
    )
    assert calls == [("s1", 7), ("s1", 7)]


@pytest.mark.asyncio
async def test_member_total_frame_enters_wrap_up_without_arming(
        monkeypatch,
) -> None:
    """任一次 budget_total（含成员源）= 回合级终局：
    撤全部个人兜底、置收尾态、不武装、不提案。"""
    cancelled: list[tuple] = []
    armed: list[tuple] = []
    monkeypatch.setattr(
        team_budget_guard,
        "_cancel_member_exhaustion_fallbacks",
        lambda session_id, round_id=None: cancelled.append(
            (session_id, round_id)
        ),
    )
    monkeypatch.setattr(
        team_budget_guard,
        "_arm_member_exhaustion_fallback",
        lambda *_args, **_kwargs: armed.append(True),
    )
    arb = _Arbiter()
    finish = await _handle_budget_stop_frame(
        parsed={"stop_reason": "budget_total"},
        is_leader=False,
        chunk=SimpleNamespace(source_member="budget"),
        channel_id="ch",
        session_id="s1",
        arbiter=arb,
        round_id=7,
    )
    assert finish is False
    assert cancelled == [("s1", 7)]
    assert armed == []
    assert arb.proposals == []
    assert team_budget_guard._in_round_total_wrap_up("s1", 7)
    # 回合维度隔离：别的回合不受影响
    assert not team_budget_guard._in_round_total_wrap_up("s1", 8)


@pytest.mark.asyncio
async def test_member_max_rounds_skipped_during_total_wrap_up() -> None:
    """收尾态内迟到的成员 max_rounds 帧不再武装个人兜底。

    闸在 ``_arm_member_exhaustion_fallback`` 单点入口，走真实函数验证：
    收尾态内调用不产生定时器注册。
    """
    team_budget_guard._mark_round_total_wrap_up("s1", 7)
    arb = _Arbiter()
    finish = await _handle_budget_stop_frame(
        parsed={"stop_reason": "max_rounds"},
        is_leader=False,
        chunk=SimpleNamespace(source_member="m1"),
        channel_id="ch",
        session_id="s1",
        arbiter=arb,
        round_id=7,
    )
    assert finish is False
    assert "s1:7:m1" not in team_budget_guard._member_exhaustion_timers
    assert arb.proposals == []


@pytest.mark.asyncio
async def test_member_fallback_silent_in_total_wrap_up(monkeypatch) -> None:
    """兜底 fire 时复查收尾态：total 收尾中不得判死。

    覆盖 cancel 与 fire 的异步竞态窗口：武装后才进入收尾态，
    定时器已跨过 sleep 进入执行段，必须由 fire 前复查拦下。
    """
    import jiuwenswarm.server.runtime.agent_adapter.team_stall_watchdog as watchdog

    monkeypatch.setattr(
        team_budget_guard, "_MEMBER_EXHAUSTED_KILL_FALLBACK_SEC", 0.01,
    )

    async def _count(_channel_id, _session_id):
        return 3

    monkeypatch.setattr(
        watchdog, "team_unassigned_pending_count_db", _count,
    )
    arb = _Arbiter()
    team_budget_guard._arm_member_exhaustion_fallback(
        "ch", "s1", "m1", propose=arb.propose, round_id=7,
    )
    # 武装之后、fire 之前进入 total 收尾态（模拟竞态窗口）。
    team_budget_guard._mark_round_total_wrap_up("s1", 7)
    await asyncio.sleep(0.1)
    assert arb.proposals == []
    assert "s1:7:m1" not in team_budget_guard._member_exhaustion_timers


def test_clear_round_total_wrap_up() -> None:
    team_budget_guard._mark_round_total_wrap_up("s1", 7)
    team_budget_guard._clear_round_total_wrap_up("s1", 7)
    assert not team_budget_guard._in_round_total_wrap_up("s1", 7)
    # 幂等
    team_budget_guard._clear_round_total_wrap_up("s1", 7)

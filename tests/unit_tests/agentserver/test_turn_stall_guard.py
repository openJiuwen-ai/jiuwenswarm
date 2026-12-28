# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Turn-stall watchdog accounting: parent frames, open tools, delegation.

Regression for issue #8395: a parallel batch opened ``task_tool`` subagents
plus a fast ``todo`` tool. The todo result arrived first, the watchdog kept
only the *last frame type* and flipped back to the 600s turn timeout, then
cancelled the turn while three subagents were still writing. The subagent
streams are not mirrored onto the parent (mirroring only exists on the
persistent subagent runtime, not on ``task_tool``), so the parent is silent
by design while delegation runs.

DeepResearch tier (problem ticket 2026-12-25, session ``deb58661``): the whole
workflow runs inside one ``deepresearch_execute`` call whose progress frames
bypass ``stream_queue`` — the watchdog must switch to a silence threshold
renewed by tool-product heartbeats instead of the plain tool timeout.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, AsyncIterator, List

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.common import tool_activity
from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module
from jiuwenswarm.server.runtime.agent_adapter import turn_stall_guard as guard_module
from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
from jiuwenswarm.server.runtime.agent_adapter.turn_stall_guard import TurnStallGuard


@pytest.fixture(autouse=True)
def _isolate_tool_activity_registry():
    """进程级心跳注册表按测试隔离,防跨测试残留污染断言。"""
    tool_activity.prune_tool_activity(clock=lambda: 1.0e18)
    yield
    tool_activity.prune_tool_activity(clock=lambda: 1.0e18)


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _guard(
    clock: _Clock,
    *,
    stall: float = 600.0,
    tool: float = 1800.0,
    delegation: float | None = 7200.0,
    long_tool: float | None = None,
    cpu_clock: Any = None,
) -> TurnStallGuard:
    return TurnStallGuard(
        stall_timeout=stall,
        tool_timeout=tool,
        delegation_timeout=delegation,
        long_tool_timeout=long_tool,
        clock=clock,
        cpu_clock=cpu_clock or (lambda: 0.0),
    )


def _tool_call(call_id: str, name: str) -> dict[str, Any]:
    return {"event_type": "chat.tool_call", "tool_call": {"tool_call_id": call_id, "name": name}}


def test_fast_sibling_result_keeps_long_tool_in_flight() -> None:
    clock = _Clock()
    guard = _guard(clock)

    guard.note_frame("chat.tool_call", _tool_call("c-bash", "bash"))
    guard.note_frame("chat.tool_call", _tool_call("c-todo", "todo"))
    guard.note_frame("chat.tool_result", {"event_type": "chat.tool_result", "tool_call_id": "c-todo"})

    assert guard.tool_in_flight is True
    assert guard.open_tool_count == 1
    assert guard.effective_timeout() == 1800.0


def test_delegation_in_flight_uses_bounded_delegation_timeout() -> None:
    clock = _Clock()
    guard = _guard(clock)

    guard.note_frame("chat.tool_call", _tool_call("c-task", "task_tool"))
    assert guard.delegation_in_flight is True
    # 委派期间不再"永不武装"：结果帧丢失时仍要有界，能收成一次 TurnStalled。
    assert guard.stall_armed(enabled=True) is True
    assert guard.effective_timeout() == 7200.0

    guard.note_frame("chat.tool_result", {"event_type": "chat.tool_result", "tool_call_id": "c-task"})
    assert guard.delegation_in_flight is False
    assert guard.effective_timeout() == 600.0


def test_delegation_timeout_falls_back_to_tool_timeout_when_invalid() -> None:
    clock = _Clock()
    guard = _guard(clock, tool=1800.0, delegation=0.0)
    guard.note_frame("chat.tool_call", _tool_call("c-task", "task_tool"))
    assert guard.effective_timeout() == 1800.0


def test_deepresearch_in_flight_uses_long_tool_timeout() -> None:
    """DeepResearch 整条 workflow 在一次工具调用内:用静默阈值而非普通工具阈值。"""
    clock = _Clock()
    guard = _guard(clock, tool=1800.0, long_tool=3600.0)

    guard.note_frame("chat.tool_call", _tool_call("c-dr", "deepresearch_execute"))
    assert guard.deepresearch_in_flight is True
    assert guard.effective_timeout() == 3600.0

    guard.note_frame("chat.tool_result", {"event_type": "chat.tool_result", "tool_call_id": "c-dr"})
    assert guard.deepresearch_in_flight is False
    assert guard.effective_timeout() == 600.0


def test_stream_tool_keeps_plain_tool_timeout() -> None:
    """deepresearch_stream 低层兼容接口无心跳下传点:保持 tool_timeout 总时长语义。

    评审 2026-12-26:stream 不纳入静默层级——否则配小的 long_tool_timeout
    (依赖心跳保证不误杀)会对无心跳的 stream 直调形成新的提前误杀面。
    """
    clock = _Clock()
    guard = _guard(clock, tool=1800.0, long_tool=120.0)

    guard.note_frame("chat.tool_call", _tool_call("c-drs", "deepresearch_stream"))
    assert guard.deepresearch_in_flight is False
    assert guard.effective_timeout() == 1800.0


def test_long_tool_timeout_falls_back_to_tool_timeout_when_invalid() -> None:
    clock = _Clock()
    guard = _guard(clock, tool=1800.0, long_tool=0.0)
    guard.note_frame("chat.tool_call", _tool_call("c-dr", "deepresearch_execute"))
    assert guard.effective_timeout() == 1800.0


def test_deepresearch_heartbeat_within_window_renews_silence() -> None:
    """活动窗内有产物心跳:判定静默归零,不触发看门狗。"""
    clock = _Clock()
    guard = _guard(clock, stall=600.0, tool=1800.0, long_tool=30.0)

    guard.note_frame("chat.tool_call", _tool_call("c-dr", "deepresearch_execute"))
    clock.now = 20.0
    tool_activity.note_tool_activity("c-dr", clock=clock)
    clock.now = 25.0
    assert guard.stall_judgment_elapsed(activity_window=10.0) == pytest.approx(0.0)


def test_alias_divergence_frame_key_heartbeat_renews() -> None:
    """bridge/alias 分叉(评审 2026-12-26 Must Fix):帧键=模型新 id,执行态键=旧
    workflow_id,双写后按帧键判定必命中——修复前只写执行态键会静默失效。"""
    clock = _Clock()
    guard = _guard(clock, stall=600.0, tool=1800.0, long_tool=30.0)

    guard.note_frame("chat.tool_call", _tool_call("frame-NEW", "deepresearch_execute"))
    clock.now = 20.0
    tool_activity.note_tool_activity("wf-OLD", clock=clock)     # 执行态键(旧 workflow_id)
    tool_activity.note_tool_activity("frame-NEW", clock=clock)  # 帧键(模型新 id)
    clock.now = 25.0
    assert guard.stall_judgment_elapsed(activity_window=10.0) == pytest.approx(0.0)


def test_single_workflow_key_heartbeat_misses_frame_key() -> None:
    """只写执行态键不写帧键 = 评审指出的失配失效模式:帧键查不到心跳。

    判定静默从工具开启时刻起算(零产物),到点触发——锁定双写的必要性:
    该形态下 DeepResearch 退回总时长语义且无任何日志/报错可观测。
    """
    clock = _Clock()
    guard = _guard(clock, stall=600.0, tool=1800.0, long_tool=30.0)

    guard.note_frame("chat.tool_call", _tool_call("frame-NEW", "deepresearch_execute"))
    clock.now = 20.0
    tool_activity.note_tool_activity("wf-OLD", clock=clock)  # 仅执行态键
    clock.now = 25.0
    # 帧键无心跳 → 静默自工具开启时刻起算(不被执行态键续期)
    assert guard.stall_judgment_elapsed(activity_window=10.0) == pytest.approx(25.0)
    clock.now = 55.0
    # 55 ≥ long_tool 30 → 照常触发
    assert guard.stall_judgment_elapsed(activity_window=10.0) == pytest.approx(55.0)


def test_interaction_resume_frame_id_rewritten_to_workflow_key() -> None:
    """HITL 大纲 resume:rail 把 ctx.inputs.tool_call.id 重写回原始 id
    (interaction 后缀命中重写条件),帧键=workflow_id,单键即命中。"""
    clock = _Clock()
    guard = _guard(clock, stall=600.0, tool=1800.0, long_tool=30.0)

    guard.note_frame("chat.tool_call", _tool_call("wf-OLD", "deepresearch_execute"))
    clock.now = 20.0
    tool_activity.note_tool_activity("wf-OLD", clock=clock)
    clock.now = 25.0
    assert guard.stall_judgment_elapsed(activity_window=10.0) == pytest.approx(0.0)


def test_deepresearch_stale_heartbeat_stops_renewal() -> None:
    """真挂起(超活动窗无产物):静默从最后一次产物心跳起算,到点照常触发。

    父流帧持续流动也不影响判定(评审 2026-12-28:产物静默与父流帧解耦)。
    """
    clock = _Clock()
    guard = _guard(clock, stall=600.0, tool=1800.0, long_tool=30.0)

    guard.note_frame("chat.tool_call", _tool_call("c-dr", "deepresearch_execute"))
    clock.now = 20.0
    tool_activity.note_tool_activity("c-dr", clock=clock)
    clock.now = 25.0
    # 心跳新鲜:判定静默归零
    assert guard.stall_judgment_elapsed(activity_window=10.0) == pytest.approx(0.0)
    clock.now = 100.0
    # 心跳已过期(100-20=80 > 10):静默自最后产物(20)起算 = 80s
    assert guard.stall_judgment_elapsed(activity_window=10.0) == pytest.approx(80.0)
    # 80 ≥ long_tool 30 → 看门狗照常触发


def test_deepresearch_frames_flow_do_not_mask_product_silence() -> None:
    """评审 2026-12-28 核心用例:父流帧持续刷新 _last_progress_at,
    但 DeepResearch 判定只看产物心跳——帧流动不得掩盖工具产物静默。"""
    clock = _Clock()
    guard = _guard(clock, stall=600.0, tool=1800.0, long_tool=30.0)

    guard.note_frame("chat.tool_call", _tool_call("c-dr", "deepresearch_execute"))
    # 工具挂起、零产物心跳,但父流每 0.05s 一帧空转 35 秒(700 帧,间隔远小于 0.1s)
    for _ in range(700):
        clock.now += 0.05
        guard.note_frame("chat.delta", {"event_type": "chat.delta", "content": "x"})
    # 帧刷新的 elapsed ≈ 0(被最后一帧刷新)——旧实现以此为由永不触发 TurnStalled
    assert guard.elapsed() == pytest.approx(0.0)
    # 新判定只看产物心跳:静默 = now - opened_at = 35s ≥ long_tool 30 → 照常触发
    assert guard.stall_judgment_elapsed(activity_window=10.0) == pytest.approx(35.0)


def test_non_deepresearch_heartbeat_does_not_renew() -> None:
    """普通工具的心跳不参与判定(阈值语义不变,判定仍按帧时间)。"""
    clock = _Clock()
    guard = _guard(clock, stall=600.0, tool=1800.0)

    guard.note_frame("chat.tool_call", _tool_call("c-edit", "edit_file"))
    clock.now = 20.0
    tool_activity.note_tool_activity("c-edit", clock=clock)
    # 普通 tool:判定 = 帧时间(20s,自 note_frame),与心跳无关
    assert guard.stall_judgment_elapsed(activity_window=10.0) == pytest.approx(20.0)


def test_deepresearch_close_clears_heartbeat() -> None:
    """终态后清除心跳:层级退出,判定回落帧时间,残留条目不会被误用。"""
    clock = _Clock()
    guard = _guard(clock, stall=600.0, tool=1800.0, long_tool=30.0)

    guard.note_frame("chat.tool_call", _tool_call("c-dr", "deepresearch_execute"))
    tool_activity.note_tool_activity("c-dr", clock=clock)
    guard.note_frame("chat.tool_result", {"event_type": "chat.tool_result", "tool_call_id": "c-dr"})
    assert tool_activity.last_tool_activity("c-dr") is None
    clock.now = 20.0
    assert guard.deepresearch_in_flight is False
    assert guard.stall_judgment_elapsed(activity_window=10.0) == pytest.approx(20.0)


def test_quick_tool_still_armed_and_uses_tool_timeout() -> None:
    clock = _Clock()
    guard = _guard(clock)

    guard.note_frame("chat.tool_call", _tool_call("c-edit", "edit_file"))
    assert guard.tool_in_flight is True
    assert guard.stall_armed(enabled=True) is True
    assert guard.effective_timeout() == 1800.0

    clock.now += 601.0
    assert guard.elapsed() == pytest.approx(601.0)


def test_tool_update_only_keeps_tool_timeout() -> None:
    """Resume/附加流可能只补进度帧，没有成对的 tool_call。"""
    clock = _Clock()
    guard = _guard(clock)

    guard.note_frame(
        "chat.tool_update",
        {"event_type": "chat.tool_update", "tool_name": "bash", "tool_call_id": "c-bash"},
    )
    assert guard.tool_in_flight is True
    assert guard.effective_timeout() == 1800.0

    # 幂等：同一 id 的后续进度帧不会重复计数。
    guard.note_frame(
        "chat.tool_update",
        {"event_type": "chat.tool_update", "tool_name": "bash", "tool_call_id": "c-bash"},
    )
    assert guard.open_tool_count == 1


def test_tool_update_without_name_keeps_delegation_name() -> None:
    """进度帧只带 id 不带工具名时，不能把委派调用名覆盖成空串。"""
    clock = _Clock()
    guard = _guard(clock)

    guard.note_frame("chat.tool_call", _tool_call("c-task", "task_tool"))
    guard.note_frame(
        "chat.tool_update",
        {"event_type": "chat.tool_update", "tool_call_id": "c-task"},
    )
    assert guard.delegation_in_flight is True
    assert guard.effective_timeout() == 7200.0


def test_tool_result_id_shapes_close_the_entry() -> None:
    clock = _Clock()
    guard = _guard(clock)

    guard.note_frame("chat.tool_call", _tool_call("c-1", "bash"))
    guard.note_frame(
        "chat.tool_result",
        {"event_type": "chat.tool_result", "tool_result": {"tool_id": "c-1"}},
    )
    assert guard.tool_in_flight is False

    guard.note_frame("chat.tool_call", _tool_call("c-2", "bash"))
    guard.note_frame(
        "chat.tool_result",
        {"event_type": "chat.tool_result", "tool_result": {"toolCallId": "c-2"}},
    )
    assert guard.tool_in_flight is False


def test_tool_result_without_id_closes_by_tool_name() -> None:
    clock = _Clock()
    guard = _guard(clock)

    guard.note_frame("chat.tool_call", _tool_call("c-task", "task_tool"))
    guard.note_frame("chat.tool_call", _tool_call("c-edit", "edit_file"))
    guard.note_frame(
        "chat.tool_result",
        {"event_type": "chat.tool_result", "tool_name": "task_tool"},
    )
    assert guard.delegation_in_flight is False
    assert guard.open_tool_count == 1


def test_tool_result_id_mismatch_closes_by_name() -> None:
    """call 带 id、result 的 id 对不上时按工具名闭合，不能泄漏条目。"""
    clock = _Clock()
    guard = _guard(clock)

    guard.note_frame("chat.tool_call", _tool_call("z1", "task_tool"))
    guard.note_frame(
        "chat.tool_result",
        {"event_type": "chat.tool_result", "tool_call_id": "other-id", "tool_name": "task_tool"},
    )
    assert guard.tool_in_flight is False


def test_tool_result_with_no_identity_closes_single_open_call() -> None:
    """result 既无 id 也无工具名时，唯一未闭合调用可无歧义地闭合。"""
    clock = _Clock()
    guard = _guard(clock)

    guard.note_frame("chat.tool_call", _tool_call("z1", "task_tool"))
    guard.note_frame("chat.tool_result", {"event_type": "chat.tool_result", "tool_call_id": None})
    assert guard.tool_in_flight is False


def test_anonymous_call_closes_on_result_with_id() -> None:
    clock = _Clock()
    guard = _guard(clock)

    guard.note_frame("chat.tool_call", {"event_type": "chat.tool_call", "tool_call": {"name": "bash"}})
    guard.note_frame(
        "chat.tool_result",
        {"event_type": "chat.tool_result", "tool_call_id": "z1", "tool_name": "bash"},
    )
    assert guard.tool_in_flight is False


def test_unmatched_result_does_not_close_a_sibling() -> None:
    """并行批里无法配对的结果帧不能误关另一个仍在跑的调用。"""
    clock = _Clock()
    guard = _guard(clock)

    guard.note_frame("chat.tool_call", _tool_call("z1", "task_tool"))
    guard.note_frame("chat.tool_call", _tool_call("z2", "bash"))
    guard.note_frame(
        "chat.tool_result",
        {"event_type": "chat.tool_result", "tool_call_id": "unknown", "tool_name": "unknown"},
    )
    assert guard.open_tool_count == 2


def test_foreign_hitl_frame_opens_parent_wait() -> None:
    """子流弹出人工问询时父回合同样在等人，不能继续武装看门狗。"""
    clock = _Clock()
    guard = _guard(clock)

    guard.note_frame("chat.tool_call", _tool_call("c-task", "task_tool"))
    guard.note_frame(
        "chat.ask_user_question",
        {"event_type": "chat.ask_user_question"},
        foreign=True,
    )
    assert guard.stall_armed(enabled=True) is False
    # 外来的非 HITL 帧不得翻掉这个等待状态。
    guard.note_frame("chat.delta", {"event_type": "chat.delta"}, foreign=True)
    assert guard.stall_armed(enabled=True) is False


def test_hitl_wait_disarms_until_next_parent_frame() -> None:
    clock = _Clock()
    guard = _guard(clock)

    guard.note_frame("chat.ask_user_question", {"event_type": "chat.ask_user_question"})
    assert guard.stall_armed(enabled=True) is False

    guard.note_frame("chat.tool_result", {"event_type": "chat.tool_result", "tool_call_id": "c-ask"})
    assert guard.stall_armed(enabled=True) is True


def test_mirrored_child_frames_refresh_without_touching_parent_tools() -> None:
    clock = _Clock()
    guard = _guard(clock)

    guard.note_frame(
        "chat.tool_call",
        {"event_type": "chat.tool_call", "tool_call": {"tool_call_id": "c-child", "name": "bash"}},
        foreign=True,
    )
    assert guard.tool_in_flight is False

    clock.now += 300.0
    guard.note_frame("chat.delta", {"event_type": "chat.delta", "content": "x"}, foreign=True)
    assert guard.elapsed() == pytest.approx(0.0)


def test_mirrored_child_frame_does_not_clear_parent_hitl() -> None:
    clock = _Clock()
    guard = _guard(clock)

    guard.note_frame("chat.ask_user_question", {"event_type": "chat.ask_user_question"})
    guard.note_frame("chat.delta", {"event_type": "chat.delta"}, foreign=True)
    assert guard.stall_armed(enabled=True) is False


def test_anonymous_tool_calls_pair_with_anonymous_results() -> None:
    clock = _Clock()
    guard = _guard(clock)

    guard.note_frame("chat.tool_call", {"event_type": "chat.tool_call", "tool_call": {"name": "bash"}})
    assert guard.tool_in_flight is True
    guard.note_frame("chat.tool_result", {"event_type": "chat.tool_result"})
    assert guard.tool_in_flight is False


def test_host_suspend_rebases_turn_clock() -> None:
    """宿主休眠：墙钟走了 8 小时，进程 CPU 时间没动，不计入回合计时。"""
    wall, cpu = _Clock(), _Clock()
    guard = _guard(wall, cpu_clock=cpu)
    guard.note_frame("chat.delta", {"event_type": "chat.delta"})
    guard.note_idle_tick()

    wall.now += 8 * 3600.0
    assert guard.note_idle_tick() is True
    assert guard.elapsed() == pytest.approx(0.0)

    # 唤醒后进程在运行却一直没有帧：墙钟逐拍推进，照常累计，到点仍判 stall。
    for _ in range(3005):
        wall.now += 0.2
        cpu.now += 0.1
        assert guard.note_idle_tick() is False
    assert guard.elapsed() == pytest.approx(601.0)


def test_awake_silence_is_not_host_suspend() -> None:
    """等网络等锁的静默不耗 CPU，但墙钟逐拍推进，不能被当成休眠。"""
    wall, cpu = _Clock(), _Clock()
    guard = _guard(wall, cpu_clock=cpu)
    guard.note_idle_tick()
    for _ in range(3000):
        wall.now += 0.2
        guard.note_idle_tick()
    assert guard.elapsed() == pytest.approx(600.0)


def test_cpu_busy_block_is_not_host_suspend() -> None:
    """事件循环被 CPU 密集工作占住：墙钟与 CPU 时间同步增长，不重置计时。"""
    wall, cpu = _Clock(), _Clock()
    guard = _guard(wall, cpu_clock=cpu)
    guard.note_idle_tick()

    wall.now += 600.0
    cpu.now += 599.9
    assert guard.note_idle_tick() is False
    assert guard.elapsed() == pytest.approx(600.0)


def test_frame_resets_idle_tick_baseline() -> None:
    """帧之后紧接着休眠仍能识别；唤醒后的帧把基线带到现在，不重复报同一段休眠。"""
    wall, cpu = _Clock(), _Clock()
    guard = _guard(wall, cpu_clock=cpu)
    guard.note_frame("chat.delta", {"event_type": "chat.delta"})

    wall.now += 3600.0
    assert guard.note_idle_tick() is True
    assert guard.elapsed() == pytest.approx(0.0)

    guard.note_frame("chat.delta", {"event_type": "chat.delta"})
    assert guard.note_idle_tick() is False


def test_suspend_log_reports_sleep_not_time_since_last_frame(caplog) -> None:
    """最后一帧之后先醒着静默 100s、再休眠 1158s：日志只报休眠时长。"""
    wall, cpu = _Clock(), _Clock()
    guard = _guard(wall, cpu_clock=cpu)
    guard.note_idle_tick()

    wall.now += 100.0
    cpu.now += 10.0
    guard.note_idle_tick()

    wall.now += 1158.0
    with caplog.at_level(logging.INFO, logger=guard_module.__name__):
        assert guard.note_idle_tick() is True
    assert "host suspended for ~1158s" in caplog.text


class _ScriptedStream:
    def __init__(self, script: List[tuple[float, AgentResponseChunk]]) -> None:
        self._script = list(script)

    def __aiter__(self) -> "_ScriptedStream":
        return self

    async def __anext__(self) -> AgentResponseChunk:
        if not self._script:
            raise StopAsyncIteration
        delay, chunk = self._script.pop(0)
        if delay:
            await asyncio.sleep(delay)
        return chunk


class _ScriptedAdapter:
    def __init__(self, script: List[tuple[float, AgentResponseChunk]]) -> None:
        self._script = script

    async def create_instance(self, config: dict[str, Any] | None = None) -> None:
        return None

    async def reload_agent_config(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def process_message_impl(self, *_args: Any, **_kwargs: Any) -> Any:
        return ""

    def process_message_stream_impl(
        self, _request: AgentRequest, _inputs: dict[str, Any]
    ) -> AsyncIterator[AgentResponseChunk]:
        return _ScriptedStream(self._script)

    async def process_interrupt(self, *_args: Any, **_kwargs: Any) -> Any:
        return None

    async def handle_user_answer(self, *_args: Any, **_kwargs: Any) -> Any:
        return None

    async def handle_heartbeat(self, *_args: Any, **_kwargs: Any) -> Any:
        return None


def _chunk(event_type: str, **payload: Any) -> AgentResponseChunk:
    return AgentResponseChunk(
        request_id="req-stall",
        channel_id="acp",
        payload={"event_type": event_type, **payload},
        is_complete=False,
    )


def _patch_facade(
    monkeypatch: pytest.MonkeyPatch,
    facade: JiuWenSwarm,
    adapter: _ScriptedAdapter,
    stall_timeout: float,
    delegation_timeout: float = 7200.0,
    long_tool_timeout: float | None = None,
    tool_timeout: float | None = None,
) -> None:
    monkeypatch.setattr(facade, "_adapter", adapter)
    monkeypatch.setattr(facade, "_sdk_name", "harness")
    monkeypatch.setattr(interface_module, "append_history_record", lambda **_kw: None)
    policy: dict[str, Any] = {
        "enabled": True,
        "timeout_seconds": stall_timeout,
        "tool_timeout_seconds": tool_timeout if tool_timeout is not None else stall_timeout,
        "delegation_timeout_seconds": delegation_timeout,
    }
    if long_tool_timeout is not None:
        policy["long_tool_timeout_seconds"] = long_tool_timeout
    monkeypatch.setattr(
        interface_module,
        "get_config",
        lambda: {
            "preferred_language": "zh",
            "execution_guard": {"turn_stall": policy},
        },
    )
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _cfg: "off")
    monkeypatch.setattr(interface_module, "build_user_prompt", lambda q, **_kw: q)


async def _run(facade: JiuWenSwarm) -> List[AgentResponseChunk]:
    request = AgentRequest(
        request_id="req-stall",
        channel_id="acp",
        session_id="acp_stall_sess",
        params={"query": "写一部长篇小说", "mode": "agent.plan"},
    )
    return [chunk async for chunk in facade.process_message_stream(request)]


def _stalled_errors(chunks: List[AgentResponseChunk]) -> List[AgentResponseChunk]:
    return [
        chunk for chunk in chunks
        if isinstance(chunk.payload, dict)
        and chunk.payload.get("event_type") == "chat.error"
        and chunk.payload.get("error_type") == "TurnStalled"
        and chunk.payload.get("code") == "turn_stalled"
    ]


@pytest.mark.asyncio
async def test_delegation_silence_does_not_trip_turn_stall(monkeypatch: pytest.MonkeyPatch) -> None:
    """#8395: task_tool open + fast todo result must not cancel a working turn."""
    facade = JiuWenSwarm()
    script = [
        (0.0, _chunk("chat.tool_call", tool_call={"tool_call_id": "c-task", "name": "task_tool"})),
        (0.0, _chunk("chat.tool_call", tool_call={"tool_call_id": "c-todo", "name": "todo"})),
        (0.02, _chunk("chat.tool_result", tool_call_id="c-todo")),
        (0.6, _chunk("chat.final", content="done")),
    ]
    _patch_facade(monkeypatch, facade, _ScriptedAdapter(script), stall_timeout=0.2)

    chunks = await _run(facade)

    assert _stalled_errors(chunks) == []
    assert any(
        isinstance(chunk.payload, dict) and chunk.payload.get("event_type") == "chat.final"
        for chunk in chunks
    )


@pytest.mark.asyncio
async def test_delegation_silence_trips_bounded_stall(monkeypatch: pytest.MonkeyPatch) -> None:
    """委派期间必须有界：结果帧丢了也要收成一次可诊断的 TurnStalled。"""
    facade = JiuWenSwarm()
    script = [
        (0.0, _chunk("chat.tool_call", tool_call={"tool_call_id": "c-task", "name": "task_tool"})),
        (1.2, _chunk("chat.final", content="done")),
    ]
    _patch_facade(
        monkeypatch,
        facade,
        _ScriptedAdapter(script),
        stall_timeout=0.2,
        delegation_timeout=0.2,
    )

    chunks = await _run(facade)

    assert len(_stalled_errors(chunks)) == 1


@pytest.mark.asyncio
async def test_non_delegation_tool_still_trips_turn_stall(monkeypatch: pytest.MonkeyPatch) -> None:
    """The watchdog still closes a turn whose own tool call went silent."""
    facade = JiuWenSwarm()
    script = [
        (0.0, _chunk("chat.tool_call", tool_call={"tool_call_id": "c-edit", "name": "edit_file"})),
        (1.2, _chunk("chat.final", content="done")),
    ]
    _patch_facade(monkeypatch, facade, _ScriptedAdapter(script), stall_timeout=0.2)

    chunks = await _run(facade)

    assert len(_stalled_errors(chunks)) == 1


@pytest.mark.asyncio
async def test_deepresearch_tier_overrides_tool_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """DeepResearch 在飞:静默阈值(long_tool)盖过普通工具阈值。

    问题单 2026-12-25:整条 workflow 在一次 deepresearch_execute 内,健康完整版
    研究实测 17~29 分钟且进度帧经 gateway 直推、不进本队列——旧逻辑按 1800s
    工具阈值在第 3 次尝试收尾阶段误杀。本测试证明 deepresearch 层级生效:
    tool_timeout=0.3 会被普通工具触发,而 deepresearch 用 long_tool=2.0 不触发。
    """
    facade = JiuWenSwarm()
    script = [
        (0.0, _chunk("chat.tool_call", tool_call={"tool_call_id": "c-dr", "name": "deepresearch_execute"})),
        (1.2, _chunk("chat.final", content="done")),
    ]
    _patch_facade(
        monkeypatch,
        facade,
        _ScriptedAdapter(script),
        stall_timeout=600.0,
        long_tool_timeout=2.0,
        tool_timeout=0.3,
    )

    chunks = await _run(facade)

    assert _stalled_errors(chunks) == []
    assert any(
        isinstance(chunk.payload, dict) and chunk.payload.get("event_type") == "chat.final"
        for chunk in chunks
    )


@pytest.mark.asyncio
async def test_deepresearch_silence_beyond_long_tool_trips_turn_stall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """有界性:真挂起(无任何产物心跳)仍要收成一次可诊断的 TurnStalled。"""
    facade = JiuWenSwarm()
    script = [
        (0.0, _chunk("chat.tool_call", tool_call={"tool_call_id": "c-dr", "name": "deepresearch_execute"})),
        (1.2, _chunk("chat.final", content="done")),
    ]
    _patch_facade(
        monkeypatch,
        facade,
        _ScriptedAdapter(script),
        stall_timeout=600.0,
        long_tool_timeout=0.3,
        tool_timeout=2.0,
    )

    chunks = await _run(facade)

    assert len(_stalled_errors(chunks)) == 1


@pytest.mark.asyncio
async def test_deepresearch_frames_flow_but_no_products_trips_turn_stall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """评审 2026-12-28 核心用例:父流持续有帧(空转 delta,帧间隔 0.02s 远小于
    0.1s 等待超时)但 DeepResearch 无产物心跳超过 long_tool_timeout →
    仍能触发 TurnStalled。

    旧实现 stall 判定只在队列静默超时分支运行——帧流动时该分支永不进入,
    且 elapsed 被空转帧的 note_frame 持续刷新,工具真挂起被父流帧无限续命;
    新实现每次迭代判定、判定只看产物心跳,空转帧不再掩盖工具挂起。
    """
    facade = JiuWenSwarm()
    script = [
        (0.0, _chunk("chat.tool_call", tool_call={"tool_call_id": "c-dr", "name": "deepresearch_execute"})),
    ]
    for _ in range(60):
        script.append((0.02, _chunk("chat.delta", content="x")))
    script.append((0.1, _chunk("chat.final", content="done")))
    _patch_facade(
        monkeypatch,
        facade,
        _ScriptedAdapter(script),
        stall_timeout=600.0,
        long_tool_timeout=0.3,
        tool_timeout=2.0,
    )

    chunks = await _run(facade)

    assert len(_stalled_errors(chunks)) == 1


@pytest.mark.asyncio
async def test_deepresearch_heartbeat_renewal_prevents_turn_stall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """活动窗内有产物心跳:静默被续期,长研究不被误杀。"""
    facade = JiuWenSwarm()
    script = [
        (0.0, _chunk("chat.tool_call", tool_call={"tool_call_id": "c-dr", "name": "deepresearch_execute"})),
        (1.2, _chunk("chat.final", content="done")),
    ]
    _patch_facade(
        monkeypatch,
        facade,
        _ScriptedAdapter(script),
        stall_timeout=600.0,
        long_tool_timeout=0.3,
        tool_timeout=2.0,
    )
    monkeypatch.setattr(guard_module, "last_tool_activity", lambda _call_id: time.monotonic())

    chunks = await _run(facade)

    assert _stalled_errors(chunks) == []
    assert any(
        isinstance(chunk.payload, dict) and chunk.payload.get("event_type") == "chat.final"
        for chunk in chunks
    )


class _WallClock:
    """真实单调时钟 + 可拨动的偏移，facade 端到端用：计时必须随真实时间流逝。"""

    def __init__(self) -> None:
        self.offset = 0.0

    def __call__(self) -> float:
        return time.monotonic() + self.offset


def _patch_facade_with_clocks(
    monkeypatch: pytest.MonkeyPatch,
    facade: JiuWenSwarm,
    adapter: _ScriptedAdapter,
    *,
    stall_timeout: float,
    wall: _WallClock,
) -> None:
    _patch_facade(monkeypatch, facade, adapter, stall_timeout=stall_timeout)
    monkeypatch.setattr(
        interface_module,
        "TurnStallGuard",
        lambda **kwargs: TurnStallGuard(clock=wall, **kwargs),
    )


def _request() -> AgentRequest:
    return AgentRequest(
        request_id="req-stall",
        channel_id="acp",
        session_id="acp_stall_sess",
        params={"query": "写一部长篇小说", "mode": "agent.plan"},
    )


async def _run_across_host_suspend(facade: JiuWenSwarm, wall: _WallClock) -> List[AgentResponseChunk]:
    """读到首帧后把墙钟拨快 1 小时（进程 CPU 时间不动），模拟宿主休眠，再续读同一条流。"""
    stream = facade.process_message_stream(_request())
    chunks: List[AgentResponseChunk] = []
    while True:
        chunk = await anext(stream)
        chunks.append(chunk)
        payload = chunk.payload if isinstance(chunk.payload, dict) else {}
        if payload.get("event_type") == "chat.delta":
            break
    wall.offset += 3600.0
    chunks.extend([chunk async for chunk in stream])
    return chunks


@pytest.mark.asyncio
async def test_host_wake_does_not_trip_turn_stall(monkeypatch: pytest.MonkeyPatch) -> None:
    """休眠超过阈值再唤醒：在途回合不被取消，后续帧照常流出。"""
    facade = JiuWenSwarm()
    wall = _WallClock()
    # 唤醒后 0.2s 来帧，落在重置后的 0.5s 阈值内；不重置则已静默 1 小时。
    script = [
        (0.0, _chunk("chat.delta", content="a")),
        (0.2, _chunk("chat.final", content="done")),
    ]
    _patch_facade_with_clocks(
        monkeypatch, facade, _ScriptedAdapter(script), stall_timeout=0.5, wall=wall
    )

    chunks = await _run_across_host_suspend(facade, wall)

    assert _stalled_errors(chunks) == []
    assert any(
        isinstance(chunk.payload, dict) and chunk.payload.get("event_type") == "chat.final"
        for chunk in chunks
    )


@pytest.mark.asyncio
async def test_host_wake_then_real_stall_still_trips(monkeypatch: pytest.MonkeyPatch) -> None:
    """唤醒只豁免休眠时长；唤醒后生产者真的无进展，到点仍收成 TurnStalled。"""
    facade = JiuWenSwarm()
    wall = _WallClock()
    script = [
        (0.0, _chunk("chat.delta", content="a")),
        (1.2, _chunk("chat.final", content="done")),
    ]
    _patch_facade_with_clocks(
        monkeypatch, facade, _ScriptedAdapter(script), stall_timeout=0.5, wall=wall
    )

    chunks = await _run_across_host_suspend(facade, wall)

    assert len(_stalled_errors(chunks)) == 1


@pytest.mark.parametrize("frame_on_wake", [True, False])
def test_deepresearch_silence_after_suspend(frame_on_wake: bool) -> None:
    clock = _Clock()
    guard = _guard(clock, long_tool=30.0)
    guard.note_frame("chat.tool_call", _tool_call("c-dr", "deepresearch_execute"))
    clock.now = 5.0
    tool_activity.note_tool_activity("c-dr", clock=clock)
    clock.now += 3600.0
    if frame_on_wake:
        guard.note_frame("chat.delta", {})
    else:
        assert guard.note_idle_tick()
    assert guard.stall_judgment_elapsed(activity_window=10.0) == 0.0
    for _ in range(31):
        clock.now += 1.0
        guard.note_frame("chat.delta", {})
    assert guard.stall_judgment_elapsed(activity_window=10.0) == 31.0
    tool_activity.note_tool_activity("c-dr", clock=clock)
    assert guard.stall_judgment_elapsed(activity_window=10.0) == 0.0

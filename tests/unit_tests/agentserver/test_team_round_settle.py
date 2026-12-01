"""回归测试：零任务团队问答轮的收尾补判。

修复前：team.completed 门禁要求任务行存在（is_team_completed 条件①），
消息制委派/纯问答团从不建任务行；而 seen_team_events 又被回合开始的成员
状态帧置位 → chat.final 的 processing_status 收尾被抑制 → 零任务轮没有任何
终态帧，长寿命流永挂，前端永久「正在思考」。

修复后：leader chat.final 到达且 should_finish_round 为 False 时，按 settle
三件套补判（零在途成员 + 零非终态任务 + 零未读消息）——落定即照常发
processing_status 终态；读数不可得一律按「未落定」退化（不补终态）。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from openjiuwen.agent_teams.schema.team import TeamRole

from jiuwenswarm.server.runtime.agent_adapter import team_helpers, team_stall_watchdog


# ------------------------------------------------------------------
# _team_round_settled 单元测试
# ------------------------------------------------------------------


def _patch_progress(monkeypatch: pytest.MonkeyPatch, value):
    async def _progress(_cid, _sid):
        return value

    # _team_round_settled 在函数体内惰性 import team_progress_snapshot
    monkeypatch.setattr(team_stall_watchdog, "team_progress_snapshot", _progress)


def test_read_progress_returns_four_tuple_with_member_count() -> None:
    """形状契约：_read_progress 返回 (in_flight, pending, recent, member_count)。

    看门狗/DB 对照的 fake 曾出现 3 元/4 元混用（PM-103 检视）；生产形状以
    本用例为准，调用方用 *extra 兼容旧 3 元 fake。
    """
    snapshot = {
        "members": [
            {"status": "ready", "execution_status": "idle"},
            {"status": "busy", "execution_status": "running"},
        ],
        "tasks": [],
    }
    assert team_stall_watchdog._read_progress(snapshot) == (1, 0, False, 2)


def _patch_unread(monkeypatch: pytest.MonkeyPatch, value):
    async def _unread(_cid, _sid):
        return value

    monkeypatch.setattr(team_helpers, "_team_has_unread_messages", _unread)


def _patch_leader_in_flight(monkeypatch: pytest.MonkeyPatch, value):
    """leader 成员行执行态点查。

    与 team_progress_snapshot 同为函数体内惰性 import，打模块属性即可。
    """

    async def _leader(_cid, _sid):
        return value

    monkeypatch.setattr(team_stall_watchdog, "team_leader_in_flight", _leader)


@pytest.mark.asyncio
async def test_settled_when_no_inflight_no_pending_no_unread(monkeypatch) -> None:
    """零在途 + 零非终态任务 + leader 空闲 + 零未读 → 落定。"""
    _patch_progress(monkeypatch, (0, 0, False))
    _patch_leader_in_flight(monkeypatch, False)
    _patch_unread(monkeypatch, False)
    assert await team_helpers._team_round_settled("desktop", "s1") is True


@pytest.mark.asyncio
async def test_not_settled_when_member_in_flight(monkeypatch) -> None:
    """成员在途（leader 先答、成员后报的回合）→ 未落定，不补终态。"""
    _patch_progress(monkeypatch, (1, 0, False))
    _patch_leader_in_flight(monkeypatch, False)
    _patch_unread(monkeypatch, False)
    assert await team_helpers._team_round_settled("desktop", "s1") is False


@pytest.mark.asyncio
async def test_not_settled_when_tasks_pending(monkeypatch) -> None:
    """有非终态任务 → 未落定（走 team.completed 旧路径）。"""
    _patch_progress(monkeypatch, (0, 2, False))
    _patch_leader_in_flight(monkeypatch, False)
    _patch_unread(monkeypatch, False)
    assert await team_helpers._team_round_settled("desktop", "s1") is False


@pytest.mark.asyncio
async def test_not_settled_when_leader_in_flight(monkeypatch) -> None:
    """leader 在途（排空轮/追问轮）→ 未落定——两份快照都剔除 leader，
    没有第四读数时此形态被判落定、终态抢跑（PM-64 主症）。"""
    _patch_progress(monkeypatch, (0, 0, False))
    _patch_leader_in_flight(monkeypatch, True)
    _patch_unread(monkeypatch, False)
    assert await team_helpers._team_round_settled("desktop", "s1") is False


@pytest.mark.asyncio
async def test_unknown_when_leader_reading_unavailable(monkeypatch) -> None:
    """leader 读数不可得 → 返回 None（未知）：续窗重试而非抢跑。"""
    _patch_progress(monkeypatch, (0, 0, False))
    _patch_leader_in_flight(monkeypatch, None)
    _patch_unread(monkeypatch, False)
    assert await team_helpers._team_round_settled("desktop", "s1") is None


@pytest.mark.asyncio
async def test_not_settled_when_unread_messages(monkeypatch) -> None:
    """有未读消息（成员回报未消化）→ 未落定。"""
    _patch_progress(monkeypatch, (0, 0, False))
    _patch_leader_in_flight(monkeypatch, False)
    _patch_unread(monkeypatch, True)
    assert await team_helpers._team_round_settled("desktop", "s1") is False


@pytest.mark.asyncio
async def test_unknown_when_progress_unavailable(monkeypatch) -> None:
    """快照不可得 → 返回 None（未知）：调用方续窗重试而非一次性放弃。"""
    _patch_progress(monkeypatch, None)
    _patch_leader_in_flight(monkeypatch, False)
    _patch_unread(monkeypatch, False)
    assert await team_helpers._team_round_settled("desktop", "s1") is None


@pytest.mark.asyncio
async def test_unknown_when_unread_unavailable(monkeypatch) -> None:
    """未读消息读数不可得 → 返回 None（未知）：调用方续窗重试。"""
    _patch_progress(monkeypatch, (0, 0, False))
    _patch_leader_in_flight(monkeypatch, False)
    _patch_unread(monkeypatch, None)
    assert await team_helpers._team_round_settled("desktop", "s1") is None


# ------------------------------------------------------------------
# chat.final 分支集成测试（复用 test_team_helpers 的最小 fake 风格）
# ------------------------------------------------------------------


class _SettleRecordingManager:
    """最小 TeamManager fake：记录广播 + seen_team_events 三件套。"""

    def __init__(self) -> None:
        self.events: list[dict] = []
        self._seen: dict[str, bool] = {}
        self._terminal: dict[str, bool] = {}
        self._degraded_sessions: dict[str, str] = {}
        self._user_turn_epochs: dict[str, int] = {}

    def bump_user_turn_epoch(self, session_id: str) -> int:
        epoch = self._user_turn_epochs.get(session_id, 0) + 1
        self._user_turn_epochs[session_id] = epoch
        return epoch

    def user_turn_epoch(self, session_id: str) -> int:
        return self._user_turn_epochs.get(session_id, 0)

    def mark_session_degraded(self, session_id: str, detail: str = "") -> None:
        self._degraded_sessions[session_id] = detail

    def has_session_degraded(self, session_id: str) -> bool:
        return session_id in self._degraded_sessions

    def session_degraded_detail(self, session_id: str) -> str | None:
        return self._degraded_sessions.get(session_id)

    def clear_session_degraded(self, session_id: str) -> None:
        self._degraded_sessions.pop(session_id, None)

    def broadcast_event(self, session_id: str, event: dict) -> None:
        self.events.append(event)

    @staticmethod
    def get_monitor_handler(session_id: str):
        return None

    @staticmethod
    def clear_pending_runtime(session_id: str) -> None:
        pass

    @staticmethod
    def clear_active_runtime(session_id: str) -> None:
        pass

    @staticmethod
    def resolve_team_agent(session_id: str):
        return None

    @staticmethod
    def pop_stream_task(session_id: str):
        return None

    @staticmethod
    def has_stream_task(session_id: str) -> bool:
        # 直接驱动 _consume_stream_with_query 时流任务视为在册（与生产一致：
        # finally 阶段的 settle 补发以此为准）
        return True

    @staticmethod
    def has_waiters(session_id: str) -> bool:
        return False

    @staticmethod
    def get_waiters(session_id: str) -> list:
        return []

    def mark_seen_team_events(self, session_id: str) -> None:
        self._seen[session_id] = True

    def has_seen_team_events(self, session_id: str) -> bool:
        return self._seen.get(session_id, False)

    def reset_seen_team_events(self, session_id: str) -> None:
        self._seen.pop(session_id, None)

    @staticmethod
    def is_workflow_completed(session_id: str) -> bool:
        return False

    @staticmethod
    def reset_workflow_completed(session_id: str) -> None:
        pass

    def mark_stream_round_terminal(self, session_id: str) -> None:
        self._terminal[session_id] = True

    def clear_stream_round_terminal(self, session_id: str) -> None:
        self._terminal.pop(session_id, None)

    def is_stream_round_terminal(self, session_id: str) -> bool:
        return self._terminal.get(session_id, False) is True


async def _run_final_round(monkeypatch: pytest.MonkeyPatch, settled: bool) -> list[dict]:
    """跑一轮「成员状态帧 + leader 正文」的迷你流，返回广播事件序列。"""
    manager = _SettleRecordingManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: manager)

    async def _settled(_cid, _sid):
        return settled

    monkeypatch.setattr(team_helpers, "_team_round_settled", _settled)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "team.member":
            return {
                "event_type": "team.member",
                "event": {"type": "team.member.status_changed", "member_id": "m1"},
            }
        if ctype == "answer":
            return {"event_type": "chat.final", "content": chunk.payload}
        return None  # task_completion 被 parse 丢弃（生产行为）

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        # 回合开始的成员状态帧（置位 seen_team_events）
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        yield SimpleNamespace(
            type="controller_output",
            payload=SimpleNamespace(
                type="task_completion",
                data=[SimpleNamespace(data={"output": "正文", "result_type": "answer"})],
            ),
            role=None,
        )

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    await team_helpers._consume_stream_with_query(
        "web", "sess-settle", SimpleNamespace(team_name="spec-team"), "问", round_id=1,
    )
    return manager.events


@pytest.mark.asyncio
async def test_final_emits_terminal_when_round_settled(monkeypatch) -> None:
    """零任务问答轮：seen_team_events=True 但 settle 三件套全过 → 补发终态。"""
    events = await _run_final_round(monkeypatch, settled=True)
    finals = [e for e in events if e.get("event_type") == "chat.final"]
    assert len(finals) == 1  # 正文照常广播
    terminals = [
        e
        for e in events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert len(terminals) == 1
    assert terminals[0]["is_processing"] is False


@pytest.mark.asyncio
async def test_final_forced_terminal_with_error_when_not_settled_at_stream_end(monkeypatch) -> None:
    """团队未落定（成员在途/有未读）→ 轮内不补终态（维持等 team.completed）；
    但流末仍零终态时 finally 强制补带 error 的终态帧（design/team/21 规则 2：
    状态不明不粉饰，防前端永挂）。"""
    events = await _run_final_round(monkeypatch, settled=False)
    finals = [e for e in events if e.get("event_type") == "chat.final"]
    assert len(finals) == 1
    terminals = [
        e
        for e in events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert len(terminals) == 1
    assert terminals[0].get("error")


async def _run_scripted_round(
        monkeypatch: pytest.MonkeyPatch,
        settle_state: dict,
        script: str,
) -> list[dict]:
    """跑一轮可编排流：script=idle（final 后流静默一段）/ churn（final 后又有活动）。"""
    manager = _SettleRecordingManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: manager)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)

    async def _settled(_cid, _sid):
        return settle_state["v"]

    monkeypatch.setattr(team_helpers, "_team_round_settled", _settled)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "team.member":
            return {
                "event_type": "team.member",
                "event": {"type": "team.member.status_changed", "member_id": "m1"},
            }
        if ctype == "answer":
            return {"event_type": "chat.final", "content": chunk.payload}
        if ctype == "tool":
            return {
                "event_type": "chat.tool_call",
                "tool_call": {"name": "bash", "tool_call_id": "c1"},
            }
        return None

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        yield SimpleNamespace(
            type="controller_output",
            payload=SimpleNamespace(
                type="task_completion",
                data=[SimpleNamespace(data={"output": "好的，我来拆解任务", "result_type": "answer"})],
            ),
            role=None,
        )
        if script == "churn":
            # 长流协作：leader 说完继续干活（窗口内有新流帧）
            yield SimpleNamespace(type="tool", payload={}, role=None)
            settle_state["v"] = False  # 复核时三件套已不成立
        else:
            # 静默 idle：窗口静默过去，终态应到点发出
            await asyncio.sleep(0.05)

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    await team_helpers._consume_stream_with_query(
        "web", "sess-quiet", SimpleNamespace(team_name="spec-team"), "问", round_id=1,
    )
    return manager.events


@pytest.mark.asyncio
async def test_settle_terminal_delayed_and_fired_when_idle(monkeypatch) -> None:
    """静默窗内无新活动：终态延迟到点照发（流还开着也能收到）。"""
    events = await _run_scripted_round(monkeypatch, {"v": True}, script="idle")
    terminals = [
        e
        for e in events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert len(terminals) == 1


@pytest.mark.asyncio
async def test_settle_terminal_rearmed_by_new_round_content(monkeypatch) -> None:
    """终态发出后同流来了新回合（排空轮/迟到回报唤醒）→ 新内容帧
    再武装发射层，第二轮 final 的 settle 能再发一次终态——不再被一次性闸
    拦死（修复前此形态 = 前端永久「正在思考」，只能手动中断）。"""
    manager = _SettleRecordingManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: manager)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)

    async def _settled(_cid, _sid):
        return True

    monkeypatch.setattr(team_helpers, "_team_round_settled", _settled)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "team.member":
            return {
                "event_type": "team.member",
                "event": {"type": "team.member.status_changed", "member_id": "m1"},
            }
        if ctype == "answer":
            return {"event_type": "chat.final", "content": chunk.payload}
        if ctype == "tool":
            return {
                "event_type": "chat.tool_call",
                "tool_call": {"name": "bash", "tool_call_id": "c1"},
            }
        return None

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    def _completion(text: str):
        return SimpleNamespace(
            type="controller_output",
            payload=SimpleNamespace(
                type="task_completion",
                data=[SimpleNamespace(data={"output": text, "result_type": "answer"})],
            ),
            role=None,
        )

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        yield _completion("第一轮结论")
        await asyncio.sleep(0.05)  # 静默窗到点 → 第一次终态发出
        # 同流新回合：内容帧触发再武装
        yield SimpleNamespace(type="tool", payload={}, role=None)
        yield _completion("第二轮结论")
        await asyncio.sleep(0.05)  # 第二次终态应能发出（再武装生效）

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    await team_helpers._consume_stream_with_query(
        "web", "sess-rearm", SimpleNamespace(team_name="spec-team"), "问", round_id=1,
    )
    terminals = [
        e for e in manager.events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert len(terminals) == 2
    assert all(not t.get("error") for t in terminals)


@pytest.mark.asyncio
async def test_member_late_frame_does_not_rearm_or_force_error_terminal(monkeypatch) -> None:
    """「leader 先答、成员后报」常态形态：leader final → 干净终态已发出 →
    成员迟到 tool_call（role=TEAMMATE）。成员帧不得再武装发射层——否则
    completion_signals 被清 0 后，流末零终态兜底会对这个已收到
    干净终态的回合再发一条带 error 的终态帧（settle 复核非 True），
    前端「已完成」翻「失败」。"""
    manager = _SettleRecordingManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: manager)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)

    # 首次 settle 窗口 True（干净终态）；此后一律 False——模拟流末时成员
    # 在途/有未读，正是检视场景里 forced terminal 带 error 的条件。
    settle_seq = [True] * 5 + [False] * 10
    state = {"calls": 0}

    async def _settled(_cid, _sid):
        idx = min(state["calls"], len(settle_seq) - 1)
        state["calls"] += 1
        return settle_seq[idx]

    monkeypatch.setattr(team_helpers, "_team_round_settled", _settled)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "team.member":
            return {
                "event_type": "team.member",
                "event": {"type": "team.member.status_changed", "member_id": "m1"},
            }
        if ctype == "answer":
            return {"event_type": "chat.final", "content": chunk.payload}
        if ctype == "tool":
            return {
                "event_type": "chat.tool_call",
                "tool_call": {"name": "bash", "tool_call_id": "c1"},
            }
        return None

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    def _completion(text: str):
        return SimpleNamespace(
            type="controller_output",
            payload=SimpleNamespace(
                type="task_completion",
                data=[SimpleNamespace(data={"output": text, "result_type": "answer"})],
            ),
            role=None,
        )

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        yield _completion("第一轮结论")
        await asyncio.sleep(0.05)  # 静默窗到点 → 干净终态发出
        # 成员迟到产出（leader 先答、成员后报）——不得触发再武装
        yield SimpleNamespace(type="tool", payload={}, role=TeamRole.TEAMMATE)

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    await team_helpers._consume_stream_with_query(
        "web", "sess-member-late", SimpleNamespace(team_name="spec-team"), "问", round_id=1,
    )
    terminals = [
        e for e in manager.events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert len(terminals) == 1
    assert not terminals[0].get("error")


@pytest.mark.asyncio
async def test_settle_terminal_cancelled_by_new_activity(monkeypatch) -> None:
    """长流协作防误杀：final 后窗口内又有流帧（leader 说完继续干活）→ 静默窗
    终态作废（轮内不误收）；流末仍零终态 → finally 强制补带 error 终态
    （design/team/21 规则 2：流尽=本流视角回合已了，复核 False 不粉饰）。"""
    events = await _run_scripted_round(monkeypatch, {"v": True}, script="churn")
    terminals = [
        e
        for e in events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert len(terminals) == 1
    assert terminals[0].get("error")


async def _run_retry_round(monkeypatch: pytest.MonkeyPatch, settle_seq: list, trailing: str) -> list[dict]:
    """settle 读数按序列返回（None=未就绪），final 后带尾随帧。trailing=usage/content。"""
    manager = _SettleRecordingManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: manager)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)
    state = {"calls": 0}

    async def _settled(_cid, _sid):
        idx = min(state["calls"], len(settle_seq) - 1)
        state["calls"] += 1
        return settle_seq[idx]

    monkeypatch.setattr(team_helpers, "_team_round_settled", _settled)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "team.member":
            return {
                "event_type": "team.member",
                "event": {"type": "team.member.status_changed", "member_id": "m1"},
            }
        if ctype == "answer":
            return {"event_type": "chat.final", "content": chunk.payload}
        if ctype == "usage":
            return {"event_type": "chat.usage_metadata"}
        if ctype == "tool":
            return {"event_type": "chat.tool_call", "tool_call": {"name": "bash", "tool_call_id": "c1"}}
        return None

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        yield SimpleNamespace(
            type="controller_output",
            payload=SimpleNamespace(
                type="task_completion",
                data=[SimpleNamespace(data={"output": "正文", "result_type": "answer"})],
            ),
            role=None,
        )
        if trailing == "usage":
            yield SimpleNamespace(type="usage", payload={}, role=None)
        elif trailing == "content":
            yield SimpleNamespace(type="tool", payload={}, role=None)
        await asyncio.sleep(0.08)

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    await team_helpers._consume_stream_with_query(
        "web", "sess-retry", SimpleNamespace(team_name="spec-team"), "问", round_id=1,
    )
    return manager.events


@pytest.mark.asyncio
async def test_settle_terminal_retries_when_readings_not_ready(monkeypatch) -> None:
    """读数未就绪（None）续窗重试：两次 None 后变 True → 终态补发（第三种场景）。"""
    events = await _run_retry_round(monkeypatch, [None, None, True], trailing="usage")
    terminals = [
        e for e in events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert len(terminals) == 1


@pytest.mark.asyncio
async def test_usage_trailing_frame_does_not_cancel_window(monkeypatch) -> None:
    """final 后的 usage 尾随帧不算新活动：静默窗不被误作废，终态照发。"""
    events = await _run_retry_round(monkeypatch, [True], trailing="usage")
    terminals = [
        e for e in events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert len(terminals) == 1


@pytest.mark.asyncio
async def test_unknown_forever_abandons_after_max_attempts(monkeypatch) -> None:
    """读数持续未就绪超过重试上限 → 静默窗放弃；流末零终态 → finally 强制补
    带 error 终态（design/team/21 规则 2：放弃重试≠放弃收尾）。"""
    events = await _run_retry_round(monkeypatch, [None, None, None], trailing="usage")
    terminals = [
        e for e in events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert len(terminals) == 1
    assert terminals[0].get("error")


# ------------------------------------------------------------------
# PM-78：settle False 不再裸赌 team.completed——事件驱动重评 + 定时器有界续窗
# ------------------------------------------------------------------


def _completion_chunk(text: str):
    """leader 轮末 task_completion（被 parse 丢弃，由消费循环合成 chat.final）。"""
    return SimpleNamespace(
        type="controller_output",
        payload=SimpleNamespace(
            type="task_completion",
            data=[SimpleNamespace(data={"output": text, "result_type": "answer"})],
        ),
        role=None,
    )


def _pm78_fake_parse(chunk):
    ctype = getattr(chunk, "type", None)
    if ctype == "team.member":
        return {
            "event_type": "team.member",
            "event": {"type": "team.member.status_changed", "member_id": "m1"},
        }
    if ctype == "tool":
        return {
            "event_type": "chat.tool_call",
            "tool_call": {"name": "bash", "tool_call_id": "c1"},
        }
    return None


@pytest.mark.asyncio
async def test_pm78_false_at_final_closes_via_bounded_recheck(monkeypatch) -> None:
    """PM-78 复现钉：final 当口 settle=False（leader 收尾迁移落库前的毫秒级
    时序窗，11-11 生产实测 20-50ms）→ 修复前裸赌 team.completed，接续轮
    永不收口（只剩流末兜底补带 error 终态）；修复后置事件驱动重评标记+
    静默窗续评，读数转 True 即补干净终态。"""
    manager = _SettleRecordingManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: manager)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)
    monkeypatch.setattr(team_helpers, "_SETTLE_RECHECK_DEBOUNCE_SEC", 0)

    settle_seq = [False] + [True] * 20

    async def _settled(_cid, _sid):
        return settle_seq.pop(0) if len(settle_seq) > 1 else settle_seq[0]

    monkeypatch.setattr(team_helpers, "_team_round_settled", _settled)
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _pm78_fake_parse)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        yield _completion_chunk("本轮结论")
        # PM-78 现场形态：final 广播后 leader/成员状态迁移帧才到达
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        await asyncio.sleep(0.05)

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    await team_helpers._consume_stream_with_query(
        "web", "sess-pm78", SimpleNamespace(team_name="spec-team"), "问", round_id=1,
    )
    terminals = [
        e
        for e in manager.events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert len(terminals) == 1
    assert not terminals[0].get("error")


@pytest.mark.asyncio
async def test_pm78_event_recheck_reschedules_after_voided_window(monkeypatch) -> None:
    """C 路径独有价值：final False 挂的静默窗被新内容帧作废（团队还在干活）
    → 后续团队状态帧触发事件驱动重评，True 且窗口已死时补调度 → 干净终态。
    修复前：窗口作废即再无评估，流末兜底补带 error 终态。"""
    manager = _SettleRecordingManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: manager)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.02)
    monkeypatch.setattr(team_helpers, "_SETTLE_RECHECK_DEBOUNCE_SEC", 0)

    settle_seq = [False] + [True] * 30

    async def _settled(_cid, _sid):
        return settle_seq.pop(0) if len(settle_seq) > 1 else settle_seq[0]

    monkeypatch.setattr(team_helpers, "_team_round_settled", _settled)
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _pm78_fake_parse)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        yield _completion_chunk("本轮结论")
        # final False 挂窗（+0.02s）后立刻来内容帧 → 窗口作废
        yield SimpleNamespace(type="tool", payload={}, role=None)
        await asyncio.sleep(0.05)  # 作废的窗口到点返回（无终态）
        # 团队落定：状态迁移帧触发事件驱动重评 → True → 补调度静默窗
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        await asyncio.sleep(0.06)  # 补调度的窗口到点 → 干净终态

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    await team_helpers._consume_stream_with_query(
        "web", "sess-pm78-void", SimpleNamespace(team_name="spec-team"), "问", round_id=1,
    )
    terminals = [
        e
        for e in manager.events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert len(terminals) == 1
    assert not terminals[0].get("error")


@pytest.mark.asyncio
async def test_pm78_persistent_false_no_forced_clean_terminal(monkeypatch) -> None:
    """持续 False = 确有在途工作：有界续窗耗尽后退回旧行为，不强制补干净
    终态（防误杀成员长模型调用中的合法静默）；流末兜底仍补带 error 终态
    （状态不明不粉饰）。"""
    manager = _SettleRecordingManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: manager)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)
    monkeypatch.setattr(team_helpers, "_SETTLE_FALSE_RECHECK_SEC", 0.01)
    monkeypatch.setattr(team_helpers, "_SETTLE_FALSE_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(team_helpers, "_SETTLE_RECHECK_DEBOUNCE_SEC", 0)

    async def _settled(_cid, _sid):
        return False

    monkeypatch.setattr(team_helpers, "_team_round_settled", _settled)
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _pm78_fake_parse)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        yield _completion_chunk("本轮结论")
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        await asyncio.sleep(0.15)  # 续窗耗尽（0.01 + 3×0.01）

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    await team_helpers._consume_stream_with_query(
        "web", "sess-pm78-false", SimpleNamespace(team_name="spec-team"), "问", round_id=1,
    )
    terminals = [
        e
        for e in manager.events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    # 干净 settle 终态零次（不误杀）；唯一终态来自流末强制兜底且带 error
    assert len(terminals) == 1
    assert terminals[0].get("error")


@pytest.mark.asyncio
async def test_pm78_trailing_recheck_covers_debounced_tail_frame(monkeypatch) -> None:
    """去抖（leading-edge）跳过的帧簇尾帧携带决定性迁移时，
    trailing 补评兜底收口。形态：定时续窗已耗尽 → 帧簇同批到达（首帧
    leading 重评 False，尾帧 0.5s 窗内被去抖跳过）→ 之后零帧——修复前
    永挂（只剩流末兜底带 error 终态）；修复后跳过时调度 trailing，
    去抖窗满后补评 True → 干净终态。"""
    manager = _SettleRecordingManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: manager)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.02)
    monkeypatch.setattr(team_helpers, "_SETTLE_FALSE_RECHECK_SEC", 0.02)
    monkeypatch.setattr(team_helpers, "_SETTLE_FALSE_MAX_ATTEMPTS", 2)
    monkeypatch.setattr(team_helpers, "_SETTLE_RECHECK_DEBOUNCE_SEC", 0.05)

    state = {"settled": False}

    async def _settled(_cid, _sid):
        return True if state["settled"] else False

    monkeypatch.setattr(team_helpers, "_team_round_settled", _settled)
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _pm78_fake_parse)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        yield _completion_chunk("本轮结论")
        await asyncio.sleep(0.15)  # 定时续窗耗尽（0.02+2×0.02）
        # 帧簇同批到达：首帧 leading 重评（仍 False），尾帧落在 0.05s 去抖
        # 窗内被跳过 → 调度 trailing；两帧之间无 await，间隔 ~0
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        state["settled"] = True  # 尾帧之后团队落定，但再无新帧
        await asyncio.sleep(0.2)  # trailing（0.05s）补评 True → 静默窗收口

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    await team_helpers._consume_stream_with_query(
        "web", "sess-pm78-trailing", SimpleNamespace(team_name="spec-team"), "问", round_id=1,
    )
    terminals = [
        e
        for e in manager.events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert len(terminals) == 1
    assert not terminals[0].get("error")


@pytest.mark.asyncio
async def test_pm78_recheck_never_blocks_chunk_consumption(monkeypatch) -> None:
    """事件驱动重评不堵流：重评读数含 DB 点查，锁竞争
    下可阻塞数秒——若内联 await 在帧消费循环里，重评挂起期间后续帧全部滞留
    （旧实现即如此）。修复后 leading 也只调度后台 trailing 位：重评挂在
    后台时，后续状态帧照常广播；闸门放开后重评完成、干净终态收口。"""
    manager = _SettleRecordingManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: manager)
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)
    monkeypatch.setattr(team_helpers, "_SETTLE_RECHECK_DEBOUNCE_SEC", 0)

    gate = asyncio.Event()
    state = {"calls": 0}
    evidence = {"delivered_while_recheck_hung": False}

    async def _release_gate_after(seconds: float) -> None:
        await asyncio.sleep(seconds)
        gate.set()

    async def _settled(_cid, _sid):
        state["calls"] += 1
        if state["calls"] == 1:
            return False  # final 当口 False → 置重评标记
        await gate.wait()  # 重评挂起（模拟 DB 锁竞争）直到测试放行
        return True

    monkeypatch.setattr(team_helpers, "_team_round_settled", _settled)
    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _pm78_fake_parse)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        yield _completion_chunk("本轮结论")
        # 第一帧触发重评（挂起）；第二帧是证据帧——若重评内联堵循环，
        # 它在重评挂起期间永远不会被广播
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        await gate.wait()  # 流保持打开直到闸门放行（防流末兜底抢跑）
        await asyncio.sleep(0.1)  # 重评 True → 静默窗到点收口

    def _count_member_events(mgr) -> int:
        return sum(1 for e in mgr.events if e.get("event_type") == "team.member")

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    # 闸门 5s 定时放行兜底；证据判定严格以「闸门未开」为界（证据窗不能用
    # 固定时长对齐放行点——sleep 粒度误差会让两窗口重叠，旧实现因此假绿）。
    # 证据到手即提前放行收尾；旧实现下证据帧在闸门开启前永不广播，轮询到
    # 闸门开启退出，断言干净失败。
    releaser = asyncio.create_task(_release_gate_after(5.0))
    consume_task = asyncio.create_task(
        team_helpers._consume_stream_with_query(
            "web", "sess-pm78-noblock", SimpleNamespace(team_name="spec-team"), "问", round_id=1,
        )
    )
    try:
        for _ in range(1200):
            if gate.is_set():
                break
            if state["calls"] >= 2 and _count_member_events(manager) >= 3:
                evidence["delivered_while_recheck_hung"] = True
                break
            await asyncio.sleep(0.005)
        gate.set()  # 证据到手（或兜底定时已到）即放行收尾
        await consume_task
    finally:
        gate.set()
        await releaser
    # 证据帧在重评挂起期间已被广播（流没被堵）
    assert evidence["delivered_while_recheck_hung"]
    terminals = [
        e
        for e in manager.events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert len(terminals) == 1
    assert not terminals[0].get("error")


@pytest.mark.asyncio
async def test_no_duplicate_terminal_when_team_completed_follows_final(monkeypatch) -> None:
    """final 挂起 settle 静默窗 → team.completed 转换已发终态 →
    流末 finally 兜底不得重复补发（_emit_settle_terminal 入口查 completion_signals）。
    修复前此场景必现 2 条终态帧（第二条无计数）。"""
    manager = _SettleRecordingManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: manager)

    async def _settled(_cid, _sid):
        return True

    monkeypatch.setattr(team_helpers, "_team_round_settled", _settled)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "team.member":
            return {
                "event_type": "team.member",
                "event": {"type": "team.member.status_changed", "member_id": "m1"},
            }
        if ctype == "answer":
            return {"event_type": "chat.final", "content": chunk.payload}
        if ctype == "completed":
            return {"event_type": "team.completed", "member_count": 3, "task_count": 2}
        return None

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        yield SimpleNamespace(
            type="controller_output",
            payload=SimpleNamespace(
                type="task_completion",
                data=[SimpleNamespace(data={"output": "总结", "result_type": "answer"})],
            ),
            role=None,
        )
        yield SimpleNamespace(type="completed", payload={}, role=None)

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    await team_helpers._consume_stream_with_query(
        "web", "sess-dup", SimpleNamespace(team_name="spec-team"), "问", round_id=1,
    )
    terminals = [
        e for e in manager.events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert len(terminals) == 1
    # 唯一终态 = team.completed 转换帧（带计数），settle/finally 均未重复补发
    assert terminals[0].get("member_count") == 3
    assert terminals[0].get("task_count") == 2


@pytest.mark.asyncio
async def test_forced_clean_terminal_when_stream_ends_without_any_terminal(monkeypatch) -> None:
    """流结束仍零终态（无 final、无 team.completed，settle 从未挂窗）
    且复核落定 → finally 强制补干净终态帧（不带 error）。"""
    manager = _SettleRecordingManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: manager)

    async def _settled(_cid, _sid):
        return True

    monkeypatch.setattr(team_helpers, "_team_round_settled", _settled)

    def _fake_parse(chunk):
        if getattr(chunk, "type", None) == "team.member":
            return {
                "event_type": "team.member",
                "event": {"type": "team.member.status_changed", "member_id": "m1"},
            }
        return None

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    await team_helpers._consume_stream_with_query(
        "web", "sess-force", SimpleNamespace(team_name="spec-team"), "问", round_id=1,
    )
    terminals = [
        e for e in manager.events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert len(terminals) == 1
    assert "error" not in terminals[0]


@pytest.mark.asyncio
async def test_no_forced_terminal_when_interaction_pending(monkeypatch) -> None:
    """挂起交互守卫：leader 发出 ask_user_question 后流结束（回合挂起等用户输入）→
    不强制补终态（暂停待恢复，不是终结）。"""
    manager = _SettleRecordingManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: manager)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "team.member":
            return {
                "event_type": "team.member",
                "event": {"type": "team.member.status_changed", "member_id": "m1"},
            }
        if ctype == "ask":
            return {
                "event_type": "chat.ask_user_question",
                "request_id": "ask-1",
                "questions": [{"question": "确认继续吗？"}],
            }
        return None

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        yield SimpleNamespace(type="ask", payload={}, role=TeamRole.LEADER)

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    await team_helpers._consume_stream_with_query(
        "web", "sess-hitl", SimpleNamespace(team_name="spec-team"), "问", round_id=1,
    )
    terminals = [
        e for e in manager.events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert terminals == []


class _PauseInFlightManager(_SettleRecordingManager):
    """pause 进行中的 TeamManager fake。"""

    def is_pause_in_progress(self, session_id: str) -> bool:
        return True


@pytest.mark.asyncio
async def test_no_forced_terminal_when_pause_in_progress(monkeypatch) -> None:
    """pause 守卫：用户主动停止（intent=pause）/判死级联 park 导致的
    流结束 → 不强制补终态（回合挂起待续而非终结；settle 复核在 pause 执行中
    必然非 True，补了必是带 error 的误伤帧，前端「已停止」被翻成「失败」）。"""
    manager = _PauseInFlightManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: manager)

    def _fake_parse(chunk):
        if getattr(chunk, "type", None) == "team.member":
            return {
                "event_type": "team.member",
                "event": {"type": "team.member.status_changed", "member_id": "m1"},
            }
        return None

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    await team_helpers._consume_stream_with_query(
        "web", "sess-pause", SimpleNamespace(team_name="spec-team"), "问", round_id=1,
    )
    terminals = [
        e for e in manager.events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    # pause 守卫（裁决器 STREAM_END 前置闸）：零终态帧
    assert terminals == []
    # 回合挂起待续：不得标记轮次终态（下一条消息按 RESUME_FROM_PAUSE 新流处理）
    assert manager.is_stream_round_terminal("sess-pause") is False
    # team.completed 收尾广播不受影响（cron watcher 收尾依赖）
    assert any(e.get("event_type") == "team.completed" for e in manager.events)


@pytest.mark.asyncio
async def test_no_forced_terminal_when_stream_cancelled(monkeypatch) -> None:
    """取消守卫：流被取消（用户停止/级联收流）→ 不强制补终态。"""
    manager = _SettleRecordingManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: manager)

    def _fake_parse(chunk):
        if getattr(chunk, "type", None) == "team.member":
            return {
                "event_type": "team.member",
                "event": {"type": "team.member.status_changed", "member_id": "m1"},
            }
        return None

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)
        raise asyncio.CancelledError()

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    with pytest.raises(asyncio.CancelledError):
        await team_helpers._consume_stream_with_query(
            "web", "sess-cancel", SimpleNamespace(team_name="spec-team"), "问", round_id=1,
        )
    terminals = [
        e for e in manager.events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert terminals == []


@pytest.mark.asyncio
async def test_forced_terminal_failure_does_not_block_team_completed(monkeypatch) -> None:
    """finally 内补终态自身失败（广播异常）→ 仅记日志不传播：不遮蔽原异常、
    不跳过后续 raw team.completed 广播（cron watcher 收尾依赖）。"""
    manager = _SettleRecordingManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: manager)

    async def _settled(_cid, _sid):
        return True

    monkeypatch.setattr(team_helpers, "_team_round_settled", _settled)

    def _fake_parse(chunk):
        if getattr(chunk, "type", None) == "team.member":
            return {
                "event_type": "team.member",
                "event": {"type": "team.member.status_changed", "member_id": "m1"},
            }
        return None

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        yield SimpleNamespace(type="team.member", payload={}, role=TeamRole.LEADER)

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)

    real_broadcast = team_helpers._broadcast_event

    async def _flaky_broadcast(cid, sid, event):
        # 只在强制终态帧上炸（终态帧特征：processing_status 且 is_complete）
        if event.get("event_type") == "chat.processing_status" and event.get("is_complete") is True:
            raise RuntimeError("waiter queue exploded")
        await real_broadcast(cid, sid, event)

    monkeypatch.setattr(team_helpers, "_broadcast_event", _flaky_broadcast)

    await team_helpers._consume_stream_with_query(
        "web", "sess-flaky", SimpleNamespace(team_name="spec-team"), "问", round_id=1,
    )
    # 补终态失败后：raw team.completed 兜底广播仍须到达
    assert any(e.get("event_type") == "team.completed" for e in manager.events)


from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import (
    TeamNotEstablishedError,
)


@pytest.mark.asyncio
async def test_not_established_propagates_from_db_snapshot(monkeypatch) -> None:
    """live 快照不可得 + DB 对照抛 TeamNotEstablishedError → 原样上抛（不归 None）。

    None 会让调用方续窗重试，而"团队从未建立"
    等到进程退出也不会好，续窗=永不收口。
    """
    _patch_progress(monkeypatch, None)

    async def _db_raise(_cid, _sid):
        raise TeamNotEstablishedError("team_info has no row for team 't'")

    monkeypatch.setattr(team_stall_watchdog, "team_progress_snapshot_db", _db_raise)
    with pytest.raises(TeamNotEstablishedError):
        await team_helpers._team_round_settled("desktop", "s1")


@pytest.mark.asyncio
async def test_not_established_propagates_from_unread_check(monkeypatch) -> None:
    """快照正常但动态消息表不存在（unread 检查抛出）→ 同样原样上抛。"""
    _patch_progress(monkeypatch, (0, 0, False))
    _patch_leader_in_flight(monkeypatch, False)

    async def _unread_raise(_cid, _sid):
        raise TeamNotEstablishedError("no such table: team_message_x")

    monkeypatch.setattr(team_helpers, "_team_has_unread_messages", _unread_raise)
    with pytest.raises(TeamNotEstablishedError):
        await team_helpers._team_round_settled("desktop", "s1")


@pytest.mark.asyncio
async def test_transient_db_failure_still_returns_none(monkeypatch) -> None:
    """瞬态读失败（database is locked 等普通异常）→ 维持 None 续窗语义。"""
    _patch_progress(monkeypatch, None)

    async def _db_locked(_cid, _sid):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(team_stall_watchdog, "team_progress_snapshot_db", _db_locked)
    assert await team_helpers._team_round_settled("desktop", "s1") is None


@pytest.mark.asyncio
async def test_snapshot_db_reraises_not_established_but_swallows_transient(monkeypatch) -> None:
    """team_progress_snapshot_db：TeamNotEstablishedError 穿透，其余异常归 None。"""
    from jiuwenswarm.agents.harness.team.handlers import team_monitor_handler

    class _Mgr:
        @staticmethod
        def get_active_team_name(session_id):
            return "demo-team"

    monkeypatch.setattr(team_stall_watchdog, "get_team_manager", lambda _cid: _Mgr())

    async def _raise_not_established(_sid, _tname):
        raise TeamNotEstablishedError("never built")

    monkeypatch.setattr(
        team_monitor_handler.TeamMonitorHandler,
        "get_team_snapshot_from_db",
        staticmethod(_raise_not_established),
    )
    with pytest.raises(TeamNotEstablishedError):
        await team_stall_watchdog.team_progress_snapshot_db("desktop", "s1")

    async def _raise_locked(_sid, _tname):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(
        team_monitor_handler.TeamMonitorHandler,
        "get_team_snapshot_from_db",
        staticmethod(_raise_locked),
    )
    assert await team_stall_watchdog.team_progress_snapshot_db("desktop", "s1") is None


@pytest.mark.asyncio
async def test_final_emits_error_terminal_and_cascades_when_team_not_established(monkeypatch) -> None:
    """集成：leader final 后 settle 复核撞 TeamNotEstablishedError →
    经静默窗（等降级告警帧的赛跑窗）补带 error 的 PS 终态 + 级联 park 收流。"""
    manager = _SettleRecordingManager()
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: manager)
    # 压缩静默窗（终审修订：不再立即判死，给降级告警帧一个赛跑窗）
    monkeypatch.setattr(team_helpers, "_SETTLE_TERMINAL_QUIET_SEC", 0.01)

    cascaded: list[dict] = []

    def _fake_cascade(channel_id, session_id, round_id, *, source):
        cascaded.append({"session_id": session_id, "source": source})

    monkeypatch.setattr(
        team_helpers, "_cascade_park_runtime_after_terminal", _fake_cascade
    )

    async def _raise_not_established(_cid, _sid):
        raise TeamNotEstablishedError("team_info has no row for team 'spec-team'")

    monkeypatch.setattr(team_helpers, "_team_round_settled", _raise_not_established)

    def _fake_parse(chunk):
        ctype = getattr(chunk, "type", None)
        if ctype == "tool":
            # 建团尝试过（build_team）但失败——判死分支的
            # 到达前提是本轮调过 build_team（纯单干轮不判死）。
            # 刻意用顶层 tool_name 形态（检视第十轮：提取口径须覆盖顶层
            # tool_name 与嵌套 tool_call.name 两种——本例钉顶层，
            # 嵌套形态由 test_team_helpers 的 solo 测试反向覆盖）
            return {
                "event_type": "chat.tool_call",
                "tool_name": "build_team",
                "tool_call": {"tool_call_id": "c1"},
            }
        if ctype == "answer":
            return {"event_type": "chat.final", "content": chunk.payload}
        return None

    monkeypatch.setattr(team_helpers, "parse_stream_chunk", _fake_parse)

    async def _fake_stream(**kwargs):
        # 真实「从未建立」形态：无团队事件帧（成员从未存在，否则按主动解散
        # 干净收口）——只有 build_team 类工具调用（非干净纯文本
        # 轮）+ leader final
        yield SimpleNamespace(type="tool", payload={}, role=TeamRole.LEADER)
        yield SimpleNamespace(type="answer", payload="调查结论：建团失败", role=TeamRole.LEADER)
        # 流保持足够久让静默窗到点
        await asyncio.sleep(0.05)

    monkeypatch.setattr(team_helpers.Runner, "run_agent_team_streaming", _fake_stream)
    await team_helpers._consume_stream_with_query(
        "web", "sess-never-built", SimpleNamespace(team_name="spec-team"), "问", round_id=1,
    )

    terminals = [
        e
        for e in manager.events
        if e.get("event_type") == "chat.processing_status" and e.get("is_complete") is True
    ]
    assert len(terminals) == 1
    assert terminals[0]["is_processing"] is False
    assert "never built" in (terminals[0].get("error") or "") or "no row" in (
            terminals[0].get("error") or ""
    )
    assert cascaded and cascaded[0]["source"] == "settle-team-not-established"


@pytest.mark.asyncio
async def test_forced_terminal_at_stream_end_carries_not_established_reason(monkeypatch) -> None:
    """流末强制补终态撞上团队从未建立：异常不得逃出（finally 路径），
    且 error 带具体原因而非通用不明文案。（裁决器 STREAM_END 口径）"""
    from jiuwenswarm.server.runtime.agent_adapter.round_terminal_arbiter import (
        ProposalSource,
        RoundTerminalArbiter,
    )

    async def _raise():
        raise TeamNotEstablishedError("team_info has no row for team 't'")

    broadcasted: list[dict] = []

    async def _rec(event):
        broadcasted.append(event)

    arbiter = RoundTerminalArbiter(
        session_id="s1",
        round_id=1,
        broadcast=_rec,
        settled_check=_raise,
        has_stream_task=lambda: True,
        is_pause_in_progress=lambda: False,
        mark_round_terminal=lambda: None,
        clear_round_terminal=lambda: None,
    )
    # 本轮试过建团（否则四岔按「纯单干轮」软收口——旧测默认
    # build_attempted=True 同语义）
    arbiter.note_build_attempt()
    await arbiter.propose({"source": ProposalSource.STREAM_END})
    assert len(broadcasted) == 1
    terminal = broadcasted[0]
    assert terminal["is_complete"] is True
    assert terminal["is_processing"] is False
    assert "no row" in terminal["error"]


@pytest.mark.asyncio
async def test_forced_terminal_degraded_zero_content_carries_error(monkeypatch) -> None:
    """流末兜底 + 降级会话 + 零产出：不得补干净终态（空回合记已完成）——
    error 复用降级告警详情（检视意见第四轮）。（裁决器 STREAM_END 口径）"""
    from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import (
        TeamNotEstablishedError,
    )
    from jiuwenswarm.server.runtime.agent_adapter.round_terminal_arbiter import (
        ProposalSource,
        RoundTerminalArbiter,
    )

    async def _raise():
        raise TeamNotEstablishedError("team_info has no row for team 't'")

    broadcasted: list[dict] = []

    async def _rec(event):
        broadcasted.append(event)

    def _build() -> RoundTerminalArbiter:
        return RoundTerminalArbiter(
            session_id="s1",
            round_id=1,
            broadcast=_rec,
            settled_check=_raise,
            has_stream_task=lambda: True,
            is_pause_in_progress=lambda: False,
            mark_round_terminal=lambda: None,
            clear_round_terminal=lambda: None,
            has_session_degraded=lambda: True,
            session_degraded_detail=lambda: "[132001] build_team failed: db locked",
        )

    arbiter = _build()
    await arbiter.propose({"source": ProposalSource.STREAM_END})
    assert len(broadcasted) == 1
    terminal = broadcasted[0]
    assert terminal["is_complete"] is True
    assert "132001" in terminal["error"]

    # 对照：降级会话但有实质产出 → 干净终态（不误伤正常降级轮）
    broadcasted.clear()
    arbiter2 = _build()
    arbiter2.note_leader_output("有内容")
    await arbiter2.propose({"source": ProposalSource.STREAM_END})
    assert len(broadcasted) == 1
    assert "error" not in broadcasted[0]


@pytest.mark.asyncio
async def test_unread_check_reraises_not_established_through_real_impl(monkeypatch) -> None:
    """直接驱动真实 _team_has_unread_messages：no such table 必须穿透外层
    except Exception（regression：内层 raise 经 finally 后会被外层吞回 None）。"""
    from jiuwenswarm.agents.harness.team import config_loader
    from jiuwenswarm.common import config as common_config
    from openjiuwen.agent_teams.spawn import shared_resources

    class _Mgr:
        @staticmethod
        def get_active_team_name(session_id):
            return "demo-team"

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: _Mgr())
    monkeypatch.setattr(
        config_loader, "resolve_team_sqlite_db_path", lambda _cfg: "/tmp/team.db"
    )
    monkeypatch.setattr(common_config, "get_config", lambda: object())

    async def _noop(*_a, **_kw):
        return None

    async def _no_such_table(_team_name):
        raise RuntimeError("(sqlite3.OperationalError) no such table: team_message_x")

    fake_db = SimpleNamespace(
        initialize=_noop,
        create_cur_session_tables=_noop,
        message=SimpleNamespace(has_blocking_unread_messages=_no_such_table),
    )
    monkeypatch.setattr(shared_resources, "get_shared_db", lambda _cfg: fake_db)

    with pytest.raises(TeamNotEstablishedError):
        await team_helpers._team_has_unread_messages("desktop", "s1")


@pytest.mark.asyncio
async def test_unread_check_transient_error_still_none(monkeypatch) -> None:
    """同一通路撞瞬态错误（database is locked）→ 仍归 None。"""
    from jiuwenswarm.agents.harness.team import config_loader
    from jiuwenswarm.common import config as common_config
    from openjiuwen.agent_teams.spawn import shared_resources

    class _Mgr:
        @staticmethod
        def get_active_team_name(session_id):
            return "demo-team"

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: _Mgr())
    monkeypatch.setattr(
        config_loader, "resolve_team_sqlite_db_path", lambda _cfg: "/tmp/team.db"
    )
    monkeypatch.setattr(common_config, "get_config", lambda: object())

    async def _noop(*_a, **_kw):
        return None

    async def _locked(_team_name):
        raise RuntimeError("(sqlite3.OperationalError) database is locked")

    fake_db = SimpleNamespace(
        initialize=_noop,
        create_cur_session_tables=_noop,
        message=SimpleNamespace(has_blocking_unread_messages=_locked),
    )
    monkeypatch.setattr(shared_resources, "get_shared_db", lambda _cfg: fake_db)

    assert await team_helpers._team_has_unread_messages("desktop", "s1") is None


async def _run_unread_check_with_fake_dao(monkeypatch, message_dao):
    """Drive the real _team_has_unread_messages with a fake message DAO."""
    from jiuwenswarm.agents.harness.team import config_loader
    from jiuwenswarm.common import config as common_config
    from openjiuwen.agent_teams.spawn import shared_resources

    class _Mgr:
        @staticmethod
        def get_active_team_name(session_id):
            return "demo-team"

    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _cid: _Mgr())
    monkeypatch.setattr(
        config_loader, "resolve_team_sqlite_db_path", lambda _cfg: "/tmp/team.db"
    )
    monkeypatch.setattr(common_config, "get_config", lambda: object())

    async def _noop(*_a, **_kw):
        return None

    fake_db = SimpleNamespace(
        initialize=_noop,
        create_cur_session_tables=_noop,
        message=message_dao,
    )
    monkeypatch.setattr(shared_resources, "get_shared_db", lambda _cfg: fake_db)
    return await team_helpers._team_has_unread_messages("desktop", "s1")


@pytest.mark.asyncio
async def test_unread_check_prefers_blocking_dao(monkeypatch) -> None:
    """新 DAO 可用时只走 has_blocking_unread_messages，不执行严格版。"""
    calls: list[str] = []

    async def _blocking(_team_name):
        calls.append("blocking")
        return False

    async def _strict(_team_name):
        calls.append("strict")
        return True

    result = await _run_unread_check_with_fake_dao(
        monkeypatch,
        SimpleNamespace(
            has_blocking_unread_messages=_blocking,
            has_unread_messages=_strict,
        ),
    )

    assert result is False
    assert calls == ["blocking"]


@pytest.mark.asyncio
async def test_unread_check_falls_back_to_strict_when_blocking_missing(
        monkeypatch
) -> None:
    """旧 openjiuwen 无新方法时回退严格版，保持旧语义。"""

    async def _strict(_team_name):
        return True

    result = await _run_unread_check_with_fake_dao(
        monkeypatch,
        SimpleNamespace(has_unread_messages=_strict),
    )

    assert result is True


@pytest.mark.asyncio
async def test_unread_check_none_when_no_supported_dao(monkeypatch) -> None:
    """两个方法都不存在时按未知处理，不能伪装成“无未读”。"""
    result = await _run_unread_check_with_fake_dao(
        monkeypatch, SimpleNamespace()
    )

    assert result is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("member_status", "broadcast", "expected_blocking"),
    [
        pytest.param("unstarted", False, False, id="unstarted-direct"),
        pytest.param("unstarted", True, False, id="unstarted-broadcast"),
        pytest.param("stopped", True, False, id="stopped-broadcast"),
        pytest.param("paused", False, True, id="paused-direct"),
        pytest.param("paused", True, True, id="paused-broadcast"),
        pytest.param("error", False, True, id="error-direct"),
        pytest.param("error", True, True, id="error-broadcast"),
        pytest.param("ready", True, True, id="ready-broadcast"),
    ],
)
async def test_blocking_unread_predicate_real_dao(
        member_status: str, broadcast: bool, expected_blocking: bool
) -> None:
    """真实 TeamDatabase：UNSTARTED/STOPPED 不阻塞，PAUSED/ERROR/READY 仍阻塞。

    This guards both the DAO method's existence and its blocking semantics. If
    the installed openjiuwen predates, the test skips with an explicit
    reason; bumping jiuwenswarm's openjiuwen lock makes it run again.
    """
    from openjiuwen.agent_teams.context import reset_session_id, set_session_id
    from openjiuwen.agent_teams.schema.status import MemberMode, MemberStatus
    from openjiuwen.agent_teams.tools.database import (
        DatabaseConfig,
        DatabaseType,
        TeamDatabase,
    )
    from openjiuwen.agent_teams.tools.database.message_dao import MessageDao
    from openjiuwen.core.single_agent import AgentCard

    if not callable(getattr(MessageDao, "has_blocking_unread_messages", None)):
        pytest.skip(
            "installed openjiuwen lacks has_blocking_unread_messages"
        )

    token = set_session_id("settle-real-dao")
    database = TeamDatabase(
        DatabaseConfig(db_type=DatabaseType.SQLITE, connection_string=":memory:")
    )
    try:
        await database.initialize()
        await database.team.create_team(
            team_name="real_team",
            display_name="Real Team",
            leader_member_name="leader1",
        )
        for name, status in (
                ("leader1", MemberStatus.READY.value),
                ("target", member_status),
        ):
            await database.member.create_member(
                member_name=name,
                team_name="real_team",
                display_name=name,
                agent_card=AgentCard().model_dump_json(),
                status=status,
                mode=MemberMode.BUILD_MODE.value,
            )
        await database.message.create_message(
            message_id="m1",
            team_name="real_team",
            from_member_name="leader1",
            content="announce" if broadcast else "hello",
            to_member_name=None if broadcast else "target",
            broadcast=broadcast,
        )

        assert await database.message.has_unread_messages("real_team") is True
        assert (
                await database.message.has_blocking_unread_messages("real_team")
                is expected_blocking
        )
    finally:
        reset_session_id(token)
        await database.close()

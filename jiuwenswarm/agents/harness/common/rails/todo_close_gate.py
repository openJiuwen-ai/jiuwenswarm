# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Callable

from openjiuwen.core.foundation.llm import ToolCall
from openjiuwen.core.session.stream import OutputSchema
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext

from jiuwenswarm.agents.harness.common.rails.task_execution_rail import (
    TODO_CLOSE_NUDGE_ID_PREFIX,
)
from jiuwenswarm.common.utils import logger
from jiuwenswarm.server.runtime.agent_adapter.todo_close_text_hold import (
    TODO_CLOSE_DROP_STREAM_TYPE,
    TODO_CLOSE_HOLD_STREAM_TYPE,
    TODO_CLOSE_RELEASE_STREAM_TYPE,
)

_PENDING_NUDGE_KEY = "_pending_todo_close_nudge"


@dataclass
class _PendingNudge:
    call_id: str | None
    tool_name: str
    feedback: str


def register_todo_close_nudge(ctx: AgentCallbackContext, call: ToolCall, feedback: str) -> None:
    """Share the internally generated call and its feedback between tool callbacks."""
    ctx.extra[_PENDING_NUDGE_KEY] = _PendingNudge(call.id, call.name, feedback)


def todo_close_nudge_feedback(ctx: AgentCallbackContext, *, consume: bool = False) -> str | None:
    pending = ctx.extra.get(_PENDING_NUDGE_KEY)
    call = getattr(ctx.inputs, "tool_call", None)
    if not isinstance(pending, _PendingNudge) or not pending.call_id or call is None:
        return None
    if call.id != pending.call_id or call.name != pending.tool_name:
        return None
    if consume:
        # Tool callbacks can receive a shallow copy of extra. Invalidate the shared record as well.
        pending.call_id = None
        ctx.extra.pop(_PENDING_NUDGE_KEY)
    return pending.feedback


class RoundHoldCoordinator:
    """本轮正文 HOLD 的统一提交点。

    正文缓冲是全局单份、没有 hold id：两个守卫（待办收口、产物交付）同时 HOLD 时，
    后写者会清空前者的缓冲，先到的 RELEASE 又会提前放出对方想丢弃的正文。因此本轮
    每个写了 HOLD 的参与方只向协调器登记意图（DROP / RELEASE），待全部登记后由最后
    一方统一写入：任一方要 DROP 即 DROP，否则 RELEASE。只有一个参与方时，登记即提交，
    行为与无协调器时完全一致。状态放在回合级 extra，随请求重置。
    """

    def __init__(self) -> None:
        self._marks: dict[str, Callable[[str, bool], None]] = {}
        self.intents: dict[str, str] = {}
        self._committed = True

    def hold(self, name: str, mark: Callable[[str, bool], None]) -> None:
        """参与方本轮写 HOLD 成功后登记；上一轮已提交则清空重新开始。"""
        if self._committed:
            self._marks.clear()
            self.intents.clear()
        self._marks[name] = mark
        self._committed = False

    def holds(self, name: str) -> bool:
        return name in self._marks

    def declare(self, name: str, kind: str) -> None:
        self.intents[name] = kind

    @property
    def all_declared(self) -> bool:
        return all(name in self.intents for name in self._marks)

    @property
    def pending(self) -> bool:
        """有参与方 HOLD 且尚未统一提交（含参与方异常退出未登记的情况）。"""
        return bool(self._marks) and not self._committed and not self.all_declared

    @property
    def kind(self) -> str:
        return "drop" if "drop" in self.intents.values() else "release"

    async def commit(self, session: Any) -> None:
        """统一写入 DROP / RELEASE，并把写入结果同步给所有参与方。"""
        kind = self.kind
        stream_type = TODO_CLOSE_DROP_STREAM_TYPE if kind == "drop" else TODO_CLOSE_RELEASE_STREAM_TYPE
        wrote = await TodoCloseGate.write_control(session, stream_type)
        self._committed = True
        for mark in self._marks.values():
            mark(kind, wrote)


_HOLD_COORDINATOR_KEY = "_round_hold_coordinator"


def round_hold_coordinator(ctx: Any) -> RoundHoldCoordinator:
    """取本回合的 HOLD 协调器（两层钩子共用同一份回合级 extra）。"""
    from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import turn_extra

    extra = turn_extra(ctx)
    coordinator = extra.get(_HOLD_COORDINATOR_KEY)
    if not isinstance(coordinator, RoundHoldCoordinator):
        coordinator = RoundHoldCoordinator()
        extra[_HOLD_COORDINATOR_KEY] = coordinator
    return coordinator


class TodoCloseGate:
    def __init__(self, tool_name: str, *, participant: str = "todo") -> None:
        self._tool_name = tool_name
        self._participant = participant
        self.used = False
        self._hold_pending = False
        self._undelivered: str | None = None

    def reset(self) -> None:
        self.used = False
        self._hold_pending = False
        self._undelivered = None

    async def arm(self, session: Any, *, can_nudge: bool, coordinator: RoundHoldCoordinator | None = None) -> None:
        if session is None:
            return
        await self._retry_undelivered(session)
        if self._undelivered or self._hold_pending:
            return
        if self.used or not can_nudge:
            return
        if await self.write_control(session, TODO_CLOSE_HOLD_STREAM_TYPE):
            self._hold_pending = True
            if coordinator is not None:
                coordinator.hold(self._participant, self._mark_delivered)

    def attach(self, response: Any, *, can_nudge: bool, arguments: str = "{}") -> bool:
        if self.used or response is None or not can_nudge:
            return False
        if getattr(response, "tool_calls", None):
            return False
        if str(getattr(response, "finish_reason", "") or "") == "length":
            return False
        if not str(getattr(response, "content", None) or "").strip():
            return False
        response.content = ""
        response.tool_calls = [
            ToolCall(
                id=f"{TODO_CLOSE_NUDGE_ID_PREFIX}{uuid.uuid4().hex[:12]}",
                type="function",
                name=self._tool_name,
                arguments=arguments,
            )
        ]
        self.used = True
        return True

    async def finish(
        self, session: Any, *, dropped: bool, coordinator: RoundHoldCoordinator | None = None
    ) -> None:
        if session is None:
            self._hold_pending = False
            self._undelivered = None
            return
        kind = "drop" if (dropped or self._undelivered == "drop") else "release"
        needed = self._hold_pending or self._undelivered == kind
        if not needed:
            return
        if coordinator is not None and self._hold_pending and coordinator.holds(self._participant):
            # 多守卫同轮 HOLD：只登记意图，由最后登记的一方统一写入。
            coordinator.declare(self._participant, kind)
            if not coordinator.all_declared:
                return
            await coordinator.commit(session)
            return
        wrote = await self.write_control(
            session,
            TODO_CLOSE_DROP_STREAM_TYPE if kind == "drop" else TODO_CLOSE_RELEASE_STREAM_TYPE,
        )
        self._mark_delivered(kind, wrote)

    async def _retry_undelivered(self, session: Any) -> None:
        kind = self._undelivered
        if kind is None and self._hold_pending:
            kind = "release"
        if kind not in ("drop", "release"):
            return
        stream_type = TODO_CLOSE_DROP_STREAM_TYPE if kind == "drop" else TODO_CLOSE_RELEASE_STREAM_TYPE
        if await self.write_control(session, stream_type):
            self._undelivered = None
            self._hold_pending = False
            return
        self._undelivered = kind

    def _mark_delivered(self, kind: str, wrote: bool) -> None:
        if wrote:
            self._hold_pending = False
            self._undelivered = None
            return
        self._undelivered = kind

    @staticmethod
    async def write_control(session: Any, stream_type: str) -> bool:
        try:
            await session.write_stream(
                OutputSchema(type=stream_type, index=0, payload={"result_type": "control"})
            )
        except Exception:  # noqa: BLE001
            logger.warning("[TodoCloseGate] todo close control %s failed", stream_type, exc_info=True)
            return False
        return True


__all__ = [
    "RoundHoldCoordinator",
    "TodoCloseGate",
    "register_todo_close_nudge",
    "round_hold_coordinator",
    "todo_close_nudge_feedback",
]

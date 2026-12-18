# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Flash 待办续接。只在交付守卫也暂存正文时，交由回合协调器统一提交。"""

from __future__ import annotations

import asyncio
import logging
import uuid
from copy import copy

from openjiuwen.core.session.stream import OutputSchema

from jiuwenswarm.agents.harness.common.rails import todo_close_gate
from jiuwenswarm.server.runtime.agent_adapter.todo_close_text_hold import (
    TODO_CLOSE_DROP_STREAM_TYPE,
)

logger = logging.getLogger(__name__)


class FlashCloseGate(todo_close_gate.TodoCloseGate):
    """单独暂存时直接确认丢弃。双守卫暂存时等统一写入成功再替换模型答复。"""

    def __init__(self):
        super().__init__("todo")
        self.streaming = False
        self._coordinator = None
        self._pending_response = None
        self.nudge_id = None
        self._ticket = None
        self._ack = None

    def join_delivery_hold(self, ctx):
        # 当前 dev-stable 尚无交付协调器。等两个 before_model_call 都执行后，
        # 只在同一轮确实有两个 HOLD 时登记，单方路径仍使用带确认的原协议。
        self._coordinator = None
        factory = getattr(todo_close_gate, "round_hold_coordinator", None)
        if factory is None or not self._hold_pending:
            return
        coordinator = factory(ctx)
        if coordinator.pending and coordinator.holds("artifact_delivery"):
            coordinator.hold("todo", self._mark_delivered)
            self._coordinator = coordinator

    async def finish(self, session, *, dropped):
        coordinator = self._coordinator
        self._coordinator = None
        if coordinator is None:
            await super().finish(session, dropped=dropped)
        else:
            await super().finish(session, dropped=dropped, coordinator=coordinator)

    def _mark_delivered(self, kind, wrote):
        super()._mark_delivered(kind, wrote)
        pending, self._pending_response = self._pending_response, None
        if pending is None:
            return
        if not wrote or kind != "drop":
            self.used = False
            self._undelivered = "release"
            return
        response, candidate = pending
        response.content = candidate.content
        response.tool_calls = candidate.tool_calls
        self.nudge_id = candidate.tool_calls[0].id

    @property
    def drop_failed(self):
        return self._undelivered == "release" and self._hold_pending

    @property
    def can_replace_text(self):
        return self._hold_pending and not self._undelivered and not self.used

    def consume_drop(self, ticket, armed):
        if ticket != self._ticket or self._ack is None or self._ack.done():
            return False
        self._ack.set_result(armed)
        return armed

    async def _confirm_drop(self, session):
        if not self.streaming:
            if self._coordinator is not None:
                return True
            await self.finish(session, dropped=True)
            return self._undelivered is None
        self._ticket = uuid.uuid4().hex
        self._ack = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(2):
                for attempt in range(2):
                    try:
                        # 双守卫只探测正文是否仍被扣住，真正的 DROP 由最后声明方写一次。
                        kind = "flash_todo_hold_check" if self._coordinator else TODO_CLOSE_DROP_STREAM_TYPE
                        await session.write_stream(OutputSchema(
                            type=kind, index=0,
                            payload={"result_type": "control", "flash_drop": self._ticket},
                        ))
                        break
                    except Exception:
                        if attempt:
                            raise
                return await self._ack
        except Exception:
            logger.warning("Flash answer drop not confirmed", exc_info=True)
            return False
        finally:
            self._ticket = self._ack = None

    async def commit_nudge(self, session, response, can_nudge):
        if not can_nudge or not self.can_replace_text:
            return False
        candidate = copy(response)
        if not self.attach(candidate, can_nudge=True):
            return False
        # attach builds the call on a copy. Never discard the user's answer on a failed write.
        if not await self._confirm_drop(session):
            self.used = False
            self._undelivered = "release"
            return False
        self._pending_response = (response, candidate)
        if self._coordinator is None:
            self._mark_delivered("drop", True)
        return True

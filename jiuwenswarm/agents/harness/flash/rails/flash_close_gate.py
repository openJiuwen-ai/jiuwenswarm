# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Flash 待办和文件提醒各限一次，共用一份正文暂存。"""

from __future__ import annotations

import asyncio
import logging
import uuid
from copy import copy

from openjiuwen.core.foundation.llm import ToolCall
from openjiuwen.core.session.stream import OutputSchema

from jiuwenswarm.agents.harness.common.rails.task_execution_rail import TODO_CLOSE_NUDGE_ID_PREFIX
from jiuwenswarm.agents.harness.common.rails.todo_close_gate import TodoCloseGate, round_hold_coordinator
from jiuwenswarm.server.runtime.agent_adapter.todo_close_text_hold import (
    TODO_CLOSE_DROP_STREAM_TYPE,
    TODO_CLOSE_HOLD_STREAM_TYPE,
)

logger = logging.getLogger(__name__)
_FILE_NUDGE_PREFIX = f"{TODO_CLOSE_NUDGE_ID_PREFIX}file-"


class FlashCloseGate(TodoCloseGate):
    """默认由 FlashTurnGuardRail 统一收尾，兼容旧版独立交付守卫。"""

    def __init__(self):
        super().__init__("todo")
        self.streaming = False
        self._coordinator = None
        self._pending_response = None
        self.nudge_id = None
        self.file_nudge_used = False
        self._file_pending: tuple[str, str] | None = None
        self._ticket = None
        self._ack = None

    def reset(self):
        super().reset()
        self.file_nudge_used = False
        self._file_pending = None

    async def hold_reply(self, session):
        """Keep the final answer behind the last segment, even after a Todo retry."""
        if session is not None and not self._hold_pending and not self._undelivered:
            self._hold_pending = await self.write_control(session, TODO_CLOSE_HOLD_STREAM_TYPE)

    @property
    def held(self):
        return self._hold_pending and not self._undelivered

    async def commit_file_nudge(self, session, response, prompt: str) -> bool:
        """沿用待办内部控制帧的隐藏规则。丢弃草稿前先占用本请求唯一的文件提醒。"""
        if self.file_nudge_used or not self.held or self._coordinator is not None:
            return False
        call = ToolCall(
            id=f"{_FILE_NUDGE_PREFIX}{uuid.uuid4().hex[:12]}",
            type="function", name=self._tool_name, arguments="{}",
        )
        self.file_nudge_used = True
        if not await self._confirm_drop(session):
            self._undelivered = "release"
            return False
        self._mark_delivered("drop", True)
        self._file_pending = (call.id, prompt)
        response.content = ""
        response.tool_calls = [call]
        return True

    @staticmethod
    def is_file_nudge(call) -> bool:
        return (getattr(call, "name", None) == "todo"
                and str(getattr(call, "id", "")).startswith(_FILE_NUDGE_PREFIX))

    def take_file_nudge(self, call) -> str | None:
        if not self._file_pending or call.id != self._file_pending[0]:
            return None
        _, prompt = self._file_pending
        self._file_pending = None
        return prompt

    def join_delivery_hold(self, ctx):
        """仅兼容单独挂载 FlashArtifactDeliveryRail 的旧组合。

        当前 FlashTurnGuardRail 复用本 gate，交付侧不会登记第二次 HOLD。
        """
        self._coordinator = None
        if not self._hold_pending:
            return
        coordinator = round_hold_coordinator(ctx)
        if coordinator.pending and coordinator.holds("artifact_delivery"):
            coordinator.hold("todo", self._mark_delivered)
            self._coordinator = coordinator

    async def finish(self, session, *, dropped):
        coordinator = self._coordinator
        self._coordinator = None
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

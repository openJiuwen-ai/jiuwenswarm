# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""回合 stall 看门狗的活动状态：父流帧续期 + 未闭合工具调用。

facade 消费者只看到父会话流。工具真正在跑时静默是预期行为：

- 同步委派（``task_tool`` / ``subagent_wait``）阻塞到子代理结束，子代理
  的流默认不镜像回父流（镜像只挂在常驻 subagent runtime 的
  ``CompatibleSubagentControl`` 上，``task_tool`` 走 ``TaskTool.invoke``
  一次性同步委派，不经过它）；
- 子调用有自己的 ``completion_timeout``
  （``subagent_executor/execution_timeout``），结束时父流会收到
  ``chat.tool_result`` 恢复推进。父看门狗比子寿限更早开枪只会误杀。

因此本模块把"工具在执行"记成**未闭合工具调用集合**，而不是最后一帧的
类型：同一并行批里快工具先返回时，仍在跑的长工具不能跟着被清掉，否则
回合阈值会盖回工具阈值。委派类工具在飞期间改用独立的
``delegation_timeout``：它高于子调用常见寿限，既不会抢在子超时前误杀，
又能在结果帧丢失时把无限等待收成一次可诊断的 ``TurnStalled``。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from typing import Any

logger = logging.getLogger(__name__)

# 同步阻塞到子代理结束的工具：静默期间不算 stall，改走 delegation_timeout。
DELEGATION_TOOL_NAMES = frozenset({"task_tool", "subagent_wait"})

_HITL_EVENTS = frozenset({"chat.ask_user_question", "plan.approval_required"})

# tool_result 的 id 可能出现在顶层、嵌套 tool_result，键名也有历史别名；
# 解析口径对齐 deep/stream_source.py 的 _tool_result_lookup。
_TOOL_ID_KEYS = ("tool_call_id", "tool_id", "toolCallId", "id")
_TOOL_NAME_KEYS = ("tool_name", "name")


def _tool_field(payload: Mapping[str, Any], keys: tuple[str, ...]) -> str:
    """Read a field from the frame or its nested ``tool_call`` / ``tool_result``."""
    nested = []
    for key in ("tool_call", "tool_update", "tool_result"):
        value = payload.get(key)
        if isinstance(value, Mapping):
            nested.append(value)
    for source in (payload, *nested):
        for key in keys:
            value = source.get(key)
            if value is not None and value != "":
                return str(value)
    return ""


class TurnStallGuard:
    """父流活动状态：最后一次业务帧时间 + 未闭合工具调用。"""

    def __init__(
        self,
        *,
        stall_timeout: float,
        tool_timeout: float,
        delegation_timeout: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock
        self._stall_timeout = stall_timeout
        self._tool_timeout = tool_timeout
        # 委派在飞时必须有界：结果帧丢失时不能把看门狗永久关掉。
        self._delegation_timeout = (
            delegation_timeout if delegation_timeout and delegation_timeout > 0 else tool_timeout
        )
        self._last_progress_at = clock()
        self.hitl_waiting = False
        self._open_tools: dict[str, str] = {}
        self._anonymous_open: list[str] = []
        self._anonymous_seq = 0

    def elapsed(self) -> float:
        """距最后一帧（任何父流帧，含镜像的子流帧）的秒数。"""
        return self._clock() - self._last_progress_at

    @property
    def open_tool_count(self) -> int:
        return len(self._open_tools)

    @property
    def tool_in_flight(self) -> bool:
        return bool(self._open_tools)

    @property
    def delegation_in_flight(self) -> bool:
        return any(name in DELEGATION_TOOL_NAMES for name in self._open_tools.values())

    def stall_armed(self, *, enabled: bool) -> bool:
        """看门狗是否计时：只有 HITL 等人工输入期间不计时。"""
        return bool(enabled) and not self.hitl_waiting

    def effective_timeout(self) -> float:
        """按在飞内容选阈值：委派 > 普通工具 > 回合静默。"""
        if self.delegation_in_flight:
            return self._delegation_timeout
        if self._open_tools:
            return self._tool_timeout
        return self._stall_timeout

    def note_frame(
        self,
        event_type: str,
        payload: Any = None,
        *,
        foreign: bool = False,
    ) -> None:
        """记一帧父流输出，并维护 HITL / 未闭合工具调用状态。

        镜像帧（``foreign``）同样续期——它证明系统在推进；但不参与父回合
        的工具记账。HITL 是例外：子流弹出人工问询时父回合同样在等人，必须
        置位；其它镜像帧不得翻掉父回合已有的 HITL 等待状态。
        """
        self._last_progress_at = self._clock()
        if not event_type:
            return
        if event_type in _HITL_EVENTS:
            self.hitl_waiting = True
            return
        if foreign:
            return
        self.hitl_waiting = False
        if not isinstance(payload, Mapping):
            return
        if event_type in ("chat.tool_call", "chat.tool_update"):
            # tool_update 也是"工具在执行"：resume 等路径可能只补进度帧，
            # 此时没有 tool_call 可入集合，按 id 幂等补登一条。
            self._open_tool(payload)
        elif event_type == "chat.tool_result":
            self._close_tool(payload)

    def _open_tool(self, payload: Mapping[str, Any]) -> None:
        call_id = _tool_field(payload, _TOOL_ID_KEYS)
        name = _tool_field(payload, _TOOL_NAME_KEYS)
        if call_id:
            # 进度帧可能只带 id 不带工具名：不能把已登记的调用名覆盖成空串，
            # 否则委派会被降级成普通工具阈值。
            if name or call_id not in self._open_tools:
                self._open_tools[call_id] = name
            return
        # 无 id 的调用用占位键，结果帧缺 id 时按开启顺序配对。
        self._anonymous_seq += 1
        anon_id = f"anonymous#{self._anonymous_seq}"
        self._open_tools[anon_id] = name
        self._anonymous_open.append(anon_id)

    def _close_tool(self, payload: Mapping[str, Any]) -> None:
        call_id = _tool_field(payload, _TOOL_ID_KEYS)
        if call_id and self._open_tools.pop(call_id, None) is not None:
            if call_id in self._anonymous_open:
                self._anonymous_open.remove(call_id)
            return
        # id 缺失或与开启帧不一致（顶层/嵌套形状不同、build_tool_result_payload
        # 写出 None 等）：先按工具名配对，再按唯一未闭合调用兜底，绝不静默 no-op。
        name = _tool_field(payload, _TOOL_NAME_KEYS)
        if name:
            matched = next(
                (key for key, value in self._open_tools.items() if value == name),
                "",
            )
            if matched:
                self._close_key(matched)
                return
        if not name and len(self._open_tools) == 1:
            self._close_key(next(iter(self._open_tools)))
            return
        if not call_id and self._anonymous_open:
            self._close_key(self._anonymous_open[0])
            return
        logger.debug(
            "turn stall guard: unmatched tool_result tool_call_id=%r tool_name=%r open=%s",
            call_id,
            name,
            list(self._open_tools),
        )

    def _close_key(self, key: str) -> None:
        self._open_tools.pop(key, None)
        if key in self._anonymous_open:
            self._anonymous_open.remove(key)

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

DeepResearch 是第三类：整条 workflow（大纲 → 并行调研 → 报告交付）跑在
一次工具调用里，进度帧经 gateway 直推、不进父流 ``stream_queue``，帧流
续期感知不到产出——固定 1800s 会把 29 分钟级健康研究在收尾阶段误杀
（问题单 2026-12-25，会话 ``deb58661``）。这类工具改用独立的
``long_tool_timeout`` **静默阈值**，并由工具产物心跳
（``common.tool_activity`` 注册表）续期：窗内有真实产物即视同推进，
真挂起（超过活动窗无任何产物）后从最后一次心跳起算、到点优雅止损。

心跳下传链路经由 DeepResearchExecutionRail → execution ``_call_sdk``
私有通道，仅覆盖业务入口 ``deepresearch_execute``；``deepresearch_stream``
是 @tool 直注册的低层兼容接口、无心跳下传点，保持普通工具总时长语义，
不纳入本层级（评审 2026-12-26：无心跳的工具纳入静默层级后，运维配小的
``long_tool_timeout`` 反而会成为新的提前误杀面）。

宿主休眠不计入回合计时：休眠期间进程冻结，``time.monotonic`` 却照走，唤醒
后"距最后一帧的秒数"会凭空多出整个休眠时长。``note_idle_tick`` 用墙钟与
进程 CPU 时间的差识别这段时间（进程没在跑就不耗 CPU），把计时起点挪到
唤醒时刻；进程真在运行的静默（等网络、等锁）照常累计。

"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from typing import Any

from jiuwenswarm.common.tool_activity import clear_tool_activity, last_tool_activity

logger = logging.getLogger(__name__)

# 同步阻塞到子代理结束的工具：静默期间不算 stall，改走 delegation_timeout。
DELEGATION_TOOL_NAMES = frozenset({"task_tool", "subagent_wait"})

# 旁路推送型长工具：整条 workflow 在一次工具调用内执行，进度帧经 gateway
# 直推、不进 stream_queue；按 long_tool_timeout 静默阈值计时，并由工具产物
# 心跳（common.tool_activity）续期。
# 仅含 deepresearch_execute（业务入口，心跳键经 execution._call_sdk 私有通道
# 下传、rail 侧按帧 id 双写）；deepresearch_stream 是 @tool 直注册的低层兼容
# 接口、无心跳下传点，保持 tool_timeout 总时长语义（评审 2026-12-26）。
DEEP_RESEARCH_TOOL_NAMES = frozenset({"deepresearch_execute"})

_HITL_EVENTS = frozenset({"chat.ask_user_question", "plan.approval_required"})

# tool_result 的 id 可能出现在顶层、嵌套 tool_result，键名也有历史别名；
# 解析口径对齐 deep/stream_source.py 的 _tool_result_lookup。
_TOOL_ID_KEYS = ("tool_call_id", "tool_id", "toolCallId", "id")
_TOOL_NAME_KEYS = ("tool_name", "name")

#: 一拍里墙钟比进程 CPU 时间多出至少这么多秒，判定宿主休眠过。消费者循环
#: 正常每 0.1s 一拍；事件循环被阻塞几十秒同样不是生产者无进展，重置计时
#: 只是把看门狗推迟一个阈值周期。
HOST_SUSPEND_GAP_SECONDS = 30.0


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
        long_tool_timeout: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        cpu_clock: Callable[[], float] = time.process_time,
    ) -> None:
        self._clock = clock
        self._cpu_clock = cpu_clock
        self._idle_tick_wall: float | None = None
        self._idle_tick_cpu = 0.0
        self._stall_timeout = stall_timeout
        self._tool_timeout = tool_timeout
        # 委派在飞时必须有界：结果帧丢失时不能把看门狗永久关掉。
        self._delegation_timeout = (
            delegation_timeout if delegation_timeout and delegation_timeout > 0 else tool_timeout
        )
        # DeepResearch 静默阈值与 delegation 同款有界回退：未配置或非法时
        # 退回 tool_timeout，不会把看门狗永久关掉。
        self._long_tool_timeout = (
            long_tool_timeout if long_tool_timeout and long_tool_timeout > 0 else tool_timeout
        )
        self._last_progress_at = clock()
        self._last_resume_at: float | None = None
        self.hitl_waiting = False
        self._open_tools: dict[str, str] = {}
        self._tool_opened_at: dict[str, float] = {}
        self._anonymous_open: list[str] = []
        self._anonymous_seq = 0

    def elapsed(self) -> float:
        """距最后一帧（任何父流帧，含镜像的子流帧）的秒数。"""
        return self._clock() - self._last_progress_at

    def note_idle_tick(self) -> bool:
        """记一拍消费循环；宿主休眠过的那一拍把计时起点挪到现在。

        返回是否检测到宿主休眠。基线是上一拍或最后一帧的时刻：帧之后紧接着
        休眠同样要能识别，而唤醒后的帧会把基线带到现在，不会把同一段休眠报两次。
        """
        wall = self._clock()
        cpu = self._cpu_clock()
        # 休眠时长取这一拍里墙钟比 CPU 时间多出的部分，不含休眠前醒着的静默。
        suspend_gap = 0.0
        if self._idle_tick_wall is not None:
            suspend_gap = (wall - self._idle_tick_wall) - (cpu - self._idle_tick_cpu)
        suspended = suspend_gap >= HOST_SUSPEND_GAP_SECONDS
        if suspended:
            self._last_resume_at = wall
            self._last_progress_at = wall
            logger.info(
                "turn stall guard: host suspended for ~%.0fs, turn stall clock rebased",
                suspend_gap,
            )
        self._idle_tick_wall = wall
        self._idle_tick_cpu = cpu
        return suspended

    @property
    def open_tool_count(self) -> int:
        return len(self._open_tools)

    @property
    def tool_in_flight(self) -> bool:
        return bool(self._open_tools)

    @property
    def delegation_in_flight(self) -> bool:
        return any(name in DELEGATION_TOOL_NAMES for name in self._open_tools.values())

    @property
    def deepresearch_in_flight(self) -> bool:
        return any(name in DEEP_RESEARCH_TOOL_NAMES for name in self._open_tools.values())

    def stall_armed(self, *, enabled: bool) -> bool:
        """看门狗是否计时：只有 HITL 等人工输入期间不计时。"""
        return bool(enabled) and not self.hitl_waiting

    def effective_timeout(self) -> float:
        """按在飞内容选阈值：委派 > DeepResearch 长任务 > 普通工具 > 回合静默。"""
        if self.delegation_in_flight:
            return self._delegation_timeout
        if self.deepresearch_in_flight:
            return self._long_tool_timeout
        if self._open_tools:
            return self._tool_timeout
        return self._stall_timeout

    def stall_judgment_elapsed(self, *, activity_window: float) -> float:
        """看门狗判定用的静默秒数——每次迭代调用，不依赖队列是否静默。

        - DeepResearch(deepresearch_execute) 在飞：静默按**工具产物心跳**计，
          完全不受父流帧影响——
          * 任一在飞调用的帧键心跳在 activity_window 内 → 返回 0
            （产物新鲜，视同推进）；
          * 心跳过期 → now - 最近一次产物心跳（静默自最后产物起算）；
          * 从未有过产物心跳 → now - 工具开启时刻（登记后零产物）。
          父流帧（chat.processing_status / 镜像帧 / tool_update）一律不参与本
          判定（评审 2026-12-28）：空转帧与工具产物静默必须可区分，否则
          runner 真挂起时会被父流空转帧无限续命。
        - 其他工具/无工具：now - _last_progress_at（帧时间，原语义不变——
          帧本身会刷新 _last_progress_at，帧流动时 elapsed 保持很小，行为等同）。
        """
        if not self.deepresearch_in_flight:
            return self.elapsed()
        now = self._clock()
        fresh = False
        last_product: float | None = None
        opened_at: float | None = None
        for call_id, name in self._open_tools.items():
            if name not in DEEP_RESEARCH_TOOL_NAMES:
                continue
            opened = self._tool_opened_at.get(call_id)
            if opened is not None and (opened_at is None or opened > opened_at):
                opened_at = opened
            value = last_tool_activity(call_id)
            if value is None:
                continue
            if last_product is None or value > last_product:
                last_product = value
            if now - value <= activity_window:
                fresh = True
        if fresh:
            return 0.0
        reference = last_product if last_product is not None else opened_at
        if reference is None:
            return self.elapsed()
        # 唤醒后给在途研究一个静默周期，普通父流帧仍不能替代产物心跳。
        if self._last_resume_at is not None:
            reference = max(reference, self._last_resume_at)
        return max(0.0, now - reference)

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
        # 等待队列期间可能发生休眠，唤醒后先收到帧也要更新研究静默基线。
        self.note_idle_tick()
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
            self._tool_opened_at.setdefault(call_id, self._clock())
            return
        # 无 id 的调用用占位键，结果帧缺 id 时按开启顺序配对。
        self._anonymous_seq += 1
        anon_id = f"anonymous#{self._anonymous_seq}"
        self._open_tools[anon_id] = name
        self._tool_opened_at[anon_id] = self._clock()
        self._anonymous_open.append(anon_id)

    def _close_tool(self, payload: Mapping[str, Any]) -> None:
        call_id = _tool_field(payload, _TOOL_ID_KEYS)
        if call_id and call_id in self._open_tools:
            self._close_key(call_id)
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
        name = self._open_tools.pop(key, None) or ""
        if name in DEEP_RESEARCH_TOOL_NAMES:
            # DeepResearch 终态：清掉心跳，后续 renewal 不再命中。
            clear_tool_activity(key)
        self._tool_opened_at.pop(key, None)
        if key in self._anonymous_open:
            self._anonymous_open.remove(key)

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""压缩作用域模型调用的心跳帧：防 relay stall 看门狗误杀长压缩调用。

背景（E-1227-1447-e1fc / fb_20ccd6b7）：长会话上下文近满时，FullCompactProcessor
经 ``_invoke_via_stream(model.stream(...))`` 生成对话摘要。该调用在 agent-core
上下文压缩作用域内进行，全程只把 chunk 累积成 ``AssistantMessage``，不经
``session.write_stream``——relay 单专家「无业务帧」stall 看门狗（默认 300s，
见 RelayClawAgentService ``OFFICE_CLAW_SINGLE_AGENT_STALL_WATCHDOG_MS``）在
压缩耗时超过窗口时误发 ``chat.interrupt``，用户侧表现为 OA.05000030「响应超时」。

agent-core 的 ``stamp_context_compression_model_kwargs`` 会给压缩作用域内的模型
调用注入 ``request_purpose="compaction"`` 与 ``context_operation_id``（普通调用
不带后者）。本模块注册到 ``LLM_STREAM_OUTPUT`` 回调，仅对带
``context_operation_id`` 的流按间隔经 ``session.write_stream`` 发射一个
``model_heartbeat`` 内部块；adapter 层（interface_deep）把它转成出站帧
``{"event_type": "model.heartbeat"}``：

- relay 看门狗只看「不在 `RELAYCLAW_NON_BUSINESS_EVENT_TYPES` 白名单」→ 心跳帧
  重置看门狗；
- relay transform 对无 ``content`` 的未知事件返回 ``null`` → 不下发前端、不落
  history（出站帧不以 ``chat.`` 开头，jiuwenswarm 侧 ``should_record`` 也不命中）；
- 普通模型调用零开销直通，行为零变化。

session 通道（检视「阻断」意见）：pinned agent-core 的 LLM_STREAM_OUTPUT 回调
kwargs **不含可用的 session 对象**（键可存在但值恒为 None——
``decorator._do_trigger`` 仅合并调用 kwargs + result + ``_extra``，从不注入
session；压缩作用域只额外注入 request_purpose/context_operation_id，由契约
测试 ``test_compaction_heartbeat_contract.py`` 固化）。注入通道因此是
ContextVar：``stream_event_rail.before_invoke/before_model_call``（主任务、
持有 ``ctx.session``）在每轮经 :func:`bind_heartbeat_session` 覆写绑定；压缩
作用域的嵌套 model.stream 回调在同一 asyncio task 内顺序触发
（``framework.trigger`` 非 gather），可稳定读到。session 缺失时每 operation
告警一次，不再静默。

发射失败仅告警，绝不影响模型调用本身；``_on_stream_output`` 恒等返回入参
``result``，不改写模型流的任何数据。
"""

from __future__ import annotations

import logging
import math
import os
import time
from collections import deque
from contextvars import ContextVar
from typing import Any

from openjiuwen.core.runner.callback import LLMCallEvents
from openjiuwen.core.session.stream import OutputSchema

from jiuwenswarm.telemetry.enrichment.callbacks import OUTPUT_PRIORITY

_LOGGER = logging.getLogger(__name__)

NAMESPACE = "jiuwenswarm_compaction_heartbeat"

# write_stream -> interaction_stream 的内部 chunk 类型（runner 侧）。
MODEL_HEARTBEAT_STREAM_TYPE = "model_heartbeat"
# 出站 wire event_type（gateway -> relay）。不得以 "chat." 开头：
# interface.should_record 只记录 chat.*/task.*/context.usage，本帧不落历史。
MODEL_HEARTBEAT_EVENT_TYPE = "model.heartbeat"

ENV_INTERVAL_SECONDS = "JIUWENSWARM_COMPACT_HEARTBEAT_INTERVAL_S"
DEFAULT_INTERVAL_SECONDS = 30.0
# 有界跟踪并发的压缩操作，防长期运行泄漏。
_MAX_TRACKED_OPERATIONS = 256

# session 注入通道：见模块 docstring。ContextVar 按 task context 隔离，
# 并发会话/轮次互不可见；before_invoke/before_model_call 每轮覆写，无需显式清理。
_HEARTBEAT_SESSION: ContextVar[object | None] = ContextVar(
    "compaction_heartbeat_session", default=None
)
# 主流直投通道：forked 压缩代理（DialogueCompressor 等）执行摘要时，
# kwargs['session'] 是 forked 会话，其 write_stream 写进 forked 会话的流
# （close_stream 丢弃），永远到不了主交互流——本地验证实录（emitted via=
# session.write_stream 而 relay 0 心跳）。且压缩运行在 runner 的长任务里，
# 与 run_stream_task（facade 消费任务）是两个 task，ContextVar 绑定不可见。
# 改为按 session_id 的模块级注册表：run_stream_task 以 session_id 注册直投
# 闭包（stream_queue.put 携带 rid/cid）；回调经 ContextVar/kwargs 里的
# session 对象解析 session_id 后取用，跨任务稳定。同一 session 可并发多个
# 流请求（Team 后续请求绕过 SessionManager 队列），故每个 session_id 维护
# 一个 sink 列表，压缩回调广播到全部活跃 sink；各自按闭包身份注销互不误删。
# 未命中时回退 session.write_stream。
_MAIN_STREAM_SINKS: dict[str, list[Any]] = {}


def bind_heartbeat_session(session: object | None) -> None:
    """绑定当前轮次的 session（``stream_event_rail`` 各轮前钩子调用）。

    每轮覆写；仅主 agent 链路携带 session（子代理 before_invoke 的
    ctx.session 为 None，跳过绑定以免覆盖父轮引用）。task context 隔离
    保证并发轮次互不串扰。
    """
    if session is not None:
        _HEARTBEAT_SESSION.set(session)


def register_main_stream_sink(session_id: str, sink: Any) -> None:
    """按 session_id 注册主流直投闭包（run_stream_task 启动时调用）。

    同一 session 可并发多个流请求，故 append 而非覆盖，避免后注册覆盖先注册。
    """
    _MAIN_STREAM_SINKS.setdefault(str(session_id), []).append(sink)


def unregister_main_stream_sink(session_id: str, sink: Any | None = None) -> None:
    """注销 session_id 下本请求的直投闭包（请求收尾时调用）。

    replacement / 同 session 并发时序下，A 的 finally 只移除自己那份 sink，
    不得误删 B 的；``sink`` 传 ``None`` 表示清理该 session 的全部 sink（兼容）。
    """
    sid = str(session_id)
    sinks = _MAIN_STREAM_SINKS.get(sid)
    if sinks is None:
        return
    if sink is None:
        _MAIN_STREAM_SINKS.pop(sid, None)
        return
    try:
        sinks.remove(sink)
    except ValueError:
        pass
    if not sinks:
        _MAIN_STREAM_SINKS.pop(sid, None)


def _resolve_session_id(session: Any) -> str | None:
    """从 session 对象解析 session_id（兼容公私属性命名）。"""
    for attr in ("_session_id", "session_id"):
        value = getattr(session, attr, None)
        if isinstance(value, str) and value:
            return value
    return None
# 进程级共享实例与已注册 framework 记录：app_agentserver（community/dev 必经）
# 与 TelemetryRuntime（enterprise）两条启动路径都会尝试注册，共享单例 +
# framework 去重保证同一进程只注册一份回调，避免重复心跳。
_SHARED_CALLBACKS: CompactionHeartbeatCallbacks | None = None
_SHARED_REGISTERED_FRAMEWORKS: set[int] = set()


def resolve_heartbeat_interval_seconds(env: dict[str, str] | None = None) -> float:
    """读取节流间隔秒数；未配置用默认值，非法值回退默认，<=0 表示关闭心跳。"""
    source = os.environ if env is None else env
    raw = source.get(ENV_INTERVAL_SECONDS, "")
    if not raw:
        return DEFAULT_INTERVAL_SECONDS
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_INTERVAL_SECONDS
    if not math.isfinite(value):
        # CR-2：nan 会让节流比较恒为 False（逐 chunk 发帧），inf 会让窗口无限大，
        # 两者都回退默认值，保证节流始终有效。
        return DEFAULT_INTERVAL_SECONDS
    return value


def get_compaction_heartbeat_callbacks() -> CompactionHeartbeatCallbacks:
    """返回进程级共享的心跳回调实例（多启动路径合并注册）。"""
    global _SHARED_CALLBACKS
    if _SHARED_CALLBACKS is None:
        _SHARED_CALLBACKS = CompactionHeartbeatCallbacks()
    return _SHARED_CALLBACKS


async def ensure_registered(framework: Any) -> CompactionHeartbeatCallbacks:
    """幂等注册到指定 callback framework；同一 framework 只注册一次。"""
    callbacks = get_compaction_heartbeat_callbacks()
    if id(framework) in _SHARED_REGISTERED_FRAMEWORKS:
        return callbacks
    await callbacks.register(framework)
    _SHARED_REGISTERED_FRAMEWORKS.add(id(framework))
    return callbacks


def mark_unregistered(framework: Any) -> None:
    """清除 ``ensure_registered`` 的 framework 去重记录（受控停止用）。

    只做记录清理，不执行注销——注销由调用方对其跟踪的回调实例发起
    （可能是共享实例，也可能是注入的自建实例）。未注册时静默。
    """
    _SHARED_REGISTERED_FRAMEWORKS.discard(id(framework))


class CompactionHeartbeatCallbacks:
    """在压缩作用域模型流上按间隔发射 ``model_heartbeat`` 内部块。

    注册为 best-effort 回调：注册/发射失败都不影响遥测与模型调用。
    """

    def __init__(
        self,
        *,
        clock: Any = None,
        env: dict[str, str] | None = None,
    ) -> None:
        self._clock = clock if clock is not None else time.monotonic
        self._env = env
        self._last_emit: dict[str, float] = {}
        # 有界告警记录（对齐 _last_emit 的 256 上限）：缺通道告警只保留最近
        # 的 operation，长期运行不无限增长（CR-5）。
        self._warned_missing_write: deque[str] = deque(maxlen=_MAX_TRACKED_OPERATIONS)

    async def register(self, framework: Any) -> None:
        await framework.register(
            LLMCallEvents.LLM_STREAM_OUTPUT,
            self._on_stream_output,
            priority=OUTPUT_PRIORITY,
            namespace=NAMESPACE,
        )

    async def unregister(self, framework: Any) -> None:
        await framework.unregister(LLMCallEvents.LLM_STREAM_OUTPUT, self._on_stream_output)

    async def _on_stream_output(self, *args: Any, **kwargs: Any) -> Any:
        """压缩作用域模型流心跳；普通调用（无 context_operation_id）直通。"""
        result = kwargs.get("result")
        operation_id = str(kwargs.get("context_operation_id") or "")
        if not operation_id:
            return result
        interval = resolve_heartbeat_interval_seconds(self._env)
        if interval <= 0:
            return result
        sinks = None
        # 直投闭包按 session_id 解析，广播到该 session 下全部活跃 sink：
        # 优先 ContextVar 绑定的主会话（runner 上下文可见），再试
        # kwargs['session']（forked 会话——通常未注册，自然回退）。
        for session_obj in (_HEARTBEAT_SESSION.get(), kwargs.get("session")):
            if session_obj is None:
                continue
            sid = _resolve_session_id(session_obj)
            if sid and sid in _MAIN_STREAM_SINKS:
                sinks = list(_MAIN_STREAM_SINKS[sid])
                break
        # session.write_stream 兜底：若未来 agent-core 注入真实主会话则可用。
        now = float(self._clock())
        first_for_operation = operation_id not in self._last_emit
        if now - self._last_emit.get(operation_id, float("-inf")) < interval:
            return result
        self._remember(operation_id, now)
        via = "main_stream_sink" if sinks else "session.write_stream"
        try:
            if sinks:
                # 主链路直投：广播到该 session 下所有活跃请求队列，任一队列都
                # 能重置各自看门狗；心跳帧无 content，冗余投递对非本请求无害。
                for _sink in sinks:
                    await _sink()
            else:
                session = kwargs.get("session") or _HEARTBEAT_SESSION.get()
                write = getattr(session, "write_stream", None)
                if not callable(write):
                    # 诊断：压缩调用在场但拿不到 session.write_stream——心跳无从发出。
                    # 每个操作只告警一次，防逐 chunk 刷屏。
                    if operation_id not in self._warned_missing_write:
                        self._warned_missing_write.append(operation_id)
                        _LOGGER.warning(
                            "compaction heartbeat skipped: no session.write_stream "
                            "(operation_id=%s session=%r)",
                            operation_id,
                            kwargs.get("session"),
                        )
                    return result
                await write(
                    OutputSchema(
                        type=MODEL_HEARTBEAT_STREAM_TYPE,
                        index=0,
                        payload={"operation_id": operation_id},
                    )
                )
            if first_for_operation:
                _LOGGER.info(
                    "compaction heartbeat emitted via=%s: operation_id=%s interval=%.1fs",
                    via,
                    operation_id,
                    interval,
                )
        except Exception:
            # 心跳是纯附加信号：失败绝不冒泡进模型流。
            _LOGGER.warning(
                "compaction heartbeat emit failed: operation_id=%s",
                operation_id,
                exc_info=True,
            )
        return result

    def _remember(self, operation_id: str, now: float) -> None:
        self._last_emit[operation_id] = now
        if len(self._last_emit) <= _MAX_TRACKED_OPERATIONS:
            return
        # 保留最近发射的条目，丢弃陈旧项。
        keep = sorted(self._last_emit.items(), key=lambda item: item[1], reverse=True)
        self._last_emit = dict(keep[:_MAX_TRACKED_OPERATIONS])

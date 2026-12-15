# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Bound host-side delegation without replacing SDK tool or session handling.

The child's completion_timeout bounds one delegated call, including debug
stream draining and task-loop children. Normal parent interaction loops and the
persistent spawn_agent/wait_agent runtime keep their own scheduling policies.
Cancellation is cooperative: remote work or an OS process may outlive a Python
task. Pending cleanup stays observed and applies backpressure to new calls.

Failure retirement is instance-scoped and permanent. Retries need a fresh child;
configuration-based factory paths (e.g. SubAgentConfig) create one per new delegation.
Integrations registering a prebuilt/shared DeepAgent must replace the failed
instance themselves; the guard does not reset its unavailable state. Healthy
or interrupted children may still resume in the same session.
"""

from __future__ import annotations

import asyncio
import logging
import math
import sqlite3
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from .context_vars import (
    get_effective_request_workspace_dir,
    get_send_file_request_context,
)

logger = logging.getLogger(__name__)
_STATE_ATTRIBUTE = "_jiuwenswarm_delegation_state"
_CANCEL_GRACE_SECONDS = 1.0
# Admission threshold, not an eviction limit: in-flight failures may add more.
_MAX_PENDING_CLEANUP = 64
_PENDING_CLEANUP: set[asyncio.Task[Any]] = set()
# Only an unfinished invocation can block a retry. Cleanup helpers keep the
# existing global backlog accounting, even when a controller is slow to stop.
# The trailing element is the registration time (time.monotonic), consumed by
# the admission bound below.
_PENDING_EXECUTIONS: dict[asyncio.Task[Any], tuple[str, str, str, float]] = {}
# A wedged execution (uninterruptible sync call) may never exit; blocking the
# parent session forever ties its whole delegation capability to one stuck
# coroutine. Past this bound the guard degrades to a warning, restoring the
# pre-patch availability, while the log keeps the pending age for diagnosis.
# 600s sits far above the 1s cancel grace and realistic cleanup windows, so
# duplicate-execution protection is unchanged for ordinary cancels.
_PENDING_EXECUTION_MAX_AGE_SECONDS = 600.0
# Fixed text, so it stays safe to surface; without it the parent has to guess and redoes the work.
_MAX_ITERATIONS_REASON = (
    "max_iterations_reached: the subagent ran out of iterations before finishing. "
    "Files it already wrote remain in the workspace; inspect them before retrying or redoing the work."
)
# SQLAlchemy wraps driver errors as "(sqlite3.OperationalError) ..." and inlines the
# failing statement — storage failures reach this boundary as sqlite3.Error or as a
# SQLAlchemy DBAPIError whose ``.orig`` is one; detection is type-based, never text-based.
# 业务执行与进度保存不是同一事务：checkpoint 在子代理每步执行前后落盘，存储层故障
# 不代表业务失败。错误消息可能内嵌大对象参数（生产日志见 51 万字符 blob），进结果
# 文本前必须脱敏截断。
_MAX_REASON_CHARS = 400
_CHECKPOINT_DEGRADED_NOTE = (
    "\n\n[checkpoint_degraded] The subagent's progress checkpoint failed to save "
    "before delivery ({reason}). The text above is what the child produced before the "
    "interruption and may not be the final delivery. Verify the files it already wrote "
    "in the workspace before retrying; do not redo the whole task blindly."
)
_PROGRESS_UNKNOWN_REASON = (
    "subagent_progress_unknown: the subagent's checkpoint save failed, so its progress "
    "record is unreliable; business may have completed and files may already exist in "
    "the workspace. Verify the workspace before retrying; do not redo the whole task "
    "blindly. persist_error: {reason}"
)


@dataclass
class _CallState:
    session_id: str
    active: bool = False
    unavailable: bool = False


class _SubagentReportedFailure(RuntimeError):
    """raise_for_subagent_error 构造的上报失败：携带来源异常类名供边界判定。

    debug 捕获通道把子代理内部异常转成 error chunk（SDK 流式层 str(e) 文本化，
    异常链丢失），结构化来源只能靠转换层写入 payload 的 error_origin_class
    保留——invoke 通道异常自带完整链，origin_class 为 None，行为不变。
    """

    def __init__(self, reason: str, origin_class: str | None = None) -> None:
        super().__init__(reason)
        self.origin_class = origin_class


class _CompletionDeadline(Exception):
    """Distinguish our deadline from a TimeoutError raised inside the child."""


def raise_for_subagent_error(result: Any) -> None:
    """Keep explicit failure reasons; never copy full output into an error.

    When called by TaskTool, raising here intentionally leaves succeeded=False.
    With KV-cache affinity enabled, SDK cleanup then evicts a failed sticky
    child's cache instead of offloading it for reuse. Successful/interrupt
    results retain the SDK's existing cache policy.
    """
    if isinstance(result, dict) and result.get("result_type") != "interrupt":
        if result.get("error") or result.get("result_type") == "error":
            reason = result.get("error") or result.get("message")
            if not reason and result.get("finish_reason") == "max_iterations":
                reason = _MAX_ITERATIONS_REASON
            raise _SubagentReportedFailure(
                f"subagent_failed: {reason or 'subagent_error'}",
                origin_class=str(result.get("error_origin_class") or "") or None,
            )


def ensure_subagent_available(child: Any) -> None:
    """Prevent a cancelled stream from publishing late chunks into debug output."""
    state = getattr(child, _STATE_ATTRIBUTE, None)
    if state is not None and state.unavailable:
        raise RuntimeError("subagent unavailable after failed or cancelled execution")


def _mark_stream_error_text(payload: dict) -> dict:
    """仅对 SDK 转换层异常帧把 output 失败文本补进 error 字段。

    type=answer 的 error 帧有两种来源：SDK 流式转换层的异常帧（output=str(e)
    失败文本，且带 error_origin_class 标记）与 invoke 返回的 error dict
    （output 是业务输出，不得进错误文本）。以 origin_class 为门区分两者；
    锁定 core 过渡期（无标记）保持 fail-closed，reason 仍为 subagent_error。
    """
    if not payload.get("error_origin_class"):
        return payload
    if payload.get("result_type") == "error" and not payload.get("error"):
        return {**payload, "error": str(payload.get("output") or "")[:_MAX_REASON_CHARS]}
    return payload


def raise_for_subagent_stream_error(chunk: Any) -> None:
    """Reject terminal agent errors without rejecting recoverable tool errors."""
    kind = chunk.get("type") if isinstance(chunk, dict) else getattr(chunk, "type", None)
    payload = chunk.get("payload") if isinstance(chunk, dict) else getattr(chunk, "payload", None)
    if kind == "error":
        error = dict(payload) if isinstance(payload, dict) else {}
        error["result_type"] = "error"
        if isinstance(payload, str):
            error["message"] = payload
        elif isinstance(payload, dict) and not error.get("error"):
            # SDK 流式转换层把失败文本写进 output（error_result 无 error 字段），
            # 不兜底的话 reason 只剩 subagent_error，失败阶段完全不可定位；
            # 与 _mark_stream_error_text 同口径截断，巨型原文不进异常与日志。
            error["error"] = str(payload.get("output") or "")[:_MAX_REASON_CHARS]
        raise_for_subagent_error(error)
    elif kind == "answer":
        if isinstance(payload, dict):
            payload = _mark_stream_error_text(payload)
        raise_for_subagent_error(payload)
    elif kind is None:
        raise_for_subagent_error(chunk)


def _observe_cleanup(task: asyncio.Task[Any]) -> None:
    _PENDING_CLEANUP.add(task)

    def finished(done: asyncio.Task[Any]) -> None:
        _PENDING_CLEANUP.discard(done)
        _PENDING_EXECUTIONS.pop(done, None)
        if not done.cancelled():
            error = done.exception()
            if error is not None:
                logger.warning("Subagent cleanup ended with %s", type(error).__name__)

    task.add_done_callback(finished)


def _is_sqlite_storage_error(exc: BaseException) -> bool:
    """只认异常类型：sqlite3 驱动直抛，或 SQLAlchemy DBAPIError 的 ``.orig``。

    不做消息文本嗅探——业务异常（工具结果文本、``subagent_failed`` 原因）可能恰好
    携带 "(sqlite3." 字样，按文本判定会把业务失败误送进降级分支。
    """
    if isinstance(exc, sqlite3.Error):
        return True
    return isinstance(getattr(exc, "orig", None), sqlite3.Error)


def _storage_error_summary(exc: BaseException) -> str:
    """模型可见摘要：保异常类型与简短原因，截掉 SQL 语句与绑定参数原文。

    checkpoint 库存的是会话/状态 blob，SQLAlchemy 错误串会内联它们（生产日志见
    51 万字符参数）；这段原文只留在异常链与日志里，不进父代理可见结果。
    """
    text = str(exc).split("[SQL:", 1)[0].strip()
    if not text:
        return type(exc).__name__
    return text[:_MAX_REASON_CHARS]


def _persistence_failure_reason(exc: BaseException) -> str | None:
    """Return bounded storage-error text when *exc* is a checkpoint-save failure.

    沿异常链做类型判定，命中即返回脱敏摘要；只有存储层故障才进入降级分支。
    单节点判定/推进包保护：链上异常 ``__str__`` 或属性损坏时按「非存储层」
    处理返回 None，走原样 re-raise 路径——边界判定不得引入新的失败模式
    掩盖原异常（与 _recover_last_assistant_text 同一口径）。
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        try:
            if _is_sqlite_storage_error(current):
                return _storage_error_summary(current)
            current = current.__cause__ or current.__context__
        except Exception:  # noqa: BLE001 — 判定失败 = 非存储层，原样 re-raise 不掩盖
            return None
    return None


# error chunk 转换层（agent-core stream except）写入 payload 的来源异常类名前缀，
# 覆盖 SQLite 驱动直抛与 SQLAlchemy 包装两种存储层形态。
_STORAGE_ORIGIN_MODULE_PREFIXES = ("sqlite3.", "sqlalchemy.exc.")


def _reported_storage_reason(exc: BaseException) -> str | None:
    """error chunk 通道异常链丢失时的补充判定：来源类名是否存储层。

    debug 捕获通道经 SDK 流式转换层后抛出的是 _SubagentReportedFailure（无链），
    只能按 origin_class 判定；invoke 通道 origin_class 为 None 不受影响。
    """
    origin_class = getattr(exc, "origin_class", None)
    if not origin_class or not origin_class.startswith(_STORAGE_ORIGIN_MODULE_PREFIXES):
        return None
    return _storage_error_summary(exc)


def _assistant_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts)
    return ""


def _recover_last_assistant_text(child: Any, session_id: str) -> str | None:
    """Best-effort read of the child's final answer from its in-memory context.

    对话消息只存在 context_engine 的进程内存（不落 checkpointer），进度保存失败发生在
    最终回答生成之后时，回答仍可读。只认最后一条无 tool_calls 的 assistant 消息
    （ReAct 最终回答形态）：最后一条 assistant 还挂着 tool_calls 说明业务中断在半途，
    不能把中间叙述当作交付结果。
    """
    try:
        # DeepAgent 暴露公开 property react_agent；其余形态回落私有属性名兜底。
        react = getattr(child, "react_agent", None) or getattr(child, "_react_agent", None)
        engine = getattr(react, "context_engine", None)
        if engine is None:
            engine = getattr(child, "context_engine", None)
        get_context = getattr(engine, "get_context", None)
        if not callable(get_context):
            return None
        context = get_context(session_id=session_id)
        if context is None:
            return None
        for message in reversed(list(context.get_messages())):
            if isinstance(message, dict):
                role = message.get("role")
                tool_calls = message.get("tool_calls")
                content = message.get("content")
            else:
                role = getattr(message, "role", None)
                tool_calls = getattr(message, "tool_calls", None)
                content = getattr(message, "content", None)
            if role == "user":
                # 本轮边界：越过 user 会把上一轮（或父会话兜底场景）的旧回答当成
                # 本次交付，恰是要消除的「结果与执行状态不一致」的反向形态。
                return None
            if role != "assistant":
                continue
            if tool_calls:
                return None
            text = _assistant_text(content)
            return text if text and text.strip() else None
        return None
    except Exception as exc:  # noqa: BLE001 — 回收是尽力而为，任何读取问题都不得掩盖原异常
        logger.debug("Subagent answer recovery skipped: %s", type(exc).__name__)
        return None


async def _cancel_and_observe(
    child: Any, task: asyncio.Task[Any], session_id: str, parent_key: tuple[str, str, str],
) -> str:
    # Capture this child's controller before cancellation lets SDK finally blocks
    # clear it. Use public instance APIs; never enumerate another session's tasks.
    controller = getattr(child, "loop_controller", None)
    abort = getattr(child, "abort", None)
    stop = getattr(controller, "stop", None)

    pending = set()
    if not task.done():
        task.cancel()
        pending.add(task)
        _PENDING_EXECUTIONS[task] = (*parent_key, time.monotonic())
    # Start both independently: an uncooperative stream must not prevent the
    # child's scheduler from receiving its stop request.
    if callable(abort):
        pending.add(asyncio.create_task(abort()))
    if callable(stop):
        pending.add(asyncio.create_task(stop()))
    for cleanup in pending:
        _observe_cleanup(cleanup)
    if not pending:
        return "complete"
    _, unfinished = await asyncio.wait(pending, timeout=_CANCEL_GRACE_SECONDS)
    if not unfinished:
        return "complete"
    logger.warning("Subagent cleanup still pending: session=%s", session_id)
    return "pending"


async def run_subagent_with_timeout(
    child: Any,
    *,
    session_id: str,
    call: Callable[[], Awaitable[Any]],
    parent_session_id: str | None = None,
) -> Any:
    """Run one dispatch, preserving success/interrupt results and failure causes.

    A successful or interrupted child may resume with a fresh time budget.
    Failed instances cannot be reused, even when their cancellation is delayed.

    存储层（checkpoint 保存）失败按阶段降级：能从子代理内存上下文确认最终回答时，
    返回带 ``checkpoint_degraded`` 标注的回答（实例仍永久退役）；确认不了则抛
    ``subagent_progress_unknown``，保留「业务可能已完成」的不确定性，由上层核对
    工作区后自行决定是否重试。
    """
    state = getattr(child, _STATE_ATTRIBUTE, None)
    if state is None:
        state = _CallState(session_id=session_id)
        setattr(child, _STATE_ATTRIBUTE, state)
    if state.session_id != session_id:
        raise RuntimeError("subagent instance cannot be reused across sessions")
    if state.unavailable:
        raise RuntimeError("subagent unavailable after failed or cancelled execution")
    if state.active:
        raise RuntimeError("subagent already has an active invocation")
    if sum(not task.done() for task in _PENDING_CLEANUP) >= _MAX_PENDING_CLEANUP:
        raise RuntimeError("subagent_cleanup_backlog: wait for pending cleanup before retrying")

    routing = get_send_file_request_context() or {}
    parent_key = (
        str(routing.get("channel_id") or ""),
        str(get_effective_request_workspace_dir() or ""),
        str(parent_session_id or session_id),
    )
    # Supervisor tasks may lose request context. Only known differences
    # establish separate routing domains for the same parent session.
    now = time.monotonic()
    for previous, (channel, workspace, parent, registered_at) in _PENDING_EXECUTIONS.items():
        if previous.done() or not parent or parent != parent_key[2]:
            continue
        if channel and parent_key[0] and channel != parent_key[0]:
            continue
        if workspace and parent_key[1] and workspace != parent_key[1]:
            continue
        age = max(0.0, now - registered_at)
        if age > _PENDING_EXECUTION_MAX_AGE_SECONDS:
            # Wedged coroutine: blocking no longer buys workspace safety worth
            # a permanently dead parent session; warn, let the new child run,
            # and keep the entry observable until it truly exits.
            logger.warning(
                "Previous subagent invocation still pending after %.0fs; allowing new "
                "delegation and keeping the entry observable: parent=%s",
                age,
                parent,
            )
            continue
        logger.warning("Previous subagent invocation is still running: parent=%s", parent)
        raise RuntimeError(
            "subagent_cleanup_pending: previous delegation is still stopping; no new child started. "
            "Wait for it to exit and inspect workspace progress before retrying."
        )

    config = getattr(child, "deep_config", None)
    timeout = float(getattr(config, "completion_timeout", 1800.0))
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("subagent completion_timeout must be finite and positive")
    state.active = True

    async def execute() -> Any:
        return await call()

    task = asyncio.create_task(execute())
    try:
        done, _ = await asyncio.wait({task}, timeout=timeout)
        if not done:
            raise _CompletionDeadline
        result = task.result()
        raise_for_subagent_error(result)
        return result
    except (Exception, asyncio.CancelledError) as exc:
        state.unavailable = True
        deadline = isinstance(exc, _CompletionDeadline)
        # 先回收再取消：回收是纯内存读，且任何内部失败都会被吞掉，不得影响取消时序。
        # 取消不进降级判定：CancelledError 的 __context__ 可能挂着 sqlite 错误，
        # 命中会把取消吞成 answer 返回，破坏取消必须重抛的契约。
        degraded = (
            None
            if deadline or isinstance(exc, asyncio.CancelledError)
            else _persistence_failure_reason(exc) or _reported_storage_reason(exc)
        )
        recovered = None if degraded is None else _recover_last_assistant_text(child, session_id)
        cleanup = await _cancel_and_observe(child, task, session_id, parent_key)
        if deadline:
            raise RuntimeError(
                f"completion_timeout: subagent session={session_id}, "
                f"limit={timeout:g}s, coroutine_cleanup={cleanup}"
            ) from None
        if degraded is not None:
            # 存储层故障 ≠ 业务失败：能确认已生成最终回答就随降级标注一并交付，
            # 确认不了就保留「结果未知」，绝不能当成业务没执行引导上层整段重做。
            if recovered:
                logger.warning(
                    "Subagent checkpoint save failed; delivering recovered answer: "
                    "session=%s, error=%s",
                    session_id, degraded,
                )
                return {
                    "result_type": "answer",
                    "output": recovered + _CHECKPOINT_DEGRADED_NOTE.format(reason=degraded),
                }
            raise RuntimeError(_PROGRESS_UNKNOWN_REASON.format(reason=degraded)) from exc
        raise
    finally:
        state.active = False

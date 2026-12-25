# coding: utf-8
"""预算护栏域：耗尽停帧分流、成员耗尽兜底定时器与回合级 total 收尾态。

team_helpers 的流消费循环在收到预算打标帧时调用本模块；本模块只做
护栏判定与兜底定时器管理，不参与流消费本身。

设计要点：
- ``budget_total`` 是**回合级终局**：任一成员发出即进入 total 收尾态，
  个人接棒兜底全部作废且不得再武装（重派已被扩张闸禁止）；
- 只有成员 ``max_rounds``（个体额度耗尽）才武装 600s 无人接棒兜底；
- 兜底 fire 前复查收尾态（cancel 与 fire 有异步竞态窗口）。
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from jiuwenswarm.server.runtime.agent_adapter.round_terminal_arbiter import (
    ProposalSource,
)
from jiuwenswarm.server.utils.stream_utils import is_retry_notice_payload

logger = logging.getLogger(__name__)

# 判死兜底**总时长**（从成员耗尽帧到达起算，不是接管提示后的追加时长）：
# t=0 成员耗尽 → agent-core 摘牌+回池+通报，并武装 300s 接管提示
# → t=300 注入接管提示 → t=600 本兜底判死提案（即提示后再留 300s 观察窗）。
# 取值不变式：总时长 600s ≤ 客户端 600s 自救预算。
_MEMBER_EXHAUSTED_KILL_FALLBACK_SEC = 600.0
_member_exhaustion_timers: dict[str, asyncio.Task] = {}

# 回合级 total 收尾态（回合级收场优先于任务级交接）。
# 任一成员发出 budget_total 即进入收尾态：个人接棒兜底全部作废，
# 且不得再武装新的兜底（重派已被扩张闸禁止，兜底只会秋后算账）。
# 键带 round_id：流跨回合复用时互不串扰；随流 finally 回收。
_round_total_wrap_up: set[str] = set()


def _member_exhaustion_timer_key(
        session_id: str,
        round_id: Any,
        member_name: str | None,
) -> str:
    """兜底定时器键：带回合号，避免跨回合复用流时互相误伤。

    ``round_id`` 为空（旧调用/测试）时退回不带回合的旧键，兼容既有用例。
    """
    if round_id is None:
        return f"{session_id}:{member_name or '?'}"
    return f"{session_id}:{round_id}:{member_name or '?'}"


def _round_total_wrap_up_key(session_id: str, round_id: Any) -> str:
    return f"{session_id}:{round_id}"


def _mark_round_total_wrap_up(session_id: str, round_id: Any) -> None:
    """进入 total 收尾态（幂等）。"""
    _round_total_wrap_up.add(_round_total_wrap_up_key(session_id, round_id))


def _in_round_total_wrap_up(session_id: str, round_id: Any) -> bool:
    """当前（会话，回合）是否处于 total 收尾态。"""
    return _round_total_wrap_up_key(session_id, round_id) in _round_total_wrap_up


def _clear_round_total_wrap_up(session_id: str, round_id: Any) -> None:
    """流结束回收收尾态（幂等）。"""
    _round_total_wrap_up.discard(_round_total_wrap_up_key(session_id, round_id))


def _arm_member_exhaustion_fallback(
        channel_id: str | None,
        session_id: str,
        member_name: str | None,
        *,
        propose: Any,
        round_id: Any = None,
) -> None:
    """武装成员耗尽兜底：仍有无主 PENDING 任务 → 裁决器判死提案。

    读取口径 = 「PENDING 且无 assignee」的**回池任务**数
    （``team_unassigned_pending_count_db``），不是全团队非终态任务数——
    否则其他成员合法的长任务会被误判成"无人接棒"而误杀回合。
    回合收尾时由 ``_cancel_member_exhaustion_fallbacks`` 主动撤表；
    迟到的提案仍会被裁决器去重闸 SUPPRESSED。

    定时器键带 ``round_id``：流跨回合复用时，下一回合的兜底不得被上一回合
    的收尾/撤表误伤，上一回合的迟到 fire 也不得读到下一回合的回池任务。

    total 收尾态内不再武装（单一入口闸，覆盖个体耗尽帧与 181001 错误帧）。
    """
    if _in_round_total_wrap_up(session_id, round_id):
        logger.info(
            "[TeamBudget] skip member handoff fallback: total wrap-up "
            "in progress session=%s member=%s round=%s",
            session_id,
            member_name,
            round_id,
        )
        return
    key = _member_exhaustion_timer_key(session_id, round_id, member_name)
    previous = _member_exhaustion_timers.get(key)
    if previous is not None and not previous.done():
        # 同一 (session, round, member) 重复报错不重置 deadline。
        logger.info(
            "[TeamBudget] member exhaustion fallback already armed; "
            "keep first deadline session=%s round=%s member=%s",
            session_id,
            round_id,
            member_name,
        )
        return
    if previous is not None:
        _member_exhaustion_timers.pop(key, None)

    async def _watch() -> None:
        try:
            await asyncio.sleep(_MEMBER_EXHAUSTED_KILL_FALLBACK_SEC)
            # cancel 与 fire 之间有异步竞态窗口：撤表后仍可能已跨过
            # sleep 进入执行段，必须按收尾态复查一次再判死。
            if _in_round_total_wrap_up(session_id, round_id):
                logger.info(
                    "[TeamBudget] member exhaustion fallback suppressed: "
                    "total wrap-up in progress session=%s member=%s",
                    session_id,
                    member_name,
                )
                return
            from jiuwenswarm.server.runtime.agent_adapter.team_stall_watchdog import (
                team_unassigned_pending_count_db,
            )

            unassigned = await team_unassigned_pending_count_db(
                channel_id, session_id,
            )
            # None = 读数不可得：按"不收口"保守处理（信息缺失不判死）。
            if unassigned is not None and unassigned > 0:
                logger.warning(
                    "[TeamHelpers] member exhaustion fallback fires: "
                    "session_id=%s member=%s unassigned_pending=%d",
                    session_id,
                    member_name,
                    unassigned,
                )
                await propose({
                    "source": ProposalSource.MEMBER_EXHAUSTED,
                    "error": (
                        f"成员 {member_name or '?'} 耗尽后任务无人接棒"
                    ),
                })
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning(
                "[TeamHelpers] member exhaustion fallback failed: "
                "session_id=%s",
                session_id,
                exc_info=True,
            )

    task = asyncio.create_task(
        _watch(), name=f"member-exhausted-kill-fallback-{session_id}",
    )
    task.add_done_callback(
        lambda _t: _member_exhaustion_timers.pop(key, None)
    )
    _member_exhaustion_timers[key] = task
    logger.info(
        "[TeamHelpers] member exhaustion kill-fallback armed: "
        "session=%s round=%s member=%s delay=%ds",
        session_id,
        round_id,
        member_name,
        int(_MEMBER_EXHAUSTED_KILL_FALLBACK_SEC),
    )


def _cancel_member_exhaustion_fallbacks(
        session_id: str,
        round_id: Any = None,
) -> None:
    """回合收尾撤掉该会话（指定回合）的成员耗尽兜底定时器。

    兜底是"回合内成员耗尽后无人接棒"的安全网；回合已终态/流已结束，
    任何迟到 fire 都只会在下一回合制造误判，必须主动取消。

    ``round_id`` 非空时只撤该回合的定时器：流跨回合复用时，旧流的收尾
    不得连带撤掉新流刚武装的兜底。
    """
    if round_id is None:
        prefix = f"{session_id}:"
    else:
        prefix = f"{session_id}:{round_id}:"
    for key in [k for k in _member_exhaustion_timers if k.startswith(prefix)]:
        task = _member_exhaustion_timers.pop(key, None)
        if task is not None and not task.done():
            task.cancel()


def _cancel_member_exhaustion_fallbacks_if_terminal(
        outcome: Any,
        session_id: str,
        round_id: Any = None,
) -> None:
    """裁决器已发终态（emitted_*）时撤掉本回合的成员耗尽兜底。

    settle 提案可能被推迟/否决（deferred/suppressed），此时保留兜底；
    只有真正发出终态帧才撤，避免把安全网提前拆掉。
    """
    if isinstance(outcome, str) and outcome.startswith("emitted"):
        _cancel_member_exhaustion_fallbacks(session_id, round_id)


_TERMINAL_ERROR_CODE_RE = re.compile(r"^\s*\[(\d{6})\]")


def _terminal_model_error_code(parsed: dict[str, Any]) -> int | None:
    """从成员 chat.error 文本提取 harness 错误码（形如 ``[181006] ...``）。

    E2A 帧没有结构化 code 字段，只能解析文本。错误码**必须位于行首**
    （允许前导空白）——与 ``stream_controller._ERROR_CODE_PATTERN`` 同口径；
    上游错误正文或工具输出里引用的方括号数字不算，避免把非 harness 码
    误判成耗尽错误。
    """
    match = _TERMINAL_ERROR_CODE_RE.match(str(parsed.get("error") or ""))
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _maybe_arm_member_terminal_fallback(
        *,
        parsed: dict[str, Any],
        is_leader: bool,
        channel_id: str | None,
        session_id: str,
        arbiter: Any,
        round_id: Any = None,
) -> None:
    """成员终端模型错误 → 武装 600s 判死兜底。

    覆盖 181001（重试耗尽）与 181006（截断）以及其它带 harness 错误码的
    成员 task_failed；重试通知/降级告警不是终态，不武装；无错误码的非模型
    错误不纳入（避免把未知成员错误误判成模型耗尽）。
    """
    if is_leader or is_retry_notice_payload(parsed) or parsed.get("degraded"):
        return
    code = _terminal_model_error_code(parsed)
    if code is None:
        return
    logger.info(
        "[TeamBudget] member terminal model error arms kill-fallback: "
        "session_id=%s member=%s code=%s",
        session_id,
        parsed.get("member_name"),
        code,
    )
    _arm_member_exhaustion_fallback(
        channel_id,
        session_id,
        parsed.get("member_name"),
        propose=arbiter.propose,
        round_id=round_id,
    )


async def _handle_budget_stop_frame(
        *,
        parsed: dict[str, Any],
        is_leader: bool,
        chunk: Any,
        channel_id: str | None,
        session_id: str,
        arbiter: Any,
        round_id: Any = None,
) -> bool:
    """Handle a budget-tagged final frame.

    agent-core 的收尾序列（停成员/回池/总结轮）已在域内完成：
    - total（任一成员/leader 的 budget_total）：回合级终局，压过个人
      接棒判定——撤全部个人兜底、置收尾态、不再武装；leader 帧再提案
      干净终态（ITERATION_EXHAUSTED scope=total）并即时收流；
    - leader 的 max_rounds：撤表 + 提案干净终态（scope=leader）；
    - 成员的 max_rounds：记账 + 武装判死兜底（回池任务 600s 内无人
      接棒才判死）。

    Returns:
        True = 回合应在该帧后立即收流（leader 预算耗尽）。
    """
    budget_stop = parsed.get("stop_reason")
    if budget_stop not in ("max_rounds", "budget_total", "member_exhausted"):
        return False

    member_name = getattr(chunk, "source_member", None)

    if budget_stop == "budget_total":
        # total 是回合级终局：收尾轮会把在途任务回池，
        # 个人兜底若继续跑，600s 后必然把“收尾自己造成的无主 PENDING”
        # 读成无人接棒并误判整轮。先置收尾态再撤表，fire 前还会复查。
        _mark_round_total_wrap_up(session_id, round_id)
        _cancel_member_exhaustion_fallbacks(session_id, round_id)
        logger.warning(
            "[TeamBudget] total-budget wrap-up entered: member=%s "
            "session=%s is_leader=%s",
            member_name,
            session_id,
            is_leader,
        )
        if is_leader:
            await arbiter.propose({
                "source": ProposalSource.ITERATION_EXHAUSTED,
                "scope": "total",
            })
            return True
        return False  # 成员帧只置收尾态 + 撤表，不武装新兜底

    if is_leader:
        # leader 触顶帧 = 收尾序列已进入终态边界。成员判死兜底
        # 必须立即撤表——收尾轮会把在途任务回池，600s 后兜底会把
        # “收尾自己造成的无主 PENDING”误读成无人接棒。
        _cancel_member_exhaustion_fallbacks(session_id, round_id)
        if budget_stop == "member_exhausted":
            await arbiter.propose({
                "source": ProposalSource.MEMBER_EXHAUSTED_WRAP_UP,
            })
            return True
        await arbiter.propose({
            "source": ProposalSource.ITERATION_EXHAUSTED,
            "scope": "leader",
        })
        return True

    logger.warning(
        "[TeamBudget] iteration-exhausted frame detected: member=%s "
        "session=%s stop_reason=%s",
        member_name,
        session_id,
        budget_stop,
    )
    _arm_member_exhaustion_fallback(
        channel_id,
        session_id,
        member_name,
        propose=arbiter.propose,
        round_id=round_id,
    )
    return False

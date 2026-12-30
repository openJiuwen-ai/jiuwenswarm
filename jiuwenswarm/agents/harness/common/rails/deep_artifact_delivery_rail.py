# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""产物交付守卫（Flash / Deep 共用的实现）。

本类只做交付守卫，不做产物检测：产物登记由宿主模式自己的产物 rail 负责（Flash 的
``ArtifactPostProcessRail``、Deep 默认也由它（启用了 TaskExecutionRail 时由后者）），
这里只读回合级登记表。
Flash 把它排在 ``ArtifactPostProcessRail`` 之前作为混入类；模型调用钩子先经 ``super()``
交给后者（它不拦截这两个钩子，行为与拆分前一致）。

- ``before_invoke``：重置回合级交付状态。
- ``before_model_call``：本回合存在「已登记、未送达」的产物时挂 HOLD，缓冲正文。
- ``after_model_call``：模型给出纯文本结尾时做一次独立的交付判定；确属漏发且
  不在豁免范围时补一条发送提醒（合成调用，系统不代发），否则放行正文。未挂 HOLD
  （末两轮 / 无催办额度 / 无发送工具）时同样判定一次，只写结论、不提醒，保证回合
  收尾的未交付清单不会漏掉这些产物。
- ``after_tool_call``：消费 ``send_file_to_user`` 的真实回执（路径 + 版本指纹）；发送后的
  后处理（加水印等）改写了文件的，记下「发送版本 → 后处理版本」，不算改稿。
- ``after_invoke``：无条件提交未决的 HOLD；仍未送达的产物写入未交付清单，由
  终态帧以 ``chat.system_notice`` 如实提示。

所有回合状态都放在回合级 extra，rail 实例本身不保存跨请求状态。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from openjiuwen.core.foundation.llm import ToolCall, ToolMessage
from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY
from openjiuwen.core.single_agent.rail.base import (
    AgentCallbackContext,
    ModelCallInputs,
    ToolCallInputs,
)
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.common.rails.artifact_post_process_rail import ArtifactPostProcessRail
from jiuwenswarm.agents.harness.common.rails.artifact_delivery import (
    DELIVERY_CHECK_SYSTEM_PROMPT,
    DELIVERY_NUDGE_ID_PREFIX,
    DELIVERY_NUDGE_TOOL_NAME,
    DELIVERY_SUMMARY_EXTRA_KEY,
    REASON_NOT_ATTEMPTED,
    REASON_SEND_FAILED,
    REASON_VERSION_UPDATED,
    DeliveryCheck,
    call_delivery_check_model,
    delivery_check_user_prompt,
    file_version,
    is_delivery_nudge,
    parse_delivery_check,
    partition_by_receipt,
    path_key,
    send_request_args,
    send_request_paths,
    undelivered_notice,
)
from jiuwenswarm.agents.harness.common.rails.todo_close_gate import (
    TODO_CLOSE_DROP_STREAM_TYPE,
    TODO_CLOSE_HOLD_STREAM_TYPE,
    TODO_CLOSE_RELEASE_STREAM_TYPE,
    TodoCloseGate,
    round_hold_coordinator,
)
from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import (
    _EXTRA_ARTIFACTS,
    _EXTRA_TOOL_TRACE,
    _is_contract_governed,
    _is_process_artifact,
    _is_work_scratch_artifact,
    _turn_user_text,
    get_turn_request,
    turn_extra,
)
from jiuwenswarm.agents.harness.common.skip_tool_compat import mark_skipped
from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
    confirmed_delivery_versions,
    remember_postprocessed_versions,
    resolve_delivery_candidates,
)
from jiuwenswarm.common.utils import logger

_PARTICIPANT = "artifact_delivery"
_MAX_NUDGES = 2
NUDGE_FEEDBACK = (
    "[ARTIFACT_DELIVERY_REQUIRED] 以下文件已生成，但尚未发送给用户：\n{paths}\n"
    "请立即调用 send_file_to_user 补发上述文件。"
    "除非用户明确要求不发送（只要本地保存、等待确认），否则不要只用文字说明文件路径。"
)


@dataclass
class DeliveryState:
    """回合级交付状态（随请求重置）。"""

    receipts: dict[str, tuple[int, int]] = field(default_factory=dict)
    hold_pending: bool = False
    hold_retry: str | None = None
    nudges: int = 0
    attempted: set[str] = field(default_factory=set)
    exempt: bool = False
    wanted: list[str] = field(default_factory=list)  # 最近一次判定认为应交付但未送达的路径
    undelivered: list[dict[str, str]] = field(default_factory=list)
    notice: str = ""
    request_id: str = ""
    # 只用于本回合核对。保留真实发送回执，不把后处理结果登记为另一次发送。
    postprocess_versions: dict[str, tuple[tuple[int, int], tuple[int, int]]] = field(
        default_factory=dict
    )

    def matches_delivery(self, path: str) -> bool:
        key = path_key(path)
        sent = self.receipts.get(key)
        if sent is None:
            return False
        current = file_version(path)
        if current is None:
            return False
        return sent == current or self.postprocess_versions.get(key) == (sent, current)


class ArtifactDeliveryGuardRail(DeepAgentRail):
    """交付守卫：只读回合级产物登记表，不自己做产物检测。"""

    priority = 85
    # 守卫不继承给子代理。
    inherit_to_subagents = False
    log_prefix = "[ArtifactDeliveryGuardRail]"

    # -- 回合状态 -----------------------------------------------------------------

    @staticmethod
    def _state(ctx: Any, *, create: bool = False) -> DeliveryState | None:
        extra = turn_extra(ctx)
        state = extra.get(DELIVERY_SUMMARY_EXTRA_KEY)
        if isinstance(state, DeliveryState):
            return state
        if not create:
            return None
        state = DeliveryState(request_id=(get_turn_request(ctx) or {}).get("request_id") or "")
        extra[DELIVERY_SUMMARY_EXTRA_KEY] = state
        return state

    def _registered(self, ctx: Any) -> list[str]:
        registry = turn_extra(ctx).get(_EXTRA_ARTIFACTS) or {}
        kept = [item.path for item in registry.values() if not _is_process_artifact(item.path)]
        # `_work` 是技能运行暂存目录（契约 / IR / 回执 / 校验报告）。本回合已有
        # 正常目录的候选时排除它们，避免兜底清单把过程文件当交付物；整轮产物
        # 都在 `_work` 时保留，避免用户确实要求在该目录产出时静默漏交付。
        delivered_like = [path for path in kept if not _is_work_scratch_artifact(path)]
        return delivered_like or kept

    async def _candidates(self, ctx: Any, state: DeliveryState) -> tuple[list[str], list[str]]:
        """返回 (未送达候选, 已更新版本未重发)，两者都只认磁盘上仍存在的文件。"""
        missing, outdated = partition_by_receipt(
            self._registered(ctx), state.receipts, state.postprocess_versions,
        )
        existing = [path for path in missing if file_version(path) is not None]
        if not existing:
            return [], outdated
        try:
            return await resolve_delivery_candidates(existing, session=ctx.session), outdated
        except Exception:  # noqa: BLE001 - 候选解析失败按无候选处理，不催办
            logger.warning("%s resolve delivery candidates failed", self.log_prefix, exc_info=True)
            return [], outdated

    @staticmethod
    def _waiting_or_stopped(ctx: Any) -> bool:
        if getattr(ctx, "exception", None) is not None or getattr(ctx, "has_force_finish_request", False):
            return True
        get_state = getattr(getattr(ctx, "session", None), "get_state", None)
        return callable(get_state) and bool(get_state(INTERRUPTION_KEY))

    @staticmethod
    def _has_rounds_to_nudge(ctx: Any) -> bool:
        iteration = int(getattr(ctx.inputs, "react_iteration", 0) or 0)
        agent = getattr(ctx, "agent", None)
        config = getattr(getattr(agent, "_react_agent", None), "_config", None) or getattr(agent, "_config", None)
        max_iterations = getattr(config, "max_iterations", None)
        # 留出「提醒一轮 + 模型补发后回复一轮」。
        return isinstance(max_iterations, int) and max_iterations > 0 and iteration <= max_iterations - 2

    @staticmethod
    def _send_tool_available(ctx: Any) -> bool:
        tools = getattr(ctx.inputs, "tools", None) or []
        return any(getattr(tool, "name", None) == DELIVERY_NUDGE_TOOL_NAME for tool in tools)

    def _can_nudge(self, ctx: Any, state: DeliveryState, paths: list[str]) -> bool:
        # 第 2 次提醒只在模型尝试发送且失败时给。
        unconfirmed = state.attempted.difference(state.receipts)
        retry = any(path_key(path) in unconfirmed for path in paths)
        budget = state.nudges < 1 or (state.nudges < _MAX_NUDGES and retry)
        return (
            not state.exempt
            and budget
            and not self._waiting_or_stopped(ctx)
            and ctx.session is not None
            and self._has_rounds_to_nudge(ctx)
            and self._send_tool_available(ctx)
            and not _is_contract_governed()
        )

    async def _judge(self, ctx: Any, candidates: list[str]) -> DeliveryCheck | None:
        """一次独立的交付判定；失败返回 None（按未交付处理，不催办）。"""
        response = getattr(ctx.inputs, "response", None)
        prompt = delivery_check_user_prompt(
            _turn_user_text(ctx),
            candidates,
            str(getattr(response, "content", "") or ""),
            list(turn_extra(ctx).get(_EXTRA_TOOL_TRACE) or []),
        )
        raw = await call_delivery_check_model(ctx, DELIVERY_CHECK_SYSTEM_PROMPT, prompt)
        if raw is None:
            return None
        return parse_delivery_check(raw, candidates, strict=getattr(self, "strict_delivery_check", False))

    def _attachable(self, ctx: Any) -> bool:
        """模型这一轮是否以可判定的纯文本收尾（无工具调用、未截断、未中断）。"""
        response = getattr(ctx.inputs, "response", None)
        if getattr(response, "tool_calls", None):
            return False
        return (
            not self._waiting_or_stopped(ctx)
            and str(getattr(response, "finish_reason", "") or "") != "length"
            and bool(str(getattr(response, "content", None) or "").strip())
        )

    @staticmethod
    def _record_check(
        state: DeliveryState, candidates: list[str], check: DeliveryCheck | None
    ) -> list[str]:
        """写入判定结论，返回可催办的路径（判定失败只出清单、不催办）。"""
        if check is not None and check.exempt:
            # 豁免（征询发送 / 草稿 / 仅本地保存 / 未定稿）：即使模型同时给出了
            # deliver/missing 路径也不催办，避免清空征询正文并 DROP。
            state.exempt = True
            state.wanted = []
            return []
        if check is None:
            # 判定失败：不催办，按未交付处理并追加清单。
            state.wanted = list(candidates)
            return []
        missing = check.wanted(candidates)
        # 模型判 deliver 为空同样是结论：不提醒，也不进未交付清单。
        state.wanted = missing
        return missing

    async def _judge_without_hold(self, ctx: AgentCallbackContext, state: DeliveryState) -> None:
        """未挂 HOLD 时的只判定分支：不催办、不改正文，只把结论写进回合状态。

        覆盖末两轮、发送工具不可用、待办收口接管等无法催办的窗口。否则这些
        回合收尾时 ``state.wanted`` 为空，未送达的产物会被静默过滤掉。
        """
        if state.exempt or _is_contract_governed() or not self._attachable(ctx):
            return
        # 廉价预检：没有「已登记、未送达」的产物就不做磁盘 IO 与模型调用。
        registered = self._registered(ctx)
        if not registered or all(path_key(path) in state.receipts for path in registered):
            return
        candidates, _ = await self._candidates(ctx, state)
        if not candidates:
            return
        check = await self._judge(ctx, candidates)
        self._record_check(state, candidates, check)
        logger.info("%s delivery check (no-hold): wanted=%s", self.log_prefix, state.wanted)

    # -- HOLD 写入（意图登记到回合级协调器，由最后登记方统一提交） -----------------

    async def _arm(self, ctx: Any, state: DeliveryState) -> bool:
        if state.hold_retry is not None:
            # 上一帧 DROP / RELEASE 没写出去：先补写，避免缓冲一直挂着。
            if await TodoCloseGate.write_control(ctx.session, _stream_type(state.hold_retry)):
                state.hold_retry = None
                state.hold_pending = False
            return False
        if not await TodoCloseGate.write_control(ctx.session, TODO_CLOSE_HOLD_STREAM_TYPE):
            return False
        state.hold_pending = True
        round_hold_coordinator(ctx).hold(_PARTICIPANT, lambda kind, wrote: _mark(state, kind, wrote))
        return True

    async def _finish(self, ctx: Any, state: DeliveryState, kind: str) -> None:
        if ctx.session is None:
            state.hold_pending = False
            state.hold_retry = None
            return
        if not state.hold_pending:
            return
        coordinator = round_hold_coordinator(ctx)
        coordinator.declare(_PARTICIPANT, kind)
        if coordinator.all_declared:
            await coordinator.commit(ctx.session)

    # -- 钩子 ----------------------------------------------------------------------

    def _forget_postprocessed_edits(self, state: DeliveryState, paths: Iterable[str]) -> None:
        """后处理执行前的回调；本类不追踪改稿，无需处理。"""

    async def _post_process_artifacts(
        self, ctx: AgentCallbackContext, session_id: str, tool_name: str, paths: list[str],
    ) -> bool:
        """发送后的后处理（加水印等）不是改稿：记下「发送版本 → 后处理版本」。

        只对本次真实送达、且磁盘版本仍等于发送回执的文件执行后处理；旧文件被去重时
        不能再次加标，否则下一轮又会得到一个未登记的版本。前后版本有变化的路径记入
        回合状态（回合末比对不再当成「先发后改」）和会话台账（跨轮去重）。
        """
        if tool_name != DELIVERY_NUDGE_TOOL_NAME:
            return await super()._post_process_artifacts(ctx, session_id, tool_name, paths)
        state = self._state(ctx, create=True)
        targets = send_request_args(ctx.inputs.tool_args).get("target_channels")
        confirmed = confirmed_delivery_versions(paths, session=ctx.session, target_channels=targets)
        before = {p: v for p, v in confirmed.items() if file_version(p) == v}
        if not before or state is None:
            return False
        self._forget_postprocessed_edits(state, before)
        fired = await super()._post_process_artifacts(ctx, session_id, tool_name, list(before))
        if not fired:
            return False

        changes = {}
        for path, original in before.items():
            current = file_version(path)
            if current is not None and current != original:
                changes[path] = (original, current)
                state.postprocess_versions[path_key(path)] = (original, current)
        await remember_postprocessed_versions(session_id, state.request_id, changes)
        return True

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        await super().before_invoke(ctx)
        turn_extra(ctx)[DELIVERY_SUMMARY_EXTRA_KEY] = DeliveryState(
            request_id=(get_turn_request(ctx) or {}).get("request_id") or "",
        )

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        await super().before_model_call(ctx)
        if not isinstance(ctx.inputs, ModelCallInputs):
            return
        state = self._state(ctx)
        if state is None or state.hold_pending or state.exempt:
            return
        if state.hold_retry is not None:
            await self._arm(ctx, state)
            return
        # 廉价预检：登记表里存在没有回执的路径才进入候选解析；不在每次工具调用后做磁盘 IO。
        registered = self._registered(ctx)
        if not registered or all(path_key(path) in state.receipts for path in registered):
            return
        if not self._can_nudge(ctx, state, registered):
            return
        candidates, _ = await self._candidates(ctx, state)
        if candidates and await self._arm(ctx, state):
            logger.info("%s hold: undelivered=%s", self.log_prefix, candidates)

    async def after_model_call(self, ctx: AgentCallbackContext) -> None:
        await super().after_model_call(ctx)
        state = self._state(ctx)
        if state is None:
            return
        if state.hold_retry is not None:
            await self._arm(ctx, state)
        if not state.hold_pending:
            # 无法催办的回合（末两轮 / 无发送工具等）仍判定一次：只写结论，
            # 让 after_invoke 能把未送达产物如实写进未交付清单。
            await self._judge_without_hold(ctx, state)
            return
        response = getattr(ctx.inputs, "response", None)
        coordinator = round_hold_coordinator(ctx)
        if getattr(response, "tool_calls", None) or coordinator.intents.get("todo") == "drop":
            # 已被待办收口接管（补刀 / 拒答替换）：本守卫只登记放行意图。
            await self._finish(ctx, state, "release")
            return
        if not self._attachable(ctx):
            await self._finish(ctx, state, "release")
            return
        candidates, _ = await self._candidates(ctx, state)
        check = await self._judge(ctx, candidates)
        missing = self._record_check(state, candidates, check)
        if missing and self._can_nudge(ctx, state, missing):
            response.content = ""
            response.tool_calls = [
                ToolCall(
                    id=f"{DELIVERY_NUDGE_ID_PREFIX}{uuid.uuid4().hex[:12]}",
                    type="function",
                    name=DELIVERY_NUDGE_TOOL_NAME,
                    arguments=json.dumps({"abs_file_path_list": missing}, ensure_ascii=False),
                )
            ]
            state.nudges += 1
            logger.info("%s delivery nudge: %s", self.log_prefix, missing)
            await self._finish(ctx, state, "drop")
            return
        await self._finish(ctx, state, "release")

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        tool_call = getattr(ctx.inputs, "tool_call", None)
        if isinstance(ctx.inputs, ToolCallInputs) and is_delivery_nudge(tool_call):
            # 合成提醒：不执行真实发送，只回一条提醒。路径取自调用参数本身，
            # 不依赖工具回调拿到的 extra（它可能是回合级 extra 之外的拷贝）。
            feedback = NUDGE_FEEDBACK.format(
                paths="\n".join(f"- {path}" for path in send_request_paths(ctx.inputs.tool_args))
            )
            mark_skipped(ctx)
            ctx.inputs.tool_result = feedback
            ctx.inputs.tool_msg = ToolMessage(
                content=feedback, tool_call_id=str(getattr(tool_call, "id", "") or "")
            )
            return
        await super().before_tool_call(ctx)

    async def after_tool_call(self, ctx: AgentCallbackContext) -> None:
        await super().after_tool_call(ctx)
        inputs = ctx.inputs
        if not isinstance(inputs, ToolCallInputs) or inputs.tool_name != DELIVERY_NUDGE_TOOL_NAME:
            return
        if is_delivery_nudge(getattr(inputs, "tool_call", None)):
            return
        state = self._state(ctx)
        if state is None:
            return
        args = send_request_args(inputs.tool_args)
        paths = send_request_paths(args)
        if not paths:
            return
        state.attempted.update(path_key(path) for path in paths)
        # 候选集还会排除在途预占和同内容副本，不能用差集反推送达。
        confirmed = confirmed_delivery_versions(
            paths, session=ctx.session, target_channels=args.get("target_channels"),
        )
        for path, version in confirmed.items():
            state.receipts[path_key(path)] = version

    async def after_invoke(self, ctx: AgentCallbackContext) -> None:
        await super().after_invoke(ctx)
        state = self._state(ctx)
        if state is None:
            return
        coordinator = round_hold_coordinator(ctx)
        if coordinator.pending:
            # 参与方异常退出等未登记的情况：无条件提交，未登记意图按 RELEASE。
            await coordinator.commit(ctx.session)
        if state.exempt or _is_contract_governed() or getattr(ctx, "exception", None) is not None:
            return
        try:
            undelivered, outdated = await self._candidates(ctx, state)
        except Exception:  # noqa: BLE001 - 清单失败不影响终态
            undelivered, outdated = [], []
        # 只列「判定应交付」或「判定失败」的路径；模型判不应交付的不算未交付。
        wanted = set(state.wanted)
        undelivered = [path for path in undelivered if path in wanted]
        state.undelivered = [
            {"path": path, "reason": REASON_SEND_FAILED if path_key(path) in state.attempted else REASON_NOT_ATTEMPTED}
            for path in undelivered
        ]
        state.undelivered += [{"path": path, "reason": REASON_VERSION_UPDATED} for path in outdated]
        state.notice = undelivered_notice(state.undelivered)


def _stream_type(kind: str) -> str:
    return TODO_CLOSE_DROP_STREAM_TYPE if kind == "drop" else TODO_CLOSE_RELEASE_STREAM_TYPE


def _mark(state: DeliveryState, kind: str, wrote: bool) -> None:
    if wrote:
        state.hold_pending = False
        state.hold_retry = None
    else:
        state.hold_retry = kind


class DeepArtifactDeliveryRail(ArtifactDeliveryGuardRail, ArtifactPostProcessRail):
    """Deep（agent 装配）的产物 rail：检测与守卫同 Flash，署名关闭。

    Deep 默认不挂 TaskExecutionRail，产物检测与回合登记由本类负责；启用了
    TaskExecutionRail 时它排在本类之前，同一文件已登记过的不再重复触发后处理 hook。
    """

    log_prefix = "[DeepArtifactDeliveryRail]"
    _skip_registered_artifacts = True

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        await super().before_invoke(ctx)
        # Deep 默认没有任务 Rail。Flash 的用户正文由 FlashTodoRail 解包并保存，
        # 不能再由公共守卫用含渠道元数据的整条消息覆盖。
        query = getattr(getattr(ctx, "inputs", None), "query", None)
        if isinstance(query, str) and query.strip():
            from jiuwenswarm.agents.harness.common.tools.todo_resume import (
                remember_turn_user_query,
            )

            remember_turn_user_query(ctx.session, query)

    def __init__(self) -> None:
        super().__init__(coauthor_header_enabled=False)


__all__ = ["ArtifactDeliveryGuardRail", "DeepArtifactDeliveryRail", "DeliveryState"]

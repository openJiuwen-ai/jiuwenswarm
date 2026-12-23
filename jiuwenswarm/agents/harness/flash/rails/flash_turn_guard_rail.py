# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""One Flash decision before a root answer is released."""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from openjiuwen.core.foundation.llm import ToolCall, ToolMessage
from openjiuwen.core.single_agent.rail.base import ToolCallInputs

from jiuwenswarm.agents.harness.common.rails.artifact_delivery import (
    DELIVERY_NUDGE_TOOL_NAME, DELIVERY_SUMMARY_EXTRA_KEY, file_version, path_key, send_request_args, send_request_paths,
)
from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import (
    TurnFinalizerRail, _begin_turn, _end_turn, _EXTRA_ARTIFACTS, _EXTRA_TOOL_TRACE,
    _is_contract_governed, _is_work_scratch_artifact,
    _turn_cancelled, get_turn_request, turn_extra,
)
from jiuwenswarm.agents.harness.common.skip_tool_compat import mark_skipped
from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
    _send_file_route_from_session, confirmed_delivery_versions, get_send_file_request_context,
    remember_postprocessed_versions,
)
from jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars import get_effective_request_workspace_dir
from jiuwenswarm.agents.harness.flash.rails.flash_artifact_delivery_rail import (
    DeliveryState, FlashArtifactDeliveryRail,
)

logger = logging.getLogger(__name__)
_RECOVERY_PREFIX = "flash-file-recovery-"


@dataclass
class _Delivery(DeliveryState):
    request_id: str = ""
    recovery_id: str = ""
    versions: dict[str, tuple[int, int]] = field(default_factory=dict)
    channel: str = ""
    workspace: str = ""
    # 只用于本轮提示核对。保留真实发送回执，不把后处理结果登记为另一次发送。
    postprocess_versions: dict[str, tuple[tuple[int, int], tuple[int, int]]] = field(default_factory=dict)

    def matches_delivery(self, path: str) -> bool:
        key = path_key(path)
        sent = self.receipts.get(key)
        current = file_version(path)
        if sent is None or current is None:
            return False
        return sent == current or self.postprocess_versions.get(key) == (sent, current)


def _safe_artifact(path: str, workspace: str) -> bool:
    """Automatic delivery can only use a regular file inside this request's workspace."""
    file = Path(path)
    if not workspace or not file.is_absolute() or _is_work_scratch_artifact(path):
        return False
    try:
        resolved = file.resolve(strict=True)
        return (
            resolved == file and resolved.is_relative_to(Path(workspace).resolve(strict=True))
            and resolved.is_file() and resolved.stat().st_nlink == 1
        )
    except (OSError, RuntimeError, ValueError):
        return False


class FlashTurnGuardRail(FlashArtifactDeliveryRail):
    """Reuse detection and receipts. Only normal, permission-checked tools can deliver files."""

    log_prefix = "[FlashTurnGuardRail]"
    todo = None
    strict_delivery_check = True

    def bind_todo(self, todo):
        self.todo = todo
        todo.turn_guard = self

    async def before_invoke(self, ctx):
        extra = _begin_turn(ctx)
        extra.pop(_EXTRA_ARTIFACTS, None)
        extra.pop(_EXTRA_TOOL_TRACE, None)
        try:
            await super().before_invoke(ctx)
            request_id = (get_turn_request(ctx) or {}).get("request_id") or ""
            workspace = get_effective_request_workspace_dir() or getattr(
                getattr(self.todo, "workspace", None), "root_path", "",
            )
            turn_extra(ctx)[DELIVERY_SUMMARY_EXTRA_KEY] = _Delivery(
                request_id=request_id, workspace=str(workspace or ""),
            )
        except BaseException:
            _end_turn(ctx)
            raise

    async def after_invoke(self, ctx):
        # No model call, no push and no terminal frame after the answer.
        _end_turn(ctx)

    def _active(self, ctx, *, bind=False):
        return self.todo is not None and self.todo.owns_callback(ctx, bind=bind) and not _turn_cancelled()

    async def before_model_call(self, ctx):
        if not self._active(ctx, bind=True) or self._waiting_or_stopped(ctx):
            return
        hold_reply = self.todo.has_open_segments() or bool(self._registered(ctx))
        await self.todo.arm_close(ctx, hold_reply=hold_reply)

    async def after_model_call(self, ctx):
        if self._active(ctx):
            await self.todo.finish_close(ctx, self)

    def final_answer(self, ctx):
        return self._attachable(ctx) and not _turn_cancelled()

    @staticmethod
    def is_recovery(call):
        return str(getattr(call, "id", "") or "").startswith(_RECOVERY_PREFIX)

    @staticmethod
    def _channel(ctx, state):
        route = get_send_file_request_context() or _send_file_route_from_session(ctx.session) or {}
        if not state.request_id or route.get("request_id") != state.request_id:
            return ""
        if route.get("session_id") != ctx.session.get_session_id():
            return ""
        return route.get("channel_id") or ""

    async def before_tool_call(self, ctx):
        inputs = ctx.inputs
        call = getattr(inputs, "tool_call", None)
        if isinstance(inputs, ToolCallInputs) and self.is_recovery(call):
            state = self._state(ctx)
            paths = send_request_paths(inputs.tool_args)
            valid = (
                isinstance(state, _Delivery) and state.recovery_id == call.id
                and self._active(ctx, bind=True) and not self._waiting_or_stopped(ctx)
                and state.channel and state.channel == self._channel(ctx, state)
                and inputs.tool_name == DELIVERY_NUDGE_TOOL_NAME
                and send_request_args(inputs.tool_args) == {"abs_file_path_list": list(state.versions)}
                and paths and all(
                    _safe_artifact(p, state.workspace) and file_version(p) == state.versions.get(p) for p in paths
                )
            )
            if not valid:
                mark_skipped(ctx)
                message = "文件版本或请求已变化，未确认交付，请勿声称发送成功。"
                inputs.tool_result = message
                inputs.tool_msg = ToolMessage(content=message, tool_call_id=call.id)
                return
            state.recovery_id = ""
        if self.todo is not None and not self._active(ctx, bind=True):
            return
        if isinstance(inputs, ToolCallInputs) and inputs.tool_name == DELIVERY_NUDGE_TOOL_NAME:
            state = self._state(ctx)
            if state is not None:
                state.attempted.update(path_key(p) for p in send_request_paths(inputs.tool_args))
        await super().before_tool_call(ctx)

    async def _post_process_artifacts(self, ctx, session_id, tool_name, paths):
        if tool_name != DELIVERY_NUDGE_TOOL_NAME:
            return await super()._post_process_artifacts(ctx, session_id, tool_name, paths)

        # 旧文件被去重时不能再次加标，否则下一轮又会得到一个未登记的版本。
        state = self._state(ctx)
        targets = send_request_args(ctx.inputs.tool_args).get("target_channels")
        confirmed = confirmed_delivery_versions(paths, session=ctx.session, target_channels=targets)
        before = {p: v for p, v in confirmed.items() if file_version(p) == v}
        if not before or not isinstance(state, _Delivery):
            return False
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

    async def after_tool_call(self, ctx):
        if self.todo is not None and not self._active(ctx):
            return
        await super().after_tool_call(ctx)
        if isinstance(ctx.inputs, ToolCallInputs):
            TurnFinalizerRail.record_tool_trace(ctx)

    @staticmethod
    def _recovery_paths(wanted, missing, state, versions):
        eligible = []
        for path in wanted:
            if path not in missing or path_key(path) in state.attempted:
                continue
            if not _safe_artifact(path, state.workspace):
                continue
            version = versions[path]
            if version is not None and file_version(path) == version:
                eligible.append(path)
        return eligible

    def _can_recover(self, ctx, gate, state):
        if state.versions or not gate.held:
            return False
        return self._send_tool_available(ctx) and self.todo.has_rounds_to_close_and_reply(ctx)

    async def check_delivery(self, ctx, gate):
        state = self._state(ctx)
        if not isinstance(state, _Delivery) or not self.final_answer(ctx) or _is_contract_governed():
            return False
        if not self._registered(ctx):
            return False
        candidates, outdated = await self._candidates(ctx, state)
        response = ctx.inputs.response
        # A second answer may include new artifacts. Keep the first decision for the
        # files already attempted and require a matching receipt, even if the model
        # subsequently changes its mind about delivery.
        candidates = [p for p in candidates if p not in state.versions]
        versions = {p: file_version(p) for p in candidates}
        wanted = []
        missing = set()
        if candidates:
            check = await self._judge(ctx, candidates)
            if not self._active(ctx) or not self.final_answer(ctx):
                return False
            if check is None:
                logger.warning("Flash delivery decision unavailable request=%s", state.request_id)
                # Registration alone cannot establish delivery intent or authorize a retry.
                known = state.attempted.union(path_key(p) for p in state.wanted)
                wanted = [p for p in candidates if path_key(p) in known]
            elif not check.exempt:
                wanted = check.wanted(candidates)
                missing = set(check.deliver).intersection(check.missing)

        # A missing receipt is not a negative acknowledgement. Never resend a timed-out,
        # denied, in-flight or previously attempted delivery on a guessed route.
        channel = self._channel(ctx, state)
        eligible = self._recovery_paths(wanted, missing, state, versions)
        if eligible and channel and self._can_recover(ctx, gate, state):
            call = ToolCall(
                id=_RECOVERY_PREFIX + uuid.uuid4().hex[:12], type="function", name=DELIVERY_NUDGE_TOOL_NAME,
                arguments=json.dumps({"abs_file_path_list": eligible}, ensure_ascii=False),
            )
            if await gate.replace_with_delivery(ctx.session, response, call):
                state.wanted = wanted
                state.versions = {p: versions[p] for p in eligible}
                state.channel = channel
                state.recovery_id = call.id
                logger.info("Flash file recovery request=%s count=%d", state.request_id, len(eligible))
                return True

        unresolved = [
            p for p in dict.fromkeys([*state.versions, *wanted, *outdated])
            if not state.matches_delivery(p)
        ]
        if unresolved:
            names = "、".join(Path(p).name for p in unresolved)
            suffix = f"\n\n以下文件尚未确认送达：{names}。"
            if suffix.strip() not in response.content:
                await self.todo.append_answer_suffix(ctx, suffix)
            logger.warning("Flash file delivery unconfirmed request=%s count=%d", state.request_id, len(unresolved))
        return False

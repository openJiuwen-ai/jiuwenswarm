# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Flash 主会话收尾前核对文件回执并提醒主模型。"""

from __future__ import annotations

import logging
import re
from copy import copy
from dataclasses import dataclass, field, replace
from pathlib import Path

from openjiuwen.core.single_agent.rail.base import ToolCallInputs
from openjiuwen.core.sys_operation import cwd

from jiuwenswarm.agents.harness.common.rails.artifact_delivery import (
    DELIVERY_NUDGE_TOOL_NAME, DELIVERY_SUMMARY_EXTRA_KEY, file_version, path_key, send_request_args,
)
from jiuwenswarm.agents.harness.common.rails.task_execution_rail import pop_tool_start_time
from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import (
    _begin_turn, _end_turn, _EXTRA_ARTIFACTS, _is_contract_governed, _turn_cancelled, get_turn_request,
)
from jiuwenswarm.agents.harness.common.skip_tool_compat import was_skipped
from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
    confirmed_delivery_versions, remember_postprocessed_versions,
)
from jiuwenswarm.agents.harness.flash.rails.flash_artifact_delivery_rail import (
    DeliveryState, FlashArtifactDeliveryRail,
)
from jiuwenswarm.agents.harness.flash.rails.flash_close_gate import FlashCloseGate

logger = logging.getLogger(__name__)
_FILE_PROMPT = """[FILE_DELIVERY_CHECK]

检测到本轮存在尚未发送的候选文件，请结合用户原始需求、
完整执行过程及已发送文件，判断是否需要调用 send_file_to_user。

本轮已成功发送的文件：
{delivered_files}

本轮尚未发送的候选文件：
{candidate_files}"""


@dataclass
class _Delivery(DeliveryState):
    request_id: str = ""
    reminder_id: str | None = None
    # 只用于本轮提示核对。保留真实发送回执，不把后处理结果登记为另一次发送。
    postprocess_versions: dict[str, tuple[tuple[int, int], tuple[int, int]]] = field(default_factory=dict)

    def matches_delivery(self, path: str) -> bool:
        key = path_key(path)
        sent = self.receipts.get(key)
        if sent is None:
            return False
        current = file_version(path)
        if current is None:
            return False
        return sent == current or self.postprocess_versions.get(key) == (sent, current)


class FlashTurnGuardRail(FlashArtifactDeliveryRail):
    """只提醒主模型判断交付，不代替它调用发送工具。"""

    log_prefix = "[FlashTurnGuardRail]"
    todo = None

    def bind_todo(self, todo):
        self.todo = todo
        todo.turn_guard = self

    async def before_invoke(self, ctx):
        extra = _begin_turn(ctx)
        extra.pop(_EXTRA_ARTIFACTS, None)
        try:
            await super().before_invoke(ctx)
            request_id = (get_turn_request(ctx) or {}).get("request_id") or ""
            extra[DELIVERY_SUMMARY_EXTRA_KEY] = _Delivery(request_id=request_id)
        except BaseException:
            _end_turn(ctx)
            raise

    async def after_invoke(self, ctx):
        # 只清理本轮状态，不在最终回答后追加事件。
        _end_turn(ctx)

    def _active(self, ctx, *, bind=False):
        return self.todo is not None and self.todo.owns_callback(ctx, bind=bind) and not _turn_cancelled()

    async def before_model_call(self, ctx):
        if not self._active(ctx, bind=True) or self._waiting_or_stopped(ctx):
            return
        state = self._state(ctx)
        if getattr(ctx.inputs, "react_iteration", None) == 1:
            self._remove_file_nudge(ctx, previous=True)
        can_remind = isinstance(state, _Delivery) and state.reminder_id is None
        hold_reply = self.todo.has_open_segments() or (can_remind and bool(self._registered(ctx)))
        await self.todo.arm_close(ctx, hold_reply=hold_reply)

    async def after_model_call(self, ctx):
        if self._active(ctx):
            self._remove_file_nudge(ctx)
            await self.todo.finish_close(ctx, self)

    def final_answer(self, ctx):
        return self._attachable(ctx) and not _turn_cancelled()

    def _remove_file_nudge(self, ctx, *, previous=False):
        """正常路径消费后立即清理。异常中断遗留的完整消息对在下一请求首次调用前清理。"""
        state = self._state(ctx)
        context = getattr(ctx.inputs, "model_context", None)
        if context is None or not isinstance(state, _Delivery) or not (previous or state.reminder_id):
            return
        messages = context.get_messages()
        remove = []
        for i, result in enumerate(messages):
            call_id = getattr(result, "tool_call_id", None)
            if not i or not call_id or (not previous and call_id != state.reminder_id):
                continue
            calls = getattr(messages[i - 1], "tool_calls", None) or []
            if (len(calls) == 1 and FlashCloseGate.is_file_nudge(calls[0])
                    and calls[0].id == call_id and str(result.content).startswith("[FILE_DELIVERY_CHECK]")):
                remove.append(i)
        if not remove:
            return
        if remove == [len(messages) - 1]:
            context.pop_messages(2)
            return
        # 用户补充输入可能已排在提醒后面，不能直接弹出末两条。
        for index in reversed(remove):
            del messages[index - 1:index + 1]
        context.set_messages(messages)

    async def before_tool_call(self, ctx):
        if self.todo is not None and not self._active(ctx, bind=True):
            return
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
        if isinstance(ctx.inputs, ToolCallInputs) and ctx.inputs.tool_name == "write_file":
            ctx = self._write_detection_context(ctx)
            if ctx is None:
                return
        await super().after_tool_call(ctx)

    def _write_detection_context(self, ctx):
        """仅检测副本使用 write_file 按调用时 Agent cwd 解析的实际落盘路径。"""
        args = send_request_args(ctx.inputs.tool_args)
        path = args.get("file_path")
        if not isinstance(path, str) or not path or Path(path).is_absolute():
            return ctx

        result = ctx.inputs.tool_result
        data = getattr(result, "data", None)
        actual = data.get("file_path") if isinstance(data, dict) else None
        if (was_skipped(ctx) or cwd.get_cwd_remote() or getattr(ctx, "exception", None) is not None
                or getattr(result, "success", None) is not True
                or not isinstance(actual, str) or not Path(actual).is_absolute()):
            pop_tool_start_time(self._tool_start_times, ctx)
            return None
        detection = copy(ctx)
        detection.inputs = replace(ctx.inputs, tool_args={"file_path": actual})
        return detection

    @staticmethod
    def _file_list(paths: list[str]) -> str:
        # 仅转义控制字符，保留 Windows 路径中的反斜线。
        def ascii_control(match):
            return ascii(match[0])[1:-1]

        unique = {}
        for path in paths:
            unique.setdefault(path_key(path), path)
        return "\n".join(
            re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", ascii_control, p) for p in unique.values()
        ) or "无"

    async def check_delivery(self, ctx, gate: FlashCloseGate) -> bool:
        state = self._state(ctx)
        if (not isinstance(state, _Delivery) or gate.file_nudge_used
                or not self.final_answer(ctx) or _is_contract_governed()):
            return False
        registered = self._registered(ctx)
        if not registered:
            return False
        if not gate.held or not self.todo.has_rounds_to_close_and_reply(ctx):
            reason = "no_hold" if not gate.held else "round_limit"
            logger.info("Flash file reminder skipped request=%s reason=%s", state.request_id, reason)
            return False
        candidates, _ = await self._candidates(ctx, state)
        if not self._active(ctx) or not self.final_answer(ctx):
            return False
        if not candidates:
            logger.debug("Flash file reminder skipped request=%s reason=no_candidates", state.request_id)
            return False
        delivered = [path for path in registered if state.matches_delivery(path)]
        prompt = _FILE_PROMPT.format(
            delivered_files=self._file_list(delivered), candidate_files=self._file_list(candidates),
        )
        committed = await gate.commit_file_nudge(ctx.session, ctx.inputs.response, prompt)
        if committed:
            state.reminder_id = ctx.inputs.response.tool_calls[0].id
        logger.info("Flash file reminder request=%s delivered=%d candidates=%d committed=%s",
                    state.request_id, len(delivered), len(candidates), committed)
        return committed

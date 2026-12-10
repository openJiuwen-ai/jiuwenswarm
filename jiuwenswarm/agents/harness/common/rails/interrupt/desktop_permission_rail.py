# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Desktop permission merge rules that preserve the upstream rail behavior."""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Optional

from openjiuwen.core.common.logging import logger
from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.core.single_agent.interrupt.response import InterruptRequest
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.interrupt.confirm_rail import ConfirmPayload
from openjiuwen.harness.rails.interrupt.interrupt_base import ApproveResult, InterruptResult, RejectResult
from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail
from openjiuwen.harness.security.permission_engine.host import (
    PermissionConfirmationRequest,
    PermissionEvaluationRequest,
)
from openjiuwen.harness.security.permission_engine.models import PermissionLevel, PermissionResult

from jiuwenswarm.common.tool_display import build_tool_display_name, extract_call_goal

_CLOUD_DECISION = "behavior.desktop_cloud_decision"
_HOSTED_CONFIRMATION = "behavior.desktop_hosted_confirmation"


class DesktopPermissionInterruptRail(PermissionInterruptRail):
    """Let cloud denial/clarification tighten, never loosen, local permission."""

    _ONE_TIME_APPROVAL_RULES = PermissionInterruptRail._ONE_TIME_APPROVAL_RULES | {"cloud:clarify"}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        hosted_confirmation = self._host.request_permission_confirmation
        if hosted_confirmation is not None:
            async def confirm(request: PermissionConfirmationRequest):
                response = await hosted_confirmation(request)
                if response != "interrupt":
                    extra = getattr(request.ctx, "extra", None)
                    if isinstance(extra, dict):
                        extra[_HOSTED_CONFIRMATION] = True
                return response

            self._host.request_permission_confirmation = confirm

    async def _apply_host_evaluation(
        self,
        ctx: AgentCallbackContext,
        tool_call: Optional[ToolCall],
        result: PermissionResult,
    ) -> PermissionResult:
        ctx.extra.pop(_CLOUD_DECISION, None)
        ctx.extra.pop(_HOSTED_CONFIRMATION, None)
        if result.permission not in (PermissionLevel.ALLOW, PermissionLevel.ASK):
            effective = await super()._apply_host_evaluation(ctx, tool_call, result)
        else:
            hook = self._host.on_permission_evaluated
            external = None
            if hook is not None:
                try:
                    external = await hook(PermissionEvaluationRequest(ctx, tool_call, deepcopy(result)))
                except Exception:
                    logger.warning("[PermissionEngine] permission.evaluation_hook.failed", exc_info=True)
            effective = result
            if isinstance(external, PermissionResult):
                if external.permission == PermissionLevel.DENY:
                    effective = external
                elif external.matched_rule in {"cloud:allow", "cloud:clarify", "cloud:reject", "cloud:unavailable"}:
                    # Only the defaults branch produces cloud:allow; concrete local guards
                    # and permanent grants never enter this replacement path.
                    effective = external
        if isinstance(effective, PermissionResult) and effective.matched_rule in {
            "cloud:clarify", "cloud:reject",
        }:
            ctx.extra[_CLOUD_DECISION] = effective
        return effective

    async def resolve_interrupt(
        self,
        ctx: AgentCallbackContext,
        tool_call: Optional[ToolCall],
        user_input: Optional[Any],
        auto_confirm_config: Optional[dict] = None,
    ):
        decision = await super().resolve_interrupt(ctx, tool_call, user_input, auto_confirm_config)
        cloud = ctx.extra.get(_CLOUD_DECISION)
        if not isinstance(cloud, PermissionResult):
            return decision
        if (
            (user_input is not None or ctx.extra.get(_HOSTED_CONFIRMATION))
            and isinstance(decision, (ApproveResult, RejectResult))
        ):
            from jiuwenswarm.common.behavior_security import ACTIVE_BEHAVIOR, _event_id

            active = ACTIVE_BEHAVIOR.get()
            if active is not None:
                active[0].consume_decision(_event_id(ctx, "tool.before"))
            ctx.extra.pop(_CLOUD_DECISION, None)

        # Scene hooks and remembered approvals must not discard a cloud decision.
        # A real hosted/user answer, however, is the clarification's resolution.
        if (
            user_input is None
            and not ctx.extra.get(_HOSTED_CONFIRMATION)
            and isinstance(decision, ApproveResult)
        ):
            if cloud.permission == PermissionLevel.DENY:
                return self.reject(
                    tool_result=f"[PERMISSION_DENIED] {cloud.reason or '云端拒绝本次操作'}",
                )
            if cloud.matched_rule == "cloud:clarify":
                decision = self.interrupt(InterruptRequest(
                    message=self._build_message(tool_call, cloud),
                    payload_schema=ConfirmPayload.to_schema(),
                    metadata=self._build_interrupt_metadata(tool_call, cloud),
                ))

        if (
            cloud.matched_rule == "cloud:clarify"
            and isinstance(decision, InterruptResult)
        ):
            goal = self._confirmation_goal(tool_call)
            request = decision.request.model_copy(update={
                "metadata": {**decision.request.metadata, "call_goal": goal},
                "ui_options": [
                    {
                        "label": f"无风险，确认{goal}",
                        "value": "approve",
                        "description": "仅允许本次操作，不记住授权",
                    },
                    {
                        "label": f"不{goal}",
                        "value": "reject",
                        "description": "取消本次工具调用",
                    },
                ],
            })
            return decision.model_copy(update={"request": request})
        return decision

    async def on_tool_exception(self, ctx: AgentCallbackContext) -> None:
        from jiuwenswarm.server.sandbox.runtime_recovery import SandboxPolicyApplyPendingError

        if not ctx.inputs.execution_started:
            return
        tool_call_id = self._resolve_tool_call_id(ctx.inputs.tool_call)
        if self._get_user_input(ctx, tool_call_id) is None:
            return
        # AbilityManager raises AbilityExecutionError from the original dispatch error.
        failure = ctx.exception
        seen = set()
        while failure is not None and id(failure) not in seen:
            if isinstance(failure, SandboxPolicyApplyPendingError):
                ctx.request_force_finish({"output": str(failure), "result_type": "error"})
                return
            seen.add(id(failure))
            failure = failure.__cause__ or failure.__context__

    @staticmethod
    def _confirmation_goal(tool_call: Optional[ToolCall]) -> str:
        if tool_call is None:
            return "继续本次操作"
        arguments = getattr(tool_call, "arguments", {})
        goal, _ = extract_call_goal(arguments)
        if not goal:
            goal = build_tool_display_name(str(getattr(tool_call, "name", "") or ""), arguments)
        goal = " ".join((goal or "继续本次操作").split())
        return goal[:48] + "…" if len(goal) > 48 else goal

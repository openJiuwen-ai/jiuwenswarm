# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Route ordinary child tool approvals through the active Web parent invocation."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from weakref import WeakValueDictionary

from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.execution_subject import ExecutionSubject, current_execution_subject
from openjiuwen.harness.security import PermissionConfirmResponse
from openjiuwen.harness.security.skill_authorization.subagent_approval_registry import (
    SubagentApprovalCancelled,
    SubagentApprovalCapacityError,
    SubagentApprovalKind,
    SubagentApprovalRequest,
    SubagentApprovalTimeout,
    get_subagent_approval_registry,
)

from jiuwenswarm.agents.harness.common.rails.interrupt.permission_options import (
    ALLOW_ONCE, ALWAYS_ALLOW, SESSION_ALLOW,
)
from jiuwenswarm.agents.harness.common.rails.permissions.reviewer_redaction import sanitize_permission_ui_payload
from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import TOOL_PERMISSION_CHANNEL_ID
from jiuwenswarm.agents.harness.common.rails.subagent_permission_rail import format_tool_args_preview
from jiuwenswarm.agents.harness.common.rails.subagent_skill_authorization_rail import (
    build_context_expiry_sender, emit_subagent_approval,
)
from jiuwenswarm.common.i18n import t, to_runtime_language
from jiuwenswarm.runtime.run_permissions import RUN_PERMISSIONS

logger = logging.getLogger(__name__)


def resolved_runtime_language() -> str:
    """Use the parent session language, falling back to the configured preference."""
    from jiuwenswarm.enterprise.config.preferred_language import configured_preferred_language, session_turn_language

    return to_runtime_language(session_turn_language() or configured_preferred_language()) or "en"


class SubagentToolApprovals:
    """Track the parent stream and serialize concurrent requests from each child."""

    def __init__(self) -> None:
        self.session_id: str | None = None
        self.bound_channel_id = ""
        self._parent_channel: str | None = None
        self._turn: AgentCallbackContext | None = None
        self._language = "en"
        self._scope_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._requests: dict[asyncio.Task[PermissionConfirmResponse], AgentCallbackContext] = {}

    @property
    def is_web_channel(self) -> bool:
        # A persistent child can still have the channel from the turn that spawned it.
        if self._parent_channel is not None and self._parent_channel != "web":
            return False
        return (TOOL_PERMISSION_CHANNEL_ID.get() or self._parent_channel or self.bound_channel_id) == "web"

    def bind_turn(self, ctx: AgentCallbackContext) -> None:
        subject = current_execution_subject()
        if not self.session_id or (subject is not None and subject.kind == "subagent"):
            return
        session = ctx.session
        session_id = getattr(session, "get_session_id", None)
        if not callable(session_id) or session_id() != self.session_id:
            return
        self._parent_channel = TOOL_PERMISSION_CHANNEL_ID.get() or self.bound_channel_id
        if self._parent_channel == "web" and callable(getattr(session, "write_stream", None)):
            self._turn = ctx
            self._language = resolved_runtime_language()
        else:
            self._turn = None

    async def release_turn(self, ctx: AgentCallbackContext) -> None:
        if self._turn is ctx:
            self._turn = None
        requests = [task for task, owner in self._requests.items() if owner is ctx]
        for task in requests:
            task.cancel()
        if requests:
            # Let the registry withdraw displayed cards before the parent stream closes.
            await asyncio.gather(*requests, return_exceptions=True)

    async def ask(
        self, subject: ExecutionSubject, tool_call: ToolCall, args: dict[str, Any],
        metadata: dict[str, Any], *, single_use: bool,
    ) -> PermissionConfirmResponse:
        turn = self._turn
        language = self._language
        if turn is None or not all((self.session_id, subject.session_id, tool_call.id)):
            return PermissionConfirmResponse(
                approved=False, feedback=t("permission.subagent.unavailable", language=language),
            )

        task = asyncio.create_task(
            self._ask_in_turn(turn, language, subject, tool_call, args, metadata, single_use)
        )
        self._requests[task] = turn
        try:
            return await task
        except asyncio.CancelledError:
            caller = asyncio.current_task()
            if caller is not None and caller.cancelling():
                raise
            return PermissionConfirmResponse(
                approved=False, feedback=t("permission.subagent.cancelled", language=language),
            )
        finally:
            self._requests.pop(task, None)

    async def _ask_in_turn(
        self, turn: AgentCallbackContext, language: str, subject: ExecutionSubject, tool_call: ToolCall,
        args: dict[str, Any], metadata: dict[str, Any], single_use: bool,
    ) -> PermissionConfirmResponse:
        from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
            default_permission_options, single_use_permission_options,
        )

        def denied(key: str) -> PermissionConfirmResponse:
            return PermissionConfirmResponse(approved=False, feedback=t(key, language=language))

        # The registry serializes display per session and admits one request per child.
        scope = subject.session_id
        lock = self._scope_locks.setdefault(scope, asyncio.Lock())
        async with lock:
            if self._turn is not turn or self._scope_locks.get(scope) is not lock:
                return denied("permission.subagent.cancelled")
            options = default_permission_options(language)
            if single_use or RUN_PERMISSIONS.get() is not None:
                options = single_use_permission_options(options)

            displayed: SubagentApprovalRequest | None = None
            send_expiry = build_context_expiry_sender(lambda: turn.session)

            async def expire(request: SubagentApprovalRequest, reason: str) -> None:
                nonlocal displayed
                displayed = None
                await send_expiry(request, reason)

            async def send(request: SubagentApprovalRequest) -> None:
                nonlocal displayed
                if self._turn is not turn:
                    raise RuntimeError("Parent approval stream unavailable")
                question = t(
                    "permission.subagent.question", language=language,
                    agent=subject.display_name or subject.subject_id, tool=tool_call.name,
                    arguments=format_tool_args_preview(tool_call.name, sanitize_permission_ui_payload(args)),
                )
                rule = metadata.get("matched_rule")
                if rule:
                    question += t(
                        "permission.subagent.rule", language=language, rule=sanitize_permission_ui_payload(rule),
                    )
                displayed = request
                await emit_subagent_approval(
                    turn.session, request,
                    header=t("permission.subagent.title", language=language, tool=tool_call.name),
                    question=question, options=options,
                )

            try:
                answers = await get_subagent_approval_registry().request(
                    kind=SubagentApprovalKind.TOOL_PERMISSION, session_id=self.session_id,
                    agent_scope_id=scope, tool_call_id=tool_call.id, payload={"channel_id": "web"}, sender=send,
                    expiry_sender=expire, timeout=120.0,
                )
            except (asyncio.CancelledError, SubagentApprovalCancelled) as exc:
                # Cancellation can arrive after delivery but before the registry starts its answer timer.
                if isinstance(exc, SubagentApprovalCancelled):
                    # A registry scope cancellation also withdraws its calls waiting for admission.
                    self._scope_locks.pop(scope, None)
                if displayed is not None:
                    try:
                        await asyncio.wait_for(expire(displayed, "cancelled"), timeout=1.0)
                    except asyncio.TimeoutError:
                        logger.warning("Timed out withdrawing delegated approval for %s", scope)
                if isinstance(exc, asyncio.CancelledError):
                    raise
                return denied("permission.subagent.cancelled")
            except SubagentApprovalTimeout:
                return denied("permission.subagent.timeout")
            except SubagentApprovalCapacityError:
                return denied("permission.subagent.busy")
            except Exception:
                logger.warning("Delegated tool approval delivery failed for %s", tool_call.name, exc_info=True)
                return denied("permission.subagent.unavailable")

        if not (isinstance(answers, list) and len(answers) == 1 and isinstance(answers[0], dict)):
            return denied("permission.subagent.rejected")
        selected = answers[0].get("selected_options")
        for option in options:
            action = option["value"]
            if selected == [action] and action in (ALLOW_ONCE, SESSION_ALLOW, ALWAYS_ALLOW):
                return PermissionConfirmResponse(
                    approved=True, auto_confirm=action != ALLOW_ONCE, persist_allow=action == ALWAYS_ALLOW,
                )
        return denied("permission.subagent.rejected")

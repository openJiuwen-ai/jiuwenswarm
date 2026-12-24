"""Reuse permission cards/answer validation without restarting the active tool."""

from enum import Enum

from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail
from openjiuwen.harness.security.permission_engine.approve.operation_grants import scope_options

from jiuwenswarm.server.runtime.runtime_guard_bridge import APPROVALS, RuntimeApprovalRequests
from jiuwenswarm.server.runtime.runtime_guard_policy import resource_source, single_dll_execution
from jiuwenswarm.server.runtime.runtime_guard_prompt import runtime_permission_prompt
from jiuwenswarm.agents.harness.common.rails.interrupt.permission_prompt import (
    permission_approval_options, permission_scope_hint,
)


def approval_card(event: dict) -> dict:
    """Expose persistence only when the owning host supplies the save chain."""
    resource = event["resource"]
    subject = {key: value for key, value in resource.items() if key not in {"can_remember", "git_replay"}}
    subject.setdefault("kind", "file")
    presentation = event.get("presentation") or runtime_permission_prompt(subject)
    question = presentation["message"]
    can_remember = event["resource"].get("can_remember", False)
    scopes = scope_options(subject) if can_remember else []
    if single_dll_execution(subject):
        scopes = [scope for scope in scopes if scope["value"] == "exact"]
    options = permission_approval_options(can_remember=can_remember, with_values=True)
    if resource.get("git_replay"):
        scopes = [scope for scope in scopes if scope["value"] == "exact"]
        options = [option for option in options if option["value"] != "always_allow"]
        for option in options:
            if option["value"] == "session_allow":
                option["description"] = "同一会话原样重跑这条 Git 命令时，可复用对该程序的批准。"
        question += "\n\n> 本次允许仅对当前执行有效。选择会话内记住后，同一会话原样重跑可复用批准。"
    else:
        question += "\n\n" + permission_scope_hint(scopes, can_remember=can_remember)
    return {
        "event_type": "chat.ask_user_question", "request_id": event["request_id"],
        "session_id": event.get("session_id"),
        "source": "permission_interrupt",
        "questions": [{
            "question": question, "header": presentation["title"], "multi_select": False,
            "tool_call_id": event["tool_call_id"], "tool_name": resource_source(subject),
            # Desktop renders the goal in its title and does not render the
            # generic question body. Keep the authenticated subject unchanged.
            # Avoid the goal decoder interpreting Windows path components
            # such as backslash+t as escaped control characters.
            "tool_args": {**event["resource"], "call_goal": presentation["call_goal"]},
            "authorization_scopes": scopes,
            "options": options,
        }],
    }


class RuntimeReplyStatus(Enum):
    ACCEPTED = "accepted"
    INVALID = "RUNTIME_APPROVAL_NOT_ACCEPTED"
    EXPIRED = "RUNTIME_APPROVAL_EXPIRED"


def resolve_runtime_reply(session_id: str, params: dict,
                          approvals: RuntimeApprovalRequests = APPROVALS) -> RuntimeReplyStatus | None:
    """Report whether the reply was accepted, retryable, or bound to an expired card."""
    request_id = params.get("request_id")
    if not isinstance(request_id, str) or not request_id.startswith("dll-runtime:"):
        return None
    if not approvals.is_pending(session_id, request_id):
        return RuntimeReplyStatus.EXPIRED
    answers = params.get("answers")
    if (params.get("source") != "permission_interrupt" or not isinstance(answers, list)
            or len(answers) != 1 or not isinstance(answers[0], dict)):
        return RuntimeReplyStatus.INVALID
    answer = answers[0]
    selected = answer.get("selected_options")
    if not isinstance(selected, list) or len(selected) != 1 or not isinstance(selected[0], str):
        return RuntimeReplyStatus.INVALID
    # Keep the existing frontend answer parser and ConfirmPayload validation.
    from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
    # Existing host parser has no public equivalent; share it without changing
    # the ordinary interruption API in this integration slice.
    # pylint: disable-next=protected-access
    interactive = JiuWenSwarm._build_interactive_input_from_answers(
        request_id, answers, "permission_interrupt",
    )
    parsed = PermissionInterruptRail.parse_confirm_payload(interactive.user_inputs.get(request_id))
    if parsed is None:
        return RuntimeReplyStatus.INVALID
    if approvals.resolve(session_id, request_id, parsed):
        return RuntimeReplyStatus.ACCEPTED
    return RuntimeReplyStatus.EXPIRED

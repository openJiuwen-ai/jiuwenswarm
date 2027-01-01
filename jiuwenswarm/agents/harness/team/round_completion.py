# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Team round facts shared by interactive and bounded execution owners."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

_LEADER_PLACEHOLDER_MARKERS = (
    "最终报告即将生成",
    "Integration 阶段进行中",
    "整合阶段进行中",
)


def is_leader_placeholder_text(text: str) -> bool:
    normalized = str(text or "").strip()
    if not normalized:
        return True
    return any(marker in normalized for marker in _LEADER_PLACEHOLDER_MARKERS)


def _is_leader_event(event: dict[str, Any]) -> bool:
    """Only the leader can supply the round result or own a blocking tool call."""
    role = str(event.get("role") or "").strip().lower()
    if role == "teammate":
        return False
    return not str(event.get("member_name") or "").strip()


def _leader_tool_payload(event: dict[str, Any]) -> dict[str, Any]:
    # ``tool_update`` mirrors the same nesting web clients normalize, so its
    # id and status must be resolved from the nested payload as well.
    for key in ("tool_call", "tool_result", "tool_update"):
        nested = event.get(key)
        if isinstance(nested, dict):
            return nested
    return event


def _leader_tool_call_id(event: dict[str, Any]) -> str:
    """Resolve the tool_call id from the same fields the web client normalizes."""
    payload = _leader_tool_payload(event)
    for container, key in (
        (payload, "id"),
        (payload, "tool_call_id"),
        (payload, "toolCallId"),
        (event, "tool_call_id"),
        (event, "toolCallId"),
    ):
        value = str(container.get(key) or "").strip()
        if value:
            return value
    return ""


# Statuses that mean the call will not run any longer. A ``chat.tool_update``
# without one of these is a progress ping and keeps the call open.
_TOOL_TERMINAL_STATUSES = frozenset(
    {
        "completed",
        "complete",
        "success",
        "succeeded",
        "finished",
        "failed",
        "failure",
        "error",
        "timeout",
        "timed_out",
        "cancelled",
        "canceled",
    }
)


def _tool_update_is_running(event: dict[str, Any]) -> bool:
    payload = _leader_tool_payload(event)
    status = str(payload.get("status") or event.get("status") or "").strip().lower()
    return status not in _TOOL_TERMINAL_STATUSES


def _extract_workflow_summary(event: dict[str, Any]) -> str:
    workflow = event.get("workflow")
    if not isinstance(workflow, dict):
        return ""
    summary = workflow.get("summary")
    if isinstance(summary, str) and summary.strip():
        return summary.strip()
    result = workflow.get("result")
    if isinstance(result, str) and result.strip():
        return result.strip()
    return ""


@dataclass(slots=True)
class TeamRoundCompletion:
    """Observe a single round. Scheduling, ownership and release stay with the caller."""

    leader_text: str = ""
    leader_final_seen: bool = False
    workflow_started: bool = False
    workflow_completed: bool = False
    workflow_statuses: dict[str, str] = field(default_factory=dict)
    workflow_text: str = ""
    leader_final_after_workflow: bool = False
    team_round_completed: bool = False
    tasks_ever_created: bool = False
    awaiting_user_input: bool = False
    permission_pending: bool = False
    open_team_tasks: set[str] = field(default_factory=set)
    closed_team_tasks: set[str] = field(default_factory=set)
    active_team_members: set[str] = field(default_factory=set)
    open_leader_tool_calls: set[str] = field(default_factory=set)
    addressed_members: set[str] = field(default_factory=set)
    member_reply_seen: bool = False

    def on_new_user_input(self) -> None:
        """Invalidate answers to the previous input without losing in-flight work."""
        self.awaiting_user_input = False
        self.permission_pending = False
        self.leader_final_seen = False
        self.leader_text = ""
        self.leader_final_after_workflow = False
        self.addressed_members.clear()
        self.member_reply_seen = False

    def _has_in_flight_work(self) -> bool:
        """Whether work still running on this round blocks a synthesized terminal."""
        return (
            "running" in self.workflow_statuses.values()
            or bool(self.open_team_tasks)
            or bool(self.active_team_members)
            or bool(self.open_leader_tool_calls)
        )

    def _invalidate_round_final(self) -> None:
        self.leader_final_seen = False
        self.leader_final_after_workflow = False

    def can_complete(self) -> bool:
        """Return whether a result can close the round without a native terminal."""
        if self.permission_pending or self._has_in_flight_work():
            return False
        if self.workflow_completed and self.leader_final_after_workflow:
            return True
        if self.team_round_completed and (self.leader_text or self.workflow_text):
            return True
        return (
            not self.workflow_started
            and not self.open_team_tasks
            and not self.active_team_members
            and self.leader_final_seen
            and bool(self.leader_text)
        )

    def should_wait_for_delegation(self) -> bool:
        """Allow a solo leader to delegate after an apparent final."""
        return (
            self.can_complete()
            and not self.workflow_started
            and not self.tasks_ever_created
            and not self.active_team_members
            and self.leader_final_seen
        )

    def can_claim_idle(self) -> bool:
        """Require work on this round before accepting an ambiguous idle (#7303)."""
        # A question can claim idle only after all team tasks settle (#7920).
        if "running" in self.workflow_statuses.values():
            return False
        if self.awaiting_user_input:
            return not self.open_team_tasks
        if self.open_team_tasks or self.open_leader_tool_calls or self.active_team_members:
            return False
        return self.leader_final_seen or self.tasks_ever_created or self.member_reply_seen

    def observe_interactive(self, event: dict[str, Any], *, track_permissions: bool) -> None:
        """Track idle ownership for questions separately from blocking automatic completion."""
        self.observe(event)
        kind = str(event.get("event_type") or "")
        role = str(event.get("role") or "").strip().lower()
        if kind == "chat.ask_user_question":
            self.awaiting_user_input = True
        elif kind == "chat.ask_user_question_expired" or (
            role != "teammate"
            and kind in {
                "chat.delta",
                "chat.reasoning",
                "chat.tool_call",
                "chat.final",
            }
        ):
            self.awaiting_user_input = False
        if track_permissions:
            if kind == "chat.ask_user_question" or "permission" in kind:
                self.permission_pending = True
            elif kind in {
                "chat.delta",
                "chat.reasoning",
                "chat.tool_call",
                "chat.tool_result",
                "chat.final",
            }:
                self.permission_pending = False

    def observe(self, event: dict[str, Any]) -> None:
        """Apply a normalized Team event without scheduling or publishing anything."""
        kind = event.get("event_type")
        nested = event.get("event")
        if kind == "workflow.updated" and isinstance(event.get("workflow"), dict):
            workflow = event["workflow"]
            self.workflow_started = True
            status = str(workflow.get("status") or "").strip().lower()
            run_id = str(workflow.get("id") or "").strip()
            if run_id and status in {
                "running",
                "paused",
                "completed",
                "failed",
                "stopped",
                "cancelled",
                "canceled",
            }:
                if self.workflow_statuses.get(run_id) != status:
                    self.workflow_statuses[run_id] = status
                    self._invalidate_round_final()
            if status == "completed":
                self.workflow_completed = True
            self.workflow_text = _extract_workflow_summary(event) or self.workflow_text
        elif kind == "chat.final" and _is_leader_event(event):
            self._observe_final(event.get("content"))
        elif kind in ("chat.tool_call", "chat.tool_result", "chat.tool_update") and _is_leader_event(event):
            self._observe_tool(event)
        elif kind == "team.task" and isinstance(nested, dict):
            self._observe_task(nested)
        elif kind == "team.member" and isinstance(nested, dict):
            self._observe_member(nested)
        elif kind == "team.message" and isinstance(nested, dict):
            self._observe_message(nested)
        elif kind == "team.completed":
            self.team_round_completed = True
            self.open_team_tasks.clear()
            self.open_leader_tool_calls.clear()
            self.active_team_members.clear()
            self.workflow_statuses.clear()
        elif kind in ("chat.error", "team.error"):
            error = event.get("error") or event.get("message")
            if isinstance(error, str) and error.strip():
                self.leader_text = error.strip()
            self.leader_final_seen = True
            self.open_team_tasks.clear()
            self.active_team_members.clear()
            self.open_leader_tool_calls.clear()
            self.workflow_statuses.clear()

    def _observe_final(self, content: object) -> None:
        if not isinstance(content, str) or is_leader_placeholder_text(content):
            return
        self.leader_text = content.strip()
        if self.workflow_completed:
            if (
                "running" in self.workflow_statuses.values()
                or self.open_team_tasks
                or self.open_leader_tool_calls
                or (self.active_team_members - {"team-leader"})
            ):
                return
            self.leader_final_after_workflow = True
        elif not self.open_team_tasks and not self.open_leader_tool_calls:
            # The leader emits its own final before busy -> ready. A teammate
            # still working, however, makes the output an interim update.
            self.leader_final_seen = not (self.active_team_members - {"team-leader"})

    def _observe_tool(self, event: dict[str, Any]) -> None:
        call_id = _leader_tool_call_id(event)
        if event["event_type"] == "chat.tool_call":
            if call_id:
                self.open_leader_tool_calls.add(call_id)
                self._invalidate_round_final()
        elif event["event_type"] == "chat.tool_update" and _tool_update_is_running(event):
            return
        elif call_id:
            self.open_leader_tool_calls.discard(call_id)
        elif len(self.open_leader_tool_calls) == 1:
            # An anonymous result cannot settle multiple parallel calls (#5410).
            self.open_leader_tool_calls.clear()

    def _observe_task(self, task: dict[str, Any]) -> None:
        if task.get("workflow_run_id"):
            return
        task_id = str(task.get("task_id") or "").strip()
        if not task_id:
            return
        kind = str(task.get("type") or "").strip()
        status = str(task.get("status") or "").strip().lower()
        if status in {"completed", "cancelled", "failed"} or kind.endswith(
            (".completed", ".cancelled", ".failed", ".verified")
        ):
            self.open_team_tasks.discard(task_id)
            self.closed_team_tasks.add(task_id)
        elif task_id not in self.closed_team_tasks and kind.endswith(
            (".created", ".started", ".claimed")
        ):
            self.tasks_ever_created = True
            self.open_team_tasks.add(task_id)
            self._invalidate_round_final()

    def _observe_member(self, member: dict[str, Any]) -> None:
        if member.get("workflow_run_id"):
            return
        member_id = str(member.get("member_id") or "").strip()
        if member.get("type") != "team.member.status_changed" or not member_id:
            return
        status = str(member.get("new_status") or "").strip().lower()
        if status in {"busy", "working", "starting"}:
            self.active_team_members.add(member_id)
            self._invalidate_round_final()
        elif status in {"ready", "idle", "paused", "stopped", "shut_down", "dormant", "error"}:
            self.active_team_members.discard(member_id)

    def _observe_message(self, message: dict[str, Any]) -> None:
        """Count only replies to a member addressed on this input (#8510)."""
        if message.get("type") != "team.message.p2p":
            return
        sender = str(message.get("from_member") or "").strip()
        recipient = str(message.get("to_member") or "").strip()
        if sender == "user" and recipient and recipient != "user":
            self.addressed_members.add(recipient)
        elif recipient == "user" and sender in self.addressed_members:
            self.member_reply_seen = True

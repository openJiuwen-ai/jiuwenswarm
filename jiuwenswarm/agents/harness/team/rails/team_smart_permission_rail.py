# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bind Team identities to the existing Swarm permission pipeline."""

from __future__ import annotations

from collections.abc import Mapping
import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import partial
from os import stat_result
from os.path import samestat
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from openjiuwen.agent_teams.constants import USER_PSEUDO_MEMBER_NAME
from openjiuwen.agent_teams.experts import get_process_expert_catalog
from openjiuwen.agent_teams.harness import HarnessState, NativeHarness
from openjiuwen.agent_teams.spawn.inprocess_handle import InProcessSpawnHandle
from openjiuwen.agent_teams.team_workspace.models import WorkspaceMode
from openjiuwen.agent_teams.team_workspace.tools import WorkspaceMetaTool
from openjiuwen.agent_teams.tools.tool_async import AsyncTaskCancelTool, AsyncTaskOutputTool, AsyncTasksListTool
from openjiuwen.agent_teams.tools.tool_expert import SpawnExpertTool, ViewExpertGroupsTool, ViewExpertsTool
from openjiuwen.agent_teams.tools.tool_member import ShutdownMemberTool, SpawnTeammateTool
from openjiuwen.agent_teams.tools.tool_message import SendMessageTool, _targets_repeat_to
from openjiuwen.agent_teams.tools.tool_task import (
    ClaimTaskTool, TaskCreateTool, UpdateTaskTool, VerifyTaskTool, ViewTaskToolV2,
)
from openjiuwen.agent_teams.tools.tool_team import BuildTeamTool
from openjiuwen.core.runner.callback import AbortError
from openjiuwen.core.common.run_context import RunContext
from openjiuwen.core.single_agent.rail.base import ToolCallInputs
from openjiuwen.core.sys_operation import OperationMode
from openjiuwen.harness.rails.base import DeepAgentRail
from openjiuwen.harness.security import PermissionLevel

from jiuwenswarm.agents.harness.common.rails.permissions.artifact_path_provenance import (
    SessionArtifactPaths, artifact_workspace_host_visible,
)
from jiuwenswarm.agents.harness.common.rails.permissions.auto_config import normalize_auto_permission_options
from jiuwenswarm.agents.harness.common.workspace_paths import normalize_workspace_root
from jiuwenswarm.agents.harness.common.rails.permissions.permission_interrupt_rail import (
    JiuwenSwarmPermissionInterruptRail, approval_arguments_digest,
)
from jiuwenswarm.agents.harness.common.rails.permissions.tool_decision_facts import ActionDisplay
from jiuwenswarm.agents.harness.common.rails.permissions.policy_eval import OpenJiuwenPolicyEvaluator
from jiuwenswarm.agents.harness.common.rails.permissions.trusted_search_urls import SessionTrustedSearchUrls
from jiuwenswarm.agents.harness.common.rails.permissions.root_context import (
    AUTO_REVIEW_BLOCK_HISTORY_NOT_RECOVERED, HOST_USER_ORIGIN_EXTERNAL, ROOT_CONTEXT_KEY, ROOT_INTENT_MAX_TURNS,
    RootDecisionContext, RootIntentProjection, RootIntentTurnKind, append_root_user_intent,
)
from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue import RootPermissionQueue
from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue_rail import (
    ROOT_PERMISSION_WRAPPERS_KEY, _UNBOUND, _resume_input, bind_root_permission_request,
    reset_root_permission_request, root_permission_resume_from_context, tool_invocation_key_from_context,
    root_nonpermission_resume_from_context, RootNonPermissionResume, ROOT_NON_PERMISSION_RESUME_DTO_KEY,
)
from jiuwenswarm.agents.harness.team.experts.catalog import JiuwenExpertCatalog
from jiuwenswarm.common.permission_tools import normalize_permission_tool_name, stricter_permission_level
from jiuwenswarm.common.tool_display import extract_call_goal

# These are the executors installed by Core's autonomous Team tool factory.
_COORDINATION_TOOLS = {
    "build_team": BuildTeamTool,
    "spawn_teammate": SpawnTeammateTool,
    "create_task": TaskCreateTool,
    "view_task": ViewTaskToolV2,
    "claim_task": ClaimTaskTool,
    "async_tasks_list": AsyncTasksListTool,
    "async_task_output": AsyncTaskOutputTool,
    "async_task_cancel": AsyncTaskCancelTool,
    "view_experts": ViewExpertsTool,
    "view_expert_groups": ViewExpertGroupsTool,
    "spawn_expert": SpawnExpertTool,
    "send_message": SendMessageTool,
    "update_task": UpdateTaskTool,
    "verify_task": VerifyTaskTool,
    "workspace_meta": WorkspaceMetaTool,
    "shutdown_member": ShutdownMemberTool,
}

_COORDINATION_LABELS = {
    "build_team": ("medium", "建立团队", "Build team"),
    "spawn_teammate": ("medium", "注册队友", "Register teammate"),
    "create_task": ("medium", "创建团队任务", "Create team task"),
    "view_task": ("low", "查看团队任务", "View team tasks"),
    "claim_task": ("medium", "领取团队任务", "Claim team task"),
    "async_tasks_list": ("low", "查看后台任务", "List background tasks"),
    "async_task_output": ("low", "查看后台任务输出", "View background task output"),
    "async_task_cancel": ("medium", "取消后台任务", "Cancel background task"),
    "view_experts": ("low", "查看专家", "View experts"),
    "view_expert_groups": ("low", "查看专家组", "View expert groups"),
    "spawn_expert": ("medium", "注册专家队友", "Register expert teammate"),
    "send_message": ("medium", "发送队内消息", "Send team message"),
    "verify_task": ("medium", "提交任务验收结果", "Submit team task review"),
    "shutdown_member": ("medium", "结束队友工作", "Shut down teammate"),
}


def _display_id(value: object) -> str:
    # A task ID is untrusted text. Keep unusual values in the expanded arguments.
    if not isinstance(value, str) or not value or len(value) > 80:
        return "…"
    if all(ch.isalnum() or ch in "-_.*" for ch in value):
        return value
    return "…"


def _coordination_display(name: str, args: dict, eligible: bool, member_level: str) -> ActionDisplay | None:
    if not eligible and name != "update_task":
        return None
    manual_reason = None
    if name == "workspace_meta":
        zh, en = (("查看工作区锁", "View workspace locks") if args.get("action") == "locks"
                  else ("查看本地文件历史", "View local file history"))
        risk = "low"
    elif name == "update_task":
        task = _display_id(args.get("task_id"))
        fields = []
        deps = args.get("add_blocked_by")
        if isinstance(deps, list) and deps:
            targets = ", ".join(_display_id(dep) for dep in deps[:3])
            if len(deps) > 3:
                targets += ", …"
            fields.append((f"让 {task} 等待 {targets} 完成", f"Make {task} wait for {targets}"))
        if "assignee" in args:
            member = _display_id(args["assignee"])
            fields.append((f"将任务 {task} 改派给 {member}", f"Reassign task {task} to {member}"))
        if "status" in args:
            status = _display_id(args["status"])
            fields.append((f"将任务 {task} 状态改为 {status}", f"Set task {task} status to {status}"))
        if "title" in args or "content" in args:
            fields.append((f"修订任务 {task} 的标题或正文", f"Edit title or body of task {task}"))
        if "reviewer" in args or "max_review_rounds" in args:
            fields.append((f"更改任务 {task} 的验收设置", f"Change review settings for task {task}"))
        zh = "，".join(pair[0] for pair in fields) or f"更新团队任务 {task}"
        en = "; ".join(pair[1] for pair in fields) or f"Update team task {task}"
        risk = "medium"
        if not eligible:
            manual_reason = (
                f"请确认这次任务变更：{zh}。该调用超出单项编辑或新增依赖范围。",
                f"Confirm the task changes: {en}. This call goes beyond an edit or adding dependencies alone.",
            )
    else:
        risk, zh, en = _COORDINATION_LABELS[name]
        if name == "view_task" and args.get("action") in ("get", "note") and args.get("task_id"):
            task = _display_id(args["task_id"])
            zh, en = f"查看团队任务 {task}", f"View team task {task}"
    if member_level == "ask":
        manual_reason = ("该成员的工具权限要求人工确认。", "This member’s tool permissions require confirmation.")
    return ActionDisplay("team_coordination", risk, (zh, en), manual_reason)


_TASK_EDIT_FIELDS = frozenset({"task_id", "title", "content", "change_note"})
_BINDING = "_team_smart_permission_binding"
_CURRENT_CALL: ContextVar[Any] = ContextVar("team_smart_permission_call", default=None)


def _stop(reason: str) -> None:
    # Ordinary callback exceptions are logged and swallowed by Core.
    raise AbortError(reason=f"team_permission:{reason}")


def _is_named_team_message(args: dict[str, Any]) -> bool:
    recipient = args.get("to")
    targets = args.get("targets")
    if recipient is not None:
        if targets is not None and not _targets_repeat_to(recipient, targets):
            return False
        targets = [recipient]
    if not isinstance(targets, list) or not targets:
        return False
    return all(isinstance(name, str) and name.strip() not in ("", "*", USER_PSEUDO_MEMBER_NAME)
               for name in targets)


@dataclass
class _PauseCompletion:
    """Evidence for one original producer; never a second runtime authority."""

    generation: int | None
    entry: Any
    agent: Any
    producer: asyncio.Task
    scopes: tuple[Any, ...]
    unknown_start: int
    unknown_end: int
    exhausted: bool = False

    def producer_drained(self) -> bool:
        producer = self.producer
        return (self.exhausted and producer.done() and not producer.cancelled()
                and not producer.cancelling() and producer.exception() is None)


@dataclass
class _MemberCutover:
    scope: Any
    handoff: Any
    keys: tuple[Any, ...]
    checkpoint_agent_id: str | None
    queue_released: bool = False


@dataclass
class TeamSmartPermissionSession:
    """Host-owned references; each member queue remains the card authority."""

    session_id: str
    generation: int | None
    revision: int = 0
    context: RootDecisionContext | None = None
    request_ids: list[str] = field(default_factory=list)
    members: dict[str, Any] = field(default_factory=dict)
    active: bool = True
    installed_permissions: dict[str, Any] = field(default_factory=dict)
    pending_permissions: dict[str, Any] | None = None
    runtime: Any = None
    owner: Any = None
    team_name: str = ""
    recover_checkpoints: bool = False
    paused_intent: RootIntentProjection | None = None
    paused_handles: tuple[InProcessSpawnHandle | None, ...] = field(default=(), repr=False)
    _pause_completion: _PauseCompletion | None = field(default=None, repr=False)
    cutover_id: str | None = None
    cutover_members: dict[str, _MemberCutover] = field(default_factory=dict, repr=False)
    cutover_stopped: bool = False
    retired: list[Any] = field(default_factory=list)
    retirement_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    workspace_artifacts: dict[Path, tuple[stat_result, SessionArtifactPaths]] = field(default_factory=dict, repr=False)

    trusted_search_urls: SessionTrustedSearchUrls = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.trusted_search_urls = SessionTrustedSearchUrls(self.session_id)

    def member_artifacts(self, workspace_root: Any, operation: Any, config: dict) -> SessionArtifactPaths | None:
        """Borrow evidence for the member's working project, worktree or projectless work directory."""
        try:
            root = normalize_workspace_root(workspace_root)
            if root is None or not artifact_workspace_host_visible(
                operation.mode, getattr(getattr(operation, "_run_config", None), "config", None), root,
            ):
                return None
            identity = root.stat()
        except (OSError, RuntimeError, TypeError, ValueError):
            return None
        previous = self.workspace_artifacts.get(root)
        if previous is not None:
            previous_identity, paths = previous
            if samestat(previous_identity, identity):
                return paths
            # A reclaimed worktree can be mounted later at the same path.
            paths.dispose()
        paths = SessionArtifactPaths(self.session_id)
        options = normalize_auto_permission_options(config.get("auto"))
        paths.configure(root, host_visible=True, protected_paths=options["bounded_write_excluded_paths"])
        self.workspace_artifacts[root] = (identity, paths)
        return paths

    def configure_artifact_protection(self, config: dict) -> None:
        options = normalize_auto_permission_options(config.get("auto"))
        for root, (_, paths) in self.workspace_artifacts.items():
            paths.configure(root, protected_paths=options["bounded_write_excluded_paths"])

    def quarantine_delivery(self, scope: Any, handoff: Any) -> None:
        if scope.dispatch.handoff is not handoff or handoff.answer is None:
            return
        self.freeze_cutover_member(scope, handoff)

    def freeze_cutover_member(self, scope: Any, handoff: Any = None) -> None:
        if scope.member_id in self.cutover_members:
            return
        keys = tuple(
            key for key in scope.queue.snapshot_scope(root_session_id=self.session_id)
            if (card := scope.queue.get(key)) is not None and card.state in {"pending", "resuming"}
        )
        if not keys:
            return
        if not scope.queue.begin_cutover(root_session_id=self.session_id):
            return
        self.cutover_id = self.cutover_id or uuid4().hex
        loop_session = getattr(scope.agent, "loop_session", None)
        agent_id = getattr(loop_session, "get_agent_id", None)
        session_id = getattr(loop_session, "get_session_id", None)
        self.cutover_members[scope.member_id] = _MemberCutover(
            scope, handoff, keys,
            agent_id() if callable(agent_id) and callable(session_id) and session_id() == self.session_id else None,
        )

    def quarantine_inflight_deliveries(self) -> None:
        for scope in self.members.values():
            handoff = getattr(getattr(scope, "dispatch", None), "handoff", None)
            if handoff is not None and not handoff.closed and not scope.claimed.is_set():
                self.quarantine_delivery(scope, handoff)
        if self.cutover_members:
            for scope in self.members.values():
                self.freeze_cutover_member(scope)

    def owns_cutover_scope(self, scope: Any) -> bool:
        member = self.cutover_members.get(scope.member_id)
        return member is not None and member.scope is scope

    def close(self) -> None:
        self.active = False
        self.clear_recovery()
        self.trusted_search_urls.dispose()
        for _, paths in self.workspace_artifacts.values():
            paths.dispose()
        self.workspace_artifacts.clear()

    def install_pending_permissions(self) -> None:
        from jiuwenswarm.agents.harness.common.rails.permissions.permission_compose import (
            compose_installed_permissions,
        )

        desired = self.pending_permissions
        if desired is None:
            return
        effective = compose_installed_permissions(desired, session_id=self.session_id, auto_mode=True)
        previous = []
        try:
            for scope in self.members.values():
                rail = scope.group.permission_rail
                previous.append((rail, rail.installed_permission_config()))
                rail.replace_installed_global_permissions(desired)
                rail.update_config(effective)
            self.configure_artifact_protection(effective)
        except Exception:
            for rail, old_config in reversed(previous):
                rail.replace_installed_global_permissions(self.installed_permissions)
                rail.update_config(old_config)
            raise
        self.installed_permissions = desired
        self.pending_permissions = None

    async def flush_retired(self) -> None:
        async with self.retirement_lock:
            await self._flush_retired()

    async def _flush_retired(self) -> None:
        if self.runtime is None or self.generation is None:
            return
        while self.retired:
            key = self.retired[0]
            if not await self.runtime.retire_member_permission_card(
                self.session_id, self.generation, key.invocation_id,
            ):
                return
            self.retired.pop(0)

    def accept(self, request_id: str, turn: Any) -> None:
        if getattr(turn, "origin_kind", None) != HOST_USER_ORIGIN_EXTERNAL:
            return
        if not isinstance(turn.text, str) or not turn.text.strip() or request_id in self.request_ids:
            return
        previous = self.paused_intent
        if previous is None and self.context is not None:
            previous = RootIntentProjection(self.context.trusted_turns, self.context.auto_review_block_reason)
        projection = append_root_user_intent(
            previous.turns if previous else (),
            current_text=turn.text,
            request_id=request_id,
            kind=RootIntentTurnKind.STEER if previous is not None else RootIntentTurnKind.FRESH,
            previous_block_reason=previous.auto_review_block_reason if previous else "",
        )
        if self.paused_intent is not None:
            self.paused_intent = projection
            if self.context is not None:
                # Startup can await runtime activation after publishing its binding.
                self.context = replace(
                    self.context, trusted_turns=projection.turns,
                    auto_review_block_reason=projection.auto_review_block_reason,
                )
        else:
            self.context = RootDecisionContext(
                self.session_id, request_id, "web", projection.turns, projection.auto_review_block_reason,
            )
        self.revision += 1
        self.request_ids = [*self.request_ids, request_id][-ROOT_INTENT_MAX_TURNS:]

    def pause(self, handles: Mapping[str, Any]) -> None:
        self.invalidate_pause_completion()
        self.trusted_search_urls.revoke_producers()
        native_handles = {name: handle for name, handle in handles.items()
                          if isinstance(handle, InProcessSpawnHandle)}
        expected = {scope.member_name for scope in self.members.values() if scope.role == "teammate"}
        self.paused_handles += tuple(native_handles.get(name) for name in native_handles.keys() | expected)
        if self.context is not None:
            self.paused_intent = RootIntentProjection(self.context.trusted_turns, self.context.auto_review_block_reason)
        elif self.paused_intent is None:
            self.paused_intent = RootIntentProjection((), AUTO_REVIEW_BLOCK_HISTORY_NOT_RECOVERED)
        self.active = False
        self.context = None
        self.owner = None
        self.revision += 1

    def begin_pause_completion(self, entry: Any, producer: asyncio.Task | None, start: int) -> None:
        """Capture only this pause's appended unknowns and original execution."""
        self._pause_completion = None
        if (entry is not None and entry.current_session_id == self.session_id
                and entry.state == "running" and isinstance(producer, asyncio.Task)):
            self._pause_completion = _PauseCompletion(
                self.generation, entry, entry.agent, producer, tuple(self.members.values()),
                start, len(self.paused_handles),
            )

    def observe_stream_exhausted(self) -> None:
        """Called only after the original non-recovery Runner stream exhausts."""
        record = self._pause_completion
        if record is not None and asyncio.current_task() is record.producer:
            record.exhausted = True

    def invalidate_pause_completion(self) -> None:
        self._pause_completion = None

    def complete_pause(self, entry: Any, *, runner_paused: bool) -> bool:
        """Release covered unknowns only after all original owners have drained."""
        record = self._pause_completion
        if (record is None or not runner_paused or not record.producer_drained()
                or record.generation != self.generation or entry is not record.entry
                or entry.agent is not record.agent or entry.current_session_id != self.session_id
                or entry.state != "paused"
                or any(not any(scope is old for old in record.scopes) for scope in self.members.values())):
            return False
        try:
            # Fixed SDK contract: missing fields are insufficient evidence.
            gate = entry.interact_gate
            spawn = record.agent.spawn_manager
            if (not gate.closed or gate.inflight != 0 or spawn._spawning
                    or any(not task.done() for task in spawn.recovery_tasks)
                    or any(task is not None and not task.done()
                           for task in spawn._approval_recovery_attempts.values())):
                return False
            late_handles = tuple(handle for handle in spawn.spawned_handles.values()
                                 if isinstance(handle, InProcessSpawnHandle))
        except Exception:
            return False
        # No await between the final identity/coverage check and this mutation.
        # Older unknowns remain; real references are never replaced by name.
        handles = tuple(handle for index, handle in enumerate(self.paused_handles)
                        if handle is not None or not record.unknown_start <= index < record.unknown_end)
        self.paused_handles = handles + tuple(handle for handle in late_handles
                                              if not any(handle is old for old in handles))
        record.unknown_end = record.unknown_start
        return True

    def activate_paused_intent(self, request_id: str, owner: Any) -> None:
        self.invalidate_pause_completion()
        intent = self.paused_intent
        if intent is not None:
            self.context = RootDecisionContext(
                self.session_id, request_id, "web", intent.turns, intent.auto_review_block_reason,
            )
            self.owner = owner
            self.revision += 1

    def clear_recovery(self) -> None:
        self.invalidate_pause_completion()
        self.recover_checkpoints = False
        self.paused_handles = ()
        self.paused_intent = None

    def finish_recovery_start(self, request_id: str, *, started: bool) -> None:
        if self.paused_intent is None or self.context is None or self.context.request_id != request_id:
            return
        if started:
            self.clear_recovery()
        else:
            self.context = None
            self.owner = None
            self.revision += 1

    def clarify(self, request_id: str, prepared: Any) -> None:
        from jiuwenswarm.agents.harness.common.rails.permissions.root_ask_user import apply_ask_user_resume
        if request_id in self.request_ids:
            return
        if self.context is None or prepared.continuation.context.request_id != self.context.request_id:
            raise ValueError("team_permission_question_intent_changed")
        self.context = apply_ask_user_resume(prepared)
        self.revision += 1
        self.request_ids = [*self.request_ids, request_id][-ROOT_INTENT_MAX_TURNS:]


@dataclass
class _MemberScope:
    session: TeamSmartPermissionSession
    member_id: str
    member_name: str
    role: str
    backend: Any
    operation: Any
    cap: dict[str, str]
    queue: RootPermissionQueue
    dispatch: Any
    agent: Any = None
    group: Any = None
    wrappers: tuple[Any, ...] = ()
    verified: bool = False
    claimed: asyncio.Event = field(default_factory=asyncio.Event)
    resume_extra: dict[str, Any] | None = None
    operation_mode: Any = field(init=False)
    call_bindings: dict[Any, dict[str, Any]] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self.operation_mode = self.operation.mode

    def check(self, revision: int | None = None) -> None:
        if not self.session.active or self.session.members.get(self.member_id) is not self:
            _stop("member_binding_invalid")
        if self.session.context is None or self.agent is None:
            _stop("member_binding_invalid")
        if self.backend.team_name != self.session.team_name or self.backend.member_name != self.member_name:
            _stop("team_identity_changed")
        if self.operation.mode != self.operation_mode:
            _stop("execution_provider_changed")
        if revision is not None and revision != self.session.revision:
            _stop("intent_revision_changed")

    def level(self, name: str) -> str:
        return self.cap.get(normalize_permission_tool_name(name), "allow")

    def check_binding(self, binding: dict, name: str) -> None:
        self.check(binding["revision"])
        card, target = self.tool_binding(name)
        if card is not binding["target"][0] or target is not binding["target"][1]:
            _stop("tool_target_changed")

    def check_card(self, card: Any) -> dict:
        self.check(card.request.metadata.get("team_intent_revision"))
        binding = self.call_bindings.get(card.key)
        if binding is None:
            _stop("retained_execution_binding_missing")
        self.check_binding(binding, card.tool_name)
        return binding

    def tool_binding(self, name: str) -> tuple[Any, Any]:
        from openjiuwen.core.foundation.tool import Tool, ToolCard, is_client_tool
        from openjiuwen.core.runner import Runner
        card = self.agent.react_agent.ability_manager.get(name)
        if not isinstance(card, ToolCard) or card.name != name:
            _stop("server_tool_binding_required")
        if is_client_tool(card):
            return card, None
        target = Runner.resource_mgr.get_tool(card.id, session=None)
        if not isinstance(target, Tool) or target.card is not card:
            _stop("tool_target_unverified")
        return card, target

    def prune_bindings(self) -> None:
        live = set(self.queue.snapshot_scope(root_session_id=self.session.session_id))
        self.call_bindings = {key: value for key, value in self.call_bindings.items() if key in live}

    def freeze(self, ctx: Any, name: str, args: dict[str, Any]) -> None:
        self.check()
        binding = getattr(ctx, _BINDING, None)
        if not isinstance(binding, dict):
            _stop("call_binding_missing")
        self.check(binding["revision"])
        key = tool_invocation_key_from_context(ctx)
        clarification = root_nonpermission_resume_from_context(ctx)
        ordinary_question = clarification is not None and name == "ask_user"
        if not ordinary_question and (key is None or key.tool_call_id != getattr(ctx.inputs.tool_call, "id", "")):
            _stop("queue_binding_invalid")
        incoming = _resume_input(ctx, getattr(ctx.inputs.tool_call, "id", ""))
        if (incoming is not _UNBOUND and root_permission_resume_from_context(ctx) is None
                and not ordinary_question):
            _stop("answer_not_claimed")
        signature = (name, approval_arguments_digest(extract_call_goal(args)[1]))
        if binding.get("action") not in (None, signature):
            _stop("call_arguments_changed")
        binding["action"] = signature


class _TeamPolicyEvaluator(OpenJiuwenPolicyEvaluator):
    def __init__(self, base_rail: Any, workspace_root: Any, *, scope: _MemberScope) -> None:
        super().__init__(base_rail, workspace_root=workspace_root)
        self.scope = scope

    async def permits_written_client_allow(self, invocation: Any) -> bool:
        if self.scope.level(invocation.tool_name) != "allow":
            return False
        return await super().permits_written_client_allow(invocation)

    async def evaluate(self, invocation: Any, *, scene_approval_is_final: bool = False) -> Any:
        args = self._parse_tool_args(invocation.tool_call, invocation.tool_args)
        self.scope.freeze(invocation.ctx, invocation.tool_name, args)
        result = await super().evaluate(invocation, scene_approval_is_final=scene_approval_is_final)
        member_level = self.scope.level(invocation.tool_name)
        level = stricter_permission_level(result.level, member_level)
        _, execution_args = extract_call_goal(args)
        expected = _COORDINATION_TOOLS.get(invocation.tool_name)
        if expected is None:
            return replace(result, level=level)
        _, tool = getattr(invocation.ctx, _BINDING)["target"]
        # A subclass can replace execution, so only the registered implementation qualifies.
        exact_tool = type(tool) is expected  # pylint: disable=huawei-unidiomatic-typecheck
        if not exact_tool or not self._has_team_binding(tool, expected):
            return replace(result, level=level)
        eligible = self._fast_coordination_action(expected, execution_args)
        display = _coordination_display(invocation.tool_name, execution_args, eligible, member_level)
        return replace(result, level=level, action_display=display, bound_internal_action=(
            eligible and level == "ask" and member_level == "allow"
        ))

    def _has_team_binding(self, tool: Any, expected: type) -> bool:
        backend = self.scope.backend
        if expected in (ViewTaskToolV2, ClaimTaskTool, VerifyTaskTool):
            return tool.task_manager is backend.task_manager
        if expected in (TaskCreateTool, UpdateTaskTool):
            return tool.agent_team is backend and tool.task_manager is backend.task_manager
        # The pinned SDK has no public accessors for these executor bindings.
        if expected is SendMessageTool:
            # pylint: disable-next=protected-access
            return tool._team is backend and tool.message_manager is backend.message_manager
        if expected in (AsyncTasksListTool, AsyncTaskOutputTool, AsyncTaskCancelTool):
            # pylint: disable-next=protected-access
            return isinstance(self.scope.agent, NativeHarness) and tool._parent_agent is self.scope.agent
        if expected in (ViewExpertsTool, ViewExpertGroupsTool, SpawnExpertTool):
            catalog = get_process_expert_catalog()
            # Catalog subclasses may change which experts are resolved.
            exact_catalog = type(catalog) is JiuwenExpertCatalog  # pylint: disable=huawei-unidiomatic-typecheck
            if not exact_catalog:
                return False
            if expected is SpawnExpertTool:
                # pylint: disable-next=protected-access
                same_catalog = tool.team is backend and tool._resolver._catalog is catalog
                return same_catalog and not backend.external_cli_kinds()
            return tool._catalog is catalog  # pylint: disable=protected-access
        if expected is WorkspaceMetaTool:
            return tool._ws is backend._workspace_manager  # pylint: disable=protected-access
        return tool.team is backend

    def _fast_coordination_action(self, expected: type, args: dict[str, Any]) -> bool:
        if expected is UpdateTaskTool:
            task_id = args.get("task_id")
            if not isinstance(task_id, str) or task_id.strip() in ("", "*"):
                return False
            if args.keys() <= _TASK_EDIT_FIELDS:
                return any(isinstance(args.get(field), str) and args[field] for field in ("title", "content"))
            deps = args.get("add_blocked_by")
            return (args.keys() <= {"task_id", "add_blocked_by", "change_note"}
                    and isinstance(deps, list) and bool(deps)
                    and all(isinstance(dep, str) and dep.strip() for dep in deps))
        if expected is SendMessageTool:
            return _is_named_team_message(args)
        if expected is WorkspaceMetaTool:
            action = args.get("action")
            if action != "history":
                return action == "locks"
            # Read the live manager just verified against the SDK executor.
            workspace = self.scope.backend._workspace_manager  # pylint: disable=protected-access
            return workspace.mode == WorkspaceMode.LOCAL
        if expected is ShutdownMemberTool:
            member = args.get("member_name")
            return (args.get("force", False) is False and isinstance(member, str)
                    and bool(member.strip()) and member != self.scope.backend.leader_member_name)
        return True

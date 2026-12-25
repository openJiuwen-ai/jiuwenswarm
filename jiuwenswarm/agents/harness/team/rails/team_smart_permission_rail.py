# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bind Team identities to the existing Swarm permission pipeline."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import partial, wraps
from os import stat_result
from os.path import samestat
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from openjiuwen.agent_teams.constants import USER_PSEUDO_MEMBER_NAME
from openjiuwen.agent_teams.context import get_session_id
from openjiuwen.agent_teams.experts import get_process_expert_catalog
from openjiuwen.agent_teams.harness import HarnessState, NativeHarness
from openjiuwen.agent_teams.interaction.router import parse_mention
from openjiuwen.agent_teams.schema.status import TaskStatus
from openjiuwen.agent_teams.spawn.inprocess_handle import InProcessSpawnHandle
from openjiuwen.agent_teams.team_workspace.manager import TeamWorkspaceManager
from openjiuwen.agent_teams.team_workspace.models import WorkspaceMode
from openjiuwen.agent_teams.team_workspace.session_file_store import CONTENT_IN_FILE
from openjiuwen.agent_teams.team_workspace.tools import WorkspaceMetaTool
from openjiuwen.agent_teams.tools.tool_async import AsyncTaskCancelTool, AsyncTaskOutputTool, AsyncTasksListTool
from openjiuwen.agent_teams.tools.tool_expert import (
    ExpertTemplate,
    ExpertTemplateResolver,
    ExpertUnavailable,
    SpawnExpertTool,
    ViewExpertGroupsTool,
    ViewExpertsTool,
)
from openjiuwen.agent_teams.tools.tool_member import (
    ShutdownMemberTool,
    SpawnBridgeAgentTool,
    SpawnHumanAgentTool,
    SpawnPassiveHumanTool,
    SpawnTeammateTool,
)
from openjiuwen.agent_teams.tools.tool_message import SendMessageTool, _targets_repeat_to
from openjiuwen.agent_teams.tools.tool_task import (
    ClaimTaskTool, TaskCreateTool, UpdateTaskTool, VerifyTaskTool, ViewTaskToolV2,
)
from openjiuwen.agent_teams.tools.tool_team import BuildTeamTool
from openjiuwen.core.common.run_context import RunContext
from openjiuwen.core.runner.callback import AbortError
from openjiuwen.core.single_agent.rail.base import ToolCallInputs
from openjiuwen.core.sys_operation import OperationMode
from openjiuwen.harness.rails.base import DeepAgentRail
from openjiuwen.harness.security import PermissionLevel

from jiuwenswarm.agents.harness.common.rails.permissions.artifact_path_provenance import (
    SessionArtifactPaths, artifact_workspace_host_visible,
)
from jiuwenswarm.agents.harness.common.rails.permissions.auto_config import normalize_auto_permission_options
from jiuwenswarm.agents.harness.common.rails.permissions.permission_interrupt_rail import (
    JiuwenSwarmPermissionInterruptRail, approval_arguments_digest,
)
from jiuwenswarm.agents.harness.common.rails.permissions.policy_eval import OpenJiuwenPolicyEvaluator
from jiuwenswarm.agents.harness.common.rails.permissions.root_context import (
    AUTO_REVIEW_BLOCK_HISTORY_NOT_RECOVERED, HOST_USER_ORIGIN_EXTERNAL, ROOT_CONTEXT_KEY, ROOT_INTENT_MAX_TURNS,
    RootDecisionContext, RootIntentProjection, RootIntentTurnKind, append_root_user_intent,
)
from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue import RootPermissionQueue
from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue_rail import (
    _UNBOUND,
    ROOT_NON_PERMISSION_RESUME_DTO_KEY,
    ROOT_PERMISSION_WRAPPERS_KEY,
    RootNonPermissionResume,
    _resume_input,
    bind_root_permission_request,
    reset_root_permission_request,
    root_nonpermission_resume_from_context,
    root_permission_resume_from_context,
    tool_invocation_key_from_context,
)
from jiuwenswarm.agents.harness.common.rails.permissions.tool_decision_facts import ActionDisplay
from jiuwenswarm.agents.harness.common.rails.permissions.trusted_search_urls import SessionTrustedSearchUrls
from jiuwenswarm.agents.harness.common.workspace_paths import normalize_workspace_root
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
        zh, en = {
            "lock": ("获取团队文件协作锁", "Acquire team file lock"),
            "unlock": ("释放自己的团队文件协作锁", "Release own team file lock"),
            "locks": ("查看工作区锁", "View workspace locks"),
            "history": ("查看本地文件历史", "View local file history"),
        }[args["action"]]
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
_LOCK_OWNER = "_smart_lock_owner"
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


def team_spawn_tasks_drained(spawn: Any) -> bool:
    """Check the pinned SDK's spawn and recovery producers without changing them."""
    # The pinned SDK has no public read-only probe for these two producer sets.
    if spawn._spawning:  # pylint: disable=protected-access
        return False
    if any(not task.done() for task in spawn.recovery_tasks):
        return False
    attempts = spawn._approval_recovery_attempts  # pylint: disable=protected-access
    return all(task is None or task.done() for task in attempts.values())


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

    def matches_owner(self, entry: Any, generation: int | None, session_id: str) -> bool:
        if self.generation != generation or entry is not self.entry:
            return False
        return entry.agent is self.agent and entry.current_session_id == session_id and entry.state == "paused"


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
    cold_final_step: Any = field(default=None, repr=False)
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
        keys = []
        for key in scope.queue.snapshot_scope(root_session_id=self.session_id):
            card = scope.queue.get(key)
            if card is not None and card.state in {"pending", "resuming"}:
                keys.append(key)
        if not keys:
            return
        if not scope.queue.begin_cutover(root_session_id=self.session_id):
            return
        self.cutover_id = self.cutover_id or uuid4().hex
        loop_session = getattr(scope.agent, "loop_session", None)
        agent_id = getattr(loop_session, "get_agent_id", None)
        session_id = getattr(loop_session, "get_session_id", None)
        self.cutover_members[scope.member_id] = _MemberCutover(
            scope, handoff, tuple(keys),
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
        if entry is None or entry.current_session_id != self.session_id:
            return
        if entry.state != "running" or not isinstance(producer, asyncio.Task):
            return
        self._pause_completion = _PauseCompletion(
            self.generation, entry, entry.agent, producer, tuple(self.members.values()),
            start, len(self.paused_handles),
        )

    def observe_stream_exhausted(self) -> None:
        """Called only after the original non-recovery Runner stream exhausts."""
        record = self._pause_completion
        if record is not None and asyncio.current_task() is record.producer:
            record.exhausted = True

    @property
    def pause_completion(self) -> _PauseCompletion | None:
        """Read the original producer's pause record without replacing it."""
        return self._pause_completion

    def invalidate_pause_completion(self) -> None:
        self._pause_completion = None

    def register_member(self, scope: _MemberScope) -> None:
        """Invalidate a pause witness if a new scope joins its roster."""
        record = self._pause_completion
        if record is not None and not any(scope is old for old in record.scopes):
            self.invalidate_pause_completion()
        self.members[scope.member_id] = scope

    def complete_pause(self, entry: Any, *, runner_paused: bool) -> bool:
        """Release covered unknowns only after all original owners have drained."""
        record = self._pause_completion
        if record is None or not runner_paused or not record.producer_drained():
            return False
        if not record.matches_owner(entry, self.generation, self.session_id):
            return False
        if any(not any(scope is old for old in record.scopes) for scope in self.members.values()):
            return False
        try:
            # Fixed SDK contract: missing fields are insufficient evidence.
            gate = entry.interact_gate
            spawn = record.agent.spawn_manager
            if not gate.closed or gate.inflight != 0 or not team_spawn_tasks_drained(spawn):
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
        self.cold_final_step = None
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


def _canonical_lock_parts(path: str) -> bool:
    return (
        bool(path) and path.isprintable()
        and "\\" not in path and not PureWindowsPath(path).drive
        and all(part.strip() == part and part not in ("", ".", "..") for part in path.split("/"))
    )


def _local_lock_key(args: dict, root: str) -> bool:
    """Match exact metadata keys. Never resolve, rewrite or authorize filesystem paths."""
    path = args.get("path")
    if args.keys() != {"action", "path"} or not isinstance(path, str):
        return False
    if args["action"] not in ("lock", "unlock"):
        return False
    if not path.startswith("/"):
        return _canonical_lock_parts(path)
    return (
        isinstance(root, str) and root.startswith("/") and _canonical_lock_parts(root[1:])
        and path.startswith(root + "/") and _canonical_lock_parts(path[len(root) + 1:])
    )


def _has_exact_implementation(instance: Any, expected: type) -> bool:
    """Only the registered implementation qualifies. Subclasses may replace execution."""
    implementation = type(instance)
    return implementation is expected


def _bound_workspace(scope: _MemberScope, tool: WorkspaceMetaTool) -> TeamWorkspaceManager | None:
    """The pinned SDK exposes no public accessor for these two executor bindings."""
    manager = getattr(tool, "_ws", None)
    if manager is None or manager is not getattr(scope.backend, "_workspace_manager", None):
        return None
    return manager


def _check_lock_binding(scope: _MemberScope, binding: dict) -> str:
    """Revalidate the owner and executor before using the bound workspace root."""
    tool = binding["target"][1]
    manager, member, invoke, root = binding["workspace_lock"]
    if tool.invoke is not invoke or _bound_workspace(scope, tool) is not manager:
        _stop("workspace_lock_binding_changed")
    if (manager.mode != WorkspaceMode.LOCAL or manager.team_name != scope.session.team_name
            or manager.workspace_path != root):
        _stop("workspace_lock_binding_changed")
    if member != scope.member_name or not member.strip() or member == "unknown":
        _stop("workspace_lock_binding_changed")
    return root


def _bind_lock_owner(scope: _MemberScope, binding: dict) -> None:
    """Bind one native, member-owned tool. The SDK still arbitrates ownership under its mutex."""
    card, tool = binding["target"]
    if not _has_exact_implementation(tool, WorkspaceMetaTool) or card.stateless:
        return
    manager = _bound_workspace(scope, tool)
    if not _has_exact_implementation(manager, TeamWorkspaceManager) or manager.mode != WorkspaceMode.LOCAL:
        return
    owner = getattr(tool, _LOCK_OWNER, None)
    if owner is None:
        original = tool.invoke
        member = scope.member_name

        @wraps(original)
        async def invoke(inputs: dict, **kwargs: Any) -> Any:
            if inputs.get("action") not in ("lock", "unlock"):
                return await original(inputs, **kwargs)
            current = _CURRENT_CALL.get()
            if current is None or current[0] is not scope:
                _stop("workspace_lock_owner_missing")
            active = getattr(current[1], _BINDING)
            scope.check_binding(active, "workspace_meta")
            _check_lock_binding(scope, active)
            if active["target"][1] is not tool or not active.pop("lock_ready", False):
                _stop("workspace_lock_not_authorized")
            scope.freeze(current[1], "workspace_meta", inputs)
            kwargs.update(member_name=member, display_name=member)
            return await original(inputs, **kwargs)

        # No await between lookup and installation. Never replace the shared SDK class.
        tool.invoke = invoke
        owner = (scope, manager, member, invoke)
        setattr(tool, _LOCK_OWNER, owner)
    if owner[0] is not scope:
        _stop("workspace_lock_owner_changed")
    binding.setdefault("workspace_lock", (*owner[1:], manager.workspace_path))
    _check_lock_binding(scope, binding)


class _NativeExpertResolver:
    """Filter the template consumed by this Smart member's expert executor."""

    def __init__(self, resolver: ExpertTemplateResolver) -> None:
        self.resolver = resolver
        self.unique_display_name = resolver.unique_display_name

    async def resolve(self, expert: str, group: str | None) -> ExpertTemplate:
        template = await self.resolver.resolve(expert, group)
        if template.external_cli is not None:
            raise ExpertUnavailable("Team Smart approval supports only native experts")
        return template


def _selects_external_teammate(args: dict[str, Any]) -> bool:
    cli_agent = args.get("cli_agent")
    return isinstance(cli_agent, str) and bool(cli_agent.strip())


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
        if not self.has_team_binding(tool, expected):
            return replace(result, level=level)
        eligible = self._fast_coordination_action(expected, execution_args)
        if expected is WorkspaceMetaTool and execution_args.get("action") in ("lock", "unlock"):
            binding = getattr(invocation.ctx, _BINDING)
            if "workspace_lock" in binding:
                root = _check_lock_binding(self.scope, binding)
                eligible = (
                    _local_lock_key(execution_args, root)
                    and result.source == "permission_engine" and result.matched_rule == "tiered_policy:defaults.*"
                    and not result.manual_approval_required and not result.external_paths
                )
        display = _coordination_display(invocation.tool_name, execution_args, eligible, member_level)
        return replace(result, level=level, action_display=display, bound_internal_action=(
            eligible and level == "ask" and member_level == "allow"
        ))

    def has_team_binding(self, tool: Any, expected: type) -> bool:
        """Check the concrete executor and its binding to this team."""
        if not _has_exact_implementation(tool, expected):
            return False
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
                resolver = tool._resolver  # pylint: disable=protected-access
                if isinstance(resolver, _NativeExpertResolver):
                    resolver = resolver.resolver
                return (
                    tool.team is backend
                    and type(resolver) is ExpertTemplateResolver  # pylint: disable=huawei-unidiomatic-typecheck
                    and resolver._catalog is catalog  # pylint: disable=protected-access
                )
            return tool._catalog is catalog  # pylint: disable=protected-access
        if expected is WorkspaceMetaTool:
            return _bound_workspace(self.scope, tool) is not None
        return tool.team is backend

    def _fast_coordination_action(self, expected: type, args: dict[str, Any]) -> bool:
        if expected is SpawnTeammateTool and _selects_external_teammate(args):
            return False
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


@dataclass(frozen=True)
class _ReviewerTask:
    """Keep the task identity local to this approval attempt."""

    task_id: str
    revision: int
    title: str
    content: str

    @property
    def evidence(self) -> dict[str, str]:
        result = {"title": self.title}
        if self.content:
            result["content"] = self.content
        return result


def _task_text(value: Any, limit: int | None = None) -> str:
    if not isinstance(value, str) or not value.strip() or value == CONTENT_IN_FILE:
        return ""
    try:
        size = len(value.encode("utf-8"))
        return value if limit is None or size <= limit else ""
    except UnicodeError:
        return ""


class _TeamPermissionBase(JiuwenSwarmPermissionInterruptRail):
    def __init__(self, *, config: dict, tool_names: Any, llm: Any, model_name: Any,
                 host: Any, exact_persist_callback: Any, scope: _MemberScope,
                 permission_key: str | None = None) -> None:
        self.scope = scope
        scene_hook = host.permission_scene_hook

        async def scene(scene_input: Any) -> Any:
            outcome = await scene_hook(scene_input) if scene_hook is not None else None
            if outcome and outcome[0] == "approve" and scope.level(scene_input.normalized_tool_name) != "allow":
                return None
            return outcome

        super().__init__(
            config=config, tool_names=tool_names, llm=llm, model_name=model_name,
            host=replace(host, permission_scene_hook=scene), exact_persist_callback=exact_persist_callback,
            # build_permission_rail 按 manager key 寻址，固定下发会话
            # permission_key；必须原样透传，丢弃会让本 rail 落到默认 key 上，
            # 与同会话配置发布和 uninit 回收错位（并行会话互相覆盖）。
            permission_key=permission_key,
        )

    async def reviewer_current_task(self, ctx: Any) -> _ReviewerTask | None:
        """Read a single observed assignment from the verified member's own board."""
        scope = self.scope
        if scope.role != "teammate" or not self.reviewer_team_context(ctx):
            return None
        manager = getattr(scope.backend, "task_manager", None)
        if manager is None or get_session_id() != scope.session.session_id:
            return None
        if manager.team_name != scope.session.team_name or manager.member_name != scope.member_name:
            return None
        status = TaskStatus.IN_PROGRESS.value
        try:
            tasks = await asyncio.wait_for(
                manager.get_tasks_by_assignee(scope.member_name, status=status), timeout=0.2,
            )
        except AbortError:
            raise
        except Exception:
            # A board read is optional. Binding errors outside this read must propagate.
            tasks = []
        if not self.reviewer_team_context(ctx):
            _stop("member_binding_invalid")
        if (len(tasks) != 1 or get_session_id() != scope.session.session_id
                or scope.backend.task_manager is not manager):
            return None
        task = tasks[0]
        if task.team_name != scope.session.team_name or task.assignee != scope.member_name:
            return None
        if task.status != status or not task.task_id:
            return None
        if (not isinstance(task.revision, int) or task.revision < 0
                or task.observed_revision != task.revision):
            return None
        title = _task_text(task.title, 256)
        if not title:
            return None
        return _ReviewerTask(task.task_id, task.revision, title, _task_text(task.content))

    def reviewer_team_context(self, ctx: Any) -> dict[str, Any] | None:
        """Describe this verified invocation without deciding its permission scope."""
        scope = self.scope
        current = _CURRENT_CALL.get()
        if ctx is None or current is None:
            return None
        if current[0] is not scope or current[1] is not ctx:
            return None
        if not scope.verified or ctx.agent is not scope.agent.react_agent:
            return None
        binding = getattr(ctx, _BINDING, None)
        if not isinstance(binding, dict):
            return None
        name = ctx.inputs.tool_name
        if ctx.inputs.tool_call.name != name:
            return None
        scope.check_binding(binding, name)
        args = extract_call_goal(self.parse_tool_args(ctx.inputs.tool_call))[1]
        scope.freeze(ctx, name, args)
        names = {member.member_name for member in scope.session.members.values()}
        context = scope.session.context
        hints = []
        for index, turn in enumerate(context.trusted_turns):
            addressed_to = "unspecified"
            if turn.request_id == context.request_id and turn.kind != RootIntentTurnKind.ASK_USER_CLARIFICATION:
                mention = parse_mention(turn.text)
                if (mention is not None and mention[0] in names
                        and parse_mention(mention[1]) is None):
                    addressed_to = mention[0]
            hints.append({"turn_index": index, "addressed_to": addressed_to})
        result = {
            "execution_member": {"name": scope.member_name, "role": scope.role},
            "trusted_turn_delivery_hints": hints,
        }
        if name != "send_message":
            return result
        recipient = {"kind": "unresolved"}
        result["recipient"] = recipient
        tool = binding["target"][1]
        evaluator = scope.group.permission_rail.policy_evaluator
        if not _has_exact_implementation(evaluator, _TeamPolicyEvaluator) or evaluator.scope is not scope:
            return result
        if not evaluator.has_team_binding(tool, SendMessageTool):
            return result
        target = args.get("to")
        targets = args.get("targets")
        if target is not None:
            if targets is not None and not _targets_repeat_to(target, targets):
                return result
            targets = [target]
        if not isinstance(targets, list) or len(targets) != 1:
            return result
        target = targets[0]
        if target == USER_PSEUDO_MEMBER_NAME:
            recipient.update(kind="current_team_user")
        elif isinstance(target, str) and target in names:
            recipient.update(kind="named_team_member", targets=[target])
        return result

    async def _first_permission_check(self, tool_name: str, normalized_name: str,
                                      tool_args: dict, session_id: str | None) -> Any:
        result = await super()._first_permission_check(tool_name, normalized_name, tool_args, session_id)
        level = stricter_permission_level(result.permission.value, self.scope.level(normalized_name))
        return replace(result, permission=PermissionLevel(level)) if level != result.permission.value else result

    def bind_approval_request(self, request: Any, tool_call: Any) -> None:
        current = _CURRENT_CALL.get()
        if current is None or current[0] is not self.scope or current[1].inputs.tool_call.id != tool_call.id:
            _stop("call_binding_missing")
        binding = getattr(current[1], _BINDING)
        self.scope.check_binding(binding, tool_call.name)
        key = tool_invocation_key_from_context(current[1])
        if key is None:
            _stop("queue_binding_invalid")
        super().bind_approval_request(request, tool_call)
        from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import single_use_permission_options

        request.ui_options = single_use_permission_options(request.ui_options)
        if not request.ui_options:
            _stop("permission_card_actions_unavailable")
        # Retain live references only in this mount, keyed by the original queue.
        # Core deep-copies requests; object references never enter its wire payload.
        self.scope.call_bindings[key] = dict(binding)
        request.metadata = {
            **(request.metadata or {}), "team_member_id": self.scope.member_id,
            "team_intent_revision": binding["revision"],
            "tool_name": tool_call.name, "tool_args": self.parse_tool_args(tool_call),
        }

    async def resolve_interrupt(self, ctx: Any, tool_call: Any, user_input: Any,
                                auto_confirm_config: dict | None = None) -> Any:
        self.scope.freeze(ctx, tool_call.name, self.parse_tool_args(tool_call))
        if self.scope.level(tool_call.name) == "deny":
            return self.reject(tool_result="[PERMISSION_DENIED] member tool cap")
        if user_input is not None:
            resume = root_permission_resume_from_context(ctx)
            if resume is None:
                _stop("host_answer_required")
            user_input = resume.user_input
        return await super().resolve_interrupt(ctx, tool_call, user_input, auto_confirm_config=None)


class _TeamPermissionBindingRail(DeepAgentRail):
    priority = 101

    def __init__(self, scope: _MemberScope) -> None:
        super().__init__()
        self.scope = scope
        self._terminal_subscribed = False

    def init(self, agent: Any) -> None:
        super().init(agent)
        self.scope.agent = agent
        self.scope.session.register_member(self.scope)

    def _retire_scope(self) -> None:
        self.scope.group.permission_rail.clear_artifact_writes()
        if not self.scope.session.owns_cutover_scope(self.scope):
            for key in self.scope.queue.snapshot_scope(root_session_id=self.scope.session.session_id):
                self.scope.session.retired.append(key)
                self.scope.queue.finish(key)
        self.scope.call_bindings.clear()
        if self.scope.session.members.get(self.scope.member_id) is self.scope:
            self.scope.session.members.pop(self.scope.member_id, None)

    def uninit(self, agent: Any) -> None:
        self._retire_scope()
        super().uninit(agent)

    async def _on_native_state(self, new: HarnessState) -> None:
        if new is HarnessState.TERMINATED:
            self._retire_scope()
            await self.scope.session.flush_retired()

    def _visible_skill_read_roots(self) -> list[Path]:
        from openjiuwen.agent_teams.rails.team_skill_use_rail import TeamSkillUseRail

        return [
            skill.directory
            for rail in self.scope.agent.find_rails_by_type((TeamSkillUseRail,))
            for skill in rail.skills_meta
        ]

    def _bind(self, ctx: Any) -> None:
        scope = self.scope
        scope.check()
        if not scope.verified:
            scope.group.verify(scope.agent, smart=True, queue=scope.queue, sys_operation=scope.operation)
            if self.sys_operation is not scope.operation:
                _stop("execution_provider_changed")
            scope.group.permission_rail.set_skill_read_roots(self._visible_skill_read_roots)
            scope.verified = True
        run = getattr(ctx.inputs, "run_context", None)
        if run is None:
            run = RunContext(session_id=scope.session.session_id)
            ctx.inputs.run_context = run
        extra = run.get("extra") if isinstance(run, Mapping) else run.extra
        if not isinstance(extra, dict):
            _stop("root_context_invalid")
        extra[ROOT_CONTEXT_KEY] = scope.session.context.to_mapping()
        from jiuwenswarm.agents.harness.common.rails.permissions.root_context_rail import (
            ROOT_PERMISSION_OWNER_KEY, put_permission_owner_in_inputs,
        )
        owner_extra = put_permission_owner_in_inputs({}, scope.session.owner)["run"]["context"]["extra"]
        extra.pop(ROOT_PERMISSION_OWNER_KEY, None)
        extra.update(owner_extra)

    async def before_invoke(self, ctx: Any) -> None:
        # Core consumes the saved interruption after this hook, before it
        # reaches the per-tool guard. Leave that batch intact for cutover.
        try:
            self.scope.queue.raise_if_quarantined(self.scope.session.session_id)
        except ValueError:
            _stop("queue_quarantined")
        self._bind(ctx)

    async def before_task_iteration(self, ctx: Any) -> None:
        self._bind(ctx)

    async def before_tool_call(self, ctx: Any) -> None:
        self._bind(ctx)
        scope = self.scope
        if ctx.agent is not scope.agent.react_agent:
            _stop("member_callback_changed")
        if (scope.role == "teammate" and isinstance(scope.agent, NativeHarness)
                and not self._terminal_subscribed):
            await scope.agent.subscribe(on_state=self._on_native_state)
            self._terminal_subscribed = True
        scope.prune_bindings()
        name = normalize_permission_tool_name(ctx.inputs.tool_name)
        setattr(ctx, _BINDING, {
            "revision": scope.session.revision, "action": None,
            "target": scope.tool_binding(ctx.inputs.tool_name),
        })
        run = getattr(ctx.inputs, "run_context", None)
        extra = run.get("extra") if isinstance(run, Mapping) else getattr(run, "extra", None)
        if scope.resume_extra is not None:
            if not isinstance(extra, dict):
                _stop("continuation_context_missing")
            extra.update(scope.resume_extra)
            ctx.extra.update(scope.resume_extra)
            scope.resume_extra = None
        call_id = getattr(ctx.inputs.tool_call, "id", "")
        incoming = _resume_input(ctx, call_id)
        marker = extra.get(ROOT_NON_PERMISSION_RESUME_DTO_KEY) if isinstance(extra, dict) else None
        ordinary_question = (
            isinstance(marker, RootNonPermissionResume) and name == "ask_user"
            and marker.tool_call_id == call_id and marker.root_session_id == scope.session.session_id
        )
        if incoming is _UNBOUND or ordinary_question:
            try:
                scope.queue.raise_if_quarantined(scope.session.session_id)
            except ValueError:
                _stop("queue_quarantined")
        else:
            handoff = scope.dispatch.handoff
            answer = handoff.answer if handoff is not None else None
            if (answer is None
                    or answer.card.key.tool_call_id != call_id
                    or answer.card.tool_name != ctx.inputs.tool_name):
                _stop("host_answer_required")
            if answer.payload["approved"]:
                setattr(ctx, _BINDING, dict(scope.check_card(answer.card)))
        if ctx.inputs.tool_name == "workspace_meta":
            args = JiuwenSwarmPermissionInterruptRail.parse_tool_args(ctx.inputs.tool_call)
            if args.get("action") in ("lock", "unlock"):
                _bind_lock_owner(scope, getattr(ctx, _BINDING))
        if name == "ask_user":
            getattr(ctx, _BINDING)["action"] = (
                ctx.inputs.tool_name, approval_arguments_digest(extract_call_goal(
                    JiuwenSwarmPermissionInterruptRail.parse_tool_args(ctx.inputs.tool_call),
                )[1]),
            )
        # Queue runs before RootContextRail; install the existing identity binding now.
        token = bind_root_permission_request(
            root_session_id=scope.session.session_id,
            request_id=scope.session.context.request_id, enabled=True, queue=scope.queue,
        )
        setattr(ctx, "_team_permission_request_token", token)
        setattr(ctx, "_team_permission_call_token", _CURRENT_CALL.set((scope, ctx)))
        if scope.wrappers and isinstance(extra, dict):
            extra[ROOT_PERMISSION_WRAPPERS_KEY] = scope.wrappers
            scope.wrappers = ()

    async def after_tool_call(self, ctx: Any) -> None:
        self.scope.prune_bindings()
        call_token = getattr(ctx, "_team_permission_call_token", None)
        if call_token is not None:
            _CURRENT_CALL.reset(call_token)
            setattr(ctx, "_team_permission_call_token", None)
        token = getattr(ctx, "_team_permission_request_token", None)
        if token is not None:
            reset_root_permission_request(token)
            setattr(ctx, "_team_permission_request_token", None)


class _TeamPermissionFinalRail(DeepAgentRail):
    priority = -1000

    def __init__(self, scope: _MemberScope) -> None:
        super().__init__()
        self.scope = scope

    async def before_tool_call(self, ctx: Any) -> None:
        try:
            self._validate(ctx)
        except AbortError:
            raise
        except Exception:
            _stop("final_binding_unavailable")

    def _validate(self, ctx: Any) -> None:
        if not isinstance(ctx.inputs, ToolCallInputs) or ctx.extra.get("_skip_tool"):
            return
        binding = getattr(ctx, _BINDING, None)
        if not isinstance(binding, dict) or binding.get("action") is None:
            _stop("effective_arguments_missing")
        if ctx.agent is not self.scope.agent.react_agent:
            _stop("member_callback_changed")
        self.scope.check_binding(binding, ctx.inputs.tool_name)
        if ctx.inputs.tool_name != ctx.inputs.tool_call.name:
            _stop("tool_identity_changed")
        effective_args = ctx.inputs.tool_args
        if effective_args is None:
            effective_args = ctx.inputs.tool_call.arguments
        args = JiuwenSwarmPermissionInterruptRail.parse_tool_args(SimpleNamespace(arguments=effective_args))
        self.scope.freeze(ctx, ctx.inputs.tool_name, args)
        self.scope.freeze(ctx, ctx.inputs.tool_call.name,
                          JiuwenSwarmPermissionInterruptRail.parse_tool_args(ctx.inputs.tool_call))
        if self.sys_operation is not self.scope.operation:
            _stop("execution_provider_changed")
        if "workspace_lock" in binding:
            _check_lock_binding(self.scope, binding)
            binding["lock_ready"] = True
        self._guard_member_spawn(binding["target"][1], extract_call_goal(args)[1])

    def _guard_member_spawn(self, tool: Any, args: dict[str, Any]) -> None:
        if isinstance(tool, (SpawnHumanAgentTool, SpawnPassiveHumanTool, SpawnBridgeAgentTool)):
            _stop("non_native_member_unsupported")
        if isinstance(tool, SpawnTeammateTool) and _selects_external_teammate(args):
            _stop("non_native_member_unsupported")
        if not isinstance(tool, SpawnExpertTool):
            return
        exact_tool = type(tool) is SpawnExpertTool  # pylint: disable=huawei-unidiomatic-typecheck
        if not exact_tool or tool.team is not self.scope.backend:
            _stop("expert_spawn_binding_unverified")
        # Core constructs one executor per member. Replace only its resolver slot,
        # leaving the underlying resolver available to any other executor.
        resolver = tool._resolver  # pylint: disable=protected-access
        if isinstance(resolver, _NativeExpertResolver):
            return
        if type(resolver) is not ExpertTemplateResolver:  # pylint: disable=huawei-unidiomatic-typecheck
            _stop("expert_spawn_binding_unverified")
        tool._resolver = _NativeExpertResolver(resolver)  # pylint: disable=protected-access


def build_team_smart_permission_rails(context: Any, config: dict, backend: Any,
                                      cap: dict[str, str]) -> list[Any]:
    """Construct original Auto/group candidates before any SDK registration."""
    from openjiuwen.harness.schema.build_context import PARENT_SYS_OPERATION_EXTRAS_KEY
    from jiuwenswarm.agents.harness.common.rails import JiuSwarmStreamEventRail
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import build_permission_rail
    from jiuwenswarm.server.runtime.agent_adapter.permission_dispatch import RootPermissionDispatch
    from jiuwenswarm.server.runtime.agent_adapter.permission_rail_group import build_permission_group

    session = context.extras.get("swarm.team_smart_permission_session")
    operation = context.extras.get(PARENT_SYS_OPERATION_EXTRAS_KEY)
    role = "leader" if backend.member_name == backend.leader_member_name else "teammate"
    if getattr(context.role, "value", context.role) != role:
        raise RuntimeError("team_permission_native_role_required")
    if session is None or operation is None or not context.member_card_id:
        raise RuntimeError("team_permission_context_unavailable")
    if not backend.team_name or (session.team_name and session.team_name != backend.team_name):
        raise RuntimeError("team_permission_team_identity_mismatch")
    session.team_name = backend.team_name
    queue = RootPermissionQueue()
    dispatch = RootPermissionDispatch(queue)
    normalized_cap = {}
    for name, level in cap.items():
        normalized_name = normalize_permission_tool_name(name)
        normalized_cap[normalized_name] = stricter_permission_level(normalized_cap.get(normalized_name, "allow"), level)
    scope = _MemberScope(
        session, context.member_card_id, backend.member_name,
        role,
        backend, operation, normalized_cap, queue, dispatch,
    )
    sdk_workspace = getattr(context.workspace, "root_path", None)
    workspace_root = context.project_dir or context.resolve_member_work_dir() or sdk_workspace
    inputs = {
        "session_artifact_paths": session.member_artifacts(workspace_root, operation, config),
        "llm": context.extras.get("_parent_model"), "session_id": context.session_id,
        "workspace_root": workspace_root,
        "sys_operation": operation, "enable_auto_permission": True,
        "channel_id": context.channel_id or "web",
        "base_rail_factory": partial(_TeamPermissionBase, scope=scope),
        "policy_evaluator_factory": partial(_TeamPolicyEvaluator, scope=scope),
    }

    def answer_claimed(key: Any) -> None:
        handoff = dispatch.handoff
        if handoff is not None and handoff.answer is not None and handoff.answer.card.key == key:
            scope.claimed.set()
        dispatch.close_claimed(key)

    group = build_permission_group(
        config={"permissions": config}, permission_builder=build_permission_rail,
        permission_inputs=inputs, trusted_search_urls=session.trusted_search_urls,
        queue=queue, answer_claimed=answer_claimed,
        sandboxed=operation.mode == OperationMode.SANDBOX, language=context.language,
    )
    group.permission_rail.artifact_writer = object()
    # Core binds its native executors to the member's private SDK workspace.
    group.permission_rail.native_workspace_root = sdk_workspace or workspace_root
    scope.group = replace(group, stream_event_rail=JiuSwarmStreamEventRail(
        role=scope.role, member_name=scope.member_name, root_permission_queue=queue,
    ))
    rails = [_TeamPermissionBindingRail(scope), *scope.group.rails(), _TeamPermissionFinalRail(scope)]
    scope.group.validate_composition(rails, smart=True, sys_operation=operation)
    return rails

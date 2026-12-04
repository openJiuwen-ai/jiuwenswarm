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
    JiuwenSwarmPermissionInterruptRail,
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
    if isinstance(value, str) and value and len(value) <= 80 and all(
        ch.isalnum() or ch in "-_.*" for ch in value
    ):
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
            manual_reason = (f"请确认这次任务变更：{zh}。该调用超出单项编辑或新增依赖范围。",
                             f"Confirm the task changes: {en}. This call goes beyond an edit or adding dependencies alone.")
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


def _digest(value: Any) -> str:
    return JiuwenSwarmPermissionInterruptRail._approval_arguments_digest(value)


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

    def activate_paused_intent(self, request_id: str, owner: Any) -> None:
        intent = self.paused_intent
        if intent is not None:
            self.context = RootDecisionContext(
                self.session_id, request_id, "web", intent.turns, intent.auto_review_block_reason,
            )
            self.owner = owner
            self.revision += 1

    def clear_recovery(self) -> None:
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

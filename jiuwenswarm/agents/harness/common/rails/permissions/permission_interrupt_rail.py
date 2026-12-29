# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""OpenJiuwen Permission rail with exact persistence and interrupt marking."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from types import MappingProxyType
from typing import Any

from openjiuwen.core.runner.callback import AbortError
from openjiuwen.core.single_agent.interrupt.state import INTERRUPT_AUTO_CONFIRM_KEY
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.execution_subject import current_execution_subject
from openjiuwen.harness.rails.interrupt.interrupt_base import ApproveResult
from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail
from openjiuwen.harness.security.models import PermissionResult

from jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist import (
    PermissionApprovalInvalidated, PermissionRememberUnavailable,
)
from jiuwenswarm.agents.harness.common.rails.permissions.reviewer_stream_metadata import (
    record_reviewer_tool_result_metadata,
)
from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue_rail import (
    mark_permission_interrupt_request,
    root_nonpermission_resume_from_context,
    root_permission_resume_from_context,
)
from jiuwenswarm.agents.harness.common.rails.permissions.native_path_context import (
    current_native_path_access,
)
from jiuwenswarm.agents.harness.common.rails.permissions.path_guard_exemptions import (
    SkillRootsProvider,
)
from jiuwenswarm.agents.harness.common.rails.permissions.shell_path_context import shell_path_digest
from jiuwenswarm.agents.harness.common.rails.permissions.subagent_approval import SubagentToolApprovals
from jiuwenswarm.common.paths import logger

ExactPermissionPersistCallback = Callable[..., bool]


_PLAN_HARD_REJECT = object()


def approval_arguments_digest(args: dict) -> str:
    """Hash canonical tool arguments for binding checks at approval or execution."""
    return hashlib.sha256(json.dumps(
        args, sort_keys=True, ensure_ascii=True, allow_nan=False,
    ).encode()).hexdigest()


def mark_plan_hard_reject(ctx: AgentCallbackContext) -> None:
    setattr(ctx, "_jiuwenswarm_plan_hard_reject", _PLAN_HARD_REJECT)


def plan_hard_rejected(ctx: Any) -> bool:
    return getattr(ctx, "_jiuwenswarm_plan_hard_reject", None) is _PLAN_HARD_REJECT


@dataclass
class _ExactPersistAttempt:
    attempted: bool = False
    approved: bool = False
    validation_succeeded: bool = False
    remember_requested: bool = False
    remember_unavailable: bool = False
    session_only: bool = False
    persisted: bool = False
    invalidated: bool = False
    accesses: tuple[tuple[str, str], ...] = ()
    tool_call_id: str = ""


_EXACT_PERSIST_ATTEMPT: ContextVar[_ExactPersistAttempt | None] = ContextVar(
    "jiuwenswarm_exact_permission_persist_attempt",
    default=None,
)
_PERMISSION_SNAPSHOT: ContextVar[tuple[Any, Any] | None] = ContextVar(
    "jiuwenswarm_permission_check_snapshot", default=None,
)


class _ManagerEngineView:
    """Read-only develop-era engine facade over the manager state of one key.

    P3-2 起判定经 ``get_permission_manager()``，rail 不再持有引擎实例；仍以
    ``rail._engine`` 私有形态读取引擎态的既有消费方（如 runtime prompt 的可信
    前缀过滤）经本视图取得等价信息：``config`` 为该 key 已发布策略（含
    ``runtime`` 补丁），``trusted_dirs`` 为本请求经 ``set_trusted_dirs`` 发布的
    可信目录，``_file_guard`` 沿用 shield 语义——仅显式 ``enabled is False`` 才
    视为关闭（缺段默认启用）。
    """

    def __init__(self, rail: Any) -> None:
        self._rail = rail

    @property
    def config(self) -> Mapping[str, Any]:
        """The published policy for the rail's key as a read-only mapping."""
        from agent_shield.tool_permission import get_permission_manager

        try:
            config = get_permission_manager().get_config(self._rail.permission_key)
        except Exception:  # noqa: BLE001 - unregistered key falls back to the local mirror
            config = None
        if isinstance(config, Mapping):
            return config
        return MappingProxyType(dict(getattr(self._rail, "_static_config", None) or {}))

    @property
    def trusted_dirs(self) -> list[Any]:
        """Per-request trusted dirs published via ``set_trusted_dirs``."""
        reader = getattr(self._rail, "published_trusted_dirs", None)
        return list(reader()) if callable(reader) else []

    @property
    def _file_guard(self) -> Any:
        """The published file_guard section; ``None`` only when disabled."""
        section = (getattr(self._rail, "_static_config", None) or {}).get("file_guard")
        if isinstance(section, Mapping) and section.get("enabled") is False:
            return None
        return section if section is not None else {"enabled": True}

    async def evaluate_global_policy_directly(
        self, tool_name: str, tool_args: Mapping[str, Any],
    ) -> tuple[Any, str | None]:
        """Raw ``(permission, matched_rule)`` under the rail's key via the manager."""
        from agent_shield.tool_permission import get_permission_manager

        return await get_permission_manager().evaluate_global_policy_directly(
            tool_name, tool_args, key=self._rail.permission_key,
        )


class JiuwenSwarmPermissionInterruptRail(PermissionInterruptRail):
    """Permission rail that persists exact rules and marks owned interrupts.

    P3-2 起判定经 core rail 的 ``get_permission_manager()``（按 ``permission_key``
    寻址，本类不再持有引擎实例）；会话 key 派生见 ``permission_key.py``，
    发布统一走 ``permission_runtime.update_permission_config``。
    """

    consume_team_tool_card: Callable[[str, str], bool] | None = None

    @property
    def _engine(self) -> _ManagerEngineView:
        """Develop-era engine slot, now a read-only view over the manager state."""
        return _ManagerEngineView(self)

    def published_trusted_dirs(self) -> list[Any]:
        """Public accessor for the per-request trusted dirs of this rail."""
        return list(self._runtime_trusted_dirs())

    def __init__(
        self,
        *args: Any,
        exact_persist_callback: ExactPermissionPersistCallback | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.subagent_approvals = SubagentToolApprovals()
        self._exact_persist_callback = exact_persist_callback
        scene_hook = self._host.permission_scene_hook
        if exact_persist_callback is not None and scene_hook is not None:
            async def preserve_confirmation(scene_input: Any) -> Any:
                outcome = await scene_hook(scene_input)
                attempt = _EXACT_PERSIST_ATTEMPT.get()
                if attempt is None or not attempt.approved:
                    return outcome
                if outcome and outcome[0] == "approve":
                    return None
                return outcome
            self._host.permission_scene_hook = preserve_confirmation

    def set_skill_read_roots(self, skill_roots: SkillRootsProvider | None) -> None:
        """Let file_guard skip its defaults question for reads under ``skill_roots``.

        The provider's current listing is published per key through the core
        rail's ``set_skill_read_roots`` (``runtime.skill_read_roots``); shield
        evaluates the exemption inside the manager. The provider itself is
        kept for the persist-time checker projection.
        """
        self._skill_read_roots = skill_roots
        self._publish_skill_read_roots()

    def _publish_skill_read_roots(self) -> None:
        """Re-publish the provider's listing when it changed since the last check.

        Develop resolved the roots on every check, so a root appended later or
        a listed folder retargeted as a link takes effect at the next decision.
        Publishing only on change keeps the per-check freshness without
        rebuilding the manager engine for every tool call.
        """
        provider = getattr(self, "_skill_read_roots", None)
        if provider is None:
            return
        try:
            raw = provider()
            items = [raw] if isinstance(raw, (str, Path)) else list(raw or ())
        except Exception:  # noqa: BLE001 - no roots means no exemption
            return
        normalized = sorted(
            Path(str(item)).expanduser().resolve(strict=False).as_posix()
            for item in items
            if str(item or "").strip()
        )
        if normalized == getattr(self, "_published_skill_roots", None):
            return
        self._published_skill_roots = normalized
        super().set_skill_read_roots(normalized or None)

    async def _first_permission_check(
        self,
        tool_name: str,
        normalized_name: str,
        tool_args: dict,
        session_id: str | None,
    ) -> PermissionResult:
        """Refresh the skill-root listing before this call's decision."""
        self._publish_skill_read_roots()
        return await super()._first_permission_check(
            tool_name, normalized_name, tool_args, session_id,
        )

    def _sync_workspace_root(self) -> None:
        """Publish the host-resolved workspace into ``runtime.workspace_root``.

        develop 原通过引擎私有字段 ``_workspace_root`` + ``_rebuild_file_guard`` 热替换；
        manager 架构下统一走 dev-stable 的 ``set_workspace_root`` 通道（写
        ``runtime.*`` 后重发布），仅在解析结果相对已发布配置变化时发布。
        """
        host = getattr(self, "_host", None)
        resolver = getattr(host, "resolve_workspace_dir", None) if host is not None else None
        if resolver is None:
            return
        try:
            workspace = resolver()
            if workspace is None:
                return
            normalized = Path(workspace).expanduser().resolve(strict=False)
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            logger.debug(
                "[PermissionInterruptRail] workspace_resolve_failed: %s",
                exc,
                exc_info=True,
            )
            return
        runtime = self._static_config.get("runtime")
        current = runtime.get("workspace_root") if isinstance(runtime, dict) else None
        if current is not None:
            try:
                if Path(str(current)).expanduser().resolve(strict=False) == normalized:
                    return
            except (OSError, RuntimeError, ValueError) as exc:
                logger.debug(
                    "[PermissionInterruptRail] workspace_compare_failed: %s",
                    exc,
                    exc_info=True,
                )
        self.set_workspace_root(normalized)

    def _runtime_workspace_root(self) -> str | None:
        """The published ``runtime.workspace_root`` for host consumers (P1-3)."""
        runtime = self._static_config.get("runtime")
        value = runtime.get("workspace_root") if isinstance(runtime, dict) else None
        return str(value) if value else None

    def update_config(self, *args: Any, **kwargs: Any) -> None:
        super().update_config(*args, **kwargs)
        self._sync_workspace_root()

    def _native_access_binding(self, normalized_name: str, tool_args: dict):
        """Bind smart native path evidence so file_guard judges the projected access.

        develop 原以 ``NativePathGuardProjection`` 包装引擎 file_guard；manager
        架构下走 shield 的 ``bind_native_accesses`` 通道（FileGuardComponent 只评
        绑定访问，与 core rail 的 shell 证据通道同构）。native 投影优先于 shell
        静态证据，保持 develop 的替换语义。
        """
        access = current_native_path_access(normalized_name, tool_args)
        if access is not None:
            from agent_shield.tool_permission.fileguard.native_context import (
                bind_native_accesses,
            )

            # shield ``evaluate_accesses`` 消费 ``(Path, action)``；投影侧存 str。
            return bind_native_accesses([(Path(access.path), access.action)])
        return super()._native_access_binding(normalized_name, tool_args)

    def _collect_file_guard_persist_accesses(
        self, normalized_name: str, tool_args: dict, permissions_cfg: Any,
    ) -> list[tuple[str, str]]:
        if self._exact_persist_callback is not None and normalized_name == "send_file_to_user":
            from jiuwenswarm.agents.harness.common.rails.permissions.send_file_path_guard import (
                SendFilePathGuardEvaluator,
            )
            result = SendFilePathGuardEvaluator().evaluate(
                permissions=permissions_cfg, workspace_root=(
                    self._host.resolve_workspace_dir() if self._host.resolve_workspace_dir else None
                ),
                trusted_dirs=(), raw_paths=tool_args.get("abs_file_path_list"),
            )
            if result.status == "unevaluable" or result.level == "deny":
                raise ValueError(result.reason)
            return list(result.ask_accesses)
        access = current_native_path_access(normalized_name, tool_args)
        if self._exact_persist_callback is not None and access is not None:
            return super()._collect_file_guard_persist_accesses(
                access.guard_tool, access.guard_args, permissions_cfg,
            )
        return super()._collect_file_guard_persist_accesses(normalized_name, tool_args, permissions_cfg)

    def installed_permission_config(self) -> dict[str, Any]:
        return deepcopy(self._static_config)

    def get_permission_snapshot(self, session_id: str | None = None) -> dict[str, Any]:
        """Return the session snapshot through the execution rail's permission hook.

        Args:
            session_id: Session whose effective permissions should be resolved.

        Returns:
            Effective permissions, including invocation permission overlays.

        Raises:
            ValueError: The host cannot provide a permission snapshot.
        """
        snapshot = self._invoke_permissions_hook(
            self._host.get_permissions_snapshot,
            session_id=session_id,
        )
        if not isinstance(snapshot, dict):
            raise ValueError("Installed permission snapshot unavailable")
        return snapshot

    @contextmanager
    def permission_check_context(self, session_id: str | None = None):
        """Share one provider read across this invocation's existing checks."""
        current = _PERMISSION_SNAPSHOT.get()
        if current is not None and current[0] is self:
            yield
            return
        hook = self._host.get_permissions_snapshot
        snapshot = self._invoke_permissions_hook(hook, session_id=session_id) if hook else None
        token = _PERMISSION_SNAPSHOT.set((self, snapshot))
        try:
            yield
        finally:
            _PERMISSION_SNAPSHOT.reset(token)

    def _get_user_input(self, ctx: Any, subject_id: str) -> Any:
        resume = root_permission_resume_from_context(ctx)
        if resume is not None and resume.card.key.tool_call_id == subject_id:
            return resume.user_input
        return super()._get_user_input(ctx, subject_id)

    def bind_approval_request(self, request: Any, tool_call: Any) -> None:
        """Freeze approval scope on the existing pending request, not a store."""
        if self._exact_persist_callback is None or tool_call is None:
            return
        name, args = self._normalize_tool_name(tool_call.name), self.parse_tool_args(tool_call)
        hook = self._host.get_permissions_snapshot
        permissions = self._invoke_permissions_hook(hook) if hook else self.installed_permission_config()
        if not isinstance(permissions, dict):
            raise ValueError("permission_snapshot_unavailable")
        request.metadata = {
            **(request.metadata or {}),
            "permission_arguments_sha256": approval_arguments_digest(args),
            "permission_ask_accesses": self._collect_file_guard_persist_accesses(
                name, args, permissions,
            ),
        }
        shell_digest = shell_path_digest(name, args)
        if shell_digest is not None:
            request.metadata["permission_shell_path_sha256"] = shell_digest
        request.auto_confirm_key = ""

    def _invoke_permissions_hook(
        self, hook: Any, *args: Any, session_id: str | None = None,
    ) -> Any:
        if hook is not self._host.get_permissions_snapshot:
            return super()._invoke_permissions_hook(hook, *args, session_id=session_id)
        current = _PERMISSION_SNAPSHOT.get()
        if current is not None and current[0] is self:
            return deepcopy(current[1])
        if self._exact_persist_callback is None:
            snapshot = super()._invoke_permissions_hook(hook, *args, session_id=session_id)
            if isinstance(snapshot, dict):
                from jiuwenswarm.runtime.run_permissions import overlay_run_permissions
                return overlay_run_permissions(snapshot)
            return snapshot
        try:
            snapshot = super()._invoke_permissions_hook(hook, *args, session_id=session_id)
        except Exception:
            snapshot = None
        from jiuwenswarm.runtime.run_permissions import overlay_run_permissions
        return overlay_run_permissions(snapshot) if isinstance(snapshot, dict) else None

    async def resolve_interrupt(
        self,
        ctx: AgentCallbackContext,
        tool_call: Any,
        user_input: Any,
        auto_confirm_config: dict | None = None,
    ) -> Any:
        from jiuwenswarm.runtime.run_permissions import (
            RUN_PERMISSIONS, overlay_run_permissions,
        )

        levels = RUN_PERMISSIONS.get()
        if levels is None:
            levels = getattr(self, "run_permission_levels", None)
        run_token = RUN_PERMISSIONS.set(levels)
        normalized_name = self._normalize_tool_name(tool_call.name) if tool_call else ""
        level = levels.get(normalized_name) if levels else None
        if level == "deny":
            RUN_PERMISSIONS.reset(run_token)
            return self.reject(tool_result="[PERMISSION_DENIED] run policy")
        original_config = self.installed_permission_config() if levels else None
        original_hook = self._host.permission_scene_hook if levels and level == "ask" else None
        if original_config is not None:
            self.update_config(overlay_run_permissions(original_config))
        if original_hook is not None:
            async def preserve_scene_rejection(scene_input: Any) -> Any:
                outcome = await original_hook(scene_input)
                return outcome if outcome is not None and outcome[0] == "reject" else None
            self._host.permission_scene_hook = preserve_scene_rejection
        try:
            decision = await self._resolve_interrupt_with_run_policy(
                ctx, tool_call, user_input, auto_confirm_config
            )
            from jiuwenswarm.runtime.client_tools import supports_host_approval
            if not supports_host_approval(ctx, self) and getattr(decision, "request", None) is not None:
                return self.reject(tool_result="[PERMISSION_DENIED] This channel has no human approval interface.")
            return decision
        finally:
            RUN_PERMISSIONS.reset(run_token)
            if original_hook is not None:
                self._host.permission_scene_hook = original_hook
            if original_config is not None:
                self.update_config(original_config)

    async def _resolve_interrupt_with_run_policy(
        self, ctx: AgentCallbackContext, tool_call: Any, user_input: Any,
        auto_confirm_config: dict | None,
    ) -> Any:
        if self._exact_persist_callback is None:
            return await super().resolve_interrupt(
                ctx, tool_call, user_input, auto_confirm_config
            )
        snapshot_hook = self._host.get_permissions_snapshot
        if snapshot_hook is not None and not isinstance(self._invoke_permissions_hook(snapshot_hook), dict):
            return self.reject(tool_result="[PERMISSION_DENIED] permission_snapshot_unavailable")
        if (
            self._host.get_permissions_snapshot is None
            and tool_call is not None
            and current_native_path_access(tool_call.name, self.parse_tool_args(tool_call)) is not None
        ):
            return self.reject(tool_result="[PERMISSION_DENIED] native_path_snapshot_unavailable")
        payload = self.parse_confirm_payload(user_input)
        attempt = _ExactPersistAttempt(tool_call_id=self._resolve_tool_call_id(tool_call))
        token = _EXACT_PERSIST_ATTEMPT.set(attempt)
        try:
            if payload is not None and payload.approved:
                from jiuwenswarm.runtime.run_permissions import RUN_PERMISSIONS
                if payload.auto_confirm and RUN_PERMISSIONS.get() is not None:
                    return self.reject(tool_result="[PERMISSION_DENIED] run_policy_remember_unsupported")
                resume = root_permission_resume_from_context(ctx)
                request = (
                    resume.card.request if resume is not None
                    else getattr(ctx.extra.get("_interrupt_decision"), "request", None)
                )
                metadata = getattr(request, "metadata", {}) or {}
                args = self.parse_tool_args(tool_call)
                if metadata.get("permission_arguments_sha256") != approval_arguments_digest(args):
                    self._remove_exact_auto_confirm(ctx, tool_call)
                    return self.reject(tool_result="[PERMISSION_DENIED] approval_context_changed")
                expected_shell = metadata.get("permission_shell_path_sha256")
                name = self._normalize_tool_name(tool_call.name)
                if expected_shell is not None and expected_shell != shell_path_digest(name, args):
                    self._remove_exact_auto_confirm(ctx, tool_call)
                    return self.reject(tool_result="[PERMISSION_DENIED] approval_context_changed")
                attempt.accesses = tuple(tuple(item) for item in metadata.get("permission_ask_accesses", ()))
                attempt.approved = True
                attempt.session_only = payload.wants_session_persist()
                attempt.remember_requested = (
                    attempt.session_only or payload.wants_permanent_persist()
                )
                try:
                    if not self._exact_persist_callback(
                        self._normalize_tool_name(tool_call.name), args, attempt.accesses,
                        attempt.session_only, True,
                    ):
                        raise PermissionApprovalInvalidated("approval_validation_failed")
                    attempt.validation_succeeded = True
                except Exception as exc:
                    self._log_exact_persist_failure(
                        normalized_name=self._normalize_tool_name(tool_call.name), attempt=attempt,
                        session_id=self._resolve_session_id(ctx), phase="validate", error=exc,
                    )
                    self._remove_exact_auto_confirm(ctx, tool_call)
                    return self.reject(tool_result="[PERMISSION_DENIED] approval_invalidated")
            decision = await super().resolve_interrupt(
                ctx, tool_call, user_input, auto_confirm_config
            )
            if attempt.invalidated:
                self._remove_exact_auto_confirm(ctx, tool_call)
                return self.reject(tool_result="[PERMISSION_DENIED] approval_invalidated")
            if attempt.remember_unavailable and isinstance(decision, ApproveResult):
                self._remove_exact_auto_confirm(ctx, tool_call)
                record_reviewer_tool_result_metadata(
                    ctx.extra, tool_call_id=attempt.tool_call_id,
                    metadata={"reviewer_reason_code": "manual_allow_once_remember_unavailable"},
                )
            if payload is not None and payload.wants_permanent_persist() and attempt.persisted:
                self._remove_exact_auto_confirm(ctx, tool_call)
            return decision
        except BaseException:
            if (payload is not None and payload.wants_permanent_persist()) or attempt.attempted:
                self._remove_exact_auto_confirm(ctx, tool_call)
            raise
        finally:
            _EXACT_PERSIST_ATTEMPT.reset(token)

    def _persist_allow_always(
        self, normalized_name: str, tool_args: dict, ask_accesses: list[tuple[str, str]] | None = None,
        *, session_id: str | None = None,
    ) -> bool:
        from jiuwenswarm.runtime.run_permissions import RUN_PERMISSIONS
        if RUN_PERMISSIONS.get() is not None:
            return False
        callback = self._exact_persist_callback
        if callback is None:
            return super()._persist_allow_always(
                normalized_name, tool_args, ask_accesses, session_id=session_id,
            )
        attempt = _EXACT_PERSIST_ATTEMPT.get()
        if attempt is None:
            return False
        attempt.attempted = True
        try:
            attempt.persisted = bool(callback(
                normalized_name, dict(tool_args), attempt.accesses, attempt.session_only,
            ))
            return attempt.persisted
        except Exception as exc:
            if isinstance(exc, PermissionRememberUnavailable):
                if attempt.approved and attempt.remember_requested and attempt.validation_succeeded:
                    attempt.remember_unavailable = True
                    logger.info(
                        "[PermissionInterruptRail] permission.remember.unavailable "
                        "session_id=%s tool_call_id=%s tool=%s phase=persist "
                        "request_scope=%s actual_scope=once persisted=false reason_code=%s",
                        session_id, attempt.tool_call_id, normalized_name,
                        "session" if attempt.session_only else "user", str(exc),
                    )
                    return False
            attempt.invalidated = True
            self._log_exact_persist_failure(
                normalized_name=normalized_name, attempt=attempt,
                session_id=session_id, phase="persist", error=exc,
            )
            return False

    @staticmethod
    def _log_exact_persist_failure(
        *, normalized_name: str, attempt: _ExactPersistAttempt,
        session_id: str | None, phase: str, error: Exception,
    ) -> None:
        known = isinstance(error, (PermissionApprovalInvalidated, PermissionRememberUnavailable))
        request_scope = "unknown"
        if attempt.approved:
            request_scope = "session" if attempt.session_only else "user" if attempt.remember_requested else "once"
        logger.warning(
            "[PermissionInterruptRail] permission.approval.invalidated "
            "session_id=%s tool_call_id=%s tool=%s phase=%s "
            "request_scope=%s reason_code=%s error_type=%s",
            session_id, attempt.tool_call_id, normalized_name, phase,
            request_scope,
            str(error) if known else "unexpected_error", type(error).__name__,
            exc_info=not known,
        )

    def _should_store_auto_confirm(
        self, *, approved: bool, auto_confirm: bool, session: Any,
        auto_confirm_key: str, persisted: bool, permanent: bool = False,
    ) -> bool:
        attempt = _EXACT_PERSIST_ATTEMPT.get()
        if self._exact_persist_callback is not None and attempt is not None and attempt.remember_unavailable:
            return False
        return super()._should_store_auto_confirm(
            approved=approved, auto_confirm=auto_confirm, session=session,
            auto_confirm_key=auto_confirm_key, persisted=persisted, permanent=permanent,
        )

    def _persist_session_allow(
        self, normalized_name: str, tool_args: dict, ask_accesses: list[tuple[str, str]] | None = None,
        *, session_id: str | None = None,
    ) -> bool:
        if self._exact_persist_callback is None:
            return super()._persist_session_allow(
                normalized_name, tool_args, ask_accesses, session_id=session_id,
            )
        return self._persist_allow_always(
            normalized_name, tool_args, ask_accesses, session_id=session_id,
        )

    def _persist_merged_allow(self, *args: Any, **kwargs: Any) -> bool:
        from jiuwenswarm.runtime.run_permissions import RUN_PERMISSIONS
        if RUN_PERMISSIONS.get() is not None:
            return False
        return super()._persist_merged_allow(*args, **kwargs)

    def _remove_exact_auto_confirm(self, ctx: Any, tool_call: Any) -> None:
        session = getattr(ctx, "session", None)
        key = self._get_auto_confirm_key(tool_call)
        if session is None or not key:
            return
        config = session.get_state(INTERRUPT_AUTO_CONFIRM_KEY)
        if not isinstance(config, dict) or key not in config:
            return
        updated = dict(config)
        updated.pop(key, None)
        session.update_state({INTERRUPT_AUTO_CONFIRM_KEY: updated})

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        self.subagent_approvals.bind_turn(ctx)

    async def after_invoke(self, ctx: AgentCallbackContext) -> None:
        await self.subagent_approvals.release_turn(ctx)

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        if plan_hard_rejected(ctx) or root_nonpermission_resume_from_context(ctx) is not None:
            return
        if self.consume_team_tool_card is not None:
            try:
                call_id = self._resolve_tool_call_id(ctx.inputs.tool_call)
                answer = self.find_own_answer(ctx.extra, call_id)
                if answer and not answer.carried:
                    interrupt_id = answer.request.interrupt_id
                    if not call_id or not interrupt_id:
                        raise AbortError("Missing team tool approval identity")
                    if not await asyncio.to_thread(self.consume_team_tool_card, call_id, interrupt_id):
                        raise AbortError("Team tool approval already consumed")
            except AbortError:
                raise
            except Exception as exc:
                # The callback dispatcher continues on ordinary exceptions.
                raise AbortError("Could not verify team tool approval") from exc
        self._sync_workspace_root()
        try:
            return await super().before_tool_call(ctx)
        except AbortError as exc:
            cause = getattr(exc, "cause", None)
            request = getattr(cause, "request", None)
            if request is None:
                raise
            tool_call = ctx.inputs.tool_call
            self.bind_approval_request(request, tool_call)
            subject = current_execution_subject()
            if subject is None or subject.kind != "subagent" or not self.subagent_approvals.is_web_channel:
                mark_permission_interrupt_request(ctx, request)
                raise

        answer = await self.subagent_approvals.ask(
            subject, tool_call, self.parse_tool_args(tool_call), request.metadata or {},
            single_use=getattr(self, "run_permission_levels", None) is not None,
        )
        if answer.approved:
            # Re-read the policy after waiting for the parent.
            token = _PERMISSION_SNAPSHOT.set(None)
            try:
                decision = await self.resolve_interrupt(ctx, tool_call, answer)
            finally:
                _PERMISSION_SNAPSHOT.reset(token)
        else:
            decision = self.reject(tool_result=answer.feedback)
        ctx.extra["_interrupt_decision"] = decision
        self._apply_decision(ctx, tool_call, ctx.inputs.tool_name, decision)


__all__ = ["JiuwenSwarmPermissionInterruptRail"]

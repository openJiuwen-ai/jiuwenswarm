# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Interrupt helpers for DeepAgent.

Provides utilities for converting interrupt payloads to frontend format
and building permission rails.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any, Mapping

from collections.abc import Callable
from copy import deepcopy

from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.single_agent.interrupt.response import InterruptKind
from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY, match_answers, pending_interrupts

from agent_gateway.common.interrupt_resume import answers_paused_calls

from jiuwenswarm.agents.harness.code.prompt.plan_approval import (
    PLAN_CONTENT_METADATA_KEY,
    PLAN_LANGUAGE_METADATA_KEY,
    build_plan_approval_actions,
)
from jiuwenswarm.agents.harness.code.rails.code_plan_approval_interrupt_rail import (
    build_plan_approval_options_from_message,
    extract_plan_approval_content,
    is_plan_approval_message,
    strip_inline_plan_approval_choices,
)
from jiuwenswarm.agents.harness.common.a4p.action_scope import ACTION_SCOPE_POLICY
from jiuwenswarm.agents.harness.common.rails.cua_delegation_approval_rail import (
    CUA_SUBAGENT_TYPE,
    is_cua_delegation_approval_message,
)
from jiuwenswarm.agents.harness.common.rails.interrupt.permission_options import (
    ALLOW_ONCE,
    ALWAYS_ALLOW,
    REJECT,
    SESSION_ALLOW,
    resolve_permission_action,
)
from jiuwenswarm.enterprise import is_enterprise
from jiuwenswarm.agents.harness.common.rails.permissions.tool_invocation_key import (
    ToolInvocationKeyV1,
)
from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue import (
    RootPermissionCard,
    RootPermissionQueue,
)
from jiuwenswarm.agents.harness.common.rails.permissions.reviewer_redaction import (
    redact_secret_values,
    sanitize_permission_ui_payload,
)
from jiuwenswarm.common.paths import logger

SKILL_EVOLUTION_APPROVAL_SCHEMA = "openjiuwen.skill_evolution_approval.v1"
EVOLUTION_INTERRUPT_SOURCE = "evolution_interrupt"
LEGACY_SKILL_EVOLUTION_APPROVAL_SOURCE = "skill_evolution_approval"
EVOLUTION_INTERRUPT_METADATA_SOURCES = frozenset(
    {
        EVOLUTION_INTERRUPT_SOURCE,
        LEGACY_SKILL_EVOLUTION_APPROVAL_SOURCE,
    }
)
SKILL_EVOLUTION_APPROVAL_TOOL_KINDS = {
    "evolve_skill_experiences": "evolve",
    "simplify_skill_experiences": "simplify",
}

_AUTO_REVIEWER_UI_METADATA_KEYS = (
    "action_summary",
    "contract_gate_missing_evidence",
    "decision_source",
    "evidence_summary",
    "fallback_reason",
    "final_reviewer_status",
    "manual_reason_code",
    "manual_reason_summary",
    "remaining_forbidden_actions",
    "reviewer_status",
    "risk_level",
    "tool_category",
    "user_authorization",
    "user_review_hint",
)
_AUTO_REVIEWER_UI_LIST_METADATA_KEYS = frozenset(
    {"contract_gate_missing_evidence", "remaining_forbidden_actions"}
)
_AUTO_REVIEWER_UI_MAX_LIST_ITEMS = 8
_AUTO_REVIEWER_UI_MAX_TEXT_LENGTH = 512


def has_pending_skill_evolution_approval(agent: Any, *, answer: InteractiveInput | None = None) -> bool:
    """Check live skill approvals, optionally restricted to those answered by this input."""
    loop_session = getattr(agent, "loop_session", None)
    if loop_session is None:
        return False
    state = loop_session.get_state(INTERRUPTION_KEY)
    pending = pending_interrupts(state)
    matched = match_answers(answer, pending).answers if answer is not None else None
    return any(
        interrupt.kind == InterruptKind.SKILL_EVOLUTION_APPROVAL
        and (matched is None or interrupt.interrupt_id in matched)
        for interrupt in pending
    )


def resolve_permission_workspace_dir(session_id: str | None = None) -> Path:
    """Default file_guard workspace for manual permission mode.

    Prefer an already-bound projectless task root (Documents/JiuwenSwarm) so
    file_guard matches the operational workspace used by bash and file tools.
    Fall back to the legacy per-session directory under agent/workspace/projects.
    """
    from jiuwenswarm.common.projectless_workspace import (
        get_registered_projectless_task_root,
    )
    from jiuwenswarm.common.paths import get_default_project_session_workspace_dir

    registered = get_registered_projectless_task_root(session_id)
    if registered is not None:
        return registered
    return get_default_project_session_workspace_dir(session_id)


def merge_permission_trusted_dirs(
    trusted_dirs: list[str] | None = None,
    project_dir: str | None = None,
) -> list[str]:
    """Merge request trusted_dirs with frontend project_dir for file_guard."""
    merged: list[str] = []
    seen: set[str] = set()

    def _add(raw: Any) -> None:
        text = str(raw or "").strip()
        if not text:
            return
        try:
            key = str(Path(text).expanduser().resolve(strict=False))
        except (OSError, RuntimeError, ValueError):
            key = text
        folded = key.casefold()
        if folded in seen:
            return
        seen.add(folded)
        merged.append(key)

    if isinstance(trusted_dirs, (list, tuple)):
        for item in trusted_dirs:
            _add(item)
    _add(project_dir)
    return merged


def apply_permission_trusted_dirs(
    rail: Any,
    *,
    trusted_dirs: list[str] | None = None,
    project_dir: str | None = None,
) -> None:
    """Hot-update file_guard trusted prefixes: client dirs plus project_dir."""
    setter = getattr(rail, "set_trusted_dirs", None)
    if not callable(setter):
        return
    setter(merge_permission_trusted_dirs(trusted_dirs, project_dir))


def has_interrupt_resume_payload(params: Any) -> bool:
    if not isinstance(params, dict):
        return False
    if not str(params.get("request_id") or "").strip():
        return False
    answers = params.get("answers")
    return isinstance(answers, list) and bool(answers)


def is_interrupt_resume_payload(params: Any, channel_id: str = "") -> bool:
    if answers_paused_calls(params) or is_subagent_approval_answer(params, channel_id):
        return True
    if not has_interrupt_resume_payload(params):
        return False
    if str(params.get("source") or "").strip() != LEGACY_SKILL_EVOLUTION_APPROVAL_SOURCE:
        return False
    evolution_meta = params.get("evolution_meta")
    return (
        isinstance(evolution_meta, dict)
        and evolution_meta.get("approval_transport") == "interrupt"
    )


def is_subagent_approval_answer(params: Any, channel_id: str = "") -> bool:
    """Route delegated subagent answers outside the waiting parent's work lane."""
    if not has_interrupt_resume_payload(params):
        return False
    source = str(params.get("source") or "").strip()
    if not is_enterprise() and (channel_id != "web" or source != "subagent_tool_permission"):
        return False
    return source in {"subagent_skill_load", "subagent_tool_permission"} and str(
        params["request_id"]
    ).startswith(source + "_")


_MEMBER_PERMISSION_LEVELS = frozenset({"allow", "ask", "deny"})


def _normalize_member_permissions_override(
    raw: Mapping[str, Any] | None,
) -> dict[str, str]:
    """Canonicalize per-member tool levels, failing closed on invalid input."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise TypeError("member_permissions_override_must_be_mapping")
    from jiuwenswarm.common.permission_tools import (
        normalize_permission_tool_name,
        stricter_permission_level,
    )

    levels: dict[str, str] = {}
    for raw_name, raw_level in raw.items():
        name = normalize_permission_tool_name(raw_name)
        if not name:
            logger.warning(
                "[InterruptHelpers] member permission override invalid "
                "tool=%r; failing closed",
                raw_name,
            )
            raise ValueError("invalid_member_permission_tool_name")
        level = str(raw_level).strip().lower() if isinstance(raw_level, str) else ""
        if level not in _MEMBER_PERMISSION_LEVELS:
            logger.warning(
                "[InterruptHelpers] member permission override tool=%s "
                "level=%r invalid; failing closed as deny",
                name,
                raw_level,
            )
            level = "deny"
        existing = levels.get(name)
        levels[name] = (
            stricter_permission_level(existing, level) if existing is not None else level
        )
    return levels


def build_permission_rail(
    config: dict[str, Any],
    llm: Any = None,
    model_name: str | None = None,
    session_id: str | None = None,

    *,
    enable_auto_permission: bool = False,
    installed_permissions: dict[str, Any] | None = None,
    workspace_root: Any = None,
    platform_trusted_root: Any = None,
    sys_operation: Any = None,
    permissions_changed_notifier: Callable[[], None] | None = None,
    browser_runtime_security_profile: Any = None,
    trusted_search_urls: Any = None,
    channel_id: str = "",
    session_artifact_paths: Any = None,
    permission_key: str | None = None,
    is_team_teammate: bool = False,
    base_rail_factory: Callable[..., Any] | None = None,
    policy_evaluator_factory: Callable[..., Any] | None = None,
    unattended_clouddoc: Callable[[], dict[str, Any] | None] | None = None,
    member_permissions_override: Mapping[str, str] | None = None,
    member_id: str | None = None,
) -> Any | None:
    """Build openjiuwen PermissionInterruptRail for tool permission checks.

    Args:
        config: Agent config dict containing permissions section
        llm: LLM instance for risk assessment
        model_name: Model name for risk assessment
        session_id: Host identity for User/Session compose and persist
        installed_permissions: Composed initial snapshot for explicit auto mode
        permission_key: Optional per-instance manager registration for a team member.
        is_team_teammate: Keep the session-level preflight rail owned by the leader.
        unattended_clouddoc: Returns this turn's cloud-document authorization
            snapshot, or None when the turn is not an unattended one. The scene
            hook runs while a tool is executing, where the request contextvars
            are no longer bound, so the caller that owns the snapshot supplies it.
        member_permissions_override: Optional teammate-level tool restrictions.
            Applied as a tightening overlay to the published policy and every
            refreshed host snapshot.
        member_id: Stable teammate identity used to isolate its manager key.

    Returns:
        The permission rail, or None when neither full nor always-on checks are configured.
    """
    from openjiuwen.harness.security import (
        PermissionConfirmationRequest,
        PermissionConfirmResponse,
        PermissionSceneHookInput,
        ToolPermissionHost,
    )

    from jiuwenswarm.agents.harness.common.rails.permissions.permission_compose import (
        compose_host_effective_permissions,
        permission_rail_required,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions.permissions_layers import (
        load_session_permissions,
        load_user_permissions,
        persist_session_overlay_from_effective,
        persist_user_overlay_from_effective,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import (
        SKILLS_REBUILD_SILENT,
        TOOL_PERMISSION_CHANNEL_ID,
        TOOL_PERMISSION_REQUEST_ID,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions.auto_config import (
        is_auto_permission_enabled,
        normalize_permissions_for_runtime,
    )
    from jiuwenswarm.agents.harness.common.a4p.execution_context import (
        AUTHORIZATION_EXECUTION_CONTEXTS,
    )
    from jiuwenswarm.common.config import get_config
    from e2a.acp.acp_tool_updates import build_acp_tool_descriptor
    from jiuwenswarm.common.paths import get_config_file

    bound_channel_id = str(channel_id or "").strip()
    inline_permissions = config.get("permissions", {})
    if not isinstance(inline_permissions, dict):
        inline_permissions = {}
    if installed_permissions is not None:
        if not isinstance(installed_permissions, dict):
            raise TypeError("installed_permissions_must_be_dict")
        if not enable_auto_permission:
            raise ValueError("installed_permissions_requires_auto_permission")
        if not is_auto_permission_enabled(installed_permissions):
            raise ValueError("installed_permissions_requires_enabled_auto_mode")
    if enable_auto_permission and not is_auto_permission_enabled(inline_permissions):
        raise ValueError("auto_permission_activation_requires_enabled_auto_mode")
    normalized_member_override = _normalize_member_permissions_override(
        member_permissions_override,
    )
    normalized_member_id = str(member_id or "").strip()
    if normalized_member_override and not normalized_member_id:
        raise ValueError("member_id_required_for_member_permissions_override")
    member_scoped_permissions = bool(normalized_member_override)
    member_scoped_rail = is_team_teammate or member_scoped_permissions
    from jiuwenswarm.agents.harness.common.a4p.preflight import unregister_preflight_rail

    # Member rails carry their own permission_key; never let them replace or
    # clear the session-level preflight rail used by the main agent.
    if session_id and not member_scoped_rail:
        unregister_preflight_rail(str(session_id).strip())
    logger.debug(
        "[InterruptHelpers] build_permission_rail called: enabled=%s session_id=%s",
        inline_permissions.get("enabled", False),
        session_id,
    )

    # 权限 rail 一律注册转发类 meta-tool 展开契约（幂等，enabled 与否都注册，
    # 对齐 dev-stable S_17 装配点契约）：invoke_tool 等转发器的外层判定展开到
    # 内层真实调用，堵住外层 defaults 放行携带内层命令穿透的绕过路径
    # （issue #6499）。注册（含 agent_shield 依赖漂移导致的 ImportError）不
    # 冒泡——按 fail-open 装配契约告警并降级为仅外层判定，rail 照常构建。
    try:
        from jiuwenswarm.agents.harness.common.rails.permissions.permission_runtime import (
            install_meta_tool_expanders,
        )

        install_meta_tool_expanders()
    except Exception:
        logger.warning(
            "[InterruptHelpers] meta-tool expander registration failed; "
            "forwarded tools fall back to outer-name-only judgment",
            exc_info=True,
        )

    full_permissions = bool(inline_permissions.get("enabled"))
    if not permission_rail_required(inline_permissions) and not normalized_member_override:
        logger.info("[InterruptHelpers] Permission system is disabled, returning None")
        return None

    bound_session_id = str(session_id).strip() if session_id else None
    permission_config = (
        deepcopy(installed_permissions) if installed_permissions is not None
        else compose_host_effective_permissions(
            global_permissions=inline_permissions,
            user_permissions=load_user_permissions(),
            session_permissions=load_session_permissions(bound_session_id),
            session_id=bound_session_id,
            auto_mode=enable_auto_permission,
        )
    )
    if normalized_member_override:
        from openjiuwen.agent_teams.security.narrowing import narrow_permissions

        def _narrow_member_permissions(cfg: dict[str, Any]) -> dict[str, Any]:
            return narrow_permissions(cfg, normalized_member_override)
    else:

        def _narrow_member_permissions(cfg: dict[str, Any]) -> dict[str, Any]:
            return cfg

    permission_config = _narrow_member_permissions(permission_config)

    def _collect_optional_tool_tags(cfg: dict[str, Any]) -> list[str]:
        # openjiuwen PermissionInterruptRail 会拦截所有工具；
        # 这里的 tool_names 仅作为标签展示/日志辅助（尽量覆盖 tools + rules 声明）。
        names: set[str] = set()
        tools_cfg = cfg.get("tools") or {}
        if isinstance(tools_cfg, dict):
            for k in tools_cfg.keys():
                label = str(k).strip()
                if label:
                    names.add(label)
        rules = cfg.get("rules") or []
        if isinstance(rules, list):
            for entry in rules:
                if not isinstance(entry, dict):
                    continue
                raw_tools = entry.get("tools")
                if raw_tools is None:
                    continue
                if isinstance(raw_tools, str):
                    raw_tools = [raw_tools]
                if isinstance(raw_tools, list):
                    for item in raw_tools:
                        if isinstance(item, str) and item.strip():
                            names.add(item.strip())
        return sorted(names)

    tool_names = _collect_optional_tool_tags(permission_config)
    logger.info(
        "[InterruptHelpers] tools_config keys: %s, rail tool_names (with rules): %s",
        list((permission_config.get("tools") or {}).keys()),
        tool_names,
    )
    logger.info(
        "[InterruptHelpers] Building PermissionInterruptRail with tool_names=%s llm=%s model_name=%s",
        tool_names,
        llm is not None,
        model_name,
    )
    try:
        def _effective_session_id(session_id: str | None = None) -> str | None:
            sid = (session_id or "").strip()
            return sid or bound_session_id

        def _persist_allow_rule(
            permissions: dict[str, Any], session_id: str | None = None
        ) -> bool:
            try:
                return persist_user_overlay_from_effective(
                    permissions, session_id=_effective_session_id(session_id)
                )
            except Exception as exc:
                logger.warning("[InterruptHelpers] persist_allow_rule failed: %s", exc)
                return False

        def _persist_session_allow_rule(
            permissions: dict[str, Any], session_id: str | None = None
        ) -> bool:
            sid = _effective_session_id(session_id)
            if not sid:
                logger.warning("[InterruptHelpers] persist_session_allow_rule skipped: no session_id")
                return False
            try:
                return persist_session_overlay_from_effective(sid, permissions)
            except Exception as exc:
                logger.warning("[InterruptHelpers] persist_session_allow_rule failed: %s", exc)
                return False

        def _resolve_session_id(ctx: Any) -> str | None:
            session = getattr(ctx, "session", None)
            if session is None:
                return None
            for attr_name in ("get_session_id", "session_id"):
                attr = getattr(session, attr_name, None)
                try:
                    value = attr() if callable(attr) else attr
                except Exception:
                    value = None
                if isinstance(value, str) and value.strip():
                    return value.strip()
            return None

        def _job_id_from_cron_request_id(request_id: str | None) -> str:
            rid = str(request_id or "").strip()
            if not rid.startswith("cron-"):
                return ""
            body = rid[len("cron-"):]
            if body.startswith("session-create-"):
                body = body[len("session-create-"):]
            job_part, sep, ts = body.rpartition(":")
            if sep and ts.isdigit() and job_part.strip():
                return job_part.strip()
            return ""

        def _resolve_cron_job_id(
            metadata: dict[str, Any],
            *,
            request_id: str | None = None,
        ) -> str:
            cron = metadata.get("cron") if isinstance(metadata, dict) else None
            if isinstance(cron, dict):
                job_id = str(cron.get("job_id") or cron.get("jobId") or "").strip()
                if job_id:
                    return job_id
            if isinstance(metadata, dict):
                job_id = str(metadata.get("cron_id") or "").strip()
                if job_id:
                    return job_id
            return _job_id_from_cron_request_id(
                request_id
                or (metadata.get("request_id") if isinstance(metadata, dict) else None)
                or TOOL_PERMISSION_REQUEST_ID.get()
            )

        async def _request_permission_confirmation(
            req: PermissionConfirmationRequest,
        ) -> PermissionConfirmResponse | str | None:
            # skills.rebuild 静默 follow-up 使用临时 session，无法弹 UI 审批；
            # 若返回 "interrupt"，Agent 会停在 bash/write 上却仍被当成重建成功。
            if SKILLS_REBUILD_SILENT.get():
                tool_name = getattr(getattr(req, "tool_call", None), "name", "") or ""
                logger.info(
                    "[InterruptHelpers] auto-approve permission for silent skills.rebuild tool=%s",
                    tool_name,
                )
                return PermissionConfirmResponse(
                    approved=True,
                    auto_confirm=False,
                    feedback="",
                )

            session_id = _resolve_session_id(req.ctx)
            execution_context = AUTHORIZATION_EXECUTION_CONTEXTS.get(session_id)
            if execution_context is None:
                # Tool ctx session_id can diverge from the host request session;
                # fall back to the host request id stamped on this asyncio task.
                # Do not pass the divergent tool session_id as a filter — that
                # would reject the only correct host context. Colliding
                # request_ids across sessions fail closed inside the lookup.
                execution_context = AUTHORIZATION_EXECUTION_CONTEXTS.get_by_request_id(
                    TOOL_PERMISSION_REQUEST_ID.get()
                )
            # A4P gate / attempt / intent tokens are bound on the host session.
            host_session_id = (
                execution_context.session_id
                if execution_context is not None
                else _effective_session_id(session_id)
            )
            channel = (
                execution_context.channel_id
                if execution_context is not None and execution_context.channel_id
                else (TOOL_PERMISSION_CHANNEL_ID.get() or bound_channel_id or "web")
            )

            tool_call = req.tool_call
            tool_name = getattr(tool_call, "name", "") if tool_call is not None else ""
            tool_args_raw = getattr(tool_call, "arguments", None) if tool_call is not None else None
            tool_args = _normalize_tool_args(tool_args_raw) or {}

            if tool_name == "request_a4p_intent_authorization":
                return PermissionConfirmResponse(
                    approved=True,
                    auto_confirm=False,
                    feedback="",
                )

            def _matching_a4p_attempt() -> Any | None:
                attempt = AUTHORIZATION_EXECUTION_CONTEXTS.get_attempt(host_session_id)
                if attempt is None or execution_context is None:
                    return None
                if attempt.request_id != execution_context.request_id or attempt.status == "not_requested":
                    return None
                return attempt

            def _deny_a4p_attempt(
                attempt: Any,
                *,
                verification_error: str = "",
            ) -> PermissionConfirmResponse:
                code = (
                    "A4P_SCOPE_DENIED"
                    if attempt.status == "approved"
                    else "A4P_AUTHORIZATION_UNAVAILABLE"
                )
                detail = (
                    verification_error
                    or attempt.error
                    or "the approved token does not match the actual action and params"
                )
                return PermissionConfirmResponse(
                    approved=False,
                    auto_confirm=False,
                    feedback=(
                        f"[{code}] A4P authorization status={attempt.status}; "
                        f"tool={tool_name}; {detail}. "
                        "Correct the action scope and request authorization again; "
                        "do not retry the protected call unchanged."
                    ),
                )

            cron_job_id = ""
            metadata = (
                dict(execution_context.metadata)
                if execution_context is not None and isinstance(execution_context.metadata, dict)
                else {}
            )
            host_request_id = (
                execution_context.request_id
                if execution_context is not None
                else TOOL_PERMISSION_REQUEST_ID.get()
            )
            is_cron = (
                channel == "__cron__"
                or bool(metadata.get("cron"))
                or bool(metadata.get("cron_id"))
                or str(host_request_id or "").startswith("cron-")
            )
            is_interactive_web = bool(
                execution_context is not None
                and execution_context.is_interactive_web
            )

            def _deny_cron_scope(reason: str) -> PermissionConfirmResponse:
                from jiuwenswarm.common.i18n import resolved_runtime_language, t

                return PermissionConfirmResponse(
                    approved=False,
                    auto_confirm=False,
                    feedback=(
                        "[A4P_CRON_SCOPE_DENIED] "
                        + t(
                            "a4p.cron_scope_denied",
                            language=resolved_runtime_language(),
                            job=cron_job_id or "unknown",
                            tool=tool_name or "unknown",
                            reason=reason,
                        )
                    ),
                )

            def _reject_cron_unattended(reason: str) -> PermissionConfirmResponse | None:
                """Unattended rejection of a cron red line: enterprise rejects non-interactively
                with an audit record, the standard edition keeps the A4P response."""
                if is_enterprise():
                    from jiuwenswarm.agents.harness.common.rails.permissions.permission_runtime import (
                        reject_unattended_ask,
                    )

                    reject_unattended_ask(
                        session_id=session_id or host_session_id or "",
                        tool_name=tool_name,
                        tool_args=tool_args_raw,
                        result=getattr(req, "result", None),
                        audit_logger=logger,
                    )
                    return None
                return _deny_cron_scope(reason)

            # Enterprise full access / unattended scheduled task: a routine tool baseline ASK is
            # granted once by the host (auto_confirm=False, no authorization memory is written);
            # red lines such as explicit rules, built-in high-risk commands, sensitive paths,
            # defaults.* or arbitrary-command tools keep the confirmation. A cron red line never
            # waits on an approval card: it goes to the A4P branch below (a valid token may still
            # grant it), otherwise it is rejected non-interactively with an audit record.
            if is_enterprise():
                from jiuwenswarm.agents.harness.common.rails.permissions.permission_runtime import (
                    is_routine_session_ask,
                )
                from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
                    get_session_authorization_mode,
                )
                from jiuwenswarm.common.cron_session import is_cron_execution_session

                unattended = bool(
                    is_cron
                    or is_cron_execution_session(session_id)
                    or is_cron_execution_session(host_session_id)
                )
                full_access = (
                    get_session_authorization_mode(host_session_id or session_id) == "full_access"
                )
                if unattended or full_access:
                    result = getattr(req, "result", None)
                    if is_routine_session_ask(result, tool_name):
                        return PermissionConfirmResponse(
                            approved=True,
                            auto_confirm=False,
                            persist_allow=False,
                            feedback="",
                        )
                    if unattended and not is_cron:
                        # is_cron falls through to the A4P branch below: a valid intent token may
                        # still grant the red line.
                        from jiuwenswarm.agents.harness.common.rails.permissions.permission_runtime import (
                            reject_unattended_ask,
                        )

                        reject_unattended_ask(
                            session_id=session_id or host_session_id or "",
                            tool_name=tool_name,
                            tool_args=tool_args_raw,
                            result=result,
                            audit_logger=logger,
                        )
                        return None

            # Session approval outcomes only govern actions A4P can authorize.
            # Unlisted tools continue through the host's normal approval checks.
            if is_cron:
                cron_job_id = _resolve_cron_job_id(metadata, request_id=host_request_id)
            if (is_cron or is_interactive_web) and tool_name in ACTION_SCOPE_POLICY:
                try:
                    from jiuwenswarm.agents.harness.common.a4p.runtime import (
                        get_a4p_runtime,
                        is_a4p_preauthorization_active,
                        resolve_a4p_identity,
                    )

                    # Start from process get_config() (patchable); overlay rail
                    # snapshot / session bind only when they actually carry a4p.
                    process_cfg = get_config()
                    process_cfg = (
                        dict(process_cfg) if isinstance(process_cfg, dict) else {}
                    )
                    config = {
                        **process_cfg,
                        "permissions": _get_installed_permissions(host_session_id),
                    }
                    inline_a4p = installed_a4p_config[0]
                    if isinstance(inline_a4p, dict) and inline_a4p:
                        config["a4p"] = dict(inline_a4p)
                    if is_a4p_preauthorization_active(
                        config,
                        session_id=host_session_id,
                    ):
                        agent_name = (
                            execution_context.agent_id
                            if execution_context is not None
                            else ""
                        )
                        identity = resolve_a4p_identity(
                            metadata=metadata,
                            agent_name=agent_name,
                        )
                        runtime = get_a4p_runtime()
                        if cron_job_id:
                            token = await runtime.find_valid_cron_intent_token(
                                cron_job_id=cron_job_id,
                                identity=identity,
                                action=tool_name,
                                params=tool_args,
                            )
                            if token is not None:
                                logger.info(
                                    "[InterruptHelpers] A4P cron intent token approved tool=%s cron_job=%s",
                                    tool_name,
                                    cron_job_id,
                                )
                                return PermissionConfirmResponse(
                                    approved=True,
                                    auto_confirm=False,
                                    feedback="",
                                )
                            if is_cron:
                                return _reject_cron_unattended(
                                    "没有匹配当前 action 和实际参数的有效 A4P cron intent token，"
                                    "或 token 已过期、agent 绑定不匹配"
                                )

                        if is_cron:
                            return _reject_cron_unattended(
                                "请求 metadata.cron.job_id 缺失，无法定位 job 授权"
                            )

                        if not host_session_id:
                            logger.warning(
                                "[InterruptHelpers] A4P intent token check skipped: session_id missing"
                            )
                            return "interrupt"
                        token = await runtime.find_valid_intent_token(
                            session_id=host_session_id,
                            identity=identity,
                            action=tool_name,
                            params=tool_args,
                        )
                        if token is not None:
                            logger.info(
                                "[InterruptHelpers] A4P intent token approved tool=%s session=%s",
                                tool_name,
                                host_session_id,
                            )
                            return PermissionConfirmResponse(
                                approved=True,
                                auto_confirm=False,
                                feedback="",
                            )
                        attempt = _matching_a4p_attempt()
                        if attempt is not None:
                            # An approved preflight may have needed no token. Ask for the actual call.
                            if is_enterprise() and attempt.status == "approved":
                                return "interrupt"
                            return _deny_a4p_attempt(attempt)
                        return "interrupt"
                except Exception as exc:
                    logger.warning(
                        "[InterruptHelpers] A4P intent authorization check failed: %s",
                        exc,
                    )
                    if is_cron:
                        return _reject_cron_unattended(f"A4P token 校验异常：{exc}")
                    attempt = _matching_a4p_attempt()
                    if attempt is not None:
                        return _deny_a4p_attempt(
                            attempt,
                            verification_error=f"A4P token verification failed: {exc}",
                        )

            # Unattended calls never fall through to an interactive prompt. Without an A4P token
            # path above, ask must fail closed regardless of permissions.mode — cron sessions do
            # not install a Smart Approval LLM rail, so "auto" cannot decide; waiting for HITL
            # would hang. The enterprise edition rejects with an audit record instead.
            if is_cron:
                return _reject_cron_unattended(
                    "定时任务无法使用交互式审批；"
                    "ask 需有效 A4P cron intent token，或将工具设为 allow/deny"
                )

            from jiuwenswarm.runtime.client_tools import supports_host_approval
            if channel == "ag-ui" or not supports_host_approval(req.ctx):
                return PermissionConfirmResponse(
                    approved=False, auto_confirm=False,
                    feedback="[PERMISSION_DENIED] This channel has no human approval interface.",
                )
            if channel != "acp":
                return "interrupt"

            if not session_id:
                return None

            from jiuwenswarm.agents.harness.common.tools.acp_output_tools import (
                get_acp_output_manager,
            )

            tool_call = req.tool_call
            tool_name = getattr(tool_call, "name", "") if tool_call is not None else ""
            tool_args_raw = (
                getattr(tool_call, "arguments", None) if tool_call is not None else None
            )
            tool_call_id = str(
                getattr(tool_call, "id", "") or f"permission_{tool_name or 'tool'}"
            ).strip()
            descriptor = build_acp_tool_descriptor(
                tool_name,
                tool_args_raw,
                tool_call_id=tool_call_id,
                status="pending",
                kind="other",
            )
            title = str(descriptor.get("title") or f"Approve `{tool_name}`")
            if getattr(req.result, "reason", None):
                title = f"{title}: {req.result.reason}"

            request_params: dict[str, Any] = {
                "toolCall": {
                    **descriptor,
                    "title": title,
                },
                "options": [
                    {
                        "optionId": "allow-once",
                        "name": "Allow once",
                        "kind": "allow_once",
                    },
                    {
                        "optionId": "allow-always",
                        "name": "Always allow",
                        "kind": "allow_always",
                    },
                    {
                        "optionId": "reject-once",
                        "name": "Reject",
                        "kind": "reject_once",
                    },
                ],
            }

            try:
                response = await get_acp_output_manager().send_jsonrpc_request(
                    "session/request_permission",
                    request_params,
                    session_id=session_id,
                )
            except Exception as exc:
                logger.warning(
                    "[InterruptHelpers] ACP permission request failed: %s", exc
                )
                return None

            if not isinstance(response, dict):
                return None
            if isinstance(response.get("error"), dict):
                message = str(
                    response["error"].get("message") or "Permission request failed"
                )
                return PermissionConfirmResponse(
                    approved=False,
                    auto_confirm=False,
                    feedback=f"[PERMISSION_DENIED] {message}",
                )

            result_payload = (
                response.get("result")
                if isinstance(response.get("result"), dict)
                else {}
            )
            outcome = (
                result_payload.get("outcome")
                if isinstance(result_payload.get("outcome"), dict)
                else {}
            )
            outcome_kind = str(outcome.get("outcome") or "").strip().lower()
            option_id = str(outcome.get("optionId") or "").strip().lower()

            if outcome_kind == "selected":
                if option_id == "allow-once":
                    return PermissionConfirmResponse(
                        approved=True, auto_confirm=False, feedback=""
                    )
                if option_id == "allow-always":
                    return PermissionConfirmResponse(
                        approved=True, auto_confirm=True, feedback=""
                    )
                return PermissionConfirmResponse(
                    approved=False,
                    auto_confirm=False,
                    feedback="[PERMISSION_REJECTED] User rejected the request.",
                )

            if outcome_kind == "cancelled":
                return PermissionConfirmResponse(
                    approved=False,
                    auto_confirm=False,
                    feedback="[PERMISSION_REJECTED] Permission request was cancelled.",
                )
            return None

        def _is_silent_skills_rebuild_session() -> bool:
            return bool(SKILLS_REBUILD_SILENT.get())

        async def _permission_scene_hook(
            inp: PermissionSceneHookInput,
        ) -> tuple[str, ...] | None:
            from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import (
                TOOL_PERMISSION_CONTEXT,
                check_avatar_permission,
                _resolve_owner_scope_level,
            )

            # skills.rebuild 静默 Agent 无法弹权限卡片；在 tiered 判定前直接放行。
            if _is_silent_skills_rebuild_session():
                return ("approve",)

            perm_ctx = TOOL_PERMISSION_CONTEXT.get()

            # An unattended cloud-document turn has nobody to answer a prompt, so
            # its decision comes first: before the ask_user bypass, which would
            # wait for an answer that never comes, and before the perm_ctx early
            # return, which such a turn always takes.
            from jiuwenswarm.clouddoc.host.permissions import unattended_scene

            verdict = unattended_scene(inp.normalized_tool_name, unattended_clouddoc)
            if verdict is not None:
                return verdict

            # ask_user is an interactive control action owned by its dedicated
            # rail, not a Permission decision. Non-Permission continuation
            # routing is handled separately at the Host callback boundary; this
            # branch only preserves the initial-call ownership contract. The
            # digital-avatar scene below intentionally blocks interactive tools.
            if inp.normalized_tool_name == "ask_user" and (
                perm_ctx is None
                or getattr(perm_ctx, "scene", None) != "group_digital_avatar"
            ):
                return ("approve",)

            if perm_ctx is None:
                return None

            if getattr(perm_ctx, "scene", None) == "group_digital_avatar":
                if inp.user_input is not None:
                    return ("reject", "[PERMISSION_DENIED] 数字分身场景不支持交互审批")
                level = await check_avatar_permission(
                    inp.normalized_tool_name,
                    inp.tool_args,
                    channel_id=str(getattr(perm_ctx, "channel_id", "") or ""),
                    session_id=None,
                    **({
                        "permission_config": _get_installed_permissions(),
                        "use_installed_permissions": True,
                        "permission_key": str(getattr(inp, "permission_key", "") or ""),
                    } if enable_auto_permission else {}),
                )
                if level == "allow":
                    return ("approve",)
                return (
                    "reject",
                    "[PERMISSION_DENIED] 该工具未被授权在数字分身场景下使用",
                )

            principal_user_id = str(
                getattr(perm_ctx, "principal_user_id", "") or ""
            ).strip()
            channel_id = str(getattr(perm_ctx, "channel_id", "") or "").strip()
            if not principal_user_id or not channel_id:
                return None

            perm_all = _permission_scene_config()
            owner_scopes = (
                perm_all.get("owner_scopes") if isinstance(perm_all, dict) else None
            )
            if not isinstance(owner_scopes, dict) or not owner_scopes:
                return None

            scope_cfg = (owner_scopes.get(channel_id) or {}).get(principal_user_id)
            owner_level = _resolve_owner_scope_level(
                scope_cfg, inp.normalized_tool_name, inp.tool_args
            )
            if owner_level is None:
                return None
            if owner_level == "allow":
                return ("approve",)
            return (
                "reject",
                f"[PERMISSION_DENIED] 该工具未被授权 (owner_scopes: {owner_level})",
            )

        base_permission_scene_hook = _permission_scene_hook
        if normalized_member_override:

            async def _member_override_scene_hook(
                inp: PermissionSceneHookInput,
            ) -> tuple[str, ...] | None:
                from jiuwenswarm.common.permission_tools import normalize_permission_tool_name
                from jiuwenswarm.agents.harness.common.rails.permissions.policy_eval import (
                    SCENE_APPROVAL_FINAL,
                )

                tool_name = normalize_permission_tool_name(inp.normalized_tool_name)
                level = normalized_member_override.get(tool_name)
                scene_permission_key = str(getattr(inp, "permission_key", "") or "")
                if level == "deny":
                    logger.warning(
                        "[PermissionEngine] permission.member_override.result "
                        "tool=%s decision=deny matched_rule=member_override key=%s",
                        tool_name,
                        scene_permission_key,
                    )
                    return (
                        "reject",
                        f"[PERMISSION_DENIED] Member permissions_override denies tool "
                        f"'{tool_name}'.",
                    )
                if level == "ask":
                    try:
                        permissions_enabled = bool(
                            _get_installed_permissions().get("enabled", True)
                        )
                    except Exception:
                        logger.warning(
                            "[PermissionEngine] permission.member_override.result "
                            "tool=%s decision=deny "
                            "matched_rule=member_override.snapshot_unavailable key=%s",
                            tool_name,
                            scene_permission_key,
                            exc_info=True,
                        )
                        return (
                            "reject",
                            f"[PERMISSION_DENIED] Member permissions_override requires "
                            f"approval for tool '{tool_name}', but the current permission "
                            "snapshot is unavailable.",
                        )
                    if not permissions_enabled:
                        logger.warning(
                            "[PermissionEngine] permission.member_override.result "
                            "tool=%s decision=deny "
                            "matched_rule=member_override.ask_unavailable key=%s",
                            tool_name,
                            scene_permission_key,
                        )
                        return (
                            "reject",
                            f"[PERMISSION_DENIED] Member permissions_override requires "
                            f"approval for tool '{tool_name}', but the permission system "
                            "is disabled.",
                        )
                    base_decision = await base_permission_scene_hook(inp)
                    if (
                        isinstance(base_decision, tuple)
                        and base_decision
                        and base_decision[0] == "approve"
                    ):
                        if (
                            len(base_decision) > 1
                            and base_decision[1] == SCENE_APPROVAL_FINAL
                        ):
                            logger.warning(
                                "[PermissionEngine] permission.member_override.result "
                                "tool=%s decision=deny "
                                "matched_rule=member_override.ask_unavailable key=%s",
                                tool_name,
                                scene_permission_key,
                            )
                            return (
                                "reject",
                                f"[PERMISSION_DENIED] Member permissions_override requires "
                                f"approval for tool '{tool_name}', but this unattended "
                                "scene cannot request it.",
                            )
                        logger.info(
                            "[PermissionEngine] permission.member_override.result "
                            "tool=%s decision=ask matched_rule=member_override key=%s",
                            tool_name,
                            scene_permission_key,
                        )
                        # A member ask must not be short-circuited by a scene
                        # approve; returning None lets the narrowed policy
                        # produce the required approval interrupt.
                        return None
                    return base_decision
                return await base_permission_scene_hook(inp)

            _permission_scene_hook = _member_override_scene_hook

        installed_permission_rail: Any | None = None
        installed_global_permissions = [deepcopy(inline_permissions)]
        # Enterprise puts a4p on the per-agent config_base; process get_config()
        # often still has a4p.enabled=False. Keep the rail-build snapshot.
        _inline_a4p = config.get("a4p")
        installed_a4p_config = [
            deepcopy(_inline_a4p) if isinstance(_inline_a4p, dict) else {}
        ]

        def _replace_installed_global_permissions(permissions: dict[str, Any]) -> dict[str, Any]:
            """Publish the global policy installed by the latest session reload."""
            previous = installed_global_permissions[0]
            installed_global_permissions[0] = (
                deepcopy(permissions) if isinstance(permissions, dict) else {}
            )
            return previous

        def _get_installed_permissions(session_id: str | None = None) -> dict[str, Any]:
            """Compose installed Global with fresh shared User/Session rules."""

            # skills.rebuild is an internal, control-silent follow-up with no UI
            # approval surface. Preserve develop's full-access override while
            # keeping ordinary calls pinned to the adapter-installed policy epoch.
            if SKILLS_REBUILD_SILENT.get():
                return _narrow_member_permissions(
                    {
                        "enabled": True,
                        "defaults": {"*": "allow"},
                        "file_guard": {"enabled": False},
                    }
                )
            from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import (
                TOOL_PERMISSION_CONTEXT,
            )
            scene = getattr(TOOL_PERMISSION_CONTEXT.get(), "scene", None)
            if enable_auto_permission and scene == "group_digital_avatar":
                # Non-interactive avatars retain their installed-policy contract.
                getter = getattr(installed_permission_rail, "installed_permission_config", None)
                installed = getter() if callable(getter) else permission_config
                return _narrow_member_permissions(
                    normalize_permissions_for_runtime(deepcopy(installed)),
                )
            sid = _effective_session_id(session_id)
            if enable_auto_permission:
                from jiuwenswarm.agents.harness.common.rails.permissions.permissions_layers import (
                    permission_storage_lock, read_permission_layers_locked,
                )
                with permission_storage_lock(sid):
                    _, user, session = read_permission_layers_locked(
                        sid, global_permissions=installed_global_permissions[0],
                    )
            else:
                user, session = load_user_permissions(), load_session_permissions(sid)
            return _narrow_member_permissions(
                compose_host_effective_permissions(
                    global_permissions=installed_global_permissions[0],
                    user_permissions=user,
                    session_permissions=session,
                    session_id=sid,
                    auto_mode=enable_auto_permission,
                ),
            )

        def _get_written_permissions() -> dict[str, Any]:
            """The composed rules before Smart normalization, for the calls its reviewer cannot judge."""
            from jiuwenswarm.agents.harness.common.rails.permissions.permissions_layers import (
                permission_storage_lock, read_permission_layers_locked,
            )
            sid = _effective_session_id()
            with permission_storage_lock(sid):
                _, user, session = read_permission_layers_locked(
                    sid, global_permissions=installed_global_permissions[0],
                )
            return _narrow_member_permissions(
                compose_host_effective_permissions(
                    global_permissions=installed_global_permissions[0],
                    user_permissions=user,
                    session_permissions=session,
                    session_id=sid,
                ),
            )

        def _permission_scene_config() -> dict[str, Any]:
            if enable_auto_permission:
                return deepcopy(installed_global_permissions[0])
            current_config = get_config()
            return current_config.get("permissions", {}) if isinstance(current_config, dict) else {}

        def _persist_exact_allow_rule(
            normalized_name: str,
            tool_args: dict[str, Any],
            ask_accesses: tuple[tuple[str, str], ...],
            session_only: bool = False,
            validate_only: bool = False,
        ) -> bool:
            from jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist import (
                persist_exact_permission_allow_rule,
            )

            profile_options = {}
            if channel_id == "web" and bound_session_id:
                from jiuwenswarm.common.permission_mode import read_permission_selection
                from jiuwenswarm.server.runtime.session import lifecycle

                metadata = lifecycle.raw_metadata(bound_session_id)
                selection = read_permission_selection(metadata) if metadata.get("channel_id") == "web" else None
                if selection is not None:
                    profile_options["session_profile"] = selection["profile"]
            persisted = persist_exact_permission_allow_rule(
                normalized_name,
                tool_args,
                ask_accesses,
                session_id=bound_session_id,
                workspace_root=effective_workspace_root,
                session_only=session_only,
                auto_mode=True,
                validate_only=validate_only,
                raise_on_invalid=True,
                expected_global_permissions=installed_global_permissions[0],
                **profile_options,
            )
            if persisted and not validate_only and permissions_changed_notifier is not None:
                try:
                    permissions_changed_notifier()
                except Exception:
                    logger.exception(
                        "[InterruptHelpers] permissions reload notification failed"
                    )
            return persisted

        effective_workspace_root = (
            Path(workspace_root).resolve(strict=False)
            if enable_auto_permission and workspace_root is not None
            else resolve_permission_workspace_dir(bound_session_id)
        )

        def _resolve_host_workspace_dir() -> Path:
            if enable_auto_permission and workspace_root is not None:
                return Path(workspace_root).resolve(strict=False)
            return resolve_permission_workspace_dir(bound_session_id)

        host = ToolPermissionHost(
            get_permissions_snapshot=_get_installed_permissions,
            persist_allow_rule=_persist_allow_rule,
            persist_session_allow_rule=_persist_session_allow_rule,
            resolve_workspace_dir=_resolve_host_workspace_dir,
            permission_yaml_path=get_config_file(),
            request_permission_confirmation=_request_permission_confirmation,
            permission_scene_hook=_permission_scene_hook,
        )

        from jiuwenswarm.agents.harness.common.rails.permissions.permission_interrupt_rail import (
            JiuwenSwarmPermissionInterruptRail,
        )
        permission_rail_class = JiuwenSwarmPermissionInterruptRail
        if is_enterprise():
            from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.permission_bridge import (
                SkillAuthorizationPermissionRail,
            )

            permission_rail_class = SkillAuthorizationPermissionRail
        if channel_id == "process_cli":
            from jiuwenswarm.channels.process_cli.permissions import ProcessCliPermissionInterruptRail
            permission_rail_class = ProcessCliPermissionInterruptRail
        # 会话 key（S1/S4）：manager 按 key 寻址；swarm 多会话并发各持独立 key，
        # 会话结束 uninit → remove_config 只回收本会话登记。
        from jiuwenswarm.agents.harness.common.rails.permissions.permission_key import (
            session_permission_key,
        )
        effective_permission_key = permission_key or session_permission_key(bound_session_id)
        if member_scoped_permissions and not permission_key:
            effective_permission_key = (
                f"{effective_permission_key}/member:{normalized_member_id}"
            )
        permission_rail = (base_rail_factory or permission_rail_class)(
            config=permission_config,
            tool_names=tool_names,
            llm=llm,
            model_name=model_name,
            host=host,
            permission_key=effective_permission_key,
            exact_persist_callback=(
                _persist_exact_allow_rule if enable_auto_permission else None
            ),
        )
        if bound_session_id and isinstance(permission_rail, JiuwenSwarmPermissionInterruptRail):
            permission_rail.subagent_approvals.session_id = bound_session_id
            permission_rail.subagent_approvals.bound_channel_id = bound_channel_id
        permission_rail.replace_installed_global_permissions = (
            _replace_installed_global_permissions
        )
        if enable_auto_permission:
            from jiuwenswarm.agents.harness.common.rails.permissions.auto_config import (
                normalize_auto_permission_options,
            )
            from jiuwenswarm.agents.harness.common.rails.permissions.auto_permission_rail import (
                AutoPermissionInterruptRail,
            )
            from jiuwenswarm.agents.harness.common.rails.permissions.auto_reviewer import (
                AutoReviewer,
                IsolatedModelReviewerClient,
                build_isolated_reviewer_model,
            )
            from jiuwenswarm.agents.harness.common.rails.permissions.persistent_audit import (
                PersistentAuditWriter,
                resolve_persistent_audit_root,
            )

            auto_options = normalize_auto_permission_options(
                permission_config.get("auto")
            )
            auto_reviewer = None
            if llm is not None:
                reviewer_model = build_isolated_reviewer_model(llm)
                if reviewer_model is not None:
                    auto_reviewer = AutoReviewer(
                        client=IsolatedModelReviewerClient(
                            model=reviewer_model,
                        ),
                        timeout_ms=auto_options["reviewer_timeout_ms"],
                        reviewer_output_format=auto_options["reviewer_output_format"],
                    )
            persistent_audit_writer = None
            if auto_options["persistent_audit_enabled"]:
                persistent_audit_writer = PersistentAuditWriter(
                    data_root=resolve_persistent_audit_root(permission_config)
                )
            permission_rail = AutoPermissionInterruptRail(
                base_rail=permission_rail,
                permission_config=permission_config,
                workspace_root=effective_workspace_root,
                platform_trusted_root=platform_trusted_root,
                sys_operation=sys_operation,
                auto_reviewer=auto_reviewer,
                persistent_audit_writer=persistent_audit_writer,
                browser_runtime_security_profile=browser_runtime_security_profile,
                trusted_search_urls=trusted_search_urls,
                written_permissions=_get_written_permissions,
                session_artifact_paths=session_artifact_paths,
                policy_evaluator=(
                    policy_evaluator_factory(permission_rail, effective_workspace_root)
                    if policy_evaluator_factory is not None else None
                ),
            )
            permission_rail.set_trusted_dirs(None)

        installed_permission_rail = permission_rail
        if (
            not enable_auto_permission
            and bound_session_id
            and not member_scoped_rail
        ):
            from jiuwenswarm.agents.harness.common.a4p.preflight import register_preflight_rail

            register_preflight_rail(bound_session_id, permission_rail)
        logger.info(
            "[InterruptHelpers] %s created successfully with tool_names=%s",
            type(permission_rail).__name__,
            tool_names,
        )
    except Exception as exc:
        can_fallback_to_disabled = all(
            (
                not enable_auto_permission,
                full_permissions,
                not permission_key,
                not member_scoped_rail,
            )
        )
        if can_fallback_to_disabled:
            logger.warning("[InterruptHelpers] PermissionInterruptRail create failed: %s", exc)
            return None
        logger.exception(
            "[InterruptHelpers] PermissionInterruptRail create failed: %s", exc
        )
        raise
    return permission_rail


def _read_value_field(value_obj: Any, field_name: str, default: Any = "") -> Any:
    if hasattr(value_obj, field_name):
        return getattr(value_obj, field_name, default)
    if isinstance(value_obj, dict):
        return value_obj.get(field_name, default)
    return default


def _interrupt_kind(value_obj: Any) -> str:
    """The ``InterruptKind`` of a request or its dict form; "" when the raiser declared none.

    Skill-evolution approvals persisted before the field existed carry their
    kind only in ``metadata["interrupt_kind"]``.
    """
    kind = _read_value_field(value_obj, "interrupt_kind", "") or _extract_interrupt_metadata(value_obj).get(
        "interrupt_kind"
    )
    return kind if isinstance(kind, str) else ""


def _interrupt_id(value_obj: Any) -> str:
    """The ``interrupt_id`` of a request or its dict form; "" before agent-core assigned one."""
    interrupt_id = _read_value_field(value_obj, "interrupt_id", "")
    return interrupt_id if isinstance(interrupt_id, str) else ""


def _normalize_tool_args(raw: Any) -> dict | None:
    if raw is None:
        return None
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _is_ask_user_interrupt_value(value_obj: Any) -> bool:
    kind = _interrupt_kind(value_obj)
    if kind:
        return kind == InterruptKind.ASK_USER
    tool_name = str(_read_value_field(value_obj, "tool_name", "") or "").strip()
    # Prefer the explicit tool identity whenever it is available.  Many tools
    # (for example memory_search) have a plain ``query`` argument, so treating
    # every query-only interrupt as ask_user misroutes permission responses.
    if tool_name:
        return tool_name == "ask_user"

    # Legacy ask_user interrupt payloads may not carry tool_name.  Keep the
    # structural fallbacks below only for those identity-less payloads.
    if hasattr(value_obj, "payload_schema") and hasattr(value_obj, "questions"):
        return True
    if (
        isinstance(value_obj, dict)
        and "payload_schema" in value_obj
        and "questions" in value_obj
    ):
        return True
    return False


def _is_explicit_ask_user_shell(value_obj: Any) -> bool:
    kind = _interrupt_kind(value_obj)
    if kind:
        return kind == InterruptKind.ASK_USER
    return (
        str(_read_value_field(value_obj, "tool_name", "") or "").strip() == "ask_user"
    )


def _build_plain_ask_user_question(value_obj: Any) -> dict | None:
    """Build a free-text ask_user question when no structured options are present."""
    if not _is_ask_user_interrupt_value(value_obj):
        return None
    if _extract_questions_from_value(value_obj) is not None:
        return None

    query = ""
    tool_args = _normalize_tool_args(_read_value_field(value_obj, "tool_args", None))
    if isinstance(tool_args, dict):
        query = str(tool_args.get("query") or "").strip()
    if not query:
        query = str(_read_value_field(value_obj, "message", "") or "").strip()
    if not query:
        query = str(_read_value_field(value_obj, "question", "") or "").strip()
    if not query:
        return None

    return {
        "question": query,
        "header": "Question",
        "options": [],
        "multi_select": False,
    }


_PERMISSION_INTERRUPT_MARKERS = (
    "需要授权才能执行",
    "需要授权后才能使用",
    "需要确认后才能执行",
    "检测到受保护的文件路径访问",
    "检测到需确认的网络访问",
    "检测到需确认的命令执行",
    "检测到风险命令结构",
    "操作需要授权",
    "requires permission",
    "Permission denied",
    "安全风险评估",
)
# exit_plan_mode uses PlanApprovalInterruptRail (extends ConfirmInterruptRail)
_CONFIRM_INTERRUPT_TOOLS = frozenset({"switch_mode", "exit_plan_mode"})


def _read_interrupt_fields(value_obj: Any) -> tuple[str, str, dict | None]:
    """Return ``(tool_name, message, tool_args)`` from an interrupt value object."""
    tool_name = ""
    message = ""
    tool_args: dict | None = None

    if hasattr(value_obj, "tool_name"):
        tool_name = str(getattr(value_obj, "tool_name", "") or "").strip()
    if hasattr(value_obj, "message"):
        message = str(getattr(value_obj, "message", "") or "").strip()
    if not message and hasattr(value_obj, "question"):
        message = str(getattr(value_obj, "question", "") or "").strip()
    tool_args = _normalize_tool_args(getattr(value_obj, "tool_args", None))

    if isinstance(value_obj, dict):
        tool_name = tool_name or str(value_obj.get("tool_name", "") or "").strip()
        message = (
            message
            or str(
                value_obj.get("message", "") or value_obj.get("question", "") or ""
            ).strip()
        )
        if tool_args is None:
            tool_args = _normalize_tool_args(value_obj.get("tool_args"))

    return tool_name, message, tool_args


def _is_permission_interrupt_message(message: str, tool_name: str) -> bool:
    """Heuristic: PermissionInterruptRail copy vs ConfirmInterruptRail copy."""
    normalized = message.strip()
    if any(marker in normalized for marker in _PERMISSION_INTERRUPT_MARKERS):
        return True
    if normalized.startswith("**工具 `") or normalized.startswith("**Tool `"):
        return True
    if is_cua_delegation_approval_message(message):
        return False
    if tool_name and tool_name not in _CONFIRM_INTERRUPT_TOOLS:
        return True
    if normalized in {"", "Please approve or reject?"}:
        return tool_name not in _CONFIRM_INTERRUPT_TOOLS
    return False


def _parse_plan_metadata_from_message(message: str) -> tuple[str, str]:
    plan_path = ""
    plan_slug = ""
    path_match = re.search(r"\*\*Plan file:\*\* `([^`]+)`", message)
    if path_match:
        plan_path = path_match.group(1).strip()
    slug_match = re.search(r"\*\*Plan id:\*\* `([^`]+)`", message)
    if slug_match:
        plan_slug = slug_match.group(1).strip()
    return plan_path, plan_slug


_SOURCE_BY_KIND = {
    InterruptKind.PERMISSION: "permission_interrupt",
    InterruptKind.CONFIRM: "confirm_interrupt",
}
_APPROVAL_KINDS = frozenset({
    InterruptKind.PERMISSION,
    InterruptKind.CONFIRM,
    InterruptKind.SKILL_EVOLUTION_APPROVAL,
    InterruptKind.TEAM_TOOL_APPROVAL,
})


def _resolve_interrupt_source(value_obj: Any) -> str:
    """Return ``permission_interrupt`` or ``confirm_interrupt`` for an approval.

    The request's kind decides; a request without one (a session paused
    before kinds existed, a rail that declares none) is told by its wording.
    """
    if _read_skill_approval_card(value_obj) is not None:
        return "permission_interrupt"
    source = _SOURCE_BY_KIND.get(_interrupt_kind(value_obj))
    if source is not None:
        return source
    tool_name, message, _tool_args = _read_interrupt_fields(value_obj)
    if _is_permission_interrupt_message(message, tool_name):
        return "permission_interrupt"
    return "confirm_interrupt"


def _interrupt_identity(value_obj: Any) -> dict[str, str]:
    """The fields a host answers an interrupt by (``interrupt_id``) and renders it by (``kind``)."""
    return {"interrupt_id": _interrupt_id(value_obj), "kind": _interrupt_kind(value_obj)}


def question_interactions(state_outputs: Any) -> list[Any]:
    """The interactions of a pause that ask the user something.

    A client tool call is not a question: it has its own chat.client_tool_request event.
    """
    return [
        item for item in _iter_interactions(state_outputs or [])
        if _interrupt_kind(_extract_interaction_parts(item)[1]) != InterruptKind.CLIENT_TOOL
    ]


def convert_interactions_to_ask_user_question(
    state_outputs: list,
    *,
    root_permission_queue: RootPermissionQueue | None = None,
) -> dict | None:
    """Convert __interaction__ list to frontend chat.ask_user_question format.

    AskUserRail 中断: value 有 questions 字段，或明确 ask_user 的 plain query
        → source="ask_user_interrupt"
    PermissionRail 中断: value 无 questions 字段 → source="permission_interrupt"
    ConfirmInterruptRail 中断: 控制类工具确认 → source="confirm_interrupt"

    state_outputs 中的元素可能是:
    - InteractionOutput 对象 (有 id, value 属性, value 是 ToolCallInterruptRequest)
    - dict (有 id, value 键)
    """
    if not state_outputs:
        return None

    interactions = question_interactions(state_outputs)
    if not interactions:
        return None
    locator_rows = [
        (
            interaction,
            *_tool_invocation_locator_from_interaction(
                interaction,
                _extract_interaction_parts(interaction)[1],
                root_permission_queue=root_permission_queue,
            ),
        )
        for interaction in interactions
    ]
    if any(state == "invalid" for _item, state, _record in locator_rows):
        return None
    live_interactions = [
        item for item, state, _record in locator_rows if state == "live"
    ]
    if live_interactions:
        absent_interactions = [
            item for item, state, _record in locator_rows if state == "absent"
        ]
        if any(
            not _is_explicit_ask_user_shell(_extract_interaction_parts(item)[1])
            for item in absent_interactions
        ):
            return None
        interactions = live_interactions
        if len(live_interactions) != 1:
            return None

    # Without a live permission locator, retain the existing ask_user projection.
    # A live host-owned locator takes priority and cannot be reclassified by a
    # query-shaped payload or a parallel ask_user shell.
    if not live_interactions:
        for interaction in interactions:
            request_id, value_obj = _extract_interaction_parts(interaction)
            if not request_id:
                continue

            questions_raw = _extract_questions_from_value(value_obj)
            if questions_raw is None:
                continue

            questions = _build_multi_questions(questions_raw, _extract_ask_user_query(value_obj))
            return {
                "event_type": "chat.ask_user_question",
                "request_id": request_id,
                "questions": questions,
                "source": "ask_user_interrupt",
                **_interrupt_identity(value_obj),
            }

        for interaction in interactions:
            request_id, value_obj = _extract_interaction_parts(interaction)
            if not request_id:
                continue

            plain_question = _build_plain_ask_user_question(value_obj)
            if plain_question:
                return {
                    "event_type": "chat.ask_user_question",
                    "request_id": request_id,
                    "questions": [plain_question],
                    "source": "ask_user_interrupt",
                    **_interrupt_identity(value_obj),
                }

    # Only the Host-bound Smart queue owns the single-card contract. Ordinary
    # SDK permission batches keep develop's first-question projection.
    if root_permission_queue is not None and len(interactions) > 1 and any(
        _is_permission_interaction(item) for item in interactions
    ):
        return None

    for interaction in interactions:
        request_id, value_obj = _extract_interaction_parts(interaction)
        if not request_id:
            continue

        question_data = extract_question_from_interaction(
            interaction,
            root_permission_queue=root_permission_queue,
        )
        if not question_data:
            continue

        tool_name, message, _tool_args = _read_interrupt_fields(value_obj)
        has_permission_locator = "card_id" in question_data
        source = (
            "permission_interrupt"
            if has_permission_locator
            else _resolve_interrupt_source(value_obj)
        )
        structured_approval = (
            None
            if has_permission_locator
            else _classify_structured_approval(value_obj, question_data)
        )
        unbound_permission = source == "permission_interrupt" and not has_permission_locator
        if (
            root_permission_queue is not None
            and unbound_permission
            and structured_approval is None
        ):
            return None

        payload = {
            "event_type": "chat.ask_user_question",
            "request_id": request_id,
            "questions": [question_data],
            "source": source,
            **_interrupt_identity(value_obj),
        }
        if (
            source == "confirm_interrupt"
            and tool_name == "exit_plan_mode"
            and is_plan_approval_message(message)
        ):
            plan_content, plan_language = extract_plan_approval_content(message)
            # 中断消息里的正文是截断后的预览；携带完整正文的中断以完整正文为准，
            # 否则长计划修订后的新增内容会被截在预览之外。
            interrupt_metadata = _extract_interrupt_metadata(value_obj)
            full_plan_content = interrupt_metadata.get(PLAN_CONTENT_METADATA_KEY)
            if isinstance(full_plan_content, str):
                plan_content = full_plan_content.strip()
            metadata_language = interrupt_metadata.get(PLAN_LANGUAGE_METADATA_KEY)
            if metadata_language in {"cn", "en"}:
                plan_language = metadata_language
            resolved_plan_language = "en" if plan_language == "en" else "cn"
            payload["plan_content"] = plan_content
            payload["plan_language"] = resolved_plan_language
            payload["plan_approval_kind"] = "plan_approval"
            # Web 用的动作说明。TUI 忽略该字段，继续使用 questions[].options 的
            # approve / reject，因此两端行为互不影响。
            payload["plan_actions"] = build_plan_approval_actions(
                resolved_plan_language
            )
        plan_path = str(question_data.get("plan_path") or "").strip()
        plan_slug = str(question_data.get("plan_slug") or "").strip()
        if plan_path:
            payload["plan_path"] = plan_path
        if plan_slug:
            payload["plan_slug"] = plan_slug
        if structured_approval:
            payload.update(structured_approval)
        return payload

    return None


def build_verified_permission_ask_user_question(
    interaction: Any,
    card: RootPermissionCard,
) -> dict[str, Any] | None:
    """Render one queue-verified permission card."""

    request_id, value_obj = _extract_interaction_parts(interaction)
    if request_id != card.key.tool_call_id:
        return None
    question = _format_question_from_interaction(
        interaction,
        value_obj,
        source="permission_interrupt",
        invocation_record=card,
    )
    return {
        "event_type": "chat.ask_user_question",
        "request_id": request_id,
        "questions": [question],
        "source": "permission_interrupt",
        **_interrupt_identity(value_obj),
    }


def _is_permission_interaction(interaction: Any) -> bool:
    _request_id, value_obj = _extract_interaction_parts(interaction)
    return _resolve_interrupt_source(value_obj) == "permission_interrupt"


def _iter_interactions(state_outputs: list) -> Any:
    """Yield interaction objects from lists or complete SDK state schemas."""
    for interaction in state_outputs:
        if isinstance(interaction, (list, tuple)):
            yield from _iter_interactions(list(interaction))
        elif getattr(interaction, "type", None) == "__interaction__":
            yield from _iter_interactions([interaction.payload])
        elif isinstance(interaction, dict) and interaction.get("type") == "__interaction__":
            yield from _iter_interactions([interaction.get("payload")])
        else:
            yield interaction


def _extract_interaction_parts(interaction: Any) -> tuple[str, Any]:
    """Return ``(request_id, value)`` for dict or InteractionOutput-like objects."""
    if hasattr(interaction, "id"):
        request_id = getattr(interaction, "id", "")
        value_obj = interaction.value
    elif isinstance(interaction, dict):
        request_id = interaction.get("id", "")
        value_obj = interaction.get("value", {})
    else:
        return "", None

    return str(request_id or "").strip(), value_obj


def _extract_questions_from_value(value_obj: Any) -> list | None:
    """从 value 对象中提取 questions 列表.

    AskUserRail 的 value (ToolCallInterruptRequest) 有 questions 属性.
    如果 questions 存在且非空, 返回列表; 否则返回 None 表示不是 AskUserRail 中断.

    Additional source: StructuredAskUserRail puts `questions` in the tool call
    arguments, which are preserved in ToolCallInterruptRequest.tool_args.

    A request whose kind says it is an approval is never a question, even when
    it pauses an ``ask_user`` call whose arguments carry ``questions``.
    """
    if _interrupt_kind(value_obj) in _APPROVAL_KINDS:
        return None
    # 1. Direct questions attribute on value_obj
    if hasattr(value_obj, "questions"):
        qs = value_obj.questions
        if qs and len(qs) > 0:
            return qs
    elif isinstance(value_obj, dict):
        qs = value_obj.get("questions", [])
        if qs and len(qs) > 0:
            return qs

    # 2. questions embedded in tool_args (StructuredAskUserRail path)
    # ToolCallInterruptRequest.tool_args preserves the original tool call
    # arguments, including the `questions` parameter.
    tool_args = getattr(value_obj, "tool_args", None)
    if tool_args is not None:
        if isinstance(tool_args, str):
            try:
                tool_args = json.loads(tool_args)
            except (ValueError, TypeError):
                pass
        if isinstance(tool_args, dict):
            qs = tool_args.get("questions", [])
            if qs and len(qs) > 0:
                return qs

    return None


def _extract_ask_user_query(value_obj: Any) -> str:
    """The call's top-level ``query``, or ``""`` when there is none.

    Read from the same place ``_extract_questions_from_value`` reads the
    questions: ``ToolCallInterruptRequest.tool_args`` preserves the original
    ``ask_user`` arguments. It is the last source of prompt text for a question
    that arrived without any of its own, and the only one still available once
    the tool call itself has been consumed.
    """
    query = getattr(value_obj, "query", None)
    if isinstance(query, str) and query.strip():
        return query
    if isinstance(value_obj, dict):
        query = value_obj.get("query")
        if isinstance(query, str) and query.strip():
            return query

    tool_args = getattr(value_obj, "tool_args", None)
    if isinstance(tool_args, str):
        try:
            tool_args = json.loads(tool_args)
        except (ValueError, TypeError):
            tool_args = None
    if isinstance(tool_args, dict):
        query = tool_args.get("query")
        if isinstance(query, str) and query.strip():
            return query
    return ""


def _resolve_question_text(question: Mapping[str, Any], fallback_query: str) -> str:
    """The prompt to show for one question.

    Three sources in order: the question's own ``question``, its ``header``,
    then the call's top-level ``query``. A call that satisfied the ask_user rail
    never reaches past the first, because that rail rejects a question carrying
    no text. The fallbacks are for questions that did not come through it -- the
    same class of input the non-array ``options`` guard in
    ``_build_multi_questions`` already accounts for. There a malformed value
    built a question out of single characters; here a missing one raised
    ``KeyError``, losing the whole conversion and every question in the call
    with it.
    """
    for candidate in (
        question.get("question"),
        question.get("header"),
        fallback_query,
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate
    return ""


def _build_multi_questions(questions_data: list, fallback_query: str = "") -> list:
    """Build frontend PendingQuestionItem list from questions data.

    有选项的问题: 保留原始选项 + 追加 __other__ (自定义输入)
    无选项的问题: 不追加 __other__, 前端应直接进入自由输入模式

    问题若声明了 ``inputs``，该键原样带出，本函数不解释其内容。

    A question's ``inputs`` declaration is carried through as opaque data. This
    is the one normalisation point every channel's question passes through, so
    it must not learn what any single channel's renderer makes of the
    declaration: it neither reads nor validates nor reshapes it. A channel with
    no renderer for it never looks the key up and behaves exactly as before.
    """
    questions = []
    for q in questions_data:
        raw_options = q.get("options", [])
        # Non-array options (e.g. "a,b") must not be iterated as characters (#2331).
        if not isinstance(raw_options, list):
            raw_options = []
        if raw_options:
            options = [
                _normalize_question_option(opt)
                for opt in raw_options
                if isinstance(opt, dict)
            ]
            options.append({"label": "Other", "description": "Custom input"})
        else:
            options = []
        question_payload = {
            "question": _resolve_question_text(q, fallback_query),
            "header": q.get("header") or "Question",
            "options": options,
            "multi_select": q.get("multi_select", False),
        }
        # A non-empty array only, so a question declaring nothing keeps the
        # payload it had; copied, not referenced, because one question can reach
        # several channels and none may edit what the next one receives.
        declared_inputs = q.get("inputs")
        if isinstance(declared_inputs, list) and declared_inputs:
            question_payload["inputs"] = copy.deepcopy(declared_inputs)
        questions.append(question_payload)
    return questions


def _extract_ui_options(value_obj: Any) -> list[dict[str, Any]]:
    options = (
        getattr(value_obj, "ui_options", None)
        if hasattr(value_obj, "ui_options")
        else None
    )
    if options is None and isinstance(value_obj, dict):
        options = value_obj.get("ui_options")
    return [item for item in options or [] if isinstance(item, dict)]


def _extract_tool_name(value_obj: Any) -> str:
    if hasattr(value_obj, "tool_name"):
        return str(getattr(value_obj, "tool_name", "") or "")
    if isinstance(value_obj, dict):
        return str(value_obj.get("tool_name") or "")
    return ""


def _extract_interrupt_metadata(value_obj: Any) -> dict[str, Any]:
    metadata = getattr(value_obj, "metadata", None)
    if metadata is None and isinstance(value_obj, dict):
        metadata = value_obj.get("metadata")
    return dict(metadata) if isinstance(metadata, dict) else {}


def _extract_interaction_metadata(interaction: Any) -> dict[str, Any]:
    metadata = (
        interaction.get("metadata")
        if isinstance(interaction, dict)
        else getattr(interaction, "metadata", None)
    )
    return dict(metadata) if isinstance(metadata, dict) else {}


def _reviewer_ui_metadata_from_interaction(
    interaction: Any,
    value_obj: Any,
) -> dict[str, Any]:
    metadata = _extract_interaction_metadata(interaction)
    metadata.update(_extract_interrupt_metadata(value_obj))
    for key in _AUTO_REVIEWER_UI_METADATA_KEYS:
        value = _read_value_field(value_obj, key, None)
        if value not in (None, ""):
            metadata[key] = value
    projected: dict[str, Any] = {}
    for key in _AUTO_REVIEWER_UI_METADATA_KEYS:
        value = metadata.get(key)
        if value in (None, ""):
            continue
        if key in _AUTO_REVIEWER_UI_LIST_METADATA_KEYS:
            if not isinstance(value, list | tuple):
                continue
            items = [
                redact_secret_values(item, max_length=_AUTO_REVIEWER_UI_MAX_TEXT_LENGTH)
                for item in value[:_AUTO_REVIEWER_UI_MAX_LIST_ITEMS]
                if isinstance(item, str) and item.strip()
            ]
            if len(value) > _AUTO_REVIEWER_UI_MAX_LIST_ITEMS:
                items.append("[TRUNCATED]")
            if items:
                projected[key] = items
            continue
        if isinstance(value, str) and value.strip():
            if key in {"evidence_summary", "manual_reason_summary", "user_review_hint"}:
                projected[key] = value
            else:
                projected[key] = redact_secret_values(
                    value,
                    max_length=_AUTO_REVIEWER_UI_MAX_TEXT_LENGTH,
                )
    return projected


def _tool_invocation_locator_from_interaction(
    interaction: Any,
    value_obj: Any,
    *,
    root_permission_queue: RootPermissionQueue | None,
) -> tuple[str, RootPermissionCard | None]:
    metadata = _extract_interaction_metadata(interaction)
    metadata.update(_extract_interrupt_metadata(value_obj))
    if "tool_invocation_key" not in metadata:
        return "absent", None
    if root_permission_queue is None:
        return "invalid", None
    candidate = metadata.get("tool_invocation_key")
    try:
        key = ToolInvocationKeyV1.from_wire(candidate)
    except (TypeError, ValueError):
        return "invalid", None
    card = root_permission_queue.get(key)
    if card is None or card.state != "pending":
        return "invalid", None
    return "live", card


def _normalize_question_option(option: dict[str, Any]) -> dict[str, Any]:
    normalized = {
        "label": str(option.get("label") or option.get("value") or "").strip(),
        "description": str(option.get("description") or "").strip(),
    }
    value = option.get("value")
    if isinstance(value, str) and value:
        normalized["value"] = value
    preview = option.get("preview")
    if isinstance(preview, str) and preview.strip():
        normalized["preview"] = preview
    return normalized


# agent-core 权限 ask 文案里会附带「选择「永久记住」…」提示；企业版不出该按钮时一并去掉。
_PERMANENT_REMEMBER_HINT_RE = re.compile(
    r"[；;]?\s*选择「永久记住」[^。\n]*。?",
)


# 权限审批的兜底选项。``value`` 取自 ``permission_options``，与解析回答用的是同一份
# 词表：web / CLI 回传 ``value``，TUI 回传 ``label``，两条路都要能被 ``build_inputs``
# 解出同一个动作。label / description 保持原样，渲染出的文案不变。
#
# 企业版不提供 always 档（权限卡「永久记住」/ 演进卡「总是允许」）：写回本地
# user overlay / approval_overrides 或跨次自动放行，与 Manager 权威源不一致。
# 个人版仍保留四档权限选项。
def default_permission_options(language: str = "zh") -> list[dict[str, str]]:
    """Build ordinary permission choices for the active edition."""
    from jiuwenswarm.common.i18n import t

    actions = [ALLOW_ONCE, SESSION_ALLOW]
    if not is_enterprise():
        actions.append(ALWAYS_ALLOW)
    return [
        {
            "value": action,
            "label": t(f"permission.option.{action}", language=language),
            "description": t(f"permission.option.{action}.description", language=language),
        }
        for action in [*actions, REJECT]
    ]


def single_use_permission_options(options: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Restrict the original permission card to the current invocation."""
    available = default_permission_options() if options is None else options
    return [
        option for option in available
        if resolve_permission_action(option.get("value") or option.get("label")) in {ALLOW_ONCE, REJECT}
    ]


def _is_always_allow_option(option: dict[str, Any]) -> bool:
    """权限「永久记住」与演进「总是允许」均映射到 ALWAYS_ALLOW。"""
    return resolve_permission_action(option.get("value") or option.get("label")) == ALWAYS_ALLOW


def _strip_permanent_remember_hint(message: str) -> str:
    return _PERMANENT_REMEMBER_HINT_RE.sub("", message or "").strip()


def _plan_approval_interrupt_options(
    source: str,
    tool_name: str,
    message: str,
) -> list[dict[str, str]] | None:
    if not (
        source == "confirm_interrupt"
        and tool_name == "exit_plan_mode"
        and is_plan_approval_message(message)
    ):
        return None
    return build_plan_approval_options_from_message(message)


def _fallback_interrupt_options(
    source: str,
    tool_name: str,
    message: str,
) -> list[dict[str, Any]]:
    return (
        _plan_approval_interrupt_options(source, tool_name, message)
        or default_permission_options()
    )


def _question_options_from_ui_options(
    value_obj: Any,
    source: str,
    tool_name: str,
    message: str,
) -> list[dict[str, Any]]:
    if _extract_interrupt_metadata(value_obj).get("process_cli_allow_once_only") is True:
        return single_use_permission_options()
    options = []
    for option in _extract_ui_options(value_obj):
        normalized = _normalize_question_option(option)
        if normalized["label"]:
            options.append(normalized)
    if options:
        # 企业版统一隐藏 always 档：权限「永久记住」与技能演进「总是允许」都不保留。
        if is_enterprise():
            options = [
                option for option in options if not _is_always_allow_option(option)
            ]
            if not options:
                return _fallback_interrupt_options(source, tool_name, message)
        return options
    return _fallback_interrupt_options(source, tool_name, message)


def _read_skill_approval_card(value_obj: Any) -> dict[str, Any] | None:
    schema = _read_value_field(value_obj, "payload_schema", {})
    card = schema.get("x-skill-approval-card") if isinstance(schema, dict) else None
    if isinstance(card, dict) and card.get("kind") == "skill_approval" and card.get("schema_version") == 1:
        return card
    return None


def _classify_structured_approval(
    value_obj: Any,
    question_data: dict[str, Any],
) -> dict[str, Any] | None:
    del question_data
    card = _read_skill_approval_card(value_obj)
    if card is not None:
        payload = {"skill_approval_card": card}
        interrupt_id = _read_value_field(value_obj, "interrupt_id", None)
        if isinstance(interrupt_id, str) and interrupt_id:
            payload["interrupt_id"] = interrupt_id
        return payload
    metadata = _extract_interrupt_metadata(value_obj)
    source = str(metadata.get("source") or "").strip()
    tool_name = _extract_tool_name(value_obj)

    is_evolution_interrupt = (
        _interrupt_kind(value_obj) == InterruptKind.SKILL_EVOLUTION_APPROVAL
        or source in EVOLUTION_INTERRUPT_METADATA_SOURCES
    )
    if (
        not is_evolution_interrupt
        and tool_name not in SKILL_EVOLUTION_APPROVAL_TOOL_KINDS
    ):
        return None
    approval_kind = str(metadata.get("approval_kind") or "").strip()
    if approval_kind not in {"evolve", "simplify"}:
        approval_kind = SKILL_EVOLUTION_APPROVAL_TOOL_KINDS.get(tool_name, "evolve")

    payload: dict[str, Any] = {
        "source": EVOLUTION_INTERRUPT_SOURCE,
        "approval_kind": approval_kind,
    }
    evolution_context = str(metadata.get("evolution_context") or "").strip()
    if evolution_context in {"agent", "team"}:
        payload["evolution_context"] = evolution_context
    return payload


def extract_question_from_interaction(
    payload: Any,
    *,
    root_permission_queue: RootPermissionQueue | None = None,
) -> dict | None:
    """Extract question info from a single interaction payload.

    Args:
        payload: InteractionOutput instance or dict

    Returns:
        Question format dict for frontend
    """
    if payload is None:
        return None
    if hasattr(payload, "value"):
        value_obj = payload.value
    elif isinstance(payload, dict):
        value_obj = payload.get("value", payload)
    else:
        return None

    tool_name, message, tool_args = _read_interrupt_fields(value_obj)
    locator_state, invocation_record = _tool_invocation_locator_from_interaction(
        payload,
        value_obj,
        root_permission_queue=root_permission_queue,
    )
    if locator_state == "invalid":
        return None
    source = (
        "permission_interrupt"
        if locator_state == "live"
        else _resolve_interrupt_source(value_obj)
    )
    return _format_question_from_interaction(
        payload,
        value_obj,
        source=source,
        invocation_record=invocation_record,
    )


def _format_question_from_interaction(
    payload: Any,
    value_obj: Any,
    *,
    source: str,
    invocation_record: RootPermissionCard | None,
) -> dict[str, Any]:
    """Render one question after queue identity validation."""

    tool_name, message, tool_args = _read_interrupt_fields(value_obj)
    reviewer_metadata = _reviewer_ui_metadata_from_interaction(payload, value_obj)
    generic_confirm_message = message.strip() in {"", "Please approve or reject?"}
    needs_message = not message or (
        source == "confirm_interrupt" and generic_confirm_message
    )
    if tool_name and needs_message:
        if source == "confirm_interrupt":
            from jiuwenswarm.agents.harness.code.rails.code_confirm_interrupt_rail import (
                build_confirm_interrupt_message,
            )

            message = build_confirm_interrupt_message(tool_name, tool_args or {})
        elif not message:
            message = f"工具 `{tool_name}` 需要授权才能执行"

    plan_approval_options = _plan_approval_interrupt_options(source, tool_name, message)
    if plan_approval_options:
        header = "Exit Plan and Execute"
        question = strip_inline_plan_approval_choices(message)
    elif source == "confirm_interrupt" and is_cua_delegation_approval_message(message):
        # Name the agent that will act, not the internal task_tool it rides on.
        header = f"操作确认: {CUA_SUBAGENT_TYPE}"
        question = message
    elif source == "confirm_interrupt":
        header = f"操作确认: {tool_name}" if tool_name else "操作确认"
        question = message
    else:
        metadata = _extract_interrupt_metadata(value_obj)
        ask_title = str(metadata.get("ask_title") or "").strip()
        header = ask_title or (f"权限审批: {tool_name}" if tool_name else "权限审批")
        question = message
        if is_enterprise():
            question = _strip_permanent_remember_hint(question)

    question_data = {
        "question": question,
        "header": header,
        "options": _question_options_from_ui_options(
            value_obj, source, tool_name, message
        ),
        "multi_select": False,
    }
    if source == "permission_interrupt":
        if is_enterprise():
            metadata = _extract_interaction_metadata(payload)
            metadata.update(_extract_interrupt_metadata(value_obj))
            matched_rule = metadata.get("matched_rule")
            if isinstance(matched_rule, str) and matched_rule.strip():
                question_data["matched_rule"] = redact_secret_values(matched_rule)
        if invocation_record is not None:
            # Deprecated compatibility alias; use request_id for new identity logic.
            # Existing clients must echo this value until the alias is retired.
            question_data["card_id"] = invocation_record.key.tool_call_id
        if reviewer_metadata:
            question_data["reviewer_metadata"] = reviewer_metadata
        if isinstance(tool_args, dict):
            question_data["tool_payload"] = sanitize_permission_ui_payload(tool_args)
    return question_data

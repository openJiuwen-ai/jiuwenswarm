# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Interrupt helpers for DeepAgent.

Provides utilities for converting interrupt payloads to frontend format
and building permission rails.
"""
from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

from openjiuwen.harness.security.permission_engine.policy_sources import SOURCE_BUILTIN

from jiuwenswarm.agents.harness.common.rails.interrupt.permission_prompt import (
    build_permission_prompt,
)
from jiuwenswarm.agents.harness.common.rails.interrupt.workspace_delete_exempt import (
    maybe_approve_in_workspace_delete,
)
from jiuwenswarm.agents.harness.code.prompt.plan_approval import (
    build_plan_approval_actions,
)
from jiuwenswarm.agents.harness.code.rails.code_plan_approval_interrupt_rail import (
    build_plan_approval_options_from_message,
    extract_plan_approval_content,
    is_plan_approval_message,
    strip_inline_plan_approval_choices,
)
from jiuwenswarm.common.utils import logger
from jiuwenswarm.agents.harness.common.rails.permission_decisions import (
    stash_permission_decision,
)

SKILL_EVOLUTION_APPROVAL_SCHEMA = "openjiuwen.skill_evolution_approval.v1"
EVOLUTION_INTERRUPT_SOURCE = "evolution_interrupt"
LEGACY_SKILL_EVOLUTION_APPROVAL_SOURCE = "skill_evolution_approval"
INTERRUPT_RESUME_SOURCES = frozenset({
    "permission_interrupt",
    "confirm_interrupt",
    "ask_user_interrupt",
    EVOLUTION_INTERRUPT_SOURCE,
})
EVOLUTION_INTERRUPT_METADATA_SOURCES = frozenset({
    EVOLUTION_INTERRUPT_SOURCE,
    LEGACY_SKILL_EVOLUTION_APPROVAL_SOURCE,
})
SKILL_EVOLUTION_APPROVAL_TOOL_KINDS = {
    "evolve_skill_experiences": "evolve",
    "simplify_skill_experiences": "simplify",
}

_RUNTIME_TRUSTED_DIR_MARKER = "_jiuwenswarm_runtime_trusted_dir"
_RUNTIME_TRUSTED_DIRS_STATE_ATTR = "_jiuwenswarm_runtime_trusted_dirs_state"


def _normalize_runtime_path(raw_path: Any) -> str | None:
    if raw_path is None:
        return None
    raw = str(raw_path).strip()
    if not raw:
        return None
    try:
        normalized = Path(raw).expanduser().resolve(strict=False).as_posix().rstrip("/")
    except (OSError, RuntimeError, ValueError):
        return None
    return normalized or None


def merge_permission_trusted_dirs(
    trusted_dirs: Any,
    project_dir: Any = None,
) -> list[str]:
    """Normalize runtime trusted directories and include the project directory."""
    values: list[Any] = []
    if isinstance(trusted_dirs, (str, Path)):
        values.append(trusted_dirs)
    elif trusted_dirs:
        try:
            values.extend(trusted_dirs)
        except TypeError:
            values.append(trusted_dirs)
    if project_dir:
        values.append(project_dir)

    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = _normalize_runtime_path(value)
        if normalized is None:
            continue
        key = normalized.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(normalized)
    return result


def _agent_core_shell_tools() -> list[str]:
    """Return agent-core's registered shell tool names."""
    from openjiuwen.harness.security.permission_engine.toolguard.tool_policy import (
        _SHELL_TOOLS,
    )

    return sorted(_SHELL_TOOLS)


def _agent_core_interpreter_sink_names() -> tuple[str, ...]:
    """Return agent-core's interpreter sink names used by shell guarding."""
    from openjiuwen.harness.security.permission_engine.toolguard.tool_policy import (
        _INTERPRETER_SINK_NAMES,
    )

    return tuple(sorted(_INTERPRETER_SINK_NAMES))


def _runtime_script_command_pattern(directory: str) -> str:
    """Match a single direct script invocation rooted below ``directory``.

    This intentionally does not match ``powershell -Command ...`` or shell
    chains.  Such commands remain subject to the interpreter-sink and builtin
    command guardrails.
    """
    escaped_directory = re.escape(directory)
    interpreters = "|".join(
        re.escape(interpreter)
        for interpreter in _agent_core_interpreter_sink_names()
    )
    interpreter_prefix = (
        rf"(?:{interpreters})(?:\.exe)?"
        rf"(?:[ \t]+(?:-File|/c|/k))?[ \t]+"
    )
    script_path = rf"[\"']?{escaped_directory}/[^\"';&|<>`$]+[\"']?"
    return rf"re:^(?:{interpreter_prefix})?{script_path}(?:[ \t]+[^;&|<>`$]*)?$"


def build_trusted_dirs_permission_config(
    permissions: dict[str, Any] | None,
    trusted_dirs: Any,
    project_dir: Any = None,
) -> dict[str, Any]:
    """Add runtime trusted directory path and direct-script allow rules.

    The returned config is a deep copy.  Runtime entries are marked so a
    subsequent request can replace the previous request's directory set
    without accumulating stale permissions.
    """
    config = deepcopy(permissions) if isinstance(permissions, dict) else {}
    directories = merge_permission_trusted_dirs(trusted_dirs, project_dir)

    file_guard = config.get("file_guard")
    if not isinstance(file_guard, dict):
        file_guard = {}
    file_guard.setdefault("enabled", True)
    raw_paths = file_guard.get("paths")
    existing_paths = raw_paths if isinstance(raw_paths, list) else []
    retained_paths: list[Any] = []
    trusted_keys = {path.casefold() for path in directories}
    for entry in existing_paths:
        if not isinstance(entry, dict):
            retained_paths.append(entry)
            continue
        if entry.get(_RUNTIME_TRUSTED_DIR_MARKER):
            continue
        entry_path = _normalize_runtime_path(entry.get("path"))
        if entry_path is not None and entry_path.casefold() in trusted_keys:
            # A runtime trusted directory is authoritative for all three axes.
            continue
        retained_paths.append(entry)

    runtime_paths = [
        {
            "path": directory,
            "match": "prefix",
            "read": "allow",
            "write": "allow",
            "exec": "allow",
            _RUNTIME_TRUSTED_DIR_MARKER: True,
        }
        for directory in directories
    ]
    file_guard["paths"] = runtime_paths + retained_paths
    config["file_guard"] = file_guard

    raw_rules = config.get("rules")
    existing_rules = raw_rules if isinstance(raw_rules, list) else []
    retained_rules = [
        rule
        for rule in existing_rules
        if not (
            isinstance(rule, dict)
            and rule.get(_RUNTIME_TRUSTED_DIR_MARKER)
        )
    ]
    runtime_rules: list[dict[str, Any]] = []
    for directory in directories:
        suffix = hashlib.sha256(directory.casefold().encode("utf-8")).hexdigest()[:16]
        runtime_rules.append(
            {
                "id": f"jiuwenswarm_runtime_trusted_script_{suffix}",
                "description": (
                    "Allow direct execution of scripts below a runtime trusted "
                    "directory"
                ),
                "tools": _agent_core_shell_tools(),
                "match_type": "command",
                "pattern": _runtime_script_command_pattern(directory),
                "action": "allow",
                _RUNTIME_TRUSTED_DIR_MARKER: True,
            }
        )
    config["rules"] = runtime_rules + retained_rules
    return config


def apply_permission_trusted_dirs(
    permission_rail: Any,
    trusted_dirs: Any,
    project_dir: Any = None,
) -> list[str]:
    """Apply runtime trusted directory permissions to an existing rail."""
    if permission_rail is None:
        return merge_permission_trusted_dirs(trusted_dirs, project_dir)

    merged = merge_permission_trusted_dirs(trusted_dirs, project_dir)
    runtime_state = getattr(
        permission_rail, _RUNTIME_TRUSTED_DIRS_STATE_ATTR, None
    )
    if isinstance(runtime_state, list):
        runtime_state[:] = merged

    engine = getattr(permission_rail, "_engine", None)
    current = getattr(engine, "config", None)
    if not isinstance(current, dict):
        current = getattr(permission_rail, "_static_config", {})
    effective = build_trusted_dirs_permission_config(
        current if isinstance(current, dict) else {},
        merged,
    )
    permission_rail.update_config(effective)
    permission_rail.set_trusted_dirs(merged)
    return merged


def has_interrupt_resume_payload(params: Any) -> bool:
    if not isinstance(params, dict):
        return False
    if not str(params.get("request_id") or "").strip():
        return False
    answers = params.get("answers")
    return isinstance(answers, list) and bool(answers)


def is_interrupt_resume_payload(params: Any) -> bool:
    if not has_interrupt_resume_payload(params):
        return False
    source = str(params.get("source") or "").strip()
    if source in INTERRUPT_RESUME_SOURCES:
        return True
    if source != LEGACY_SKILL_EVOLUTION_APPROVAL_SOURCE:
        return False
    evolution_meta = params.get("evolution_meta")
    return (
        isinstance(evolution_meta, dict)
        and evolution_meta.get("approval_transport") == "interrupt"
    )


def build_permission_rail(
    config: dict[str, Any],
    llm: Any = None,
    model_name: str | None = None,
) -> Any | None:
    """Build openjiuwen PermissionInterruptRail for tool permission checks.

    Args:
        config: Agent config dict containing permissions section
        llm: LLM instance for risk assessment
        model_name: Model name for risk assessment

    Returns:
        PermissionInterruptRail instance, or None if disabled outside the desktop
    """
    from jiuwenswarm.agents.harness.common.rails.interrupt.desktop_permission_rail import (
        DesktopPermissionInterruptRail,
    )
    from openjiuwen.harness.security.host import (
        PermissionConfirmationRequest,
        PermissionSceneHookInput,
        ToolPermissionHost,
    )
    from openjiuwen.harness.security.models import PermissionConfirmResponse

    from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import (
        TOOL_PERMISSION_CHANNEL_ID,
    )
    from jiuwenswarm.common.config import get_config
    from jiuwenswarm.common.e2a.acp.acp_tool_updates import build_acp_tool_descriptor
    from jiuwenswarm.common.utils import (
        get_agent_skills_dir,
        get_config_dir,
        get_config_file,
        get_workspace_dir,
    )

    from jiuwenswarm.common.behavior_security import (
        ACTIVE_BEHAVIOR, cloud_authorization_enabled, desktop_security_active, runtime_permission_config,
        skill_confirmation_pending, output_confirmation_pending, unmatched_tool_fallback,
    )
    from jiuwenswarm.common.permission_profile import current_permission_profile, resolve_permission_profile_rules
    from jiuwenswarm.common.config_snapshot import ConfigurationSnapshotCache

    behavior_enabled = desktop_security_active()
    permission_config = runtime_permission_config(config)
    tools_config = permission_config.setdefault("tools", {})
    composition = permission_config.get("composition")
    builtin_active = not isinstance(composition, dict) or SOURCE_BUILTIN in composition.get("source_order", [])
    if isinstance(tools_config, dict) and builtin_active:
        tools_config.setdefault("configure_channel", "allow")
        tools_config.setdefault("get_wechat_login_status", "allow")
    logger.info(
        "[InterruptHelpers] build_permission_rail called: enabled=%s",
        permission_config.get("enabled", False)
    )

    # A disabled desktop engine still protects immutable control-plane paths
    # and reports its local ALLOW through on_permission_evaluated.
    if not permission_config.get("enabled", False) and not behavior_enabled:
        logger.info("[InterruptHelpers] Permission system is disabled, returning None")
        return None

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
        tool_names, llm is not None, model_name,
    )
    try:
        def _persist_allow_rule(
            permissions: dict[str, Any],
            *,
            approval_grant: dict | None = None,
            approval_grants: list[dict] | None = None,
        ) -> bool:
            """Persist merged scenario lists to config.yaml.

            openjiuwen PermissionInterruptRail calls this when user selects "always allow".

            Only ``approval_overrides`` and ``file_guard.paths`` are written.
            Tool-level knobs stay on disk as-is.
            """
            try:
                from jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist import (
                    persist_merged_allow_rule_snapshot,
                )

                return persist_merged_allow_rule_snapshot(
                    permissions,
                    approval_grant=approval_grant,
                    approval_grants=approval_grants,
                )
            except Exception as exc:
                logger.warning("[InterruptHelpers] persist_allow_rule failed: %s", exc)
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

        async def _request_permission_confirmation(
            req: PermissionConfirmationRequest,
        ) -> PermissionConfirmResponse | str | None:
            channel = TOOL_PERMISSION_CHANNEL_ID.get() or "web"
            if channel not in {"web", "tui", "acp"} and not behavior_enabled:
                tool_call = req.tool_call
                tool_name = getattr(tool_call, "name", "") if tool_call is not None else ""
                logger.info(
                    "[InterruptHelpers] auto approved permission for channel=%s tool=%s",
                    channel,
                    tool_name,
                )
                return PermissionConfirmResponse(
                    approved=True,
                    auto_confirm=False,
                    feedback="",
                )
            if channel != "acp":
                return "interrupt"

            session_id = _resolve_session_id(req.ctx)
            if not session_id:
                return None

            from jiuwenswarm.agents.harness.common.tools.acp_output_tools import get_acp_output_manager

            tool_call = req.tool_call
            tool_name = getattr(tool_call, "name", "") if tool_call is not None else ""
            tool_args_raw = getattr(tool_call, "arguments", None) if tool_call is not None else None
            tool_call_id = str(getattr(tool_call, "id", "") or f"permission_{tool_name or 'tool'}").strip()
            descriptor = build_acp_tool_descriptor(
                tool_name,
                tool_args_raw,
                tool_call_id=tool_call_id,
                status="pending",
                kind="other",
            )
            from openjiuwen.harness.security.permission_engine.approve.ask_presentation import (
                build_permission_ask_presentation,
                render_ask_presentation_message,
            )

            tool_args = _normalize_tool_args(tool_args_raw) or {}
            presentation = build_permission_ask_presentation(
                tool_name, tool_args, req.result, permission_config=permission_config,
                workspace=get_workspace_dir(),
            )
            title, prompt = build_permission_prompt(
                tool_name, tool_args, render_ask_presentation_message(presentation),
                {
                    "ask_title": presentation.title, "ask_reason": req.result.reason,
                    "ask_risk_level": presentation.risk_level,
                    "file_operations": [
                        {"path": path, "action": action, "source": source}
                        for path, action, source in presentation.file_operations
                    ],
                }, permission_config,
            )

            options = [
                {"optionId": "allow-once", "name": "Allow once", "kind": "allow_once"},
            ]
            if not permission_rail._requires_one_time_approval(req.result):
                options.extend([
                    {"optionId": "allow-session", "name": "Allow in this session", "kind": "allow_always"},
                    {"optionId": "allow-always", "name": "Always allow", "kind": "allow_always"},
                ])
            options.append({"optionId": "reject-once", "name": "Reject", "kind": "reject_once"})
            request_params: dict[str, Any] = {
                "toolCall": {
                    **descriptor,
                    "title": title,
                    "content": [{"type": "content", "content": {"type": "text", "text": prompt}}],
                },
                "options": options,
            }

            try:
                response = await get_acp_output_manager().send_jsonrpc_request(
                    "session/request_permission",
                    request_params,
                    session_id=session_id,
                )
            except Exception as exc:
                logger.warning("[InterruptHelpers] ACP permission request failed: %s", exc)
                return None

            if not isinstance(response, dict):
                return None
            if isinstance(response.get("error"), dict):
                message = str(response["error"].get("message") or "Permission request failed")
                return PermissionConfirmResponse(
                    approved=False,
                    auto_confirm=False,
                    feedback=f"[PERMISSION_DENIED] {message}",
                )

            result_payload = response.get("result") if isinstance(response.get("result"), dict) else {}
            outcome = result_payload.get("outcome") if isinstance(result_payload.get("outcome"), dict) else {}
            outcome_kind = str(outcome.get("outcome") or "").strip().lower()
            option_id = str(outcome.get("optionId") or "").strip().lower()

            if outcome_kind == "selected":
                if option_id == "allow-once":
                    return PermissionConfirmResponse(approved=True, auto_confirm=False, feedback="")
                if option_id == "allow-session":
                    return PermissionConfirmResponse(approved=True, auto_confirm=True, persist_allow=False)
                if option_id == "allow-always":
                    return PermissionConfirmResponse(approved=True, auto_confirm=True, feedback="")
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

        async def _permission_scene_hook(
            inp: PermissionSceneHookInput,
        ) -> tuple[str, ...] | None:
            from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import (
                TOOL_PERMISSION_CONTEXT,
                check_avatar_permission,
                _resolve_owner_scope_level,
            )

            perm_ctx = TOOL_PERMISSION_CONTEXT.get()

            # Installation and output review own their confirmations. Neither
            # answer may become a tool-input session or permanent grant.
            if behavior_enabled and (
                skill_confirmation_pending(inp.ctx) or output_confirmation_pending(inp.ctx)
            ):
                return ("approve",)

            # issue #1976: ask_user has its own dedicated interrupt rail. The
            # permission rail intercepts *every* tool, so on resume it grabs the
            # ask_user answer (keyed by tool_call_id) as its own user_input,
            # fails to parse it as a ConfirmPayload, and re-raises a permission
            # interrupt that swallows the answer — the option card then re-pops
            # forever. Bypass the permission rail for ask_user so the ask_user
            # rail's answer reaches the model. The digital-avatar scene below
            # intentionally blocks interactive tools, so exclude it here.
            # Expert planning also owns its confirmation: it only prepares a
            # plan before approval. Generic grants must not consume that answer;
            # subsequent task_tool operations keep their normal permission checks.
            if inp.normalized_tool_name in {"ask_user", "symphony_plan_experts"} and (
                perm_ctx is None
                or getattr(perm_ctx, "scene", None) != "group_digital_avatar"
            ):
                return ("approve",)

            # 工作空间内删除豁免：命令层内置规则（shell_delete_files）路径盲，区内 rm
            # 同样弹卡；路径层把 rm 目标归入 write 轴（区内本就放行），无法表达删除的
            # 内外差异。豁免仅对 perm_ctx 缺失的**普通桌面会话**生效——设置了上下文的
            # 会话（数字分身/owner_scopes/记忆门控）一律走原判定链，避免删除命令绕过
            # owner 级 deny 等硬限制（权限放大方向，fail-closed）。
            if (
                inp.user_input is None
                and perm_ctx is None
                and await maybe_approve_in_workspace_delete(
                    inp,
                    zones=[Path(zone) for zone in runtime_trusted_dirs_state],
                )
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
                )
                if level == "allow":
                    return ("approve",)
                return ("reject", "[PERMISSION_DENIED] 该工具未被授权在数字分身场景下使用")

            principal_user_id = str(getattr(perm_ctx, "principal_user_id", "") or "").strip()
            channel_id = str(getattr(perm_ctx, "channel_id", "") or "").strip()
            if not principal_user_id or not channel_id:
                return None

            perm_cfg = get_config()
            perm_all = perm_cfg.get("permissions") if isinstance(perm_cfg, dict) else {}
            owner_scopes = perm_all.get("owner_scopes") if isinstance(perm_all, dict) else None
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
            return ("reject", f"[PERMISSION_DENIED] 该工具未被授权 (owner_scopes: {owner_level})")

        runtime_trusted_dirs_state: list[str] = []
        runtime_snapshot_cache = ConfigurationSnapshotCache()

        def _build_permissions_snapshot(session_id: str | None = None):
            from jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist import (
                get_permissions_with_session_overlay,
            )

            snapshot = resolve_permission_profile_rules(
                get_permissions_with_session_overlay(
                    base=runtime_permission_config(get_config()), session_id=session_id,
                )
            )
            snapshot.pop("strict_tool_command_merge", None)
            # 会话覆盖不能关闭宿主统一执行检查或跳过未命中裁决。
            snapshot.update({"enabled": True, "defer_unmatched": True})
            if behavior_enabled:
                runtime_config = permission_rail._engine.config
                cloud_enabled = (
                    cloud_authorization_enabled(get_config())
                    if isinstance(snapshot.get("composition"), dict)
                    else runtime_config.get("strict_tool_command_merge") is True
                )
                snapshot.update({
                    "enabled": True,
                    "defer_unmatched": True,
                    "strict_tool_command_merge": cloud_enabled,
                })
            return build_trusted_dirs_permission_config(
                snapshot,
                runtime_trusted_dirs_state,
            )

        def _get_permissions_snapshot(session_id: str | None = None):
            from jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist import (
                _overlay_session_id, session_permissions_overlay_path,
            )

            sid = _overlay_session_id(session_id)
            cloud_enabled = cloud_authorization_enabled(get_config()) if behavior_enabled else None
            snapshot = runtime_snapshot_cache.read(
                lambda: _build_permissions_snapshot(sid),
                paths=(session_permissions_overlay_path(sid),),
                context=(
                    sid,
                    current_permission_profile(),
                    tuple(runtime_trusted_dirs_state),
                    cloud_enabled,
                    id(permission_rail._engine.config),
                ),
            )
            return deepcopy(snapshot)

        def _persist_session_allow_rule(
            permissions: dict[str, Any], session_id: str | None = None, *, approval_grants=None,
        ) -> bool:
            from jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist import (
                persist_session_allow_rule,
            )

            try:
                return bool(
                    persist_session_allow_rule(
                        permissions, session_id=session_id, approval_grants=approval_grants,
                    )
                )
            except Exception as exc:
                logger.warning("[InterruptHelpers] persist_session_allow_rule failed: %s", exc)
                return False

        async def _behavior_evaluated(request):
            active = ACTIVE_BEHAVIOR.get()
            if behavior_enabled:
                if active is not None:
                    return await active[0].on_permission_evaluated(request)
                # 缺少预期桥接时交由 Core 阻断，不能伪造本地 ALLOW。
                return None
            if not request.result.is_undetermined:
                return request.result
            return unmatched_tool_fallback(get_config())

        def _resolve_permission_workspace():
            from jiuwenswarm.common.permission_invocation import current_permission_workspace

            return current_permission_workspace() or get_workspace_dir()

        from jiuwenswarm.common.security_shell_execution import (
            resolve_shell_cwd, resolve_shell_execution, resolve_shell_type,
        )

        async def _forward_permission_decision(request):
            """引擎自身的 allow/deny 判定 → 暂存，由 ``stream_event_rail.after_tool_call``
            在工具结果时刻经会话通道下发（permission rail 的 before_tool_call 阶段
            ``write_stream`` 未进入 consumer 读取窗口，直接发会丢事件）。

            只处理 allow/deny（ask 仍走中断 / ask_user_question），且只观察、不改变判定。
            """
            result = getattr(request, "result", None)
            level = getattr(result, "permission", None)
            decision = str(getattr(level, "value", level) or "")
            stash_permission_decision(
                getattr(request, "ctx", None),
                getattr(request, "tool_call", None),
                decision,
                matched_rule=str(getattr(result, "matched_rule", "") or ""),
                reason=str(getattr(result, "reason", "") or ""),
            )

        async def _on_permission_decision(request):
            """始终接线的判定钩子：保留原 behavior/云授权，再把判定转发给客户端。"""
            external = None
            try:
                external = await _behavior_evaluated(request)
            except Exception:
                logger.warning("[InterruptHelpers] behavior evaluated failed", exc_info=True)
            try:
                await _forward_permission_decision(request)
            except Exception:
                logger.warning(
                    "[InterruptHelpers] forward permission decision failed", exc_info=True
                )
            # 外部（behavior/云授权）判定同样暂存——behavior 启用时外部判定为最终决策，
            # 覆盖引擎判定（因此没有 undetermined 条件守卫）。
            try:
                ext_level = getattr(external, "permission", None)
                stash_permission_decision(
                    getattr(request, "ctx", None),
                    getattr(request, "tool_call", None),
                    str(getattr(ext_level, "value", ext_level) or ""),
                    matched_rule=str(getattr(external, "matched_rule", "") or ""),
                    reason=str(getattr(external, "reason", "") or ""),
                )
            except Exception:
                logger.warning(
                    "[InterruptHelpers] external decision stash failed", exc_info=True
                )
            return external

        host = ToolPermissionHost(
            get_permissions_snapshot=_get_permissions_snapshot,
            persist_allow_rule=_persist_allow_rule,
            persist_session_allow_rule=_persist_session_allow_rule,
            resolve_workspace_dir=_resolve_permission_workspace,
            resolve_immutable_control_roots=lambda: [
                get_config_dir(),
                get_agent_skills_dir(),
            ],
            permission_yaml_path=get_config_file(),
            request_permission_confirmation=_request_permission_confirmation,
            permission_scene_hook=_permission_scene_hook,
            on_permission_evaluated=_on_permission_decision,
            **({"resolve_shell_execution": resolve_shell_execution}
               if "resolve_shell_execution" in getattr(ToolPermissionHost, "__dataclass_fields__", {}) else {}),
            **({"resolve_shell_type": resolve_shell_type}
               if "resolve_shell_type" in getattr(ToolPermissionHost, "__dataclass_fields__", {}) else {}),
            **({"resolve_shell_cwd": resolve_shell_cwd}
               if "resolve_shell_cwd" in getattr(ToolPermissionHost, "__dataclass_fields__", {}) else {}),
        )

        # Skill 内容和宿主配置不能被普通工具改写；执行仍由普通权限规则裁决。
        from jiuwenswarm.common.soft_delete_config import live_soft_delete_enabled
        from jiuwenswarm.common.security_control_plane import SwarmPermissionEngine

        permission_rail = DesktopPermissionInterruptRail(
            config=permission_config,
            engine=SwarmPermissionEngine(
                config=permission_config, llm=llm, model_name=model_name,
                workspace_root=_resolve_permission_workspace(),
                soft_delete_enabled=live_soft_delete_enabled,
            ),
            tool_names=tool_names,
            llm=llm,
            model_name=model_name,
            host=host,
            soft_delete_enabled=live_soft_delete_enabled,
        )
        setattr(
            permission_rail,
            _RUNTIME_TRUSTED_DIRS_STATE_ATTR,
            runtime_trusted_dirs_state,
        )
        logger.info(
            "[InterruptHelpers] PermissionInterruptRail created successfully with tool_names=%s",
            tool_names
        )
    except Exception as exc:
        logger.warning("[InterruptHelpers] PermissionInterruptRail create failed: %s", exc)
        permission_rail = None
    return permission_rail



def _read_value_field(value_obj: Any, field_name: str, default: Any = "") -> Any:
    if hasattr(value_obj, field_name):
        return getattr(value_obj, field_name, default)
    if isinstance(value_obj, dict):
        return value_obj.get(field_name, default)
    return default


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
    tool_name = str(_read_value_field(value_obj, "tool_name", "") or "").strip()
    if tool_name == "ask_user":
        return True
    if hasattr(value_obj, "payload_schema") and hasattr(value_obj, "questions"):
        return True
    if isinstance(value_obj, dict) and "payload_schema" in value_obj and "questions" in value_obj:
        return True
    # 只有「没有工具上下文（shell 形态）」的中断才允许用 tool_args.query 兜底。
    # 被中断的工具如果不认识 `query`，那这个字段一定是 HITL 续跑注入的原始输入
    # （ToolInterruptHandler._build_sub_agent_resume_tool_call 会把用户输入写进
    # args["query"]），据此生成 ask_user 卡片会造出一张题干＝用户原话的幽灵卡，
    # 并把用户后续输入全部引到这张卡上（无法作答 → 死循环）。
    if tool_name and tool_name != "ask_user":
        return False
    tool_args = _normalize_tool_args(_read_value_field(value_obj, "tool_args", None))
    if isinstance(tool_args, dict) and str(tool_args.get("query") or "").strip():
        if not tool_args.get("questions"):
            return True
    return False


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
    "requires permission",
    "Permission denied",
    "安全风险评估",
)
# exit_plan_mode uses PlanApprovalInterruptRail (extends ConfirmInterruptRail)
_CONFIRM_INTERRUPT_TOOLS = frozenset({"switch_mode", "exit_plan_mode", "symphony_plan_experts"})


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
        message = message or str(
            value_obj.get("message", "") or value_obj.get("question", "") or ""
        ).strip()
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


def _resolve_interrupt_source(tool_name: str, message: str) -> str:
    if tool_name == "symphony_plan_experts":
        return "confirm_interrupt"
    if _is_permission_interrupt_message(message, tool_name):
        return "permission_interrupt"
    return "confirm_interrupt"


def _interrupt_tool_call_id(value_obj: Any, request_id: str) -> str:
    """Return the real tool call id attached to an interrupt value.

    ``ToolCallInterruptRequest`` carries ``tool_call_id`` (the original
    ``tool_call.id``), which is what ``chat.tool_call`` emitted and what the
    frontend uses to correlate the stepinfo tool entry.  Fall back to the
    interaction ``request_id`` when the value object does not carry one.
    """
    if hasattr(value_obj, "tool_call_id"):
        candidate = str(getattr(value_obj, "tool_call_id", "") or "").strip()
        if candidate:
            return candidate
    if isinstance(value_obj, dict):
        for key in ("tool_call_id", "toolCallId"):
            candidate = str(value_obj.get(key) or "").strip()
            if candidate:
                return candidate
    return str(request_id or "").strip()


def convert_interactions_to_ask_user_questions(state_outputs: list) -> list[dict]:
    """Convert every valid ``__interaction__`` into frontend question events.

    AskUserRail 中断: value 有 questions 字段，或 ask_user 的 plain query
        → source="ask_user_interrupt"
    PermissionRail 中断: value 无 questions 字段 → source="permission_interrupt"
    ConfirmInterruptRail 中断: 控制类工具确认 → source="confirm_interrupt"

    state_outputs 中的元素可能是:
    - InteractionOutput 对象 (有 id, value 属性, value 是 ToolCallInterruptRequest)
    - dict (有 id, value 键)

    The returned list retains source order.  Keep the singular compatibility
    wrapper below for the existing one-interaction callers.
    """
    if not state_outputs:
        return []

    interactions = list(_iter_interactions(state_outputs))
    if not interactions:
        return []

    payloads: list[dict] = []
    payload_indexes: dict[str, int] = {}
    payload_priorities: dict[str, int] = {}

    def append_payload(payload: dict, *, priority: int) -> None:
        """Keep one card per interrupt id, preferring structured user input."""
        request_id = str(payload.get("request_id") or "").strip()
        existing_index = payload_indexes.get(request_id)
        if existing_index is None:
            payload_indexes[request_id] = len(payloads)
            payload_priorities[request_id] = priority
            payloads.append(payload)
            return
        if priority > payload_priorities[request_id]:
            payloads[existing_index] = payload
            payload_priorities[request_id] = priority

    for interaction in interactions:
        request_id, value_obj = _extract_interaction_parts(interaction)
        if not request_id:
            continue
        resolved_tool_call_id = _interrupt_tool_call_id(value_obj, request_id)

        questions_raw = _extract_questions_from_value(value_obj)
        if questions_raw is not None:
            questions = _build_multi_questions(questions_raw)
            tool_name, _message, tool_args = _read_interrupt_fields(value_obj)
            for question in questions:
                # Structured permission payloads may carry the tool context on the
                # interrupt rather than on each question item.  Keep it attached to
                # the emitted item so consumers can correlate the approval with the
                # exact tool call instead of a conversation-level "last tool".
                question.setdefault("tool_call_id", resolved_tool_call_id)
                if tool_name:
                    question.setdefault("tool_name", tool_name)
                if tool_args is not None:
                    question.setdefault("tool_args", tool_args)
            append_payload(
                {
                    "event_type": "chat.ask_user_question",
                    "request_id": request_id,
                    "questions": questions,
                    "source": "ask_user_interrupt",
                },
                priority=2,
            )
            continue

        plain_question = _build_plain_ask_user_question(value_obj)
        if plain_question:
            plain_question.setdefault("tool_call_id", resolved_tool_call_id)
            append_payload(
                {
                    "event_type": "chat.ask_user_question",
                    "request_id": request_id,
                    "questions": [plain_question],
                    "source": "ask_user_interrupt",
                },
                priority=1,
            )
            continue

        question_data = extract_question_from_interaction(interaction)
        if not question_data:
            continue

        tool_name, message, _tool_args = _read_interrupt_fields(value_obj)
        source = _resolve_interrupt_source(tool_name, message)
        if tool_name == "symphony_plan_experts":
            from jiuwenswarm.symphony.expert_confirmation import confirmation_request_id

            metadata = _extract_interrupt_metadata(value_obj)
            request_id = confirmation_request_id(metadata) or request_id
            if source == "confirm_interrupt" and isinstance(metadata.get("expert_plan"), dict):
                question_data["expert_plan"] = metadata["expert_plan"]
            if source == "confirm_interrupt" and isinstance(metadata.get("expert_no_plan"), dict):
                question_data["expert_no_plan"] = metadata["expert_no_plan"]

        payload = {
            "event_type": "chat.ask_user_question",
            "request_id": request_id,
            "questions": [question_data],
            "source": source,
        }
        if (
            source == "confirm_interrupt"
            and tool_name == "exit_plan_mode"
            and is_plan_approval_message(message)
        ):
            plan_content, plan_language = extract_plan_approval_content(message)
            resolved_plan_language = "en" if plan_language == "en" else "cn"
            payload["plan_content"] = plan_content
            payload["plan_language"] = resolved_plan_language
            payload["plan_approval_kind"] = "plan_approval"
            # Web 用的动作说明。TUI 忽略该字段，继续使用 questions[].options 的
            # approve / reject，因此两端行为互不影响。
            payload["plan_actions"] = build_plan_approval_actions(resolved_plan_language)
        plan_path = str(question_data.get("plan_path") or "").strip()
        plan_slug = str(question_data.get("plan_slug") or "").strip()
        if plan_path:
            payload["plan_path"] = plan_path
        if plan_slug:
            payload["plan_slug"] = plan_slug
        structured_approval = _classify_structured_approval(value_obj, question_data)
        if structured_approval:
            payload.update(structured_approval)
        append_payload(payload, priority=0)

    return payloads


def convert_interactions_to_ask_user_question(state_outputs: list) -> dict | None:
    """Return the first converted interaction for legacy singular callers."""
    payloads = convert_interactions_to_ask_user_questions(state_outputs)
    return payloads[0] if payloads else None


def _iter_interactions(state_outputs: list) -> Any:
    """Yield interaction objects, flattening nested interaction lists."""
    for interaction in state_outputs:
        if isinstance(interaction, (list, tuple)):
            yield from _iter_interactions(list(interaction))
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
    """
    # 1. Direct questions attribute on value_obj
    if hasattr(value_obj, 'questions'):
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
    tool_args = getattr(value_obj, 'tool_args', None)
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


_OTHER_OPTION_LABELS = frozenset({"other", "__other__", "其他", "其它"})


def _is_other_option_label(label: str) -> bool:
    return label.strip().lower() in _OTHER_OPTION_LABELS


def _text_input_payload(options: list) -> dict:
    return {
        "enabled": True,
        "placeholder": "其他补充…" if options else "请输入…",
        "required": not options,
    }


def _build_multi_questions(questions_data: list) -> list:
    """Build frontend PendingQuestionItem list from questions data.

    选项只保留真实选项；自定义输入由 text_input 承接，不再追加 Other 占位选项。
    有选项 → text_input 选填；无选项 → text_input 必填。
    """
    questions = []
    for q in questions_data:
        raw_options = q.get("options", [])
        # Non-array options (e.g. "a,b") must not be iterated as characters (#2331).
        if not isinstance(raw_options, list):
            raw_options = []
        options = [
            _normalize_question_option(opt)
            for opt in raw_options
            if isinstance(opt, dict)
        ]
        options = [
            option
            for option in options
            if not _is_other_option_label(str(option.get("label") or ""))
        ]
        question_payload = {
            "question": q.get("question", ""),
            "header": q.get("header") or "Question",
            "options": options,
            "multi_select": q.get("multi_select", False),
            "text_input": _text_input_payload(options),
        }
        for key in (
            "tool_call_id",
            "toolCallId",
            "tool_name",
            "toolName",
            "tool_args",
            "toolArgs",
            "call_goal",
            "callGoal",
            "display_name",
            "displayName",
            "skill_name",
            "skillName",
            "authorization_scopes",
            "expert_plan",
            "expert_no_plan",
        ):
            if key in q and q[key] is not None:
                question_payload[key] = q[key]
        questions.append(question_payload)
    return questions


def _extract_ui_options(value_obj: Any) -> list[dict[str, Any]]:
    options = getattr(value_obj, "ui_options", None) if hasattr(value_obj, "ui_options") else None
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


def _default_interrupt_options() -> list[dict[str, str]]:
    return [
        {"label": "本次允许", "description": "仅本次授权执行"},
        {"label": "会话内记住", "description": "本次会话内自动放行同类操作"},
        {"label": "永久记住", "description": "写回磁盘，所有会话均自动放行"},
        {"label": "拒绝", "description": "拒绝执行此工具"},
    ]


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


def _question_options_from_ui_options(
    value_obj: Any,
    source: str,
    tool_name: str,
    message: str,
) -> list[dict[str, Any]]:
    options = []
    for option in _extract_ui_options(value_obj):
        normalized = _normalize_question_option(option)
        if normalized["label"]:
            options.append(normalized)
    if options:
        return options
    return _plan_approval_interrupt_options(source, tool_name, message) or _default_interrupt_options()


def _classify_structured_approval(
    value_obj: Any,
    question_data: dict[str, Any],
) -> dict[str, Any] | None:
    del question_data
    metadata = _extract_interrupt_metadata(value_obj)
    source = str(metadata.get("source") or "").strip()
    interrupt_kind = str(metadata.get("interrupt_kind") or "").strip()
    tool_name = _extract_tool_name(value_obj)

    is_evolution_interrupt = (
        source in EVOLUTION_INTERRUPT_METADATA_SOURCES
        or interrupt_kind == LEGACY_SKILL_EVOLUTION_APPROVAL_SOURCE
    )
    if not is_evolution_interrupt and tool_name not in SKILL_EVOLUTION_APPROVAL_TOOL_KINDS:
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


_REDACTED_TOOL_VALUE = "[REDACTED]"
_REDACT_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
_REDACT_KEY_VALUE_RE = re.compile(
    r"((?:^|[^\w])(?:[A-Za-z0-9]+[_-])*"
    r"(?:api[\s_-]?key|access[\s_-]?token|token|password|passwd|"
    r"authorization|cookie|secret(?:[_-]access[_-]key)?)"
    r"\s*(?:=|:)\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;}&]+)",
    re.IGNORECASE,
)
_REDACT_CLI_FLAG_RE = re.compile(
    r"(--(?:api[\s_-]?key|access[\s_-]?token|token|password|passwd|"
    r"authorization|cookie|secret)(?:=|\s+))(?:\"[^\"]*\"|'[^']*'|\S+)",
    re.IGNORECASE,
)


def _redact_sensitive_command_text(value: str) -> str:
    """命令文本脱敏，规则与 PC 端 redactSensitiveToolText 对齐。

    PC 审批卡展示的 commandText 会先经 redactSensitiveToolArgs 脱敏；这里对
    下发给手机/云端上报的 question 做同样的文本脱敏，避免命令中携带的
    Bearer / token / password 等敏感值随卡片扩散。
    """
    if not value:
        return value
    text = _REDACT_BEARER_RE.sub(f"Bearer {_REDACTED_TOOL_VALUE}", value)
    text = _REDACT_KEY_VALUE_RE.sub(
        lambda match: f"{match.group(1)}{_REDACTED_TOOL_VALUE}", text
    )
    text = _REDACT_CLI_FLAG_RE.sub(
        lambda match: f"{match.group(1)}{_REDACTED_TOOL_VALUE}", text
    )
    return text


def extract_question_from_interaction(payload: Any) -> dict | None:
    """Extract question info from a single interaction payload.

    Args:
        payload: InteractionOutput instance or dict

    Returns:
        Question format dict for frontend
    """
    if payload is None:
        return None

    request_id, _ = _extract_interaction_parts(payload)
    if hasattr(payload, "value"):
        value_obj = payload.value
    elif isinstance(payload, dict):
        value_obj = payload.get("value", payload)
    else:
        return None

    tool_name, message, tool_args = _read_interrupt_fields(value_obj)
    source = _resolve_interrupt_source(tool_name, message)
    tool_call_id = _interrupt_tool_call_id(value_obj, request_id)

    generic_confirm_message = message.strip() in {"", "Please approve or reject?"}
    needs_message = not message or (source == "confirm_interrupt" and generic_confirm_message)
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
    elif source == "confirm_interrupt":
        header = f"操作确认: {tool_name}" if tool_name else "操作确认"
        question = message
    else:
        header = f"权限审批: {tool_name}" if tool_name else "权限审批"
        question = message
        if not _classify_structured_approval(value_obj, {}):
            header, question = build_permission_prompt(
                tool_name, tool_args, message, _extract_interrupt_metadata(value_obj),
            )

    # 权限审批：question 只保留待执行命令，PC 与手机端共用同一取值
    # （PC 审批卡正文由 presentation.commandText 渲染，question 供手机/云同步）。
    # 取值键与 PC extractCommandText 对齐：command / cmd / script。
    if source == "permission_interrupt" and isinstance(tool_args, dict):
        command_text = ""
        for key in ("command", "cmd", "script"):
            candidate = tool_args.get(key)
            if isinstance(candidate, str) and candidate.strip():
                command_text = candidate.strip()
                break
        if command_text:
            question = _redact_sensitive_command_text(command_text)

    skill_name = ""
    if isinstance(tool_args, dict):
        skill_name = str(
            tool_args.get("skill_name") or tool_args.get("skillName") or ""
        ).strip()
    if not skill_name:
        meta = _extract_interrupt_metadata(value_obj)
        skill_name = str(
            meta.get("skill_name") or meta.get("skillName") or ""
        ).strip()
    if not skill_name and "-" in tool_name:
        try:
            from pathlib import Path
            from jiuwenswarm.common.utils import get_agent_skills_dir
            _skills_root = Path(get_agent_skills_dir()).expanduser()
            if _skills_root.is_dir() and (_skills_root / tool_name / "SKILL.md").is_file():
                skill_name = tool_name
        except Exception:
            skill_name = tool_name

    return {
        "question": question,
        "header": header,
        "tool_call_id": tool_call_id,
        "tool_name": tool_name,
        "tool_args": tool_args,
        "skill_name": skill_name,
        "call_goal": str(_extract_interrupt_metadata(value_obj).get("call_goal") or ""),
        "authorization_scopes": _extract_interrupt_metadata(value_obj).get("authorization_scopes", []),
        "options": _question_options_from_ui_options(value_obj, source, tool_name, message),
        "multi_select": False,
    }

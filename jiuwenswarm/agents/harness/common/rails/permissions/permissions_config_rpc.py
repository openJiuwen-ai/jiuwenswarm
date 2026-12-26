"""Permissions 配置 RPC（宿主侧）。

这是原 `jiuwenswarm.agents.harness.common.rails.permissions.config_rpc` 的新归档位置，
用于减少对 legacy permissions 包路径的依赖。
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod

logger = logging.getLogger(__name__)

_PERMISSIONS_CFG_METHODS: frozenset[ReqMethod] = frozenset(
    {
        ReqMethod.PERMISSIONS_TOOLS_GET,
        ReqMethod.PERMISSIONS_TOOLS_SET,
        ReqMethod.PERMISSIONS_TOOLS_UPDATE,
        ReqMethod.PERMISSIONS_TOOLS_UPDATE_USER,
        ReqMethod.PERMISSIONS_TOOLS_DELETE,
        ReqMethod.PERMISSIONS_RULES_GET,
        ReqMethod.PERMISSIONS_RULES_CREATE,
        ReqMethod.PERMISSIONS_RULES_UPDATE,
        ReqMethod.PERMISSIONS_RULES_DELETE,
        ReqMethod.PERMISSIONS_APPROVAL_OVERRIDES_GET,
        ReqMethod.PERMISSIONS_APPROVAL_OVERRIDES_DELETE,
        ReqMethod.PERMISSIONS_POLICY_GET,
        ReqMethod.PERMISSIONS_POLICY_SET,
    }
)


def get_permissions_config_req_methods() -> frozenset[ReqMethod]:
    return _PERMISSIONS_CFG_METHODS


def _err(request: AgentRequest, message: str, *, code: str = "BAD_REQUEST") -> AgentResponse:
    return AgentResponse(
        request_id=request.request_id,
        channel_id=request.channel_id,
        ok=False,
        payload={"error": message, "code": code},
        metadata=request.metadata,
    )


def _ok(request: AgentRequest, payload: dict[str, Any] | None) -> AgentResponse:
    return AgentResponse(
        request_id=request.request_id,
        channel_id=request.channel_id,
        ok=True,
        payload=payload or {},
        metadata=request.metadata,
    )


async def resolve_policy_authority(request: Any) -> tuple[dict[str, Any], bool]:
    """Return the permissions section to display and whether writes are forbidden.

    Personal and open-source installs read ``config.yaml``. An enterprise
    permissions template replaces that section and rejects ``set``. The
    enterprise import stays in this rails module so ``common`` does not
    depend on ``enterprise``.
    """
    from jiuwenswarm.common.permission_policy import PermissionPolicyError, _stored_permissions
    from jiuwenswarm.enterprise.edition import is_enterprise

    if not is_enterprise():
        return _stored_permissions(), False
    try:
        from jiuwenswarm.enterprise.config.effective import (
            DEFAULT_AGENT_LOAD_SLOTS,
            load_effective_enterprise_config,
        )
        from jiuwenswarm.enterprise.config.effective.permissions import (
            resolve_permissions_body_from_enterprise,
        )

        loaded = await load_effective_enterprise_config(request, DEFAULT_AGENT_LOAD_SLOTS)
    except Exception as exc:
        raise PermissionPolicyError(
            "FORBIDDEN",
            "enterprise permissions could not be confirmed",
        ) from exc
    if loaded is None:
        raise PermissionPolicyError(
            "FORBIDDEN",
            "enterprise permissions could not be confirmed",
        )
    body = resolve_permissions_body_from_enterprise(loaded)
    if isinstance(body, dict):
        return body, True
    return _stored_permissions(), False


async def serve_permission_policy(
    request: AgentRequest,
    schedule_reload: Callable[[dict[str, Any]], Awaitable[Any] | Any],
) -> AgentResponse | None:
    """Serve policy get/set. Other permission methods return None."""
    if request.req_method not in {
        ReqMethod.PERMISSIONS_POLICY_GET,
        ReqMethod.PERMISSIONS_POLICY_SET,
    }:
        return None
    from jiuwenswarm.common.permission_policy import (
        PermissionPolicyError,
        apply_permission_policy,
        business_params,
        read_permission_policy,
    )

    try:
        permissions, locked = await resolve_policy_authority(request)
        if request.req_method == ReqMethod.PERMISSIONS_POLICY_GET:
            params = request.params if request.params is not None else {}
            if business_params(params):
                raise PermissionPolicyError(
                    "INVALID_PARAMS",
                    "permissions.policy.get accepts no config fields",
                )
            return _ok(request, read_permission_policy(permissions))
        view = apply_permission_policy(
            request.params if isinstance(request.params, dict) else {},
            enterprise_locked=locked,
        )
    except PermissionPolicyError as exc:
        return _err(request, str(exc), code=exc.code)
    except Exception:
        logger.exception("[permissions.policy] request failed")
        return _err(request, "permissions policy request failed", code="INTERNAL")
    from jiuwenswarm.common.config import get_config

    try:
        reload_result = schedule_reload(get_config())
        if inspect.isawaitable(reload_result):
            await reload_result
    except Exception:
        logger.exception("[permissions.policy.set] running sessions were not refreshed")
        return _err(
            request,
            "permissions saved but running sessions were not refreshed",
            code="INTERNAL",
        )
    return _ok(request, view)


def dispatch_permissions_config_request(request: AgentRequest) -> AgentResponse:
    """执行一条 permissions 配置 RPC（与原先 WebSocket register_method 语义一致）。"""
    from jiuwenswarm.common.config import (
        create_permissions_rule_in_config,
        delete_permissions_approval_override_in_config,
        delete_permissions_rule_in_config,
        delete_permissions_tool_in_config,
        get_permissions_approval_overrides,
        get_permissions_rules,
        get_permissions_tools,
        replace_permissions_tools_in_config,
        update_permissions_rule_in_config,
        update_permissions_tool_in_config,
    )

    m = request.req_method
    params = request.params if isinstance(request.params, dict) else {}
    tag = m.value if m is not None else ""

    try:
        if m == ReqMethod.PERMISSIONS_TOOLS_GET:
            from jiuwenswarm.agents.harness.common.rails.permissions.permission_compose import (
                compose_host_effective_permissions,
            )
            from jiuwenswarm.agents.harness.common.rails.permissions.permissions_layers import (
                load_global_permissions,
                load_session_permissions,
                load_user_permissions,
            )

            effective = compose_host_effective_permissions(
                global_permissions=load_global_permissions(),
                user_permissions=load_user_permissions(),
                session_permissions=load_session_permissions(None),
            )
            tools = effective.get("tools") if isinstance(effective.get("tools"), dict) else {}
            return _ok(request, {"tools": dict(tools)})

        if m == ReqMethod.PERMISSIONS_TOOLS_SET:
            if not isinstance(params, dict):
                return _err(request, "params must be object")
            tools = params.get("tools")
            if not isinstance(tools, dict):
                return _err(request, "tools must be object")
            from jiuwenswarm.agents.harness.common.rails.permissions.permissions_layers import (
                update_user_permissions,
            )

            deny, ask, allow = [], [], []
            for name, raw in tools.items():
                if not isinstance(name, str) or not name.strip():
                    continue
                level = raw.get("*") if isinstance(raw, dict) else raw
                lv = str(level or "").strip().lower()
                if lv == "deny":
                    deny.append(name.strip())
                elif lv == "ask":
                    ask.append(name.strip())
                elif lv == "allow":
                    allow.append(name.strip())

            def _mutate(overlay):
                overlay["deny_tools"] = deny
                overlay["ask_tools"] = ask
                overlay["allow_tools"] = allow
                return overlay

            if not update_user_permissions(_mutate):
                return _err(request, "failed to save user permissions")
            return _ok(request, {"ok": True})

        if m == ReqMethod.PERMISSIONS_TOOLS_UPDATE:
            if not isinstance(params, dict):
                return _err(request, "params must be object")
            tool = str(params.get("tool") or params.get("name") or "").strip()
            if not tool:
                return _err(request, "tool is required")
            if "level" not in params:
                return _err(request, "level is required")
            payload = update_permissions_tool_in_config(tool, params.get("level"))
            return _ok(request, dict(payload))

        if m == ReqMethod.PERMISSIONS_TOOLS_UPDATE_USER:
            if not isinstance(params, dict):
                return _err(request, "params must be object")
            tool = str(params.get("tool") or params.get("name") or "").strip()
            if not tool:
                return _err(request, "tool is required")
            if "level" not in params:
                return _err(request, "level is required")
            from jiuwenswarm.agents.harness.common.rails.permissions.permissions_layers import (
                update_user_tool_level,
            )

            payload = update_user_tool_level(tool, params.get("level"))
            if not payload:
                return _err(request, "failed to save user permissions")
            return _ok(request, dict(payload))

        if m == ReqMethod.PERMISSIONS_TOOLS_DELETE:
            if not isinstance(params, dict):
                return _err(request, "params must be object")
            tool = str(params.get("tool") or params.get("name") or "").strip()
            if not tool:
                return _err(request, "tool is required")
            ok_del = delete_permissions_tool_in_config(tool)
            if not ok_del:
                return _err(request, "tool not found in permissions.tools", code="NOT_FOUND")
            return _ok(request, dict(get_permissions_tools()))

        if m == ReqMethod.PERMISSIONS_RULES_GET:
            return _ok(request, dict(get_permissions_rules()))

        if m == ReqMethod.PERMISSIONS_RULES_CREATE:
            if not isinstance(params, dict):
                return _err(request, "params must be object")
            rule = params.get("rule")
            if not isinstance(rule, dict):
                return _err(request, "rule must be object")
            stored = create_permissions_rule_in_config(rule)
            return _ok(request, {"rule": stored})

        if m == ReqMethod.PERMISSIONS_RULES_UPDATE:
            if not isinstance(params, dict):
                return _err(request, "params must be object")
            rid = params.get("id")
            patch = params.get("patch")
            if not isinstance(patch, dict):
                return _err(request, "patch must be object")
            merged = update_permissions_rule_in_config(str(rid or ""), patch)
            return _ok(request, {"rule": merged})

        if m == ReqMethod.PERMISSIONS_RULES_DELETE:
            if not isinstance(params, dict):
                return _err(request, "params must be object")
            ok_del = delete_permissions_rule_in_config(str(params.get("id") or ""))
            if not ok_del:
                return _err(request, "rule not found", code="NOT_FOUND")
            return _ok(request, {"ok": True})

        if m == ReqMethod.PERMISSIONS_APPROVAL_OVERRIDES_GET:
            return _ok(request, dict(get_permissions_approval_overrides()))

        if m == ReqMethod.PERMISSIONS_APPROVAL_OVERRIDES_DELETE:
            if not isinstance(params, dict):
                return _err(request, "params must be object")
            ok_del = delete_permissions_approval_override_in_config(str(params.get("id") or ""))
            if not ok_del:
                return _err(request, "approval_override not found", code="NOT_FOUND")
            return _ok(request, {"ok": True})

    except ValueError as e:
        return _err(request, str(e))
    except Exception as e:
        logger.exception("[%s] %s", tag, e)
        return _err(request, str(e), code="INTERNAL_ERROR")

    return _err(request, "unknown permissions req_method", code="BAD_REQUEST")


__all__ = [
    "dispatch_permissions_config_request",
    "get_permissions_config_req_methods",
    "serve_permission_policy",
]

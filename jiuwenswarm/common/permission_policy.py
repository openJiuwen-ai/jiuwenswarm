# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""User-layer permission policy read and whole-section replace.

Builtin package rules, sensitive paths, and network URLs stay read-only.
"""

from __future__ import annotations

from typing import Any

_ROUTING_KEYS = frozenset({"user_id", "group_id", "bot_id", "gateway_id", "session_id"})
_WRITABLE_KEYS = frozenset({"tools", "defaults", "rules", "file_guard", "net_guard"})
_TOOL_LEVELS = frozenset({"allow", "ask", "deny"})
_NET_LEVELS = frozenset({"allow", "deny"})
_SEVERITIES = frozenset({"LOW", "MEDIUM", "HIGH", "CRITICAL"})
_PATH_MATCHES = frozenset({"prefix", "glob"})
_AXES = ("read", "write", "exec")
_RULE_KEYS = frozenset(
    {"id", "tools", "pattern", "severity", "action", "description", "match_type"}
)
_FILE_GUARD_KEYS = frozenset({"enabled", "defaults", "workspace", "paths"})
_PATH_KEYS = frozenset({"path", "match", "read", "write", "exec"})
_NET_GUARD_KEYS = frozenset({"enabled", "defaults", "urls"})
_ASK_AXES = {"read": "ask", "write": "ask", "exec": "ask"}


class PermissionPolicyError(ValueError):
    """Rejected policy read or write. ``code`` is the control-plane error."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _invalid(message: str) -> PermissionPolicyError:
    return PermissionPolicyError("INVALID_PARAMS", message)


def _readonly(message: str) -> PermissionPolicyError:
    return PermissionPolicyError("BUILTIN_READONLY", message)


def _level(value: Any, *, allowed: frozenset[str], field: str) -> str:
    if not isinstance(value, str) or value.strip().lower() not in allowed:
        raise _invalid(f"{field} must be one of {', '.join(sorted(allowed))}")
    return value.strip().lower()


def _axes(value: Any, field: str) -> dict[str, str]:
    if not isinstance(value, dict):
        raise _invalid(f"{field} must be object")
    unknown = set(value) - set(_AXES)
    if unknown:
        raise _invalid(f"unknown {field} field: {sorted(unknown)[0]}")
    return {axis: _level(value[axis], allowed=_TOOL_LEVELS, field=f"{field}.{axis}") for axis in _AXES if axis in value}


def _builtin_enabled(permissions: dict[str, Any]) -> bool:
    from openjiuwen.harness.security.permission_engine.toolguard.builtin_rules import (
        package_builtin_rules_enabled,
    )

    return package_builtin_rules_enabled(permissions)


def _builtin_rule_ids() -> set[str]:
    from openjiuwen.harness.security.permission_engine.toolguard.builtin_rules import (
        load_package_command_rules,
    )

    return {
        str(item.get("id"))
        for item in load_package_command_rules()
        if isinstance(item, dict) and item.get("id")
    }


def _builtin_rules() -> list[dict[str, Any]]:
    from openjiuwen.harness.security.permission_engine.toolguard.builtin_rules import (
        inline_package_command_rules,
    )

    merged = inline_package_command_rules({"rules": [], "package_builtin_rules": True})
    rules = merged.get("rules") if isinstance(merged, dict) else None
    return [dict(item) for item in rules or [] if isinstance(item, dict)]


def _path_identity(path: str) -> str:
    """Identity used to compare a user path with a package sensitive path.

    Case and a trailing slash do not make a different path. ``match`` stays
    out of the identity: the package floor is keyed by the path string.
    """
    return path.strip().replace("\\", "/").rstrip("/").casefold()


def _url_identity(pattern: str) -> str:
    """Identity used to compare a user URL pattern with a package URL."""
    return pattern.strip().casefold()


def _builtin_path_keys() -> set[str]:
    from openjiuwen.harness.security.permission_engine.fileguard.sensitive_paths import (
        load_package_sensitive_paths,
    )

    keys: set[str] = set()
    for item in load_package_sensitive_paths():
        path = _path_identity(str(item.get("path") or ""))
        if path:
            keys.add(path)
    return keys


def _builtin_paths() -> list[dict[str, Any]]:
    from openjiuwen.harness.security.permission_engine.fileguard.sensitive_paths import (
        load_package_sensitive_paths,
    )

    return [dict(item) for item in load_package_sensitive_paths() if isinstance(item, dict)]


def _builtin_url_keys() -> set[str]:
    from openjiuwen.harness.security.permission_engine.netguard.net_urls import (
        load_package_net_urls,
    )

    return {_url_identity(str(pattern)) for pattern in load_package_net_urls() if str(pattern).strip()}


def _builtin_urls() -> dict[str, str]:
    from openjiuwen.harness.security.permission_engine.netguard.net_urls import (
        load_package_net_urls,
    )

    return dict(load_package_net_urls())


def _tool_map(value: Any, field: str) -> dict[str, str]:
    if not isinstance(value, dict):
        raise _invalid(f"{field} must be object")
    normalized: dict[str, str] = {}
    for name, level in value.items():
        if not isinstance(name, str) or not name.strip():
            raise _invalid(f"{field} names must be non-empty strings")
        normalized[name.strip()] = _level(level, allowed=_TOOL_LEVELS, field=f"{field}.{name}")
    return normalized


def _display_level(value: Any, allowed: frozenset[str]) -> Any:
    """Show a known action in canonical case. Unknown values stay as stored."""
    if not isinstance(value, str):
        return value
    canonical = value.strip().lower()
    if canonical in allowed:
        return canonical
    return value


def _display_severity(value: Any) -> Any:
    """Show a known severity in canonical case. Unknown values stay as stored."""
    if not isinstance(value, str):
        return value
    canonical = value.strip().upper()
    if canonical in _SEVERITIES:
        return canonical
    return value


def _file_guard_defaults_view(value: Any) -> dict[str, Any]:
    """Show file-guard defaults. A missing or non-object value falls back to ask."""
    if isinstance(value, dict) and value:
        return _display_axes(value)
    return dict(_ASK_AXES)


def _display_axes(value: dict[str, Any]) -> dict[str, Any]:
    shown = dict(value)
    for axis in _AXES:
        if axis in shown:
            shown[axis] = _display_level(shown[axis], _TOOL_LEVELS)
    return shown


def _display_tool_map(value: dict[str, Any]) -> dict[str, Any]:
    return {name: _display_level(level, _TOOL_LEVELS) for name, level in value.items()}


def _user_rules(stored: Any, builtin_ids: set[str]) -> list[dict[str, Any]]:
    if not isinstance(stored, list):
        return []
    visible: list[dict[str, Any]] = []
    for item in stored:
        if not isinstance(item, dict) or item.get("layer") == "builtin":
            continue
        if str(item.get("id") or "") in builtin_ids:
            continue
        shown = dict(item)
        if "severity" in shown:
            shown["severity"] = _display_severity(shown["severity"])
        if "action" in shown:
            shown["action"] = _display_level(shown["action"], _TOOL_LEVELS)
        visible.append(shown)
    return visible


def _normalize_rule(item: Any, builtin_ids: set[str], seen: set[str]) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise _invalid("rules items must be objects")
    if "layer" in item:
        raise _readonly("builtin permission rules are read-only")
    unknown = set(item) - _RULE_KEYS
    if unknown:
        raise _invalid(f"unknown rule field: {sorted(unknown)[0]}")
    rule_id = item.get("id")
    if not isinstance(rule_id, str) or not rule_id.strip():
        raise _invalid("rule id is required")
    rule_id = rule_id.strip()
    if rule_id in seen:
        raise _invalid(f"duplicate rule id: {rule_id}")
    if rule_id in builtin_ids:
        raise _readonly(f"builtin permission rule is read-only: {rule_id}")
    seen.add(rule_id)
    tools = item.get("tools")
    if not isinstance(tools, list) or not tools:
        raise _invalid("rule tools must be a non-empty list")
    tool_names: list[str] = []
    for tool in tools:
        if not isinstance(tool, str) or not tool.strip():
            raise _invalid("rule tools must be non-empty strings")
        tool_names.append(tool.strip())
    pattern = item.get("pattern")
    if not isinstance(pattern, str) or not pattern.strip():
        raise _invalid("rule pattern is required")
    if "severity" not in item and "action" not in item:
        raise _invalid("rule severity or action is required")
    stored: dict[str, Any] = {"id": rule_id, "tools": tool_names, "pattern": pattern.strip()}
    if "severity" in item:
        severity = item.get("severity")
        if not isinstance(severity, str) or severity.strip().upper() not in _SEVERITIES:
            raise _invalid("rule severity must be LOW, MEDIUM, HIGH, or CRITICAL")
        stored["severity"] = severity.strip().upper()
    if "action" in item:
        stored["action"] = _level(item.get("action"), allowed=_TOOL_LEVELS, field="rule action")
    for optional in ("description", "match_type"):
        if optional not in item:
            continue
        text = item.get(optional)
        if not isinstance(text, str):
            raise _invalid(f"rule {optional} must be a string")
        stored[optional] = text.strip()
    return stored


def _normalize_path(item: Any, builtin_paths: set[str]) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise _invalid("file_guard.paths items must be objects")
    if "layer" in item:
        raise _readonly("builtin permission paths are read-only")
    unknown = set(item) - _PATH_KEYS
    if unknown:
        raise _invalid(f"unknown file_guard path field: {sorted(unknown)[0]}")
    path = item.get("path")
    if not isinstance(path, str) or not path.strip():
        raise _invalid("file_guard path is required")
    normalized = _path_identity(path)
    if not normalized:
        raise _invalid("file_guard path is required")
    if normalized in builtin_paths:
        raise _readonly(f"builtin permission path is read-only: {normalized}")
    stored: dict[str, Any] = {"path": path.strip()}
    match = item.get("match", "prefix")
    if not isinstance(match, str) or match.strip().lower() not in _PATH_MATCHES:
        raise _invalid("file_guard match must be prefix or glob")
    stored["match"] = match.strip().lower()
    for axis in _AXES:
        if axis in item:
            stored[axis] = _level(item.get(axis), allowed=_TOOL_LEVELS, field=f"file_guard {axis}")
    return stored


def _normalize_file_guard(value: Any, current: Any, builtin_paths: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _invalid("file_guard must be object")
    unknown = set(value) - _FILE_GUARD_KEYS
    if unknown:
        raise _invalid(f"unknown file_guard field: {sorted(unknown)[0]}")
    if "enabled" not in value or not isinstance(value.get("enabled"), bool):
        raise _invalid("file_guard.enabled must be boolean")
    if "paths" not in value or not isinstance(value.get("paths"), list):
        raise _invalid("file_guard.paths must be a list")
    previous = current if isinstance(current, dict) else {}
    stored: dict[str, Any] = {"enabled": value["enabled"]}
    if "defaults" in value:
        previous_defaults = previous.get("defaults")
        if isinstance(previous_defaults, dict) and previous_defaults:
            base = dict(previous_defaults)
        else:
            base = dict(_ASK_AXES)
        base.update(_axes(value.get("defaults"), "file_guard.defaults"))
        stored["defaults"] = base
    elif isinstance(previous.get("defaults"), dict):
        stored["defaults"] = dict(previous["defaults"])
    else:
        stored["defaults"] = dict(_ASK_AXES)
    if "workspace" in value:
        stored["workspace"] = _axes(value.get("workspace"), "file_guard.workspace")
    elif isinstance(previous.get("workspace"), dict):
        stored["workspace"] = dict(previous["workspace"])
    stored["paths"] = [_normalize_path(item, builtin_paths) for item in value["paths"]]
    return stored


def _normalize_net_guard(value: Any, current: Any, builtin_urls: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _invalid("net_guard must be object")
    unknown = set(value) - _NET_GUARD_KEYS
    if unknown:
        raise _invalid(f"unknown net_guard field: {sorted(unknown)[0]}")
    if "enabled" not in value or not isinstance(value.get("enabled"), bool):
        raise _invalid("net_guard.enabled must be boolean")
    if "urls" not in value or not isinstance(value.get("urls"), dict):
        raise _invalid("net_guard.urls must be object")
    previous = current if isinstance(current, dict) else {}
    if "defaults" in value:
        defaults = _level(value.get("defaults"), allowed=_NET_LEVELS, field="net_guard.defaults")
    elif isinstance(previous.get("defaults"), str):
        defaults = previous["defaults"]
    else:
        defaults = "allow"
    urls: dict[str, str] = {}
    for pattern, action in value["urls"].items():
        if not isinstance(pattern, str) or not pattern.strip():
            raise _invalid("net_guard url patterns must be non-empty strings")
        key = pattern.strip()
        identity = _url_identity(key)
        if identity in builtin_urls:
            raise _readonly(f"builtin permission url is read-only: {key}")
        urls[key] = _level(action, allowed=_NET_LEVELS, field=f"net_guard.urls.{key}")
    return {"enabled": value["enabled"], "defaults": defaults, "urls": urls}


def business_params(params: dict[str, Any] | None) -> dict[str, Any]:
    """Drop gateway routing identity from a control-plane payload."""
    if not isinstance(params, dict):
        raise _invalid("params must be object")
    return {key: value for key, value in params.items() if key not in _ROUTING_KEYS}


def read_permission_policy(permissions: dict[str, Any] | None) -> dict[str, Any]:
    """Split one permissions section into writable user fields and read-only floors."""
    source = permissions if isinstance(permissions, dict) else {}
    enabled = _builtin_enabled(source)
    builtin_ids = _builtin_rule_ids()
    path_keys = _builtin_path_keys()
    url_keys = _builtin_url_keys()
    tools = source.get("tools") if isinstance(source.get("tools"), dict) else {}
    defaults = source.get("defaults") if isinstance(source.get("defaults"), dict) else {}
    file_guard = source.get("file_guard") if isinstance(source.get("file_guard"), dict) else {}
    file_enabled = bool(file_guard.get("enabled"))
    user_paths = []
    for item in file_guard.get("paths") or []:
        if not isinstance(item, dict) or item.get("layer") == "builtin":
            continue
        path = _path_identity(str(item.get("path") or ""))
        if path in path_keys:
            continue
        shown = dict(item)
        for axis in _AXES:
            if axis in shown:
                shown[axis] = _display_level(shown[axis], _TOOL_LEVELS)
        user_paths.append(shown)
    file_view: dict[str, Any] = {
        "enabled": file_enabled,
        "defaults": _file_guard_defaults_view(file_guard.get("defaults")),
        "paths": user_paths,
    }
    if isinstance(file_guard.get("workspace"), dict):
        file_view["workspace"] = _display_axes(file_guard["workspace"])
    net_guard = source.get("net_guard") if isinstance(source.get("net_guard"), dict) else {}
    net_enabled = bool(net_guard.get("enabled"))
    raw_urls = net_guard.get("urls") if isinstance(net_guard.get("urls"), dict) else {}
    user_urls = {
        str(pattern): _display_level(action, _NET_LEVELS)
        for pattern, action in raw_urls.items()
        if _url_identity(str(pattern)) not in url_keys
    }
    net_defaults = net_guard.get("defaults")
    if not isinstance(net_defaults, str):
        net_defaults = "allow"
    else:
        net_defaults = _display_level(net_defaults, _NET_LEVELS)
    return {
        "tools": _display_tool_map(dict(tools)),
        "defaults": _display_tool_map(dict(defaults)),
        "rules": _user_rules(source.get("rules"), builtin_ids),
        "builtin_rules": _builtin_rules() if enabled else [],
        "file_guard": file_view,
        "builtin_paths": _builtin_paths() if enabled and file_enabled else [],
        "net_guard": {
            "enabled": net_enabled,
            "defaults": net_defaults,
            "urls": user_urls,
        },
        "builtin_urls": _builtin_urls() if enabled and net_enabled else {},
    }


def validate_permission_policy_patch(params: dict[str, Any], current: dict[str, Any] | None) -> dict[str, Any]:
    """Validate a set payload and return the user sections to replace."""
    payload = business_params(params)
    if not payload:
        raise _invalid("at least one permission section is required")
    unknown = set(payload) - _WRITABLE_KEYS
    if unknown:
        raise _invalid(f"unknown permission field: {sorted(unknown)[0]}")
    permissions = current if isinstance(current, dict) else {}
    builtin_ids = _builtin_rule_ids()
    builtin_paths = _builtin_path_keys()
    builtin_urls = _builtin_url_keys()
    normalized: dict[str, Any] = {}
    if "tools" in payload:
        normalized["tools"] = _tool_map(payload.get("tools"), "tools")
    if "defaults" in payload:
        normalized["defaults"] = _tool_map(payload.get("defaults"), "defaults")
    if "rules" in payload:
        rules = payload.get("rules")
        if not isinstance(rules, list):
            raise _invalid("rules must be a list")
        seen: set[str] = set()
        normalized["rules"] = [_normalize_rule(item, builtin_ids, seen) for item in rules]
    if "file_guard" in payload:
        normalized["file_guard"] = _normalize_file_guard(
            payload.get("file_guard"), permissions.get("file_guard"), builtin_paths,
        )
    if "net_guard" in payload:
        normalized["net_guard"] = _normalize_net_guard(
            payload.get("net_guard"), permissions.get("net_guard"), builtin_urls,
        )
    return normalized


def _stored_permissions() -> dict[str, Any]:
    from jiuwenswarm.common.config import CONFIG_YAML_PATH, load_yaml_round_trip

    data = load_yaml_round_trip(CONFIG_YAML_PATH) or {}
    permissions = data.get("permissions") if isinstance(data, dict) else None
    return permissions if isinstance(permissions, dict) else {}


def apply_permission_policy(
    params: dict[str, Any],
    *,
    enterprise_locked: bool = False,
) -> dict[str, Any]:
    """Replace submitted user sections in config.yaml and return the policy view."""
    if enterprise_locked:
        raise PermissionPolicyError(
            "FORBIDDEN",
            "enterprise permissions are managed by the permissions template",
        )
    from jiuwenswarm.common.config import update_config

    validate_permission_policy_patch(params, _stored_permissions())

    def _mutate(data: dict[str, Any]) -> dict[str, Any]:
        permissions = data.get("permissions")
        if not isinstance(permissions, dict):
            permissions = {}
            data["permissions"] = permissions
        fresh = validate_permission_policy_patch(params, permissions)
        permissions.update(fresh)
        return data

    written = update_config(_mutate)
    permissions = written.get("permissions") if isinstance(written, dict) else {}
    return read_permission_policy(permissions if isinstance(permissions, dict) else {})

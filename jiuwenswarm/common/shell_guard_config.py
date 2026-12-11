"""Command-only ShellGuard configuration, preserving other permission policies."""

from copy import deepcopy
from functools import lru_cache


_LEGACY_ASK_RULE_IDS = frozenset({"shell_ask_chmod", "shell_ask_chown", "shell_ask_sensitive_file_reads"})
_LEGACY_ASK_RULE_FIELDS = ("tools", "pattern", "severity", "match_type")


@lru_cache(maxsize=1)
def _shipped_shell_ask_rules():
    from jiuwenswarm.common.config import load_yaml_round_trip
    from jiuwenswarm.common.utils import get_package_resources_dir

    resources = get_package_resources_dir()
    if resources is None:
        return {}
    signatures = {}
    for file in ("config.yaml", "config.team.distributed.leader.yaml", "config.team.distributed.teammate.yaml"):
        config = load_yaml_round_trip(resources / file)
        for rule in config.get("permissions", {}).get("rules", []):
            rule_id = rule.get("id")
            if rule_id in _LEGACY_ASK_RULE_IDS and rule.get("action") == "ask":
                signatures.setdefault(rule_id, []).append(tuple(rule.get(key) for key in _LEGACY_ASK_RULE_FIELDS))
    return signatures


def restore_legacy_shell_ask_action(rule: dict) -> None:
    """Materialize the intent of unchanged Swarm defaults for action-based Core."""
    rule_id = rule.get("id")
    if ("action" in rule or "profile_actions" in rule or rule.get("layer") not in (None, "user")
            or not isinstance(rule_id, str) or rule_id not in _LEGACY_ASK_RULE_IDS):
        return
    signature = tuple(rule.get(key) for key in _LEGACY_ASK_RULE_FIELDS)
    if signature in _shipped_shell_ask_rules().get(rule_id, ()):
        rule["action"] = "ask"


def get_shell_guard_rules():
    from openjiuwen.harness.security.permission_engine.toolguard.builtin_rules import load_package_command_rules
    from openjiuwen.harness.security.permission_engine.toolguard.tool_categories import shell_tools_from_config
    from jiuwenswarm.common.config import get_config

    permissions = (get_config() or {}).get("permissions") or {}
    names = shell_tools_from_config(permissions) | {"shell"}
    rules = []
    for rule in permissions.get("rules") or []:
        if not isinstance(rule, dict) or rule.get("layer") == "builtin":
            continue
        targets = rule.get("tools") or []
        targets = [targets] if isinstance(targets, str) else targets
        if targets and all(target in names for target in targets):
            rules.append(deepcopy(rule))
    return {"rules": rules, "builtin_rules": deepcopy(load_package_command_rules())}


def get_shell_guard_config():
    from jiuwenswarm.common.config import get_config

    permissions = (get_config() or {}).get("permissions") or {}
    guard = permissions.get("shell_guard") or {}
    return {"builtin_rules_enabled": guard.get("builtin_rules_enabled", True)}


def patch_shell_guard(data, patch):
    """Apply the native ShellGuard settings patch to an in-memory config."""
    if not isinstance(patch, dict) or set(patch) - {"builtin_rules_enabled"}:
        raise ValueError("patch accepts only builtin_rules_enabled")
    if any(not isinstance(value, bool) for value in patch.values()):
        raise ValueError("builtin_rules_enabled must be boolean")

    guard = data.setdefault("permissions", {}).setdefault("shell_guard", {})
    guard.update(deepcopy(patch))
    return data


def update_shell_guard_config(patch):
    from jiuwenswarm.common.config import update_config

    data = update_config(lambda data: patch_shell_guard(data, patch))
    guard = data["permissions"]["shell_guard"]
    return {"builtin_rules_enabled": guard.get("builtin_rules_enabled", True)}

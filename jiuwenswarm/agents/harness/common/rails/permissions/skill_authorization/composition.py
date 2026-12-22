# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Adapt Skill command rules to the shell tools configured by the host."""

from typing import Any

from openjiuwen.harness.security.skill_authorization import compose_skill_permissions

from jiuwenswarm.runtime.run_permissions import overlay_run_permissions


def compose_tool_permissions(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Scope only newly appended rules. Keep user rules and run restrictions intact."""
    merged = compose_skill_permissions(base, overlay)
    rules = base.get("rules")
    offset = len(rules) if isinstance(rules, list) else 0
    # Shield rejects the entire rule if even one SDK shell alias is absent
    # from the host catalog. Resolve the category against the current host.
    merged_rules = merged.get("rules")
    if isinstance(merged_rules, list):
        for rule in merged_rules[offset:]:
            rule["tools"] = ["shell"]
    return overlay_run_permissions(merged)

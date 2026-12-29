# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Resolve skill identity and trust from the caller's visible registry."""

from collections.abc import Callable
from pathlib import Path

from openjiuwen.harness.security.skill_authorization import SkillTrustLevel

from jiuwenswarm.common.paths import get_builtin_skills_dir


def skill_resolvers(registry: Callable, installations: Callable, skills_dir: Callable[[], Path]) -> tuple:
    """Enrich visible skills only. A matching name outside the tenant library confers no trust."""
    def installation(directory: Path) -> dict:
        root = skills_dir().resolve()
        if directory.is_symlink() or directory.resolve().parent != root:
            return {}
        # entity_dir is the installed directory relative to the tenant library.
        matches = [row for row in installations() if row.get("entity_dir") == directory.name]
        return matches[0] if len(matches) == 1 else {}

    def resolve_skill(name):
        location = registry(name)
        if location is None:
            return None
        directory, source, version = location
        row = installation(directory)
        source = row.get("source_id") or row.get("origin") or source
        version = row.get("version_id") or row.get("version") or version
        return directory, str(source), str(version or "") or None

    def resolve_trust(directory):
        resolved = directory.resolve()
        builtin = get_builtin_skills_dir().resolve()
        if resolved == builtin or builtin in resolved.parents:
            return SkillTrustLevel.BUILTIN
        if installation(directory).get("source_type") in ("builtin", "prebuilt"):
            return SkillTrustLevel.BUILTIN
        return SkillTrustLevel.OTHER

    return resolve_skill, resolve_trust

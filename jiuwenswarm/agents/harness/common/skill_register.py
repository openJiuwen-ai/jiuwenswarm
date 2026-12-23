# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host integration helpers for the builtin ``skill.register`` extension event."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from openjiuwen.core.common.logging import logger
from openjiuwen.core.runner import Runner

from jiuwenswarm.common.eval_mode import is_eval_mode


def supports_skill_register_event() -> bool:
    """Return whether the installed ``agent-core`` provides ``skill.register``."""
    try:
        from openjiuwen.core.events.builtins.event_types import skill_register as event_module
        from openjiuwen.harness import skill_compose
    except ImportError:
        return False
    return (
        isinstance(getattr(event_module, "SKILL_REGISTER", None), str)
        and getattr(event_module, "SkillDirEntry", None) is not None
        and getattr(event_module, "SkillRegisterInput", None) is not None
        and getattr(event_module, "SkillRegisterOutput", None) is not None
        and callable(getattr(skill_compose, "compose_skill_dirs", None))
        and callable(getattr(skill_compose, "skill_register_handler", None))
    )


def normalize_skill_register_mode(mode: str | None) -> str:
    """Normalize host mode strings into compact ``work`` / ``code`` / team values."""
    text = str(mode or "").strip().lower()
    if "team" in text:
        return "code.team" if "code" in text else "work.team"
    if "code" in text:
        return "code"
    return "work"


def prepend_unique_skill_dirs(extra_dirs: Sequence[str] | None, base_dirs: Sequence[str]) -> list[str]:
    """Prepend ``extra_dirs`` ahead of ``base_dirs`` while deduplicating resolved paths."""
    base = [str(item) for item in base_dirs if str(item or "").strip()]
    if not extra_dirs:
        return base

    seen: set[str] = set()
    for item in base:
        seen.add(_safe_resolve(item))

    prepended: list[str] = []
    for raw in extra_dirs:
        text = str(raw or "").strip()
        if not text:
            continue
        resolved = _safe_resolve(text)
        if resolved in seen:
            continue
        seen.add(resolved)
        prepended.append(text)
    return [*prepended, *base]


def _safe_resolve(path_str: str) -> str:
    try:
        return str(Path(path_str).expanduser().resolve())
    except OSError:
        return path_str


async def resolve_extension_skill_dirs(
    existing_dirs: Sequence[str],
    *,
    language: str,
    mode: str | None = None,
    role: str | None = None,
    session_id: str | None = None,
) -> tuple[str, ...]:
    """Trigger ``skill.register`` once and return only newly prepended directories."""
    if is_eval_mode() or not supports_skill_register_event():
        return ()
    try:
        bus = Runner.get_extension_bus()
    except (AttributeError, RuntimeError):
        bus = None
    if bus is None:
        return ()

    from openjiuwen.harness.skill_compose import compose_skill_dirs

    original = [str(item) for item in existing_dirs if str(item or "").strip()]
    try:
        composed = await compose_skill_dirs(
            original,
            bus=bus,
            language=language,
            mode=mode,
            role=role,
            session_id=session_id,
        )
    except Exception as error:  # noqa: BLE001
        logger.warning("[skill_register] failed to resolve extension skill dirs: %s", error)
        return ()

    added_count = len(composed) - len(original)
    if added_count <= 0:
        return ()
    return tuple(composed[:added_count])


__all__ = [
    "normalize_skill_register_mode",
    "prepend_unique_skill_dirs",
    "resolve_extension_skill_dirs",
    "supports_skill_register_event",
]

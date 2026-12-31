# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Scene geography and legacy generated prompt cleanup."""

from __future__ import annotations

from typing import Any


def architecture_clause_from_bible(bible: dict[str, Any] | None) -> str:
    """Scene architecture only — never include action/cast blocking."""
    if not isinstance(bible, dict) or not bible:
        return ""
    objects = ", ".join(str(x) for x in (bible.get("objects") or [])[:6] if str(x).strip())
    scene = bible.get("scene_name") or bible.get("place")
    parts = [
        f"scene={scene}" if scene else "",
        f"lighting={bible.get('lighting')}" if bible.get("lighting") else "",
        f"objects={objects}" if objects else "",
        f"crowd={bible.get('crowd')}" if bible.get("crowd") else "",
        f"coherence={bible.get('coherence_rule')}" if bible.get("coherence_rule") else "",
    ]
    body = "; ".join(p for p in parts if p)
    if not body:
        return ""
    return (
        "SCENE ARCHITECTURE LOCK (keep place/light/props/crowd; change ONLY camera view + "
        f"this shot's on-screen cast/actions): {body}"
    )


def character_consistency_from_prior(
    *,
    prior_action: str = "",
    prior_prompt: str = "",
    clip_index: int | None = None,
    node_id: str = "",
    speech_line: str = "",
    bible: dict[str, Any] | None = None,
    storyboard_hints: str = "",
) -> dict[str, Any]:
    """Retain only the independently supplied setting, never another node's content."""
    return {"architecture": architecture_clause_from_bible(bible)}


def character_consistency_clause(card: dict[str, Any] | None) -> str:
    """Ignore stale handoff fields on older canvases."""
    return str((card or {}).get("architecture") or "")


def strip_prior_prompt_pastes(prompt: str) -> str:
    """Remove previously injected full prior-prompt blocks from a leaf prompt."""
    text = str(prompt or "")
    if not text:
        return ""
    headers = ("PREVIOUS CLIP HAD THE FOLLOWING", "PRIOR CLIP PROMPT", "PRIOR SHOT CONSISTENCY",
               "MASTER SCENE PROMPT:", "CHARACTER CONSISTENCY (Director):")
    lines = []
    hidden = False
    for line in text.splitlines():
        label, colon, _ = line.strip().partition(":")
        if line.lstrip().startswith(headers):
            hidden = True
        elif hidden and (line.startswith("YOUR ASSIGNMENT") or (colon and label.isupper())):
            hidden = False
        if not hidden:
            lines.append(line)
    return "\n".join(lines).strip()

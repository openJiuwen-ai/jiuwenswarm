# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Shot counts and narrative budgets used by the active Director pipeline."""

from __future__ import annotations

from typing import Any

def _explicit_clip_count_from_prompt(prompt: str) -> int:
    """Read a legacy numeric count only when there is no structured budget."""
    from unicodedata import numeric

    words = prompt.casefold().replace("-", " ").split()
    units = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
    for i, word in enumerate(words[1:], 1):
        if word.strip(".,:;!?") not in {"shot", "shots", "clip", "clips"}:
            continue
        pos = i - 1
        if ":" in words[pos]:
            pos -= 1
        if pos >= 1 and words[pos] in {"second", "seconds", "minute", "minutes"}:
            pos -= 2
        if pos >= 0 and words[pos] in {"continuous", "uninterrupted"}:
            pos -= 1
        if pos < 0:
            continue
        value = words[pos]
        if value.isdecimal() and len(value) < 5:
            return int(value)
        if value in units:
            return units.index(value)
    for suffix in ("分镜", "镜头"):
        prefix, unit, _ = prompt.partition(suffix)
        if unit:
            digits = prefix.rstrip().removesuffix("个").rstrip()
            start = len(digits.rstrip("0123456789"))
            if 0 < len(digits) - start < 5:
                return int(digits[start:])
            if digits:
                return int(numeric(digits[-1], 0))
    return 0


def is_placeholder_analysis(analysis: dict[str, Any] | None) -> bool:
    """True when analysis is not yet LLM-authored (empty source / test fixtures)."""
    data = analysis or {}
    if data.get("llm_pending"):
        return True
    return str(data.get("source") or "") in {"", "heuristic"}


def count_narrative_beats(prompt: str) -> int:
    """Estimate how many beats the prompt itself describes (>=1, language-agnostic)."""
    parts = prompt.translate(str.maketrans("。！？；!?;", "\n" * 7)).splitlines()
    return max(1, sum(bool(part.strip()) for part in parts))


def infer_shot_budget(prompt: str, analysis: dict[str, Any]) -> int:
    """Domain-agnostic shot budget. Explicit N wins, then the authored plan."""
    from jiuwenswarm.server.runtime.designer.video_styles import detect_video_style, video_style_min_shots

    explicit = analysis.get("requested_clip_count")
    if type(explicit) is int and explicit > 0:
        return explicit
    count = _explicit_clip_count_from_prompt(prompt)
    if count:
        return count
    target = analysis.get("target_clip_count")
    shots = len(analysis.get("clips") or [])
    if is_placeholder_analysis(analysis):
        shots = max(shots, count_narrative_beats(prompt))
    elif type(target) is int and target > 0:
        shots = target
    return max(1, shots, video_style_min_shots(detect_video_style(prompt)))

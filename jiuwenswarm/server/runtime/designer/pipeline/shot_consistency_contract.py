# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Compatibility for callers of the former cross-clip speech and pose merger."""

from typing import Any


def enforce_speech_uniqueness(
    cfg: dict[str, Any], *, graph: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Remove legacy speech suppression without changing the authored line."""
    out = dict(cfg)
    for key in ("previous_clip_speech", "forbidden_speech", "speech_continuation_only"):
        out.pop(key, None)
    return out, []


def merge_storyboard_consistency(
    cfg: dict[str, Any], *, graph: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Rebuild local poses only from the assigned storyboard row."""
    from jiuwenswarm.server.runtime.designer.pipeline.storyboard_clip_state import stamp_shot_states_on_clip_cfg

    out, notes = enforce_speech_uniqueness(cfg)
    rows = ((graph or {}).get("metadata") or {}).get("script_analysis", {}).get("clips") or []
    row = next((r for i, r in enumerate(rows, 1) if r.get("clip_index", i) == cfg.get("clip_index")), None)
    if row:
        out = stamp_shot_states_on_clip_cfg(out, shot=row)
    return out, notes

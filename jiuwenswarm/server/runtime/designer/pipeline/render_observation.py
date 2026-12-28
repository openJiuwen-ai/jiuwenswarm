# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Inspect delivered media timing."""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def observe_composition(path: Path, clips: list[Path]) -> dict:
    """Measure the actual composition and cut positions without guessing audio content."""
    from jiuwenswarm.server.runtime.designer.handlers.audio_nodes import _find_ffmpeg
    from jiuwenswarm.server.runtime.designer.handlers.compose import _media_duration_seconds, _parse_streams, _probe_text

    result = {"mode": "observation", "visual_status": "unverified", "audio_content": "unverified"}
    try:
        exe = _find_ffmpeg()
        if not exe:
            return result
        probe = _probe_text(exe, path)
        video = _parse_streams(probe)
        if video:
            result.update(resolution=video[1], fps=float(video[2]))
        if "Video:" in probe:
            result["has_audio_stream"] = "Audio:" in probe
        duration = _media_duration_seconds(exe, path)
        lengths = [_media_duration_seconds(exe, Path(p)) for p in clips]
        result.update(duration=duration, clip_durations=lengths)
        if duration and all(lengths):
            result["duration_difference"] = round(duration - sum(lengths), 3)
            result["cut_times"] = [round(sum(lengths[:i]), 3) for i in range(1, len(lengths))]
    except (OSError, ValueError, RuntimeError) as exc:
        logger.info("Composition observation unavailable: %s", type(exc).__name__)
    return result

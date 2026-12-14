# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Inspect delivered media timing and optional audio transcripts."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
from functools import partial
from pathlib import Path

from ..ffmpeg_runner import PROBE_TIMEOUT_S, run_ffmpeg, run_off_loop

logger = logging.getLogger(__name__)


async def _observe_audio(path: Path) -> dict:
    from jiuwenswarm.common.speech import asr_model_config, transcribe_audio
    from ..handlers.audio_nodes import _find_ffmpeg

    if os.getenv("DESIGNER_OBSERVE_TRANSCRIPTS") != "1":
        return {}
    try:
        executable = _find_ffmpeg()
        if not executable or not all(asr_model_config()):
            return {}
        audio = await run_off_loop(
            partial(run_ffmpeg, timeout=PROBE_TIMEOUT_S, binary=True),
            [executable, "-v", "error", "-i", str(path), "-map", "0:a:0",
             "-ac", "1", "-ar", "16000", "-f", "wav", "-"],
        )
        if audio.returncode or not audio.stdout:
            return {}
        data = base64.b64encode(audio.stdout).decode("ascii")
        transcript = await transcribe_audio([("data:audio/wav;base64," + data, path.name)])
        if transcript:
            return {"audio_status": "transcribed", "transcript": transcript, "speaker_status": "unverified"}
    except Exception as exc:
        # An optional review endpoint failure must not discard a completed paid render.
        logger.info("Audio observation unavailable: %s", type(exc).__name__)
    return {}


async def observe_clip_audio(path: Path, cfg: dict) -> dict:
    requirements = {}
    for fact in cfg.get("continuity_requirements") or []:
        if not isinstance(fact, dict):
            continue
        key = hashlib.sha256(json.dumps(fact, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
        requirements[key] = fact
    report = {"mode": "observation", "visual_status": "unverified", "audio_status": "unverified",
              "requirements": {key: {"status": "unverified"} for key in requirements}}
    report.update(await _observe_audio(path))
    transcript = str(report.get("transcript") or "")
    if transcript:
        # A transcript provides lexical evidence only; it cannot identify who spoke.
        report["dialogue_checks"] = [
            {"subject": fact.get("subject", ""), "expected": fact["value"],
             "exact_text_present": fact["value"] in transcript, "speaker_status": "unverified"}
            for fact in requirements.values() if fact.get("property") == "speech" and fact.get("value")
        ]
    return report


def observe_composition(path: Path, clips: list[Path]) -> dict:
    """Measure the actual composition and cut positions without guessing audio content."""
    from ..handlers.audio_nodes import _find_ffmpeg
    from ..handlers.compose import _media_duration_seconds, _probe_text, _VIDEO_STREAM

    result = {"mode": "observation", "visual_status": "unverified", "audio_content": "unverified"}
    try:
        exe = _find_ffmpeg()
        if not exe:
            return result
        probe = _probe_text(exe, path)
        video = _VIDEO_STREAM.search(probe)
        if video:
            result.update(resolution=video.group(2), fps=float(video.group(3)))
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

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Observe sampled clip output without changing the selected render or initiating retries."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import tempfile
from functools import partial
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from ..ffmpeg_runner import PROBE_TIMEOUT_S, run_ffmpeg, run_off_loop

logger = logging.getLogger(__name__)


def _sample(path: Path, seconds: float, directory: Path, references: list[Path]) -> tuple[Path, list[float]]:
    from ..handlers.audio_nodes import _find_ffmpeg

    exe = _find_ffmpeg()
    if not exe:
        raise ValueError("ffmpeg unavailable")
    times = [round(max(0, seconds * fraction), 2) for fraction in (0.03, 0.25, 0.5, 0.75, 0.94)]
    thumb = (384, 240)
    rows = (len(references) + 4) // 5
    sheet = Image.new("RGB", (5 * thumb[0], (1 + rows) * (thumb[1] + 24)), "white")
    draw = ImageDraw.Draw(sheet)
    for i, t in enumerate(times):
        result = run_ffmpeg([exe, "-v", "error", "-ss", str(t), "-i", str(path), "-frames:v", "1",
                             "-vf", "scale=384:-2", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
                            timeout=PROBE_TIMEOUT_S, binary=True)
        with Image.open(io.BytesIO(result.stdout)) as frame:
            sheet.paste(ImageOps.contain(frame, thumb), (i * thumb[0], 0))
        draw.text((i * thumb[0], thumb[1]), f"{t} s", fill="black")
    for i, ref in enumerate(references):
        with Image.open(ref) as source:
            offset = ((i % 5) * thumb[0], (1 + i // 5) * (thumb[1] + 24))
            sheet.paste(ImageOps.contain(source.convert("RGB"), thumb), offset)
        draw.text((offset[0], offset[1] + thumb[1]), f"Reference {i + 1}", fill="black")
    dest = directory / "observations.jpg"
    sheet.save(dest)
    return dest, times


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


async def observe_clip(path: Path, cfg: dict, seconds: int, references: list[str]) -> dict:
    from ..capabilities import _vision_backend_configured, inspect_image_for_rating

    requirements = {}
    for fact in cfg.get("continuity_requirements") or []:
        if not isinstance(fact, dict):
            continue
        key = hashlib.sha256(json.dumps(fact, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
        requirements[key] = fact
    report = {"mode": "observation", "visual_status": "unverified", "audio_status": "unverified",
              "requirements": {key: {"status": "unverified"} for key in requirements}}
    report.update(await _observe_audio(path))
    try:
        if not _vision_backend_configured().get("available"):
            return {**report, "reason": "No vision reviewer configured"}
        with tempfile.TemporaryDirectory() as tmp:
            sheet, times = await run_off_loop(_sample, path, seconds, Path(tmp), [Path(p) for p in references])
            question = (
                "The first row is a chronological sequence of sampled rendered frames; other rows are "
                "the numbered approved references. Evaluate only visible evidence in sampled frames. "
                "Check acting person, prop transfer, garment, cast count, setting, angle, and intruding "
                "body parts. Cite a time and reference for each observation. Identify each unmet or "
                "unassessable requirement. Do not infer speech or score unseen intervals. "
                "Return only a JSON object keyed by requirement ID. Each value has status "
                "(observed, contradicted or unverified), time (one printed timestamp in seconds), "
                "and evidence (a short description of the visible subject and action). Requirements: "
                + json.dumps(requirements, ensure_ascii=False)
                + "\nStoryboard: " + str(cfg.get("clip_action") or "")
                + "\nReferences: " + str(cfg.get("reference_binding") or "")
            )
            notes = await inspect_image_for_rating(str(sheet), question)
        if notes and not notes.lstrip().lower().startswith(("[error", "error:", "failed")):
            report.update(visual_status="sampled", sample_times=times, observations=notes)
            try:
                observations = json.loads(notes.strip().removeprefix("```json").removesuffix("```").strip())
            except ValueError:
                observations = None
            if isinstance(observations, dict):
                for key, fact in requirements.items():
                    if fact.get("property") in {"speech", "audio", "duration", "topology"}:
                        continue
                    row = observations.get(key)
                    if (isinstance(row, dict) and row.get("status") in ("observed", "contradicted")
                            and type(row.get("time")) in (int, float) and row["time"] in times
                            and isinstance(row.get("evidence"), str) and row["evidence"].strip()):
                        report["requirements"][key] = {k: row[k] for k in ("status", "time", "evidence")}
    except Exception as exc:
        logger.info("Clip observation unavailable: %s", type(exc).__name__)
    return report


def observe_composition(path: Path, clips: list[Path]) -> dict:
    """Measure the actual composition and cut positions without guessing audio content."""
    from ..handlers.audio_nodes import _find_ffmpeg
    from ..handlers.compose import _media_duration_seconds, _probe_text

    result = {"mode": "observation", "visual_status": "unverified", "audio_content": "unverified"}
    try:
        exe = _find_ffmpeg()
        if not exe:
            return result
        probe = _probe_text(exe, path)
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

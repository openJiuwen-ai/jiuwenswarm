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
    times = [round(max(0, seconds * fraction), 2) for fraction in (0.0, 0.25, 0.5, 0.75, 0.97)]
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


def _background_motion(start: Image.Image, end: Image.Image) -> dict:
    """Measure a consistent displacement of textured, separated upper-frame landmarks."""
    import numpy as np
    from numpy.lib.stride_tricks import sliding_window_view

    a, b = [np.asarray(im.convert("L").resize((384, 216)), dtype=np.float32) for im in (start, end)]
    points = []
    for y in (28, 64):
        for x in (48, 144, 240, 336):
            template = a[y-8:y+8, x-8:x+8]
            template = template - template.mean()
            if template.std() < 8:
                continue
            candidates = sliding_window_view(b[y-15:y+15, x-15:x+15], (16, 16))
            centered = candidates - candidates.mean(axis=(-1, -2), keepdims=True)
            scores = (centered * template).mean(axis=(-1, -2)) / (centered.std(axis=(-1, -2)) * template.std() + 1e-6)
            dy, dx = np.unravel_index(scores.argmax(), scores.shape)
            if scores[dy, dx] >= 0.94:
                points.append((x, y, int(dx)-7, int(dy)-7))
    if len(points) < 5 or len({p[0] for p in points}) < 3:
        return {"status": "unverified"}
    x, y, dx, dy = np.array(points).T
    scale, shift = np.polyfit(x - 192, dx, 1)
    y_shift = np.median(dy - scale * (y - 108))
    residual = np.hypot(dx - (scale * (x - 192) + shift), dy - (scale * (y - 108) + y_shift))
    if np.max(residual) > 1.8:
        return {"status": "unverified"}
    drift = abs(scale) >= 0.012 or np.hypot(shift, y_shift) >= 2.5
    return {"status": "possible_drift" if drift else "stable_samples",
            "scale_change_percent": round(float(scale) * 100, 2), "landmarks": len(points)}


def _check_fixed_camera(path: Path, seconds: float) -> dict:
    from ..handlers.audio_nodes import _find_ffmpeg

    exe = _find_ffmpeg()
    if not exe:
        return {"status": "unverified"}
    frames = []
    for t in (0, max(0, seconds * 0.97)):
        raw = run_ffmpeg([exe, "-v", "error", "-ss", str(t), "-i", str(path), "-frames:v", "1",
                          "-vf", "scale=384:216", "-f", "image2pipe", "-vcodec", "png", "-"],
                         binary=True, timeout=PROBE_TIMEOUT_S)
        if raw.returncode or not raw.stdout:
            return {"status": "unverified"}
        with Image.open(io.BytesIO(raw.stdout)) as frame:
            frames.append(frame.copy())
    return _background_motion(*frames)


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
    import re

    camera = " ".join([str(cfg.get("camera") or ""), *(str(f.get("clause") or "") for f in requirements.values())])
    if path.is_file() and re.search(r"(?:fixed|locked|static|stationary)\s+(?:\w+\s+){0,3}(?:camera|shot)|"
                                    r"camera.{0,28}remain[s]? still|固定机位|固定镜头", camera, re.I):
        try:
            report["camera_check"] = await run_off_loop(_check_fixed_camera, path, seconds)
        except (OSError, ValueError, RuntimeError):
            report["camera_check"] = {"status": "unverified"}
    report.update(await _observe_audio(path))
    transcript = str(report.get("transcript") or "")
    if transcript:
        # A transcript provides lexical evidence only; it cannot identify who spoke.
        report["dialogue_checks"] = [
            {"subject": fact.get("subject", ""), "expected": fact["value"],
             "exact_text_present": fact["value"] in transcript, "speaker_status": "unverified"}
            for fact in requirements.values() if fact.get("property") == "speech" and fact.get("value")
        ]
    try:
        if not _vision_backend_configured().get("available"):
            return {**report, "reason": "No vision reviewer configured"}
        with tempfile.TemporaryDirectory() as tmp:
            sheet, times = await run_off_loop(_sample, path, seconds, Path(tmp), [Path(p) for p in references])
            question = (
                "The first row is a chronological sequence of sampled rendered frames; other rows are "
                "the numbered approved references. Evaluate only visible evidence in sampled frames. "
                "Check acting person, prop transfer, garment, cast count, setting, angle, and intruding "
                "body parts. Check both feet and head for full-body frames, timing of entering arms, and "
                "the actor's material independently of the room. In a fixed-camera shot compare static "
                "background landmarks for pan, tilt, and scale drift. Check who is present at time zero "
                "and whether the correct subject moves the prop. "
                "Check source-sheet color and identity separately from lighting in the shot. A subject may be a "
                "vehicle or object. Occlusion, small faces or ambiguous hues should be unverified. "
                "Cite a time and reference for each observation. Identify each unmet or "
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

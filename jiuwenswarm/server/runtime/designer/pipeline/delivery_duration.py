# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Fit a provider's completed take to the shot window, preserving its ending."""
from __future__ import annotations

import tempfile
from pathlib import Path

from jiuwenswarm.server.runtime.designer.ffmpeg_runner import ENCODE_TIMEOUT_S, run_ffmpeg


def fit_shot_duration(path: Path, seconds: float, aspect_ratio: str = "") -> tuple[Path, dict]:
    from jiuwenswarm.server.runtime.designer.handlers.compose import _find_ffmpeg, _media_duration_seconds, _probe_text

    if not path.is_file() or not seconds or seconds <= 0:
        return path, {}
    exe = _find_ffmpeg()
    if not exe:
        return path, {"status": "unverified"}
    original = _media_duration_seconds(exe, path)
    if not original:
        return path, {"status": "unverified"}
    probe = _probe_text(exe, path)
    field, unit, _ = probe.partition(" fps")
    token = field.split()[-1] if field.split() and unit else ""
    fps = float(token) if token.replace(".", "", 1).isdecimal() else 0
    tolerance = max(0.012, 1 / fps) if fps > 0 else 0.04
    info = {"requested_seconds": seconds, "provider_seconds": original}
    retime = abs(original - seconds) > tolerance + 0.005
    filters = []
    if retime:
        filters.append(f"setpts=(PTS-STARTPTS)/{original / seconds:.12g},tpad=stop_mode=clone:stop_duration={tolerance:.6g}")
    if aspect_ratio:
        from jiuwenswarm.server.runtime.designer.handlers.compose import _video_size
        from jiuwenswarm.server.runtime.designer.pipeline.model_capacity import ratio_value

        size = _video_size(exe, path)
        ratio = ratio_value(aspect_ratio)
        if size and ratio and abs(size[0] - size[1] * ratio) > max(2, 2 * ratio):
            # Image-to-video models can inherit the source shape. Keep the entire
            # take and the original upload intact, padding only the delivery copy.
            w, h = size
            width, height = max(w, 2 * round(h * ratio / 2)), max(h, 2 * round(w / ratio / 2))
            filters.append(f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1")
            info["padded_size"] = [width, height]
    if not filters:
        return path, {**info, "status": "within_frame"}
    # Encode a separate asset. A failure or concurrent replay cannot alter the provider original.
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.stem + "-timed-", suffix=".mp4", delete=False) as f:
        dest = Path(f.name)
    speed = original / seconds
    args = [exe, "-v", "error", "-y", "-i", str(path), "-map", "0:v:0",
            "-vf", ",".join(filters),
            "-c:v", "libx264", "-crf", "16", "-preset", "fast"]
    if "Audio:" in probe and not retime:
        args.extend(["-map", "0:a:0", "-c:a", "copy"])
    elif "Audio:" in probe:
        tempos = []
        remaining = speed
        while remaining < 0.5 or remaining > 2:
            step = 0.5 if remaining < 0.5 else 2
            tempos.append(f"atempo={step}")
            remaining /= step
        args.extend(["-map", "0:a:0", "-af", ",".join([*tempos, f"atempo={remaining:.12g}", "apad"]),
                     "-c:a", "aac"])
    try:
        result = run_ffmpeg([*args, "-t", str(seconds), "-movflags", "+faststart", str(dest)],
                            timeout=ENCODE_TIMEOUT_S)
        measured = _media_duration_seconds(exe, dest) if result.returncode == 0 else None
        if measured is None or abs(measured - seconds) > tolerance + 0.01:
            raise RuntimeError("Could not fit generated clip to its requested duration.")
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return dest, {**info, "status": "retimed" if retime else "padded", "delivered_seconds": measured, "original": path.name}

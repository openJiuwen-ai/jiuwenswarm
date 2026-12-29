# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Time-limited, explicit CPU profiling and local, script-free flame graphs."""

import html
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path

from jwdiag.evidence import frame_name
from jwdiag.host import discover
from jwdiag.profile_window import counters, resources

SAMPLE_RATE = 50


def cpu_profile(path: Path, svg: Path | None = None) -> dict:
    """Summarize py-spy folded stacks without rendering process labels or full paths."""
    if not path.is_file() or path.stat().st_size > 64 * 1024**2:
        raise ValueError("profile")
    stacks = Counter()
    leaves = Counter()
    inclusive = Counter()
    count = skipped = 0
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            raw, _, weight = line.rstrip().rpartition(" ")
            if not re.fullmatch(r"[1-9][0-9]{0,9}", weight) or len(raw) > 100_000:
                skipped += 1
                continue
            frames = []
            for part in raw.split(";"):
                match = re.fullmatch(r"([\w.<>]+) \((.+):(\d+)\)", part.strip())
                if match:
                    frames.append(frame_name(match[2], match[3], match[1]))
            if not frames:
                skipped += 1
                continue
            if svg:
                if len(stacks) >= 5000 or len(frames) > 128:
                    raise ValueError("flame_limit")
                stacks[tuple(frames)] += int(weight)
            count += int(weight)
            leaves[frames[-1]] += int(weight)
            for frame in set(frames):
                inclusive[frame] += int(weight)
    if count == 0:
        raise ValueError("profile")
    if svg:
        flame(stacks, svg)
    frame, weight = leaves.most_common(1)[0]
    result = {
        "stack_samples": count, "skipped_lines": skipped, "deepest_python": leaves.most_common(25),
        "hotspot": {"frame": frame, "samples": weight, "share_pct": round(weight * 100 / count, 2)},
        "inclusive": inclusive.most_common(25),
    }
    if svg:
        path_frames, path_count = stacks.most_common(1)[0]
        result["hot_path"] = {"frames": list(path_frames), "samples": path_count}
        result["svg"] = str(svg)
    return result


def target_process(identity: str) -> dict:
    rows = [p for p in discover() if p["identity"] == identity and p["role"] != "worker_child"]
    if len(rows) != 1:
        raise ValueError("identity")
    return rows[0]


def record_args(tool: str, pid: int, seconds: int, gil: bool) -> list[str]:
    if not 1 <= seconds <= 60:
        raise ValueError("duration")
    args = [tool, "record", "--pid", str(pid), "--duration", str(seconds), "--rate", str(SAMPLE_RATE), "--format", "raw"]
    if gil:
        args.append("--gil")
    return args


def attach(
    identity: str, seconds: int, gil: bool, svg: Path | None, directory: Path | None = None,
) -> dict:
    """Only run an unprivileged profiler. Distinguish attach denial from unrelated failures."""
    row = target_process(identity)
    tool = shutil.which("py-spy")
    if not tool:
        return {"attach": "missing", "observations": [{"code": "attach", "refs": [], "subject": "py-spy"}]}
    args = record_args(tool, row["pid"], seconds, gil)
    can_request = os.name == "posix" and os.geteuid() != 0
    manual = {"attach": "permission_required", "identity": identity, "role": row["role"], "tool": tool}
    if can_request and platform.system() == "Darwin":
        return manual
    failure = {"attach": "failed", "observations": [{"code": "attach", "refs": [], "subject": identity}]}
    with tempfile.TemporaryDirectory(prefix="jw-cpu-") as temp:
        target = Path(temp) / "stacks.raw"
        before = counters(row)
        started = time.time()
        try:
            completed = subprocess.run(
                [*args, "--output", str(target)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, timeout=seconds + 10,
            )
        except (OSError, subprocess.SubprocessError):
            return failure
        if completed.returncode:
            error = completed.stderr.lower()
            if can_request and any(text in error for text in (b"permission denied", b"requires root", b"operation not permitted")):
                return manual
            return failure
        ended = time.time()
        current = target_process(identity)
        if current["role"] != row["role"]:
            raise ValueError("identity")
        after = counters(current)
        if directory:
            directory.mkdir(mode=0o700, parents=True)
            svg = svg or directory / "flame.svg"
        result = cpu_profile(target, svg)
        result.update(
            identity=identity, role=row["role"], attach="verified", gil_only=gil,
            started=started, ended=ended, duration=seconds, resources=resources(before, after),
        )
        return result


def flame(stacks: Counter, destination: Path) -> None:
    """Draw folded stacks in sample order grouped by common prefixes."""
    if destination.suffix.lower() != ".svg":
        raise ValueError("svg")
    total = sum(stacks.values())
    height = 20 * max(map(len, stacks))
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="{height}">']
    offset = 0
    spans = {}
    for stack, count in sorted(stacks.items()):
        for depth, name in enumerate(stack, 1):
            prefix = stack[:depth]
            if prefix not in spans:
                spans[prefix] = [offset, 0]
            spans[prefix][1] += count
        offset += count
    for prefix, (start, count) in spans.items():
        width = 1200 * count / total
        if width < 0.5:
            continue
        x = 1200 * start / total
        y = height - 20 * len(prefix)
        name = prefix[-1]
        parts.append(f'<g><title>{html.escape(name)} ({count})</title>'
                     f'<rect x="{x:.2f}" y="{y}" width="{width:.2f}" height="19" fill="rgb(255,{140+len(prefix)%8*12},80)"/>')
        if width > 24:
            text = html.escape(name[:int((width - 5) / 8)])
            parts.append(f'<text font-family="monospace" font-size="12" x="{x+3:.2f}" y="{y+14}">{text}</text>')
        parts.append("</g>")
    parts.append("</svg>")
    with destination.open("x", encoding="utf-8") as stream:
        stream.write("".join(parts))

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Runtime verification, coverage and reproducible startup commands."""

import json
import os
import platform
import re
import shutil
import subprocess
import time
from pathlib import Path

from jwdiag.host import log_files


def verified_probe(folder: Path, row: dict) -> dict | None:
    path = folder / f"{row['pid']}.json"
    try:
        if path.is_symlink() or path.stat().st_size > 1_000_000:
            return None
        data = json.loads(path.read_bytes())
        if (data["identity"] != row["identity"] or data["role"] != row["role"]
                or not 0 <= time.time() - data["timestamp"] <= 3):
            return None
        return data
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None


def enrich(rows: list[dict], directory: Path | None) -> None:
    if directory:
        for row in rows:
            probe = verified_probe(directory, row)
            if probe:
                row["probe"] = probe


def log_bounds() -> dict:
    from jwdiag.evidence import STAMP, json_object, timestamp

    bounds = {}
    for kind, path, stat in log_files():
        try:
            with path.open("rb") as stream:
                head = stream.read(8192)
                stream.seek(max(0, stat.st_size - 8192))
                tail = stream.read(8192)
        except OSError:
            continue
        for raw in (head, tail):
            for line in raw.decode("utf-8", "replace").splitlines():
                match = STAMP.match(line.lstrip("["))
                info = json_object(line) if line.startswith("{") else {}
                stamp = timestamp(match[1] if match else info.get("timestamp", info.get("observed_at")))
                if stamp is not None:
                    pair = bounds.setdefault(kind, [stamp, stamp])
                    pair[:] = [min(stamp, pair[0]), max(stamp, pair[1])]
    return bounds


def prepare(scenario: str, processes: list[dict], directory: Path | None) -> dict:
    enrich(processes, directory)
    tools = {}
    for name in ("py-spy", "memray"):
        executable = shutil.which(name)
        if not executable:
            tools[name] = "missing"
            continue
        try:
            output = subprocess.run([executable, "--version"], capture_output=True, timeout=4, check=True)
            match = re.search(rb"\d+\.\d+(?:\.\d+)?", output.stdout + output.stderr)
            tools[name] = match[0].decode() if match else "available"
        except (OSError, subprocess.SubprocessError):
            tools[name] = "unavailable"
    for target in processes:
        target["attach"] = "unchecked" if tools["py-spy"] not in {"missing", "unavailable"} else "unavailable"
        if platform.system() == "Darwin" and os.geteuid() != 0 and target["attach"] == "unchecked":
            target["attach"] = "permission_required"
        if "probe" in target:
            target["runtime"] = target.pop("probe")["runtime"]
    seconds = 600 if scenario == "memory" else 120
    options = {"stall": " --locks", "memory": " --heap-interval 30", "ipc": " --ipc"}.get(scenario, "")
    directory_name = str(Path.home() / ("jw-probes-" + str(time.time_ns())))
    scripts = ".agents/skills/jw-diagnose/scripts/"
    return {
        "tool_versions": tools, "log_bounds": log_bounds(),
        "commands": [
            f"python -B {scripts}probe_launch.py --directory \"{directory_name}\" --seconds {seconds}{options}",
            f"python -B {scripts}diagnose.py observe --probe-dir \"{directory_name}\" --scenario {scenario} "
            f"--duration {seconds} --interval 1",
        ],
    }

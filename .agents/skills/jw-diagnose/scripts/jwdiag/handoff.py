# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Publish CPU profiles and coordinate one-shot sampling in the user's POSIX terminal."""

import os
import re
import shlex
import stat
import sys
import time
import uuid
from pathlib import Path

from jiuwenswarm.common import paths

from jwdiag.capture import encode, read_object, run_folder, write_new
from jwdiag.profile_window import counters, resources, worker_progress
from jwdiag.profiles import SAMPLE_RATE, attach, cpu_profile, record_args, target_process
from jwdiag.render import localize, markdown

PROFILE_ID = re.compile(r"cpu-[0-9a-f]{32}")


def capture(root: Path, identity: str, seconds: int, gil: bool, svg: Path | None, lang: str) -> dict:
    """Collect as the current user or prepare a single manual request on attach denial."""
    if svg:
        svg = svg.absolute()
        if svg.suffix.lower() != ".svg" or svg.exists() or svg.is_symlink() or not svg.parent.is_dir():
            raise ValueError("svg")
    directory = root.resolve() / ("cpu-" + uuid.uuid4().hex)
    result = attach(identity, seconds, gil, svg, directory)
    if result["attach"] == "verified":
        return _publish(directory, result, lang)
    if result["attach"] == "permission_required":
        return _request(directory, result, seconds, gil, svg, lang)
    return result


def _request(
    directory: Path, denied: dict, seconds: int, gil: bool, svg: Path | None, lang: str,
) -> dict:
    """Return a pasteable command. Never execute the command or obtain a sudo ticket."""
    row = target_process(denied["identity"])
    if row["role"] != denied["role"]:
        raise ValueError("identity")
    tool = Path(denied["tool"]).resolve(strict=True)
    cli = Path(__file__).resolve().parents[1] / "diagnose.py"
    repo = cli.parents[4]
    args = record_args(str(tool), row["pid"], seconds, gil)
    graph = svg or directory / "flame.svg"
    data_dir = paths.get_user_workspace_dir().resolve()
    for value in (directory, graph, repo, tool, sys.executable, data_dir):
        if not str(value).isprintable():
            raise ValueError("path")
    directory.mkdir(mode=0o700, parents=True)
    info = {
        "profile_id": directory.name, "identity": row["identity"], "role": row["role"],
        "duration": seconds, "gil_only": gil, "created": time.time(), "data_dir": str(data_dir),
    }
    write_new(directory / "request.json", encode(info))
    # Authenticate before the identity check. Only the profiler runs elevated.
    # Pre-create its output as the ordinary user so a restrictive root umask cannot block analysis.
    quote = shlex.quote
    helper = f'"$jw_py" -B {quote(str(cli.relative_to(repo)))} profile --lang {lang}'
    output = f" --svg {quote(str(graph))}" if svg else ""
    command = (
        f'(cd {quote(str(repo))} && export PYTHONPATH=. JIUWENSWARM_DATA_DIR={quote(str(data_dir))} '
        f'&& jw_py={quote(sys.executable)} '
        f'&& jw_job={quote(str(directory))} && /usr/bin/sudo -v '
        f'&& {helper} --begin "$jw_job" '
        f'&& /usr/bin/sudo -n -- {shlex.join(args)} --output "$jw_job/stacks.part" '
        f'&& {helper} --finish "$jw_job"{output}) '
        f'|| (mkdir {quote(str(directory / "failed"))} && exit 1)'
    )
    return {**info, "attach": "manual_required", "command": command, "svg": str(graph)}


def _verify(directory: Path, starting: bool) -> dict:
    if (os.name != "posix" or os.geteuid() == 0 or not PROFILE_ID.fullmatch(directory.name)
            or directory.is_symlink() or not directory.is_dir() or directory.stat().st_uid != os.geteuid()
            or directory.stat().st_mode & 0o077 or (directory / "failed").exists()):
        raise ValueError("profile_directory")
    info = read_object(directory / "request.json")
    if info["profile_id"] != directory.name or (directory / "profile.json").exists():
        raise ValueError("profile_id")
    if starting and (not 0 <= time.time() - info["created"] <= 900 or (directory / "started.json").exists()):
        raise ValueError("expired")
    if paths.get_user_workspace_dir().resolve() != Path(info.pop("data_dir")):
        raise ValueError("data_dir")
    current = target_process(info["identity"])
    if current["role"] != info["role"]:
        raise ValueError("identity")
    info["counters"] = counters(current)
    return info


def begin(directory: Path) -> dict:
    """Recheck birth after authentication and reserve a single user-owned output file."""
    info = _verify(directory, starting=True)
    with (directory / "stacks.part").open("xb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        proof = os.fstat(stream.fileno())
    start = {"inode": proof.st_ino, "start": time.time(), "counters": info["counters"]}
    write_new(directory / "started.json", encode(start))
    return {"attach": "ready", "identity": info["identity"]}


def finish(directory: Path, svg: Path | None, lang: str) -> dict:
    """Publish the analysis only after a successful exit and a fresh identity check."""
    ended = time.time()
    info = _verify(directory, starting=False)
    started = read_object(directory / "started.json")
    partial = directory / "stacks.part"
    proof = partial.lstat()
    if (not stat.S_ISREG(proof.st_mode) or proof.st_ino != started["inode"] or proof.st_nlink != 1
            or proof.st_uid != os.geteuid() or proof.st_size == 0):
        raise ValueError("profile_output")
    graph = svg or directory / "flame.svg"
    result = cpu_profile(partial, graph)
    result["resources"] = resources(started.get("counters", {}), info.pop("counters"))
    result.update(info, attach="verified", started=started["start"], ended=ended)
    partial.rename(directory / "stacks.raw")
    return _publish(directory, result, lang)


def _publish(directory: Path, result: dict, lang: str) -> dict:
    """The JSON rename commits both the report and the flame graph for waiting readers."""
    result.update(
        profile_id=directory.name, report=str(directory / "profile.md"), report_lang=lang, rate_hz=SAMPLE_RATE,
    )
    if result["role"] == "worker":
        pid = int(result["identity"].split("@")[0])
        try:
            result["worker_progress"] = worker_progress(pid, result["started"], result["ended"])
        except (OSError, ValueError, OverflowError):
            result["worker_progress"] = {"gaps": {"log_unreadable": 1}}
    localize(result, lang)
    write_new(directory / "profile.md", markdown(result, lang) + "\n")
    write_new(directory / "profile.tmp", encode(result))
    (directory / "profile.tmp").rename(directory / "profile.json")
    return result


def resume(root: Path, profile_id: str, wait: float) -> dict:
    """Wait for this specific result without reading partial data or running a command."""
    if not PROFILE_ID.fullmatch(profile_id) or not 0 <= wait <= 600:
        raise ValueError("profile_id")
    directory = run_folder(root, profile_id)
    deadline = time.monotonic() + wait
    while True:
        path = directory / "profile.json"
        if path.exists():
            result = read_object(path)
            if result["profile_id"] != profile_id or result["attach"] != "verified":
                raise ValueError("profile_result")
            return result
        if (directory / "failed").exists():
            return {"profile_id": profile_id, "attach": "manual_failed"}
        if not (directory / "started.json").exists():
            info = read_object(directory / "request.json")
            if info["profile_id"] != profile_id:
                raise ValueError("profile_id")
            if time.time() - info["created"] > 900:
                return {"profile_id": profile_id, "attach": "expired"}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"profile_id": profile_id, "attach": "pending"}
        time.sleep(min(0.5, remaining))

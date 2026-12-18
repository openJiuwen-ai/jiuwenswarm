# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Start the plain local deployment with a temporary, process-scoped probe."""

import argparse
import importlib.util
import os
import shutil
import sys
from pathlib import Path


def environment(directory: Path, seconds: int, locks: bool, heap_interval: int, ipc: bool = False) -> dict[str, str]:
    """Build a child environment, leaving the current Python and project installation intact."""
    if not 1 <= seconds <= 86400 or (heap_interval and not 10 <= heap_interval <= seconds):
        raise ValueError("duration")
    if importlib.util.find_spec("sitecustomize") is not None:
        raise ValueError("sitecustomize")
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    bootstrap = str(Path(__file__).resolve().parent / "bootstrap")
    env = os.environ.copy()
    env.update(
        PYTHONPATH=os.pathsep.join(filter(None, (bootstrap, env.get("PYTHONPATH")))),
        JW_DIAGNOSE_PROBE=str(directory.resolve()), JW_DIAGNOSE_SECONDS=str(seconds),
        JW_DIAGNOSE_LOCKS=str(int(locks)), JW_DIAGNOSE_HEAP=str(heap_interval),
        JW_DIAGNOSE_IPC=str(int(ipc)), PYTHONDONTWRITEBYTECODE="1",
    )
    return env


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=300)
    parser.add_argument("--ipc", action="store_true")
    parser.add_argument("--locks", action="store_true")
    parser.add_argument("--heap-interval", type=int, default=0)
    args = parser.parse_args()
    launcher = shutil.which("jiuwenswarm-start")
    if not launcher:
        parser.error("Activate the target environment first.")
    try:
        env = environment(args.directory, args.seconds, args.locks, args.heap_interval, args.ipc)
    except (OSError, ValueError) as exc:
        parser.error(f"{type(exc).__name__}: check duration, new directory and existing sitecustomize.")
    os.execve(launcher, [launcher], env)


if __name__ == "__main__":
    raise SystemExit(main())

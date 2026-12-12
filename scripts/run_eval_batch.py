"""Run an evaluation batch with private task and binding directories.

Example: python scripts/run_eval_batch.py <new-batch-dir> python my_eval.py
The batch directory is retained for inspection. Choose its parent deliberately:
Code sessions inside a Git checkout include that checkout in the prompt.
"""

from __future__ import annotations

import argparse
import os
import subprocess
from pathlib import Path


def batch_environment(root: Path) -> dict[str, str]:
    """Allocate a fresh batch without changing the parent process environment."""
    root = root.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=False)
    return {
        **os.environ,
        "JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY": "1",
        "JIUWENSWARM_TASKS_DIR": str(root / "tasks"),
        "JIUWENSWARM_TASK_REGISTRY_DIR": str(root / "registry"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch_dir", type=Path)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not args.command:
        parser.error("a batch command is required")
    try:
        env = batch_environment(args.batch_dir)
    except FileExistsError:
        parser.error("choose a new batch directory to avoid reusing existing bindings")
    return subprocess.run(args.command, env=env, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())

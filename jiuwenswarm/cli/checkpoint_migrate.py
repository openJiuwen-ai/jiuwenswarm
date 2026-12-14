# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Inspect, verify or apply a local SQLite-to-JSONL checkpoint migration."""

import argparse
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jiuwenswarm-checkpoint-migrate", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("inspect", "verify", "apply"):
        command = commands.add_parser(name)
        command.add_argument("--source", type=Path, required=True, help="Path to the legacy checkpoint.db")
        command.add_argument("--root", type=Path, required=True, help="Effective JSONL checkpoint root for this scope")
        if name == "apply":
            command.add_argument(
                "--service-stopped", action="store_true", required=True,
                help="Confirm all checkpoint writers for this source and target have stopped.",
            )
    args = parser.parse_args(argv)
    if args.source.name != "checkpoint.db":
        parser.error("--source must name a local persistence checkpoint.db")
    source = args.source.resolve()
    root = args.root.resolve()
    if not source.is_file():
        parser.error(f"legacy SQLite checkpoint does not exist: {source}")

    # Core emits startup logs during import. Keep stdout exclusively for the JSON report.
    with redirect_stdout(sys.stderr):
        from jiuwenswarm.server.runtime.agent_adapter.deep.checkpoint_migration import run_offline_migration

    try:
        report = run_offline_migration(root, source, args.command)
    except (OSError, RuntimeError, ValueError) as exc:
        report = {"mode": args.command, "source": str(source), "root": str(root), "error": str(exc), "sessions": []}
    json.dump(report, sys.stdout, indent=2, ensure_ascii=True)
    failed = "source_error" in report or "error" in report or any(
        item["status"] == "conflict" for item in report["sessions"]
    )
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())

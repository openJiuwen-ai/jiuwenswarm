# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# Adapted from the LH research branch (lh/memory.py, c7a6938): the command
# protocol is unchanged; the command comes from the ``long_horizon.memgraph``
# configuration instead of CLI flags.

"""Planning-time memory recall through a trusted host command.

The command reads one JSON request on stdin
(``{"schema": "long-horizon/memory-query/v1", "requirement", "snapshot_root",
"receipt_sha256"}``) and prints ``{"text": str}``. The receipt file pins the
memory corpus: a changed receipt refuses the recall. Recall is an untrusted
planning hint; any failure degrades to "no memory" and never stops a run.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import shlex
import tempfile
from pathlib import Path
from typing import Any, Mapping

from jiuwenswarm.long_horizon.capacity import capacity_scale, model_content_limit

RECALL_TIMEOUT_SECONDS = 30.0


class CommandMemory:
    """Read-only host command that answers one memory query."""

    def __init__(self, argv: list[str], receipt: Path) -> None:
        if not argv:
            raise ValueError("memory command must be nonempty")
        self.argv, self.receipt = argv, Path(receipt).resolve(strict=True)
        self.receipt_sha256 = hashlib.sha256(self.receipt.read_bytes()).hexdigest()
        self.identity = hashlib.sha256(json.dumps([argv, self.receipt_sha256]).encode()).hexdigest()

    async def __call__(self, snapshot_root: str, task: str) -> str:
        if hashlib.sha256(self.receipt.read_bytes()).hexdigest() != self.receipt_sha256:
            raise ValueError("frozen memory corpus receipt changed")
        process = await asyncio.create_subprocess_exec(
            *self.argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_spool = tempfile.SpooledTemporaryFile(max_size=1024 * 1024)
        stderr_spool = tempfile.SpooledTemporaryFile(max_size=1024 * 1024)

        async def drain(stream: Any, spool: Any) -> None:
            while True:
                chunk = await stream.read(1024 * 1024)
                if not chunk:
                    return
                spool.write(chunk)

        try:
            request = json.dumps({
                "schema": "long-horizon/memory-query/v1",
                "requirement": task,
                "snapshot_root": snapshot_root,
                "receipt_sha256": self.receipt_sha256,
            }).encode()
            process.stdin.write(request)
            await process.stdin.drain()
            process.stdin.close()
            await asyncio.gather(drain(process.stdout, stdout_spool), drain(process.stderr, stderr_spool),
                                 process.wait())
            if process.returncode != 0:
                raise ValueError("memory provider failed")
            stdout_spool.seek(0)
            raw = stdout_spool.read()
            if capacity_scale() == 1 and len(raw) > 64_000:
                raise ValueError("memory provider exceeded its output limit")
            value = json.loads(raw)
            if not isinstance(value, dict) or not isinstance(value.get("text"), str):
                raise ValueError("memory provider must return a JSON object with text")
            return value["text"][:model_content_limit(12_000)]
        finally:
            stdout_spool.close()
            stderr_spool.close()
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=5)
                except TimeoutError:
                    process.kill()
                    await process.wait()


def memory_from_config(settings: Mapping[str, Any]) -> CommandMemory | None:
    """Build the recall command from ``long_horizon.memgraph`` (``None`` when off)."""
    if not settings or settings.get("enabled") is False:
        return None
    command = settings.get("command")
    receipt = settings.get("receipt")
    if isinstance(command, str):
        argv = shlex.split(command)
    elif isinstance(command, list) and all(isinstance(item, str) for item in command):
        argv = list(command)
    else:
        return None
    if not argv or not isinstance(receipt, str) or not receipt.strip():
        return None
    return CommandMemory(argv, Path(receipt).expanduser())


async def recall(memory: CommandMemory | None, snapshot_root: str, task: str, *,
                 remaining_seconds: float | None = None) -> dict[str, str]:
    """LH recall semantics: ``available`` / ``unavailable`` / ``degraded`` / ``disabled``."""
    if memory is None:
        return {"status": "disabled", "text": ""}
    limit = RECALL_TIMEOUT_SECONDS if remaining_seconds is None else min(RECALL_TIMEOUT_SECONDS, remaining_seconds)
    if limit <= 0:
        return {"status": "degraded", "text": "", "reason": "phase_deadline"}
    try:
        async with asyncio.timeout(limit):
            text = await memory(snapshot_root, task)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - recall is an optional hint
        return {"status": "degraded", "text": "", "reason": type(exc).__name__}
    return {"status": "available" if text else "unavailable", "text": text[:model_content_limit(12_000)]}


__all__ = ["CommandMemory", "memory_from_config", "recall"]

# ruff: noqa
"""Fixture: only executor/pool .submit moves the lambda off the loop."""

from __future__ import annotations

from pathlib import Path


async def coalescer_submit(coalescer: object) -> None:
    """An arbitrary .submit receiver does not offload the lambda."""
    coalescer.submit(lambda: Path("x").read_text(encoding="utf-8"))


async def executor_submit(executor: object) -> None:
    """A thread-pool .submit runs the lambda off the event loop."""
    executor.submit(lambda: Path("y").read_text(encoding="utf-8"))

# ruff: noqa
"""Fixture: instance .open() is a blocking open too."""

from __future__ import annotations

from pathlib import Path


async def path_open(path: Path) -> bytes:
    """Call Path.open directly in async context."""
    with path.open("rb") as handle:
        return handle.read()

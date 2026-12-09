# ruff: noqa
"""Fixture: blocking calls directly inside async def (must fail the checker)."""

from __future__ import annotations

import gzip
from pathlib import Path


async def failing_example() -> bytes:
    """Call open, Path.read_text and gzip directly in async context."""
    with open("input.txt", "rb") as handle:
        data = handle.read()
    text = Path("input.txt").read_text(encoding="utf-8")
    compressed = gzip.compress(text.encode("utf-8"))
    return data + compressed

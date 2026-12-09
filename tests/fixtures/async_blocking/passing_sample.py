# ruff: noqa
"""Fixture: the same blocking calls offloaded to a thread (must pass the checker)."""

from __future__ import annotations

import asyncio
import gzip
from pathlib import Path


def _read_and_compress() -> bytes:
    """Read and compress in a plain function, safe for to_thread."""
    text = Path("input.txt").read_text(encoding="utf-8")
    with open("input.txt", "rb") as handle:
        data = handle.read()
    return data + gzip.compress(text.encode("utf-8"))


async def passing_example() -> bytes:
    """Offload the blocking work through to_thread."""
    first = await asyncio.to_thread(_read_and_compress)
    second = await asyncio.to_thread(
        lambda: Path("input.txt").read_text(encoding="utf-8")
    )
    return first + second.encode("utf-8")

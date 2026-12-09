# ruff: noqa
"""Fixture: a chained run_in_executor receiver must keep the offload allowance."""

from __future__ import annotations

import asyncio
from pathlib import Path


async def chain_offload(path: Path) -> str:
    """Run the blocking read on the default executor through a chained receiver."""
    return await asyncio.get_running_loop().run_in_executor(
        None, lambda: path.read_text(encoding="utf-8")
    )

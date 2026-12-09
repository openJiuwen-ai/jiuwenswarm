# ruff: noqa
"""Fixture: one grandfathered call and one new call for the baseline ratchet."""

from __future__ import annotations


async def existing_call() -> str:
    """Grandfathered call; the baseline allows this one."""
    with open("existing.txt", encoding="utf-8") as handle:
        return handle.read()


async def new_call() -> str:
    """New call of the same kind; the baseline must not allow it."""
    with open("new.txt", encoding="utf-8") as handle:
        return handle.read()

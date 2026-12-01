# ruff: noqa
"""Fixture: one grandfathered call and one new call for the baseline ratchet."""

from __future__ import annotations


async def existing_call() -> str:
    with open("existing.txt", encoding="utf-8") as handle:
        return handle.read()


async def new_call() -> str:
    with open("new.txt", encoding="utf-8") as handle:
        return handle.read()

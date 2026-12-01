# ruff: noqa
"""Fixture: local exemptions must carry a reason."""

from __future__ import annotations


async def exempted() -> str:
    with open("x.txt", encoding="utf-8") as handle:  # sync-io-exempt reason=startup-only-fixture
        return handle.read()


async def missing_reason() -> str:
    with open("y.txt", encoding="utf-8") as handle:  # sync-io-exempt
        return handle.read()

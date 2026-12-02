# ruff: noqa
"""Fixture: local exemptions must carry a reason."""

from __future__ import annotations


async def exempted() -> str:
    """Locally exempted call with a reason."""
    with open(
        "x.txt", encoding="utf-8"
    ) as handle:  # sync-io-exempt reason=startup-only-fixture
        return handle.read()


async def missing_reason() -> str:
    """Locally exempted call without a reason; must fail."""
    with open("y.txt", encoding="utf-8") as handle:  # sync-io-exempt
        return handle.read()

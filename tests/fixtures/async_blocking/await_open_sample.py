# ruff: noqa
"""Fixture: an awaited method named open is async, not sync IO."""

from __future__ import annotations


class Ledger:  # pylint: disable=too-few-public-methods
    """A custom async classmethod whose name collides with Path.open."""

    @classmethod
    async def open(cls) -> "Ledger":
        """Return a ledger without touching the filesystem."""
        return cls()


async def awaited_open() -> Ledger:
    """Awaiting the call means it cannot be a sync blocking open."""
    return await Ledger.open()

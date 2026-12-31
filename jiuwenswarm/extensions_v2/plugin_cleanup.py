# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Small cleanup registry for V2 packages that keep process-local state."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

_CLEANUPS: dict[str, Callable[..., Awaitable[None] | None]] = {}


def register_plugin_cleanup(
    package_id: str,
    callback: Callable[..., Awaitable[None] | None],
) -> None:
    if package_id and callable(callback):
        _CLEANUPS[package_id] = callback


async def run_plugin_cleanup(package_id: str, generation: int, reason: str) -> None:
    callback = _CLEANUPS.get(package_id)
    if callback is None:
        return
    result: Any = callback(package_id, generation, reason)
    if hasattr(result, "__await__"):
        await result

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bounded readiness wait shared by the Extensions V2 management boundary.

Management requests can arrive while the assembly is still activating packages,
or while another host releases the shared install scope. Answering "V2 package
manager is unavailable" inside that window made the plugin shelf look broken
until the process restarted, even though the same request succeeded seconds
later (issue #8411).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")

#: How often a waiting request re-probes the assembly.
READINESS_POLL_SECONDS = 0.05


async def wait_for_ready(
    probe: Callable[[], T | None],
    *,
    timeout: float,
    poll: float = READINESS_POLL_SECONDS,
) -> T | None:
    """Return the first non-``None`` ``probe()`` result, waiting at most ``timeout``.

    A ``timeout`` of zero (or less) performs a single probe: a host with no
    bootstrap in flight must answer at once instead of stalling every request.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(timeout, 0.0)
    while True:
        ready = probe()
        if ready is not None:
            return ready
        if timeout <= 0 or loop.time() >= deadline:
            return None
        await asyncio.sleep(poll)

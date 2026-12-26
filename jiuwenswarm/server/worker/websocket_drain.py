# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Stop accepting WebSocket connections without cutting in-flight requests.

`websockets.Server.close()` closes established connections by default, so a
service restart kills every request that is still streaming (Feishu turns,
cron runs) and the client reports "AgentServer WebSocket connection closed".
The helper below closes the listening socket only, waits for the established
connections to finish, and force-closes whatever is left when the deadline
expires.

Both server shapes the repo can start are handled: the asyncio
`websockets.Server` (``close(close_connections=False)``) and the legacy
`websockets.legacy.server.WebSocketServer` used by
`jiuwenswarm/server/agent_ws_server.py`, whose ``close()`` gained the
``close_connections`` argument only in websockets 14 and which wraps an
`asyncio.Server` in ``.server``. Established connections sit in
``connections`` on the former and in ``websockets`` on the latter.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from contextlib import suppress
from typing import Any

logger = logging.getLogger(__name__)

# The repo's existing budget for stopping a websocket front is 3s
# (`app_agentserver._FRONT_STOP_TIMEOUT_SECONDS`), and the whole Worker
# shutdown only has 30s (`worker/service.py SHUTDOWN_TIMEOUT`) which must also
# cover extension shutdown and the session history / metadata flush. Draining
# every established connection is not worth eating that budget.
DEFAULT_DRAIN_TIMEOUT_SECONDS = 5.0

# Upper bound for the final `wait_closed()`, so a client stuck in the closing
# handshake cannot push shutdown to SIGKILL.
_WAIT_CLOSED_TIMEOUT_SECONDS = 5.0

# Upper bound for the batch of force-close coroutines: the per-connection
# close handshake defaults to ~10s, and one stuck client must not serialize the
# rest of teardown.
_FORCE_CLOSE_TIMEOUT_SECONDS = 5.0

_POLL_SECONDS = 0.05
_FORCE_CLOSE_CODE = 1001
_FORCE_CLOSE_REASON = "server shutting down"


def _live_connections(server: Any) -> list[Any]:
    """Return the currently open connections, ignoring test doubles' noise.

    The asyncio `websockets.Server` keeps them in ``connections``; the legacy
    `WebSocketServer` returned by `websockets.legacy.server.serve` keeps them
    in ``websockets`` and has no ``connections`` at all. Read both so the drain
    works whichever shape `agent_ws_server._bind_transport` ended up with.
    """
    live: list[Any] = []
    seen: set[int] = set()
    for attribute in ("connections", "websockets"):
        pool = getattr(server, attribute, None)
        if not isinstance(pool, (set, frozenset, list, tuple)):
            continue
        for connection in pool:
            if id(connection) in seen:
                continue
            seen.add(id(connection))
            live.append(connection)
    return live


def close_for_drain(server: Any) -> bool:
    """Close the listening socket, keeping established connections alive.

    Returns True when the listener is closed but established connections were
    left open, which is the precondition for draining them. False means the
    caller still has to run the server's own ``close()``: a plain ``close()``
    here would stop the connections as well, and the caller's close would then
    run a second time on an already closed server.
    """
    close = getattr(server, "close", None)
    if not callable(close):
        return False
    try:
        close(close_connections=False)
        return True
    except TypeError:
        # websockets < 14 legacy WebSocketServer takes no argument.
        pass
    except Exception as exc:  # noqa: BLE001
        # Never turn a shutdown hook into a shutdown failure; the caller's own
        # close() below still runs.
        logger.warning("[AgentWebSocketServer] close(close_connections=False) failed: %s", exc)
        return False
    inner = getattr(server, "server", None)
    inner_close = getattr(inner, "close", None)
    if callable(inner_close):
        # Closing the wrapped asyncio.Server stops accept() only.
        inner_close()
        return True
    return False


async def drain_server(
    server: Any, *, timeout: float = DEFAULT_DRAIN_TIMEOUT_SECONDS, deadline: float | None = None
) -> int:
    """Wait for established connections to finish, then close the stragglers.

    Returns the number of connections that had to be force-closed.
    """
    if server is None:
        return 0
    loop = asyncio.get_running_loop()
    graceful_deadline = loop.time() + max(float(timeout), 0.0)
    if deadline is None:
        deadline = graceful_deadline + _FORCE_CLOSE_TIMEOUT_SECONDS
    graceful_deadline = min(graceful_deadline, deadline)
    while _live_connections(server) and loop.time() < graceful_deadline:
        await asyncio.sleep(min(_POLL_SECONDS, max(graceful_deadline - loop.time(), 0.0)))
    remaining = _live_connections(server)
    closings: list[asyncio.Future[Any]] = []
    for connection in remaining:
        with suppress(Exception):
            result = connection.close(
                code=_FORCE_CLOSE_CODE, reason=_FORCE_CLOSE_REASON
            )
            # Both shapes have shipped an ``async def`` close (asyncio
            # Connection in websockets 15, legacy protocol in older ones);
            # await only when the call actually returned a coroutine.
            if inspect.isawaitable(result):
                closings.append(asyncio.ensure_future(result))
    if closings:
        try:
            _, still_open = await asyncio.wait(
                closings, timeout=max(0.0, min(_FORCE_CLOSE_TIMEOUT_SECONDS, deadline - loop.time())),
            )
        except BaseException:
            for connection in remaining:
                transport = getattr(connection, "transport", None)
                if transport is not None:
                    transport.abort()
            for task in closings:
                task.cancel()
                task.add_done_callback(_consume_result)
            raise
        if still_open:
            # Legacy close() can suppress cancellation while awaiting its TCP task.
            # Abort actual transports before cancelling, and never join without a budget.
            for connection in remaining:
                transport = getattr(connection, "transport", None)
                if transport is not None:
                    transport.abort()
            for task in still_open:
                task.cancel()
        for task in closings:
            task.add_done_callback(_consume_result)
    if remaining:
        logger.warning(
            "[AgentWebSocketServer] %d WebSocket connection(s) still open after %.1fs "
            "drain; closing them to finish shutdown",
            len(remaining),
            timeout,
        )
    return len(remaining)


def _consume_result(task: asyncio.Future[Any]) -> None:
    """Retrieve a detached shutdown task's terminal exception."""
    if not task.cancelled():
        with suppress(Exception):
            task.exception()


async def wait_closed(server: Any, *, deadline: float | None = None) -> None:
    """Join server closure within the caller's remaining shutdown budget."""
    if server is None:
        return
    waiter = getattr(server, "wait_closed", None)
    if not callable(waiter):
        return
    loop = asyncio.get_running_loop()
    remaining = _WAIT_CLOSED_TIMEOUT_SECONDS
    if deadline is not None:
        remaining = max(0.0, min(remaining, deadline - loop.time()))
    task = asyncio.ensure_future(waiter())
    try:
        done, _ = await asyncio.wait({task}, timeout=remaining)
        if done:
            task.result()
        else:
            task.cancel()
            logger.warning("[AgentWebSocketServer] wait_closed() exceeded shutdown deadline")
    except Exception as exc:
        logger.warning("[AgentWebSocketServer] wait_closed() failed: %s", exc)
    finally:
        if not task.done():
            task.cancel()
        task.add_done_callback(_consume_result)

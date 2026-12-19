# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Fast-pong server protocol shared by every legacy websockets serve site.

Outage OA.05000010 (2026-10-26, enterprise dev-stable line): the default
``WebSocketServerProtocol.pong()`` goes through ``write_frame()`` =
``write_frame_sync()`` + ``await drain()``. While the outbound buffer is
backed up, the read loop parks on pong's drain line, so later pings from the
gateway are never read and the connection gets closed after repeated pong
misses. RFC 6455 5.5.2 only requires answering a ping "as soon as is
practical", and the library itself already writes close frames / broadcasts
without waiting for drain — a synchronous pong follows the same
control-plane / data-plane split.

Both legacy ``serve()`` call sites (AgentServer compatibility adapter and the
Front Gateway listener) inject the same protocol class through
:func:`fast_pong_serve_kwargs` so the two paths cannot drift apart.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

try:  # legacy API still ships with websockets 15.x; fall back to the default
    # protocol when a future version removes it.
    from websockets.frames import OP_PONG
    from websockets.legacy.framing import prepare_ctrl
    from websockets.legacy.server import WebSocketServerProtocol
    from websockets.protocol import State
    from websockets.typing import Data

    class _FastPongServerProtocol(WebSocketServerProtocol):
        """Server protocol whose pong() bypasses drain() and writes synchronously."""

        async def pong(self, data: Data = b"") -> None:
            if self.state is not State.OPEN:
                return
            self.write_frame_sync(True, OP_PONG, prepare_ctrl(data))

except ImportError:  # pragma: no cover
    _FastPongServerProtocol = None  # type: ignore[assignment,misc]
    # The availability fallback must stay observable: once websockets.legacy is
    # removed by a future version, this fix silently degrades to the default
    # protocol (pong waits for drain again) and this warning is the only signal
    # before the regression resurfaces in production.
    logger.warning(
        "websockets.legacy unavailable; fast-pong protocol disabled and the "
        "default pong (drain backpressure) remains active on all serve sites"
    )


def fast_pong_serve_kwargs() -> dict[str, Any]:
    """Serve kwargs enabling the fast-pong protocol on a legacy ``serve()`` call.

    Returns an empty dict when the legacy protocol class is unavailable, so the
    call site can always splat ``**fast_pong_serve_kwargs()``. The legacy
    protocol class is incompatible with the new asyncio serve API; only legacy
    ``serve()`` call sites may use this helper.
    """
    if _FastPongServerProtocol is None:
        return {}
    return {"create_protocol": _FastPongServerProtocol}

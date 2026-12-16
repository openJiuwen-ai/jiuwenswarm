# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Shared single continuation for Todo and delivery. No file selection or sending here."""

from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from copy import copy
from dataclasses import dataclass

from openjiuwen.core.session.stream import OutputSchema

from jiuwenswarm.agents.harness.common.rails.todo_close_gate import TodoCloseGate
from jiuwenswarm.server.runtime.agent_adapter.todo_close_text_hold import (
    TODO_CLOSE_DROP_STREAM_TYPE,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DeliveryReview:
    """Delivery-owned, already verified descriptions of individual outcomes."""

    pending: tuple[str, ...] = ()
    unconfirmed: tuple[str, ...] = ()


async def delivery_query(query, *args):
    if query is None:
        return None
    try:
        result = query(*args)
        return await result if inspect.isawaitable(result) else result
    except Exception:
        logger.warning("Delivery query unavailable", exc_info=True)
        return None


async def review_delivery(query, response):
    review = await delivery_query(query, response)
    if isinstance(review, DeliveryReview):
        return review
    if isinstance(review, (tuple, list)) and all(isinstance(line, str) for line in review):
        return DeliveryReview(tuple(review))
    return DeliveryReview()


class FlashCloseGate(TodoCloseGate):
    """Commit a nudge only after the adapter has discarded a still-held answer."""

    def __init__(self):
        super().__init__("todo")
        self.streaming = False
        self._ticket = None
        self._ack = None

    @property
    def can_replace_text(self):
        return self._hold_pending and not self._undelivered and not self.used

    def consume_drop(self, ticket, armed):
        if ticket != self._ticket or self._ack is None or self._ack.done():
            return False
        self._ack.set_result(armed)
        return armed

    async def _confirm_drop(self, session):
        if not self.streaming:
            # Non-streaming invocations have not exposed the model response.
            await self.finish(session, dropped=True)
            return self._undelivered is None
        self._ticket = uuid.uuid4().hex
        self._ack = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(2):
                for attempt in range(2):
                    try:
                        await session.write_stream(OutputSchema(
                            type=TODO_CLOSE_DROP_STREAM_TYPE, index=0,
                            payload={"result_type": "control", "flash_drop": self._ticket},
                        ))
                        break
                    except Exception:
                        if attempt:
                            raise
                return await self._ack
        except Exception:
            logger.warning("Flash answer drop not confirmed", exc_info=True)
            return False
        finally:
            self._ticket = self._ack = None

    async def commit_nudge(self, session, response, can_nudge):
        if not can_nudge or not self.can_replace_text:
            return False
        candidate = copy(response)
        if not self.attach(candidate, can_nudge=True):
            return False
        # attach builds the call on a copy. Never discard the user's answer on a failed write.
        if not await self._confirm_drop(session):
            self.used = False
            self._undelivered = "release"
            return False
        self._mark_delivered("drop", True)
        response.content = candidate.content
        response.tool_calls = candidate.tool_calls
        return True

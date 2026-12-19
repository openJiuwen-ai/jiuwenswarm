# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Flash task output. The inherited model, tool and control callbacks stay intact."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence

from openjiuwen.core.session.stream import OutputSchema

from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail
from jiuwenswarm.agents.harness.flash.rails.flash_task_plan import UncertainTaskWrite
from jiuwenswarm.common.flash_task_snapshot import encode_task_list

logger = logging.getLogger(__name__)


class FlashStreamEventRail(JiuSwarmStreamEventRail):
    task_write_timeout = 5.0
    task_format = "versioned"
    _active_request: str | None = None

    def bind_request(self, request_id, mode):
        self._stopped = False
        self._active_request = request_id
        self.task_format = mode

    def stop_request(self):
        self._active_request = None
        self._stopped = True

    async def _emit_todo_updated(
        self, session, session_id, *, tool_name="", arguments=None, snapshot=None, require_active=False,
    ) -> None:
        # The producer owns both restore and committed mutations. Do not run the
        # parent's second projection, disk read, or performance accounting.
        return

    async def publish_tasks(
        self, session, frames: Sequence[OutputSchema], *, request_id: str, plan_id: str, revision: int,
    ) -> tuple[int, int | None]:
        """Return confirmed prefix length and first unconfirmed index. Never replay boundaries."""
        for index, frame in enumerate(frames):
            if frame.type == "task.update":
                if index != len(frames) - 1 or not isinstance(frame.payload, dict):
                    raise ValueError("Inconsistent Flash task batch")
                if (not isinstance(frame.payload.get("tasks"), list)
                        or frame.payload.get("todo_meta") != {"plan_id": plan_id, "revision": revision}):
                    raise ValueError("Inconsistent Flash task batch")
            elif frame.type not in ("task.start", "task.complete"):
                raise ValueError("Unexpected Flash task frame")
        written = 0
        mode = self.task_format
        if plan_id == "legacy" and revision == 0 and mode == "versioned":
            mode = "task"
        try:
            async with asyncio.timeout(self.task_write_timeout):
                for frame in frames:
                    if getattr(self, "_stopped", False):
                        return written, written
                    if self._active_request and request_id and self._active_request != request_id:
                        return written, written
                    if frame.type == "task.update" and mode != "versioned":
                        payload = encode_task_list(frame.payload, mode)
                        frame = OutputSchema(type=payload.pop("event_type"), index=0, payload=payload)
                    await session.write_stream(frame)
                    written += 1
        except asyncio.CancelledError as exc:
            exc.written_task_frames = written
            raise
        except Exception as exc:
            logger.warning("Task stream interrupted request=%s plan=%s rev=%s written=%s",
                           request_id, plan_id, revision, written, exc_info=True)
            # A timeout may interrupt the Core queue after put(). Only retry an
            # explicit I/O rejection, never a timed-out or unknown write.
            if isinstance(exc, OSError) and not isinstance(exc, (TimeoutError, ConnectionError)):
                return written, written
            return UncertainTaskWrite(written, written)
        return written, None

    @staticmethod
    def publish_turn_complete(payload: dict) -> dict:
        """The adapter already owns the outgoing stream when the final result is known."""
        return {"event_type": "turn.complete", **payload}

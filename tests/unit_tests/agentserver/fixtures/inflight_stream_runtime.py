# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Deterministic business output behind the production resident Worker."""

import asyncio
import json
import os
from pathlib import Path

import diagnostic_worker

from jiuwenswarm.common.schema.message import ReqMethod


class InflightRuntime(diagnostic_worker.TrafficRuntime):
    async def dispatch_parsed_request(self, ws, request, send_lock):
        root = Path(os.environ["INFLIGHT_TEST_DIR"])
        if request.req_method == ReqMethod.SESSION_GET_METADATA:
            with (root / "inspections.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(request.request_id + "\n")
            return
        with (root / "executions.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"request_id": request.request_id, "pid": os.getpid()}) + "\n")
        for index in range(int(request.params.get("frames") or 40)):
            payload = json.dumps({"request_id": request.request_id, "is_stream": True,
                                  "is_complete": False, "index": index})
            if index == 5 and request.params.get("send_busy"):
                # Exercise real local byte admission once, before any write.
                # The next physical connection receives its ordinary budget.
                budget = ws.holder.conn._send_budget
                limit = budget.limit_bytes
                budget.limit_bytes = 1
                try:
                    await ws.send(payload)
                finally:
                    budget.limit_bytes = limit
            else:
                await ws.send(payload)
            if index in {4, 19}:
                (root / f"at-{index}").touch()
                async with asyncio.timeout(30):
                    while not (root / f"release-{index}").exists():
                        await asyncio.sleep(0.01)
        await ws.send(json.dumps({"request_id": request.request_id, "is_stream": True,
                                  "is_complete": True, "phase": "final"}))
        (root / "finished").touch()


def configure():
    diagnostic_worker.TrafficRuntime = InflightRuntime
    diagnostic_worker.configure("normal")

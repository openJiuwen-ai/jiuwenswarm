"""Adapt browser-forwarded Qwen tool calls to Jiuwen execution and RPC receipts."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import TYPE_CHECKING

from jiuwenswarm.runtime.tool_calls.types import ToolCallAdapter, ToolExecutionContext, ToolInvocation
from ..realtime_tools import QwenOmniToolCall, delegate_matches_input, parse_qwen_omni_tool_call

_SCHEDULING_KEYS = ("independent", "depends_on", "resources")

if TYPE_CHECKING:
    from starlette.websockets import WebSocket
    from ..task_adapter import VideoSearchManager


class QwenRpcToolAdapter:
    @staticmethod
    def normalize(event: Mapping[str, object]) -> QwenOmniToolCall:
        return parse_qwen_omni_tool_call(dict(event))


class QwenRpcToolExecutor:
    def __init__(self, manager: VideoSearchManager, ws: WebSocket, params: dict) -> None:
        self.manager = manager
        self.ws = ws
        self.params = params

    async def start(self, call: QwenOmniToolCall, context: ToolExecutionContext) -> QwenRpcToolExecution:
        return QwenRpcToolExecution(self, call, context)

    async def dispatch(self, call: QwenOmniToolCall, context: ToolExecutionContext) -> dict:
        owner, scope = context.owner_id, context.scope
        params, ws = self.params, self.ws
        if call.name == "jiuwen_queue_manage":
            instruction = str(params.get("question") or call.task).strip()
            result = await self.manager.manage_queue_call(owner, scope, call, instruction)
            return {"tool_result": result, "call_id": call.call_id}
        if call.name in {"jiuwen_delegate", "jiuwen_research"}:
            question = str(params.get("question") or "").strip()
            if question and not delegate_matches_input(question, call.task):
                return {
                    "tool_result": {
                        "state": "rejected", "applied": False, "retryable": True,
                        "code": "TASK_INPUT_MISMATCH",
                        "message": (
                            "No task was created. The proposed task does not match the latest user utterance. "
                            "Read that utterance again and call jiuwen_delegate with the user's actual goal. "
                            "If the utterance is only a short answer, use the preceding conversation for context."
                        ),
                    },
                    "call_id": call.call_id,
                }
            from ..video_search import _frame_media_item, MAX_FRAME_CHARS

            frame = params.get("frame_data_url", "")
            if frame and (
                len(frame) > MAX_FRAME_CHARS or _frame_media_item(frame) is None
            ):
                raise ValueError("Invalid video frame")
            task = await self.manager.start(
                ws,
                question=params.get("question") or call.task,
                query=call.task,
                title=(call.arguments.get("title", "")
                       if delegate_matches_input(question or call.task, call.arguments.get("title", ""))
                       else ""),
                search_session_id=scope,
                frame_data_url=frame,
                tool_call_id=call.call_id,
                tool_name=call.name,
                turn_id=params.get("turn_id", ""),
                scheduling={key: call.arguments[key] for key in _SCHEDULING_KEYS if key in call.arguments},
            )
            return {"search_job": task, "call_id": call.call_id}
        return {
            "tool_result": await self.manager.operate(
                owner, scope, call, ws=ws, user_instruction=params.get("question") or "",
            ),
            "call_id": call.call_id,
        }


class QwenRpcToolExecution:
    def __init__(self, executor: QwenRpcToolExecutor, call: QwenOmniToolCall, context: ToolExecutionContext) -> None:
        self.executor = executor
        self.call = call
        self.context = context
        self.waiter: asyncio.Task | None = None

    async def wait(self) -> dict:
        # Run in the RPC task so a queued operation cannot overtake a control request.
        self.waiter = asyncio.current_task()
        try:
            return await self.executor.dispatch(self.call, self.context)
        finally:
            self.waiter = None

    async def cancel(self, reason: str) -> None:
        # A durable background job belongs to TaskService after its admission receipt.
        if self.waiter is not None:
            self.waiter.cancel()


async def execute_qwen_rpc(
    manager: VideoSearchManager, ws: WebSocket, params: dict, context: ToolExecutionContext,
) -> dict:
    adapter: ToolCallAdapter[QwenOmniToolCall] = QwenRpcToolAdapter()
    call = adapter.normalize(params)
    invocation = ToolInvocation(QwenRpcToolExecutor(manager, ws, params))
    try:
        return await invocation.run(call, context)
    finally:
        await invocation.close()

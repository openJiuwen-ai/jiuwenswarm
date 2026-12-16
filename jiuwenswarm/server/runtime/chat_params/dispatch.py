# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Dispatch custom parameters once before delivering new native Agent input."""

from __future__ import annotations

import asyncio

from openjiuwen.core.events import Event, SessionContext

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.chat_params import (
    ChatParamsError, ChatParamsSnapshot, encode_chat_params,
)
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2.event_types.chat_params import (
    CHAT_PARAMS_EVENT, ChatParamsDenied, ChatParamsInput, ChatParamsResult,
    valid_chat_params_output,
)

CHAT_PARAMS_TIMEOUT_SECONDS = 2.0


def _applicable(request: AgentRequest) -> bool:
    if request.req_method != ReqMethod.CHAT_SEND or not request.session_id:
        return False
    params = request.params if isinstance(request.params, dict) else {}
    metadata = request.metadata if isinstance(request.metadata, dict) else {}
    if params.get("attach_only") or params.get("is_supplement") or params.get("app_role"):
        return False
    if params.get("skip_a2ui") or metadata.get("skip_a2ui"):
        return False
    if str(params.get("mode") or "").lower().startswith("auto_harness"):
        return False
    content = params.get("query")
    if content is None or content == "":
        content = params.get("content")
    if content is None or content == "":
        content = params.get("message")
    if not isinstance(content, str):
        return False
    from jiuwenswarm.runtime.app_role import app_role_instructions
    from jiuwenswarm.server.runtime.agent_adapter.interface import is_external_user_authored_dispatch
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    session_metadata = get_session_metadata(request.session_id, enable_writeback=False)
    if app_role_instructions(session_metadata) is not None:
        return False

    return is_external_user_authored_dispatch(
        params, channel_id=request.channel_id, request_method=request.req_method,
        metadata=request.metadata,
    )


def _get_extension_bus():
    from jiuwenswarm.extensions_v2.assembly import get_extension_bus

    return get_extension_bus()


async def prepare_chat_params(request: AgentRequest) -> None:
    """Bind a final detached snapshot after all post-next policy has completed."""
    if not _applicable(request):
        return
    existing = request.trusted_chat_params
    if isinstance(existing, ChatParamsSnapshot) and existing.matches(request):
        return
    raw = (request.params or {}).get("extension_params", {})
    event_input = ChatParamsInput(params=raw)
    try:
        bus = _get_extension_bus()
    except Exception as exc:  # noqa: BLE001 - assembly failure is not a successful policy result
        raise ChatParamsError("CHAT_PARAMS_UNAVAILABLE") from exc
    if bus is None:
        # Standalone Runtime without an extension host retains its old behavior.
        # A supplied nonempty custom map must never pretend to have run policy.
        if event_input.params:
            raise ChatParamsError("CHAT_PARAMS_UNAVAILABLE")
        result = ChatParamsResult(params={})
    else:
        context = SessionContext(
            session_id=request.session_id,
            # The Adapter has not resolved its runtime directory at this boundary.
            cwd=None,
            metadata={
                "request_id": request.request_id,
                "channel_id": request.channel_id,
                "user_id": request.user_id,
                "req_method": "chat.send",
            },
        )
        deadline = asyncio.timeout(CHAT_PARAMS_TIMEOUT_SECONDS)
        try:
            async with deadline:
                result = await bus.trigger(Event(CHAT_PARAMS_EVENT, event_input), context)
        except TimeoutError as exc:
            raise ChatParamsError("CHAT_PARAMS_TIMEOUT") from exc
        except Exception as exc:  # noqa: BLE001 - no unvalidated result may enter an Agent
            raise ChatParamsError("CHAT_PARAMS_INVALID_RESULT") from exc
        if deadline.expired():
            raise ChatParamsError("CHAT_PARAMS_TIMEOUT")
    task = asyncio.current_task()
    if task is not None and task.cancelling():
        raise asyncio.CancelledError
    if not valid_chat_params_output(result):
        raise ChatParamsError("CHAT_PARAMS_INVALID_RESULT")
    if isinstance(result, ChatParamsDenied):
        raise ChatParamsError("CHAT_PARAMS_DENIED", result.deny.strip())
    request.trusted_chat_params = ChatParamsSnapshot(
        request_id=request.request_id, session_id=request.session_id,
        channel_id=request.channel_id, _encoded=encode_chat_params(result.params),
    )

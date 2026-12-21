# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""ToolRevertAdapter: list a session's revert list, plan, apply or decline a revert.

The session's ``RevertManager`` lives in this process (see ``tool_revert_runtime``).
A person confirms every revert: ``revert.plan`` shows what would be done,
``revert.apply`` runs that plan with the choices the person made. The manager
refuses both while the session's agent is running.

Error codes: ``BAD_REQUEST`` for a malformed request, ``REVERT_UNAVAILABLE`` when
the session has no revert, ``REVERT_REFUSED`` when the manager refuses (its reason
is the message), ``REVERT_FAILED`` when something went wrong.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from pydantic import ValidationError as RequestError

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime import tool_revert_runtime as runtime
from jiuwenswarm.server.runtime.gateway_adapter.base import GatewayAdapter, build_error_response

logger = logging.getLogger(__name__)

_NO_ROUND = "no round has run in this session since the service started; send a message first"
# Swarm hands the agent the user's text wrapped in a JSON envelope; the list shows the text.
_ENVELOPE_CONTENT = re.compile(r'"content":\s*"((?:[^"\\]|\\.)*)')


def _shown_query(query: str) -> str:
    match = _ENVELOPE_CONTENT.search(query) if '{"source"' in query else None
    if match is None:
        return query
    try:
        return json.loads(f'"{match.group(1)}"')
    except ValueError:  # Cut in the middle of an escape by the record's length limit.
        return match.group(1)


def _op_ids(value: Any) -> list[int]:
    if not isinstance(value, list):
        return []
    return [int(item) for item in value if isinstance(item, (int, str)) and str(item).strip().isdigit()]


class ToolRevertAdapter(GatewayAdapter):
    """Revert requests of the web chat page."""

    methods = frozenset({
        ReqMethod.REVERT_ROUNDS.value,
        ReqMethod.REVERT_PLAN.value,
        ReqMethod.REVERT_APPLY.value,
        ReqMethod.REVERT_DECLINE.value,
    })

    async def handle(self, request: AgentRequest) -> AgentResponse:
        params = request.params if isinstance(request.params, dict) else {}
        session_id = str(params.get("session_id") or request.session_id or "").strip()
        if not session_id:
            return build_error_response(request, "session_id is required", code="BAD_REQUEST")
        if not runtime.tool_revert_enabled():
            return self._ok(request, {"enabled": False})
        entry = runtime.get_session(session_id)
        method = request.req_method.value if isinstance(request.req_method, ReqMethod) else str(request.req_method)
        if method != ReqMethod.REVERT_ROUNDS.value:  # The list explains these itself.
            if entry is None:
                return build_error_response(request, _NO_ROUND, code="REVERT_UNAVAILABLE")
            if entry.manager is None or entry.unavailable or entry.deleting:
                reason = "the session is being deleted" if entry.deleting else entry.unavailable
                return build_error_response(request, reason, code="REVERT_UNAVAILABLE")
        try:
            if method == ReqMethod.REVERT_ROUNDS.value:
                return await self._rounds(request, entry)
            if method == ReqMethod.REVERT_PLAN.value:
                plan = await entry.manager.plan_revert(entry.records_id(), _op_ids(params.get("op_ids")))
                return self._ok(request, {"plan": runtime.model_view(plan)})
            if method == ReqMethod.REVERT_APPLY.value:
                from openjiuwen.harness.revert import RevertApproval

                fields = {key: value for key, value in params.items() if key != "session_id"}
                approval = RevertApproval.model_validate(fields)
                try:
                    result = await entry.manager.apply_revert(approval)
                finally:  # It holds the directory while it runs, as a round does.
                    runtime.release_workspace(entry)
                return self._ok(request, {"result": runtime.model_view(result)})
            if method == ReqMethod.REVERT_DECLINE.value:
                plan = await entry.manager.decline_revert(str(params.get("plan_id") or ""))
                return self._ok(request, {"plan": runtime.model_view(plan)})
            return build_error_response(request, f"unsupported method: {method}", code="BAD_REQUEST")
        except RequestError as exc:
            return build_error_response(request, str(exc), code="BAD_REQUEST")
        except Exception as exc:  # noqa: BLE001 - every outcome goes back to the page
            from openjiuwen.core.common.exception.errors import ValidationError as Refusal

            if isinstance(exc, Refusal):  # The manager's refusals carry their reason.
                logger.warning("[tool_revert] %s refused for session %s: %s", method, session_id, exc)
                return build_error_response(request, str(exc), code="REVERT_REFUSED")
            logger.exception("[tool_revert] %s failed for session %s", method, session_id)
            return build_error_response(request, str(exc), code="REVERT_FAILED")

    @staticmethod
    def _ok(request: AgentRequest, payload: dict[str, Any]) -> AgentResponse:
        return AgentResponse(
            request_id=request.request_id, channel_id=request.channel_id, ok=True,
            payload=payload, metadata=request.metadata,
        )

    async def _rounds(self, request: AgentRequest, entry: runtime.SessionRevert | None) -> AgentResponse:
        payload: dict[str, Any] = {"enabled": True, "available": False, "reason": "", "root": "", "rounds": []}
        if entry is None:
            payload["reason"] = _NO_ROUND
            return self._ok(request, payload)
        reason = "the session is being deleted" if entry.deleting else entry.unavailable
        payload.update(root=str(entry.root), reason=reason, available=entry.manager is not None and not reason)
        if entry.busy_reason and not (entry.deleting or entry.permanent_reason or entry.attach_error):
            payload["reason_code"] = "WORKSPACE_ALREADY_RECORDING"
        if entry.manager is not None:
            rounds = await entry.manager.list_rounds(entry.records_id())
            payload["rounds"] = [{**runtime.model_view(view), "query": _shown_query(view.query)} for view in rounds]
        return self._ok(request, payload)

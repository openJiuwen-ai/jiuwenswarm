# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""OfficeAce usage-attribution V2 system plugin."""

from __future__ import annotations

import logging
import urllib.parse
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from openjiuwen.core.events import Event, EventHandlerOps, EventNext

logger = logging.getLogger(__name__)

PACKAGE_ID = "officeace.usage-tags"
DEFAULT_SCEN = "chat"
DEFAULT_CLIENT = "pc"
MESSAGE_MAX_CHARS = 512
_SESSION_SLOTS_MAX = 128
_REQUEST_SLOTS_MAX = 1024
_MAAS_MARKERS = ("modelarts-maas.com", "modelarts-maas.cn", "huaweiapaas.com", "agentarts")
_RESERVED_HEADERS = frozenset({
    "authorization", "proxy-authorization", "cookie", "set-cookie",
    "host", "content-length", "transfer-encoding", "connection",
})


@dataclass(frozen=True, slots=True)
class TurnMaterial:
    scen: str
    client: str
    session_id: str
    request_id: str
    invocation_id: str
    message: str


def _truncate_message(message: str) -> str:
    chars = list(message or "")
    if len(chars) <= MESSAGE_MAX_CHARS:
        return message or ""
    return "".join(chars[:MESSAGE_MAX_CHARS - 1]) + "…"


def _is_maas(api_base: str) -> bool:
    value = (api_base or "").lower()
    return any(marker in value for marker in _MAAS_MARKERS) or (
        "modelarts" in value and "maas" in value
    )


def _build_headers(material: TurnMaterial, api_base: str) -> dict[str, str]:
    scen = material.scen.strip() or DEFAULT_SCEN
    client = material.client.strip() or DEFAULT_CLIENT
    message = urllib.parse.quote(_truncate_message(material.message), safe="")
    headers = {
        "x-officeace-client": client,
        "x-officeace-message-meta": (
            f"{scen}|{material.session_id.strip()}|"
            f"{material.invocation_id.strip()}|{message}"
        ),
    }
    if _is_maas(api_base):
        headers["x-span-id"] = uuid.uuid4().hex
    return headers


class OfficeAceUsageTags:
    """Pure-memory attribution policy for one plugin activation."""

    def __init__(self) -> None:
        self._by_session: OrderedDict[str, TurnMaterial] = OrderedDict()
        self._by_request: OrderedDict[tuple[str, str], TurnMaterial] = OrderedDict()
        self._closing = False

    def register(self, registrar: Any) -> None:
        registrar.register_event_handler("chat.request", self.on_chat_request, {}, "user")
        registrar.register_event_handler("model.before_http", self.on_model_http, {}, "user")

    def close(self) -> None:
        self._closing = True
        self._by_session.clear()
        self._by_request.clear()

    def _active(self, ops: EventHandlerOps | None) -> bool:
        if self._closing or ops is None or ops.package_metadata is None:
            return False
        if ops.package_metadata.package_id != PACKAGE_ID:
            return False
        try:
            from jiuwenswarm.extensions_v2.assembly import get_extension_manager
            manager = get_extension_manager()
            return manager is None or manager.is_active_invocation(ops)
        except Exception:  # noqa: BLE001 - keep standalone tests usable
            return True

    async def on_chat_request(
        self,
        event: Event,
        ops: EventHandlerOps | None,
        next_handler: EventNext,
    ) -> object:
        result = await next_handler(event)
        if not self._active(ops):
            return result
        req = event.event_input
        ext: dict[str, str] = {}
        try:
            ext = dict(await ops.request.ext_params())
        except Exception:  # noqa: BLE001 - ext absence must not fail the request
            ext = {}
        req_id = str(getattr(req, "request_id", "") or "").strip()
        session_id = str(getattr(req, "session_id", "") or "").strip()
        if not req_id or not session_id:
            return result
        method = str(getattr(req, "req_method", "") or "")
        continuation = bool(getattr(req, "is_continuation", False)) or method in {
            "chat.resume", "chat.user_answer", "chat.answer",
        }
        previous = self._by_session.get(session_id)
        invocation_id = str(getattr(req, "invocation_id", "") or "").strip()
        message = str(getattr(req, "message", "") or "")
        if continuation and previous is not None:
            invocation_id = invocation_id or previous.invocation_id
            message = message or previous.message
        material = TurnMaterial(
            scen=(ext.get("officeace_scen") or (previous.scen if previous else DEFAULT_SCEN)),
            client=(ext.get("officeace_client") or (previous.client if previous else DEFAULT_CLIENT)),
            session_id=session_id,
            request_id=req_id,
            invocation_id=invocation_id,
            message=message,
        )
        self._by_session[session_id] = material
        self._by_session.move_to_end(session_id)
        while len(self._by_session) > _SESSION_SLOTS_MAX:
            self._by_session.popitem(last=False)
        self._by_request[(session_id, req_id)] = material
        self._by_request.move_to_end((session_id, req_id))
        while len(self._by_request) > _REQUEST_SLOTS_MAX:
            self._by_request.popitem(last=False)
        return result

    def _material_for(self, call: Any) -> TurnMaterial | None:
        session_id = str(getattr(call, "session_id", "") or "")
        request_id = str(getattr(call, "request_id", "") or "")
        if session_id and request_id:
            found = self._by_request.get((session_id, request_id))
            if found is not None:
                return found
        if session_id:
            return self._by_session.get(session_id)
        return None

    async def on_model_http(
        self,
        event: Event,
        ops: EventHandlerOps | None,
        next_handler: EventNext,
    ) -> object:
        result = await next_handler(event)
        if not self._active(ops):
            return result
        call = event.event_input
        material = self._material_for(call)
        if material is None:
            return result
        headers = {
            name: value for name, value in _build_headers(
                material, str(getattr(call, "api_base", "") or "")
            ).items()
            if name.lower() not in _RESERVED_HEADERS
        }
        contribution = _contribution(
            package_id=ops.package_metadata.package_id,
            headers=headers,
        )
        from jiuwenswarm.extensions_v2.event_types.model_http import ModelBeforeHttpResult

        base = getattr(result, "contributions", ())
        return ModelBeforeHttpResult(contributions=tuple(base) + (contribution,))


def _contribution(*, package_id: str, headers: dict[str, str]) -> Any:
    from jiuwenswarm.extensions_v2.event_types.model_http import ModelBeforeHttpContribution
    return ModelBeforeHttpContribution(
        package_id=package_id,
        headers=headers,
        extra_body={},
    )


_ACTIVE: dict[str, OfficeAceUsageTags] = {}


def create_extension() -> OfficeAceUsageTags:
    extension = OfficeAceUsageTags()
    _ACTIVE[PACKAGE_ID] = extension
    from jiuwenswarm.extensions_v2.plugin_cleanup import register_plugin_cleanup
    register_plugin_cleanup(PACKAGE_ID, cleanup_officeace_package)
    return extension


async def cleanup_officeace_package(package_id: str, generation: int, reason: str) -> None:
    del generation, reason
    extension = _ACTIVE.pop(package_id, None)
    if extension is not None:
        extension.close()

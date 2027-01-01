# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""WebUIDispatchAdapter: turn a ``webui.dispatch`` request into a ui.* event."""

from __future__ import annotations

import base64
from urllib.parse import parse_qs, urlparse
import logging
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from e2a.constants import E2A_AUTH_SESSION_PARAM_KEY

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.common.webui_resources import encode_resource_route
from jiuwenswarm.extensions_v2.webui.artifact_preview import (
    ArtifactPreviewError,
    DEFAULT_PREVIEW_TIMEOUT_SECONDS,
)
from jiuwenswarm.extensions_v2.webui.constants import (
    CODE_CHANNEL_UNSUPPORTED,
    CODE_CONNECTION_REQUIRED,
    CODE_NO_CONTRIBUTION,
    CODE_SCHEMA_ERROR,
    CODE_SESSION_MISMATCH,
    CODE_WEBUI_DISABLED,
    DEFAULT_CHANNEL_ID,
    UPSTREAM_EVENTS,
    WebUIEvent,
    SlotScope,
    slot_spec,
)
from jiuwenswarm.extensions_v2.webui.models import RenderTarget, UiActionInput
from jiuwenswarm.extensions_v2.webui.schema import apply_slot_scope
from jiuwenswarm.server.runtime.gateway_adapter.base import GatewayAdapter, build_error_response

logger = logging.getLogger(__name__)


class WebUIDispatchAdapter(GatewayAdapter):
    """The only upstream entry for browser ui.* events."""

    methods: frozenset[str] = frozenset({
        ReqMethod.WEBUI_DISPATCH.value,
        ReqMethod.WEBUI_CONNECTION_CLOSED.value,
        ReqMethod.WEBUI_SETTINGS_CATALOG.value,
        ReqMethod.WEBUI_RESOURCE_READ.value,
    })

    async def handle(self, request: AgentRequest) -> AgentResponse:
        from jiuwenswarm.extensions_v2.assembly import get_webui_runtime

        runtime = get_webui_runtime()
        if runtime is None:
            return build_error_response(request, "WebUI extension is not installed", code=CODE_WEBUI_DISABLED)

        metadata = request.metadata if isinstance(request.metadata, Mapping) else {}
        if request.req_method == ReqMethod.WEBUI_RESOURCE_READ:
            params = request.params
            if request.channel_id != DEFAULT_CHANNEL_ID or not isinstance(params, dict):
                return build_error_response(request, "Invalid WebUI resource request", code=CODE_SCHEMA_ERROR)
            if set(params) != {"resource_id", "path", "connection_id"}:
                return build_error_response(request, "Invalid WebUI resource request", code=CODE_SCHEMA_ERROR)
            if any(not isinstance(value, str) for value in params.values()):
                return build_error_response(request, "Invalid WebUI resource request", code=CODE_SCHEMA_ERROR)
            route = encode_resource_route(request.user_id or "", request.session_id or "", params["connection_id"])
            try:
                data, media_type = await runtime.resources.read(params["resource_id"], params["path"], route=route)
            except (ValueError, FileNotFoundError):
                return build_error_response(request, "WebUI resource not found", code="NOT_FOUND")
            return AgentResponse(
                request_id=request.request_id, channel_id=request.channel_id, ok=True,
                payload={"data": base64.b64encode(data).decode("ascii"), "media_type": media_type},
            )

        trusted_connection = str(metadata.get("ws_id") or "").strip()
        if request.req_method == ReqMethod.WEBUI_SETTINGS_CATALOG:
            if request.channel_id != DEFAULT_CHANNEL_ID or not trusted_connection:
                return build_error_response(request, "web connection required", code=CODE_CONNECTION_REQUIRED)
            if request.params:
                return build_error_response(request, "settings catalog accepts no parameters", code=CODE_SCHEMA_ERROR)
            return AgentResponse(request_id=request.request_id, channel_id=request.channel_id, ok=True,
                                 payload=runtime.catalog().current().settings_payload(), metadata=request.metadata)
        if request.req_method == ReqMethod.WEBUI_CONNECTION_CLOSED:
            if request.channel_id != DEFAULT_CHANNEL_ID:
                return build_error_response(request, "web connection required", code=CODE_CHANNEL_UNSUPPORTED)
            if not trusted_connection:
                return build_error_response(request, "connection_id is required", code=CODE_CONNECTION_REQUIRED)
            await runtime.drop_connection(trusted_connection)
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"status": "closed"},
            )

        params = dict(request.params) if isinstance(request.params, dict) else {}
        # Consume Gateway-injected auth_session immediately so it never enters payloads, responses, or logs.
        raw_auth_session = params.pop(E2A_AUTH_SESSION_PARAM_KEY, "")
        auth_session = raw_auth_session.strip() if isinstance(raw_auth_session, str) else ""
        event_name = params.get("event")
        if event_name == WebUIEvent.ARTIFACT_PREVIEWERS_LIST.value:
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=runtime.catalog().current().artifact_previewers_payload(),
                metadata=request.metadata,
            )
        if event_name == WebUIEvent.ARTIFACT_PREVIEW_CLOSE.value:
            return self._handle_artifact_preview_close(request, runtime, params)
        if event_name == WebUIEvent.ARTIFACT_PREVIEW_OPEN.value:
            return await self._handle_artifact_preview_open(request, runtime, params, trusted_connection)
        if not isinstance(event_name, str) or event_name not in UPSTREAM_EVENTS:
            return build_error_response(request, f"unsupported webui event: {event_name}", code=CODE_SCHEMA_ERROR)

        raw_target = params.get("target")
        payload = params.get("payload", {})
        if not isinstance(raw_target, dict) or not isinstance(payload, dict):
            return build_error_response(request, "target and payload must be objects", code=CODE_SCHEMA_ERROR)
        if any(not isinstance(value, str) for value in raw_target.values()):
            return build_error_response(request, "target fields must be strings", code=CODE_SCHEMA_ERROR)
        if set(raw_target) - {"session_id", "slot_id", "package_id", "instance_key", "scope"}:
            return build_error_response(request, "unknown target fields", code=CODE_SCHEMA_ERROR)

        slot_id = raw_target.get("slot_id", "")
        spec = slot_spec(slot_id)
        if spec is None:
            return build_error_response(request, f"slot not allowed: {slot_id}", code=CODE_SCHEMA_ERROR)
        declared_scope = raw_target.get("scope", "").strip()
        if declared_scope and not spec.accepts_scope(declared_scope):
            return build_error_response(request, "target.scope does not match the slot", code=CODE_SCHEMA_ERROR)
        resolved_scope = declared_scope or spec.scope.value
        if resolved_scope == SlotScope.APPLICATION.value:
            channel_id = str(request.channel_id or "").strip()
            if channel_id and channel_id != DEFAULT_CHANNEL_ID:
                return build_error_response(
                    request,
                    "application slots are delivered only on the web channel",
                    code=CODE_CHANNEL_UNSUPPORTED,
                )
            target = RenderTarget(
                session_id="",
                slot_id=slot_id,
                package_id=raw_target.get("package_id", ""),
                instance_key=raw_target.get("instance_key", ""),
                scope=declared_scope,
            )
            target, report = apply_slot_scope(target, trusted_connection)
        else:
            raw_session_id = params.get("session_id", request.session_id or "")
            if not isinstance(raw_session_id, str):
                return build_error_response(request, "target fields must be strings", code=CODE_SCHEMA_ERROR)
            session_id = raw_session_id or (request.session_id or "")
            if request.session_id and session_id != request.session_id:
                return build_error_response(request, "session_id mismatch", code=CODE_SESSION_MISMATCH)
            if "session_id" in raw_target and raw_target["session_id"] != session_id:
                return build_error_response(request, "session_id mismatch", code=CODE_SESSION_MISMATCH)
            target = RenderTarget(
                session_id=session_id,
                slot_id=slot_id,
                package_id=raw_target.get("package_id", ""),
                instance_key=raw_target.get("instance_key", ""),
                scope=declared_scope,
            )
            target, report = apply_slot_scope(target)
        if not report.ok:
            return build_error_response(request, report.message, code=report.code or CODE_SCHEMA_ERROR)

        if event_name == "ui.ready":
            runtime.remember_ready_client(trusted_connection, target.session_id)
        catalog = runtime.catalog().current()
        if not catalog.allows_target(target.slot_id, target.package_id, instance_key=target.instance_key,
                                     scope=target.resolved_scope):
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "event": event_name,
                    "accepted": False,
                    "status": "no_contribution",
                    "code": CODE_NO_CONTRIBUTION,
                },
                metadata=request.metadata,
            )

        action = UiActionInput(
            event_type=event_name,
            target=target,
            payload=payload,
        )
        dispatch_kwargs: dict[str, Any] = {
            "user_id": request.user_id,
            "channel_id": request.channel_id or "",
        }
        if trusted_connection:
            dispatch_kwargs["connection_id"] = trusted_connection
        if auth_session:
            dispatch_kwargs["auth_session"] = auth_session
        if event_name == "ui.ready" and not target.package_id and spec.capacity == "list":
            contributions = []
            for item in catalog.items:
                if item.type != "web.slot.contribution" or item.slot != target.slot_id:
                    continue
                if item.settings.get("kind", "item") != "item":
                    continue
                if item.settings and item.settings["scope"] != target.resolved_scope:
                    continue
                contributions.append(item)
            contributions.sort(key=lambda item: (item.order, item.package_id, item.id))
            package_ids = dict.fromkeys(item.package_id for item in contributions)
            logger.debug("[WebUI] list ready: slot=%s packages=%s", target.slot_id, tuple(package_ids))
            if len(package_ids) == 1:
                action = replace(action, target=replace(target, package_id=next(iter(package_ids))))
            elif package_ids:
                results: list[dict[str, Any]] = []
                for package_id in package_ids:
                    scoped = replace(action, target=replace(target, package_id=package_id))
                    try:
                        output = await runtime.dispatch(scoped, **dispatch_kwargs)
                        receipt = {"package_id": package_id, "accepted": bool(output and output.accepted),
                                   "status": output.status if output else "no_handler"}
                        if output is not None and output.code:
                            receipt["code"] = output.code
                    except Exception:  # noqa: BLE001 - isolate each declared package's initialization
                        logger.exception("[WebUI] list ready failed: target=%s", scoped.target.key)
                        receipt = {"package_id": package_id, "accepted": False,
                                   "status": "error", "code": "INTERNAL_ERROR"}
                    results.append(receipt)
                accepted = all(result["accepted"] for result in results)
                status = "ready" if accepted else "rejected"
                if not accepted and any(result["accepted"] for result in results):
                    status = "partial"
                return AgentResponse(
                    request_id=request.request_id, channel_id=request.channel_id, ok=True,
                    payload={"event": event_name, "accepted": accepted, "status": status, "results": results},
                    metadata=request.metadata,
                )
        try:
            output = await runtime.dispatch(action, **dispatch_kwargs)
        except Exception as exc:  # noqa: BLE001 - map event-chain failures to a response
            logger.exception("[WebUI] upstream event failed: event=%s target=%s", event_name, target.key)
            return build_error_response(request, str(exc), code="INTERNAL_ERROR")

        result: dict[str, Any] = {
            "event": event_name,
            "accepted": bool(output.accepted) if output is not None else False,
            "status": output.status if output is not None else "no_handler",
        }
        if output is not None and output.code:
            result["code"] = output.code
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=result,
            metadata=request.metadata,
        )


    @staticmethod
    def _extract_download_token(artifact: dict[str, Any]) -> str | None:
        token = artifact.get("download_token")
        if isinstance(token, str) and token.strip():
            return token.strip()
        download_url = artifact.get("download_url")
        if isinstance(download_url, str) and download_url.strip():
            query = parse_qs(urlparse(download_url.strip()).query)
            values = query.get("token")
            if values and values[0].strip():
                return values[0].strip()
        return None

    def _handle_artifact_preview_close(
        self,
        request: AgentRequest,
        runtime: Any,
        params: dict[str, Any],
    ) -> AgentResponse:
        payload = params.get("payload") if isinstance(params.get("payload"), dict) else {}
        ref_id = str(payload.get("ref_id") or "").strip()
        session_id = str(params.get("session_id") or request.session_id or "").strip()
        if request.session_id and session_id and session_id != request.session_id:
            return build_error_response(request, "session_id mismatch", code=CODE_SESSION_MISMATCH)
        revoked = (
            runtime.artifact_previews.revoke_reference(
                ref_id,
                user_id=request.user_id or "",
                session_id=session_id or None,
            )
            if ref_id
            else False
        )
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={
                "event": WebUIEvent.ARTIFACT_PREVIEW_CLOSE.value,
                "accepted": True,
                "status": "revoked" if revoked else "noop",
                "revoked": revoked,
            },
            metadata=request.metadata,
        )

    async def _handle_artifact_preview_open(
        self,
        request: AgentRequest,
        runtime: Any,
        params: dict[str, Any],
        trusted_connection: str,
    ) -> AgentResponse:
        raw_target = params.get("target")
        payload = params.get("payload")
        if not isinstance(raw_target, dict) or not isinstance(payload, dict):
            return build_error_response(request, "target and payload must be objects", code=CODE_SCHEMA_ERROR)
        raw_session_id = params.get("session_id", request.session_id or "")
        if not isinstance(raw_session_id, str):
            return build_error_response(request, "session_id must be a string", code=CODE_SCHEMA_ERROR)
        session_id = raw_session_id.strip() or str(request.session_id or "").strip()
        if request.session_id and session_id != request.session_id:
            return build_error_response(request, "session_id mismatch", code=CODE_SESSION_MISMATCH)
        if any(not isinstance(value, str) for value in raw_target.values()):
            return build_error_response(request, "target fields must be strings", code=CODE_SCHEMA_ERROR)
        if set(raw_target) - {"session_id", "slot_id", "package_id", "instance_key", "scope"}:
            return build_error_response(request, "unknown target fields", code=CODE_SCHEMA_ERROR)
        if "session_id" in raw_target and raw_target["session_id"].strip() != session_id:
            return build_error_response(request, "session_id mismatch", code=CODE_SESSION_MISMATCH)
        slot_id = raw_target.get("slot_id", "").strip()
        package_id = raw_target.get("package_id", "").strip()
        instance_key = raw_target.get("instance_key", "").strip()
        handler_id = str(payload.get("handler_id") or "").strip()
        artifact = payload.get("artifact")
        if not session_id or not slot_id or not package_id or not handler_id or not isinstance(artifact, dict):
            return build_error_response(request, "missing artifact preview target or payload fields", code=CODE_SCHEMA_ERROR)
        spec = slot_spec(slot_id)
        if spec is None or spec.scope is not SlotScope.SESSION:
            return build_error_response(request, f"slot not allowed: {slot_id}", code=CODE_SCHEMA_ERROR)
        target = RenderTarget(
            session_id=session_id,
            slot_id=slot_id,
            package_id=package_id,
            instance_key=instance_key or handler_id,
        )
        target, report = apply_slot_scope(target)
        if not report.ok:
            return build_error_response(request, report.message, code=report.code or CODE_SCHEMA_ERROR)

        # Same contribution gate as the generic dispatch path, plus the previewer
        # declaration itself: only an active web.artifact.previewer whose target_slot
        # is the requested slot (and whose target_panel is the requested instance,
        # when one is named) may receive a file reference.
        catalog = runtime.catalog().current()
        declared = next(
            (
                item
                for item in catalog.artifact_previewers()
                if item.package_id == target.package_id and item.handler_id == handler_id
            ),
            None,
        )
        if (
            not catalog.allows_target(target.slot_id, target.package_id, scope=target.resolved_scope)
            or declared is None
            or declared.target_slot != target.slot_id
            or (instance_key and declared.target_panel and instance_key != declared.target_panel)
        ):
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "event": WebUIEvent.ARTIFACT_PREVIEW_OPEN.value,
                    "accepted": False,
                    "status": "no_contribution",
                    "code": CODE_NO_CONTRIBUTION,
                },
                metadata=request.metadata,
            )
        raw_timeout = payload.get("timeout_seconds", DEFAULT_PREVIEW_TIMEOUT_SECONDS)
        timeout_seconds = float(raw_timeout) if isinstance(raw_timeout, (int, float)) and not isinstance(raw_timeout, bool) else DEFAULT_PREVIEW_TIMEOUT_SECONDS
        try:
            output, file_ref = await runtime.open_artifact_preview(
                target=target,
                handler_id=handler_id,
                user_id=request.user_id or "",
                channel_id=request.channel_id or DEFAULT_CHANNEL_ID,
                connection_id=trusted_connection,
                display_name=str(artifact.get("name") or ""),
                mime_type=str(artifact.get("mime_type") or ""),
                download_token=self._extract_download_token(artifact),
                relative_path=str(artifact.get("path") or "") or None,
                timeout_seconds=timeout_seconds,
            )
        except ArtifactPreviewError as exc:
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "event": WebUIEvent.ARTIFACT_PREVIEW_OPEN.value,
                    "accepted": False,
                    "status": exc.status,
                    "code": exc.code,
                    "message": exc.message,
                },
                metadata=request.metadata,
            )
        receipt_payload: dict[str, Any] = {
            "event": WebUIEvent.ARTIFACT_PREVIEW_OPEN.value,
            "accepted": output.accepted,
            "status": output.status,
        }
        if output.code:
            receipt_payload["code"] = output.code
        if output.accepted:
            receipt_payload["file_ref"] = file_ref.to_public_payload()
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=receipt_payload,
            metadata=request.metadata,
        )

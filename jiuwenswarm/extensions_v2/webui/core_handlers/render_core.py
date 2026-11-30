# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``ui.render`` CORE handler: validate, assign revision and deliver one frame."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace

from openjiuwen.core.events import Event, EventHandler, EventHandlerOps, EventNext

from jiuwenswarm.extensions_v2.webui.call_context import current_connection
from jiuwenswarm.extensions_v2.webui.constants import CODE_SCHEMA_ERROR, SlotScope, slot_spec
from jiuwenswarm.extensions_v2.webui.models import (
    ClearFrame,
    RenderFrame,
    RenderMode,
    RenderStatus,
    RenderTarget,
    UiRenderInput,
    UiRenderOutput,
    normalized_open_when,
)
from jiuwenswarm.extensions_v2.webui.registry import ActiveRenderRegistry, RenderInstance, log_eviction
from jiuwenswarm.extensions_v2.webui.schema import apply_slot_scope, frame_payload_bytes, validate_request
from jiuwenswarm.extensions_v2.webui.transport import RenderTransport

logger = logging.getLogger(__name__)


def build_render_core_handler(
    transport: RenderTransport,
    registry: ActiveRenderRegistry,
    *,
    on_delivered: Callable[[UiRenderInput, EventHandlerOps | None], Awaitable[None]] | None = None,
    on_dropped: Callable[[RenderTarget], None] | None = None,
    reuse_frame: Callable[[RenderFrame, RenderInstance, EventHandlerOps | None], Awaitable[bool]] | None = None,
) -> EventHandler:
    """Build the single CORE handler for ui.render."""

    async def ui_render_core(
        event: Event,
        ops: EventHandlerOps | None,
        next_handler: EventNext,
    ) -> UiRenderOutput:
        del next_handler
        request = event.event_input
        if not isinstance(request, UiRenderInput):
            raise TypeError("ui.render requires UiRenderInput")

        trusted = _trusted_connection(ops)
        connection = current_connection()
        spec = slot_spec(request.target.slot_id)
        application = spec is not None and request.target.resolved_scope == SlotScope.APPLICATION.value
        if application and connection is not None and connection.closed:
            return UiRenderOutput(status=RenderStatus.DELIVERY_FAILED)
        bound, report = apply_slot_scope(request.target, trusted)
        if not report.ok:
            await transport.send_error(
                _error_target(bound, trusted),
                report.code or CODE_SCHEMA_ERROR,
                report.message,
            )
            return UiRenderOutput(status=RenderStatus.REJECTED)
        request = replace(request, target=bound)

        report = validate_request(request)
        if not report.ok:
            await transport.send_error(request.target, report.code or CODE_SCHEMA_ERROR, report.message)
            return UiRenderOutput(status=RenderStatus.REJECTED)

        max_instances = spec.max_instances if spec is not None else None
        claim_context = (
            registry.claim(request.target)
            if max_instances is None
            else registry.claim(
                request.target,
                max_instances=max_instances,
                create=request.mode is RenderMode.REPLACE,
            )
        )
        async with claim_context as claim:
            if claim.rejected:
                # Do not send an error frame: a rejected new instance has no
                # browser-side slot yet, and the plugin already sees REJECTED.
                logger.warning("[WebUI] slot instance limit reached: %s", request.target.key)
                return UiRenderOutput(status=RenderStatus.REJECTED)
            if application and connection is not None and connection.closed:
                if claim.created:
                    registry.drop_instance(request.target)
                return UiRenderOutput(status=RenderStatus.DELIVERY_FAILED)
            previous = replace(claim.instance)
            preview = RenderFrame(
                target=claim.instance.target,
                revision=claim.instance.revision + 1,
                mode=request.mode,
                root=request.root,
                visible_when=request.visible_when,
                open_when=normalized_open_when(request),
            )
            report = frame_payload_bytes(preview)
            if not report.ok:
                if claim.created:
                    registry.drop_instance(claim.instance.target)
                await transport.send_error(
                    request.target,
                    report.code or CODE_SCHEMA_ERROR,
                    report.message,
                    revision=preview.revision,
                )
                return UiRenderOutput(status=RenderStatus.REJECTED)

            if reuse_frame is not None and previous.root is not None and request.mode is RenderMode.REPLACE:
                if await reuse_frame(preview, claim.instance, ops):
                    return UiRenderOutput(status=RenderStatus.DELIVERED, revision=previous.revision)

            registered = registry.get(request.target) is claim.instance
            frame = registry.commit(claim.instance, request)
            delivered = False
            try:
                if request.mode is RenderMode.CLEAR:
                    delivered = await transport.send_clear(
                        ClearFrame(target=request.target, revision=frame.revision, reason="requested")
                    )
                else:
                    delivered = await transport.send_frame(frame)
            finally:
                if not delivered and (not registered or registry.get(request.target) is claim.instance):
                    registry.restore(claim.instance, previous)
                    if claim.created:
                        registry.drop_instance(request.target)

            if not delivered:
                logger.warning("[WebUI] frame delivery failed: %s", request.target.key)
                return UiRenderOutput(
                    status=RenderStatus.DELIVERY_FAILED,
                    revision=previous.revision,
                )

            if request.mode is RenderMode.CLEAR:
                registry.drop_instance(request.target)
                _notify_dropped(on_dropped, request.target)
            elif on_delivered is not None:
                try:
                    await on_delivered(request, ops)
                except Exception:  # noqa: BLE001 - bookkeeping must not turn a delivered frame into failure
                    logger.exception("[WebUI] could not commit state dependencies: %s", request.target.key)

            for evicted in claim.evicted:
                async with registry.evict(evicted) as current:
                    evicted_frame = clear_frame(evicted, reason="evicted")
                    if current and await transport.send_clear(evicted_frame):
                        registry.drop_instance(evicted.target, retired_revision=evicted_frame.revision)
                        _notify_dropped(on_dropped, evicted.target)
                        log_eviction(evicted)

        return UiRenderOutput(status=RenderStatus.DELIVERED, revision=frame.revision)

    return ui_render_core


def _notify_dropped(callback: Callable[[RenderTarget], None] | None, target: RenderTarget) -> None:
    if callback is None:
        return
    try:
        callback(target)
    except Exception:  # noqa: BLE001 - cleanup bookkeeping must not fail a delivered clear
        logger.exception("[WebUI] could not drop state dependencies: %s", target.key)


def _error_target(target: RenderTarget, trusted_connection_id: str) -> RenderTarget:
    """Route rejected targets according to the slot's scope."""

    spec = slot_spec(target.slot_id)
    scope = target.resolved_scope
    if spec is not None and not spec.accepts_scope(scope):
        scope = spec.scope.value
    if spec is not None and scope == SlotScope.SESSION.value:
        return replace(target, scope=SlotScope.SESSION.value, connection_id="")
    if spec is not None and scope == SlotScope.APPLICATION.value and trusted_connection_id:
        return replace(
            target,
            scope=SlotScope.APPLICATION.value,
            session_id="",
            connection_id=trusted_connection_id,
        )
    return target


def _trusted_connection(ops: EventHandlerOps | None) -> str:
    """Read connection facts without inventing a chat session."""

    connection = current_connection()
    if connection is not None:
        return connection.connection_id
    context = getattr(ops, "session_context", None) if ops is not None else None
    metadata = getattr(context, "metadata", None) if context is not None else None
    if not isinstance(metadata, Mapping):
        return ""
    return str(metadata.get("ws_id") or "").strip()


def clear_frame(instance: RenderInstance, *, reason: str = "") -> ClearFrame:
    """Build a clear frame so the browser removes this instance."""

    return ClearFrame(target=instance.target, revision=instance.revision + 1, reason=reason)

"""Render one status line when a conversation input becomes ready."""

from __future__ import annotations

from openjiuwen.core.events import Event, EventHandlerOps, EventNext, HandlerLevel
from openjiuwen.core.extension import ExtensionRegistrar

from jiuwenswarm.enterprise.config.preferred_language import configured_preferred_language
from jiuwenswarm.extensions_v2.webui.constants import CODE_DELIVERY_FAILED, WebUIEvent
from jiuwenswarm.extensions_v2.webui.models import (
    RenderNode,
    RenderStatus,
    RenderTarget,
    UiActionInput,
    UiActionOutput,
    UiRenderInput,
    UiRenderOutput,
)

# Keep the slot in sync with ui.items in manifest.json. Reuse the instance key
# for updates so a remount replaces the same view within each conversation.
SLOT_ID = "conversation.input.above"
INSTANCE_KEY = "ready-panel.message"
READY_TEXT = {"zh": "插件已就绪", "en": "Plugin ready"}


class ReadyPanel:
    """Register handlers for one activation of this plugin."""

    def register(self, registrar: ExtensionRegistrar) -> None:
        """Subscribe only to the slot this plugin contributes to."""
        # For a background-only plugin, replace this registration and handler
        # with a business event. Keep the factory and registration entry point.
        registrar.register_event_handler(
            WebUIEvent.READY.value,
            self.on_ready,
            {"target.slot_id": SLOT_ID},
            HandlerLevel.USER,
        )

    async def on_ready(
        self,
        event: Event,
        ops: EventHandlerOps | None,
        next_handler: EventNext,
    ) -> UiActionOutput:
        """Render after the host accepts the event and propagate delivery failures."""
        if not isinstance(event.event_input, UiActionInput):
            raise TypeError("ui.ready requires UiActionInput")

        # Preserve the host's handling and any rejection from the chain.
        receipt = await next_handler(event)
        if not isinstance(receipt, UiActionOutput):
            raise TypeError("ui.ready must return UiActionOutput")
        if not receipt.accepted:
            return receipt
        if ops is None or ops.package_metadata is None or ops.session_context is None:
            return UiActionOutput(accepted=False, status="context_unavailable")
        # List slots can dispatch a separate ready event for each contributor.
        if event.event_input.target.package_id not in ("", ops.package_metadata.package_id):
            return receipt

        # The host supplies the trusted package and session identities.
        target = RenderTarget(
            session_id=ops.session_context.session_id,
            slot_id=SLOT_ID,
            package_id=ops.package_metadata.package_id,
            instance_key=INSTANCE_KEY,
        )
        # Replace the status line here. For live data, render the latest value
        # on ready and update this same target when the business event fires.
        text = READY_TEXT[configured_preferred_language()]
        root = RenderNode("Text", {"value": text})
        result = await ops.ui.render(UiRenderInput(target=target, root=root))
        if not isinstance(result, UiRenderOutput) or result.status is not RenderStatus.DELIVERED:
            return UiActionOutput(accepted=False, status="render_failed", code=CODE_DELIVERY_FAILED)
        return receipt


def create_extension() -> ReadyPanel:
    """Return a fresh object each time the host activates this extension."""
    return ReadyPanel()

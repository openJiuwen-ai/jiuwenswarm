"""Sidebar entry and feedback dialog built from the host WebUI components.

The dialog is a ``Modal`` hosted in the application-scope sidebar footer slot,
so it opens without an open conversation. The plugin re-renders it after every
interaction: first a type choice, then a form whose values arrive in a single
event when the user submits.

When the platform reports a failed conversation turn
(``session.turn_failed``), a 「提交反馈」 entry is placed in the action slot
of that turn's error message. Nothing is opened without the user asking. The
entry opens the same problem form as the sidebar does, with the description
already filled in from the error; the user only submits. Once submitted the
entry reads 「已反馈」.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from openjiuwen.core.events import Event, EventHandlerOps, EventNext, HandlerLevel
from openjiuwen.core.extension import ExtensionRegistrar

from jiuwenswarm.common import paths
from jiuwenswarm.extensions_v2.webui.constants import CODE_DELIVERY_FAILED, SlotScope, WebUIEvent
from jiuwenswarm.extensions_v2.webui.models import (
    RenderNode,
    RenderStatus,
    RenderTarget,
    UiActionInput,
    UiActionOutput,
    UiRenderInput,
    UiRenderOutput,
)

from . import submitter, turn_errors
from .texts import (
    ATTACH_LOGS_LABEL,
    ATTACH_LOGS_NOTE,
    BACK,
    BUG_CONTENT_LABEL,
    BUG_CONTENT_PLACEHOLDER,
    BUG_DESC,
    BUG_NAME,
    CHOICE_INTRO,
    CLOSE,
    CONTACT_INVALID,
    CONTACT_LABEL,
    CONTACT_NOTE,
    CONTENT_REQUIRED,
    CONTENT_TOO_LONG,
    ENTRY,
    FEATURE_CONTENT_LABEL,
    FEATURE_CONTENT_PLACEHOLDER,
    FEATURE_DESC,
    FEATURE_NAME,
    FEATURE_TITLE_LABEL,
    FEATURE_TITLE_REQUIRED,
    FORM_BUG_TITLE,
    FORM_FEATURE_TITLE,
    REPORTED,
    REPORT_ENTRY,
    SUBMIT,
    SUCCESS_NOTE,
    SUCCESS_TITLE,
    TITLE,
    TURN_FAILED_NOTE,
    error_text,
)

logger = logging.getLogger(__name__)

SLOT_ID = "application.sidebar.footer"
# Host slot inside the error message of a failed turn; its instance key is the
# turn's request id.
TURN_SLOT_ID = "message.error.actions"
INSTANCE_KEY = "feedback.main"
FORM_NAME = "feedback"
# Large log uploads (up to 60MB) can take minutes on a slow link.
SUBMIT_TIMEOUT_SECONDS = 300.0
# Entries nobody used are kept in memory only, bounded by this count.
MAX_PENDING_FAILURES = 200
# A dialog nobody touched for this long is forgotten, together with what was
# typed into it. The host gives no notice when a browser connection goes away,
# so this is how the form of a connection that left is dropped.
STATE_IDLE_SECONDS = 30 * 60

STEP_CHOICE = "choice"
STEP_FEATURE = "feature"
STEP_BUG = "bug"
STEP_DONE = "done"

MIN_CONTENT_CHARS = 10
MAX_CONTENT_CHARS = 2000
MAX_FEATURE_NAME_CHARS = 100
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

ACTION_OPEN = "open"
ACTION_PICK_FEATURE = "pick.feature"
ACTION_PICK_BUG = "pick.bug"
ACTION_REPORT_ISSUE = "report.issue"
ACTION_BACK = "back"
ACTION_SUBMIT = "submit"
ACTION_CLOSE = "close"



@dataclass
class ViewState:
    """Dialog state of one browser connection."""

    open: bool = False
    step: str = STEP_CHOICE
    values: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    retry_after: int = 0
    busy: bool = False
    # The failed turn the form was opened from, while the dialog is in use.
    failure: turn_errors.TurnFailure | None = None
    # Bumped whenever the dialog starts over. A submission in flight writes its
    # outcome to the state only while this is still the generation it started in.
    generation: int = 0
    # When the connection last used the dialog, on the clock of ``DialogStates``.
    used_at: float = 0.0


class DialogStates:
    """The dialog state of each browser connection, forgetful of idle connections."""

    def __init__(self, *, idle_seconds: float = STATE_IDLE_SECONDS, clock=time.monotonic) -> None:
        self._idle_seconds = idle_seconds
        self._clock = clock
        self._states: dict[str, ViewState] = {}

    def get(self, key: str) -> ViewState:
        """Return the state of a connection, dropping the ones left idle before."""

        now = self._clock()
        for idle in [name for name, state in self._states.items() if now - state.used_at > self._idle_seconds]:
            del self._states[idle]
        state = self._states.get(key)
        if state is None:
            state = self._states[key] = ViewState()
        state.used_at = now
        return state

    def __len__(self) -> int:
        return len(self._states)


def _close_dialog(state: ViewState) -> None:
    """Close the dialog and forget what was typed into it.

    A closed form keeps no description and no contact address. A submission
    still on its way belongs to the dialog that sent it.
    """

    state.open = False
    state.values, state.failure = {}, None
    state.generation, state.busy = state.generation + 1, False


def _fresh_values() -> dict[str, Any]:
    """Initial values of a form: empty, the contact address is never filled in for the user."""

    return {}


def _click(action: str) -> dict[str, dict[str, Any]]:
    return {"ui.click": {"id": action}}


def _button(text: dict[str, str], action: str, **props: Any) -> RenderNode:
    return RenderNode("Button", {"value": text, **props}, events=_click(action))


def _box(children: tuple[RenderNode, ...], **props: Any) -> RenderNode:
    return RenderNode("Box", {"direction": "column", "gap": "md", **props}, children=children)


def _form_item(
    name: str,
    text: dict[str, str],
    control: RenderNode,
    *,
    rules: list[dict[str, Any]] | None = None,
    extra: dict[str, str] | None = None,
) -> RenderNode:
    props: dict[str, Any] = {"name": name, "label": text}
    if rules:
        props["rules"] = rules
    if extra is not None:
        props["extra"] = extra
    return RenderNode("Form.Item", props, children=(control,))


def _content_item(label_text: dict[str, str], placeholder: dict[str, str]) -> RenderNode:
    control = RenderNode(
        "TextArea",
        {"rows": 6, "maxLength": MAX_CONTENT_CHARS, "showCount": True, "placeholder": placeholder},
    )
    return _form_item(
        "description",
        label_text,
        control,
        rules=[
            {"required": True, "whitespace": True, "message": CONTENT_REQUIRED},
            {"min": MIN_CONTENT_CHARS, "message": CONTENT_REQUIRED},
            {"max": MAX_CONTENT_CHARS, "message": CONTENT_TOO_LONG},
        ],
    )


def _contact_item() -> RenderNode:
    control = RenderNode("Input", {"type": "email", "maxLength": 256})
    return _form_item(
        "contact",
        CONTACT_LABEL,
        control,
        rules=[{"type": "email", "message": CONTACT_INVALID}],
        extra=CONTACT_NOTE,
    )


def _form(state: ViewState) -> RenderNode:
    items: list[RenderNode] = []
    if state.step == STEP_FEATURE:
        items.append(
            _form_item(
                "feature_name",
                FEATURE_TITLE_LABEL,
                RenderNode("Input", {"maxLength": MAX_FEATURE_NAME_CHARS}),
                rules=[{"required": True, "whitespace": True, "message": FEATURE_TITLE_REQUIRED}],
            )
        )
        items.append(_content_item(FEATURE_CONTENT_LABEL, FEATURE_CONTENT_PLACEHOLDER))
    else:
        items.append(_content_item(BUG_CONTENT_LABEL, BUG_CONTENT_PLACEHOLDER))
        items.append(
            _form_item(
                "attach_logs",
                ATTACH_LOGS_LABEL,
                RenderNode("Switch", {"defaultChecked": True}),
                extra=ATTACH_LOGS_NOTE,
            )
        )
    items.append(_contact_item())
    # A re-render re-initializes the form, so submitted values are echoed back
    # as initial values: a failed submission never clears what the user typed.
    initial = {
        item.props["name"]: state.values[item.props["name"]]
        for item in items
        if isinstance(state.values.get(item.props["name"]), (str, bool))
    }
    return RenderNode("Form", {"name": FORM_NAME, "initialValues": initial}, children=tuple(items))


def _body(state: ViewState) -> RenderNode:
    if state.step == STEP_DONE:
        return _box(
            (
                RenderNode("Text", {"value": SUCCESS_TITLE, "strong": True}),
                RenderNode("Text", {"value": SUCCESS_NOTE, "type": "secondary"}),
                RenderNode(
                    "Box",
                    {"justify": "end", "gap": "sm"},
                    children=(_button(CLOSE, ACTION_CLOSE, type="primary"),),
                ),
            )
        )
    if state.step == STEP_CHOICE:
        return _box(
            (
                RenderNode("Text", {"value": CHOICE_INTRO, "type": "secondary"}),
                _box(
                    (
                        _button(FEATURE_NAME, ACTION_PICK_FEATURE, block=True, size="large"),
                        RenderNode("Text", {"value": FEATURE_DESC, "type": "secondary"}),
                    ),
                    gap="sm",
                ),
                _box(
                    (
                        _button(BUG_NAME, ACTION_PICK_BUG, block=True, size="large"),
                        RenderNode("Text", {"value": BUG_DESC, "type": "secondary"}),
                    ),
                    gap="sm",
                ),
            )
        )
    children: list[RenderNode] = [_form(state)]
    if state.error is not None:
        children.append(
            RenderNode("Text", {"value": error_text(state.error, state.retry_after), "type": "danger"})
        )
    children.append(
        RenderNode(
            "Box",
            {"direction": "row", "justify": "end", "gap": "sm"},
            children=(
                _button(BACK, ACTION_BACK),
                RenderNode(
                    "Button",
                    {
                        "value": SUBMIT,
                        "type": "primary",
                        "htmlType": "submit",
                        "form": FORM_NAME,
                        "loading": state.busy,
                    },
                    events=_click(ACTION_SUBMIT),
                ),
            ),
        )
    )
    return _box(tuple(children))


def build_tree(state: ViewState) -> RenderNode:
    """Return the whole slot content: the sidebar entry and the dialog."""

    title = FORM_FEATURE_TITLE if state.step == STEP_FEATURE else FORM_BUG_TITLE if state.step == STEP_BUG else TITLE
    entry = build_entry()
    modal = RenderNode(
        "Modal",
        {"open": state.open, "title": title, "width": 560, "mask": {"closable": False}, "footer": None},
        children=(_body(state),),
        events={"ui.cancel": {"id": ACTION_CLOSE}},
    )
    return RenderNode("Box", {"direction": "column", "gap": "sm"}, children=(entry, modal))


def build_entry() -> RenderNode:
    """The sidebar entry, laid out like the items of the icon rail around it.

    The rail is 72px wide, 56px on narrow screens, and cuts off what does not
    fit. A button with the text next to its icon does not fit in English, so the
    icon sits above a short label, as the rail's own items are laid out. The
    icon button is named for assistive technology by ``aria-label``.
    """

    icon = RenderNode(
        "Button",
        {"icon": "message-square", "type": "text", "size": "small", "aria-label": ENTRY},
        events=_click(ACTION_OPEN),
    )
    label = RenderNode("Text", {"value": ENTRY, "type": "secondary", "size": "small", "ellipsis": True})
    return RenderNode("Box", {"direction": "column", "align": "center", "gap": "none"}, children=(icon, label))


def build_turn_entry() -> RenderNode:
    """The 「提交反馈」 entry placed inside the error message of a failed turn."""

    return _turn_block((_button(REPORT_ENTRY, ACTION_REPORT_ISSUE, type="link"),))


def build_turn_reported() -> RenderNode:
    """The same place after the report was sent."""

    return _turn_block((RenderNode("Button", {"value": REPORTED, "type": "link", "disabled": True}),))


def _turn_block(children: tuple[RenderNode, ...]) -> RenderNode:
    """A note and the entry of a failed turn, drawn without a frame of their own.

    The web client places them inside the error bar of the turn, which has a
    border and a surface already.
    """

    return RenderNode(
        "Box",
        {"direction": "row", "gap": "sm", "align": "center"},
        children=(RenderNode("Text", {"value": TURN_FAILED_NOTE, "type": "secondary"}), *children),
    )


def _wants_logs(value: object) -> bool:
    """Whether the user agreed to upload application logs.

    The form's switch reports a boolean. Logs carry data from this machine, so
    they are uploaded only when the agreement is explicit: a missing value or
    one of an unexpected type means the logs stay out.
    """

    return value is True


def _validate(step: str, values: dict[str, Any]) -> str | None:
    """Return an error code when the submitted values are not acceptable."""

    content = str(values.get("description") or "").strip()
    if len(content) < MIN_CONTENT_CHARS:
        return "description_too_short"
    if len(content) > MAX_CONTENT_CHARS:
        return "description_too_long"
    if step == STEP_FEATURE:
        name = str(values.get("feature_name") or "").strip()
        if not name:
            return "feature_name_required"
        if len(name) > MAX_FEATURE_NAME_CHARS:
            return "feature_name_too_long"
    contact = str(values.get("contact") or "").strip()
    if contact and not _EMAIL.match(contact):
        return "contact_invalid"
    return None


def _action(event: Event) -> UiActionInput:
    request = event.event_input
    if not isinstance(request, UiActionInput):
        raise TypeError("feedback handles UiActionInput only")
    return request


def _continued(receipt: Any, event: str) -> UiActionOutput:
    if not isinstance(receipt, UiActionOutput):
        raise TypeError(f"{event} must return UiActionOutput")
    return receipt


def _owns(request: UiActionInput, ops: EventHandlerOps) -> bool:
    """Whether an event of a shared slot was addressed to this package."""

    package_id = ops.package_metadata.package_id if ops.package_metadata is not None else None
    # A ready notification may leave the package id empty; the host only sends
    # it to packages which declared the slot.
    return not request.target.package_id or request.target.package_id == package_id


def _connection_of(request: UiActionInput, ops: EventHandlerOps) -> str:
    """The browser connection an event came from.

    A session-scoped target carries no connection; the host hands it over in
    the session context instead.
    """

    context = ops.session_context
    metadata = getattr(context, "metadata", None) if context is not None else None
    ws_id = str(metadata.get("ws_id") or "").strip() if isinstance(metadata, Mapping) else ""
    return request.target.connection_id or ws_id


class FeedbackExtension:
    """One activation registers USER handlers on the existing WebUI events."""

    def __init__(self) -> None:
        # Keyed by slot and browser connection; a reload starts with fresh state.
        self._states = DialogStates()
        # The failed turns whose entry has not been used yet, by request id.
        self._pending: dict[str, turn_errors.TurnFailure] = {}

    def register(self, registrar: ExtensionRegistrar) -> None:
        entry = {"target.slot_id": SLOT_ID}
        turn = {"target.slot_id": TURN_SLOT_ID}
        registrar.register_event_handler(WebUIEvent.READY.value, self.on_ready, entry, HandlerLevel.USER)
        registrar.register_event_handler(WebUIEvent.CLICK.value, self.on_click, entry, HandlerLevel.USER)
        registrar.register_event_handler(WebUIEvent.CANCEL.value, self.on_cancel, entry, HandlerLevel.USER)
        registrar.register_event_handler(WebUIEvent.READY.value, self.on_turn_ready, turn, HandlerLevel.USER)
        registrar.register_event_handler(WebUIEvent.CLICK.value, self.on_turn_click, turn, HandlerLevel.USER)
        self._register_failure_event(registrar)

    async def on_ready(
        self,
        event: Event,
        ops: EventHandlerOps | None,
        next_handler: EventNext,
    ) -> UiActionOutput:
        request = _action(event)
        receipt = _continued(await next_handler(event), "ui.ready")
        if not receipt.accepted:
            return receipt
        if ops is None or ops.package_metadata is None or not _owns(request, ops):
            return receipt
        # A replayed ready (after install or reload) keeps an already open dialog.
        state = self._states.get(_state_key(request.target))
        return await self._show(ops, request.target, state, receipt)

    async def on_click(
        self,
        event: Event,
        ops: EventHandlerOps | None,
        next_handler: EventNext,
    ) -> UiActionOutput:
        request = _action(event)
        receipt = _continued(await next_handler(event), "ui.click")
        if not receipt.accepted:
            return receipt
        if ops is None or ops.package_metadata is None or not _owns(request, ops):
            return receipt
        state = self._states.get(_state_key(request.target))
        if state.busy:
            return receipt
        action = request.payload.get("action_id")
        resets = {
            ACTION_OPEN: (True, STEP_CHOICE),
            ACTION_PICK_FEATURE: (True, STEP_FEATURE),
            ACTION_PICK_BUG: (True, STEP_BUG),
            ACTION_BACK: (True, STEP_CHOICE),
        }
        if action in resets:
            state.open, state.step = resets[action]
            # Forms and the choice step both start empty.
            state.values = _fresh_values() if action in (ACTION_PICK_FEATURE, ACTION_PICK_BUG) else {}
            state.error, state.retry_after = None, 0
            # Started from the sidebar, the form reports no particular failed turn.
            state.failure = None
            state.generation += 1
        elif action == ACTION_CLOSE:
            _close_dialog(state)
        elif action == ACTION_SUBMIT and state.open:
            await self._submit(ops, request, state)
            return receipt
        else:
            return receipt
        return await self._show(ops, request.target, state, receipt)

    async def on_cancel(
        self,
        event: Event,
        ops: EventHandlerOps | None,
        next_handler: EventNext,
    ) -> UiActionOutput:
        request = _action(event)
        receipt = _continued(await next_handler(event), "ui.cancel")
        if not receipt.accepted:
            return receipt
        if ops is None or ops.package_metadata is None or not _owns(request, ops):
            return receipt
        state = self._states.get(_state_key(request.target))
        _close_dialog(state)
        return await self._show(ops, request.target, state, receipt)

    # --- failures reported by the platform ---------------------------------

    def _register_failure_event(self, registrar: ExtensionRegistrar) -> None:
        # ``session.turn_failed`` is published by hosts which ship its event
        # module. A host rejects handlers for event types it has not registered
        # and fails the whole activation, so subscribe only when it is provided.
        if not _host_provides_turn_failed():
            logger.info("[user-feedback] host provides no %s event", turn_errors.TURN_FAILED_EVENT)
            return
        registrar.register_event_handler(
            turn_errors.TURN_FAILED_EVENT, self.on_turn_failed, {}, HandlerLevel.USER
        )

    async def on_turn_failed(
        self,
        event: Event,
        ops: EventHandlerOps | None,
        next_handler: EventNext,
    ) -> Any:
        # Observe only: the platform keeps its own result, and prompting must
        # never turn a reported failure into a handler error.
        receipt = await next_handler(event)
        try:
            await self._offer_failure(ops, event.event_input)
        except Exception:  # noqa: BLE001 - prompting must not break the failure path
            logger.exception("[user-feedback] could not offer the failure prompt")
        return receipt

    async def _offer_failure(self, ops: EventHandlerOps | None, payload: Any) -> None:
        if ops is None or ops.package_metadata is None:
            return
        context = ops.session_context
        session_id = getattr(context, "session_id", "") if context is not None else ""
        failure = turn_errors.parse_turn_failure(payload, session_id=str(session_id or ""))
        # Without a request id there is no error message instance to place the entry in.
        if failure is None or not failure.request_id or turn_errors.is_ignored(failure):
            return
        if self._seen().is_handled(turn_errors.failure_key(failure)):
            return
        self._pending[failure.request_id] = failure
        while len(self._pending) > MAX_PENDING_FAILURES:
            self._pending.pop(next(iter(self._pending)))
        await self._render_turn(ops, failure.session_id, failure.request_id, build_turn_entry())

    async def on_turn_ready(
        self,
        event: Event,
        ops: EventHandlerOps | None,
        next_handler: EventNext,
    ) -> UiActionOutput:
        request = _action(event)
        receipt = _continued(await next_handler(event), "ui.ready")
        if not receipt.accepted:
            return receipt
        if ops is None or ops.package_metadata is None or not _owns(request, ops):
            return receipt
        # The place of a failed turn may be shown after the failure was
        # reported, or again on a later visit: show what belongs there.
        request_id = request.target.instance_key
        session_id = str(request.target.session_id or "")
        pending = self._pending.get(request_id)
        try:
            if pending is not None and pending.session_id == session_id:
                await self._render_turn(ops, session_id, request_id, build_turn_entry())
            elif self._seen().is_reported(turn_errors.request_key(request_id)):
                await self._render_turn(ops, session_id, request_id, build_turn_reported())
        except Exception:  # noqa: BLE001 - a failed render must not break the slot
            logger.exception("[user-feedback] could not render the failure entry")
        return receipt

    async def on_turn_click(
        self,
        event: Event,
        ops: EventHandlerOps | None,
        next_handler: EventNext,
    ) -> UiActionOutput:
        request = _action(event)
        receipt = _continued(await next_handler(event), "ui.click")
        if not receipt.accepted:
            return receipt
        if ops is None or ops.package_metadata is None or not _owns(request, ops):
            return receipt
        if request.payload.get("action_id") != ACTION_REPORT_ISSUE:
            return receipt
        failure = self._pending.get(request.target.instance_key)
        if failure is None or failure.session_id != str(request.target.session_id or ""):
            return receipt
        try:
            await self._open_bug_form(ops, _connection_of(request, ops), failure)
        except Exception:  # noqa: BLE001 - the entry stays so it can be used again
            logger.exception("[user-feedback] could not open the problem form")
        return receipt

    async def _open_bug_form(self, ops: EventHandlerOps, connection_id: str, failure: turn_errors.TurnFailure) -> None:
        """Open the problem form on the connection which used the entry.

        It is the form the sidebar opens for a problem report, with the error
        already written into the description; the user only submits.
        """

        state = self._states.get(f"{SLOT_ID}|{connection_id}")
        values = _fresh_values()
        values["description"] = turn_errors.prefill_description(failure)
        values["attach_logs"] = True
        state.open, state.step, state.values = True, STEP_BUG, values
        state.failure, state.error, state.retry_after = failure, None, 0
        # A submission still on its way belongs to the dialog that sent it.
        state.generation, state.busy = state.generation + 1, False
        await self._show(ops, RenderTarget("", SLOT_ID, connection_id=connection_id), state, None)

    @staticmethod
    def _turn_target(ops: EventHandlerOps, session_id: str, request_id: str) -> RenderTarget:
        return RenderTarget(
            session_id=session_id,
            slot_id=TURN_SLOT_ID,
            package_id=ops.package_metadata.package_id,
            instance_key=request_id,
            scope=SlotScope.SESSION.value,
        )

    async def _render_turn(
        self, ops: EventHandlerOps, session_id: str, request_id: str, root: RenderNode,
    ) -> None:
        # When the place is not shown the host leaves the frame unapplied; it
        # is rendered again when the slot of that turn becomes ready.
        await ops.ui.render(UiRenderInput(target=self._turn_target(ops, session_id, request_id), root=root))

    @staticmethod
    def _seen() -> turn_errors.SeenFailures:
        return turn_errors.SeenFailures(paths.get_user_workspace_dir() / turn_errors.SEEN_ERRORS_FILE)

    # --- the dialog ---------------------------------------------------------

    async def _submit(self, ops: EventHandlerOps, request: UiActionInput, state: ViewState) -> None:
        values = dict(request.payload.get("data") or {})
        state.values, state.retry_after = values, 0
        problem = _validate(state.step, values)
        state.error = problem
        if problem is not None:
            await self._show(ops, request.target, state, None)
            return
        state.busy = True
        generation, failure = state.generation, state.failure
        try:
            await self._show(ops, request.target, state, None)
            result = await self._send(state, values)
        finally:
            if state.generation == generation:
                state.busy = False
        if state.generation != generation:
            # The dialog was closed or opened again while the report was on
            # its way: its outcome belongs to the dialog that sent it. Only a
            # sent report still marks the turn it came from.
            if result.ok and failure is not None:
                await self._mark_reported(ops, failure)
            return
        state.error, state.retry_after = result.code or None, result.retry_after
        if state.error is None:
            state.step = STEP_DONE
            # The report is sent; the form keeps no description and no contact address.
            state.values = {}
        await self._show(ops, request.target, state, None)
        if state.step == STEP_DONE and failure is not None:
            # The form was opened from the entry of a failed turn: the entry
            # of that turn now reads 「已反馈」.
            state.failure = None
            await self._mark_reported(ops, failure)

    async def _mark_reported(self, ops: EventHandlerOps, failure: turn_errors.TurnFailure) -> None:
        """Show the entry of a reported turn as 「已反馈」, also after a restart."""

        self._pending.pop(failure.request_id, None)
        self._seen().mark_reported(turn_errors.failure_key(failure))
        try:
            await self._render_turn(ops, failure.session_id, failure.request_id, build_turn_reported())
        except Exception:  # noqa: BLE001 - the report was sent; only the marker is lost
            logger.exception("[user-feedback] could not mark the turn as reported")

    @staticmethod
    async def _send(state: ViewState, values: dict[str, Any]) -> submitter.SubmitResult:
        feature = state.step == STEP_FEATURE
        failure = state.failure
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(
                    submitter.submit_feedback,
                    feedback_type=submitter.TYPE_FEATURE if feature else submitter.TYPE_BUG,
                    description=str(values.get("description") or ""),
                    feature_name=str(values.get("feature_name") or ""),
                    contact=str(values.get("contact") or ""),
                    include_logs=_wants_logs(values.get("attach_logs")),
                    # A report started from the entry of a failed turn carries the
                    # lines of that conversation only; any other report carries
                    # the lines of no conversation.
                    session_id=failure.session_id if failure is not None else None,
                ),
                timeout=SUBMIT_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            return submitter.SubmitResult(ok=False, code="timeout")
        except Exception:  # noqa: BLE001 - a failed submission is shown in the dialog, never raised
            return submitter.SubmitResult(ok=False, code="network")

    @staticmethod
    async def _show(
        ops: EventHandlerOps,
        target: RenderTarget,
        state: ViewState,
        receipt: UiActionOutput | None,
    ) -> UiActionOutput:
        render_target = RenderTarget(
            session_id="",
            slot_id=SLOT_ID,
            package_id=ops.package_metadata.package_id,
            instance_key=INSTANCE_KEY,
            scope=SlotScope.APPLICATION.value,
            connection_id=target.connection_id,
        )
        output = await ops.ui.render(UiRenderInput(target=render_target, root=build_tree(state)))
        if not isinstance(output, UiRenderOutput) or output.status is not RenderStatus.DELIVERED:
            return UiActionOutput(False, "render_failed", CODE_DELIVERY_FAILED)
        if receipt is not None:
            return receipt
        return UiActionOutput(True, "rendered")


# Module through which the platform registers ``session.turn_failed``.
TURN_FAILED_EVENT_MODULE = "jiuwenswarm.extensions_v2.event_types.session_turn_failure"


def _host_provides_turn_failed() -> bool:
    """Whether this host ships the module which registers ``session.turn_failed``.

    Looking the module up works in a source checkout and in a packaged release
    alike. The event bus itself cannot be asked here: it is not published yet
    while built-in plugins activate.
    """

    try:
        from importlib.util import find_spec

        return find_spec(TURN_FAILED_EVENT_MODULE) is not None
    except (ImportError, ValueError):  # noqa: BLE001 - an older host may lack the package
        return False


def _state_key(target: RenderTarget) -> str:
    return f"{target.slot_id}|{target.connection_id}"


def create_extension() -> FeedbackExtension:
    return FeedbackExtension()

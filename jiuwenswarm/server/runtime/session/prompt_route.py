# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host side of ``prompt.route``: scope gate, host facts and a bounded trigger.

The worker calls these before a Web prompt is classified. Every failure here
means "keep": the prompt then runs exactly as it would without the event.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from agent_gateway.common.mode_matrix import NEW_CANONICAL_MODES
from openjiuwen.core.events import Event, SessionContext

from jiuwenswarm.common.i18n import try_normalize_preferred_language
from jiuwenswarm.common.schema.message import TEAM_ATTACH_ONLY_PARAM, ReqMethod
from jiuwenswarm.extensions_v2.event_types.prompt_route import (
    PROMPT_ROUTE_EVENT,
    PROMPT_ROUTES,
    PromptRouteInput,
    PromptRouteInvocation,
    PromptRouteResult,
    bind_prompt_route_invocation,
    valid_prompt_route_result,
)
from jiuwenswarm.runtime.session_input import resolve_session_input_mode
from jiuwenswarm.server.runtime.session.session_history import history_exists
from jiuwenswarm.server.runtime.session.session_metadata import (
    MODE_SWITCH_CHANNELS,
    get_session_metadata,
    mode_switch_session_visible_to,
    normalize_switchable_session_mode,
    session_mode_switch_blocker_code,
)

if TYPE_CHECKING:
    from openjiuwen.core.events import ExtensionEventBus

    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.runtime.service import AgentRuntime

logger = logging.getLogger(__name__)

PROMPT_ROUTE_TIMEOUT_SECONDS = 5.0


def prompt_route_text(params: dict[str, Any]) -> str:
    """Return the prompt text the way the runtime reads it, or ``""``.

    The runtime takes ``query``, then ``content``, then ``message``: the first
    one that is set and not empty. Non-text values give no text.
    """
    for key in ("query", "content", "message"):
        value = params.get(key)
        if value is None or value == "":
            continue
        return value if isinstance(value, str) else ""
    return ""


def is_prompt_route_applicable(request: AgentRequest) -> bool:
    """Central gate: whether a request is a Web user prompt that may be routed."""
    if request.req_method is not ReqMethod.CHAT_SEND:
        return False
    if not isinstance(request.session_id, str) or not request.session_id.strip():
        return False
    if request.channel_id not in MODE_SWITCH_CHANNELS:
        return False
    params = request.params
    if not isinstance(params, dict):
        return False
    if params.get("is_supplement") is True or params.get(TEAM_ATTACH_ONLY_PARAM) is True:
        return False
    if params.get("type") == "group_chat" or str(params.get("group_id") or "").strip():
        return False
    for container in (params, request.metadata):
        if isinstance(container, dict) and isinstance(container.get("cron"), dict):
            return False  # a scheduled task's run: nobody typed it
    try:
        if resolve_session_input_mode(params) is not None:
            return False  # steer and follow-up input join a running turn
    except ValueError:
        return False
    if str(params.get("mode") or "").strip().lower().startswith("auto_harness"):
        return False
    from jiuwenswarm.server.runtime.agent_adapter.interface import (
        is_external_user_authored_dispatch,
    )

    if not is_external_user_authored_dispatch(
        params,
        channel_id=request.channel_id,
        request_method=request.req_method,
        metadata=request.metadata,
    ):
        return False
    return bool(prompt_route_text(params).strip())


def build_prompt_route_input(
    request: AgentRequest,
    runtime: AgentRuntime,
    *,
    expert_chat: bool,
) -> PromptRouteInput | None:
    """Collect the host facts for one gated prompt, or None when it cannot be routed.

    Args:
        request: A request that passed :func:`is_prompt_route_applicable`.
        runtime: The runtime that tracks the Session's pending work.
        expert_chat: Whether the prompt targets one Team member directly.

    Returns:
        The event input, or None when the request or stored mode is not an
        Agent/Team mode, or the Session is not visible to the caller.
    """
    from jiuwenswarm.enterprise.edition import is_enterprise

    params = request.params
    session_id = request.session_id.strip()
    requested = _switchable_route_mode(params.get("mode"))
    if requested is None:
        return None
    metadata = get_session_metadata(session_id, cache_bust=True, enable_writeback=False)
    user_id = str(request.user_id or "").strip()
    if not isinstance(metadata, dict) or not metadata or not mode_switch_session_visible_to(
        metadata, channel_id=request.channel_id, user_id=user_id,
    ):
        return None
    stored = _switchable_route_mode(metadata.get("mode"))
    if stored is None:
        return None
    if is_enterprise():
        blocker = "enterprise"
    else:
        blocker = session_mode_switch_blocker_code(metadata) or _prompt_blocker(
            params, expert_chat=expert_chat, team=requested.startswith("team.") or stored.startswith("team."),
        )
        if not blocker and runtime.session_mode_switch_busy_reason(
            session_id, ignore_request_id=request.request_id,
        ) is not None:
            blocker = "busy"
    return PromptRouteInput(
        query=prompt_route_text(params),
        requested_mode=requested,
        stored_mode=stored,
        blocker=blocker or "",
        first_prompt=not history_exists(session_id),
    )


def _switchable_route_mode(mode: object) -> str | None:
    normalized = normalize_switchable_session_mode(mode)
    if normalized is None or normalized.partition(".")[0] not in PROMPT_ROUTES:
        return None
    return normalized


def _prompt_blocker(params: dict[str, Any], *, expert_chat: bool, team: bool) -> str | None:
    """Return what this prompt itself binds, which the metadata do not show yet.

    A Team prompt that names members (``@member``, ``$member``, ``@all``) goes
    to those members, not the Team as a whole; like an expert chat it is a
    conversation with chosen members and keeps its mode.
    """
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import _is_member_addressed

    if str(params.get("agent_group_name") or "").strip():
        return "agent_group"
    if isinstance(params.get("agent_template_name"), str) and params["agent_template_name"].strip():
        return "agent_template"
    if expert_chat or (team and _is_member_addressed(prompt_route_text(params))):
        return "expert_chat"
    return None


def prompt_route_target(route: str, requested_mode: str, stored_mode: str) -> str | None:
    """Return the mode a switch to ``route`` commits, or None when the route stays.

    The Session keeps its stored work/code environment; the plan state comes
    from the request, as when the page switches with mode.set.
    """
    stored_route, _, stored_rest = stored_mode.partition(".")
    if route == stored_route:
        return None
    work = stored_rest.partition(".")[0]
    state = requested_mode.rpartition(".")[2]
    for candidate in (f"{route}.{work}.{state}", f"{route}.{work}.normal"):
        if candidate in NEW_CANONICAL_MODES:
            return candidate
    return None


async def dispatch_prompt_route(
    event_input: PromptRouteInput,
    request: AgentRequest,
    *,
    timeout: float | None = None,
) -> PromptRouteResult | None:
    """Trigger ``prompt.route`` in its own task and wait at most ``timeout`` seconds.

    Args:
        event_input: The host facts from :func:`build_prompt_route_input`.
        request: The prompt's request.
        timeout: Seconds to wait; defaults to ``PROMPT_ROUTE_TIMEOUT_SECONDS``.

    Returns:
        The validated decision, or None to keep (no bus, timeout, failure or
        an invalid result).

    Raises:
        asyncio.CancelledError: The caller was cancelled; the trigger task is
            cancelled too.
    """
    bus = _get_extension_bus()
    if bus is None:
        return None
    limit = PROMPT_ROUTE_TIMEOUT_SECONDS if timeout is None else timeout
    state = PromptRouteInvocation(event_input)
    session = SessionContext(
        session_id=request.session_id.strip(),
        cwd=None,
        metadata=_session_metadata(request),
    )
    task = asyncio.create_task(_trigger(bus, state, session), name="extension-prompt-route")
    task.add_done_callback(_retrieve_result)
    try:
        done, _pending = await asyncio.wait({task}, timeout=limit)
    except BaseException:
        state.active = False
        task.cancel()
        raise
    if not done:
        # Late outputs are rejected once the scope is inactive; do not wait for
        # a handler that ignores cancellation.
        state.active = False
        task.cancel()
        logger.warning(
            "[ExtensionsV2] prompt.route timed out; the prompt keeps its mode: request_id=%s timeout=%s",
            request.request_id, limit,
        )
        return None
    try:
        result = task.result()
    except asyncio.CancelledError:
        logger.warning(
            "[ExtensionsV2] prompt.route was cancelled; the prompt keeps its mode: request_id=%s",
            request.request_id,
        )
        return None
    except Exception as exc:  # noqa: BLE001 - routing is fail-open
        logger.warning(
            "[ExtensionsV2] prompt.route failed; the prompt keeps its mode: request_id=%s error=%s",
            request.request_id, type(exc).__name__,
        )
        return None
    if not valid_prompt_route_result(result):
        logger.warning(
            "[ExtensionsV2] prompt.route returned an invalid result; the prompt keeps its mode: "
            "request_id=%s result_type=%s",
            request.request_id, type(result).__name__,
        )
        return None
    return result


async def _trigger(
    bus: ExtensionEventBus,
    state: PromptRouteInvocation,
    session: SessionContext,
) -> object:
    state.owner = asyncio.current_task()
    with bind_prompt_route_invocation(state):
        return await bus.trigger(Event(PROMPT_ROUTE_EVENT, state.original), session)


def _retrieve_result(task: asyncio.Task) -> None:
    """Mark a late task's exception as seen; the caller already moved on."""
    if not task.cancelled():
        task.exception()


def _session_metadata(request: AgentRequest) -> dict[str, object]:
    params = request.params if isinstance(request.params, dict) else {}
    return {
        "request_id": request.request_id,
        "channel_id": request.channel_id,
        "ui_language": try_normalize_preferred_language(params.get("ui_language")) or "",
    }


def _get_extension_bus() -> ExtensionEventBus | None:
    """Return the process-owned bus without making extension assembly mandatory."""
    try:
        from jiuwenswarm.extensions_v2.assembly import get_extension_bus

        return get_extension_bus()
    except Exception:  # noqa: BLE001 - a disabled assembly is a valid state
        logger.debug("[ExtensionsV2] prompt.route assembly unavailable", exc_info=True)
        return None

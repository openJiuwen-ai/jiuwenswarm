# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Public, read-only Session runtime-state query contract."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from typing import TYPE_CHECKING, Literal, TypedDict

from agent_gateway.common.protocol_ids import is_valid_session_id

from jiuwenswarm.extensions_v2.event_types.matching import match_pattern_subset

if TYPE_CHECKING:
    from openjiuwen.core.events import ExtensionEventBus
    from jiuwenswarm.server.runtime.session.query_state import SessionStateReader

SESSION_STATE_EVENT = "session.state"
SessionState = Literal["ready", "active", "quiescing", "closed"]
ExecutionState = Literal[
    "queued", "running", "waiting_for_control", "waiting_for_input",
    "succeeded", "failed", "cancelled",
]
_SESSION_STATES = frozenset({"ready", "active", "quiescing", "closed"})
_EXECUTION_STATES = frozenset({
    "queued", "running", "waiting_for_control", "waiting_for_input",
    "succeeded", "failed", "cancelled",
})


class SessionExecutionStateView(TypedDict):
    """The public identity and state of one retained runtime execution."""

    execution_id: str
    state: ExecutionState


class SessionStateView(TypedDict):
    """A point-in-time view; an existing unloaded Session has no runtime state."""

    session_id: str
    loaded: bool
    generation: int | None
    state: SessionState | None
    executions: list[SessionExecutionStateView]


def valid_session_state_view(value: object) -> bool:
    """Validate the complete public view, including the unloaded null branch."""
    if value is None:
        return True
    if not isinstance(value, Mapping) or set(value) != {
        "session_id", "loaded", "generation", "state", "executions",
    }:
        return False
    if not isinstance(value["session_id"], str) or not is_valid_session_id(value["session_id"]):
        return False
    if not isinstance(value["loaded"], bool) or not isinstance(value["executions"], (list, tuple)):
        return False
    if not value["loaded"]:
        return value["generation"] is None and value["state"] is None and not value["executions"]
    if (
        not isinstance(value["generation"], int)
        or isinstance(value["generation"], bool)
        or value["generation"] < 1
    ):
        return False
    if not isinstance(value["state"], str) or value["state"] not in _SESSION_STATES:
        return False
    seen = set()
    for item in value["executions"]:
        if not isinstance(item, Mapping) or set(item) != {"execution_id", "state"}:
            return False
        execution_id = item["execution_id"]
        if not isinstance(execution_id, str) or not execution_id.strip() or execution_id in seen:
            return False
        if not isinstance(item["state"], str) or item["state"] not in _EXECUTION_STATES:
            return False
        seen.add(execution_id)
    return True


def register_session_state_event(
    bus: ExtensionEventBus, *, reader: SessionStateReader | None = None,
) -> None:
    """Register the query with its host-injected, read-only platform reader."""
    from jiuwenswarm.extensions_v2.event_handlers.session_state import session_state_core
    from jiuwenswarm.extensions_v2.event_types.session_queries import valid_query_input, valid_query_output

    bus.register_event_type(
        SESSION_STATE_EVENT, match_pattern_subset, partial(session_state_core, reader=reader),
        input_validator=partial(valid_query_input, SESSION_STATE_EVENT),
        output_validator=partial(valid_query_output, SESSION_STATE_EVENT),
    )

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Display-only skill attribution for a single agent's tool calls."""

import logging

from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.skills.skill_lifecycle_events import (
    ROOT_SKILL_FILE, extract_skill_lifecycle_event, is_root_skill_load,
)

from .permissions.skill_authorization.model_scope import unscoped_call

logger = logging.getLogger(__name__)
VERIFIED_STEP_SOURCE = "_swarm_verified_step_source"
_SOURCE = "_swarm_tool_skill_source"
_CONTROL = {
    "skill_tool", "skill_complete", "todo_write", "ask_user", "ask_user_question", "request_a4p_intent_authorization",
}


def _state(ctx: AgentCallbackContext, member: str, *, cache: bool = True) -> dict:
    """The outer invoke, model and resumed tool may have different callback contexts."""
    state = ctx.extra.get(_SOURCE)
    if not isinstance(state, dict) or state.get("member") != member:
        try:
            saved = ctx.session.get_state(_SOURCE) if ctx.session is not None else None
        except Exception:
            logger.debug("Unable to restore tool display metadata", exc_info=True)
            saved = None
        state = dict(saved) if isinstance(saved, dict) and saved.get("member") == member else {}
        if cache:
            ctx.extra[_SOURCE] = state
    return state


def _save(ctx: AgentCallbackContext, state: dict) -> None:
    if ctx.session is None:
        return
    try:
        ctx.session.update_state({_SOURCE: dict(state) if state else None})
    except Exception:
        logger.debug("Unable to checkpoint tool display metadata", exc_info=True)


def begin_turn(ctx: AgentCallbackContext, member: str) -> None:
    """Only an interrupted turn can reuse a checkpointed batch."""
    query = ctx.inputs.query
    if isinstance(query, InteractiveInput) and query.raw_inputs is None:
        return
    if _state(ctx, member):
        _save(ctx, {})
    ctx.extra[_SOURCE] = {"member": member}


def capture_batch(ctx: AgentCallbackContext, member: str) -> None:
    """Freeze the source before parallel tools can change the loaded skill."""
    calls = getattr(getattr(ctx.inputs, "response", None), "tool_calls", None)
    if not calls:
        return
    state = _state(ctx, member)
    previous = state.get("source")
    # An explicit empty value means the gate retired a mixed/unscoped batch.
    # Never fall back to the previous load after a verified grant ends.
    if VERIFIED_STEP_SOURCE in ctx.extra:
        source = ctx.extra.pop(VERIFIED_STEP_SOURCE)
        state.pop("loaded", None)
    else:
        source = state.get("loaded", "")
    state.update(member=member, source=source, ids=[c.id for c in calls if getattr(c, "id", None)])
    if source or previous:
        _save(ctx, state if source else {})


def observe_load(ctx: AgentCallbackContext, member: str = "") -> None:
    """Change only the next batch's source, never a parallel call's snapshot."""
    if ctx.inputs.tool_name not in ("skill_tool", "skill_complete"):
        return
    state = _state(ctx, member)
    event = extract_skill_lifecycle_event(ctx)
    # A skill can read its supporting files without starting a new execution.
    if event and event.relative_file_path != ROOT_SKILL_FILE and event.skill_name == state.get("loaded"):
        return
    was_loaded = state.pop("loaded", None)
    # A rail denial can also produce a non-empty tool message.
    ran_root_load = not ctx.exception and not ctx.extra.get("_skip_tool") and is_root_skill_load(event)
    if ran_root_load and getattr(ctx.inputs.tool_result, "success", None) is True and event.skill_name:
        state.update(member=member, loaded=event.skill_name)
    if was_loaded or state.get("loaded"):
        _save(ctx, state)


def for_call(ctx: AgentCallbackContext, member: str = "") -> str:
    if ctx.inputs.tool_name in _CONTROL or unscoped_call(ctx):
        return ""
    state = _state(ctx, member, cache=False)
    ids = state.get("ids")
    if not isinstance(ids, list) or getattr(ctx.inputs.tool_call, "id", None) not in ids:
        return ""
    name = state.get("source")
    return name.strip() if isinstance(name, str) else ""

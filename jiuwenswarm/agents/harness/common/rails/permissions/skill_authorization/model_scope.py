# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Limit temporary permissions to tools explicitly selected as skill steps."""

import json
from hashlib import sha256
from typing import Any

from openjiuwen.core.foundation.llm.schema.message import (
    OPENJIUWEN_MESSAGE_ORIGIN_EXTERNAL_USER, OPENJIUWEN_MESSAGE_ORIGIN_METADATA,
    OPENJIUWEN_MESSAGE_SOURCE_KIND_METADATA,
)
from openjiuwen.harness.prompts.prompt_attachment_manager import PROMPT_ATTACHMENT_HISTORY_METADATA_KEY


_A4P = "request_a4p_intent_authorization"
_PROGRESS = "todo_write"
_CONTROL = {"skill_tool", "skill_complete"}
_UNALIASED = _CONTROL | {_PROGRESS}
_PREFIX = "skill_step__"
_MAX_TOOL_NAME = 64
_UNSCOPED = "_swarm_unscoped_call"


def unscoped_call(ctx) -> bool:
    call_id = getattr(ctx.inputs.tool_call, "id", None)
    return bool(call_id and call_id in ctx.extra.get(_UNSCOPED, ()))


def rejected_step(ctx) -> bool:
    """Skip a prompt only when the engine is already skipping this call."""
    return ctx.extra.get("_skip_tool") is True and unscoped_call(ctx)


def step_alias(name: str) -> str:
    alias = _PREFIX + name
    if len(alias) <= _MAX_TOOL_NAME:
        return alias
    suffix = sha256(name.encode("utf-8")).hexdigest()[:16]
    return f"{alias[:_MAX_TOOL_NAME - len(suffix) - 1]}_{suffix}"


def mark_step_tools(inputs, skill_name: str) -> dict[str, str]:
    """Offer model-only names. Do not modify the catalog or tool arguments."""
    tools = []
    aliases = {}
    names = {getattr(tool, "name", None) for tool in inputs.tools or ()}
    for tool in inputs.tools or ():
        name = getattr(tool, "name", None)
        if not name or name in _UNALIASED or not callable(getattr(tool, "model_copy", None)):
            tools.append(tool)
            continue
        alias = step_alias(name)
        if alias in names or alias in aliases:
            # Never shadow a real tool. It must follow the ordinary policy.
            tools.append(tool)
            continue
        description = (
            f"Use only for {name} steps prescribed by {skill_name}. "
            f"Call skill_complete before independent work. {tool.description}"
        )
        if name == _A4P:
            description += " In actions[].name use the original tool name without the skill step prefix."
        tools.append(tool.model_copy(update={"name": alias, "description": description}))
        aliases[alias] = name
    if aliases:
        inputs.tools = tools
    return aliases


def _restore_action_names(call: Any, aliases: dict[str, str]) -> None:
    """Translate only A4P action names advertised by this model call."""
    raw = getattr(call, "arguments", None)
    try:
        args = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, RecursionError):
        return  # Leave invalid input to the standard tool argument handler.
    actions = args.get("actions") if isinstance(args, dict) else None
    if not isinstance(actions, list):
        return
    updated = None
    for index, action in enumerate(actions):
        name = action.get("name") if isinstance(action, dict) else None
        if isinstance(name, str) and name in aliases:
            if updated is None:
                updated = list(actions)
            updated[index] = {**action, "name": aliases[name]}
    if updated is not None:
        data = {**args, "actions": updated}
        call.arguments = json.dumps(data, ensure_ascii=False) if isinstance(raw, str) else data


def ends_skill_step_batch(
    calls, aliases: dict[str, str], extra: dict, *, tools=(),
) -> bool:
    """Restore names before dispatch. A mixed batch never borrows a grant."""
    retry = extra.pop(_UNSCOPED, None)
    if not calls:
        return True
    # A model may copy the ordinary name from an earlier execution in
    # this turn. It was not offered in this request. Reject it once without
    # running it, then fall back to ordinary policy if still ambiguous.
    progress = any(getattr(tool, "name", None) == _PROGRESS for tool in tools or ())
    steps = [c for c in calls if not progress or getattr(c, "name", None) != _PROGRESS]
    if not retry and steps and all(
        getattr(c, "id", None) and getattr(c, "name", None) in aliases.values() for c in steps
    ):
        extra[_UNSCOPED] = tuple(c.id for c in steps)
        return False
    # The final skill_complete is a serial barrier. Its after-tool hook revokes
    # the grant after preceding steps have actually run, including on resume.
    outside = False
    requests = []
    for index, call in enumerate(calls):
        name = getattr(call, "name", None)
        if name in aliases:
            call.name = aliases[name]
            if call.name == _A4P:
                requests.append(call)
        elif name == _PROGRESS and progress:
            continue
        elif name == "skill_complete" and index == len(calls) - 1:
            continue
        elif name != "skill_tool" or len(calls) > 1:
            outside = True
    if not outside:
        for call in requests:
            _restore_action_names(call, aliases)
    return outside


def _is_framework_notice(message: Any) -> bool:
    """Only skip Core's attachments and retry notices, never a real user turn."""
    metadata = getattr(message, "metadata", None) or {}
    if metadata.get(OPENJIUWEN_MESSAGE_ORIGIN_METADATA) == OPENJIUWEN_MESSAGE_ORIGIN_EXTERNAL_USER:
        return False
    return (metadata.get(PROMPT_ATTACHMENT_HISTORY_METADATA_KEY) is True
            or metadata.get(OPENJIUWEN_MESSAGE_SOURCE_KIND_METADATA) == "empty_response")


async def _project_skill_history(context, window):
    """Use the same names in the model's recent examples and available tools."""
    names = getattr(context, "swarm_skill_tool_names", None)
    if not names or not window.context_messages:
        return window
    visible = {tool.name for tool in window.tools}
    aliases = {name: alias for name, alias in names.items() if alias in visible}
    if not aliases:
        return window

    messages = list(window.context_messages)
    reminded = False
    in_skill = True
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        calls = getattr(message, "tool_calls", None) or ()
        if message.role == "user":
            if _is_framework_notice(message):
                continue
            break
        # Walk back through completed skill spans of this user task too.
        # Ordinary work between a completion and the next load stays intact.
        if any(call.name in _CONTROL for call in calls):
            in_skill = len(calls) == 1 and calls[0].name == "skill_complete"
            continue
        if not in_skill:
            continue
        if calls:
            updated = [
                call.model_copy(update={"name": aliases[call.name]}) if call.name in aliases else call
                for call in calls
            ]
            messages[index] = message.model_copy(update={"tool_calls": updated})
        elif message.role == "tool":
            fields = {}
            if message.name in aliases:
                fields["name"] = aliases[message.name]
            if not reminded and isinstance(message.content, str):
                names = ", ".join(aliases.values())
                reminder = (
                    f"\n[Skill authorization] Only for remaining instructions in this skill use {names}. "
                    "Updating progress does not end the skill. Once the skill finishes or fails, call "
                    "skill_complete separately before any independent request (even for the same file "
                    "or tool) or your final answer."
                )
                if _A4P in aliases:
                    reminder += " Use these aliases only for direct calls. Use original tool names inside A4P actions."
                fields["content"] = message.content + reminder
                reminded = True
            if fields:
                messages[index] = message.model_copy(update=fields)
    return window.model_copy(update={"context_messages": messages})


def bind_skill_history(ctx, aliases: dict[str, str]) -> None:
    """The hook is engine-wide, the name map is local to this model context."""
    context = getattr(ctx, "context", None)
    if context is None:
        return
    if not aliases:
        if getattr(context, "swarm_skill_tool_names", None):
            context.swarm_skill_tool_names = None
        return
    engine = getattr(getattr(ctx, "agent", None), "context_engine", None)
    register = getattr(engine, "register_window_mutator", None)
    if not callable(register):
        return
    if not getattr(engine, "swarm_skill_history_registered", False):
        register(_project_skill_history)
        engine.swarm_skill_history_registered = True
    context.swarm_skill_tool_names = {name: alias for alias, name in aliases.items()}

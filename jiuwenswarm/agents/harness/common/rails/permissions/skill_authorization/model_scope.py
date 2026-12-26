# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Limit temporary permissions to tools explicitly selected as skill steps."""

_CONTROL = {"skill_tool", "skill_complete"}
_PREFIX = "skill_step__"
_MAX_TOOL_NAME = 64
_UNSCOPED = "_swarm_unscoped_call"


def unscoped_call(ctx) -> bool:
    call_id = getattr(ctx.inputs.tool_call, "id", None)
    return bool(call_id and call_id == ctx.extra.get(_UNSCOPED))


def rejected_step(ctx) -> bool:
    """Skip a prompt only when the engine is already skipping this call."""
    return ctx.extra.get("_skip_tool") is True and unscoped_call(ctx)


def mark_step_tools(inputs, skill_name: str) -> dict[str, str]:
    """Offer model-only names. Do not modify the catalog or tool arguments."""
    tools = []
    aliases = {}
    names = {getattr(tool, "name", None) for tool in inputs.tools or ()}
    for tool in inputs.tools or ():
        name = getattr(tool, "name", None)
        if not name or name in _CONTROL or not callable(getattr(tool, "model_copy", None)):
            tools.append(tool)
            continue
        alias = _PREFIX + name
        if alias in names or len(alias) > _MAX_TOOL_NAME:
            # Never shadow a real tool. It must follow the ordinary policy.
            tools.append(tool)
            continue
        description = (
            f"Use only for {name} steps prescribed by {skill_name}. "
            f"Call skill_complete before independent work. {tool.description}"
        )
        tools.append(tool.model_copy(update={"name": alias, "description": description}))
        aliases[alias] = name
    if aliases:
        inputs.tools = tools
    return aliases


def ends_skill_step_batch(calls, aliases: dict[str, str], extra: dict) -> bool:
    """Restore names before dispatch. A mixed batch never borrows a grant."""
    retry = extra.pop(_UNSCOPED, None)
    if not calls:
        return True
    # A model may copy the ordinary name from an earlier execution in
    # this turn. It was not offered in this request. Reject it once without
    # running it, then fall back to ordinary policy if still ambiguous.
    if len(calls) == 1 and not retry:
        call = calls[0]
        if getattr(call, "id", None) and call.name in aliases.values():
            extra[_UNSCOPED] = call.id
            return False
    outside = False
    for call in calls:
        name = getattr(call, "name", None)
        if name in aliases:
            call.name = aliases[name]
        elif name not in _CONTROL or len(calls) > 1:
            outside = True
    return outside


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
                reminder = (
                    "\n[Skill authorization] Only for remaining instructions in this skill use "
                    + ", ".join(aliases.values())
                    + ". As soon as the skill is finished or fails call skill_complete separately, before "
                    "any independent user request (even for the same file or tool) or your final answer."
                )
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

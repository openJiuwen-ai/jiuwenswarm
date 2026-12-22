# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Estimate mutually exclusive shares of the actual model input, without retaining its contents."""

from __future__ import annotations

import json
from typing import Any

from openjiuwen.harness.prompts.prompt_attachment_manager import PROMPT_ATTACHMENT_HISTORY_METADATA_KEY

_SKILL_TOOLS = frozenset({"skill_tool", "list_skill", "list_skills", "skill_branch_peek", "skill_branch_explore"})


def _is_skill_read(call: Any) -> bool:
    name = getattr(call, "name", None)
    if name in _SKILL_TOOLS:
        return True
    if name != "read_file":
        return False
    args = getattr(call, "arguments", None)
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return False
    if not isinstance(args, dict):
        return False
    path = str(args.get("file_path") or args.get("path") or "").replace("\\", "/")
    return path.rsplit("/", 1)[-1].lower() == "skill.md"


async def _skill_fragments(ctx: Any, messages: list) -> list[str]:
    """Use named prompt sections and session-scoped attachment sources, never user text keywords."""
    agent = ctx.agent
    builder = getattr(agent, "prompt_builder", None) or getattr(agent, "system_prompt_builder", None)
    fragments = []
    if builder:
        for name in ("skills", "skill_retrieval"):
            section = builder.get_section(name)
            if section:
                fragments.append(section.render(builder.language))
    manager = getattr(agent, "prompt_attachment_manager", None)
    if manager and any(_is_attachment(message) for message in messages):
        attachments = await manager.list_by_filter(session_id=ctx.session.get_session_id(), kind="skill")
        fragments.extend(item.content for item in attachments)
    return [text for text in fragments if text and text.strip()]


def _is_attachment(message: Any) -> bool:
    return bool((getattr(message, "metadata", None) or {}).get(PROMPT_ATTACHMENT_HISTORY_METADATA_KEY))


class InputTokenBreakdown:
    """Per-rail bounded cache. Keys contain only fingerprints, never prompts or tool results."""

    def __init__(self):
        self._counts: dict[tuple, int] = {}

    async def measure(self, ctx: Any) -> dict[str, int]:
        messages = getattr(ctx.inputs, "messages", None)
        if not messages:
            return {}
        counter = ctx.context.token_counter()
        if not counter:
            return {}
        fragments = await _skill_fragments(ctx, messages)
        skills = system = conversation = 0
        skill_calls = set()
        current = {}

        for msg in messages:
            role = msg.role
            calls = getattr(msg, "tool_calls", None) or []
            for call in calls:
                if getattr(call, "id", None) and _is_skill_read(call):
                    skill_calls.add(call.id)
            content = msg.content
            # Reuse counts across tool steps. Images and tool-call arguments need full message accounting.
            if isinstance(content, str) and not calls:
                key = (id(counter), role, hash(content))
                value = self._counts.get(key)
                if value is None:
                    value = counter.count_messages([msg])
                current[key] = value
            else:
                value = counter.count_messages([msg])
            if role == "system" or _is_attachment(msg):
                remaining = content if isinstance(content, str) else ""
                for fragment in fragments:
                    if fragment in remaining:
                        key = (id(counter), "skill-fragment", hash(fragment))
                        if key not in current:
                            current[key] = self._counts[key] if key in self._counts else counter.count(fragment)
                        part = min(value, current[key])
                        skills += part
                        value -= part
                        remaining = remaining.replace(fragment, "", 1)
                system += value
            elif role == "tool" and (
                getattr(msg, "tool_call_id", None) in skill_calls or getattr(msg, "name", None) in _SKILL_TOOLS
            ):
                skills += value
            else:
                conversation += value

        tools = getattr(ctx.inputs, "tools", None) or []
        tool_key = (id(counter), "definitions", hash(repr(tools)))
        tools_count = self._counts.get(tool_key)
        if tools_count is None:
            tools_count = counter.count_tools(tools) if tools else 0
        current[tool_key] = tools_count
        self._counts = current
        return {
            "system_prompt_tokens": system,
            "tools_tokens": tools_count,
            "messages_tokens": conversation,
            "skills_tokens": skills,
        }

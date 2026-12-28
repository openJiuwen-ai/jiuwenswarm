# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Adapt the host's native text slash-command path to ``server.run_command``."""

from __future__ import annotations

import copy
import os
import re
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from openjiuwen.core.events import SessionContext
    from jiuwenswarm.extensions_v2.event_types.server_run_command import CommandOrigin


def _absolute_command_path(value: object) -> str | None:
    if not isinstance(value, (str, os.PathLike)):
        return None
    text = os.fspath(value)
    if not text or not os.path.isabs(text):
        return None
    return text


def _command_session_context(adapter: Any, session_id: str, mode: str | None) -> SessionContext:
    """Collect already-bound facts without resolving models or process cwd."""
    from openjiuwen.core.events import SessionContext
    from jiuwenswarm.extensions_v2.compat.host_api import (
        SESSION_MODEL_INFO_KEY,
        capture_runtime_model_info,
    )

    scoped = bool(getattr(adapter, "_is_session_scoped_adapter", False))
    owner = getattr(adapter, "_parent_session_id", None)
    normalize = getattr(adapter, "_session_adapter_key", None)
    if callable(normalize):
        session_id = normalize(session_id)
        owner = normalize(owner)
    elif scoped:
        session_id = str(session_id or "").strip() or "default"
        owner = str(owner or "").strip() or "default"
    if scoped and (
        owner != session_id
        or getattr(adapter, "_external_harness_binding", None) is not None
    ):
        return SessionContext(session_id)
    metadata: dict[str, Any] = {}
    cwd: str | None = None
    project_root = _absolute_command_path(getattr(adapter, "_project_dir", None))
    if scoped:
        paths = None
        get_paths = getattr(adapter, "get_session_workspace_paths", None)
        if callable(get_paths):
            try:
                paths = get_paths(session_id)
            except Exception:
                paths = None
        if paths is None:
            paths = getattr(adapter, "_permission_runtime_paths", None)
        if paths is None:
            paths = getattr(adapter, "_session_workspace_snapshot", None)
        if paths is not None:
            if isinstance(paths, dict):
                cwd_candidate = paths.get("cwd")
                is_projectless = bool(paths.get("is_projectless", False))
                root_candidate = paths.get("project_root")
            else:
                cwd_candidate = getattr(paths, "cwd", None)
                is_projectless = bool(getattr(paths, "is_projectless", False))
                root_candidate = getattr(paths, "project_root", None)
            cwd = _absolute_command_path(cwd_candidate)
            if is_projectless:
                project_root = None
            else:
                override = _absolute_command_path(root_candidate)
                if override is not None:
                    project_root = override
        if cwd is None:
            config = getattr(getattr(adapter, "_instance", None), "deep_config", None)
            cwd = _absolute_command_path(getattr(config, "cwd", None))
        if cwd is None:
            cwd = project_root or _absolute_command_path(getattr(adapter, "_workspace_dir", None))
        model_info = capture_runtime_model_info(getattr(adapter, "_active_request_model", None))
        if model_info is not None:
            metadata[SESSION_MODEL_INFO_KEY] = model_info
    elif cwd is None:
        cwd = project_root
    if "project_root" not in metadata and project_root is not None:
        metadata["project_root"] = project_root
    return SessionContext(session_id, cwd=cwd, metadata=metadata)


def command_origin(channel_id: str | None) -> CommandOrigin:
    """Translate a host-established channel without trusting client metadata."""
    from jiuwenswarm.extensions_v2.event_types.server_run_command import CommandOrigin

    channel = str(channel_id or "").strip().lower()
    if channel == "web":
        return CommandOrigin("bridge")
    if channel in {"sdk", "cli", "process_cli", "acp"}:
        return CommandOrigin("sdk")
    if channel in {"cron", "heartbeat"}:
        return CommandOrigin("scheduled-trigger" if channel == "cron" else "task-notification")
    if channel in {"feishu", "welink", "slack", "telegram", "dingtalk", "wechat"}:
        return CommandOrigin("channel", server=channel)
    # A channel name alone cannot attest the human gesture at a terminal.
    return CommandOrigin("unclassified")


async def run_adapter_slash_command(
    adapter: Any,
    query: Any,
    session_id: str,
    mode: str,
    channel_id: str | None,
    native: Callable[..., Awaitable[dict[str, Any] | None]],
) -> dict[str, Any] | None:
    """Keep native payloads private while allowing extension command policies."""
    try:
        from jiuwenswarm.extensions_v2.assembly import get_extension_bus
        from jiuwenswarm.server.runtime.commands.run_command_events import (
            NativeCommandResult,
            dispatch_server_run_command,
        )
    except ImportError:
        return await native(query, session_id, mode, channel_id=channel_id)

    match = re.fullmatch(r"/([A-Za-z0-9_-]+)(?:\s+([\s\S]*))?", query.lstrip()) if isinstance(query, str) else None
    bus = get_extension_bus()
    if match is None or bus is None:
        return await native(query, session_id, mode, channel_id=channel_id)
    command, args = match.group(1).casefold(), match.group(2) or ""
    # The original product only treats /goal text as a command on TUI.
    if command == "goal" and str(channel_id or "").lower() != "tui":
        return await native(query, session_id, mode, channel_id=channel_id)
    # Web's local composer actions accept no arguments; a body is ordinary chat.
    if (
        str(channel_id or "").strip().lower() == "web"
        and command in {"plan", "fork"}
        and args.strip()
    ):
        return await native(query, session_id, mode, channel_id=channel_id)
    try:
        context = _command_session_context(adapter, session_id, mode)
    except ImportError:
        return await native(query, session_id, mode, channel_id=channel_id)
    session_id = context.session_id

    async def execute(rewritten_args: str) -> NativeCommandResult:
        # Preserve the native parser's case and whitespace rules unless a
        # command policy actually rewrites its arguments.
        text = query
        if rewritten_args != args:
            text = "/" + command + (" " + rewritten_args if rewritten_args else "")
        value = await native(text, session_id, mode, channel_id=channel_id)
        if value is None:
            # None means unhandled chat text, as it did before this wrapper.
            return NativeCommandResult(None)
        output = value.get("output")
        return NativeCommandResult(value, output if isinstance(output, str) else None)

    async def record_context(notes: tuple[str, ...]) -> None:
        await append_command_context(adapter, session_id, notes)

    execution = await dispatch_server_run_command(
        bus, context, command=command, args=args, origin=command_origin(channel_id),
        execute=execute, record_context=record_context,
    )
    if execution.use_native:
        return execution.native
    if isinstance(execution.native, dict):
        # A text replacement cannot undo a panel, approval, goal or follow-up.
        result = copy.deepcopy(execution.native)
        if isinstance(result.get("output"), str) and execution.output.text is not None:
            result["output"] = execution.output.text
        return result
    return {
        "result_type": "text",
        "output": execution.output.text or "",
        "source": "extension",
        "slash_command": command,
        "display_level": "info",
    }


async def append_command_context(adapter: Any, session_id: str, notes: tuple[str, ...]) -> None:
    """Persist hidden user messages through the existing ContextEngine/Session."""
    from openjiuwen.core.foundation.llm import UserMessage
    from openjiuwen.core.single_agent import create_agent_session
    from jiuwenswarm.agents.harness.common.session_ops_service import resolve_live_agent_session
    from jiuwenswarm.extensions_v2.event_types.server_run_command import ServerCommandError

    instance = getattr(adapter, "_instance", None)
    react = getattr(instance, "react_agent", None) or getattr(instance, "_react_agent", None)
    engine = getattr(react, "context_engine", None)
    if engine is None:
        raise ServerCommandError("COMMAND_CONTEXT_UNAVAILABLE")
    context = engine.get_context(session_id=session_id)
    session = resolve_live_agent_session(instance, session_id)
    session = session or (context.get_session_ref() if context is not None else None)
    if session is None:
        session = create_agent_session(session_id=session_id, card=getattr(instance, "card", None))
        await session.pre_run(inputs={})
    if context is None:
        config = getattr(react, "_config", None)
        context = await engine.create_context(
            session=session,
            processors=getattr(config, "context_processors", None),
        )
    await context.add_messages([UserMessage(content=note) for note in notes])
    await engine.save_contexts(session)
    await session.commit()

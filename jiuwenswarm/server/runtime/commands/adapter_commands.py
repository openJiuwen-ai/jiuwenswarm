# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Adapt the Worker's native text slash-command path to command.run semantics."""

from __future__ import annotations

import copy
import os
import re
from collections.abc import Awaitable, Callable
from typing import Any

from openjiuwen.core.events import SessionContext

from jiuwenswarm.extensions_v2.event_types.server_run_command import CommandOrigin, ServerCommandError
from jiuwenswarm.server.runtime.commands.run_command_events import (
    NativeCommandResult, dispatch_server_run_command,
)
from jiuwenswarm.server.runtime.session.history_context import bound_history_context
from jiuwenswarm.server.runtime.session.model_selection_store import (
    SESSION_MODEL_INFO_KEY, capture_runtime_model_info,
)


def _command_session_context(adapter: Any, session_id: str, mode: str | None) -> SessionContext:
    """Collect already-bound facts without resolving models or process cwd.

    A projectless session's task root is bound here, as the chat stage would,
    so commands before and after the first chat share one cwd.
    """
    scoped = getattr(adapter, "_is_session_scoped_adapter", False)
    owner = getattr(adapter, "_parent_session_id", None)
    normalize = getattr(adapter, "_session_adapter_key", None)
    if scoped and callable(normalize):
        session_id = normalize(session_id)
        owner = normalize(owner)
    bound = bound_history_context(session_id)
    cwd = bound.cwd if bound is not None else None
    metadata = dict(bound.metadata) if bound is not None else {}
    if scoped and (
        owner != session_id
        or getattr(adapter, "_external_harness_binding", None) is not None
    ):
        return bound if bound is not None else SessionContext(session_id)

    directory = getattr(adapter, "_project_dir", None)
    project_root = _absolute_command_path(directory)
    if scoped:
        get_paths = getattr(adapter, "get_session_workspace_paths", None)
        paths = get_paths(session_id) if callable(get_paths) else None
        if paths is None:
            paths = getattr(adapter, "_permission_runtime_paths", None)
        if paths is not None:
            if cwd is None:
                cwd = str(paths.cwd)
            project_root = None if paths.is_projectless else str(paths.project_root)
        if cwd is None and not directory:
            classifier = getattr(adapter, "_is_projectless_agent_mode", None)
            if callable(classifier) and classifier(mode):
                # Bind the same task root the first chat will use, so commands
                # resolve against one cwd before and after that chat.
                from jiuwenswarm.common.projectless_workspace import (
                    get_projectless_task_workspace,
                )

                cwd = str(get_projectless_task_workspace(session_id).work_dir)
        config = getattr(getattr(adapter, "_instance", None), "deep_config", None)
        if cwd is None:
            cwd = _absolute_command_path(getattr(config, "cwd", None))
        if cwd is None:
            # These directories were selected by this session's host at build
            # time; Core's ambient CwdState may belong to a different session.
            cwd = project_root or _absolute_command_path(getattr(adapter, "_workspace_dir", None))
        if SESSION_MODEL_INFO_KEY not in metadata:
            # Build-time defaults may differ from this session's saved choice.
            # This slot is populated only after the native model is applied.
            snapshot = capture_runtime_model_info(getattr(adapter, "_active_request_model", None))
            if snapshot is not None:
                metadata[SESSION_MODEL_INFO_KEY] = snapshot
    elif cwd is None:
        cwd = project_root
    if "project_root" not in metadata and project_root is not None:
        metadata["project_root"] = project_root
    return SessionContext(session_id, cwd=cwd, metadata=metadata)


def _absolute_command_path(value: object) -> str | None:
    if not isinstance(value, (str, os.PathLike)):
        return None
    path = os.fspath(value)
    return path if path and os.path.isabs(path) else None


def command_origin(channel_id: str | None) -> CommandOrigin:
    """Translate a host-established channel without trusting client metadata."""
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
    adapter: Any, query: Any, session_id: str, mode: str, channel_id: str | None,
    native: Callable[..., Awaitable[dict[str, Any] | None]],
) -> dict[str, Any] | None:
    """Keep native payloads private while allowing argument and text policies."""
    from jiuwenswarm.extensions_v2.assembly import get_extension_bus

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
    context = _command_session_context(adapter, session_id, mode)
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
    return {"result_type": "text", "output": execution.output.text or "",
            "source": "extension", "slash_command": command, "display_level": "info"}


async def append_command_context(adapter: Any, session_id: str, notes: tuple[str, ...]) -> None:
    """Persist hidden user messages through the existing ContextEngine/Session."""
    from openjiuwen.core.foundation.llm import UserMessage
    from openjiuwen.core.single_agent import create_agent_session
    from jiuwenswarm.agents.harness.common.session_ops_service import resolve_live_agent_session
    from jiuwenswarm.server.runtime.session.kv_cache.kv_cache_application_runtime import get_kv_cache_runtime

    instance = getattr(adapter, "_instance", None)
    react = getattr(instance, "react_agent", None)
    engine = getattr(react, "context_engine", None)
    if engine is None:
        raise ServerCommandError("COMMAND_CONTEXT_UNAVAILABLE")
    context = engine.get_context(session_id=session_id)
    session = resolve_live_agent_session(instance, session_id)
    session = session or (context.get_session_ref() if context is not None else None)
    if session is None:
        cache = getattr(adapter, "_config_base_cache", None)
        session = create_agent_session(
            session_id=session_id, card=getattr(instance, "card", None),
            kv_cache_runtime=get_kv_cache_runtime(
                cache if isinstance(cache, dict) else None
            ),
        )
        await session.pre_run(inputs={})
    if context is None:
        config = getattr(react, "_config", None)
        context = await engine.create_context(session=session, processors=getattr(config, "context_processors", None))
    await context.add_messages([UserMessage(content=note) for note in notes])
    await engine.save_contexts(session)
    await session.commit()

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Session-local Web view of native shell tasks. No second task registry."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any
from uuid import uuid4

from agent_gateway.common.mode_matrix import deprecate_mode, is_single_agent_mode

from jiuwenswarm.common.host_services import send_runtime_push
from jiuwenswarm.common.request_identity import apply_routing_metadata, web_routing_identity
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.utils import mask_sensitive
from jiuwenswarm.server.runtime.session import background_task_history

logger = logging.getLogger(__name__)

# Mask local absolute paths and URL userinfo before shortening display strings.
_LOCAL_PATH = re.compile(r"""(?i)(?<![\w:/.])(?:[a-z]:[\\/]|\\\\|/(?!/))[^\s'"<>|]*""")
_QUOTED_PATH = re.compile(r"""(?i)(["'])(?:[a-z]:[\\/]|\\\\|/(?!/))[^"'\r\n]*""")
_URL_AUTH = re.compile(r"(://)[^/\s@]+@")
# Mask the whole value first. A generic key/value filter may mask only "Bearer" in a header.
_SHELL_SECRET = re.compile(
    r"""(?i)((?<![\w-])(?:[\w-]{0,64}(?:token|secret|password|passwd|pwd|(?:api|access|secret)[_-]?key"""
    r"""|authorization)|-[up]|--user)["']?(?:[ \t]*[=:][ \t]*|[ \t]+))"""
    r"""(?:(?:bearer|basic)[ \t]+)?(?:"[^"\r\n]*"?|'[^'\r\n]*'?|[^\s'";&|]+)"""
)


def _display(text: str | None) -> str | None:
    if not text:
        return None
    text = _SHELL_SECRET.sub(r"\1***", _URL_AUTH.sub(r"\1***@", text))
    text = _QUOTED_PATH.sub(r"\1[path]", text)
    return _LOCAL_PATH.sub("[path]", mask_sensitive(text))


def _task(task: Any) -> dict[str, Any]:
    """Allowlist snapshot fields. Never serialize the execution handle."""
    command = _display(task.command)
    command_label = command and task.label == task.command.partition("\n")[0][:60]
    label = command.partition("\n")[0][:60] if command_label else _display(task.label)
    status = getattr(task, "status", "running")
    finished = status != "running" and task.started_at is not None
    return {
        "task_id": task.task_id, "tool_name": task.tool_name,
        "label": label, "command": command,
        "status": status, "finished_at": task.started_at + task.elapsed_ms if finished else None,
        "started_at": task.started_at, "elapsed_ms": task.elapsed_ms,
        "exit_code": getattr(task, "exit_code", None),
        "error": _display(getattr(task, "error", None)),
        "output_excerpt": _display(getattr(task, "output_excerpt", None)),
        "truncated": getattr(task, "truncated", False),
    }


def _candidate(task: Any, now_ms: int) -> dict[str, Any]:
    return {
        "turn_id": task.origin_turn_id, "tool_call_id": task.tool_call_id, "tool_name": task.tool_name,
        "elapsed_ms": max(0, now_ms - task.started_at) if task.started_at is not None else 0,
        "background_hint_after_ms": getattr(task, "background_hint_after_ms", None),
    }


def supports_task_panel(mode: str | None) -> bool:
    canonical = deprecate_mode(mode or "agent")
    return canonical.startswith("agent.") and is_single_agent_mode(canonical)


def request_user(request: AgentRequest) -> str:
    return str(request.user_id or (request.metadata or {}).get("user_id") or "").strip()


class BackgroundTaskSession:
    """Bind only the owning Web identity and the already-started DeepAgent."""

    def __init__(self, agent: Any, request: AgentRequest) -> None:
        self.agent = agent
        self.session_id = request.session_id
        self.user_id = request_user(request)
        ref = request.agent_ref
        ref_id = ref.get("id") if isinstance(ref, dict) else getattr(ref, "id", None)
        self.agent_id = str(ref_id or "default")
        # A rebuilt DeepAgent can reuse both session_id and Core's local generation 0.
        self.generation = time.time_ns() // 1000
        self._route = apply_routing_metadata(
            {"app_id": (request.metadata or {}).get("app_id") or "default"},
            web_routing_identity(request.metadata),
        )
        self._route["user_id"] = self.user_id
        self._pushes: set[asyncio.Task] = set()
        self._saves: set[asyncio.Task] = set()
        self._history_lock = asyncio.Lock()
        agent.set_background_task_state_callback(self._on_change, allow_manual=True)

    def identity(self) -> dict[str, Any]:
        return {"session_id": self.session_id, "agent_id": self.agent_id, "run_generation": self.generation}

    def snapshot(self) -> dict[str, Any]:
        state = self.agent.list_background_tasks()
        snapshot = {**self.identity(), "tasks": [_task(task) for task in state.tasks]}
        # Restore the shortcut after a reconnect without broadcasting call IDs.
        if state.candidates:
            now_ms = time.time_ns() // 1_000_000
            snapshot["candidates"] = [_candidate(task, now_ms) for task in state.candidates]
        return snapshot

    def _on_change(self, change: Any) -> None:
        # Called on the execution loop. No network wait in the handoff or completion path.
        if change.kind == "task":
            save = asyncio.create_task(self._save_finished())
            self._saves.add(save)
            save.add_done_callback(self._saves.discard)
        push = asyncio.create_task(self._publish(change))
        self._pushes.add(push)
        push.add_done_callback(self._pushes.discard)

    async def _save_finished(self) -> None:
        try:
            # Read inside the lock so a queued save cannot replay a removed row.
            async with self._history_lock:
                finished = tuple(
                    _task(task) for task in self.agent.list_background_tasks().tasks
                    if getattr(task, "status", "running") != "running"
                )
                if finished:
                    await asyncio.to_thread(
                        background_task_history.update, self.session_id, self.user_id, self.agent_id,
                        finished=finished,
                    )
        except Exception:
            logger.exception("Could not save finished background tasks")

    async def remove_finished(self, task_id: str) -> bool:
        async with self._history_lock:
            removed = await asyncio.to_thread(
                background_task_history.update, self.session_id, self.user_id, self.agent_id, remove=task_id,
            )
            return self.agent.remove_background_task(task_id) or removed

    async def _publish(self, change: Any) -> None:
        try:
            if change.kind in {"candidate", "withdrawn"}:
                payload = {
                    **self.identity(), "event_type": "chat.tool_update",
                    "can_move_to_background": change.kind == "candidate",
                }
            else:
                # Custom WebChannel events preserve only session_id and content.
                payload = {
                    "event_type": "background_task.changed",
                    "content": json.dumps(self.identity()),
                }
            await send_runtime_push({
                "request_id": f"bg-state-{uuid4().hex}", "channel_id": "web",
                "session_id": self.session_id, "metadata": self._route, "payload": payload,
            })
        except Exception:
            logger.exception("Could not push a background task update")

    async def close(self) -> None:
        self.agent.set_background_task_state_callback(None)
        if self._saves:
            await asyncio.gather(*self._saves)
        pending = tuple(self._pushes)
        for push in pending:
            push.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

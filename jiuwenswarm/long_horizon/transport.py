# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Worker transport contract shared by the Long Horizon libraries.

The LH libraries issue every model call through one transport method::

    await worker.run(stage=..., prompt=..., workspace=..., output_dir=...,
                     read_only=..., schema=..., timeout_seconds=...,
                     session_id=..., tool_policy=...) -> WorkerResult

On the LH research branch the implementation spawned one native process per
role turn. Inside JiuwenSwarm the implementation is
:class:`jiuwenswarm.long_horizon.host.worker.SwarmflowWorker`, which runs the
turn as a native SwarmFlow worker. This module keeps the result type, the typed
errors and the tool-event normalizer the libraries depend on. They are copied
from ``long_horizon/worker.py`` of the LH branch (c7a6938) without semantic
changes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


@dataclass
class WorkerResult:
    """One completed role turn.

    Attributes:
        final_text: The worker's final message.
        events: Native-shaped ``chat.tool_call`` / ``chat.tool_result`` events
            of this turn only (see :func:`normalize_tool_events`).
        session_id: Logical session identity; pass it back as ``session_id``
            to continue the same conversation.
        usage: Token usage of this turn when known, else ``{}``.
        status: ``completed`` on success; failure statuses travel on errors.
        exit_code: ``0`` on success.
    """

    final_text: str
    events: list[dict]
    session_id: str
    usage: dict
    status: str
    exit_code: int


class WorkerError(RuntimeError):
    """Safe typed failure; detailed evidence remains in ``output_dir``."""

    def __init__(self, message: str, *, code: str, output_dir: Path,
                 result: WorkerResult | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.output_dir = output_dir
        self.result = result


class WorkerConfigurationError(WorkerError):
    """The requested turn is not allowed (bad policy, timeout or session)."""


class WorkerProtocolError(WorkerError):
    """The turn finished but violated the transport protocol."""


class WorkerExecutionError(WorkerError):
    """The turn failed while running."""


class WorkerTimeoutError(WorkerExecutionError):
    """The turn did not finish before its deadline."""


class WorkerBudgetExhaustedError(WorkerExecutionError):
    """The run's token budget was exhausted during the turn."""


class WorkerTransport(Protocol):
    """Structural type of the transport the LH libraries call."""

    async def run(self, *, stage: str, prompt: str, workspace: Path, output_dir: Path,
                  read_only: bool = False, schema: dict | None = None,
                  timeout_seconds: float | None = None, session_id: str | None = None,
                  tool_policy: str = "configured", reviewer_launch_policy: Any = None,
                  environment: dict[str, str] | None = None) -> WorkerResult:
        """Run one role turn."""


def _decode_object(text: str) -> dict:
    def pairs(items: list[tuple[str, Any]]) -> dict:
        result: dict = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def constant(_value: str) -> None:
        raise ValueError("non-finite JSON number")

    result = json.loads(text, object_pairs_hook=pairs, parse_constant=constant)
    if not isinstance(result, dict):
        raise ValueError("JSON object required")
    return result


def normalize_tool_events(events: list[dict]) -> list[dict]:
    """Expose only actually observed native tool records, with their provenance.

    Unknown success remains ``None``. The native stream rail emits ``success``
    when it can establish a structured result's outcome. An absent error field
    or a successful *overall* run does not establish successful tool execution.
    """
    normalized: list[dict] = []
    for event in events:
        kind = event.get("event_type")
        if event.get("type") != "event" or kind not in {"chat.tool_call", "chat.tool_result"}:
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        tag = "tool_call" if kind == "chat.tool_call" else "tool_result"
        info = payload.get(tag, payload)
        if not isinstance(info, dict):
            continue
        call_id = info.get("tool_call_id") or info.get("id")
        name = info.get("tool_name") or info.get("name")
        if not isinstance(call_id, str) or not call_id or not isinstance(name, str) or not name:
            continue
        record = {
            "type": tag, "call_id": call_id, "name": name,
            "native_sequence": event.get("sequence"),
            "provenance": {key: event.get(key) for key in
                           ("schema_version", "request_id", "session_id", "event_type", "sequence")},
        }
        if tag == "tool_call":
            args = info.get("arguments", info.get("args", {}))
            if isinstance(args, str):
                try:
                    args = _decode_object(args)
                except (ValueError, RecursionError):
                    continue
            if not isinstance(args, dict):
                continue
            record["arguments"] = args
        else:
            failure: bool | None = None
            # Contradictory success and failure flags are always a failure.
            if info.get("success") is False or info.get("is_error") is True or info.get("isError") is True:
                failure = True
            elif str(info.get("status", "")).lower() in {"error", "failed", "failure", "cancelled", "denied"}:
                failure = True
            elif info.get("error"):
                failure = True
            elif info.get("success") is True or info.get("is_error") is False or info.get("isError") is False:
                failure = False
            elif str(info.get("status", "")).lower() in {"success", "completed"}:
                failure = False
            record.update({
                "result": info.get("raw_output", info.get("result", info.get("content"))),
                "rendered_result": info.get("rendered_result"),
                "is_error": failure,
                "success": None if failure is None else not failure,
            })
        normalized.append(record)
    return normalized


__all__ = [
    "WorkerBudgetExhaustedError",
    "WorkerConfigurationError",
    "WorkerError",
    "WorkerExecutionError",
    "WorkerProtocolError",
    "WorkerResult",
    "WorkerTimeoutError",
    "WorkerTransport",
    "normalize_tool_events",
]

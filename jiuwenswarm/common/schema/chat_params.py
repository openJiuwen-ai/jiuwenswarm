# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bounded JSON values and the host-owned lifetime of chat parameters."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, TypeAlias

ChatParams: TypeAlias = Mapping[str, Mapping[str, Any]]
CHAT_PARAMS_MAX_BYTES = 16 * 1024
CHAT_PARAMS_MAX_DEPTH = 8
CHAT_PARAMS_RUN_KEY = "__jiuwenswarm_chat_params__"


class ChatParamsError(ValueError):
    """A parameter preparation failure with a stable public error code."""

    def __init__(self, code: str, reason: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.reason = reason
        self.detail_key = {
            "CHAT_PARAMS_INVALID": "chatParams.invalid",
            "CHAT_PARAMS_DENIED": "chatParams.denied",
            "CHAT_PARAMS_TIMEOUT": "chatParams.timeout",
            "CHAT_PARAMS_UNAVAILABLE": "chatParams.unavailable",
            "CHAT_PARAMS_INVALID_RESULT": "chatParams.invalidResult",
        }.get(code, "chatParams.invalid")


def _json_copy(value: object, depth: int, budget: list[int]) -> Any:
    budget[0] -= 1
    if depth > CHAT_PARAMS_MAX_DEPTH or budget[0] < 0:
        raise ChatParamsError("CHAT_PARAMS_INVALID")
    if isinstance(value, str) and len(value) > CHAT_PARAMS_MAX_BYTES:
        raise ChatParamsError("CHAT_PARAMS_INVALID")
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    if isinstance(value, Mapping):
        result = {}
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > CHAT_PARAMS_MAX_BYTES:
                raise ChatParamsError("CHAT_PARAMS_INVALID")
            result[key] = _json_copy(item, depth + 1, budget)
        return result
    if isinstance(value, (list, tuple)):
        return [_json_copy(item, depth + 1, budget) for item in value]
    raise ChatParamsError("CHAT_PARAMS_INVALID")


def encode_chat_params(value: object) -> str:
    """Validate the entire namespace map and detach it as bounded JSON."""
    if not isinstance(value, Mapping):
        raise ChatParamsError("CHAT_PARAMS_INVALID")
    for namespace, params in value.items():
        if not isinstance(namespace, str) or not namespace.strip() or not isinstance(params, Mapping):
            raise ChatParamsError("CHAT_PARAMS_INVALID")
    copied = _json_copy(value, 0, [CHAT_PARAMS_MAX_BYTES])
    try:
        encoded = json.dumps(copied, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        size = len(encoded.encode("utf-8"))
    except (ValueError, OverflowError) as exc:
        raise ChatParamsError("CHAT_PARAMS_INVALID") from exc
    if size > CHAT_PARAMS_MAX_BYTES:
        raise ChatParamsError("CHAT_PARAMS_INVALID")
    return encoded


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def freeze_chat_params(value: object) -> ChatParams:
    """Return a validated, deeply read-only, independent namespace map."""
    return _freeze(json.loads(encode_chat_params(value)))


@dataclass(slots=True)
class ChatParamsSnapshot:
    """One local request lease; copied requests share its revocation state."""

    request_id: str
    session_id: str
    channel_id: str
    _encoded: str = field(repr=False)
    _active: bool = field(default=True, repr=False)

    def matches(self, request: Any) -> bool:
        return (
            self._active
            and self.request_id == request.request_id
            and self.session_id == request.session_id
            and self.channel_id == request.channel_id
        )

    def copy_params(self) -> dict[str, Any]:
        """Read a detached map while the owning request is active."""
        if not self._active:
            raise RuntimeError("REQUEST_CONTEXT_REQUIRED")
        return json.loads(self._encoded)

    def read(self, request: Any) -> dict[str, Any]:
        return self.copy_params() if self.matches(request) else {}

    def close(self) -> None:
        self._active = False
        self._encoded = "{}"


def read_chat_params(request: Any) -> dict[str, Any]:
    """Read only a live host-created snapshot, never client metadata."""
    snapshot = getattr(request, "trusted_chat_params", None)
    return snapshot.read(request) if isinstance(snapshot, ChatParamsSnapshot) else {}


def release_chat_params(request: Any) -> None:
    snapshot = getattr(request, "trusted_chat_params", None)
    if isinstance(snapshot, ChatParamsSnapshot):
        snapshot.close()
    request.trusted_chat_params = None

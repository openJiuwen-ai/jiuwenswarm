# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Contract for namespaced extension method requests and JSON results."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import math
import re
from types import MappingProxyType
from typing import TypeAlias

from openjiuwen.core.events import ExtensionEventBus

from jiuwenswarm.extensions_v2.event_types.matching import match_pattern_subset

REQUEST_METHOD_EVENT = "request.method"
MAX_JSON_DEPTH = 32
MAX_JSON_NODES = 10_000
_METHOD = re.compile(r"[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z][A-Za-z0-9_-]*)+")
_ERROR_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
JsonValue: TypeAlias = str | int | float | bool | None | list["JsonValue"] | dict[str, "JsonValue"]


@dataclass(frozen=True, slots=True)
class RequestMethodInput:
    """Name and JSON arguments of one extension-defined operation."""

    method: str
    args: object = None

    def __post_init__(self) -> None:
        if not isinstance(self.method, str) or len(self.method) > 256 or _METHOD.fullmatch(self.method) is None:
            raise RequestMethodError("INVALID_METHOD")
        try:
            arguments = _freeze_json(copy_json(self.args))
        except (TypeError, ValueError, OverflowError, RecursionError):
            raise RequestMethodError("INVALID_METHOD_ARGS") from None
        object.__setattr__(self, "args", arguments)


class RequestMethodError(RuntimeError):
    """Expose a stable code and optional business message without traceback data."""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        self.message = message
        super().__init__(code)


def copy_json(value: object) -> JsonValue:
    """Copy bounded JSON data, including Core-frozen mappings and arrays.

    Raises:
        TypeError: An object or mapping key is outside the JSON data model.
        ValueError: Data is cyclic, non-finite, too deep, or contains too many nodes.
    """
    active: set[int] = set()
    nodes = 0

    def clone(item: object, depth: int) -> JsonValue:
        nonlocal nodes
        nodes += 1
        if depth > MAX_JSON_DEPTH or nodes > MAX_JSON_NODES:
            raise ValueError("method JSON exceeds structural limits")
        if item is None or isinstance(item, (str, bool)):
            return item
        if isinstance(item, int):
            return int(item)
        if isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError("method JSON requires finite numbers")
            return float(item)
        if not isinstance(item, (Mapping, list, tuple)):
            raise TypeError("method data must be JSON")
        identity = id(item)
        if identity in active:
            raise ValueError("method JSON cannot contain cycles")
        active.add(identity)
        try:
            if isinstance(item, Mapping):
                result = {}
                for key, child in item.items():
                    if not isinstance(key, str):
                        raise TypeError("method JSON object keys must be strings")
                    result[key] = clone(child, depth + 1)
                return result
            return [clone(child, depth + 1) for child in item]
        finally:
            active.remove(identity)

    return clone(value, 0)


def _freeze_json(value: JsonValue) -> object:
    """Keep a failed policy from mutating the original arguments in place."""
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze_json(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze_json(item) for item in value)
    return value


def normalize_request_input(method: str, args: object = None) -> RequestMethodInput:
    """Validate a qualified name and detach arguments before asynchronous dispatch."""
    return RequestMethodInput(method, args)


def valid_request_input(value: object) -> bool:
    from jiuwenswarm.extensions_v2.request_methods.dispatch import current_method_frame

    frame = current_method_frame()
    if frame is None or not isinstance(value, RequestMethodInput) or value.method != frame.method:
        return False
    try:
        normalize_request_input(value.method, value.args)
    except RequestMethodError:
        return False
    return True


def normalize_request_output(value: object) -> dict:
    """Accept exactly one success value or one structured business error."""
    if not isinstance(value, Mapping):
        raise RequestMethodError("INVALID_METHOD_RESULT")
    if set(value) == {"value"}:
        try:
            return {"value": copy_json(value["value"])}
        except (TypeError, ValueError, OverflowError, RecursionError):
            raise RequestMethodError("INVALID_METHOD_RESULT") from None
    if set(value) == {"error"}:
        error = value["error"]
        if isinstance(error, Mapping) and set(error) == {"code", "message"}:
            code, message = error["code"], error["message"]
            if (isinstance(code, str) and _ERROR_CODE.fullmatch(code) is not None
                    and isinstance(message, str) and 1 <= len(message.strip()) <= 512):
                return {"error": {"code": code, "message": message.strip()}}
    raise RequestMethodError("INVALID_METHOD_RESULT")


def valid_request_output(value: object) -> bool:
    try:
        normalize_request_output(value)
    except RequestMethodError:
        return False
    return True


def register_request_method_event(bus: ExtensionEventBus) -> None:
    from jiuwenswarm.extensions_v2.event_handlers.request_method import request_method_core

    bus.register_event_type(
        REQUEST_METHOD_EVENT, match_pattern_subset, request_method_core,
        input_validator=valid_request_input, output_validator=valid_request_output,
    )

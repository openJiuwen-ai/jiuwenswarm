# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Validation and byte-precise JSONL record encoding for PTC stores."""

from __future__ import annotations

import json
import math
from typing import Any

from jiuwenswarm.agents.harness.ptc.runtime.base import (
    PTCStoreError,
    PTCStoreErrorCode,
)


def validate_key(key: str, *, max_length: int = 256) -> str:
    if not isinstance(key, str) or not key:
        raise PTCStoreError(
            f"Invalid store key; expected 1-{max_length} characters without control characters",
            code=PTCStoreErrorCode.INVALID_INPUT,
            error_name="TypeError",
        )
    if len(key) > max_length or any(char in key for char in "\r\n\0"):
        raise PTCStoreError(
            f"Invalid store key; expected 1-{max_length} characters without control characters",
            code=PTCStoreErrorCode.INVALID_INPUT,
            error_name="TypeError",
        )
    return key


def normalize_desc(desc: str | None, *, max_chars: int = 1024) -> str | None:
    if desc is None:
        return None
    if not isinstance(desc, str):
        raise PTCStoreError(
            "Store description must be a string",
            code=PTCStoreErrorCode.INVALID_INPUT,
            error_name="TypeError",
        )
    return desc.replace("\r", " ").replace("\n", " ")[:max_chars]


def _reject_constant(value: str) -> Any:
    raise ValueError(f"non-standard JSON constant: {value}")


def validate_and_classify_json(value_json: str) -> tuple[str, int]:
    """Validate one complete standard JSON value and return its type and byte size."""
    if not isinstance(value_json, str):
        raise PTCStoreError(
            "Store value must be JSON text",
            code=PTCStoreErrorCode.INVALID_INPUT,
            error_name="TypeError",
        )
    try:
        value = json.loads(value_json, parse_constant=_reject_constant)
    except (TypeError, ValueError) as exc:
        raise PTCStoreError(
            f"Store value must be one complete standard JSON value: {exc}",
            code=PTCStoreErrorCode.INVALID_INPUT,
            error_name="TypeError",
        ) from exc
    value_type = (
        "null"
        if value is None
        else "Boolean"
        if isinstance(value, bool)
        else "Number"
        if isinstance(value, (int, float)) and not isinstance(value, bool)
        else "String"
        if isinstance(value, str)
        else "Array"
        if isinstance(value, list)
        else "Object"
        if isinstance(value, dict)
        else "Unknown"
    )
    if value_type == "Unknown" or isinstance(value, float) and not math.isfinite(value):
        raise PTCStoreError(
            "Store value must be standard JSON",
            code=PTCStoreErrorCode.INVALID_INPUT,
            error_name="TypeError",
        )
    return value_type, len(value_json.encode("utf-8"))


def encode_set_record(
    *,
    seq: int,
    run_id: str,
    key: str,
    value_json: str,
    desc: str,
    timestamp: float,
) -> tuple[bytes, int, int]:
    prefix = json.dumps(
        {
            "op": "set",
            "seq": seq,
            "run_id": run_id,
            "key": key,
            "type": validate_and_classify_json(value_json)[0],
            "desc": desc,
            "ts": timestamp,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")[:-1] + b',"value":'
    value_bytes = value_json.encode("utf-8")
    line = prefix + value_bytes + b"}\n"
    value_offset = len(prefix)
    return line, value_offset, len(value_bytes)


__all__ = [
    "encode_set_record",
    "normalize_desc",
    "validate_and_classify_json",
    "validate_key",
]

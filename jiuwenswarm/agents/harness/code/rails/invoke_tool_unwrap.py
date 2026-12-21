# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unwrap invoke_tool so plan/confirm guards still see the inner tool."""

from __future__ import annotations

import json
from typing import Any


def _as_mapping(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def unwrap_invoke_tool_target(tool_name: str, tool_args: Any) -> tuple[str, Any]:
    """Return the inner tool name and arguments when the outer call is invoke_tool."""
    name = str(tool_name or "").strip()
    if name != "invoke_tool":
        return name, tool_args
    payload = _as_mapping(tool_args)
    if payload is None:
        return name, tool_args
    inner_name = str(payload.get("tool_name") or "").strip()
    if not inner_name:
        return name, tool_args
    inner_args = payload.get("arguments")
    parsed_inner = _as_mapping(inner_args)
    if parsed_inner is not None:
        inner_args = parsed_inner
    elif inner_args is None:
        inner_args = {}
    return inner_name, inner_args


class InvokeToolRewrite:
    """Temporarily rewrite a callback context to the inner invoke_tool target."""

    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx
        self._inputs = getattr(ctx, "inputs", None)
        self._tool_call = getattr(self._inputs, "tool_call", None) if self._inputs is not None else None
        self._original_name = getattr(self._inputs, "tool_name", "") if self._inputs is not None else ""
        self._original_args = getattr(self._inputs, "tool_args", None) if self._inputs is not None else None
        self._original_call_name = getattr(self._tool_call, "name", None)
        self._original_call_args = getattr(self._tool_call, "arguments", None)
        self.rewritten = False
        self.inner_name = str(self._original_name or "")
        self.inner_args = self._original_args

    def apply(self) -> None:
        if self._inputs is None:
            return
        fallback_args = getattr(self._tool_call, "arguments", None)
        raw_args = self._original_args if self._original_args is not None else fallback_args
        inner_name, inner_args = unwrap_invoke_tool_target(self._original_name, raw_args)
        self.inner_name = inner_name
        self.inner_args = inner_args
        if str(self._original_name or "").strip() != "invoke_tool" or inner_name == "invoke_tool":
            return
        self._inputs.tool_name = inner_name
        self._inputs.tool_args = inner_args
        if self._tool_call is not None:
            self._tool_call.name = inner_name
            self._tool_call.arguments = inner_args
        self.rewritten = True

    def restore(self) -> None:
        if not self.rewritten or self._inputs is None:
            return
        self._inputs.tool_name = self._original_name
        self._inputs.tool_args = self._original_args
        if self._tool_call is not None:
            self._tool_call.name = self._original_call_name
            self._tool_call.arguments = self._original_call_args
        self.rewritten = False

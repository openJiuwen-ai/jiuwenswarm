# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host-side registered Python async sub-call bridge for PTC scripts.

Invoked directly as a pre-registered Python async handler when JS executes
``await tools.<name>(args)``.

Key guarantees:
- Enforces per-run concurrency semaphore (default 8).
- Blocks Class A outer-only tools (``run_code``, ``wait_code``, user interaction
  & delivery, subagent delegation family, multimodal family, ClientTools) both
  on direct ``tools.<name>`` and via ``tools.tool_call({ name, args })``.
- P0 fail-closed guard (INV-03): if any sub-call unexpectedly triggers ``ASK`` /
  ``ToolInterruptException``, converts it immediately to
  ``PTCSubCallError(code="APPROVAL_REQUIRED_UNSUPPORTED")`` and NEVER raises
  ``ToolInterruptException`` to replay the outer script.
- Reserves clean seams for P2 ``PermissionFutureHolder`` in-place approval and
  future multimodal attachment pass-through.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Collection, Mapping
from contextvars import ContextVar
import json
import logging
import time
from typing import Any

from jiuwenswarm.agents.harness.ptc.declarations import (
    PTC_HIGH_FREQ_DIRECT_SET,
    PTC_OUTER_DIRECT_TOOLS,
    is_outer_direct_tool,
)
from jiuwenswarm.agents.harness.ptc.runtime.base import (
    PTCSubCallError,
    ToolCallErrorCode,
)
from jiuwenswarm.agents.harness.ptc.transformer import PTCActivityTransformer

logger = logging.getLogger(__name__)

# ContextVar populated while a PTC sub-call executes (seam for P2 PermissionFutureHolder).
PTC_ACTIVE_SUBCALL_CONTEXT: ContextVar[dict[str, Any] | None] = ContextVar(
    "ptc_active_subcall_context",
    default=None,
)

SubCallExecutor = Callable[[str, dict[str, Any]], Awaitable[Any]]


def _is_interrupt_or_ask_exception(exc: BaseException) -> bool:
    """Detect ToolInterruptException / AbortError(cause=ToolInterruptException) without tight coupling."""
    visited: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in visited:
        visited.add(id(cur))
        cls_name = type(cur).__name__
        if cls_name in {"ToolInterruptException", "PermissionInterruptError", "ApprovalRequiredError"}:
            return True
        if getattr(cur, "code", None) in {"APPROVAL_REQUIRED", "ASK", "TOOL_INTERRUPT"}:
            return True
        cur = getattr(cur, "cause", None) or cur.__cause__ or cur.__context__
    return False


def _is_permission_denied_exception(exc: BaseException) -> bool:
    cls_name = type(exc).__name__
    if cls_name in {"PermissionError", "ToolPermissionDeniedError"}:
        return True
    if getattr(exc, "code", None) in {"PERMISSION_DENIED", "DENIED"}:
        return True
    return False


def _is_plan_blocked_exception(exc: BaseException) -> bool:
    return getattr(exc, "code", None) in {"PLAN_MODE_BLOCKED", "PLAN_READONLY"}


_LOCAL_MCP_TOOL_NAMES = frozenset(
    {"mcp_exec_command", "mcp_fetch_webpage", "mcp_free_search", "mcp_paid_search"}
)


def _is_mcp_tool_name(tool_name: str) -> bool:
    """Recognize model-facing MCP tools without importing AgentCore types."""
    normalized = str(tool_name or "").strip().lower()
    return normalized.startswith(("mcp_", "mcp__")) and normalized not in _LOCAL_MCP_TOOL_NAMES


def _decode_json_text(value: str) -> Any:
    """Decode JSON object/array text while preserving ordinary text results."""
    stripped = value.strip()
    if not stripped or stripped[0] not in "[{":
        return value
    try:
        decoded = json.loads(stripped)
    except (TypeError, ValueError):
        return value
    return decoded if isinstance(decoded, (dict, list)) else value


def _mcp_content_to_business_result(content: Any) -> Any:
    """Project MCP content blocks to their business value, dropping transport metadata."""
    if isinstance(content, str):
        return _decode_json_text(content)
    if isinstance(content, Mapping):
        text = content.get("text")
        if isinstance(text, str):
            return _decode_json_text(text)
        data = content.get("data")
        if data is not None:
            return data
        return dict(content)
    if not isinstance(content, (list, tuple)):
        text = getattr(content, "text", None)
        if isinstance(text, str):
            return _decode_json_text(text)
        data = getattr(content, "data", None)
        return data if data is not None else content

    values: list[Any] = []
    for block in content:
        if isinstance(block, Mapping):
            block_type = str(block.get("type") or "").lower()
            if block_type == "text" or "text" in block:
                values.append(_mcp_content_to_business_result(block.get("text", block)))
            elif "data" in block:
                values.append(block["data"])
            else:
                values.append(dict(block))
            continue
        block_type = str(getattr(block, "type", "")).lower()
        if block_type == "text" or getattr(block, "text", None) is not None:
            values.append(_mcp_content_to_business_result(getattr(block, "text", block)))
        elif getattr(block, "data", None) is not None:
            values.append(getattr(block, "data"))
        else:
            values.append(block)
    if len(values) == 1:
        return values[0]
    if all(isinstance(item, str) for item in values):
        return "\n\n".join(values)
    return values


def _mcp_error_message(result: Any) -> str:
    error = result.get("error") if isinstance(result, Mapping) else getattr(result, "error", None)
    if isinstance(error, Mapping):
        error = error.get("message") or error.get("error")
    if error:
        return str(error)
    content = result.get("content") if isinstance(result, Mapping) else getattr(result, "content", None)
    projected = _mcp_content_to_business_result(content)
    if projected:
        return str(projected)
    return "MCP tool reported an error."


def _unwrap_tool_result(
    result: Any,
    *,
    tool_name: str = "",
    _mcp_envelope_depth: int = 0,
) -> Any:
    """Return a JSON business value, never an MCP/AgentCore transport envelope.

    MCP tools are identified by their model-facing ``mcp_`` name.  Only their
    outer ``result``/``content``/``structuredContent`` envelope is projected;
    ordinary tools keep their existing ``ToolOutput.data`` shape.  Limiting
    ``result`` unwrapping to one level also preserves a legitimate business
    object whose own field is named ``result``.
    """
    if result is None:
        return None
    if isinstance(result, str):
        return _decode_json_text(result) if _is_mcp_tool_name(tool_name) else result
    if isinstance(result, (int, float, bool, list, tuple)):
        return result
    if isinstance(result, Mapping):
        mcp_hint = _is_mcp_tool_name(tool_name)
        is_error = result.get("isError", result.get("is_error"))
        if mcp_hint and is_error is True:
            raise PTCSubCallError(
                _mcp_error_message(result),
                code=ToolCallErrorCode.TOOL_EXECUTION_ERROR,
                tool_name=tool_name,
            )
        if mcp_hint and "structuredContent" in result and result.get("structuredContent") is not None:
            return _unwrap_tool_result(
                result["structuredContent"],
                tool_name=tool_name,
                _mcp_envelope_depth=1,
            )
        if mcp_hint and "structured_content" in result and result.get("structured_content") is not None:
            return _unwrap_tool_result(
                result["structured_content"],
                tool_name=tool_name,
                _mcp_envelope_depth=1,
            )
        if "result" in result and mcp_hint and _mcp_envelope_depth == 0:
            return _unwrap_tool_result(
                result["result"],
                tool_name=tool_name,
                _mcp_envelope_depth=1,
            )
        if mcp_hint and "content" in result and _mcp_envelope_depth == 0:
            return _mcp_content_to_business_result(result["content"])
        return result

    # MCP CallToolResult-like objects expose these fields directly.  Handle
    # them before generic ``model_dump`` so structuredContent wins over text.
    if _is_mcp_tool_name(tool_name) and (
        hasattr(result, "isError") or hasattr(result, "structuredContent")
    ):
        if getattr(result, "isError", False) is True:
            raise PTCSubCallError(
                _mcp_error_message(result),
                code=ToolCallErrorCode.TOOL_EXECUTION_ERROR,
                tool_name=tool_name,
            )
        structured = getattr(result, "structuredContent", None)
        if structured is not None:
            return _unwrap_tool_result(structured, tool_name=tool_name, _mcp_envelope_depth=1)
        return _mcp_content_to_business_result(getattr(result, "content", None))

    # AgentCore ToolOutput(success, data, error)
    if hasattr(result, "success") and hasattr(result, "data"):
        success = getattr(result, "success")
        if success is False:
            err = getattr(result, "error", None) or "Tool execution failed"
            code = getattr(result, "code", None) or ToolCallErrorCode.TOOL_EXECUTION_ERROR
            raise PTCSubCallError(str(err), code=code)
        return _unwrap_tool_result(
            getattr(result, "data"),
            tool_name=tool_name,
            _mcp_envelope_depth=_mcp_envelope_depth,
        )
    if hasattr(result, "model_dump") and callable(result.model_dump):
        return _unwrap_tool_result(
            result.model_dump(),
            tool_name=tool_name,
            _mcp_envelope_depth=_mcp_envelope_depth,
        )
    return str(result)


class PTCSubCallBridge:
    """Per-run registered Python async handler routing ``tools.*`` to host tools."""

    def __init__(
        self,
        *,
        run_id: str,
        description: str,
        parent_tool_call_id: str,
        allowed_tool_names: Collection[str],
        executor: SubCallExecutor,
        session_id: str = "",
        transformer: PTCActivityTransformer | None = None,
        max_concurrency: int = 8,
        permission_future_holder: Any = None,  # P2 seam (None in P0)
    ) -> None:
        self._run_id = run_id
        self._description = description
        self._parent_tool_call_id = parent_tool_call_id
        self._session_id = session_id
        self._allowed_tool_names = frozenset(allowed_tool_names)
        self._executor = executor
        self._transformer = transformer
        self._max_concurrency = max(1, int(max_concurrency))
        self._semaphore = asyncio.Semaphore(self._max_concurrency)
        self._permission_future_holder = permission_future_holder
        self._subcall_counter = 0
        self._active_count = 0
        self._peak_concurrency = 0
        # Reserved slot for future multimodal attachments pass-through.
        self._reserved_multimodal_attachments: list[Any] = []

    @property
    def subcall_count(self) -> int:
        return self._subcall_counter

    @property
    def peak_concurrency(self) -> int:
        return self._peak_concurrency

    def _validate_target_tool(self, tool_name: str) -> None:
        if not tool_name or is_outer_direct_tool(tool_name) or tool_name in PTC_OUTER_DIRECT_TOOLS:
            raise PTCSubCallError(
                f"Tool '{tool_name}' is not callable inside PTC scripts.",
                code=ToolCallErrorCode.TOOL_NOT_FOUND,
                tool_name=tool_name,
            )
        if tool_name not in self._allowed_tool_names:
            raise PTCSubCallError(
                f"Tool '{tool_name}' is not registered in this PTC session.",
                code=ToolCallErrorCode.TOOL_NOT_FOUND,
                tool_name=tool_name,
            )

    async def invoke_tool(
        self,
        tool_name: str,
        args: dict[str, Any] | None,
        *,
        call_id: str = "",
    ) -> Any:
        """Pre-registered Python async handler called by ``InProcessV8Session``."""
        if args is None:
            args = {}
        if not isinstance(args, Mapping):
            raise PTCSubCallError(
                "Tool arguments must be a dictionary/object.",
                code=ToolCallErrorCode.INVALID_ARGUMENTS,
                tool_name=tool_name,
            )

        actual_tool_name = tool_name
        actual_args: dict[str, Any] = dict(args)

        # Enforce identical guard for `tools.tool_call({ name, args })`.
        if tool_name == "tool_call":
            target = str(actual_args.get("name") or "").strip()
            inner_args = actual_args.get("args")
            if not target:
                raise PTCSubCallError(
                    "tool_call requires a non-empty 'name' field.",
                    code=ToolCallErrorCode.INVALID_ARGUMENTS,
                    tool_name="tool_call",
                )
            if inner_args is None:
                inner_args = {}
            if not isinstance(inner_args, Mapping):
                raise PTCSubCallError(
                    "tool_call 'args' must be an object.",
                    code=ToolCallErrorCode.INVALID_ARGUMENTS,
                    tool_name=target,
                )
            self._validate_target_tool(target)
            actual_tool_name = target
            actual_args = dict(inner_args)
        else:
            self._validate_target_tool(actual_tool_name)

        self._subcall_counter += 1
        step_index = self._subcall_counter
        sub_call_id = call_id or f"sub_{step_index:04d}"

        async with self._semaphore:
            self._active_count += 1
            if self._active_count > self._peak_concurrency:
                self._peak_concurrency = self._active_count
            started = time.monotonic()

            if self._transformer is not None:
                await self._transformer.emit_activity(
                    run_id=self._run_id,
                    parent_tool_call_id=self._parent_tool_call_id,
                    kind="subcall_start",
                    sub_call_id=sub_call_id,
                    sub_call_index=step_index,
                    tool_name=actual_tool_name,
                    arguments_summary=actual_args,
                )

            token = PTC_ACTIVE_SUBCALL_CONTEXT.set(
                {
                    "run_id": self._run_id,
                    "description": self._description,
                    "sub_call_id": sub_call_id,
                    "sub_call_index": step_index,
                    "tool_name": actual_tool_name,
                    "in_place": self._permission_future_holder is not None,
                    "permission_future_holder": self._permission_future_holder,
                }
            )
            shell_sid_token = None
            reset_shell_sid = None
            if self._session_id:
                try:
                    from openjiuwen.core.sys_operation.shell_process_registry import (
                        reset_shell_session_id,
                        set_shell_session_id,
                    )

                    shell_sid_token = set_shell_session_id(self._session_id)
                    reset_shell_sid = reset_shell_session_id
                except Exception:  # noqa: BLE001 - optional registry
                    pass
            status = "succeeded"
            result_summary: Any = ""
            try:
                if tool_name == "tool_call" and actual_tool_name not in PTC_HIGH_FREQ_DIRECT_SET:
                    # The core wrapper checks the session's search authorization and
                    # schema fingerprint before dispatching the deferred target.
                    raw_result = await self._executor(
                        "tool_call", {"name": actual_tool_name, "args": actual_args}
                    )
                    if getattr(raw_result, "success", None) is True:
                        payload = getattr(raw_result, "data", None)
                        if isinstance(payload, Mapping) and "result" in payload:
                            raw_result = payload["result"]
                else:
                    raw_result = await self._executor(actual_tool_name, actual_args)
                unwrapped = _unwrap_tool_result(raw_result, tool_name=actual_tool_name)
                if isinstance(unwrapped, str) and unwrapped.lstrip().startswith("[ERROR]:"):
                    raise PTCSubCallError(
                        unwrapped.strip(),
                        code=ToolCallErrorCode.TOOL_EXECUTION_ERROR,
                        tool_name=actual_tool_name,
                        retryable=False,
                    )
                result_summary = unwrapped
                return unwrapped
            except asyncio.CancelledError:
                status = "aborted"
                result_summary = "Sub-call aborted"
                raise
            except PTCSubCallError as exc:
                status = (
                    "rejected"
                    if exc.code
                    in {
                        ToolCallErrorCode.PERMISSION_DENIED.value,
                        ToolCallErrorCode.USER_REJECTED.value,
                        ToolCallErrorCode.APPROVAL_REQUIRED_UNSUPPORTED.value,
                        ToolCallErrorCode.PLAN_MODE_BLOCKED.value,
                    }
                    else "failed"
                )
                result_summary = str(exc)
                raise
            except Exception as exc:  # noqa: BLE001
                if _is_interrupt_or_ask_exception(exc):
                    # INV-03 P0 fail-closed: NEVER let ToolInterruptException replay the script.
                    status = "rejected"
                    msg = (
                        f"Tool '{actual_tool_name}' triggered an interactive approval prompt "
                        "which is unsupported in PTC P0 mode (requires full_access)."
                    )
                    result_summary = msg
                    raise PTCSubCallError(
                        msg,
                        code=ToolCallErrorCode.APPROVAL_REQUIRED_UNSUPPORTED,
                        tool_name=actual_tool_name,
                        retryable=False,
                    ) from exc
                if _is_plan_blocked_exception(exc):
                    status = "rejected"
                    result_summary = str(exc)
                    raise PTCSubCallError(
                        str(exc),
                        code=ToolCallErrorCode.PLAN_MODE_BLOCKED,
                        tool_name=actual_tool_name,
                        retryable=False,
                    ) from exc
                if _is_permission_denied_exception(exc):
                    status = "rejected"
                    result_summary = str(exc)
                    raise PTCSubCallError(
                        str(exc),
                        code=ToolCallErrorCode.PERMISSION_DENIED,
                        tool_name=actual_tool_name,
                        retryable=False,
                    ) from exc
                status = "failed"
                result_summary = str(exc) or type(exc).__name__
                raise PTCSubCallError(
                    result_summary,
                    code=ToolCallErrorCode.TOOL_EXECUTION_ERROR,
                    tool_name=actual_tool_name,
                    retryable=False,
                ) from exc
            finally:
                if shell_sid_token is not None and reset_shell_sid is not None:
                    reset_shell_sid(shell_sid_token)
                PTC_ACTIVE_SUBCALL_CONTEXT.reset(token)
                self._active_count -= 1
                duration_ms = int((time.monotonic() - started) * 1000)
                if self._transformer is not None:
                    await self._transformer.emit_activity(
                        run_id=self._run_id,
                        parent_tool_call_id=self._parent_tool_call_id,
                        kind="subcall_end",
                        status=status,
                        sub_call_id=sub_call_id,
                        sub_call_index=step_index,
                        tool_name=actual_tool_name,
                        result_summary=result_summary,
                        duration_ms=duration_ms,
                    )


__all__ = [
    "PTCSubCallBridge",
    "PTC_ACTIVE_SUBCALL_CONTEXT",
    "SubCallExecutor",
]

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Reference host-gated component pattern using the JiuwenSwarm Python Process SDK.

Demonstrates embedding `jiuwenswarm-process` as a replaceable, untrusted reasoning
component inside a deterministic host:
- Explicit per-tool denial (`run_shell`, `write_file`, `edit_file`: `deny`) paired
  with a narrow `agent.tools` allowlist
- Read-only deterministic `host_tools` callback owned by the host
- Strict `output_schema` plus independent host-side invariant verification (fail-closed)
"""

from __future__ import annotations

import ast
import asyncio
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from jiuwenswarm_sdk import Client

PROPOSAL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["hypothesis", "expression", "horizon_days"],
    "properties": {
        "hypothesis": {"type": "string", "minLength": 5},
        "expression": {"type": "string", "minLength": 3},
        "horizon_days": {"type": "integer", "minimum": 1, "maximum": 60},
    },
    "additionalProperties": False,
}

HOST_TOOLS: list[dict[str, Any]] = [
    {
        "name": "lookup_metric",
        "description": "Read a precomputed deterministic metric from the host store.",
        "input_schema": {
            "type": "object",
            "required": ["key"],
            "properties": {"key": {"type": "string"}},
        },
    }
]


@dataclass(frozen=True)
class GateOutcome:
    accepted: bool
    payload: dict[str, Any] | None
    errors: tuple[str, ...]
    host_tool_calls: tuple[str, ...]
    status: str


_ALLOWED_FUNCS = frozenset({"cs_rank", "ts_mean", "ts_std"})
_ALLOWED_VARS = frozenset({"ret", "rel_ret"})
_ALLOWED_AST_NODES = (
    ast.Expression,
    ast.BinOp,
    ast.UnaryOp,
    ast.Call,
    ast.Name,
    ast.Constant,
    ast.Load,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.UAdd,
    ast.USub,
)


def _validate_expression(expr: str) -> list[str]:
    """Fail-closed allowlist check for arithmetic expressions over approved names."""
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        return ["expression is not a valid arithmetic expression"]

    call_funcs = {node.func for node in ast.walk(tree) if isinstance(node, ast.Call)}
    unknown: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_AST_NODES):
            return [f"expression uses disallowed syntax: {type(node).__name__}"]
        if isinstance(node, ast.Constant) and (
            isinstance(node.value, bool) or not isinstance(node.value, (int, float))
        ):
            return ["expression constants must be numeric"]
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name):
                return ["expression call target must be a function name"]
            if node.func.id not in _ALLOWED_FUNCS:
                unknown.add(node.func.id)
        elif (
            isinstance(node, ast.Name)
            and node not in call_funcs
            and node.id not in _ALLOWED_VARS
        ):
            unknown.add(node.id)
    if unknown:
        return [f"expression uses unexpected identifiers: {sorted(unknown)}"]
    return []


def default_invariant_check(payload: Any) -> list[str]:
    """Verify required fields and allowlisted expressions independently of the model."""
    if not isinstance(payload, dict):
        return ["output must be a JSON object"]
    errors: list[str] = []
    hyp = payload.get("hypothesis")
    expr = payload.get("expression")
    horizon = payload.get("horizon_days")
    if not isinstance(hyp, str) or len(hyp.strip()) < 5:
        errors.append("hypothesis must be a string with at least 5 characters")
    if not isinstance(expr, str) or len(expr.strip()) < 3:
        errors.append("expression must be a non-empty string")
    else:
        errors.extend(_validate_expression(expr))
    if type(horizon) is not int or not (1 <= horizon <= 60):
        errors.append("horizon_days must be an integer in [1, 60]")
    return errors


async def run_host_gated_component(
    client: Client,
    *,
    prompt: str,
    metric_store: Mapping[str, Any],
    invariant_check: Callable[[Any], list[str]] = default_invariant_check,
    max_turns: int = 3,
    timeout_seconds: float = 90.0,
    deadline_seconds: float = 120.0,
) -> GateOutcome:
    """Execute one bounded Process CLI run and fail closed on schema/invariant failure."""
    called_tools: list[str] = []

    async def on_tool_call(event: dict[str, Any]) -> Any:
        payload = event.get("payload") or {}
        name = str(payload.get("name") or "")
        args = payload.get("arguments") or {}
        called_tools.append(name)
        if name != "lookup_metric":
            raise ValueError(f"unexpected host tool: {name}")
        key = str(args.get("key") or "")
        return {"key": key, "found": key in metric_store, "value": metric_store.get(key)}

    request: dict[str, Any] = {
        "input": prompt,
        "mode": "agent.work.normal",
        "agent": {
            "name": "host-gated-proposer",
            "instructions": "Use only lookup_metric and return one valid JSON object.",
            "tools": ["lookup_metric"],
        },
        "host_tools": HOST_TOOLS,
        "output_schema": PROPOSAL_SCHEMA,
        "max_turns": max_turns,
        "timeout_seconds": timeout_seconds,
        "permissions": {
            "tools": {"run_shell": "deny", "write_file": "deny", "edit_file": "deny"},
        },
    }
    result = await client.run(
        request,
        on_tool_call=on_tool_call,
        deadline_seconds=deadline_seconds,
    )
    status = str(result.get("status") or "unknown")
    if status != "completed" or result.get("exit_code") != 0:
        err = result.get("error") or {}
        return GateOutcome(
            accepted=False,
            payload=None,
            errors=(f"child_failed:{err.get('code', status)}",),
            host_tool_calls=tuple(called_tools),
            status=status,
        )
    candidate = result.get("output_json")
    if candidate is None and isinstance(result.get("output"), str):
        try:
            candidate = json.loads(result["output"])
        except json.JSONDecodeError as exc:
            return GateOutcome(
                accepted=False,
                payload=None,
                errors=(f"invalid_json:{exc.msg}",),
                host_tool_calls=tuple(called_tools),
                status=status,
            )
    errors = invariant_check(candidate)
    return GateOutcome(
        accepted=not errors,
        payload=candidate if not errors else None,
        errors=tuple(errors),
        host_tool_calls=tuple(called_tools),
        status=status,
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logger = logging.getLogger(__name__)

    async def _demo() -> None:
        sdk = Client()
        outcome = await run_host_gated_component(
            sdk,
            prompt="Inspect volatility_20d via lookup_metric and propose one causal hypothesis.",
            metric_store={"volatility_20d": 0.142},
        )
        logger.info("%s", json.dumps(outcome.__dict__, indent=2))

    asyncio.run(_demo())

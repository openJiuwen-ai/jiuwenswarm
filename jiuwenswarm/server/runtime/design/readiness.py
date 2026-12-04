# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Shared readiness checks for partial design triggers.

A single-node / cascade trigger reuses the ancestors' existing output and never
re-executes them. When a generating ancestor has produced nothing (typically:
the graph has never run), every entry point — the leader ``swarmflow`` tool,
``designer_node_run``, and the canvas run button — must refuse before arming a
run. ``GraphScriptCompiler`` keeps the same check as the final safety net.
"""

from __future__ import annotations

import json
from typing import Any

from jiuwenswarm.common.schema.designer_graph import DesignerExecutionGraph
from jiuwenswarm.server.runtime.design.graph_compiler import unready_upstream_nodes

NEEDS_FULL_RUN = "NEEDS_FULL_RUN"
BAD_REQUEST = "BAD_REQUEST"


class UpstreamNotReadyError(RuntimeError):
    """A partial trigger cannot inline a generating ancestor's output."""

    code = NEEDS_FULL_RUN

    def __init__(self, missing: list[str]) -> None:
        self.missing_upstream = sorted({str(node_id) for node_id in missing})
        self.suggested_args: dict[str, Any] = {"cascade": False}
        super().__init__(
            "upstream not ready: "
            + ", ".join(self.missing_upstream)
            + ". A single-node or cascade run only reuses existing upstream "
            "output and never re-executes it; run the whole graph first "
            "(swarmflow without node_id), then rerun the node."
        )


def run_node_states(graph: DesignerExecutionGraph, store: Any) -> dict[str, Any]:
    """The graph's lifelong run node states ({} before the first trigger)."""
    run_id = str(
        (graph.get("metadata") or {}).get("team_design_run_id") or ""
    ).strip()
    run = store.get_run(run_id) if run_id else None
    return (run or {}).get("node_states") or {}


def assert_partial_run_ready(
    graph: DesignerExecutionGraph | None,
    store: Any,
    *,
    node_ids: list[str] | None,
    cascade: bool = False,
) -> None:
    """Raise ``UpstreamNotReadyError`` when a partial trigger has no upstream output."""
    if graph is None or node_ids is None:
        return
    missing = unready_upstream_nodes(
        graph,
        run_node_states(graph, store),
        node_ids=node_ids,
        cascade=cascade,
    )
    if missing:
        raise UpstreamNotReadyError(missing)


def refusal_payload(
    *,
    code: str,
    message: str,
    missing_upstream: list[str] | None = None,
    suggested_args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Machine-readable refusal shared by the tool and the canvas entry point."""
    payload: dict[str, Any] = {"ok": False, "code": code, "message": message}
    if missing_upstream is not None:
        payload["missing_upstream"] = list(missing_upstream)
    if suggested_args is not None:
        payload["suggested_args"] = dict(suggested_args)
    return payload


def is_refusal(result: str) -> bool:
    """True when a tool result is one of the structured refusals above."""
    try:
        payload = json.loads(result)
    except (TypeError, ValueError):
        return False
    return isinstance(payload, dict) and payload.get("ok") is False


__all__ = [
    "BAD_REQUEST",
    "NEEDS_FULL_RUN",
    "UpstreamNotReadyError",
    "assert_partial_run_ready",
    "is_refusal",
    "refusal_payload",
    "run_node_states",
]

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Throttled node activity updates for Designer cards."""

from __future__ import annotations

import threading
from typing import Any, Callable

from jiuwenswarm.common.schema.designer_graph import (
    DesignerExecutionRun,
    apply_node_activity,
    node_pipeline,
    utc_now_ms,
)

_PIPELINE_STAGE_TEXT = {
    "brief": "writing the brief",
    "character": "generating character image",
    "scene": "generating scene image",
    "storyboard": "building the storyboard",
    "clip": "generating clip video",
    "compose": "composing the film",
    "speech": "generating speech",
    "music": "generating music",
    "image": "generating image",
    "video": "generating video",
    "audio": "generating audio",
    "text": "writing text",
    "table": "filling the table",
}


def stage_text_for_node(node: dict[str, Any] | None) -> str:
    pipeline = ""
    if isinstance(node, dict):
        try:
            pipeline = str(node_pipeline(node) or "").strip()
        except Exception:  # noqa: BLE001
            pipeline = str((node.get("config") or {}).get("pipeline") or "")
        if not pipeline:
            pipeline = str(node.get("type") or "").strip()
    return _PIPELINE_STAGE_TEXT.get(pipeline, "working")

PublishFn = Callable[[DesignerExecutionRun, str | None], None]

_THROTTLE_MS = 320
_lock = threading.Lock()
_last_publish_at: dict[tuple[str, str], int] = {}


def should_publish(run_id: str, node_id: str, *, now: int | None = None, force: bool = False) -> bool:
    stamp = now if isinstance(now, int) else utc_now_ms()
    key = (str(run_id or ""), str(node_id or ""))
    with _lock:
        previous = _last_publish_at.get(key, 0)
        if not force and stamp - previous < _THROTTLE_MS:
            return False
        _last_publish_at[key] = stamp
        return True


def apply_run_activity(
    run: DesignerExecutionRun | dict[str, Any],
    node_id: str,
    *,
    kind: str,
    text: str,
    tool: str = "",
    status: str | None = None,
) -> DesignerExecutionRun:
    nid = node_id.strip()  # Expect all callers to pass valid node_id
    states = run.setdefault("node_states", {})
    current = dict(states.get(nid) or {})
    next_state = apply_node_activity(current, kind=kind, text=text, tool=tool)
    if status:
        next_state["status"] = status
    states[nid] = next_state
    run["updated_at"] = utc_now_ms()
    return run  # type: ignore[return-value]


def emit_run_activity(
    run: DesignerExecutionRun | dict[str, Any],
    node_id: str,
    *,
    kind: str,
    text: str,
    tool: str = "",
    status: str | None = None,
    on_update: PublishFn | None = None,
    force: bool = False,
) -> None:
    apply_run_activity(run, node_id, kind=kind, text=text, tool=tool, status=status)
    run_id = str(run.get("run_id") or "")
    if on_update is None:
        return
    if should_publish(run_id, node_id, force=force):
        on_update(run, node_id)  # type: ignore[arg-type]

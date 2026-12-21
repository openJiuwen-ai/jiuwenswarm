# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""One execution-plan projection for Flash, including history and resume."""

from __future__ import annotations

import time
from collections import Counter
from typing import Any

from jiuwenswarm.common.todo_generation import filter_todos_by_generation

TASK_STATUSES = ("completed", "in_progress", "pending", "cancelled")


def execution_rows(snapshot, generation_token: str | None) -> list[dict] | None:
    if not snapshot.exists or not snapshot.read_authoritative or snapshot.read_only_backend:
        return None
    rows = []
    for item in filter_todos_by_generation(snapshot.todos, generation_token):
        metadata = item.get("meta_data")
        if isinstance(metadata, dict) and metadata.get("persistent") is True:
            continue
        status = item.get("status", "pending")
        if status not in TASK_STATUSES or not item.get("id"):
            return None
        title = item.get("content") or ""
        if not isinstance(title, str) or not isinstance(item.get("activeForm") or "", str):
            return None
        rows.append({"id": item["id"], "content": title, "status": status,
                     "activeForm": item.get("activeForm") if isinstance(item.get("activeForm"), str) else title})
    return rows


def task_update(rows: list[dict], plan_id: str, revision: int) -> dict[str, Any]:
    counts = Counter(row["status"] for row in rows)
    return {
        "source": "todo",
        "todo_meta": {"plan_id": plan_id, "revision": revision},
        "timestamp": time.time(),
        "total_tasks": len(rows),
        **{f"{status}_tasks": counts[status] for status in TASK_STATUSES},
        "tasks": [
            {"task_id": f"todo:{row['id']}", "task_index": index, "source": "todo",
             "task_content": row["content"], "activeForm": row["activeForm"], "status": row["status"]}
            for index, row in enumerate(rows)
        ],
    }


def encode_task_list(payload: dict, mode: str) -> dict:
    """Choose one representation without refiltering or mutating the accepted snapshot."""
    if mode == "task":
        payload = {key: value for key, value in payload.items() if key != "todo_meta"}
    return {"event_type": "task.update", **payload}


def flash_task_payload(kind: str, payload: dict) -> dict | None:
    """Preserve explicitly supported Flash fields at both service conversion points."""
    if kind == "task.update":
        if not isinstance(payload.get("tasks"), list):
            return None
        keys = ("source", "timestamp", "parent_request_id", "tasks", "todo_meta", "total_tasks",
                "completed_tasks", "in_progress_tasks", "pending_tasks", "cancelled_tasks")
    elif kind == "task.start":
        keys = ("source", "task_id", "task_content", "task_index", "total_tasks", "parent_request_id", "timestamp")
    elif kind == "task.complete":
        keys = ("source", "task_id", "task_content", "status", "duration_ms", "error", "timestamp")
    else:
        return None
    return {"event_type": kind, **{k: payload[k] for k in (*keys, "stream_source_id") if k in payload}}


def flash_task_format(channel_id: str, config: dict, *, versioned: bool) -> str:
    """Resolve once at request ingress using the host policy, not model arguments."""
    channels = (config.get("todo") or {}).get("flash_task_channels", {})
    configured = channels.get(channel_id) if isinstance(channels, dict) else None
    if configured in ("versioned", "task"):
        return configured
    return "versioned" if versioned or channel_id == "officeclaw" else "task"

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Extract timings from a local browser HAR. Exclude bodies, URLs, cookies and header content."""

import json
import math
from pathlib import Path

from jwdiag.evidence import label, timestamp


def _milliseconds(value: object) -> float | None:
    if not isinstance(value, (float, int)) or not math.isfinite(value) or not 0 <= value <= 86400000:
        return None
    return value


def _request_id(entry: dict, index: int) -> str:
    for item in (entry.get("request", {}), entry.get("response", {})):
        for header in item.get("headers", []):
            if str(header.get("name", "")).lower() == "x-request-id":
                value = label(header.get("value"))
                if value:
                    return value
    return f"har-{index}"


def har_events(path: Path) -> list[dict]:
    """Use browser wall time, with one distinct attempt per HAR entry."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 32 * 1024**2:
        raise ValueError("har")
    rows = []
    try:
        entries = json.loads(path.read_bytes())["log"]["entries"]
        for index, entry in enumerate(entries, 1):
            start = timestamp(entry.get("startedDateTime"))
            if start is None:
                continue
            base = {"request_id": _request_id(entry, index), "attempt": f"har-{index}", "source": "har",
                    "ref": f"har#{index}", "connection_id": label(entry.get("connection")) or f"entry-{index}"}
            response = entry.get("response", {})
            rows.append(dict(base, type="http.request_started", timestamp=start))
            elapsed = 0
            timings = entry.get("timings", {})
            for phase in ("blocked", "dns", "connect", "send", "wait"):
                duration = _milliseconds(timings.get(phase))
                if duration is None:
                    continue
                if phase == "connect":
                    rows.append(dict(base, type="socket.connect_started", timestamp=start + elapsed / 1000))
                elapsed += duration
                if phase == "connect":
                    rows.append(dict(base, type="socket.connected", timestamp=start + elapsed / 1000))
                if phase == "wait":
                    rows.append(dict(base, type="http.first_byte", timestamp=start + elapsed / 1000))
            duration = _milliseconds(entry.get("time"))
            status = response.get("status")
            if duration is not None and type(status) is int:
                rows.append(dict(base, type="http.completed" if status else "http.request_failed",
                                 timestamp=start + duration / 1000, status_code=status, duration_ms=duration))
            if response.get("content", {}).get("mimeType", "").startswith("text/event-stream"):
                rows.append(dict(base, type="sse.open", timestamp=start + elapsed / 1000))
            for position, message in enumerate(entry.get("_webSocketMessages", [])):
                stamp = timestamp(message.get("time"))
                if stamp is None or message.get("type") not in {"send", "receive"}:
                    continue
                kind = "websocket.sent" if message["type"] == "send" else "websocket.received"
                rows.append(dict(base, type=kind, timestamp=stamp, ref=f"har#{index}.{position}"))
                if len(rows) > 10000:
                    raise ValueError("har")
            if len(rows) > 10000:
                raise ValueError("har")
    except AttributeError as exc:
        raise ValueError("har") from exc
    return rows

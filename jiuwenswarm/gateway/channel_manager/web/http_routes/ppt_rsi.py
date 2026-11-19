# coding: utf-8
"""HTTP routes for ppt-rsi thumbnails / previews / PPTX download.

These routes read the shared RSI task workspace on disk so Gateway does not
need a live AgentServer object reference.
"""

from __future__ import annotations

import html
import json
import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

logger = logging.getLogger(__name__)


def register_ppt_rsi_http_routes(app: FastAPI, channel: Any) -> None:
    del channel  # workspace is process-local; channel retained for register signature parity

    @app.get("/api/ppt-rsi/{task_id}/artifacts/{artifact_id}/slides/{index}/thumb")
    async def ppt_rsi_thumb(task_id: str, artifact_id: str, index: int, request: Request) -> Response:
        del request
        return _slide_image(task_id, artifact_id, index)

    @app.get("/api/ppt-rsi/{task_id}/artifacts/{artifact_id}/slides/{index}/preview")
    async def ppt_rsi_preview(task_id: str, artifact_id: str, index: int, request: Request) -> Response:
        del request
        return _slide_image(task_id, artifact_id, index)

    @app.get("/api/ppt-rsi/{task_id}/download")
    async def ppt_rsi_download(task_id: str, request: Request) -> Response:
        return _download(task_id, request.query_params.get("artifact_id"))


def _slide_image(task_id: str, artifact_id: str, index: int) -> Response:
    try:
        title = _slide_title(task_id, artifact_id, index)
        body = _placeholder_svg(title, index)
        return Response(
            content=body,
            media_type="image/svg+xml",
            headers={
                "Cache-Control": "private, max-age=60",
                "Content-Disposition": f'inline; filename="slide-{index}.svg"',
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("ppt-rsi slide image failed: %s", exc)
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)


def _download(task_id: str, artifact_id: str | None) -> Response:
    try:
        path = _locate_deck(task_id, artifact_id)
        data = path.read_bytes()
        filename = path.name or "presentation.pptx"
        ascii_name = "".join(ch if 32 <= ord(ch) < 127 else "_" for ch in filename).strip("._") or "presentation.pptx"
        return Response(
            content=data,
            media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{ascii_name}"; '
                    f"filename*=UTF-8''{quote(filename)}"
                ),
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("ppt-rsi download failed: %s", exc)
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)


def _tasks_root() -> Path:
    from jiuwenswarm.agents.harness.common.rsi.context import get_rsi_workspace_root

    return get_rsi_workspace_root() / "tasks"


def _run_dir(task_id: str) -> Path:
    return _tasks_root() / task_id / "run"


def _load_workbench(task_id: str) -> dict[str, Any]:
    path = _run_dir(task_id) / "ppt_workbench.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _slide_title(task_id: str, artifact_id: str, index: int) -> str:
    del artifact_id
    workbench = _load_workbench(task_id)
    for item in workbench.get("slides") or []:
        if isinstance(item, dict) and int(item.get("index", -1)) == index:
            return str(item.get("title") or f"第 {index + 1} 页")
    return f"第 {index + 1} 页"


def _locate_deck(task_id: str, artifact_id: str | None) -> Path:
    workbench = _load_workbench(task_id)
    wanted = str(artifact_id or workbench.get("artifact_id") or "art_v0").strip()
    deck = _run_dir(task_id) / "artifacts" / wanted / "deck.pptx"
    if deck.is_file():
        return deck
    # Map art_vN → ppt-vN.pptx under ppt_flow (versions not yet published).
    match = re.fullmatch(r"art_v(\d+)", wanted, flags=re.IGNORECASE)
    if match:
        live = _run_dir(task_id) / "ppt_flow" / "artifacts" / f"ppt-v{match.group(1)}.pptx"
        if live.is_file():
            return live
    deck_path = str(workbench.get("deck_path") or "").strip()
    if deck_path and Path(deck_path).is_file():
        return Path(deck_path)
    # Mid-flight draft lives under ppt_flow until Provider finalizes workbench.
    flow_task = _run_dir(task_id) / "ppt_flow" / "task.json"
    if flow_task.is_file():
        try:
            data = json.loads(flow_task.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        current = data.get("current_artifact") if isinstance(data, dict) else None
        if isinstance(current, dict):
            art_id = str(current.get("artifact_id") or "").strip()
            if art_id:
                live = _run_dir(task_id) / "ppt_flow" / "artifacts" / f"{art_id}.pptx"
                if live.is_file():
                    return live
    raise FileNotFoundError(f"deck not found for {task_id}/{wanted}")


def _placeholder_svg(title: str, index: int) -> bytes:
    safe_title = html.escape(title or f"第 {index + 1} 页")
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">'
        '<rect width="1280" height="720" fill="#f5f7fb"/>'
        '<rect x="48" y="48" width="1184" height="624" rx="16" fill="#ffffff" stroke="#d5dfed"/>'
        f'<text x="640" y="340" text-anchor="middle" font-size="42" fill="#142339" '
        f'font-family="Microsoft YaHei, Arial, sans-serif">{safe_title}</text>'
        f'<text x="640" y="400" text-anchor="middle" font-size="22" fill="#64748b" '
        f'font-family="Microsoft YaHei, Arial, sans-serif">Slide {index + 1}</text>'
        "</svg>"
    )
    return svg.encode("utf-8")

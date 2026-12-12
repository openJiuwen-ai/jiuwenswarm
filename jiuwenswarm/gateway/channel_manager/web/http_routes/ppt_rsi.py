# coding: utf-8
"""HTTP routes for ppt-rsi thumbnails / previews / PPTX download.

These routes read the shared RSI task workspace on disk so Gateway does not
need a live AgentServer object reference.
"""

from __future__ import annotations

import html
import hashlib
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
        try:
            deck = _locate_deck(task_id, artifact_id)
        except FileNotFoundError:
            deck = None
        evidence = deck.with_suffix("") / "native-evidence" if deck else None
        if evidence is not None and evidence.is_dir():
            manifest = json.loads((evidence / "manifest.json").read_text(encoding="utf-8"))
            if index < 0 or index >= manifest["slide_count"]:
                raise FileNotFoundError("invalid slide index")
            if manifest["sha256"] != hashlib.sha256(deck.read_bytes()).hexdigest():
                raise ValueError("native preview does not match saved PPTX")
            image = (evidence / f"slide_{index + 1:02d}.png").read_bytes()
            return Response(content=image, media_type="image/png", headers={"Cache-Control": "private, max-age=60"})
        if deck is not None and (deck.with_suffix("") / "native.json").is_file():
            raise FileNotFoundError("native preview is not ready")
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
    if not re.fullmatch(r"[A-Za-z0-9_-]+", task_id):
        raise FileNotFoundError("invalid task id")
    run_dir = _tasks_root().resolve() / task_id / "run"
    if run_dir.resolve() != run_dir:
        raise FileNotFoundError("invalid task directory")
    return run_dir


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
    if not re.fullmatch(r"art_v[0-9]+", artifact_id, flags=re.IGNORECASE):
        raise FileNotFoundError("invalid artifact id")
    workbench = _load_workbench(task_id)
    for item in workbench.get("slides") or []:
        if isinstance(item, dict) and int(item.get("index", -1)) == index:
            return str(item.get("title") or f"第 {index + 1} 页")
    return f"第 {index + 1} 页"


def _locate_deck(task_id: str, artifact_id: str | None) -> Path:
    run_dir = _run_dir(task_id)
    workbench = _load_workbench(task_id)
    wanted = str(artifact_id or workbench.get("artifact_id") or "art_v0").strip()
    match = re.fullmatch(r"art_v([0-9]+)", wanted, flags=re.IGNORECASE)
    if not match:
        raise FileNotFoundError("invalid artifact id")
    published_root = run_dir / "artifacts" / wanted
    deck = _deck_under(published_root, published_root / "deck.pptx")
    if deck is not None:
        return deck
    # Map art_vN → ppt-vN.pptx under ppt_flow (versions not yet published).
    live_root = run_dir / "ppt_flow" / "artifacts"
    live = _deck_under(live_root, live_root / f"ppt-v{match.group(1)}.pptx")
    if live is not None:
        return live
    if artifact_id and wanted != workbench.get("artifact_id"):
        raise FileNotFoundError(f"deck not found for {task_id}/{wanted}")
    deck_path = str(workbench.get("deck_path") or "").strip()
    if deck_path:
        deck = _deck_under(run_dir, Path(deck_path))
        if deck is not None:
            return deck
    # Some in-flight snapshots only record the current version in task.json.
    flow_task = run_dir / "ppt_flow" / "task.json"
    if flow_task.is_file():
        try:
            data = json.loads(flow_task.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        current = data.get("current_artifact") if isinstance(data, dict) else None
        if isinstance(current, dict):
            art_id = str(current.get("artifact_id") or "").strip()
            if re.fullmatch(r"ppt-v[0-9]+", art_id):
                live = _deck_under(live_root, live_root / f"{art_id}.pptx")
                if live is not None:
                    return live
    raise FileNotFoundError(f"deck not found for {task_id}/{wanted}")


def _deck_under(root: Path, candidate: Path) -> Path | None:
    resolved = candidate.resolve()
    if root.resolve() == root and resolved.is_relative_to(root) and resolved.is_file():
        return resolved
    return None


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

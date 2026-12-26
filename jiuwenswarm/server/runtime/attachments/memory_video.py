# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Transfer a Web session attachment to the Local Memory service."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx

from .video_attachments import _is_uploaded_video, _session_upload_root

logger = logging.getLogger(__name__)
_PREFIX = "/v1/portal-videos"


class _LocalVideoUnavailable(RuntimeError):
    """A safe diagnostic for a missing Local dependency or listener."""


def _attachment(session_id: str | None, uri: str) -> Path | None:
    # Match the exact URI emitted by video_upload_prompt_files. Never construct
    # a filesystem path from model output, even for a file:// URI.
    if not isinstance(uri, str) or not uri.startswith("file:///"):
        return None
    root = _session_upload_root(session_id)
    if root is None:
        return None
    for path in root.iterdir():
        if path.as_uri() == uri and path.suffix.lower() in {".mp4", ".webm"} and _is_uploaded_video(path):
            return path
    return None


def _local_origin(local_home: str | None) -> str:
    """Verify the active Local listener independently of the Portal launch link."""
    try:
        from jiuwen_memory_entry.local.discovery import live_discovery
        from jiuwen_memory_entry.local.home import resolve_home
    except ImportError as exc:
        raise _LocalVideoUnavailable(
            "JiuwenMemory Local discovery is unavailable. Install a JiuwenMemory build with Local video support."
        ) from exc

    home = resolve_home({"JIUWEN_MEMORY_HOME": local_home}) if local_home else resolve_home()
    listener = live_discovery(home)
    if listener is None:
        raise _LocalVideoUnavailable("Local Memory service unavailable. Check that the service is running.")
    return f"http://127.0.0.1:{listener.port}"


def _upload(path: Path, project: str, link: str, origin: str) -> dict:
    target = urlsplit(link)
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", origin) or f"{target.scheme}://{target.netloc}" != origin:
        raise ValueError("Unexpected Memory Portal origin")
    token = parse_qs(target.fragment)["access"][0]
    headers = {"Origin": origin, "X-Memory-Portal-Browser": "1"}
    with httpx.Client(base_url=origin, headers=headers, trust_env=False, timeout=90) as client:
        auth = client.post("/portal/api/bootstrap", json={"token": token, "embedded": True})
        client.headers["X-Memory-Portal-Session"] = auth.raise_for_status().json()["session_token"]
        caps = client.get(f"{_PREFIX}/capabilities").raise_for_status().json()
        if not caps.get("parse_enabled") or not caps.get("upload_enabled"):
            return {"success": False, "error": "Video processing is unavailable. Check video and ASR settings."}
        with path.open("rb") as stream:
            info = os.fstat(stream.fileno())
            if not _is_uploaded_video(path) or not os.path.samestat(info, path.lstat()):
                raise ValueError("Attachment changed")
            if not 0 < info.st_size <= caps["max_bytes"]:
                return {"success": False, "error": "Invalid video size"}
            payload = {"name": path.name, "size": info.st_size, "project": project}
            item = client.post(f"{_PREFIX}/resources", json=payload).raise_for_status().json()
            if not re.fullmatch("[0-9a-f]{32}", item["id"]):
                raise ValueError("Invalid video ID")
            resource = f"{_PREFIX}/resources/{item['id']}"
            client.put(
                f"{resource}/content", content=stream,
                headers={"Content-Type": "application/octet-stream", "Content-Length": str(info.st_size)},
            ).raise_for_status()
        job = client.post(f"{resource}/ingest", json={}).raise_for_status().json()
        return {"job_id": job["job_id"], "status": job["parse_state"], "reused": job["reused"]}


async def submit_chat_video(
    client, scope, session_id: str | None, args: dict, *, local_home: str | None = None,
) -> str | None:
    """Use the provider's own write scope. Leave non-attachments to native ingest."""
    try:
        path = await asyncio.to_thread(_attachment, session_id, args.get("uri"))
        if path is None:
            return None
        origin = await asyncio.to_thread(_local_origin, local_home)
        link = await client.open_portal(scope)
        if not link:
            return None
        project = str(args.get("project") or "").strip()
        result = await asyncio.to_thread(_upload, path, project, link, origin)
        return json.dumps(result)
    except _LocalVideoUnavailable as exc:
        logger.warning("Memory video upload unavailable: %s", exc)
        return json.dumps({"success": False, "error": str(exc)})
    except Exception as exc:
        # Never log launch URLs, access tokens, file paths or response bodies.
        logger.warning("Memory video upload failed (%s)", type(exc).__name__)
        return json.dumps({"success": False, "error": "Video upload failed. Check the Memory Portal."})

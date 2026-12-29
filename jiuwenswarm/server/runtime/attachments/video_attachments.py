# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Resolve Web chat video uploads for the SDK's local-file ingest API."""

from __future__ import annotations

import stat
from pathlib import Path
from typing import Any

from jiuwenswarm.common.paths import get_agent_sessions_dir
from jiuwenswarm.server.runtime.attachments.upload_storage import safe_session_dirname

_VIDEO_SUFFIXES = frozenset({".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v", ".mpeg", ".mpg"})


def _session_upload_root(session_id: str | None) -> Path | None:
    """Return the existing upload directory for this session, rejecting links."""
    if not session_id or safe_session_dirname(session_id) != session_id:
        return None
    try:
        root = get_agent_sessions_dir().resolve() / session_id / "uploads"
        if str(root).startswith(("//", "\\\\")):
            return None
        if root.resolve(strict=True) == root and root.is_dir():
            return root
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _is_uploaded_video(path: Path) -> bool:
    if path.suffix.lower() not in _VIDEO_SUFFIXES:
        return False
    try:
        info = path.lstat()
        return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and path.resolve(strict=True) == path
    except (OSError, ValueError, RuntimeError):
        return False


def session_video_upload_root(session_id: str | None) -> Path | None:
    """Skip adding a Memory import root for sessions with only non-video uploads."""
    root = _session_upload_root(session_id)
    if root is None:
        return None
    try:
        return root if any(_is_uploaded_video(path) for path in root.iterdir()) else None
    except OSError:
        return None


def video_upload_prompt_files(
    files: dict[str, Any], session_id: str | None, *, language: str = "en",
) -> dict[str, Any]:
    """Derive video URIs from server-side files in the current session only."""
    # Never accept a caller's precomputed URI or routing hint.
    files = {key: value for key, value in files.items() if key != "video_memory_attachments"}
    files = image_upload_prompt_files(files, session_id, language=language)
    files = audio_upload_prompt_files(files, session_id, language=language)
    documents = files.get("uploaded_documents")
    if not isinstance(documents, list):
        return files
    root = _session_upload_root(session_id)
    if root is None:
        return files

    # Small uploads return the configured path. The Gateway's chunked path
    # returns an absolute, resolved path. Accept only these trusted aliases.
    configured_root = get_agent_sessions_dir() / root.parent.name / "uploads"
    allowed_parents = {root, configured_root, configured_root.absolute()}
    videos = []
    for document in documents:
        raw_path = document.get("path") if isinstance(document, dict) else None
        if not isinstance(raw_path, str) or not raw_path:
            continue
        uploaded_path = Path(raw_path)
        if uploaded_path.parent not in allowed_parents:
            continue
        path = root / uploaded_path.name
        if not _is_uploaded_video(path):
            continue
        videos.append({"filename": path.name, "uri": path.as_uri()})
    if videos:
        files["video_memory_attachments"] = {
            "videos": videos,
            "usage": (
                "When the user asks to remember an attached video, call agent_memory_video_submit "
                "with its uri if the tool is available and wait for the actual memory IDs and written count. "
                "No ingest job is created. Do not poll video status or blindly retry a timeout. "
                "A video attachment alone does not request storage."
            ) if language not in {"zh", "cn"} else (
                "仅在用户明确要求记住附件视频时，才调用可用的 agent_memory_video_submit，"
                "传入该 uri 并等待实际记忆 ID 和写入条数。不会创建摄入任务，"
                "无需轮询视频状态，超时后不得盲目重试。仅上传附件不代表请求保存记忆。"
            ),
        }
    return files


def image_upload_prompt_files(files: dict[str, Any], session_id: str | None, *, language: str = "en") -> dict[str, Any]:
    """Expose image memory selectors only for server-stored files in this session."""
    files = {key: value for key, value in files.items() if key != "image_memory_attachments"}
    root = _session_upload_root(session_id)
    if root is None:
        return files
    images = files.get("uploaded_images")
    if not isinstance(images, list):
        return files
    configured_root = get_agent_sessions_dir() / root.parent.name / "uploads"
    allowed = {root, configured_root, configured_root.absolute()}
    trusted = []
    for image in images:
        raw = image.get("path") if isinstance(image, dict) else None
        if not isinstance(raw, str) or Path(raw).parent not in allowed:
            continue
        path = root / Path(raw).name
        if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
            continue
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.resolve(strict=True) != path:
                continue
        except (OSError, ValueError, RuntimeError):
            continue
        trusted.append({"filename": path.name, "uri": path.as_uri()})
    if trusted:
        files["image_memory_attachments"] = {"images": trusted, "usage": (
            "仅当用户明确要求记住图片时，调用 agent_memory_image_submit 并传入该 uri，等待实际记忆 ID；超时先核对结果再重试。图片上传本身不代表请求保存记忆。"
            if language in {"zh", "cn"} else
            "Only when the user explicitly asks to remember an image, call agent_memory_image_submit with its uri and wait for actual memory IDs. Reconcile before retrying a timeout. Uploading alone does not request memory storage."
        )}
    return files


def audio_upload_prompt_files(files: dict[str, Any], session_id: str | None, *, language: str = "en") -> dict[str, Any]:
    """Expose only regular audio files persisted in the current session."""
    files = {key: value for key, value in files.items() if key != "audio_memory_attachments"}
    root = _session_upload_root(session_id)
    if root is None:
        return files
    configured = get_agent_sessions_dir() / root.parent.name / "uploads"
    allowed = {root, configured, configured.absolute()}
    trusted = []
    for document in files.get("uploaded_documents", []) if isinstance(files.get("uploaded_documents"), list) else []:
        raw = document.get("path") if isinstance(document, dict) else None
        if not isinstance(raw, str) or Path(raw).parent not in allowed:
            continue
        path = root / Path(raw).name
        if path.suffix.lower() not in {".wav", ".mp3", ".m4a"}:
            continue
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.resolve(strict=True) != path:
                continue
        except (OSError, ValueError, RuntimeError):
            continue
        trusted.append({"filename": path.name, "uri": path.as_uri()})
    if trusted:
        files["audio_memory_attachments"] = {"audios": trusted, "usage": (
            "仅当用户明确要求记住音频时，调用 agent_memory_audio_submit 并传入该 uri，等待实际记忆 ID；超时先核对结果再重试。音频上传本身不代表请求保存记忆。"
            if language in {"zh", "cn"} else
            "Only when explicitly asked to remember audio, call agent_memory_audio_submit with its trusted uri and wait for memory IDs. Reconcile before retrying a timeout. Uploading alone does not request storage."
        )}
    return files

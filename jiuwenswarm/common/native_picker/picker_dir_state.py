# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared last-selection directory state and attachment MIME mapping."""

from __future__ import annotations

import logging
import mimetypes
from pathlib import Path

from jiuwenswarm.common.paths import get_user_workspace_dir

logger = logging.getLogger(__name__)

_LAST_DIR_FILENAME = "last_file_picker_dir.txt"

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".jfif"})
_IMAGE_MIME_BY_EXTENSION = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".jfif": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def _last_dir_state_path() -> Path:
    return get_user_workspace_dir() / _LAST_DIR_FILENAME


def get_last_file_picker_dir() -> str | None:
    """Return the last remembered picker directory if it still exists."""
    try:
        raw = _last_dir_state_path().read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None
    if not raw:
        return None
    candidate = Path(raw).expanduser()
    if not candidate.is_dir():
        return None
    try:
        return str(candidate.resolve())
    except Exception:  # noqa: BLE001
        return str(candidate)


def remember_file_picker_dir(path: str | Path | None) -> None:
    """Remember a directory (or the parent of a selected file) for the next open."""
    if path is None:
        return
    try:
        candidate = Path(path).expanduser()
        directory = candidate if candidate.is_dir() else candidate.parent
        if not directory.is_dir():
            return
        try:
            stored = str(directory.resolve())
        except Exception:  # noqa: BLE001
            stored = str(directory)
        state_path = _last_dir_state_path()
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(stored + "\n", encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        logger.debug(
            "[picker_dir_state] failed to remember directory: error_type=%s",
            type(exc).__name__,
        )


def resolve_file_picker_initial_dir(initial_dir: str | None = None) -> str:
    """Resolve dialog start directory: explicit → last remembered → home."""
    for raw in (initial_dir, get_last_file_picker_dir()):
        if not raw:
            continue
        candidate = Path(raw).expanduser()
        if candidate.is_dir():
            try:
                return str(candidate.resolve())
            except Exception:  # noqa: BLE001
                return str(candidate)
    return str(Path.home())


def attachment_mime_type(filename: str) -> str:
    """Use mimetypes.guess_type first, then the known image extension map."""
    guessed = mimetypes.guess_type(filename)[0]
    if isinstance(guessed, str):
        guessed = guessed.split(";", 1)[0].strip().lower()
    else:
        guessed = ""
    if guessed and guessed != "application/octet-stream":
        return guessed
    mapped = _IMAGE_MIME_BY_EXTENSION.get(Path(filename).suffix.lower())
    if mapped:
        return mapped
    return guessed or "application/octet-stream"

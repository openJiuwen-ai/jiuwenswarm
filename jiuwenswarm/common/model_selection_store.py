"""Safe persistence for stable per-session model selections."""

from __future__ import annotations

import json
import stat
import time
from collections import OrderedDict
from contextlib import nullcontext
from pathlib import Path
from threading import Lock
from typing import Any

from agent_gateway.common.model_selection import ModelSelection
from agent_gateway.common.protocol_ids import is_valid_session_id

from jiuwenswarm.common.model_errors import MODEL_GROUP_INVALID, ModelSelectionError
from jiuwenswarm.common.paths import get_agent_sessions_dir

# The metadata writer publishes via tmp+rename and retries Windows sharing
# violations up to this budget; a reader landing in that window gets Errno 13
# on a healthy file.
_SHARING_RETRY_ATTEMPTS = 100
_SELECTION_CACHE_LIMIT = 256
_SELECTION_CACHE_LOCK = Lock()
_SELECTION_CACHE: OrderedDict[Path, tuple[tuple[int, ...], ModelSelection | None]] = OrderedDict()


def _metadata_path(session_id: str) -> Path:
    session_id = str(session_id or "").strip()
    if not is_valid_session_id(session_id):
        raise ValueError("invalid session_id")
    root = get_agent_sessions_dir().resolve()
    path = (root / session_id / "metadata.json").resolve()
    if root not in path.parents:
        raise ValueError("session_id escapes session root")
    return path


def _read_text_ride_out_sharing(path: Path) -> str:
    attempt = 0
    while True:
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            attempt += 1
            if attempt >= _SHARING_RETRY_ATTEMPTS:
                raise
            time.sleep(min(0.001 * attempt, 0.01))


def _model_metadata_stamp(path: Path) -> tuple[int, ...] | None:
    try:
        info = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def get_session_model_selection(session_id: str) -> ModelSelection | None:
    """Reuse validated selections under the same lock as metadata publication."""
    from jiuwenswarm.common import eval_sessions
    from jiuwenswarm.common.external_providers import (
        ExternalProviderUnregistered,
        provider,
    )

    session_id = str(session_id or "").strip()
    transient = eval_sessions.read(session_id)
    if transient is not None:
        raw = transient.get("model_selection")
        return ModelSelection.model_validate(raw) if isinstance(raw, dict) else None
    path = _metadata_path(session_id)
    try:
        try:
            store = provider("session_metadata")
        except ExternalProviderUnregistered:
            store = None
        read_lock = getattr(store, "_model_selection_read_lock", None)
        with read_lock(session_id) if callable(read_lock) else nullcontext():
            stamp = _model_metadata_stamp(path)
            if stamp is None:
                return None
            with _SELECTION_CACHE_LOCK:
                cached = _SELECTION_CACHE.get(path)
                if cached is not None and cached[0] == stamp:
                    _SELECTION_CACHE.move_to_end(path)
                    return cached[1].model_copy() if cached[1] is not None else None
            try:
                text = _read_text_ride_out_sharing(path)
            except FileNotFoundError:
                return None
        metadata = json.loads(text)
        if not isinstance(metadata, dict):
            raise ValueError("session metadata must be a JSON object")
        raw = metadata.get("model_selection")
        selection = ModelSelection.model_validate(raw) if isinstance(raw, dict) else None
    except (OSError, ValueError) as exc:
        raise ModelSelectionError(MODEL_GROUP_INVALID, "cannot read the session's model selection") from exc
    try:
        stable = _model_metadata_stamp(path) == stamp
    except OSError:
        stable = False
    if stable:
        with _SELECTION_CACHE_LOCK:
            _SELECTION_CACHE[path] = (stamp, selection)
            _SELECTION_CACHE.move_to_end(path)
            if len(_SELECTION_CACHE) > _SELECTION_CACHE_LIMIT:
                _SELECTION_CACHE.popitem(last=False)
    return selection.model_copy() if selection is not None else None


def validate_model_mode(model_mode: object, selection_type: str | None) -> None:
    """Validate the optional client selection policy without choosing a model."""
    if model_mode is not None and (
        not isinstance(model_mode, str) or model_mode not in ("auto", "manual")
    ):
        raise ValueError("model_mode must be auto or manual")
    if model_mode is not None and selection_type != "model":
        raise ValueError("model_mode requires a concrete model_selection of type model")


def set_session_model_selection(
    session_id: str, selection: ModelSelection, *, model_mode: str | None = None,
    moa_model_enabled: bool | None = None,
) -> None:
    from jiuwenswarm.common.external_providers import provider

    session_id = str(session_id or "").strip()
    _metadata_path(session_id)  # Validate before entering the shared writer.
    if moa_model_enabled is not None and not isinstance(moa_model_enabled, bool):
        raise ValueError("moa_model_enabled must be a boolean")
    validate_model_mode(model_mode, selection.type)
    kwargs: dict[str, Any] = {}
    if model_mode is not None:
        kwargs["model_mode"] = model_mode
    if moa_model_enabled is not None:
        kwargs["moa_model_enabled"] = moa_model_enabled
    provider("session_metadata").update_session_model_selection(
        session_id, selection.model_dump(), **kwargs,
    )

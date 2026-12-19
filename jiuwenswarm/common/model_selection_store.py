"""Safe persistence for stable per-session model selections."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from agent_gateway.common.model_selection import ModelSelection
from agent_gateway.common.protocol_ids import is_valid_session_id
from jiuwenswarm.common.model_errors import MODEL_GROUP_INVALID, ModelSelectionError
from jiuwenswarm.common.paths import get_agent_sessions_dir

# The metadata writer publishes via tmp+rename and retries Windows sharing
# violations up to this budget; a reader landing in that window gets Errno 13
# on a healthy file.
_SHARING_RETRY_ATTEMPTS = 100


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


def get_session_model_selection(session_id: str) -> ModelSelection | None:
    from jiuwenswarm.common.external_providers import ExternalProviderUnregistered, provider

    session_id = str(session_id or "").strip()
    path = _metadata_path(session_id)
    try:
        try:
            reader = getattr(provider("session_metadata"), "_read_model_selection_snapshot", None)
        except ExternalProviderUnregistered:
            reader = None
        if callable(reader):
            text = reader(session_id)
        else:
            # Standalone common users may have no server provider installed.
            # A transient Windows replacement must still not become a missing selection.
            try:
                text = _read_text_ride_out_sharing(path)
            except FileNotFoundError:
                return None
        if text is None:
            return None
        metadata = json.loads(text)
        if not isinstance(metadata, dict):
            raise ValueError("session metadata must be a JSON object")
        raw = metadata.get("model_selection")
        return ModelSelection.model_validate(raw) if isinstance(raw, dict) else None
    except (OSError, ValueError) as exc:
        raise ModelSelectionError(MODEL_GROUP_INVALID, "cannot read the session's model selection") from exc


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

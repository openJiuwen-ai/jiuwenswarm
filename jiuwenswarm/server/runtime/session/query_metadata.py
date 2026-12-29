# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Project a bound session's stored metadata without loading or repairing the session."""

from openjiuwen.core.events import SessionContext

from jiuwenswarm.extensions_v2.event_types.session_queries import METADATA_FIELDS, SessionQueryError
from jiuwenswarm.server.runtime.session import lifecycle, session_metadata
from jiuwenswarm.server.runtime.session.session_history import resolve_session_dir
from jiuwenswarm.server.runtime.session.session_info import base_session_info


def read_session_metadata_view(context: SessionContext) -> dict | None:
    """Read only public fields from the current, non-archived session."""
    session_id = context.session_id
    directory, error = resolve_session_dir(session_id, create=False)
    if error or directory is None:
        raise SessionQueryError("METADATA_ACCESS_DENIED")
    if not directory.is_dir():
        return None
    with lifecycle.resource_lock("session", session_id):
        state = lifecycle.state("session", session_id)
        if lifecycle.logically_deleted(state) or lifecycle.logically_archived(state):
            return None
        if not (directory / "metadata.json").resolve().is_relative_to(directory.resolve()):
            raise SessionQueryError("METADATA_ACCESS_DENIED")
        metadata, failed = session_metadata.read_metadata_with_status(
            session_id, cache_bust=True, lifecycle_state=state, archived=False,
        )
    if failed:
        raise SessionQueryError("METADATA_READ_FAILED")
    if not metadata:
        return None
    if metadata.get("session_id") not in (None, "", session_id):
        raise SessionQueryError("METADATA_BINDING_MISMATCH")
    # Some host events bind only the session ID. Compare identities when both sides supply them.
    for field in ("channel_id", "user_id"):
        expected, actual = context.metadata.get(field), metadata.get(field)
        if expected and actual and expected != actual:
            raise SessionQueryError("METADATA_ACCESS_DENIED")

    # Plugin queries validate the stored tags and omit empty extension data.
    info = base_session_info(metadata)
    info.update(
        session_id=session_id,
        channel_id=metadata.get("channel_id", ""),
        model_mode=info.get("model_mode"),
        team_template_id=metadata.get("team_template_id", ""),
        round_id=metadata.get("round_id", 0),
        status=metadata.get("status", ""),
        persist_session=metadata.get("persist_session", False),
        tags=metadata.get("tags", []),
    )
    view = {name: info[name] for name in METADATA_FIELDS}
    extension_data = metadata.get("extension_data")
    if isinstance(extension_data, dict) and extension_data:
        view["extension_data"] = extension_data
    return view

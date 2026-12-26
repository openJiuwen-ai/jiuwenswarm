# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Inherited failures cannot become the fork's current execution error."""

import pytest

from tests.unit_tests.agentserver.test_worker_failure_history import (
    _append_second_user,
    _persist_turn_failure,
    failure_storage as failure_storage,
    sessions as sessions,
)
from jiuwenswarm.server.runtime.session import session_history as history
from jiuwenswarm.server.runtime.session import session_metadata as metadata
from jiuwenswarm.server.runtime.session.session_info import to_session_info


@pytest.mark.parametrize("operation", ["rewrite", "rewind", "compact_from", "compact_up_to"])
def test_fork_history_projection_keeps_inherited_errors_historical(failure_storage, monkeypatch, operation):
    from jiuwenswarm.agents.harness.common import session_ops_service as ops

    monkeypatch.setattr(ops, "get_agent_sessions_dir", lambda: failure_storage)
    assert _persist_turn_failure() is not None
    _append_second_user()
    assert _persist_turn_failure("second", 201.0) is not None
    assert metadata.flush_pending_writes(10)
    ops.fork_session(source_session_id="failed-session", target_session_id="forked-session", channel_id="web")
    assert metadata.flush_pending_writes(10)
    inherited = history.load_history_records("forked-session")
    assert all(row.get("forked_from") for row in inherited)
    assert not to_session_info(metadata.get_session_metadata("forked-session", cache_bust=True))["last_turn_error"]

    if operation == "rewrite":
        history.write_history_records("forked-session", inherited)
    elif operation == "rewind":
        ops.rewind_session(session_id="forked-session", turn_index=2)
    else:
        direction = "from" if operation == "compact_from" else "up_to"
        ops.compact_partial_session(session_id="forked-session", turn_index=2, direction=direction)
    assert metadata.flush_pending_writes(10)
    kept = history.load_history_records("forked-session")
    inherited_errors = [row for row in kept if row.get("supervisor_failure_record")]
    assert inherited_errors and all(row.get("forked_from") for row in inherited_errors)
    assert all(row["content"] == "runtime worker closed" for row in inherited_errors)
    for bust in (False, True):
        info = to_session_info(metadata.get_session_metadata("forked-session", cache_bust=bust))
        assert not info["last_turn_error"]

    # A genuine failure in the fork still owns its current error indicator.
    history.append_history_record(
        session_id="forked-session", request_id="own-turn", channel_id="web",
        role="user", content="Continue in this branch", timestamp=3000.0,
    )
    assert history.flush_pending_writes(10)
    assert metadata.flush_pending_writes(10)
    assert history.persist_worker_failure(
        session_id="forked-session", request_id="own-turn", channel_id="web",
        error="runtime worker closed", code="WORKER_CLOSED", timestamp=3001.0,
        history_revision=history.get_history_revision("forked-session"),
    ) is not None
    own_rows = history.load_history_records("forked-session")
    history.write_history_records("forked-session", own_rows)
    info = to_session_info(metadata.get_session_metadata("forked-session", cache_bust=True))
    assert info["last_turn_error"]["request_id"] == "own-turn"
    assert info["last_turn_error"]["timestamp"] == 3001.0

    # Removing that failure cannot uncover an inherited parent's marker.
    own_turn_index = sum(row.get("role") == "user" for row in kept) + 1
    ops.rewind_session(session_id="forked-session", turn_index=own_turn_index)
    assert metadata.flush_pending_writes(10)
    info = to_session_info(metadata.get_session_metadata("forked-session", cache_bust=True))
    assert not info["last_turn_error"]
    assert any(row.get("supervisor_failure_record") for row in history.load_history_records("forked-session"))

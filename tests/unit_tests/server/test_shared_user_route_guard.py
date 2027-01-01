# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.session import lifecycle as lc
from jiuwenswarm.server.runtime.session.session_archive import SessionArchiveService
from jiuwenswarm.server.runtime.session.session_metadata import is_non_listable_session_id
from jiuwenswarm.server.worker.execution_requests import ExecutionRequests


def test_parse_ids_rejects_shared_user_internal_route():
    with pytest.raises(lc.LifecycleError) as exc_info:
        lc.parse_ids({"session_ids": ["shared_user_alice"]})
    assert exc_info.value.code == "BAD_REQUEST"
    assert "internal route" in str(exc_info.value)

    with pytest.raises(lc.LifecycleError) as exc_info_del:
        lc.parse_ids({"session_id": "shared_user_alice"}, delete=True)
    assert exc_info_del.value.code == "BAD_REQUEST"


def test_parse_ids_allows_normal_session_ids():
    assert lc.parse_ids({"session_ids": ["sess_123", "sess_456"]}) == [
        "sess_123",
        "sess_456",
    ]


def test_shared_user_prefix_is_non_listable():
    assert is_non_listable_session_id("shared_user_alice") is True
    assert is_non_listable_session_id("sess_regular") is False


def test_session_archive_skips_shared_user_directory(tmp_path: Path):
    shared_dir = tmp_path / "shared_user_alice"
    shared_dir.mkdir()
    real_dir = tmp_path / "sess_real_1"
    real_dir.mkdir()
    root_resolved = tmp_path.resolve()

    assert SessionArchiveService._listable_archived_directory(shared_dir, root_resolved) is False
    assert SessionArchiveService._listable_archived_directory(real_dir, root_resolved) is True


def _req(
    method: ReqMethod,
    *,
    session_id: str,
    user_id: str = "alice@example.com",
    channel_id: str = "web",
    params: dict | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        req_method=method,
        session_id=session_id,
        user_id=user_id,
        channel_id=channel_id,
        params=params if params is not None else {},
    )


def test_routed_catalog_reads_skip_lifecycle_guard_only_without_session_or_project():
    allowed = _req(ReqMethod.MCP_LIST, session_id="shared_user_alice_example_com")
    assert ExecutionRequests._skips_session_lifecycle_guard(allowed) is True

    with_session = _req(
        ReqMethod.MCP_LIST,
        session_id="shared_user_alice_example_com",
        params={"session_id": "sess_1"},
    )
    assert ExecutionRequests._skips_session_lifecycle_guard(with_session) is False

    with_project = _req(
        ReqMethod.MCP_LIST,
        session_id="shared_user_alice_example_com",
        params={"project_id": "proj_1"},
    )
    assert ExecutionRequests._skips_session_lifecycle_guard(with_project) is False

    normal_session = _req(ReqMethod.MCP_LIST, session_id="sess_1")
    assert ExecutionRequests._skips_session_lifecycle_guard(normal_session) is False


def test_routed_connector_setup_requires_matching_authenticated_user_route():
    matching = _req(
        ReqMethod.MCP_CONNECT,
        session_id="shared_user_alice_example_com",
        user_id="alice@example.com",
        channel_id="web",
        params={},
    )
    assert ExecutionRequests._skips_session_lifecycle_guard(matching) is True

    wrong_user_route = _req(
        ReqMethod.MCP_CONNECT,
        session_id="shared_user_bob_example_com",
        user_id="alice@example.com",
        channel_id="web",
        params={},
    )
    assert ExecutionRequests._skips_session_lifecycle_guard(wrong_user_route) is False

    spoofed_param_user = _req(
        ReqMethod.MCP_CONNECT,
        session_id="shared_user_alice_example_com",
        user_id="alice@example.com",
        channel_id="web",
        params={"user_id": "bob@example.com"},
    )
    assert ExecutionRequests._skips_session_lifecycle_guard(spoofed_param_user) is False

    non_web = _req(
        ReqMethod.MCP_CONNECT,
        session_id="shared_user_alice_example_com",
        user_id="alice@example.com",
        channel_id="cli",
        params={},
    )
    assert ExecutionRequests._skips_session_lifecycle_guard(non_web) is False

    with_session_param = _req(
        ReqMethod.MCP_CONNECT,
        session_id="shared_user_alice_example_com",
        user_id="alice@example.com",
        channel_id="web",
        params={"session_id": "sess_1"},
    )
    assert ExecutionRequests._skips_session_lifecycle_guard(with_session_param) is False

    bad_params = SimpleNamespace(
        req_method=ReqMethod.MCP_CONNECT,
        session_id="shared_user_alice_example_com",
        user_id="alice@example.com",
        channel_id="web",
        params=None,
    )
    assert ExecutionRequests._skips_session_lifecycle_guard(bad_params) is False


def test_project_session_inventory_excludes_shared_user_dirs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from jiuwenswarm.server.runtime.session import session_archive as sa

    sessions_dir = tmp_path / "sessions"
    (sessions_dir / "shared_user_alice").mkdir(parents=True)
    (sessions_dir / "heartbeat_run").mkdir(parents=True)
    (sessions_dir / "sess_visible").mkdir(parents=True)
    monkeypatch.setattr(sa, "get_agent_sessions_dir", lambda: sessions_dir)
    monkeypatch.setattr(lc, "state", lambda _kind, _sid: {})
    monkeypatch.setattr(lc, "raw_metadata", lambda _sid: {"project_id": "proj_1"})

    inventory = SessionArchiveService.project_session_inventory("proj_1")
    assert sorted(item.session_id for item in inventory) == ["heartbeat_run", "sess_visible"]

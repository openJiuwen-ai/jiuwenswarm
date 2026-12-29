# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""workspace.tree deletable_only session paging and uploads probe tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from jiuwenswarm.enterprise.capabilities.workspace.service import WorkspaceService

_SESSIONS = "agent/sessions"


def _session_uploads(tenant: Path, session_id: str, *names: str) -> Path:
    uploads = tenant / _SESSIONS / session_id / "uploads"
    uploads.mkdir(parents=True)
    for name in names:
        (uploads / name).write_text(name, encoding="utf-8")
    return uploads


def test_deletable_only_lists_sessions_with_nonempty_uploads(tmp_path: Path) -> None:
    tenant = tmp_path / "tenant"
    _session_uploads(tenant, "keep-b", "a.txt")
    _session_uploads(tenant, "keep-a", "b.txt")
    (tenant / _SESSIONS / "empty-uploads" / "uploads").mkdir(parents=True)
    (tenant / _SESSIONS / "no-uploads").mkdir(parents=True)
    (tenant / _SESSIONS / "file-not-dir").mkdir(parents=True)
    (tenant / _SESSIONS / "file-not-dir" / "uploads").write_text("x", encoding="utf-8")

    data = WorkspaceService(tenant_root=tenant).list_tree(
        _SESSIONS, deletable_only=True, offset=0, limit=20
    )

    assert [entry["name"] for entry in data["entries"]] == ["keep-a", "keep-b"]
    assert data["offset"] == 0
    assert data["limit"] == 20
    assert data["has_more"] is False
    assert data["next_offset"] is None
    assert all(entry["deletable"] is False for entry in data["entries"])


def test_deletable_only_pages_matched_sessions(tmp_path: Path) -> None:
    tenant = tmp_path / "tenant"
    _session_uploads(tenant, "s1", "a.txt")
    (tenant / _SESSIONS / "skip").mkdir(parents=True)
    _session_uploads(tenant, "s2", "b.txt")
    _session_uploads(tenant, "s3", "c.txt")

    svc = WorkspaceService(tenant_root=tenant)
    first = svc.list_tree(_SESSIONS, deletable_only=True, offset=0, limit=2)
    assert [entry["name"] for entry in first["entries"]] == ["s1", "s2"]
    assert first["has_more"] is True
    assert first["next_offset"] == 2

    second = svc.list_tree(_SESSIONS, deletable_only=True, offset=2, limit=2)
    assert [entry["name"] for entry in second["entries"]] == ["s3"]
    assert second["has_more"] is False
    assert second["next_offset"] is None


def test_deletable_only_hides_sessions_dir_when_no_uploads(tmp_path: Path) -> None:
    tenant = tmp_path / "tenant"
    (tenant / _SESSIONS / "empty" / "uploads").mkdir(parents=True)
    (tenant / "agent" / "workspace" / "projects").mkdir(parents=True)

    data = WorkspaceService(tenant_root=tenant).list_tree("agent", deletable_only=True)
    names = [entry["name"] for entry in data["entries"]]
    assert "sessions" not in names
    assert "workspace" in names


def test_deletable_only_skips_uploads_symlink_escaping_tenant(tmp_path: Path) -> None:
    tenant = tmp_path / "tenant"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    session = tenant / _SESSIONS / "escaped"
    session.mkdir(parents=True)
    try:
        (session / "uploads").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation requires privilege on this platform")

    _session_uploads(tenant, "keep", "ok.txt")
    data = WorkspaceService(tenant_root=tenant).list_tree(
        _SESSIONS, deletable_only=True
    )
    assert [entry["name"] for entry in data["entries"]] == ["keep"]


def test_deletable_only_skips_session_symlink_escaping_tenant(tmp_path: Path) -> None:
    tenant = tmp_path / "tenant"
    outside = tmp_path / "outside-session"
    (outside / "uploads").mkdir(parents=True)
    (outside / "uploads" / "secret.txt").write_text("secret", encoding="utf-8")
    sessions = tenant / _SESSIONS
    sessions.mkdir(parents=True)
    try:
        (sessions / "escaped").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation requires privilege on this platform")

    _session_uploads(tenant, "keep", "ok.txt")
    data = WorkspaceService(tenant_root=tenant).list_tree(
        _SESSIONS, deletable_only=True
    )
    assert [entry["name"] for entry in data["entries"]] == ["keep"]

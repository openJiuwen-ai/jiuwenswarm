"""Sandbox auto-mounts agent sessions/ as read-only for chat uploads."""
from __future__ import annotations

from pathlib import Path

from jiuwenswarm.server.runtime.agent_adapter import sysop_builder


def test_build_filesystem_policy_mounts_sessions_readonly(
    tmp_path: Path, monkeypatch,
) -> None:
    workspace = tmp_path / "agent" / "workspace"
    sessions = tmp_path / "agent" / "sessions"
    workspace.mkdir(parents=True)
    sessions.mkdir(parents=True)

    monkeypatch.setattr(sysop_builder, "_resolve_workspace_dir", lambda: workspace)
    monkeypatch.setattr(sysop_builder, "_resolve_sessions_dir", lambda: sessions)
    monkeypatch.setattr(sysop_builder, "_resolve_project_dir", lambda _override: None)
    monkeypatch.setattr(sysop_builder, "get_sandbox_startup_mode", lambda: "external")

    policy, _uploads = sysop_builder.build_filesystem_policy(None)
    binds = policy["filesystem_policy"]["bind_mounts"]
    sessions_bind = next(b for b in binds if b["host_path"] == str(sessions))
    assert sessions_bind["sandbox_path"] == str(sessions)
    assert sessions_bind["mode"] == "ro"
    assert str(sessions) in (policy["filesystem_policy"].get("read_only") or [])

    workspace_bind = next(b for b in binds if b["host_path"] == str(workspace))
    assert workspace_bind["mode"] == "rw"


def test_list_auto_managed_sandbox_paths_lists_sessions_ro(
    tmp_path: Path, monkeypatch,
) -> None:
    workspace = tmp_path / "agent" / "workspace"
    sessions = tmp_path / "agent" / "sessions"
    workspace.mkdir(parents=True)
    sessions.mkdir(parents=True)

    monkeypatch.setattr(sysop_builder, "_resolve_workspace_dir", lambda: workspace)
    monkeypatch.setattr(sysop_builder, "_resolve_sessions_dir", lambda: sessions)
    monkeypatch.setattr(sysop_builder, "_resolve_project_dir", lambda _override: None)
    monkeypatch.setattr(sysop_builder, "get_sandbox_startup_mode", lambda: "external")

    view = sysop_builder.list_auto_managed_sandbox_paths()
    deny_paths = {item["path"] for item in view["deny_write"]}
    assert str(sessions) + "/" in deny_paths
    allow_paths = {item["path"] for item in view["allow_write"]}
    assert str(workspace) + "/" in allow_paths

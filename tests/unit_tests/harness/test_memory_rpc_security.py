"""Security regression tests for memory_rpc edit path and project_dir validation."""

from __future__ import annotations

import asyncio

from jiuwenswarm.agents.harness.common.memory_rpc import (
    _validate_edit_path,
    handle_memory_edit,
)


def test_validate_edit_path_rejects_external_project_dir_injection(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("TOP_SECRET_LINE\n", encoding="utf-8")

    # External project_dir must not grant access to files outside workspace
    ok, reason = _validate_edit_path(
        str(secret),
        workspace=str(workspace),
        project_dir=str(outside),
    )
    assert not ok
    assert "not in allowed" in reason

    # Relative path combined with external project_dir must also be rejected
    ok_rel, _ = _validate_edit_path(
        "secret.txt",
        workspace=str(workspace),
        project_dir=str(outside),
    )
    assert not ok_rel

    # handle_memory_edit must not leak file contents
    resp = asyncio.run(
        handle_memory_edit(
            workspace=str(workspace),
            params={"path": str(secret), "project_dir": str(outside)},
        )
    )
    assert resp["editable"] is False
    assert resp["content_preview"] == ""


def test_validate_edit_path_rejects_arbitrary_non_memory_file_in_project_dir(tmp_path):
    workspace = tmp_path / "workspace"
    subproj = workspace / "subproj"
    subproj.mkdir(parents=True)
    env_file = subproj / ".env"
    env_file.write_text("API_SECRET=123\n", encoding="utf-8")

    # Regular source/config files inside project_dir are not memory files
    ok, _ = _validate_edit_path(
        str(env_file),
        workspace=str(workspace),
        project_dir=str(subproj),
    )
    assert not ok

    # Legitimate JIUWENSWARM.md and .jiuwen/ memory files inside workspace/project_dir remain allowed
    md_file = subproj / "JIUWENSWARM.md"
    md_file.write_text("# Memory\n", encoding="utf-8")
    ok_md, resolved_md = _validate_edit_path(
        str(md_file),
        workspace=str(workspace),
        project_dir=str(subproj),
    )
    assert ok_md
    assert resolved_md.endswith("JIUWENSWARM.md")

    jiuwen_note = subproj / ".jiuwen" / "note.md"
    jiuwen_note.parent.mkdir(parents=True)
    jiuwen_note.write_text("hello\n", encoding="utf-8")
    ok_note, _ = _validate_edit_path(
        str(jiuwen_note),
        workspace=str(workspace),
        project_dir=str(subproj),
    )
    assert ok_note

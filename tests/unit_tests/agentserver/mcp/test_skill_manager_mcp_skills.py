# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests: skill management ignores connector-bundled MCP skills.

Design: MCP-bundled skills live under ``<workspace>/mcp/skills/<name>/``,
physically isolated from user skills and owned by the connector lifecycle.
They must NOT appear in ``skills.list`` ("My Skills") or be managed there:
``SkillManager._scan_local_skills`` scans only ``<workspace>/skills``.

Per-session agent runs still discover them through the adapter's
``_skill_scan_dirs``, which reads ``state_store.connected_mcp_skill_dirs``
(via ``SkillManager._mcp_skills_dirs``) independently of the listing.
"""

from __future__ import annotations

from pathlib import Path

from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager


def _mk_skill(dir_path: Path, name: str, body: str = "body") -> None:
    dir_path.mkdir(parents=True, exist_ok=True)
    (dir_path / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: x\n---\n{body}", encoding="utf-8"
    )


def _new_manager(workspace: Path, monkeypatch) -> SkillManager:
    skills_dir = workspace / "skills"
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skill_manager.get_agent_skills_dir",
        lambda: skills_dir,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skilldev.state_utils.get_agent_skills_dir",
        lambda: skills_dir,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skill_manager._get_state_file",
        lambda: skills_dir / "skills_state.json",
    )
    return SkillManager(workspace_dir=str(workspace))


def _patch_connected_dirs(monkeypatch, workspace: Path, names: list[str]) -> None:
    """Stub the derived mcp-scan-dirs lookup to return given MCPs."""
    skills_root = workspace / "mcp" / "skills"
    payload = [{"name": n, "dir": str(skills_root / f"{n}")} for n in names]
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.mcp.state_store.connected_mcp_skill_dirs",
        lambda: list(payload),
    )


def test_scan_finds_user_skills_only(tmp_path: Path, monkeypatch) -> None:
    """Only workspace/skills/* is scanned, even with a connected connector."""
    _mk_skill(tmp_path / "skills" / "user-skill", "user-skill")
    _mk_skill(tmp_path / "mcp" / "skills" / "feishu" / "lark-doc", "lark-doc")
    _patch_connected_dirs(monkeypatch, tmp_path, ["feishu"])
    mgr = _new_manager(tmp_path, monkeypatch)
    found = {s["name"] for s in mgr._scan_local_skills()}
    assert found == {"user-skill"}


def test_enabled_skill_names_exclude_connector_skills(
    tmp_path: Path, monkeypatch
) -> None:
    """list_enabled_skill_names backs workspace APIs, not connector skills."""
    _mk_skill(tmp_path / "skills" / "user-skill", "user-skill")
    _mk_skill(tmp_path / "mcp" / "skills" / "feishu" / "lark-doc", "lark-doc")
    _patch_connected_dirs(monkeypatch, tmp_path, ["feishu"])
    mgr = _new_manager(tmp_path, monkeypatch)
    assert mgr.list_enabled_skill_names() == ["user-skill"]


def test_mcp_skills_dirs_still_feed_session_scan(
    tmp_path: Path, monkeypatch
) -> None:
    """The derived dirs remain available for per-session agent runs."""
    cdir = tmp_path / "mcp" / "skills" / "feishu"
    _mk_skill(cdir / "lark-doc", "lark-doc")
    _patch_connected_dirs(monkeypatch, tmp_path, ["feishu"])
    assert SkillManager._mcp_skills_dirs() == [
        {"name": "feishu", "dir": str(cdir)}
    ]

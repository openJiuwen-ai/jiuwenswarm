from __future__ import annotations

import sys

from jiuwenswarm.common import custom_agent_runtime


def test_team_mcp_server_command_uses_executable_in_enterprise_when_available(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr("jiuwenswarm.common.edition.is_enterprise", lambda: True)
    monkeypatch.setattr(
        custom_agent_runtime.shutil,
        "which",
        lambda name: f"/usr/local/bin/{name}",
    )

    cmd = custom_agent_runtime.team_mcp_server_command()
    assert len(cmd) == 1
    assert cmd[0].endswith(("openjiuwen-team-mcp", "openjiuwen-team-mcp.exe"))


def test_team_mcp_server_command_falls_back_to_python_module_when_missing(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr("jiuwenswarm.common.edition.is_enterprise", lambda: True)
    monkeypatch.setattr(custom_agent_runtime.shutil, "which", lambda _name: None)

    assert custom_agent_runtime.team_mcp_server_command() == [
        sys.executable,
        "-m",
        "openjiuwen.agent_teams.mcp",
    ]


def test_team_mcp_server_command_uses_python_module_in_personal_edition(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr("jiuwenswarm.common.edition.is_enterprise", lambda: False)
    monkeypatch.setattr(
        custom_agent_runtime.shutil,
        "which",
        lambda name: f"/usr/local/bin/{name}",
    )

    assert custom_agent_runtime.team_mcp_server_command() == [
        sys.executable,
        "-m",
        "openjiuwen.agent_teams.mcp",
    ]

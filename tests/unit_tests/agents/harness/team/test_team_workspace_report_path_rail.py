"""User-facing delivery uses the durable team workspace, not the short alias."""

import pytest

from jiuwenswarm.agents.harness.team.rails.team_workspace_report_path_rail import (
    TeamWorkspaceReportPathRail,
)


class _Builder:
    def __init__(self) -> None:
        self.section = None

    def add_section(self, section) -> None:
        self.section = section


def _content(section) -> str:
    body = section.content
    return body["cn"] if isinstance(body, dict) else body


@pytest.mark.asyncio
async def test_alias_delivery_uses_durable_workspace():
    durable = r"C:\Users\liutao\.jiuwenswarm\.agent_teams\demo\team-workspace"
    alias = r"C:\Users\liutao\AppData\Local\Temp\ojt\58b95b1757d5712e"
    rail = TeamWorkspaceReportPathRail(root_dir=durable)
    rail.system_prompt_builder = _Builder()
    rail._access_root = alias

    await rail.before_model_call(None)

    text = _content(rail.system_prompt_builder.section)
    assert alias in text
    assert durable in text
    assert "not the temporary alias" in text
    assert "Do not invent an absolute path under the team collaboration root" not in text


@pytest.mark.asyncio
async def test_same_root_keeps_project_directory_delivery():
    root = r"D:\work\team-workspace"
    rail = TeamWorkspaceReportPathRail(root_dir=root)
    rail.system_prompt_builder = _Builder()
    # Match init(): _root_dir is abspath'd. A raw Windows literal differs on POSIX.
    rail._access_root = rail._root_dir

    await rail.before_model_call(None)

    text = _content(rail.system_prompt_builder.section)
    assert "Do not invent an absolute path under the team collaboration root" in text
    assert "temporary alias" not in text

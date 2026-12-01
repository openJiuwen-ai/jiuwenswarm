# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Prompt rail for reporting real team workspace artifact paths."""

from __future__ import annotations

import os

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.core.sys_operation import OperationMode
from openjiuwen.harness.prompts import PromptSection
from openjiuwen.harness.rails.base import DeepAgentRail

try:
    from openjiuwen.agent_teams.team_workspace import team_workspace_access_path
except ImportError:
    # Support runtimes that still load an older agent-core build.
    team_workspace_access_path = None


class TeamWorkspaceReportPathRail(DeepAgentRail):
    """Inject guidance for reporting real shared-workspace artifact paths."""

    priority = 5

    def __init__(
        self,
        *,
        root_dir: str,
        team_id: str | None = None,
        language: str = "cn",
    ) -> None:
        super().__init__()
        self.system_prompt_builder = None
        self._root_dir = os.path.abspath(os.path.expanduser(root_dir))
        self._team_id = team_id or ""
        self._language = language
        self._access_root = self._root_dir

    def init(self, agent) -> None:
        self.system_prompt_builder = getattr(agent, "system_prompt_builder", None)
        self._access_root = self._root_dir
        operation = getattr(getattr(agent, "deep_config", None), "sys_operation", None)
        if team_workspace_access_path is not None and getattr(operation, "mode", None) == OperationMode.LOCAL:
            self._access_root = team_workspace_access_path(self._root_dir)

    def uninit(self, agent) -> None:
        if self.system_prompt_builder is not None:
            self.system_prompt_builder.remove_section("team_workspace_report_paths")
        self.system_prompt_builder = None

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        _ = ctx
        if self.system_prompt_builder is None:
            return

        content = (
            "# Team Workspace Artifact Paths\n\n"
            "- Session project directory (`project_dir` / 当前项目目录，见运行时目录上下文): "
            "user-facing open/preview root for deliverables.\n"
            f"- Team collaboration root: `{self._access_root}`\n"
            "- Use that absolute path directly for team files in file tools, Shell and member messages.\n"
            "- User-facing final deliverables must exist under the session project directory "
            "(write there directly, or copy once into it before delivery). "
            "Do not invent an absolute path under the team collaboration root for user delivery.\n"
            "- If the runtime directory context shows the session project directory as unset "
            "(当前项目目录：未设置) or that section is missing, use the current working directory "
            "(cwd) / task work path from that context as the user-facing delivery root instead; "
            "still do not invent a path under the team collaboration root.\n"
            "- Call `send_file_to_user` once per user-facing deliverable with the real absolute "
            "path of the file on disk (prefer the path returned by `write_file`, the generator, "
            "or realpath). That path must be under the session project directory when set, "
            "otherwise under the cwd / task work path above. "
            "- A file name or path in `send_message`, the final response, or a task-completion "
            "summary does not deliver the file and must not replace `send_file_to_user`.\n"
            "- Report to teammates the real absolute path under the session project directory "
            "(same path used for the user-facing deliverable).\n"
        )
        self.system_prompt_builder.add_section(
            PromptSection(
                name="team_workspace_report_paths",
                content={"cn": content, "en": content},
                priority=67,
            )
        )

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Prompt rail for reporting real team workspace artifact paths."""

from __future__ import annotations

import logging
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

logger = logging.getLogger(__name__)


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
        self._access_root: str | None = None
        self._operation_mode: OperationMode | None = None

    def init(self, agent) -> None:
        self.system_prompt_builder = getattr(agent, "system_prompt_builder", None)
        self._access_root = None
        operation = getattr(getattr(agent, "deep_config", None), "sys_operation", None)
        self._operation_mode = getattr(operation, "mode", None)
        if team_workspace_access_path is not None and self._operation_mode == OperationMode.LOCAL:
            try:
                self._access_root = team_workspace_access_path(self._root_dir) or self._root_dir
            except (OSError, RuntimeError) as exc:
                logger.warning("Team workspace path resolver failed (%s); using the original path", type(exc).__name__)
                self._access_root = self._root_dir

    def uninit(self, agent) -> None:
        if self.system_prompt_builder is not None:
            self.system_prompt_builder.remove_section("team_workspace_report_paths")
        self.system_prompt_builder = None

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        _ = ctx
        if self.system_prompt_builder is None:
            return

        durable = self._root_dir
        alias = self._access_root if self._access_root and self._access_root != durable else None
        if alias:
            collaboration = (
                f"- Team collaboration root for file tools and Shell: `{alias}`\n"
                "- That path is a short alias of the durable team workspace. "
                "Use it in file tools and Shell. Pass that draft path to teammates.\n"
                f"- Durable team workspace: `{durable}`\n"
            )
            unset_delivery = (
                "- If the runtime directory context shows the session project directory as unset "
                "(当前项目目录：未设置) or that section is missing, keep writing through the short alias, "
                f"and give the user and `send_file_to_user` the same file under `{durable}`. "
                "Do not tell the user the temporary alias path, and do not invent another directory.\n"
            )
        elif self._access_root:
            collaboration = (
                f"- Team collaboration root: `{self._access_root}`\n"
                "- Use that absolute path in file tools and Shell for shared drafts. "
                "Pass the draft path to teammates when handing off work in progress.\n"
            )
            unset_delivery = (
                "- If the runtime directory context shows the session project directory as unset "
                "(当前项目目录：未设置) or that section is missing, use the current working directory "
                "(cwd) / task work path from that context as the user-facing delivery root instead; "
                "still do not invent a path under the team collaboration root.\n"
            )
        elif self._operation_mode == OperationMode.SANDBOX:
            collaboration = (
                "- Use the team workspace path exposed by the sandbox for shared drafts. "
                "The legacy `.team/` link is relative to the member workspace. "
                "Use that link only if its target is accessible inside the sandbox. "
                "If the sandbox has no accessible team workspace, report that the shared directory is unavailable.\n"
            )
            unset_delivery = (
                "- If the runtime directory context shows the session project directory as unset "
                "(当前项目目录：未设置) or that section is missing, use the sandbox team workspace "
                "as the user-facing delivery root. Do not invent another directory.\n"
            )
        else:
            collaboration = (
                "- Use the existing `.team/` link in the member workspace for shared drafts. "
                "In Shell, resolve that link from the member workspace.\n"
            )
            unset_delivery = (
                "- If the runtime directory context shows the session project directory as unset "
                "(当前项目目录：未设置) or that section is missing, use the current working directory "
                "(cwd) / task work path from that context as the user-facing delivery root instead; "
                "still do not invent a path under the team collaboration root.\n"
            )
        if alias:
            delivery_rule = (
                "- When the session project directory is set, user-facing final deliverables live under it. "
                "When it is unset, they live in the durable team workspace above. "
                "Do not invent another directory, and do not give the user the temporary alias.\n"
            )
            send_rule = (
                "- Call `send_file_to_user` once per user-facing deliverable with the real absolute "
                "path of the file on disk. When the session project directory is set, that path is under it. "
                f"When it is unset, pass the file under `{durable}`, not the temporary alias. "
                "Send each file once even if it is reachable through multiple path aliases.\n"
            )
        else:
            delivery_rule = (
                "- User-facing final deliverables must exist under the session project directory "
                "(write there directly, or copy once into it before delivery). "
                "Do not invent an absolute path under the team collaboration root for user delivery.\n"
            )
            send_rule = (
                "- Call `send_file_to_user` once per user-facing deliverable with the real absolute "
                "path of the file on disk (prefer the path returned by `write_file`, the generator, "
                "or realpath). That path must be under the session project directory when set, "
                "otherwise under the cwd / task work path above. "
                "Send each file once even if it is reachable through multiple path aliases.\n"
            )

        content = (
            "# Team Workspace Artifact Paths\n\n"
            "- Session project directory (`project_dir` / 当前项目目录，见运行时目录上下文): "
            "user-facing open/preview root when it is set.\n"
            f"{collaboration}"
            f"{delivery_rule}"
            f"{unset_delivery}"
            f"{send_rule}"
            "- A file name or path in `send_message`, the final response, or a task-completion "
            "summary does not deliver the file and must not replace `send_file_to_user`.\n"
            "- For final deliverables, report to teammates the same absolute path used for user delivery.\n"
        )
        self.system_prompt_builder.add_section(
            PromptSection(
                name="team_workspace_report_paths",
                content={"cn": content, "en": content},
                priority=67,
            )
        )

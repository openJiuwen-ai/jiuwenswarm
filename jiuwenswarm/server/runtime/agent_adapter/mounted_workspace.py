# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Use the AgentOS user mount only for framework-owned prompt metadata."""

import asyncio
import os
import stat
from pathlib import Path

from openjiuwen.core.sys_operation.base import OperationMode
from openjiuwen.core.sys_operation.result import ReadFileData, ReadFileResult
from openjiuwen.harness.rails import SkillUseRail as CoreSkillUseRail
from openjiuwen.harness.rails import TaskPlanningRail as CorePlanningRail
from openjiuwen.harness.rails.context_engineer.context_assemble_rail import (
    ContextAssembleRail as CoreContextRail,
)

from jiuwenswarm.common.agentos_runtime import is_agentos_runtime
from jiuwenswarm.common.eval_mode import is_eval_mode
from jiuwenswarm.common.paths import get_agent_skills_dir, get_agent_workspace_dir
from jiuwenswarm.common.safe_archive import _open_source_file


_CONTEXT_FILES = frozenset({"AGENT.md", "SOUL.md", "HEARTBEAT.md", "IDENTITY.md", "USER.md"})
_MAX_CONTEXT_BYTES = 1024 * 1024


def _mounted_root(operation, workspace=None) -> Path | None:
    if not is_agentos_runtime() or is_eval_mode():
        return None
    if getattr(operation, "mode", None) != OperationMode.SANDBOX:
        return None
    if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
        return None
    gateway = getattr(operation, "sandbox_gateway_config", None)
    launcher = getattr(gateway, "launcher_config", None)
    if getattr(launcher, "sandbox_type", None) != "adx-environment":
        return None
    # The ADX host path can differ from the AgentServer path. The managed
    # workspace is mounted at the same target in both environments.
    root = get_agent_workspace_dir()
    if not root.is_absolute() or (workspace is not None and Path(getattr(workspace, "root_path", "") or ".") != root):
        return None
    extra = getattr(launcher, "extra_params", None)
    mounts = extra.get("mounts") if isinstance(extra, dict) else None
    if not isinstance(mounts, (list, tuple)):
        return None
    targets = []
    for mount in mounts:
        if not isinstance(mount, dict) or not isinstance(mount.get("target"), str):
            return None
        targets.append(Path(mount["target"]))
    if targets.count(root) != 1 or any(".." in target.parts or root in target.parents for target in targets):
        return None
    return root


def _read_metadata(root: Path, relative: Path, *, header: bool = False) -> str | None:
    """Only read single-link regular files. None delegates to the original backend."""
    if ".." in relative.parts:
        return None
    limit = 64 * 1024 if header else _MAX_CONTEXT_BYTES
    try:
        with os.fdopen(_open_source_file(root, relative), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return None
            data = stream.read(limit + 1)
        if len(data) > limit:
            if not header:
                return None
            # A partial line must never be mistaken for a closing YAML delimiter.
            data = data[:limit].rpartition(b"\n")[0]
        return data.decode("utf-8")
    except FileNotFoundError:
        return "" if not header and root.is_dir() else None
    except (OSError, ValueError):
        return None


class SkillUseRail(CoreSkillUseRail):
    async def _load_front_matter(self, path: Path) -> dict | None:
        try:
            root = _mounted_root(self.sys_operation)
            if root and path.name == "SKILL.md" and path.is_relative_to(get_agent_skills_dir()):
                text = await asyncio.to_thread(_read_metadata, root, path.relative_to(root), header=True)
                parsed = self._split_front_matter(text) if text else None
                if parsed is not None:
                    return parsed[0]
        except (OSError, ValueError):
            pass
        # Cache only the parsed header of local files. Core still performs
        # discovery, permission filtering and language selection on every scan.
        from openjiuwen.core.sys_operation.local.fs_operation import FsOperation

        from jiuwenswarm.common.extension_cache import aload

        if is_agentos_runtime() or is_eval_mode() or not path.is_absolute():
            return await super()._load_front_matter(path)
        if self.sys_operation is not None:
            if getattr(self.sys_operation, "mode", None) != OperationMode.LOCAL:
                return await super()._load_front_matter(path)
            fs = self.sys_operation.fs()
            if type(fs) is not FsOperation or getattr(fs._run_config, "restrict_to_sandbox", False):
                return await super()._load_front_matter(path)
        return await aload("skill", path, super()._load_front_matter, self._skill_read_scope())


class _PromptReader:
    """Never register this reader as the agent's operation or a tool backend."""

    mode = OperationMode.SANDBOX

    def __init__(self, operation, root: Path):
        self.operation = operation
        self.sandbox_gateway_config = operation.sandbox_gateway_config
        self.root = root

    def fs(self):
        return self

    async def read_file(self, path: str, **options) -> ReadFileResult:
        target = Path(path)
        if not options and target.parent == self.root and target.name in _CONTEXT_FILES:
            text = await asyncio.to_thread(_read_metadata, self.root, Path(target.name))
            if text is not None:
                return ReadFileResult(code=0, message="success", data=ReadFileData(
                    path=path, content=text, mode="text",
                ))
        return await self.operation.fs().read_file(path, **options)


class ContextAssembleRail(CoreContextRail):
    def set_sys_operation(self, sys_operation):
        self._operation = sys_operation
        self._bind_reader()

    def set_workspace(self, workspace):
        super().set_workspace(workspace)
        self._bind_reader()

    def _bind_reader(self):
        operation = getattr(self, "_operation", None)
        root = _mounted_root(operation, self.workspace) if self.workspace else None
        super().set_sys_operation(_PromptReader(operation, root) if root else operation)


def _absent_todo(root: Path, relative: Path) -> bool:
    try:
        os.close(_open_source_file(root, relative))
    except FileNotFoundError:
        return root.is_dir()
    except OSError:
        pass
    return False


class TaskPlanningRail(CorePlanningRail):
    async def _todo_file_exists(self, tool, session_id: str) -> bool:
        # Core separately checks prior assistant messages after a negative probe.
        root = _mounted_root(self.sys_operation, self.workspace) if self.workspace else None
        if root and getattr(tool, "operation", None) is self.sys_operation:
            try:
                path = tool.get_file_path(session_id)
                relative = Path(path).relative_to(root)
            except (AttributeError, TypeError, ValueError):
                return await super()._todo_file_exists(tool, session_id)
            if relative.is_relative_to("todo") and ".." not in relative.parts and relative.name == "todo.json":
                async with tool.lock_file(path):
                    if await asyncio.to_thread(_absent_todo, root, relative):
                        return False
        return await super()._todo_file_exists(tool, session_id)

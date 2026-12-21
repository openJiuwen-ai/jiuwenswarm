# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Supply the platform sandbox default before Agent Core applies its LOCAL default."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from openjiuwen.agent_teams.paths import team_home, team_session_worktrees_dir
from openjiuwen.agent_teams.schema.deep_agent_spec import SysOperationSpec
from openjiuwen.core.sys_operation import OperationMode

from jiuwenswarm.common import config as settings
from jiuwenswarm.common.utils import resolve_team_skill_library_dirs


def _mount_skill_libraries(fs: dict[str, Any]) -> None:
    """Expose registered libraries without changing existing project or user grants."""
    mounts = fs.setdefault("bind_mounts", [])
    existing = {Path(m["sandbox_path"]) for m in mounts}
    for root in resolve_team_skill_library_dirs():
        path = Path(root).expanduser().resolve()
        if path == path.parent or not path.is_dir():
            continue
        if any(path.is_relative_to(parent) for parent in existing):
            continue
        mounts.append({"host_path": str(path), "sandbox_path": str(path), "mode": "ro"})
        fs.setdefault("read_only", []).append(str(path))
        existing.add(path)


def _member_writable_dirs(spec: Any, session_id: str) -> list[str]:
    home = team_home(spec.team_name)
    paths = [home / "workspaces"]
    if session_id and getattr(spec.worktree, "enabled", False):
        paths.append(team_session_worktrees_dir(spec.team_name, session_id))
    for path in paths:
        # Never promote a symlink to another session into a writable bind.
        if path.resolve() != home.resolve() / path.relative_to(home):
            raise ValueError("Team sandbox mount escapes its expected directory")
        path.mkdir(parents=True, exist_ok=True)
    return [str(path.resolve()) for path in paths]


def bind_member_sandbox(
    spec: Any, config: dict[str, Any], project_dir: str | None, team_ws_root: str | Path,
    *, session_id: str = "",
) -> None:
    """Respect explicit member operations and the separate Windows DLL guard."""
    targets = [agent for agent in spec.agents.values() if agent.sys_operation is None]
    if not targets or not (config.get("sandbox") or {}).get("enabled"):
        return
    if settings.is_dll_sandbox_enabled(config):
        return

    from jiuwenswarm.server.runtime.agent_adapter.sysop_builder import create_sandbox_sysop_card

    runtime = settings.get_sandbox_runtime(cfg=config)
    endpoint = settings.get_sandbox_endpoint(cfg=config)
    kind = endpoint["type"]
    launcher = endpoint["launcher_type"]
    plugin = bool(launcher) and launcher != "pre_deploy"
    url = endpoint["url"]
    if kind == "jiuwenbox" and not plugin:
        from jiuwenswarm.server.sandbox.jiuwenbox_runner import JiuwenBoxRunner

        owned = JiuwenBoxRunner.instance().get_owned_endpoint()
        if owned is not None:
            url = f"http://{owned[0]}:{owned[1]}"
    if not plugin and not (url and kind):
        raise RuntimeError("Team sandbox enabled without an endpoint")

    workspace = Path(team_ws_root).expanduser().resolve()
    if kind == "jiuwenbox" and not plugin:
        # Member workspaces are siblings of team-workspace. Do not expose the
        # whole team home (journals, recovery state) to make them accessible.
        files = runtime["files"]
        files["allow"] = [*files["allow"], *_member_writable_dirs(spec, session_id)]

    card = create_sandbox_sysop_card(
        url, kind, project_dir=project_dir, shared_dir=workspace,
        files_runtime=runtime["files"],
        excluded_commands=runtime["excluded_commands"],
        idle_ttl_seconds=runtime["idle_ttl_seconds"],
        idle_check_interval=runtime["idle_check_interval"],
        fallback_on_failure=runtime["fallback_on_failure"],
        startup_mode=endpoint["startup_mode"],
        launcher_type=launcher or None,
        launcher_params=settings.get_sandbox_launcher_params(launcher, cfg=config) if plugin else None,
    )
    if card is None or card.mode != OperationMode.SANDBOX or card.gateway_config is None:
        raise RuntimeError("Could not initialize team sandbox")

    # Core reuses a registered operation by id alone. Keep backend scope and
    # custom_id intact, but never reuse a different team's mounts or stale policy.
    gateway = card.gateway_config
    if kind == "jiuwenbox" and not plugin:
        policy = gateway.launcher_config.extra_params["policy"]
        _mount_skill_libraries(policy["filesystem_policy"])
    identity = [spec.team_name, str(workspace), gateway.model_dump(mode="json")]
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
    operation_id = f"team_{digest}"
    isolation = gateway.isolation
    isolation.prefix = f"{isolation.prefix or ''}{operation_id}_"
    operation = SysOperationSpec(
        id=operation_id, mode=card.mode, work_config=card.work_config, gateway_config=gateway,
    )
    for agent in targets:
        agent.sys_operation = operation.model_copy(deep=True)

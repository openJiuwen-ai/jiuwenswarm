# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""code 适配器 _sync_sandbox_workspace 同构调用点（S_04 N20，评审 #205832477）。

插件载体 + code 模式下工作区变化须经同步重建 sysop；失败 best-effort 不阻断。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import jiuwenswarm.server.runtime.agent_adapter.interface_code as code_mod
from jiuwenswarm.server.runtime.agent_adapter.interface_code import (
    JiuwenSwarmCodeAdapter,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)


def _bare(tmp_path) -> JiuwenSwarmCodeAdapter:
    adapter = JiuwenSwarmCodeAdapter.__new__(JiuwenSwarmCodeAdapter)
    adapter._instance = SimpleNamespace(
        deep_config=None, ability_manager=SimpleNamespace(add=lambda card: None)
    )
    adapter._agent_workspace_dir = str(tmp_path)
    adapter._project_dir = str(tmp_path)
    adapter._workspace_dir = str(tmp_path)
    adapter._sandbox_active_workspace_root = None
    adapter._stream_event_rail = None
    adapter._runtime_prompt_rail = None
    adapter._project_memory_rail = None
    return adapter


@pytest.mark.asyncio
async def test_code_runtime_config_syncs_sandbox_workspace(monkeypatch, tmp_path) -> None:
    adapter = _bare(tmp_path)
    monkeypatch.setattr(code_mod, "get_sandbox_runtime", lambda: {"enabled": False})
    for name in (
        "_seed_runtime_cwd",
        "_remote_sandbox_workspace",
        "_resolve_runtime_language",
        "_resolve_prompt_channel",
        "_resolve_output_language",
        "_register_shared_tool",
        "_schedule_runtime_state_write",
        "_refresh_acp_runtime_tools",
        "_update_prompt_for_mode",
    ):
        monkeypatch.setattr(adapter, name, lambda *a, **kw: None)
    for name in (
        "_update_rails_for_mode",
        "_set_user_interaction_enabled",
        "_update_tools_for_mode",
        "_update_session_tools",
    ):

        async def _noop(*a, **kw):
            return None

        monkeypatch.setattr(adapter, name, _noop)

    synced: list = []

    async def _record(workspace):
        synced.append(workspace)

    monkeypatch.setattr(adapter, "_sync_sandbox_workspace", _record)
    cfg = JiuWenSwarmDeepAdapter._RuntimeConfig(
        session_id="sess-1", project_dir=str(tmp_path), cwd=str(tmp_path), workspace=str(tmp_path)
    )

    await adapter._update_runtime_config_with_path_context(cfg)

    # 以解析后的会话工作区调用同步（projectless 首轮把 isolation key 从
    # 组卡回退值重新分槽到 chat-N 工作区，S_04 N20）。
    assert synced and Path(synced[0]).resolve() == tmp_path.resolve()

    # 同步失败 best-effort：只记 warning，不阻断 runtime config。
    async def _boom(workspace):
        raise RuntimeError("sync down")

    monkeypatch.setattr(adapter, "_sync_sandbox_workspace", _boom)
    await adapter._update_runtime_config_with_path_context(cfg)

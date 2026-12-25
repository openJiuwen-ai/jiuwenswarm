# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""code 适配器经 _reconcile_sandbox 接入工作区补丁（S_04 N20，评审 #205832477）。

deep 与 code 的 runtime config 同构调用点都走 ``_reconcile_sandbox``：沙箱开启且工作区
变化时热更策略，并（宿主挂载的插件载体）以解析后的会话工作区同步沙箱实例；失败
best-effort，不阻断 runtime config。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import jiuwenswarm.server.runtime.agent_adapter.interface_deep as deep_mod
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


def _stub_runtime(adapter, monkeypatch, *, enabled: bool) -> None:
    monkeypatch.setattr(deep_mod, "get_sandbox_runtime", lambda: {"enabled": enabled})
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


def _config(tmp_path) -> JiuWenSwarmDeepAdapter._RuntimeConfig:
    return JiuWenSwarmDeepAdapter._RuntimeConfig(
        session_id="sess-1", project_dir=str(tmp_path), cwd=str(tmp_path), workspace=str(tmp_path)
    )


@pytest.mark.asyncio
async def test_code_runtime_config_reconciles_sandbox_with_resolved_workspace(
    monkeypatch, tmp_path
) -> None:
    adapter = _bare(tmp_path)
    adapter._remote_workspace = lambda: None  # 宿主挂载的载体（非远端工作区）
    patch = AsyncMock()
    sync = AsyncMock()
    adapter.apply_sandbox_runtime_patch = patch
    adapter._sync_sandbox_workspace = sync
    _stub_runtime(adapter, monkeypatch, enabled=True)

    await adapter._update_runtime_config_with_path_context(_config(tmp_path))

    # 以解析后的会话工作区补策略、同步沙箱实例（projectless 首轮把工作区从组卡回退值
    # 重新解析到 chat-N 工作区，S_04 N20）。
    patch.assert_awaited_once_with({"enabled": True}, files_changed=True)
    sync.assert_awaited_once()
    assert Path(sync.await_args.args[0]).resolve() == tmp_path.resolve()


@pytest.mark.asyncio
async def test_code_runtime_config_survives_reconcile_failure(monkeypatch, tmp_path) -> None:
    """同步失败 best-effort：只记 warning，不阻断 runtime config。"""
    adapter = _bare(tmp_path)
    adapter._remote_workspace = lambda: None
    adapter.apply_sandbox_runtime_patch = AsyncMock()
    boom = AsyncMock(side_effect=RuntimeError("sync down"))
    adapter._sync_sandbox_workspace = boom
    _stub_runtime(adapter, monkeypatch, enabled=True)

    await adapter._update_runtime_config_with_path_context(_config(tmp_path))  # 不抛出

    boom.assert_awaited_once()
    assert adapter._sandbox_active_workspace_root  # 工作区标记已更新


@pytest.mark.asyncio
async def test_code_runtime_config_skips_reconcile_when_sandbox_disabled(
    monkeypatch, tmp_path
) -> None:
    adapter = _bare(tmp_path)
    adapter.apply_sandbox_runtime_patch = AsyncMock()
    adapter._sync_sandbox_workspace = AsyncMock()
    _stub_runtime(adapter, monkeypatch, enabled=False)

    await adapter._update_runtime_config_with_path_context(_config(tmp_path))

    adapter.apply_sandbox_runtime_patch.assert_not_awaited()
    adapter._sync_sandbox_workspace.assert_not_awaited()

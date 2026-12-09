# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Code 模式必须挂技能链两条 rail（凭证注入 + 活跃状态）。

回归 BUG20261124415174：code 会话首次创建时 `_build_agent_rails` 的固定
清单缺 `SkillCredentialInjectionRail` / `SkillActiveStateRail`，
`react.skill_envs` 没有注入通道，技能脚本读不到凭据 env，以参数缺失类
错误失败。reload 路径（基类 `_get_current_agent_rails`）会补建，所以
故障只在「新会话 + 未中途 configure」时稳定复现。

回归 BUG20261202429073：挂上 rail 还不够——code 的
`_update_runtime_config_with_path_context` 此前全文零处 set_sessions_root，
rail 停在构造期 root 快照（后台 prewarm/reload 无租户绑定，root 落到
workspace_dir 推算路径），激活写入按「会话不存在」静默丢弃，SKILL_GATE
读侧恒 None → 拦截死循环。必须每请求刷新（对齐 deep 的
`_apply_runtime_config_stages`）。

NOTE: 复用 lsp_rail / overflow 测试的 mock 注入模式 —— InMemoryTrajectoryRegistry
在已发布的 openjiuwen 包里尚不存在，需在 import 链解析前注入 mock。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import openjiuwen.agent_evolving.trajectory as _traj_mod
if not hasattr(_traj_mod, "InMemoryTrajectoryRegistry"):
    _traj_mod.InMemoryTrajectoryRegistry = MagicMock

import jiuwenswarm.common.utils as _common_utils
import jiuwenswarm.server.runtime.agent_adapter.interface_code as _ic_mod

JiuwenSwarmCodeAdapter = _ic_mod.JiuwenSwarmCodeAdapter
_RAIL_BUILD_NAMES = getattr(_ic_mod, "_RAIL_BUILD_NAMES")
_FIXED_RAIL_NAMES = JiuwenSwarmCodeAdapter._FIXED_RAIL_NAMES


def _capture_rail_infos(config=None, config_base=None):
    """桩掉 _instantiate_rails，回放 _build_agent_rails 组装的 RailBuildInfo 列表。

    _build_agent_rails 末尾会调 _instantiate_rails 把列表实例化成 rail；桩成
    原样返回可避免真实 rail 构造的重依赖，只校验条目本身。
    """
    adapter = JiuwenSwarmCodeAdapter()
    captured: list = []
    real_instantiate = adapter._instantiate_rails

    def _passthrough_instantiate(rail_infos, config_base_arg, *args, **kwargs):
        captured.extend(rail_infos)
        return rail_infos

    object.__setattr__(adapter, "_instantiate_rails", _passthrough_instantiate)
    try:
        adapter._build_agent_rails(
            config=config or {},
            config_base=config_base or {},
            mode="code",
        )
    finally:
        object.__setattr__(adapter, "_instantiate_rails", real_instantiate)
    return adapter, captured


def test_build_agent_rails_mounts_skill_credential_and_active_state():
    """两条技能 rail 必须与 interface_deep 一样建在固定清单最前面。"""
    _, rail_infos = _capture_rail_infos()
    attr_names = [ri.attr_name for ri in rail_infos]

    assert attr_names, "_build_agent_rails should return a non-empty rail list"
    assert attr_names[0] == "_skill_credential_injection_rail", (
        "code mode must mount SkillCredentialInjectionRail first (parity with "
        f"interface_deep._build_agent_rails insert(0)); got {attr_names[:3]}"
    )
    assert attr_names[1] == "_skill_active_state_rail", (
        "code mode must mount SkillActiveStateRail second; "
        f"got {attr_names[:3]}"
    )


def test_skill_rails_use_inherited_builders():
    """装配条目必须复用父类 builder，凭证与活跃状态共享同一会话 id 契约。"""
    adapter, rail_infos = _capture_rail_infos()
    by_attr = {ri.attr_name: ri for ri in rail_infos}

    credential = by_attr["_skill_credential_injection_rail"]
    active_state = by_attr["_skill_active_state_rail"]
    assert credential.build_func == adapter._build_skill_credential_injection_rail
    assert active_state.build_func == adapter._build_skill_active_state_rail


def test_skill_rails_receive_runtime_config_not_config_base():
    """react.skill_envs 在 runtime config 里；传 config_base 会让注入目录恒空。"""
    skill_envs = {"huawei-cloud-skill-submit": {"DOMAIN_ID": "demo-domain"}}
    config = {"skill_envs": skill_envs}
    config_base = {"react": {"skill_envs": {}}}
    _, rail_infos = _capture_rail_infos(config=config, config_base=config_base)
    by_attr = {ri.attr_name: ri for ri in rail_infos}

    for attr in ("_skill_credential_injection_rail", "_skill_active_state_rail"):
        assert by_attr[attr].params == {"config": config}, (
            f"{attr} must be built from runtime config (skill_envs lives there)"
        )
    assert (
        by_attr["_skill_credential_injection_rail"].params["config"]["skill_envs"]
        == skill_envs
    )


def test_build_agent_rails_does_not_mount_skill_sleep_rail():
    """SkillSleepRail 属演进能力，code 的 _reconcile_evolution_rails 会主动停用。"""
    _, rail_infos = _capture_rail_infos()
    assert "_skill_sleep_rail" not in [ri.attr_name for ri in rail_infos]


def test_fixed_rail_names_contains_skill_rails():
    """两个名字必须在固定集里：config.yaml 配了也只跳过，不重复注册。"""
    assert "SkillCredentialInjectionRail" in _FIXED_RAIL_NAMES
    assert "SkillActiveStateRail" in _FIXED_RAIL_NAMES
    # 固定 rail 不走动态映射（配在 modes.code.rails 会被 unknown 分支跳过）
    assert "SkillCredentialInjectionRail" not in _RAIL_BUILD_NAMES
    assert "SkillActiveStateRail" not in _RAIL_BUILD_NAMES


# ─── 每请求刷新技能 rail 的 sessions root（BUG20261202429073） ──────────────

_ASYNC_STEPS = (
    "_sync_sandbox_workspace",
    "_update_rails_for_mode",
    "_set_user_interaction_enabled",
    "_update_tools_for_mode",
    "_update_session_tools",
)
_SYNC_STEPS = (
    "_seed_runtime_cwd",
    "_schedule_runtime_state_write",
    "_refresh_acp_runtime_tools",
    "_update_prompt_for_mode",
    # 尾部 user_todos 块经它注册真实共享工具，桩掉防全局注册表污染。
    "_register_shared_tool",
)


def _make_runtime_paths(tmp_path):
    """resolve_runtime_workspace_paths 的最小返回值（只含方法体用到的字段）。"""
    return SimpleNamespace(
        runtime_workspace_root=tmp_path / "ws",
        cwd=tmp_path / "ws" / "cwd",
        project_root=tmp_path / "ws",
        is_projectless=False,
        work_dir=None,
        outputs_dir=None,
    )


def _make_runtime_config(session_id="sess_rail_refresh"):
    """_RuntimeConfig 的鸭子类型替身（duck typing，避免真实构造依赖）。"""
    return SimpleNamespace(
        session_id=session_id,
        project_dir=None,
        workspace=None,
        cwd=None,
        task_name=None,
        mode="code",
        channel_id="web",
        request_id="req-1",
        request_metadata={},
        trusted_dirs=[],
        request_system_prompt=None,
        eternal_conversation_enabled=False,
        interaction_resume=None,
        supports_user_interaction=False,
    )


def _prepare_full_call(adapter):
    """补齐裸 __init__ 未设置的属性并桩掉内部步骤（方法体本身零 mock）。

    全调用测试只桩 _update_runtime_config_with_path_context 的内部依赖，
    方法体真实执行到尾，保证「每请求刷新」永远跟着真实调用链走。
    """
    for name in _ASYNC_STEPS:
        object.__setattr__(adapter, name, AsyncMock())
    for name in _SYNC_STEPS:
        object.__setattr__(adapter, name, MagicMock())
    # 远端沙箱未启用：返回 None 让 cwd/workspace 走本地路径分支。
    object.__setattr__(adapter, "_remote_sandbox_workspace", MagicMock(return_value=None))
    # 实例守卫 + 方法体直接访问、但裸 __init__ 不设置的属性。
    object.__setattr__(adapter, "_instance", MagicMock())
    object.__setattr__(adapter, "_agent_workspace_dir", "agent-ws")
    object.__setattr__(adapter, "_project_dir", None)
    # 这两个 rail 走条件分支，置 None 跳过各自大段逻辑。
    object.__setattr__(adapter, "_stream_event_rail", None)
    object.__setattr__(adapter, "_runtime_prompt_rail", None)


def test_refresh_skill_rail_sessions_root_updates_mounted_rails(monkeypatch, tmp_path):
    """helper 必须把同一可信 root 刷进两条技能 rail（与 deep 的名字清单对齐）。"""
    fake_root = tmp_path / "tenant-sessions"
    monkeypatch.setattr(_common_utils, "get_agent_sessions_dir", lambda: fake_root)

    adapter = JiuwenSwarmCodeAdapter()
    active_state, authorization = MagicMock(), MagicMock()
    object.__setattr__(adapter, "_skill_active_state_rail", active_state)
    object.__setattr__(adapter, "_skill_authorization_rail", authorization)

    adapter._refresh_skill_rail_sessions_root()

    active_state.set_sessions_root.assert_called_once_with(fake_root)
    authorization.set_sessions_root.assert_called_once_with(fake_root)


def test_refresh_skill_rail_sessions_root_tolerates_missing_rails(monkeypatch, tmp_path):
    """rail 未装配（裸构造/装配前窗口）时静默跳过，不得 AttributeError。"""
    monkeypatch.setattr(
        _common_utils, "get_agent_sessions_dir", lambda: tmp_path / "tenant-sessions"
    )
    adapter = JiuwenSwarmCodeAdapter()
    # 裸构造不保证任何技能 rail 属性存在——deep 同款 getattr(None 跳过) 兼容。
    adapter._refresh_skill_rail_sessions_root()


def test_update_runtime_config_refreshes_skill_rail_sessions_root(monkeypatch, tmp_path):
    """全调用真实 _update_runtime_config_with_path_context：每请求刷新 root。

    BUG20261202429073 根因链：rail 构造期快照错根（prewarm/reload 无租户
    绑定）→ 激活写入按「会话不存在」静默丢弃 → SKILL_GATE 读侧恒 None
    → 拦截死循环。修复必须在实例守卫后、每请求把 get_agent_sessions_dir()
    刷进技能 rail——本测试全调用真实方法体，锚点丢失即红。
    """
    runtime_paths = _make_runtime_paths(tmp_path)
    monkeypatch.setattr(
        _ic_mod, "resolve_runtime_workspace_paths", lambda **_: runtime_paths
    )
    monkeypatch.setattr(_ic_mod, "get_sandbox_runtime", lambda: {"enabled": False})
    adapter = JiuwenSwarmCodeAdapter()
    _prepare_full_call(adapter)

    rail_mock = MagicMock()
    object.__setattr__(adapter, "_skill_active_state_rail", rail_mock)
    fake_root = tmp_path / "tenant-sessions"
    monkeypatch.setattr(_common_utils, "get_agent_sessions_dir", lambda: fake_root)

    asyncio.run(adapter._update_runtime_config_with_path_context(_make_runtime_config()))

    rail_mock.set_sessions_root.assert_called_once_with(
        fake_root
    ), "code adapter must rebind the skill rail to the per-request tenant sessions root"

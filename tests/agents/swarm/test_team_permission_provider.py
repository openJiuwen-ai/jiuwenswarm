# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Provider-level tests for the swarm team permission rail (F_03).

Spec-level tests (``test_manifest_catalog``) assert the permission RailSpecs
are always mounted; these pin the runtime provider contract on top of that:

* a disabled ``permissions_config`` no longer short-circuits to ``None`` —
  the rail is built and carries the normalized always-on floor (F_03 removed
  the ``enabled`` runtime gate; losing this pin would silently restore the
  "关审批即失守卫" defect this commit fixes),
* a missing / scalar ``always_on_components`` is seeded to ``["host_guard"]``
  before reaching the engine (same-sourced normalization as the main chain),
* an explicit ``[]`` keeps meaning "floor intentionally off" and is never
  overwritten.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openjiuwen.agent_teams.rails.team_context import TeamHandleKey

from jiuwenswarm.agents.swarm.context import SwarmBuildContext
from jiuwenswarm.agents.swarm.providers.member_rails import _build_team_permission_rail


def _member_context() -> SwarmBuildContext:
    """BuildContext with the team handles ``_build_team_permission_rail`` reads.

    Stubs suffice: the provider only touches ``backend.team_name`` /
    ``member_name`` / ``leader_member_name`` / ``db`` and passes them through
    to ``TeamMessageManager`` (plain attribute assignment, no I/O).
    """
    backend = SimpleNamespace(
        team_name="team-a",
        member_name="alice",
        leader_member_name="leader",
        db=SimpleNamespace(),
    )
    return SwarmBuildContext(
        language="cn",
        channel="web",
        extras={
            TeamHandleKey.TEAM_BACKEND: backend,
            TeamHandleKey.MESSAGER: SimpleNamespace(),
        },
    )


def test_disabled_permissions_still_build_team_permission_rail() -> None:
    """enabled=False 时 provider 不再短路——rail 照常构建且播种底线（F_03）。"""
    rail = _build_team_permission_rail(
        {"permissions_config": {"enabled": False}},
        _member_context(),
    )
    assert rail is not None
    # _static_config 是发布到 permission manager 的同一 merged 的本地镜像
    # （引擎裁决读 manager 中的 config，两者内容一致，可作观察面）。
    assert rail._static_config["enabled"] is False
    # 缺键兜底播种：host_guard 兜底总开关关闭（与主链同源）。
    assert rail._static_config["always_on_components"] == ["host_guard"]


def test_misconfigured_scalar_always_on_seeds_floor() -> None:
    """非 list 误配（YAML 标量）与缺键同向兜底播种，失效方向一致。"""
    rail = _build_team_permission_rail(
        {
            "permissions_config": {
                "enabled": False,
                "always_on_components": "host_guard",
            }
        },
        _member_context(),
    )
    assert rail is not None
    assert rail._static_config["always_on_components"] == ["host_guard"]


def test_explicit_empty_always_on_components_is_respected() -> None:
    """显式 [] 是主动关闭底线，不被播种覆盖。"""
    rail = _build_team_permission_rail(
        {
            "permissions_config": {
                "enabled": False,
                "always_on_components": [],
            }
        },
        _member_context(),
    )
    assert rail is not None
    assert rail._static_config["always_on_components"] == []


def test_enabled_config_passes_through_untouched() -> None:
    """审批流开启（enabled=True）时归一为 no-op，配置原样透传。"""
    config = {
        "enabled": True,
        "always_on_components": ["host_guard"],
        "tools": {"bash": "ask"},
    }
    rail = _build_team_permission_rail(
        {"permissions_config": config},
        _member_context(),
    )
    assert rail is not None
    assert rail._static_config["enabled"] is True
    assert rail._static_config["always_on_components"] == ["host_guard"]
    assert rail._static_config["tools"] == {"bash": "ask"}


def test_leader_permission_interrupt_consumes_folded_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """leader 消费链钉住：spec 期折算配置必须经 options.permission_config 进 rail。

    回归背景（检视意见 1/2）：build_permission_interrupt 曾把折算配置塞进
    ``build_permission_rail(config=...)`` 位置参数——该参数不被消费，配置二分
    回落 get_effective_permissions_config() 的全局配置，"全局 ON + team OFF"
    下 leader 重新弹完整审批卡，与 teammate 的 floor 行为分叉。这里把全局
    mock 成 enabled=True，折算 params（enabled=False）必须仍胜出。
    """
    from jiuwenswarm.agents.swarm.providers.code_rails import build_permission_interrupt

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.config_loader"
        ".get_effective_permissions_config",
        lambda: {"enabled": True},
    )
    rail = build_permission_interrupt(
        {
            "permissions_config": {
                "enabled": False,
                "always_on_components": ["host_guard"],
            },
            "model_name": "gpt-4o",
        },
        _member_context(),
    )
    assert rail is not None
    assert rail._static_config["enabled"] is False
    assert rail._static_config["always_on_components"] == ["host_guard"]

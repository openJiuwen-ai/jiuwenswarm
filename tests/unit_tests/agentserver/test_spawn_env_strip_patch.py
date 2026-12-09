# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""agent-core spawn 出口剥离 Track B 业务键。

探针方法论：MYLEAKTEST 不在 BUSINESS_MIRROR_KEYS 名单，任何剥离都不摘它——
它透传即证明通道活着；业务键被剥即证明名单生效。
"""

from __future__ import annotations

import pytest

from openjiuwen.core.sys_operation.local.utils import OperationUtils
from openjiuwen.harness.tools.worktree import git as worktree_git

from jiuwenswarm.server.runtime.spawn_env_strip_patch import (
    apply_spawn_env_strip_patch,
    remove_spawn_env_strip_patch,
)


@pytest.fixture
def spawn_env_strip_patch():
    apply_spawn_env_strip_patch()
    yield
    remove_spawn_env_strip_patch()


def test_strip_removes_track_b_bare_keys(spawn_env_strip_patch, monkeypatch):
    """os.environ 驻留的业务键（含 JIUWENCLAW_* 产品别名）不得进入子进程环境。"""
    monkeypatch.setenv("MODEL_NAME", "your-model-name")
    monkeypatch.setenv("VISION_API_BASE", "")
    monkeypatch.setenv("JIUWENSWARM_DISABLED_SKILLS", "x")
    monkeypatch.setenv("JIUWENCLAW_DISABLED_SKILLS", "legacy-x")
    monkeypatch.setenv("MYLEAKTEST", "keep-me")

    env = OperationUtils.prepare_environment()

    assert "MODEL_NAME" not in env
    assert "VISION_API_BASE" not in env
    assert "JIUWENSWARM_DISABLED_SKILLS" not in env
    assert "JIUWENCLAW_DISABLED_SKILLS" not in env
    # 非名单键透传 + 合法键不受影响
    assert env["MYLEAKTEST"] == "keep-me"
    assert env.get("PATH")


def test_custom_env_explicit_value_survives(spawn_env_strip_patch, monkeypatch):
    """os.environ 干净时，custom_env 显式传入业务键 → 保留（合法出口语义）。"""
    monkeypatch.delenv("MODEL_NAME", raising=False)

    env = OperationUtils.prepare_environment({"MODEL_NAME": "explicit"})

    assert env["MODEL_NAME"] == "explicit"


def test_custom_env_override_wins_over_resident_value(spawn_env_strip_patch, monkeypatch):
    """驻留 + custom_env 同名显式注入 → 显式值生效（与 command_tools「先按名单
    过滤驻留副本、再 merge extra_env」同序；skill 凭证注入依赖此语义）。"""
    monkeypatch.setenv("MODEL_NAME", "resident")

    env = OperationUtils.prepare_environment({"MODEL_NAME": "explicit"})

    assert env["MODEL_NAME"] == "explicit"


def test_git_env_outlet_stripped(spawn_env_strip_patch, monkeypatch):
    """worktree git 子进程环境同样剥离驻留业务键（post-checkout 钩子泄露面）。"""
    monkeypatch.setenv("MODEL_NAME", "your-model-name")
    monkeypatch.setenv("VISION_API_BASE", "")
    monkeypatch.setenv("MYLEAKTEST", "keep-me")

    env = worktree_git._git_env()

    assert "MODEL_NAME" not in env
    assert "VISION_API_BASE" not in env
    assert env["MYLEAKTEST"] == "keep-me"
    assert env["GIT_TERMINAL_PROMPT"] == "0"


def test_remove_restores_original(monkeypatch):
    """remove 后 prepare_environment 恢复原行为（驻留业务键原样透传）。"""
    apply_spawn_env_strip_patch()
    remove_spawn_env_strip_patch()

    monkeypatch.setenv("MODEL_NAME", "your-model-name")
    env = OperationUtils.prepare_environment()
    assert env["MODEL_NAME"] == "your-model-name"


def test_apply_fail_soft_when_core_symbol_missing(monkeypatch):
    """core 符号漂移（如 prepare_environment 被改名/移除）时仅告警放弃，不阻断启动。"""
    monkeypatch.setattr(OperationUtils, "prepare_environment", None)
    apply_spawn_env_strip_patch()  # 不应抛异常
    remove_spawn_env_strip_patch()


def test_apply_is_idempotent(spawn_env_strip_patch, monkeypatch):
    """重复 apply 不二次包装：remove 一次即恢复原行为。"""
    apply_spawn_env_strip_patch()
    monkeypatch.setenv("MODEL_NAME", "your-model-name")
    env = OperationUtils.prepare_environment()
    assert "MODEL_NAME" not in env

    remove_spawn_env_strip_patch()
    env = OperationUtils.prepare_environment()
    assert env["MODEL_NAME"] == "your-model-name"

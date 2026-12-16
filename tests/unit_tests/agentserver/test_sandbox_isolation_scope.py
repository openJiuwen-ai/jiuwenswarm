# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""隔离粒度由沙箱后端声明（F_04 §12.6）。

不变量：
- 声明了 ``session_isolated`` 的后端组卡用 SESSION 作用域，``custom_id`` 为空
  （不 hash 项目目录）；企业版在 ``prefix`` 里带上租户命名空间。
- 没有声明隔离粒度的后端（以及还没有迁移的旧 launcher）保持项目级（CUSTOM + 项目哈希）。
- 插件路径不把 session_id 透传进 launcher extra_params（身份在 isolation_key 里）。
"""

from __future__ import annotations

import pytest
from openjiuwen.core.sys_operation.config import ContainerScope
from openjiuwen.core.sys_operation.sandbox.launchers.base import SandboxLauncher
from openjiuwen.core.sys_operation.sandbox.sandbox_registry import SandboxRegistry
from pydantic import BaseModel

from jiuwenswarm.server.runtime.agent_adapter import sysop_builder as builder
from jiuwenswarm.server.runtime.agent_adapter.sysop_builder import (
    create_sandbox_sysop_card,
)

_SESSION = "scope_test_session_backend"
_PLAIN_BACKEND = "scope_test_plain_backend"
_LEGACY = "scope_test_legacy_launcher"


class _SessionConfig(BaseModel):
    sandbox_workspace: str = "/workspace"


class _SessionBackend(SandboxLauncher):
    config = _SessionConfig
    remote_workspace = True
    session_isolated = True


class _PlainBackend(SandboxLauncher):
    """声明了工作方式、数据留在宿主上，但没有声明隔离粒度的后端。"""

    config = _SessionConfig
    remote_workspace = False


class _LegacyLauncher(SandboxLauncher):
    """没有声明 remote_workspace 的旧 launcher。"""


@pytest.fixture
def backends():
    for name, cls in (
        (_SESSION, _SessionBackend),
        (_PLAIN_BACKEND, _PlainBackend),
        (_LEGACY, _LegacyLauncher),
    ):
        SandboxRegistry.register_launcher(name, cls)
    yield
    for name in (_SESSION, _PLAIN_BACKEND, _LEGACY):
        SandboxRegistry.unregister_launcher(name)


def _card(launcher_type: str, **kwargs):
    return create_sandbox_sysop_card(
        "",
        "jiuwenbox",
        project_dir=r"C:\Users\me\Documents\proj",
        launcher_type=launcher_type,
        launcher_params={"template": "t"},
        **kwargs,
    )


def test_declared_session_backend_uses_session_scope(backends) -> None:
    card = _card(_SESSION)
    assert card is not None
    isolation = card.gateway_config.isolation
    assert isolation.container_scope == ContainerScope.SESSION
    assert isolation.custom_id == ""
    assert isolation.prefix is None


def test_session_backend_does_not_leak_session_id(backends) -> None:
    """插件路径不把 session_id 透传进 launcher extra_params（身份在 isolation_key 里）。"""
    card = _card(_SESSION)
    assert card is not None
    assert "session_id" not in card.gateway_config.launcher_config.extra_params


def test_session_scope_carries_tenant_prefix_in_enterprise(
    backends, tmp_path, monkeypatch
) -> None:
    """企业版：会话级键只有 session_id，用 prefix 补回项目级键里原有的租户维度。"""
    monkeypatch.setattr(builder, "is_enterprise", lambda: True)
    tenant_a = _card(_SESSION, shared_dir=tmp_path / "tenant-a")
    tenant_b = _card(_SESSION, shared_dir=tmp_path / "tenant-b")
    assert tenant_a is not None and tenant_b is not None
    prefix_a = tenant_a.gateway_config.isolation.prefix
    prefix_b = tenant_b.gateway_config.isolation.prefix
    assert prefix_a and prefix_a.startswith("tenant_")
    assert prefix_a != prefix_b


def test_custom_scope_keeps_project_hash_without_prefix(
    backends, tmp_path, monkeypatch
) -> None:
    """项目级键的 custom_id 已含租户维度，不重复加 prefix（避免既有缓存键漂移）。"""
    monkeypatch.setattr(builder, "is_enterprise", lambda: True)
    plain = _card(_PLAIN_BACKEND, shared_dir=tmp_path / "tenant-a")
    assert plain is not None
    isolation = plain.gateway_config.isolation
    assert isolation.container_scope == ContainerScope.CUSTOM
    assert isolation.prefix is None
    assert isolation.custom_id.startswith("workspace_project_")


@pytest.mark.parametrize("launcher_type", [_PLAIN_BACKEND, _LEGACY])
def test_undeclared_isolation_keeps_custom_scope(backends, launcher_type) -> None:
    """没有声明隔离粒度的后端、以及旧 launcher，保持项目级 + 宿主挂载。"""
    card = _card(launcher_type)
    assert card is not None
    isolation = card.gateway_config.isolation
    assert isolation.container_scope == ContainerScope.CUSTOM
    assert isolation.custom_id
    fs = card.gateway_config.launcher_config.extra_params["policy"]["filesystem_policy"]
    assert fs["bind_mounts"]


def test_pre_deploy_keeps_custom_scope(tmp_path) -> None:
    """本地 pre_deploy → 保持 CUSTOM 作用域 + 项目 hash（不回归）。"""
    card = create_sandbox_sysop_card(
        "http://127.0.0.1:8321",
        "jiuwenbox",
        project_dir=str(tmp_path),
    )
    assert card is not None
    isolation = card.gateway_config.isolation
    assert isolation.container_scope == ContainerScope.CUSTOM
    assert isolation.custom_id.startswith("project_")
    assert isolation.prefix is None

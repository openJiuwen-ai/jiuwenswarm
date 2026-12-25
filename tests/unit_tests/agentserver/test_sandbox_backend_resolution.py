# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""平台消费沙箱后端声明（F_04 §12.6，读取逻辑见 server/sandbox_lifecycle.py）。

不变量：
- 组卡按后端声明决定策略形态：远端工作区的后端不写宿主挂载；宿主挂载型后端（含旧 launcher）
  保持宿主挂载。
- 适配器经 ``_remote_workspace()`` 读取载体内工作区，只解析一次并缓存；配置读取失败时不缓存，
  配置不符合后端配置模型时按后端默认值解析。
- 没有默认值可回退的配置错误抛 ``SandboxBackendConfigError``，组卡与适配器都原样抛出。
- ``_reconcile_sandbox`` 只给非远端工作区的后端打补丁；宿主挂载型插件后端还要按解析后的会话
  工作区重建沙箱实例，远端工作区的后端不重建。
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from pydantic import BaseModel

from openjiuwen.core.sys_operation import OperationMode
from openjiuwen.core.sys_operation.sandbox.launchers.base import SandboxLauncher
from openjiuwen.core.sys_operation.sandbox.sandbox_registry import SandboxRegistry

from jiuwenswarm.server.runtime.agent_adapter import interface_deep
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
from jiuwenswarm.server.runtime.agent_adapter.sysop_builder import (
    create_sandbox_sysop_card,
    resolve_sandbox_backend,
)
from jiuwenswarm.server.sandbox_lifecycle import (
    SandboxBackendConfigError,
    normalize_workspace,
)

_REMOTE = "resolution_test_remote"
_HOST_BIND = "resolution_test_host_bind"
_LEGACY = "resolution_test_legacy"
#: 沙箱内无法定位的工作区写法：相对路径、带盘符、带反斜杠（宿主的写法，不替用户改写）、
#: 根目录、以 // 开头。
_UNUSABLE_WORKSPACES = [
    "workspace",
    "C:/workspace",
    "\\workspace",
    "/data\\ws",
    "\\\\host\\share",
    "/",
]


class _RemoteConfig(BaseModel):
    sandbox_workspace: str = "/workspace"


class _HostBindConfig(BaseModel):
    url: str = "http://127.0.0.1:8321"


class _StrictConfig(BaseModel):
    """含必填字段的配置模型：漏配时没有默认值可以回退。"""

    url: str
    sandbox_workspace: str = "/workspace"


class _RemoteBackend(SandboxLauncher):
    """用类属性向后端声明：用户数据在载体内。"""

    config = _RemoteConfig
    remote_workspace = True


class _HostBindBackend(SandboxLauncher):
    """声明了工作方式但数据留在宿主上的后端。"""

    config = _HostBindConfig
    remote_workspace = False


class _StrictBackend(SandboxLauncher):
    config = _StrictConfig
    remote_workspace = True


class _LegacyLauncher(SandboxLauncher):
    """没有声明 remote_workspace 的旧 launcher。"""


@pytest.fixture
def backends():
    for name, cls in (
        (_REMOTE, _RemoteBackend),
        (_HOST_BIND, _HostBindBackend),
        (_LEGACY, _LegacyLauncher),
    ):
        SandboxRegistry.register_launcher(name, cls)
    yield
    for name in (_REMOTE, _HOST_BIND, _LEGACY):
        SandboxRegistry.unregister_launcher(name)


def _plugin_card(launcher_type: str, **params: Any):
    return create_sandbox_sysop_card(
        "",
        "jiuwenbox",
        project_dir=r"C:\Users\me\Documents\proj",
        launcher_type=launcher_type,
        launcher_params=dict(params),
    )


def _bare_adapter() -> JiuWenSwarmDeepAdapter:
    return JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)


def _stub_endpoint(monkeypatch, launcher_type: str, params: dict | None = None) -> None:
    monkeypatch.setattr(
        interface_deep,
        "get_sandbox_endpoint",
        lambda: {"url": "", "type": "jiuwenbox", "launcher_type": launcher_type},
    )
    monkeypatch.setattr(interface_deep, "get_sandbox_launcher_params", lambda _lt: params or {})
    monkeypatch.setattr(interface_deep, "get_sandbox_runtime", lambda: {"enabled": True})


# ---------- 组卡：策略形态 ----------


@pytest.mark.parametrize(
    ("launcher_type", "params", "remote"),
    [
        (_REMOTE, {"sandbox_workspace": "/workspace"}, True),
        (_HOST_BIND, {}, False),
        (_LEGACY, {"sandbox_workspace": "/data/ws"}, True),
        (_LEGACY, {}, False),
    ],
)
def test_card_policy_shape_follows_backend_declaration(
    backends, launcher_type: str, params: dict, remote: bool
) -> None:
    """远端工作区的后端（含带 ``sandbox_workspace`` 的旧写法）不写宿主挂载、不做文件上传，
    其余载体保持宿主挂载。参数块原样透传，平台不解释。"""
    card = _plugin_card(launcher_type, **params)
    assert card is not None
    extra = card.gateway_config.launcher_config.extra_params
    assert (extra["policy"] == {}) is remote
    if remote:
        assert extra["preserve_files_upload"] == []
        assert extra["sandbox_workspace"] == params["sandbox_workspace"]
    else:
        assert extra["policy"]["filesystem_policy"]["bind_mounts"]


# ---------- 配置错误 ----------


def test_card_build_falls_back_to_backend_defaults_on_bad_config(backends, caplog) -> None:
    """配置不符合后端的配置模型但有默认值：记 error 并按默认值完成组卡，不因配置错误
    丢掉沙箱（真正创建载体时才会报错）。要用模型里已有字段的错误类型来触发校验；
    多余的键会被配置模型忽略，不会触发回退。"""
    logger_name = "jiuwenswarm.server.runtime.agent_adapter.sysop_builder"
    with caplog.at_level(logging.ERROR, logger=logger_name):
        card = _plugin_card(_REMOTE, sandbox_workspace=5)
    assert card is not None
    assert card.gateway_config.launcher_config.extra_params["policy"] == {}
    assert any("不符合后端的配置模型" in r.getMessage() for r in caplog.records)


def test_missing_required_config_is_a_clear_error_not_a_silent_fallback(
    backends, monkeypatch, caplog
) -> None:
    """配置模型含必填字段而配置里漏了：组卡必须明确报错，不能返回 None 让调用方以为
    沙箱只是没建起来（那会变成没有沙箱的会话）。"""
    monkeypatch.setattr(SandboxRegistry, "get_launcher_cls", lambda _n: _StrictBackend)
    with caplog.at_level(logging.ERROR, logger="jiuwenswarm.server.runtime.agent_adapter.sysop_builder"):
        with pytest.raises(SandboxBackendConfigError):
            _plugin_card(_HOST_BIND)
    assert any("不符合后端的配置模型" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("bad", _UNUSABLE_WORKSPACES)
@pytest.mark.parametrize("launcher_type", [_REMOTE, _LEGACY])
def test_unusable_workspace_is_a_clear_error_in_card_and_adapter(
    backends, monkeypatch, launcher_type: str, bad: str
) -> None:
    """``sandbox_workspace`` 不是沙箱内可用的绝对路径：声明分支与旧写法分支报同一个错误，
    组卡与适配器都原样抛出。过渡分支若抛裸 ``ValueError``，会被组卡的兜底吞掉并返回 ``None``，
    调用方随即改用本机执行，沙箱隔离被静默跳过。"""
    import jiuwenswarm.server.sandbox_lifecycle as lifecycle

    monkeypatch.setattr(lifecycle, "_legacy_workspace_warned", set())
    with pytest.raises(SandboxBackendConfigError):
        _plugin_card(launcher_type, sandbox_workspace=bad)

    _stub_endpoint(monkeypatch, launcher_type, {"sandbox_workspace": bad})
    with pytest.raises(SandboxBackendConfigError):
        _bare_adapter()._remote_workspace()


@pytest.mark.parametrize("entry", ["_remote_workspace", "_resolve_sys_operation"])
def test_adapter_surfaces_config_error_instead_of_generic_unavailable(
    backends, monkeypatch, entry: str
) -> None:
    """适配器读到有误的后端配置时抛出同一个错误，而不是只剩一句笼统提示。

    ``_resolve_sys_operation`` 末尾有一个兜底的 ``except Exception`` 会返回 None；配置错误必须在
    它之前被放过，否则调用方只看到 "sys_operation is not available"。读取失败不缓存：修正配置后
    下一次会重新解析。
    """
    _stub_endpoint(monkeypatch, _REMOTE, {"sandbox_workspace": "not/absolute"})
    monkeypatch.setattr(interface_deep, "is_dll_sandbox_enabled", lambda: False)
    adapter = _bare_adapter()
    adapter._workspace_dir = None
    adapter._is_code_agent = False
    adapter._resolve_project_dir_for_sandbox = lambda: None

    with pytest.raises(SandboxBackendConfigError):
        getattr(adapter, entry)()
    assert getattr(adapter, "_remote_workspace_resolved", False) is False


def test_config_violating_backend_model_falls_back_to_backend_defaults(
    backends, monkeypatch, caplog
) -> None:
    """配置不符合后端的配置模型：记 error，并按后端默认值解析，与组卡保持一致。"""
    _stub_endpoint(monkeypatch, _REMOTE, {"sandbox_workspace": 5})
    adapter = _bare_adapter()
    with caplog.at_level(
        logging.ERROR, logger="jiuwenswarm.server.runtime.agent_adapter.sysop_builder"
    ):
        assert adapter._remote_workspace() == "/workspace"
    assert any("不符合后端的配置模型" in record.getMessage() for record in caplog.records)


# ---------- 适配器：工作区读取 ----------


@pytest.mark.parametrize(
    ("launcher_type", "params", "workspace"),
    [(_REMOTE, {"sandbox_workspace": "/data/ws"}, "/data/ws"), (_HOST_BIND, None, None)],
)
def test_adapter_reads_workspace_from_backend_declaration(
    backends, monkeypatch, launcher_type: str, params: dict | None, workspace: str | None
) -> None:
    """远端工作区的后端给出载体内工作区，技能根目录是其下的 skills；
    数据留在宿主上的后端保持宿主语义。"""
    _stub_endpoint(monkeypatch, launcher_type, params)
    adapter = _bare_adapter()
    assert adapter._remote_workspace() == workspace
    assert adapter._remote_skills_root() == (f"{workspace}/skills" if workspace else None)
    assert adapter._remote_sandbox_workspace() == workspace


def test_workspace_read_failure_is_not_cached(backends, monkeypatch) -> None:
    _stub_endpoint(monkeypatch, _REMOTE)
    calls = {"n": 0}

    def _flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("config not ready")
        return {"launcher_type": _REMOTE}

    monkeypatch.setattr(interface_deep, "get_sandbox_endpoint", _flaky)
    adapter = _bare_adapter()
    assert adapter._remote_workspace() is None  # 读取失败：不缓存，下次重试
    assert adapter._remote_workspace() is not None


# ---------- 声明读取（server/sandbox_lifecycle.resolve_sandbox_backend） ----------


def test_normalize_workspace_rejects_paths_the_sandbox_cannot_resolve() -> None:
    assert normalize_workspace("/workspace/") == "/workspace"
    for path in _UNUSABLE_WORKSPACES:
        with pytest.raises(ValueError):
            normalize_workspace(path)


def test_platform_keys_in_params_are_ignored_by_backend_config(backends) -> None:
    """extra_params 里混有平台保留键（policy 等），不算后端配置错误。"""
    config = _RemoteConfig.model_validate(
        {"sandbox_workspace": "/ws", "policy": {"x": 1}, "preserve_files_upload": []}
    )
    assert config.sandbox_workspace == "/ws"
    assert not hasattr(config, "policy")


def test_declaring_launcher_without_config_model_uses_default_workspace() -> None:
    class _NoConfig(SandboxLauncher):
        remote_workspace = True

    SandboxRegistry.register_launcher(_HOST_BIND, _NoConfig)
    try:
        assert resolve_sandbox_backend(_HOST_BIND) == (True, False, "/workspace")
    finally:
        SandboxRegistry.unregister_launcher(_HOST_BIND)


def test_legacy_key_still_means_remote_workspace_and_warns_once(monkeypatch, caplog) -> None:
    import jiuwenswarm.server.sandbox_lifecycle as lifecycle

    monkeypatch.setattr(lifecycle, "_legacy_workspace_warned", set())
    with caplog.at_level(logging.WARNING, logger=lifecycle.__name__):
        first = resolve_sandbox_backend("legacy_launcher", {"sandbox_workspace": "/data/ws"})
        second = resolve_sandbox_backend("legacy_launcher", {"sandbox_workspace": "/data/ws"})
    assert first == second == (True, False, "/data/ws")
    warnings = [r for r in caplog.records if "sandbox_workspace" in r.getMessage()]
    assert len(warnings) == 1


def test_unregistered_plugin_launcher_defaults_to_host_bind() -> None:
    assert resolve_sandbox_backend("never_registered_launcher", {}) == (False, False, None)
    assert resolve_sandbox_backend(None) is None
    assert resolve_sandbox_backend("pre_deploy", {"sandbox_workspace": "/x"}) is None


# ---------- 首轮工作区补丁与重建 ----------


def _patchable_adapter(monkeypatch, launcher_type: str) -> JiuWenSwarmDeepAdapter:
    _stub_endpoint(monkeypatch, launcher_type)
    adapter = _bare_adapter()
    adapter.apply_sandbox_runtime_patch = AsyncMock()  # type: ignore[method-assign]
    adapter._sync_sandbox_workspace = AsyncMock()  # type: ignore[method-assign]
    return adapter


@pytest.mark.asyncio
async def test_workspace_reconcile_retries_until_it_settles(monkeypatch, tmp_path) -> None:
    """补丁没做成时不推进完成标记：同一工作区下一轮还会再补一次，做成之后才不再重复。

    标记若在调用前就推进，首轮重建失败（``_create_sys_operation`` 返回 None，或热更抛
    异常）之后就不会再试，宿主挂载的插件载体一直停在旧的项目目录上。
    """
    _stub_endpoint(monkeypatch, _HOST_BIND)
    adapter = _bare_adapter()
    outcomes = [False, False, True]
    calls: list[str] = []

    async def _reconcile(_runtime):
        calls.append("reconcile")
        return outcomes[min(len(calls) - 1, len(outcomes) - 1)]

    adapter._reconcile_sandbox = _reconcile  # type: ignore[method-assign]
    workspace = str(tmp_path)

    await adapter._reconcile_sandbox_for_workspace(workspace)
    assert getattr(adapter, "_sandbox_reconciled_workspace", None) is None
    assert adapter._sandbox_active_workspace_root == workspace

    await adapter._reconcile_sandbox_for_workspace(workspace)  # 重试
    assert getattr(adapter, "_sandbox_reconciled_workspace", None) is None

    await adapter._reconcile_sandbox_for_workspace(workspace)  # 这次做成
    assert adapter._sandbox_reconciled_workspace == workspace

    await adapter._reconcile_sandbox_for_workspace(workspace)  # 已补过，不再重复
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_workspace_reconcile_keeps_marker_when_it_raises(
    monkeypatch, tmp_path, caplog
) -> None:
    """补丁抛异常：只告警，标记不推进，下一轮重试。"""
    _stub_endpoint(monkeypatch, _HOST_BIND)
    adapter = _bare_adapter()
    calls: list[str] = []

    async def _boom(_runtime):
        calls.append("boom")
        raise RuntimeError("patch exploded")

    adapter._reconcile_sandbox = _boom  # type: ignore[method-assign]
    workspace = str(tmp_path)

    with caplog.at_level(
        logging.WARNING, logger="jiuwenswarm.server.runtime.agent_adapter.interface_deep"
    ):
        await adapter._reconcile_sandbox_for_workspace(workspace)
        assert any("reconcile sandbox failed" in record.getMessage() for record in caplog.records)
        assert getattr(adapter, "_sandbox_reconciled_workspace", None) is None

        await adapter._reconcile_sandbox_for_workspace(workspace)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_workspace_reconcile_skips_when_sandbox_disabled(monkeypatch, tmp_path) -> None:
    """沙箱关着不需要补丁：不调补丁入口，直接记成已处理。"""
    _stub_endpoint(monkeypatch, _HOST_BIND)
    monkeypatch.setattr(interface_deep, "get_sandbox_runtime", lambda: {"enabled": False})
    adapter = _bare_adapter()
    calls: list[str] = []

    async def _reconcile(_runtime):
        calls.append("reconcile")
        return True

    adapter._reconcile_sandbox = _reconcile  # type: ignore[method-assign]
    workspace = str(tmp_path)

    await adapter._reconcile_sandbox_for_workspace(workspace)

    assert calls == []
    assert adapter._sandbox_reconciled_workspace == workspace
    assert adapter._sandbox_active_workspace_root == workspace


@pytest.mark.asyncio
async def test_sync_workspace_reports_failure_when_rebuild_returns_none(
    backends, monkeypatch, tmp_path
) -> None:
    """宿主挂载的插件载体重建拿到 None：返回 False（未处理到位），不改绑定工作区。"""
    _stub_endpoint(monkeypatch, _HOST_BIND)
    adapter = _bare_adapter()
    adapter._sys_operation_card = SimpleNamespace(
        mode=OperationMode.SANDBOX,
        gateway_config=SimpleNamespace(
            launcher_config=SimpleNamespace(launcher_type=_HOST_BIND)
        ),
    )
    adapter._instance = None
    adapter._sandbox_bound_workspace = "/old"
    adapter._sandbox_active_workspace_root = "/old"
    adapter._sys_operation = None
    adapter._create_sys_operation = lambda **_kw: None

    assert await adapter._sync_sandbox_workspace(str(tmp_path)) is False
    assert adapter._sandbox_bound_workspace == "/old"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("launcher_type", "patched"),
    [(_REMOTE, False), (_HOST_BIND, True), (_LEGACY, True), ("pre_deploy", True)],
)
async def test_reconcile_only_patches_non_remote_backends(
    backends, monkeypatch, tmp_path, launcher_type: str, patched: bool
) -> None:
    """远端工作区的后端工作区在载体内，首轮补丁直接跳过；其余载体热更策略，并进入按会话
    工作区重建的入口（是否真的重建由 ``_sync_sandbox_workspace`` 按后端类型决定）。"""
    adapter = _patchable_adapter(monkeypatch, launcher_type)
    adapter._sandbox_active_workspace_root = str(tmp_path)

    await adapter._reconcile_sandbox({"enabled": True})

    if patched:
        adapter.apply_sandbox_runtime_patch.assert_awaited_once_with(
            {"enabled": True}, files_changed=True
        )
        adapter._sync_sandbox_workspace.assert_awaited_once_with(str(tmp_path))
    else:
        adapter.apply_sandbox_runtime_patch.assert_not_awaited()
        adapter._sync_sandbox_workspace.assert_not_awaited()


@pytest.mark.asyncio
async def test_remote_backend_never_rebuilds_for_workspace(
    backends, monkeypatch, tmp_path
) -> None:
    # 打桩让 _remote_workspace() 返回远端工作区：用例不依赖本机 config.yaml 的 launcher_type
    # （去掉打桩后，默认配置下会走重建路径并因缺少 _sys_operation 而报 AttributeError）。
    _stub_endpoint(monkeypatch, _REMOTE)
    adapter = _bare_adapter()
    adapter._sys_operation_card = SimpleNamespace(
        mode=OperationMode.SANDBOX,
        gateway_config=SimpleNamespace(
            launcher_config=SimpleNamespace(launcher_type=_REMOTE)
        ),
    )
    adapter._sandbox_bound_workspace = "/old"
    adapter._create_sys_operation = lambda **_kw: pytest.fail("远端工作区不应重建沙箱实例")

    await adapter._sync_sandbox_workspace(str(tmp_path))


@pytest.mark.asyncio
async def test_host_bind_plugin_rebuilds_sysop_for_resolved_workspace(
    backends, monkeypatch, tmp_path
) -> None:
    """宿主挂载的插件后端：组卡时拿不到会话工作区，首轮按解析后的工作区重建并释放旧沙箱。"""
    _stub_endpoint(monkeypatch, _HOST_BIND)
    adapter = _bare_adapter()
    adapter._sys_operation_card = SimpleNamespace(
        mode=OperationMode.SANDBOX,
        gateway_config=SimpleNamespace(
            launcher_config=SimpleNamespace(launcher_type=_HOST_BIND)
        ),
    )
    adapter._instance = None
    adapter._sandbox_bound_workspace = "/old"
    adapter._sandbox_active_workspace_root = "/old"
    old_sysop = SimpleNamespace(id="old-op", get_resolved_isolation_key=lambda: "custom_old")
    new_sysop = SimpleNamespace(id="new-op", get_resolved_isolation_key=lambda: "custom_new")
    adapter._sys_operation = old_sysop

    created: dict[str, Any] = {}

    def _create_sys_operation(project_dir_override=None, release_previous=True):
        created.update(
            project_dir_override=project_dir_override, release_previous=release_previous
        )
        return new_sysop

    adapter._create_sys_operation = _create_sys_operation
    rebound: list[Any] = []
    adapter._rebind_sysop_on_rails = lambda sysop: rebound.append(sysop)
    released: list[str] = []
    adapter._release_sys_operations = lambda ids: released.extend(ids)

    class _Gateway:
        released: list[tuple] = []

        @classmethod
        def get_instance(cls):
            return cls

        @staticmethod
        async def release_sandbox(key, on_stop=None):
            _Gateway.released.append((key, on_stop))
            return SimpleNamespace(message="released")

    monkeypatch.setattr(
        "openjiuwen.core.sys_operation.sandbox.gateway.gateway.SandboxGateway", _Gateway
    )

    await adapter._sync_sandbox_workspace(str(tmp_path))

    assert created == {
        "project_dir_override": str(tmp_path),
        "release_previous": False,
    }
    assert adapter._sys_operation is new_sysop
    assert adapter._sandbox_bound_workspace == str(tmp_path)
    assert rebound == [new_sysop]
    assert released == ["old-op"]
    # 释放旧沙箱用的是解析后的 isolation key。
    assert _Gateway.released == [("custom_old", "delete")]

    # 工作区没变时幂等，不重复重建。
    created.clear()
    await adapter._sync_sandbox_workspace(str(tmp_path))
    assert created == {}

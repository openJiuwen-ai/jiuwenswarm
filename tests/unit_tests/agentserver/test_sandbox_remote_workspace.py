# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""远端工作区（脑手分离，形态 2）契约。

不变量：policy 置空（不写 bind_mounts）、``_remote_sandbox_workspace()`` 取自载体声明
（下面的用例经旧键 ``sandbox_workspace`` 的过渡路径给出）且含 enabled 门控（不进缓存）、
cwd/workspace 种入远端路径不做宿主 isdir 校验、轮任务重绑透传 remote 标记
（评审 #205588030/#205588087）。后端声明的读取见 test_sandbox_backend_resolution.py。
"""

from __future__ import annotations

import pytest

from jiuwenswarm.server.runtime.agent_adapter import interface_deep
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)
from jiuwenswarm.server.runtime.agent_adapter.sysop_builder import (
    create_sandbox_sysop_card,
)


def _stub_sandbox_config(
    monkeypatch, launcher_type: str, sandbox_workspace: str
) -> None:
    monkeypatch.setattr(
        interface_deep,
        "get_sandbox_endpoint",
        lambda: {"url": "", "type": "jiuwenbox", "launcher_type": launcher_type},
    )
    monkeypatch.setattr(
        interface_deep,
        "get_sandbox_launcher_params",
        lambda _lt: {"sandbox_workspace": sandbox_workspace},
    )
    # enabled 门控（评审 #205588087）：默认视为开启；用例可再覆盖为关闭。
    monkeypatch.setattr(
        interface_deep, "get_sandbox_runtime", lambda: {"enabled": True}
    )


def _bare_adapter() -> JiuWenSwarmDeepAdapter:
    return JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)


def _capture_init_cwd():
    """fake init_cwd：捕获调用参数（cwd/project_root/workspace/remote）。"""
    captured: dict = {}

    def fake(cwd, *, project_root, workspace, remote=False):
        captured.update(
            cwd=cwd, project_root=project_root, workspace=workspace, remote=remote
        )

    return captured, fake


def test_remote_workspace_policy_empty_and_upload_cleared() -> None:
    # 形态 2：框架不写 bind_mounts——host_path 是插件 launch 时才确定的，框架不碰。
    card = create_sandbox_sysop_card(
        "",
        "jiuwenbox",
        project_dir=r"C:\Users\me\Documents\proj",
        files_runtime={"allow": ["C:/Users/me/Documents/proj"], "deny": []},
        launcher_type="e2b",
        launcher_params={"sandbox_workspace": "/workspace", "host_workspace": "/home/sandbox"},
    )
    assert card is not None
    extra = card.gateway_config.launcher_config.extra_params
    assert extra["preserve_files_upload"] == []
    assert extra["sandbox_workspace"] == "/workspace"
    assert extra["policy"] == {}


def test_local_carrier_keeps_host_mounts() -> None:
    card = create_sandbox_sysop_card(
        "",
        "jiuwenbox",
        project_dir=r"C:\Users\me\Documents\proj",
        launcher_type="local_jbx",
        launcher_params={"url": "http://127.0.0.1:8321"},
    )
    assert card is not None
    fs = card.gateway_config.launcher_config.extra_params["policy"]["filesystem_policy"]
    assert len(fs["bind_mounts"]) > 0


@pytest.mark.parametrize(
    "launcher_type,sandbox_workspace",
    [("pre_deploy", "/workspace"), ("e2b", "")],
)
def test_remote_workspace_none_for_non_plugin_or_empty(
    monkeypatch, launcher_type, sandbox_workspace
) -> None:
    """pre_deploy 载体 / 未配置 sandbox_workspace：一律维持宿主语义。"""
    _stub_sandbox_config(monkeypatch, launcher_type, sandbox_workspace)
    assert _bare_adapter()._remote_sandbox_workspace() is None


def test_remote_workspace_detected(monkeypatch) -> None:
    _stub_sandbox_config(monkeypatch, "e2b", "/workspace")
    assert _bare_adapter()._remote_sandbox_workspace() == "/workspace"


def test_remote_workspace_none_when_sandbox_disabled(monkeypatch) -> None:
    """enabled=false 时必须回到宿主语义：本地 sysop 不得拿沙箱路径执行。"""
    _stub_sandbox_config(monkeypatch, "e2b", "/workspace")
    monkeypatch.setattr(
        interface_deep, "get_sandbox_runtime", lambda: {"enabled": False}
    )
    assert _bare_adapter()._remote_sandbox_workspace() is None


def test_remote_workspace_follows_runtime_enable_toggle(monkeypatch) -> None:
    """enabled 是运行时可切换开关：同一实例上 disable → None、re-enable 恢复。"""
    _stub_sandbox_config(monkeypatch, "e2b", "/workspace")
    state = {"enabled": True}
    monkeypatch.setattr(interface_deep, "get_sandbox_runtime", lambda: dict(state))
    adapter = _bare_adapter()

    assert adapter._remote_sandbox_workspace() == "/workspace"
    state["enabled"] = False
    assert adapter._remote_sandbox_workspace() is None
    state["enabled"] = True
    assert adapter._remote_sandbox_workspace() == "/workspace"


def test_seed_runtime_cwd_uses_remote_path_without_isdir(monkeypatch) -> None:
    _stub_sandbox_config(monkeypatch, "e2b", "/workspace")
    captured, fake = _capture_init_cwd()
    monkeypatch.setattr(interface_deep, "init_cwd", fake)
    adapter = _bare_adapter()

    adapter._seed_runtime_cwd(
        r"C:\Users\me\Documents\proj\work", workspace=r"C:\Users\me\Documents\proj"
    )

    # 远端打标（N24）：本地执行类工具据此拒绝拿沙箱路径在宿主机执行。
    assert captured == {
        "cwd": "/workspace",
        "project_root": "/workspace",
        "workspace": "/workspace",
        "remote": True,
    }


# ---------------------------------------------------------------------------
# 轮任务重绑通道：remote 标记随路径持久化（评审 #205588030）
# ---------------------------------------------------------------------------


def test_stream_rail_rebind_preserves_remote_flag(monkeypatch) -> None:
    """轮任务重绑 init_cwd 必须透传 remote——否则 mcp_exec_command 的远端
    拒绝守卫在工具执行上下文失效（Linux 宿主可静默写穿）。"""
    from jiuwenswarm.agents.harness.common.rails import (
        stream_event_rail as rail_mod,
    )

    captured, fake = _capture_init_cwd()
    monkeypatch.setattr("openjiuwen.core.sys_operation.cwd.init_cwd", fake)
    rail = object.__new__(rail_mod.JiuSwarmStreamEventRail)
    rail._runtime_cwd = None
    rail._runtime_project_root = None
    rail._runtime_workspace = None
    rail._runtime_cwd_remote = False
    rail._skill_turbo_request_metadata = None

    rail.set_runtime_cwd_paths(
        cwd="/workspace", project_root="/workspace", workspace="/workspace", remote=True
    )
    rail._rebind_runtime_cwd(replace=True)

    assert captured == {
        "cwd": "/workspace",
        "project_root": "/workspace",
        "workspace": "/workspace",
        "remote": True,
    }

    # 本地模式不回归：不带 remote（缺省 False）照常重绑。
    rail.set_runtime_cwd_paths(cwd="C:/proj", project_root="C:/proj", workspace="C:/proj")
    rail._rebind_runtime_cwd(replace=True)
    assert captured["cwd"] == "C:/proj"
    assert captured["remote"] is False


@pytest.mark.asyncio
async def test_prompt_rail_execution_paths_bind_preserves_remote(monkeypatch) -> None:
    """RuntimePromptRail 轮任务绑定 CwdState 时同样透传 remote。"""
    from types import SimpleNamespace

    from jiuwenswarm.agents.harness.common.rails import (
        runtime_prompt_rail as prompt_rail_mod,
    )
    from jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail import (
        RuntimePromptRail,
    )

    captured, fake = _capture_init_cwd()
    monkeypatch.setattr(prompt_rail_mod, "init_cwd", fake)
    rail = RuntimePromptRail(language="en", channel="web")
    rail.set_execution_paths(
        cwd="/workspace", project_root="/workspace", workspace="/workspace", remote=True
    )
    rail._bind_execution_paths(
        SimpleNamespace(session=SimpleNamespace(get_session_id=lambda: "sess-r"))
    )

    assert captured == {
        "cwd": "/workspace",
        "project_root": "/workspace",
        "workspace": "/workspace",
        "remote": True,
    }

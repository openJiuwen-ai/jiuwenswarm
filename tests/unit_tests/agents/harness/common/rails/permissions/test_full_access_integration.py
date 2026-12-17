# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版 full_access / default 的合成层 + 真实 PermissionEngine 集成测试。

验证：
1. 合成层不改写 ``tools`` 基线，企业版会话追加会话级 ``rm`` ASK 规则，且按 shell category 命中；
2. 单纯 ``rm xxx`` 与递归 / 强制删除均由会话级规则保持 ASK，且宿主不视作常规基线；
3. 非 ``rm`` 命令不误命中会话级规则，仍由工具基线处理；
4. 常规工具基线 ASK 可被宿主判定为常规（``is_routine_session_ask``），任意命令工具不行。
"""

from __future__ import annotations

import copy
from unittest.mock import patch

import pytest

from jiuwenswarm.agents.harness.common.rails.permissions.permission_compose import (
    compose_host_effective_permissions,
)
from jiuwenswarm.agents.harness.common.rails.permissions.permission_runtime import (
    is_routine_session_ask,
)

_SA = "jiuwenswarm.agents.harness.common.rails.permissions.session_authorization"
_SESSION_METADATA = "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata"
_SESSION_RULE_ID = "session_rm_delete"
_ENTERPRISE = patch(f"{_SA}.is_enterprise", return_value=True)


@pytest.fixture(autouse=True)
def _isolate_session_metadata(tmp_path, monkeypatch):
    """授权模式持久化到会话目录；单测重定向到 tmp_path 并隔离元数据查询。"""
    from jiuwenswarm.agents.harness.common.rails.permissions import session_authorization
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setattr(
        session_metadata,
        "get_session_metadata",
        lambda *args, **kwargs: {"session_id": "test-session"},
    )
    monkeypatch.setattr(session_authorization, "_sessions_root", lambda: tmp_path)
    session_authorization._session_authorization_modes.clear()
    session_authorization._session_authorization_hydrated.clear()
    yield
    session_authorization._session_authorization_modes.clear()
    session_authorization._session_authorization_hydrated.clear()


def _base_config() -> dict:
    return {
        "enabled": True,
        "schema": "tiered_policy",
        "permission_mode": "normal",
        "tools": {
            "bash": "ask",
            "write_file": "ask",
            "read_file": "ask",
            "mcp_exec_command": "ask",
        },
        "defaults": {"*": "ask"},
        "rules": [],
    }


def _compose_full_access(session_id: str = "test-session") -> dict:
    from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
        set_session_authorization_mode,
    )

    assert set_session_authorization_mode(session_id, "full_access") is True
    return compose_host_effective_permissions(
        global_permissions=_base_config(), session_id=session_id
    )


def _permission_engine(config: dict, workspace_root):
    """P4 起判定面在 agent_shield；workspace 走 runtime.workspace_root。"""
    from agent_shield.tool_permission.engine import PermissionEngine

    bound = copy.deepcopy(config)
    runtime = dict(bound.get("runtime") or {})
    runtime["workspace_root"] = str(workspace_root)
    bound["runtime"] = runtime
    return PermissionEngine(config=bound)


@pytest.mark.asyncio
async def test_full_access_keeps_tools_and_uses_shell_category_rule(tmp_path):
    """tools 原样进入引擎；补齐规则按 category=shell 命中并保持 ASK。"""
    from openjiuwen.harness.security import PermissionLevel

    base = _base_config()
    default_result = compose_host_effective_permissions(
        global_permissions=base, session_id="test-session"
    )
    with _ENTERPRISE:
        full_result = _compose_full_access()

    assert full_result["tools"] == default_result["tools"]
    assert full_result["defaults"] == {"*": "ask"}
    session_rule = next(r for r in full_result["rules"] if r.get("id") == _SESSION_RULE_ID)
    assert session_rule["tools"] == ["shell"]

    engine = _permission_engine(full_result, tmp_path)
    result = await engine.check_permission("bash", {"command": "rm -rf build"})
    assert result.permission == PermissionLevel.ASK
    assert _SESSION_RULE_ID in (result.matched_rule or "")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [
        "rm file.txt",
        "rm -f build",
        "rm -r build",
        "rm -rf build",
        "rm -rf build dist",
        "rm -rf -- build",
        "rm -rf $BUILD",
        "rm -rf build 2>&1",
        "rm -rf build && ls",
        "cd x && rm -rf build",
        "rm -rf build\nls",
    ],
)
async def test_full_access_session_rule_covers_rm_with_target(tmp_path, command: str):
    """任何带目标的 rm（含单纯 rm xxx）必须由会话级规则命中 ASK，且非常规基线。"""
    from openjiuwen.harness.security import PermissionLevel

    with _ENTERPRISE:
        full_result = _compose_full_access()
    engine = _permission_engine(full_result, tmp_path)

    result = await engine.check_permission("bash", {"command": command})
    assert result.permission == PermissionLevel.ASK, (command, result.matched_rule, result.reason)
    assert _SESSION_RULE_ID in (result.matched_rule or ""), (command, result.matched_rule)
    assert is_routine_session_ask(result, "bash") is False, (command, result.matched_rule)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /tmp/x",
        "rm -rf ~/x",
        "rm -rf *",
    ],
)
async def test_full_access_marked_path_rm_still_asks_via_builtin_or_session(
    tmp_path, command: str
):
    """带路径标记 / 通配的 rm 可由内置规则或会话规则命中，必须 ASK 且非常规。"""
    from openjiuwen.harness.security import PermissionLevel

    with _ENTERPRISE:
        full_result = _compose_full_access()
    engine = _permission_engine(full_result, tmp_path)

    result = await engine.check_permission("bash", {"command": command})
    assert result.permission == PermissionLevel.ASK, (command, result.matched_rule, result.reason)
    assert is_routine_session_ask(result, "bash") is False, (command, result.matched_rule)


@pytest.mark.asyncio
async def test_default_mode_also_appends_rm_session_rule(tmp_path):
    """企业版 default 同样追加 rm 规则，单纯 rm xxx 保持 ASK。"""
    from openjiuwen.harness.security import PermissionLevel

    with _ENTERPRISE:
        default_result = compose_host_effective_permissions(
            global_permissions=_base_config(), session_id="test-session"
        )
    assert any(r.get("id") == _SESSION_RULE_ID for r in default_result["rules"])
    engine = _permission_engine(default_result, tmp_path)
    result = await engine.check_permission("bash", {"command": "rm file.txt"})
    assert result.permission == PermissionLevel.ASK
    assert _SESSION_RULE_ID in (result.matched_rule or "")
    assert is_routine_session_ask(result, "bash") is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [
        "echo 'rm -rf build'",
        "rmdir build",
        "npm test",
        "ls -la",
        "python -c 'print(1)'",
    ],
)
async def test_full_access_session_rule_does_not_over_match(tmp_path, command: str):
    """会话级 rm 规则不误伤非删除命令；其余交给工具基线。"""
    with _ENTERPRISE:
        full_result = _compose_full_access()
    engine = _permission_engine(full_result, tmp_path)

    result = await engine.check_permission("bash", {"command": command})
    assert _SESSION_RULE_ID not in (result.matched_rule or ""), (command, result.permission, result.matched_rule)


@pytest.mark.asyncio
async def test_full_access_routine_baseline_stays_ask_but_is_routine(tmp_path):
    """常规工具基线保持真实 ASK，且宿主可判定为常规基线单次放行。"""
    from openjiuwen.harness.security import PermissionLevel

    with _ENTERPRISE:
        full_result = _compose_full_access()
    engine = _permission_engine(full_result, tmp_path)

    result = await engine.check_permission("bash", {"command": "npm test"})
    assert result.permission == PermissionLevel.ASK
    assert result.matched_rule == "tools.bash"
    assert is_routine_session_ask(result, "bash") is True

    mcp = await engine.check_permission("mcp_exec_command", {"command": "npm test"})
    assert mcp.permission == PermissionLevel.ASK
    # 任意命令工具即使命中 tools.* 基线，也不得由宿主单次放行
    assert is_routine_session_ask(mcp, "mcp_exec_command") is False


@pytest.mark.asyncio
async def test_full_access_keeps_admin_deny_rules(tmp_path):
    """管理员 deny 规则在 full_access 下仍生效。"""
    from openjiuwen.harness.security import PermissionLevel

    base = _base_config()
    base["rules"] = [
        {"id": "admin_deny_git_push", "tools": ["bash"], "pattern": "git push *", "action": "deny"}
    ]
    with _ENTERPRISE:
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            set_session_authorization_mode,
        )

        assert set_session_authorization_mode("test-session", "full_access") is True
        full_result = compose_host_effective_permissions(
            global_permissions=base, session_id="test-session"
        )
    engine = _permission_engine(full_result, tmp_path)

    result = await engine.check_permission("bash", {"command": "git push origin main"})
    assert result.permission == PermissionLevel.DENY


def test_compose_does_not_mutate_base_config():
    """合成结果不修改输入配置。"""
    base = _base_config()
    original = copy.deepcopy(base)
    with _ENTERPRISE:
        _compose_full_access()
    assert base == original

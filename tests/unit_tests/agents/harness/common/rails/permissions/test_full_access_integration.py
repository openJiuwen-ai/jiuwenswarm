# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版 full_access / cron 的合成层 + 真实 PermissionEngine 集成测试。

验证：
1. 合成层不改写 ``tools`` 基线，仅追加会话级补齐规则，且规则按 shell category 命中；
2. 裸相对路径递归删除（内置规则的覆盖缺口）由补齐规则保持 ASK；
3. 带路径标记的目标不重复命中补齐规则，仍由内置规则 / 工具基线处理；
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
_SESSION_RULE_ID = "session_relative_recursive_delete"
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


@pytest.mark.asyncio
async def test_full_access_keeps_tools_and_uses_shell_category_rule(tmp_path):
    """tools 原样进入引擎；补齐规则按 category=shell 命中并保持 ASK。"""
    from openjiuwen.harness.security import PermissionEngine, PermissionLevel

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

    engine = PermissionEngine(config=full_result, workspace_root=tmp_path)
    result = await engine.check_permission("bash", {"command": "rm -rf build"})
    assert result.permission == PermissionLevel.ASK
    assert _SESSION_RULE_ID in (result.matched_rule or "")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [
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
async def test_full_access_session_rule_covers_bare_relative_recursive_delete(
    tmp_path, command: str
):
    """零规则配置下，裸相对路径递归删除必须由会话级规则命中 ASK。"""
    from openjiuwen.harness.security import PermissionEngine, PermissionLevel

    with _ENTERPRISE:
        full_result = _compose_full_access()
    engine = PermissionEngine(config=full_result, workspace_root=tmp_path)

    result = await engine.check_permission("bash", {"command": command})
    assert result.permission == PermissionLevel.ASK, (command, result.matched_rule, result.reason)
    assert _SESSION_RULE_ID in (result.matched_rule or ""), (command, result.matched_rule)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [
        "echo 'rm -rf build'",
        "rm -f build",
        "rm -r build/x",
        "rm -rf /tmp/x",
        "rm -rf ~/x",
        "rm -rf *",
        "rmdir build",
        "npm test",
        "ls -la",
        "python -c 'print(1)'",
    ],
)
async def test_full_access_session_rule_does_not_over_match(tmp_path, command: str):
    """补齐规则只命中裸相对路径递归删除；其余交给内置规则 / 工具基线。"""
    from openjiuwen.harness.security import PermissionEngine

    with _ENTERPRISE:
        full_result = _compose_full_access()
    engine = PermissionEngine(config=full_result, workspace_root=tmp_path)

    result = await engine.check_permission("bash", {"command": command})
    assert _SESSION_RULE_ID not in (result.matched_rule or ""), (command, result.permission, result.matched_rule)


@pytest.mark.asyncio
async def test_full_access_routine_baseline_stays_ask_but_is_routine(tmp_path):
    """常规工具基线保持真实 ASK，且宿主可判定为常规基线单次放行。"""
    from openjiuwen.harness.security import PermissionEngine, PermissionLevel

    with _ENTERPRISE:
        full_result = _compose_full_access()
    engine = PermissionEngine(config=full_result, workspace_root=tmp_path)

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
    from openjiuwen.harness.security import PermissionEngine, PermissionLevel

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
    engine = PermissionEngine(config=full_result, workspace_root=tmp_path)

    result = await engine.check_permission("bash", {"command": "git push origin main"})
    assert result.permission == PermissionLevel.DENY


def test_compose_does_not_mutate_base_config():
    """合成结果不修改输入配置。"""
    base = _base_config()
    original = copy.deepcopy(base)
    with _ENTERPRISE:
        _compose_full_access()
    assert base == original

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版会话级授权模式（「默认权限 / 完全授权」）单元测试。

1. full_access / cron 不改写 ``tools`` / ``defaults`` / 管理员 ``rules`` / 各 guard：
   合成层对所有企业版会话（含 default）追加会话级 ``rm`` ASK 规则；常规基线 ASK 由宿主
   确认回调仅在 full_access / cron 单次放行，可执行任意命令或驱动外部 Agent 的工具仍保持
   ``ask``；切回 default 后宿主豁免消失，但 ``rm`` 规则仍保留；
2. 模式持久化到会话目录独立文件 ``permissions_authorization.json``：重启后恢复、
   落盘失败回滚内存态、多实例改写 / 删除可被感知，且不写 metadata.json；
3. 企业版前端经 HTTP 传输：get / set 两个 RPC 必须同时登记在本仓 REST 映射与
   前端 ROUTES，App.tsx 调用的方法名与之一致；
4. RPC 校验会话归属：请求身份（user / group / bot）必须与会话元数据一致，非企业版不开放。
"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

_SA = "jiuwenswarm.agents.harness.common.rails.permissions.session_authorization"
_CONFIG_RPC = "jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc"
_SESSION_METADATA = "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata"
_REPO_ROOT = Path(__file__).resolve().parents[7]
_FRONTEND_DIR = _REPO_ROOT / "jiuwenswarm" / "channels" / "web" / "frontend"

_ENTERPRISE = patch(f"{_SA}.is_enterprise", return_value=True)
_PRESERVED_ASK_TOOLS = ("mcp_exec_command", "create_terminal", "acp_chat", "skill_acceleration_exec")
_MODE_FILENAME = "permissions_authorization.json"
_SESSION_RULE_ID = "session_rm_delete"

@pytest.fixture(autouse=True)
def _isolate_session_metadata(tmp_path, monkeypatch):
    """授权模式持久化到会话目录下的独立文件；单测把会话根目录重定向到 tmp_path，
    并隔离 get_session_metadata，避免真实落盘。"""
    from jiuwenswarm.agents.harness.common.rails.permissions import session_authorization
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setattr(
        session_metadata,
        "get_session_metadata",
        lambda *args, **kwargs: {"session_id": "test-session"},
    )
    monkeypatch.setattr(session_authorization, "_sessions_root", lambda: tmp_path)
    _reset_authorization_state(session_authorization)
    yield
    _reset_authorization_state(session_authorization)


def _reset_authorization_state(session_authorization) -> None:
    session_authorization._session_authorization_modes.clear()
    session_authorization._session_authorization_hydrated.clear()


def _session_mode_file(session_id: str) -> Path:
    """返回当前（被 fixture 重定向的）会话目录下的授权文件路径。"""
    from jiuwenswarm.agents.harness.common.rails.permissions import session_authorization

    return session_authorization._session_authorization_mode_path(session_id)


def _base_config() -> dict:
    return {
        "enabled": True,
        "schema": "tiered_policy",
        "permission_mode": "normal",
        "tools": {
            "bash": "ask",
            "write_file": {"*": "ask"},
            "read_file": "deny",
            "web_search": "allow",
            "mcp_exec_command": "ask",
            "create_terminal": {"*": "ask"},
            "acp_chat": "ask",
            "skill_acceleration_exec": "ask",
        },
        "defaults": {"*": "ask"},
        "rules": [{"id": "ask_rm", "tools": ["bash"], "pattern": "rm *", "severity": "HIGH"}],
        "file_guard": {"enabled": True, "defaults": {"read": "ask"}},
        "net_guard": {"enabled": True},
    }


def _compose(base: dict, session_id: str, **kwargs) -> dict:
    from jiuwenswarm.agents.harness.common.rails.permissions.permission_compose import (
        compose_host_effective_permissions,
    )

    return compose_host_effective_permissions(global_permissions=base, session_id=session_id, **kwargs)


def _assert_mirrors_consistent(result: dict) -> None:
    """allow / ask / deny 名单镜像必须与 tools 基线一致（三者由同一次遍历产出）。"""
    tools = result["tools"]
    for key, level in (("allow_tools", "allow"), ("ask_tools", "ask"), ("deny_tools", "deny")):
        assert sorted(result[key]) == sorted(n for n, lv in tools.items() if lv == level), key


def _rule_ids(result: dict) -> list:
    return [r.get("id") for r in result["rules"] if isinstance(r, dict) and r.get("id")]


def _bump_mtime(path) -> None:
    """把文件 mtime 显式前移 1 秒，模拟另一实例在稍后时刻写入（避开粗粒度时间戳）。"""
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns + 1_000_000_000, st.st_mtime_ns + 1_000_000_000))


class TestFullAccessMode:
    """企业版 full_access 模式对权限合成的影响。"""

    def test_full_access_mode_creates_overlay(self):
        """full_access 应让会话进入授权态；清理后恢复默认。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            get_session_authorization_mode,
            set_session_authorization_mode,
        )

        with _ENTERPRISE:
            assert get_session_authorization_mode("test-session") == "default"
            assert set_session_authorization_mode("test-session", "full_access") is True
            assert get_session_authorization_mode("test-session") == "full_access"
            clear_session_authorization_modes("test-session")
            assert get_session_authorization_mode("test-session") == "default"

    def test_full_access_keeps_tool_baselines_and_appends_session_rule(self):
        """full_access 不改写 tools 基线；default / full_access 均追加会话级 rm 规则。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            set_session_authorization_mode,
        )

        base_config = _base_config()
        original = copy.deepcopy(base_config)

        with _ENTERPRISE:
            # 默认权限：ask 基线保持逐次确认，并已追加会话级 rm 规则
            default_result = _compose(base_config, "test-session")
            assert default_result is not base_config
            assert default_result["tools"] is not base_config["tools"]
            assert default_result["tools"]["bash"] == "ask"
            assert default_result["tools"]["write_file"] == "ask"
            assert _SESSION_RULE_ID in _rule_ids(default_result)
            _assert_mirrors_consistent(default_result)

            assert set_session_authorization_mode("test-session", "full_access") is True
            result = _compose(base_config, "test-session")

            # 工具基线原样进入引擎：常规 ASK 由宿主回调单次放行，而非合成层放宽。
            assert result["tools"] == default_result["tools"]
            assert result["allow_tools"] == default_result["allow_tools"]
            assert result["ask_tools"] == default_result["ask_tools"]
            assert result["deny_tools"] == default_result["deny_tools"]
            _assert_mirrors_consistent(result)
            # 管理员的 fail-closed 默认值与各 guard 配置一律不改写
            assert result["defaults"] == {"*": "ask"}
            assert result["file_guard"] == default_result["file_guard"]
            assert result["net_guard"] == default_result["net_guard"]
            assert result["shell_guard"] == default_result["shell_guard"]
            # 管理员规则原样保留；会话级 rm 规则在 default / full_access 下一致
            assert _rule_ids(result) == _rule_ids(default_result)
            session_rule = next(r for r in result["rules"] if r.get("id") == _SESSION_RULE_ID)
            assert session_rule["action"] == "ask"
            assert session_rule["tools"] == ["shell"]
            # 输入的 base 配置不被修改
            assert base_config == original

            # 切回默认权限后会话级 rm 规则仍保留（仅宿主豁免消失）
            assert set_session_authorization_mode("test-session", "default") is True
            assert _compose(base_config, "test-session") == default_result
            clear_session_authorization_modes("test-session")

    def test_cron_unattended_session_appends_session_rule_without_rewriting_tools(self):
        """企业 cron 会话无人值守：不改写工具基线；rm 规则与普通企业会话一致。

        常规工具的 ASK 由 ``_request_permission_confirmation`` 单次放行，否则定时
        任务连普通命令都无法执行；可执行任意命令 / 驱动外部 Agent 的工具、deny
        基线、rules、guards 均保持原样，红线由无人值守分支非交互拒绝。
        """
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            get_session_authorization_mode,
        )

        base_config = _base_config()
        original = copy.deepcopy(base_config)

        with _ENTERPRISE:
            plain = _compose(base_config, "plain-session")
            assert _SESSION_RULE_ID in _rule_ids(plain)
            result = _compose(base_config, "cron_1730000000_job-1")
            assert result["tools"] == plain["tools"]
            assert result["tools"]["bash"] == "ask"
            assert result["tools"]["mcp_exec_command"] == "ask"
            _assert_mirrors_consistent(result)
            assert result["defaults"] == {"*": "ask"}
            assert _rule_ids(result) == _rule_ids(plain)
            assert result["file_guard"] == plain["file_guard"]
            assert result["net_guard"] == plain["net_guard"]
            assert result["shell_guard"] == plain["shell_guard"]
            assert base_config == original
            # 派生豁免不等于显式授权：cron 会话未登记授权模式，
            # 授权模式 RPC 对它仍按 default 处理。
            assert get_session_authorization_mode("cron_1730000000_job-1") == "default"

    def test_cron_session_name_is_not_treated_as_unattended(self):
        """``cron-session`` 不是 cron 执行会话，不得套用宿主豁免。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            is_named_cron_execution_session,
            should_relax_tools_for_session,
        )

        assert is_named_cron_execution_session("cron-session") is False
        assert is_named_cron_execution_session("cron_1730000000_job-1") is True
        assert is_named_cron_execution_session("__cron___job-2") is True
        with _ENTERPRISE:
            assert should_relax_tools_for_session("cron-session") is False
            assert should_relax_tools_for_session("cron_1730000000_job-1") is True

    def test_non_enterprise_ignores_persisted_full_access_file(self, tmp_path):
        """非企业版即使会话目录留有授权文件，也不得放宽任何工具。"""
        mode_file = tmp_path / "test-session" / _MODE_FILENAME
        mode_file.parent.mkdir(parents=True, exist_ok=True)
        mode_file.write_text(json.dumps({"mode": "full_access"}), encoding="utf-8")
        with patch(f"{_SA}.is_enterprise", return_value=False):
            result = _compose(_base_config(), "test-session")
        assert result["tools"]["bash"] == "ask"
        assert result["tools"]["mcp_exec_command"] == "ask"
        assert _SESSION_RULE_ID not in _rule_ids(result)

    @pytest.mark.parametrize("tool", _PRESERVED_ASK_TOOLS)
    def test_full_access_keeps_arbitrary_command_tools_at_ask(self, tool: str):
        """可执行任意命令 / 驱动外部 Agent 的工具不属于常规操作，仍保持 ask。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.permission_runtime import (
            is_routine_session_ask,
        )
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            _FULL_ACCESS_PRESERVE_ASK_TOOLS,
        )

        assert tool in _FULL_ACCESS_PRESERVE_ASK_TOOLS
        base_config = {"enabled": True, "tools": {tool: "ask"}}
        with _ENTERPRISE:
            from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
                set_session_authorization_mode,
            )

            assert set_session_authorization_mode("test-session", "full_access") is True
            result = _compose(base_config, "test-session")
            assert result["tools"] == {tool: "ask"}
            # 即使命中 tools.* 基线，宿主也不得单次放行任意命令 / 外部 Agent 工具
            assert is_routine_session_ask(SimpleNamespace(matched_rule=f"tools.{tool}"), tool) is False

    def test_full_access_without_tools_leaves_config_untouched(self):
        """tools 缺失时 full_access 不得凭空新增 tools / defaults。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            set_session_authorization_mode,
        )

        with _ENTERPRISE:
            base_config = {"enabled": True, "rules": []}
            default_result = _compose(base_config, "test-session")
            assert set_session_authorization_mode("test-session", "full_access") is True
            result = _compose(base_config, "test-session")
            # tools / defaults 不凭空新增；会话级 rm 规则在 default / full_access 下均存在
            assert result["tools"] == {}
            assert "defaults" not in result
            assert _rule_ids(result) == _rule_ids(default_result)
            assert _SESSION_RULE_ID in _rule_ids(result)
            session_rule = next(r for r in result["rules"] if r.get("id") == _SESSION_RULE_ID)
            assert session_rule["action"] == "ask"
            clear_session_authorization_modes("test-session")

    def test_full_access_preserves_session_allow_overlay(self):
        """会话层 allow（如审批产生的放宽）与 full_access 叠加，不丢任何一方。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            set_session_authorization_mode,
        )

        base_config = {"enabled": True, "tools": {"bash": "ask", "write_file": "allow", "read_file": "ask"}}
        session_permissions = {"allow_tools": ["bash"]}
        with _ENTERPRISE:
            overlaid = _compose(base_config, "test-session", session_permissions=session_permissions)
            assert overlaid["tools"] == {"bash": "allow", "write_file": "allow", "read_file": "ask"}

            assert set_session_authorization_mode("test-session", "full_access") is True
            result = _compose(base_config, "test-session", session_permissions=session_permissions)
            # full_access 不再改写 read_file 基线；会话层 allow 与原 ask 均原样保留
            assert result["tools"] == {"bash": "allow", "write_file": "allow", "read_file": "ask"}
            assert "defaults" not in result
            assert _SESSION_RULE_ID in _rule_ids(result)
            clear_session_authorization_modes("test-session")

    def test_switch_back_to_default_keeps_rm_rule_without_host_relax(self):
        """切回 default 后宿主豁免消失，但会话级 rm 规则仍保留。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            get_session_authorization_mode,
            set_session_authorization_mode,
            should_relax_tools_for_session,
        )

        with _ENTERPRISE:
            base_config = {"enabled": True, "tools": {"bash": "ask"}}
            assert set_session_authorization_mode("test-session", "full_access") is True
            assert get_session_authorization_mode("test-session") == "full_access"
            full_result = _compose(base_config, "test-session")
            assert full_result["tools"] == {"bash": "ask"}
            assert _SESSION_RULE_ID in _rule_ids(full_result)
            assert should_relax_tools_for_session("test-session") is True

            assert set_session_authorization_mode("test-session", "default") is True
            assert get_session_authorization_mode("test-session") == "default"
            result = _compose(base_config, "test-session")
            assert result["tools"] == {"bash": "ask"}
            assert _SESSION_RULE_ID in _rule_ids(result)
            assert should_relax_tools_for_session("test-session") is False
            clear_session_authorization_modes("test-session")

    def test_different_sessions_have_independent_modes(self):
        """不同会话的授权模式互不影响；两种模式均追加 rm 规则。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            get_session_authorization_mode,
            set_session_authorization_mode,
            should_relax_tools_for_session,
        )

        with _ENTERPRISE:
            assert set_session_authorization_mode("session-a", "full_access") is True
            assert set_session_authorization_mode("session-b", "default") is True
            assert get_session_authorization_mode("session-a") == "full_access"
            assert get_session_authorization_mode("session-b") == "default"
            base_config = {"enabled": True, "tools": {"bash": "ask"}}
            assert _compose(base_config, "session-a")["tools"]["bash"] == "ask"
            assert _SESSION_RULE_ID in _rule_ids(_compose(base_config, "session-a"))
            assert _SESSION_RULE_ID in _rule_ids(_compose(base_config, "session-b"))
            assert should_relax_tools_for_session("session-a") is True
            assert should_relax_tools_for_session("session-b") is False
            clear_session_authorization_modes("session-a")
            clear_session_authorization_modes("session-b")

    def test_non_enterprise_rejects_session_mode(self):
        """非企业版、非法 mode 或空 session_id 不允许设置会话授权模式。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            get_session_authorization_mode,
            set_session_authorization_mode,
        )

        with patch(f"{_SA}.is_enterprise", return_value=False):
            with pytest.raises(ValueError):
                set_session_authorization_mode("test-session", "full_access")
            assert get_session_authorization_mode("test-session") == "default"
        with _ENTERPRISE:
            with pytest.raises(ValueError):
                set_session_authorization_mode("test-session", "unlimited")
            with pytest.raises(ValueError):
                set_session_authorization_mode("", "full_access")
            with pytest.raises(ValueError):
                set_session_authorization_mode(None, "full_access")

    def test_session_mode_file_path_rejects_unsafe_session_ids(self, tmp_path):
        """会话目录解析只接受单段安全 id，且查询不创建目录。"""
        from jiuwenswarm.agents.harness.common.rails.permissions import session_authorization

        for bad in ("", ".", "..", "../escape", "a/b", "a\\b", "x\x00y"):
            assert session_authorization._session_authorization_mode_path(bad) is None, bad
        good = session_authorization._session_authorization_mode_path("sess-ok")
        assert good == tmp_path / "sess-ok" / _MODE_FILENAME
        assert not (tmp_path / "sess-ok").exists()
        assert not (tmp_path / "escape").exists()

    def test_tracking_cache_is_bounded(self, monkeypatch):
        """授权跟踪缓存按插入顺序淘汰最旧会话，长期运行不无限增长。"""
        from jiuwenswarm.agents.harness.common.rails.permissions import session_authorization
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            resolve_session_authorization_mode,
            set_session_authorization_mode,
        )

        monkeypatch.setattr(session_authorization, "_MAX_TRACKED_SESSION_AUTHORIZATIONS", 3)
        with _ENTERPRISE:
            for index in range(5):
                assert set_session_authorization_mode(f"sess-{index}", "full_access") is True
            tracked = session_authorization._session_authorization_hydrated
            assert list(tracked) == ["sess-2", "sess-3", "sess-4"]
            assert "sess-0" not in session_authorization._session_authorization_modes
            # 被淘汰的会话下次解析会从磁盘重新水合，授权不丢失；重新跟踪后移到队尾
            assert resolve_session_authorization_mode("sess-0") == ("full_access", "metadata")
            assert list(session_authorization._session_authorization_hydrated) == [
                "sess-3",
                "sess-4",
                "sess-0",
            ]



class TestSessionAuthorizationModePersistence:
    """授权模式持久化：写入会话目录独立文件、重启后恢复、写入失败回滚，
    且不受 metadata.json 被其它进程整份回写影响。"""

    def _write_mode_file(self, tmp_path: Path, session_id: str, mode: str) -> Path:
        session_dir = tmp_path / session_id
        session_dir.mkdir(parents=True, exist_ok=True)
        mode_file = session_dir / _MODE_FILENAME
        mode_file.write_text(json.dumps({"mode": mode}), encoding="utf-8")
        return mode_file

    def test_set_writes_mode_to_dedicated_session_file(self, tmp_path, monkeypatch):
        """set 必须把模式写入会话目录下的独立文件，而不是 metadata.json。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            set_session_authorization_mode,
        )
        from jiuwenswarm.server.runtime.session import session_metadata

        update_mock = Mock()
        monkeypatch.setattr(session_metadata, "update_session_metadata", update_mock, raising=False)

        with _ENTERPRISE:
            assert set_session_authorization_mode("sess-p", "full_access") is True

        mode_file = tmp_path / "sess-p" / _MODE_FILENAME
        assert json.loads(mode_file.read_text(encoding="utf-8")) == {"mode": "full_access"}
        assert not (tmp_path / "sess-p" / "metadata.json").exists()
        update_mock.assert_not_called()
        clear_session_authorization_modes("sess-p")

    def test_get_hydrates_mode_after_process_restart(self, tmp_path):
        """新进程（内存为空）应从会话目录恢复授权模式，之后命中内存缓存。"""
        from jiuwenswarm.agents.harness.common.rails.permissions import session_authorization
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            resolve_session_authorization_mode,
        )

        self._write_mode_file(tmp_path, "sess-h", "full_access")
        with _ENTERPRISE:
            assert resolve_session_authorization_mode("sess-h") == ("full_access", "metadata")
            assert resolve_session_authorization_mode("sess-h") == ("full_access", "memory")
            with patch(f"{_SA}._load_persisted_session_authorization_mode") as load:
                assert resolve_session_authorization_mode("sess-h") == ("full_access", "memory")
                load.assert_not_called()
            # 整体清空模拟进程重启：只能靠磁盘恢复
            clear_session_authorization_modes()
            assert resolve_session_authorization_mode("sess-h") == ("full_access", "metadata")
            assert session_authorization._session_authorization_modes == {"sess-h": "full_access"}
        clear_session_authorization_modes("sess-h")

    def test_mode_survives_metadata_json_rewrite_by_other_process(self, tmp_path):
        """Gateway 整份回写不含该字段的 metadata.json，不得冲掉授权模式。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            resolve_session_authorization_mode,
            set_session_authorization_mode,
        )

        with _ENTERPRISE:
            assert set_session_authorization_mode("sess-x", "full_access") is True
            mode_file = tmp_path / "sess-x" / _MODE_FILENAME
            assert mode_file.exists()
            # 模拟 Gateway 进程用旧缓存整份回写 metadata.json（没有授权字段）。
            (tmp_path / "sess-x" / "metadata.json").write_text("{}", encoding="utf-8")
            # 模拟 AgentServer 重启：内存整体清空后只能靠磁盘恢复。
            # （指定会话的 clear 语义是“撤销授权”，会同步删除授权文件，不能用来模拟重启。）
            clear_session_authorization_modes()
            assert resolve_session_authorization_mode("sess-x") == ("full_access", "metadata")
        clear_session_authorization_modes("sess-x")

    def test_get_reports_unset_without_persisted_mode(self, tmp_path):
        """未设置过授权模式时 source 为 unset，且只读查询不创建会话目录。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            resolve_session_authorization_mode,
        )

        with _ENTERPRISE:
            assert resolve_session_authorization_mode("sess-u") == ("default", "unset")
            assert resolve_session_authorization_mode("sess-u") == ("default", "unset")
            assert resolve_session_authorization_mode(None) == ("default", "unset")
            assert resolve_session_authorization_mode("  ") == ("default", "unset")
        assert not (tmp_path / "sess-u").exists()
        clear_session_authorization_modes("sess-u")

    @pytest.mark.parametrize(
        "payload",
        [
            "not json",
            json.dumps(["full_access"]),
            json.dumps({"mode": "default"}),
            json.dumps({"mode": "unlimited"}),
            json.dumps({"mode": ""}),
            json.dumps({}),
        ],
    )
    def test_invalid_or_default_mode_file_treated_as_unset(self, tmp_path, payload):
        """占位 default、非法值与损坏文件均按未授权处理，不得放宽任何工具。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            resolve_session_authorization_mode,
        )

        mode_file = tmp_path / "sess-bad" / _MODE_FILENAME
        mode_file.parent.mkdir(parents=True, exist_ok=True)
        mode_file.write_text(payload, encoding="utf-8")
        with _ENTERPRISE:
            assert resolve_session_authorization_mode("sess-bad") == ("default", "unset")
            assert _compose(_base_config(), "sess-bad")["tools"]["bash"] == "ask"
            # default 占位文件会被单会话撤销删除；其余损坏文件同样被清理
            clear_session_authorization_modes("sess-bad")
            assert not mode_file.exists()
            assert resolve_session_authorization_mode("sess-bad") == ("default", "unset")

    def test_set_rolls_back_memory_when_persist_fails(self, tmp_path, monkeypatch):
        """落盘失败时回滚内存态，避免前端显示与后端执行不一致。"""
        from jiuwenswarm.agents.harness.common.rails.permissions import session_authorization
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            get_session_authorization_mode,
            set_session_authorization_mode,
        )

        def _boom(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(session_authorization, "_write_session_authorization_mode_file", _boom)
        with _ENTERPRISE:
            assert set_session_authorization_mode("sess-f", "full_access") is False
            assert get_session_authorization_mode("sess-f") == "default"
            assert "sess-f" not in session_authorization._session_authorization_modes
            assert _compose(_base_config(), "sess-f")["tools"]["bash"] == "ask"
            # 磁盘无授权文件，不留下空文件 / 临时文件
            assert not (tmp_path / "sess-f").exists() or not any(
                (tmp_path / "sess-f").iterdir()
            )
        clear_session_authorization_modes("sess-f")

    def test_set_rolls_back_to_persisted_mode_when_revoke_persist_fails(self, tmp_path, monkeypatch):
        """已有 full_access 时切回 default 落盘失败：内存必须回到磁盘真值（仍为 full_access）。"""
        from jiuwenswarm.agents.harness.common.rails.permissions import session_authorization
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            get_session_authorization_mode,
            set_session_authorization_mode,
        )

        self._write_mode_file(tmp_path, "sess-rb", "full_access")
        real_write = session_authorization._write_session_authorization_mode_file

        def _only_default_fails(session_id: str, mode: str) -> None:
            if mode == "default":
                raise OSError("disk full")
            real_write(session_id, mode)

        monkeypatch.setattr(session_authorization, "_write_session_authorization_mode_file", _only_default_fails)
        with _ENTERPRISE:
            assert get_session_authorization_mode("sess-rb") == "full_access"
            assert set_session_authorization_mode("sess-rb", "default") is False
            assert get_session_authorization_mode("sess-rb") == "full_access"
        clear_session_authorization_modes("sess-rb")

    def test_set_does_not_persist_when_session_missing(self, tmp_path, monkeypatch):
        """会话不存在时不落盘，避免为非法会话创建目录。"""
        from jiuwenswarm.agents.harness.common.rails.permissions import session_authorization
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            get_session_authorization_mode,
            set_session_authorization_mode,
        )
        from jiuwenswarm.server.runtime.session import session_metadata

        monkeypatch.setattr(session_metadata, "get_session_metadata", lambda *args, **kwargs: {})
        write_mock = Mock()
        monkeypatch.setattr(session_authorization, "_write_session_authorization_mode_file", write_mock)
        with _ENTERPRISE:
            assert set_session_authorization_mode("sess-m", "full_access") is False
            assert get_session_authorization_mode("sess-m") == "default"
        write_mock.assert_not_called()
        assert not (tmp_path / "sess-m").exists()
        clear_session_authorization_modes("sess-m")

    def test_clear_overlay_revokes_persisted_mode(self, tmp_path):
        """清理指定会话的授权应同步撤销已持久化的授权，而不是等它从磁盘复活。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            resolve_session_authorization_mode,
        )

        mode_file = self._write_mode_file(tmp_path, "sess-c", "full_access")
        with _ENTERPRISE:
            assert resolve_session_authorization_mode("sess-c") == ("full_access", "metadata")
            composed = _compose(_base_config(), "sess-c")
            assert composed["tools"]["bash"] == "ask"
            assert _SESSION_RULE_ID in _rule_ids(composed)
            clear_session_authorization_modes("sess-c")
            assert not mode_file.exists()
            assert resolve_session_authorization_mode("sess-c") == ("default", "unset")
            # 模拟进程重启：内存整体清空后也不得从磁盘恢复出授权
            clear_session_authorization_modes()
            assert resolve_session_authorization_mode("sess-c") == ("default", "unset")
            assert _compose(_base_config(), "sess-c")["tools"]["bash"] == "ask"

    def test_clear_all_keeps_persisted_modes(self, tmp_path):
        """不带 session_id 的整体清理只清内存缓存，不得抹掉持久化授权（否则重启即丢失）。"""
        from jiuwenswarm.agents.harness.common.rails.permissions import session_authorization
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            resolve_session_authorization_mode,
        )

        mode_file = self._write_mode_file(tmp_path, "sess-ca", "full_access")
        with _ENTERPRISE:
            assert resolve_session_authorization_mode("sess-ca") == ("full_access", "metadata")
            clear_session_authorization_modes()
            assert session_authorization._session_authorization_modes == {}
            assert session_authorization._session_authorization_hydrated == {}
            assert mode_file.exists()
            assert resolve_session_authorization_mode("sess-ca") == ("full_access", "metadata")
        clear_session_authorization_modes("sess-ca")

    def test_resolve_detects_revocation_written_by_other_instance(self, tmp_path):
        """多实例：另一实例把授权切回默认后，本进程不得继续沿用陈旧的 full_access。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            get_session_authorization_mode,
            resolve_session_authorization_mode,
        )

        mode_file = self._write_mode_file(tmp_path, "sess-r", "full_access")
        base_config = {"enabled": True, "tools": {"bash": "ask"}}
        with _ENTERPRISE:
            assert get_session_authorization_mode("sess-r") == "full_access"
            composed = _compose(base_config, "sess-r")
            assert composed["tools"]["bash"] == "ask"
            assert _SESSION_RULE_ID in _rule_ids(composed)

            # 模拟另一实例写入 default
            mode_file.write_text(json.dumps({"mode": "default"}), encoding="utf-8")
            _bump_mtime(mode_file)
            assert resolve_session_authorization_mode("sess-r") == ("default", "unset")
            # 判定侧必须同步失效，否则用户已撤销的授权仍在放行
            assert _compose(base_config, "sess-r")["tools"]["bash"] == "ask"
        clear_session_authorization_modes("sess-r")

    def test_resolve_detects_grant_written_by_other_instance(self, tmp_path):
        """多实例：另一实例开启授权后，本进程应随之生效；文件未变化时命中内存缓存。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            resolve_session_authorization_mode,
        )

        with _ENTERPRISE:
            assert resolve_session_authorization_mode("sess-g") == ("default", "unset")
            mode_file = self._write_mode_file(tmp_path, "sess-g", "full_access")
            _bump_mtime(mode_file)
            assert resolve_session_authorization_mode("sess-g") == ("full_access", "metadata")
            with patch(f"{_SA}._load_persisted_session_authorization_mode") as load:
                assert resolve_session_authorization_mode("sess-g") == ("full_access", "memory")
                load.assert_not_called()
            composed = _compose(_base_config(), "sess-g")
            assert composed["tools"]["bash"] == "ask"
            assert _SESSION_RULE_ID in _rule_ids(composed)
        clear_session_authorization_modes("sess-g")

    def test_resolve_detects_file_removed_by_other_instance(self, tmp_path):
        """多实例：持久化文件被其它进程删除时按未授权处理。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            resolve_session_authorization_mode,
        )

        mode_file = self._write_mode_file(tmp_path, "sess-d", "full_access")
        with _ENTERPRISE:
            assert resolve_session_authorization_mode("sess-d") == ("full_access", "metadata")
            mode_file.unlink()
            assert resolve_session_authorization_mode("sess-d") == ("default", "unset")
            assert _compose(_base_config(), "sess-d")["tools"]["bash"] == "ask"
        clear_session_authorization_modes("sess-d")

    def test_resolve_does_not_treat_symlinked_session_dir_as_authorized(self, tmp_path):
        """会话目录若被替换为指向外部的符号链接，不得沿链接读写授权文件。"""
        from jiuwenswarm.agents.harness.common.rails.permissions import session_authorization

        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / _MODE_FILENAME).write_text(json.dumps({"mode": "full_access"}), encoding="utf-8")
        link = tmp_path / "sess-link"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("当前平台 / 权限不支持创建符号链接")
        with _ENTERPRISE:
            assert session_authorization._session_authorization_mode_path("sess-link") is None
            assert session_authorization.resolve_session_authorization_mode("sess-link") == (
                "default",
                "unset",
            )
            assert session_authorization.set_session_authorization_mode("sess-link", "full_access") is False
        assert json.loads((outside / _MODE_FILENAME).read_text(encoding="utf-8")) == {"mode": "full_access"}

    def test_set_fsyncs_mode_file_before_replace(self, tmp_path, monkeypatch):
        """授权文件写入须 flush+fsync 后再 replace，崩溃 / 掉电不留下空文件。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            set_session_authorization_mode,
        )

        fsync_fds: list[int] = []
        real_fsync = os.fsync

        def _record_fsync(fd):
            fsync_fds.append(fd)
            return real_fsync(fd)

        monkeypatch.setattr(os, "fsync", _record_fsync)
        with _ENTERPRISE:
            assert set_session_authorization_mode("sess-fs", "full_access") is True
        assert any(isinstance(fd, int) for fd in fsync_fds), fsync_fds
        mode_file = tmp_path / "sess-fs" / _MODE_FILENAME
        assert json.loads(mode_file.read_text(encoding="utf-8")) == {"mode": "full_access"}
        assert [p.name for p in mode_file.parent.iterdir() if p.name.endswith(".tmp")] == []
        clear_session_authorization_modes("sess-fs")

    def test_concurrent_sets_keep_mode_file_consistent(self, tmp_path):
        """多线程并发 set 同一会话：文件始终是合法 JSON、模式合法、无残留临时文件。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            get_session_authorization_mode,
            set_session_authorization_mode,
        )

        errors: list[BaseException] = []

        def _worker(n: int) -> None:
            try:
                for i in range(10):
                    mode = "full_access" if (n + i) % 2 else "default"
                    assert set_session_authorization_mode("sess-cc", mode) is True
            except BaseException as exc:  # noqa: BLE001 — 收集到主线程断言
                errors.append(exc)

        with _ENTERPRISE:
            threads = [threading.Thread(target=_worker, args=(n,)) for n in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            assert not errors, errors
            mode_file = tmp_path / "sess-cc" / _MODE_FILENAME
            data = json.loads(mode_file.read_text(encoding="utf-8"))
            assert data["mode"] in {"default", "full_access"}
            assert get_session_authorization_mode("sess-cc") in {"default", "full_access"}
            assert [p.name for p in mode_file.parent.iterdir() if p.name.endswith(".tmp")] == []
        clear_session_authorization_modes("sess-cc")

    def test_persist_passes_read_only_metadata_lookup(self, monkeypatch):
        """落盘前的会话存在性校验必须关闭元数据写回，避免只读校验触发推断写盘。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            clear_session_authorization_modes,
            set_session_authorization_mode,
        )
        from jiuwenswarm.server.runtime.session import session_metadata

        calls: list[dict] = []

        def _get(session_id, **kwargs):
            calls.append({"session_id": session_id, **kwargs})
            return {"session_id": session_id}

        monkeypatch.setattr(session_metadata, "get_session_metadata", _get)
        with _ENTERPRISE:
            assert set_session_authorization_mode("sess-ro", "full_access") is True
        assert calls == [
            {
                "session_id": "sess-ro",
                "cache_bust": True,
                "enable_writeback": False,
            }
        ], calls
        clear_session_authorization_modes("sess-ro")

class TestSessionAuthorizationModeHttpRoutes:
    """企业版前端经 HTTP 传输调用 permissions.*，两个 RPC 必须同时登记在本仓 REST
    映射与前端 ROUTES，且 App.tsx 调用的方法名与之一致。"""

    _EXPECTED = {
        "permissions.session.authorization_mode.get": ("GET", "/permissions/session-authorization-mode"),
        "permissions.session.authorization_mode.set": ("POST", "/permissions/session-authorization-mode"),
    }

    def test_get_and_set_are_registered_in_pod_rest_map(self) -> None:
        from jiuwenswarm.extensions.runtime_management_extension.pod_rest_map import (
            REST_ROUTES,
            declared_http_routes,
        )

        for method, expected in self._EXPECTED.items():
            assert REST_ROUTES.get(method) == expected, method
        routes = {method: (verb, path) for method, verb, path in declared_http_routes()}
        for method, expected in self._EXPECTED.items():
            # dispatch.HANDLERS 已登记处理函数 → 路由真正对外注册
            assert routes.get(method) == expected, routes.get(method)
        # 同一 (verb, path) 只归属本方法，不会被其它方法抢占
        owners = [
            method
            for method, verb, path in declared_http_routes()
            if (verb, path) in self._EXPECTED.values()
        ]
        assert sorted(owners) == sorted(self._EXPECTED), owners

    def test_req_methods_are_listed_as_permissions_config_methods(self) -> None:
        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
            get_permissions_config_req_methods,
        )
        from jiuwenswarm.common.schema.message import ReqMethod

        methods = get_permissions_config_req_methods()
        get_method = ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_GET
        set_method = ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET
        assert get_method in methods
        assert set_method in methods
        assert get_method.value == "permissions.session.authorization_mode.get"
        assert set_method.value == "permissions.session.authorization_mode.set"

    def test_frontend_routes_match_backend_rest_map(self) -> None:
        """前端 ROUTES 表与本仓 REST 映射必须逐项一致（http transport 链路）。

        企业版 web 的传输就是 HTTP：前端 ``assembleWebRest`` 对未注册方法直接本地抛
        ``METHOD_NOT_FOUND``，请求根本不发；任一端漏注册都会让功能整体静默失效。
        这里解析 ``webHttpClient.ts`` 的 ROUTES 文本，与本仓映射做跨端比对。
        """
        ts_src = (_FRONTEND_DIR / "src" / "services" / "webHttpClient.ts").read_text(encoding="utf-8")
        pattern = re.compile(
            r"'(?P<method>[\w.]+)':\s*\{\s*verb:\s*'(?P<verb>[A-Z]+)',\s*"
            r"path:\s*'(?P<path>[^']+)'"
        )
        fe_routes = {
            m.group("method"): (m.group("verb"), m.group("path")) for m in pattern.finditer(ts_src)
        }
        # 解析自检：既有方法必须能被正则识别，避免正则失效导致空集合误通过
        assert fe_routes.get("session.list") == ("GET", "/sessions"), fe_routes.get("session.list")
        for method, expected in self._EXPECTED.items():
            assert fe_routes.get(method) == expected, fe_routes.get(method)
        # App.tsx 实际调用的方法名必须都已在 ROUTES 注册，且 get / set 都被用到
        app_tsx = (_FRONTEND_DIR / "src" / "App.tsx").read_text(encoding="utf-8")
        called = set(re.findall(r"'(permissions\.session\.authorization_mode\.[a-z]+)'", app_tsx))
        assert called == set(self._EXPECTED), called

    def test_backend_rest_map_covers_frontend_route_table(self) -> None:
        """反向比对：前端 ROUTES 中每个 permissions.* 方法在本仓映射中都有同形状路由。"""
        from jiuwenswarm.extensions.runtime_management_extension.pod_rest_map import REST_ROUTES

        ts_src = (_FRONTEND_DIR / "src" / "services" / "webHttpClient.ts").read_text(encoding="utf-8")
        pattern = re.compile(
            r"'(?P<method>permissions\.[\w.]+)':\s*\{\s*verb:\s*'(?P<verb>[A-Z]+)',\s*"
            r"path:\s*'(?P<path>[^']+)'"
        )
        fe_routes = {
            m.group("method"): (m.group("verb"), m.group("path")) for m in pattern.finditer(ts_src)
        }
        assert self._EXPECTED.items() <= fe_routes.items()
        for method, route in fe_routes.items():
            assert REST_ROUTES.get(method) == route, (method, route, REST_ROUTES.get(method))


class TestSessionAuthorizationModeRpc:
    """会话授权模式 RPC：会话归属校验与读写语义。"""

    @staticmethod
    def _request(
        req_method,
        *,
        user_id: str | None,
        mode: str | None = None,
        group_id: str | None = None,
        bot_id: str | None = None,
        session_id: str = "sess-1",
        include_session_param: bool = True,
        envelope_session_id: str | None = None,
    ):
        """按 Gateway → Agent 的真实链路构造请求（E2A 信封 → AgentRequest）。

        与 Gateway 转发链路一致：身份三元组经 ``apply_routing_metadata`` 写成
        ``user_id`` 顶层 + ``routing`` 中的 ``group_id`` / ``bot_id``，再由
        ``e2a_to_agent_request`` 读回。
        """
        from jiuwenswarm.common.e2a.agent_compat import e2a_to_agent_request
        from jiuwenswarm.common.e2a.request_wire import e2a_from_agent_fields
        from jiuwenswarm.common.request_identity import apply_routing_metadata

        params: dict = {} if not include_session_param else {"session_id": session_id}
        if mode is not None:
            params["mode"] = mode
        identity: dict[str, str] = {}
        if user_id:
            identity["user_id"] = user_id
        if group_id:
            identity["group_id"] = group_id
        if bot_id:
            identity["bot_id"] = bot_id
        return e2a_to_agent_request(
            e2a_from_agent_fields(
                request_id="req-1",
                # 默认信封与 params 携带同一 session_id；显式传 "" 可模拟信封缺失、仅 params 携带的链路
                session_id=session_id if envelope_session_id is None else envelope_session_id,
                req_method=req_method,
                params=params,
                metadata=apply_routing_metadata({}, identity) if identity else None,
                user_id=user_id,
            )
        )

    def test_group_or_bot_mismatch_is_forbidden(self, tmp_path):
        """同一 user 但 group/bot 与会话归属不一致时拒绝，且不得改动会话模式。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
            dispatch_permissions_config_request,
        )
        from jiuwenswarm.common.schema.message import ReqMethod

        owner_meta = {
            "session_id": "sess-1",
            "user_id": "owner",
            "channel_metadata": {"routing": {"group_id": "g1", "bot_id": "b1"}},
        }
        with _ENTERPRISE, patch(f"{_CONFIG_RPC}.is_enterprise", return_value=True), patch(
            _SESSION_METADATA, return_value=owner_meta
        ):
            for group_id, bot_id in (("g2", "b1"), ("g1", "b2")):
                for method in (
                    ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET,
                    ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_GET,
                ):
                    request = self._request(
                        method,
                        user_id="owner",
                        mode="full_access" if method is ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET else None,
                        group_id=group_id,
                        bot_id=bot_id,
                    )
                    # 真实链路下 group/bot 位于 metadata.routing
                    assert request.metadata["routing"] == {"group_id": group_id, "bot_id": bot_id}
                    resp = dispatch_permissions_config_request(request)
                    assert resp.ok is False
                    assert resp.payload["code"] == "FORBIDDEN"
                    assert not (tmp_path / "sess-1").exists()
            from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
                get_session_authorization_mode,
            )

            assert get_session_authorization_mode("sess-1") == "default"

    def test_owner_with_matching_group_and_bot_sets_mode(self, tmp_path):
        """user/group/bot 三元组全部匹配会话归属时允许设置与读取。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
            dispatch_permissions_config_request,
        )
        from jiuwenswarm.common.schema.message import ReqMethod

        owner_meta = {
            "session_id": "sess-1",
            "user_id": "owner",
            "channel_metadata": {"routing": {"group_id": "g1", "bot_id": "b1"}},
        }
        with _ENTERPRISE, patch(f"{_CONFIG_RPC}.is_enterprise", return_value=True), patch(
            _SESSION_METADATA, return_value=owner_meta
        ):
            resp = dispatch_permissions_config_request(
                self._request(
                    ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET,
                    user_id="owner",
                    mode="full_access",
                    group_id="g1",
                    bot_id="b1",
                )
            )
            assert resp.ok is True
            assert resp.payload == {"mode": "full_access", "persisted": True}
            assert json.loads((tmp_path / "sess-1" / _MODE_FILENAME).read_text(encoding="utf-8")) == {
                "mode": "full_access"
            }
            resp = dispatch_permissions_config_request(
                self._request(
                    ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_GET,
                    user_id="owner",
                    group_id="g1",
                    bot_id="b1",
                )
            )
            assert resp.ok is True
            assert resp.payload == {"mode": "full_access", "source": "memory"}

    def test_identity_mismatch_is_forbidden(self, tmp_path):
        """请求身份与会话归属不一致时拒绝，且不得改动会话模式。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
            dispatch_permissions_config_request,
        )
        from jiuwenswarm.common.schema.message import ReqMethod

        # 真实链路下身份位于 metadata 顶层
        set_request = self._request(
            ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET,
            user_id="intruder",
            mode="full_access",
        )
        assert set_request.metadata == {"user_id": "intruder"}
        get_request = self._request(
            ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_GET,
            user_id="intruder",
        )

        with _ENTERPRISE, patch(f"{_CONFIG_RPC}.is_enterprise", return_value=True), patch(
            _SESSION_METADATA, return_value={"session_id": "sess-1", "user_id": "owner"}
        ):
            for request in (set_request, get_request):
                resp = dispatch_permissions_config_request(request)
                assert resp.ok is False
                assert resp.payload["code"] == "FORBIDDEN"
            assert not (tmp_path / "sess-1").exists()

    def test_owner_sets_and_gets_mode(self):
        """会话归属一致（顶层 user_id 形态）时可设置 / 读取 / 切回默认。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
            get_session_authorization_mode,
        )
        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
            dispatch_permissions_config_request,
        )
        from jiuwenswarm.common.schema.message import ReqMethod

        with _ENTERPRISE, patch(f"{_CONFIG_RPC}.is_enterprise", return_value=True), patch(
            _SESSION_METADATA, return_value={"session_id": "sess-1", "user_id": "owner"}
        ):
            resp = dispatch_permissions_config_request(
                self._request(
                    ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET,
                    user_id="owner",
                    mode="full_access",
                )
            )
            assert resp.ok is True
            assert resp.payload == {"mode": "full_access", "persisted": True}
            assert get_session_authorization_mode("sess-1") == "full_access"

            resp = dispatch_permissions_config_request(
                self._request(ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_GET, user_id="owner")
            )
            assert resp.ok is True
            assert resp.payload == {"mode": "full_access", "source": "memory"}

            resp = dispatch_permissions_config_request(
                self._request(
                    ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET,
                    user_id="owner",
                    mode="default",
                )
            )
            assert resp.ok is True
            assert resp.payload == {"mode": "default", "persisted": True}
            assert get_session_authorization_mode("sess-1") == "default"
            # 切回默认后授权文件仍保留 default 占位，但解析结果为 unset
            resp = dispatch_permissions_config_request(
                self._request(ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_GET, user_id="owner")
            )
            assert resp.ok is True
            assert resp.payload == {"mode": "default", "source": "unset"}

    def test_missing_session_id_is_rejected(self):
        """缺少 session_id 时按参数错误处理，且不查询会话元数据。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
            dispatch_permissions_config_request,
        )
        from jiuwenswarm.common.schema.message import ReqMethod

        with _ENTERPRISE, patch(f"{_CONFIG_RPC}.is_enterprise", return_value=True), patch(
            _SESSION_METADATA
        ) as get_meta:
            for method in (
                ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET,
                ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_GET,
            ):
                request = self._request(method, user_id="owner", session_id="", include_session_param=False)
                assert request.session_id in ("", None)
                resp = dispatch_permissions_config_request(request)
                assert resp.ok is False
                assert resp.payload["code"] == "BAD_REQUEST"
                assert "session_id" in resp.payload["error"]
            get_meta.assert_not_called()

    def test_invalid_mode_is_rejected(self, tmp_path):
        """非法 mode 按参数错误处理，且不改动会话模式。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
            dispatch_permissions_config_request,
        )
        from jiuwenswarm.common.schema.message import ReqMethod

        with _ENTERPRISE, patch(f"{_CONFIG_RPC}.is_enterprise", return_value=True), patch(
            _SESSION_METADATA, return_value={"session_id": "sess-1", "user_id": "owner"}
        ):
            for mode in ("unlimited", "", None, "FULL_ACCESS", ["full_access"]):
                resp = dispatch_permissions_config_request(
                    self._request(
                        ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET,
                        user_id="owner",
                        mode=mode,
                    )
                )
                assert resp.ok is False
                assert resp.payload["code"] == "BAD_REQUEST"
            assert not (tmp_path / "sess-1").exists()

    def test_unknown_session_is_not_found(self, tmp_path):
        """会话不存在时返回 NOT_FOUND，且不为其创建目录。

        真实 ``get_session_metadata(..., enable_writeback=False)`` 对缺失
        ``metadata.json`` 返回 ``{}``（不是 ``None``）；mock 必须复现该哨兵，
        否则 ``isinstance(dict)`` 类判定会漏掉 NOT_FOUND。
        """
        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
            dispatch_permissions_config_request,
        )
        from jiuwenswarm.common.schema.message import ReqMethod

        with _ENTERPRISE, patch(f"{_CONFIG_RPC}.is_enterprise", return_value=True), patch(
            _SESSION_METADATA, return_value={}
        ):
            for method in (
                ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET,
                ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_GET,
            ):
                resp = dispatch_permissions_config_request(self._request(method, user_id="owner", mode="full_access"))
                assert resp.ok is False
                assert resp.payload["code"] == "NOT_FOUND"
                assert resp.payload["error"] == "session not found"
        assert not (tmp_path / "sess-1").exists()

    def test_session_mode_unavailable_outside_enterprise(self, tmp_path):
        """非企业版不开放会话授权模式（get / set 均拒绝）。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
            dispatch_permissions_config_request,
        )
        from jiuwenswarm.common.schema.message import ReqMethod

        with patch(f"{_CONFIG_RPC}.is_enterprise", return_value=False), patch(_SESSION_METADATA) as get_meta:
            for method in (
                ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET,
                ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_GET,
            ):
                resp = dispatch_permissions_config_request(
                    self._request(method, user_id="owner", mode="full_access")
                )
                assert resp.ok is False
                assert resp.payload["code"] == "FORBIDDEN"
            # 企业版判定在会话查询之前，非企业版不得触碰会话元数据
            get_meta.assert_not_called()
        assert not (tmp_path / "sess-1").exists()

    def test_persist_failure_reports_internal_error(self, tmp_path, monkeypatch):
        """落盘失败时返回 INTERNAL_ERROR，且内存态已回滚。"""
        from jiuwenswarm.agents.harness.common.rails.permissions import session_authorization
        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
            dispatch_permissions_config_request,
        )
        from jiuwenswarm.common.schema.message import ReqMethod

        def _boom(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(session_authorization, "_write_session_authorization_mode_file", _boom)
        with _ENTERPRISE, patch(f"{_CONFIG_RPC}.is_enterprise", return_value=True), patch(
            _SESSION_METADATA, return_value={"session_id": "sess-1", "user_id": "owner"}
        ):
            resp = dispatch_permissions_config_request(
                self._request(
                    ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET,
                    user_id="owner",
                    mode="full_access",
                )
            )
            assert resp.ok is False
            assert resp.payload["code"] == "INTERNAL_ERROR"
            assert session_authorization.get_session_authorization_mode("sess-1") == "default"
        assert not (tmp_path / "sess-1").exists()

    def test_session_id_in_params_used_when_envelope_lacks_it(self, tmp_path):
        """信封顶层无 session_id 时回退到 params.session_id（与既有 permissions RPC 口径一致）。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
            dispatch_permissions_config_request,
        )
        from jiuwenswarm.common.schema.message import ReqMethod

        request = self._request(
            ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET,
            user_id="owner",
            mode="full_access",
            session_id="sess-2",
            envelope_session_id="",
        )
        assert not request.session_id
        assert request.params["session_id"] == "sess-2"
        with _ENTERPRISE, patch(f"{_CONFIG_RPC}.is_enterprise", return_value=True), patch(
            _SESSION_METADATA, return_value={"session_id": "sess-2", "user_id": "owner"}
        ) as get_meta:
            resp = dispatch_permissions_config_request(request)
            assert resp.ok is True
            # 归属校验一次 + 落盘前只读存在性校验一次，均不得触发元数据写回
            assert [c.args[0] for c in get_meta.call_args_list] == ["sess-2", "sess-2"]
            assert all(c.kwargs.get("enable_writeback") is False for c in get_meta.call_args_list)
            assert get_meta.call_args_list[1].kwargs.get("cache_bust") is True
        assert json.loads((tmp_path / "sess-2" / _MODE_FILENAME).read_text(encoding="utf-8")) == {
            "mode": "full_access"
        }


class TestSessionAuthorizationModeHandler:
    """server 侧 handler：会话授权模式设置后无需 reload，其它写方法仍触发 reload。"""

    @staticmethod
    def _ok_response(request):
        from jiuwenswarm.common.schema.agent import AgentResponse

        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"mode": "full_access", "persisted": True},
            metadata=request.metadata,
        )

    @staticmethod
    def _ctx(request):
        from unittest.mock import AsyncMock

        return SimpleNamespace(
            request=request,
            services=SimpleNamespace(agent_manager=SimpleNamespace(schedule_permissions_reload=Mock())),
            sink=SimpleNamespace(send_response=AsyncMock()),
        )

    @pytest.mark.asyncio
    async def test_set_and_get_do_not_schedule_reload(self, monkeypatch):
        """授权模式只驻留内存，set / get 成功后都不触发 permissions reload。"""
        from jiuwenswarm.agents.harness.common.rails.permissions import permissions_config_rpc
        from jiuwenswarm.common.schema.message import ReqMethod
        from jiuwenswarm.server.handlers.permissions import _METHODS_WITHOUT_RELOAD, handle_permissions_config

        monkeypatch.setattr(permissions_config_rpc, "dispatch_permissions_config_request", self._ok_response)
        for method in _METHODS_WITHOUT_RELOAD:
            request = TestSessionAuthorizationModeRpc._request(method, user_id="owner", mode="full_access")
            ctx = self._ctx(request)
            await handle_permissions_config(ctx)
            assert ctx.sink.send_response.await_count == 1
            resp = ctx.sink.send_response.await_args.args[0]
            assert resp.ok is True
            assert resp.request_id == request.request_id
            ctx.services.agent_manager.schedule_permissions_reload.assert_not_called()

    @pytest.mark.asyncio
    async def test_other_write_methods_still_schedule_reload(self, monkeypatch):
        """改写管理员配置的方法仍需后台 reload（回归：只读集合改名不能扩大豁免范围）。"""
        from jiuwenswarm.agents.harness.common.rails.permissions import permissions_config_rpc
        from jiuwenswarm.common.schema.message import ReqMethod
        from jiuwenswarm.server.handlers import permissions as permissions_handlers

        monkeypatch.setattr(permissions_config_rpc, "dispatch_permissions_config_request", self._ok_response)
        monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: {"permissions": {"enabled": True}})
        for method in (
            ReqMethod.PERMISSIONS_TOOLS_SET,
            ReqMethod.PERMISSIONS_RULES_CREATE,
            ReqMethod.PERMISSIONS_APPROVAL_OVERRIDES_DELETE,
        ):
            assert method not in permissions_handlers._METHODS_WITHOUT_RELOAD
            request = TestSessionAuthorizationModeRpc._request(method, user_id="owner")
            ctx = self._ctx(request)
            await permissions_handlers.handle_permissions_config(ctx)
            ctx.services.agent_manager.schedule_permissions_reload.assert_called_once_with(
                {"permissions": {"enabled": True}}
            )

    @pytest.mark.asyncio
    async def test_failed_set_does_not_schedule_reload(self, monkeypatch):
        """设置失败（例如落盘失败）不触发 reload，并把失败回包原样发给调用方。"""
        from jiuwenswarm.agents.harness.common.rails.permissions import permissions_config_rpc
        from jiuwenswarm.common.schema.agent import AgentResponse
        from jiuwenswarm.common.schema.message import ReqMethod
        from jiuwenswarm.server.handlers import permissions as permissions_handlers

        def _fail(request):
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": "failed to persist session authorization mode", "code": "INTERNAL_ERROR"},
                metadata=request.metadata,
            )

        monkeypatch.setattr(permissions_config_rpc, "dispatch_permissions_config_request", _fail)
        monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: {})
        request = TestSessionAuthorizationModeRpc._request(
            ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET, user_id="owner", mode="full_access"
        )
        ctx = self._ctx(request)
        await permissions_handlers.handle_permissions_config(ctx)
        ctx.services.agent_manager.schedule_permissions_reload.assert_not_called()
        ctx.sink.send_response.assert_awaited_once()
        assert ctx.sink.send_response.await_args.args[0].ok is False

    @pytest.mark.asyncio
    async def test_authorization_management_set_skips_reload(self, monkeypatch):
        """WebSocket 管理入口（AuthorizationManagement）对授权模式同样不触发 reload。"""
        import asyncio
        from unittest.mock import AsyncMock

        from jiuwenswarm.agents.harness.common.rails.permissions import permissions_config_rpc
        from jiuwenswarm.common.schema.message import ReqMethod
        from jiuwenswarm.server.management.authorization import AuthorizationManagement

        monkeypatch.setattr(permissions_config_rpc, "dispatch_permissions_config_request", self._ok_response)
        host = SimpleNamespace(
            _agent_manager=SimpleNamespace(schedule_permissions_reload=Mock()),
            services=SimpleNamespace(encode_response=Mock(return_value="wire"), send=AsyncMock()),
        )
        management = AuthorizationManagement(host)
        request = TestSessionAuthorizationModeRpc._request(
            ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET, user_id="owner", mode="full_access"
        )
        ws = object()
        await management._handle_permissions_config(ws, request, asyncio.Lock())
        host._agent_manager.schedule_permissions_reload.assert_not_called()
        host.services.encode_response.assert_called_once()
        host.services.send.assert_awaited_once_with(ws, "wire")
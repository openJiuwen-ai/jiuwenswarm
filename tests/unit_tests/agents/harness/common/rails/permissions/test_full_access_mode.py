# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Enterprise session authorization mode tests.

企业版会话级「默认权限 / 完全授权」：
1. full_access 会话被视为存在会话级 overlay，切回 default 立即消失；
2. full_access / cron 不改写管理员的 ``tools`` / ``defaults`` / ``rules`` / guards；
   引擎保留真实 ASK，宿主确认回调仅对常规工具基线一次性放行，红线仍确认；
3. 企业版前端走 HTTP 传输，get/set 两个 RPC 必须有 HTTP 映射路由；
4. RPC 校验会话归属：``request.metadata`` 携带的身份（顶层 ``user_id`` + ``routing``）
   必须与会话元数据一致。
"""

from __future__ import annotations

import copy
import json
import os
import threading
from unittest.mock import patch

import pytest

_CONFIG_LOADER = "jiuwenswarm.agents.harness.common.rails.permissions.config_loader"
_CONFIG_RPC = "jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc"
_SESSION_METADATA = (
    "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata"
)

_ENTERPRISE = patch(f"{_CONFIG_LOADER}.is_enterprise", return_value=True)

_PRESERVED_ASK_TOOLS = ("mcp_exec_command", "create_terminal", "acp_chat", "skill_acceleration_exec")


@pytest.fixture(autouse=True)
def _isolate_session_metadata(tmp_path, monkeypatch):
    """授权模式持久化到会话目录下的独立文件；单测把会话目录重定向到 tmp_path，
    并隔离 get_session_metadata，避免真实落盘。"""
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setattr(
        session_metadata,
        "get_session_metadata",
        lambda *args, **kwargs: {"session_id": "test-session"},
    )
    # 每个会话独立子目录，避免不同用例共享同一个授权文件。
    # 若调用方显式传 sessions_root 且该 root 在 tmp_path 下（多租户场景），
    # 必须尊重该 root；否则统一回退到 tmp_path，避免真实落盘。
    def _resolve_subdir(sid, *, sessions_root=None, **_kwargs):
        if sessions_root is not None:
            candidate = type(tmp_path)(sessions_root)
            if candidate == tmp_path or tmp_path in candidate.parents:
                return candidate / sid
        return tmp_path / sid

    monkeypatch.setattr(session_metadata, "resolve_session_subdir", _resolve_subdir)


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


def _bump_mtime(path) -> None:
    """把文件 mtime 显式前移 1 秒，模拟另一实例在稍后时刻写入（避开粗粒度时间戳）。"""
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns + 1_000_000_000, st.st_mtime_ns + 1_000_000_000))


class TestFullAccessMode:
    """Test enterprise full_access mode behavior."""

    def test_full_access_mode_creates_overlay(self):
        """full_access mode should make has_session_permissions_overlay return True."""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            has_session_permissions_overlay,
            set_session_authorization_mode,
        )

        with _ENTERPRISE:
            # Default mode should not create overlay
            assert has_session_permissions_overlay("test-session") is False

            # Full access mode should create overlay
            set_session_authorization_mode("test-session", "full_access")
            assert has_session_permissions_overlay("test-session") is True

            # Clean up
            clear_session_permissions_overlay("test-session")

    def test_full_access_preserves_tool_baselines_for_host_adjudication(self):
        """full_access 保留真实 tools 基线，由宿主确认回调按 ASK 来源豁免。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            merge_session_permissions_overlay,
            set_session_authorization_mode,
        )

        base_config = _base_config()
        original = copy.deepcopy(base_config)

        with _ENTERPRISE:
            # 默认权限：原样返回（深拷贝，不与输入共享引用）
            default_result = merge_session_permissions_overlay(base_config, "test-session")
            assert default_result == original
            assert default_result is not base_config
            assert default_result["tools"] is not base_config["tools"]

            set_session_authorization_mode("test-session", "full_access")
            result = merge_session_permissions_overlay(base_config, "test-session")

            assert result["tools"] == original["tools"]
            # 管理员的 fail-closed 默认值、询问规则与各 guard 配置一律不改写
            assert result["defaults"] == {"*": "ask"}
            # 管理员规则原样保留，仅追加会话级补齐规则
            assert result["rules"][:-1] == original["rules"]
            assert result["rules"][-1]["id"] == "session_relative_recursive_delete"
            assert result["file_guard"] == original["file_guard"]
            assert result["net_guard"] == original["net_guard"]
            # 输入的 base 配置不被修改
            assert base_config == original

            # 切回默认权限立即恢复逐次确认
            set_session_authorization_mode("test-session", "default")
            assert merge_session_permissions_overlay(base_config, "test-session") == original

            clear_session_permissions_overlay("test-session")

    def test_cron_unattended_session_preserves_tool_baselines(self):
        """企业 cron_ 会话保留真实基线，由宿主回调一次性放行或拒绝。

        无人值守下无法应答审批卡：常规工具（如 bash / write_file）的
        ``tools.*`` ASK 由宿主一次性放行；任意命令 / 外部 Agent 工具、
        rules、guards 与未知来源 ASK 由无人值守分支非交互拒绝。
        """
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            get_session_authorization_mode,
            merge_session_permissions_overlay,
        )

        base_config = _base_config()
        original = copy.deepcopy(base_config)

        with _ENTERPRISE:
            result = merge_session_permissions_overlay(base_config, "cron_1730000000_job-1")

            assert result["tools"] == original["tools"]
            assert result["defaults"] == {"*": "ask"}
            # 管理员规则原样保留，仅追加会话级补齐规则
            assert result["rules"][:-1] == original["rules"]
            assert result["rules"][-1]["id"] == "session_relative_recursive_delete"
            assert result["file_guard"] == original["file_guard"]
            assert result["net_guard"] == original["net_guard"]
            assert base_config == original
            # 派生放宽不等于显式授权：cron 会话未登记授权模式，
            # 授权模式 RPC 对它仍按 default 处理。
            assert get_session_authorization_mode("cron_1730000000_job-1") == "default"


    @pytest.mark.parametrize("tool", _PRESERVED_ASK_TOOLS)
    def test_full_access_keeps_arbitrary_command_tools_at_ask(self, tool: str):
        """任意命令 / 外部 Agent 工具保持真实 ask，由宿主红线测试覆盖拦截。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            _FULL_ACCESS_PRESERVE_ASK_TOOLS,
            merge_session_permissions_overlay,
            set_session_authorization_mode,
        )

        assert tool in _FULL_ACCESS_PRESERVE_ASK_TOOLS
        with _ENTERPRISE:
            set_session_authorization_mode("test-session", "full_access")
            result = merge_session_permissions_overlay(
                {"tools": {tool: "ask"}}, "test-session"
            )
            assert result["tools"] == {tool: "ask"}

    def test_full_access_without_tools_leaves_config_untouched(self):
        """tools 缺失时 full_access 不得凭空新增 tools / defaults。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            merge_session_permissions_overlay,
            set_session_authorization_mode,
        )

        with _ENTERPRISE:
            base_config = {"enabled": True, "rules": []}
            set_session_authorization_mode("test-session", "full_access")
            result = merge_session_permissions_overlay(base_config, "test-session")
            # tools / defaults 不凭空新增；仅追加会话级补齐规则（裸相对路径递归删除仍确认）
            assert "tools" not in result
            assert "defaults" not in result
            assert [r["id"] for r in result["rules"]] == ["session_relative_recursive_delete"]
            assert result["rules"][0]["action"] == "ask"
            clear_session_permissions_overlay("test-session")

    def test_full_access_preserves_existing_overlay(self):
        """full_access mode should preserve existing tools overlay (from approvals)."""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            _session_overlays,
            clear_session_permissions_overlay,
            merge_session_permissions_overlay,
            set_session_authorization_mode,
        )

        with _ENTERPRISE:
            base_config = {"enabled": True, "tools": {"bash": "ask", "write_file": "allow"}}

            # Simulate existing overlay from approval
            _session_overlays["test-session"] = {"tools": {"bash": "allow"}}

            set_session_authorization_mode("test-session", "full_access")
            result = merge_session_permissions_overlay(base_config, "test-session")

            # Overlay tools merged, nothing added to defaults
            assert result["tools"] == {"bash": "allow", "write_file": "allow"}
            assert "defaults" not in result

            clear_session_permissions_overlay("test-session")

    def test_switch_back_to_default_removes_overlay(self):
        """Switching back to default should remove full_access overlay."""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            has_session_permissions_overlay,
            merge_session_permissions_overlay,
            set_session_authorization_mode,
        )

        with _ENTERPRISE:
            base_config = {"enabled": True}

            set_session_authorization_mode("test-session", "full_access")
            assert has_session_permissions_overlay("test-session") is True

            set_session_authorization_mode("test-session", "default")
            assert has_session_permissions_overlay("test-session") is False

            result = merge_session_permissions_overlay(base_config, "test-session")
            assert result == {"enabled": True}

            clear_session_permissions_overlay("test-session")

    def test_different_sessions_have_independent_modes(self):
        """Different sessions should have independent authorization modes."""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            has_session_permissions_overlay,
            set_session_authorization_mode,
        )

        with _ENTERPRISE:
            set_session_authorization_mode("session-a", "full_access")
            set_session_authorization_mode("session-b", "default")

            assert has_session_permissions_overlay("session-a") is True
            assert has_session_permissions_overlay("session-b") is False

            clear_session_permissions_overlay("session-a")
            clear_session_permissions_overlay("session-b")

    def test_non_enterprise_rejects_session_mode(self):
        """非企业版或非法 mode 不允许设置会话授权模式。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            set_session_authorization_mode,
        )

        with patch(f"{_CONFIG_LOADER}.is_enterprise", return_value=False):
            with pytest.raises(ValueError):
                set_session_authorization_mode("test-session", "full_access")
        with _ENTERPRISE:
            with pytest.raises(ValueError):
                set_session_authorization_mode("test-session", "unlimited")


class TestSessionAuthorizationModePersistence:
    """授权模式持久化：写入会话目录独立文件、重启后恢复、写入失败回滚，
    且不受 metadata.json 被其它进程整份回写影响。"""

    _MODE_FILENAME = "permissions_authorization.json"

    @classmethod
    def _write_mode_file(cls, tmp_path, session_id: str, mode: str) -> None:
        session_dir = tmp_path / session_id
        session_dir.mkdir(parents=True, exist_ok=True)
        (session_dir / cls._MODE_FILENAME).write_text(
            json.dumps({"mode": mode}), encoding="utf-8"
        )

    def test_set_writes_mode_to_dedicated_session_file(self, tmp_path, monkeypatch):
        """set 必须把模式写入会话目录下的独立文件，而不是 metadata.json。"""
        from unittest.mock import Mock

        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            set_session_authorization_mode,
        )
        from jiuwenswarm.server.runtime.session import session_metadata

        update_mock = Mock()
        monkeypatch.setattr(session_metadata, "update_session_metadata", update_mock)

        with _ENTERPRISE:
            assert set_session_authorization_mode("sess-p", "full_access") is True

        mode_file = tmp_path / "sess-p" / self._MODE_FILENAME
        assert json.loads(mode_file.read_text(encoding="utf-8")) == {"mode": "full_access"}
        update_mock.assert_not_called()
        clear_session_permissions_overlay("sess-p")

    def test_get_hydrates_mode_after_process_restart(self, tmp_path):
        """新进程（内存为空）应从会话目录恢复授权模式，之后命中内存缓存。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            resolve_session_authorization_mode,
        )

        self._write_mode_file(tmp_path, "sess-h", "full_access")
        with _ENTERPRISE:
            assert resolve_session_authorization_mode("sess-h") == ("full_access", "metadata")
            assert resolve_session_authorization_mode("sess-h") == ("full_access", "memory")
        clear_session_permissions_overlay("sess-h")

    def test_mode_survives_metadata_json_rewrite_by_other_process(self, tmp_path):
        """Gateway 整份回写不含该字段的 metadata.json，不得冲掉授权模式。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            resolve_session_authorization_mode,
            set_session_authorization_mode,
        )

        with _ENTERPRISE:
            assert set_session_authorization_mode("sess-x", "full_access") is True
            # 模拟 Gateway 进程用旧缓存整份回写 metadata.json（没有授权字段）。
            (tmp_path / "sess-x" / "metadata.json").write_text("{}", encoding="utf-8")
            # 模拟 AgentServer 重启：内存整体清空后只能靠磁盘恢复。
            # （指定会话的 clear 语义是“撤销授权”，会同步删除授权文件，不能用来模拟重启。）
            clear_session_permissions_overlay()
            assert resolve_session_authorization_mode("sess-x") == ("full_access", "metadata")
        clear_session_permissions_overlay("sess-x")

    def test_get_reports_unset_without_persisted_mode(self, tmp_path):
        """未设置过授权模式时 source 为 unset，且只读查询不创建会话目录。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            resolve_session_authorization_mode,
        )

        with _ENTERPRISE:
            assert resolve_session_authorization_mode("sess-u") == ("default", "unset")
        assert not (tmp_path / "sess-u").exists()
        clear_session_permissions_overlay("sess-u")

    def test_set_rolls_back_memory_when_persist_fails(self, tmp_path, monkeypatch):
        """落盘失败时回滚内存态，避免前端显示与后端执行不一致。"""
        from jiuwenswarm.agents.harness.common.rails.permissions import config_loader
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            get_session_authorization_mode,
            set_session_authorization_mode,
        )

        def _boom(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(config_loader, "_write_session_authorization_mode_file", _boom)
        with _ENTERPRISE:
            assert set_session_authorization_mode("sess-f", "full_access") is False
            assert get_session_authorization_mode("sess-f") == "default"
        clear_session_permissions_overlay("sess-f")

    def test_set_does_not_persist_when_session_missing(self, tmp_path, monkeypatch):
        """会话不存在时不落盘，避免为非法会话创建目录。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            set_session_authorization_mode,
        )
        from jiuwenswarm.server.runtime.session import session_metadata

        monkeypatch.setattr(session_metadata, "get_session_metadata", lambda *args, **kwargs: {})
        with _ENTERPRISE:
            assert set_session_authorization_mode("sess-m", "full_access") is False
        assert not (tmp_path / "sess-m").exists()
        clear_session_permissions_overlay("sess-m")

    def test_clear_overlay_revokes_persisted_mode(self, tmp_path):
        """清理指定会话的 overlay 应同步撤销已持久化的授权，而不是等它从磁盘复活。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            resolve_session_authorization_mode,
        )

        mode_file = tmp_path / "sess-c" / self._MODE_FILENAME
        self._write_mode_file(tmp_path, "sess-c", "full_access")
        with _ENTERPRISE:
            assert resolve_session_authorization_mode("sess-c") == ("full_access", "metadata")
            clear_session_permissions_overlay("sess-c")
            assert not mode_file.exists()
            assert resolve_session_authorization_mode("sess-c") == ("default", "unset")
            # 模拟进程重启：内存整体清空后也不得从磁盘恢复出授权
            clear_session_permissions_overlay()
            assert resolve_session_authorization_mode("sess-c") == ("default", "unset")

    def test_clear_all_keeps_persisted_modes(self, tmp_path):
        """不带 session_id 的整体清理只清内存缓存，不得抹掉持久化授权（否则重启即丢失）。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            resolve_session_authorization_mode,
        )

        mode_file = tmp_path / "sess-ca" / self._MODE_FILENAME
        self._write_mode_file(tmp_path, "sess-ca", "full_access")
        with _ENTERPRISE:
            assert resolve_session_authorization_mode("sess-ca") == ("full_access", "metadata")
            clear_session_permissions_overlay()
            assert mode_file.exists()
            assert resolve_session_authorization_mode("sess-ca") == ("full_access", "metadata")
            clear_session_permissions_overlay("sess-ca")

    def test_resolve_detects_revocation_written_by_other_instance(self, tmp_path):
        """多实例：另一实例把授权切回默认后，本进程不得继续沿用陈旧的 full_access。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            get_session_authorization_mode,
            merge_session_permissions_overlay,
            resolve_session_authorization_mode,
        )

        mode_file = tmp_path / "sess-r" / self._MODE_FILENAME
        base_config = {"enabled": True, "tools": {"bash": "ask"}}
        self._write_mode_file(tmp_path, "sess-r", "full_access")
        with _ENTERPRISE:
            assert get_session_authorization_mode("sess-r") == "full_access"
            assert merge_session_permissions_overlay(base_config, "sess-r")["tools"]["bash"] == "ask"

            # 模拟另一实例写入 default
            mode_file.write_text(json.dumps({"mode": "default"}), encoding="utf-8")
            _bump_mtime(mode_file)
            assert resolve_session_authorization_mode("sess-r") == ("default", "unset")
            # 判定侧必须同步失效，否则用户已撤销的授权仍在放行
            assert merge_session_permissions_overlay(base_config, "sess-r")["tools"]["bash"] == "ask"
            clear_session_permissions_overlay("sess-r")

    def test_resolve_detects_grant_written_by_other_instance(self, tmp_path):
        """多实例：另一实例开启授权后，本进程应随之生效；文件未变化时命中内存缓存。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            resolve_session_authorization_mode,
        )

        mode_file = tmp_path / "sess-g" / self._MODE_FILENAME
        with _ENTERPRISE:
            assert resolve_session_authorization_mode("sess-g") == ("default", "unset")
            self._write_mode_file(tmp_path, "sess-g", "full_access")
            _bump_mtime(mode_file)
            assert resolve_session_authorization_mode("sess-g") == ("full_access", "metadata")
            with patch(f"{_CONFIG_LOADER}._load_persisted_session_authorization_mode") as load:
                assert resolve_session_authorization_mode("sess-g") == ("full_access", "memory")
                load.assert_not_called()
            clear_session_permissions_overlay("sess-g")

    def test_resolve_detects_file_removed_by_other_instance(self, tmp_path):
        """多实例：持久化文件被其它进程删除时按未授权处理。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            resolve_session_authorization_mode,
        )

        mode_file = tmp_path / "sess-d" / self._MODE_FILENAME
        self._write_mode_file(tmp_path, "sess-d", "full_access")
        with _ENTERPRISE:
            assert resolve_session_authorization_mode("sess-d") == ("full_access", "metadata")
            mode_file.unlink()
            assert resolve_session_authorization_mode("sess-d") == ("default", "unset")
            clear_session_permissions_overlay("sess-d")

    def test_set_fsyncs_mode_file_before_replace(self, tmp_path, monkeypatch):
        """授权文件写入须 flush+fsync 后再 replace，崩溃 / 掉电不留下空文件。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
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
        mode_file = tmp_path / "sess-fs" / self._MODE_FILENAME
        assert json.loads(mode_file.read_text(encoding="utf-8")) == {"mode": "full_access"}
        assert [p.name for p in mode_file.parent.iterdir() if p.name.endswith(".tmp")] == []
        clear_session_permissions_overlay("sess-fs")

    def test_concurrent_sets_keep_mode_file_consistent(self, tmp_path):
        """多线程并发 set 同一会话：文件始终是合法 JSON、模式合法、无残留临时文件。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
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
            mode_file = tmp_path / "sess-cc" / self._MODE_FILENAME
            data = json.loads(mode_file.read_text(encoding="utf-8"))
            assert data["mode"] in {"default", "full_access"}
            assert get_session_authorization_mode("sess-cc") in {"default", "full_access"}
            assert [p.name for p in mode_file.parent.iterdir() if p.name.endswith(".tmp")] == []
            clear_session_permissions_overlay("sess-cc")


class TestTenantSessionAuthorizationRoot:
    """授权文件必须随租户会话根隔离，不能回退 workspace_default。"""

    @staticmethod
    def _tenant_roots(tmp_path, monkeypatch):
        import jiuwenswarm.common.utils as utils
        from jiuwenswarm.common.utils import resolve_tenant_sessions_dir

        monkeypatch.setattr(utils, "_workspace_base_dir", None, raising=False)
        monkeypatch.setattr(utils, "get_user_workspace_dir", lambda: tmp_path)
        monkeypatch.setattr(utils, "is_enterprise", lambda: True)
        from jiuwenswarm.server.runtime.session import session_metadata

        monkeypatch.setattr(
            session_metadata,
            "get_agent_sessions_dir",
            lambda: tmp_path / "workspace_default" / "agent" / "sessions",
        )
        return (
            resolve_tenant_sessions_dir("tenant-a"),
            resolve_tenant_sessions_dir("tenant-b"),
        )

    def test_same_session_isolated_by_tenant_root(self, tmp_path, monkeypatch):
        from jiuwenswarm.agents.harness.common.rails.permissions import config_loader
        from jiuwenswarm.server.runtime.session import session_metadata

        root_a, root_b = self._tenant_roots(tmp_path, monkeypatch)
        for root in (root_a, root_b):
            (root / "same-session").mkdir(parents=True)
            (root / "same-session" / "metadata.json").write_text(
                json.dumps({"session_id": "same-session"}), encoding="utf-8"
            )
        monkeypatch.setattr(
            session_metadata,
            "get_agent_sessions_dir",
            lambda: tmp_path / "workspace_default" / "agent" / "sessions",
        )

        with _ENTERPRISE:
            assert config_loader.set_session_authorization_mode(
                "same-session", "full_access", sessions_root=root_a
            )
            assert config_loader.resolve_session_authorization_mode(
                "same-session", sessions_root=root_a
            ) == ("full_access", "memory")
            assert config_loader.resolve_session_authorization_mode(
                "same-session", sessions_root=root_b
            ) == ("default", "unset")
            assert (root_a / "same-session" / "permissions_authorization.json").is_file()
            assert not (root_b / "same-session" / "permissions_authorization.json").exists()

    def test_rpc_reads_and_persists_under_request_tenant(self, tmp_path, monkeypatch):
        import hashlib

        from jiuwenswarm.agents.harness.common.rails.permissions import config_loader
        from jiuwenswarm.common.schema.message import ReqMethod
        from jiuwenswarm.common.utils import resolve_tenant_sessions_dir
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
            _permissions_sessions_dir_for_request,
        )

        root_a, _ = self._tenant_roots(tmp_path, monkeypatch)
        request = TestSessionAuthorizationModeRpc._request(
            ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET,
            user_id="owner",
            group_id="group-a",
            bot_id="bot-a",
            mode="full_access",
        )
        # apply_invoke_ids_to_envelope 已将 workspace_key hash；以请求实际
        # workspace_key 重新解析 root_a，保证断言与 RPC 路径一致。
        root_a = resolve_tenant_sessions_dir(request.workspace_key)
        tenant_root = _permissions_sessions_dir_for_request(request)
        assert tenant_root == root_a
        metadata_dir = root_a / "sess-1"
        metadata_dir.mkdir(parents=True)
        metadata = {
            "session_id": "sess-1",
            "user_id": "owner",
            "routing": {"group_id": "group-a", "bot_id": "bot-a"},
        }
        (metadata_dir / "metadata.json").write_text(
            json.dumps(metadata), encoding="utf-8"
        )

        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
            dispatch_permissions_config_request,
        )

        with _ENTERPRISE, patch(f"{_CONFIG_RPC}.is_enterprise", return_value=True):
            response = dispatch_permissions_config_request(request)
            assert response.ok is True
            assert (metadata_dir / "permissions_authorization.json").is_file()
            assert config_loader.resolve_session_authorization_mode(
                "sess-1", sessions_root=root_a
            ) == ("full_access", "memory")

    def test_tool_scope_restores_tenant_root(self, tmp_path, monkeypatch):
        from jiuwenswarm.agents.harness.common.rails.permissions import config_loader

        root_a, root_b = self._tenant_roots(tmp_path, monkeypatch)
        token_a = config_loader.setup_permissions_session_scope(
            "same-session", sessions_root=root_a
        )
        try:
            token_b = config_loader.setup_permissions_session_scope(
                "same-session", sessions_root=root_b
            )
            try:
                assert config_loader._session_authorization_cache_key("same-session") == (
                    str(root_b), "same-session"
                )
            finally:
                config_loader.reset_permissions_session_scope(token_b)
            assert config_loader._session_authorization_cache_key("same-session") == (
                str(root_a), "same-session"
            )
        finally:
            config_loader.reset_permissions_session_scope(token_a)
            assert config_loader.PERMISSIONS_SESSIONS_ROOT.get() is None


class TestSessionAuthorizationModeHttpRoutes:
    """企业版前端经 HTTP 传输调用 permissions.*，两个 RPC 必须有映射路由。"""

    def test_get_and_set_are_mapped_over_http(self) -> None:
        from jiuwenswarm.gateway.channel_manager.web.http_routes.mapped import (
            mapped_routes_for_edition,
            validate_mapped_routes,
        )

        validate_mapped_routes()
        routes = mapped_routes_for_edition(enterprise=True)

        def _single(rpc_method: str):
            matches = [route for route in routes if route.rpc_method == rpc_method]
            assert len(matches) == 1, matches
            return matches[0]

        get_route = _single("permissions.session.authorization_mode.get")
        assert get_route.http_method == "GET"
        assert get_route.path == "/permissions/session-authorization-mode"
        assert "session_id" in get_route.query_keys

        set_route = _single("permissions.session.authorization_mode.set")
        assert set_route.http_method == "POST"
        assert set_route.path == "/permissions/session-authorization-mode"
        assert set_route.accept_body is True


    def test_frontend_routes_match_gateway_mapping(self) -> None:
        """前端 ROUTES 表与网关 mapped 必须逐项一致（http transport 链路）。

        企业版 web 的传输就是 HTTP：前端 ``assembleWebRest`` 对未注册方法直接本地抛
        ``METHOD_NOT_FOUND``，请求根本不发；任一端漏注册都会让功能整体静默失效。
        这里解析 ``webHttpClient.ts`` 的 ROUTES 文本，与网关 mapped 做跨端比对。
        """
        import re
        from pathlib import Path

        from jiuwenswarm.gateway.channel_manager.web.http_routes.mapped import (
            mapped_routes_for_edition,
        )

        repo_root = Path(__file__).resolve().parents[7]
        ts_src = (
            repo_root
            / "jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts"
        ).read_text(encoding="utf-8")
        pattern = re.compile(
            r"'(?P<method>[\w.]+)':\s*\{\s*verb:\s*'(?P<verb>[A-Z]+)',\s*"
            r"path:\s*'(?P<path>[^']+)'"
        )
        fe_routes = {
            m.group("method"): (m.group("verb"), m.group("path")) for m in pattern.finditer(ts_src)
        }

        expected = {
            "permissions.session.authorization_mode.get": ("GET", "/permissions/session-authorization-mode"),
            "permissions.session.authorization_mode.set": ("POST", "/permissions/session-authorization-mode"),
        }
        for method, (verb, path) in expected.items():
            # 前端注册且动词 / 路径正确
            assert fe_routes.get(method) == (verb, path), fe_routes.get(method)
            # 网关注册了同一方法且映射形状一致
            gw = [r for r in mapped_routes_for_edition(enterprise=True) if r.rpc_method == method]
            assert len(gw) == 1
            assert (gw[0].http_method, gw[0].path) == (verb, path)
        # App.tsx 实际调用的方法名必须都已在 ROUTES 注册
        app_tsx = (
            repo_root / "jiuwenswarm/channels/web/frontend/src/App.tsx"
        ).read_text(encoding="utf-8")
        called = set(re.findall(r"'(permissions\.session\.authorization_mode\.[a-z]+)'", app_tsx))
        assert called == set(expected), called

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
    ):
        """按 Gateway → Agent 的真实链路构造请求（E2A 信封 → AgentRequest）。

        与 Gateway ``_forward_permissions_to_agent`` 一致：身份三元组经
        ``apply_routing_metadata`` 写成 ``user_id`` 顶层 + ``routing`` 中的
        ``group_id`` / ``bot_id``，再由 ``e2a_to_agent_request`` 读回。
        """
        from jiuwenswarm.common.e2a.agent_compat import e2a_to_agent_request
        from jiuwenswarm.common.e2a.gateway_normalize import e2a_from_agent_fields
        from jiuwenswarm.common.request_identity import apply_routing_metadata

        params: dict = {"session_id": "sess-1"}
        if mode is not None:
            params["mode"] = mode
        identity: dict[str, str] = {}
        if user_id:
            identity["user_id"] = user_id
        if group_id:
            identity["group_id"] = group_id
        if bot_id:
            identity["bot_id"] = bot_id
        from tests.unit_tests.gateway.test_invoke_ids import apply_invoke_ids_to_envelope

        return e2a_to_agent_request(
            apply_invoke_ids_to_envelope(
                e2a_from_agent_fields(
                    request_id="req-1",
                    session_id="sess-1",
                    req_method=req_method,
                    params=params,
                    metadata=apply_routing_metadata({}, identity) if identity else None,
                    user_id=user_id,
                )
            )
        )

    def test_group_or_bot_mismatch_is_forbidden(self):
        """同一 user 但 group/bot 与会话归属不一致时拒绝，且不得改动会话模式。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            get_session_authorization_mode,
        )
        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
            dispatch_permissions_config_request,
        )
        from jiuwenswarm.common.schema.message import ReqMethod

        owner_meta = {
            "session_id": "sess-1",
            "user_id": "owner",
            "routing": {"group_id": "g1", "bot_id": "b1"},
        }
        with _ENTERPRISE, patch(f"{_CONFIG_RPC}.is_enterprise", return_value=True), patch(
            _SESSION_METADATA, return_value=owner_meta
        ):
            for group_id, bot_id in (("g2", "b1"), ("g1", "b2")):
                request = self._request(
                    ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET,
                    user_id="owner",
                    mode="full_access",
                    group_id=group_id,
                    bot_id=bot_id,
                )
                # 真实链路下 group/bot 位于 metadata.routing
                assert request.metadata["routing"] == {"group_id": group_id, "bot_id": bot_id}
                resp = dispatch_permissions_config_request(request)
                assert resp.ok is False
                assert resp.payload["code"] == "FORBIDDEN"
                assert get_session_authorization_mode("sess-1") == "default"
        clear_session_permissions_overlay("sess-1")

    def test_owner_with_matching_group_and_bot_sets_mode(self):
        """user/group/bot 三元组全部匹配会话归属时允许设置。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            get_session_authorization_mode,
        )
        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
            dispatch_permissions_config_request,
        )
        from jiuwenswarm.common.schema.message import ReqMethod

        owner_meta = {
            "session_id": "sess-1",
            "user_id": "owner",
            "routing": {"group_id": "g1", "bot_id": "b1"},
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
            assert get_session_authorization_mode("sess-1") == "full_access"
        clear_session_permissions_overlay("sess-1")

    def test_identity_mismatch_is_forbidden(self):
        """请求身份与会话归属不一致时拒绝，且不得改动会话模式。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
            get_session_authorization_mode,
        )
        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
            dispatch_permissions_config_request,
        )
        from jiuwenswarm.common.schema.message import ReqMethod

        request = self._request(
            ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET,
            user_id="intruder",
            mode="full_access",
        )
        # 真实链路下身份位于 metadata 顶层
        assert request.metadata == {"user_id": "intruder"}

        with _ENTERPRISE, patch(f"{_CONFIG_RPC}.is_enterprise", return_value=True), patch(
            _SESSION_METADATA, return_value={"session_id": "sess-1", "user_id": "owner"}
        ):
            resp = dispatch_permissions_config_request(request)
            assert resp.ok is False
            assert resp.payload["code"] == "FORBIDDEN"
            assert get_session_authorization_mode("sess-1") == "default"
        clear_session_permissions_overlay("sess-1")

    def test_owner_sets_and_gets_mode(self):
        """会话归属一致（顶层 user_id 形态）时可设置 / 读取 / 切回默认。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
            clear_session_permissions_overlay,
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
                self._request(
                    ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_GET, user_id="owner"
                )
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
        clear_session_permissions_overlay("sess-1")

    def test_session_mode_unavailable_outside_enterprise(self):
        """非企业版不开放会话授权模式。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
            dispatch_permissions_config_request,
        )
        from jiuwenswarm.common.schema.message import ReqMethod

        with patch(f"{_CONFIG_RPC}.is_enterprise", return_value=False):
            resp = dispatch_permissions_config_request(
                self._request(
                    ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET,
                    user_id="owner",
                    mode="full_access",
                )
            )
        assert resp.ok is False
        assert resp.payload["code"] == "FORBIDDEN"

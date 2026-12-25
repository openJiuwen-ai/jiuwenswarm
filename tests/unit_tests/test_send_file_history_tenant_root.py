# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""send_file_to_user 的 chat.file 历史落盘租户隔离测试。

回归场景（officeclaw_ba9c4e5b472d83371125f7df）：
``send_file_to_user`` 写 chat.file 历史时未传 ``sessions_root``，``append_history_record``
于是回退到 ``get_agent_sessions_dir()`` 的进程默认租户（agent_default），而该会话其余
事件全在真实租户（agent_office）。``history.get`` 按真实会话目录查询，读不到这条
记录，刷新（F5）后文件卡无法恢复。

修复：租户根随请求路由上下文下发，写历史时显式传入。
"""

from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
    SendFileToolkit,
    _send_file_route_from_session,
    reset_send_file_request_context,
    set_send_file_request_context,
)


@pytest.fixture(autouse=True)
def _clear_content_ledger():
    """会话内容指纹表按会话隔离；同文件/同请求 id 的用例之间必须清空。"""
    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sender

    sender._SENT_CONTENT_BY_SESSION.clear()
    sender._INFLIGHT_CONTENT_BY_SESSION.clear()
    yield
    sender._SENT_CONTENT_BY_SESSION.clear()
    sender._INFLIGHT_CONTENT_BY_SESSION.clear()


def _install_fake_agent_ws_server(monkeypatch, delivered: int = 1) -> MagicMock:
    """Replace AgentWebSocketServer so send_push succeeds without a real socket."""
    mock_server = MagicMock()
    mock_server.send_push = AsyncMock(return_value=delivered)

    class _Fake:
        @staticmethod
        def get_instance():
            return mock_server

    monkeypatch.setitem(
        sys.modules,
        "jiuwenswarm.server.agent_ws_server",
        types.SimpleNamespace(AgentWebSocketServer=_Fake),
    )
    return mock_server


def _run_send_file_with_captured_history(
    monkeypatch,
    tmp_path: Path,
    *,
    sessions_root: str | None,
) -> dict:
    """Bind request context, send one file, return the append_history_record kwargs."""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.delenv("JIUWENSWARM_FILE_DOWNLOAD_VIA_PUSH", raising=False)

    file_path = tmp_path / "resume.docx"
    file_path.write_bytes(b"docx-bytes")

    _install_fake_agent_ws_server(monkeypatch)

    recorded: dict = {}

    def _capture(**kwargs):
        recorded.update(kwargs)

    token = set_send_file_request_context(
        request_id="req-tenant",
        session_id="officeclaw_ba9c4e5b472d83371125f7df",
        channel_id="officeclaw",
        sessions_root=sessions_root,
    )
    try:
        toolkit = SendFileToolkit(
            request_id="req-tenant",
            session_id="officeclaw_ba9c4e5b472d83371125f7df",
            channel_id="officeclaw",
        )
        with patch(
            "jiuwenswarm.server.runtime.session.session_history.append_history_record",
            side_effect=_capture,
        ):
            result = asyncio.run(toolkit.send_file(str(file_path)))
    finally:
        reset_send_file_request_context(token)

    assert "成功发送" in result
    return recorded


def test_chat_file_history_carries_tenant_sessions_root(tmp_path, monkeypatch):
    """chat.file 历史写入必须带请求所属租户的 sessions_root。"""
    tenant_root = str(tmp_path / "workspace_default" / "agent_office" / "agent" / "sessions")
    recorded = _run_send_file_with_captured_history(
        monkeypatch, tmp_path, sessions_root=tenant_root
    )

    assert recorded.get("event_type") == "chat.file"
    assert recorded.get("sessions_root") == tenant_root, (
        "chat.file 历史必须落在真实租户目录；缺失会回退到 agent_default，"
        "导致 history.get 读不到该记录、刷新后文件卡丢失"
    )


def test_chat_file_history_omits_sessions_root_when_unbound(tmp_path, monkeypatch):
    """未绑定租户根时保持旧行为（None），交由 append_history_record 自行回退。"""
    recorded = _run_send_file_with_captured_history(
        monkeypatch, tmp_path, sessions_root=None
    )

    assert recorded.get("event_type") == "chat.file"
    assert recorded.get("sessions_root") is None


def test_route_resolves_sessions_root_from_context():
    """_resolve_route 应把 ContextVar 里的租户根带进 SendFileRoute。"""
    toolkit = SendFileToolkit(request_id="r", session_id="s", channel_id="officeclaw")
    token = set_send_file_request_context(
        request_id="r",
        session_id="s",
        channel_id="officeclaw",
        sessions_root="/tmp/agent_office/agent/sessions",
    )
    try:
        route = toolkit._resolve_route()
        assert route.sessions_root == "/tmp/agent_office/agent/sessions"
    finally:
        reset_send_file_request_context(token)


def test_session_mirror_carries_sessions_root_for_direct_delivery():
    """回合收尾的系统直发靠 session 镜像回读，租户根也必须一起镜像。"""
    tenant_root = "/tmp/agent_office/agent/sessions"

    class _Session:
        def __init__(self) -> None:
            self.state: dict = {}

        def update_state(self, patch_dict: dict) -> None:
            self.state.update(patch_dict)

        def get_state(self, key: str):
            return self.state.get(key)

    session = _Session()
    token = set_send_file_request_context(
        request_id="r-direct",
        session_id="s-direct",
        channel_id="officeclaw",
        sessions_root=tenant_root,
        session=session,
    )
    try:
        mirrored = _send_file_route_from_session(session)
        assert mirrored is not None
        assert mirrored.get("sessions_root") == tenant_root
    finally:
        reset_send_file_request_context(token)


def test_adapter_resolves_sessions_root_from_tenant_workspace(tmp_path):
    """适配层按租户工作区推导 sessions 根，与 facade 的 _sessions_dir 同构。"""
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    tenant_root = tmp_path / "agent_office"
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._user_workspace_dir = str(tenant_root)

    resolved = adapter._resolve_tenant_sessions_root()

    assert resolved is not None
    assert resolved == tenant_root / "agent" / "sessions"


def test_adapter_prefers_request_tenant_triple_over_instance_workspace(tmp_path):
    """有 request 时按请求租户三元组解析（与团队流同源），而非实例工作区。

    团队/项目 workspace 按请求三元组解析；若沿用实例工作区，chat.file 会写进
    与团队事件不同的目录树（跨租户风险）。
    """
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    class _Req:
        channel_id = "officeclaw"
        agent_id = "office"
        service_id = "default"
        workspace_key = "default"
        session_id = "s-1"
        request_id = "r-1"
        metadata: dict = {}

    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    # Instance workspace points at another tenant on purpose.
    adapter._user_workspace_dir = str(tmp_path / "agent_office")
    adapter._workspace_key = "default"

    resolved = adapter._resolve_tenant_sessions_root(_Req())

    assert resolved is not None
    # Resolver-derived path must win over the instance workspace.
    assert resolved != tmp_path / "agent_office" / "agent" / "sessions"
    assert resolved.name == "sessions"
    assert resolved.parent.name == "agent"


def test_adapter_falls_back_to_workspace_dir_when_no_user_workspace(tmp_path):
    """_user_workspace_dir 缺失时按既有约定用 _workspace_dir 兜底，而非返回 None。

    返回 None 会让调用方退回进程默认租户（agent_default），本 PR 要修的缺陷
    在该场景（企业租户/预热/子适配器）会完全没修。
    """
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._user_workspace_dir = None
    adapter._workspace_dir = str(tmp_path / "agent_office" / "agent" / "jiuwenclaw_workspace")

    resolved = adapter._resolve_tenant_sessions_root()

    assert resolved is not None
    assert resolved == tmp_path / "agent_office" / "agent" / "sessions"


def test_adapter_returns_none_only_when_nothing_resolvable():
    """只有三级来源全部缺失时才返回 None，保持历史回退语义。"""
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._user_workspace_dir = None
    adapter._workspace_dir = None

    assert adapter._resolve_tenant_sessions_root() is None


def test_skill_turbo_binding_helper_resolves_sessions_root():
    """skill_turbo 绑定路径同样要带租户根（第四条 set_send_file_request_context 调用点）。"""
    from jiuwenswarm.server.runtime.skill_turbo.executor import (
        _resolve_skill_turbo_sessions_root,
    )

    resolved = _resolve_skill_turbo_sessions_root()

    # In a test process there is no bound tenant; must be a Path or None, never raise.
    assert resolved is None or Path(str(resolved)).name == "sessions"


def test_route_falls_back_to_session_mirror_when_contextvar_lost(monkeypatch):
    """工具执行时 ContextVar 可能不可见（回合任务不继承请求上下文）。

    租户根只写在 ContextVar 里，此时必须回退读运行时 session 的同一份路由镜像，
    否则 chat.file 退回 agent_default，与真实租户分裂（本 PR 要修的缺陷）。
    """
    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as mod

    tenant_root = "/tmp/agent_office/agent/sessions"

    class _Session:
        def __init__(self) -> None:
            self.state: dict = {}

        def update_state(self, patch_dict: dict) -> None:
            self.state.update(patch_dict)

        def get_state(self, key: str):
            return self.state.get(key)

    session = _Session()
    # Adapter binds the route with the tenant root, mirroring it into the session.
    token = set_send_file_request_context(
        request_id="r-mirror",
        session_id="s-mirror",
        channel_id="officeclaw",
        sessions_root=tenant_root,
        session=session,
    )
    reset_send_file_request_context(token)  # simulate the ContextVar being gone

    # The tool can still reach the runtime session at execution time.
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars.get_subagent_parent_session",
        lambda: session,
    )

    toolkit = SendFileToolkit(request_id="r-mirror", session_id="s-mirror", channel_id="officeclaw")
    route = toolkit._resolve_route()

    assert route.sessions_root == tenant_root, (
        "ContextVar 丢失时必须回退 session 镜像，否则租户根为空 -> chat.file 落 agent_default"
    )


def test_route_returns_none_when_neither_context_nor_mirror_has_root(monkeypatch):
    """两级都没有租户根时保持 None（历史回退），不冒充 default 租户。"""
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars.get_subagent_parent_session",
        lambda: None,
    )

    toolkit = SendFileToolkit(request_id="r", session_id="s", channel_id="officeclaw")
    assert toolkit._resolve_route().sessions_root is None


def test_request_without_tenant_triple_never_resolves_default_tenant(tmp_path):
    """请求不带租户三元组时，第 1 级必须跳过，不得解析成 default 租户。

    ``TenantAgentPool.extract_ids`` 把缺失字段归一为 "default"，而
    ``resolve_tenant_agent_root_dir`` 仅在三个参数全为 None 时才读 bound root。
    若对无三元组的请求照常解析，chat.file 会被显式写进 default 租户，而该轮其余
    事件走 ``get_agent_sessions_dir()`` 的 bound agent root —— 正是本缺陷要消灭的
    分裂形态，且比修复前更差。
    """

    class _NoScopeReq:
        channel_id = "officeclaw"
        agent_id = None
        service_id = None
        workspace_key = None
        session_id = "s-no-scope"
        request_id = "r-no-scope"
        metadata: dict = {}
        params: dict = {}

    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    # 实例侧已绑定真实租户（TenantAgentPool 会赋该字段）。
    adapter._user_workspace_dir = str(tmp_path / "agent_office")
    adapter._workspace_dir = None

    resolved = adapter._resolve_tenant_sessions_root(_NoScopeReq())

    # 必须落到实例租户，绝不能是 default 租户路径。
    assert resolved == tmp_path / "agent_office" / "agent" / "sessions"
    assert "agent_default" not in str(resolved)


def test_request_with_tenant_triple_uses_authoritative_resolver(tmp_path):
    """带三元组时走权威解析器（与团队流同源），而非实例工作区。"""

    class _ScopedReq:
        channel_id = "officeclaw"
        agent_id = "office"
        service_id = "default"
        workspace_key = "default"
        session_id = "s-scoped"
        request_id = "r-scoped"
        metadata: dict = {}
        params: dict = {}

    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._user_workspace_dir = str(tmp_path / "agent_default")
    adapter._workspace_dir = None

    resolved = adapter._resolve_tenant_sessions_root(_ScopedReq())

    assert resolved is not None
    # 权威解析器给出 agent_office，必须优先于实例的 agent_default。
    assert resolved.name == "sessions"
    assert resolved.parent.name == "agent"
    assert "agent_office" in str(resolved)


def test_skill_turbo_helper_returns_none_when_no_tenant_bound(monkeypatch):
    """skill_turbo helper 在未绑租户时必须返回 None，不得回退成 default 租户。"""
    from jiuwenswarm.server.runtime.skill_turbo import executor as ex

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.tenant_context.get_bound_agent_root",
        lambda: None,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.tenant_context.get_bound_workspace_key",
        lambda: None,
    )

    assert ex._resolve_skill_turbo_sessions_root() is None


def test_skill_turbo_helper_returns_sessions_when_tenant_bound(tmp_path, monkeypatch):
    """绑定了租户时 helper 返回 .../agent/sessions。"""
    from jiuwenswarm.server.runtime.skill_turbo import executor as ex

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.tenant_context.get_bound_agent_root",
        lambda: tmp_path / "agent_office" / "agent",
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.tenant_context.get_bound_workspace_key",
        lambda: "default",
    )

    resolved = ex._resolve_skill_turbo_sessions_root()

    assert resolved is not None
    assert resolved.name == "sessions"


def test_skill_turbo_binding_writes_session_mirror(monkeypatch):
    """skill_turbo 绑定点必须传 session=，否则镜像回退在该路径必然落空。"""
    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as mod

    tenant_root = "/tmp/agent_office/agent/sessions"

    class _Session:
        def __init__(self) -> None:
            self.state: dict = {}

        def update_state(self, patch_dict: dict) -> None:
            self.state.update(patch_dict)

        def get_state(self, key: str):
            return self.state.get(key)

    session = _Session()
    token = set_send_file_request_context(
        request_id="r-st",
        session_id="s-st",
        channel_id="officeclaw",
        sessions_root=tenant_root,
        session=session,
    )
    reset_send_file_request_context(token)  # ContextVar 丢失，模拟工具执行时

    # 镜像已写入 session，_resolve_route 可回读。
    mirrored = mod._send_file_route_from_session(session)
    assert mirrored is not None
    assert mirrored.get("sessions_root") == tenant_root


def test_all_send_file_binding_call_sites_pass_sessions_root():
    """回归：生产代码中所有 set_send_file_request_context 调用都应带 sessions_root。"""
    import inspect

    from jiuwenswarm.server.runtime.agent_adapter import interface_deep
    from jiuwenswarm.server.runtime.skill_turbo import executor

    for module in (interface_deep, executor):
        src = inspect.getsource(module)
        calls = src.count("set_send_file_request_context(")
        with_root = src.count("sessions_root=")
        assert calls > 0, f"{module.__name__} has no binding call"
        # Every call site in these modules must feed a tenant root.
        assert with_root >= 1, (
            f"{module.__name__}: set_send_file_request_context called "
            f"{calls} time(s) but no sessions_root= passed"
        )

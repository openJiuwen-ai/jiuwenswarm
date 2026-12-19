# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Enterprise connector plaza RPCs must use the JiuWenSwarm facade."""

from __future__ import annotations

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime.service import is_stateless_method_request
from jiuwenswarm.server.runtime.mcp.ops_dispatch import MCP_PLAZA_METHODS
from jiuwenswarm.server.worker.execution_requests import ExecutionRequests


def _request(method: ReqMethod) -> AgentRequest:
    return AgentRequest(
        request_id="req-mcp-facade",
        channel_id="web",
        session_id="shared_user_user1",
        req_method=method,
        params={"filter": "plaza"},
    )


@pytest.mark.parametrize("method", sorted(MCP_PLAZA_METHODS, key=lambda item: item.value))
def test_mcp_plaza_methods_skip_chat_turn_setup(method: ReqMethod) -> None:
    assert is_stateless_method_request(_request(method)) is True


def test_chat_send_still_prepares_session_runtime() -> None:
    assert is_stateless_method_request(_request(ReqMethod.CHAT_SEND)) is False


def test_enterprise_mcp_plaza_uses_facade(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    assert ExecutionRequests._enterprise_mcp_plaza_uses_facade(
        _request(ReqMethod.MCP_LIST)
    )
    assert ExecutionRequests._enterprise_mcp_plaza_uses_facade(
        _request(ReqMethod.MCP_SHOW)
    )
    assert ExecutionRequests._enterprise_mcp_plaza_uses_facade(
        _request(ReqMethod.MCP_INSTALL)
    )
    assert not ExecutionRequests._enterprise_mcp_plaza_uses_facade(
        _request(ReqMethod.COMMAND_MCP)
    )
    assert not ExecutionRequests._enterprise_mcp_plaza_uses_facade(
        _request(ReqMethod.MCP_OAUTH_START)
    )


def test_personal_mcp_plaza_keeps_local_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    assert not ExecutionRequests._enterprise_mcp_plaza_uses_facade(
        _request(ReqMethod.MCP_LIST)
    )

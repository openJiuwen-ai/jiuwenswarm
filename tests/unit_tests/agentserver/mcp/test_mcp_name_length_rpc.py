# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests: ``mcp.show`` / ``mcp.delete_custom`` reject over-long names up front.

An over-long name used to travel unchecked into ``Path(root) / name`` followed
by ``is_dir()``. Where the OS raises ``ENAMETOOLONG`` the client received
``MCP_INTERNAL`` carrying the internal workspace path. ``mcp.register_custom``
already answered such names with ``MCP_BAD_REQUEST``; the lookup and delete
entry points now do the same, using the same byte limit.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.management.mcp import McpManagement
from jiuwenswarm.server.runtime.mcp import registry

MAX_BYTES = registry._CUSTOM_MCP_NAME_MAX_BYTES
TOO_LONG = "regbound01" + "x" * 1000


def _host() -> SimpleNamespace:
    sent: list = []

    async def _send(_ws, wire) -> None:
        sent.append(wire)

    host = SimpleNamespace(
        services=SimpleNamespace(
            encode_response=lambda resp, response_id=None: resp,
            send=_send,
        ),
        _agent_manager=SimpleNamespace(
            clear_mcp_credentials=MagicMock(),
            apply_mcp_change=AsyncMock(),
            refresh_skill_rails=AsyncMock(),
        ),
        _mask_sensitive_fields=lambda item: item,
    )
    host.sent = sent
    return host


def _request(method: ReqMethod, params: dict) -> AgentRequest:
    return AgentRequest(
        request_id="mcp-name-length-test",
        session_id="test-session",
        channel_id="web",
        req_method=method,
        params=params,
    )


def _call(handler_name: str, host: SimpleNamespace, request: AgentRequest):
    mgmt = McpManagement(host)
    mgmt._enterprise_connector_manager = lambda: None
    asyncio.run(getattr(mgmt, handler_name)(object(), request, asyncio.Lock()))
    assert len(host.sent) == 1
    return host.sent[0]


@pytest.mark.parametrize(
    ("name", "label"),
    [
        (TOO_LONG, "ascii"),
        ("连" * 100, "multibyte"),  # 100 characters, 300 bytes
        ("a" * (MAX_BYTES + 1), "one-byte-over"),
    ],
)
def test_show_rejects_over_long_name_before_any_lookup(name: str, label: str) -> None:
    host = _host()
    with patch(
        "jiuwenswarm.server.runtime.mcp.marketplace.show_mcp_with_hub",
        new=AsyncMock(),
    ) as lookup:
        resp = _call("_handle_mcp_show", host, _request(ReqMethod.MCP_SHOW, {"name": name}))

    assert resp.ok is False, label
    assert resp.payload["code"] == "MCP_BAD_REQUEST"
    assert resp.payload["type"] == "bad_request"
    assert f"at most {MAX_BYTES} bytes" in resp.payload["error"]
    assert "mcp_builtins" not in resp.payload["error"]
    lookup.assert_not_awaited()


def test_show_also_checks_the_id_parameter() -> None:
    host = _host()
    with patch(
        "jiuwenswarm.server.runtime.mcp.marketplace.show_mcp_with_hub",
        new=AsyncMock(),
    ) as lookup:
        resp = _call("_handle_mcp_show", host, _request(ReqMethod.MCP_SHOW, {"id": TOO_LONG}))

    assert resp.payload["code"] == "MCP_BAD_REQUEST"
    lookup.assert_not_awaited()


@pytest.mark.parametrize("name", [TOO_LONG, "连" * 100])
def test_delete_custom_rejects_over_long_name_before_touching_state(name: str) -> None:
    host = _host()
    with patch.object(registry, "delete_custom_mcp") as delete:
        resp = _call(
            "_handle_mcp_delete_custom",
            host,
            _request(ReqMethod.MCP_DELETE_CUSTOM, {"name": name}),
        )

    assert resp.ok is False
    assert resp.payload["code"] == "MCP_BAD_REQUEST"
    assert f"at most {MAX_BYTES} bytes" in resp.payload["error"]
    delete.assert_not_called()
    host._agent_manager.clear_mcp_credentials.assert_not_called()


def test_show_still_looks_up_a_name_at_the_limit() -> None:
    host = _host()
    name = "a" * MAX_BYTES
    with patch(
        "jiuwenswarm.server.runtime.mcp.marketplace.show_mcp_with_hub",
        new=AsyncMock(return_value=None),
    ) as lookup:
        resp = _call("_handle_mcp_show", host, _request(ReqMethod.MCP_SHOW, {"name": name}))

    lookup.assert_awaited_once()
    assert resp.payload["code"] == "MCP_NOT_FOUND"


def test_delete_custom_still_deletes_a_name_at_the_limit() -> None:
    host = _host()
    name = "a" * MAX_BYTES
    with patch.object(registry, "delete_custom_mcp", return_value={"was_connected": False}) as delete:
        resp = _call(
            "_handle_mcp_delete_custom",
            host,
            _request(ReqMethod.MCP_DELETE_CUSTOM, {"name": name}),
        )

    delete.assert_called_once_with(name)
    assert resp.ok is True
    assert resp.payload["type"] == "deleted"


def test_length_check_does_not_apply_the_custom_name_character_rules() -> None:
    # Lookup ids (hub assets, legacy records) may contain characters that a new
    # custom registration is not allowed to use; only the length is enforced.
    for name in ("hub:asset/with-slash", "legacy name with spaces", "自定义连接器"):
        assert registry.ensure_mcp_name_length(name) == name.strip()
    with pytest.raises(ValueError, match="invalid path characters"):
        registry._validate_custom_name("hub:asset/with-slash")


def test_length_check_reuses_the_register_custom_limit_and_message() -> None:
    with pytest.raises(ValueError, match=f"at most {MAX_BYTES} bytes"):
        registry.ensure_mcp_name_length("a" * (MAX_BYTES + 1))
    with pytest.raises(ValueError, match=f"at most {MAX_BYTES} bytes"):
        registry._validate_custom_name("a" * (MAX_BYTES + 1))
    assert registry.ensure_mcp_name_length("a" * MAX_BYTES) == "a" * MAX_BYTES


def test_lone_surrogate_is_a_bad_request_not_an_internal_error() -> None:
    with pytest.raises(ValueError, match="valid UTF-8"):
        registry.ensure_mcp_name_length("bad\ud800name")

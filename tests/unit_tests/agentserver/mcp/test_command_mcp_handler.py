# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for mcp.* handlers in AgentWebSocketServer.

Mirrors the harness.* web-channel pattern: one ReqMethod per action
(CONNECTOR_LIST / CONNECTOR_SHOW), each with its own handler
(_handle_mcp_list / _handle_mcp_show). No ``params.action``
dispatch 鈥?the method name IS the action.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod


def _make_request(
    session_id: str = "sess-1",
    channel_id: str = "web",
    request_id: str = "req-1",
    req_method: ReqMethod = ReqMethod.MCP_LIST,
    params: dict[str, Any] | None = None,
) -> AgentRequest:
    return AgentRequest(
        request_id=request_id,
        session_id=session_id,
        channel_id=channel_id,
        req_method=req_method,
        params=params or {},
    )


async def _call(server, handler_name, ws, request, send_lock=None):
    """调用统一 mcp 入口。``handler_name`` 保留仅为旧用例调用签名兼容。"""
    from contextlib import nullcontext

    from jiuwenswarm.server.context import build_ws_request_context
    from jiuwenswarm.server.handlers.mcp_hub import handle_mcp_request

    del handler_name
    ctx = build_ws_request_context(server, ws, request, send_lock or asyncio.Lock())
    mask = server.__dict__.get("_mask_sensitive_fields")
    patcher = (
        patch(
            "jiuwenswarm.server.runtime.mcp.connection_ops._mask_sensitive_fields",
            mask,
        )
        if mask is not None
        else nullcontext()
    )
    with patcher:
        await handle_mcp_request(ctx)


class _FakeWS:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, data: str) -> None:
        self.sent.append(data)


def _extract_payload(wire: dict[str, Any]) -> dict[str, Any]:
    """Extract AgentResponse payload from E2A/legacy wire.

    Verified wire shape: E2A complete places AgentResponse.payload at
    ``wire["body"]["result"]``; E2A error path nests it under
    ``wire["body"]["details"]`` + ``wire["provenance.details"]``.
    """
    body = wire.get("body")
    if isinstance(body, dict):
        result = body.get("result")
        if isinstance(result, dict) and "type" in result:
            return result
        details = body.get("details")
        if isinstance(details, dict) and "type" in details:
            return details
    for key in ("response", "metadata", "payload"):
        node = wire.get(key)
        if isinstance(node, dict):
            if "payload" in node and isinstance(node["payload"], dict) and "type" in node["payload"]:
                return node["payload"]
            if "type" in node:
                return node
    return _find_payload_recursive(wire)


def _find_payload_recursive(data: Any) -> dict[str, Any]:
    if isinstance(data, dict):
        if data.get("type") in (
            "list",
            "detail",
            "show_failed",
            "bad_request",
            "internal_error",
            "installed",
            "install_failed",
            "uninstalled",
            "uninstall_failed",
        ):
            return data
        for v in data.values():
            found = _find_payload_recursive(v)
            if found:
                return found
    elif isinstance(data, list):
        for item in data:
            found = _find_payload_recursive(item)
            if found:
                return found
    return {}


class TestHandleMcpList:
    """mcp.list: list marketplace MCPs (read-only)."""

    @pytest.mark.anyio
    async def test_list_returns_marketplace_connectors(self) -> None:
        """mcp.list returns {type:list, items:[...]} from marketplace registry."""
        server = SimpleNamespace()
        ws = _FakeWS()
        request = _make_request(req_method=ReqMethod.MCP_LIST)
        send_lock = asyncio.Lock()

        fake_marketplace = [
            {
                "name": "github",
                "display_name": "GitHub",
                "category": "devops",
                "integration_type": "remote-mcp",
                "connection_state": "disconnected",
                "has_bundled_skills": False,
            },
            {
                "name": "lovrabet-cli",
                "display_name": "Lovrabet CLI",
                "category": "tools",
                "integration_type": "cli",
                "connection_state": "disconnected",
                "has_bundled_skills": True,
            },
        ]

        with patch(
            "jiuwenswarm.server.runtime.mcp.marketplace.list_mcps_with_hub",
            new=AsyncMock(return_value=fake_marketplace),
        ):
            await _call(server, "handle_mcp_list", ws, request, send_lock)

        assert len(ws.sent) == 1
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "list"
        assert isinstance(payload["items"], list)
        assert len(payload["items"]) == 2
        names = {item["name"] for item in payload["items"]}
        assert names == {"github", "lovrabet-cli"}

    @pytest.mark.anyio
    async def test_list_passes_filter_param(self) -> None:
        """mcp.list forwards filter/cache controls; invalid filters use builtin."""
        server = SimpleNamespace()
        ws = _FakeWS()
        send_lock = asyncio.Lock()

        captured: dict[str, Any] = {}

        async def _fake(
            filter: str = "builtin",
            *,
            cache_mode: str | None = None,
            refresh: bool = False,
            query: str = "",
            source_id: str | None = None,
            metadata: Any = None,
            manager: Any = None,
            request: Any = None,
        ) -> list[dict[str, Any]]:
            del source_id, metadata, manager, request
            captured.update(filter=filter, cache_mode=cache_mode, refresh=refresh, query=query)
            return [{"name": "github", "connection_state": "disconnected"}]

        # 显式 local → 透传 local
        with patch(
            "jiuwenswarm.server.runtime.mcp.marketplace.list_mcps_with_hub",
            side_effect=_fake,
        ):
            await _call(server, "handle_mcp_list", 
                ws,
                _make_request(
                    req_method=ReqMethod.MCP_LIST,
                    params={
                        "filter": "local",
                        "cache_mode": "prefer_cache",
                        "refresh": True,
                        "query": "github",
                    },
                ),
                send_lock,
            )
        assert captured == {
            "filter": "local",
            "cache_mode": "prefer_cache",
            "refresh": True,
            "query": "github",
        }

        # 无 filter → handler 传 None，由 marketplace 按版本人设默认
        captured.clear()
        with patch(
            "jiuwenswarm.server.runtime.mcp.marketplace.list_mcps_with_hub",
            side_effect=_fake,
        ):
            await _call(server, "handle_mcp_list", 
                ws,
                _make_request(req_method=ReqMethod.MCP_LIST, params={}),
                send_lock,
            )
        assert captured == {
            "filter": None,
            "cache_mode": None,
            "refresh": False,
            "query": "",
        }

        # 非法值原样透传，由 marketplace 校验/兜底
        captured.clear()
        with patch(
            "jiuwenswarm.server.runtime.mcp.marketplace.list_mcps_with_hub",
            side_effect=_fake,
        ):
            await _call(server, "handle_mcp_list", 
                ws,
                _make_request(req_method=ReqMethod.MCP_LIST, params={"filter": "bogus"}),
                send_lock,
            )
        assert captured == {
            "filter": "bogus",
            "cache_mode": None,
            "refresh": False,
            "query": "",
        }


class TestHandleMcpShow:
    """mcp.show: return one MCP's detail by params.name."""

    @pytest.mark.anyio
    async def test_show_returns_connector_detail(self) -> None:
        """mcp.show with name returns {type:detail, item:{...}}."""
        server = SimpleNamespace()
        ws = _FakeWS()
        request = _make_request(
            req_method=ReqMethod.MCP_SHOW,
            params={"name": "github"},
        )
        send_lock = asyncio.Lock()

        fake_detail = {
            "name": "github",
            "display_name": "GitHub",
            "category": "devops",
            "integration_type": "remote-mcp",
            "connection_state": "disconnected",
            "has_bundled_skills": False,
            "description": "Clone, push, and manage repositories on GitHub.",
            "mcp_spec": {"url": "https://api.githubcopilot.com/mcp/"},
            "bundled_skills": [],
        }

        with patch(
            "jiuwenswarm.server.runtime.mcp.marketplace.show_mcp_with_hub",
            new=AsyncMock(return_value=fake_detail),
        ):
            await _call(server, "handle_mcp_show", ws, request, send_lock)

        assert len(ws.sent) == 1
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "detail"
        assert payload["item"]["name"] == "github"
        assert payload["item"]["integration_type"] == "remote-mcp"

    @pytest.mark.anyio
    async def test_show_unknown_name_returns_not_found(self) -> None:
        """mcp.show with unknown name -> ok=False, code=MCP_NOT_FOUND."""
        server = SimpleNamespace()
        ws = _FakeWS()
        request = _make_request(
            req_method=ReqMethod.MCP_SHOW,
            params={"name": "nonexistent"},
        )
        send_lock = asyncio.Lock()

        with patch(
            "jiuwenswarm.server.runtime.mcp.marketplace.show_mcp_with_hub",
            new=AsyncMock(return_value=None),
        ):
            await _call(server, "handle_mcp_show", ws, request, send_lock)

        assert len(ws.sent) == 1
        wire = json.loads(ws.sent[0])
        assert wire.get("status") == "failed"
        details = wire.get("provenance", {}).get("details", {})
        assert details.get("ok") is False
        body_details = (wire.get("body") or {}).get("details", {})
        assert body_details.get("type") == "show_failed"
        assert body_details.get("code") == "MCP_NOT_FOUND"

    @pytest.mark.anyio
    async def test_show_missing_name_returns_bad_request(self) -> None:
        """mcp.show with no name -> ok=False, code=MCP_BAD_REQUEST."""
        server = SimpleNamespace()
        ws = _FakeWS()
        request = _make_request(req_method=ReqMethod.MCP_SHOW, params={})
        send_lock = asyncio.Lock()

        await _call(server, "handle_mcp_show", ws, request, send_lock)

        assert len(ws.sent) == 1
        wire = json.loads(ws.sent[0])
        assert wire.get("status") == "failed"
        body_details = (wire.get("body") or {}).get("details", {})
        assert body_details.get("type") == "bad_request"
        assert body_details.get("code") == "MCP_BAD_REQUEST"

    @pytest.mark.anyio
    async def test_show_overlong_name_returns_bad_request(self) -> None:
        """mcp.show with an over-long name -> bad_request, no path lookup."""
        server = SimpleNamespace()
        ws = _FakeWS()
        request = _make_request(
            req_method=ReqMethod.MCP_SHOW, params={"name": "x" * 1010}
        )
        send_lock = asyncio.Lock()

        await _call(server, "handle_mcp_show", ws, request, send_lock)

        assert len(ws.sent) == 1
        wire = json.loads(ws.sent[0])
        body_details = (wire.get("body") or {}).get("details", {})
        assert body_details.get("type") == "bad_request"
        assert body_details.get("code") == "MCP_BAD_REQUEST"
        assert "250 bytes" in body_details.get("error", "")


class TestHandleMcpWaitAuth:
    """mcp.wait_auth: held-open OAuth poll."""

    @pytest.mark.anyio
    async def test_wait_auth_overlong_name_returns_bad_request(self) -> None:
        """An over-long name fails before any package/credential lookup."""
        server = SimpleNamespace()
        ws = _FakeWS()
        request = _make_request(
            req_method=ReqMethod.MCP_WAIT_AUTH, params={"name": "x" * 1010}
        )

        await _call(server, "handle_mcp_wait_auth", ws, request, asyncio.Lock())

        assert len(ws.sent) == 1
        wire = json.loads(ws.sent[0])
        body_details = (wire.get("body") or {}).get("details", {})
        assert body_details.get("type") == "bad_request"
        assert body_details.get("code") == "MCP_BAD_REQUEST"
        assert "250 bytes" in body_details.get("error", "")


class TestHandleMcpInstall:
    """mcp.install: download and persist a Hub MCP package."""

    @pytest.mark.anyio
    async def test_install_returns_installed_package(self) -> None:
        server = SimpleNamespace()
        ws = _FakeWS()
        request = _make_request(
            req_method=ReqMethod.MCP_INSTALL,
            params={"id": "mcp-asset-uuid"},
        )
        install = AsyncMock(
            return_value={"id": "mcp-asset-uuid", "name": "hub-mcp", "installed": True}
        )
        with patch(
            "jiuwenswarm.server.runtime.mcp.marketplace.install_hub_mcp",
            new=install,
        ):
            await _call(server, "handle_mcp_install", ws, request, asyncio.Lock())

        install.assert_awaited_once_with(
            "mcp-asset-uuid",
            source_id=None,
            version_id=None,
            package_name=None,
            metadata=None,
        )
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "installed"
        assert payload["item"]["name"] == "hub-mcp"
        assert "connect" in payload

    @pytest.mark.anyio
    async def test_install_embeds_connect_result(self) -> None:
        """Embed the connect result in the Hub install response."""
        server = SimpleNamespace()
        server._agent_manager = SimpleNamespace(
            probe_mcp_live_connection=AsyncMock(return_value=(True, "")),
            sync_mcp_credentials=Mock(),
        )
        ws = _FakeWS()
        request = _make_request(
            req_method=ReqMethod.MCP_INSTALL,
            params={"id": "mcp-asset-uuid"},
        )
        install = AsyncMock(
            return_value={"id": "mcp-asset-uuid", "name": "hub-mcp", "installed": True}
        )
        connect = AsyncMock(
            return_value={
                "name": "hub-mcp",
                "transport": "streamable-http",
                "url": "https://example.test/mcp",
                "enabled": True,
                "server_id_scope": "mcp:hub-mcp",
                "auth_required": False,
            }
        )
        set_state = Mock()
        with (
            patch(
                "jiuwenswarm.server.runtime.mcp.marketplace.install_hub_mcp",
                new=install,
            ),
            patch(
                "jiuwenswarm.server.runtime.mcp.registry.connect_mcp",
                new=connect,
            ),
            patch(
                "jiuwenswarm.server.runtime.mcp.state_store.set_mcp_state",
                new=set_state,
            ),
        ):
            await _call(server, "handle_mcp_install", ws, request, asyncio.Lock())

        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "installed"
        assert payload["item"]["name"] == "hub-mcp"
        assert payload["connect"]["type"] == "connected"
        assert payload["connect"]["name"] == "hub-mcp"
        set_state.assert_called_once_with("hub-mcp", state="connected")

    @pytest.mark.anyio
    async def test_install_probe_failure_keeps_hub_install_retryable(self) -> None:
        """Keep a downloaded Hub package retryable when its probe fails."""
        server = SimpleNamespace()
        server._agent_manager = SimpleNamespace(
            probe_mcp_live_connection=AsyncMock(return_value=(False, "unreachable")),
            sync_mcp_credentials=Mock(),
        )
        ws = _FakeWS()
        request = _make_request(
            req_method=ReqMethod.MCP_INSTALL,
            params={"id": "mcp-asset-uuid"},
        )
        rollback = Mock()
        with (
            patch(
                "jiuwenswarm.server.runtime.mcp.marketplace.install_hub_mcp",
                new=AsyncMock(
                    return_value={"id": "mcp-asset-uuid", "name": "hub-mcp", "installed": True}
                ),
            ),
            patch(
                "jiuwenswarm.server.runtime.mcp.registry.connect_mcp",
                new=AsyncMock(
                    return_value={"name": "hub-mcp", "transport": "streamable-http"}
                ),
            ),
            patch(
                "jiuwenswarm.server.runtime.mcp.registry.rollback_failed_connect",
                new=rollback,
            ),
        ):
            await _call(server, "handle_mcp_install", ws, request, asyncio.Lock())

        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "installed"
        assert payload["connect"]["type"] == "connect_failed"
        assert payload["connect"]["code"] == "MCP_UNREACHABLE"
        rollback.assert_not_called()

    @pytest.mark.anyio
    async def test_install_requires_asset_id(self) -> None:
        server = SimpleNamespace()
        ws = _FakeWS()
        with patch(
            "jiuwenswarm.server.runtime.mcp.marketplace.install_hub_mcp",
            new=AsyncMock(side_effect=ValueError("Hub MCP asset id is required")),
        ):
            await _call(server, "handle_mcp_install", 
                ws,
                _make_request(req_method=ReqMethod.MCP_INSTALL),
                asyncio.Lock(),
            )

        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "install_failed"
        assert payload["code"] == "MCP_BAD_REQUEST"


class TestHandleMcpUninstall:
    """mcp.uninstall: disconnect and remove a Hub MCP package."""

    @pytest.mark.anyio
    async def test_uninstall_returns_removed_package(self) -> None:
        server = SimpleNamespace()
        ws = _FakeWS()
        request = _make_request(
            req_method=ReqMethod.MCP_UNINSTALL,
            params={"id": "mcp-asset-uuid"},
        )
        with patch(
            "jiuwenswarm.server.runtime.mcp.marketplace.uninstall_hub_mcp",
            return_value={"id": "mcp-asset-uuid", "name": "hub-mcp", "removed": True},
        ):
            await _call(server, "handle_mcp_uninstall", ws, request, asyncio.Lock())

        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "uninstalled"
        assert payload["item"]["removed"] is True

    @pytest.mark.anyio
    async def test_uninstall_clears_leftover_package_dir_after_teardown(self) -> None:
        server = SimpleNamespace()
        discarded: list[str] = []

        class _AM:
            async def apply_mcp_change(self, _name, _action):
                return True

            def clear_mcp_credentials(self, _name):
                pass

            async def refresh_skill_rails(self):
                pass

        async def _discard(name):
            discarded.append(name)

        server._agent_manager = _AM()
        ws = _FakeWS()
        with patch(
            "jiuwenswarm.server.runtime.mcp.marketplace.uninstall_hub_mcp",
            return_value={
                "id": "asset-uuid", "name": "hub-mcp", "removed": True,
                "dir_pending": True,
            },
        ), patch(
            "jiuwenswarm.common.mcp_config.discard_probed_mcp", _discard,
        ), patch(
            "jiuwenswarm.server.runtime.mcp.marketplace.cleanup_hub_mcp_package_dir",
            return_value=True,
        ):
            await _call(server, "handle_mcp_uninstall", ws,
                _make_request(
                    req_method=ReqMethod.MCP_UNINSTALL, params={"id": "asset-uuid"}
                ),
                asyncio.Lock(),
            )

        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["applied"] is True
        assert "dir_pending" not in payload["item"]
        assert discarded == ["hub-mcp"]

    @pytest.mark.anyio
    async def test_uninstall_reports_package_dir_still_in_use(self) -> None:
        server = SimpleNamespace()

        class _AM:
            async def apply_mcp_change(self, _name, _action):
                return True

            def clear_mcp_credentials(self, _name):
                pass

            async def refresh_skill_rails(self):
                pass

        async def _discard(_name):
            pass

        server._agent_manager = _AM()
        ws = _FakeWS()
        with patch(
            "jiuwenswarm.server.runtime.mcp.marketplace.uninstall_hub_mcp",
            return_value={
                "id": "asset-uuid", "name": "hub-mcp", "removed": True,
                "dir_pending": True,
            },
        ), patch(
            "jiuwenswarm.common.mcp_config.discard_probed_mcp", _discard,
        ), patch(
            "jiuwenswarm.server.runtime.mcp.marketplace.cleanup_hub_mcp_package_dir",
            return_value=False,
        ):
            await _call(server, "handle_mcp_uninstall", ws,
                _make_request(
                    req_method=ReqMethod.MCP_UNINSTALL, params={"id": "asset-uuid"}
                ),
                asyncio.Lock(),
            )

        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["applied"] is False
        assert "still in use" in payload["error"]

    @pytest.mark.anyio
    async def test_uninstall_applies_runtime_removal_clears_credentials_and_refreshes_skills(
        self,
    ) -> None:
        server = SimpleNamespace()
        order: list[tuple[str, str] | tuple[str]] = []

        class _AM:
            async def apply_mcp_change(self, name, action):
                order.append(("apply", name))
                assert action == "remove"

            def clear_mcp_credentials(self, name):
                order.append(("clear", name))

            async def refresh_skill_rails(self):
                order.append(("refresh",))

        server._agent_manager = _AM()
        ws = _FakeWS()
        with patch(
            "jiuwenswarm.server.runtime.mcp.marketplace.uninstall_hub_mcp",
            return_value={"id": "asset-uuid", "name": "hub-mcp", "removed": True},
        ):
            await _call(server, "handle_mcp_uninstall", 
                ws,
                _make_request(
                    req_method=ReqMethod.MCP_UNINSTALL, params={"id": "asset-uuid"}
                ),
                asyncio.Lock(),
            )

        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "uninstalled"
        assert payload["applied"] is True
        assert order == [("apply", "hub-mcp"), ("clear", "hub-mcp"), ("refresh",)]

    @pytest.mark.anyio
    async def test_uninstall_runtime_failure_is_degraded_success(self) -> None:
        server = SimpleNamespace()
        cleared: list[str] = []
        refreshed: list[bool] = []

        class _AM:
            async def apply_mcp_change(self, _name, _action):
                raise RuntimeError("runtime remove failed")

            def clear_mcp_credentials(self, name):
                cleared.append(name)

            async def refresh_skill_rails(self):
                refreshed.append(True)

        server._agent_manager = _AM()
        ws = _FakeWS()
        with patch(
            "jiuwenswarm.server.runtime.mcp.marketplace.uninstall_hub_mcp",
            return_value={"id": "asset-uuid", "name": "hub-mcp", "removed": True},
        ):
            await _call(server, "handle_mcp_uninstall", 
                ws,
                _make_request(
                    req_method=ReqMethod.MCP_UNINSTALL, params={"id": "asset-uuid"}
                ),
                asyncio.Lock(),
            )

        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "uninstalled"
        assert payload["applied"] is False
        assert payload["error"] == "runtime remove failed"
        assert cleared == ["hub-mcp"]
        assert refreshed == [True]

    @pytest.mark.anyio
    async def test_uninstall_propagates_request_cancellation(self) -> None:
        server = SimpleNamespace()
        apply_started = asyncio.Event()
        apply_release = asyncio.Event()
        apply_finished = asyncio.Event()
        apply_cancelled = asyncio.Event()
        cleared: list[str] = []
        refreshed: list[bool] = []

        class _AM:
            async def apply_mcp_change(self, _name, _action):
                apply_started.set()
                try:
                    await apply_release.wait()
                except asyncio.CancelledError:
                    apply_cancelled.set()
                    raise
                finally:
                    apply_finished.set()

            def clear_mcp_credentials(self, name):
                cleared.append(name)

            async def refresh_skill_rails(self):
                refreshed.append(True)

        server._agent_manager = _AM()
        ws = _FakeWS()
        with patch(
            "jiuwenswarm.server.runtime.mcp.marketplace.uninstall_hub_mcp",
            return_value={"id": "asset-uuid", "name": "hub-mcp", "removed": True},
        ):
            handler = asyncio.create_task(
                _call(server, "handle_mcp_uninstall", 
                    ws,
                    _make_request(
                        req_method=ReqMethod.MCP_UNINSTALL,
                        params={"id": "asset-uuid"},
                    ),
                    asyncio.Lock(),
                )
            )
            await asyncio.wait_for(apply_started.wait(), timeout=1.0)
            handler.cancel()
            with pytest.raises(asyncio.CancelledError):
                await handler

        assert apply_cancelled.is_set() is False
        assert cleared == []
        assert refreshed == []
        assert ws.sent == []
        apply_release.set()
        await asyncio.wait_for(apply_finished.wait(), timeout=1.0)

    @pytest.mark.anyio
    async def test_uninstall_unknown_asset_returns_not_found(self) -> None:
        server = SimpleNamespace()
        ws = _FakeWS()
        with patch(
            "jiuwenswarm.server.runtime.mcp.marketplace.uninstall_hub_mcp",
            side_effect=KeyError("not installed"),
        ):
            await _call(server, "handle_mcp_uninstall", 
                ws,
                _make_request(
                    req_method=ReqMethod.MCP_UNINSTALL,
                    params={"id": "unknown"},
                ),
                asyncio.Lock(),
            )

        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "uninstall_failed"
        assert payload["code"] == "MCP_NOT_FOUND"



class TestHandleMcpConnect:
    """mcp.connect: install marketplace MCP into state.json."""

    @pytest.mark.anyio
    async def test_connect_installs_without_loading_into_agent(self) -> None:
        """mcp.connect installs + connects (state=connected) but does NOT load
        the MCP into the agent — session-level enable is per chat.send. No
        apply_mcp_change, no reload; returns type=connected."""
        server = SimpleNamespace()
        applied = []
        probed = []
        class _AM:
            async def apply_mcp_change(self_inner, name, action, *, enabled=True, target_channel_id=None):
                applied.append((name, action, enabled))
            async def probe_mcp_live_connection(self_inner, name):
                probed.append(name)
                return (True, "")
            def sync_mcp_credentials(self_inner):
                return True
        server._agent_manager = _AM()
        server._mask_sensitive_fields = lambda item: item
        ws = _FakeWS()
        request = _make_request(req_method=ReqMethod.MCP_CONNECT, params={"name": "github"})
        send_lock = asyncio.Lock()
        fake_entry = {"name": "github", "transport": "http", "url": "https://api.githubcopilot.com/mcp/"}
        with patch(
            "jiuwenswarm.server.runtime.mcp.registry.connect_mcp",
            return_value=fake_entry,
        ):
            await _call(server, "handle_mcp_connect", ws, request, send_lock)
        assert len(ws.sent) == 1
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "connected"
        assert payload["name"] == "github"
        assert payload["applied"] is True
        assert probed == ["github"]  # live-connect probe ran
        assert len(applied) == 0  # not loaded into the agent

    @pytest.mark.anyio
    async def test_connect_missing_name_returns_bad_request(self) -> None:
        """mcp.connect with no name -> MCP_BAD_REQUEST."""
        server = SimpleNamespace()
        server._agent_manager = type("AM", (), {"apply_mcp_change": lambda self_inner, n, a, **kw: None})()
        ws = _FakeWS()
        request = _make_request(req_method=ReqMethod.MCP_CONNECT, params={})
        await _call(server, "handle_mcp_connect", ws, request, asyncio.Lock())
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "bad_request"
        assert payload["code"] == "MCP_BAD_REQUEST"

    @pytest.mark.anyio
    async def test_connect_credentials_required_returns_prompt_no_reload(self) -> None:
        """Form B missing token: type=credentials_required, no reload triggered."""
        server = SimpleNamespace()
        applied = []
        class _AM:
            async def apply_mcp_change(self_inner, name, action, *, enabled=True, target_channel_id=None):
                applied.append((name, action, enabled))
        server._agent_manager = _AM()
        server._mask_sensitive_fields = lambda item: item
        ws = _FakeWS()
        request = _make_request(req_method=ReqMethod.MCP_CONNECT, params={"name": "github"})
        with patch(
            "jiuwenswarm.server.runtime.mcp.registry.connect_mcp",
            return_value={
                "name": "github",
                "integration_type": "remote-mcp",
                "credentials_required": True,
                "required_tokens": ["GITHUB_TOKEN"],
                "credential_kind": "token",
            },
        ):
            await _call(server, "handle_mcp_connect", ws, request, asyncio.Lock())
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "credentials_required"
        assert payload["required_tokens"] == ["GITHUB_TOKEN"]
        assert len(applied) == 0  # no entry to reload 鈥?must not reload

    @pytest.mark.anyio
    async def test_connect_credentials_required_preserves_tokens_under_real_mask(self) -> None:
        """Real _mask_sensitive_fields must not clobber required_tokens list.

        Regression: the generic masker keys on 'token' substrings and replaces
        any such key with '***'. required_tokens contains 'token' so the whole
        list was stringified to '***', breaking the frontend's .every()/.map()
        (it received a string, not an array). The credentials_required branch
        must pass item fields through unmasked (they are metadata, not secrets).
        """
        server = SimpleNamespace()
        # Use the REAL _mask_sensitive_fields 鈥?no stub.
        applied = []
        class _AM:
            async def apply_mcp_change(self_inner, name, action, *, enabled=True, target_channel_id=None):
                applied.append((name, action, enabled))
        server._agent_manager = _AM()
        ws = _FakeWS()
        request = _make_request(req_method=ReqMethod.MCP_CONNECT, params={"name": "github"})
        with patch(
            "jiuwenswarm.server.runtime.mcp.registry.connect_mcp",
            return_value={
                "name": "github",
                "integration_type": "remote-mcp",
                "credentials_required": True,
                "required_tokens": ["GITHUB_TOKEN", "ANOTHER_TOKEN"],
                "credential_kind": "token",
            },
        ):
            await _call(server, "handle_mcp_connect", ws, request, asyncio.Lock())
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "credentials_required"
        assert payload["required_tokens"] == ["GITHUB_TOKEN", "ANOTHER_TOKEN"]
        assert payload["credential_kind"] == "token"

    @pytest.mark.anyio
    async def test_connect_remote_unreachable_redacts_probe_details_and_rolls_back(self, tmp_path) -> None:
        """Probe failures must not expose credentials through the WebSocket payload."""
        server = SimpleNamespace()
        applied = []
        class _AM:
            async def apply_mcp_change(self_inner, name, action, *, enabled=True, target_channel_id=None):
                applied.append((name, action, enabled))
            async def probe_mcp_live_connection(self_inner, name):
                return (
                    False,
                    "mcp server connect failed, server_config={'env': {"
                    "'HUAWEI_ACCESS_KEY': 'AK-SENTINEL', "
                    "'HUAWEI_SECRET_KEY': 'SK-SENTINEL'}}, error='timed out'",
                )
        server._agent_manager = _AM()
        server._mask_sensitive_fields = lambda item: item
        ws = _FakeWS()
        request = _make_request(req_method=ReqMethod.MCP_CONNECT, params={"name": "github"})
        fake_entry = {
            "name": "github",
            "transport": "http",
            "url": "https://api.githubcopilot.com/mcp/",
            "headers": {"Authorization": "Bearer ${GITHUB_TOKEN}"},
            "enabled": True,
            "server_id_scope": "mcp:github",
        }
        removed = []
        # rollback_failed_connect routes github to the marketplace branch only
        # when (_packages_dir()/"github").is_dir() — CI has no marketplace
        # package cache, so stub a tmp dir containing a github/ subdir so the
        # rollback reliably hits remove_mcp_record (the assertion target).
        package = tmp_path / "github"
        package.mkdir()
        (package / "mcp.json").write_text(
            '{"mcpServers":{"github":{"url":"https://example.test/mcp"}}}',
            encoding="utf-8",
        )
        from tests.unit_tests.agentserver.mcp.manifest_helpers import write_manifest
        write_manifest(package, "remote-mcp")
        with patch(
            "jiuwenswarm.server.runtime.mcp.registry.connect_mcp",
            return_value=fake_entry,
        ), patch(
            "jiuwenswarm.server.runtime.mcp.state_store.remove_mcp_record",
            side_effect=lambda n: removed.append(n) or {"name": n, "removed": True},
        ), patch(
            "jiuwenswarm.server.runtime.mcp.registry._packages_dir",
            return_value=tmp_path,
        ):
            await _call(server, "handle_mcp_connect", ws, request, asyncio.Lock())
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "connect_failed"
        assert payload["code"] == "MCP_CONNECT_TIMEOUT"
        assert payload["error"] == "Connect timed out; check the server"
        assert "AK-SENTINEL" not in json.dumps(payload)
        assert "SK-SENTINEL" not in json.dumps(payload)
        assert removed == ["github"]   # entry rolled back
        assert len(applied) == 0     # unreachable → no reload

    @pytest.mark.anyio
    async def test_connect_auth_rejected_wipes_stored_token(self) -> None:
        """A 401 from the probe surfaces MCP_AUTH_REJECTED and wipes the token."""
        server = SimpleNamespace()

        class _AM:
            async def probe_mcp_live_connection(self_inner, name):
                return False, "auth rejected (HTTP 401)"

        server._agent_manager = _AM()
        server._mask_sensitive_fields = lambda item: item
        ws = _FakeWS()
        request = _make_request(req_method=ReqMethod.MCP_CONNECT, params={"name": "qcc"})
        fake_entry = {
            "name": "qcc",
            "transport": "streamable-http",
            "url": "https://agent.qcc.com/mcp/company/stream",
            "headers": {"Authorization": "${QICHACHA_API_KEY}"},
            "enabled": True,
            "server_id_scope": "mcp:qcc",
        }
        rolled_back = []
        with patch(
            "jiuwenswarm.server.runtime.mcp.registry.connect_mcp",
            return_value=fake_entry,
        ), patch(
            "jiuwenswarm.server.runtime.mcp.registry.rollback_failed_connect",
            side_effect=lambda n, **kwargs: rolled_back.append((n, kwargs)),
        ):
            await _call(server, "handle_mcp_connect", ws, request, asyncio.Lock())
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "connect_failed"
        assert payload["code"] == "MCP_AUTH_REJECTED"
        assert payload["error"] == "Authentication rejected by the server; check the token"
        assert rolled_back == [("qcc", {"wipe_credentials": True})]

    @pytest.mark.anyio
    async def test_connect_missing_mcp_error_keeps_bare_message(self) -> None:
        """str(KeyError) adds a quote layer; the payload must carry the bare
        message so the frontend's `^mcp .* not found` mapping matches (#8103)."""
        server = SimpleNamespace()

        class _AM:
            async def probe_mcp_live_connection(self_inner, name):
                return True, ""

        server._agent_manager = _AM()
        server._mask_sensitive_fields = lambda item: item
        ws = _FakeWS()
        request = _make_request(req_method=ReqMethod.MCP_CONNECT, params={"name": "gone"})
        with patch(
            "jiuwenswarm.server.runtime.mcp.registry.connect_mcp",
            side_effect=KeyError("mcp 'gone' not found"),
        ):
            await _call(server, "handle_mcp_connect", ws, request, asyncio.Lock())
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "connect_failed"
        assert payload["code"] == "MCP_NOT_FOUND"
        assert payload["error"] == "mcp 'gone' not found"

    @pytest.mark.anyio
    async def test_connect_remote_reachable_proceeds_to_connected(self) -> None:
        """Remote-mcp host up: probe passes, state flips to connected.
        No apply_mcp_change — the MCP loads into the agent only on chat.send."""
        server = SimpleNamespace()
        applied = []
        probed = []
        class _AM:
            async def apply_mcp_change(self_inner, name, action, *, enabled=True, target_channel_id=None):
                applied.append((name, action, enabled))
            async def probe_mcp_live_connection(self_inner, name):
                probed.append(name)
                return (True, "")
            def sync_mcp_credentials(self_inner):
                return True
        server._agent_manager = _AM()
        server._mask_sensitive_fields = lambda item: item
        ws = _FakeWS()
        request = _make_request(req_method=ReqMethod.MCP_CONNECT, params={"name": "github"})
        fake_entry = {
            "name": "github",
            "transport": "http",
            "url": "https://api.githubcopilot.com/mcp/",
            "server_id_scope": "mcp:github",
        }
        with patch(
            "jiuwenswarm.server.runtime.mcp.registry.connect_mcp",
            return_value=fake_entry,
        ):
            await _call(server, "handle_mcp_connect", ws, request, asyncio.Lock())
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "connected"
        assert payload["applied"] is True
        assert probed == ["github"]  # live-connect probe ran
        assert len(applied) == 0  # not loaded into the agent

    @pytest.mark.anyio
    async def test_connect_stdio_probe_failure_rolls_back(self) -> None:
        """stdio MCP: the live-connect probe (spawn + handshake) runs at
        connect time, not deferred to chat.send. If the probe fails the entry
        is rolled back and connect_failed is reported — the user never sees a
        phantom "connected" for an MCP whose subprocess can't start."""
        server = SimpleNamespace()
        applied = []
        probed = []
        class _AM:
            async def apply_mcp_change(self_inner, name, action, *, enabled=True, target_channel_id=None):
                applied.append((name, action, enabled))
            async def probe_mcp_live_connection(self_inner, name):
                probed.append(name)
                return (False, "command 'npx' not found on PATH (install it or add to PATH)")
        server._agent_manager = _AM()
        server._mask_sensitive_fields = lambda item: item
        ws = _FakeWS()
        request = _make_request(req_method=ReqMethod.MCP_CONNECT, params={"name": "context7"})
        fake_entry = {
            "name": "context7",
            "transport": "stdio",
            "command": "npx",
            "args": ["-y", "@upstash/context7-mcp"],
            "server_id_scope": "mcp:context7",
        }
        rolled_back = []
        with patch(
            "jiuwenswarm.server.runtime.mcp.registry.connect_mcp",
            return_value=fake_entry,
        ), patch(
            "jiuwenswarm.server.runtime.mcp.registry.rollback_failed_connect",
            side_effect=lambda n, **kwargs: rolled_back.append((n, kwargs)),
        ):
            await _call(server, "handle_mcp_connect", ws, request, asyncio.Lock())
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "connect_failed"
        assert payload["code"] == "MCP_COMMAND_NOT_FOUND"
        assert payload["error"] == "Command 'npx' not found on PATH"
        assert payload["command"] == "npx"
        assert probed == ["context7"]  # stdio was probed at connect time
        # Not an auth rejection → the stored token (if any) is kept.
        assert rolled_back == [("context7", {"wipe_credentials": False})]
        assert len(applied) == 0

    @pytest.mark.anyio
    async def test_connect_host_oauth_returns_auth_required(self) -> None:
        """Host-managed OAuth (Canva) returns the auth_required sentinel."""
        from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
        server = AgentWebSocketServer.__new__(AgentWebSocketServer)
        server._mask_sensitive_fields = lambda item: item
        ws = _FakeWS()
        request = _make_request(req_method=ReqMethod.MCP_CONNECT, params={"name": "canva"})
        with patch(
            "jiuwenswarm.server.runtime.mcp.registry.connect_mcp",
            return_value={
                "name": "canva",
                "integration_type": "remote-mcp",
                "auth_required": True,
                "auth_pending": True,
                "host_oauth": True,
                "step_index": 0,
                "steps_total": 1,
                "auth_url": None,
                "credential_kind": "oauth",
            },
        ):
            await server._handle_mcp_connect(ws, request, asyncio.Lock())
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "auth_required"
        assert payload["host_oauth"] is True
        assert payload["credential_kind"] == "oauth"
        assert payload["auth_pending"] is True


class TestHandleMcpDisconnect:
    @pytest.mark.anyio
    async def test_disconnect_removes_and_reloads(self) -> None:
        server = SimpleNamespace()
        applied = []
        class _AM:
            async def apply_mcp_change(self_inner, name, action, *, enabled=True, target_channel_id=None):
                applied.append((name, action, enabled))
        server._agent_manager = _AM()
        server._mask_sensitive_fields = lambda item: item
        ws = _FakeWS()
        request = _make_request(req_method=ReqMethod.MCP_DISCONNECT, params={"name": "github"})
        with patch(
            "jiuwenswarm.server.runtime.mcp.registry.disconnect_mcp",
            return_value={"name": "github", "transport": "http"},
        ):
            await _call(server, "handle_mcp_disconnect", ws, request, asyncio.Lock())
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "disconnected"
        assert payload["name"] == "github"
        assert len(applied) == 1

    @pytest.mark.anyio
    async def test_disconnect_unknown_returns_not_found(self) -> None:
        server = SimpleNamespace()
        server._agent_manager = type("AM", (), {"apply_mcp_change": lambda self_inner, n, a, **kw: None})()
        ws = _FakeWS()
        request = _make_request(req_method=ReqMethod.MCP_DISCONNECT, params={"name": "nope"})
        with patch(
            "jiuwenswarm.server.runtime.mcp.registry.disconnect_mcp",
            side_effect=KeyError("mcp 'nope' not found"),
        ):
            await _call(server, "handle_mcp_disconnect", ws, request, asyncio.Lock())
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "disconnect_failed"
        assert payload["code"] == "MCP_NOT_FOUND"


class TestHandleMcpDeleteCustom:
    """mcp.delete_custom handler: terminal teardown + wire mapping."""

    @pytest.mark.anyio
    async def test_delete_connected_tears_down_live_server(self) -> None:
        """Connected: clear_mcp_credentials is called BEFORE delete_custom_mcp
        so _mcp_env_keys can still read the credential store; then handler
        tears down live server + refreshes skill rails."""
        server = SimpleNamespace()
        applied = []
        cleared = []
        refreshed = []
        order = []  # tracks call sequence

        class _AM:
            async def apply_mcp_change(self_inner, name, action, *, enabled=True, target_channel_id=None):
                applied.append((name, action, enabled))

            def clear_mcp_credentials(self_inner, name):
                cleared.append(name)
                order.append("clear")

            async def refresh_skill_rails(self_inner):
                refreshed.append(True)
                order.append("refresh")

        def _delete_stub(name):
            order.append("delete")
            return {"name": "my-mcp", "removed": True, "was_connected": True}

        server._agent_manager = _AM()
        server._mask_sensitive_fields = lambda item: item
        ws = _FakeWS()
        request = _make_request(
            req_method=ReqMethod.MCP_DELETE_CUSTOM, params={"name": "my-mcp"}
        )
        with patch(
            "jiuwenswarm.server.runtime.mcp.registry.delete_custom_mcp",
            side_effect=_delete_stub,
        ):
            await _call(server, "handle_mcp_delete_custom", ws, request, asyncio.Lock())
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "deleted"
        assert payload["name"] == "my-mcp"
        assert payload["applied"] is True
        assert applied == [("my-mcp", "remove", True)]
        assert cleared == ["my-mcp"]
        assert refreshed == [True]
        # clear must precede delete so the credential store is still intact
        # when _mcp_env_keys reads it.
        assert order == ["clear", "delete", "refresh"]

    @pytest.mark.anyio
    async def test_delete_registered_skips_live_teardown(self) -> None:
        """Registered (not connected): apply_mcp_change never called."""
        server = SimpleNamespace()
        applied = []

        class _AM:
            async def apply_mcp_change(self_inner, name, action, *, enabled=True, target_channel_id=None):
                applied.append((name, action))

            def clear_mcp_credentials(self_inner, name):
                pass

            async def refresh_skill_rails(self_inner):
                pass

        server._agent_manager = _AM()
        server._mask_sensitive_fields = lambda item: item
        ws = _FakeWS()
        request = _make_request(
            req_method=ReqMethod.MCP_DELETE_CUSTOM, params={"name": "draft-mcp"}
        )
        with patch(
            "jiuwenswarm.server.runtime.mcp.registry.delete_custom_mcp",
            return_value={"name": "draft-mcp", "removed": True, "was_connected": False},
        ):
            await _call(server, "handle_mcp_delete_custom", ws, request, asyncio.Lock())
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "deleted"
        assert payload["applied"] is True
        assert applied == []  # not connected -> no live teardown

    @pytest.mark.anyio
    async def test_delete_builtin_returns_bad_request(self) -> None:
        """Built-in: ValueError -> bad_request / MCP_BAD_REQUEST."""
        server = SimpleNamespace()
        server._agent_manager = type(
            "AM", (), {"apply_mcp_change": lambda self_inner, n, a, **kw: None}
        )()
        server._mask_sensitive_fields = lambda item: item
        ws = _FakeWS()
        request = _make_request(
            req_method=ReqMethod.MCP_DELETE_CUSTOM, params={"name": "amap"}
        )
        with patch(
            "jiuwenswarm.server.runtime.mcp.registry.delete_custom_mcp",
            side_effect=ValueError(
                "MCP 'amap' is a built-in marketplace package and cannot be deleted"
            ),
        ):
            await _call(server, "handle_mcp_delete_custom", ws, request, asyncio.Lock())
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "bad_request"
        assert payload["code"] == "MCP_BAD_REQUEST"

    @pytest.mark.anyio
    async def test_delete_unknown_returns_not_found(self) -> None:
        """No state record -> KeyError -> delete_failed / MCP_NOT_FOUND."""
        server = SimpleNamespace()
        server._agent_manager = type(
            "AM", (), {"apply_mcp_change": lambda self_inner, n, a, **kw: None}
        )()
        server._mask_sensitive_fields = lambda item: item
        ws = _FakeWS()
        request = _make_request(
            req_method=ReqMethod.MCP_DELETE_CUSTOM, params={"name": "nope"}
        )
        with patch(
            "jiuwenswarm.server.runtime.mcp.registry.delete_custom_mcp",
            side_effect=KeyError("mcp 'nope' not found in state"),
        ):
            await _call(server, "handle_mcp_delete_custom", ws, request, asyncio.Lock())
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "delete_failed"
        assert payload["code"] == "MCP_NOT_FOUND"

    @pytest.mark.anyio
    async def test_delete_apply_failure_still_reports_state_deleted(self) -> None:
        """Live teardown raises after state already deleted -> ok=True,
        applied=False with the error (server clears on next reload)."""
        server = SimpleNamespace()

        class _AM:
            async def apply_mcp_change(self_inner, name, action, *, enabled=True, target_channel_id=None):
                raise RuntimeError("cancel-scope teardown error")

            def clear_mcp_credentials(self_inner, name):
                pass

            async def refresh_skill_rails(self_inner):
                pass

        server._agent_manager = _AM()
        server._mask_sensitive_fields = lambda item: item
        ws = _FakeWS()
        request = _make_request(
            req_method=ReqMethod.MCP_DELETE_CUSTOM, params={"name": "my-mcp"}
        )
        with patch(
            "jiuwenswarm.server.runtime.mcp.registry.delete_custom_mcp",
            return_value={"name": "my-mcp", "removed": True, "was_connected": True},
        ):
            await _call(server, "handle_mcp_delete_custom", ws, request, asyncio.Lock())
        payload = _extract_payload(json.loads(ws.sent[0]))
        assert payload["type"] == "deleted"
        assert payload["applied"] is False
        assert "cancel-scope" in payload["error"]

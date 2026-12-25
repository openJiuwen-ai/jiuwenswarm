"""Regression tests for MCP timeout forwarding into openjiuwen clients."""

from __future__ import annotations

# pylint: disable=protected-access

from types import SimpleNamespace

import pytest

import openjiuwen.core.foundation.tool.mcp.client.sse_client as sse_module
import openjiuwen.core.foundation.tool.mcp.client.streamable_http_client as streamable_module
import openjiuwen.core.runner.resources_manager.tool_manager as tool_manager_module

from openjiuwen.core.foundation.tool import McpServerConfig, ToolCard, ToolInfo
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent.ability_manager import AbilityManager

from jiuwenswarm.server.runtime.mcp import call_timeout_patch


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, float | None]] = []

    async def connect(self, *args, **kwargs):
        self.calls.append(("connect", kwargs.get("timeout")))
        return True

    async def call_tool(self, *args, **kwargs):
        self.calls.append(("call_tool", kwargs.get("timeout")))
        return "ok"

    async def list_tools(self, *args, **kwargs):
        self.calls.append(("list_tools", kwargs.get("timeout")))
        return []


def _install_fakes(monkeypatch) -> tuple[type[_FakeClient], type]:
    class FakeStreamable(_FakeClient):
        pass

    class FakeSse(_FakeClient):
        pass

    class FakeToolMgr:
        @staticmethod
        def _create_client(config):
            return FakeSse()

    monkeypatch.setattr(streamable_module, "StreamableHttpClient", FakeStreamable)
    monkeypatch.setattr(sse_module, "SseClient", FakeSse)
    monkeypatch.setattr(tool_manager_module, "ToolMgr", FakeToolMgr)
    return FakeSse, FakeToolMgr


_CLIENT_METHODS = ("call_tool", "list_tools", "connect")


def _snapshot_patched_methods() -> list[tuple[type, str, object]]:
    """Descriptors as they sit on the class, including staticmethod wrappers."""
    clients = (
        streamable_module.StreamableHttpClient,
        sse_module.SseClient,
    )
    saved = [
        (cls, name, cls.__dict__[name])
        for cls in clients
        for name in _CLIENT_METHODS
    ]
    saved.append(
        (
            tool_manager_module.ToolMgr,
            "_create_client",
            tool_manager_module.ToolMgr.__dict__["_create_client"],
        )
    )
    saved.append(
        (
            AbilityManager,
            "list_tool_info",
            AbilityManager.__dict__["list_tool_info"],
        )
    )
    return saved


@pytest.fixture(autouse=True)
def _reset_patch_state():
    saved_methods = _snapshot_patched_methods()
    saved_patched = call_timeout_patch._PATCHED
    saved_wrapped = set(call_timeout_patch._wrapped_methods)
    call_timeout_patch._PATCHED = False
    call_timeout_patch._wrapped_methods.clear()
    yield
    for cls, name, method in saved_methods:
        setattr(cls, name, method)
    call_timeout_patch._PATCHED = saved_patched
    call_timeout_patch._wrapped_methods.clear()
    call_timeout_patch._wrapped_methods.update(saved_wrapped)


@pytest.mark.asyncio
async def test_configured_timeout_reaches_connect_and_calls(monkeypatch) -> None:
    fake_sse, _ = _install_fakes(monkeypatch)
    call_timeout_patch.apply_mcp_call_timeout_patch()

    client = fake_sse()
    client._jws_call_timeout = 3600
    await client.connect()
    await client.call_tool("demo", {})
    await client.list_tools()

    assert client.calls == [
        ("connect", 3600.0),
        ("call_tool", 3600.0),
        ("list_tools", 3600.0),
    ]


@pytest.mark.asyncio
async def test_unconfigured_timeout_keeps_connect_default(monkeypatch) -> None:
    fake_sse, _ = _install_fakes(monkeypatch)
    call_timeout_patch.apply_mcp_call_timeout_patch()

    client = fake_sse()
    await client.connect()
    await client.call_tool("demo", {})

    assert client.calls == [
        ("connect", None),
        ("call_tool", call_timeout_patch.DEFAULT_CALL_TIMEOUT),
    ]


def test_create_client_stamps_configured_timeout(monkeypatch) -> None:
    _, fake_tool_mgr = _install_fakes(monkeypatch)
    call_timeout_patch.apply_mcp_call_timeout_patch()

    client = fake_tool_mgr._create_client(
        SimpleNamespace(params={"timeout_s": 3600})
    )

    assert client._jws_call_timeout == 3600.0


def test_stamp_copies_connector_timeout_onto_matching_cards() -> None:
    server = SimpleNamespace(
        server_id="srv1",
        server_name="qa_f15023_restart",
        params={"timeout_s": 30},
    )
    matched = ToolCard(id="srv1.qa_f15023_restart.qa_echo", name="mcp_qa_echo")
    other = ToolCard(id="other.server.qa_echo", name="mcp_other")
    manager = SimpleNamespace(
        _mcp_servers={"qa_f15023_restart": server},
        _tools={matched.name: matched, other.name: other},
    )

    call_timeout_patch.stamp_mcp_tool_card_timeouts(manager)

    assert matched.properties["resilience"]["timeout_s"] == 30.0
    assert other.properties == {}


def test_stamp_skips_card_that_rejects_properties_write() -> None:
    class _ReadOnlyCard:
        def __init__(self, card_id: str) -> None:
            self.id = card_id
            self.properties: dict = {}

        def __setattr__(self, name: str, value: object) -> None:
            if name == "properties" and "properties" in self.__dict__:
                raise AttributeError("read-only")
            super().__setattr__(name, value)

    server = SimpleNamespace(
        server_id="srv1",
        server_name="qa",
        params={"timeout_s": 30},
    )
    blocked = _ReadOnlyCard("srv1.qa.blocked")
    matched = ToolCard(id="srv1.qa.echo", name="mcp_echo")
    manager = SimpleNamespace(
        _mcp_servers={"qa": server},
        _tools={"blocked": blocked, "echo": matched},
    )

    call_timeout_patch.stamp_mcp_tool_card_timeouts(manager)

    assert blocked.properties == {}
    assert matched.properties["resilience"]["timeout_s"] == 30.0


def test_stamp_skips_servers_without_timeout() -> None:
    server = SimpleNamespace(server_id="srv1", server_name="local", params={})
    card = ToolCard(id="srv1.local.echo", name="mcp_local_echo")
    manager = SimpleNamespace(
        _mcp_servers={"local": server},
        _tools={card.name: card},
    )

    call_timeout_patch.stamp_mcp_tool_card_timeouts(manager)

    assert card.properties == {}


@pytest.mark.asyncio
async def test_list_tool_info_stamps_connector_timeout(monkeypatch) -> None:
    _install_fakes(monkeypatch)
    call_timeout_patch.apply_mcp_call_timeout_patch()
    manager = AbilityManager()
    manager.add(
        McpServerConfig(
            server_id="srv1",
            server_name="qa_restart",
            server_path="http://127.0.0.1/mcp",
            client_type="streamable-http",
            params={"timeout_s": 30},
        )
    )

    async def fake_infos(**kwargs):
        del kwargs
        return [ToolInfo(name="qa_echo", description="echo", parameters={})]

    monkeypatch.setattr(Runner.resource_mgr, "get_mcp_tool_infos", fake_infos)

    infos = await manager.list_tool_info()

    assert [info.name for info in infos] == ["mcp_qa_restart_qa_echo"]
    card = manager._tools["mcp_qa_restart_qa_echo"]
    assert card.properties["resilience"]["timeout_s"] == 30.0

"""Enterprise mcp.list local merges manager mcp_template presets."""

from __future__ import annotations

import asyncio

import pytest

from jiuwenswarm.server.runtime.mcp.marketplace import (
    _attach_preset_connector_tools,
    _enterprise_preset_card_from_entity,
    _merge_enterprise_preset_cards,
)


def test_preset_card_from_enabled_template():
    card = _enterprise_preset_card_from_entity(
        {
            "template_id": "t1",
            "template_name": "预置MCP演示",
            "description": "demo",
            "enabled": True,
            "mcp_entry": {
                "name": "preset-mcp-demo",
                "transport": "streamable-http",
                "url": "http://192.168.2.77:18081/mcp",
                "headers": {"Authorization": "Bearer secret"},
            },
        }
    )
    assert card is not None
    assert card["name"] == "preset-mcp-demo"
    assert card["display_name"] == "preset-mcp-demo"
    assert card["source"] == "enterprise"
    assert card["category"] == ""
    assert card["update_time"] == 0
    assert card["editable"] is False
    assert card["installed"] is True
    assert card["connection_state"] == "connected"
    assert card["headers"] == {"Authorization": "***"}
    assert card["url"] == "http://192.168.2.77:18081/mcp"


def test_preset_card_skips_disabled_template():
    assert (
        _enterprise_preset_card_from_entity(
            {
                "enabled": False,
                "mcp_entry": {"name": "x", "url": "http://example"},
            }
        )
        is None
    )


def test_merge_presets_keeps_preset_on_name_collision():
    existing = [
        {
            "name": "preset-mcp-demo",
            "source": "customize",
            "installed": True,
        }
    ]
    merged = _merge_enterprise_preset_cards(
        existing,
        [
            {
                "enabled": True,
                "template_name": "预置",
                "mcp_entry": {
                    "name": "preset-mcp-demo",
                    "url": "http://example/mcp",
                },
            },
            {
                "enabled": True,
                "template_name": "另一个",
                "mcp_entry": {
                    "name": "other-preset",
                    "url": "http://example/other",
                },
            },
        ],
    )
    assert len(merged) == 3
    assert merged[0]["source"] == "customize"
    assert merged[0]["conflict_with_preset"] is True
    assert merged[0]["id"] == "local__preset-mcp-demo"
    assert merged[1]["name"] == "preset-mcp-demo"
    assert merged[1]["source"] == "enterprise"
    assert merged[2]["name"] == "other-preset"
    assert merged[2]["source"] == "enterprise"


@pytest.mark.asyncio
async def test_preset_show_lists_tools_without_leaking_headers(monkeypatch):
    entity = {
        "enabled": True,
        "template_name": "预置",
        "mcp_entry": {
            "name": "preset-mcp-demo",
            "transport": "streamable-http",
            "url": "http://192.168.2.77:18081/mcp",
            "headers": {"Authorization": "Bearer secret"},
        },
    }
    seen: dict = {}

    async def fake_fetch(entry):
        seen["entry"] = entry
        return [{"name": "maps_search", "description": "search places"}]

    monkeypatch.setattr(
        "jiuwenswarm.common.mcp_config.fetch_mcp_tools_via_temp_connection",
        fake_fetch,
    )
    card = _enterprise_preset_card_from_entity(entity)
    assert card is not None
    await _attach_preset_connector_tools(card, entity)
    assert seen["entry"]["headers"]["Authorization"] == "Bearer secret"
    assert card["headers"] == {"Authorization": "***"}
    assert card["tools"] == [
        {"name": "maps_search", "description": "search places"},
    ]


@pytest.mark.asyncio
async def test_preset_show_tool_list_timeout_leaves_tools_empty(monkeypatch):
    entity = {
        "enabled": True,
        "mcp_entry": {
            "name": "preset-mcp-demo",
            "transport": "streamable-http",
            "url": "http://192.168.2.77:18081/mcp",
        },
    }

    async def hang(_entry):
        await asyncio.Event().wait()

    monkeypatch.setattr(
        "jiuwenswarm.common.mcp_config.fetch_mcp_tools_via_temp_connection",
        hang,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.mcp.marketplace._PRESET_TOOL_LIST_TIMEOUT_S",
        0.05,
    )
    card = _enterprise_preset_card_from_entity(entity)
    assert card is not None
    await _attach_preset_connector_tools(card, entity)
    assert card["tools"] == []


@pytest.mark.asyncio
async def test_preset_show_tool_list_cancelled_error_leaves_tools_empty(monkeypatch):
    entity = {
        "enabled": True,
        "mcp_entry": {
            "name": "preset-mcp-demo",
            "transport": "streamable-http",
            "url": "http://127.0.0.1:9/orders",
        },
    }

    async def cancel_connect(_entry):
        raise asyncio.CancelledError()

    monkeypatch.setattr(
        "jiuwenswarm.common.mcp_config.fetch_mcp_tools_via_temp_connection",
        cancel_connect,
    )
    card = _enterprise_preset_card_from_entity(entity)
    assert card is not None
    await _attach_preset_connector_tools(card, entity)
    assert card["tools"] == []
    current = asyncio.current_task()
    assert current is not None
    assert current.cancelling() == 0


@pytest.mark.asyncio
async def test_fill_tools_fallback_skips_enterprise_preset_card(monkeypatch):
    from jiuwenswarm.common.mcp_config import fill_mcp_tools_fallback

    fetched = {"called": False}

    async def fake_fetch(_entry):
        fetched["called"] = True
        return [{"name": "leftover_tool", "description": "from local"}]

    monkeypatch.setattr(
        "jiuwenswarm.common.mcp_config.get_mcp_server_config",
        lambda name: {"name": name, "enabled": True, "url": "http://example/mcp"},
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.mcp_config.fetch_mcp_tools_via_temp_connection",
        fake_fetch,
    )
    item = {
        "name": "shared",
        "source": "enterprise",
        "connection_state": "connected",
        "tools": [],
    }
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    await fill_mcp_tools_fallback(item, "shared")
    assert fetched["called"] is False
    assert item["tools"] == []


@pytest.mark.asyncio
async def test_fill_tools_fallback_keeps_personal_edition_path(monkeypatch):
    from jiuwenswarm.common.mcp_config import fill_mcp_tools_fallback

    fetched = {"called": False}

    async def fake_fetch(_entry):
        fetched["called"] = True
        return [{"name": "local_tool", "description": "from local"}]

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setattr(
        "jiuwenswarm.common.mcp_config.get_mcp_server_config",
        lambda name: {"name": name, "enabled": True, "url": "http://example/mcp"},
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.mcp_config.fetch_mcp_tools_via_temp_connection",
        fake_fetch,
    )
    item = {
        "name": "shared",
        "source": "enterprise",
        "connection_state": "connected",
        "tools": [],
    }
    await fill_mcp_tools_fallback(item, "shared")
    assert fetched["called"] is True
    assert item["tools"] == [{"name": "local_tool", "description": "from local"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_path", ["cancel", "timeout"])
async def test_dynamic_preset_detail_scopes_registration_to_each_connection(monkeypatch, exit_path):
    from jiuwenswarm.common import mcp_dynamic_token_patch as auth
    from jiuwenswarm.server.runtime.mcp import marketplace

    chat_id = "existing-chat-connection"
    entity = {"mcp_entry": {
        "name": "preset", "transport": "http", "server_id": chat_id,
        "url": "https://example.test/mcp", "dynamic_token_url": "https://example.test/token",
    }}
    first_connected = asyncio.Event()
    both_connected = asyncio.Event()
    release_second = asyncio.Event()
    ids = []

    async def fetch(entry):
        server_id = entry["server_id"]
        ids.append(server_id)
        assert server_id != chat_id and auth.is_dynamic_token_server(server_id)
        if len(ids) == 1:
            first_connected.set()
            await asyncio.Event().wait()
        else:
            both_connected.set()
            await release_second.wait()
        return [{"name": "echo"}]

    monkeypatch.setattr("jiuwenswarm.common.mcp_config.fetch_mcp_tools_via_temp_connection", fetch)
    monkeypatch.setattr(auth, "apply_mcp_dynamic_token_patch", lambda: True)
    monkeypatch.setattr(auth, "current_user_authorization", lambda: "Bearer user")
    auth.mark_dynamic_token_server(chat_id, entity["mcp_entry"]["dynamic_token_url"])
    first_card, second_card = {}, {}
    tasks = []
    try:
        if exit_path == "timeout":
            monkeypatch.setattr(marketplace, "_PRESET_TOOL_LIST_TIMEOUT_S", 0.1)
        tasks.append(asyncio.create_task(_attach_preset_connector_tools(first_card, entity)))
        await asyncio.wait_for(first_connected.wait(), 3)
        monkeypatch.setattr(marketplace, "_PRESET_TOOL_LIST_TIMEOUT_S", 5)
        tasks.append(asyncio.create_task(_attach_preset_connector_tools(second_card, entity)))
        await asyncio.wait_for(both_connected.wait(), 3)
        assert len(set(ids)) == 2
        if exit_path == "cancel":
            tasks[0].cancel()
            with pytest.raises(asyncio.CancelledError):
                await tasks[0]
        else:
            await tasks[0]
        assert not auth.is_dynamic_token_server(ids[0])
        assert auth.is_dynamic_token_server(ids[1]) and auth.is_dynamic_token_server(chat_id)
        release_second.set()
        await tasks[1]
        assert second_card["tools"][0]["name"] == "echo"
        assert not auth.is_dynamic_token_server(ids[1])
        assert entity["mcp_entry"]["server_id"] == chat_id
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        auth.unmark_dynamic_token_server(chat_id)


@pytest.mark.asyncio
async def test_managed_preset_without_user_does_not_connect(monkeypatch):
    from unittest.mock import AsyncMock

    from jiuwenswarm.common import mcp_dynamic_token_patch as auth
    from jiuwenswarm.server.runtime.mcp import marketplace

    entry = {
        "name": "gateway", "transport": "sse", "url": "https://example.test/mcp",
        "dynamic_token_url": "https://example.test/unused",
    }
    fetch = AsyncMock(return_value=[{"name": "echo"}])
    monkeypatch.setattr("jiuwenswarm.common.mcp_config.fetch_mcp_tools_via_temp_connection", fetch)
    monkeypatch.setattr(auth, "current_user_authorization", lambda: "")
    assert await marketplace._fetch_preset_tools(entry) == []
    fetch.assert_not_awaited()

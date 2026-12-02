"""Enterprise mcp.list local merges manager mcp_template presets."""

from __future__ import annotations

from jiuwenswarm.server.runtime.mcp.marketplace import (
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
    assert card["source"] == "preset"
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


def test_merge_presets_skips_name_collision():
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
    assert len(merged) == 2
    assert merged[0]["source"] == "customize"
    assert merged[1]["name"] == "other-preset"
    assert merged[1]["source"] == "preset"

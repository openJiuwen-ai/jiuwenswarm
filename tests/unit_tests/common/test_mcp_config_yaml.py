"""Regression tests for reading MCP servers from config.yaml."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from jiuwenswarm.common import config, external_providers


@pytest.fixture
def connected_mcp(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    entry = {"name": "connected", "transport": "sse", "url": "http://127.0.0.1:8000/sse"}
    state = Mock()
    state.list_connected_mcps.return_value = [{"name": entry["name"]}]
    state.record_to_mcp_entry.return_value = entry
    registry = Mock()
    registry.is_stale_marketplace_record.return_value = False
    providers = {"mcp_state": state, "mcp_registry": registry}
    monkeypatch.setattr(external_providers, "provider", providers.__getitem__)
    return entry


@pytest.mark.parametrize(
    "contents",
    ["mcp: {}\n", "mcp:\n  servers:\n", "mcp:\n  servers: null\n", "mcp:\n  servers: []\n", "mcp:\n  servers: 7\n"],
    ids=["missing", "blank", "null", "empty-list", "scalar"],
)
def test_empty_yaml_server_list_preserves_connected_mcp(
    contents: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    connected_mcp: dict[str, str],
) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(contents, encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_YAML_PATH", path)

    assert config.get_mcp_servers() == [connected_mcp]
    assert config.get_config_yaml_mcp_servers() == []


def test_yaml_servers_merge_with_connected_mcp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    connected_mcp: dict[str, str],
) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(
        "mcp:\n  servers:\n    - name: connected\n    - ignored\n    - name: local\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "CONFIG_YAML_PATH", path)

    assert config.get_config_yaml_mcp_servers() == [{"name": "connected"}, {"name": "local"}]
    assert config.get_mcp_servers() == [{"name": "local"}, connected_mcp]

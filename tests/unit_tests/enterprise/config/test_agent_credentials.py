"""Stale private fields must not reach the effective configuration."""
from copy import deepcopy
from types import SimpleNamespace

import pytest


def _request(agent_id="agent-a", config_id="config", runtime_id="runtime-a"):
    return SimpleNamespace(metadata={"routing": {"bot_id": "resource"}, "agent_identity": {
        "agent_id": agent_id, "agent_template_id": config_id, "runtime_template_id": runtime_id,
    }})


@pytest.mark.asyncio
async def test_legacy_credentials_are_filtered_without_using_agent_identity(monkeypatch):
    from jiuwenswarm.enterprise.config.effective import loader

    custom = [{"client_id": "ordinary", "client_secret": "ordinary-data", "timeout": 30}]
    row = {"template_id": "config", "template_ref": {"mcp": ["mcp"]},
           "data": {"custom_config": custom}}

    async def list_records(table, *, filters):
        if table == "instance_agent_resource":
            return [{"resource_id": "resource", "ref_template_id": "config"}]
        assert table == "agent_template" and filters["template_id"] == "config"
        return [deepcopy(row)]

    async def entities(slot, template_ids):
        return [{"template_id": "mcp"}]

    monkeypatch.setattr(loader, "is_enterprise", lambda: True)
    monkeypatch.setattr(loader.db_queries, "list_records", list_records)
    monkeypatch.setattr(loader, "_fetch_slot_entities", entities)
    loader.invalidate_enterprise_config_caches()
    try:
        row["data"]["managed_agent_clients"] = {
            "agent-a": {"client_id": "agent-a", "client_secret": "legacy", "runtime_template_id": "runtime-a"},
        }
        before = deepcopy(row)
        for agent_id in ("agent-a", None):
            loaded = await loader.load_effective_enterprise_config(_request(agent_id), [loader.TemplateRefSlot.MCP])
            assert loaded.agent_template["data"] == {"custom_config": custom}
            assert row == before
            assert not hasattr(loaded, "agent_client_credentials")
            assert "legacy" not in repr(loaded)
    finally:
        loader.invalidate_enterprise_config_caches()

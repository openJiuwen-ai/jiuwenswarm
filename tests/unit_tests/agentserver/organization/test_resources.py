# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from types import SimpleNamespace

import pytest

from jiuwenswarm.server.runtime import distributed_organization as resources, organization_nodes as nodes


def test_session_keeps_its_saved_organization_mode(settings_for, monkeypatch):
    settings = settings_for()
    assert settings.configuration_id == settings_for("b").configuration_id
    old = {"session_id": "old"}
    saved = {"session_id": "new", "organization_runtime": {
        "mode": "distributed", "configuration_id": settings.configuration_id,
    }}
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        {"old": old, "new": saved}.get,
    )
    monkeypatch.setattr(resources, "_current", SimpleNamespace(
        configuration_id=settings.configuration_id, settings=settings,
    ))
    assert not resources.session_uses_distributed_org("old")
    assert resources.session_uses_distributed_org("new")
    monkeypatch.setattr(resources, "_current", None)
    with pytest.raises(ValueError, match="unavailable"):
        resources.session_uses_distributed_org("new")


@pytest.mark.asyncio
async def test_multiple_nodes_require_gateway(settings_for, monkeypatch):
    monkeypatch.delenv("JIUWEN_ORG_GATEWAY_NODE", raising=False)
    with pytest.raises(ValueError, match="JIUWEN_ORG_GATEWAY_NODE"):
        await nodes.OrganizationNodes.start(SimpleNamespace(settings=settings_for()), {})


@pytest.mark.asyncio
async def test_missing_core_support_only_blocks_distributed_mode(settings_for, monkeypatch):
    from openjiuwen.agent_teams import organization

    monkeypatch.delattr(organization, "OrgTurnRoutes", raising=False)
    assert resources.OrganizationSettings.from_config({}) is None
    with pytest.raises(RuntimeError, match="OrgTurnRoutes"):
        await resources.OrganizationResources.start(settings_for())

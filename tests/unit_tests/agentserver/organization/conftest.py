# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.server.runtime import distributed_organization as resources, organization_nodes as nodes


def _settings(root, local="a"):
    return resources.OrganizationSettings.from_config({"organization": {
        "mode": "distributed", "node_id": local,
        "storage": {"connection_string": "postgresql+asyncpg://org:secret@localhost/org"},
        "workspace": {"root_path": str(root)},
        "transport": {"broker_node_id": "a", "pubsub_publish_addr": "tcp://localhost:19556",
                      "pubsub_subscribe_addr": "tcp://localhost:19557"},
        "nodes": {"a": {"endpoint": "https://a.test:8443"}, "b": {"endpoint": "https://b.test:8443"}},
        "expert_group_nodes": {"research": "b"},
    }})


@pytest.fixture
def settings_for(tmp_path):
    return partial(_settings, tmp_path)


@pytest.fixture
def pair(tmp_path, monkeypatch):
    pytest.importorskip("openjiuwen.agent_teams.organization.turn_routes")
    from openjiuwen.agent_teams.organization import OrgTeamPlacementState
    metadata = {"team_name": "leader", "user_id": "u"}
    owner = SimpleNamespace(node_id="a", state=OrgTeamPlacementState.READY)
    child = SimpleNamespace(session_id="s", organization_id="org", node_id="b", team_id="expert",
                            agent_group_name="research", state=OrgTeamPlacementState.READY)
    spec = SimpleNamespace(owner_team_id="leader", organization_id="org", leaders=[child])
    placements = SimpleNamespace(get=AsyncMock(side_effect={"leader": owner, "expert": child}.get))
    services = []
    for name in ("a", "b"):
        node = nodes.OrganizationNodes.__new__(nodes.OrganizationNodes)
        node.settings = _settings(tmp_path, name)
        node.resources = SimpleNamespace(configuration_id=node.settings.configuration_id)
        node._tokens = {"a": "a-token", "b": "b-token"}
        node._owner = AsyncMock(return_value=(SimpleNamespace(placements=placements), spec))
        node._runtime = SimpleNamespace(interact=AsyncMock(return_value=True),
                                        pool=SimpleNamespace(get=AsyncMock(return_value=None)))
        node._locks = {}
        node.org = spec
        services.append(node)
    a, b = services
    return a, b, []

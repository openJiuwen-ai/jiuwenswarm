# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Pin the shared gateway route the team-edit REST mapping depends on."""

from jiuwenswarm.common.schema.expert_http_routes import expert_http_routes


def test_agent_groups_update_route_is_published_by_pinned_gateway() -> None:
    # The web transport maps agent_groups.update to PATCH /agent-groups/{id};
    # the pinned agent-gateway must publish the identical route through the
    # same accessor http_dispatch consumes, otherwise the mapped request has
    # no server-side receiver on Gateway/AgentServer.
    assert (
        "agent_groups.update",
        "PATCH",
        "/agent-groups/{id}",
    ) in expert_http_routes()

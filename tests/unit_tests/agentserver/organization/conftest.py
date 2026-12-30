# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from functools import partial

import pytest

from jiuwenswarm.server.runtime import distributed_organization as resources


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

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Local Gateway clients for handler tests."""

from agent_gateway.southbound.client import SouthboundAgentClient
from agent_gateway.southbound.orchestration.static.client import build_static_client


def offline_local_client() -> SouthboundAgentClient:
    """Build a shared-directory client without starting its transport."""
    return build_static_client("ws://127.0.0.1:0", shared_directory_layout=True)

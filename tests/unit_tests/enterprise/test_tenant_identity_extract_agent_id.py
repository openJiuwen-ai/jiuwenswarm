# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``extract_agent_id`` resolves the user-facing agent_id for quota matching.

issue #7427 / CR-11164-01: ``extract_agent_id`` must prefer the display identity
(``metadata.agent_identity.agent_id``, set by gateway from
``X-Agent-Identity-Id`` header) which carries the agent_name that quota
``agent_id in ('...')`` expressions match against. Falls back to
``metadata.routing.agent_id`` when the display identity is absent.

The top-level ``metadata.agent_id`` carries an MD5-hashed invoke id (gateway
``X-Agent-Id`` header), NOT the agent_name — it must not be read.
"""

from __future__ import annotations

from types import SimpleNamespace

from jiuwenswarm.common.request_identity import apply_routing_metadata
from jiuwenswarm.enterprise.tenant.tenant_identity import extract_agent_id


def _request(metadata: dict) -> SimpleNamespace:
    return SimpleNamespace(metadata=metadata)


def test_extract_prefers_display_identity():
    """Display identity (metadata.agent_identity.agent_id) is preferred (CR-11164-01).

    In real deployments metadata.routing does NOT carry agent_id; the display
    identity is the sole channel carrying the user-facing agent_id.
    """
    meta = apply_routing_metadata(
        {"agent_identity": {"agent_id": "agent-1"}},
        {"user_id": "u1", "group_id": "g1", "bot_id": "b1"},
    )
    assert extract_agent_id(_request(meta)) == "agent-1"


def test_extract_display_identity_wins_over_routing():
    """Display identity takes priority when both are present (CR-11164-01).

    routing.agent_id carries an MD5-hashed invoke id, not the agent_name.
    """
    meta = apply_routing_metadata(
        {"agent_identity": {"agent_id": "agent-display"}},
        {"user_id": "u1", "group_id": "g1", "bot_id": "b1", "agent_id": "02966e09hash"},
    )
    assert extract_agent_id(_request(meta)) == "agent-display"


def test_extract_falls_back_to_routing_agent_id():
    """Routing agent_id is used when display identity is absent (CR-11164-01)."""
    meta = apply_routing_metadata(
        {}, {"user_id": "u1", "group_id": "g1", "bot_id": "b1", "agent_id": "agent-1"},
    )
    assert extract_agent_id(_request(meta)) == "agent-1"


def test_extract_display_identity_empty_falls_back_to_routing():
    """Empty display identity falls back to routing.agent_id (CR-11164-01)."""
    meta = apply_routing_metadata(
        {"agent_identity": {"agent_id": ""}},
        {"user_id": "u1", "group_id": "g1", "bot_id": "b1", "agent_id": "agent-1"},
    )
    assert extract_agent_id(_request(meta)) == "agent-1"


def test_extract_ignores_top_level_agent_id():
    """Top-level metadata.agent_id (MD5-hashed invoke id) must not be read."""
    req = _request({"agent_id": "evil-1", "user_id": "u1"})
    assert extract_agent_id(req) == ""


def test_extract_returns_empty_when_absent():
    """Empty string when neither display identity nor routing carries agent_id."""
    meta = apply_routing_metadata(
        {}, {"user_id": "u1", "group_id": "g1", "bot_id": "b1"},
    )
    assert extract_agent_id(_request(meta)) == ""


def test_extract_handles_non_dict_agent_identity():
    """Non-dict metadata.agent_identity is treated as absent."""
    meta = apply_routing_metadata(
        {"agent_identity": "not-a-dict"},
        {"user_id": "u1", "group_id": "g1", "bot_id": "b1", "agent_id": "agent-1"},
    )
    assert extract_agent_id(_request(meta)) == "agent-1"

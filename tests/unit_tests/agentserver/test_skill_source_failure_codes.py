# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host-side mapping of provider failures to source error codes (#5535)."""

from __future__ import annotations

from jiuwenswarm.extensions.swarm_skill_hub.provider import SkillSourcePayloadError
from jiuwenswarm.server.runtime.skill.source_registry import source_failure_code


def test_invalid_payload_keeps_its_response_code() -> None:
    """An answered-but-broken source must not read as an unreachable source."""
    error = SkillSourcePayloadError("SwarmSkillHub item 缺少 asset_id/latest_version/name")

    assert source_failure_code(error) == "source_response_invalid"


def test_untagged_failure_still_reports_source_unavailable() -> None:
    assert source_failure_code(RuntimeError("connection refused")) == "source_unavailable"


def test_blank_tag_falls_back_to_source_unavailable() -> None:
    error = RuntimeError("untyped")
    error.skill_source_code = "   "  # type: ignore[attr-defined]

    assert source_failure_code(error) == "source_unavailable"

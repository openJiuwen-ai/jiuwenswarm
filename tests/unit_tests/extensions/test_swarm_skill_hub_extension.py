# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""SwarmSkillHub default source registration by product edition."""

from __future__ import annotations

import pytest

from jiuwenswarm.extensions.swarm_skill_hub.extension import (
    SwarmSkillHubSourceExtension,
    default_source_config_from_env,
)


def test_personal_edition_keeps_builtin_default_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    config = SwarmSkillHubSourceExtension().default_source_config()
    expected = default_source_config_from_env()
    assert config is not None
    assert config.source_id == expected.source_id
    assert config.provider_type == expected.provider_type
    assert config.endpoint_ref == expected.endpoint_ref


def test_enterprise_edition_disables_builtin_default_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    assert SwarmSkillHubSourceExtension().default_source_config() is None

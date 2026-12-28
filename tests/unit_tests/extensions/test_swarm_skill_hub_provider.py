# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""SwarmSkillHub provider search mapping guards."""

from __future__ import annotations

from typing import Any

import pytest

from jiuwenswarm.extensions.sdk.skill_source import (
    InstalledArtifact,
    ProviderInvocationContext,
    SkillRef,
    SkillSearchRequest,
)
from jiuwenswarm.extensions.swarm_skill_hub.provider import (
    SwarmSkillHubProvider,
    SwarmSkillHubResponseError,
)


def _context() -> ProviderInvocationContext:
    return ProviderInvocationContext(request_id="req-1")


def _plugin(**overrides: Any) -> dict[str, Any]:
    item = {
        "asset_id": "demo-skill",
        "name": "Demo Skill",
        "latest_version_id": "1.2.3",
        "latest_version": "1.2.3",
    }
    item.update(overrides)
    return item


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("versions", "expected"),
    [
        (None, ()),
        ("1.2.3", ()),
        ({"version_id": "1.2.3"}, ()),
        ([], ()),
        ([{"version_id": "1.0.0"}, {"version": "1.1.0"}, "2.0.0", "", None], ("1.0.0", "1.1.0", "2.0.0")),
    ],
)
async def test_search_tolerates_null_or_non_list_versions(
    versions: Any,
    expected: tuple[str, ...],
) -> None:
    provider = SwarmSkillHubProvider(base_url="https://example.invalid")

    async def _fake_get_data(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        del path, params
        return {"items": [_plugin(versions=versions)], "total": 1}

    provider._get_data = _fake_get_data  # type: ignore[method-assign]
    result = await provider.search(SkillSearchRequest(page=1, page_size=20), _context())
    assert len(result.items) == 1
    assert result.items[0].all_versions == expected


@pytest.mark.asyncio
async def test_search_missing_required_field_is_source_response_invalid() -> None:
    provider = SwarmSkillHubProvider(base_url="https://example.invalid")

    async def _fake_get_data(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        del path, params
        return {"items": [_plugin(asset_id="", latest_version_id="")], "total": 1}

    provider._get_data = _fake_get_data  # type: ignore[method-assign]
    with pytest.raises(SwarmSkillHubResponseError) as exc_info:
        await provider.search(SkillSearchRequest(page=1, page_size=20), _context())
    assert exc_info.value.code == "source_response_invalid"


@pytest.mark.asyncio
async def test_get_artifact_missing_download_url_is_descriptor_invalid() -> None:
    provider = SwarmSkillHubProvider(base_url="https://example.invalid")

    async def _fake_get_data(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        del path, params
        return {"checksum_sha256": "a" * 64}

    provider._get_data = _fake_get_data  # type: ignore[method-assign]
    with pytest.raises(SwarmSkillHubResponseError) as exc_info:
        await provider.get_artifact(
            SkillRef(provider.source_id, "demo-skill"),
            "1.0.0",
            _context(),
        )
    assert exc_info.value.code == "artifact_descriptor_invalid"


def _installed(version_id: str = "v1") -> InstalledArtifact:
    provider = SwarmSkillHubProvider(base_url="https://example.invalid")
    return InstalledArtifact(
        source_id=provider.source_id,
        skill_id="demo-skill",
        version_id=version_id,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("plugin_fields", "expected_status", "expected_update"),
    [
        ({"accessible": True, "downloadable": True}, "available", True),
        ({"downloadable": True}, "available", True),
        ({"accessible": True, "downloadable": False}, "not_downloadable", False),
        ({"accessible": False, "downloadable": False}, "no_access", False),
        ({"accessible": "false", "downloadable": "true"}, "no_access", False),
    ],
)
async def test_check_updates_classifies_downloadable(
    plugin_fields: dict[str, Any],
    expected_status: str,
    expected_update: bool,
) -> None:
    provider = SwarmSkillHubProvider(base_url="https://example.invalid")

    async def _fake_get_data(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        del path, params
        return {
            "items": [
                _plugin(
                    latest_version_id="v2",
                    latest_version="2.0.0",
                    **plugin_fields,
                )
            ],
            "total": 1,
        }

    provider._get_data = _fake_get_data  # type: ignore[method-assign]
    statuses = await provider.check_updates([_installed()], _context())
    assert len(statuses) == 1
    status = statuses[0]
    assert status.latest_version_id == "v2"
    assert status.remote_status == expected_status
    assert status.has_update is expected_update
    if "accessible" in plugin_fields:
        assert status.accessible is (expected_status != "no_access")

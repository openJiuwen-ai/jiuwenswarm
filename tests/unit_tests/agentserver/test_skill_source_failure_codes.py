# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Invalid provider payloads must be reported as source_response_invalid (#5535)."""

from __future__ import annotations

from typing import Any

import pytest

from jiuwenswarm.extensions.sdk.skill_source import (
    ProviderInvocationContext,
    SkillSearchRequest,
)
from jiuwenswarm.extensions.swarm_skill_hub.provider import (
    SwarmSkillHubProvider,
    SwarmSkillHubResponseError,
)
from jiuwenswarm.server.runtime.skill.source_registry import source_failure_code


def _context() -> ProviderInvocationContext:
    return ProviderInvocationContext(request_id="req-1")


def test_invalid_payload_code_is_kept() -> None:
    error = SwarmSkillHubResponseError("source_response_invalid", "bad payload")
    assert source_failure_code(error) == "source_response_invalid"


def test_unreachable_and_foreign_codes_fall_back() -> None:
    class HttpError(Exception):
        code = 502

    assert source_failure_code(RuntimeError("connect timeout")) == "source_unavailable"
    assert source_failure_code(HttpError("bad gateway")) == "source_unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"items": "not-a-list"},
        {"items": ["not-an-object"]},
    ],
)
async def test_malformed_search_payload_reports_source_response_invalid(payload: dict[str, Any]) -> None:
    provider = SwarmSkillHubProvider(base_url="https://example.invalid")

    async def _fake_get_data(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        del path, params
        return payload

    provider._get_data = _fake_get_data  # type: ignore[method-assign]
    with pytest.raises(SwarmSkillHubResponseError) as exc_info:
        await provider.search(SkillSearchRequest(page=1, page_size=20), _context())
    assert exc_info.value.code == "source_response_invalid"
    assert source_failure_code(exc_info.value) == "source_response_invalid"

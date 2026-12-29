# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Enterprise skill plaza loads the current Agent source_config before listing."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.agent_adapter.management_requests import ManagementRequests
from jiuwenswarm.server.runtime.skill.enterprise_source_sync import (
    enterprise_skill_sources_to_apply,
    ensure_enterprise_skill_sources_for_request,
    source_entries_from_source_config,
)
from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager


def _request() -> AgentRequest:
    return AgentRequest(
        request_id="plaza-1",
        channel_id="web",
        session_id="sess-1",
        req_method=ReqMethod.SKILLS_SOURCE_PROVIDERS,
        params={},
        metadata={"routing": {"bot_id": "bot-1", "user_id": "user-1"}},
    )


def test_source_entries_from_source_config_filters_skill_kind() -> None:
    rows = [
        {"kind": "connector", "enabled": True, "source_entry": {"source_id": "mcp"}},
        {
            "kind": "skill",
            "enabled": True,
            "source_entry": {"source_id": "swarmskillhub"},
        },
        {"kind": "skill", "enabled": False, "source_entry": {"source_id": "off"}},
    ]
    assert source_entries_from_source_config(rows, "skill") == [
        {"source_id": "swarmskillhub"}
    ]
    assert source_entries_from_source_config(None, "skill") is None
    assert source_entries_from_source_config(rows, "missing") is None


def test_enterprise_skill_sources_to_apply_clears_when_slot_absent() -> None:
    loaded = SimpleNamespace(source_config=None, template_ref={"default_model": ["m1"]})
    assert enterprise_skill_sources_to_apply(loaded) == []
    connector_only = SimpleNamespace(
        source_config=[
            {"kind": "connector", "enabled": True, "source_entry": {"source_id": "mcp"}}
        ],
        template_ref={"source_config": ["mcp-src"]},
    )
    assert enterprise_skill_sources_to_apply(connector_only) == []
    missing_entities = SimpleNamespace(
        source_config=None,
        template_ref={"source_config": ["swarmskillhub"]},
    )
    assert enterprise_skill_sources_to_apply(missing_entities) is None
    assert enterprise_skill_sources_to_apply(None) is None


@pytest.mark.asyncio
async def test_personal_edition_skips_enterprise_source_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    load = AsyncMock()
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.loader.load_effective_enterprise_config",
        load,
    )
    manager = MagicMock()
    manager.apply_skill_source_configs = AsyncMock()

    await ensure_enterprise_skill_sources_for_request(manager, _request())

    load.assert_not_awaited()
    manager.apply_skill_source_configs.assert_not_awaited()


@pytest.mark.asyncio
async def test_enterprise_plaza_applies_loaded_skill_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    entry = {"source_id": "swarmskillhub", "provider_type": "swarmskillhub"}
    loaded = SimpleNamespace(
        source_config=[{"kind": "skill", "enabled": True, "source_entry": entry}],
        template_ref={"source_config": ["swarmskillhub"]},
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.loader.load_effective_enterprise_config",
        AsyncMock(return_value=loaded),
    )
    manager = MagicMock()
    manager.apply_skill_source_configs = AsyncMock()

    await ensure_enterprise_skill_sources_for_request(manager, _request())

    manager.apply_skill_source_configs.assert_awaited_once_with(
        [{"custom_config": {"skill_sources": [entry]}}]
    )


@pytest.mark.asyncio
async def test_enterprise_plaza_leaves_registry_when_config_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.loader.load_effective_enterprise_config",
        AsyncMock(return_value=None),
    )
    manager = MagicMock()
    manager.apply_skill_source_configs = AsyncMock()

    await ensure_enterprise_skill_sources_for_request(manager, _request())

    manager.apply_skill_source_configs.assert_not_awaited()


@pytest.mark.asyncio
async def test_enterprise_plaza_clears_registry_when_skill_slot_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    loaded = SimpleNamespace(
        source_config=None,
        template_ref={"default_model": ["m1"]},
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.loader.load_effective_enterprise_config",
        AsyncMock(return_value=loaded),
    )
    manager = MagicMock()
    manager.apply_skill_source_configs = AsyncMock()

    await ensure_enterprise_skill_sources_for_request(manager, _request())

    manager.apply_skill_source_configs.assert_awaited_once_with(
        [{"custom_config": {"skill_sources": []}}]
    )


@pytest.mark.asyncio
async def test_enterprise_plaza_leaves_registry_when_slot_entities_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    loaded = SimpleNamespace(
        source_config=None,
        template_ref={"source_config": ["swarmskillhub"]},
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.loader.load_effective_enterprise_config",
        AsyncMock(return_value=loaded),
    )
    manager = MagicMock()
    manager.apply_skill_source_configs = AsyncMock()

    await ensure_enterprise_skill_sources_for_request(manager, _request())

    manager.apply_skill_source_configs.assert_not_awaited()


@pytest.mark.asyncio
async def test_skills_source_providers_loads_enterprise_sources_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    ensure = AsyncMock()
    host = SimpleNamespace()
    host._skill_manager = MagicMock()
    host._skill_manager.ensure_enterprise_skill_sources = ensure
    host._skill_manager.handle_skills_source_providers = AsyncMock(
        return_value={"success": True, "providers": []}
    )
    request = _request()

    response = await ManagementRequests(host)._handle_skills_request(request)

    assert response is not None
    assert response.ok is True
    ensure.assert_awaited_once_with(request)
    host._skill_manager.handle_skills_source_providers.assert_awaited_once()


@pytest.mark.asyncio
async def test_skills_list_does_not_load_enterprise_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ensure = AsyncMock()
    host = SimpleNamespace()
    host._skill_manager = MagicMock()
    host._skill_manager.ensure_enterprise_skill_sources = ensure
    host._skill_manager.handle_skills_list = AsyncMock(
        return_value={"success": True, "skills": []}
    )
    request = AgentRequest(
        request_id="list-1",
        channel_id="web",
        req_method=ReqMethod.SKILLS_LIST,
        params={},
    )

    response = await ManagementRequests(host)._handle_skills_request(request)

    assert response is not None
    ensure.assert_not_awaited()


def test_apply_skill_source_configs_skips_identical_payload(tmp_path) -> None:
    import asyncio

    manager = SkillManager(workspace_dir=str(tmp_path / "tenant"))
    first = asyncio.run(
        manager.apply_skill_source_configs(
            [{"custom_config": {"skill_sources": []}}]
        )
    )
    second = asyncio.run(
        manager.apply_skill_source_configs(
            [{"custom_config": {"skill_sources": []}}]
        )
    )
    assert first["applied"] is True
    assert second.get("unchanged") is True
    assert second["source_count"] == first["source_count"]

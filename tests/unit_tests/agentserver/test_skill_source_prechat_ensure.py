# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Enterprise skill sources must be visible before the first chat."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions.sdk.skill_source import (
    ArtifactDescriptor,
    ProviderInvocationContext,
    SkillRef,
    SkillSearchRequest,
    SkillSearchResult,
    SkillSourceProvider,
    SourceConfig,
)
from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module
from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager


def _source_request(method: ReqMethod, params: dict | None = None) -> AgentRequest:
    return AgentRequest(
        request_id="req-source-prechat",
        channel_id="web",
        session_id="sess-prechat",
        req_method=method,
        params=params or {},
        is_stream=False,
        metadata={
            "routing": {
                "group_id": "g1",
                "bot_id": "bot-1",
                "user_id": "u1",
            }
        },
    )


def _bound_source_config() -> list[dict]:
    return [
        {
            "kind": "skill",
            "enabled": True,
            "source_entry": {
                "source_id": "sds-flow",
                "provider_type": "swarmskillhub",
                "enabled": True,
            },
        }
    ]


def _disabled_source_config() -> list[dict]:
    return [
        {
            "kind": "skill",
            "enabled": False,
            "source_entry": {
                "source_id": "sds-flow",
                "provider_type": "swarmskillhub",
                "enabled": True,
            },
        }
    ]


def _bound_skill_sources() -> list[dict]:
    return [
        {
            "source_id": "sds-flow",
            "provider_type": "swarmskillhub",
            "enabled": True,
        }
    ]


def _mock_apply(manager: SkillManager, monkeypatch: pytest.MonkeyPatch, *, source_count: int = 1):
    """Stub apply while still recording the fingerprint a real apply would write."""

    async def apply(extension_config):
        raw_sources: list[dict] = []
        present = False
        for record in extension_config or []:
            if not isinstance(record, dict):
                continue
            custom = record.get("custom_config")
            if not isinstance(custom, dict) or "skill_sources" not in custom:
                continue
            present = True
            configured = custom.get("skill_sources") or []
            raw_sources.extend(item for item in configured if isinstance(item, dict))
        if present:
            manager._enterprise_skill_source_fingerprint = (
                manager._skill_sources_fingerprint(raw_sources)
            )
        return {"applied": present, "source_count": source_count}

    mocked = AsyncMock(side_effect=apply)
    monkeypatch.setattr(manager, "apply_skill_source_configs", mocked)
    return mocked


class _StubSkillSourceProvider(SkillSourceProvider):
    def __init__(self, source_id: str):
        self.source_id = source_id
        self.provider_type = "swarmskillhub"
        self.display_name = source_id
        self.capabilities = frozenset({"search", "get_artifact"})

    async def search(
        self,
        request: SkillSearchRequest,
        context: ProviderInvocationContext,
    ) -> SkillSearchResult:
        del request, context
        return SkillSearchResult(items=())

    async def get_artifact(
        self,
        skill_ref: SkillRef,
        version_id: str,
        context: ProviderInvocationContext,
    ) -> ArtifactDescriptor:
        del skill_ref, version_id, context
        raise NotImplementedError


class _StubSkillSourceExtension:
    provider_type = "swarmskillhub"

    def create_provider(self, config: SourceConfig) -> SkillSourceProvider:
        return _StubSkillSourceProvider(config.source_id)


@pytest.mark.asyncio
async def test_ensure_applies_bound_sources_before_chat(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = SkillManager(workspace_dir=str(tmp_path / "tenant"))
    apply = _mock_apply(manager, monkeypatch)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skill_manager.is_enterprise",
        lambda: True,
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.load_effective_enterprise_config",
        AsyncMock(return_value=SimpleNamespace(source_config=_bound_source_config())),
    )

    await manager.ensure_enterprise_skill_sources(
        _source_request(ReqMethod.SKILLS_SOURCE_PROVIDERS)
    )

    apply.assert_awaited_once_with(
        [
            {
                "custom_config": {
                    "skill_sources": [
                        {
                            "source_id": "sds-flow",
                            "provider_type": "swarmskillhub",
                            "enabled": True,
                        }
                    ]
                }
            }
        ]
    )


@pytest.mark.asyncio
async def test_ensure_does_not_reapply_unchanged_sources(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = SkillManager(workspace_dir=str(tmp_path / "tenant"))
    apply = _mock_apply(manager, monkeypatch)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skill_manager.is_enterprise",
        lambda: True,
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.load_effective_enterprise_config",
        AsyncMock(return_value=SimpleNamespace(source_config=_bound_source_config())),
    )
    request = _source_request(ReqMethod.SKILLS_SOURCE_SEARCH, {"source_id": "sds-flow"})

    await manager.ensure_enterprise_skill_sources(request)
    await manager.ensure_enterprise_skill_sources(request)

    apply.assert_awaited_once()


@pytest.mark.asyncio
async def test_ensure_clears_sources_when_skill_kind_disabled(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = SkillManager(workspace_dir=str(tmp_path / "tenant"))
    load = AsyncMock(
        side_effect=[
            SimpleNamespace(source_config=_bound_source_config()),
            SimpleNamespace(source_config=_disabled_source_config()),
            SimpleNamespace(source_config=_disabled_source_config()),
        ]
    )
    apply = _mock_apply(manager, monkeypatch, source_count=0)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skill_manager.is_enterprise",
        lambda: True,
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.load_effective_enterprise_config",
        load,
    )
    request = _source_request(ReqMethod.SKILLS_SOURCE_PROVIDERS)

    await manager.ensure_enterprise_skill_sources(request)
    await manager.ensure_enterprise_skill_sources(request)
    await manager.ensure_enterprise_skill_sources(request)

    assert apply.await_count == 2
    apply.assert_any_await(
        [{"custom_config": {"skill_sources": []}}]
    )


@pytest.mark.asyncio
async def test_ensure_clears_registry_when_skill_kind_absent(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = SkillManager(workspace_dir=str(tmp_path / "tenant"))
    apply = _mock_apply(manager, monkeypatch, source_count=0)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skill_manager.is_enterprise",
        lambda: True,
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.load_effective_enterprise_config",
        AsyncMock(
            return_value=SimpleNamespace(
                source_config=[{"kind": "connector", "enabled": True}],
                template_ref={"source_config": ["mcp-src"]},
            )
        ),
    )

    await manager.ensure_enterprise_skill_sources(
        _source_request(ReqMethod.SKILLS_SOURCE_PROVIDERS)
    )

    apply.assert_awaited_once_with(
        [{"custom_config": {"skill_sources": []}}]
    )


@pytest.mark.asyncio
async def test_ensure_is_noop_outside_enterprise(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = SkillManager(workspace_dir=str(tmp_path / "tenant"))
    load = AsyncMock()
    apply = _mock_apply(manager, monkeypatch)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skill_manager.is_enterprise",
        lambda: False,
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.load_effective_enterprise_config",
        load,
    )

    await manager.ensure_enterprise_skill_sources(
        _source_request(ReqMethod.SKILLS_SOURCE_PROVIDERS)
    )

    load.assert_not_awaited()
    apply.assert_not_awaited()


@pytest.mark.asyncio
async def test_source_list_hydrates_registry_before_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    swarm = interface_module.JiuWenSwarm()
    swarm._skill_manager.ensure_enterprise_skill_sources = AsyncMock()
    swarm._skill_manager.handle_skills_source_providers = AsyncMock(
        return_value={"success": True, "providers": [{"source_id": "sds-flow"}]}
    )
    request = _source_request(ReqMethod.SKILLS_SOURCE_PROVIDERS)

    response = await swarm._handle_skills_request(request)

    assert response is not None
    assert response.ok is True
    swarm._skill_manager.ensure_enterprise_skill_sources.assert_awaited_once_with(request)
    swarm._skill_manager.handle_skills_source_providers.assert_awaited_once()


@pytest.mark.asyncio
async def test_skills_list_does_not_hydrate_enterprise_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    swarm = interface_module.JiuWenSwarm()
    swarm._skill_manager.ensure_enterprise_skill_sources = AsyncMock()
    swarm._skill_manager.handle_skills_list = AsyncMock(
        return_value={"success": True, "skills": []}
    )

    response = await swarm._handle_skills_request(
        _source_request(ReqMethod.SKILLS_LIST)
    )

    assert response is not None
    swarm._skill_manager.ensure_enterprise_skill_sources.assert_not_awaited()
    swarm._skill_manager.handle_skills_list.assert_awaited_once()


@pytest.mark.asyncio
async def test_ensure_skips_reapply_after_chat_path_apply(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chat apply must record the fingerprint so the first plaza RPC keeps Providers."""
    manager = SkillManager(workspace_dir=str(tmp_path / "tenant"))
    stub_extension = _StubSkillSourceExtension()
    monkeypatch.setattr(
        manager,
        "_get_skill_source_extension",
        lambda provider_type: stub_extension if provider_type == "swarmskillhub" else None,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skill_manager.is_enterprise",
        lambda: True,
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.load_effective_enterprise_config",
        AsyncMock(return_value=SimpleNamespace(source_config=_bound_source_config())),
    )

    await manager.apply_skill_source_configs(
        [{"custom_config": {"skill_sources": _bound_skill_sources()}}]
    )
    registry_after_chat = manager._source_registry
    fingerprint_after_chat = manager._enterprise_skill_source_fingerprint

    await manager.ensure_enterprise_skill_sources(
        _source_request(ReqMethod.SKILLS_SOURCE_PROVIDERS)
    )

    assert fingerprint_after_chat == manager._skill_sources_fingerprint(_bound_skill_sources())
    assert manager._source_registry is registry_after_chat
    listed = await manager.handle_skills_source_providers({})
    assert [item["source_id"] for item in listed["providers"]] == ["sds-flow"]


@pytest.mark.asyncio
async def test_apply_without_skill_sources_keeps_fingerprint(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = SkillManager(workspace_dir=str(tmp_path / "tenant"))
    stub_extension = _StubSkillSourceExtension()
    monkeypatch.setattr(
        manager,
        "_get_skill_source_extension",
        lambda provider_type: stub_extension if provider_type == "swarmskillhub" else None,
    )

    await manager.apply_skill_source_configs(
        [{"custom_config": {"skill_sources": _bound_skill_sources()}}]
    )
    fingerprint = manager._enterprise_skill_source_fingerprint

    untouched = await manager.apply_skill_source_configs(
        [{"custom_config": {"other": True}}]
    )

    assert untouched["applied"] is False
    assert manager._enterprise_skill_source_fingerprint == fingerprint

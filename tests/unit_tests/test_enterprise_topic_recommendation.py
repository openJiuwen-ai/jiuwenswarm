# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Enterprise topic recommendation reads manager config, tenant stores, and consent."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from jiuwenswarm.agents.harness.common.recommendation import topic_controls
from jiuwenswarm.agents.harness.common.recommendation.topic_service import (
    _spawn_recommendation_task,
)
from jiuwenswarm.common import recommendation_switches as switches
from jiuwenswarm.common.recommendation_config_source import (
    recommendation_config_source,
)
from jiuwenswarm.server.runtime import recommendation_host, recommendation_rpc


def _patch_yaml(monkeypatch, recommendation: dict) -> None:
    config = {"recommendation": recommendation}
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: config)
    monkeypatch.setattr(topic_controls, "get_config", lambda: config)


def test_enterprise_without_snapshot_ignores_personal_yaml(monkeypatch):
    monkeypatch.setattr("jiuwenswarm.common.edition.is_enterprise", lambda: True)
    _patch_yaml(monkeypatch, {"topic_enabled": True, "prompt_enabled": True, "model": "yaml-model"})

    assert switches.is_topic_recommendation_enabled() is False
    assert switches.is_prompt_suggestion_enabled() is False
    assert topic_controls.load_recommendation_controls()["enabled"] is False
    assert topic_controls.recommendation_model_config() is None


def test_enterprise_snapshot_wins_over_personal_yaml(monkeypatch):
    monkeypatch.setattr("jiuwenswarm.common.edition.is_enterprise", lambda: True)
    _patch_yaml(monkeypatch, {"topic_enabled": False, "prompt_enabled": False})

    with recommendation_config_source({
        "recommendation": {"topic_enabled": True, "prompt_enabled": True},
    }):
        assert switches.is_topic_recommendation_enabled() is True
        assert topic_controls.load_recommendation_controls()["enabled"] is True

    assert switches.is_topic_recommendation_enabled() is False


def test_personal_without_snapshot_still_reads_yaml(monkeypatch):
    monkeypatch.setattr("jiuwenswarm.common.edition.is_enterprise", lambda: False)
    _patch_yaml(monkeypatch, {"topic_enabled": True})

    assert switches.is_topic_recommendation_enabled() is True
    assert topic_controls.load_recommendation_controls()["enabled"] is True


@pytest.mark.asyncio
async def test_enterprise_background_task_keeps_copied_snapshot(monkeypatch):
    monkeypatch.setattr("jiuwenswarm.common.edition.is_enterprise", lambda: True)
    seen: list[bool] = []

    async def read_switch() -> str:
        seen.append(switches.is_topic_recommendation_enabled())
        return "ok"

    with recommendation_config_source({
        "recommendation": {"topic_enabled": True},
    }):
        task = _spawn_recommendation_task(read_switch())

    assert switches.is_topic_recommendation_enabled() is False
    assert await asyncio.wait_for(task, timeout=2) == "ok"
    assert seen == [True]


@pytest.mark.asyncio
async def test_enterprise_prompt_fork_keeps_snapshot_after_request(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from openjiuwen.core.foundation.llm import AssistantMessage, UserMessage

    from jiuwenswarm.agents.harness.common.recommendation import prompt_suggestion

    monkeypatch.setattr("jiuwenswarm.common.edition.is_enterprise", lambda: True)
    monkeypatch.setattr(prompt_suggestion, "get_agent_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.recommendation.topic_controls.get_agent_workspace_dir",
        lambda: tmp_path,
    )
    seen: list[bool] = []

    async def invoke(**_kwargs):
        seen.append(switches.is_prompt_suggestion_enabled())
        return AssistantMessage(content="继续说明")

    async def skip_push(**_kwargs):
        return None

    monkeypatch.setattr(prompt_suggestion, "_push_checked_suggestions", skip_push)

    call = prompt_suggestion._MainCall(
        llm=SimpleNamespace(invoke=invoke),
        model="dialogue-model",
        messages=(UserMessage(content="hello"),),
        tools=None,
        answer=AssistantMessage(content="done"),
        max_iterations=1,
    )
    forks = prompt_suggestion.PromptSuggestionForks()
    forks.request_started("s1", person_turn=True)
    forks.saw_main_call("s1", call)

    with recommendation_config_source({
        "recommendation": {"topic_enabled": True, "prompt_enabled": True},
    }):
        forks.turn_ended("s1", "req-1", status="success", waiting_for_user=False, completion=None)

    assert switches.is_prompt_suggestion_enabled() is False
    await asyncio.wait_for(asyncio.gather(*forks.in_flight()), timeout=2)
    assert seen == [True]


@pytest.mark.asyncio
async def test_enterprise_host_binds_store_to_current_tenant_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr("jiuwenswarm.common.edition.is_enterprise", lambda: True)
    first = tmp_path / "tenant-a"
    second = tmp_path / "tenant-b"
    first.mkdir()
    second.mkdir()
    current = {"path": first}
    monkeypatch.setattr(
        "jiuwenswarm.common.paths.get_agent_workspace_dir",
        lambda tenant_key=None: current["path"],
    )

    host = recommendation_host.RecommendationHost()
    try:
        host.ensure_services()
        first_store = host.store
        assert Path(first_store.path) == first / "recommendation.db"

        current["path"] = second
        host.ensure_services()
        assert Path(host.store.path) == second / "recommendation.db"
        assert host.store is not first_store

        current["path"] = first
        host.ensure_services()
        assert host.store is first_store
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_enterprise_welcome_get_freezes_consent_on_tenant_store(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr("jiuwenswarm.common.edition.is_enterprise", lambda: True)
    monkeypatch.setattr(topic_controls, "get_agent_workspace_dir", lambda: tmp_path)
    store_path = tmp_path / "recommendation.db"

    from jiuwenswarm.agents.harness.common.recommendation.topic_starter import (
        TopicStarterStore,
    )

    store = TopicStarterStore(store_path)
    host = recommendation_host.RecommendationHost()
    host.store = store
    host.ensure_services = lambda: None  # type: ignore[method-assign]

    class _Service:
        def configuration_status(self):
            return {"enabled": False}

        async def reload_config(self):
            return {}

        async def set_enabled(self, enabled, persist=True):
            self.enabled = enabled
            self.persist = persist
            return {"enabled": enabled}

        def serve(self, *_args, **_kwargs):
            return {"available": False, "reason": "disabled", "topics": []}

        ark_config = object()

    host.topic_service = _Service()

    with recommendation_config_source({
        "recommendation": {"topic_enabled": True},
    }):
        result = await recommendation_rpc.dispatch_recommendation(
            host,
            action="get",
            params={
                "session_id": "visit-1",
                "policy_id": "topic-starter-mvp-v6",
                "context_scope": "global_new_chat",
                "project_id": None,
            },
            session_id="visit-1",
            request_id="get-1",
        )

    assert result.ok is True
    assert host.topic_service.persist is False
    assert topic_controls.load_recommendation_controls(store)["history_after"] is not None

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Single-agent model-group MoA toggle and failover-only execution."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agent_gateway.common.model_selection import ModelSelection

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.runtime import moa_runtime
from jiuwenswarm.server.runtime.model_group_failover import (
    ModelGroupFailoverRuntime,
    resolve_model_group_failover,
    resolve_model_group_mode,
)

SELECTION = {"type": "model_group", "id": "mgp_moa"}
GROUP_SELECTION = {"type": "model_group", "id": "group-a"}


@pytest.fixture
def config(monkeypatch):
    monkeypatch.setattr("jiuwenswarm.common.config.get_crypto_provider", lambda: None)
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    return {
        "models": {
            "defaults": [
                {
                    "model_id": f"mdl_{name}",
                    "alias": f"Alias {name}",
                    "is_default": name == "a",
                    "model_client_config": {
                        "model_name": f"model-{name}",
                        "client_provider": "OpenAI",
                        "api_base": f"https://{name}.test/v1",
                        "api_key": "private-credential",
                    },
                    "model_config_obj": {"temperature": 0.1, "max_tokens": 99},
                }
                for name in ("a", "b", "c")
            ],
            "groups": [{
                "model_group_id": "mgp_moa",
                "enabled": True,
                "routes": [
                    {"route_id": "rte_a", "model_id": "mdl_a"},
                    {"route_id": "rte_b", "model_id": "mdl_b",
                     "request_overrides": {"temperature": 0.7}},
                    {"route_id": "rte_c", "model_id": "mdl_c"},
                    {"route_id": "rte_missing", "model_id": "missing", "enabled": False},
                ],
                "request_config": {"temperature": 0.5, "max_tokens": 123},
            }],
        },
        "experimental": {
            "multi_model_collaboration_enabled": True,
            "multi_model_collaboration": {"jev_enabled": False, "verifier_interval": 3},
        },
    }


@pytest.mark.parametrize(
    "mode,selection,intent,is_cron,expected",
    [
        ("agent.work.normal", SELECTION, None, False, "moa"),
        ("agent.work.normal", SELECTION, True, False, "moa"),
        ("agent.work.plan", SELECTION, False, False, "failover"),
        ("agent.code.normal", SELECTION, False, False, "failover"),
        ("ptc.work.normal", SELECTION, False, False, "failover"),
        ("agent.work.normal", {"type": "model", "id": "mdl_a"}, False, False, "none"),
        ("agent.work.normal", None, False, False, "none"),
        ("team.work.normal", SELECTION, False, False, "none"),
        ("agent.work.normal", SELECTION, False, True, "none"),
    ],
)
def test_resolve_model_group_mode_truth_table(config, mode, selection, intent, is_cron, expected):
    assert resolve_model_group_mode(
        config, selection, mode=mode, is_cron=is_cron, moa_model_enabled=intent,
    ) == expected


def test_resolve_failover_compiles_all_enabled_routes_in_order(config):
    runtime = resolve_model_group_failover(config, SELECTION)

    assert isinstance(runtime, ModelGroupFailoverRuntime)
    model = runtime.model
    assert model.model_config.model_name == ""
    client_config = model.model_client_config
    assert client_config.client_provider == "intelli_router"
    router_config = client_config.intelli_router
    assert router_config.strategy == "ordered-failover"
    assert [d.route_id for d in router_config.deployments] == ["rte_a", "rte_b", "rte_c"]
    assert [d.model_name for d in router_config.deployments] == ["model-a", "model-b", "model-c"]
    assert [d.request_defaults.get("temperature") for d in router_config.deployments] == [0.5, 0.7, 0.5]
    assert all(d.request_defaults.get("max_tokens") == 123 for d in router_config.deployments)
    assert router_config.timeout == 360.0
    assert client_config.stream_first_chunk_timeout == 300.0
    assert client_config.stream_idle_timeout == 120.0
    assert runtime.model_group_id == SELECTION["id"]


def test_resolve_failover_uses_min_context_window_and_group_timeout_overrides(config):
    config["models"]["defaults"][0]["model_config_obj"]["context_window"] = 200
    config["models"]["defaults"][1]["model_config_obj"]["context_window"] = 100
    config["models"]["group_routing_timeout_seconds"] = 11
    config["models"]["group_stream_first_chunk_timeout_seconds"] = 7
    config["models"]["group_stream_idle_timeout_seconds"] = 5

    runtime = resolve_model_group_failover(config, SELECTION)

    assert runtime.model.model_config.context_window == 100
    client_config = runtime.model.model_client_config
    assert client_config.intelli_router.timeout == 11.0
    assert client_config.stream_first_chunk_timeout == 7.0
    assert client_config.stream_idle_timeout == 5.0


def test_resolve_failover_fingerprint_is_scope_and_jev_independent(config):
    unscoped = resolve_model_group_failover(config, SELECTION)
    scoped = resolve_model_group_failover(config, SELECTION, scope="session-scope")

    assert scoped.fingerprint == unscoped.fingerprint

    without_jev = deepcopy(config)
    without_jev.pop("experimental")
    assert resolve_model_group_failover(without_jev, SELECTION).fingerprint == unscoped.fingerprint

    changed = deepcopy(config)
    changed["models"]["groups"][0]["routes"] = list(reversed(changed["models"]["groups"][0]["routes"]))
    assert resolve_model_group_failover(changed, SELECTION).fingerprint != unscoped.fingerprint


def test_resolve_failover_rejects_invalid_selection_and_members(config):
    with pytest.raises(ValueError, match="requires a model group"):
        resolve_model_group_failover(config, {"type": "model", "id": "mdl_a"})

    blank_base = deepcopy(config)
    blank_base["models"]["defaults"][1]["model_client_config"]["api_base"] = " "
    with pytest.raises(ValueError, match="no usable API endpoint"):
        resolve_model_group_failover(blank_base, SELECTION)

    blank_key = deepcopy(config)
    blank_key["models"]["defaults"][1]["model_client_config"]["api_key"] = ""
    with pytest.raises(ValueError, match="no API credential"):
        resolve_model_group_failover(blank_key, SELECTION)

    duplicate = deepcopy(config)
    duplicate["models"]["groups"][0]["routes"][1]["route_id"] = "rte_a"
    with pytest.raises(ValueError, match="unique route IDs"):
        resolve_model_group_failover(duplicate, SELECTION)


@pytest.mark.parametrize("forbidden", [("model_group", "mgp_moa"), ("model", "mdl_b")])
def test_resolve_failover_enforces_group_and_member_access(config, forbidden):
    from jiuwenswarm.common.model_errors import ModelSelectionError

    with pytest.raises(ModelSelectionError):
        resolve_model_group_failover(
            config, SELECTION,
            can_access=lambda kind, resource: (kind, resource) != forbidden,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("language", "expected_name"),
    [("cn", "模型组 mgp_moa"), ("en", "model group mgp_moa")],
)
async def test_adapter_prepare_build_uses_frozen_failover_snapshot_and_access(
    config, monkeypatch, language, expected_name,
):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    async def fail_build(*_args, **_kwargs):
        raise AssertionError("failover must not build MoA runtime")

    monkeypatch.setattr(moa_runtime, "build_moa_runtime", fail_build)
    frozen = deepcopy(config)
    live = deepcopy(config)
    live["models"]["groups"][0]["routes"] = [
        {"route_id": "rte_c", "model_id": "mdl_c"},
        {"route_id": "rte_a", "model_id": "mdl_a"},
    ]
    checked = []

    def can_access(kind, resource):
        checked.append((kind, resource))
        return True

    adapter = JiuWenSwarmDeepAdapter()
    adapter._session_instance_mode = "agent.work.normal"
    adapter._instance_overrides = {
        "moa_config_snapshot": frozen,
        "moa_model_selection": SELECTION,
        "moa_model_enabled": False,
        "moa_can_access": can_access,
    }
    monkeypatch.setattr(adapter, "_is_cron_execution_session", lambda *_: False)
    monkeypatch.setattr(adapter, "_opencode_go_scope", lambda: "scope")
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: language)

    model = await adapter._prepare_moa_for_build(live)

    deployments = model.model_client_config.intelli_router.deployments
    assert [deployment.route_id for deployment in deployments] == ["rte_a", "rte_b", "rte_c"]
    assert ("model_group", SELECTION["id"]) in checked
    assert adapter._moa_runtime is None
    assert adapter._moa_enabled is False
    assert adapter._model_group_failover is not None
    assert model is adapter._model_group_failover.model
    assert adapter._fixed_model_group_model() is model
    assert adapter._model is model
    assert adapter._model_client_config is model.model_client_config
    assert adapter._model_request_config is model.model_config
    assert adapter._default_model_name == expected_name
    assert adapter._resolve_model_name() == expected_name
    expected = resolve_model_group_failover(frozen, SELECTION, can_access=lambda *_: True)
    assert adapter._model_group_failover.fingerprint == expected.fingerprint

    await adapter.close_moa_runtime()
    assert adapter._model_group_failover is None
    assert adapter._fixed_model_group_model() is None
    assert adapter._resolve_model_name() == "unknown"


@pytest.mark.asyncio
async def test_adapter_fixed_failover_model_precedes_ordinary_resolution(config, monkeypatch):
    from jiuwenswarm.common.model_errors import MODEL_SELECTION_FORBIDDEN, ModelSelectionError
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    runtime = resolve_model_group_failover(config, SELECTION)
    adapter = JiuWenSwarmDeepAdapter()
    adapter._model_group_failover = runtime
    adapter._instance_overrides = {
        "moa_config_snapshot": config,
        "moa_model_selection": SELECTION,
        "moa_model_enabled": False,
    }
    adapter._last_requested_model_ref = "model_group:old"
    adapter._model_recipes = {"unused": {"model_id": "mdl_a"}}
    adapter._model_alias_to_key = {"unused-alias": "unused"}
    monkeypatch.setattr(adapter, "moa_access_kwargs", lambda _: {})

    assert adapter._create_model(config) is runtime.model
    assert adapter._resolve_model_by_name("model_group:missing") is runtime.model
    request = AgentRequest(request_id="failover", session_id="s", channel_id="acp",
                           params={"model_selection": SELECTION})
    assert adapter._resolve_model_for_request(request) is runtime.model
    assert adapter._model_config_error(request) is None
    assert adapter._last_requested_model_ref == ""
    assert adapter._consultation_skill_dir() is None
    assert adapter._moa_root_rails == ()

    denied = AgentRequest(request_id="denied", session_id="s", params={"model_selection": SELECTION})
    monkeypatch.setattr(
        adapter, "moa_access_kwargs",
        lambda _: {"moa_can_access": lambda kind, resource: False},
    )
    with pytest.raises(ModelSelectionError) as error:
        adapter._resolve_base_model_for_request(denied)
    assert error.value.code == MODEL_SELECTION_FORBIDDEN


@pytest.mark.asyncio
async def test_requires_moa_plan_session_is_false_for_failover(config, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep
    from jiuwenswarm.server.runtime.session import session_metadata

    config["models"]["groups"][0]["model_group_id"] = "group-a"
    config["models"]["groups"][0]["routes"] = [
        {"route_id": "rte_a", "model_id": "mdl_a"},
        {"route_id": "rte_b", "model_id": "mdl_b"},
    ]
    adapter = interface_deep.JiuWenSwarmDeepAdapter()
    adapter._session_instance_mode = "agent.work.normal"
    monkeypatch.setattr(adapter, "_is_cron_execution_session", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(interface_deep, "get_config", lambda: config)
    metadata = {}
    monkeypatch.setattr(session_metadata, "get_session_metadata", lambda *_args, **_kwargs: metadata)

    request = AgentRequest(
        request_id="plan", session_id="s",
        params={"model_selection": GROUP_SELECTION, "moa_model_enabled": False},
    )
    assert await adapter.requires_moa_plan_session(request) is False
    assert await adapter.requires_moa_plan_session(AgentRequest(
        request_id="plan", session_id="s",
        params={"model_selection": GROUP_SELECTION, "moa_model_enabled": True},
    )) is True


def test_metadata_intent_round_trip_preserve_switch_and_projection(tmp_path, monkeypatch):
    import queue

    from jiuwenswarm.server.runtime.session import lifecycle
    from jiuwenswarm.server.runtime.session import session_metadata as sm
    from jiuwenswarm.server.runtime.session.session_info import to_session_info

    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(sm, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(sm, "_METADATA_CACHE", {})
    monkeypatch.setattr(sm, "_METADATA_CACHE_GENERATIONS", {})
    monkeypatch.setattr(sm, "_SESSION_REBIND_GEN", {})
    monkeypatch.setattr(sm, "_METADATA_QUEUE", queue.Queue(maxsize=1))
    monkeypatch.setattr(sm, "_ensure_worker_started", lambda: None)

    sm.init_session_metadata(session_id="s-default", channel_id="web", mode="agent.work.normal")
    sm.init_session_metadata(
        session_id="s-false", channel_id="web", mode="agent.work.normal", moa_model_enabled=False,
    )
    assert sm.get_session_metadata("s-default")["moa_model_enabled"] is True
    assert sm.get_session_metadata("s-false")["moa_model_enabled"] is False

    sm.update_session_model_selection(
        "s-default", {"type": "model_group", "id": "mgp_moa"}, moa_model_enabled=False,
    )
    saved = sm.get_session_metadata("s-default", cache_bust=True)
    assert saved["model_selection"]["id"] == "mgp_moa"
    assert saved["moa_model_enabled"] is False

    sm.switch_session_to_legacy_model("s-default", "legacy-model")
    switched = sm.get_session_metadata("s-default", cache_bust=True)
    assert switched["model_selection"] is None
    assert switched["model"] == "legacy-model"
    assert switched["moa_model_enabled"] is True
    assert switched["moa_enabled"] is False

    with pytest.raises(ValueError, match="moa_model_enabled must be a boolean"):
        sm.update_session_model_selection(
            "s-default", {"type": "model_group", "id": "mgp_moa"}, moa_model_enabled="false",
        )

    assert to_session_info({})["moa_model_enabled"] is True
    assert to_session_info({"moa_model_enabled": False})["moa_model_enabled"] is False


@pytest.mark.asyncio
async def test_session_selection_handler_persists_and_validates_intent(monkeypatch):
    from jiuwenswarm.common import external_providers
    from jiuwenswarm.common.config_panel.model_resource_handlers import session_selection_handler
    import jiuwenswarm.common.model_selection_store as store_module

    monkeypatch.setitem(
        external_providers._providers, "session_metadata",
        SimpleNamespace(get_session_metadata=lambda _: {}),
    )
    persisted = []
    monkeypatch.setattr(
        store_module, "set_session_model_selection",
        lambda *args, **kwargs: persisted.append((args, kwargs)),
    )
    channel = SimpleNamespace(send_response=AsyncMock())
    ws = object()

    await session_selection_handler(
        channel, ws, "req-1",
        {"session_id": "s", "model_selection": SELECTION, "moa_model_enabled": False},
        "s", selection_validator=AsyncMock(),
    )
    channel.send_response.assert_awaited_with(
        ws, "req-1", ok=True,
        payload={"model_selection": {**SELECTION, "route_id": None}, "moa_model_enabled": False},
    )
    assert persisted[-1][1]["moa_model_enabled"] is False

    await session_selection_handler(
        channel, ws, "req-2",
        {"session_id": "s", "model_selection": SELECTION, "moa_model_enabled": "false"},
        "s", selection_validator=AsyncMock(),
    )
    response = channel.send_response.await_args
    assert response.kwargs["ok"] is False
    assert response.kwargs["code"] == "BAD_REQUEST"
    assert len(persisted) == 1

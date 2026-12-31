# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The runtime state file must not claim a concrete model for a group session."""

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from jiuwenswarm.server.runtime.agent_adapter import interface_deep
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
from tests.unit_tests.agentserver.test_moa_runtime import moa_config


def _adapter(router) -> JiuWenSwarmDeepAdapter:
    adapter = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
    adapter._model_client_config = SimpleNamespace(intelli_router=router)
    adapter._model_request_config = SimpleNamespace(model_name="GLM-5.3")
    return adapter


def _fake_catalog(monkeypatch, display_name: str) -> None:
    class _Catalog:
        def __init__(self) -> None:
            pass

        def get_group(self, group_id: str) -> dict:
            return {"model_group_id": group_id, "display_name": display_name}

        def group_display_name(self, group_id: str) -> str:
            return display_name or group_id

    monkeypatch.setattr("jiuwenswarm.common.model_catalog.ModelCatalog", _Catalog)


def test_group_session_names_the_group_not_a_model(monkeypatch) -> None:
    """The router picks per call; the file names the group, never a concrete model."""
    _fake_catalog(monkeypatch, "test2")
    adapter = _adapter(SimpleNamespace(model_group_id="mgp_1"))

    assert adapter._resolve_runtime_state_model("cn") == "模型组 test2"
    assert adapter._resolve_runtime_state_model("en") == "model group test2"


def test_group_without_a_catalog_entry_falls_back_to_its_id(monkeypatch) -> None:
    class _Catalog:
        def get_group(self, group_id: str) -> dict:
            raise LookupError(group_id)

        def group_display_name(self, group_id: str) -> str:
            raise LookupError(group_id)

    monkeypatch.setattr("jiuwenswarm.common.model_catalog.ModelCatalog", _Catalog)
    adapter = _adapter(SimpleNamespace(model_group_id="mgp_x"))

    assert adapter._resolve_runtime_state_model("cn") == "模型组 mgp_x"


def test_plain_session_keeps_its_model_name() -> None:
    """A session without a model group still records its concrete model."""
    adapter = _adapter(None)

    assert adapter._resolve_runtime_state_model("cn") == "GLM-5.3"


def test_moa_session_stops_naming_the_stale_group(monkeypatch) -> None:
    """With MoA active the state file names the aggregator's model, not the group from before."""
    _fake_catalog(monkeypatch, "test2")
    adapter = _adapter(None)
    adapter._last_requested_model_ref = "model_group:mgp_1"
    adapter._moa_runtime = SimpleNamespace(aggregator=object())
    adapter.moa_access_kwargs = lambda _request: {}

    class _Request:
        params: dict = {}

    adapter._resolve_model_for_request(_Request())

    assert adapter._last_requested_model_ref == ""
    assert adapter._resolve_runtime_state_model("cn") == "GLM-5.3"


@pytest.fixture
def runtime_state_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "state.yaml"
    monkeypatch.setattr(interface_deep, "get_runtime_state_path", lambda sid: path)
    monkeypatch.setattr(interface_deep, "get_model_names", lambda: ["model-a", "model-b", "model-c"])
    return path


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("moa_enabled", "members", "expected"),
    [
        pytest.param(True, 2, ["model-b"], id="moa-with-reference"),
        pytest.param(True, 1, ["model-b"], id="moa-single-member"),
        pytest.param(False, 2, ["model-a", "model-b", "model-c"], id="failover"),
    ],
)
async def test_runtime_available_models_for_model_group(
    runtime_state_path: Path,
    moa_config: dict,
    moa_enabled: bool,
    members: int,
    expected: list[str],
) -> None:
    """Only MoA limits the runtime list to the aggregator, even when it is not the global default."""
    group = moa_config["models"]["groups"][0]
    group["routes"] = group["routes"][1 : 1 + members]
    adapter = JiuWenSwarmDeepAdapter()
    adapter._session_instance_mode = "agent.work.normal"
    adapter._instance_overrides = {
        "moa_model_selection": {"type": "model_group", "id": group["model_group_id"]},
        "moa_model_enabled": moa_enabled,
    }
    try:
        await adapter._prepare_moa_for_build(moa_config)
        adapter._write_runtime_state("agent.work.normal", "cn", "web")
        state = yaml.safe_load(runtime_state_path.read_text(encoding="utf-8"))
        assert state["moa_enabled"] is moa_enabled
        assert state["available_models"] == expected
    finally:
        await adapter.close_moa_runtime()


@pytest.mark.parametrize(
    ("moa_enabled", "runtime"),
    [
        pytest.param(False, None, id="plain-model"),
        pytest.param(False, SimpleNamespace(model_name="model-b"), id="moa-disabled"),
        pytest.param(True, None, id="moa-not-initialized"),
    ],
)
def test_runtime_keeps_configured_models_without_active_moa(
    runtime_state_path: Path,
    moa_enabled: bool,
    runtime: SimpleNamespace | None,
) -> None:
    adapter = _adapter(None)
    adapter._agent_name = "main_agent"
    adapter._moa_enabled = moa_enabled
    adapter._moa_runtime = runtime

    adapter._write_runtime_state("agent.work.normal", "en", "web")

    state = yaml.safe_load(runtime_state_path.read_text(encoding="utf-8"))
    assert state["available_models"] == ["model-a", "model-b", "model-c"]


def test_group_selection_names_the_group_even_though_the_client_is_direct(monkeypatch) -> None:
    """A model-group selection compiles to the first model as a direct client; the file still names the group."""
    _fake_catalog(monkeypatch, "test2")
    adapter = _adapter(None)
    adapter._last_requested_model_ref = "model_group:mgp_1"

    assert adapter._resolve_runtime_state_model("cn") == "模型组 test2"
    assert adapter._resolve_runtime_state_model("en") == "model group test2"


def test_pinned_group_route_keeps_the_concrete_model(monkeypatch) -> None:
    """A selection pinned to one route of the group is that route's model, not the group."""
    _fake_catalog(monkeypatch, "test2")
    adapter = _adapter(None)
    adapter._last_requested_model_ref = "model_group:mgp_1:rte_a"

    assert adapter._resolve_runtime_state_model("cn") == "GLM-5.3"

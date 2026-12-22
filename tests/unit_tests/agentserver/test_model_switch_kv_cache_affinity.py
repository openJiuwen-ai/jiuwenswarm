# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from types import SimpleNamespace
from unittest.mock import MagicMock

from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
    build_model_from_entry,
)


def _model(name: str, *, affinity: bool):
    entry = {
        "model_name": name,
        "client_provider": "OpenAI",
        "api_base": "https://example.invalid/v1",
        "api_key": "test-only",
    }
    if affinity:
        entry["extensions"] = {"kv_cache": {"mode": "affinity"}}
    return build_model_from_entry(entry, {})


def _adapter(*, enabled: bool, global_switch: bool):
    adapter = JiuWenSwarmDeepAdapter()
    adapter._config_base_cache = {
        "kv_cache_affinity_config": {
            "enable_kv_cache_affinity": global_switch,
        },
    }
    adapter._config_cache = {}
    compressor = SimpleNamespace(enable_kv_cache_affinity=enabled)
    react_config = SimpleNamespace(
        model_name="initial-model",
        model_client_config=None,
        model_config_obj=None,
        kv_cache_affinity_config=SimpleNamespace(enable_kv_cache_affinity=enabled),
        context_processors=[("DialogueCompressor", compressor)],
    )
    deep_config = SimpleNamespace(
        model=SimpleNamespace(),
        kv_cache_affinity_config=SimpleNamespace(enable_kv_cache_affinity=enabled),
    )
    adapter._instance = SimpleNamespace(
        _react_agent=SimpleNamespace(set_llm=MagicMock(), _config=react_config),
        deep_config=deep_config,
    )
    adapter._kv_cache_affinity_enabled = enabled
    return adapter, react_config, deep_config, compressor


def test_switch_to_affinity_model_enables_kv_cache_affinity() -> None:
    adapter, react_config, deep_config, compressor = _adapter(
        enabled=False, global_switch=True,
    )
    affinity_model = _model("ascend-model", affinity=True)

    adapter._apply_model_to_react_agent(affinity_model, session_id="session-a")

    assert react_config.kv_cache_affinity_config.enable_kv_cache_affinity is True
    assert deep_config.kv_cache_affinity_config.enable_kv_cache_affinity is True
    assert compressor.enable_kv_cache_affinity is True
    assert adapter._kv_cache_affinity_enabled is True


def test_switch_to_cloud_model_disables_kv_cache_affinity() -> None:
    adapter, react_config, deep_config, compressor = _adapter(
        enabled=True, global_switch=True,
    )
    cloud_model = _model("cloud-model", affinity=False)

    adapter._apply_model_to_react_agent(cloud_model, session_id="session-a")

    assert react_config.kv_cache_affinity_config.enable_kv_cache_affinity is False
    assert deep_config.kv_cache_affinity_config.enable_kv_cache_affinity is False
    assert compressor.enable_kv_cache_affinity is False
    assert adapter._kv_cache_affinity_enabled is False


def test_switch_to_affinity_model_stays_disabled_when_global_switch_is_off() -> None:
    adapter, react_config, deep_config, compressor = _adapter(
        enabled=False, global_switch=False,
    )
    affinity_model = _model("ascend-model", affinity=True)

    adapter._apply_model_to_react_agent(affinity_model, session_id="session-a")

    assert react_config.kv_cache_affinity_config.enable_kv_cache_affinity is False
    assert deep_config.kv_cache_affinity_config.enable_kv_cache_affinity is False
    assert compressor.enable_kv_cache_affinity is False
    assert adapter._kv_cache_affinity_enabled is False

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""per-request reasoning_level 合并：按请求派生 Variant Model，不污染共享缓存。"""

from __future__ import annotations

import importlib
from types import SimpleNamespace

from jiuwenswarm.common.model_identity import build_model_identity_reference
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.chat_send import ChatSendParams
from jiuwenswarm.server.runtime.agent_adapter import interface_deep
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

_MODEL_REF = build_model_identity_reference(
    "deepseek",
    {
        "model_name": "deepseek",
        "api_base": "http://custom-gateway.example/llm",
        "client_provider": "OpenAI",
        "api_key": "sk-dummy",
    },
)


def _request(**params):
    return AgentRequest(request_id="r-reasoning", params=params)


def _make_adapter(monkeypatch, *, with_entry: bool = True):
    base = SimpleNamespace(
        model_client_config=SimpleNamespace(model_name="deepseek"),
        model_config=SimpleNamespace(model_name="deepseek"),
    )
    entry = {
        "model_client_config": {
            "model_name": "deepseek",
            "api_base": "http://custom-gateway.example/llm",
            "client_provider": "OpenAI",
            "api_key": "sk-dummy",
        },
        "model_config_obj": {
            "temperature": 1.0,
            "reasoning_level": "low",
            "reasoning_provider": "deepseek_official",
        },
        "modalities": ["text"],
    }
    ref = build_model_identity_reference("deepseek", entry["model_client_config"])

    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._model = base
    adapter._model_cache = {"deepseek#0": base, "deepseek": base}
    adapter._model_name_to_keys = {"deepseek": ["deepseek#0"]}
    adapter._model_identity_to_keys = {ref: ["deepseek#0"]}
    adapter._model_identity_owners = {}
    adapter._model_entry_by_ref = {ref: entry} if with_entry else {}
    adapter._tier_model_cache = {}
    adapter._applied_model_refs = set()
    adapter._reasoning_model_variants = {}
    adapter._reasoning_model_variant_bases = {}
    adapter._reasoning_model_variant_levels = {}

    calls: list[dict] = []

    def fake_build(mcc, mco, modalities=None):
        calls.append(
            {
                "mcc": dict(mcc),
                "mco": dict(mco),
                "modalities": modalities,
            }
        )
        return SimpleNamespace(
            model_client_config=SimpleNamespace(model_name=mcc.get("model_name", "")),
            model_config=SimpleNamespace(model_name=mcc.get("model_name", "")),
            model_config_obj=dict(mco),
        )

    monkeypatch.setattr(interface_deep, "_build_model_from_entry", fake_build)
    return adapter, base, calls


def test_request_without_reasoning_level_returns_base_model(monkeypatch):
    adapter, base, calls = _make_adapter(monkeypatch)
    assert adapter._resolve_model_for_request(_request(model_name="deepseek")) is base
    assert calls == []


def test_request_auto_and_invalid_level_do_not_derive(monkeypatch):
    adapter, base, calls = _make_adapter(monkeypatch)
    assert adapter._resolve_model_for_request(_request(reasoning_level="auto")) is base
    assert adapter._resolve_model_for_request(_request(reasoning_level="")) is base
    assert adapter._resolve_model_for_request(_request(reasoning_level="turbo")) is base
    assert calls == []


def test_request_level_merges_into_entry_config_and_caches_variant(monkeypatch):
    adapter, base, calls = _make_adapter(monkeypatch)

    variant = adapter._resolve_model_for_request(_request(reasoning_level="high"))
    assert variant is not base
    assert len(calls) == 1
    assert calls[0]["mco"]["reasoning_level"] == "high"
    assert calls[0]["mco"]["temperature"] == 1.0
    assert calls[0]["mco"]["reasoning_provider"] == "deepseek_official"
    assert calls[0]["modalities"] == ["text"]

    # 同档位重复请求复用 Variant，不重复建 Model
    assert adapter._resolve_model_for_request(_request(reasoning_level="high")) is variant
    assert len(calls) == 1

    # 不同档位各自派生；共享基座 Model / 共享条目配置不受影响
    other = adapter._resolve_model_for_request(_request(reasoning_level="low"))
    assert other is not variant
    assert len(calls) == 2
    assert calls[1]["mco"]["reasoning_level"] == "low"
    shared_entry = next(iter(adapter._model_entry_by_ref.values()))
    assert shared_entry["model_config_obj"]["reasoning_level"] == "low"
    assert not hasattr(base, "model_config_obj")
    assert len(adapter._model_cache) == 2


def test_variant_is_not_sticky_for_default_model_requests(monkeypatch):
    adapter, base, calls = _make_adapter(monkeypatch)
    high = adapter._resolve_model_for_request(_request(reasoning_level="high"))
    assert high is not base

    # Defensive: even if adapter._model points at a Variant, a later request
    # without a level resolves back to the base model instead of staying high.
    adapter._model = high
    assert adapter._resolve_model_for_request(_request()) is base

    # With another level, a new Variant is derived from the base again.
    low = adapter._resolve_model_for_request(_request(reasoning_level="low"))
    assert low is not high
    assert len(calls) == 2


def test_apply_model_does_not_persist_reasoning_variant_as_default(monkeypatch):
    adapter, base, calls = _make_adapter(monkeypatch)
    react_agent = SimpleNamespace(
        _llm=None,
        _config=SimpleNamespace(
            model_name="", model_client_config=None, model_config_obj=None
        ),
        set_llm=None,
    )
    deep_config = SimpleNamespace(model="unchanged")
    adapter._instance = SimpleNamespace(
        _react_agent=react_agent, _deep_config=deep_config
    )
    adapter._model_request_config = None
    adapter._active_request_model = None

    comp_mod = importlib.import_module(
        "jiuwenswarm.agents.harness.common.rails.model_routing.compressor_sync"
    )
    img_mod = importlib.import_module(
        "jiuwenswarm.agents.harness.common.rails.model_routing.image_capability_sync"
    )
    monkeypatch.setattr(comp_mod, "sync_agent_compressor_models", lambda *a, **k: 0)
    monkeypatch.setattr(img_mod, "sync_agent_image_capability", lambda *a, **k: None)
    monkeypatch.setattr(
        react_agent, "set_llm", lambda m: setattr(react_agent, "_llm", m)
    )

    variant = adapter._resolve_model_for_request(_request(reasoning_level="high"))
    adapter._apply_model_to_react_agent(variant)
    assert react_agent._llm is variant
    assert adapter._active_request_model is variant
    assert adapter._model is base
    assert deep_config.model == "unchanged"

    nxt = adapter._resolve_model_for_request(_request())
    assert nxt is base
    adapter._apply_model_to_react_agent(nxt)
    assert react_agent._llm is base
    assert adapter._model is base


def test_reasoning_variant_cache_is_cleared_on_model_rebuild(monkeypatch):
    adapter, base, calls = _make_adapter(monkeypatch)
    adapter._resolve_model_for_request(_request(reasoning_level="high"))
    assert adapter._reasoning_model_variants

    new_base = SimpleNamespace(
        model_client_config=SimpleNamespace(model_name="deepseek"),
        model_config=SimpleNamespace(model_name="deepseek"),
    )
    entry = next(iter(adapter._model_entry_by_ref.values()))
    adapter._last_models_config_fingerprint = "old"
    adapter._default_model_name = ""
    adapter._model_client_config = None
    monkeypatch.setattr(
        interface_deep, "_models_config_fingerprint", lambda config: "new"
    )
    monkeypatch.setattr(
        interface_deep, "_inject_attribution_to_config", lambda config: None
    )

    def _rebuild(config):
        adapter._model_cache.clear()
        adapter._model_cache["deepseek#0"] = new_base
        adapter._model_name_to_keys["deepseek"] = ["deepseek#0"]
        adapter._model_identity_to_keys[_MODEL_REF] = ["deepseek#0"]
        adapter._model_entry_by_ref[_MODEL_REF] = entry

    adapter._build_model_cache_from_defaults = _rebuild
    adapter._build_model_cache_legacy = lambda config: None
    adapter._retain_dropped_models = lambda entries: None

    assert adapter._create_model({}) is new_base
    assert adapter._reasoning_model_variants == {}
    assert adapter._reasoning_model_variant_bases == {}
    assert adapter._reasoning_model_variant_levels == {}

    rebuilt_variant = adapter._resolve_model_for_request(
        _request(reasoning_level="high")
    )
    assert rebuilt_variant is not new_base
    assert len(calls) == 2


def test_cached_models_for_credential_refresh_includes_base_and_variants(monkeypatch):
    adapter, base, calls = _make_adapter(monkeypatch)
    variant = adapter._resolve_model_for_request(_request(reasoning_level="high"))

    models = adapter._cached_models_for_credential_refresh()

    assert base in models
    assert variant in models
    assert len(models) == 2


def test_skill_turbo_identity_uses_base_ref_and_records_variant_level(monkeypatch):
    adapter, base, calls = _make_adapter(monkeypatch)
    assert adapter._skill_turbo_model_identity_payload(base) == {
        "model_name": "deepseek",
        "model_ref": _MODEL_REF,
    }

    variant = adapter._resolve_model_for_request(_request(reasoning_level="high"))
    assert adapter._skill_turbo_model_identity_payload(variant) == {
        "model_name": "deepseek",
        "model_ref": _MODEL_REF,
        "reasoning_level": "high",
    }


def test_restore_skill_turbo_resume_reapplies_reasoning_level(monkeypatch):
    adapter, base, calls = _make_adapter(monkeypatch)
    applied = []
    monkeypatch.setattr(
        adapter, "_apply_model_to_react_agent", lambda model: applied.append(model)
    )
    adapter.restore_skill_turbo_model_from_resume_ctx(
        {
            "inputs": {
                "metadata": {
                    interface_deep._SKILL_TURBO_MODEL_IDENTITY_KEY: {
                        "model_name": "deepseek",
                        "model_ref": _MODEL_REF,
                        "reasoning_level": "high",
                    }
                }
            }
        }
    )
    assert len(applied) == 1
    assert applied[0] is not base
    assert applied[0].model_config_obj["reasoning_level"] == "high"


def test_chat_send_params_declares_optional_reasoning_level():
    assert "reasoning_level" in ChatSendParams.__optional_keys__
    request = AgentRequest(request_id="r-reasoning", params={"reasoning_level": "high"})
    assert request.params["reasoning_level"] == "high"


def test_request_level_without_source_entry_falls_back_to_base(monkeypatch):
    adapter, base, calls = _make_adapter(monkeypatch, with_entry=False)
    assert adapter._resolve_model_for_request(_request(reasoning_level="high")) is base
    assert calls == []

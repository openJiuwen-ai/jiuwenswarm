# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""per-request reasoning_level 合并：按请求派生 Variant Model，不污染共享缓存。"""

from __future__ import annotations

from types import SimpleNamespace

from jiuwenswarm.common.model_identity import build_model_identity_reference
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.runtime.agent_adapter import interface_deep
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter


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

    # 不同档位各自派生；共享基座 Model 不受影响
    other = adapter._resolve_model_for_request(_request(reasoning_level="low"))
    assert other is not variant
    assert len(calls) == 2
    assert not hasattr(base, "model_config_obj")
    assert len(adapter._model_cache) == 2


def test_request_level_without_source_entry_falls_back_to_base(monkeypatch):
    adapter, base, calls = _make_adapter(monkeypatch, with_entry=False)
    assert adapter._resolve_model_for_request(_request(reasoning_level="high")) is base
    assert calls == []

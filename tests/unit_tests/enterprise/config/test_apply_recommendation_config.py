# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""recommendation 模板 → config.recommendation apply（含 fail closed）。"""

from __future__ import annotations

from jiuwenswarm.enterprise.config.config_provider import _apply_enterprise_policy
from jiuwenswarm.enterprise.config.effective.apply_recommendation_config import (
    apply_enterprise_recommendation_config_to_config,
    resolve_recommendation_config_row,
)
from jiuwenswarm.enterprise.config.effective.schemas import (
    EffectiveEnterpriseConfig,
    RoutingContext,
)


def _routing() -> RoutingContext:
    return RoutingContext(group_id="g1", bot_id="b1", user_id="u1")


def _enterprise(*, recommendation: list | None) -> EffectiveEnterpriseConfig:
    return EffectiveEnterpriseConfig(
        routing=_routing(),
        resource_id="b1",
        ref_template_id="tpl-1",
        recommendation=recommendation,
    )


def test_resolve_recommendation_config_row() -> None:
    row = {
        "template_id": "rec-1",
        "enabled": True,
        "topic_enabled": True,
        "prompt_enabled": False,
    }
    assert resolve_recommendation_config_row(_enterprise(recommendation=[row])) == row
    assert resolve_recommendation_config_row(None) is None
    assert resolve_recommendation_config_row(_enterprise(recommendation=None)) is None
    assert resolve_recommendation_config_row(_enterprise(recommendation=[])) is None
    disabled = {
        "template_id": "rec-1",
        "enabled": False,
        "topic_enabled": True,
    }
    assert resolve_recommendation_config_row(_enterprise(recommendation=[disabled])) is None
    # 单值槽位：多行只认第 0 行；第 0 行停用不往后找
    second = {
        "template_id": "rec-2",
        "enabled": True,
        "topic_enabled": True,
        "prompt_enabled": True,
    }
    assert (
        resolve_recommendation_config_row(
            _enterprise(recommendation=[row, second])
        )
        == row
    )
    assert (
        resolve_recommendation_config_row(
            _enterprise(recommendation=[disabled, second])
        )
        is None
    )


def test_apply_row_overrides_yaml_and_strips_model_config() -> None:
    base = {
        "recommendation": {
            "topic_enabled": None,
            "prompt_enabled": None,
            "model": "old-model",
            "model_config": {"api_key": "secret", "model": "dedicated"},
        }
    }
    enterprise = _enterprise(
        recommendation=[
            {
                "template_id": "rec-1",
                "enabled": True,
                "topic_enabled": True,
                "prompt_enabled": True,
                "model": "catalog-model-1",
            }
        ]
    )

    merged, applied = apply_enterprise_recommendation_config_to_config(base, enterprise)

    assert applied is True
    assert merged["recommendation"]["topic_enabled"] is True
    assert merged["recommendation"]["prompt_enabled"] is True
    assert merged["recommendation"]["model"] == "catalog-model-1"
    assert "model_config" not in merged["recommendation"]
    assert base["recommendation"]["model"] == "old-model"
    assert base["recommendation"]["model_config"]["api_key"] == "secret"


def test_apply_fail_closed_when_no_template_overrides_yaml() -> None:
    base = {
        "recommendation": {
            "topic_enabled": True,
            "prompt_enabled": True,
            "model": "yaml-model",
            "model_config": {"api_key": "secret"},
        }
    }

    merged, applied = apply_enterprise_recommendation_config_to_config(base, None)
    assert applied is True
    assert merged["recommendation"]["topic_enabled"] is False
    assert merged["recommendation"]["prompt_enabled"] is False
    assert merged["recommendation"]["model"] == ""
    assert "model_config" not in merged["recommendation"]
    assert base["recommendation"]["topic_enabled"] is True

    merged2, applied2 = apply_enterprise_recommendation_config_to_config(
        base, _enterprise(recommendation=None)
    )
    assert applied2 is True
    assert merged2["recommendation"]["topic_enabled"] is False


def test_apply_enterprise_policy_includes_recommendation(monkeypatch) -> None:
    def _passthrough_models_mcp(base, loaded):
        return dict(base), False, False

    def _passthrough_memory(merged):
        return merged

    def _passthrough_permissions(merged, loaded):
        return merged, False

    def _passthrough_advanced(merged, loaded):
        return merged, False

    def _passthrough_a2ui(merged, loaded):
        return merged, False

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.config_provider.apply_enterprise_models_and_mcp",
        _passthrough_models_mcp,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.memory.config.merge_memory_config_into_config",
        _passthrough_memory,
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.apply_permissions.apply_enterprise_permissions_to_config",
        _passthrough_permissions,
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.apply_advanced_config.apply_enterprise_advanced_config_to_config",
        _passthrough_advanced,
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.apply_a2ui_config.apply_enterprise_a2ui_config_to_config",
        _passthrough_a2ui,
    )

    base = {"recommendation": {"topic_enabled": False, "prompt_enabled": False}}
    loaded = _enterprise(
        recommendation=[
            {
                "template_id": "rec-1",
                "enabled": True,
                "topic_enabled": True,
                "prompt_enabled": False,
                "model": "",
            }
        ]
    )
    out = _apply_enterprise_policy(base, loaded)
    assert out["recommendation"]["topic_enabled"] is True
    assert out["recommendation"]["prompt_enabled"] is False
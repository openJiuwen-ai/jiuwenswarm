# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Enterprise model template → config apply.

模型 ``retry_count`` 不再写入执行护栏，也不再强制打开模型异常检测。
"""

from __future__ import annotations

from jiuwenswarm.enterprise.config.effective.apply_models import (
    apply_enterprise_embedding_to_config,
    apply_enterprise_llm_models_to_config,
    apply_enterprise_models_to_config,
)
from jiuwenswarm.enterprise.config.effective.schemas import (
    EffectiveEnterpriseConfig,
    RoutingContext,
    TemplateRefSlot,
)


def _routing() -> RoutingContext:
    return RoutingContext(group_id="g1", bot_id="b1", user_id="u1")


def _enterprise_with_default_model(*, retry_count: int | None = 3) -> EffectiveEnterpriseConfig:
    entity: dict = {
        "template_name": "default",
        "template_id": "tpl-m1",
        "api_base": "https://example.com",
        "api_key": "sk-test",
        "model_id": "gpt-test",
        "model_provider": "OpenAI",
        "parameters": {},
    }
    if retry_count is not None:
        entity["retry_count"] = retry_count
    return EffectiveEnterpriseConfig(
        routing=_routing(),
        resource_id="b1",
        ref_template_id="tpl-1",
        models={TemplateRefSlot.DEFAULT_MODEL.value: [entity]},
    )


def test_model_retry_does_not_change_anomaly_rail() -> None:
    """retry_count 只留在模型客户端兼容字段，不改护栏开关和重试次数。"""
    base = {
        "models": {},
        "execution_guard": {
            "model_anomaly_detection_rail": {
                "enabled": False,
                "transient_max_retries": 3,
                "max_retries": 2,
            },
        },
    }
    merged, applied = apply_enterprise_models_to_config(
        base, _enterprise_with_default_model(retry_count=0)
    )
    assert applied is True
    rail = merged["execution_guard"]["model_anomaly_detection_rail"]
    assert rail["enabled"] is False
    assert rail["transient_max_retries"] == 3
    assert rail["max_retries"] == 2
    assert merged["models"]["default"]["model_client_config"]["max_retries"] == 0
    assert "transient_max_retries" not in merged["models"]["default"]
    assert base["execution_guard"]["model_anomaly_detection_rail"]["transient_max_retries"] == 3


def test_model_apply_keeps_yaml_rail_when_retry_count_absent() -> None:
    """缺省 retry_count 时 yaml 护栏原样保留。"""
    base = {
        "models": {},
        "execution_guard": {
            "model_anomaly_detection_rail": {
                "enabled": True,
                "transient_max_retries": 7,
            },
        },
    }
    merged, applied = apply_enterprise_models_to_config(
        base, _enterprise_with_default_model(retry_count=None)
    )
    assert applied is True
    rail = merged["execution_guard"]["model_anomaly_detection_rail"]
    assert rail["enabled"] is True
    assert rail["transient_max_retries"] == 7
    assert "max_retries" not in merged["models"]["default"]["model_client_config"]


def test_model_apply_does_not_create_execution_guard() -> None:
    """没有 yaml 护栏段时，模型套用也不新建。"""
    base: dict = {"models": {}}
    merged, applied = apply_enterprise_models_to_config(
        base, _enterprise_with_default_model(retry_count=3)
    )
    assert applied is True
    assert "execution_guard" not in merged
    assert "execution_guard" not in base


def test_default_model_slot_expands_all_entries_for_switching() -> None:
    """default_model 多模板应全部写入 models.defaults，首项作为启动默认。"""
    entities = [
        {
            "template_name": "primary",
            "template_id": "tpl-m1",
            "api_base": "https://a.example.com",
            "api_key": "sk-a",
            "model_id": "model-a",
            "model_provider": "OpenAI",
            "parameters": {"temperature": 0.1},
        },
        {
            "template_name": "secondary",
            "template_id": "tpl-m2",
            "api_base": "https://b.example.com",
            "api_key": "sk-b",
            "model_id": "model-b",
            "model_provider": "OpenAI",
            "parameters": {"temperature": 0.2},
        },
    ]
    enterprise = EffectiveEnterpriseConfig(
        routing=_routing(),
        resource_id="b1",
        ref_template_id="tpl-1",
        models={TemplateRefSlot.DEFAULT_MODEL.value: entities},
    )
    merged, applied = apply_enterprise_models_to_config({"models": {}, "react": {}}, enterprise)
    assert applied is True
    defaults = merged["models"]["defaults"]
    assert len(defaults) == 2
    assert defaults[0]["model_client_config"]["model_name"] == "model-a"
    assert defaults[1]["model_client_config"]["model_name"] == "model-b"
    # 切换契约：template_id → model_id；template_name → alias。
    assert defaults[0]["model_id"] == "tpl-m1"
    assert defaults[0]["alias"] == "primary"
    assert defaults[1]["model_id"] == "tpl-m2"
    assert defaults[1]["alias"] == "secondary"
    assert merged["models"]["default"]["model_client_config"]["model_name"] == "model-a"
    assert merged["react"]["model_name"] == "model-a"


def test_enterprise_multimodal_slots_follow_template_and_drop_workspace_leftovers() -> None:
    """没配的多模态槽位不能沿用工作区 yaml；配了的槽位写入并启用。"""
    video_entity = {
        "template_name": "video",
        "template_id": "tpl-video",
        "api_base": "https://video.example.com",
        "api_key": "sk-video",
        "model_id": "video-model",
        "model_provider": "OpenAI",
        "parameters": {},
    }
    enterprise = EffectiveEnterpriseConfig(
        routing=_routing(),
        resource_id="b1",
        ref_template_id="tpl-1",
        models={TemplateRefSlot.VIDEO_MODEL.value: [video_entity]},
    )
    base = {
        "models": {
            "video": {
                "enabled": False,
                "model_client_config": {
                    "api_base": "https://stale.example.com",
                    "api_key": "stale",
                    "model_name": "stale-video",
                    "client_provider": "OpenAI",
                },
            },
            "vision": {
                "enabled": True,
                "model_client_config": {
                    "api_base": "https://stale.example.com",
                    "api_key": "stale",
                    "model_name": "stale-vision",
                    "client_provider": "OpenAI",
                },
            },
        }
    }
    merged, applied = apply_enterprise_models_to_config(base, enterprise)
    assert applied is True
    assert "vision" not in merged["models"]
    assert merged["models"]["video"]["enabled"] is True
    assert merged["models"]["video"]["model_client_config"]["model_name"] == "video-model"
    assert "vision" in base["models"]


def test_llm_and_embedding_apply_are_independent() -> None:
    """大模型和向量模型分别写入各自槽位。"""
    enterprise = EffectiveEnterpriseConfig(
        routing=_routing(),
        resource_id="b1",
        ref_template_id="tpl-1",
        models={
            TemplateRefSlot.DEFAULT_MODEL.value: [
                {
                    "template_name": "default",
                    "template_id": "tpl-m1",
                    "api_base": "https://example.com",
                    "api_key": "sk-test",
                    "model_id": "gpt-test",
                    "model_provider": "OpenAI",
                    "parameters": {},
                }
            ]
        },
        embedding=[
            {
                "api_key": "sk-embed",
                "api_base": "https://embed.example.com",
                "model_id": "embed-model",
            }
        ],
    )
    llm_merged, llm_applied = apply_enterprise_llm_models_to_config(
        {"models": {}, "embed": {"embed_model": "stale"}},
        enterprise,
    )
    assert llm_applied is True
    assert llm_merged["models"]["default"]["model_client_config"]["model_name"] == "gpt-test"
    assert llm_merged["embed"]["embed_model"] == "stale"

    embed_merged, embed_applied = apply_enterprise_embedding_to_config(
        {"models": {"default": {"model_client_config": {"model_name": "stale"}}}},
        enterprise,
    )
    assert embed_applied is True
    assert embed_merged["embed"] == {
        "embed_api_key": "sk-embed",
        "embed_base_url": "https://embed.example.com",
        "embed_model": "embed-model",
    }
    assert embed_merged["models"]["default"]["model_client_config"]["model_name"] == "stale"

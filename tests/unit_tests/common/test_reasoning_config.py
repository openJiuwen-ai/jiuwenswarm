# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import pytest

from jiuwenswarm.common.reasoning_config import (
    normalize_reasoning_provider_kind,
    resolve_reasoning_target,
)


@pytest.mark.parametrize("model", ["deepseek-v4.1-flash", "deepseek-v4.1-flash-1017", "DeepSeek-V4.1-Flash"])
def test_v4_1_models_resolve_on_direct_deepseek(model):
    assert resolve_reasoning_target(
        client_provider="openai",
        api_base="https://api.deepseek.com/v1",
        model_name=model,
    ) == ("deepseek_official", model.lower())


def test_v4_1_model_resolves_on_bailian():
    assert resolve_reasoning_target(
        client_provider="openai",
        api_base="https://dashscope.aliyuncs.com/compatible-mode/v1",
        model_name="deepseek-v4.1-flash",
    ) == ("dashscope_bailian", "deepseek-v4.1-flash")


def test_v4_1_model_stays_untouched_outside_direct_channels():
    assert resolve_reasoning_target(
        client_provider="openai",
        api_base="https://api.modelarts-maas.com/v1",
        model_name="deepseek-v4.1-flash",
    ) is None


def test_unlisted_model_stays_untouched_on_direct_channel():
    assert resolve_reasoning_target(
        client_provider="openai",
        api_base="https://api.deepseek.com/v1",
        model_name="deepseek-chat",
    ) is None


@pytest.mark.parametrize("alias", ["deepseek_official", "deepseek", "DeepSeek-Official"])
def test_explicit_provider_opens_custom_gateway_and_model_name(alias):
    """配置化开放：显式 reasoning_provider 跳过 host / 模型名白名单。"""
    assert resolve_reasoning_target(
        client_provider="openai",
        api_base="http://custom-gateway.example/llm",
        model_name="deepseek",
        explicit_provider=alias,
    ) == ("deepseek_official", "deepseek")


@pytest.mark.parametrize("alias", ["dashscope_bailian", "bailian", "dashscope"])
def test_explicit_provider_dashscope_alias(alias):
    assert resolve_reasoning_target(
        client_provider="openai",
        api_base="http://custom-gateway.example/llm",
        model_name="custom-model",
        explicit_provider=alias,
    ) == ("dashscope_bailian", "custom-model")


def test_unknown_explicit_provider_falls_back_to_whitelist():
    # 非法配置值不改写默认判定：自定义网关仍不命中白名单
    assert resolve_reasoning_target(
        client_provider="openai",
        api_base="http://custom-gateway.example/llm",
        model_name="deepseek",
        explicit_provider="typo-provider",
    ) is None


def test_explicit_provider_still_requires_openai_sdk_provider():
    assert resolve_reasoning_target(
        client_provider="anthropic",
        api_base="http://custom-gateway.example/llm",
        model_name="deepseek",
        explicit_provider="deepseek_official",
    ) is None


def test_normalize_reasoning_provider_kind():
    assert normalize_reasoning_provider_kind("deepseek") == "deepseek_official"
    assert normalize_reasoning_provider_kind(" bailian ") == "dashscope_bailian"
    assert normalize_reasoning_provider_kind("unknown") is None
    assert normalize_reasoning_provider_kind(None) is None
    assert normalize_reasoning_provider_kind(True) is None

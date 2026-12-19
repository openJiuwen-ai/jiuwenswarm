# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Kimi requests must omit temperature/top_p entirely."""

import pytest

from jiuwenswarm.common.kimi_sampling_patch import omit_kimi_sampling_params
from jiuwenswarm.common.reasoning_config import is_kimi_sampling_target

_AGGREGATOR_BASE = "https://aggregator.example.com/v1"


@pytest.mark.parametrize(
    "model_name",
    [
        "kimi-k3",
        "KIMI-K2.6",
        "moonshotai/Kimi-K2.7-Code",
        "kimi_k2.6",
        "Kimi_K25",
        "Kimi_K3.1_Pro_VE",
        "Kimi_K2_Turbo_Preview",
        "Kimi K3.1 Pro",
    ],
)
def test_detects_kimi_model_ids(model_name: str) -> None:
    assert is_kimi_sampling_target(_AGGREGATOR_BASE, model_name)


@pytest.mark.parametrize(
    "model_name",
    ["kimchi-1", "kimono-pro", "moonshot-v1-8k", "Kimi2", "seed-2.0-mini"],
)
def test_ignores_non_kimi_names(model_name: str) -> None:
    assert not is_kimi_sampling_target(_AGGREGATOR_BASE, model_name)


@pytest.mark.parametrize(
    "api_base",
    ["https://api.moonshot.cn/v1", "https://api.kimi.com/coding/v1"],
)
def test_detects_official_hosts_with_alias_model(api_base: str) -> None:
    assert is_kimi_sampling_target(api_base, "my-deployment")


def test_omit_drops_sampling_fields_for_kimi() -> None:
    params = {
        "model": "Kimi_K3.1_Pro_VE",
        "temperature": 1.0,
        "top_p": 0.95,
        "max_tokens": 64,
        "stream": True,
    }
    omit_kimi_sampling_params(params, _AGGREGATOR_BASE)
    assert params == {
        "model": "Kimi_K3.1_Pro_VE",
        "max_tokens": 64,
        "stream": True,
    }


def test_omit_keeps_sampling_fields_for_non_kimi() -> None:
    params = {"model": "seed-2.0-mini", "temperature": 0.6, "top_p": 0.1}
    omit_kimi_sampling_params(params, _AGGREGATOR_BASE)
    assert params == {"model": "seed-2.0-mini", "temperature": 0.6, "top_p": 0.1}

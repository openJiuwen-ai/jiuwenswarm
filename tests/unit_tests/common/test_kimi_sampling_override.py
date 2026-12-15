# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Kimi sampling override must follow the model ID across aggregators."""

import pytest

from jiuwenswarm.common.reasoning_config import resolve_sampling_override
from jiuwenswarm.common.reasoning_injector import inject_reasoning_params

_EXPECTED = {"temperature": 1.0, "top_p": 0.95}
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
def test_override_follows_kimi_model_ids(model_name: str) -> None:
    assert resolve_sampling_override(_AGGREGATOR_BASE, model_name) == _EXPECTED


@pytest.mark.parametrize(
    "model_name",
    ["kimchi-1", "kimono-pro", "moonshot-v1-8k", "Kimi2", "seed-2.0-mini"],
)
def test_override_ignores_non_kimi_names(model_name: str) -> None:
    assert resolve_sampling_override(_AGGREGATOR_BASE, model_name) is None


@pytest.mark.parametrize(
    "api_base",
    ["https://api.moonshot.cn/v1", "https://api.kimi.com/coding/v1"],
)
def test_override_covers_official_hosts(api_base: str) -> None:
    assert resolve_sampling_override(api_base) == _EXPECTED


def test_inject_forces_sampling_for_aggregated_kimi() -> None:
    injected = inject_reasoning_params(
        model_client_config={
            "api_base": _AGGREGATOR_BASE,
            "model_name": "Kimi_K3.1_Pro",
        },
        model_config_obj={"temperature": 0.95},
    )
    assert injected == _EXPECTED


def test_inject_keeps_sampling_for_non_kimi() -> None:
    injected = inject_reasoning_params(
        model_client_config={
            "api_base": _AGGREGATOR_BASE,
            "model_name": "seed-2.0-mini",
        },
        model_config_obj={"temperature": 0.6},
    )
    assert injected == {"temperature": 0.6}

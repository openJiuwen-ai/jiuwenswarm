# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Shared connection defaults for catalogue migration and realtime providers."""

REALTIME_FIELD_DEFAULTS = {
    "qwen_omni_realtime_url": "wss://dashscope.aliyuncs.com/api-ws/v1/realtime",
    "qwen_omni_model": "qwen3.5-omni-flash-realtime",
    "qwen_omni_voice": "Tina",
    "doubao_realtime_url": "wss://openspeech.bytedance.com/api/v3/realtime",
    "doubao_model": "1.3.0.0",  # NOSONAR: Seed model version identifier, not an IP address.
    "doubao_voice": "zh_female_vv_jupiter_bigtts",
}

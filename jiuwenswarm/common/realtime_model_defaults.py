# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Shared connection defaults for catalogue migration and realtime providers."""

import json
from pathlib import Path

with (Path(__file__).resolve().parent.parent / "resources" / "realtime_models.json").open(encoding="utf-8") as stream:
    REALTIME_MODEL_PRESETS = json.load(stream)

REALTIME_FIELD_DEFAULTS = {
    f"{provider}_{suffix}": preset[field]
    for provider, preset in REALTIME_MODEL_PRESETS.items()
    for suffix, field in (("realtime_url", "api_base"), ("model", "model_name"), ("voice", "voice"))
}

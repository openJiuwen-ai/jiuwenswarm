# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Channel predicate shared without loading A2UI renderers or stores."""

A2UI_CHANNEL_ID = "web"


def is_a2ui_channel(channel: str | None) -> bool:
    """Return whether the channel can natively run A2UI."""
    return str(channel or "").strip().lower() == A2UI_CHANNEL_ID

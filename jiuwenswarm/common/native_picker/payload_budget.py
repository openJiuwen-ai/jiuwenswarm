# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared payload budget and display-text encoding helpers for file pickers."""

from __future__ import annotations

import json
from typing import Any

from agent_gateway.common.ws_limits import AGENT_WS_SEND_BUDGET_BYTES

# Leave 512 KiB of the internal 6 MiB send budget for the E2A envelope.
PICKER_BUDGET_BYTES = AGENT_WS_SEND_BUDGET_BYTES - 512 * 1024


def base64_size(raw_size: int) -> int:
    return 4 * ((raw_size + 2) // 3)


def files_envelope_bytes() -> int:
    return len(
        json.dumps({"files": [], "cancelled": False}, ensure_ascii=False).encode("utf-8")
    )


def wire_item_bytes(item: dict[str, Any], *, first: bool) -> int:
    size = len(json.dumps(item, ensure_ascii=False).encode("utf-8"))
    return size + (0 if first else 2)


def is_safe_display_text(value: str) -> bool:
    """Reject strings that cannot round-trip through UTF-8 or came from lossy decoding."""
    if "\ufffd" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True

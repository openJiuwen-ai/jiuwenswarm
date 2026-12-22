# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Mask sensitive MCP payload fields before returning them to clients."""

from __future__ import annotations

from typing import Any

# Field-name substrings treated as secrets / tokens when masking responses.
_MCP_KEY_SENSITIVE_SUBSTRINGS = frozenset({
    "api_key", "access_key", "secret_key", "project_id",
    "auth_code", "auth_token", "amap_key", "map_ak",
    "token", "authorization", "secret",
})


def mask_sensitive_fields(payload: Any) -> Any:
    """Recursively mask secret-looking keys/values in MCP payloads."""
    if isinstance(payload, dict):
        masked: dict[str, Any] = {}
        for key, value in payload.items():
            key_text = str(key).lower()
            value_text = value.lower() if isinstance(value, str) else ""
            key_sensitive = any(t in key_text for t in _MCP_KEY_SENSITIVE_SUBSTRINGS)
            value_sensitive = any(
                t in value_text for t in ("bearer ", "api-key ", "secret-")
            )
            if (key_sensitive or value_sensitive) and not isinstance(
                value, (dict, list)
            ):
                masked[key] = "***"
            else:
                masked[key] = mask_sensitive_fields(value)
        return masked
    if isinstance(payload, list):
        return [mask_sensitive_fields(item) for item in payload]
    return payload


# Compat alias for call sites / tests that still use the private name.
_mask_sensitive_fields = mask_sensitive_fields

__all__ = ["mask_sensitive_fields", "_mask_sensitive_fields"]

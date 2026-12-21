# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Raised when chat.send cannot register a requested MCP."""

from __future__ import annotations

from typing import Any

ENTERPRISE_PRESET_MCP_UNAVAILABLE = "enterprise_preset_mcp_unavailable"


class RequestedMcpUnavailable(RuntimeError):
    """The session asked for MCP names that failed to register.

    ``preset_names`` lists enterprise template connectors with no local config.
    Only those names are sent to the client so it can turn their switches off.
    Personal and local-config failures stay a plain error; list-state pruning
    still owns their switches.
    """

    def __init__(self, names: list[str], preset_names: list[str] | None = None) -> None:
        ordered = [str(name) for name in names if str(name).strip()]
        self.preset_names = [str(name) for name in (preset_names or []) if str(name).strip()]
        super().__init__("Requested MCP capability unavailable: " + ", ".join(ordered))

    def wire_fields(self) -> dict[str, Any]:
        if not self.preset_names:
            return {}
        return {
            "code": ENTERPRISE_PRESET_MCP_UNAVAILABLE,
            "mcp_names": list(self.preset_names),
        }

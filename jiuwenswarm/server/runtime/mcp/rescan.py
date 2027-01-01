# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Manual MCP rescan RPC: force a scan for an installed/discoverable package."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

_MCP_SCAN_ROOT_IDS = ("mcp.local", "mcp.hub", "mcp.builtin")
_MAX_NAME_BYTES = 255 - len(".json")
_UNSAFE_NAME_CHARS = frozenset("/\\:\0")


def _invalid(detail: str) -> tuple[bool, dict[str, Any]]:
    return False, {
        "success": False,
        "code": "invalid_params",
        "error_code": "invalid_params",
        "detail": detail,
    }


def _unavailable(detail: str = "扫描模块不可用") -> tuple[bool, dict[str, Any]]:
    return False, {
        "success": False,
        "code": "scan_unavailable",
        "error_code": "scan_unavailable",
        "scan_status": "unavailable",
        "scan_reason": "skillscan_not_configured",
        "detail": detail,
    }


def _disabled() -> tuple[bool, dict[str, Any]]:
    return False, {
        "success": False,
        "code": "scan_disabled",
        "error_code": "scan_disabled",
        "scan_status": "untracked",
        "scan_reason": "scan_monitor_disabled",
        "detail": "当前未开启安全扫描（仅 AgentOS 部署可开启）",
    }


def _safe_target_name(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    text = value.strip()
    if not text:
        raise ValueError(f"缺少参数: {field}")
    try:
        encoded = text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError(f"{field} must be valid UTF-8") from exc
    if len(encoded) > _MAX_NAME_BYTES:
        raise ValueError(f"{field} must be at most {_MAX_NAME_BYTES} bytes")
    if text in {".", ".."} or any(char in text for char in _UNSAFE_NAME_CHARS):
        raise ValueError(f"{field} contains invalid path characters")
    return text


async def execute_rescan(
    params: dict[str, Any] | None,
) -> tuple[bool, dict[str, Any]]:
    """Handle ``mcp.rescan``. Returns ``(ok, payload)``.

    Only installed/discoverable MCP packages (``mcp_package_dirs`` roots) are
    allowed. Disabled/non-AgentOS deployments return before touching the scan
    ledger so the non-AgentOS path stays inert.
    """
    params = params if isinstance(params, dict) else {}
    try:
        name = _safe_target_name(params.get("name"), "name")
        raw_asset_id = params.get("asset_id")
        asset_id = (
            name
            if raw_asset_id is None
            or (isinstance(raw_asset_id, str) and not raw_asset_id.strip())
            else _safe_target_name(raw_asset_id, "asset_id")
        )
        raw_root_id = params.get("root_id")
        root_id: str | None = None
        if raw_root_id is not None and not (
            isinstance(raw_root_id, str) and not raw_root_id.strip()
        ):
            if not isinstance(raw_root_id, str):
                raise ValueError("root_id must be a string")
            root_id = raw_root_id.strip()
            if root_id not in _MCP_SCAN_ROOT_IDS:
                raise ValueError(
                    f"root_id must be one of: {', '.join(_MCP_SCAN_ROOT_IDS)}"
                )
    except ValueError as exc:
        return _invalid(str(exc))

    try:
        from jiuwenswarm.common.asset_scan import (
            ASSET_KIND_AGENT_MCP,
            flatten_scan_summary,
            get_scan_service,
            mcp_scan_root_ids,
            resolve_scan_config,
        )
    except Exception:  # noqa: BLE001
        return _unavailable()

    try:
        cfg = resolve_scan_config()
    except Exception:  # noqa: BLE001
        logger.warning("[mcp.rescan] scan config resolution failed", exc_info=True)
        return _unavailable()
    if not cfg.enabled:
        return _disabled()

    try:
        result = await get_scan_service().rescan_asset(
            asset_id,
            root_ids=(root_id,) if root_id else mcp_scan_root_ids(),
            asset_kind=ASSET_KIND_AGENT_MCP,
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("[mcp.rescan] failed for %s: %s", name, exc)
        return False, {
            "success": False,
            "code": "MCP_INTERNAL",
            "error_code": "MCP_INTERNAL",
            "detail": str(exc),
        }
    if not result.get("success"):
        return False, result
    summary = result.pop("scan", None) or {}
    payload = dict(result)
    payload.update(flatten_scan_summary(summary))
    return True, payload


__all__ = ["execute_rescan"]

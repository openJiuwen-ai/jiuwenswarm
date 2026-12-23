# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""WorkSwarm updater Web RPC handlers hosted by the jiuwenswarm extension."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from jiuwenswarm.common.config import update_updater_in_config
from jiuwenswarm.common.updater import DEFAULT_SOURCE_CONFIG, UpdaterService

logger = logging.getLogger(__name__)

_DESKTOP_RELEASE_API_TYPES = frozenset({"gitcode", "github"})


def register_updater_handlers(channel: Any, service: UpdaterService | None = None) -> None:
    """Register ``updater.*`` RPC methods on the Gateway Web channel."""
    updater_service = service or UpdaterService()

    async def _send_error(ws, req_id, method, exc):
        logger.warning("[%s] 更新器请求失败: %s", method, exc)
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code="INTERNAL_ERROR")

    async def _updater_get_status(ws, req_id, params, session_id):
        try:
            await channel.send_response(
                ws, req_id, ok=True, payload=updater_service.get_status()
            )
        except Exception as exc:  # noqa: BLE001
            await _send_error(ws, req_id, "updater.get_status", exc)

    async def _updater_check(ws, req_id, params, session_id):
        try:
            manual = (
                bool((params or {}).get("manual", False)) if isinstance(params, dict) else False
            )
            payload = await asyncio.to_thread(updater_service.check, manual)
            await channel.send_response(ws, req_id, ok=True, payload=payload)
        except Exception as exc:  # noqa: BLE001
            await _send_error(ws, req_id, "updater.check", exc)

    async def _updater_download(ws, req_id, params, session_id):
        try:
            payload = updater_service.start_download()
            await channel.send_response(ws, req_id, ok=True, payload=payload)
        except Exception as exc:  # noqa: BLE001
            await _send_error(ws, req_id, "updater.download", exc)

    async def _updater_upgrade(ws, req_id, params, session_id):
        try:
            payload = await asyncio.to_thread(updater_service.start_upgrade)
            await channel.send_response(ws, req_id, ok=True, payload=payload)
        except Exception as exc:  # noqa: BLE001
            await _send_error(ws, req_id, "updater.upgrade", exc)

    async def _updater_get_conf(ws, req_id, params, session_id):
        try:
            await channel.send_response(
                ws, req_id, ok=True, payload=updater_service.get_runtime_config()
            )
        except Exception as exc:  # noqa: BLE001
            await _send_error(ws, req_id, "updater.get_conf", exc)

    async def _updater_reset_source(ws, req_id, params, session_id):
        try:
            update_updater_in_config(dict(DEFAULT_SOURCE_CONFIG))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[updater.reset_source] 写回更新配置失败: %s", exc)
            await channel.send_response(
                ws, req_id, ok=False, error=str(exc), code="INTERNAL_ERROR"
            )
            return
        await channel.send_response(
            ws, req_id, ok=True, payload=updater_service.get_runtime_config()
        )

    async def _updater_set_conf(ws, req_id, params, session_id):
        if not isinstance(params, dict):
            await channel.send_response(
                ws, req_id, ok=False, error="params must be object", code="BAD_REQUEST"
            )
            return

        updates: dict[str, Any] = {}
        if "enabled" in params:
            updates["enabled"] = bool(params.get("enabled"))
        for key in ("desktop_release_api_type", "release_api_type"):
            if key in params:
                api_type = str(params.get(key) or "").strip().lower()
                if api_type not in _DESKTOP_RELEASE_API_TYPES:
                    await channel.send_response(
                        ws,
                        req_id,
                        ok=False,
                        error="desktop_release_api_type must be gitcode or github",
                        code="BAD_REQUEST",
                    )
                    return
                updates["desktop_release_api_type"] = api_type
                break
        for key in (
            "repo_owner",
            "repo_name",
            "release_api_url",
            "asset_name_pattern",
            "pypi_mirror",
        ):
            if key in params:
                updates[key] = str(params.get(key) or "").strip()
        for plat in ("windows", "macos", "linux"):
            key = f"asset_name_pattern_{plat}"
            if key in params:
                updates[key] = str(params.get(key) or "").strip()
        if "timeout_seconds" in params:
            try:
                updates["timeout_seconds"] = max(5, int(params.get("timeout_seconds")))
            except (TypeError, ValueError):
                await channel.send_response(
                    ws,
                    req_id,
                    ok=False,
                    error="timeout_seconds must be integer",
                    code="BAD_REQUEST",
                )
                return

        try:
            update_updater_in_config(updates)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[updater.set_conf] 写回更新配置失败: %s", exc)
            await channel.send_response(
                ws, req_id, ok=False, error=str(exc), code="INTERNAL_ERROR"
            )
            return
        await channel.send_response(
            ws, req_id, ok=True, payload=updater_service.get_runtime_config()
        )

    channel.register_method("updater.get_status", _updater_get_status)
    channel.register_method("updater.check", _updater_check)
    channel.register_method("updater.download", _updater_download)
    channel.register_method("updater.upgrade", _updater_upgrade)
    channel.register_method("updater.get_conf", _updater_get_conf)
    channel.register_method("updater.reset_source", _updater_reset_source)
    channel.register_method("updater.set_conf", _updater_set_conf)


__all__ = ["register_updater_handlers"]

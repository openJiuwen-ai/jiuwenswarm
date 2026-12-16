# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""MCP marketplace catalogue / install RPC operations.

Thin ``execute_*`` wrappers over :mod:`marketplace` for personal ``mcp_hub``
and the enterprise facade. Connection/auth lives in ``connection_ops``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)


async def execute_list(
    params: dict[str, Any] | None,
    *,
    metadata: dict[str, Any] | None = None,
    manager: Any | None = None,
    request: Any | None = None,
) -> tuple[bool, dict[str, Any]]:
    """List marketplace MCPs. Returns ``(ok, payload)``."""
    try:
        from jiuwenswarm.server.runtime.mcp.marketplace import list_mcps_with_hub

        params = params or {}
        filter_val = str(params.get("filter") or "").strip().lower() or None
        kwargs: dict[str, Any] = {
            "cache_mode": params.get("cache_mode"),
            "refresh": params.get("refresh") is True,
            "query": str(params.get("query") or ""),
            "source_id": str(params.get("source_id") or "").strip() or None,
            "metadata": metadata,
            "request": request,
        }
        if manager is not None:
            kwargs["manager"] = manager
        items = await list_mcps_with_hub(filter_val, **kwargs)
        payload: dict[str, Any] = {"type": "list", "items": items}
        if hasattr(items, "cache"):
            payload["cache"] = items.cache
        return True, payload
    except Exception as exc:  # noqa: BLE001
        logger.exception("[mcp] list failed: %s", exc)
        return False, {
            "type": "internal_error",
            "error": str(exc),
            "code": "MCP_INTERNAL",
        }


async def execute_show(
    params: dict[str, Any] | None,
    *,
    metadata: dict[str, Any] | None = None,
    manager: Any | None = None,
    request: Any | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Return one MCP detail with tools. Returns ``(ok, payload)``."""
    try:
        from jiuwenswarm.common.mcp_config import fill_mcp_tools_fallback
        from jiuwenswarm.server.runtime.mcp.marketplace import show_mcp_with_hub

        params = params or {}
        name = str(params.get("id") or params.get("name") or "").strip()
        if not name:
            raise ValueError("mcp id or name is required")
        show_kwargs: dict[str, Any] = {
            "source_id": str(params.get("source_id") or "").strip() or None,
            "metadata": metadata,
            "request": request,
        }
        if manager is not None:
            show_kwargs["manager"] = manager
        item = await show_mcp_with_hub(name, **show_kwargs)
        if item is None:
            raise KeyError(f"mcp '{name}' not found")
        await fill_mcp_tools_fallback(item, name)
        return True, {"type": "detail", "item": item}
    except KeyError as exc:
        return False, {
            "type": "show_failed",
            "error": str(exc),
            "code": "MCP_NOT_FOUND",
        }
    except ValueError as exc:
        return False, {
            "type": "bad_request",
            "error": str(exc),
            "code": "MCP_BAD_REQUEST",
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("[mcp] show failed: %s", exc)
        return False, {
            "type": "internal_error",
            "error": str(exc),
            "code": "MCP_INTERNAL",
        }


# Keep the combined server budget below the 180-second install client budget.
INSTALL_DOWNLOAD_TIMEOUT_SECONDS = 120.0
INSTALL_CONNECT_TIMEOUT_SECONDS = 30.0


async def execute_install(
    services: Any,
    params: dict[str, Any] | None,
    *,
    metadata: dict[str, Any] | None = None,
    manager: Any | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Download, install, and connect a Hub MCP. Returns ``(ok, payload)``."""
    try:
        from jiuwenswarm.server.runtime.mcp.connection_ops import run_mcp_connect_flow
        from jiuwenswarm.server.runtime.mcp.marketplace import install_hub_mcp
        from jiuwenswarm.server.runtime.mcp.registry import CliConnectError

        params = params or {}
        asset_id = str(params.get("id") or "").strip()
        install_kwargs: dict[str, Any] = {
            "source_id": str(params.get("source_id") or "").strip() or None,
            "version_id": str(params.get("version_id") or "").strip() or None,
            "package_name": str(params.get("package_name") or "").strip() or None,
            "metadata": metadata,
        }
        if manager is not None:
            install_kwargs["manager"] = manager
        item = await asyncio.wait_for(
            install_hub_mcp(asset_id, **install_kwargs),
            timeout=INSTALL_DOWNLOAD_TIMEOUT_SECONDS,
        )
        name = str(item.get("name") or "").strip()
        try:
            connect = await asyncio.wait_for(
                run_mcp_connect_flow(services, name, rollback_on_probe_failure=False),
                timeout=INSTALL_CONNECT_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            from jiuwenswarm.server.runtime.mcp.registry import cancel_connect

            cancel_connect(name)
            logger.warning("[mcp] install connection timed out: name=%s", name)
            connect = {
                "type": "connect_failed",
                "error": "Connection timed out; package remains installed. Retry mcp.connect.",
                "code": "MCP_INTERNAL",
                "name": name,
            }
        except asyncio.CancelledError:
            from jiuwenswarm.server.runtime.mcp.registry import cancel_connect

            cancel_connect(name)
            raise
        except CliConnectError as cli_exc:
            connect = {
                "type": "connect_failed",
                "error": str(cli_exc),
                "code": cli_exc.code,
                "runtime": cli_exc.runtime,
                "install_cmd": cli_exc.install_cmd,
                "name": name,
            }
        except Exception as connect_exc:  # noqa: BLE001
            logger.warning(
                "[mcp] install connect step failed for '%s': %s",
                name,
                connect_exc,
            )
            connect = {
                "type": "connect_failed",
                "error": str(connect_exc),
                "code": "MCP_INTERNAL",
                "name": name,
            }
        return True, {"type": "installed", "item": item, "connect": connect}
    except TimeoutError:
        logger.warning("[mcp] package installation timed out: id=%s", asset_id)
        return False, {
            "type": "install_failed",
            "error": "Package installation timed out. Check installation status before retrying.",
            "code": "MCP_INTERNAL",
        }
    except (KeyError, ValueError) as exc:
        return False, {
            "type": "install_failed",
            "error": str(exc),
            "code": "MCP_BAD_REQUEST",
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("[mcp] install failed: %s", exc)
        return False, {
            "type": "install_failed",
            "error": str(exc),
            "code": "MCP_INTERNAL",
        }


async def execute_uninstall(
    services: Any,
    params: dict[str, Any] | None,
) -> tuple[bool, dict[str, Any]]:
    """Disconnect and remove an installed Hub MCP. Returns ``(ok, payload)``."""
    try:
        from jiuwenswarm.server.runtime.mcp.marketplace import uninstall_hub_mcp

        params = params or {}
        asset_id = str(params.get("id") or "").strip()
        item = await asyncio.to_thread(uninstall_hub_mcp, asset_id)
        name = str(item.get("name") or "").strip()
        applied = True
        error_message = ""
        agent_manager = getattr(services, "agent_manager", None)
        if agent_manager is not None and name:
            try:
                await asyncio.wait_for(
                    asyncio.shield(agent_manager.apply_mcp_change(name, "remove")),
                    timeout=15.0,
                )
            except asyncio.TimeoutError:
                applied = False
                error_message = (
                    "MCP unregister timed out (package removed; server will "
                    "clear on next reload)"
                )
                logger.warning(
                    "[mcp] apply_mcp_change after Hub uninstall timed out for '%s'",
                    name,
                )
            except asyncio.CancelledError:
                logger.warning(
                    "[mcp] apply_mcp_change after Hub uninstall CancelledError "
                    "for '%s'",
                    name,
                )
                raise
            except Exception as reload_exc:  # noqa: BLE001
                applied = False
                error_message = str(reload_exc)
                logger.warning(
                    "[mcp] apply_mcp_change after Hub uninstall failed: %s",
                    reload_exc,
                )
            try:
                agent_manager.clear_mcp_credentials(name)
            except Exception as clear_exc:  # noqa: BLE001
                logger.warning(
                    "[mcp] clear_mcp_credentials after Hub uninstall failed: %s",
                    clear_exc,
                )
            try:
                await agent_manager.refresh_skill_rails()
            except Exception as skill_exc:  # noqa: BLE001
                logger.warning(
                    "[mcp] refresh_skill_rails after Hub uninstall failed: %s",
                    skill_exc,
                )
        if item.get("dir_pending") and name:
            from jiuwenswarm.common.mcp_config import discard_probed_mcp
            from jiuwenswarm.server.runtime.mcp.marketplace import (
                cleanup_hub_mcp_package_dir,
            )

            try:
                await discard_probed_mcp(name)
            except Exception as discard_exc:  # noqa: BLE001
                logger.warning(
                    "[mcp] drop probed MCP after Hub uninstall failed: %s",
                    discard_exc,
                )
            if await asyncio.to_thread(cleanup_hub_mcp_package_dir, name):
                item.pop("dir_pending", None)
            else:
                applied = False
                error_message = error_message or (
                    "MCP package directory is still in use; it will be removed after restart"
                )
        payload: dict[str, Any] = {
            "type": "uninstalled",
            "item": item,
            "applied": applied,
        }
        if error_message:
            payload["error"] = error_message
        return True, payload
    except (KeyError, ValueError) as exc:
        return False, {
            "type": "uninstall_failed",
            "error": str(exc),
            "code": "MCP_NOT_FOUND",
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("[mcp] uninstall failed: %s", exc)
        return False, {
            "type": "uninstall_failed",
            "error": str(exc),
            "code": "MCP_INTERNAL",
        }


async def execute_sources_providers(
    *,
    manager: Any | None = None,
    request: Any | None = None,
    metadata: dict[str, Any] | None = None,
) -> tuple[bool, dict[str, Any]]:
    """List connector catalogue sources. Returns ``(ok, payload)``."""
    # Personal edition has no SPI providers UI and no facade manager.
    if manager is None:
        return True, {"type": "list", "providers": []}
    try:
        from jiuwenswarm.server.runtime.mcp.marketplace import (
            list_connector_source_providers,
        )

        providers = await list_connector_source_providers(
            manager=manager,
            request=request,
            metadata=metadata,
        )
        return True, {"type": "list", "providers": providers}
    except Exception as exc:  # noqa: BLE001
        logger.exception("[mcp] sources.providers failed: %s", exc)
        return False, {
            "type": "internal_error",
            "error": str(exc),
            "code": "MCP_INTERNAL",
        }


__all__ = [
    "execute_install",
    "execute_list",
    "execute_show",
    "execute_sources_providers",
    "execute_uninstall",
]

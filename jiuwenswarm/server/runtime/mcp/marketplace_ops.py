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
        from jiuwenswarm.server.runtime.marketplace.listing import (
            CATEGORY_ID_TO_LABEL,
            build_category_facets,
            filter_cards,
            normalize_source,
            normalize_sources,
            package_name,
            paginate,
            resolve_category,
            sort_cards,
            validate_list_params,
        )
        from jiuwenswarm.server.runtime.mcp.marketplace import list_mcps_with_hub

        params = params or {}
        validate_list_params(params)
        filter_val = str(params.get("filter") or "").strip().lower() or None
        sources = normalize_sources(params.get("source"))
        category = resolve_category(params.get("category"))
        category_id = str(params.get("category_id") or "").strip()
        if not category and category_id:
            category = resolve_category(category_id)
        if category:
            mapped_id = next(
                (
                    key
                    for key, label in CATEGORY_ID_TO_LABEL.items()
                    if label == category
                ),
                "",
            )
            if mapped_id:
                category_id = mapped_id
        sort_by = str(params.get("sort_by") or "").strip().lower()
        order = str(params.get("order") or "desc").strip().lower()
        installed = params.get("installed")
        installed = installed if isinstance(installed, bool) else None
        query = str(params.get("query") or "").strip()
        kwargs: dict[str, Any] = {
            "cache_mode": params.get("cache_mode"),
            "refresh": params.get("refresh") is True,
            "query": query,
            # With a keyword the Hub would return one category only, which also
            # shrinks the facets; filter the category locally instead.
            "category_id": "" if query else category_id,
            "order_by": (
                sort_by
                if sort_by in {"update_time", "hot_score", "install_count"}
                else ""
            ),
            "desc": order != "asc",
            "source_id": str(params.get("source_id") or "").strip() or None,
            "metadata": metadata,
            "request": request,
        }
        if manager is not None:
            kwargs["manager"] = manager
        result = await list_mcps_with_hub(filter_val, **kwargs)
        raw_items = [dict(card) for card in result]
        for card in raw_items:
            card["source"] = normalize_source(card.get("source"))
            name = package_name(card)
            card.setdefault("package_name", name)
            card.setdefault("id", card.get("id") or name)
            if not str(card.get("name") or ""):
                card["name"] = name
        facets = build_category_facets(
            filter_cards(raw_items, sources=sources, query=query, installed=installed)
        )
        filtered = filter_cards(
            raw_items,
            sources=sources,
            category=category,
            query=query,
            installed=installed,
        )
        sorted_items = sort_cards(filtered, sort_by, order)
        page_result = paginate(sorted_items, params.get("page"), params.get("page_size"))
        filtered_total = bool(sources or category or installed is not None)
        if page_result.page is None:
            total = len(sorted_items)
        elif filtered_total:
            total = len(sorted_items)
        else:
            total = max(len(sorted_items), int(getattr(result, "total", len(sorted_items))))
        payload: dict[str, Any] = {
            "type": "list",
            "items": page_result.items,
            "total": total,
            "page": page_result.page or 1,
            "page_size": page_result.page_size,
            "has_more": page_result.has_more,
            "degraded": bool(getattr(result, "degraded", False)),
            "truncated": bool(getattr(result, "truncated", False)),
            "categories": facets,
        }
        if hasattr(result, "cache") and result.cache is not None:
            payload["cache"] = result.cache
        return True, payload
    except ValueError as exc:
        return False, {
            "type": "bad_request",
            "error": str(exc),
            "code": "MCP_BAD_REQUEST",
        }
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


async def _apply_remove_after_uninstall(
    services: Any, name: str
) -> tuple[bool, str]:
    """Unregister a removed MCP from the live agent and clear local state."""
    applied = True
    error_message = ""
    agent_manager = getattr(services, "agent_manager", None) or getattr(
        services, "_agent_manager", None
    )
    if agent_manager is None or not name:
        return applied, error_message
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
            "[mcp] apply_mcp_change after uninstall timed out for '%s'", name
        )
    except asyncio.CancelledError:
        logger.warning(
            "[mcp] apply_mcp_change after uninstall CancelledError for '%s'", name
        )
        raise
    except Exception as reload_exc:  # noqa: BLE001
        applied = False
        error_message = str(reload_exc)
        logger.warning(
            "[mcp] apply_mcp_change after uninstall failed: %s", reload_exc
        )
    try:
        agent_manager.clear_mcp_credentials(name)
    except Exception as clear_exc:  # noqa: BLE001
        logger.warning(
            "[mcp] clear_mcp_credentials after uninstall failed: %s", clear_exc
        )
    try:
        await agent_manager.refresh_skill_rails()
    except Exception as skill_exc:  # noqa: BLE001
        logger.warning(
            "[mcp] refresh_skill_rails after uninstall failed: %s", skill_exc
        )
    return applied, error_message


async def _enterprise_preset_names(request: Any) -> set[str]:
    """Names of template-delivered presets that must not be removed locally."""
    if request is None:
        return set()
    from jiuwenswarm.server.runtime.mcp.marketplace import (
        _enterprise_preset_card_from_entity,
        _is_enterprise_edition,
        _load_enterprise_preset_mcp_entities,
    )

    if not _is_enterprise_edition():
        return set()
    names: set[str] = set()
    for entity in await _load_enterprise_preset_mcp_entities(request):
        card = _enterprise_preset_card_from_entity(entity)
        if card is not None:
            names.add(str(card.get("name") or ""))
    return names


async def _uninstall_one(
    services: Any,
    identifier: Any,
    *,
    source_id: str | None = None,
    preset_names: set[str] | None = None,
) -> dict[str, Any]:
    """Remove one connector, dispatching by its resolved source."""
    from jiuwenswarm.server.runtime.mcp import registry
    from jiuwenswarm.server.runtime.mcp.marketplace import uninstall_hub_mcp
    from jiuwenswarm.server.runtime.mcp.state_store import get_mcp_record

    name = str(identifier or "").strip()
    if not name:
        return {"id": name, "ok": False, "code": "MCP_BAD_REQUEST", "error": "empty id"}
    if preset_names and name in preset_names:
        return {
            "id": name,
            "package_name": name,
            "source": "enterprise",
            "ok": False,
            "code": "MCP_BUILTIN_NOT_REMOVABLE",
            "error": "enterprise connector cannot be removed",
        }
    package = registry.resolve_package(name)
    source = ""
    package_name = name
    dir_pending = False
    if package is not None:
        source = registry.package_root_source(package)
        if source == "builtin":
            return {
                "id": name,
                "package_name": name,
                "source": "builtin",
                "ok": False,
                "code": "MCP_BUILTIN_NOT_REMOVABLE",
                "error": "builtin connector cannot be removed",
            }
        if source == "hub":
            item = await asyncio.to_thread(
                uninstall_hub_mcp, name, source_id=source_id
            )
            if not item.get("removed"):
                return {
                    "id": name,
                    "package_name": name,
                    "source": "hub",
                    "ok": False,
                    "code": "MCP_NOT_FOUND",
                    "error": f"mcp '{name}' not found",
                }
            package_name = str(item.get("name") or name)
            dir_pending = bool(item.get("dir_pending"))
        else:
            await asyncio.to_thread(registry.delete_local_mcp_package, name)
    else:
        item = await asyncio.to_thread(
            uninstall_hub_mcp, name, source_id=source_id
        )
        if item.get("removed"):
            source = "hub"
            package_name = str(item.get("name") or name)
            dir_pending = bool(item.get("dir_pending"))
        elif source_id:
            return {
                "id": name,
                "package_name": name,
                "source": "hub",
                "ok": False,
                "code": "MCP_NOT_FOUND",
                "error": f"mcp '{name}' not found",
            }
        else:
            try:
                await asyncio.to_thread(registry.delete_custom_mcp, name)
            except KeyError:
                return {
                    "id": name,
                    "package_name": name,
                    "source": "",
                    "ok": False,
                    "code": "MCP_NOT_FOUND",
                    "error": f"mcp '{name}' not found",
                }
            except ValueError as exc:
                if get_mcp_record(name) is None:
                    return {
                        "id": name,
                        "package_name": name,
                        "source": "",
                        "ok": False,
                        "code": "MCP_NOT_FOUND",
                        "error": str(exc),
                    }
                raise
            source = "local"
    applied, error_message = await _apply_remove_after_uninstall(services, package_name)
    if dir_pending:
        from jiuwenswarm.common.mcp_config import discard_probed_mcp
        from jiuwenswarm.server.runtime.mcp.marketplace import (
            cleanup_hub_mcp_package_dir,
        )

        try:
            await discard_probed_mcp(package_name)
        except Exception as discard_exc:  # noqa: BLE001
            logger.warning(
                "[mcp] drop probed MCP after Hub uninstall failed: %s",
                discard_exc,
            )
        if not await asyncio.to_thread(cleanup_hub_mcp_package_dir, package_name):
            applied = False
            error_message = error_message or (
                "MCP package directory is still in use; it will be removed after restart"
            )
    result: dict[str, Any] = {
        "id": name,
        "package_name": package_name,
        "source": source,
        "ok": True,
    }
    if not applied and error_message:
        result["applied"] = False
        result["error"] = error_message
    return result


async def execute_uninstall(
    services: Any,
    params: dict[str, Any] | None,
    *,
    request: Any | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Remove one or more connectors, dispatching by source."""
    try:
        params = params or {}
        raw_ids = params.get("ids")
        if raw_ids is None:
            raw_ids = params.get("names")
        if raw_ids is None and params.get("id"):
            raw_ids = [params.get("id")]
        if isinstance(raw_ids, str):
            raw_ids = [raw_ids]
        if not isinstance(raw_ids, (list, tuple)) or not raw_ids:
            return False, {
                "type": "bad_request",
                "error": "ids is required",
                "code": "MCP_BAD_REQUEST",
            }
        source_id = str(params.get("source_id") or "").strip() or None
        preset_names = await _enterprise_preset_names(request)
        results: list[dict[str, Any]] = []
        for identifier in raw_ids:
            try:
                results.append(
                    await _uninstall_one(
                        services,
                        identifier,
                        source_id=source_id,
                        preset_names=preset_names,
                    )
                )
            except (KeyError, ValueError) as exc:
                results.append(
                    {
                        "id": str(identifier),
                        "ok": False,
                        "code": "MCP_NOT_FOUND",
                        "error": str(exc),
                    }
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("[mcp] uninstall '%s' failed: %s", identifier, exc)
                results.append(
                    {
                        "id": str(identifier),
                        "ok": False,
                        "code": "MCP_INTERNAL",
                        "error": str(exc),
                    }
                )
        payload: dict[str, Any] = {
            "type": "uninstalled",
            "applied": all(result.get("ok") for result in results),
            "results": results,
        }
        return True, payload
    except Exception as exc:  # noqa: BLE001
        logger.exception("[mcp] uninstall failed: %s", exc)
        return False, {
            "type": "uninstall_failed",
            "error": str(exc),
            "code": "MCP_INTERNAL",
        }


async def execute_import_local(
    params: dict[str, Any] | None,
) -> tuple[bool, dict[str, Any]]:
    """Import a local connector package. Returns ``(ok, payload)``."""
    try:
        from jiuwenswarm.server.runtime.mcp.marketplace import import_local_mcp

        path = str((params or {}).get("path") or "").strip()
        if not path:
            return False, {
                "type": "bad_request",
                "error": "path is required",
                "code": "MCP_BAD_REQUEST",
            }
        item = await asyncio.to_thread(import_local_mcp, path)
        return True, {"type": "imported", **item}
    except ValueError as exc:
        return False, {
            "type": "bad_request",
            "error": str(exc),
            "code": "MCP_BAD_REQUEST",
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("[mcp] import_local failed: %s", exc)
        return False, {
            "type": "internal_error",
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
    "execute_import_local",
    "execute_install",
    "execute_list",
    "execute_show",
    "execute_sources_providers",
    "execute_uninstall",
]

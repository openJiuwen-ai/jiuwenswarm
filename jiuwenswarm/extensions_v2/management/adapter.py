# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AgentServer requests for the already assembled V2 package manager."""

from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, fields, is_dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any, ClassVar

from agent_gateway.common.extension_conflicts import ConflictChoiceError, conflict_failure_message
from agent_gateway.common.extension_packages import (
    STATE_VERSION, BuiltinPackageError, PreparedPackages, check_ids, collision_message, masked_packages,
)
from openjiuwen.core.extension import ActivationReport, ExtensionFailure
from openjiuwen.core.extension.bundle import bundle_version_dir, is_bundle_document, read_bundle_spec
from openjiuwen.core.extension.conflicts import EnableConflictPendingError, StartupConflictPendingError
from openjiuwen.core.extension.data.files import run_file_operation
from openjiuwen.core.extension.data.json_values import valid_package_id
from openjiuwen.core.extension.errors import OperationError
from openjiuwen.core.extension.install_report import PackageInstallState
from openjiuwen.core.extension.management import QueryResult
from openjiuwen.core.extension.manifest import load_manifest
from openjiuwen.core.extension.package_manager import PackageManager
from openjiuwen.core.extension.versions import parse_version

from jiuwenswarm.common.memory_config import bundled_memory_enabled
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2.assembly import get_extension_manager
from jiuwenswarm.extensions_v2.builtin_packages import stage_package
from jiuwenswarm.extensions_v2.builtin_webui import builtin_webui_enabled, save_builtin_webui_enabled
from jiuwenswarm.extensions_v2.management.readiness import wait_for_ready
from jiuwenswarm.extensions_v2.config import resolve_examples_dir, resolve_install_dir
from jiuwenswarm.extensions_v2.management import containers
from jiuwenswarm.extensions_v2.management.catalog import (
    MarketEntry,
    PackageNotFound,
    StateIndex,
    active_builtin_record,
    build_state_index,
    entry_from_root,
    find_entry,
    installed_version,
    list_builtin_packages,
    list_catalog,
    list_mine,
    merge_versions,
    project_detail,
    resolve_install_source,
)
from jiuwenswarm.extensions_v2.management.hub_catalog import (
    HUB_METRIC_FIELDS,
    get_hub_system_plugin,
    hub_detail,
    hub_file_content,
    hub_file_tree,
    list_hub_system_plugins,
)
from jiuwenswarm.extensions_v2.management.recovery import query_after_error
from jiuwenswarm.extensions_v2.management.registry import CODE_MANAGER_NOT_INITIALIZED, ExtensionManager
from jiuwenswarm.extensions_v2.manifest_io import (
    DOMAIN_AGENT_SERVER,
    DOMAIN_GATEWAY,
    DOMAIN_WEBUI,
    package_domain,
    read_manifest_document,
)
from jiuwenswarm.extensions_v2.webui_loading import selected_webui_versions
from jiuwenswarm.server.runtime.extension_package_manager import (
    list_package_files,
    read_package_file,
)
from jiuwenswarm.server.runtime.marketplace.extension_install_state import (
    ActiveInstance,
    ExtensionBundleRecord,
    ExtensionInstallRecord,
    ExtensionInstallState,
    bundle_copy_exists,
    record_copy_exists,
)
from jiuwenswarm.server.runtime.marketplace.hub_client import HubNotFoundError
from jiuwenswarm.server.runtime.marketplace.hub_extensions import download_system_plugin_archive
from jiuwenswarm.server.runtime.marketplace.listing import (
    CatalogResult,
    build_category_facets,
    filter_cards,
    normalize_sources,
    paginate,
    sort_cards,
)
from jiuwenswarm.server.runtime.gateway_adapter.base import GatewayAdapter, build_error_response

logger = logging.getLogger(__name__)

# Both packages and items carry the page, so inline avatars cost twice their encoded size.
_INLINE_AVATAR_PAGE_BYTES = 512 * 1024

_PACKAGE_NOT_FOUND = "PACKAGE_NOT_FOUND"


class _InstallIdentityMismatch(ValueError):
    """The selected ID or version does not match the install source."""


def _require_all_members(request: AgentRequest) -> bool:
    """True when the forwarding Gateway loads its own container members."""

    metadata = request.metadata
    return isinstance(metadata, dict) and metadata.get("extensions_v2_require_all_members") is True


@dataclass(frozen=True, slots=True)
class _Request:
    paths: tuple[Path, ...] = ()
    package_ids: tuple[str, ...] = ()
    package_id: str = ""
    path: str = ""
    scope: str = "catalog"
    refresh: bool = False
    enable: bool | None = None
    version: str = ""
    inspect: bool = False
    sources: tuple[str, ...] = ()
    category: str = ""
    query: str = ""
    page: int | None = None
    page_size: int | None = None
    sort_by: str = ""
    order: str = "desc"
    installed: bool | None = None
    conflicts_only: bool = False
    grouped: bool = False
    uninstall_ids: tuple[str, ...] = ()
    issue_id: str = ""
    locale: str = "zh"
    conflict_action: str = "disable"


_PACKAGE_CHANGE_METHODS = frozenset(
    {
        ReqMethod.EXTENSIONS_V2_IMPORT.value,
        ReqMethod.EXTENSIONS_V2_INSTALL.value,
        ReqMethod.EXTENSIONS_V2_UNINSTALL.value,
        ReqMethod.EXTENSIONS_V2_RELOAD.value,
        ReqMethod.EXTENSIONS_V2_SET_ENABLED.value,
    }
)


def _changed_packages(payload: Any) -> bool:
    """Whether a management result changed the active packages.

    A result that lists reports changed something only if one succeeded; a
    result without reports is treated as a change.
    """
    reports = payload.get("reports") if isinstance(payload, dict) else None
    if not reports:
        return True
    return any(
        (report.get("status") if isinstance(report, dict) else getattr(report, "status", None)) == "SUCCESS"
        for report in reports
    )


#: Upper bound for a request that arrives while the assembly is activating.
_MANAGER_READY_TIMEOUT_SECONDS = 10.0


def _activated_manager() -> ExtensionManager | None:
    """The manager only once its package activation finished."""
    manager = get_extension_manager()
    return manager if manager is not None and manager.initialized else None


def _manager_wait_seconds() -> float:
    """Wait only while an assembly is actually starting (#8411)."""
    from jiuwenswarm.extensions_v2.assembly import assembly_starting

    return _MANAGER_READY_TIMEOUT_SECONDS if assembly_starting() else 0.0


class PackageManagementAdapter(GatewayAdapter):
    """Validate management requests without reimplementing the Core lifecycle."""

    methods: ClassVar[frozenset[str]] = frozenset(
        {
            ReqMethod.EXTENSIONS_V2_QUERY.value,
            ReqMethod.EXTENSIONS_V2_CATALOG.value,
            ReqMethod.EXTENSIONS_V2_SHOW.value,
            ReqMethod.EXTENSIONS_V2_IMPORT.value,
            ReqMethod.EXTENSIONS_V2_INSTALL.value,
            ReqMethod.EXTENSIONS_V2_UNINSTALL.value,
            ReqMethod.EXTENSIONS_V2_RELOAD.value,
            ReqMethod.EXTENSIONS_V2_SET_ENABLED.value,
            ReqMethod.EXTENSIONS_V2_FILE_LIST.value,
            ReqMethod.EXTENSIONS_V2_FILE_READ.value,
        }
    )

    def __init__(self, on_packages_changed: Any = None) -> None:
        # Awaited after a committed package change so live agents pick up what
        # the packages contribute at build time (for example sub-agents).
        self._on_packages_changed = on_packages_changed

    async def handle(self, request: AgentRequest) -> AgentResponse:
        method = request.req_method.value if isinstance(request.req_method, ReqMethod) else request.req_method
        try:
            parsed = _parse_request(method, request.params)
        except ValueError as exc:
            return _error_response(request, str(exc), code="INVALID_PARAMS")

        manager = await wait_for_ready(_activated_manager, timeout=_manager_wait_seconds())
        if manager is None:
            if parsed.conflicts_only or parsed.issue_id:
                message = conflict_failure_message(parsed.locale, query=parsed.conflicts_only)
                return _error_response(request, message, code=None)
            return _error_response(request, "V2 package manager is unavailable", code=CODE_MANAGER_NOT_INITIALIZED)

        try:
            require_all_members = _require_all_members(request)
            payload = await _dispatch(manager, method, parsed, require_all_members=require_all_members)
        except (StartupConflictPendingError, EnableConflictPendingError) as exc:
            return _error_response(request, exc.message(parsed.locale), code=None)
        except ConflictChoiceError as exc:
            return _error_response(request, str(exc), code=None)
        except Exception as exc:  # noqa: BLE001 - keep management failures at the request boundary
            return await _dispatch_failure(request, manager, method, parsed, exc)
        should_notify = method in (ReqMethod.EXTENSIONS_V2_INSTALL.value, ReqMethod.EXTENSIONS_V2_IMPORT.value) or (
            method == ReqMethod.EXTENSIONS_V2_SET_ENABLED.value and parsed.enable is True
        )
        if should_notify and not parsed.inspect:
            # The package result is already committed; a notification-side failure
            # (config or state-store read) must not turn it into an error response.
            try:
                store = ExtensionInstallState.for_install_dir(resolve_install_dir())
                payload["ui_notified"] = await _notify_installed_packages(
                    payload.get("reports", ()), store,
                )
            except Exception:  # noqa: BLE001 - keep the management response authoritative
                logger.warning("[ExtensionsV2] package change UI notification failed", exc_info=True)
                payload["ui_notified"] = False
        is_change_request = method in _PACKAGE_CHANGE_METHODS and not parsed.inspect
        if self._on_packages_changed is not None and is_change_request and _changed_packages(payload):
            # Same rule as above: the package result is already committed.
            try:
                await self._on_packages_changed()
            except Exception:  # noqa: BLE001 - keep the management response authoritative
                logger.warning("[ExtensionsV2] agent reload after package change failed", exc_info=True)
        try:
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=_encode(payload),
                metadata=request.metadata,
                agent_ref=request.agent_ref,
            )
        except Exception:  # noqa: BLE001 - a received Report is not an unknown operation result
            logger.exception("[ExtensionsV2] could not encode management result")
            return _error_response(request, "Could not encode V2 package management result")


BUNDLED_MEMORY_ID = "agent-memory"


def _bundled_memory_entry(manager: ExtensionManager) -> MarketEntry:
    roots = manager.prepared_packages.roots
    root = next((path for path, row in roots if row["package_id"] == BUNDLED_MEMORY_ID), None)
    entry = entry_from_root(root) if root is not None else None
    if entry is None or entry.package_id != BUNDLED_MEMORY_ID or entry.is_bundle:
        raise PackageNotFound(BUNDLED_MEMORY_ID)
    return entry


def _apply_memory_switch(card: dict[str, Any]) -> None:
    """The memory handlers remain loaded when the application switch is off."""
    active = card["active"] and bundled_memory_enabled()
    card.update(active=active, enabled=active, canToggle=True, overallStatus="enabled" if active else "disabled")


def _builtin_webui_roots(manager: ExtensionManager) -> list[tuple[Path, Mapping[str, Any]]]:
    """The built-in WebUI packages this start ships; the AgentServer loads none of them."""
    policy = getattr(manager, "prepared_packages", None)
    if not isinstance(policy, PreparedPackages):
        return []
    return [(Path(root), item) for root, item in policy.roots if item.get("domain") == DOMAIN_WEBUI]


def _builtin_webui_entry(manager: ExtensionManager, package_id: str) -> MarketEntry | None:
    """The built-in WebUI package `package_id`, when it is one of this start's packages."""
    root = next((root for root, item in _builtin_webui_roots(manager) if item.get("package_id") == package_id), None)
    entry = entry_from_root(root) if root is not None else None
    if entry is None or entry.package_id != package_id or entry.is_bundle:
        return None
    return entry


def _apply_builtin_webui_switch(card: dict[str, Any]) -> None:
    """A built-in WebUI package follows the switch the user set on the extension page."""
    enabled = builtin_webui_enabled(str(card.get("packageId") or card.get("id") or ""))
    card.update(active=enabled, enabled=enabled, canToggle=True, overallStatus="enabled" if enabled else "disabled")


async def _set_builtin_webui_enabled(manager: ExtensionManager, package_id: str, enabled: bool) -> dict[str, Any]:
    """Switch a built-in WebUI package and publish the selection that follows from it."""
    store = ExtensionInstallState.for_install_dir(resolve_install_dir())
    await asyncio.to_thread(save_builtin_webui_enabled, package_id, enabled)
    await containers.republish_builtin_webui(store, package_id)
    return {"reports": [_success_report(package_id, "enable" if enabled else "disable")]}


def _installed_system_packages(
    manager: ExtensionManager, state: QueryResult, install_dir: Path,
) -> list[dict[str, Any]]:
    """Use the same installed and built-in cards for listing and batch actions."""
    packages = list_mine(resolve_examples_dir(), state, install_dir=install_dir)
    existing_ids = {card.get("packageId") or card.get("id") for card in packages}
    # manager.query() excludes reserved packages, including agent-memory.
    builtin_packages = list_builtin_packages(
        manager.prepared_packages.roots, manager.active_packages(), install_dir=install_dir,
    )
    builtin_webui_ids = {str(item.get("package_id")) for _, item in _builtin_webui_roots(manager)}
    for card in builtin_packages:
        identity = card.get("packageId") or card.get("id")
        if identity in builtin_webui_ids:
            _apply_builtin_webui_switch(card)
        if identity not in existing_ids:
            packages.append(card)
    for card in packages:
        if (card.get("packageId") or card.get("id")) == BUNDLED_MEMORY_ID:
            _apply_memory_switch(card)
    return packages


def _in_use_message(error: Exception, locale: str) -> str | None:
    """Name the live consumer so the user can release it before removal."""
    if not isinstance(error, ExtensionFailure) or error.status.name != "EXTENSION_PACKAGE_IN_USE":
        return None
    dependent = error.params.get("dependent_name") or error.params.get("dependents")
    if not dependent:
        return None
    if locale == "en":
        name = error.params.get("dependent_name_en") or dependent
        return f"Disable {name} first. It is using this plugin."
    return f"请先关闭「{dependent}」，它正在使用此插件。"


async def _dispatch_failure(
    request: AgentRequest,
    manager: ExtensionManager,
    method: str,
    parsed: _Request,
    exc: Exception,
) -> AgentResponse:
    """Keep actionable errors while hiding internal conflict details from the client."""
    if isinstance(exc, BuiltinPackageError):
        return _error_response(
            request, collision_message(exc.package_id, parsed.locale), code="INVALID_PARAMS",
            extra={"detail_key": exc.detail_key, "detail_params": exc.detail_params},
        )
    disabling = method == ReqMethod.EXTENSIONS_V2_SET_ENABLED.value and parsed.enable is False
    if disabling or method == ReqMethod.EXTENSIONS_V2_UNINSTALL.value:
        message = _in_use_message(exc, parsed.locale)
        if message:
            if parsed.issue_id:
                return _error_response(request, message, code=None)
            # A rejected management operation still returns the selected copy's
            # state. No write was attempted, so its outcome is already known.
            return await _failed_request(request, manager, parsed.package_id, message, code=None, rejected=True)
    if parsed.conflicts_only or parsed.issue_id:
        logger.warning("[ExtensionsV2] conflict request failed: %s", method, exc_info=True)
        message = conflict_failure_message(parsed.locale, query=parsed.conflicts_only)
        return _error_response(request, message, code=None)
    if isinstance(exc, PackageNotFound):
        return _error_response(request, f"package {exc} not found", code=_PACKAGE_NOT_FOUND)
    if isinstance(exc, HubNotFoundError):
        return _error_response(request, str(exc), code=_PACKAGE_NOT_FOUND)
    if isinstance(exc, _InstallIdentityMismatch):
        message = (
            f"The package ID or version does not match the selection for “{exc}”. Nothing was installed."
            if parsed.locale == "en" else f"插件“{exc}”的安装包与所选 ID 或版本不一致，本次未安装任何插件。"
        )
        return _error_response(
            request, message, code="EXTENSION_MANIFEST_INVALID",
            extra={
                "detail_key": "connectorMarket.systemPlugin.installIdentityMismatch",
                "detail_params": {"id": str(exc)},
            },
        )
    if isinstance(exc, ValueError):
        return _error_response(request, str(exc), code="INVALID_PARAMS")
    if isinstance(exc, ExtensionFailure):
        return await _failed_request(request, manager, parsed.package_id, exc.message, code=exc.status.name)
    logger.exception("[ExtensionsV2] management request failed: %s", method)
    return await _failed_request(request, manager, parsed.package_id, "V2 package management failed")


async def _dispatch(
    manager: ExtensionManager,
    method: str,
    parsed: _Request,
    *,
    require_all_members: bool = False,
) -> dict[str, Any]:
    if parsed.package_id == BUNDLED_MEMORY_ID:
        if method == ReqMethod.EXTENSIONS_V2_SET_ENABLED.value:
            if parsed.version:
                raise ValueError("version is only supported for bundle packages")
            from jiuwenswarm.server.runtime.memory_service import bundled_memory_service

            enabled = parsed.enable is True
            if enabled and active_builtin_record(_bundled_memory_entry(manager), manager.active_packages()) is None:
                raise PackageNotFound(BUNDLED_MEMORY_ID)
            await bundled_memory_service.set_enabled(enabled)
            return {"reports": [_success_report(BUNDLED_MEMORY_ID, "enable" if enabled else "disable")]}
        if method == ReqMethod.EXTENSIONS_V2_SHOW.value:
            entry = _bundled_memory_entry(manager)
            detail = project_detail(
                entry, await manager.query(), install_dir=resolve_install_dir(),
                builtin_roots=manager.prepared_packages.roots, active_records=manager.active_packages(),
            )
            _apply_memory_switch(detail)
            return {"package": detail}
        if method in (ReqMethod.EXTENSIONS_V2_UNINSTALL.value, ReqMethod.EXTENSIONS_V2_RELOAD.value,
                      ReqMethod.EXTENSIONS_V2_INSTALL.value):
            raise PackageNotFound(parsed.package_id)
    if (
        method in (ReqMethod.EXTENSIONS_V2_SHOW.value, ReqMethod.EXTENSIONS_V2_SET_ENABLED.value)
        and not parsed.package_ids and not parsed.conflicts_only and not parsed.issue_id
        and _builtin_webui_entry(manager, parsed.package_id) is not None
    ):
        # A built-in WebUI package has no record of its own: its switch is an application setting.
        if method == ReqMethod.EXTENSIONS_V2_SET_ENABLED.value:
            if parsed.version:
                raise ValueError("version is only supported for bundle packages")
            return await _set_builtin_webui_enabled(manager, parsed.package_id, parsed.enable is True)
        detail = project_detail(
            _builtin_webui_entry(manager, parsed.package_id), await manager.query(), install_dir=resolve_install_dir(),
            builtin_roots=manager.prepared_packages.roots, active_records=manager.active_packages(),
        )
        _apply_builtin_webui_switch(detail)
        return {"package": detail}
    if parsed.conflicts_only:
        if parsed.grouped:
            return {"conflicts": await manager.grouped_conflicts(parsed.locale)}
        return {
            "conflicts": await manager.conflict_snapshot(parsed.locale),
            "cancelled_operations": manager.cancelled_conflict_operations(),
        }
    policy = getattr(manager, "prepared_packages", None)
    if isinstance(policy, PreparedPackages) and policy.reserved:
        blocked = masked_packages(policy.state.read())
        if method == ReqMethod.EXTENSIONS_V2_INSTALL.value:
            check_ids(parsed.package_ids, policy.reserved)
        if parsed.package_id in blocked:
            if method == ReqMethod.EXTENSIONS_V2_UNINSTALL.value:
                await asyncio.to_thread(_uninstall_masked, policy, parsed.package_id, parsed.version)
                return {"reports": [_success_report(parsed.package_id, "uninstall")]}
            if method in (ReqMethod.EXTENSIONS_V2_SET_ENABLED.value, ReqMethod.EXTENSIONS_V2_RELOAD.value):
                raise BuiltinPackageError(blocked[parsed.package_id])
        elif parsed.package_id in policy.reserved and method != ReqMethod.EXTENSIONS_V2_QUERY.value:
            raise PackageNotFound(parsed.package_id)
    if parsed.issue_id:
        if parsed.grouped:
            return await manager.resolve_cycle(parsed.issue_id, parsed.uninstall_ids, parsed.locale)
        return await manager.resolve_conflict(
            parsed.issue_id, parsed.package_id, parsed.locale, action=parsed.conflict_action,
        )
    if method in (ReqMethod.EXTENSIONS_V2_INSTALL.value, ReqMethod.EXTENSIONS_V2_IMPORT.value):
        if not parsed.inspect:
            manager.require_install_ready()
        # A manual delete leaves ledger rows and loaded instances behind; clear
        # them so the same id can be installed again without a restart.
        await _reconcile_missing_copies(manager)
    if method == ReqMethod.EXTENSIONS_V2_CATALOG.value:
        state = await manager.query()
        install_dir = resolve_install_dir()
        packages = (
            list_catalog(resolve_examples_dir(), state, install_dir=install_dir)
            if parsed.scope == "catalog"
            else _installed_system_packages(manager, state, install_dir)
        )
        cache = None
        degraded = False
        if parsed.scope == "catalog":
            local_ids = {str(item.get("id")) for item in packages}
            hub_packages, cache, degraded = await list_hub_system_plugins(
                state, install_dir, refresh=parsed.refresh
            )
            metrics: dict[str, dict[str, Any]] = {}
            for hub_card in hub_packages:
                for key in (
                    hub_card.get("id"),
                    hub_card.get("assetId"),
                    hub_card.get("packageId"),
                    hub_card.get("packageName"),
                ):
                    if isinstance(key, str) and key:
                        metrics[key] = hub_card
            for card in packages:
                source = (
                    metrics.get(str(card.get("id") or ""))
                    or metrics.get(str(card.get("assetId") or ""))
                    or metrics.get(str(card.get("packageId") or ""))
                )
                if source is not None:
                    for field in HUB_METRIC_FIELDS:
                        if field in source:
                            card[field] = source[field]
            packages.extend(
                item
                for item in hub_packages
                if item["id"] not in local_ids and item.get("packageName") not in local_ids
            )
        if isinstance(policy, PreparedPackages) and policy.reserved:
            visible = []
            for card in packages:
                identity = card.get("packageId") or card.get("packageName") or card.get("id")
                if identity not in policy.reserved or card.get("installed"):
                    visible.append(card)
            packages = visible
        return _finalize_system_catalog(packages, parsed, cache=cache, degraded=degraded)
    if method == ReqMethod.EXTENSIONS_V2_SHOW.value:
        state = await manager.query()
        install_dir = resolve_install_dir()
        store = ExtensionInstallState.for_install_dir(install_dir)
        bundle_record = (
            store.get_bundle(parsed.package_id, parsed.version)
            if parsed.version
            else store.active_bundle(parsed.package_id)
        ) or store.get_bundle(parsed.package_id)
        try:
            entry = find_entry(
                parsed.package_id,
                resolve_examples_dir(),
                state,
                install_dir=install_dir,
                accepted_roots=manager.accepted_roots(parsed.package_id),
                version=parsed.version,
            )
        except PackageNotFound:
            if bundle_record is not None:
                hub = await get_hub_system_plugin(
                    bundle_record.asset_id or bundle_record.bundle_id, parsed.version,
                )
            else:
                record = store.get(parsed.package_id) or store.by_asset(parsed.package_id)
                hub_key = record.asset_id if record is not None and record.asset_id else parsed.package_id
                hub = await get_hub_system_plugin(hub_key, parsed.version)
            entry = _installed_entry_by_name(
                hub.package_name or hub.asset_id, parsed, store, state, install_dir, manager,
            )
            if entry is None:
                return {"package": hub_detail(hub, state, store, install_dir=install_dir)}
            if bundle_record is None and entry.is_bundle:
                bundle_record = store.active_bundle(entry.package_id) or store.get_bundle(entry.package_id)
        detail = project_detail(
            entry,
            state,
            install_dir=install_dir,
            builtin_roots=manager.prepared_packages.roots,
            active_records=manager.active_packages(),
        )
        if entry.is_bundle:
            if bundle_record is not None and bundle_record.asset_id:
                try:
                    hub = await get_hub_system_plugin(bundle_record.asset_id, "")
                    hub_projected = hub_detail(hub, state, store, install_dir=install_dir)
                    detail["versions"] = merge_versions(
                        detail.get("versions") or [], hub_projected.get("versions") or [],
                    )
                    detail["preview"] = detail.get("preview") or hub_projected.get("preview")
                except Exception:  # noqa: BLE001 - installed details must survive Hub outages
                    logger.warning(
                        "[ExtensionsV2] Hub detail unavailable for %s",
                        bundle_record.asset_id,
                        exc_info=True,
                    )
            return {"package": detail}
        record = store.get(entry.package_id, detail.get("installedVersion", "")) or store.get(entry.package_id)
        if record is None or record.origin != "hub" or not record.asset_id:
            return {"package": detail}
        if parsed.version and parsed.version != detail.get("installedVersion"):
            hub = await get_hub_system_plugin(record.asset_id, parsed.version)
            return {"package": hub_detail(hub, state, store, install_dir=install_dir)}
        try:
            hub = await get_hub_system_plugin(record.asset_id, "")
            hub_projected = hub_detail(hub, state, store, install_dir=install_dir)
            detail["versions"] = merge_versions(
                detail.get("versions") or [], hub_projected.get("versions") or [],
            )
            detail["preview"] = detail.get("preview") or hub_projected.get("preview")
        except Exception:  # noqa: BLE001 - installed details must survive Hub outages
            logger.warning("[ExtensionsV2] Hub detail unavailable for %s", record.asset_id, exc_info=True)
        return {"package": detail}
    if method in (ReqMethod.EXTENSIONS_V2_FILE_LIST.value, ReqMethod.EXTENSIONS_V2_FILE_READ.value):
        state = await manager.query()
        install_dir = resolve_install_dir()
        store = ExtensionInstallState.for_install_dir(install_dir)
        bundle_record = _bundle_by_asset(store, parsed.package_id)
        record = store.get(parsed.package_id) or (
            None if bundle_record is not None else store.by_asset(parsed.package_id)
        )
        package_id = (
            bundle_record.bundle_id
            if bundle_record is not None
            else record.package_id if record is not None else parsed.package_id
        )
        installed = installed_version(build_state_index(state, store), package_id) or (
            record.version if record is not None else ""
        )
        record = store.get(package_id, installed) or record
        if record is not None and record.origin == "hub":
            if parsed.version and parsed.version != installed:
                return await _hub_file_payload(
                    record.asset_id or package_id, method, parsed.path, parsed.version
                )
        try:
            entry = find_entry(
                package_id,
                resolve_examples_dir(),
                state,
                install_dir=install_dir,
                accepted_roots=manager.accepted_roots(package_id),
                version=parsed.version,
            )
        except PackageNotFound:
            return await _hub_file_payload(
                record.asset_id if record is not None and record.asset_id else package_id,
                method,
                parsed.path,
                parsed.version,
            )
        if method == ReqMethod.EXTENSIONS_V2_FILE_LIST.value:
            return {"tree": list_package_files(entry.root)}
        return read_package_file(entry.root, parsed.path)
    if method == ReqMethod.EXTENSIONS_V2_IMPORT.value and parsed.inspect:
        return await asyncio.to_thread(
            _inspect_import_package, parsed.paths[0], policy if isinstance(policy, PreparedPackages) else None,
        )
    if method in (ReqMethod.EXTENSIONS_V2_INSTALL.value, ReqMethod.EXTENSIONS_V2_IMPORT.value):
        install_dir = resolve_install_dir()
        store = ExtensionInstallState.for_install_dir(install_dir)
        outcomes: list[containers.ContainerOutcome] = []
        if parsed.paths:
            outcomes.extend(
                await containers.install_sources(
                    manager,
                    store,
                    parsed.paths,
                    origin="user",
                    version=parsed.version,
                    timeout=_dependency_timeout(),
                    preempt=False,
                    require_all_members=require_all_members,
                    reject_installed=True,
                )
            )
        if parsed.package_ids:
            outcomes.extend(
                await _install_package_containers(
                    manager, store, parsed, install_dir, require_all_members=require_all_members,
                )
            )
        for outcome in outcomes:
            failure = containers.disabled_install_report(outcome, parsed.locale)
            if failure is not None:
                outcome.reports.append(failure)
        reports = [report for outcome in outcomes for report in outcome.reports]
        installed = _installed_packages(manager, reports)
        for outcome in outcomes:
            if outcome.kind != "package" or not any(report.status == "SUCCESS" for report in outcome.reports):
                continue
            record = store.get(outcome.container_id, outcome.version)
            if record is not None and record.domain == DOMAIN_WEBUI:
                installed.append({
                    "package_id": record.package_id,
                    "domain": record.domain,
                    "version": record.version,
                    "install_path": record.install_path,
                })
        payload: dict[str, Any] = {"reports": reports, "installed_packages": installed}
        if any(outcome.conflict_pending for outcome in outcomes):
            payload["pending_conflict"] = True
            payload["pending_package_ids"] = [
                outcome.container_id for outcome in outcomes if outcome.conflict_pending
            ]
            payload["pending_packages"] = [
                {"package_id": outcome.container_id, "version": outcome.version,
                 "operation_id": outcome.conflict_operation_id}
                for outcome in outcomes if outcome.conflict_pending
            ]
        if len(outcomes) == 1:
            payload["bundle"] = outcomes[0].projection()
        elif outcomes:
            payload["bundles"] = [outcome.projection() for outcome in outcomes]
        return payload
    if method == ReqMethod.EXTENSIONS_V2_UNINSTALL.value:
        if parsed.package_ids:
            return await _batch_uninstall(
                manager, parsed, require_all_members=require_all_members,
            )
        store = ExtensionInstallState.for_install_dir(resolve_install_dir())
        if parsed.version:
            bundle = store.get_bundle(parsed.package_id, parsed.version)
            if bundle is not None:
                return await containers.uninstall_container(manager, store, bundle)
            if store.get_bundle(parsed.package_id) is not None:
                raise PackageNotFound(parsed.package_id)
        else:
            bundles = [
                record for record in store.bundles()
                if record.bundle_id == parsed.package_id
            ]
            if bundles:
                reports: list[Any] = []
                for record in sorted(bundles, key=lambda item: item.active):
                    result = await containers.uninstall_container(manager, store, record)
                    reports.extend(result.get("reports") or ())
                    if result.get("bundle") is not None:
                        return {"reports": reports, "bundle": result["bundle"]}
                return {"reports": reports, "bundle": None}
        record = store.get(parsed.package_id, parsed.version)
        if record is not None and record.domain == DOMAIN_WEBUI:
            return await containers.apply_webui_action(
                manager, store, parsed.package_id, "uninstall", parsed.version,
            )
        if record is not None and record.domain == DOMAIN_GATEWAY:
            # The Gateway owns its runtime; mark the copy for the Gateway to
            # unload and delete through its own in-flight-safe uninstall path.
            store.mark(
                parsed.package_id, version=parsed.version, active=False, enabled=False,
                status="uninstalling",
            )
            await containers.reconcile_standalone_removal(manager, store, parsed.package_id, record.version)
            return {"reports": [_success_report(parsed.package_id, "uninstall")]}
        report = await (
            manager.uninstall(parsed.package_id, parsed.version)
            if parsed.version
            else manager.uninstall(parsed.package_id)
        )
        if report.status == "SUCCESS":
            store.remove(parsed.package_id, parsed.version)
            await containers.reconcile_standalone_removal(
                manager, store, parsed.package_id, record.version if record else "",
            )
        elif record is not None and record.domain != DOMAIN_GATEWAY:
            report = _reconcile_failed_uninstall(
                store, record, report, parsed.package_id, resolve_install_dir(),
                still_active=_package_is_active(manager, parsed.package_id),
            )
        return {"reports": [report]}
    if method == ReqMethod.EXTENSIONS_V2_RELOAD.value:
        store = ExtensionInstallState.for_install_dir(resolve_install_dir())
        bundle = _selected_bundle(store, parsed)
        if bundle is not None:
            return await containers.apply_container_action(manager, store, bundle, "reload")
        if parsed.version and store.get_bundle(parsed.package_id) is not None:
            raise PackageNotFound(parsed.package_id)
        if parsed.version:
            raise ValueError("version is only supported for bundle packages")
        record = store.get(parsed.package_id)
        if record is not None and record.domain == DOMAIN_WEBUI:
            return await containers.apply_webui_action(
                manager, store, parsed.package_id, "reload", "",
            )
        if record is not None and record.domain == DOMAIN_GATEWAY:
            _ensure_gateway_host_requirement(record)
            store.mark(parsed.package_id, status="pending")
            return {"reports": [_success_report(parsed.package_id, "reload")]}
        report = await manager.reload(parsed.package_id)
        if report.status == "SUCCESS":
            version = _active_version(manager, parsed.package_id)
            if version:
                store.mark(parsed.package_id, version=version, active=True, enabled=True)
        return {"reports": [report]}
    if method == ReqMethod.EXTENSIONS_V2_SET_ENABLED.value:
        if parsed.package_ids:
            return await _batch_set_enabled(
                manager, parsed, require_all_members=require_all_members,
            )
        store = ExtensionInstallState.for_install_dir(resolve_install_dir())
        bundle = _selected_bundle(store, parsed)
        if bundle is not None:
            result = await containers.apply_container_action(
                manager, store, bundle, "set_enabled", enable=parsed.enable is True,
                require_all_members=require_all_members,
            )
            if parsed.enable and not result["reports"] and result.get("bundle", {}).get("overallStatus") == "disabled":
                result["reports"] = [containers.disabled_bundle_report(bundle.bundle_id, "enable", parsed.locale)]
            return result
        if parsed.version and store.get_bundle(parsed.package_id) is not None:
            raise PackageNotFound(parsed.package_id)
        if parsed.version:
            raise ValueError("version is only supported for bundle packages")
        record = store.get(parsed.package_id)
        if record is not None and record.domain == DOMAIN_WEBUI:
            record = containers.webui_switch_target(store, parsed.package_id)
        if parsed.enable is True:
            if await manager.preflight_standalone(parsed.package_id, record):
                return {"reports": [], "pending_conflict": True}
        if record is not None and record.domain == DOMAIN_WEBUI:
            return await containers.apply_webui_action(
                manager, store, parsed.package_id, "enable" if parsed.enable else "disable",
                record.version if parsed.enable else "",
            )
        if record is not None and record.domain == DOMAIN_GATEWAY:
            if parsed.enable is True:
                _ensure_gateway_host_requirement(record)
                store.switch_active_instance(
                    ActiveInstance(
                        package_id=parsed.package_id,
                        version=record.version,
                        kind="standalone",
                    )
                )
            else:
                # Gateway releases its handlers after the ledger changes. Check
                # the shared report first so a refused stop cannot hide a live copy.
                if record.active:
                    await manager.registry.context.install_report.check_disable(parsed.package_id, record.version)
                store.disable_instance(
                    parsed.package_id, kind="standalone", version=record.version,
                )
            store.mark(
                parsed.package_id,
                version=record.version,
                enabled=parsed.enable is True,
                status="pending" if parsed.enable is True else "disabled",
            )
            if parsed.enable is not True:
                await containers.promote_same_version_standby(
                    manager, store, parsed.package_id, record.version,
                )
            return {"reports": [_success_report(parsed.package_id, "enable" if parsed.enable else "disable")]}
        active_version = _active_version(manager, parsed.package_id)
        claim = store.active_instance(parsed.package_id)
        if parsed.enable is True and claim is not None and claim.kind != "standalone":
            # A bundle member currently owns the id; an explicit enable of the
            # standalone takes it over instead of leaving the runtime and the
            # claim disagreeing about which copy runs.
            if record is None:
                raise PackageNotFound(parsed.package_id)
            released = await manager.disable_version(parsed.package_id, claim.version)
            if released.status != "SUCCESS":
                return {"reports": [released]}
            manager.unregister_managed_root(parsed.package_id, claim.version)
        report = await manager.set_enabled(
            parsed.package_id, parsed.enable is True, version=record.version if record else "",
        )
        if report.status == "SUCCESS":
            # Core has already written the selected managed copy. A stale
            # ledger path must never cause a second write to another version.
            if parsed.enable is True:
                version = _active_version(manager, parsed.package_id)
                if version:
                    store.mark(
                        parsed.package_id, version=version, active=True, enabled=True,
                        status="active",
                    )
                    store.switch_active_instance(
                        ActiveInstance(
                            package_id=parsed.package_id,
                            version=version,
                            kind="standalone",
                        )
                    )
            else:
                store.mark(parsed.package_id, active=False, enabled=False, status="disabled")
                if active_version:
                    store.disable_instance(
                        parsed.package_id, kind="standalone", version=active_version,
                    )
                if active_version or record is not None:
                    await containers.promote_same_version_standby(
                        manager, store, parsed.package_id, active_version or record.version,
                    )
        return {"reports": [report]}
    store = ExtensionInstallState.for_install_dir(resolve_install_dir())
    requested = store.get(parsed.package_id) if parsed.package_id else None
    core = await _query_managed_packages(manager, parsed.package_id, requested)
    state = await asyncio.to_thread(
        _encode_query_state, _agentserver_query_result(core), store, parsed.package_id, parsed.locale,
    )
    return {"state": state}


async def _query_managed_packages(
    manager: ExtensionManager, package_id: str, requested: ExtensionInstallRecord | None,
) -> QueryResult:
    """Keep a loose copy in another domain from changing a read-only query."""
    if requested is not None and requested.domain == DOMAIN_WEBUI:
        return QueryResult()
    try:
        return await manager.query(package_id or None)
    except ExtensionFailure as exc:
        if not package_id or exc.status.name != "EXTENSION_DOMAIN_MISMATCH":
            raise
        if requested is not None and requested.domain != DOMAIN_AGENT_SERVER:
            raise
        # Core checks the domain of every matching directory before the host
        # can filter out copies added after startup. Project the same accepted
        # snapshot as the unfiltered query, retaining real owner mismatches.
        state = await manager.query()
        packages = tuple(item for item in state.packages if item.package_id == package_id)
        if any(item.domain != DOMAIN_AGENT_SERVER for item in packages):
            raise
        roots = await asyncio.to_thread(manager.accepted_roots, package_id)
        return QueryResult(
            active=tuple(item for item in state.active if item.package_id == package_id),
            installed=tuple(root for root in state.installed if root in roots),
            packages=packages,
            inflight={key: value for key, value in state.inflight.items() if key == package_id},
            published={key: value for key, value in state.published.items() if key == package_id},
        )


def _uninstall_masked(policy: PreparedPackages, package_id: str, version: str) -> None:
    """Remove only the hidden ordinary copy, leaving the live built-in resources alone."""
    store = ExtensionInstallState.for_install_dir(policy.directory)
    manager = PackageManager(policy.directory)
    copies = [
        (item.version, False) for item in store.packages()
        if item.package_id == package_id and (not version or item.version == version)
    ]
    copies.extend(
        (item.version, True) for item in store.bundles()
        if item.bundle_id == package_id and (not version or item.version == version)
    )
    if not copies:
        raise PackageNotFound(package_id)
    package_dir = policy.directory / package_id
    for selected, bundle in copies:
        root = manager.require_managed_root(package_dir / selected)
        manifest = load_manifest(root)
        if (manifest.package_id, manifest.version, manifest.is_bundle) != (package_id, selected, bundle):
            raise PackageNotFound(package_id)
        shutil.rmtree(root)
        if bundle:
            store.remove_bundle(package_id, selected)
        else:
            store.remove(package_id, selected)
    containers.remove_empty_package_dir(package_dir)


def _encode_query_state(
    state: QueryResult, store: ExtensionInstallState, package_id: str, locale: str = "zh",
) -> dict[str, Any]:
    """Encode the AgentServer report merged with the installed WebUI packages.

    Core keeps ``requires`` as a mapping. A WebUI copy whose manifest cannot be
    read is reported as ``requires: null`` in the response, while ``{}`` means
    the selected copy declares no dependency.
    """
    store = containers.webui_snapshot(store)
    data = store.shared.read()
    blocked = masked_packages(data)
    records = []
    for record in store.packages():
        if package_id and record.package_id != package_id:
            continue
        if record.package_id in blocked or containers.matches_webui_copy(record, None):
            records.append(record)
    selected_ids = dict.fromkeys(record.package_id for record in records)
    versions = {}
    if records and data.get("schema_version") == STATE_VERSION:
        versions = selected_webui_versions(resolve_install_dir(), data)
    packages = list(state.packages)
    unreadable: set[str] = set()
    for selected_id in selected_ids:
        record = store.get(selected_id, versions.get(selected_id, ""))
        if record is None:
            continue
        if selected_id in blocked:
            packages.append(PackageInstallState(
                package_id=selected_id, domain=record.domain, process_id=None, active_version=None, requires={},
                status="failed", reason={"message": collision_message(blocked[selected_id], locale)}, pending=None,
            ))
            continue
        if record.domain != DOMAIN_WEBUI:
            continue
        reason = {"message": record.error} if record.error else None
        try:
            manifest = load_manifest(Path(record.install_path), require_domain=True)
            requires = {dep.package_id: dep.version for dep in manifest.requires_packages}
        except ExtensionFailure as exc:
            # Keep other packages queryable when this installed copy is missing or corrupt.
            requires = {}
            unreadable.add(selected_id)
            reason = {"message": f"{record.error}. {exc.message}" if record.error else exc.message}
        active = containers.is_active_record(record)
        packages.append(PackageInstallState(
            package_id=record.package_id, domain=DOMAIN_WEBUI, process_id=None,
            active_version=record.version if active else None, requires=requires,
            status="success" if active else record.status, reason=reason,
            pending={"version": record.version} if record.status == "pending" else None,
        ))
    # Derived fields must see the merged set, so encode once before replacing any value.
    encoded = _encode(replace(
        state,
        installed=tuple(dict.fromkeys((*state.installed, *(Path(record.install_path) for record in records)))),
        packages=tuple(packages),
    ))
    for item in encoded["packages"]:
        # An AgentServer row may share the package id and still report its own manifest.
        if item["domain"] == DOMAIN_WEBUI and item["package_id"] in unreadable:
            item["requires"] = None
    return encoded


@dataclass(frozen=True)
class _ResolvedContainerSource:
    source: Path
    origin: str
    asset_id: str
    #: Hub content update time; 0 for local/preset sources.
    update_time: int = 0
    package_id: str = ""
    version: str = ""


def _stamp_market_update_time(
    store: ExtensionInstallState,
    resolved: _ResolvedContainerSource,
) -> None:
    """Persist the Hub content timestamp on the freshly installed record."""
    if resolved.update_time <= 0 or not resolved.package_id:
        return
    version = resolved.version
    record = store.get(resolved.package_id, version) if version else store.get(resolved.package_id)
    if record is not None:
        store.upsert(replace(record, update_time=resolved.update_time))
        return
    bundle = (
        store.get_bundle(resolved.package_id, version)
        if version
        else store.active_bundle(resolved.package_id)
    )
    if bundle is not None:
        store.upsert_bundle(replace(bundle, update_time=resolved.update_time))


async def _install_package_containers(
    manager: ExtensionManager,
    store: ExtensionInstallState,
    parsed: _Request,
    install_dir: Path,
    *,
    require_all_members: bool = False,
) -> list[containers.ContainerOutcome]:
    """Resolve ``package_ids`` to sources, then install them as containers."""

    examples_dir = resolve_examples_dir()
    resources = ExitStack()
    reenabled: dict[Path, list[Path]] = {}
    try:
        resolved = [
            await _resolve_container_source(
                requested_id, parsed.version, install_dir, examples_dir, store, resources,
            )
            for requested_id in parsed.package_ids
        ]
        # Selecting an installed version is an explicit enable request. Restore
        # its old flag if preflight stages the request or activation fails.
        migrated = store.shared.read().get("schema_version") == STATE_VERSION
        for item in (() if migrated else resolved):
            source = item.source
            if source.is_dir() and source.resolve().is_relative_to(install_dir.resolve()):
                document = containers.read_bundle_json(source)
                if document is None:
                    continue
                roots = [source]
                if containers.is_bundle_document(document):
                    spec = containers.read_bundle_spec(source, validate_dependencies=False, conflict_detection=True)
                    roots = [member.root for member in spec.members]
                for root in roots:
                    manifest = containers.load_manifest(root, require_domain=True)
                    if manifest.domain != DOMAIN_WEBUI and not manifest.enable:
                        reenabled.setdefault(source, []).append(root)
                        containers.set_manifest_enable(root, True)
        sources = [item.source for item in resolved]
        pending = await containers.preflight_conflicts(
            manager, sources, origin="user", asset_id="",
            version=parsed.version, preempt=False, reject_installed=False, discard_on_failure=True,
            origins=[(item.origin, item.asset_id) for item in resolved],
        )
        if pending is not None:
            return pending
        order: Sequence[int] = range(len(resolved))
        if len(resolved) > 1:
            order = await asyncio.to_thread(containers.batch_install_order, install_dir, store, sources)
        # Paths can be shared by aliases, and installed IDs can span multiple versions.
        results: list[list[containers.ContainerOutcome]] = [[] for _ in resolved]
        for index in order:
            item = resolved[index]
            results[index] = await containers.install_sources(
                manager,
                store,
                [item.source],
                origin=item.origin,
                asset_id=item.asset_id,
                version=parsed.version,
                timeout=_dependency_timeout(),
                require_all_members=require_all_members,
                resume=True,
            )
            _stamp_market_update_time(store, item)
            if results[index][-1].overall_status not in {"failed", "disabled"}:
                reenabled.pop(item.source, None)
        return [outcome for group in results for outcome in group]
    finally:
        try:
            for roots in reenabled.values():
                for root in roots:
                    containers.set_manifest_enable(root, False)
        finally:
            await run_file_operation(resources.close)


def _verify_install_source(item: _ResolvedContainerSource, resources: ExitStack) -> _ResolvedContainerSource:
    """Keep the verified container open so preflight and install use the same extracted bytes."""
    opened = resources.enter_context(stage_package(item.source))
    if (opened.manifest.package_id, opened.manifest.version) != (item.package_id, item.version):
        raise _InstallIdentityMismatch(item.package_id)
    return replace(item, source=opened.root)


async def _resolve_container_source(
    requested_id: str,
    version: str,
    install_dir: Path,
    examples_dir: Path,
    store: ExtensionInstallState,
    resources: ExitStack,
) -> _ResolvedContainerSource:
    """Check downloads and installed copies before the batch can change any enable flags."""
    item = await _locate_container_source(requested_id, version, install_dir, examples_dir, store, resources)
    if item.origin == "hub" or item.source.is_relative_to(install_dir):
        return await run_file_operation(partial(_verify_install_source, item, resources))
    return item


async def _locate_container_source(
    requested_id: str,
    version: str,
    install_dir: Path,
    examples_dir: Path,
    store: ExtensionInstallState,
    resources: ExitStack,
) -> _ResolvedContainerSource:
    """Resolve one package id to a local directory, preset or Hub archive."""

    current = store.get(requested_id) or store.by_asset(requested_id)
    package_id = current.package_id if current is not None else requested_id
    bundle = (
        store.get_bundle(requested_id, version)
        if version
        else store.active_bundle(requested_id)
    )
    if bundle is not None:
        root = bundle_version_dir(install_dir, bundle.bundle_id, bundle.version)
        if root.is_dir():
            return _ResolvedContainerSource(
                root,
                bundle.origin,
                bundle.asset_id,
                update_time=int(getattr(bundle, "update_time", 0) or 0),
                package_id=bundle.bundle_id,
                version=bundle.version,
            )
    if version:
        stored = install_dir / package_id / version
        if stored.is_dir():
            # The content timestamp belongs to this version, not to the active one.
            version_record = store.get(package_id, version)
            owner = version_record or current
            return _ResolvedContainerSource(
                stored,
                owner.origin if owner is not None else "preset",
                owner.asset_id if owner is not None else "",
                update_time=int(getattr(version_record, "update_time", 0) or 0),
                package_id=package_id,
                version=version,
            )
    try:
        source = resolve_install_source(
            requested_id, examples_dir=examples_dir, install_dir=install_dir, version=version,
        )
        entry = entry_from_root(source)
        if version and (entry is None or entry.version != version):
            raise PackageNotFound(requested_id)
        in_examples = source.resolve().is_relative_to(examples_dir.resolve())
        origin = current.origin if current is not None else ("preset" if in_examples else "user")
        asset_id = current.asset_id if current is not None else ""
        resolved_version = version or (entry.version if entry is not None else "")
        stamp_record = (
            store.get(package_id, resolved_version) if resolved_version else current
        )
        return _ResolvedContainerSource(
            source,
            origin,
            asset_id,
            update_time=int(getattr(stamp_record or current, "update_time", 0) or 0),
            package_id=package_id,
            version=resolved_version,
        )
    except PackageNotFound:
        pass
    key = current.asset_id if current is not None and current.asset_id else requested_id
    detail = await get_hub_system_plugin(key, version)
    package_id = detail.package_name or requested_id
    target_version = detail.version
    if not valid_package_id(package_id) or not isinstance(target_version, str):
        raise _InstallIdentityMismatch(requested_id)
    try:
        parse_version(target_version)
    except ValueError as exc:
        raise _InstallIdentityMismatch(package_id) from exc
    if version and target_version != version:
        raise _InstallIdentityMismatch(package_id)
    stored = install_dir / package_id / target_version
    market_update_time = int(getattr(detail, "update_time", 0) or 0)
    source = stored
    if not stored.is_dir():
        temporary = resources.enter_context(tempfile.TemporaryDirectory(prefix="ojw_system_plugin_"))
        source = Path(temporary) / "package.zip"
        await download_system_plugin_archive(detail, source)
    return _ResolvedContainerSource(
        source,
        "hub",
        detail.asset_id,
        update_time=market_update_time,
        package_id=package_id,
        version=target_version,
    )


def _finalize_system_catalog(
    cards: Sequence[dict[str, Any]],
    parsed: _Request,
    *,
    cache: Any = None,
    degraded: bool = False,
) -> dict[str, Any]:
    """Apply the shared source/category/query/sort/paging pipeline."""

    sources = tuple(
        "builtin" if source in {"preset", "enterprise"} else source
        for source in normalize_sources(parsed.sources)
    )
    facets = build_category_facets(
        filter_cards(cards, sources=sources, query=parsed.query, installed=parsed.installed)
    )
    filtered = filter_cards(
        cards,
        sources=sources,
        category=parsed.category,
        query=parsed.query,
        installed=parsed.installed,
    )
    ordered = sort_cards(filtered, parsed.sort_by, parsed.order)
    page = paginate(ordered, parsed.page, parsed.page_size)
    result = CatalogResult(
        page.items,
        total=len(ordered),
        degraded=degraded,
        cache=cache,
    )
    result.categories = facets
    result.page = page.page or 1
    result.page_size = page.page_size
    result.has_more = page.has_more
    remaining = _INLINE_AVATAR_PAGE_BYTES
    for index, card in enumerate(result):
        avatar = card.get("avatar")
        if not isinstance(avatar, str) or not avatar.startswith("data:image/svg+xml;base64,"):
            continue
        if len(avatar) > remaining:
            result[index] = {**card, "avatar": None}
        else:
            remaining -= len(avatar)
    payload: dict[str, Any] = {
        "packages": list(result),
        "items": list(result),
        "total": result.total,
        "page": result.page,
        "page_size": result.page_size,
        "has_more": result.has_more,
        "degraded": result.degraded,
        "truncated": result.truncated,
        "categories": result.categories,
    }
    if cache:
        payload["cache"] = cache
    return payload


async def _batch_uninstall(
    manager: ExtensionManager,
    parsed: _Request,
    *,
    require_all_members: bool,
) -> dict[str, Any]:
    """Uninstall each requested package, disabling an enabled one first."""

    cards = await _system_cards(manager)
    reports: list[Any] = []
    results: list[dict[str, Any]] = []
    for package_id in parsed.package_ids:
        card = cards.get(package_id)
        try:
            if card is None or package_id == BUNDLED_MEMORY_ID:
                raise PackageNotFound(package_id)
            if bool(card.get("enabled")):
                disable_payload = await _dispatch(
                    manager,
                    ReqMethod.EXTENSIONS_V2_SET_ENABLED.value,
                    _Request(package_id=package_id, enable=False),
                    require_all_members=require_all_members,
                )
                disable_reports = list(disable_payload.get("reports") or ())
                reports.extend(disable_reports)
                # A failed disable answers with FAILED reports instead of raising;
                # uninstalling on top of it would report the item as removed.
                disable_result = _batch_result(package_id, disable_reports)
                if not disable_result["ok"]:
                    results.append(disable_result)
                    continue
            payload = await _dispatch(
                manager,
                ReqMethod.EXTENSIONS_V2_UNINSTALL.value,
                _Request(package_id=package_id),
                require_all_members=require_all_members,
            )
            item_reports = list(payload.get("reports") or ())
            reports.extend(item_reports)
            results.append(_batch_result(package_id, item_reports))
        except Exception as exc:  # noqa: BLE001 - one item must not stop the batch
            results.append(_batch_failure(package_id, exc, parsed.locale))
    return {"reports": reports, "results": results}


async def _batch_set_enabled(
    manager: ExtensionManager,
    parsed: _Request,
    *,
    require_all_members: bool,
) -> dict[str, Any]:
    """Enable or disable each package, skipping items already in that state."""

    cards = await _system_cards(manager)
    reports: list[Any] = []
    results: list[dict[str, Any]] = []
    enable = parsed.enable is True
    for package_id in parsed.package_ids:
        card = cards.get(package_id)
        if card is None:
            results.append(_batch_failure(package_id, PackageNotFound(package_id), parsed.locale))
            continue
        current = bool(card.get("enabled"))
        if package_id == BUNDLED_MEMORY_ID and not enable and not current:
            # A failed package load hides the switch but must not prevent cleanup.
            current = await asyncio.to_thread(bundled_memory_enabled)
        if enable and card.get("overallStatus") == "failed":
            # A failed package keeps enabled=True in the ledger; it is not already enabled.
            current = False
        if current == enable:
            results.append({"package_id": package_id, "ok": True, "skipped": True})
            continue
        try:
            payload = await _dispatch(
                manager,
                ReqMethod.EXTENSIONS_V2_SET_ENABLED.value,
                _Request(package_id=package_id, enable=enable, locale=parsed.locale),
                require_all_members=require_all_members,
            )
            item_reports = list(payload.get("reports") or ())
            reports.extend(item_reports)
            if payload.get("pending_conflict"):
                results.append({"package_id": package_id, "ok": True, "skipped": True, "pending_conflict": True})
            else:
                results.append(_batch_result(package_id, item_reports))
        except Exception as exc:  # noqa: BLE001 - one item must not stop the batch
            results.append(_batch_failure(package_id, exc, parsed.locale))
    return {"reports": reports, "results": results}


async def _system_cards(manager: ExtensionManager) -> dict[str, dict[str, Any]]:
    cards = _installed_system_packages(manager, await manager.query(), resolve_install_dir())
    return {
        str(card.get("packageId") or card.get("id") or ""): card
        for card in cards
    }


def _batch_result(package_id: str, reports: Sequence[Any]) -> dict[str, Any]:
    for report in reports:
        if getattr(report, "status", None) == "SUCCESS":
            continue
        error = getattr(report, "error", None)
        return {
            "package_id": package_id,
            "ok": False,
            "code": getattr(error, "code", "") or "EXTENSION_MANAGEMENT_FAILED",
            "error": getattr(error, "message", "") or "operation failed",
        }
    return {"package_id": package_id, "ok": True}


def _batch_failure(package_id: str, error: Exception, locale: str) -> dict[str, Any]:
    if isinstance(error, (PackageNotFound, HubNotFoundError)):
        code = _PACKAGE_NOT_FOUND
    elif isinstance(error, ExtensionFailure):
        code = error.status.name
    elif isinstance(error, ValueError):
        code = "INVALID_PARAMS"
    else:
        logger.warning(
            "[ExtensionsV2] batch operation failed for %s", package_id, exc_info=error,
        )
        code = "EXTENSION_MANAGEMENT_FAILED"
    return {
        "package_id": package_id,
        "ok": False,
        "code": code,
        "error": _in_use_message(error, locale) or getattr(error, "message", str(error)),
    }


def _dependency_timeout() -> float:
    from jiuwenswarm.extensions_v2.config import resolve_install_report_settings

    return float(resolve_install_report_settings().dependency_timeout)


def _success_report(package_id: str, operation: str) -> ActivationReport:
    """A host-side acknowledgement for a package the other host will load."""

    return ActivationReport("", package_id, operation, "SUCCESS", None, None)


def _package_is_active(manager: ExtensionManager, package_id: str) -> bool:
    """Return whether the package still has a loaded runtime instance."""

    active_packages = getattr(manager, "active_packages", None)
    if callable(active_packages):
        try:
            return any(
                getattr(record, "package_id", None) == package_id
                for record in active_packages()
            )
        except Exception:  # noqa: BLE001 - fall back to the runtime record
            logger.warning("[ExtensionsV2] active package lookup failed", exc_info=True)
    runtime = getattr(getattr(manager, "registry", None), "runtime", None)
    get_active = getattr(runtime, "get_active", None)
    return bool(callable(get_active) and get_active(package_id) is not None)


def _reconcile_failed_uninstall(
    store: ExtensionInstallState,
    record: ExtensionInstallRecord,
    report: ActivationReport,
    package_id: str,
    install_dir: Path,
    *,
    still_active: bool,
) -> ActivationReport:
    """Keep the shared ledger in step with a failed uninstall of this host."""

    error = report.error
    if error is None:
        return report
    if (
        error.code == "EXTENSION_PACKAGE_NOT_INSTALLED"
        and not still_active
        and not record_copy_exists(record, install_dir)
    ):
        # The copy is gone and nothing runs: the ledger row is the only claim left.
        store.remove(record.package_id, record.version)
        return _success_report(package_id, "uninstall")
    if error.code == "EXTENSION_INSTALL_COPY_FAILED":
        # The runtime is unloaded but the copy remains; a retry finishes it.
        store.mark(
            record.package_id,
            version=record.version,
            active=False,
            enabled=False,
            status="failed",
            error=error.message,
        )
    return report


def _selected_bundle(
    store: ExtensionInstallState, parsed: _Request,
) -> ExtensionBundleRecord | None:
    """Return the bundle version a management request targets.

    The detail page acts on the version the user is looking at; a request
    without ``version`` keeps the previous active-or-newest behaviour used by
    the market cards.
    """

    if parsed.version:
        return store.get_bundle(parsed.package_id, parsed.version)
    return store.active_bundle(parsed.package_id) or store.get_bundle(parsed.package_id)


def _ensure_gateway_host_requirement(record: Any) -> None:
    """Check a stored Gateway copy's requires.host before handing it to the Gateway."""

    install_dir = resolve_install_dir()
    root = (
        Path(record.install_path)
        if record.install_path
        else Path(install_dir) / record.package_id / record.version
    )
    if root.is_dir():
        containers.ensure_stored_host_requirement(root, record.package_id)


def _active_version(manager: ExtensionManager, package_id: str) -> str:
    for record in manager.active_packages():
        if record.package_id == package_id:
            return str(record.version)
    return ""


async def _hub_file_payload(
    package_id: str, method: str, path: str, version: str = ""
) -> dict[str, Any]:
    """Serve file previews for Hub-only packages without downloading the archive."""
    try:
        if method == ReqMethod.EXTENSIONS_V2_FILE_LIST.value:
            return {"tree": await hub_file_tree(package_id, version=version)}
        return await hub_file_content(package_id, path, version=version)
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001 - a Hub outage must not break the detail page
        logger.warning("[ExtensionsV2] Hub file preview failed: %s", package_id, exc_info=True)
        if method == ReqMethod.EXTENSIONS_V2_FILE_LIST.value:
            return {"tree": []}
        raise ValueError("file preview is unavailable") from exc


async def _notify_installed_packages(
    reports: Sequence[ActivationReport],
    store: ExtensionInstallState | None = None,
) -> bool:
    """Refresh mounted WebUI slots for local activations and restored instances.

    The Gateway notifies after loading its own packages.
    A failed version switch restores the previously active version, so that
    package must replay ``ui.ready`` even though its Report says FAILED.
    """
    package_ids = {
        report.package_id for report in reports
        if report.status == "SUCCESS" and report.current_generation is not None
    }
    for report in reports:
        if report.status == "SUCCESS" or store is None:
            continue
        # Judge by the live instance, not by a versionless record lookup: a
        # failed switch leaves several versions behind and only the restored
        # one still has an owner.
        claim = store.active_instance(report.package_id)
        if claim is not None or store.active_bundle(report.package_id) is not None:
            package_ids.add(report.package_id)
    if not package_ids:
        return False
    from jiuwenswarm.extensions_v2.assembly import get_webui_runtime

    try:
        runtime = get_webui_runtime()
        return await runtime.notify_packages_changed(sorted(package_ids)) if runtime is not None else False
    except Exception:  # noqa: BLE001 - notification failure does not undo a successful install
        logger.warning("[ExtensionsV2] package change UI notification failed", exc_info=True)
        return False


def _installed_packages(
    manager: ExtensionManager,
    reports: Sequence[ActivationReport],
) -> list[dict[str, str | int]]:
    """Return actual roots for the generations this install activated."""

    succeeded = {
        (report.package_id, report.current_generation)
        for report in reports
        if report.status == "SUCCESS"
    }
    if not succeeded:
        return []
    return [
        {
            "package_id": record.package_id,
            "version": record.version,
            "install_path": str(record.root),
            "generation": record.generation,
        }
        for record in manager.active_packages()
        if (record.package_id, record.generation) in succeeded
    ]


def _inspect_import_package(
    path: Path, policy: PreparedPackages | None = None,
) -> dict[str, str | bool | None]:
    try:
        with PackageManager(path.parent).open_source(path) as opened:
            manifest = opened.manifest
            if policy is not None:
                check_ids((manifest.package_id,), policy.reserved)
            enabled = True if policy and policy.prepared else manifest.enable
            if manifest.is_bundle:
                # Bundle roots have no switch. Only members can start on import.
                try:
                    spec = read_bundle_spec(opened.root, validate_dependencies=False, conflict_detection=True)
                except ExtensionFailure:
                    # Keep routing malformed bundles to the system importer for its validation error.
                    return {"package_id": manifest.package_id, "enabled": False}
                if policy is not None:
                    check_ids(tuple(member.package_id for member in spec.members), policy.reserved)
                enabled = True if policy and policy.prepared else any(member.enable for member in spec.members)
            return {"package_id": manifest.package_id, "enabled": enabled}
    except ExtensionFailure:
        # The regular import still owns validation and error reporting.
        return {"package_id": None}


def _parse_request(method: object, params: object) -> _Request:
    if not isinstance(method, str) or method not in PackageManagementAdapter.methods:
        raise ValueError("unsupported V2 package management method")
    if not isinstance(params, dict):
        raise ValueError("params must be an object")

    if method == ReqMethod.EXTENSIONS_V2_IMPORT.value:
        inspect = params.get("inspect", False)
        if set(params) - {"path", "inspect", "locale"} or "path" not in params or not isinstance(inspect, bool):
            raise ValueError("import requires one absolute ZIP path")
        return _Request(paths=tuple(_zip_paths([params["path"]])), inspect=inspect, locale=_locale(params))

    if method == ReqMethod.EXTENSIONS_V2_INSTALL.value:
        keys = set(params) - {"locale"}
        if keys == {"paths"}:
            return _Request(paths=tuple(_zip_paths(params["paths"])), locale=_locale(params))
        if keys in ({"package_ids"}, {"package_ids", "version"}):
            return _Request(
                package_ids=tuple(_package_ids(params["package_ids"])),
                version=_version(params.get("version", "")),
                locale=_locale(params),
            )
        raise ValueError("install requires paths or package_ids with an optional version")

    if method == ReqMethod.EXTENSIONS_V2_CATALOG.value:
        allowed = {
            "scope", "filter", "source", "category", "query",
            "page", "page_size", "sort_by", "order", "refresh", "installed",
        }
        rejected = set(params) - allowed
        if rejected:
            raise ValueError(
                "catalog accepts scope/filter, source, category, query, page, "
                f"page_size, sort_by, order, refresh and installed; got {sorted(rejected)}"
            )
        scope = _catalog_scope(params)
        sources = _catalog_sources(params.get("source"))
        category = _catalog_text(params.get("category"), "category")
        query = _catalog_text(params.get("query"), "query")
        page = _catalog_page(params.get("page"), "page")
        page_size = _catalog_page(params.get("page_size"), "page_size", maximum=100)
        sort_by = _catalog_sort(params.get("sort_by"))
        order = _catalog_text(params.get("order"), "order").lower() or "desc"
        if order not in {"asc", "desc"}:
            raise ValueError("order must be 'asc' or 'desc'")
        refresh = params.get("refresh", False)
        if not isinstance(refresh, bool):
            raise ValueError("refresh must be a boolean")
        installed = params.get("installed")
        if installed is not None and not isinstance(installed, bool):
            raise ValueError("installed must be a boolean")
        return _Request(
            scope=scope,
            sources=sources,
            category=category,
            query=query,
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            order=order,
            refresh=refresh,
            installed=installed,
        )

    if method == ReqMethod.EXTENSIONS_V2_SHOW.value:
        if set(params) - {"package_id", "version"} or "package_id" not in params:
            raise ValueError("show accepts package_id and an optional version")
        return _Request(
            package_id=_package_id(params["package_id"]),
            version=_version(params.get("version")),
        )

    if method == ReqMethod.EXTENSIONS_V2_FILE_LIST.value:
        if set(params) - {"package_id", "version"} or "package_id" not in params:
            raise ValueError("file list accepts package_id and an optional version")
        return _Request(
            package_id=_package_id(params["package_id"]),
            version=_version(params.get("version")),
        )

    if method == ReqMethod.EXTENSIONS_V2_FILE_READ.value:
        if set(params) - {"package_id", "path", "version"} or "package_id" not in params:
            raise ValueError("file read accepts package_id, path and an optional version")
        relative = params.get("path")
        if not isinstance(relative, str) or not relative.strip():
            raise ValueError("path must be a nonempty string")
        return _Request(
            package_id=_package_id(params["package_id"]),
            path=relative.strip(),
            version=_version(params.get("version")),
        )

    if method == ReqMethod.EXTENSIONS_V2_SET_ENABLED.value:
        if "cycle_id" in params:
            if set(params) - {"cycle_id", "uninstall_ids", "enable", "locale"} or params.get("enable") is not False:
                raise ValueError("cycle resolution requires enable=false and a cycle_id")
            identifier = params["cycle_id"]
            if not isinstance(identifier, str) or not identifier:
                raise ValueError("cycle_id must be a nonempty string")
            requested = params.get("uninstall_ids", [])
            if not isinstance(requested, list):
                raise ValueError("uninstall_ids must be an array of package ids")
            uninstall = tuple(_package_id(item) for item in requested)
            if len(set(uninstall)) != len(uninstall):
                raise ValueError("duplicate uninstall ids")
            return _Request(
                grouped=True, issue_id=identifier, enable=False, uninstall_ids=uninstall, locale=_locale(params),
            )
        if "package_ids" in params:
            if (set(params) - {"locale"}) != {"package_ids", "enable"}:
                raise ValueError("batch set enabled requires package_ids and enable")
            enable = params.get("enable")
            if not isinstance(enable, bool):
                raise ValueError("enable must be a boolean")
            return _Request(
                package_ids=tuple(_package_ids(params["package_ids"])), enable=enable, locale=_locale(params),
            )
        allowed = {"package_id", "enable", "version", "issue_id", "locale", "conflict_action"}
        if set(params) - allowed or "package_id" not in params:
            raise ValueError("set enabled requires package_id, enable and an optional version")
        enable = params.get("enable")
        if not isinstance(enable, bool):
            raise ValueError("enable must be a boolean")
        issue_id = params.get("issue_id", "")
        if issue_id and (enable or not isinstance(issue_id, str)):
            raise ValueError("conflict resolution requires enable=false and an issue_id")
        locale = _locale(params)
        conflict_action = params.get("conflict_action", "disable")
        if conflict_action not in {"disable", "uninstall"} or ("conflict_action" in params and not issue_id):
            raise ValueError("conflict_action requires an issue_id and must be disable or uninstall")
        return _Request(
            package_id=_package_id(params["package_id"]),
            enable=enable,
            version=_version(params.get("version")),
            issue_id=issue_id,
            locale=locale,
            conflict_action=conflict_action,
        )

    if method == ReqMethod.EXTENSIONS_V2_RELOAD.value:
        if set(params) - {"package_id", "version"} or "package_id" not in params:
            raise ValueError("reload requires package_id and an optional version")
        return _Request(
            package_id=_package_id(params["package_id"]),
            version=_version(params.get("version")),
        )

    if method == ReqMethod.EXTENSIONS_V2_UNINSTALL.value:
        if "package_ids" in params:
            if set(params) - {"package_ids", "locale"}:
                raise ValueError("batch uninstall accepts package_ids and an optional locale")
            return _Request(package_ids=tuple(_package_ids(params["package_ids"])), locale=_locale(params))
        if set(params) - {"package_id", "version", "locale"} or "package_id" not in params:
            raise ValueError("uninstall requires package_id and an optional version")
        return _Request(
            package_id=_package_id(params["package_id"]),
            version=_version(params.get("version")),
            locale=_locale(params),
        )

    if method == ReqMethod.EXTENSIONS_V2_QUERY.value and params.get("conflict_groups") is True:
        if set(params) - {"conflict_groups", "locale"}:
            raise ValueError("grouped query accepts conflict_groups and locale only")
        return _Request(conflicts_only=True, grouped=True, locale=_locale(params))
    if method == ReqMethod.EXTENSIONS_V2_QUERY.value and params.get("conflicts") is True:
        if set(params) - {"conflicts", "locale"}:
            raise ValueError("conflict query accepts conflicts and locale only")
        locale = params.get("locale", "zh")
        if locale not in {"zh", "en"}:
            raise ValueError("locale must be zh or en")
        return _Request(conflicts_only=True, locale=locale)
    if set(params) - {"package_id"}:
        raise ValueError("only package_id is accepted")
    if method == ReqMethod.EXTENSIONS_V2_QUERY.value and "package_id" not in params:
        return _Request()
    return _Request(package_id=_package_id(params.get("package_id")))


def _catalog_scope(params: dict[str, Any]) -> str:
    """Resolve the legacy scope and the 2.0 filter alias to one scope."""

    aliases = {
        "plaza": "catalog",
        "builtin": "catalog",
        "builtin+hub": "catalog",
        "mine": "mine",
        "local": "mine",
    }
    scope = params.get("scope")
    filter_value = params.get("filter")
    scope = "catalog" if scope is None else scope
    if not isinstance(scope, str) or scope not in {"catalog", "mine"}:
        raise ValueError("scope must be 'catalog' or 'mine'")
    if filter_value is None:
        return scope
    if not isinstance(filter_value, str) or filter_value not in aliases:
        raise ValueError("filter must be plaza, mine, builtin, builtin+hub or local")
    mapped = aliases[filter_value]
    if "scope" in params and mapped != scope:
        raise ValueError("scope and filter select different catalogues")
    return mapped


def _catalog_sources(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, (str, list, tuple, set)):
        raise ValueError("source must be a string or an array of strings")
    sources = normalize_sources(value)
    allowed = {"builtin", "hub", "local", "preset", "enterprise"}
    if any(source not in allowed for source in sources):
        raise ValueError("source must use builtin, hub, local, preset or enterprise")
    return sources


def _catalog_text(value: object, name: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    return value.strip()


def _catalog_page(value: object, name: str, *, maximum: int | None = None) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if value < 1:
        raise ValueError(f"{name} must be at least 1")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} must be at most {maximum}")
    return value


def _catalog_sort(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or value not in {
        "update_time",
        "name",
        "hot_score",
        "install_count",
    }:
        raise ValueError(
            "sort_by must be 'update_time', 'name', 'hot_score' or 'install_count'"
        )
    return value


def _locale(params: dict[str, Any]) -> str:
    locale = params.get("locale", "zh")
    if locale not in ("zh", "en"):
        raise ValueError("locale must be zh or en")
    return locale


def _version(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("version must be a string")
    version = value.strip()
    if not version:
        return ""
    invalid_separator = "/" in version or "\\" in version or version in {".", ".."}
    if len(version) > 64 or any(ch.isspace() for ch in version) or invalid_separator:
        raise ValueError("version must be 1-64 characters without spaces, slashes or dot segments")
    return version


def _package_id(value: object) -> str:
    if not isinstance(value, str) or not valid_package_id(value):
        raise ValueError(
            "package_id must use 1-128 letters, digits, dots, underscores or hyphens, without spaces or '..'"
        )
    return value


def _package_ids(value: object) -> list[str]:
    if not isinstance(value, list) or not value:
        raise ValueError("package_ids must be a nonempty array of string ids")
    # Duplicates would run the same package twice and report a bogus failure.
    return list(dict.fromkeys(_package_id(item) for item in value))


def _zip_paths(value: object) -> list[Path]:
    if not isinstance(value, list) or not value:
        raise ValueError("paths must be a nonempty array of absolute paths")
    paths: list[Path] = []
    for raw_path in value:
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError("each path must be a nonempty string")
        path = Path(raw_path)
        if not path.is_absolute():
            raise ValueError("install requires an absolute ZIP file path")
        if path.suffix.lower() != ".zip" or not path.is_file():
            raise ValueError("install accepts existing .zip files only; directories are not supported")
        paths.append(path)
    return paths


def _error_response(
    request: AgentRequest,
    error: str,
    *,
    code: str | None = "INTERNAL_ERROR",
    extra: dict[str, Any] | None = None,
) -> AgentResponse:
    response = build_error_response(request, error, code=code or "", extra=extra)
    if code is None:
        response.payload.pop("code", None)
    response.agent_ref = request.agent_ref
    return response


async def _failed_request(
    request: AgentRequest,
    manager: ExtensionManager,
    package_id: str,
    error: str,
    *,
    code: str | None = "INTERNAL_ERROR",
    rejected: bool = False,
) -> AgentResponse:
    if request.req_method in (ReqMethod.EXTENSIONS_V2_QUERY, ReqMethod.EXTENSIONS_V2_QUERY.value):
        return _error_response(request, error, code=code)
    extra: dict[str, Any] = {} if rejected else {"outcome": "unknown"}
    store = ExtensionInstallState.for_install_dir(resolve_install_dir())
    requested = store.get(package_id) if package_id else None
    if requested is not None and requested.domain == DOMAIN_WEBUI:
        state, query_error = QueryResult(), None
    else:
        state, query_error = await query_after_error(manager, package_id or None)
    if query_error is not None:
        extra["query_error"] = query_error
    else:
        try:
            extra["state"] = await asyncio.to_thread(
                _encode_query_state, _agentserver_query_result(state), store, package_id,
            )
        except Exception:  # noqa: BLE001 - keep the original operation error if state encoding fails
            logger.exception("[ExtensionsV2] could not encode current package state")
            extra["query_error"] = "Current package state could not be confirmed"
    return _error_response(request, error, code=code, extra=extra)


def _encode(value: object) -> Any:
    """Encode Core value objects without publishing their implementation enums."""

    if isinstance(value, QueryResult):
        state = {field.name: _encode(getattr(value, field.name)) for field in fields(value)}
        state["package_ids"] = sorted(record.package_id for record in value.packages if record.successful)
        state["installed_packages"] = [
            _installed_package_entry(root)
            for root in value.installed
            if not _is_bundle_root(root)
        ]
        return state
    if isinstance(value, OperationError):
        return {"code": value.code, "message": value.message, "params": _encode(value.params)}
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _encode(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, dict):
        return {str(key): _encode(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_encode(item) for item in value]
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    raise TypeError(f"unsupported management result type: {type(value).__name__}")


async def _reconcile_missing_copies(manager: ExtensionManager) -> None:
    """Drop records and runtime instances whose copies were deleted by hand.

    Refresh requests only project disk facts; an install must also release the
    stale ledger rows and loaded instances so the same id can be installed again
    without restarting the service.
    """

    install_dir = Path(resolve_install_dir())
    store = ExtensionInstallState.for_install_dir(install_dir)
    try:
        containers.prune_missing_records(store, install_dir)
        store.reconcile_claims()
    except Exception:  # noqa: BLE001 - reconciliation must not block the install
        logger.warning("[ExtensionsV2] install state reconciliation failed", exc_info=True)
        return
    active_packages = getattr(manager, "active_packages", None)
    release_missing = getattr(manager, "release_missing_version", None)
    if callable(active_packages) and callable(release_missing):
        for record in active_packages():
            root = getattr(record, "root", None)
            if root is None or Path(root).is_dir():
                continue
            try:
                await release_missing(record.package_id, record.version)
            except Exception:  # noqa: BLE001 - reconciliation must not block the install
                logger.warning(
                    "[ExtensionsV2] stale copy %s@%s was not released",
                    record.package_id, record.version, exc_info=True,
                )
    prune_rows = getattr(manager, "prune_missing_report_rows", None)
    if callable(prune_rows):
        try:
            await prune_rows()
        except Exception:  # noqa: BLE001 - reconciliation must not block the install
            logger.warning("[ExtensionsV2] stale report rows were not pruned", exc_info=True)


def _installed_entry_by_name(
    package_name: str,
    parsed: _Request,
    store: ExtensionInstallState,
    state: Any,
    install_dir: Path,
    manager: ExtensionManager,
) -> Any | None:
    """Resolve the installed copy behind a Hub card so both entry points agree.

    The marketplace opens cards by asset id while "My Extensions" addresses the
    package id; reusing the installed projection keeps member cards, details and
    README identical instead of showing the Hub profile.
    """

    if parsed.version or not package_name:
        return None
    bundle = store.active_bundle(package_name) or store.get_bundle(package_name)
    record = store.get(package_name)
    installed = (bundle is not None and bundle_copy_exists(bundle, install_dir)) or (
        record is not None and record_copy_exists(record, install_dir)
    )
    if not installed:
        return None
    try:
        return find_entry(
            package_name,
            resolve_examples_dir(),
            state,
            install_dir=install_dir,
            accepted_roots=manager.accepted_roots(package_name),
        )
    except PackageNotFound:
        return None


def _bundle_by_asset(store: ExtensionInstallState, asset_id: str) -> Any:
    """Return the installed container published under ``asset_id``."""

    if not asset_id:
        return None
    for record in store.bundles():
        if record.asset_id == asset_id:
            return record
    return None


def _agentserver_query_result(state: QueryResult) -> QueryResult:
    """Project the shared Core report onto the AgentServer-owned domain."""

    packages = tuple(record for record in state.packages if record.domain == DOMAIN_AGENT_SERVER)
    domain_ids = {record.package_id for record in state.active}
    domain_ids.update(record.package_id for record in packages)
    return replace(
        state,
        inflight={
            package_id: count
            for package_id, count in state.inflight.items()
            if package_id in domain_ids
        },
        published={
            package_id: handlers
            for package_id, handlers in state.published.items()
            if package_id in domain_ids
        },
        packages=packages,
    )


def _installed_package_entry(root: Path) -> dict[str, str | None]:
    """Return one installed copy's identity, read from its manifest.

    Bundle members have no per-package version directory
    (``<store>/<bundle>/<version>/plugins/<member>``), so the copied layout
    cannot name them; the manifest owns the package id and version. The path
    segments remain the fallback for an unreadable manifest.
    """

    package_id, version = root.parent.name, root.name
    domain: str | None = None
    try:
        document = read_manifest_document(root)
    except (OSError, ValueError):
        document = None
    if document is not None:
        package = document.get("package")
        if isinstance(package, dict):
            package_id = str(package.get("id") or "").strip() or package_id
            version = str(package.get("version") or "").strip() or version
        domain = package_domain(document)
    return {
        "package_id": package_id,
        "version": version,
        "domain": domain,
        "install_path": str(root),
    }


def _is_bundle_root(root: Path) -> bool:
    """Bundle roots share the store layout but are not standalone packages."""

    try:
        return is_bundle_document(read_manifest_document(root))
    except (OSError, ValueError):
        return False

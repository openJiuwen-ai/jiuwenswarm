# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Web-side startup adapter for the prepared system plugin selection."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agent_gateway.common.extension_packages import STATE_VERSION, PreparedPackages, builtin_ids, builtin_members
from openjiuwen.core.extension.errors import ExtensionFailure
from openjiuwen.core.extension.install_state import InstallState
from openjiuwen.core.extension.manifest import load_manifest
from openjiuwen.core.extension.schema.manifest import Manifest
from openjiuwen.core.extension.selection import StartupInstallPlan, build_startup_plan, resolve_install_set
from openjiuwen.core.extension.versions import parse_version

from jiuwenswarm.common.extension_config import resolve_extension_data_dir, resolve_install_dir
from jiuwenswarm.extensions_v2.builtin_webui import builtin_webui_enabled
from jiuwenswarm.extensions_v2.manifest_io import DOMAIN_WEBUI

logger = logging.getLogger(__name__)


class WebUISelectionChanged(Exception):
    """The installation changed while a WebUI release was being prepared."""

    def __init__(self, current: dict[str, Any]) -> None:
        super().__init__("WebUI installation changed during startup")
        self.current = current


def _selection_inputs(data: dict[str, Any]) -> tuple:
    """Exclude unrelated backend status and diagnostic writes from the commit check."""
    copies = {
        (row["package_id"], row["version"]): (row, type(row.get("enabled")), type(row.get("active")))
        for row in data.get("packages", ()) if row.get("domain") == DOMAIN_WEBUI
    }
    last = data.get("last_active_version", {})
    return (
        copies, {package_id: last.get(package_id) for package_id, _ in copies},
        data.get("builtins"), data.get("builtin_conflicts"), data.get("builtin_install_dir"),
    )


def _selection_row(row: dict[str, Any]) -> dict[str, Any]:
    """Retain every version, but never infer an enabled or active copy from a malformed flag."""
    return {**row, "enabled": row.get("enabled") is True, "active": row.get("active") is True}


class WebUISelectionState(InstallState):
    """Pin policy reads to one installation and validate it in the existing locked write."""

    def __init__(self, path: Path, data: dict[str, Any]) -> None:
        super().__init__(path)
        self._snapshot = data
        self._view = {**data, "packages": [_selection_row(row) for row in data.get("packages", ())]}

    def read(self) -> dict[str, Any]:
        return self._view

    def update(self, change: Callable[[dict[str, Any]], bool | None]) -> dict[str, Any]:
        def checked(current: dict[str, Any]) -> bool | None:
            if _selection_inputs(current) != _selection_inputs(self._snapshot):
                raise WebUISelectionChanged(current)
            # Only update prepared WebUI copies. Do not round-trip other domains or
            # bundles through the typed ledger, which defaults missing switches to True.
            reserved = builtin_ids(current)
            records = {
                (row["package_id"], row["version"]): row for row in current.get("packages", ())
                if row.get("domain") == DOMAIN_WEBUI and row["package_id"] not in reserved
            }
            view: dict[str, Any] = {
                "schema_version": current.get("schema_version"),
                "packages": [_selection_row(row) for row in records.values()],
            }
            if change(view) is False:
                return False
            for row in view["packages"]:
                original = records[row["package_id"], row["version"]]
                if not isinstance(original.get("enabled"), bool):
                    # Preserve the original value or absence, not the selection-only default.
                    row.pop("enabled", None)
                original.update(row)
            if view.get("last_active_version"):
                current.setdefault("last_active_version", {}).update(view["last_active_version"])
            return True

        return super().update(checked)


def webui_package_roots(data: dict[str, Any], install_dir: Path) -> list[Path]:
    """Return only the WebUI copies admitted by installation preparation."""
    reserved = builtin_ids(data)
    roots = [
        install_dir / item["package_id"] / item["version"] for item in data.get("packages", ())
        if item.get("domain") == DOMAIN_WEBUI and item["package_id"] not in reserved
    ]
    # A built-in package the user switched off on the extension page stays out of the selection.
    roots.extend(
        root for root, item in builtin_members(data)
        if item["domain"] == DOMAIN_WEBUI and builtin_webui_enabled(item["package_id"])
    )
    return roots


def select_webui_roots(policy: PreparedPackages, data: dict[str, Any]) -> tuple[Path, ...]:
    """Use the same policy as AgentServer, scoped to this startup or splash check."""
    policy.state = WebUISelectionState(policy.state.path, data)
    return policy.selected(webui_package_roots(data, policy.directory))


def selected_webui_versions(install_dir: Path, data: dict[str, Any]) -> dict[str, str]:
    """Identify ordinary copies before Core filters disabled or waiting packages from the plan."""
    policy = PreparedPackages(install_dir)
    versions: dict[str, str] = {}
    for root in select_webui_roots(policy, data):
        if root.parent.parent != policy.directory:
            continue
        package_id, version = root.parent.name, root.name
        # With no saved choice the policy returns all versions, including disabled ones.
        if package_id not in versions or parse_version(version) > parse_version(versions[package_id]):
            versions[package_id] = version
    return versions


def webui_startup_plan(manifests: list[Manifest], host_version: str) -> StartupInstallPlan:
    """Let Core choose the highest version before excluding disabled copies."""
    plan = build_startup_plan(manifests, (), conflict_detection=True)
    compatible = resolve_install_set(plan.ordered, (), host_version)
    return StartupInstallPlan(compatible.ordered, (*plan.rejected, *compatible.rejected))


def webui_roots(data: dict[str, Any], install_dir: Path) -> list[tuple[Path, Manifest]]:
    """Read legacy roots when the installation has not been prepared."""
    selected = []
    for root in webui_package_roots(data, install_dir):
        try:
            selected.append((root, load_manifest(root, require_domain=True)))
        except ExtensionFailure:
            logger.warning("Cannot read WebUI package %s", root, exc_info=True)
    return selected


async def publish_webui_packages(data: dict[str, Any]) -> None:
    """Publish a fresh selection, including an empty release after the last removal."""
    from jiuwenswarm.extensions_v2.management.containers import load_webui_installed

    install_dir = resolve_install_dir()
    # Prepared workspaces resolve the current snapshot inside the publication lifecycle.
    roots = None
    if data.get("schema_version") != STATE_VERSION:
        roots = await asyncio.to_thread(webui_roots, data, install_dir)
    await load_webui_installed(install_dir, roots, set(), recovery_dir=resolve_extension_data_dir())

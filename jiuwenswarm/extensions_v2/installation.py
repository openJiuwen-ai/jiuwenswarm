# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Prepare shared system plugin files before each host loads its own domain."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any

import portalocker
from agent_gateway.common.extension_packages import STATE_VERSION, builtin_ids, state_path
from agent_gateway.common.extension_workspace import prepare_copied_extension_workspace
from openjiuwen.core.extension.bundle import read_bundle_json, read_bundle_spec
from openjiuwen.core.extension.errors import ExtensionFailure
from openjiuwen.core.extension.install_state import InstallState
from openjiuwen.core.extension.manifest import load_manifest
from openjiuwen.core.extension.package_manager import PackageManager
from openjiuwen.core.extension.schema.manifest import Manifest
from openjiuwen.core.extension.versions import parse_version

from jiuwenswarm.common import extension_config, paths
from jiuwenswarm.common.edition import is_enterprise
from jiuwenswarm.common.system_plugin_recovery import SystemPluginRecovery, index_bundle_members, index_install_records
from jiuwenswarm.common.version import get_runtime_version
from jiuwenswarm.extensions_v2.builtin_packages import sync_builtins
from jiuwenswarm.extensions_v2.management.webui_conflicts import prepare_startup
from jiuwenswarm.extensions_v2.manifest_io import DOMAIN_AGENT_SERVER, DOMAIN_GATEWAY, DOMAIN_WEBUI

logger = logging.getLogger(__name__)
STARTUP_ENV = "JIUWENSWARM_EXTENSION_START_ID"
# One shared lock per live process. OS handles are released even after a crash.
_usage_locks: dict[Path, portalocker.Lock] = {}


def _legacy_document(path: Path) -> dict[str, Any] | None:
    """Leave unreadable legacy data in place. Never ignore an I/O error during migration."""
    if path.is_symlink():
        raise ValueError("redirected legacy plugin state")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (json.JSONDecodeError, UnicodeDecodeError):
        logger.warning("Skipping malformed legacy plugin file %s", path.name)
        return None
    if not isinstance(value, dict):
        logger.warning("Skipping non-object legacy plugin file %s", path.name)
        return None
    return value


def _switch(root: Path, previous: dict, *, legacy: bool, webui: bool) -> bool:
    """Only the initial migration may take user choices from an old manifest."""
    choice = previous.get("enabled")
    if legacy and (not webui or not isinstance(choice, bool)):
        flag = (read_bundle_json(root) or {}).get("enable")
        if isinstance(flag, bool):
            return flag
    return choice if isinstance(choice, bool) else True


def _bundle(root: Path, previous: dict, *, legacy: bool) -> dict:
    spec = read_bundle_spec(root, validate_dependencies=False)
    old = index_bundle_members(previous)
    # Older hosts cleared every member switch when disabling a whole bundle.
    # In that case the container remains off until the user explicitly re-enables it.
    legacy_disabled = (
        legacy and previous.get("status") == "disabled" and not previous.get("active")
        and not any(item.get("enabled") for item in old.values())
    )
    members, records = [], []
    for member in spec.members:
        if member.domain not in {DOMAIN_AGENT_SERVER, DOMAIN_GATEWAY}:
            raise ValueError("unsupported ordinary bundle member")
        item = old.get(member.package_id, {})
        identity = {"package_id": member.package_id, "version": member.version, "domain": member.domain}
        # A disabled bundle keeps the individual choices for its next activation.
        enabled = legacy_disabled or _switch(member.root, item, legacy=legacy and not item, webui=False)
        active = enabled and (item.get("active", True) or item.get("status") == "failed")
        members.append(identity)
        records.append({
            **item, **identity, "root": str(member.root), "enabled": enabled, "active": active,
            "status": item.get("status", "pending") if enabled else "disabled",
        })
    return {
        "origin": "user", "status": "pending", "active": True, **previous,
        "bundle_id": spec.bundle_id, "version": spec.version, "members": members, "member_records": records,
    }


def _ordinary_copies(install_dir: Path) -> list[tuple[Path, Manifest]]:
    manager = PackageManager(install_dir, allowed_domains=(DOMAIN_AGENT_SERVER, DOMAIN_GATEWAY, DOMAIN_WEBUI))
    found = []
    for root in manager.list_installed():
        try:
            manager.require_managed_root(root)
            manifest = load_manifest(root, require_domain=True)
            manager.validate_manifest(manifest)
            if root == install_dir / manifest.package_id / manifest.version:
                from jiuwenswarm.common.webui_resources import inspect_package_static_assets
                for diagnostic in inspect_package_static_assets(root):
                    logger.warning(
                        "[ExtensionsV2] Package %s@%s has oversized WebUI static asset: %s",
                        manifest.package_id,
                        manifest.version,
                        diagnostic.message,
                    )
                found.append((root, manifest))
        except ExtensionFailure:
            logger.warning("Skipping invalid ordinary package at %s", root, exc_info=True)
    return found


def _select_version(rows: list[dict], previous: list[dict], last: str) -> str:
    """Preserve the selected version and switch when adding or removing disk copies."""
    by_version = {row["version"]: row for row in rows}
    known = {item["version"] for item in previous}
    current = next((item for item in previous if item.get("active") and item.get("enabled")), None)
    preferred = current["version"] if current else last
    present = [row for row in rows if row["version"] in known]
    enabled_rows = [row for row in present if row["enabled"]]
    if preferred in by_version:
        selected = by_version[preferred]
    else:
        selected = max(enabled_rows or present or rows, key=lambda row: parse_version(row["version"]))
    preferred_removed = bool(preferred) and preferred not in by_version
    if previous and (not present or preferred_removed):
        selected["enabled"] = any(row.get("enabled", True) for row in previous)
    for row in rows:
        if row.get("status") == "uninstalling":
            continue
        if row is not selected and row["version"] not in known:
            row["enabled"] = False
        row["active"] = row is selected and row["enabled"]
        if not row["enabled"]:
            row["status"] = "disabled"
        elif not row["active"]:
            # Don't turn a waiting WebUI upgrade into a standby copy on restart.
            waiting_upgrade = row["domain"] == DOMAIN_WEBUI and row.get("status") == "pending" and selected["enabled"]
            if not waiting_upgrade:
                row["status"] = "standby"
        elif row.get("status") != "active":
            row["status"] = "pending"
    return selected["version"]


def _scan_ordinary(install_dir: Path, data: dict, *, legacy: bool) -> None:
    """Reconcile extracted copies only. Never copy, upgrade or delete ordinary files."""
    packages = index_install_records(data.get("packages"), "package_id")
    bundles = index_install_records(data.get("bundles"), "bundle_id")
    found: dict[str, list[dict]] = defaultdict(list)
    containers: dict[str, list[dict]] = defaultdict(list)
    for root, manifest in _ordinary_copies(install_dir):
        key = (manifest.package_id, manifest.version)
        if manifest.is_bundle:
            try:
                containers[manifest.package_id].append(_bundle(root, bundles.get(key, {}), legacy=legacy))
            except (ExtensionFailure, ValueError):
                logger.warning("Skipping invalid ordinary bundle %s", root, exc_info=True)
            continue
        previous = packages.get(key, {})
        enabled = _switch(root, previous, legacy=legacy, webui=manifest.domain == DOMAIN_WEBUI)
        found[manifest.package_id].append({
            "origin": "user", **previous, "package_id": manifest.package_id, "version": manifest.version,
            "install_path": str(root), "domain": manifest.domain, "enabled": enabled,
        })
    last = data.get("last_active_version", {})
    choices = {}
    for package_id, rows in found.items():
        old = [row for (key, _), row in packages.items() if key == package_id]
        choices[package_id] = _select_version(rows, old, last.get(package_id, ""))
    for bundle_id, rows in containers.items():
        old_rows = [row for row in rows if (bundle_id, row["version"]) in bundles]
        selected = next((row for row in old_rows if row.get("active")), None)
        if not old_rows:
            selected = max(rows, key=lambda row: parse_version(row["version"]))
        for row in rows:
            row["active"] = row is selected
            if not row["active"]:
                for item in row["member_records"]:
                    item["active"] = False
    data["last_active_version"] = choices
    data["packages"] = [row for rows in found.values() for row in rows]
    data["bundles"] = [row for rows in containers.values() for row in rows]
    # Keep the existing owner when the same ID also has a standby copy in a bundle.
    standalone = {row["package_id"]: row for row in data["packages"] if row.get("active")}
    for bundle in data["bundles"]:
        if not bundle["active"]:
            continue
        for member in bundle["member_records"]:
            package = standalone.get(member["package_id"])
            if not member["active"] or not package:
                continue
            previous = packages.get((package["package_id"], package["version"]), {})
            standby = member if previous.get("active") else package
            standby.update(active=False, status="standby")


def _refresh_conflicts(data: dict, install_dir: Path, report: Path, *, legacy: bool) -> None:
    """Discard dead process markers, keeping valid staged installs and pending enable requests."""
    conflicts = data.setdefault("conflicts", {})
    conflicts.update(domains={}, startup_pending={}, host_versions={}, workspace_install_dir=str(install_dir))
    reserved = builtin_ids(data)
    existing = {(row["package_id"], row["version"]) for row in data["packages"]}
    for domain, item in list(conflicts.get("pending_enable", {}).items()):
        key = item["package_id"], item["version"]
        if key not in existing or key[0] in reserved:
            del conflicts["pending_enable"][domain]
    staging = report.parent / "conflict-staging"
    for domain, rows in conflicts.get("candidates", {}).items():
        valid = []
        blocked = set()
        for row in rows:
            container = Path(row.get("container_root", row["root"]))
            root = Path(row["root"])
            if container.parent != staging or not root.is_relative_to(container) or root.resolve() != root:
                blocked.add(container)
                continue
            if not root.is_dir() or row["package_id"] in reserved:
                blocked.add(container)
                continue
            try:
                if reserved and container != root:
                    document = read_bundle_json(container) or {}
                    if document.get("package", {}).get("id") in reserved:
                        blocked.add(container)
                        continue
                if legacy and (read_bundle_json(root) or {}).get("enable") is False:
                    row["disabled"] = "1"
            except ExtensionFailure:
                blocked.add(container)
                continue
            valid.append(row)
        # A staged bundle is one operation. Replaying only some members would reinstall the rest.
        conflicts["candidates"][domain] = [
            row for row in valid if Path(row.get("container_root", row["root"])) not in blocked
        ]


def _prepare_once(install_dir: Path, report: Path, state: InstallState, startup_id: str) -> dict:
    prepare_copied_extension_workspace(install_dir, report)
    versions = state.path.with_name("system_plugin_last_active.json")
    diagnostics = report.with_name(report.stem + "-conflicts.json")
    data = state.read()
    migrating = data.get("schema_version") != STATE_VERSION
    legacy = migrating and any(path.exists() for path in (state.path, report, versions, diagnostics))
    sidecars = {"last_active_version": versions, "conflicts": diagnostics}
    migrated_files = []
    if migrating:
        for key, path in sidecars.items():
            document = _legacy_document(path)
            data[key] = document or {}
            if document is not None:
                migrated_files.append(path)
    _scan_ordinary(install_dir, data, legacy=legacy)
    sync_builtins(
        extension_config.get_builtin_package_dirs(), data, paths.get_builtin_extension_pkgs_dir().absolute(),
        install_dir, exclude=extension_config.builtin_exclusions(),
    )
    _refresh_conflicts(data, install_dir, report, legacy=legacy)
    if not is_enterprise():
        prepare_startup(install_dir, data, get_runtime_version())
    data.update(schema_version=STATE_VERSION, startup_id=startup_id)

    def persist(snapshot: dict[str, Any]) -> bool:
        snapshot.update(data)
        return True

    state.update(persist)
    if state.read() != data:
        raise ValueError("could not verify system plugin migration")
    # After a crash, retire valid leftovers without importing their choices a second time.
    cleanup_paths = migrated_files if migrating else sidecars.values()
    for path in cleanup_paths:
        try:
            if not migrating and (path.is_symlink() or _legacy_document(path) is None):
                continue
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not retire migrated plugin state %s", path, exc_info=True)
    return data


def _in_use(path: Path) -> bool:
    if path in _usage_locks:
        return True
    try:
        with portalocker.Lock(path, mode="a+b", flags=portalocker.LOCK_EX | portalocker.LOCK_NB, timeout=0):
            return False
    except portalocker.exceptions.LockException:
        return True


def _prepare() -> dict:
    install_dir = extension_config.resolve_install_dir()
    report = extension_config.resolve_install_report_path()
    state = InstallState(state_path(install_dir))
    state.path.parent.mkdir(parents=True, exist_ok=True)
    guard = state.path.with_suffix(".prepare.lock")
    usage = state.path.with_suffix(".use.lock")
    if guard.is_symlink() or usage.is_symlink():
        raise ValueError("redirected plugin installation locks")
    with portalocker.Lock(guard, mode="a+b", timeout=300, check_interval=0.05):
        data = state.read()
        inherited = os.environ.get(STARTUP_ENV)
        ready = data.get("schema_version") == STATE_VERSION and data.get("startup_id")
        if _in_use(usage):
            if not ready:
                raise RuntimeError("plugin files in use without a complete installation record")
        elif not ready or inherited != data["startup_id"]:
            data = _prepare_once(install_dir, report, state, inherited or uuid.uuid4().hex)
        if usage not in _usage_locks:
            lock = portalocker.Lock(usage, mode="a+b", flags=portalocker.LOCK_SH | portalocker.LOCK_NB, timeout=5)
            lock.acquire()
            _usage_locks[usage] = lock
        os.environ[STARTUP_ENV] = data["startup_id"]
        return data


async def prepare_packages() -> dict[str, Any]:
    """Prepare once per application launch or reuse the live processes' installation."""
    return await asyncio.to_thread(_prepare)


async def prepare_agentserver_packages() -> None:
    """Refresh a restored WebUI selection before clients can reconnect to AgentServer."""
    data = await prepare_packages()
    session_id = os.environ.get("JIUWENSWARM_RECOVERY_SESSION_ID", "").strip()
    if not session_id or is_enterprise():
        return
    if not any(row.get("domain") == DOMAIN_WEBUI for row in data.get("packages", ())):
        return

    def restored() -> bool:
        recovery = SystemPluginRecovery(
            extension_config.resolve_install_dir(), extension_config.resolve_extension_data_dir(),
        )
        return recovery.restored_in_session(session_id)

    # A restore restarts only the backends. The still-running Web service
    # will not rerun its startup publication, even when every switch is off.
    try:
        if await asyncio.to_thread(restored):
            from jiuwenswarm.extensions_v2.webui_loading import publish_webui_packages

            await publish_webui_packages(data)
    except Exception:  # noqa: BLE001 - a WebUI error must not block the backend services
        logger.exception("Could not publish the restored WebUI package selection")


def prepare_for_launch() -> None:
    """Bridge synchronous launchers to the same preparation used by the services."""
    asyncio.run(prepare_packages())

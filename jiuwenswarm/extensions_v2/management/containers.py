# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Materialize system plugin containers and load this host's members.

The AgentServer owns installation for both domains: it copies only the bundle
root into the shared install store (members stay inside it) and writes records.
Each host then loads its own domain independently. A container request that the
Gateway forwards asks this host to wait for Gateway member results, so the
container succeeds only when every member either loaded or is an intentional
standby for a same-version instance; package lifecycle events stay inside each
process.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import logging
import os
import time
import shutil
import tempfile
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.events import Event
from openjiuwen.core.extension import ActivationReport, ExtensionFailure
from openjiuwen.core.extension.bundle import (
    BundleMember,
    BundleSpec,
    bundle_version_dir,
    dependency_levels,
    is_bundle_document,
    read_bundle_json,
    read_bundle_spec,
)
from openjiuwen.core.extension.data.files import run_file_operation
from openjiuwen.core.extension.errors import OperationError, operation_error
from openjiuwen.core.extension.manifest import load_manifest, parse_manifest_mapping
from openjiuwen.core.extension.package_manager import PackageManager, _assert_no_symlinks
from openjiuwen.core.extension.schema.manifest import Manifest
from openjiuwen.core.extension.versions import parse_version, specifier_matches

from agent_gateway.common.extension_packages import (
    STATE_VERSION, PreparedPackages, builtin_ids, builtin_members, bundle_blocked, check_ids,
)
from jiuwenswarm.common.edition import is_enterprise
from jiuwenswarm.common.version import get_runtime_version
from jiuwenswarm.extensions_v2.builtin_packages import stage_package
from jiuwenswarm.extensions_v2.management.registry import _record_recovery_change, has_remaining_package_copy
from jiuwenswarm.extensions_v2.management.webui_conflicts import order_source_indices, select_webui
from jiuwenswarm.extensions_v2.manifest_io import (
    DOMAIN_AGENT_SERVER,
    DOMAIN_GATEWAY,
    DOMAIN_WEBUI,
    legacy_webui_enabled,
)
from jiuwenswarm.extensions_v2.webui_loading import (
    WebUISelectionChanged, WebUISelectionState, select_webui_roots, selected_webui_versions, webui_startup_plan,
)
from jiuwenswarm.server.runtime.marketplace.extension_install_state import (
    ActiveInstance,
    BundleMemberRecord,
    ExtensionBundleMember,
    ExtensionBundleRecord,
    ExtensionInstallRecord,
    ExtensionInstallState,
    _retired,
    bundle_copy_exists,
    record_copy_exists,
)

logger = logging.getLogger(__name__)

_KNOWN_DOMAINS = frozenset({DOMAIN_GATEWAY, DOMAIN_AGENT_SERVER})
_STANDALONE_DOMAINS = _KNOWN_DOMAINS | {DOMAIN_WEBUI}
_WEBUI_LIFECYCLE = asyncio.Lock()
_BUNDLE_ACTIVE_STATES = {"active", "partial", "failed", "disabled"}
#: How long one install waits for the Gateway to report a member result. The
#: Gateway reloads on its 0.5 s sync tick; a broken host must fail the install
#: instead of blocking the request for the full dependency timeout.
_GATEWAY_MEMBER_TIMEOUT = 30.0
_GATEWAY_MEMBER_POLL = 0.1


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(slots=True)
class ContainerOutcome:
    """Reports and the derived container state for one install request."""

    container_id: str
    version: str
    kind: str
    reports: list[Any]
    members: list[dict[str, Any]]
    overall_status: str
    error: str = ""
    conflict_pending: bool = False
    conflict_operation_id: str = ""
    webui_published: bool = False

    def projection(self) -> dict[str, Any]:
        return {
            "bundleId": self.container_id,
            "version": self.version,
            "kind": self.kind,
            "membersCount": len(self.members),
            "overallStatus": self.overall_status,
            "members": self.members,
        }


async def install_sources(
    manager: Any,
    store: ExtensionInstallState,
    sources: Sequence[Path],
    *,
    origin: str,
    asset_id: str = "",
    version: str = "",
    timeout: float = 300.0,
    preempt: bool = False,
    require_all_members: bool = False,
    discard_on_failure: bool = True,
    reject_installed: bool = False,
    resume: bool = False,
) -> list[ContainerOutcome]:
    """Materialize every source, then load this host's members.

    ``reject_installed`` refuses a container whose id and version are already
    installed; uploaded archives set it so the same package is not accepted twice.
    """

    if not resume:
        pending = await preflight_conflicts(
            manager, sources, origin=origin, asset_id=asset_id, version=version,
            preempt=preempt, reject_installed=reject_installed, discard_on_failure=discard_on_failure,
        )
        if pending is not None:
            return pending
    order = await asyncio.to_thread(batch_install_order, Path(manager.install_dir), store, sources)
    outcomes: dict[int, ContainerOutcome] = {}
    for index in order:
        outcomes[index] = await _install_one(
            manager, store, Path(sources[index]), origin=origin, asset_id=asset_id,
            version=version, timeout=timeout, preempt=preempt,
            require_all_members=require_all_members,
            discard_on_failure=discard_on_failure,
            reject_installed=reject_installed,
            resume=resume,
        )
    return [outcomes[index] for index in range(len(sources))]


async def preflight_conflicts(
    manager: Any, sources: Sequence[Path], *, origin: str, asset_id: str, version: str,
    preempt: bool, reject_installed: bool, discard_on_failure: bool,
    origins: Sequence[tuple[str, str]] | None = None,
    workflow: str = "container",
) -> list[ContainerOutcome] | None:
    """Validate source identity and let Core diagnose before any store mutation."""
    preflight = getattr(manager, "preflight_containers", None)
    if preflight is None:
        return None
    manager.require_install_ready()
    opened_sources: list[_Opened] = []
    policy = PreparedPackages(manager.install_dir)
    prepared: list[tuple[Path, Sequence[tuple[Any, Path]], dict[str, str]]] = []
    projections: list[tuple[str, str, str]] = []
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    try:
        for index, source in enumerate(sources):
            try:
                opened = await asyncio.to_thread(_open_source, Path(source))
                opened_sources.append(opened)
                root = opened.root
                document = read_bundle_json(root)
                if document is None:
                    return None
                bundle = is_bundle_document(document)
                operation = workflow
                discard_source = discard_on_failure
                if bundle:
                    spec = read_bundle_spec(root, validate_dependencies=False, conflict_detection=True)
                    check_ids((spec.bundle_id, *(item.package_id for item in spec.members)), policy.reserved)
                    # The container has no on/off switch. Its own host constraint
                    # is an installation prerequisite, independent of members.
                    ensure_stored_host_requirement(root, spec.bundle_id)
                    _reject_bundle_identity_conflicts(store, spec)
                    if reject_installed and store.get_bundle(spec.bundle_id, spec.version) is not None:
                        return None
                    # Conflict recovery opens a staged copy, so remember the original source before staging.
                    target = bundle_version_dir(manager.install_dir, spec.bundle_id, spec.version)
                    if policy.prepared and root == target:
                        discard_source = False
                    members = tuple((load_manifest(member.root, require_domain=True), member.root)
                                    for member in spec.members)
                    projections.append((spec.bundle_id, spec.version, "bundle"))
                else:
                    manifest = load_manifest(root, require_domain=True)
                    if manifest.domain == DOMAIN_WEBUI:
                        await asyncio.to_thread(_validate_webui, root)
                    check_ids((manifest.package_id,), policy.reserved)
                    if store.get_bundle(manifest.package_id) is not None:
                        return None
                    _reject_domain_conflict(store, manifest.package_id, manifest.domain or "")
                    target = Path(manager.install_dir) / manifest.package_id / manifest.version
                    record = store.get(manifest.package_id, manifest.version)
                    if manifest.domain == DOMAIN_WEBUI and root == target and record is not None:
                        operation = "enable_webui"
                    _reject_digest_conflict(
                        store, manifest.package_id, manifest.version, _package_digest(root),
                        webui_source=root if manifest.domain == DOMAIN_WEBUI else None,
                        target=target,
                    )
                    if reject_installed and record is not None:
                        return None
                    members = ((manifest, root),)
                    projections.append((manifest.package_id, manifest.version, "package"))
                if policy.prepared:
                    members = tuple(
                        (replace(item, enable=policy.install_enabled(path, item)), path) for item, path in members
                    )
                if version and projections[-1][1] != version:
                    return None
                domains = _KNOWN_DOMAINS if bundle else _STANDALONE_DOMAINS
                for member, _ in members:
                    if member.domain not in domains:
                        return None
                source_origin, source_asset = origins[index] if origins is not None else (origin, asset_id)
                prepared.append((root, members, {
                    "workflow": operation, "origin": source_origin,
                    "asset_id": source_asset,
                    "version": projections[-1][1] if operation == "enable_webui" else version,
                    "preempt": str(preempt).lower(),
                    "reject_installed": str(reject_installed).lower(),
                    "discard_on_failure": str(discard_source).lower(),
                }))
            except ExtensionFailure:
                # Invalid candidates follow the ordinary installation failure path.
                return None
        operation_ids = await preflight(prepared)
        if not operation_ids:
            return None
        outcomes = []
        for (package_id, source_version, kind), operation_id in zip(projections, operation_ids, strict=True):
            outcomes.append(ContainerOutcome(
                container_id=package_id, version=source_version, kind=kind,
                reports=[], members=[], overall_status="pending", conflict_pending=True,
                conflict_operation_id=operation_id,
            ))
        return outcomes
    finally:
        for opened in opened_sources:
            await asyncio.to_thread(opened.close)


async def _install_one(
    manager: Any,
    store: ExtensionInstallState,
    source: Path,
    *,
    origin: str,
    asset_id: str,
    version: str = "",
    timeout: float = 300.0,
    preempt: bool = False,
    require_all_members: bool = False,
    discard_on_failure: bool = True,
    reject_installed: bool = False,
    resume: bool = False,
) -> ContainerOutcome:
    opened = await asyncio.to_thread(_open_source, source)
    try:
        root = opened.root
        document = await asyncio.to_thread(read_bundle_json, root)
        if document is None:
            raise ExtensionFailure(
                StatusCode.EXTENSION_MANIFEST_INVALID,
                reason=f"manifest.json is missing under {root}",
            )
        package = document.get("package")
        source_version = package.get("version") if isinstance(package, Mapping) else None
        if version and str(source_version or "").strip() != version:
            raise ExtensionFailure(
                StatusCode.EXTENSION_MANIFEST_INVALID,
                reason=f"install source is not version {version}",
            )
        if is_bundle_document(document):
            return await _install_bundle(
                manager, store, root, origin=origin, asset_id=asset_id, timeout=timeout,
                preempt=preempt, require_all_members=require_all_members,
                discard_on_failure=discard_on_failure,
                reject_installed=reject_installed,
            )
        manifest = parse_manifest_mapping(document, root, require_domain=True)
        policy = PreparedPackages(manager.install_dir)
        check_ids((manifest.package_id,), policy.reserved)
        if policy.prepared:
            manifest = replace(manifest, enable=policy.install_enabled(root, manifest))
        async with _WEBUI_LIFECYCLE if manifest.domain == DOMAIN_WEBUI else nullcontext():
            outcome = await _install_single(
                manager, store, root, manifest, origin=origin, asset_id=asset_id, timeout=timeout,
                reject_installed=reject_installed, require_all_members=require_all_members, resume=resume,
            )
        # Both direct installs and resumed installs go through this commit.
        # Other tabs cannot rely on the initiating page's local refresh.
        if outcome.webui_published:
            await notify_ui([manifest.package_id], domain=DOMAIN_WEBUI)
        return outcome
    finally:
        await asyncio.to_thread(opened.close)


class _Opened:
    """Hold a package source open while its files are copied."""

    def __init__(self, opened: Any, root: Path) -> None:
        self._opened = opened
        self.root = root

    def close(self) -> None:
        if self._opened is not None:
            self._opened.close()


def _open_source(source: Path) -> _Opened:
    path = Path(source).expanduser().resolve()
    if path.is_dir():
        return _Opened(None, path)
    try:
        opened = stage_package(path)
    except ExtensionFailure as exc:
        raise ExtensionFailure(
            StatusCode.EXTENSION_SOURCE_INVALID,
            reason=f"cannot open install source: {exc.message}",
        ) from exc
    return _Opened(opened, opened.root)


def _bundle_switches(policy: PreparedPackages, spec: BundleSpec) -> BundleSpec:
    """Order only enabled dependencies using the same switches as the conflict scan."""
    members = []
    for member in spec.members:
        manifest = load_manifest(member.root)
        enabled = policy.enabled(member.root, manifest)
        # Core read the archive before the host applied its staged or persisted switches.
        requires = tuple((item.package_id, item.version) for item in manifest.requires_packages) if enabled else ()
        members.append(replace(member, enable=enabled, requires=requires))
    return replace(spec, members=tuple(members))


async def _install_bundle(
    manager: Any,
    store: ExtensionInstallState,
    root: Path,
    *,
    origin: str,
    asset_id: str,
    timeout: float,
    preempt: bool = False,
    require_all_members: bool = False,
    discard_on_failure: bool = False,
    reject_installed: bool = False,
) -> ContainerOutcome:
    policy = PreparedPackages(manager.install_dir)
    spec = await asyncio.to_thread(
        read_bundle_spec, root, validate_dependencies=not policy.prepared, conflict_detection=True,
    )
    check_ids((spec.bundle_id, *(member.package_id for member in spec.members)), policy.reserved)
    if policy.prepared:
        spec = _bundle_switches(policy, spec)
    unknown = sorted({member.domain for member in spec.members} - _KNOWN_DOMAINS)
    if unknown:
        raise ExtensionFailure(
            StatusCode.EXTENSION_DOMAIN_MISMATCH,
            reason=f"bundle member domain is not supported: {', '.join(unknown)}",
        )
    if reject_installed:
        existing = store.get_bundle(spec.bundle_id, spec.version)
        if existing is not None and existing.status not in {"failed", "uninstalling"}:
            error = operation_error(
                StatusCode.EXTENSION_PACKAGE_EXISTS,
                msg=f"system plugin bundle {spec.bundle_id} {spec.version} is already installed",
                package_id=spec.bundle_id,
                display_name=spec.bundle_id,
            )
            return ContainerOutcome(
                container_id=spec.bundle_id,
                version=spec.version,
                kind="bundle",
                reports=[
                    ActivationReport("", spec.bundle_id, "install", "FAILED", None, None, error)
                ],
                members=[_member_state_from(record) for record in existing.member_records],
                overall_status="failed",
                error=error.message,
            )
    await asyncio.to_thread(_reject_host_version_mismatch, root, spec)
    _cancel_retry(f"{spec.bundle_id}@{spec.version}")
    levels = dependency_levels(spec)
    install_dir = Path(manager.install_dir)
    digests = {
        member.package_id: await asyncio.to_thread(_package_digest, member.root)
        for member in spec.members
    }
    previous_bundle = store.active_bundle(spec.bundle_id)
    await asyncio.to_thread(_reject_bundle_identity_conflicts, store, spec)

    bundle_root = bundle_version_dir(install_dir, spec.bundle_id, spec.version)
    # Restore the saved member switches for both direct and staged activation of an installed copy.
    installed_target = None
    if root == bundle_root or (policy.prepared and not discard_on_failure):
        installed_target = await asyncio.to_thread(store.get_bundle, spec.bundle_id, spec.version)
    await asyncio.to_thread(_copy_tree, root, bundle_root)
    member_roots = {
        member.package_id: bundle_root / member.path for member in spec.members
    }
    previous_claims = {
        member.package_id: store.active_instance(member.package_id) for member in spec.members
    }
    await asyncio.to_thread(
        _upsert_container, store, spec, origin=origin, asset_id=asset_id, status="pending",
    )
    await asyncio.to_thread(
        store.upsert_bundle_members,
        spec.bundle_id,
        spec.version,
        [
            BundleMemberRecord(
                package_id=member.package_id,
                version=member.version,
                domain=member.domain,
                root=str(member_roots[member.package_id]),
                enabled=False,
                active=False,
                status="disabled",
                digest=digests[member.package_id],
                updated_at=_timestamp(),
            )
            for member in spec.members
        ],
    )
    await _remove_stale_members(manager, store, spec)

    reports: list[Any] = []
    error = ""
    failed = False
    pending = False
    for level in levels:
        for member in level:
            outcome = await _activate_bundle_member(
                manager,
                store,
                spec,
                member,
                member_roots[member.package_id],
                timeout=timeout,
                preempt=preempt,
                require_all_members=require_all_members,
            )
            if outcome is None:
                pending = True
                continue
            report, ok = outcome
            if report is not None:
                reports.append(report)
            if not ok:
                failed = True
                error = _report_error(report) if report is not None else "member load failed"
                break
        if failed:
            break

    status = _bundle_status_from_records(store, spec.bundle_id, spec.version)
    # Gateway protects member claims only while the parent is pending or active.
    # Keep the running version selected if every member of the target is disabled.
    activate_target = not failed and status != "disabled"
    if activate_target:
        await asyncio.to_thread(store.activate_bundle, spec.bundle_id, spec.version)
    await asyncio.to_thread(
        _upsert_container, store, spec, origin=origin, asset_id=asset_id, status=status, error=error,
    )
    if failed:
        await _disable_target_member_instances(manager, store, spec)
        await _restore_previous_claims(manager, store, spec, previous_claims)
        member_states = [
            _member_state_from(record)
            for record in store.bundle_members(spec.bundle_id, spec.version)
        ]
        # A failed new version must not stay in the workspace as a card that
        # cannot work. Reinstalling a healthy active version keeps its copy:
        # that attempt is rolled back instead of discarded.
        same_active_version = previous_bundle is not None and previous_bundle.version == spec.version
        previous_healthy = (
            same_active_version and bundle_overall_status(previous_bundle, store) == "enabled"
        )
        discard_version = discard_on_failure and not previous_healthy
        if installed_target is not None and not installed_target.active:
            await asyncio.to_thread(store.upsert_bundle, installed_target)
        elif discard_version:
            if any(member.domain == DOMAIN_GATEWAY for member in spec.members):
                # The Gateway must release its members before the copy is
                # deleted; leave a tombstone for its post-response sync.
                await _tombstone_bundle_version(
                    store, spec.bundle_id, spec.version, error,
                )
            else:
                await _discard_bundle_version(manager, store, spec)
            status = "failed"
        else:
            status = _bundle_status_from_records(store, spec.bundle_id, spec.version)
            await asyncio.to_thread(
                _upsert_container, store, spec, origin=origin, asset_id=asset_id,
                status=status, error=error,
            )
        await asyncio.to_thread(_refresh_bundle_statuses, store, spec.bundle_id)
    else:
        if activate_target and previous_bundle is not None and previous_bundle.version != spec.version:
            await _deactivate_old_bundle_members(
                manager, store, previous_bundle, spec, preserve_switches=policy.prepared,
            )
        await asyncio.to_thread(_refresh_bundle_statuses, store, spec.bundle_id)
        if pending or any(
            member.status == "pending"
            for member in store.bundle_members(spec.bundle_id, spec.version)
        ):
            _schedule_bundle_retry(manager, spec, timeout)
        member_states = [
            _member_state_from(record)
            for record in store.bundle_members(spec.bundle_id, spec.version)
        ]
    return ContainerOutcome(
        container_id=spec.bundle_id,
        version=spec.version,
        kind="bundle",
        reports=reports,
        members=member_states,
        overall_status="failed" if failed else status,
        error=error,
    )


async def _discard_bundle_version(
    manager: Any,
    store: ExtensionInstallState,
    spec: BundleSpec,
) -> None:
    """Remove one failed bundle version and its copy without touching other versions."""

    _cancel_retry(f"{spec.bundle_id}@{spec.version}")
    await asyncio.to_thread(store.remove_bundle_members, spec.bundle_id, spec.version)
    await asyncio.to_thread(store.remove_bundle, spec.bundle_id, spec.version)
    await asyncio.to_thread(
        _remove_directory, bundle_version_dir(manager.install_dir, spec.bundle_id, spec.version),
    )
    bundle_dir = Path(manager.install_dir) / spec.bundle_id
    if bundle_dir.is_dir() and not any(bundle_dir.iterdir()):
        await asyncio.to_thread(_remove_directory, bundle_dir)


async def _remove_stale_members(
    manager: Any,
    store: ExtensionInstallState,
    spec: BundleSpec,
) -> None:
    """Drop member instances that the reinstalled version no longer declares."""

    current = store.get_bundle(spec.bundle_id, spec.version)
    if current is None:
        return
    keep = {member.package_id for member in spec.members}
    for member in current.member_records:
        if member.package_id in keep:
            continue
        if member.active and member.domain == DOMAIN_AGENT_SERVER:
            try:
                await manager.disable_version(member.package_id, member.version)
            except Exception:  # noqa: BLE001 - removal must continue
                logger.warning(
                    "[ExtensionsV2] stale member %s could not be disabled",
                    member.package_id,
                    exc_info=True,
                )
        unregister = getattr(manager, "unregister_managed_root", None)
        if unregister is not None and member.root:
            await asyncio.to_thread(
                unregister, member.package_id, member.version, root=Path(member.root),
            )
        await asyncio.to_thread(
            store.remove_bundle_member, spec.bundle_id, spec.version, member.package_id,
        )


async def _activate_bundle_member(
    manager: Any,
    store: ExtensionInstallState,
    spec: BundleSpec,
    member: BundleMember,
    member_root: Path,
    *,
    timeout: float,
    preempt: bool,
    require_all_members: bool = False,
) -> tuple[Any, bool] | None:
    """Activate, stand by or defer one member according to the package-id claim."""

    package_id = member.package_id
    if not member.enable:
        # The member remains in the bundle projection but no activation was attempted.
        return None, True
    claim = store.active_instance(package_id)
    exact_active = (
        claim is not None
        and claim.kind == "bundle"
        and claim.bundle_id == spec.bundle_id
        and claim.bundle_version == spec.version
        and claim.version == member.version
    )
    if exact_active:
        await asyncio.to_thread(
            store.mark_bundle_member, spec.bundle_id, spec.version, package_id,
            enabled=True, active=True, status="active", root=str(member_root),
        )
        return _success_report(package_id), True
    same_owner = claim is not None and claim.kind == "bundle" and claim.bundle_id == spec.bundle_id
    same_identity = claim is not None and claim.version == member.version
    other_owner_active = claim is not None and not same_owner
    if other_owner_active and same_identity and not preempt:
        await asyncio.to_thread(
            store.mark_bundle_member, spec.bundle_id, spec.version, package_id,
            enabled=True, active=False, status="standby", root=str(member_root),
        )
        return _success_report(package_id), True

    dependency_state = _dependency_state(member.requires, store)
    if dependency_state == "waiting":
        await asyncio.to_thread(
            store.mark_bundle_member, spec.bundle_id, spec.version, package_id,
            enabled=True, active=False, status="pending", root=str(member_root),
        )
        return None
    if dependency_state == "failed":
        await asyncio.to_thread(
            store.mark_bundle_member, spec.bundle_id, spec.version, package_id,
            enabled=False, active=False, status="failed", root=str(member_root),
            error="dependency not met",
        )
        await _emit_outcome(spec, member, False, "dependency not met")
        return _failure_report(package_id, "dependency not met"), False

    if member.domain == DOMAIN_AGENT_SERVER:
        if claim is not None and claim.version == member.version and not exact_active:
            # Same id and version but a different root (another bundle version or
            # standalone copy): Core would short-circuit on the version alone.
            try:
                await manager.disable_version(package_id, member.version)
            except Exception:  # noqa: BLE001 - the target load decides the result
                logger.warning(
                    "[ExtensionsV2] old instance %s@%s could not be released",
                    package_id,
                    member.version,
                    exc_info=True,
                )
        register = getattr(manager, "register_managed_root", None)
        try:
            if register is not None:
                await asyncio.to_thread(register, package_id, member.version, member_root)
            report = await manager.enable_version(
                package_id, member.version, skip_dependencies=True,
            )
        except Exception as exc:  # noqa: BLE001 - report one member, keep the manager alive
            logger.warning("[ExtensionsV2] bundle member %s failed to load", package_id, exc_info=True)
            report = _failure_report(package_id, f"load failed: {exc}")
        ok = getattr(report, "status", "") == "SUCCESS"
    else:
        report = _success_report(package_id)
        ok = True

    if not ok:
        error = _report_error(report)
        await asyncio.to_thread(
            store.mark_bundle_member, spec.bundle_id, spec.version, package_id,
            enabled=True, active=False, status="failed", root=str(member_root), error=error,
        )
        await _emit_outcome(spec, member, False, error)
        return report, False

    await asyncio.to_thread(
        store.switch_active_instance,
        ActiveInstance(
            package_id=package_id,
            version=member.version,
            kind="bundle",
            bundle_id=spec.bundle_id,
            bundle_version=spec.version,
            root=str(member_root),
        ),
    )
    await asyncio.to_thread(
        store.mark_bundle_member, spec.bundle_id, spec.version, package_id,
        enabled=True, active=True,
        status="active" if member.domain == DOMAIN_AGENT_SERVER else "pending",
        root=str(member_root),
    )
    if member.domain == DOMAIN_AGENT_SERVER:
        await _emit_outcome(spec, member, True, "")
        return report, True
    if require_all_members:
        return await _wait_gateway_member(store, spec, member, timeout)
    return report, True


async def _wait_gateway_member(
    store: ExtensionInstallState,
    spec: BundleSpec,
    member: BundleMember,
    timeout: float,
) -> tuple[Any, bool]:
    """Wait for the Gateway host to report one member's load result."""

    package_id = member.package_id
    deadline = time.monotonic() + min(max(timeout, 0.1), _GATEWAY_MEMBER_TIMEOUT)
    while time.monotonic() < deadline:
        record = store.get_bundle_member(spec.bundle_id, spec.version, package_id)
        if record is None:
            # A concurrent replacement of the shared state can look like a
            # missing member on Windows. Confirm once before rolling back.
            await asyncio.sleep(min(_GATEWAY_MEMBER_POLL, max(0.0, deadline - time.monotonic())))
            record = store.get_bundle_member(spec.bundle_id, spec.version, package_id)
            if record is None:
                break
        if record.active and record.status == "active":
            return _success_report(package_id), True
        if record.status == "failed":
            return _failure_report(package_id, record.error or "member load failed"), False
        if record.status == "standby":
            # Another instance took the claim for the same id while waiting;
            # the soft standby record keeps this member loadable later.
            return _success_report(package_id), True
        await asyncio.sleep(_GATEWAY_MEMBER_POLL)
    error = "Gateway did not load the member in time"
    await asyncio.to_thread(
        store.disable_instance,
        package_id,
        kind="bundle",
        bundle_id=spec.bundle_id,
        bundle_version=spec.version,
        version=member.version,
    )
    await asyncio.to_thread(
        store.mark_bundle_member, spec.bundle_id, spec.version, package_id,
        enabled=False, active=False, status="failed", error=error,
    )
    await _emit_outcome(spec, member, False, error)
    return _failure_report(package_id, error), False


def _load_failure_message(error: str) -> str:
    """Unwrap the Core status template so the reason reads as one sentence."""

    prefix = "extension load failed, reason="
    if not error.startswith(prefix):
        return error
    reason = error[len(prefix):].strip()
    if len(reason) >= 2 and reason[0] == reason[-1] and reason[0] in {"'", '"'}:
        reason = reason[1:-1]
    return reason or error


async def _wait_gateway_package(
    store: ExtensionInstallState,
    package_id: str,
    version: str,
    timeout: float,
) -> str:
    """Wait for the Gateway host to load one standalone copy.

    Returns the failure message, or ``""`` when the copy loaded or the wait
    timed out; a slow Gateway keeps the pending result instead of a failure.
    """

    deadline = time.monotonic() + min(max(timeout, 0.1), _GATEWAY_MEMBER_TIMEOUT)
    while time.monotonic() < deadline:
        record = store.get(package_id, version)
        if record is not None:
            if record.active and record.status == "active":
                return ""
            if record.status in {"failed", "disabled", "uninstalling"}:
                error = record.error or f"{package_id} {version} did not load"
                return _load_failure_message(error)
        await asyncio.sleep(_GATEWAY_MEMBER_POLL)
    return ""


async def _discard_failed_standalone(
    manager: Any,
    store: ExtensionInstallState,
    package_id: str,
    version: str,
) -> None:
    """Remove a first install that could not load instead of leaving it installed."""

    target = Path(manager.install_dir) / package_id / version
    await asyncio.to_thread(_remove_tree, target)
    if target.exists():
        logger.warning(
            "[ExtensionsV2] failed copy %s@%s could not be removed", package_id, version,
        )
        return
    await asyncio.to_thread(store.remove, package_id, version)
    package_dir = target.parent
    if package_dir.is_dir() and not any(package_dir.iterdir()):
        await asyncio.to_thread(_remove_directory, package_dir)


def _is_installed_copy(
    record: ExtensionInstallRecord, domain: str, root: Path, target: Path,
) -> bool:
    """Match the requested source to the registered copy in the managed directory."""
    if record.domain != domain or not record.install_path:
        return False
    return root.resolve() == target.resolve() == Path(record.install_path).resolve()


async def _install_single(
    manager: Any,
    store: ExtensionInstallState,
    root: Path,
    manifest: Manifest,
    *,
    origin: str,
    asset_id: str,
    timeout: float,
    reject_installed: bool,
    require_all_members: bool = False,
    resume: bool = False,
) -> ContainerOutcome:
    package_id = manifest.package_id
    version = manifest.version
    domain = (manifest.domain or "").strip().lower()
    if domain not in _STANDALONE_DOMAINS:
        raise ExtensionFailure(
            StatusCode.EXTENSION_DOMAIN_MISMATCH,
            reason=f"unsupported package domain: {domain}",
        )
    if manifest.enable and domain == DOMAIN_GATEWAY:
        # AgentServer copies go through Core's resolve step, which applies the
        # same rule; Gateway copies skip it and would otherwise load unchecked.
        _ensure_host_requirement(package_id, manifest.requires_host)
    requires = tuple((item.package_id, item.version) for item in manifest.requires_packages)
    if manifest.enable:
        _reject_single_cycle(package_id, requires, store, Path(manager.install_dir))
    if store.get_bundle(package_id) is not None:
        raise ExtensionFailure(
            StatusCode.EXTENSION_PACKAGE_EXISTS,
            package_id=package_id,
            display_name=package_id,
        )
    _reject_domain_conflict(store, package_id, domain)
    digest = await asyncio.to_thread(_package_digest, root)
    target = Path(manager.install_dir) / package_id / version
    record = store.get(package_id, version)
    if record is not None and _is_installed_copy(record, domain, root, target):
        # The installed copy may have been edited or had its enable flag
        # changed. Preserve the original fingerprint, including an unknown one.
        digest = record.digest
    else:
        await asyncio.to_thread(
            _reject_digest_conflict, store, package_id, version, digest,
            webui_source=root if domain == DOMAIN_WEBUI else None, target=target,
        )

    claim = store.active_instance(package_id)
    same_owner = claim is not None and claim.kind == "standalone"
    same_version_standalone = (
        claim is not None
        and claim.kind == "standalone"
        and claim.version == version
    )
    if same_version_standalone and target.is_dir():
        # The Gateway can claim the version before its runtime has loaded it.
        if not reject_installed and record is not None and is_active_record(record):
            report = _success_report(package_id)
        else:
            report = ActivationReport(
                "",
                package_id,
                "install",
                "FAILED",
                None,
                None,
                operation_error(
                    StatusCode.EXTENSION_PACKAGE_EXISTS,
                    package_id=package_id,
                    display_name=manifest.display_name or package_id,
                ),
            )
        return ContainerOutcome(
            container_id=package_id,
            version=version,
            kind="package",
            reports=[report],
            members=[_standalone_member_state(store, package_id, version, domain)],
            overall_status="enabled",
        )
    same_version = claim is not None and claim.version == version
    if not same_owner and same_version and manifest.enable:
        # An identical version owned by another instance stays a soft standby
        # record: the copy is installed and enabled but never loaded twice.
        await _store_standby_single(
            manager, store, root, package_id, version,
            domain=domain, origin=origin, asset_id=asset_id, digest=digest,
        )
        return ContainerOutcome(
            container_id=package_id,
            version=version,
            kind="package",
            reports=[_success_report(package_id)],
            members=[_standalone_member_state(store, package_id, version, domain)],
            overall_status="partial",
        )

    if not manifest.enable and domain != DOMAIN_WEBUI:
        await _store_standby_single(
            manager, store, root, package_id, version,
            domain=domain, origin=origin, asset_id=asset_id, status="disabled", digest=digest,
        )
        await asyncio.to_thread(store.mark, package_id, version=version, enabled=False,
                                active=False, status="disabled")
        return ContainerOutcome(
            container_id=package_id, version=version, kind="package",
            reports=[_success_report(package_id)],
            members=[_standalone_member_state(store, package_id, version, domain)],
            overall_status="disabled",
        )

    enabled = manifest.enable or (domain == DOMAIN_WEBUI and record is not None and not resume)
    check_dependencies = _webui_dependency_state if domain == DOMAIN_WEBUI else _dependency_state
    state = check_dependencies(requires, store) if enabled else "ready"
    if state == "failed":
        raise ExtensionFailure(
            StatusCode.EXTENSION_DEPENDENCY_NOT_MET,
            package_id=package_id,
            reason="dependency not met",
        )
    if domain == DOMAIN_WEBUI:
        pending = state == "waiting"
        outcome = await run_file_operation(partial(
            _install_webui, manager, store, root, manifest,
            origin=origin, asset_id=asset_id, digest=digest, enabled=enabled, pending=pending,
        ))
        if pending:
            _schedule_single_retry(manager, package_id, version, requires, timeout)
        return outcome
    if state == "waiting":
        await _store_standby_single(
            manager, store, root, package_id, version,
            domain=domain, origin=origin, asset_id=asset_id, status="pending", digest=digest,
        )
        if domain == DOMAIN_AGENT_SERVER:
            _schedule_single_retry(manager, package_id, version, requires, timeout)
        else:
            # The Gateway owns this runtime; publish the claim and let its own
            # retry load the package once the dependency becomes active.
            await asyncio.to_thread(
                store.switch_active_instance,
                ActiveInstance(package_id=package_id, version=version, kind="standalone"),
            )
            await asyncio.to_thread(
                store.mark, package_id, version=version, status="pending",
            )
        return ContainerOutcome(
            container_id=package_id,
            version=version,
            kind="package",
            reports=[],
            members=[_standalone_member_state(store, package_id, version, domain)],
            overall_status="pending",
        )

    if domain == DOMAIN_AGENT_SERVER:
        if claim is not None and claim.kind != "standalone" and claim.version == version:
            try:
                await manager.disable_version(package_id, version)
            except Exception:  # noqa: BLE001 - the target load decides the result
                logger.warning(
                    "[ExtensionsV2] old instance %s@%s could not be released",
                    package_id,
                    version,
                    exc_info=True,
                )
        unregister = getattr(manager, "unregister_managed_root", None)
        if unregister is not None:
            await asyncio.to_thread(unregister, package_id, version)
        reports = []
        if target.is_dir():
            accept = getattr(manager, "accept_version", None)
            if accept is not None:
                await asyncio.to_thread(accept, package_id, version)
            reports = [await manager.enable_version(package_id, version)]
        else:
            if resume and hasattr(manager, "install_preflighted_source"):
                reports = list(await manager.install_preflighted_source(root))
            else:
                reports = list(await manager.install([root]))
        ok = bool(reports) and getattr(reports[0], "status", "") == "SUCCESS"
        if not ok:
            await asyncio.to_thread(
                _mark_failed, store, package_id, version,
                _report_error(reports[0]) if reports else "no report",
            )
            return ContainerOutcome(
                container_id=package_id,
                version=version,
                kind="package",
                reports=reports,
                members=[_standalone_member_state(store, package_id, version, domain)],
                overall_status="failed",
                error="member load failed",
            )
    else:
        previous_claim = claim
        await _store_standby_single(
            manager, store, root, package_id, version,
            domain=domain, origin=origin, asset_id=asset_id, status="pending", digest=digest,
        )
        reports = [_success_report(package_id)]
        await asyncio.to_thread(
            store.switch_active_instance,
            ActiveInstance(package_id=package_id, version=version, kind="standalone"),
        )
        await asyncio.to_thread(
            store.mark, package_id, version=version, status="pending",
        )
        overall = "pending"
        if require_all_members:
            # The Gateway loads this copy in its own process; wait for the
            # result so a version that cannot load is not reported as enabled.
            error = await _wait_gateway_package(store, package_id, version, timeout)
            if error:
                member_state = _standalone_member_state(store, package_id, version, domain)
                if previous_claim is not None:
                    await asyncio.to_thread(store.switch_active_instance, previous_claim)
                elif not any(
                    record.package_id == package_id and record.version != version
                    for record in store.packages()
                ):
                    # A failing first install must not stay behind as an
                    # installed plugin the detail page cannot reload.
                    await _discard_failed_standalone(manager, store, package_id, version)
                return ContainerOutcome(
                    container_id=package_id,
                    version=version,
                    kind="package",
                    reports=[_failure_report(package_id, error)],
                    members=[member_state],
                    overall_status="failed",
                    error=error,
                )
            record = store.get(package_id, version)
            if record is not None and record.status == "active":
                overall = "enabled"
        return ContainerOutcome(
            container_id=package_id,
            version=version,
            kind="package",
            reports=reports,
            members=[_standalone_member_state(store, package_id, version, domain)],
            overall_status=overall,
        )

    await asyncio.to_thread(
        _activate_single, store, package_id, version,
        domain=domain, origin=origin, asset_id=asset_id,
        install_path=str(target), digest=digest,
    )
    return ContainerOutcome(
        container_id=package_id,
        version=version,
        kind="package",
        reports=reports,
        members=[_standalone_member_state(store, package_id, version, domain)],
        overall_status="enabled" if domain == DOMAIN_AGENT_SERVER else "pending",
    )


def _webui_publisher():
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager

    from jiuwenswarm.common.paths import get_user_workspace_dir

    return WebUIPackageManager(get_user_workspace_dir())


def webui_host_version() -> str | None:
    """Check against the same version used when committing the browser release."""
    return _webui_publisher().host_version


def _validate_webui(root: Path) -> None:
    try:
        _webui_publisher().validate_source(root)
    except (OSError, ValueError) as exc:
        raise ExtensionFailure(StatusCode.EXTENSION_MANIFEST_INVALID, reason=str(exc)) from exc


def webui_snapshot(store: ExtensionInstallState) -> ExtensionInstallState:
    """Use startup's switch and commit rules for a single WebUI query or retry."""
    data = store.shared.read()
    if data.get("schema_version") != STATE_VERSION:
        return store
    snapshot = ExtensionInstallState(store.path)
    snapshot.shared = WebUISelectionState(store.path, data)
    return snapshot


def is_active_record(record: ExtensionInstallRecord) -> bool:
    """Distinguish a loaded copy from a provisional startup selection."""
    return record.active and record.enabled and record.status == "active"


def matches_webui_copy(item: ExtensionInstallRecord, package_id: str | None, version: str = "") -> bool:
    """Match WebUI copies, with None selecting all IDs and an empty version selecting all versions."""
    if item.domain != DOMAIN_WEBUI or (package_id is not None and item.package_id != package_id):
        return False
    return not version or item.version == version


def webui_switch_target(store: ExtensionInstallState, package_id: str) -> ExtensionInstallRecord | None:
    """Use the same version for the enable trial and the actual switch."""
    if store.shared.read().get("schema_version") == STATE_VERSION:
        return store.get(package_id)
    copies = (item for item in store.packages() if matches_webui_copy(item, package_id))
    return max(copies, key=lambda item: (item.active, item.installed_at), default=None)


def _webui_install_order(records: Iterable[ExtensionInstallRecord]) -> list[str]:
    """Order IDs by their first recorded install; unrecorded discoveries come last."""
    ordered = sorted(records, key=lambda item: (not item.installed_at, item.installed_at, item.package_id))
    return list(dict.fromkeys(item.package_id for item in ordered))


def _builtin_webui(data: Mapping[str, Any]) -> dict[str, ExtensionInstallRecord]:
    """Project WebUI roots for the publisher only. Never write these rows into user records."""
    return {
        item["package_id"]: ExtensionInstallRecord(
            item["package_id"], item["version"], "preset", domain=DOMAIN_WEBUI, install_path=str(root),
        )
        for root, item in builtin_members(data) if item["domain"] == DOMAIN_WEBUI
    }


def _webui_dependency_state(
    requires: Sequence[tuple[str, str]], store: ExtensionInstallState,
) -> Literal["ready", "waiting", "failed"]:
    """Only a selected WebUI provider currently loading can justify a background wait."""
    if not requires:
        return "ready"
    providers = {
        item.package_id: item for item in store.packages()
        if item.domain == DOMAIN_WEBUI and item.active and item.enabled
    }
    providers.update(_builtin_webui(store.shared.read()))
    waiting = False
    for package_id, spec in requires:
        item = providers.get(package_id)
        if not item or not _matches_dependency(item.version, spec):
            return "failed"
        if item.status == "pending":
            waiting = True
        elif item.status != "active":
            return "failed"
    return "waiting" if waiting else "ready"


def _publish_webui(
    store: ExtensionInstallState, record: ExtensionInstallRecord, operation: str,
    commit: Callable[[Sequence[ExtensionInstallRecord]], None], *, uninstall_version: str = "",
) -> None:
    from jiuwenswarm.extensions_v2.management.webui_package_manager import (
        PreparedWebUIPackage,
        WebUIPackageError,
        prepare_webui_package,
    )

    target = record.package_id
    data = store.shared.read()
    reserved = builtin_ids(data)
    check_ids((target,), reserved)
    records = [item for item in store.packages() if item.domain == DOMAIN_WEBUI and item.package_id not in reserved]
    records.extend(_builtin_webui(data).values())
    if operation == "uninstall":
        records = [item for item in records if not matches_webui_copy(item, target, uninstall_version)]
    selected = {item.package_id: item for item in records if is_active_record(item)}
    requires_target = operation in {"install", "enable", "reload"}
    if requires_target:
        selected[target] = record
    elif operation == "disable" and selected.get(target) == record:
        selected.pop(target, None)

    try:
        prepared: dict[str, PreparedWebUIPackage] = {}
        failures: dict[str, str] = {}
        for package_id, item in selected.items():
            try:
                package = prepare_webui_package(Path(item.install_path))
                manifest = package.package.manifest
                if manifest.package_id != package_id or manifest.version != item.version:
                    raise WebUIPackageError("WebUI selected root does not match the V2 record")
                prepared[package_id] = package
            except (ExtensionFailure, OSError, ValueError) as exc:
                if package_id in reserved or (requires_target and package_id == target):
                    raise
                failures[package_id] = exc.message if isinstance(exc, ExtensionFailure) else str(exc)

        # Follow dependencies of broken copies only. The ordinary resolver still
        # rejects invalid selections caused by the requested operation itself.
        dependents: dict[str, list[str]] = defaultdict(list)
        for package_id, package in prepared.items():
            for requirement in package.package.manifest.requires_packages:
                dependents[requirement.package_id].append(package_id)
        broken = deque(failures)
        while broken:
            dependency = broken.popleft()
            for package_id in dependents[dependency]:
                if package_id in failures:
                    continue
                reason = f"WebUI dependency {dependency} could not be published"
                if requires_target and package_id == target:
                    raise ExtensionFailure(
                        StatusCode.EXTENSION_DEPENDENCY_NOT_MET, package_id=target, reason=reason,
                    )
                failures[package_id] = reason
                broken.append(package_id)

        updates = tuple(
            replace(selected[package_id], active=False, status="failed", error=reason)
            for package_id, reason in failures.items()
        )
        for package_id in failures:
            prepared.pop(package_id, None)
        # Only removing the active copy can break a live consumer. Keep a
        # standby uninstall independent of the other version still serving it.
        if operation in {"disable", "uninstall"} and target not in selected:
            for consumer in dependents[target]:
                if consumer not in prepared:
                    continue
                manifest = prepared[consumer].package.manifest
                raise ExtensionFailure(
                    StatusCode.EXTENSION_PACKAGE_IN_USE, package_id=target, dependents=consumer,
                    dependent_name=manifest.display_name, dependent_name_en=manifest.display_name_en,
                )
        _webui_publisher().publish_prepared(
            prepared, commit=lambda: commit(updates), installed=_webui_install_order(records),
            reactivate=target if operation == "reload" else None,
        )
    except (OSError, ValueError) as exc:
        raise ExtensionFailure(StatusCode.EXTENSION_LOAD_FAILED, reason=str(exc)) from exc

    for item in updates:
        logger.warning("[ExtensionsV2] could not publish %s@%s: %s", item.package_id, item.version, item.error)


def _read_startup_manifests(
    package_store: PackageManager, selected: Sequence[Path], failures: dict[Path, str],
) -> list[tuple[Path, Manifest]]:
    manifests = []
    for root in selected:
        try:
            package_store.require_managed_root(root)
            manifests.append((root, package_store.read_manifest(root)))
        except ExtensionFailure:
            failures[root] = "Cannot read WebUI package manifest"
            logger.warning("Cannot read WebUI package %s", root, exc_info=True)
    return manifests


async def load_webui_installed(
    install_dir: Path, roots: Sequence[tuple[Path, Manifest]] | None, backend_ids: set[str], *, recovery_dir: Path,
) -> list[ActivationReport]:
    """Publish the WebUI part of the V2 startup snapshot without importing code."""
    if is_enterprise():
        return []
    async with _WEBUI_LIFECYCLE:
        while True:
            try:
                return await run_file_operation(partial(
                    _load_webui_installed, install_dir, roots, backend_ids, recovery_dir,
                ))
            except WebUISelectionChanged:
                # Re-read the winning installation inside the publication lifecycle.
                continue


def _load_webui_installed(
    install_dir: Path, roots: Sequence[tuple[Path, Manifest]] | None, backend_ids: set[str], recovery_dir: Path,
) -> list[ActivationReport]:
    from jiuwenswarm.extensions_v2.management.webui_package_manager import (
        PreparedWebUIPackage,
        WebUIPackageError,
        prepare_webui_package,
    )

    publisher = _webui_publisher()
    store = ExtensionInstallState.for_install_dir(install_dir)
    package_store = PackageManager(install_dir, domain=DOMAIN_WEBUI)
    startup = roots is None
    data = store.shared.read()
    reserved = builtin_ids(data)
    builtin = _builtin_webui(data)
    for item in builtin.values():
        package_store.register_managed_root(
            item.package_id, item.version, Path(item.install_path), read_only_store=Path(data["builtin_install_dir"]),
        )
    failures: dict[Path, str] = {}
    if roots is None:
        policy = PreparedPackages(install_dir)
        selected = select_webui_roots(policy, data)
        package_store.switches = policy
        store.shared = policy.state
        # A rejected switch participates in version selection as off, but is not a user disable.
        invalid_switches = {
            install_dir / row["package_id"] / row["version"] for row in data.get("packages", ())
            if row.get("domain") == DOMAIN_WEBUI and not isinstance(row.get("enabled"), bool)
        }
        for root in invalid_switches.intersection(selected):
            failures[root] = "Invalid WebUI package switch"
        roots = _read_startup_manifests(package_store, selected, failures)
    stored = [item for item in store.packages() if item.package_id not in reserved]
    existing = {(item.package_id, item.version): item for item in stored if item.domain == DOMAIN_WEBUI}
    legacy_enabled = legacy_webui_enabled(stored) if not startup else None
    backend_ids = backend_ids | {item.package_id for item in stored if item.domain and item.domain != DOMAIN_WEBUI}
    # A copy outside the selected version set is still an installed copy.
    discovered = existing.copy() if startup else {}
    candidates: dict[str, list[Manifest]] = defaultdict(list)
    reports = []
    for root, manifest in roots:
        package_id, version = manifest.package_id, manifest.version
        try:
            if package_id in builtin:
                expected = Path(builtin[package_id].install_path)
            else:
                # Prepared roots already exclude reserved IDs. A selected copy claiming
                # one during discovery changed identity and must fail under its original ID.
                if package_id in reserved and not startup:
                    continue
                if package_id in reserved or package_id in backend_ids or store.get_bundle(package_id) is not None:
                    raise ExtensionFailure(StatusCode.EXTENSION_DUPLICATE_PACKAGE_ID, package_id=package_id)
                _reject_domain_conflict(store, package_id, DOMAIN_WEBUI)
                expected = install_dir / package_id / version
            if not startup:
                package_store.require_managed_root(root)
            package_store.validate_manifest(manifest)
            if root != expected or manifest.is_bundle:
                raise ExtensionFailure(
                    StatusCode.EXTENSION_MANIFEST_INVALID, reason="WebUI manifest does not match its V2 install path",
                )
        except ExtensionFailure as exc:
            # A changed manifest may no longer name the copy that was selected.
            if startup and root.parent.parent == install_dir:
                failures[root] = exc.message
            else:
                reports.append(_failure_report(package_id, exc.message))
            logger.warning("[ExtensionsV2] cannot discover %s@%s: %s", package_id, version, exc.message)
            continue

        record = existing.get((package_id, version))
        if data.get("schema_version") == STATE_VERSION and not record and package_id not in builtin:
            # A concurrent uninstall may have retired a root since the Web process read its snapshot.
            continue
        discovered[package_id, version] = record or ExtensionInstallRecord(
            package_id=package_id, version=version, domain=DOMAIN_WEBUI, origin="user", install_path=str(root),
            enabled=manifest.enable, active=False,
        )
        if legacy_enabled is not None:
            if package_id not in builtin and not legacy_enabled(manifest):
                continue
            manifest = replace(manifest, enable=True)
        candidates[package_id].append(manifest)

    selection = select_webui(install_dir, data, tuple(discovered.values()), publisher.host_version, starting=True)
    for package_id in selection.blocked:
        candidates.pop(package_id, None)
    plan = webui_startup_plan([item for versions in candidates.values() for item in versions], publisher.host_version)
    updates: dict[tuple[str, str], ExtensionInstallRecord] = {}
    prepared: dict[str, PreparedWebUIPackage] = {}

    for key, record in discovered.items():
        if record.package_id not in selection.blocked:
            continue
        if selection.roots.get(record.package_id) == Path(record.install_path):
            updates[key] = replace(record, active=False, enabled=True, status="pending", error="")

    def fail(record: ExtensionInstallRecord, message: str) -> None:
        updates[record.package_id, record.version] = replace(
            record, active=False, status="failed", error=message,
        )
        logger.warning("[ExtensionsV2] could not publish %s@%s: %s", record.package_id, record.version, message)
        reports.append(_failure_report(record.package_id, message))

    for rejection in plan.rejected:
        manifest = max(candidates[rejection.package_id], key=lambda item: parse_version(item.version))
        record = discovered[manifest.package_id, manifest.version]
        fail(record, rejection.error.message)

    for manifest in plan.ordered:
        package_id = manifest.package_id
        key = package_id, manifest.version
        try:
            if any(dep.package_id not in prepared for dep in manifest.requires_packages):
                raise WebUIPackageError("A WebUI dependency could not be prepared")
            if package_id in builtin:
                root = Path(builtin[package_id].install_path)
            else:
                root = install_dir / package_id / manifest.version
            digest = _package_digest(root)
            item = prepare_webui_package(root)
            if replace(item.package.manifest, enable=True) != manifest:
                raise WebUIPackageError("WebUI manifest changed after startup discovery")
        except (ExtensionFailure, OSError, ValueError) as exc:
            message = exc.message if isinstance(exc, ExtensionFailure) else str(exc)
            fail(discovered[key], message)
            continue
        prepared[package_id] = item
        updates[key] = replace(
            discovered[key], install_path=str(root), digest=digest,
            active=True, enabled=True, status="active", error="",
        )

    for key, record in existing.items():
        if key in updates:
            continue
        # Installation preparation marks new selections pending before their first validation.
        failure = failures.get(install_dir / record.package_id / record.version)
        if failure and (record.active or record.status in {"pending", "active", "failed"}):
            fail(record, failure)
            continue
        if record.status == "pending" and key in discovered:
            continue
        if record.package_id in prepared and (record.active or record.enabled):
            updates[key] = _retired(record)
        elif record.active:
            fail(record, "The active WebUI package was not found in the startup selection")
    for key, record in discovered.items():
        if key not in existing and key not in updates:
            updates[key] = replace(record, enabled=False, active=False, status="disabled")

    if startup:
        # Even an empty release must clear malformed claims: the management reader
        # defaults a missing active flag to True, including on a disabled copy.
        for row in data.get("packages", ()):
            if row.get("domain") == DOMAIN_WEBUI and not isinstance(row.get("active"), bool):
                key = row["package_id"], row["version"]
                if key in existing:
                    updates.setdefault(key, existing[key])

    def commit() -> None:
        if not startup:
            current = {
                (item.package_id, item.version): item for item in store.packages()
                if item.domain == DOMAIN_WEBUI and item.package_id not in reserved
            }
            if current != existing:
                raise ValueError("The WebUI selection changed during startup publication")
        changes = tuple(row for row in updates.values() if row.package_id not in reserved)
        if startup and not changes:
            # Even an empty release must not displace a concurrent install.
            store.shared.update(lambda _: False)
        else:
            store.upsert_many(changes)

    try:
        publisher.publish_prepared(prepared, commit=commit, installed=_webui_install_order(discovered.values()))
    except WebUISelectionChanged:
        raise
    except Exception as exc:  # noqa: BLE001 - publication failure must not prevent backend startup
        logger.exception("[ExtensionsV2] could not commit the WebUI startup publication")
        reports.extend(_failure_report(package_id, str(exc)) for package_id in prepared)
    else:
        resumed = []
        for package_id, item in prepared.items():
            report = _success_report(package_id)
            reports.append(report)
            previous = existing.get((package_id, item.package.manifest.version))
            if previous is not None and previous.status == "pending":
                resumed.append(report)
        _record_recovery_change(install_dir, recovery_dir, "install", resumed)
    return reports


def _install_webui(
    manager: Any, store: ExtensionInstallState, root: Path,
    manifest: Manifest, *, origin: str, asset_id: str, digest: str, enabled: bool, pending: bool,
) -> ContainerOutcome:
    _validate_webui(root)
    package_id, version = manifest.package_id, manifest.version
    package_store = PackageManager(Path(manager.install_dir), domain=DOMAIN_WEBUI)
    # The source may omit enable. Preserve its bytes even while the package waits
    # for publication; browser switches are persisted in the install record.
    package_store.switches = PreparedPackages(manager.install_dir)
    target = package_store.version_dir(package_id, version)
    current = store.get(package_id, version)
    if current is not None and current.active:
        raise ExtensionFailure(
            StatusCode.EXTENSION_PACKAGE_EXISTS, package_id=package_id, display_name=package_id,
        )
    copied = not target.is_dir()
    if copied:
        target = package_store.copy_into_store(root, manifest)
    record = ExtensionInstallRecord(
        package_id=package_id, version=version, domain=DOMAIN_WEBUI, origin=origin,
        asset_id=asset_id, install_path=str(target), digest=digest,
    )
    try:
        if pending:
            store.upsert(replace(record, active=False, enabled=True, status="pending"))
            reports = []
            overall_status = "pending"
        else:
            reports = _finish_webui_install(manager, store, record, enabled=enabled)
            overall_status = "enabled" if enabled else "disabled"
    except BaseException:
        if copied:
            package_store.remove_installed(package_id, version, missing_ok=True)
        raise
    return ContainerOutcome(
        package_id, version, "package", reports,
        [_standalone_member_state(store, package_id, version, DOMAIN_WEBUI)],
        overall_status, webui_published=enabled and not pending,
    )


def _finish_webui_install(
    manager: Any, store: ExtensionInstallState, record: ExtensionInstallRecord, *, enabled: bool,
    operation: str = "install",
) -> list[ActivationReport]:
    """Commit an install from its existing copy when it no longer needs to wait."""
    if enabled:
        if _webui_dependency_state(_requirements(Path(record.install_path)), store) != "ready":
            raise ExtensionFailure(
                StatusCode.EXTENSION_DEPENDENCY_NOT_MET, package_id=record.package_id, reason="dependency not met",
            )
        _publish_webui(store, record, operation, lambda updates: store.activate_with_updates(record, updates))
    else:
        store.upsert(replace(record, active=False, enabled=False, status="disabled"))
    reports = [_success_report(record.package_id)]
    _record_recovery_change(manager.install_dir, manager.report_path.parent, operation, reports)
    return reports


@dataclass(frozen=True)
class _PendingWebUIEnable:
    version: str
    requires: tuple[tuple[str, str], ...]


async def apply_webui_action(
    manager: Any, store: ExtensionInstallState, package_id: str, operation: str, version: str = "",
) -> dict[str, Any]:
    """Apply an existing V2 management action to the WebUI domain."""
    async with _WEBUI_LIFECYCLE:
        result = await run_file_operation(partial(
            _apply_webui_action, manager, store, package_id, operation, version,
        ))
        if isinstance(result, _PendingWebUIEnable):
            _schedule_single_retry(
                manager, package_id, result.version, result.requires, _retry_timeout(), operation="enable",
            )
            return {"reports": []}
    reports, published = result
    if published:
        await notify_ui([package_id], domain=DOMAIN_WEBUI)
    return {"reports": reports}


def _apply_webui_action(
    manager: Any, store: ExtensionInstallState,
    package_id: str, operation: str, version: str,
) -> tuple[list[ActivationReport], bool] | _PendingWebUIEnable:
    if operation in {"enable", "disable"} and not version:
        record = webui_switch_target(store, package_id)
    else:
        record = store.get(package_id, version)
    if record is None or record.domain != DOMAIN_WEBUI:
        raise ExtensionFailure(StatusCode.EXTENSION_LOAD_FAILED, reason="WebUI version is not installed")
    reports = [ActivationReport("", package_id, operation, "SUCCESS", None, None)]
    if operation == "reload" and not record.active:
        if record.status == "disabled" and not record.enabled and record_copy_exists(record, manager.install_dir):
            return reports, False
        raise ExtensionFailure(StatusCode.EXTENSION_LOAD_FAILED, reason="WebUI version is not active")
    if operation in {"enable", "reload", "install"}:
        requires = _requirements(Path(record.install_path))
        state = _webui_dependency_state(requires, store)
        if operation == "enable" and state == "waiting" and not record.active:
            _validate_webui(Path(record.install_path))
            store.upsert(replace(record, enabled=True, status="pending", error=""))
            return _PendingWebUIEnable(record.version, requires)
        if state != "ready":
            raise ExtensionFailure(
                StatusCode.EXTENSION_DEPENDENCY_NOT_MET, package_id=package_id, reason="dependency not met",
            )

        def commit_selection(updates: Sequence[ExtensionInstallRecord]) -> None:
            if operation != "reload" and not record.active:
                store.activate_with_updates(record, updates)
            else:
                store.upsert_many(updates)

        _publish_webui(store, record, operation, commit_selection)
    elif operation == "disable":
        disabled = []
        for item in store.packages():
            if not matches_webui_copy(item, package_id, version):
                continue
            pending_or_enabled = item.enabled or item.status == "pending"
            if item.version == record.version or item.active or pending_or_enabled:
                disabled.append(replace(item, active=False, enabled=False, status="disabled", error=""))
        _publish_webui(store, record, operation, lambda updates: store.upsert_many((*disabled, *updates)))
    else:
        _uninstall_webui(manager, store, record, version)
    if operation != "reload":
        _record_recovery_change(manager.install_dir, manager.report_path.parent, operation, reports)
    return reports, True


def _uninstall_webui(
    manager: Any, store: ExtensionInstallState, record: ExtensionInstallRecord, version: str,
) -> None:
    """Stage removals so the publication and managed copies can be rolled back together."""
    package_id = record.package_id
    copies = [item for item in store.packages() if matches_webui_copy(item, package_id, version)]
    package_store = PackageManager(Path(manager.install_dir))
    quarantined: list[tuple[Path, Path]] = []

    def remove(updates: Sequence[ExtensionInstallRecord]) -> None:
        try:
            for item in copies:
                original = package_store.version_dir(package_id, item.version)
                if not original.exists():
                    continue
                original = package_store.require_managed_root(original)
                staged = original.parent / f".removing-{uuid4().hex}"
                original.rename(staged)
                quarantined.append((original, staged))
            store.remove_with_updates(package_id, version, updates)
        except BaseException:
            for original, staged in reversed(quarantined):
                try:
                    staged.rename(original)
                except OSError as exc:
                    logger.error("[ExtensionsV2] could not restore %s from %s: %s", original, staged, exc)
            raise

    _publish_webui(store, record, "uninstall", remove, uninstall_version=version)
    for _, staged in quarantined:
        try:
            shutil.rmtree(staged)
        except OSError as exc:
            logger.warning("[ExtensionsV2] could not remove the uninstalled WebUI copy %s: %s", staged, exc)
    remove_empty_package_dir(Path(manager.install_dir) / package_id)


async def _store_standby_single(
    manager: Any,
    store: ExtensionInstallState,
    root: Path,
    package_id: str,
    version: str,
    *,
    domain: str,
    origin: str,
    asset_id: str,
    status: str = "standby",
    digest: str = "",
) -> None:
    """Keep an installed standalone copy without making it the active runtime."""

    target = Path(manager.install_dir) / package_id / version
    if not target.is_dir():
        opened = await asyncio.to_thread(_open_source, root)
        try:
            await asyncio.to_thread(_copy_tree, opened.root, target)
        finally:
            await asyncio.to_thread(opened.close)
    if store.shared.read().get("schema_version") != STATE_VERSION:
        await asyncio.to_thread(_write_enable_flag, target, False)
    await asyncio.to_thread(
        _seed_single, store, package_id, version,
        domain=domain, origin=origin, asset_id=asset_id,
        enabled=True, active=False, status=status,
        install_path=str(target), digest=digest,
    )
    accept = getattr(manager, "accept_version", None)
    if accept is not None:
        await asyncio.to_thread(accept, package_id, version)


def set_manifest_enable(root: Path, enabled: bool) -> None:
    """Persist the loading flag on one standalone copy."""
    _write_enable_flag(root, enabled)


def _write_enable_flag(root: Path, enabled: bool) -> None:
    manifest = Path(root) / "manifest.json"
    try:
        document = json.loads(manifest.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return
    if not isinstance(document, dict):
        return
    document["enable"] = enabled
    manifest.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")


# ── startup recovery ──────────────────────────────────────────────────────


async def recover_containers(manager: Any) -> None:
    """Reconcile container member instances with what this process actually loaded."""

    if getattr(manager, "startup_pending", False):
        return

    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    install_dir = Path(manager.install_dir)
    policy = PreparedPackages(install_dir)
    active_pairs: set[tuple[str, str]] = set()
    for record in store.bundles():
        for member in record.member_records:
            if member.active:
                active_pairs.add((member.package_id, member.version))
    for record in store.bundles():
        if bundle_blocked(record, policy.reserved):
            continue
        if not record.active:
            for member in record.member_records:
                if member.active and (member.package_id, member.version) not in active_pairs:
                    if member.domain == DOMAIN_AGENT_SERVER:
                        try:
                            await manager.disable_version(member.package_id, member.version)
                        except Exception:  # noqa: BLE001 - startup must not fail on one record
                            logger.warning(
                                "[ExtensionsV2] inactive member %s@%s could not be disabled",
                                member.package_id,
                                member.version,
                                exc_info=True,
                            )
                    await asyncio.to_thread(
                        store.disable_instance,
                        member.package_id,
                        kind="bundle",
                        bundle_id=record.bundle_id,
                        bundle_version=record.version,
                        version=member.version,
                    )
                    await asyncio.to_thread(
                        store.mark_bundle_member, record.bundle_id, record.version,
                        member.package_id, enabled=False, active=False, status="disabled",
                    )
                elif member.status != "disabled":
                    await asyncio.to_thread(
                        store.mark_bundle_member, record.bundle_id, record.version,
                        member.package_id, active=False, status="disabled",
                    )
            if record.status == "uninstalling":
                # Keep the tombstone; the Gateway releases its members and
                # deletes the copy through its own sync.
                continue
            if record.status != "disabled":
                await asyncio.to_thread(
                    store.upsert_bundle, replace(record, status="disabled", active=False),
                )
            continue
        for member in record.member_records:
            if member.domain != DOMAIN_AGENT_SERVER:
                continue
            claim = store.active_instance(member.package_id)
            # No claim at all means nothing else owns this id; the runtime copy
            # found below is this member, so it may be promoted back to active.
            owns = _claim_owns_member(claim, record, member) or claim is None
            if owns and _member_is_loaded(manager, member, record, install_dir):
                await asyncio.to_thread(
                    store.mark_bundle_member, record.bundle_id, record.version,
                    member.package_id, active=True, enabled=True, status="active", error="",
                )
            elif member.active:
                if owns:
                    await asyncio.to_thread(
                        store.mark_bundle_member, record.bundle_id, record.version,
                        member.package_id, active=False,
                        status="failed" if member.enabled else "disabled",
                        error="not loaded at startup" if member.enabled else "",
                    )
                else:
                    await asyncio.to_thread(
                        store.mark_bundle_member, record.bundle_id, record.version,
                        member.package_id, active=False,
                        status="standby" if member.enabled else "disabled",
                        error="",
                    )
        status = bundle_overall_status(record, store)
        mapped = "active" if status == "enabled" else status
        if mapped != record.status and status in _BUNDLE_ACTIVE_STATES:
            await asyncio.to_thread(
                store.upsert_bundle, replace(record, status=mapped),
            )
        members = _pending_members(store, record, install_dir)
        if members:
            _schedule_bundle_retry(
                manager,
                BundleSpec(record.bundle_id, record.version, tuple(members)),
                _retry_timeout(),
            )
    packages = await asyncio.to_thread(store.packages)
    selected = {}
    if policy.prepared and any(item.domain == DOMAIN_WEBUI and item.status == "pending" for item in packages):
        data = await asyncio.to_thread(store.shared.read)
        if not is_enterprise() and not data.get("conflicts", {}).get("startup_pending", {}).get(DOMAIN_WEBUI):
            selected = await asyncio.to_thread(selected_webui_versions, install_dir, data)
    for package in packages:
        if package.package_id in policy.reserved:
            continue
        if package.domain == DOMAIN_WEBUI:
            # The registry rechecks pending upgrades and owns conflict resolution.
            if selected.get(package.package_id) != package.version or package.status != "pending":
                continue
        if (
            package.status == "failed"
            and package.enabled
            and _active_identical_member(store, package.package_id, package.version) is not None
        ):
            # The standalone copy failed only because the identical bundle
            # member owns the id; keep it as a soft standby instead.
            await asyncio.to_thread(
                store.mark, package.package_id, version=package.version,
                active=False, enabled=True, status="standby", error="",
            )
            continue
        if (
            package.domain in {DOMAIN_AGENT_SERVER, DOMAIN_WEBUI}
            and package.enabled
            and package.status == "pending"
        ):
            root = install_dir / package.package_id / package.version
            requires = await asyncio.to_thread(_requirements, root)
            if package.domain == DOMAIN_WEBUI and not requires:
                continue
            _schedule_single_retry(manager, package.package_id, package.version, requires, _retry_timeout())


def prune_missing_records(
    store: ExtensionInstallState, install_dir: Path,
) -> None:
    """Drop ledger rows whose copies were removed outside the manager.

    A manual delete leaves the record and its active claim behind; pruning at
    startup keeps the market, the detail page and "My Extensions" on the same
    disk facts. In-flight work keeps its row: pending and uninstalling are
    written before or across the copy.
    """

    for record in store.packages():
        if record.status in {"pending", "uninstalling"}:
            continue
        if not record_copy_exists(record, install_dir):
            store.remove(record.package_id, record.version)
            logger.info(
                "[ExtensionsV2] dropped stale package record %s@%s",
                record.package_id,
                record.version,
            )
    for container in store.bundles():
        if container.status in {"pending", "uninstalling"}:
            continue
        if not bundle_copy_exists(container, install_dir):
            store.remove_bundle(container.bundle_id, container.version)
            logger.info(
                "[ExtensionsV2] dropped stale bundle record %s@%s",
                container.bundle_id,
                container.version,
            )


def register_active_managed_roots(manager: Any) -> None:
    """Register the bundle member roots that are allowed to load at startup."""

    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    prune_missing_records(store, Path(manager.install_dir))
    store.reconcile_claims()
    register = getattr(manager, "register_managed_root", None)
    if register is None:
        return
    policy = PreparedPackages(manager.install_dir)
    for record in store.bundles():
        if not record.active or bundle_blocked(record, policy.reserved):
            continue
        for member in record.member_records:
            if member.domain not in _KNOWN_DOMAINS or not member.active:
                continue
            claim = store.active_instance(member.package_id)
            if not _claim_owns_member(claim, record, member):
                continue
            root = Path(member.root) if member.root else (
                bundle_version_dir(manager.install_dir, record.bundle_id, record.version)
                / "plugins" / member.package_id
            )
            if not root.is_dir():
                continue
            try:
                if member.domain == DOMAIN_AGENT_SERVER:
                    register(member.package_id, member.version, root)
                else:
                    manager.register_peer_startup_root(member.package_id, member.version, root)
            except Exception:  # noqa: BLE001 - one bad member must not block startup
                logger.warning(
                    "[ExtensionsV2] managed root %s@%s could not be registered",
                    member.package_id,
                    member.version,
                    exc_info=True,
                )


# ── container lifecycle ───────────────────────────────────────────────────


async def uninstall_container(
    manager: Any,
    store: ExtensionInstallState,
    record: ExtensionBundleRecord,
) -> dict[str, Any]:
    """Remove one bundle version, its member instances and its root copy."""

    _cancel_retry(f"{record.bundle_id}@{record.version}")
    if record.active or any(member.active for member in record.member_records):
        failure = await _deactivate_bundle_members(manager, store, record)
        if failure is not None:
            return {"reports": [failure], "bundle": _container_projection(record, store)}
    for member in record.member_records:
        await promote_same_version_standby(
            manager, store, member.package_id, member.version,
        )
    if any(member.domain == DOMAIN_GATEWAY for member in record.members):
        # The Gateway must release its members before the copy can be deleted.
        # Keep a tombstone; the Gateway removes the directory and records in its
        # post-response sync (or at startup) after the runtime is idle.
        await _tombstone_bundle_version(store, record.bundle_id, record.version)
        await _cleanup_uninstalled_bundle_data(
            manager, store, record, excluding_bundle=(record.bundle_id, record.version),
        )
        return {"reports": [_success_report(record.bundle_id)], "bundle": None}
    root = bundle_version_dir(manager.install_dir, record.bundle_id, record.version)
    if root.exists():
        if root.is_symlink() or root.resolve().parent.parent != Path(manager.install_dir).resolve():
            raise ValueError("Invalid managed bundle directory")
        await asyncio.to_thread(shutil.rmtree, root)
    await asyncio.to_thread(store.remove_bundle_members, record.bundle_id, record.version)
    await asyncio.to_thread(store.remove_bundle, record.bundle_id, record.version)
    bundle_dir = Path(manager.install_dir) / record.bundle_id
    if bundle_dir.is_dir() and not any(bundle_dir.iterdir()):
        await asyncio.to_thread(_remove_directory, bundle_dir)
    await asyncio.to_thread(_refresh_bundle_statuses, store, record.bundle_id)
    await _cleanup_uninstalled_bundle_data(manager, store, record)
    return {"reports": [_success_report(record.bundle_id)], "bundle": None}


async def _cleanup_uninstalled_bundle_data(
    manager: Any,
    store: ExtensionInstallState,
    record: ExtensionBundleRecord,
    *,
    excluding_bundle: tuple[str, str] | None = None,
) -> None:
    """Delete durable state/store for AgentServer members with no remaining installed copy."""

    cleanup = getattr(manager, "cleanup_package_data", None)
    if cleanup is None:
        return
    accepted_roots = getattr(manager, "accepted_roots", None)
    roots = tuple(accepted_roots()) if callable(accepted_roots) else ()
    for member in record.member_records:
        if member.domain != DOMAIN_AGENT_SERVER:
            continue
        if has_remaining_package_copy(
            manager.install_dir,
            store,
            member.package_id,
            excluding_bundle=excluding_bundle,
            accepted_roots=roots,
        ):
            continue
        # The bundle copy and its records are already removed (or tombstoned); a
        # durable-data cleanup failure must not turn this uninstall into an error.
        try:
            await cleanup(member.package_id)
        except Exception:  # best-effort cleanup after a completed uninstall
            logger.warning(
                "[ExtensionsV2] durable state/store cleanup failed after uninstalling bundle %s@%s member %s",
                record.bundle_id,
                record.version,
                member.package_id,
                exc_info=True,
            )


async def _tombstone_bundle_version(
    store: ExtensionInstallState,
    bundle_id: str,
    version: str,
    error: str = "",
) -> None:
    """Mark one bundle version for the Gateway to release and delete."""

    current = store.get_bundle(bundle_id, version)
    if current is None:
        return
    # upsert_bundle preserves a previously active flag; clear it first so the
    # Gateway neither reloads this version nor treats it as an active switch.
    await asyncio.to_thread(store.deactivate_bundle, bundle_id, version)
    current = store.get_bundle(bundle_id, version) or current
    await asyncio.to_thread(
        store.upsert_bundle,
        replace(current, status="uninstalling", active=False, error=error),
    )


async def apply_container_action(
    manager: Any,
    store: ExtensionInstallState,
    record: ExtensionBundleRecord,
    action: str,
    enable: bool | None = None,
    *,
    require_all_members: bool = False,
) -> dict[str, Any]:
    """Apply enable/reload to the selected bundle version and persist both domains."""

    install_dir = Path(manager.install_dir)
    policy = PreparedPackages(install_dir)
    check_ids((record.bundle_id, *(member.package_id for member in record.members)), policy.reserved)
    if action == "set_enabled" and enable is True:
        current = store.get_bundle(record.bundle_id, record.version) or record
        # Use the same conflict check and activation as a fresh install.
        # Only legacy workspaces force every member on when re-enabling a bundle.
        if not record.active or bundle_overall_status(current, store) != "enabled":
            root = bundle_version_dir(install_dir, record.bundle_id, record.version)
            if policy.prepared:
                pending = await preflight_conflicts(
                    manager, [root], origin=record.origin, asset_id=record.asset_id,
                    version=record.version, preempt=True, reject_installed=False,
                    discard_on_failure=False, workflow="enable_bundle",
                )
                if pending is not None:
                    return {"reports": [], "pending_conflict": True}
                outcome = await _install_bundle(
                    manager, store, root, origin=record.origin, asset_id=record.asset_id, timeout=_retry_timeout(),
                    preempt=True, require_all_members=require_all_members, discard_on_failure=False,
                )
                if outcome.overall_status == "failed":
                    if not current.active:
                        store.deactivate_bundle(current.bundle_id, current.version)
                    store.upsert_bundle(current)
                return {"reports": list(outcome.reports), "bundle": outcome.projection()}
            # Preflight a temporary copy with all members enabled. The installed
            # manifests remain unchanged while the user chooses how to resolve it.
            with tempfile.TemporaryDirectory(prefix="extension-enable-") as temporary:
                candidate = Path(temporary) / "bundle"
                await asyncio.to_thread(_assert_no_symlinks, root)
                await asyncio.to_thread(shutil.copytree, root, candidate)
                candidate_spec = read_bundle_spec(candidate, validate_dependencies=False, conflict_detection=True)
                for member in candidate_spec.members:
                    await asyncio.to_thread(_write_enable_flag, member.root, True)
                pending = await preflight_conflicts(
                    manager, [candidate], origin=record.origin, asset_id=record.asset_id,
                    version=record.version, preempt=True, reject_installed=False,
                    discard_on_failure=False, workflow="enable_bundle",
                )
                if pending is not None:
                    return {"reports": [], "pending_conflict": True}
            # Disabling active AgentServer members persists enable=false in
            # their manifests. A bundle enable targets every member, so turn
            # those managed copies back on before validating dependencies.
            member_roots = [root / member.path for member in candidate_spec.members]
            previous_flags = [load_manifest(path, require_domain=True).enable for path in member_roots]
            for path in member_roots:
                await asyncio.to_thread(_write_enable_flag, path, True)
            try:
                outcome = await _install_bundle(
                    manager, store, root, origin=record.origin, asset_id=record.asset_id,
                    timeout=_retry_timeout(), preempt=True,
                    require_all_members=require_all_members,
                )
            except Exception:
                for path, was_enabled in zip(member_roots, previous_flags):
                    await asyncio.to_thread(_write_enable_flag, path, was_enabled)
                raise
            if outcome.overall_status == "failed":
                for path, was_enabled in zip(member_roots, previous_flags):
                    await asyncio.to_thread(_write_enable_flag, path, was_enabled)
            return {"reports": list(outcome.reports), "bundle": outcome.projection()}
        return {"reports": [_success_report(record.bundle_id)], "bundle": _container_projection(current, store)}
    if action == "set_enabled" and enable is False:
        if record.active or any(member.active for member in record.member_records):
            failure = await _deactivate_bundle_members(manager, store, record)
            if failure is not None:
                return {"reports": [failure], "bundle": _container_projection(record, store)}
        await asyncio.to_thread(_refresh_bundle_statuses, store, record.bundle_id)
        for member in record.member_records:
            await promote_same_version_standby(
                manager, store, member.package_id, member.version,
            )
        current = store.get_bundle(record.bundle_id, record.version) or record
        return {"reports": [_success_report(record.bundle_id)], "bundle": _container_projection(current, store)}
    reports: list[Any] = []
    if not record.active:
        return {"reports": reports, "bundle": _container_projection(record, store)}
    for member in record.member_records:
        claim = store.active_instance(member.package_id)
        if not _claim_owns_member(claim, record, member):
            # Another instance owns this package id; leave its record untouched.
            continue
        if member.domain == DOMAIN_AGENT_SERVER:
            if not _member_is_loaded(manager, member, record, install_dir):
                await asyncio.to_thread(
                    store.mark_bundle_member, record.bundle_id, record.version,
                    member.package_id, active=False, status="pending", error="",
                )
                continue
            report = await manager.reload(member.package_id)
            if getattr(report, "status", "") == "SUCCESS":
                await asyncio.to_thread(
                    store.mark_bundle_member, record.bundle_id, record.version,
                    member.package_id, active=True, enabled=True, status="active", error="",
                )
            reports.append(report)
        else:
            await asyncio.to_thread(
                store.mark_bundle_member, record.bundle_id, record.version,
                member.package_id, status="pending",
            )
    await asyncio.to_thread(_refresh_bundle_statuses, store, record.bundle_id)
    current = store.get_bundle(record.bundle_id, record.version) or record
    return {"reports": reports, "bundle": _container_projection(current, store)}


# ── record helpers ────────────────────────────────────────────────────────


def bundle_overall_status(record: ExtensionBundleRecord | None, store: ExtensionInstallState) -> str:
    """Derive the container state from its member instance records."""

    if record is None or not record.members:
        return "not-installed"
    records = {member.package_id: member for member in record.member_records}
    total = len(record.members)
    enabled = 0
    installed = 0
    pending = 0
    standby = 0
    failed = 0
    for member in record.members:
        member_record = records.get(member.package_id)
        if member_record is None:
            pending += 1
            continue
        installed += 1
        if member_record.status == "failed":
            failed += 1
        elif member_record.status == "pending":
            pending += 1
        elif member_record.status == "standby":
            standby += 1
        if member_record.active and member_record.enabled and member_record.status == "active":
            enabled += 1
    if enabled == total:
        return "enabled"
    if failed and enabled == 0:
        return "failed"
    if any((enabled, pending, standby, failed)):
        return "partial"
    if installed == total:
        return "disabled"
    return "partial" if installed else "failed"



_RETRY_TASKS: dict[str, asyncio.Task[None]] = {}


def _matches_dependency(version: str, spec: str) -> bool:
    """A malformed version or constraint cannot satisfy a dependency."""
    try:
        return specifier_matches(version, spec)
    except ValueError:
        return False


def _dependency_state(requires: Sequence[tuple[str, str]], store: ExtensionInstallState) -> str:
    """Return ready / waiting / failed from the active instance of each package id."""

    waiting = False
    roots = {item["package_id"]: item for _, item in builtin_members(store.shared.read())} if requires else {}
    for package_id, spec in requires:
        if package_id in roots:
            # Core checks the live process and version; WebUI checks its published dependencies.
            if not _matches_dependency(roots[package_id]["version"], spec):
                return "failed"
            continue
        claim = store.active_instance(package_id)
        if claim is None:
            failed = any(
                record.package_id == package_id and record.status == "failed"
                for record in store.packages()
            ) or any(
                member.package_id == package_id and member.status == "failed"
                for member in store.bundle_members()
            )
            if failed:
                return "failed"
            waiting = True
            continue
        record = (
            store.get(package_id, claim.version)
            if claim.kind == "standalone"
            else store.get_bundle_member(claim.bundle_id, claim.bundle_version, package_id)
        )
        status = record.status if record is not None else ""
        if status == "failed":
            return "failed"
        if record is None or not record.active or status != "active":
            waiting = True
            continue
        if not _matches_dependency(claim.version, spec):
            return "failed"
    return "waiting" if waiting else "ready"


def disabled_install_report(outcome: ContainerOutcome, locale: str) -> ActivationReport | None:
    """Report a bundle with no enabled members once, on direct install or after conflict resolution."""
    if outcome.kind == "bundle" and outcome.overall_status == "disabled" and not outcome.reports:
        return disabled_bundle_report(outcome.container_id, "install", locale)
    return None


def disabled_bundle_report(package_id: str, operation: str, locale: str) -> ActivationReport:
    """Report an unfulfilled activation request without attributing a failure to a skipped member."""
    message = (
        "This bundle could not be enabled because all its plugins are disabled."
        if locale == "en" else "组合包内的插件均已关闭，无法启用此组合包。"
    )
    error = OperationError(StatusCode.EXTENSION_LOAD_FAILED, message)
    return ActivationReport("", package_id, operation, "FAILED", None, None, error)


async def resume_bundle_enable(
    manager: Any, store: ExtensionInstallState, candidate: Path, *, locale: str = "zh",
) -> list[ActivationReport]:
    """Return activation reports after applying the conflict choices to an installed bundle."""
    spec = read_bundle_spec(candidate, validate_dependencies=False, conflict_detection=True)
    record = store.get_bundle(spec.bundle_id, spec.version)
    if record is None:
        raise ValueError("The bundle awaiting activation is no longer available.")
    policy = PreparedPackages(manager.install_dir)
    if policy.prepared:
        spec = await asyncio.to_thread(_bundle_switches, policy, spec)
    # A completed choice can cancel activation. Leave the installed copy untouched
    # and finish this candidate instead of retrying it on every conflict query.
    if not any(member.enable for member in spec.members):
        return [disabled_bundle_report(spec.bundle_id, "enable", locale)]
    if policy.prepared:
        outcome = await _install_bundle(
            manager, store, candidate, origin=record.origin, asset_id=record.asset_id,
            timeout=_retry_timeout(), preempt=True, discard_on_failure=False,
        )
        if outcome.overall_status == "failed":
            if not record.active:
                store.deactivate_bundle(record.bundle_id, record.version)
            store.upsert_bundle(record)
            raise ValueError("The bundle could not be enabled after resolving its conflict.")
        return outcome.reports
    installed = bundle_version_dir(manager.install_dir, spec.bundle_id, spec.version)
    flags = []
    for member in spec.members:
        target = installed / member.path
        flags.append((target, load_manifest(target).enable))
    try:
        for member, (target, _) in zip(spec.members, flags, strict=True):
            set_manifest_enable(target, load_manifest(member.root).enable)
        outcome = await _install_bundle(
            manager, store, installed, origin=record.origin, asset_id=record.asset_id,
            timeout=_retry_timeout(), preempt=True,
        )
        if outcome.overall_status == "failed":
            raise ValueError("The bundle could not be enabled after resolving its conflict.")
    except BaseException:
        for target, enabled in flags:
            set_manifest_enable(target, enabled)
        raise
    return outcome.reports


async def notify_ui(package_ids: Sequence[str], *, domain: str = DOMAIN_AGENT_SERVER) -> None:
    """Notify existing connections after committing the publication or backend activation."""

    if not package_ids:
        return
    try:
        from jiuwenswarm.extensions_v2.assembly import get_webui_runtime

        runtime = get_webui_runtime()
        if runtime is not None:
            if domain == DOMAIN_WEBUI:
                await runtime.notify_publication_changed()
            else:
                await runtime.notify_packages_changed(list(package_ids))
    except Exception:  # noqa: BLE001 - notification failure does not undo the load
        logger.warning("[ExtensionsV2] package change UI notification failed", exc_info=True)


async def _emit_outcome(spec: BundleSpec, member: BundleMember, success: bool, error: str = "") -> None:
    """Publish this member's completion on the host bus."""

    try:
        from jiuwenswarm.extensions_v2.assembly import get_extension_bus
        from openjiuwen.core.events import PackageInstallOutcome

        bus = get_extension_bus()
        if bus is None:
            return
        outcome = PackageInstallOutcome(
            event_id="",
            operation="install",
            package_id=member.package_id,
            version=member.version,
            status="success" if success else "failed",
            active=success,
            enabled=success,
            error=error,
            container_id=spec.bundle_id,
            container_version=spec.version,
        )
        await bus.trigger(
            Event("package.install_finish" if success else "package.install_failed", outcome)
        )
    except Exception:  # noqa: BLE001 - a notification failure does not undo the record
        logger.warning("[ExtensionsV2] package outcome event failed", exc_info=True)


def _cancel_retry(key: str) -> None:
    task = _RETRY_TASKS.pop(key, None)
    if task is not None and not task.done():
        task.cancel()


async def cancel_retries() -> None:
    """Stop background member retries during host shutdown."""

    tasks = [task for task in _RETRY_TASKS.values() if not task.done()]
    _RETRY_TASKS.clear()
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def _schedule_bundle_retry(manager: Any, spec: BundleSpec, timeout: float) -> None:
    """Retry waiting members in the background; never block the install caller."""

    key = f"{spec.bundle_id}@{spec.version}"
    task = _RETRY_TASKS.get(key)
    if task is not None and not task.done():
        return

    async def loop() -> None:
        deadline = time.monotonic() + max(0.1, timeout)
        delay = 0.5
        try:
            while time.monotonic() < deadline:
                await asyncio.sleep(delay)
                delay = min(delay * 2, 5.0)
                store = ExtensionInstallState.for_install_dir(manager.install_dir)
                waiting = False
                for member in spec.members:
                    if member.domain != DOMAIN_AGENT_SERVER:
                        continue
                    record = store.get_bundle_member(spec.bundle_id, spec.version, member.package_id)
                    if record is None or record.status != "pending":
                        continue
                    if _dependency_state(member.requires, store) == "waiting":
                        waiting = True
                        continue
                    root = Path(record.root) if record.root else (
                        bundle_version_dir(manager.install_dir, spec.bundle_id, spec.version)
                        / "plugins" / member.package_id
                    )
                    outcome = await _activate_bundle_member(
                        manager, store, spec, member, root, timeout=timeout, preempt=False,
                    )
                    if outcome is not None and outcome[1]:
                        await notify_ui([member.package_id])
                await asyncio.to_thread(refresh_container_status, store, spec.bundle_id, spec.version)
                if not waiting:
                    return
            store = ExtensionInstallState.for_install_dir(manager.install_dir)
            for member in spec.members:
                if member.domain != DOMAIN_AGENT_SERVER:
                    continue
                record = store.get_bundle_member(spec.bundle_id, spec.version, member.package_id)
                if record is not None and record.status == "pending":
                    await asyncio.to_thread(
                        store.mark_bundle_member, spec.bundle_id, spec.version,
                        member.package_id, active=False, status="failed",
                        enabled=None if store.shared.read().get("schema_version") == STATE_VERSION else False,
                        error="dependency timeout",
                    )
                    await _emit_outcome(spec, member, False, "dependency timeout")
            await asyncio.to_thread(refresh_container_status, store, spec.bundle_id, spec.version)
        finally:
            if _RETRY_TASKS.get(key) is asyncio.current_task():
                _RETRY_TASKS.pop(key, None)

    _RETRY_TASKS[key] = asyncio.create_task(loop())


def _schedule_single_retry(
    manager: Any,
    package_id: str,
    version: str,
    requires: Sequence[tuple[str, str]],
    timeout: float,
    *,
    operation: str = "install",
) -> None:
    key = f"single:{package_id}@{version}"
    task = _RETRY_TASKS.get(key)
    if task is not None and not task.done():
        return
    record = ExtensionInstallState.for_install_dir(manager.install_dir).get(package_id, version)
    if record is None or record.domain not in {DOMAIN_AGENT_SERVER, DOMAIN_WEBUI}:
        # Gateway-domain packages are loaded and retried by the Gateway runtime.
        return
    webui = record.domain == DOMAIN_WEBUI
    preparing = webui and record.active and record.status == "pending"

    async def retry_webui(
        store: ExtensionInstallState, *, expired: bool,
    ) -> Literal["preparing", "waiting", "published", "finished"]:
        async with _WEBUI_LIFECYCLE:
            store = await asyncio.to_thread(webui_snapshot, store)
            current = store.get(package_id, version)
            if current is None or current.domain != DOMAIN_WEBUI:
                return "finished"
            if not current.enabled or current.status != "pending":
                return "finished"
            # AgentServer can start first. While the claim is provisional, only Python Web
            # may validate the copy, release it for retry, or reject it.
            if current.active:
                return "preparing"
            error = "dependency timeout"
            if not expired:
                state = await asyncio.to_thread(_webui_dependency_state, requires, store)
                if state == "waiting":
                    return "waiting"
                error = "dependency not met"
                if state == "ready":
                    try:
                        await run_file_operation(partial(
                            _finish_webui_install, manager, store, current, enabled=True, operation=operation,
                        ))
                    except ExtensionFailure as exc:
                        error = exc.message
                    else:
                        return "published"
            await run_file_operation(partial(_mark_failed, store, package_id, version, error))
            return "finished"

    async def loop() -> None:
        deadline = None if preparing else time.monotonic() + max(0.1, timeout)
        store = ExtensionInstallState.for_install_dir(manager.install_dir)
        delay = 0.5
        try:
            while True:
                expired = deadline is not None and time.monotonic() >= deadline
                if expired and not webui:
                    await asyncio.to_thread(_mark_failed, store, package_id, version, "dependency timeout")
                    return
                if not expired:
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 5.0)
                if webui:
                    try:
                        result = await retry_webui(store, expired=expired)
                    except WebUISelectionChanged:
                        # The publisher rolled back. Recheck the current copy before retrying.
                        if expired:
                            await asyncio.sleep(delay)
                        continue
                    if result == "preparing":
                        # The dependency timeout starts after Web has validated the selection.
                        deadline = None
                        continue
                    if result == "waiting":
                        if deadline is None:
                            deadline = time.monotonic() + max(0.1, timeout)
                            delay = 0.5
                        continue
                    if result == "published":
                        await notify_ui([package_id], domain=DOMAIN_WEBUI)
                    return
                record = store.get(package_id, version)
                if record is None or record.domain != DOMAIN_AGENT_SERVER:
                    return
                state = _dependency_state(requires, store)
                if state == "waiting":
                    continue
                if state == "failed":
                    await asyncio.to_thread(_mark_failed, store, package_id, version, "dependency not met")
                    return
                root = Path(manager.install_dir) / package_id / version
                claim = store.active_instance(package_id)
                if (
                    claim is not None
                    and claim.kind != "standalone"
                    and claim.version == version
                ):
                    await asyncio.to_thread(
                        store.mark, package_id, version=version,
                        active=False, enabled=True, status="standby",
                    )
                    return
                try:
                    if root.is_dir():
                        report = await manager.enable_version(package_id, version)
                    else:
                        reports = list(await manager.install([root]))
                        report = reports[0] if reports else None
                except Exception as exc:  # noqa: BLE001 - report one package, keep the host alive
                    await asyncio.to_thread(
                        _mark_failed, store, package_id, version, f"load failed: {exc}",
                    )
                    return
                if report is not None and getattr(report, "status", "") == "SUCCESS":
                    await asyncio.to_thread(
                        _activate_single, store, package_id, version,
                        domain=DOMAIN_AGENT_SERVER, origin="user", asset_id="",
                        install_path=str(root),
                    )
                    await notify_ui([package_id])
                else:
                    await asyncio.to_thread(
                        _mark_failed, store, package_id, version,
                        _report_error(report) if report is not None else "no report",
                    )
                return
        finally:
            if _RETRY_TASKS.get(key) is asyncio.current_task():
                _RETRY_TASKS.pop(key, None)

    _RETRY_TASKS[key] = asyncio.create_task(loop())


def refresh_container_status(store: ExtensionInstallState, bundle_id: str, version: str) -> None:
    """Recompute and persist one container status from member records."""

    record = store.get_bundle(bundle_id, version)
    if record is None:
        return
    if not record.active:
        return
    status = bundle_overall_status(record, store)
    mapped = "active" if status == "enabled" else status
    if mapped != record.status:
        store.upsert_bundle(replace(record, status=mapped))


def _container_projection(record: ExtensionBundleRecord, store: ExtensionInstallState) -> dict[str, Any]:
    records = {member.package_id: member for member in record.member_records}
    results = []
    for member in record.members:
        member_record = records.get(member.package_id)
        results.append(
            _member_state_from(member_record)
            if member_record is not None
            else {
                "packageId": member.package_id,
                "version": member.version,
                "domain": member.domain,
                "status": "pending",
                "active": False,
                "enabled": False,
                "error": "",
            }
        )
    return {
        "bundleId": record.bundle_id,
        "version": record.version,
        "kind": "bundle",
        "membersCount": len(record.members),
        "overallStatus": bundle_overall_status(record, store),
        "members": results,
    }


def _upsert_container(
    store: ExtensionInstallState,
    spec: BundleSpec,
    *,
    origin: str,
    asset_id: str,
    status: str,
    error: str = "",
) -> None:
    record_status = "active" if status == "enabled" else status
    store.upsert_bundle(
        ExtensionBundleRecord(
            bundle_id=spec.bundle_id,
            version=spec.version,
            origin=origin,
            asset_id=asset_id,
            members=_container_members(spec),
            status=record_status,
            error=error,
        )
    )


def _container_members(spec: BundleSpec) -> tuple[ExtensionBundleMember, ...]:
    return tuple(
        ExtensionBundleMember(package_id=member.package_id, version=member.version, domain=member.domain)
        for member in spec.members
    )


def _seed_single(
    store: ExtensionInstallState,
    package_id: str,
    version: str,
    *,
    domain: str,
    origin: str,
    asset_id: str,
    enabled: bool = True,
    active: bool = False,
    status: str = "pending",
    install_path: str = "",
    digest: str = "",
) -> None:
    store.upsert(
        ExtensionInstallRecord(
            package_id=package_id,
            version=version,
            origin=origin,
            asset_id=asset_id,
            install_path=install_path,
            active=active,
            enabled=enabled,
            domain=domain,
            status=status,
            digest=digest,
        )
    )


def _activate_single(
    store: ExtensionInstallState,
    package_id: str,
    version: str,
    *,
    domain: str,
    origin: str,
    asset_id: str,
    install_path: str = "",
    digest: str = "",
) -> None:
    _seed_single(
        store, package_id, version,
        domain=domain, origin=origin, asset_id=asset_id,
        active=True, status="active", install_path=install_path, digest=digest,
    )
    store.switch_active_instance(
        ActiveInstance(package_id=package_id, version=version, kind="standalone"),
    )


def _mark_failed(store: ExtensionInstallState, package_id: str, version: str, error: str) -> None:
    # Failure to load is not a user's request to turn the selected copy off.
    enabled = None if store.shared.read().get("schema_version") == STATE_VERSION else False
    store.mark(package_id, version=version, active=False, enabled=enabled, status="failed", error=error)


def _active_package_record(manager: Any, package_id: str) -> Any:
    for record in manager.active_packages():
        if record.package_id == package_id:
            return record
    return None


def _member_root(member: BundleMemberRecord, record: ExtensionBundleRecord, install_dir: Path) -> Path:
    return Path(member.root) if member.root else (
        bundle_version_dir(install_dir, record.bundle_id, record.version)
        / "plugins" / member.package_id
    )


def _member_is_loaded(
    manager: Any,
    member: BundleMemberRecord,
    record: ExtensionBundleRecord,
    install_dir: Path,
) -> bool:
    """True when this exact instance root is the one loaded by the runtime."""

    active = _active_package_record(manager, member.package_id)
    if active is None or str(active.version) != member.version:
        return False
    try:
        return Path(active.root).resolve() == _member_root(member, record, install_dir).resolve()
    except OSError:
        return False


def _claim_owns_member(
    claim: ActiveInstance | None,
    record: ExtensionBundleRecord,
    member: BundleMemberRecord,
) -> bool:
    return (
        claim is not None
        and claim.kind == "bundle"
        and claim.bundle_id == record.bundle_id
        and claim.bundle_version == record.version
        and claim.version == member.version
    )



def _package_digest(root: Path) -> str:
    """Fingerprint a package's manifest and Python sources for identity checks."""

    digest = hashlib.sha256()
    root = Path(root)
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ExtensionFailure(
                StatusCode.EXTENSION_INSTALL_COPY_FAILED,
                reason=f"symbolic links are not allowed in a package: {path}",
            )
        if not path.is_file():
            continue
        if path.name != "manifest.json" and path.suffix != ".py":
            continue
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\x00")
        digest.update(path.read_bytes())
        digest.update(b"\x00")
    return digest.hexdigest()


def _reject_digest_conflict(
    store: ExtensionInstallState, package_id: str, version: str, digest: str,
    *, webui_source: Path | None, target: Path,
) -> None:
    """Reject replacing one standalone instance with different bytes under the same version.

    Bundle members are never checked here: a bundle install is validated by its own
    id and version, and the same member id+version may appear in several bundle
    versions with different content.
    """

    if webui_source is not None and target.is_dir():
        # The ledger's historical digest covers Python sources. Compare the actual browser
        # copies, including those installed before a browser release existed.
        PackageManager(target.parent.parent).require_managed_root(target)
        different = _webui_install_content(webui_source) != _webui_install_content(target)
    else:
        record = store.get(package_id, version)
        if record is None or not digest:
            return
        root = Path(record.install_path) if record.install_path else target
        existing = record.digest or (_package_digest(root) if root.is_dir() else "")
        different = bool(existing and existing != digest)
    if different:
        raise ExtensionFailure(
            StatusCode.EXTENSION_PACKAGE_EXISTS,
            msg=f"standalone {package_id}@{version} is already installed with different content",
            package_id=package_id,
            display_name=package_id,
        )


def _webui_install_content(root: Path) -> tuple[dict, dict[str, str]]:
    from jiuwenswarm.extensions_v2.management.webui_package_manager import prepare_webui_package

    try:
        prepared = prepare_webui_package(root)
    except (OSError, ValueError) as exc:
        raise ExtensionFailure(StatusCode.EXTENSION_MANIFEST_INVALID, reason=str(exc)) from exc
    # Ignore historical manifest switches when comparing the installed and uploaded payloads.
    return {key: value for key, value in prepared.package.document.items() if key != "enable"}, prepared.hashes


def _reject_domain_conflict(
    store: ExtensionInstallState, package_id: str, domain: str,
) -> None:
    """One package id cannot mean a gateway plugin in one owner and an agentserver one in another."""

    for record in store.packages():
        if record.package_id == package_id and record.domain and record.domain != domain:
            raise ExtensionFailure(
                StatusCode.EXTENSION_DOMAIN_MISMATCH,
                package_id=package_id,
                reason=f"package id is already used by domain {record.domain}",
            )
    for member in store.bundle_members():
        if member.package_id == package_id and member.domain and member.domain != domain:
            raise ExtensionFailure(
                StatusCode.EXTENSION_DOMAIN_MISMATCH,
                package_id=package_id,
                reason=f"package id is already used by domain {member.domain}",
            )


def _reject_bundle_identity_conflicts(
    store: ExtensionInstallState, spec: BundleSpec,
) -> None:
    """Reject bundle-root namespace collisions only.

    Member conflicts are not judged here: installing or switching a bundle version
    is decided by the bundle's own id and version, and member instances stay
    independent across owners.
    """

    root_record = store.get(spec.bundle_id)
    if root_record is not None:
        raise ExtensionFailure(
            StatusCode.EXTENSION_PACKAGE_EXISTS,
            msg=f"a standalone package already uses id {spec.bundle_id}",
            package_id=spec.bundle_id,
            display_name=root_record.package_id or "a standalone install",
        )
    owner = store.bundle_of(spec.bundle_id)
    if owner is not None and owner.bundle_id != spec.bundle_id:
        raise ExtensionFailure(
            StatusCode.EXTENSION_PACKAGE_EXISTS,
            msg=f"another bundle already uses id {spec.bundle_id} as a member",
            package_id=spec.bundle_id,
            display_name=owner.bundle_id,
        )
    for member in spec.members:
        container = store.get_bundle(member.package_id)
        if container is not None and container.bundle_id != spec.bundle_id:
            raise ExtensionFailure(
                StatusCode.EXTENSION_PACKAGE_EXISTS,
                msg=f"member id {member.package_id} is already a bundle root",
                package_id=member.package_id,
                display_name=container.bundle_id,
            )
        _reject_domain_conflict(store, member.package_id, member.domain)


async def _disable_target_member_instances(
    manager: Any,
    store: ExtensionInstallState,
    spec: BundleSpec,
) -> None:
    """Disable target instances after a failed install without touching other owners."""

    for member in spec.members:
        record = store.get_bundle_member(spec.bundle_id, spec.version, member.package_id)
        if record is None:
            continue
        if record.active and member.domain == DOMAIN_AGENT_SERVER:
            try:
                await manager.disable_version(member.package_id, member.version)
            except Exception:  # noqa: BLE001 - the failure path must keep going
                logger.warning(
                    "[ExtensionsV2] target member %s could not be disabled",
                    member.package_id,
                    exc_info=True,
                )
        unregister = getattr(manager, "unregister_managed_root", None)
        if unregister is not None and record.root:
            await asyncio.to_thread(
                unregister, member.package_id, member.version, root=Path(record.root),
            )
        await asyncio.to_thread(
            store.disable_instance,
            member.package_id,
            kind="bundle",
            bundle_id=spec.bundle_id,
            bundle_version=spec.version,
            version=member.version,
        )
        failed_before = member.domain == DOMAIN_AGENT_SERVER or record.status == "failed"
        await asyncio.to_thread(
            store.mark_bundle_member, spec.bundle_id, spec.version, member.package_id,
            enabled=False, active=False,
            status="failed" if failed_before else "pending",
            error=(record.error or "install failed") if failed_before else "",
        )


async def _restore_previous_claims(
    manager: Any,
    store: ExtensionInstallState,
    spec: BundleSpec,
    claims: Mapping[str, ActiveInstance | None],
) -> None:
    """Best-effort restore the instances that owned the package ids before a failed switch."""

    for member in spec.members:
        unregister = getattr(manager, "unregister_managed_root", None)
        record = store.get_bundle_member(spec.bundle_id, spec.version, member.package_id)
        if unregister is not None and record is not None and record.root:
            await asyncio.to_thread(
                unregister, member.package_id, member.version, root=Path(record.root),
            )
    for package_id, claim in claims.items():
        if claim is None:
            continue
        if claim.kind == "bundle":
            record = store.get_bundle_member(claim.bundle_id, claim.bundle_version, package_id)
            if record is None:
                continue
            root = Path(record.root)
            if record.domain == DOMAIN_AGENT_SERVER:
                register = getattr(manager, "register_managed_root", None)
                try:
                    if register is not None and root.is_dir():
                        await asyncio.to_thread(register, package_id, claim.version, root)
                    await manager.enable_version(
                        package_id, claim.version, skip_dependencies=True,
                    )
                except Exception:  # noqa: BLE001 - keep the original install failure
                    logger.warning(
                        "[ExtensionsV2] previous member %s could not be restored",
                        package_id,
                        exc_info=True,
                    )
                    continue
            await asyncio.to_thread(store.switch_active_instance, claim)
            await asyncio.to_thread(
                store.mark_bundle_member, claim.bundle_id, claim.bundle_version, package_id,
                enabled=True, active=True,
                status="active" if record.domain == DOMAIN_AGENT_SERVER else "pending",
                root=str(root),
            )
        else:
            unregister = getattr(manager, "unregister_managed_root", None)
            if unregister is not None:
                await asyncio.to_thread(unregister, package_id, claim.version)
            try:
                await manager.enable_version(package_id, claim.version)
            except Exception:  # noqa: BLE001 - keep the original install failure
                logger.warning(
                    "[ExtensionsV2] previous standalone %s could not be restored",
                    package_id,
                    exc_info=True,
                )
                continue
            await asyncio.to_thread(store.switch_active_instance, claim)


async def _deactivate_old_bundle_members(
    manager: Any,
    store: ExtensionInstallState,
    previous: ExtensionBundleRecord,
    spec: BundleSpec,
    *,
    preserve_switches: bool,
) -> None:
    """Retire the old instances without losing their individual activation preferences."""

    targets = {
        member.package_id: store.get_bundle_member(spec.bundle_id, spec.version, member.package_id)
        for member in spec.members
    }
    for record in previous.member_records:
        target = targets.get(record.package_id)
        if record.active and not (target is not None and target.active):
            if record.domain == DOMAIN_AGENT_SERVER:
                try:
                    await manager.disable_version(record.package_id, record.version)
                except Exception:  # noqa: BLE001 - the new version stays active
                    logger.warning(
                        "[ExtensionsV2] previous member %s could not be disabled",
                        record.package_id,
                        exc_info=True,
                    )
            unregister = getattr(manager, "unregister_managed_root", None)
            if unregister is not None and record.root:
                await asyncio.to_thread(
                    unregister, record.package_id, record.version, root=Path(record.root),
                )
            await asyncio.to_thread(
                store.disable_instance,
                record.package_id,
                kind="bundle",
                bundle_id=previous.bundle_id,
                bundle_version=previous.version,
                version=record.version,
            )
        await asyncio.to_thread(
            store.mark_bundle_member, previous.bundle_id, previous.version, record.package_id,
            enabled=record.enabled if preserve_switches else False, active=False, status="disabled",
        )
    current = store.get_bundle(previous.bundle_id, previous.version)
    if current is not None:
        await asyncio.to_thread(
            store.upsert_bundle, replace(current, status="disabled", active=False),
        )


async def _deactivate_bundle_members(
    manager: Any,
    store: ExtensionInstallState,
    record: ExtensionBundleRecord,
) -> ActivationReport | None:
    """Disable every member instance of one bundle version, keeping all roots."""

    _cancel_retry(f"{record.bundle_id}@{record.version}")
    # Stop dependents first. A failed release must leave its registration
    # and files intact, especially when the user requested an uninstall.
    remaining = {member.package_id: member for member in record.member_records}
    while remaining:
        required: set[str] = set()
        for active in manager.active_packages():
            if active.package_id in remaining:
                required.update(requirement.package_id for requirement in active.requires_packages)
        key = next((key for key in remaining if key not in required), next(iter(remaining)))
        member = remaining.pop(key)
        if member.active and member.domain == DOMAIN_AGENT_SERVER:
            report = await manager.disable_version(member.package_id, member.version)
            if report.status != "SUCCESS":
                return report
        unregister = getattr(manager, "unregister_managed_root", None)
        if unregister is not None and member.root:
            await asyncio.to_thread(
                unregister, member.package_id, member.version, root=Path(member.root),
            )
        await asyncio.to_thread(
            store.disable_instance,
            member.package_id,
            kind="bundle",
            bundle_id=record.bundle_id,
            bundle_version=record.version,
            version=member.version,
        )
    await asyncio.to_thread(store.deactivate_bundle, record.bundle_id, record.version)
    if store.shared.read().get("schema_version") == STATE_VERSION:
        # The bundle switch controls activation. Keep the member switches for re-enabling.
        store.upsert_bundle_members(record.bundle_id, record.version, [
            replace(item, active=False, status="disabled") for item in record.member_records
        ])
    current = store.get_bundle(record.bundle_id, record.version)
    if current is not None:
        await asyncio.to_thread(
            store.upsert_bundle, replace(current, status="disabled", active=False),
        )
    return None


def _active_identical_member(
    store: ExtensionInstallState, package_id: str, version: str,
) -> BundleMemberRecord | None:
    for bundle in store.bundles():
        if not bundle.active:
            continue
        for member in bundle.member_records:
            if member.package_id != package_id:
                continue
            if member.version != version:
                continue
            if member.active and member.status == "active":
                return member
    return None


async def reconcile_standalone_removal(
    manager: Any, store: ExtensionInstallState, package_id: str, version: str,
) -> None:
    """Allow a same-version handover without silently switching to another version."""
    if version:
        await promote_same_version_standby(manager, store, package_id, version)
    if store.active_instance(package_id) is not None:
        return

    # Without an owner the Gateway recovers a lone enabled standby on its next sync.
    # Preserve in-flight operations and the failure details needed for a retry.
    for other in store.packages():
        if other.package_id != package_id or other.version == version:
            continue
        if other.status in {"pending", "uninstalling", "failed"}:
            continue
        store.mark(package_id, version=other.version, active=False, enabled=False, status="disabled")


async def promote_same_version_standby(
    manager: Any,
    store: ExtensionInstallState,
    package_id: str,
    version: str,
) -> bool:
    """Let the single standby copy of an identical version take over an id.

    The caller has just disabled or removed the instance that owned the id.
    Ambiguous pools stay on standby so the user can choose explicitly.
    """

    if not package_id or not version or store.active_instance(package_id) is not None:
        return False
    candidates: list[tuple[str, Any, Any]] = []
    for record in store.packages():
        if record.package_id != package_id:
            continue
        if record.version != version:
            continue
        if record.status != "standby":
            continue
        if record.enabled and not record.active:
            candidates.append(("standalone", None, record))
    for bundle in store.bundles():
        if not bundle.active:
            continue
        for member in bundle.member_records:
            if member.package_id != package_id:
                continue
            if member.version != version:
                continue
            if member.status != "standby":
                continue
            if member.enabled and not member.active:
                candidates.append(("bundle", bundle, member))
    if len(candidates) != 1:
        if len(candidates) > 1:
            logger.info(
                "[ExtensionsV2] %s@%s has several standby copies; waiting for an explicit choice",
                package_id, version,
            )
        return False
    kind, bundle, record = candidates[0]
    root = _standby_root(manager, kind, bundle, record)
    if root is None:
        return False
    if kind == "bundle":
        return await _promote_bundle_member(manager, store, bundle, record, root)
    return await _promote_standalone(manager, store, record, root)


def _standby_root(manager: Any, kind: str, bundle: Any, record: Any) -> Path | None:
    if kind == "bundle":
        root = Path(record.root) if record.root else (
            bundle_version_dir(manager.install_dir, bundle.bundle_id, bundle.version)
            / "plugins" / record.package_id
        )
    else:
        root = Path(record.install_path) if record.install_path else (
            Path(manager.install_dir) / record.package_id / record.version
        )
    return root if root.is_dir() else None


async def _promote_bundle_member(
    manager: Any,
    store: ExtensionInstallState,
    bundle: ExtensionBundleRecord,
    member: BundleMemberRecord,
    root: Path,
) -> bool:
    if member.domain == DOMAIN_AGENT_SERVER:
        register = getattr(manager, "register_managed_root", None)
        try:
            if register is not None:
                await asyncio.to_thread(register, member.package_id, member.version, root)
            report = await manager.enable_version(
                member.package_id, member.version, skip_dependencies=True,
            )
        except Exception:  # noqa: BLE001 - the copy stays standby for a later retry
            logger.warning(
                "[ExtensionsV2] standby member %s could not take over", member.package_id,
                exc_info=True,
            )
            return False
        if getattr(report, "status", "") != "SUCCESS":
            return False
    await asyncio.to_thread(
        store.switch_active_instance,
        ActiveInstance(
            package_id=member.package_id,
            version=member.version,
            kind="bundle",
            bundle_id=bundle.bundle_id,
            bundle_version=bundle.version,
            root=str(root),
        ),
    )
    await asyncio.to_thread(
        store.mark_bundle_member, bundle.bundle_id, bundle.version, member.package_id,
        enabled=True, active=True,
        status="active" if member.domain == DOMAIN_AGENT_SERVER else "pending",
        root=str(root), error="",
    )
    await asyncio.to_thread(refresh_container_status, store, bundle.bundle_id, bundle.version)
    return True


async def _promote_standalone(
    manager: Any,
    store: ExtensionInstallState,
    record: ExtensionInstallRecord,
    root: Path,
) -> bool:
    if record.domain == DOMAIN_AGENT_SERVER:
        accept = getattr(manager, "accept_version", None)
        if accept is not None:
            await asyncio.to_thread(accept, record.package_id, record.version)
        try:
            report = await manager.enable_version(record.package_id, record.version)
        except Exception:  # noqa: BLE001 - the copy stays standby for a later retry
            logger.warning(
                "[ExtensionsV2] standby %s could not take over", record.package_id,
                exc_info=True,
            )
            return False
        if getattr(report, "status", "") != "SUCCESS":
            return False
    await asyncio.to_thread(
        store.switch_active_instance,
        ActiveInstance(
            package_id=record.package_id,
            version=record.version,
            kind="standalone",
            root=str(root),
        ),
    )
    await asyncio.to_thread(
        store.mark, record.package_id, version=record.version,
        active=True, enabled=True,
        status="active" if record.domain == DOMAIN_AGENT_SERVER else "pending",
        error="",
    )
    return True


def _member_state_from(record: BundleMemberRecord) -> dict[str, Any]:
    return {
        "packageId": record.package_id,
        "version": record.version,
        "domain": record.domain,
        "status": record.status,
        "active": record.active,
        "enabled": record.enabled,
        "error": record.error,
    }


def _standalone_member_state(
    store: ExtensionInstallState, package_id: str, version: str, domain: str,
) -> dict[str, Any]:
    record = store.get(package_id, version)
    return {
        "packageId": package_id,
        "version": version,
        "domain": domain,
        "status": record.status if record is not None else "pending",
        "active": bool(record.active) if record is not None else False,
        "enabled": bool(record.enabled) if record is not None else False,
        "error": record.error if record is not None else "",
    }


def _bundle_status_from_records(
    store: ExtensionInstallState, bundle_id: str, version: str,
) -> str:
    return bundle_overall_status(store.get_bundle(bundle_id, version), store)


def _refresh_bundle_statuses(store: ExtensionInstallState, bundle_id: str) -> None:
    """Recompute status for every installed version of one bundle."""

    for record in store.bundles():
        if record.bundle_id == bundle_id:
            refresh_container_status(store, bundle_id, record.version)


def _pending_members(
    store: ExtensionInstallState,
    record: ExtensionBundleRecord,
    install_dir: Path,
) -> list[BundleMember]:
    """Rebuild retry inputs for AgentServer members that are still pending."""

    members: list[BundleMember] = []
    for member_record in record.member_records:
        if member_record.domain != DOMAIN_AGENT_SERVER:
            continue
        if member_record.status != "pending":
            continue
        root = Path(member_record.root) if member_record.root else (
            bundle_version_dir(install_dir, record.bundle_id, record.version)
            / "plugins" / member_record.package_id
        )
        members.append(
            BundleMember(
                package_id=member_record.package_id,
                version=member_record.version,
                domain=member_record.domain,
                path="",
                root=root,
                requires=_requirements(root),
            )
        )
    return members


def _requirements(root: Path) -> tuple[tuple[str, str], ...]:
    """Read declared package requirements from an installed member."""

    try:
        document = read_bundle_json(root)
        if document is None:
            return ()
        manifest = parse_manifest_mapping(document, root, require_domain=False)
    except (ExtensionFailure, OSError, TypeError, ValueError):
        return ()
    return tuple(
        (dependency.package_id, dependency.version)
        for dependency in manifest.requires_packages
    )


def _ensure_host_requirement(package_id: str, specifier: str | None) -> None:
    """Apply Core's ``requires.host`` rule to one package manifest."""

    if specifier is None:
        return
    host_version = get_runtime_version()
    try:
        matched = specifier_matches(host_version, specifier)
    except ValueError as exc:
        matched, reason = False, str(exc)
    else:
        reason = f"requires host {specifier}, current host is {host_version}"
    if not matched:
        raise ExtensionFailure(
            StatusCode.EXTENSION_HOST_VERSION_TOO_LOW,
            package_id=package_id,
            reason=reason,
        )


def ensure_stored_host_requirement(root: Path, package_id: str = "") -> None:
    """Check one stored copy's ``requires.host`` before the host loads it.

    Gateway-domain packages skip Core's resolve step, so management actions
    check the stored manifest with the same rule the loader applies.
    """

    document = read_bundle_json(root)
    if document is None:
        return
    manifest = parse_manifest_mapping(document, root, require_domain=False)
    _ensure_host_requirement(package_id or manifest.package_id, manifest.requires_host)


def _reject_host_version_mismatch(bundle_root: Path, spec: BundleSpec) -> None:
    """Apply Core's requires.host rule to the container root and its members.

    The bundle install path activates members directly, so the resolve step
    that rejects an incompatible standalone install never runs for them; the
    container root has no activation step of its own either.
    """

    targets = [(Path(bundle_root), spec.bundle_id)]
    targets.extend((member.root, member.package_id) for member in spec.members if member.enable)
    for root, package_id in targets:
        ensure_stored_host_requirement(root, package_id)


def _reject_single_cycle(
    package_id: str,
    requires: Sequence[tuple[str, str]],
    store: ExtensionInstallState,
    install_dir: Path,
) -> None:
    """Reject a standalone dependency cycle visible in persisted records."""

    pending = [dependency for dependency, _ in requires]
    seen: set[str] = set()
    while pending:
        current = pending.pop()
        if current == package_id:
            raise ExtensionFailure(StatusCode.EXTENSION_DEPENDENCY_CYCLE, packages=package_id)
        if current in seen:
            continue
        seen.add(current)
        claim = store.active_instance(current)
        if claim is not None:
            root = Path(claim.root) if claim.root else install_dir / current / claim.version
        else:
            record = store.get(current)
            if record is None:
                continue
            root = install_dir / current / record.version
        pending.extend(
            dependency for dependency, _ in _requirements(root)
        )


def batch_install_order(
    install_dir: Path,
    store: ExtensionInstallState,
    sources: Sequence[Path],
) -> list[int]:
    """Reject dependency cycles and return the original request indices in installation order."""

    policy = PreparedPackages(install_dir)
    pending: dict[str, set[str]] = {}
    browser: dict[int, Manifest] = {}
    for index, source in enumerate(sources):
        try:
            opened = _open_source(Path(source))
        except (ExtensionFailure, OSError, TypeError, ValueError):
            continue
        try:
            document = read_bundle_json(opened.root)
            if document is None:
                continue
            if is_bundle_document(document):
                spec = read_bundle_spec(opened.root, validate_dependencies=not policy.prepared, conflict_detection=True)
                if policy.prepared:
                    spec = _bundle_switches(policy, spec)
                for member in spec.members:
                    pending.setdefault(member.package_id, set()).update(
                            dependency for dependency, _ in member.requires if member.enable
                    )
                continue
            manifest = parse_manifest_mapping(document, opened.root, require_domain=True)
            if policy.prepared:
                manifest = replace(manifest, enable=policy.install_enabled(opened.root, manifest))
        except (ExtensionFailure, OSError, TypeError, ValueError):
            continue
        finally:
            opened.close()
        if manifest.domain == DOMAIN_WEBUI:
            browser[index] = manifest
        pending.setdefault(manifest.package_id, set()).update(
                dependency.package_id for dependency in manifest.requires_packages if manifest.enable
        )
    for package_id in pending:
        seen: set[str] = set()
        stack = list(pending[package_id])
        while stack:
            current = stack.pop()
            if current == package_id:
                raise ExtensionFailure(StatusCode.EXTENSION_DEPENDENCY_CYCLE, packages=package_id)
            if current in seen:
                continue
            seen.add(current)
            dependencies = pending.get(current)
            if dependencies is None:
                record = store.get(current)
                dependencies = (
                    {dependency for dependency, _ in _requirements(install_dir / current / record.version)}
                    if record is not None
                    else set()
                )
            stack.extend(dependencies)
    return order_source_indices(len(sources), browser)


def _retry_timeout() -> float:
    from jiuwenswarm.extensions_v2.config import resolve_install_report_settings

    return float(resolve_install_report_settings().dependency_timeout)


def _success_report(package_id: str) -> ActivationReport:
    return ActivationReport("", package_id, "install", "SUCCESS", None, None)


def _failure_report(package_id: str, error: str) -> ActivationReport:
    return ActivationReport(
        "",
        package_id,
        "install",
        "FAILED",
        None,
        None,
        operation_error(StatusCode.EXTENSION_LOAD_FAILED, msg=error),
    )


def _report_error(report: Any) -> str:
    error = getattr(report, "error", None)
    message = getattr(error, "message", None)
    return str(message or getattr(report, "status", "failed"))


# ── file helpers ──────────────────────────────────────────────────────────


def _copy_tree(source: Path, target: Path) -> Path:
    """Copy a package tree into the store, rejecting symlinks and staging first."""

    raw_source = Path(source).expanduser()
    if raw_source.is_symlink():
        raise ExtensionFailure(
            StatusCode.EXTENSION_INSTALL_COPY_FAILED, reason=f"source is a symbolic link: {raw_source}",
        )
    source = raw_source.resolve()
    if not source.is_dir():
        raise ExtensionFailure(
            StatusCode.EXTENSION_INSTALL_COPY_FAILED, reason=f"source is not a directory: {source}",
        )
    _assert_no_symlinks(source)
    target = Path(target).expanduser().resolve()
    if source == target:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{target.name}.", dir=target.parent))
    try:
        staged = staging / "root"
        shutil.copytree(source, staged, symlinks=True)
        if target.exists():
            _remove_tree(target)
        os.replace(staged, target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return target


def _assert_no_symlinks(root: Path) -> None:
    for entry in root.rglob("*"):
        if entry.is_symlink():
            raise ExtensionFailure(
                StatusCode.EXTENSION_INSTALL_COPY_FAILED,
                reason=f"symbolic links are not allowed in a package: {entry}",
            )


def remove_empty_package_dir(package_dir: Path) -> None:
    """Remove only an empty package directory after uninstall has committed."""
    try:
        package_dir.rmdir()
    except OSError as exc:
        # Another version or a staged copy may still own the directory.
        if exc.errno not in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST):
            logger.warning("[ExtensionsV2] could not remove package directory %s: %s", package_dir, exc)


def _remove_tree(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
        return
    shutil.rmtree(path, ignore_errors=True)


def _remove_directory(path: Path) -> None:
    _remove_tree(path)

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""JiuwenSwarm facade over the agent-core extension ``Registry``.

The facade keeps only host concerns: install-directory configuration, startup
report configuration, the inactive callback and shutdown. Package parsing, planning,
publication and active records stay in agent-core.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.events import Event, EventHandlerOps, ExtensionEventBus, SessionContext
from openjiuwen.core.events.ops_impl.state import unconfigure_state
from openjiuwen.core.events.ops_impl.store import unconfigure_store
from openjiuwen.core.extension import (
    ActivePackageRecord,
    ActivationReport,
    ExtensionFailure,
    Manifest,
    PackageManager,
    PackageResourceCleanup,
    Registry,
)
from openjiuwen.core.extension.bundle import bundle_version_dir
from openjiuwen.core.extension.data import JsonState, JsonStore, StateDependencies
from openjiuwen.core.extension.data.files import run_file_operation
from openjiuwen.core.extension.conflicts import (
    ConflictIssue, StartupConflictPendingError, detect_conflicts,
)
from openjiuwen.core.extension.errors import OperationError, operation_error
from openjiuwen.core.extension.manifest import PackageDependency, has_manifest, load_manifest
from openjiuwen.core.extension.versions import parse_version
from openjiuwen.core.extension.management import (
    PACKAGE_QUERY_EVENT,
    QueryRequest,
    QueryResult,
    context_for,
    unbind_context,
)
from openjiuwen.core.extension.management.handlers import (
    _deactivate_keep_copy,
    _disable_installed_package,
    _enable_installed_package,
    _finish_operation,
)

from agent_gateway.common.extension_conflicts import ConflictChoiceError, select_conflict_packages
from agent_gateway.common.extension_packages import BuiltinPackageError, PreparedPackages, check_ids
from agent_gateway.extensions_v2.host_version import host_version as gateway_host_version
from jiuwenswarm.common.edition import is_enterprise
from jiuwenswarm.common.system_plugin_recovery import SystemPluginRecovery
from jiuwenswarm.extensions_v2.event_types.session_start import SessionStartOutput
from jiuwenswarm.extensions_v2.event_types.session_surface import RenderSurface
from jiuwenswarm.extensions_v2.management.dependency_cycles import CycleContext, CyclePlan, cycle_plans
from jiuwenswarm.extensions_v2.management.session_start import SessionStartGate
from jiuwenswarm.extensions_v2.management.webui_conflicts import (
    WebUISelection, installed_webui_manifest, select_webui,
)
from jiuwenswarm.extensions_v2.manifest_io import DOMAIN_AGENT_SERVER, DOMAIN_GATEWAY, DOMAIN_WEBUI
from jiuwenswarm.server.runtime.marketplace.extension_install_state import (
    ExtensionBundleRecord,
    ExtensionInstallRecord,
    ExtensionInstallState,
    bundle_copy_exists,
    record_copy_exists,
)

logger = logging.getLogger(__name__)

CODE_MANAGER_NOT_INITIALIZED = "EXTENSION_MANAGER_NOT_INITIALIZED"


def has_remaining_package_copy(
    install_dir: Path,
    store: ExtensionInstallState,
    package_id: str,
    *,
    excluding_root: Path | None = None,
    excluding_bundle: tuple[str, str] | None = None,
    accepted_roots: Iterable[Path] = (),
) -> bool:
    """Return whether another installed copy still owns ``package_id``.

    Shared by standalone version uninstalls (``registry``) and bundle uninstalls
    (``containers``) so both decide durable state/store deletion the same way.
    A copy counts while it still exists on disk, whatever its ledger status:
    ``failed`` only means loading failed, and host-materialized copies may have
    no ledger row at all. Copies already being uninstalled (``uninstalling``
    rows, the bundle passed as ``excluding_bundle``) do not count.
    """

    install_dir = Path(install_dir).expanduser().resolve()
    excluded_root = Path(excluding_root).resolve() if excluding_root is not None else None
    bundles = store.bundles()

    def is_other_root(root: Path) -> bool:
        return excluded_root is None or root.resolve() != excluded_root

    def is_removed_bundle_root(root: Path) -> bool:
        root = root.resolve()
        for bundle in bundles:
            removed = bundle.status == "uninstalling" or (
                excluding_bundle is not None and (bundle.bundle_id, bundle.version) == excluding_bundle
            )
            if removed and root.is_relative_to(bundle_version_dir(install_dir, bundle.bundle_id, bundle.version)):
                return True
        return False

    # Standalone copies and host-materialized copies on disk, with or without a ledger row.
    package_dir = install_dir / package_id
    if package_dir.is_dir():
        for path in package_dir.iterdir():
            if path.is_dir() and has_manifest(path) and is_other_root(path):
                return True
    for root in accepted_roots:
        root = Path(root)
        if not is_other_root(root) or not root.is_dir() or not has_manifest(root):
            continue
        if is_removed_bundle_root(root):
            continue
        if root.parent.name == package_id:
            return True
        try:
            matches = load_manifest(root).package_id == package_id
        except Exception:  # an unreadable manifest is not a usable copy
            logger.debug("[ExtensionsV2] could not read manifest of accepted root %s", root, exc_info=True)
            matches = False
        if matches:
            return True
    for item in store.packages():
        if item.package_id != package_id or item.status == "uninstalling":
            continue
        item_root = Path(item.install_path) if item.install_path else install_dir / item.package_id / item.version
        if is_other_root(item_root) and record_copy_exists(item, install_dir):
            return True
    for bundle in bundles:
        if excluding_bundle is not None and (bundle.bundle_id, bundle.version) == excluding_bundle:
            continue
        if bundle.status == "uninstalling":
            continue
        members = [
            member for member in bundle.member_records
            if member.package_id == package_id and member.status != "uninstalling"
        ]
        if not members or not bundle_copy_exists(bundle, install_dir):
            continue
        bundle_root = bundle_version_dir(install_dir, bundle.bundle_id, bundle.version)
        if any(
            (Path(member.root) if member.root else bundle_root / "plugins" / member.package_id).is_dir()
            for member in members
        ):
            return True
    return False


class _PreserveTrackingMixin:
    """Track packages whose durable data must survive a non-uninstall deactivation.

    Shared by the ``JsonState`` and ``JsonStore`` wrappers so both keep the same
    preserve semantics.
    """

    _preserved_packages: dict[str, int]

    def _init_preserve_tracking(self) -> None:
        self._preserved_packages = {}

    @contextmanager
    def preserve_package(self, package_id: str) -> Iterator[None]:
        self._preserved_packages[package_id] = self._preserved_packages.get(package_id, 0) + 1
        try:
            yield
        finally:
            remaining = self._preserved_packages.get(package_id, 0) - 1
            if remaining > 0:
                self._preserved_packages[package_id] = remaining
            else:
                self._preserved_packages.pop(package_id, None)

    def _preserve_blocks_cleanup(self, package_id: str, reason: str) -> bool:
        return reason == "uninstall" and self._preserved_packages.get(package_id, 0) > 0


class _PreservableJsonState(_PreserveTrackingMixin, JsonState):
    """JsonState that skips durable-data deletion during non-uninstall deactivations."""

    def __init__(self, directory: Path, *args: Any, **kwargs: Any) -> None:
        # Forward every base constructor argument (e.g. ``max_bytes``) unchanged.
        super().__init__(directory, *args, **kwargs)
        self._init_preserve_tracking()

    async def cleanup_package(self, package_id: str, *, reason: str = "uninstall") -> None:
        if self._preserve_blocks_cleanup(package_id, reason):
            return
        await super().cleanup_package(package_id, reason=reason)


class _PreservableJsonStore(_PreserveTrackingMixin, JsonStore):
    """JsonStore that skips durable-data deletion during non-uninstall deactivations."""

    def __init__(self, directory: Path, *args: Any, **kwargs: Any) -> None:
        # Forward every base constructor argument unchanged.
        super().__init__(directory, *args, **kwargs)
        self._init_preserve_tracking()

    async def cleanup_package(self, package_id: str, *, reason: str = "uninstall") -> None:
        if self._preserve_blocks_cleanup(package_id, reason):
            return
        await super().cleanup_package(package_id, reason=reason)

def _changed_conflict(locale: str) -> ConflictChoiceError:
    return ConflictChoiceError(
        "This conflict changed. Choose again." if locale.startswith("en") else "冲突内容已变化，请重新选择。"
    )


class ExtensionManager:
    """Stable host entry; all control-plane work is delegated to ``Registry``."""

    def __init__(
        self,
        install_dir: Path,
        *,
        report_path: Path,
        poll_interval: float = 0.5,
        dependency_timeout: float = 300.0,
        lock_timeout: float = 5.0,
        store_dir: Path | None = None,
        state_dir: Path | None = None,
    ) -> None:
        self.install_dir = Path(install_dir).expanduser().resolve()
        self.report_path = Path(report_path).expanduser().resolve()
        self._poll_interval = poll_interval
        self._dependency_timeout = dependency_timeout
        self._lock_timeout = lock_timeout
        self._store = _PreservableJsonStore(store_dir) if store_dir is not None else None
        self._states = _PreservableJsonState(state_dir) if state_dir is not None else None
        self._state_dependencies = StateDependencies() if self._states is not None else None
        self._registry = Registry()
        self._operation_lock = asyncio.Lock()
        self._bus: ExtensionEventBus | None = None
        self._inactive_callback: Callable[[str], Awaitable[None]] | None = None
        self._session_start: SessionStartGate | None = None
        self._startup_loaded = False
        self._startup_roots: tuple[Path, ...] | None = None
        self._host_version: str | None = None
        self.prepared_packages = PreparedPackages(self.install_dir)
        self._diagnostics = self.prepared_packages.diagnostics(self.report_path)
        self._conflict_retry_task: asyncio.Task[None] | None = None
        self._accepted_roots: set[Path] = set()
        self._conflict_roots: dict[str, Path] = {}
        self._webui_upgrades: list[tuple[str, str]] = []
        self._peer_startup_members: dict[tuple[str, str], Path] = {}

    @property
    def initialized(self) -> bool:
        return self._bus is not None

    @property
    def startup_pending(self) -> bool:
        return self._startup_roots is not None and not self._startup_loaded

    def require_install_ready(self) -> None:
        """Reject new installations until both hosts finish startup processing."""
        if self.startup_pending or self._diagnostics.startup_pending():
            raise StartupConflictPendingError()

    @property
    def registry(self) -> Registry:
        return self._registry

    def is_active_invocation(self, ops: EventHandlerOps) -> bool:
        """Delegate the current Handler check to this manager's ready Runtime."""
        return self._registry.is_ready and self._registry.runtime.is_active_invocation(ops)

    @property
    def state_store(self) -> JsonState | None:
        """Return the host-owned state service used by package Ops."""

        return self._states

    @property
    def state_dependencies(self) -> StateDependencies | None:
        """Return the collector shared by Core state Ops and the WebUI host."""

        return self._state_dependencies

    @contextmanager
    def _preserve_package_data(self, package_id: str) -> Iterator[None]:
        """Keep durable state/store intact while unloading a package without uninstalling it."""
        with ExitStack() as stack:
            if self._states is not None:
                stack.enter_context(self._states.preserve_package(package_id))
            if self._store is not None:
                stack.enter_context(self._store.preserve_package(package_id))
            yield

    async def cleanup_package_data(self, package_id: str) -> None:
        """Delete durable state/store data after the last installed copy is uninstalled."""
        if self._states is not None:
            await self._states.cleanup_package(package_id, reason="uninstall")
            if self._state_dependencies is not None:
                self._state_dependencies.drop_package(package_id)
        if self._store is not None:
            await self._store.cleanup_package(package_id, reason="uninstall")

    def _has_other_installed_copy(self, package_id: str, *, excluding_root: Path) -> bool:
        """Return whether another standalone or bundle copy still owns package_id."""
        return has_remaining_package_copy(
            self.install_dir,
            ExtensionInstallState.for_install_dir(self.install_dir),
            package_id,
            excluding_root=excluding_root,
            accepted_roots=self._accepted_roots,
        )

    async def init(
        self,
        event_bus: ExtensionEventBus,
        *,
        host_version: str | None = None,
        host_event_types: Callable[[ExtensionEventBus], None] | None = None,
        host_handlers: Callable[[ExtensionEventBus], None] | None = None,
        cleanup_callbacks: Sequence[PackageResourceCleanup] = (),
    ) -> None:
        """Bind the bus and open the install directory once.

        ``Registry.init`` registers host events and handlers, then triggers the
        single ``ops.build``. Callers must not trigger it again.
        """

        async with self._operation_lock:
            if self._bus is not None:
                return
            try:
                await self._registry.init(
                    event_bus,
                    host_event_types=host_event_types,
                    host_handlers=host_handlers,
                    store=self._store,
                    states=self._states,
                    state_dependencies=self._state_dependencies,
                    cleanup_callbacks=cleanup_callbacks,
                )
                await self._registry.open_install_dir(
                    self.install_dir, report_path=self.report_path, host_version=host_version,
                    domain=DOMAIN_AGENT_SERVER, allowed_domains=(DOMAIN_GATEWAY, DOMAIN_AGENT_SERVER),
                    poll_interval=self._poll_interval, dependency_timeout=self._dependency_timeout,
                    lock_timeout=self._lock_timeout, conflict_detection=True,
                )
                self.prepared_packages.bind(self._registry.package_manager)
            except asyncio.CancelledError:
                unconfigure_state(event_bus)
                unconfigure_store(event_bus)
                unbind_context(event_bus)
                self._registry = Registry()
                raise
            except Exception:
                if self._registry.is_ready:
                    unconfigure_state(event_bus)
                    unconfigure_store(event_bus)
                    unbind_context(event_bus)
                self._registry = Registry()
                raise
            self._bus = event_bus
            self._host_version = host_version
            self._diagnostics.set_host_version(DOMAIN_AGENT_SERVER, host_version, install_dir=self.install_dir)
            self._session_start = SessionStartGate(event_bus, self._registry.runtime)

    async def ensure_session_started(
        self,
        context: SessionContext,
        *,
        request_id: str,
        channel_id: str,
        is_interactive: bool,
        surface: RenderSurface | None = None,
    ) -> tuple[SessionStartOutput, ...]:
        """Initialize current Worker activations without holding management locks."""
        self._require_ready()
        gate = self._session_start
        if gate is None:
            raise RuntimeError("session.start gate is not initialized")
        return await gate.ensure_started(context, request_id=request_id, channel_id=channel_id,
                                         is_interactive=is_interactive, surface=surface)

    async def install(self, paths: Sequence[Path]) -> list[ActivationReport]:
        """Install each source; a different version of an active id switches to it."""
        self._require_ready()
        reports = await self._install_sources([Path(path) for path in paths])
        _record_recovery_change(
            self.install_dir,
            self.report_path.parent,
            "install",
            reports,
        )
        return reports

    async def install_preflighted_source(self, source: Path) -> list[ActivationReport]:
        """Install one standalone source already checked as part of a container batch."""
        self._require_ready()
        return await self._install_sources([source], resume=True)

    async def _install_sources(self, sources: Sequence[Path], *, resume: bool = False) -> list[ActivationReport]:
        """Keep every stored version and activate the uploaded one."""
        if not resume:
            self.require_install_ready()
        opened = []
        reports: list[ActivationReport] = []
        switches: list[tuple[Manifest, Path]] = []
        regular: list[Path] = []
        with ExitStack() as cleanup:
            for source in sources:
                try:
                    item = await asyncio.to_thread(
                        self._registry.package_manager.open_source, source
                    )
                    cleanup.callback(item.close)
                    check_ids((item.manifest.package_id,), self.prepared_packages.reserved)
                except BuiltinPackageError as exc:
                    error = operation_error(
                        StatusCode.EXTENSION_DUPLICATE_PACKAGE_ID, msg=str(exc), package_id=exc.package_id,
                    )
                    reports.append(_failure(exc.package_id, error))
                    continue
                except ExtensionFailure as exc:
                    reports.append(_failure(str(source), exc.as_error()))
                    continue
                opened.append(item)

            if not resume and opened and len({item.manifest.package_id for item in opened}) == len(opened):
                async with self._operation_lock:
                    self.require_install_ready()
                    issues = await self._scan_conflicts(tuple(item.root for item in opened))
                    if self._backend_pending(issues):
                        await asyncio.to_thread(
                            self._diagnostics.stage, DOMAIN_AGENT_SERVER,
                            tuple((item.manifest, item.root) for item in opened),
                        )
                        await self._scan_conflicts()
                        self._start_conflict_retry()
                        return reports

            counts: dict[str, int] = {}
            for item in opened:
                package_id = item.manifest.package_id
                counts[package_id] = counts.get(package_id, 0) + 1
            for item in opened:
                manifest = item.manifest
                if counts[manifest.package_id] > 1:
                    regular.append(item.root)
                    continue
                active = self._registry.runtime.get_active(manifest.package_id)
                if active is not None and active.version == manifest.version:
                    reports.append(
                        _failure(
                            manifest.package_id,
                            operation_error(
                                StatusCode.EXTENSION_PACKAGE_EXISTS,
                                package_id=manifest.package_id,
                                display_name=manifest.display_name or manifest.package_id,
                            ),
                        )
                    )
                    continue
                if active is not None and not manifest.enable:
                    # An inactive new version must not replace the running
                    # version's report or enter Core's active-ID admission.
                    self._registry.package_manager.validate_manifest(manifest)
                    try:
                        copy_store = PackageManager(self.install_dir)
                        copy_store.switches = self._registry.package_manager.switches
                        await asyncio.to_thread(copy_store.copy_into_store, item.root, manifest)
                    except ExtensionFailure as exc:
                        reports.append(_failure(manifest.package_id, exc.as_error()))
                    else:
                        self._accept_version(manifest.package_id, manifest.version)
                        reports.append(ActivationReport(
                            "", manifest.package_id, "install", "SUCCESS", active.generation, active.generation,
                        ))
                    continue
                if (self.install_dir / manifest.package_id / manifest.version).is_dir():
                    # Keep the stored copy; Core refuses to overwrite it.
                    regular.append(item.root)
                    continue
                if active is not None and active.version != manifest.version and manifest.enable:
                    switches.append((manifest, item.root))
                else:
                    regular.append(item.root)
            if regular or not switches:
                reports.extend(await self._registry.install(regular))
            for manifest, root in switches:
                reports.append(
                    await self.enable_version(
                        manifest.package_id,
                        manifest.version,
                        source=root,
                        resume=resume,
                    )
                )
            succeeded = {report.package_id for report in reports if report.status == "SUCCESS"}
            for item in opened:
                if item.manifest.package_id in succeeded:
                    self._accept_version(item.manifest.package_id, item.manifest.version)
            return reports

    async def load_installed(self) -> list[ActivationReport]:
        """Capture and activate the install directory exactly once for this process."""
        async with self._operation_lock:
            self._require_ready()
            if self._startup_loaded:
                return []
            self._diagnostics.set_startup_pending(DOMAIN_AGENT_SERVER, True)
            roots = self._startup_roots
            if roots is None:
                roots = tuple(root.resolve() for root in self._registry.package_manager.list_installed())
                self._startup_roots = roots
                self._accepted_roots.update(roots)
            if not self._can_resume(await self._scan_conflicts()):
                self._start_conflict_retry()
                return []
            try:
                reports = await self._load_startup_packages(roots)
            except BaseException:
                self._accepted_roots.difference_update(roots)
                self._startup_roots = None
                raise
            if not self.prepared_packages.prepared:
                # The legacy loader records newly discovered browser copies during publication.
                await self._scan_conflicts()
            self._finish_startup()
            if await asyncio.to_thread(self._has_pending_recovery):
                self._start_conflict_retry()
            return reports

    async def _load_startup_packages(self, roots: Sequence[Path]) -> list[ActivationReport]:
        """Activate the same startup snapshot on first load and after resolving a conflict."""
        from jiuwenswarm.extensions_v2.management.containers import load_webui_installed

        backend_roots, backend_ids, webui = await asyncio.to_thread(_classify_startup_roots, roots)
        self._accepted_roots.difference_update(root for root, _ in webui)
        reports = list(await self._registry.load_installed(self.prepared_packages.selected(backend_roots)))
        if self.prepared_packages.prepared:
            await asyncio.to_thread(
                self.prepared_packages.record_startup, DOMAIN_AGENT_SERVER, reports, self.active_packages(),
            )
        else:
            reports.extend(await load_webui_installed(
                self.install_dir, webui, backend_ids, recovery_dir=self.report_path.parent,
            ))
        return reports

    def _finish_startup(self) -> None:
        """Release peer registrations after both domains have entered the common plan."""
        for (package_id, version), root in self._peer_startup_members.items():
            self.unregister_managed_root(package_id, version, root=root)
        self._peer_startup_members.clear()
        store = ExtensionInstallState.for_install_dir(self.install_dir)
        browser = [item for item in store.packages() if item.domain == DOMAIN_WEBUI]
        running = {item.package_id for item in browser if item.active and item.enabled}
        self._webui_upgrades = [
            (item.package_id, item.version) for item in browser
            if item.package_id in running and not item.active and item.status == "pending"
        ]
        self._next_webui_upgrade()
        self._startup_loaded = True
        self._diagnostics.set_startup_pending(DOMAIN_AGENT_SERVER, False)

    def _next_webui_upgrade(self) -> None:
        """Recheck pre-migration pending upgrades one at a time without replacing a running copy."""
        if is_enterprise():
            return
        if not self._webui_upgrades or self._diagnostics.pending_enables().get(DOMAIN_WEBUI):
            return
        store = ExtensionInstallState.for_install_dir(self.install_dir)
        while self._webui_upgrades:
            key, version = self._webui_upgrades[-1]
            row = store.get(key, version)
            if row and row.enabled and row.status == "pending":
                self._diagnostics.set_pending_enable(DOMAIN_WEBUI, key, version)
                self._webui_upgrades.pop()
                break
            self._webui_upgrades.pop()

    def _can_resume(self, issues: Sequence[ConflictIssue]) -> bool:
        """Browser issues block new installs, but cannot delay startup of either Python host."""
        return not issues or (self.startup_pending and all(item.domain == DOMAIN_WEBUI for item in issues))

    def _select_webui(
        self, ledger: ExtensionInstallState, packages: Sequence[ExtensionInstallRecord],
        starting: bool, extra_roots: Sequence[Path],
        enabling: tuple[str, str] | None,
    ) -> WebUISelection:
        # Enterprise Web does not serve page plugins. Preserve personal-edition state without blocking the hosts.
        if is_enterprise():
            return WebUISelection({}, (), set())
        from jiuwenswarm.extensions_v2.management.containers import webui_host_version

        candidates = []
        if not starting:
            sources = list(extra_roots)
            for root, row in self._diagnostics.candidate_containers(DOMAIN_AGENT_SERVER):
                if row.get("workflow") != "enable_webui":
                    sources.append(root)
                    continue
                # A switch stages a snapshot for the operation ID. Recheck the actual installed version.
                if not row.get("version"):
                    continue
                record = ledger.get(row["package_id"], row["version"])
                current = installed_webui_manifest(self.install_dir, record)
                if current is not None:
                    installed = self.install_dir / current.package_id / current.version
                    candidates.append((installed, replace(current, enable=True)))
            for root in sources:
                try:
                    item = load_manifest(root, require_domain=True)
                except ExtensionFailure:
                    continue
                if item.domain != DOMAIN_WEBUI:
                    continue
                if self.prepared_packages.prepared:
                    item = replace(item, enable=self.prepared_packages.install_enabled(root, item))
                candidates.append((root, item))
            pending = self._diagnostics.pending_enables().get(DOMAIN_WEBUI)
            if pending and enabling is None:
                enabling = (pending["package_id"], pending["version"])
        return select_webui(
            self.install_dir, ledger.shared.read(), packages, webui_host_version(),
            starting=starting, candidates=candidates, enabling=enabling,
        )

    def _cycle_context(
        self, starting: bool, packages: Sequence[ExtensionInstallRecord], bundles: Sequence[ExtensionBundleRecord],
    ) -> CycleContext:
        """Protect running providers when a failed upgrade would otherwise form a cycle with them."""
        running = {}
        pending = {}
        staged = {}
        if not starting:
            for row in packages:
                if row.active and row.enabled and row.status == "active":
                    running[row.package_id] = (row.version, Path(row.install_path))
            for bundle in bundles:
                if not bundle.active:
                    continue
                for member in bundle.member_records:
                    if member.active and member.enabled and member.status == "active":
                        root = self.install_dir / bundle.bundle_id / bundle.version / "plugins" / member.package_id
                        running[member.package_id] = (member.version, Path(member.root or root))
            pending = {row["package_id"]: row["version"] for row in self._diagnostics.pending_enables().values()}
            for domain in (DOMAIN_AGENT_SERVER, DOMAIN_GATEWAY):
                staged.update({root: domain for _, root in self._diagnostics.candidates(domain)})
            for _, row in self._diagnostics.candidate_containers(DOMAIN_AGENT_SERVER):
                if row.get("workflow") == "enable_webui":
                    pending[row["package_id"]] = row["version"]
        for active in self.active_packages():
            running[active.package_id] = (active.version, Path(active.root).resolve())
        return CycleContext(self._conflict_roots, self.prepared_packages.reserved, running, pending, staged)

    async def _scan_conflicts(
        self, extra_roots: Sequence[Path] = (), *, enabling: tuple[str, str] | None = None,
        resolved_issue_id: str | None = None, plans: list[CyclePlan] | None = None,
    ) -> tuple[ConflictIssue, ...]:
        """Run Core's preflight against accepted roots and durable candidates."""
        starting = self.startup_pending or self._diagnostics.startup_pending()
        ledger = ExtensionInstallState.for_install_dir(self.install_dir)
        packages = ledger.packages()
        bundles = ledger.bundles()
        selection = select_conflict_packages(
            self._registry.package_manager, self._diagnostics, accepted=self._accepted_roots,
            active=self.active_packages(), packages=packages, bundles=bundles,
            starting=starting, extra_roots=extra_roots, enabling=enabling,
        )
        self._conflict_roots = dict(selection.roots)
        versions = self._diagnostics.host_versions()
        versions[DOMAIN_AGENT_SERVER] = self._host_version
        if DOMAIN_GATEWAY not in versions:
            versions[DOMAIN_GATEWAY] = gateway_host_version()
        issues = detect_conflicts(selection.manifests, versions, bundles=selection.bundles)
        webui = await asyncio.to_thread(self._select_webui, ledger, packages, starting, extra_roots, enabling)
        self._conflict_roots.update(webui.roots)
        if plans is not None and (issues or webui.issues):
            context = self._cycle_context(starting, packages, bundles)
            plans.extend(cycle_plans(context, selection.manifests, issues, selection.bundles))
            plans.extend(cycle_plans(context, webui.manifests, webui.issues, {}))
        # A trial scan is private until its candidate or enable request is durable.
        if not extra_roots and enabling is None:
            self._diagnostics.replace_domain(DOMAIN_AGENT_SERVER, issues, resolved_issue_id=resolved_issue_id)
            self._diagnostics.replace_domain(DOMAIN_WEBUI, webui.issues)
            if starting:
                self._diagnostics.set_startup_pending(DOMAIN_WEBUI, bool(webui.issues))
        return (*issues, *webui.issues)

    async def preflight_standalone(self, package_id: str, record: ExtensionInstallRecord | None) -> bool:
        """Check the exact switch target, including startup copies with no ledger row."""
        if record is not None and record.domain in {DOMAIN_GATEWAY, DOMAIN_WEBUI}:
            if record.active and record.status == "active":
                return False
            return await self.preflight_enable(package_id, record.version, record.domain)
        active = self._registry.runtime.get_active(package_id)
        if active is not None and not self._registry.package_manager.is_managed_root(active.root):
            return False
        target = self._standalone_target(package_id, record.version if record else "")
        if target is None:
            return False
        return await self.preflight_enable(package_id, target.name, DOMAIN_AGENT_SERVER)

    async def preflight_enable(self, package_id: str, version: str, domain: str) -> bool:
        """Persist an enable request if its selected installed version conflicts."""
        check_ids((package_id,), self.prepared_packages.reserved)
        async with self._operation_lock:
            self.require_install_ready()
            issues = await self._scan_conflicts(enabling=(package_id, version))
            if not any(package_id in issue.package_ids for issue in issues):
                return False
            self._diagnostics.set_pending_enable(domain, package_id, version)
            await self._scan_conflicts()
            self._start_conflict_retry()
            return True

    def _backend_pending(self, issues: Sequence[ConflictIssue]) -> bool:
        """Join the backend replay queue only when a backend candidate is involved."""
        if any(issue.domain != DOMAIN_WEBUI for issue in issues):
            return True
        for _, root in self._diagnostics.candidates(DOMAIN_AGENT_SERVER):
            try:
                if load_manifest(root, require_domain=True).domain != DOMAIN_WEBUI:
                    return True
            except ExtensionFailure:
                continue
        return False

    async def preflight_containers(
        self,
        containers: Sequence[tuple[Path, Sequence[tuple[Manifest, Path]], dict[str, str]]],
    ) -> tuple[str, ...]:
        """Return operation IDs in source order, or an empty tuple if no staging is needed."""
        # A package ID and its Hub alias can request the same installed directory.
        # Stage one copy for that switch, but keep a slot for each original request.
        slots: dict[Path, int] = {}
        unique = []
        for item in containers:
            if item[0] not in slots:
                slots[item[0]] = len(unique)
                unique.append(item)
        members = [member for _, rows, _ in unique for member, _ in rows]
        if len({member.package_id for member in members}) != len(members):
            return ()
        roots = tuple(root for _, rows, _ in unique for _, root in rows)
        async with self._operation_lock:
            self.require_install_ready()
            issues = await self._scan_conflicts(roots)
            backend = any(item.domain != DOMAIN_WEBUI for item in members)
            browser_ids = {member.package_id for member in members if member.domain == DOMAIN_WEBUI}
            browser_conflict = any(
                browser_ids.intersection(issue.package_ids) for issue in issues if issue.domain == DOMAIN_WEBUI
            )
            if not browser_conflict and not (backend and self._backend_pending(issues)):
                return ()
            staged = await asyncio.to_thread(self._diagnostics.stage_containers, DOMAIN_AGENT_SERVER, unique)
            await self._scan_conflicts()
            self._start_conflict_retry()
            return tuple(staged[slots[root]].name for root, _, _ in containers)

    def _recovery_candidates(self) -> tuple[tuple[Path, Mapping[str, str]], ...]:
        """Leave staged browser packages intact until a host can publish them."""
        candidates = self._diagnostics.candidate_containers(DOMAIN_AGENT_SERVER)
        if not is_enterprise():
            return candidates
        backend = []
        for root, row in candidates:
            if row.get("workflow") == "enable_webui":
                continue
            try:
                if load_manifest(root).domain == DOMAIN_WEBUI:
                    continue
            except ExtensionFailure:
                # Keep the ordinary recovery error path for malformed containers.
                pass
            backend.append((root, row))
        return tuple(backend)

    def _has_pending_recovery(self) -> bool:
        pending = self._diagnostics.pending_enables()
        if pending.get(DOMAIN_AGENT_SERVER) or self._recovery_candidates():
            return True
        return not is_enterprise() and bool(pending.get(DOMAIN_WEBUI))

    def _start_conflict_retry(self) -> None:
        if self._conflict_retry_task is None or self._conflict_retry_task.done():
            self._conflict_retry_task = asyncio.create_task(self._retry_conflicts())

    async def _retry_conflicts(self) -> None:
        """Resume a paused batch after another host resolves its choice."""
        delay = 1
        while self._bus is not None:
            await asyncio.sleep(delay)
            try:
                async with self._operation_lock:
                    if not self._can_resume(await self._scan_conflicts()):
                        delay = 1
                        continue
                    await self._resume_conflicts_locked()
                    if not await asyncio.to_thread(self._has_pending_recovery):
                        return
                delay = 1
            except Exception:  # A failed scan or resume must not orphan a durable request.
                delay = min(delay * 2, 30)
                logger.warning("[ExtensionsV2] conflict recovery failed, retrying in %ss",
                               delay, exc_info=True)

    def cancelled_conflict_operations(self) -> tuple[str, ...]:
        """Return recently cancelled staging IDs for clients waiting on an installation."""
        return self._diagnostics.cancelled_operations()

    async def conflict_snapshot(self, locale: str = "zh") -> list[dict[str, object]]:
        """Recheck accepted roots before returning the durable merged snapshot."""
        self._require_ready()
        if self._startup_roots is not None:
            async with self._operation_lock:
                if self._can_resume(await self._scan_conflicts()):
                    await self._resume_conflicts_locked()
        return self._diagnostics.public_issues(locale)

    async def grouped_conflicts(self, locale: str = "zh") -> list[dict[str, object]]:
        """Project the current dialog without changing the shared Core/Gateway snapshot format."""
        self._require_ready()
        async with self._operation_lock:
            plans: list[CyclePlan] = []
            await self._scan_conflicts(plans=plans)
            handled = {key for plan in plans for key in plan.issue.options}
            sources = {source for plan in plans for source in plan.sources}
            result = [plan.public(locale) for plan in plans]
            for issue in self._diagnostics.issues():
                if issue.issue_id in sources or handled.issuperset(issue.options):
                    continue
                result.append(issue.public(locale))
            return result

    async def resolve_cycle(
        self, cycle_id: str, uninstall: Sequence[str], locale: str = "zh",
    ) -> dict[str, object]:
        """Apply a whole decision under the management lock. Only the server determines its scope."""
        self._require_ready()
        async with self._operation_lock:
            plans: list[CyclePlan] = []
            await self._scan_conflicts(plans=plans)
            plan = next((item for item in plans if item.issue.issue_id == cycle_id), None)
            if plan is None or not set(uninstall).issubset(plan.issue.options):
                raise _changed_conflict(locale)
            check_ids(plan.issue.options, self.prepared_packages.reserved)
            choices = plan.actions(uninstall)
            # Validate all copies before the first write, including the version of each optional removal.
            targets = []
            for key, action in choices:
                root, manifest = self._conflict_target(plan.issue, key, locale)
                if manifest.version != plan.versions[key]:
                    raise _changed_conflict(locale)
                targets.append((root, manifest, action))
            starting = self.startup_pending or self._diagnostics.startup_pending()
            cancelled = []
            for root, manifest, action in targets:
                cancelled.extend(await self._apply_conflict_choice(
                    plan.issue, root, manifest, action, starting, locale,
                ))
            remaining = await self._scan_conflicts(resolved_issue_id=plan.sources[0])
            result = await self._resolution_result(remaining, locale)
            result["cancelled_packages"] = cancelled
            return result

    async def _resolution_result(self, remaining: Sequence[ConflictIssue], locale: str) -> dict[str, object]:
        """A resolved conflict does not guarantee that the requested activation succeeded."""
        result: dict[str, object] = {"resolved": True}
        if self._can_resume(remaining):
            reports = await self._resume_conflicts_locked(locale)
            # Include successful installs in a mixed batch so the adapter reloads live agents.
            if any(report.status == "FAILED" for report in reports):
                result["reports"] = reports
        return result

    def _conflict_target(self, issue: ConflictIssue, key: str, locale: str) -> tuple[Path, Manifest]:
        root = self._conflict_roots.get(key)
        if root is None or key not in issue.options:
            raise _changed_conflict(locale)
        manifest = self._registry.package_manager.read_manifest(root, require_domain=True)
        if manifest.package_id != key:
            raise _changed_conflict(locale)
        return root, manifest

    async def resolve_conflict(
        self, issue_id: str, package_id: str, locale: str = "zh", *, action: str = "disable",
    ) -> dict[str, object]:
        """Keep the single-choice contract for ordinary conflicts and older clients."""
        check_ids((package_id,), self.prepared_packages.reserved)
        async with self._operation_lock:
            issues = await self._scan_conflicts()
            issue = next((item for item in issues if item.issue_id == issue_id), None)
            if issue is None:
                raise _changed_conflict(locale)
            if action not in {"disable", "uninstall"}:
                raise ConflictChoiceError(
                    "Invalid conflict action."
                    if locale.startswith("en") else "冲突处理方式无效。"
                )
            root, manifest = self._conflict_target(issue, package_id, locale)
            starting = self.startup_pending or self._diagnostics.startup_pending()
            cancelled = await self._apply_conflict_choice(issue, root, manifest, action, starting, locale)
            remaining = await self._scan_conflicts(resolved_issue_id=issue_id)
            result = await self._resolution_result(remaining, locale)
            result["conflicts"] = self._diagnostics.public_issues(locale)
            if action == "uninstall":
                result["cancelled_packages"] = cancelled
            return result

    async def _apply_conflict_choice(
        self, issue: ConflictIssue, root: Path, manifest: Manifest, action: str, starting: bool, locale: str,
    ) -> list[dict[str, str]]:
        """Operate on a verified copy without resuming other members in the middle of a group."""
        key = manifest.package_id
        if manifest.domain == DOMAIN_WEBUI and root == self.install_dir / key / manifest.version:
            await self._resolve_installed_webui(manifest, action, starting, locale)
            return []
        owner = DOMAIN_AGENT_SERVER
        candidate = None
        if not starting:
            for domain in (DOMAIN_AGENT_SERVER, DOMAIN_GATEWAY):
                container = self._diagnostics.candidate_container(domain, key)
                if container is not None and root.is_relative_to(container):
                    owner, candidate = domain, container
                    break
        bundle = issue.bundles.get(key)
        if action == "uninstall" and bundle and not bundle["staged"]:
            await self._uninstall_conflicting_bundle(
                key, str(bundle["id"]), str(bundle["version"]), candidate, locale,
            )
            return []
        if candidate is not None:
            if action == "uninstall":
                container = load_manifest(candidate, require_domain=False)
                self._diagnostics.clear_candidates(owner, roots=[candidate], cancelled=True)
                return [{"package_id": container.package_id, "version": container.version}]
            if not self._diagnostics.disable_candidate(owner, key):
                raise _changed_conflict(locale)
            return []
        if manifest.domain not in {DOMAIN_AGENT_SERVER, DOMAIN_GATEWAY}:
            raise _changed_conflict(locale)
        pending = self._diagnostics.pending_enables().get(manifest.domain, {})
        requested = pending.get("package_id") == key and pending.get("version") == manifest.version
        if action == "disable" and requested and not starting:
            self._diagnostics.clear_pending_enable(manifest.domain, key)
            return []
        if manifest.domain == DOMAIN_GATEWAY:
            await self._resolve_gateway_copy(root, manifest, action, bundle, locale)
        else:
            await self._resolve_server_copy(root, manifest, action, locale)
        if action == "uninstall" and requested:
            self._diagnostics.clear_pending_enable(manifest.domain, key)
        return []

    async def _resolve_gateway_copy(
        self, root: Path, manifest: Manifest, action: str, bundle: Mapping[str, str | bool] | None, locale: str,
    ) -> None:
        """Gateway owns its runtime and deletes tombstones during post-response reconciliation."""
        from jiuwenswarm.extensions_v2.management import containers

        store = ExtensionInstallState.for_install_dir(self.install_dir)
        key, version = manifest.package_id, manifest.version
        if bundle:
            store.disable_instance(
                key, kind="bundle", version=version, bundle_id=str(bundle["id"]), bundle_version=str(bundle["version"]),
            )
            return
        record = store.get(key, version)
        if root != self.install_dir / key / version or not record or record.domain != DOMAIN_GATEWAY:
            raise _changed_conflict(locale)
        if record.active:
            await self.registry.context.install_report.check_disable(key, version)
        store.mark(
            key, version=version, active=False, enabled=False,
            status="uninstalling" if action == "uninstall" else "disabled",
        )
        await containers.reconcile_standalone_removal(self, store, key, version)

    async def _resolve_server_copy(self, root: Path, manifest: Manifest, action: str, locale: str) -> None:
        key, version = manifest.package_id, manifest.version
        store = ExtensionInstallState.for_install_dir(self.install_dir)
        if root not in self._accepted_roots:
            raise _changed_conflict(locale)
        if action == "uninstall":
            if root != self.install_dir / key / version:
                raise _changed_conflict(locale)
            report = await self._uninstall_version(key, version)
            if report.status != "SUCCESS":
                raise ConflictChoiceError(
                    "Could not uninstall this plugin. Please try again."
                    if locale.startswith("en") else "未能卸载这个插件，请重试。"
                )
            store.remove(key, version)
        else:
            if self._registry.package_manager.version_dir(key, version) != root:
                raise _changed_conflict(locale)
            with self._preserve_package_data(key):
                report = await _disable_installed_package(context_for(self._bus), self._bus, manifest)
            if report.status != "SUCCESS":
                raise ConflictChoiceError(
                    "Could not disable this plugin. Please try again."
                    if locale.startswith("en") else "未能关闭这个插件，请重试。"
                )
            claim = store.active_instance(key)
            if claim is not None and claim.version == version:
                store.disable_instance(
                    key, kind=claim.kind, version=claim.version,
                    bundle_id=claim.bundle_id, bundle_version=claim.bundle_version,
                )
        if self._registry.runtime.get_active(key) is None:
            await self._notify_inactive(key)
        _record_recovery_change(self.install_dir, self.report_path.parent, action, (report,))

    async def _resolve_installed_webui(
        self, manifest: Manifest, action: str, starting: bool, locale: str,
    ) -> None:
        """A staged version switch still targets an installed copy, unlike a new upload."""
        from jiuwenswarm.extensions_v2.management import containers

        package_id = manifest.package_id
        store = ExtensionInstallState.for_install_dir(self.install_dir)
        record = store.get(package_id, manifest.version)
        if not record or not await asyncio.to_thread(installed_webui_manifest, self.install_dir, record):
            raise ConflictChoiceError(
                "This plugin is no longer available."
                if locale.startswith("en") else "这个插件已不存在，请重新选择。"
            )
        if action == "uninstall" or record.enabled:
            await containers.apply_webui_action(self, store, package_id, action, record.version)
        if not starting:
            metadata = self._diagnostics.candidate_metadata(DOMAIN_AGENT_SERVER, package_id) or {}
            if metadata.get("workflow") == "enable_webui" and metadata.get("version") == record.version:
                self._diagnostics.clear_candidates(
                    DOMAIN_AGENT_SERVER, roots=[Path(metadata["root"])], cancelled=action == "uninstall",
                )
        pending = self._diagnostics.pending_enables().get(DOMAIN_WEBUI, {})
        if pending.get("version") == record.version:
            self._diagnostics.clear_pending_enable(DOMAIN_WEBUI, package_id)
            self._next_webui_upgrade()

    async def _uninstall_conflicting_bundle(
        self, package_id: str, bundle_id: str, version: str, candidate: Path | None, locale: str,
    ) -> None:
        """Use the same verified bundle scope shown in the dialog under the management lock."""
        from jiuwenswarm.extensions_v2.management import containers

        store = ExtensionInstallState.for_install_dir(self.install_dir)
        bundle = store.get_bundle(bundle_id, version)
        if bundle is None or not any(item.package_id == package_id for item in bundle.member_records):
            raise ConflictChoiceError(
                "This bundle is no longer available."
                if locale.startswith("en") else "这个组合包已不存在，请重新选择。"
            )
        result = await containers.uninstall_container(self, store, bundle)
        if any(report.status == "FAILED" for report in result.get("reports", ())):
            raise ConflictChoiceError(
                "Could not uninstall this bundle. Please try again."
                if locale.startswith("en") else "未能卸载组合包，请重试。"
            )
        if candidate is not None:
            self._diagnostics.clear_candidates(DOMAIN_AGENT_SERVER, roots=[candidate])

    async def _resume_conflicts_locked(self, locale: str = "zh") -> list[ActivationReport]:
        """Resume staged operations and collect bundle failures and successful activations."""
        resumed_reports: list[ActivationReport] = []
        if self._startup_roots is not None and not self._startup_loaded:
            await self._load_startup_packages(tuple(
                root for root in self._startup_roots if root in self._accepted_roots and has_manifest(root)
            ))
            if not self.prepared_packages.prepared:
                await self._scan_conflicts()
            self._finish_startup()
            from jiuwenswarm.extensions_v2.management import containers as container_management

            await container_management.recover_containers(self)
            await asyncio.to_thread(
                SystemPluginRecovery(self.install_dir, self.report_path.parent).settle_startup,
            )
        if self._diagnostics.startup_pending():
            return resumed_reports
        # Persisted candidates are a separate batch. They must not satisfy a
        # startup dependency before their own installation has completed.
        if await self._scan_conflicts():
            return resumed_reports
        pending = self._diagnostics.pending_enables().get(DOMAIN_AGENT_SERVER)
        if pending and self._standalone_target(pending["package_id"], pending["version"]) is None:
            # A deleted request must not block all subsequent snapshot queries.
            self._diagnostics.clear_pending_enable(DOMAIN_AGENT_SERVER, pending["package_id"])
            pending = None
            if await self._scan_conflicts():
                return resumed_reports
        if pending:
            package_id, version = pending["package_id"], pending["version"]
            report = await self.enable_version(package_id, version, resume=True)
            if report.status != "SUCCESS":
                raise ValueError("The plugin could not be enabled after resolving its conflict.")
            store = ExtensionInstallState.for_install_dir(self.install_dir)
            store.mark(package_id, version=version, active=True, enabled=True, status="active")
            from jiuwenswarm.server.runtime.marketplace.extension_install_state import ActiveInstance

            store.switch_active_instance(ActiveInstance(package_id, version, "standalone"))
            self._diagnostics.clear_pending_enable(DOMAIN_AGENT_SERVER, package_id)
            await self._scan_conflicts()
        candidates = await asyncio.to_thread(self._recovery_candidates)
        if candidates:
            from jiuwenswarm.extensions_v2.management import containers as container_management

            workflows = {"container", "enable_bundle", "enable_webui"}
            simple = [root for root, row in candidates if row.get("workflow") not in workflows]
            if simple:
                reports = await self._install_sources(simple, resume=True)
                self._diagnostics.clear_candidates(DOMAIN_AGENT_SERVER, roots=simple)
                candidates = tuple((root, row) for root, row in candidates if root not in simple)
                installed_ids = {report.package_id for report in reports if report.status == "SUCCESS"}
                await container_management.notify_ui(sorted(installed_ids))

            store = ExtensionInstallState.for_install_dir(self.install_dir)
            if len(candidates) > 1:
                order = await asyncio.to_thread(
                    container_management.batch_install_order, self.install_dir, store, [root for root, _ in candidates],
                )
                candidates = tuple(candidates[index] for index in order)
            for root, row in candidates:
                if row.get("workflow") == "enable_webui":
                    resumed = await self._resume_webui_enable(row["package_id"], row["version"])
                    self._diagnostics.clear_candidates(DOMAIN_AGENT_SERVER, roots=[root], cancelled=not resumed)
                    continue
                if row.get("workflow") == "enable_bundle":
                    reports = await container_management.resume_bundle_enable(self, store, root, locale=locale)
                    self._diagnostics.clear_candidates(DOMAIN_AGENT_SERVER, roots=[root])
                    resumed_reports.extend(reports)
                    activated = [report.package_id for report in reports if report.status == "SUCCESS"]
                    if activated:
                        await container_management.notify_ui(activated)
                    continue
                if row.get("workflow") != "container":
                    continue
                outcomes = await container_management.install_sources(
                    self, store, [root], origin=row.get("origin", "user"),
                    asset_id=row.get("asset_id", ""), version=row.get("version", ""),
                    preempt=row.get("preempt") == "true",
                    reject_installed=row.get("reject_installed") == "true",
                    discard_on_failure=row.get("discard_on_failure", "true") == "true",
                    resume=True,
                )
                self._diagnostics.clear_candidates(DOMAIN_AGENT_SERVER, roots=[root])
                for outcome in outcomes:
                    failure = container_management.disabled_install_report(outcome, locale)
                    if failure is not None:
                        resumed_reports.append(failure)
                        continue
                    installed = [report for report in outcome.reports if report.status == "SUCCESS"]
                    if not installed:
                        continue
                    resumed_reports.extend(installed)
                    member = outcome.members[0] if outcome.kind == "package" and outcome.members else {}
                    if member.get("domain") != DOMAIN_WEBUI:
                        await container_management.notify_ui([report.package_id for report in installed])

        if is_enterprise():
            return resumed_reports
        pending_webui = self._diagnostics.pending_enables().get(DOMAIN_WEBUI)
        if pending_webui:
            package_id, version = pending_webui["package_id"], pending_webui["version"]
            await self._resume_webui_enable(package_id, version)
            self._diagnostics.clear_pending_enable(DOMAIN_WEBUI, package_id)
            self._next_webui_upgrade()
            await self._scan_conflicts()
        return resumed_reports

    async def _resume_webui_enable(self, package_id: str, version: str) -> bool:
        from jiuwenswarm.extensions_v2.management import containers

        store = ExtensionInstallState.for_install_dir(self.install_dir)
        record = store.get(package_id, version)
        if not version or not await asyncio.to_thread(installed_webui_manifest, self.install_dir, record):
            return False
        await containers.apply_webui_action(self, store, package_id, "enable", version)
        return True

    def register_managed_root(self, package_id: str, version: str, root: Path) -> Path:
        """Let Core load one package root that lives inside a bundle copy."""

        self._require_ready()
        return self._registry.package_manager.register_managed_root(package_id, version, root)

    def register_peer_startup_root(self, package_id: str, version: str, root: Path) -> None:
        """Include Gateway members in the startup graph without publishing them here."""
        registered = self._registry.package_manager.register_managed_root(package_id, version, root, match_domain=False)
        self._peer_startup_members[package_id, version] = registered

    def unregister_managed_root(
        self, package_id: str, version: str, *, root: Path | None = None,
    ) -> None:
        self._require_ready()
        manager = self._registry.package_manager
        candidate = (
            Path(root).expanduser().resolve()
            if root is not None
            else manager.version_dir(package_id, version)
        )
        managed = manager.is_managed_root(candidate)
        manager.unregister_managed_root(package_id, version, root=root)
        if managed:
            self._accepted_roots.discard(candidate)

    async def uninstall(self, package_id: str, version: str = "") -> ActivationReport:
        """Remove one stored version, or every version when ``version`` is empty."""

        check_ids((package_id,), self.prepared_packages.reserved)
        async with self._operation_lock:
            self._require_ready()
            accepted = self._accepted_versions(package_id)
            was_active = self._registry.runtime.get_active(package_id) is not None
            if accepted:
                if version:
                    report = await self._uninstall_version(package_id, version)
                elif self._bundle_owns_id(package_id):
                    # Core's whole-package uninstall would also take the registered
                    # member root and unload it; only standalone copies are ours.
                    report = await self._uninstall_standalone_versions(package_id)
                else:
                    report = await self._registry.uninstall(package_id)
            else:
                report = await self._discard_stored_residue(package_id, version)
                if report is None:
                    return _not_installed(package_id, operation="uninstall")
        if report.status == "SUCCESS":
            if not version:
                manager = self._registry.package_manager
                self._accepted_roots.difference_update(
                    root for root in accepted if not manager.is_managed_root(root)
                )
            if was_active and self._registry.runtime.get_active(package_id) is None:
                await self._notify_inactive(package_id)
            _record_recovery_change(
                self.install_dir,
                self.report_path.parent,
                "uninstall",
                (report,),
            )
        return report

    async def _uninstall_version(self, package_id: str, version: str) -> ActivationReport:
        """Delete one standalone copy while every other owner keeps its instance.

        The copy is addressed by the standard store path, never through
        ``version_dir``: a same id and version bundle member may be registered
        there, and this call must not unload or delete it.
        """

        root = (self.install_dir / package_id / version).resolve()
        if root not in self._accepted_roots or not root.is_dir() or not has_manifest(root):
            return _not_installed(package_id, version, operation="uninstall")
        manifest = self._registry.package_manager.read_manifest(root, require_domain=False)
        context = context_for(self._bus)
        service = context.install_report
        token = None
        report = None
        try:
            active = context.runtime.get_active(package_id)
            retained = active if active is not None and not _resolves_to(active.root, root) else None
            token = await service.begin_operation(
                manifest, "uninstall", retained_active=retained, removal_root=root,
            )
            await service.validate_operation(token, manifest, "uninstall")
            has_other_copy = self._has_other_installed_copy(package_id, excluding_root=root)
            was_active_target = active is not None and active.version == version and _resolves_to(active.root, root)
            with service.operation_scope(token):
                if was_active_target:
                    if has_other_copy:
                        with self._preserve_package_data(package_id):
                            report = await _deactivate_keep_copy(context, self._bus, manifest)
                    else:
                        report = await _deactivate_keep_copy(context, self._bus, manifest)
                if report is None or report.status == "SUCCESS":
                    await _retry_copy_removal(
                        lambda: self._remove_standalone_copy(package_id, version, root)
                    )
            if report is None:
                report = ActivationReport(
                    plan_id="",
                    package_id=package_id,
                    operation="uninstall",
                    status="SUCCESS",
                    previous_generation=None,
                    current_generation=None,
                )
        except ExtensionFailure as exc:
            report = _failure(package_id, exc.as_error(), operation="uninstall")
            _log_remaining_copy(root)
        finally:
            if token is not None:
                try:
                    await service.finish_operation(
                        token,
                        report=report,
                        active=context.runtime.get_active(package_id),
                        cleanup_pending=_copy_removal_pending(report, root),
                    )
                except ExtensionFailure:
                    # Match Core's managed lifecycle: a report lock failure must not
                    # replace a completed local uninstall result with an unknown error.
                    logger.exception(
                        "[ExtensionsV2] could not commit version uninstall result for %s@%s",
                        package_id,
                        version,
                    )
        if report is None:  # pragma: no cover - begin_operation always reports one outcome
            raise ExtensionFailure(StatusCode.EXTENSION_LOAD_FAILED, reason="uninstall produced no report")
        if report.status == "SUCCESS":
            self._accepted_roots.discard(root)
            if not was_active_target and not has_other_copy:
                # The copy is already deleted and the SUCCESS report committed; a
                # durable-data cleanup failure must not turn this uninstall into a failure.
                try:
                    await self.cleanup_package_data(package_id)
                except Exception:  # best-effort cleanup after a completed uninstall
                    logger.warning(
                        "[ExtensionsV2] durable state/store cleanup failed after uninstalling %s@%s",
                        package_id,
                        version,
                        exc_info=True,
                    )
        return report

    def _stored_copy_candidates(self, package_id: str, version: str) -> list[Path]:
        """Return existing version directories for one stored package."""

        package_dir = Path(self.install_dir) / package_id
        if version:
            root = package_dir / version
            return [root] if root.is_dir() and not root.is_symlink() else []
        try:
            children = sorted(package_dir.iterdir(), key=lambda path: path.name)
        except OSError:
            return []
        return [
            path for path in children
            if path.is_dir() and not path.is_symlink() and not path.name.startswith(".")
        ]

    async def _discard_stored_residue(
        self, package_id: str, version: str,
    ) -> ActivationReport | None:
        """Clean a copy the report no longer accepts and finish its stale row.

        Only packages this host installed are touched; unowned copies stay put.
        """

        active = self._registry.runtime.get_active(package_id)
        if active is not None:
            root = Path(active.root)
            if root.is_dir() and has_manifest(root):
                return None
            if not await self.release_missing_version(package_id, active.version):
                return None
        state = None
        if self._bus is not None:
            try:
                rows = await context_for(self._bus).install_report.read_packages(package_id)
            except ExtensionFailure:
                logger.warning(
                    "[ExtensionsV2] install report unavailable for %s", package_id, exc_info=True,
                )
                return None
            state = rows.get(package_id)
            if state is not None and state.domain != DOMAIN_AGENT_SERVER:
                return None
        record = None
        if active is None and state is None:
            store = ExtensionInstallState.for_install_dir(self.install_dir)
            record = store.get(package_id, version) or store.get(package_id)
            if record is None or record.domain == DOMAIN_GATEWAY:
                return None
        target = version
        if not target and state is not None and state.pending:
            target = str(state.pending.get("version") or "")
        if not target and state is not None and state.active_version:
            target = state.active_version
        manager = self._registry.package_manager
        package_dir = Path(self.install_dir) / package_id
        residue: list[Path] = []
        if version:
            base = package_dir.resolve()
            root = package_dir / version
            try:
                resolved = root.resolve()
            except (OSError, RuntimeError):
                return None
            if resolved == base or resolved.parent != base:
                # Reject "." / ".." and any path that leaves the package directory.
                return None
            if resolved.is_dir() and not root.is_symlink():
                if manager.is_managed_root(resolved):
                    return None
                residue.append(resolved)
        else:
            # A whole-package uninstall must inspect every stored version: the
            # row's guessed target may already be gone while siblings remain.
            if package_dir.is_symlink():
                return None
            for child in self._stored_copy_candidates(package_id, ""):
                if manager.is_managed_root(child):
                    return None
                try:
                    load_manifest(child, require_domain=False)
                except ExtensionFailure:
                    continue
                return None
            if package_dir.is_dir():
                residue.append(package_dir)
        service = None
        token = None
        manifest = None
        if state is not None:
            service = context_for(self._bus).install_report
            manifest = _stale_uninstall_manifest(package_id, state, target)
            try:
                # Claim the row before touching files: a live owner in another
                # process makes this fail and leaves the copy untouched.
                token = await service.begin_operation(manifest, "uninstall")
            except ExtensionFailure as exc:
                return _failure(package_id, exc.as_error(), operation="uninstall")
        report = None
        try:
            if residue:
                try:
                    await _retry_residue_removal(residue, package_dir)
                except OSError as exc:
                    _log_remaining_copy(package_dir)
                    report = _copy_failure(package_id, exc)
            if report is None and token is not None:
                try:
                    await service.validate_operation(token, manifest, "uninstall")
                    report = ActivationReport("", package_id, "uninstall", "SUCCESS", None, None)
                except ExtensionFailure as exc:
                    report = _failure(package_id, exc.as_error(), operation="uninstall")
        finally:
            if token is not None:
                await _finish_operation(
                    service,
                    token,
                    report=report,
                    active=self._registry.runtime.get_active(package_id),
                    cleanup_pending=report is not None and report.status != "SUCCESS",
                )
        if token is None:
            return ActivationReport("", package_id, "uninstall", "SUCCESS", None, None)
        return report

    async def reload(self, package_id: str) -> ActivationReport:
        """Hot-switch an active package from its installed copy."""

        check_ids((package_id,), self.prepared_packages.reserved)
        self._require_ready()
        if not self._accepted_versions(package_id):
            return _not_installed(package_id, operation="reload")
        return await self._registry.reload(package_id)

    async def enable_version(
        self,
        package_id: str,
        version: str,
        *,
        source: Path | None = None,
        skip_dependencies: bool = False,
        resume: bool = False,
    ) -> ActivationReport:
        """Load one version and keep every other installed version on disk, unloaded.

        ``source`` is the package to install when the target version is not in the
        store yet; a stored version is re-activated in place. The target is
        persisted as enabled and the previously active version as disabled.
        """

        check_ids((package_id,), self.prepared_packages.reserved)
        self._require_ready()
        if source is not None and not resume:
            self.require_install_ready()
        store = self._registry.package_manager
        active = self._registry.runtime.get_active(package_id)
        stored = store.version_dir(package_id, version)
        accepted_root = stored.resolve()
        if (
            source is None
            and accepted_root not in self._accepted_roots
            and not store.is_managed_root(stored)
        ):
            return _not_installed(package_id, version, operation="enable")
        if active is not None and active.version == version and source is None:
            return ActivationReport(
                plan_id="",
                package_id=package_id,
                operation="enable",
                status="SUCCESS",
                previous_generation=active.generation,
                current_generation=active.generation,
            )
        previous = active.version if active is not None else ""
        if active is not None:
            context = context_for(self._bus)
            with self._preserve_package_data(package_id):
                report = await _disable_installed_package(
                    context,
                    self._bus,
                    self._registry.package_manager.read_manifest(active.root, require_domain=False),
                )
            if report.status != "SUCCESS":
                return report
        if stored.is_dir():
            context = context_for(self._bus)
            report = await _enable_installed_package(
                context,
                self._bus,
                self._registry.package_manager.read_manifest(stored, require_domain=False),
                stored,
                skip_dependencies=skip_dependencies,
            )
        else:
            if source is None:
                raise ExtensionFailure(
                    StatusCode.EXTENSION_PACKAGE_NOT_INSTALLED,
                    package_id=package_id,
                    reason=f"install store has no {package_id} {version}",
                )
            reports = list(await self._install_sources([source], resume=resume))
            report = reports[0] if reports else None
            if report is not None and report.status == "SUCCESS":
                if self._registry.runtime.get_active(package_id) is None and stored.is_dir():
                    context = context_for(self._bus)
                    report = await _enable_installed_package(
                        context,
                        self._bus,
                        self._registry.package_manager.read_manifest(stored, require_domain=False),
                        stored,
                    )
        if report is None or report.status != "SUCCESS":
            if previous:
                await self._restore_version(
                    package_id, previous, skip_dependencies=skip_dependencies,
                )
            return report or ActivationReport(
                plan_id="",
                package_id=package_id,
                operation="enable",
                status="FAILED",
                previous_generation=None,
                current_generation=None,
                error=operation_error(
                    StatusCode.EXTENSION_LOAD_FAILED,
                    package_id=package_id,
                    reason="package did not start",
                ),
            )
        if stored.is_dir():
            self._accepted_roots.add(accepted_root)
        return report

    async def _restore_version(
        self, package_id: str, version: str, *, skip_dependencies: bool = False,
    ) -> None:
        """Best-effort return to the version that was active before a failed switch."""

        root = self._registry.package_manager.version_dir(package_id, version)
        try:
            if not root.is_dir():
                return
            await _enable_installed_package(
                context_for(self._bus),
                self._bus,
                self._registry.package_manager.read_manifest(root, require_domain=False),
                root,
                skip_dependencies=skip_dependencies,
            )
        except Exception:  # noqa: BLE001 - keep the original switch failure
            logger.warning("[ExtensionsV2] failed to restore %s@%s", package_id, version, exc_info=True)

    async def release_missing_version(self, package_id: str, version: str) -> bool:
        """Unload an active instance whose stored copy disappeared from disk.

        ``disable_version`` reads the stored manifest and returns early when the
        copy is gone, so it cannot release such an instance. The install report
        rows are removed through the uninstall path, which also keeps later
        installs from rejecting the id as already active.
        """

        if self._bus is None:
            return False
        active = self._registry.runtime.get_active(package_id)
        if active is None or active.version != version:
            return False
        manifest = Manifest(
            schema_version=1,
            package_id=package_id,
            version=version,
            display_name=None,
            description=None,
            requires_host=None,
            requires_packages=tuple(getattr(active, "requires_packages", ()) or ()),
            extensions=(),
            domain=getattr(active, "domain", None),
        )
        context = context_for(self._bus)
        service = context.install_report
        try:
            token = await service.begin_operation(manifest, "uninstall")
        except ExtensionFailure:
            logger.warning(
                "[ExtensionsV2] could not admit missing-copy release %s@%s",
                package_id, version, exc_info=True,
            )
            return False
        report: ActivationReport
        try:
            await service.validate_operation(token, manifest, "uninstall")
            self._registry.runtime.unpublish(package_id, self._bus)
            report = ActivationReport("", package_id, "uninstall", "SUCCESS", None, None)
        except ExtensionFailure as exc:
            report = ActivationReport(
                "", package_id, "uninstall", "FAILED", None, None, exc.as_error(),
            )
        except Exception:  # noqa: BLE001 - a busy instance stays for the next refresh
            logger.warning(
                "[ExtensionsV2] could not release missing copy %s@%s",
                package_id, version, exc_info=True,
            )
            report = ActivationReport("", package_id, "uninstall", "FAILED", None, None)
        finally:
            await _finish_operation(
                service, token, report=report, active=None, cleanup_pending=False,
            )
        if report.status != "SUCCESS":
            return False
        await self._notify_inactive(package_id)
        return True

    async def prune_missing_report_rows(self) -> None:
        """Drop this host's report rows whose active copy was deleted by hand.

        Core resolves an install against these rows before any management code
        runs, so a stale row keeps failing the reinstall with
        ``EXTENSION_PACKAGE_EXISTS`` even when the ledger and runtime are clean.
        """

        if self._bus is None:
            return
        context = context_for(self._bus)
        service = context.install_report
        try:
            rows = await service.read_packages()
        except Exception:  # noqa: BLE001 - reconciliation must not block the install
            logger.warning("[ExtensionsV2] install report unavailable", exc_info=True)
            return
        store = ExtensionInstallState.for_install_dir(self.install_dir)
        for state in rows.values():
            version = state.active_version
            if not version or state.domain != DOMAIN_AGENT_SERVER:
                continue
            if state.package_id in self.prepared_packages.reserved:
                continue
            if state.process_id != service.process_id:
                continue
            if store.bundle_of(state.package_id) is not None:
                continue
            if (self.install_dir / state.package_id / version).is_dir():
                continue
            manifest = Manifest(
                schema_version=1,
                package_id=state.package_id,
                version=version,
                display_name=None,
                description=None,
                requires_host=None,
                requires_packages=tuple(
                    PackageDependency(package_id, specifier)
                    for package_id, specifier in (state.requires or {}).items()
                ),
                extensions=(),
                domain=DOMAIN_AGENT_SERVER,
            )
            try:
                token = await service.begin_operation(manifest, "uninstall")
            except ExtensionFailure:
                logger.warning(
                    "[ExtensionsV2] could not clean the report row of %s",
                    state.package_id, exc_info=True,
                )
                continue
            try:
                await service.validate_operation(token, manifest, "uninstall")
                report = ActivationReport("", state.package_id, "uninstall", "SUCCESS", None, None)
            except ExtensionFailure as exc:
                report = ActivationReport(
                    "", state.package_id, "uninstall", "FAILED", None, None, exc.as_error(),
                )
            await _finish_operation(service, token, report=report, active=None, cleanup_pending=False)

    async def disable_version(self, package_id: str, version: str) -> ActivationReport:
        """Unload one stored version while keeping its files and manifest."""

        check_ids((package_id,), self.prepared_packages.reserved)
        self._require_ready()
        manager = self._registry.package_manager
        root = manager.version_dir(package_id, version)
        if not root.is_dir() or not has_manifest(root):
            return ActivationReport(
                plan_id="",
                package_id=package_id,
                operation="disable",
                status="SUCCESS",
                previous_generation=None,
                current_generation=None,
            )
        manifest = self._registry.package_manager.read_manifest(root, require_domain=False)
        active = self._registry.runtime.get_active(package_id)
        if active is not None and active.version != version:
            # Another version is loaded; never unpublish it from this version's request.
            return ActivationReport(
                plan_id="",
                package_id=package_id,
                operation="disable",
                status="SUCCESS",
                previous_generation=active.generation,
                current_generation=active.generation,
            )
        with self._preserve_package_data(package_id):
            report = await _disable_installed_package(context_for(self._bus), self._bus, manifest)
        if report.status == "SUCCESS":
            await self._notify_inactive(package_id)
            _record_recovery_change(
                self.install_dir,
                self.report_path.parent,
                "disable",
                (report,),
            )
        return report

    def _standalone_target(self, package_id: str, version: str = "") -> Path | None:
        """Do not let a directory copied after startup override a known version."""
        candidates = []
        for root in self._accepted_versions(package_id):
            if root.parent.parent != self.install_dir or (version and root.name != version):
                continue
            try:
                manifest = self._registry.package_manager.read_manifest(root, require_domain=True)
                self._registry.package_manager.validate_manifest(manifest)
            except ExtensionFailure:
                continue
            if not manifest.is_bundle and manifest.package_id == package_id and manifest.version == root.name:
                candidates.append(root)
        if not version:
            candidates = self.prepared_packages.selected(candidates)
        return max(candidates, key=lambda root: parse_version(root.name), default=None)

    async def set_enabled(self, package_id: str, enabled: bool, *, version: str = "") -> ActivationReport:
        """Keep an installed package while changing whether its handlers are active."""

        check_ids((package_id,), self.prepared_packages.reserved)
        async with self._operation_lock:
            self._require_ready()
            active = self._registry.runtime.get_active(package_id)
            target = active.root if active is not None else self._standalone_target(package_id, version)
            if target is None:
                return _not_installed(package_id, operation="enable" if enabled else "disable")
            if not enabled:
                with self._preserve_package_data(package_id):
                    report = await self._registry.set_enabled(package_id, enabled, root=target)
            else:
                report = await self._registry.set_enabled(package_id, enabled, root=target)
        if report.status == "SUCCESS" and not enabled:
            await self._notify_inactive(package_id)
        if report.status == "SUCCESS":
            _record_recovery_change(
                self.install_dir,
                self.report_path.parent,
                "enable" if enabled else "disable",
                (report,),
            )
        return report

    async def query(self, package_id: str | None = None) -> QueryResult:
        """Return the facts agent-core can confirm for this process."""

        self._require_ready()
        reserved = self.prepared_packages.reserved
        if package_id in reserved:
            return QueryResult()
        result = await self._bus.trigger(
            Event(PACKAGE_QUERY_EVENT, QueryRequest(bus=self._bus, package_id=package_id))
        )
        if not isinstance(result, QueryResult):
            raise ExtensionFailure(
                StatusCode.EXTENSION_LOAD_FAILED,
                reason="package.query returned no query result",
            )
        installed = tuple(
            root for root in result.installed
            if root.resolve() in self._accepted_roots and root.is_relative_to(self.install_dir)
        )
        return replace(
            result, installed=installed,
            active=tuple(row for row in result.active if row.package_id not in reserved),
            packages=tuple(row for row in result.packages if row.package_id not in reserved),
        )

    def _remove_standalone_copy(self, package_id: str, version: str, root: Path) -> None:
        """Delete one standalone copy even when a same id and version member is registered."""

        manager = self._registry.package_manager
        if manager.version_dir(package_id, version).resolve() == root:
            manager.remove_installed(package_id, version, missing_ok=True)
            return
        if not root.is_dir():
            return
        shutil.rmtree(root)
        package_dir = root.parent
        if package_dir.is_dir() and not any(package_dir.iterdir()):
            package_dir.rmdir()

    def _bundle_owns_id(self, package_id: str) -> bool:
        """Return whether a registered bundle member root serves this package id."""

        manager = self._registry.package_manager
        return any(
            manager.is_managed_root(root) and self._accepted_root_matches(root, package_id)
            for root in self._accepted_roots
        )

    def _standalone_versions(self, package_id: str) -> list[Path]:
        package_dir = self.install_dir / package_id
        if not package_dir.is_dir():
            return []
        versions: list[Path] = []
        for path in package_dir.iterdir():
            if path.is_dir() and has_manifest(path):
                versions.append(path.resolve())
        versions.sort(key=lambda path: path.name)
        return versions

    async def _uninstall_standalone_versions(self, package_id: str) -> ActivationReport:
        """Remove every standalone copy while the bundle member keeps running."""

        versions = self._standalone_versions(package_id)
        if not versions:
            return _not_installed(package_id, operation="uninstall")
        report = None
        try:
            for root in versions:
                if root in self._accepted_roots:
                    report = await self._uninstall_version(package_id, root.name)
                    if report.status != "SUCCESS":
                        return report
                    continue
                await asyncio.to_thread(_remove_tree, root)
            package_dir = self.install_dir / package_id
            if package_dir.is_dir() and not any(package_dir.iterdir()):
                await asyncio.to_thread(package_dir.rmdir)
        except OSError as exc:
            return _failure(
                package_id,
                operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason=str(exc)),
                operation="uninstall",
            )
        if report is not None:
            return report
        return ActivationReport(
            plan_id="",
            package_id=package_id,
            operation="uninstall",
            status="SUCCESS",
            previous_generation=None,
            current_generation=None,
        )

    def _accept_version(self, package_id: str, version: str) -> None:
        # Standalone copies always live at <store>/<id>/<version>; version_dir()
        # may resolve to a registered bundle member of the same id/version.
        root = self.install_dir / package_id / version
        if root.is_dir() and has_manifest(root):
            self._accepted_roots.add(root.resolve())

    def _accepted_versions(self, package_id: str) -> tuple[Path, ...]:
        accepted: list[Path] = []
        for root in self._accepted_roots:
            if not self._accepted_root_matches(root, package_id):
                continue
            if not root.is_dir():
                continue
            if not has_manifest(root):
                continue
            accepted.append(root)
        return tuple(accepted)

    def accepted_roots(self, package_id: str | None = None) -> tuple[Path, ...]:
        """Return startup or explicitly installed roots without rescanning the store."""
        roots = {root for root in self._accepted_roots if root.is_relative_to(self.install_dir)}
        if package_id is not None:
            roots = {root for root in roots if self._accepted_root_matches(root, package_id)}
        return tuple(sorted(roots))

    def _accepted_root_matches(self, root: Path, package_id: str) -> bool:
        """Match standard roots by directory and managed roots by manifest identity."""

        if root.parent.name == package_id:
            return True
        manager = self._registry.package_manager
        if not manager.is_managed_root(root):
            return False
        try:
            return self._registry.package_manager.read_manifest(root, require_domain=False).package_id == package_id
        except ExtensionFailure:
            return False

    def accept_version(self, package_id: str, version: str) -> None:
        """Accept a host-materialized copy so later enable/uninstall may use it."""

        self._accept_version(package_id, version)

    def active_packages(self) -> tuple[ActivePackageRecord, ...]:
        """Return active package facts for consumers such as the UI catalog."""

        if self._bus is None:
            return ()
        return self._registry.runtime.active_packages()

    def set_inactive_callback(self, callback: Callable[[str], Awaitable[None]]) -> None:
        """Register a callback invoked after a package stops being active."""

        self._inactive_callback = callback

    async def shutdown(self) -> None:
        """Release active handlers without deleting install copies."""

        if self._conflict_retry_task is not None:
            self._conflict_retry_task.cancel()
            await asyncio.gather(self._conflict_retry_task, return_exceptions=True)
            self._conflict_retry_task = None
        notifications: list[str] = []
        failed: list[str] = []
        async with self._operation_lock:
            if self._bus is None:
                return
            bus = self._bus
            await self._registry.begin_shutdown()
            runtime = self._registry.runtime
            active = {record.package_id: record for record in runtime.active_packages()}
            remaining = set(active)
            while remaining:
                ready = []
                for package_id in sorted(remaining):
                    has_dependent = False
                    for dependent_id in remaining:
                        if dependent_id == package_id:
                            continue
                        dependencies = active[dependent_id].requires_packages
                        if any(dependency.package_id == package_id for dependency in dependencies):
                            has_dependent = True
                            break
                    if not has_dependent:
                        ready.append(package_id)
                if not ready:
                    ready = sorted(remaining)
                for package_id in ready:
                    try:
                        decision = runtime.uninstall_decision(package_id)
                        if decision is not None:
                            logger.warning("[ExtensionsV2] cannot release %s: %s", package_id, decision.code)
                            failed.append(package_id)
                            continue
                        runtime.unpublish(package_id, bus, keep_record=True)
                        await runtime.cleanup_package_resources(
                            package_id, active[package_id].generation, reason="shutdown",
                        )
                        runtime.drop_active(package_id)
                    except Exception:  # noqa: BLE001 - continue releasing independent packages
                        logger.exception("[ExtensionsV2] failed to release package %s", package_id)
                        failed.append(package_id)
                    else:
                        notifications.append(package_id)
                    finally:
                        remaining.discard(package_id)
            if not failed:
                await self._registry.close()
                unconfigure_state(bus)
                unconfigure_store(bus)
                unbind_context(bus)
                self._bus = None
                self._session_start = None
                self._registry = Registry()
                self._startup_loaded = False
                self._startup_roots = None
                self._accepted_roots.clear()
                self._peer_startup_members.clear()
                self._conflict_roots.clear()

        for package_id in notifications:
            await self._notify_inactive(package_id)
        if failed:
            raise ExtensionFailure(
                StatusCode.EXTENSION_LOAD_FAILED,
                reason=f"shutdown could not release packages: {', '.join(failed)}",
            )

    async def _notify_inactive(self, package_id: str) -> None:
        callback = self._inactive_callback
        if callback is None:
            return
        try:
            await callback(package_id)
        except Exception:  # noqa: BLE001 - view cleanup must not fail management
            logger.exception("[ExtensionsV2] inactive callback failed for %s", package_id)

    def _require_ready(self) -> None:
        if self._bus is None:
            raise ExtensionFailure(
                StatusCode.EXTENSION_LOAD_FAILED,
                reason="extension manager is not initialized",
            )


def _failure(package_id: str, error: OperationError, operation: str = "install") -> ActivationReport:
    return ActivationReport(
        plan_id="",
        package_id=package_id,
        operation=operation,
        status="FAILED",
        previous_generation=None,
        current_generation=None,
        error=error,
    )


def _copy_removal_pending(report: ActivationReport | None, root: Path) -> bool:
    """Keep the report row pending while a half-deleted copy still occupies the id."""

    return (
        report is not None
        and report.error is not None
        and report.error.code == "EXTENSION_INSTALL_COPY_FAILED"
        and root.is_dir()
    )


def _copy_failure(package_id: str, cause: OSError) -> ActivationReport:
    return _failure(
        package_id,
        operation_error(
            StatusCode.EXTENSION_INSTALL_COPY_FAILED,
            cause=cause,
            reason="could not remove the stale install copy; retry uninstall",
        ),
        operation="uninstall",
    )


def _log_remaining_copy(root: Path) -> None:
    """Point at the locked files when a copy could not be deleted."""

    try:
        remaining = sorted(path for path in root.rglob("*") if path.is_file())
    except OSError:
        return
    if remaining:
        logger.warning(
            "[ExtensionsV2] uninstall left %s behind: %s",
            root,
            ", ".join(str(path) for path in remaining[:20]),
        )


_COPY_REMOVE_RETRY_DELAYS = (0.25, 0.5, 1.0, 2.0)


async def _retry_copy_removal(remove: Callable[[], None]) -> None:
    """Retry a transient file lock before reporting the managed copy as stuck."""

    for delay in (*_COPY_REMOVE_RETRY_DELAYS, None):
        try:
            await run_file_operation(remove)
            return
        except ExtensionFailure as exc:
            error = exc.as_error()
            if delay is None or error is None or error.code != "EXTENSION_INSTALL_COPY_FAILED":
                raise
        await asyncio.sleep(delay)


def _remove_residue(paths: Sequence[Path], package_dir: Path) -> None:
    for path in paths:
        _remove_tree(path)
    if package_dir.is_dir() and not any(package_dir.iterdir()):
        package_dir.rmdir()


async def _retry_residue_removal(paths: Sequence[Path], package_dir: Path) -> None:
    """Retry a transient file lock while deleting stale copy residue."""

    for delay in (*_COPY_REMOVE_RETRY_DELAYS, None):
        try:
            await asyncio.to_thread(_remove_residue, paths, package_dir)
            return
        except OSError:
            if delay is None:
                raise
        await asyncio.sleep(delay)


def _stale_uninstall_manifest(package_id: str, state: Any, version: str) -> Manifest:
    """Describe the row a stale uninstall finishes without its manifest."""

    pending = state.pending if isinstance(state.pending, Mapping) else None
    requires = dict((pending or {}).get("requires") or {}) if pending else dict(state.requires or {})
    if pending is not None and pending.get("version"):
        version = str(pending["version"])
    return Manifest(
        schema_version=1,
        package_id=package_id,
        version=version or state.active_version or "0.0.0",
        display_name=None,
        description=None,
        requires_host=None,
        requires_packages=tuple(
            PackageDependency(dependency_id, specifier)
            for dependency_id, specifier in requires.items()
        ),
        extensions=(),
        domain=state.domain or DOMAIN_AGENT_SERVER,
    )


def _remove_tree(path: Path) -> None:
    """Delete one standalone directory tree that Core does not manage."""

    if path.is_dir():
        shutil.rmtree(path)


def _resolves_to(candidate: object, expected: Path) -> bool:
    """Return whether a recorded root is the copy at ``expected``."""

    try:
        return Path(str(candidate)).expanduser().resolve() == expected
    except (OSError, ValueError):
        return False


def _not_installed(
    package_id: str,
    version: str = "",
    *,
    operation: str,
) -> ActivationReport:
    suffix = f" {version}" if version else ""
    return ActivationReport(
        plan_id="",
        package_id=package_id,
        operation=operation,
        status="FAILED",
        previous_generation=None,
        current_generation=None,
        error=operation_error(
            StatusCode.EXTENSION_PACKAGE_NOT_INSTALLED,
            package_id=package_id,
            reason=f"install store has no accepted {package_id}{suffix}",
        ),
    )


def _classify_startup_roots(
    roots: Sequence[Path],
) -> tuple[list[Path], set[str], list[tuple[Path, Manifest]]]:
    backend_roots = []
    backend_ids = set()
    webui = []
    for root in roots:
        try:
            manifest = load_manifest(root)
        except ExtensionFailure:
            # Preserve Core's diagnostics for unreadable or malformed manifests.
            backend_roots.append(root)
            continue
        if manifest.domain == DOMAIN_WEBUI:
            webui.append((root, manifest))
        else:
            backend_roots.append(root)
            backend_ids.add(manifest.package_id)
    return backend_roots, backend_ids, webui


def _record_recovery_change(
    install_dir: Path,
    data_dir: Path,
    action: str,
    reports: Sequence[ActivationReport],
) -> None:
    """Persist successful state transitions without changing their result."""
    package_ids = [report.package_id for report in reports if report.status == "SUCCESS"]
    if not package_ids:
        return
    try:
        SystemPluginRecovery(install_dir, data_dir).record(action, package_ids)
    except Exception:  # noqa: BLE001 - recovery history must not break a successful operation
        logger.warning("[ExtensionsV2] could not record system plugin recovery history", exc_info=True)

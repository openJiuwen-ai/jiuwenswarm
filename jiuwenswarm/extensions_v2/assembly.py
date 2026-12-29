# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AgentServer assembly for Extensions V2: event bus, packages and WebUI."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openjiuwen.core.events import (
    Event, EventHandler, EventType, ExtensionEventBus, HandlerId, HandlerLevel, MatchPattern, PackageMetadata,
)
from openjiuwen.core.extension import ExtensionFailure, PackageResourceCleanup

from jiuwenswarm.extensions_v2 import bootstrap
from jiuwenswarm.common.version import get_runtime_version
from jiuwenswarm.extensions_v2.session_authorization.service import AuthorizationCaller, SessionAuthorizationService
from jiuwenswarm.extensions_v2.session_compaction.service import SessionCompactionService
from jiuwenswarm.extensions_v2.session_measure.service import SessionMeasurementService
from jiuwenswarm.extensions_v2.session_tags.dispatch import SessionTagService
from jiuwenswarm.extensions_v2.event_types.matching import match_pattern_subset
from jiuwenswarm.extensions_v2.event_types.server_start import SERVER_START, ServerStartInput
from jiuwenswarm.extensions_v2.event_types.session_create import SESSION_CREATE_EVENT, creation_handler
from jiuwenswarm.extensions_v2.event_types.session_measure import SESSION_MEASURE_EVENT
from jiuwenswarm.extensions_v2.event_types.session_queries import SessionQueryError
from jiuwenswarm.server.runtime.session.query_state import SessionStateReader
from jiuwenswarm.extensions_v2.config import (
    InstallReportSettings,
    resolve_install_dir, resolve_state_dir, resolve_store_dir,
    resolve_install_report_path, resolve_install_report_settings,
)
from jiuwenswarm.extensions_v2.event_types.session_start import SessionStartEventBus
from jiuwenswarm.extensions_v2.event_types.server_end import SERVER_END, ServerEndInput, register_server_end_event
from jiuwenswarm.extensions_v2.management import ExtensionManager
from jiuwenswarm.extensions_v2.webui.contributions import WebUICatalogService
from jiuwenswarm.extensions_v2.webui.runtime import WebUIRuntime
from jiuwenswarm.extensions_v2.webui.transport import RenderTransport
from jiuwenswarm.common.system_plugin_recovery import begin_system_plugin_recovery_session

logger = logging.getLogger(__name__)


class _AgentServerEventBus(SessionStartEventBus):
    """Track live subscriptions used to skip unnecessary work before dispatch."""

    def __init__(self) -> None:
        self._model_handlers: dict[HandlerId, str] = {}
        self._measure_handlers: set[HandlerId] = set()
        self._create_handlers: dict[HandlerId, MatchPattern] = {}
        super().__init__()

    def register_event_handler(
        self,
        event_type: EventType,
        handler: EventHandler,
        match_pattern: MatchPattern,
        handler_level: HandlerLevel = HandlerLevel.USER,
        *,
        package_metadata: PackageMetadata | None = None,
    ) -> HandlerId:
        from jiuwenswarm.extensions_v2.event_types.model_before_bind import EVENT, PACKAGE, SUBSCRIPTION

        token = None
        if event_type == EVENT:
            if not isinstance(package_metadata, PackageMetadata) or match_pattern:
                raise ValueError("model.before_bind requires package metadata and an empty match pattern")
            if package_metadata.package_id != PACKAGE:
                raise ValueError("model.before_bind is reserved for model-routing")
            import secrets
            token = secrets.token_hex(16)
            match_pattern = {SUBSCRIPTION: token}
        if event_type == SESSION_CREATE_EVENT:
            if set(match_pattern) - {"mode", "work_mode"}:
                raise ValueError("session.create supports mode and work_mode matchers")
            handler = creation_handler(handler)
        handler_id = super().register_event_handler(
            event_type, handler, match_pattern, handler_level, package_metadata=package_metadata,
        )
        if event_type == SESSION_MEASURE_EVENT:
            self._measure_handlers.add(handler_id)
        elif event_type == SESSION_CREATE_EVENT:
            self._create_handlers[handler_id] = dict(match_pattern)
        if token:
            self._model_handlers[handler_id] = token
        return handler_id

    def model_subscription(self, published):
        tokens = [self._model_handlers.get(key) for key in published if key in self._model_handlers]
        return tokens[0] if len(tokens) == 1 else None

    def unregister_event_handler(self, handler_id: HandlerId) -> None:
        super().unregister_event_handler(handler_id)
        self._model_handlers.pop(handler_id, None)
        self._measure_handlers.discard(handler_id)
        self._create_handlers.pop(handler_id, None)

    def unregister_event_type(self, event_type: EventType) -> None:
        super().unregister_event_type(event_type)
        if event_type == "model.before_bind":
            self._model_handlers.clear()
        if event_type == SESSION_MEASURE_EVENT:
            self._measure_handlers.clear()
        elif event_type == SESSION_CREATE_EVENT:
            self._create_handlers.clear()

    def has_create_subscribers(self, mode: str, work_mode: str) -> bool:
        """Check for matching creation hooks before serializing requests with the same token."""
        fields = {"mode": mode, "work_mode": work_mode}
        return any(match_pattern_subset(fields, pattern) for pattern in self._create_handlers.values())

    def has_measure_subscribers(self) -> bool:
        return bool(self._measure_handlers)


@dataclass(frozen=True, slots=True)
class ExtensionAssembly:
    """Objects owned by one AgentServer process for the lifetime of the runtime."""

    bus: _AgentServerEventBus
    manager: ExtensionManager
    webui: WebUIRuntime
    transport: RenderTransport
    compact: SessionCompactionService
    authorization: SessionAuthorizationService
    tags: SessionTagService
    measurement: SessionMeasurementService
    state_reader: SessionStateReader | None = None


_ASSEMBLY: ExtensionAssembly | None = None
_LOCK = asyncio.Lock()
_LOCAL_CLI: Any = None

#: Delays between bounded retries when another host still owns the install scope.
_ASSEMBLY_RETRY_DELAYS = (0.5, 2.0)
_TRANSIENT_REPORT_REASONS = (
    "report lock timeout",
    "report I/O failed",
    "cannot read report",
    "report missing while an installation owner is alive",
    "owner lock has no matching process registration",
)


def _is_transient_assembly_failure(exc: BaseException) -> bool:
    """True when another host is still releasing the shared install scope."""

    if not isinstance(exc, ExtensionFailure):
        return False
    status = getattr(getattr(exc, "status", None), "name", "")
    if status == "EXTENSION_PACKAGE_BUSY":
        return True
    if status != "EXTENSION_REPORT_FAILED":
        return False
    reason = str((getattr(exc, "params", None) or {}).get("reason") or "")
    return any(reason.startswith(prefix) for prefix in _TRANSIENT_REPORT_REASONS)


def _package_cleanup_callbacks(
    assembly: ExtensionAssembly,
) -> tuple[PackageResourceCleanup, PackageResourceCleanup]:
    """Return the cleanup callbacks bound to one assembly attempt."""

    async def cleanup_package_views(package_id: str, generation: int, reason: str) -> None:
        # Shutdown clears views in webui.shutdown(); do not fail package
        # release because a single clear could not be delivered.
        if reason == "shutdown":
            return
        await assembly.webui.drop_package(package_id, generation=generation)
        if reason == "reload":
            await assembly.webui.notify_packages_changed([package_id])

    async def cleanup_package_authorization(package_id: str, generation: int, reason: str) -> None:
        assembly.authorization.revoke_package(package_id, generation)
        from jiuwenswarm.agents.harness.common.memory.system_plugin import cleanup_memory_package

        await cleanup_memory_package(package_id, generation)

    return cleanup_package_views, cleanup_package_authorization


def _host_registrations(
    assembly: ExtensionAssembly, server: Any,
) -> tuple[Callable[[ExtensionEventBus], None], Callable[[ExtensionEventBus], None]]:
    """Return the host event/handler registrations for one assembly attempt."""

    def register_event_types(bus: ExtensionEventBus) -> None:
        bootstrap.register_event_types(bus, assembly.webui, state_reader=assembly.state_reader)
        register_server_end_event(bus)

    def register_handlers(bus: ExtensionEventBus) -> None:
        bootstrap.register_handlers(
            bus,
            assembly.webui,
            file_service=getattr(server, "session_workspace_files", None),
            surface_reader=getattr(server, "session_surfaces", None),
            compact_service=assembly.compact,
            authorization_service=assembly.authorization,
            request_invocation_guard=assembly.manager.is_active_invocation,
            tag_service=assembly.tags,
            measurement_service=assembly.measurement,
        )

    return register_event_types, register_handlers


async def install_extensions(server: Any = None) -> ExtensionAssembly | None:
    """Assemble Extensions V2 once; a failure disables the feature, not the server.

    Startup contention on the shared install scope is retried a bounded number
    of times; every other failure stays one-shot. Each retry builds a fresh
    event bus, so a failed attempt leaves no registry bound to the next one.
    """

    global _ASSEMBLY, _LOCAL_CLI
    async with _LOCK:
        if _ASSEMBLY is not None:
            return _ASSEMBLY
        # Resolving extension paths reads config.yaml; the first read imports
        # openjiuwen.symphony. Keep that work off the event loop.
        try:
            install_dir = await asyncio.to_thread(resolve_install_dir)
            report_path = await asyncio.to_thread(resolve_install_report_path)
            settings = await asyncio.to_thread(resolve_install_report_settings)
            store_dir = await asyncio.to_thread(resolve_store_dir)
            state_dir = await asyncio.to_thread(resolve_state_dir)
            from agent_gateway.common.extension_workspace import prepare_copied_extension_workspace

            await asyncio.to_thread(prepare_copied_extension_workspace, install_dir, report_path)
        except Exception:  # noqa: BLE001 - a broken install layout disables extensions, not the server
            logger.exception("[ExtensionsV2] extension assembly is unavailable")
            return None
        try:
            await asyncio.to_thread(
                begin_system_plugin_recovery_session,
                install_dir,
                report_path.parent,
            )
        except Exception:  # noqa: BLE001 - recovery history must not block extension startup
            logger.warning(
                "[ExtensionsV2] could not create system plugin recovery startup record",
                exc_info=True,
            )
        assembly: ExtensionAssembly | None = None
        for delay in (*_ASSEMBLY_RETRY_DELAYS, None):
            try:
                candidate = _build_assembly(
                    server,
                    install_dir=install_dir,
                    report_path=report_path,
                    settings=settings,
                    store_dir=store_dir,
                    state_dir=state_dir,
                )
                views_cleanup, authorization_cleanup = _package_cleanup_callbacks(candidate)
                host_event_types, host_handlers = _host_registrations(candidate, server)
                await candidate.manager.init(
                    candidate.bus,
                    host_version=_host_version(),
                    cleanup_callbacks=(views_cleanup, authorization_cleanup),
                    host_event_types=host_event_types,
                    host_handlers=host_handlers,
                )
                if candidate.manager.state_store is not None and candidate.manager.state_dependencies is not None:
                    candidate.webui.bind_state(
                        candidate.manager.state_store,
                        candidate.manager.state_dependencies,
                    )
            except Exception as exc:  # noqa: BLE001 - extensions must not block chat startup
                if delay is None or not _is_transient_assembly_failure(exc):
                    logger.exception("[ExtensionsV2] assembly failed; extension features are unavailable")
                    return None
                logger.warning(
                    "[ExtensionsV2] assembly failed transiently; retrying in %.1fs: %s",
                    delay,
                    exc,
                )
                await asyncio.sleep(delay)
                continue
            assembly = candidate
            break
        if assembly is None:  # pragma: no cover - every failure above returns or retries
            return None

        await _activate_installed(
            assembly.manager, install_dir=install_dir, report_path=report_path,
        )
        _wire_team_extension_bus(assembly.bus)
        try:
            _publish_extension_bus(assembly.bus)
        except Exception:  # noqa: BLE001 - bus publish must not block assembly registration
            logger.exception("[ExtensionsV2] failed to publish the AgentLoop extension bus")
        _ASSEMBLY = assembly
        try:
            from jiuwenswarm.extensions_v2.management.local_cli import start_local_cli

            _LOCAL_CLI = await start_local_cli()
        except Exception:  # noqa: BLE001 - CLI unavailability must not disable the host
            logger.exception("[ExtensionsV2] local CLI unavailable")
        logger.info("[ExtensionsV2] assembly ready")
        return assembly


def assembly_starting() -> bool:
    """True while a bootstrap holds the assembly lock."""
    return _LOCK.locked()



def get_extension_manager() -> ExtensionManager | None:
    return _ASSEMBLY.manager if _ASSEMBLY is not None else None


def get_extension_bus() -> _AgentServerEventBus | None:
    return _ASSEMBLY.bus if _ASSEMBLY is not None else None


async def notify_server_start() -> None:
    """Notify active packages without binding a session or delaying admission."""
    bus = get_extension_bus()
    if bus is None:
        return
    await bus.trigger(Event(SERVER_START, ServerStartInput()))


def get_webui_runtime() -> WebUIRuntime | None:
    return _ASSEMBLY.webui if _ASSEMBLY is not None else None


async def drop_webui_session(session_id: str, *, permanent: bool = True) -> None:
    """Best-effort cleanup of WebUI render state for a closed, archived, or deleted session."""

    sid = str(session_id or "").strip()
    if not sid:
        return
    try:
        runtime = get_webui_runtime()
        if runtime is None:
            return
        await runtime.drop_session(sid, permanent=permanent)
    except Exception:  # noqa: BLE001 - WebUI cleanup must not block session lifecycle
        logger.warning(
            "[ExtensionsV2] failed to drop WebUI session state: session_id=%s",
            sid,
            exc_info=True,
        )


async def reopen_webui_session(session_id: str) -> None:
    """Best-effort removal of a restored session's closed-resource fence."""

    sid = str(session_id or "").strip()
    if not sid:
        return
    try:
        runtime = get_webui_runtime()
        if runtime is None:
            return
        await runtime.reopen_session(sid)
    except Exception:  # noqa: BLE001 - WebUI cleanup must not block session lifecycle
        logger.warning(
            "[ExtensionsV2] failed to reopen WebUI session state: session_id=%s",
            sid,
            exc_info=True,
        )


def get_compaction_service() -> SessionCompactionService | None:
    return _ASSEMBLY.compact if _ASSEMBLY is not None else None


def get_authorization_service() -> SessionAuthorizationService | None:
    """Return the host binding service; no credential collector is installed."""
    return _ASSEMBLY.authorization if _ASSEMBLY is not None else None


def get_measurement_service() -> SessionMeasurementService | None:
    return _ASSEMBLY.measurement if _ASSEMBLY is not None else None


async def shutdown_extensions() -> None:
    """Release active views and package handlers without deleting install copies."""

    global _ASSEMBLY, _LOCAL_CLI
    async with _LOCK:
        assembly = _ASSEMBLY
        if assembly is None:
            return
        try:
            await assembly.bus.trigger(Event(SERVER_END, ServerEndInput(reason="worker_exit")))
        except Exception:
            logger.exception("[ExtensionsV2] server.end handler failed")
        if _LOCAL_CLI is not None:
            await _LOCAL_CLI.close()
            _LOCAL_CLI = None
        try:
            _publish_extension_bus(None)
        except Exception:  # noqa: BLE001 - withdrawing the bus must not block teardown
            logger.exception("[ExtensionsV2] failed to withdraw the AgentLoop extension bus")
        try:
            from jiuwenswarm.extensions_v2.management import containers

            await containers.cancel_retries()
        except Exception:  # noqa: BLE001 - retry cleanup must not block teardown
            logger.warning("[ExtensionsV2] failed to cancel package retries", exc_info=True)
        try:
            await assembly.measurement.close()
            await assembly.compact.close()
            await assembly.webui.stop_state_refresh()
            await assembly.manager.shutdown()
        finally:
            assembly.authorization.close()
        await assembly.webui.shutdown()
        _ASSEMBLY = None


def _wire_team_extension_bus(bus: ExtensionEventBus) -> None:
    """Hand the bus to the team runtime manager so team builds go through it.

    Soft-gated like the bootstrap registrations: an agent-core without the
    team extension surface keeps the rest of the assembly alive.
    """

    try:
        from openjiuwen.core.runner import Runner
    except ImportError as exc:
        logger.warning("[ExtensionsV2] team bus wiring unavailable (agent-core too old): %s", exc)
        return
    Runner.set_team_extension_bus(bus)


def _publish_extension_bus(bus: ExtensionEventBus | None) -> None:
    """Publish (or withdraw with ``None``) the bus AgentLoop tool events go through.

    Soft-gated: an agent-core without ``Runner.set_extension_bus`` keeps
    AgentLoop on its direct path.
    """

    try:
        from openjiuwen.core.runner import Runner
    except ImportError as exc:
        logger.warning("[ExtensionsV2] AgentLoop bus publishing unavailable (agent-core too old): %s", exc)
        return

    set_extension_bus = getattr(Runner, "set_extension_bus", None)
    if set_extension_bus is None:
        logger.warning("[ExtensionsV2] AgentLoop bus publishing unavailable (agent-core too old)")
        return
    set_extension_bus(bus)


def _build_assembly(
    server: Any,
    *,
    install_dir: Path,
    report_path: Path,
    settings: InstallReportSettings,
    store_dir: Path,
    state_dir: Path,
) -> ExtensionAssembly:
    bus = _AgentServerEventBus()
    manager = ExtensionManager(
        install_dir,
        report_path=report_path,
        poll_interval=settings.poll_interval,
        dependency_timeout=settings.dependency_timeout,
        lock_timeout=settings.lock_timeout,
        store_dir=store_dir,
        state_dir=state_dir,
    )
    transport = RenderTransport(push=_push_from(server))
    catalog = WebUICatalogService(manager.active_packages)
    webui = WebUIRuntime(
        bus=bus,
        transport=transport,
        catalog=catalog,
        workspace_locator=_workspace_locator(server),
    )
    compact = SessionCompactionService(
        bus, policy_epoch=lambda: tuple((record.package_id, id(record)) for record in manager.active_packages()),
        invocation_guard=manager.is_active_invocation,
    )
    authorization = _build_authorization_service(bus, manager)
    tags = SessionTagService(bus, invocation_guard=manager.is_active_invocation)
    measurement = SessionMeasurementService(
        bus, invocation_guard=manager.is_active_invocation, has_subscribers=bus.has_measure_subscribers,
    )

    def snapshot(session_id: str):
        # Peek at the existing host runtime; _execution_runtime() may create one.
        runtime = getattr(server, "_runtime", None)
        getter = getattr(runtime, "get_session_snapshot", None)
        current_manager = getattr(server, "_agent_manager", None)
        if not callable(getter):
            raise SessionQueryError("STATE_UNAVAILABLE")
        if current_manager is not None and getattr(runtime, "agent_manager", None) is not current_manager:
            # Never answer with a previous manager's runtime or create a new one.
            raise SessionQueryError("STATE_UNAVAILABLE")
        return getter(session_id)

    return ExtensionAssembly(bus=bus, manager=manager, webui=webui, transport=transport,
                             compact=compact, authorization=authorization, tags=tags,
                             measurement=measurement, state_reader=SessionStateReader(snapshot))


def _build_authorization_service(bus: ExtensionEventBus, manager: ExtensionManager) -> SessionAuthorizationService:
    def supported() -> bool:
        return (manager.registry.is_ready
                and callable(getattr(manager.registry.runtime, "is_active_invocation", None))
                and callable(getattr(manager.registry.runtime, "invocation_generation", None)))

    def live(caller: AuthorizationCaller) -> bool:
        if not manager.registry.is_ready:
            return False
        metadata = caller.metadata
        active = manager.registry.runtime.get_active(metadata.package_id)
        return bool(active is not None and active.generation == caller.generation
                    and active.version == metadata.package_version and active.root == metadata.root)

    def caller_for_ops(ops) -> AuthorizationCaller | None:
        if not supported() or not manager.is_active_invocation(ops):
            return None
        metadata = ops.package_metadata
        if metadata is None:
            return None
        generation = manager.registry.runtime.invocation_generation(ops)
        if generation is None:
            return None
        caller = AuthorizationCaller(metadata, generation)
        return caller if live(caller) else None

    return SessionAuthorizationService(bus, caller_for_ops=caller_for_ops,
                                       caller_is_live=live, supported=supported)


async def _activate_installed(
    manager: ExtensionManager, *, install_dir: Path, report_path: Path,
) -> None:
    try:
        from jiuwenswarm.extensions_v2.management import containers

        containers.register_active_managed_roots(manager)
    except Exception:  # noqa: BLE001 - registration failure must not block standalone packages
        logger.exception("[ExtensionsV2] failed to register bundle member roots")
    try:
        await manager.load_installed()
    except Exception:  # noqa: BLE001 - one bad package must not disable the rest
        logger.exception("[ExtensionsV2] failed to activate installed packages")
    if manager.startup_pending:
        return
    try:
        from jiuwenswarm.extensions_v2.management import containers

        await containers.recover_containers(manager)
    except Exception:  # noqa: BLE001 - recovery must not block chat startup
        logger.exception("[ExtensionsV2] failed to recover package containers")
    try:
        from jiuwenswarm.common.system_plugin_recovery import SystemPluginRecovery

        def _settle_startup() -> None:
            SystemPluginRecovery(install_dir, report_path.parent).settle_startup()

        await asyncio.to_thread(_settle_startup)
    except Exception:  # noqa: BLE001 - recovery history must not block startup
        logger.warning("[ExtensionsV2] could not settle system plugin recovery startup record", exc_info=True)


def _push_from(server: Any) -> Any:
    return server if callable(getattr(server, "send_push", None)) else None


def _workspace_locator(server: Any) -> Any:
    locate = getattr(getattr(server, "session_workspace_files", None), "workspace", None)
    return locate if callable(locate) else None


def _host_version() -> str:
    return get_runtime_version()

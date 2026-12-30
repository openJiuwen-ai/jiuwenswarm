# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""WebUI runtime: event registration, render entry and upstream dispatch."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from weakref import WeakValueDictionary

from openjiuwen.core.events import (
    OPS_BUILD_EVENT_TYPE,
    Event,
    EventHandlerOps,
    ExtensionEventBus,
    HandlerLevel,
    SessionContext,
)
from openjiuwen.core.extension.data import JsonState, StateAddress, StateDependencies

from jiuwenswarm.extensions_v2.event_types.webui import register_webui_events
from jiuwenswarm.extensions_v2.handler_ops.ui import build_webui_ops_build_handler
from jiuwenswarm.extensions_v2.webui.action_validation import _same_json, validate_upstream
from jiuwenswarm.extensions_v2.webui.call_context import (
    WebUIConnectionContext,
    bind_connection,
    current_connection,
)
from jiuwenswarm.extensions_v2.webui.artifact_preview import (
    ArtifactPreviewError,
    ArtifactPreviewFileRef,
    ArtifactPreviewRefService,
    DEFAULT_PREVIEW_TIMEOUT_SECONDS,
)
from jiuwenswarm.extensions_v2.webui.constants import (
    CLEAR_REASON_SHUTDOWN,
    CODE_DELIVERY_FAILED,
    CODE_PREVIEW_TIMEOUT,
    SlotScope,
    WebUIEvent,
    slot_spec,
)
from jiuwenswarm.extensions_v2.webui.contributions import WebUICatalogService
from jiuwenswarm.extensions_v2.webui.core_handlers.action_core import build_action_core_handler
from jiuwenswarm.extensions_v2.webui.core_handlers.render_core import build_render_core_handler, clear_frame
from jiuwenswarm.extensions_v2.webui.models import (
    RenderFrame,
    RenderNode,
    RenderTarget,
    UiActionInput,
    UiActionOutput,
    UiRenderInput,
    UiRenderOutput,
)
from jiuwenswarm.extensions_v2.webui.registry import ActiveRenderRegistry, RenderInstance
from jiuwenswarm.extensions_v2.webui.schema import apply_slot_scope
from jiuwenswarm.extensions_v2.webui.transport import RenderTransport
from jiuwenswarm.extensions_v2.webui.resources import WebUIResourceService

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _StateRenderSource:
    """Target, optional tree input and trusted route used for an automatic rebuild."""

    target: RenderTarget
    base_root: RenderNode | None
    session_context: SessionContext | None
    connection_id: str
    user_id: str
    channel_id: str


@dataclass(slots=True)
class _RenderAction:
    task: asyncio.Task[object] | None
    target_key: str
    state_changed: bool = False
    delivery: tuple[RenderInstance, int, bool] | None = None


class WebUIRuntime:
    """Own the WebUI event types, render registry and downstream transport."""

    def __init__(
        self,
        *,
        bus: ExtensionEventBus,
        transport: RenderTransport,
        registry: ActiveRenderRegistry | None = None,
        catalog: WebUICatalogService | None = None,
        workspace_locator: Callable[[str, str], Awaitable[object]] | None = None,
    ) -> None:
        self.bus = bus
        self.transport = transport
        self.registry = registry or ActiveRenderRegistry()
        self._catalog = catalog or WebUICatalogService(lambda: ())
        self.resources = WebUIResourceService(self._catalog)
        self.artifact_previews = ArtifactPreviewRefService(self._catalog)
        self._locate_workspace = workspace_locator
        self._ready_clients: dict[tuple[str, str], None] = {}
        self._connections: WeakValueDictionary[str, WebUIConnectionContext] = WeakValueDictionary()
        self._states: JsonState | None = None
        self._state_dependencies: StateDependencies | None = None
        self._state_unsubscribe: Callable[[], None] | None = None
        self._state_loop: asyncio.AbstractEventLoop | None = None
        self._state_sources: dict[str, _StateRenderSource] = {}
        self._state_refresh_pending: dict[str, _RenderAction | None] = {}
        self._state_refresh_active: dict[str, _RenderAction | None] = {}
        self._state_refresh_tasks: dict[str, asyncio.Task[None]] = {}
        self._state_stopped = False
        self._render_action: ContextVar[_RenderAction | None] = ContextVar("webui_render_action", default=None)
        self._render_has_input_tree: ContextVar[bool] = ContextVar("webui_render_has_input_tree", default=False)

    def bind_state(self, states: JsonState, dependencies: StateDependencies) -> None:
        """Bind Core's state collector to delivered WebUI targets once."""

        if self._state_unsubscribe is not None:
            raise RuntimeError("WebUI state dependencies are already bound")
        self._states = states
        self._state_dependencies = dependencies
        self._state_loop = asyncio.get_running_loop()
        self._state_stopped = False
        self._state_unsubscribe = states.changes.subscribe(self._on_state_changed)

    def register_event_types(self, bus: ExtensionEventBus | None = None) -> None:
        """Register ui.* event types and their CORE handlers."""

        target = bus or self.bus
        register_webui_events(
            target,
            build_render_core_handler(
                self.transport,
                self.registry,
                on_delivered=self._state_render_delivered,
                on_dropped=self._drop_state_target,
                reuse_frame=self._reuse_state_render,
            ),
            build_action_core_handler(self.registry),
        )

    def register_handlers(self, bus: ExtensionEventBus | None = None) -> None:
        """Register the BUILTIN handler that publishes ``ops.ui.render``."""

        target = bus or self.bus
        target.register_event_handler(
            OPS_BUILD_EVENT_TYPE,
            build_webui_ops_build_handler(
                target,
                WebUIEvent.RENDER.value,
                render=self.render,
                resources=self.resources,
                artifact_previews=self.artifact_previews,
            ),
            {},
            HandlerLevel.BUILTIN,
        )

    def register_events(self, bus: ExtensionEventBus | None = None) -> None:
        """Register event types and handlers for standalone hosts and tests."""

        self.register_event_types(bus)
        self.register_handlers(bus)

    def catalog(self) -> WebUICatalogService:
        """Return the catalog derived from the active packages."""

        return self._catalog

    async def render(
        self,
        request: UiRenderInput,
        session_context: SessionContext | str | None = None,
    ) -> UiRenderOutput | None:
        """Host entry: trigger ui.render; framing and delivery happen in the CORE handler."""

        context = _as_session_context(session_context)
        connection = current_connection()
        metadata = context.metadata if context is not None else {}
        connection_id = (
            connection.connection_id if connection is not None
            else str(metadata.get("ws_id") or request.target.connection_id).strip()
        )
        user_id = connection.user_id if connection is not None else str(metadata.get("user_id") or "")
        channel_id = connection.channel_id if connection is not None else str(metadata.get("channel_id") or "web")
        output = await self._render_with_route(
            request,
            context,
            connection_id=connection_id,
            user_id=user_id,
            channel_id=channel_id,
        )
        return output if isinstance(output, UiRenderOutput) else None

    async def _render_with_route(
        self,
        request: UiRenderInput,
        context: SessionContext | None,
        *,
        connection_id: str,
        user_id: str,
        channel_id: str,
    ) -> object:
        dependencies = self._state_dependencies
        with self._connection_scope(connection_id, user_id=user_id, channel_id=channel_id):
            if dependencies is None:
                return await self.bus.trigger(Event(WebUIEvent.RENDER.value, request), context)
            target, _ = apply_slot_scope(request.target, connection_id)
            with dependencies.collect(target.key):
                token = self._render_has_input_tree.set(request.root is not None)
                try:
                    return await self.bus.trigger(Event(WebUIEvent.RENDER.value, request), context)
                finally:
                    self._render_has_input_tree.reset(token)

    def _current_render_action(self, target_key: str) -> tuple[_RenderAction | None, bool]:
        task = asyncio.current_task()
        if task is not None and task is self._state_refresh_tasks.get(target_key):
            return self._state_refresh_active.get(target_key), True
        action = self._render_action.get()
        if action is None or action.task is not task or action.target_key != target_key:
            return None, False
        return (action if action.state_changed else None), False

    async def _reuse_state_render(
        self,
        frame: RenderFrame,
        instance: RenderInstance,
        ops: EventHandlerOps | None,
    ) -> bool:
        """Reuse a delivered frame from the other render path of this action."""

        action, automatic = self._current_render_action(frame.target.key)
        paired = False
        if action is not None and action.delivery is not None:
            previous_instance, revision, previous_automatic = action.delivery
            paired = (
                previous_instance is instance
                and revision == instance.revision
                and automatic != previous_automatic
            )
        dependencies = self._state_dependencies
        render_id = dependencies.current_build if dependencies is not None else None
        same_reads = False
        if automatic and dependencies is not None and render_id is not None:
            reads = dict(dependencies.reads(render_id))
            same_reads = bool(reads) and reads == dependencies.target_reads().get(frame.target.key)
        if not paired and not same_reads:
            return False
        delivered = replace(
            frame,
            root=instance.root,
            mode=instance.mode,
            visible_when=instance.visible_when,
            open_when=instance.open_when,
        )
        if not _same_json(frame.to_payload(), delivered.to_payload()):
            return False
        if paired and action is not None:
            action.delivery = None
        try:
            await self._commit_state_reads(frame.target, ops)
        except Exception:  # noqa: BLE001 - the equivalent frame was already delivered
            logger.exception("[WebUI] could not commit state dependencies: %s", frame.target.key)
        return True

    async def _state_render_delivered(
        self,
        request: UiRenderInput,
        ops: EventHandlerOps | None,
    ) -> None:
        """Commit reads only after the exact frame reached the transport."""

        action, automatic = self._current_render_action(request.target.key)
        instance = self.registry.get(request.target)
        if action is not None and instance is not None:
            action.delivery = (instance, instance.revision, automatic)
        await self._commit_state_reads(request.target, ops)

    async def _commit_state_reads(
        self,
        target: RenderTarget,
        ops: EventHandlerOps | None,
    ) -> None:
        states = self._states
        dependencies = self._state_dependencies
        # Core stores the active build in a ContextVar. It remains bound to
        # this render task across transport awaits and cannot observe another
        # target's concurrent collector.
        render_id = dependencies.current_build if dependencies is not None else None
        if states is None or dependencies is None or render_id is None:
            return
        reads = dict(dependencies.reads(render_id))
        action, automatic = self._current_render_action(target.key)
        if not reads and not automatic and self._render_has_input_tree.get():
            if action is not None and target.key in self._state_sources:
                # A prebuilt frame in the state-changing action keeps the last rebuild source.
                return
        dependencies.commit(render_id, target.key)
        instance = self.registry.get(target)
        if instance is None:
            dependencies.drop_target(target.key)
            self._state_sources.pop(target.key, None)
            return
        if reads:
            connection = current_connection()
            context = ops.session_context if ops is not None else None
            # Renderers that were given a tree can keep updating their last state-derived snapshot.
            self._state_sources[target.key] = _StateRenderSource(
                target=instance.target,
                base_root=instance.root if self._render_has_input_tree.get() else None,
                session_context=context,
                connection_id=instance.target.connection_id,
                user_id=connection.user_id if connection is not None else "",
                channel_id=connection.channel_id if connection is not None else "web",
            )
        else:
            self._state_sources.pop(target.key, None)
        if reads and await states.changed_since(reads):
            self._schedule_state_targets((target.key,))

    def _on_state_changed(self, address: StateAddress, version: int) -> None:
        """Enqueue affected targets without running UI work in the state write path."""

        del version
        dependencies = self._state_dependencies
        loop = self._state_loop
        if self._state_stopped or dependencies is None or loop is None:
            return
        targets = dependencies.targets(address)
        if not targets:
            return
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if running_loop is not loop:
            loop.call_soon_threadsafe(self._schedule_state_targets, targets)
            return

        action = self._render_action.get()
        if action is not None and action.task is asyncio.current_task() and action.target_key in targets:
            action.state_changed = True
        else:
            action = None
        self._schedule_state_targets(targets, action)

    def _schedule_state_targets(self, target_keys: tuple[str, ...], action: _RenderAction | None = None) -> None:
        if self._state_stopped:
            return
        for target_key in target_keys:
            if target_key not in self._state_sources:
                continue
            cause = action if action is not None and action.target_key == target_key else None
            pending = self._state_refresh_pending.get(target_key, cause)
            # Coalesced writes from different sources cannot be paired to one action.
            self._state_refresh_pending[target_key] = cause if cause is pending else None
            task = self._state_refresh_tasks.get(target_key)
            if task is not None and not task.done():
                continue
            task = asyncio.create_task(
                self._refresh_state_target(target_key),
                name=f"webui-state-refresh:{target_key}",
            )
            self._state_refresh_tasks[target_key] = task
            task.add_done_callback(
                lambda completed, key=target_key: self._state_refresh_done(key, completed)
            )

    async def _refresh_state_target(self, target_key: str) -> None:
        while target_key in self._state_refresh_pending and not self._state_stopped:
            action = self._state_refresh_pending.pop(target_key)
            source = self._state_sources.get(target_key)
            if source is None:
                return
            instance = self.registry.get(source.target)
            if instance is None:
                self._drop_state_target(source.target)
                return
            request = UiRenderInput(
                target=instance.target,
                root=source.base_root,
                mode=instance.mode,
                visible_when=instance.visible_when,
                open_when=instance.open_when,
            )
            self._state_refresh_active[target_key] = action
            try:
                await self._render_with_route(
                    request,
                    source.session_context,
                    connection_id=source.connection_id,
                    user_id=source.user_id,
                    channel_id=source.channel_id,
                )
            finally:
                self._state_refresh_active.pop(target_key, None)

    def _state_refresh_done(self, target_key: str, task: asyncio.Task[None]) -> None:
        if self._state_refresh_tasks.get(target_key) is task:
            self._state_refresh_tasks.pop(target_key, None)
        error = None if task.cancelled() else task.exception()
        if error is not None:
            logger.error(
                "[WebUI] state-driven refresh failed: %s",
                target_key,
                exc_info=(type(error), error, error.__traceback__),
            )
        if target_key in self._state_refresh_pending and not self._state_stopped:
            self._schedule_state_targets((target_key,), self._state_refresh_pending[target_key])

    def _drop_state_target(self, target: RenderTarget) -> None:
        dependencies = self._state_dependencies
        if dependencies is not None:
            dependencies.drop_target(target.key)
        self._state_sources.pop(target.key, None)
        self._state_refresh_pending.pop(target.key, None)
        task = self._state_refresh_tasks.get(target.key)
        current = asyncio.current_task()
        if task is not None and task is not current:
            task.cancel()

    async def dispatch(
        self,
        request: UiActionInput,
        *,
        user_id: str = "",
        channel_id: str = "web",
        connection_id: str = "",
        auth_session: str = "",
    ) -> UiActionOutput | None:
        """Upstream entry: turn a browser event into an event-chain call."""

        connection_id = request.target.connection_id or connection_id
        spec = slot_spec(request.target.slot_id)
        if spec is not None and request.target.resolved_scope == SlotScope.APPLICATION.value:
            if connection_id and not request.target.connection_id:
                request = replace(
                    request,
                    target=replace(request.target, scope=SlotScope.APPLICATION.value, connection_id=connection_id),
                )
        rejection = validate_upstream(request, self.registry)
        if rejection is not None:
            return rejection
        metadata = {"user_id": user_id, "channel_id": channel_id}
        if connection_id:
            metadata["ws_id"] = connection_id
        session_id = request.target.session_id.strip()
        cwd, project_root = await self._session_paths(session_id, channel_id) if session_id else (None, None)
        if project_root:
            metadata["project_root"] = project_root
        context = SessionContext(session_id=session_id, cwd=cwd, metadata=metadata) if session_id else None
        action = None
        if request.event_type != WebUIEvent.READY.value:
            action = _RenderAction(asyncio.current_task(), request.target.key)
        token = self._render_action.set(action)
        try:
            with self._connection_scope(
                connection_id,
                user_id=user_id,
                channel_id=channel_id,
                auth_session=auth_session,
            ):
                output = await self.bus.trigger(Event(request.event_type, request), context)
        finally:
            self._render_action.reset(token)
        return output if isinstance(output, UiActionOutput) else None

    async def open_artifact_preview(
        self,
        *,
        target: RenderTarget,
        handler_id: str,
        user_id: str = "",
        channel_id: str = "web",
        connection_id: str = "",
        display_name: str = "",
        mime_type: str = "",
        download_token: str | None = None,
        relative_path: str | None = None,
        trusted_path: Path | None = None,
        timeout_seconds: float = DEFAULT_PREVIEW_TIMEOUT_SECONDS,
    ) -> tuple[UiActionOutput, ArtifactPreviewFileRef]:
        """Issue a short-lived read-only file ref and dispatch ui.artifact.preview.open."""
        session_id = target.session_id.strip()
        cwd, project_root = await self._session_paths(session_id, channel_id) if session_id else (None, None)
        workspace_root = Path(cwd) if cwd else (Path(project_root) if project_root else None)
        file_ref = self.artifact_previews.issue_reference(
            user_id=user_id,
            session_id=session_id,
            package_id=target.package_id,
            handler_id=handler_id,
            display_name=display_name,
            mime_type=mime_type,
            download_token=download_token,
            relative_path=relative_path,
            workspace_root=workspace_root,
            trusted_path=trusted_path,
        )
        metadata = {"user_id": user_id, "channel_id": channel_id}
        if connection_id:
            metadata["ws_id"] = connection_id
        if project_root:
            metadata["project_root"] = project_root
        context = SessionContext(session_id=session_id, cwd=cwd, metadata=metadata) if session_id else None
        action = UiActionInput(
            event_type=WebUIEvent.ARTIFACT_PREVIEW_OPEN.value,
            target=target,
            payload={
                "handler_id": handler_id,
                "file": file_ref.to_public_payload(),
            },
        )
        effective_timeout = min(max(float(timeout_seconds), 0.05), 25.0)
        try:
            with self._connection_scope(connection_id, user_id=user_id, channel_id=channel_id):
                output = await asyncio.wait_for(
                    self.bus.trigger(Event(WebUIEvent.ARTIFACT_PREVIEW_OPEN.value, action), context),
                    timeout=effective_timeout,
                )
        except asyncio.TimeoutError as exc:
            self.artifact_previews.revoke_reference(file_ref.ref_id)
            raise ArtifactPreviewError(
                CODE_PREVIEW_TIMEOUT,
                f"Artifact previewer timed out after {effective_timeout:.1f}s",
                status="timeout",
            ) from exc
        except ArtifactPreviewError:
            self.artifact_previews.revoke_reference(file_ref.ref_id)
            raise
        except Exception as exc:
            self.artifact_previews.revoke_reference(file_ref.ref_id)
            raise ArtifactPreviewError(
                CODE_DELIVERY_FAILED,
                f"Artifact previewer failed: {exc}",
                status="handler_error",
            ) from exc
        result = output if isinstance(output, UiActionOutput) else UiActionOutput(True, "accepted")
        if not result.accepted:
            self.artifact_previews.revoke_reference(file_ref.ref_id)
        return result, file_ref

    async def _session_paths(self, session_id: str, channel_id: str) -> tuple[str | None, str | None]:
        """Return the host-declared cwd and project root of one session."""

        if self._locate_workspace is None:
            return None, None
        try:
            located = await self._locate_workspace(session_id, channel_id)
        except Exception:  # noqa: BLE001 - a lookup failure must not block dispatch
            logger.debug("[WebUI] session workspace lookup failed: %s", session_id, exc_info=True)
            return None, None
        if getattr(located, "status", "") != "ready":
            return None, None
        cwd = getattr(located, "cwd", None)
        project_root = getattr(located, "project_root", None)
        return (str(cwd) if cwd else None, str(project_root) if project_root else None)

    @contextmanager
    def _connection_scope(
        self,
        connection_id: str,
        *,
        user_id: str = "",
        channel_id: str = "web",
        auth_session: str | None = None,
    ) -> Iterator[None]:
        connection = current_connection()
        if not connection_id:
            connection = None
        elif connection is None or connection.connection_id != connection_id:
            connection = self._connections.get(connection_id) or WebUIConnectionContext(
                connection_id, user_id=user_id, channel_id=channel_id,
            )
        if connection is not None:
            # Preserve the active connection's auth_session on reentrant calls where auth_session is None.
            if auth_session is not None and not connection.closed:
                connection.auth_session = auth_session
            self._connections[connection_id] = connection
        with bind_connection(connection):
            yield

    def remember_ready_client(self, connection_id: str, session_id: str) -> None:
        """Remember validated browser ownership even before a package contributes UI."""
        if connection_id:
            self._ready_clients[(connection_id, session_id)] = None
            while len(self._ready_clients) > 1024:
                self._ready_clients.pop(next(iter(self._ready_clients)))

    async def notify_packages_changed(self, package_ids: list[str]) -> bool:
        """Ask connected owners to replay ui.ready after a package changes."""
        delivered = False
        for connection_id, session_id in tuple(self._ready_clients):
            sent = await self.transport.notify_packages_changed(connection_id, session_id, package_ids)
            delivered = sent or delivered
        return delivered

    async def notify_publication_changed(self) -> None:
        """Ask each registered browser to reread the committed WebUI publication."""
        for connection_id in dict.fromkeys(connection_id for connection_id, _ in self._ready_clients):
            await self.transport.notify_publication_changed(connection_id)

    async def drop_connection(self, connection_id: str) -> None:
        """Release application views and prevent pending calls from recreating them."""
        for key in tuple(self._ready_clients):
            if key[0] == connection_id:
                self._ready_clients.pop(key, None)
        connection = self._connections.get(connection_id)
        if connection is not None:
            connection.closed = True
            connection.auth_session = ""
        await self.resources.drop(connection_id=connection_id)
        for instance in self.registry.drop_connection(connection_id):
            self._drop_state_target(instance.target)

    async def drop_package(self, package_id: str, *, generation: int | None = None) -> None:
        """Clear package views, retaining undelivered clears for cleanup retry."""

        for instance in self.registry.snapshot():
            if instance.target.package_id != package_id:
                continue
            async with self.registry.evict(instance) as current:
                if not current:
                    continue
                frame = clear_frame(instance, reason="package_unloaded")
                delivered = await self.transport.send_clear(frame)
                if not delivered:
                    raise RuntimeError(f"Could not clear package view: {instance.target.key}")
                self.registry.drop_instance(instance.target, retired_revision=frame.revision)
                self._drop_state_target(instance.target)
        self.artifact_previews.revoke_package(package_id, generation=generation)
        await self.resources.drop(package_id=package_id, generation=generation)

    async def drop_session(self, session_id: str, *, permanent: bool = True) -> None:
        """Remove all views of a session and notify the browser."""

        for key in tuple(self._ready_clients):
            if key[1] == session_id:
                self._ready_clients.pop(key, None)
        self.artifact_previews.revoke_session(session_id)
        await self.resources.drop(session_id=session_id, close_session=permanent)
        for instance in self.registry.drop_session(session_id):
            self._drop_state_target(instance.target)
            await self.transport.send_clear(clear_frame(instance, reason="session_closed"))

    async def reopen_session(self, session_id: str) -> None:
        """Clear a session's closed-resource fence when it is restored."""

        await self.resources.reopen_session(session_id)

    async def stop_state_refresh(self) -> None:
        """Stop state-driven renders before extension handlers are removed."""

        self._state_stopped = True
        if self._state_unsubscribe is not None:
            self._state_unsubscribe()
            self._state_unsubscribe = None
        tasks = tuple(self._state_refresh_tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._state_refresh_tasks.clear()
        self._state_refresh_pending.clear()

    async def shutdown(self) -> None:
        """Remove every active view."""

        await self.stop_state_refresh()
        self._ready_clients.clear()
        await self.resources.shutdown()
        for connection in tuple(self._connections.values()):
            connection.closed = True
            connection.auth_session = ""
        for instance in self.registry.snapshot():
            await self.transport.send_clear(clear_frame(instance, reason=CLEAR_REASON_SHUTDOWN))
            self.registry.drop_instance(instance.target)
            self._drop_state_target(instance.target)
        self.registry.clear()
        self._state_sources.clear()


def _as_session_context(session_context: SessionContext | str | None) -> SessionContext | None:
    if session_context is None or isinstance(session_context, SessionContext):
        return session_context
    return SessionContext(session_id=str(session_context))

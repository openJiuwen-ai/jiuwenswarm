# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Publish plugin-owned files with activation and session-scoped lifetimes."""

from __future__ import annotations

import asyncio
import hashlib
import os
import secrets
import shutil
import stat
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import AsyncIterator, TypeVar
from urllib.parse import quote

from openjiuwen.core.events import EventHandlerOps

from jiuwenswarm.common.webui_resources import (
    MAX_CONCURRENT_READ_BYTES,
    MAX_RESOURCE_BYTES,
    MAX_RESOURCE_FILES,
    MAX_RESOURCE_SET_BYTES,
    RESOURCE_MIME_TYPES,
    RESOURCE_PREFIX,
    WebUIResourceLimitError,
    decode_resource_route,
    encode_resource_route,
    max_resource_bytes_for_path,
    resource_path,
)
from jiuwenswarm.extensions_v2.webui.call_context import current_connection
from jiuwenswarm.extensions_v2.webui.contributions import WebUICatalogService

_T = TypeVar("_T")
_READ_CHUNK_BYTES = 64 * 1024


class _ReadMemoryBudget:
    """Bound aggregate in-flight bytes across concurrent WebUI resource reads."""

    def __init__(self, max_bytes: int = MAX_CONCURRENT_READ_BYTES) -> None:
        self._max_bytes = max(1, max_bytes)
        self._in_flight = 0
        self._peak_in_flight = 0
        self._condition = asyncio.Condition()

    @property
    def peak_in_flight(self) -> int:
        return self._peak_in_flight

    @asynccontextmanager
    async def reserve(self, size: int) -> AsyncIterator[None]:
        requested = min(max(1, size), self._max_bytes)
        async with self._condition:
            while self._in_flight + requested > self._max_bytes and self._in_flight > 0:
                await self._condition.wait()
            self._in_flight += requested
            if self._in_flight > self._peak_in_flight:
                self._peak_in_flight = self._in_flight
        try:
            yield
        finally:
            # Release even when the reader is cancelled repeatedly while waiting for the lock.
            await complete_before_cancel(self._release(requested))

    async def _release(self, requested: int) -> None:
        async with self._condition:
            self._in_flight = max(0, self._in_flight - requested)
            self._condition.notify_all()


@dataclass(slots=True)
class _Publication:
    package_id: str
    generation: int
    route: str
    root: Path
    managed: bool
    files: dict[str, str] | None = None
    ready: bool = False
    revoked: bool = False
    writer: asyncio.Task | None = None
    idle: asyncio.Event = field(default_factory=asyncio.Event)

    def __post_init__(self) -> None:
        self.idle.set()


@dataclass(frozen=True, slots=True)
class WebUIResourceDirectory:
    """Host-owned output directory; the plugin writes its files inside this context."""

    resource_id: str
    path: Path
    _service: WebUIResourceService = field(repr=False)
    _publication: _Publication = field(repr=False)

    async def __aenter__(self) -> WebUIResourceDirectory:
        await self._service.begin_write(self.resource_id, self._publication)
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self._publication.ready = exc_type is None
        self._publication.writer = None
        self._publication.idle.set()


class WebUIResourceService:
    """Allocate output directories and serve registered files without generating content."""

    def __init__(
        self,
        catalog: WebUICatalogService,
        *,
        on_limit_error: Callable[[WebUIResourceLimitError], None] | None = None,
        max_concurrent_read_bytes: int = MAX_CONCURRENT_READ_BYTES,
    ) -> None:
        self._catalog = catalog
        self._on_limit_error = on_limit_error
        self._read_budget = _ReadMemoryBudget(max_concurrent_read_bytes)
        self._directory: TemporaryDirectory | None = None
        self._sets: dict[str, _Publication] = {}
        self._lock = asyncio.Lock()
        self._closed_sessions: set[str] = set()
        self._closed_connections: set[str] = set()
        self._closed = False
        self._revoked_activations: dict[str, object] = {}

    def _notify_limit_error(self, error: WebUIResourceLimitError) -> None:
        if self._on_limit_error is not None:
            self._on_limit_error(error)

    def _owner(self, ops: EventHandlerOps) -> tuple[str, int, str]:
        metadata = ops.package_metadata
        record = self._catalog.active_package(metadata.package_id) if metadata is not None else None
        if record is None or self._revoked_activations.get(record.package_id) is record:
            raise PermissionError("Active package identity is required for WebUI files")
        if metadata.root != record.root or metadata.package_version != record.version:
            raise PermissionError("Active package identity is required for WebUI files")
        context = ops.session_context
        connection = current_connection()
        session_id = ""
        connection_id = ""
        user_id = ""
        if context is not None:
            session_id = context.session_id
            user_id = str(context.metadata.get("user_id") or "")
        if not session_id and connection is not None:
            connection_id = connection.connection_id
            user_id = connection.user_id
        if self._closed or session_id in self._closed_sessions:
            raise PermissionError("An active WebUI session or connection is required")
        if connection_id in self._closed_connections or not (session_id or connection_id):
            raise PermissionError("An active WebUI session or connection is required")
        if not session_id and connection is not None and connection.closed:
            raise PermissionError("An active WebUI session or connection is required")
        route = encode_resource_route(user_id, session_id, connection_id)
        decode_resource_route(route)
        return record.package_id, record.generation, route

    def _owned(self, ops: EventHandlerOps, resource_id: str) -> _Publication:
        package_id, generation, route = self._owner(ops)
        item = self._sets.get(resource_id)
        if item is None or item.revoked or (item.package_id, item.generation) != (package_id, generation):
            raise PermissionError("WebUI resource does not belong to this activation")
        user_id, session_id, connection_id = decode_resource_route(route)
        owner_user, owner_session, owner_connection = decode_resource_route(item.route)
        if ((session_id, connection_id) != (owner_session, owner_connection)
                or (user_id and user_id != owner_user)):
            raise PermissionError("WebUI resource scope does not match")
        return item

    async def create_directory(self, ops: EventHandlerOps, *, previous: str = "") -> WebUIResourceDirectory:
        """Allocate a private output directory bound to the caller's current UI scope."""
        async with self._lock:
            package_id, generation, route = self._owner(ops)
            if previous:
                route = self._owned(ops, previous).route
            scope = decode_resource_route(route)[1:]
            count = sum(item.managed and item.package_id == package_id and item.generation == generation
                        and decode_resource_route(item.route)[1:] == scope for item in self._sets.values())
            if count >= 32:
                raise ValueError("Too many unreleased WebUI resource directories")
            if self._directory is None:
                self._directory = TemporaryDirectory(prefix="jiuwenswarm-webui-")
            resource_id = secrets.token_urlsafe(32)
            directory = Path(self._directory.name) / resource_id
            try:
                await _io(directory.mkdir)
            except asyncio.CancelledError:
                await _io(lambda: _delete_directory(directory))
                raise
            try:
                if self._owner(ops)[:2] != (package_id, generation):
                    raise PermissionError("WebUI activation changed during directory creation")
            except BaseException:
                await _io(lambda: _delete_directory(directory))
                raise
            item = _Publication(package_id, generation, route, directory, True)
            self._sets[resource_id] = item
            return WebUIResourceDirectory(resource_id, directory, self, item)

    async def begin_write(self, resource_id: str, item: _Publication) -> None:
        """Acquire the directory's write lifetime before plugin file I/O starts."""
        async with self._lock:
            if self._sets.get(resource_id) is not item or not self._active(item):
                raise PermissionError("WebUI output directory is no longer active")
            if item.files is not None or not item.idle.is_set():
                raise ValueError("WebUI output directory is published or already being written")
            item.ready = False
            item.writer = asyncio.current_task()
            item.idle.clear()

    async def asset_url(self, ops: EventHandlerOps, path: str, *, resource_id: str = "") -> str:
        """Return an HTTP URL for a packaged asset or a completed plugin output directory."""
        resource_path(path)
        async with self._lock:
            if resource_id:
                item = self._owned(ops, resource_id)
                if not item.managed or not item.ready or not item.idle.is_set():
                    raise ValueError("Finish the WebUI directory write context before publishing")
                if item.files is None:
                    try:
                        files = await _io(lambda: _snapshot_files(item.root))
                    except WebUIResourceLimitError as exc:
                        self._notify_limit_error(exc)
                        raise
                    try:
                        self._owned(ops, resource_id)
                    except BaseException:
                        await self._remove(resource_id)
                        raise
                    item.files = files
                if path not in item.files:
                    raise ValueError("File was not registered in the WebUI output directory")
            else:
                package_id, generation, route = self._owner(ops)
                record = self._catalog.active_package(package_id)
                root = record.root / "assets"
                limit_bytes = max_resource_bytes_for_path(path, static_asset=True)
                try:
                    await _io(lambda: _validate_static_asset(root, path, max_bytes=limit_bytes))
                except WebUIResourceLimitError as exc:
                    self._notify_limit_error(exc)
                    raise
                if self._owner(ops) != (package_id, generation, route):
                    raise PermissionError("WebUI activation changed while reading an asset")
                match = None
                for key, entry in self._sets.items():
                    if entry.managed or entry.revoked:
                        continue
                    if (entry.package_id, entry.generation, entry.route) == (package_id, generation, route):
                        match = (key, entry)
                        break
                if match is None:
                    resource_id = secrets.token_urlsafe(32)
                    item = _Publication(package_id, generation, route, root, False)
                    self._sets[resource_id] = item
                else:
                    resource_id, item = match
            return f"{RESOURCE_PREFIX}/{item.route}/{resource_id}/{quote(path, safe='/')}"

    async def release(self, ops: EventHandlerOps, resource_id: str) -> None:
        """Revoke a caller-owned resource and finish cleanup even when cancelled."""
        await complete_before_cancel(self._release(ops, resource_id, asyncio.current_task()))

    async def _release(self, ops: EventHandlerOps, resource_id: str, caller: asyncio.Task | None) -> None:
        async with self._lock:
            item = self._sets.get(resource_id)
            if item is None:
                return
            if not item.revoked:
                self._owned(ops, resource_id)
            if item.writer is caller:
                raise ValueError("Exit the directory write context before releasing it")
            item.revoked = True
        await self._retire([(resource_id, item)])

    def _active(self, item: _Publication) -> bool:
        record = self._catalog.active_package(item.package_id)
        _, session_id, connection_id = decode_resource_route(item.route)
        if self._closed or item.revoked or record is None:
            return False
        if record.generation != item.generation:
            return False
        if self._revoked_activations.get(item.package_id) is record:
            return False
        return session_id not in self._closed_sessions and connection_id not in self._closed_connections

    async def read_with_meta(self, resource_id: str, path: str, *, route: str) -> tuple[bytes, str, bool]:
        """Read registered files with bounded concurrent memory and static-asset metadata."""
        resource_path(path)
        async with self._lock:
            item = self._sets.get(resource_id)
            if item is None or not self._active(item) or item.route != route:
                raise FileNotFoundError("WebUI resource not found")
            if item.managed and (item.files is None or path not in item.files):
                raise FileNotFoundError("WebUI resource not found")
            root = item.root
            managed = item.managed
            expected_digest = item.files[path] if (managed and item.files is not None) else None

        is_static_asset = not managed
        max_bytes = max_resource_bytes_for_path(path, static_asset=is_static_asset)
        scope = "static_asset" if is_static_asset else "resource_file"
        try:
            estimated_size = await _io(lambda: _validate_static_asset(root, path, max_bytes=max_bytes, scope=scope))
        except WebUIResourceLimitError:
            raise
        except (ValueError, OSError) as exc:
            raise FileNotFoundError("WebUI resource not found") from exc

        async with self._read_budget.reserve(estimated_size):
            async with self._lock:
                if self._sets.get(resource_id) is not item or not self._active(item) or item.route != route:
                    raise FileNotFoundError("WebUI resource not found")
            try:
                data = await _io(lambda: _read_regular(root, path, max_bytes=max_bytes, scope=scope))
            except WebUIResourceLimitError:
                raise
            except (ValueError, OSError) as exc:
                raise FileNotFoundError("WebUI resource not found") from exc
            async with self._lock:
                if self._sets.get(resource_id) is not item or not self._active(item) or item.route != route:
                    raise FileNotFoundError("WebUI resource not found")
            if expected_digest is not None and hashlib.sha256(data).hexdigest() != expected_digest:
                raise FileNotFoundError("WebUI resource changed after publication")
            return data, RESOURCE_MIME_TYPES[Path(path).suffix.lower()], is_static_asset

    async def read(self, resource_id: str, path: str, *, route: str) -> tuple[bytes, str]:
        """Read registered files while enforcing ownership, activation and integrity."""
        try:
            data, media_type, _ = await self.read_with_meta(resource_id, path, route=route)
        except WebUIResourceLimitError as exc:
            raise FileNotFoundError("WebUI resource not found") from exc
        return data, media_type

    async def drop(self, *, package_id: str = "", session_id: str = "", connection_id: str = "",
                   generation: int | None = None, close_session: bool = True) -> None:
        """Revoke a closed scope and wait for its active file writers before deleting output.

        generation names the retired activation when a hot reload cleans up the
        previous one. The successor is already active then, so revoking whatever the
        catalog currently returns would permanently block the new activation.
        ``close_session=False`` revokes current session resources without permanently
        blocking future generations or reopened uses of the same ``session_id``.
        """
        await complete_before_cancel(self._drop(package_id, session_id, connection_id, generation, close_session))

    async def reopen_session(self, session_id: str) -> None:
        """Allow a previously archived session to publish WebUI resources again."""
        if not session_id:
            return
        async with self._lock:
            self._closed_sessions.discard(session_id)

    async def _drop(self, package_id: str, session_id: str, connection_id: str,
                    generation: int | None = None, close_session: bool = True) -> None:
        async with self._lock:
            if package_id:
                record = self._catalog.active_package(package_id)
                if record is not None and (generation is None or record.generation == generation):
                    self._revoked_activations[package_id] = record
            if session_id and close_session:
                self._closed_sessions.add(session_id)
            if connection_id:
                self._closed_connections.add(connection_id)
            retired = []
            for resource_id, item in tuple(self._sets.items()):
                _, session, connection = decode_resource_route(item.route)
                package_matches = package_id and item.package_id == package_id
                if package_matches and generation is not None and item.generation != generation:
                    # The successor may have published before this cleanup ran; keep those URLs.
                    package_matches = False
                session_matches = session_id and session == session_id
                connection_matches = connection_id and connection == connection_id
                if package_matches or session_matches or connection_matches:
                    item.revoked = True
                    retired.append((resource_id, item))
        await self._retire(retired)

    async def shutdown(self) -> None:
        """Revoke all URLs and wait for writers before removing host-owned output."""
        await complete_before_cancel(self._shutdown())

    async def _shutdown(self) -> None:
        async with self._lock:
            self._closed = True
            retired = list(self._sets.items())
            for _, item in retired:
                item.revoked = True
        await self._retire(retired)
        async with self._lock:
            if self._directory is not None:
                await _io(self._directory.cleanup)
                self._directory = None

    async def _retire(self, items: list[tuple[str, _Publication]]) -> None:
        # Writers can finish or receive a rejection without waiting on the cleanup lock.
        for resource_id, item in items:
            await item.idle.wait()
            async with self._lock:
                if self._sets.get(resource_id) is item:
                    await self._remove(resource_id)

    async def _remove(self, resource_id: str) -> None:
        item = self._sets[resource_id]
        if item.managed:
            await _io(lambda: _delete_directory(item.root))
        del self._sets[resource_id]


async def _io(operation: Callable[[], _T]) -> _T:
    return await complete_before_cancel(asyncio.to_thread(operation))


async def complete_before_cancel(operation: Awaitable[_T]) -> _T:
    """Finish one operation before propagating cancellation of its caller.

    Further cancellation requests cannot interrupt the accepted operation. If
    it fails after cancellation, retain that failure as the cancellation cause.
    Cancellation of the operation itself remains a terminal result.

    Args:
        operation: The coroutine or future to run exactly once.

    Returns:
        The operation result when the caller was not cancelled.

    Raises:
        asyncio.CancelledError: The caller or operation was cancelled.
        Exception: The operation failed without caller cancellation.
    """
    task = asyncio.ensure_future(operation)
    cancelled: asyncio.CancelledError | None = None
    while True:
        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError as error:
            if task.cancelled():
                if cancelled is not None:
                    raise cancelled from error
                return task.result()
            if cancelled is None:
                cancelled = error
        except Exception as error:
            if cancelled is not None:
                raise cancelled from error
            raise
        else:
            if cancelled is not None:
                raise cancelled
            return result


def _delete_directory(path: Path) -> None:
    if path.is_symlink():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def _resolve_regular_path(root: Path, relative: str) -> Path:
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Invalid WebUI asset directory")
    path = root
    for part in relative.split("/"):
        path = path / part
        if path.is_symlink():
            raise ValueError("WebUI asset symlinks are not allowed")
    if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("WebUI asset is outside its directory")
    return path


def _validate_static_asset(
    root: Path,
    relative: str,
    *,
    max_bytes: int = MAX_RESOURCE_BYTES,
    scope: str = "static_asset",
) -> int:
    path = _resolve_regular_path(root, relative)
    with path.open("rb") as stream:
        st = os.fstat(stream.fileno())
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("WebUI asset is outside its directory")
    if st.st_size > max_bytes:
        raise WebUIResourceLimitError(
            relative_path=relative,
            actual_bytes=st.st_size,
            limit_bytes=max_bytes,
            scope=scope,
        )
    return st.st_size


def _read_regular(
    root: Path,
    relative: str,
    *,
    max_bytes: int = MAX_RESOURCE_BYTES,
    scope: str = "resource_file",
) -> bytes:
    path = _resolve_regular_path(root, relative)
    with path.open("rb") as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("WebUI asset is outside its directory")
        if st.st_size > max_bytes:
            raise WebUIResourceLimitError(
                relative_path=relative,
                actual_bytes=st.st_size,
                limit_bytes=max_bytes,
                scope=scope,
            )
        chunks: list[bytes] = []
        total = 0
        while True:
            remaining = max_bytes + 1 - total
            chunk = stream.read(min(_READ_CHUNK_BYTES, remaining))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise WebUIResourceLimitError(
                    relative_path=relative,
                    actual_bytes=max(total, st.st_size),
                    limit_bytes=max_bytes,
                    scope=scope,
                )
            chunks.append(chunk)
    return b"".join(chunks)


def _snapshot_files(root: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    total = 0
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("WebUI asset symlinks are not allowed")
        if path.is_dir():
            continue
        relative = resource_path(path.relative_to(root).as_posix())
        if relative.casefold() in {name.casefold() for name in files}:
            raise ValueError("WebUI resource paths differ only by case")
        if len(files) >= MAX_RESOURCE_FILES:
            raise ValueError("WebUI resource directory exceeds 64 files")
        data = _read_regular(root, relative, max_bytes=MAX_RESOURCE_BYTES, scope="resource_file")
        total += len(data)
        if total > MAX_RESOURCE_SET_BYTES:
            raise WebUIResourceLimitError(
                relative_path="",
                actual_bytes=total,
                limit_bytes=MAX_RESOURCE_SET_BYTES,
                scope="resource_directory",
            )
        files[relative] = hashlib.sha256(data).hexdigest()
    if not files:
        raise ValueError("WebUI resource directory is empty")
    return files

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Internal orchestration for one workspace's publishing operations.

The transport layer must authenticate users and derive scope from workspace,
publisher and Hub. Neither scope nor local source paths are client assertions.
The resolver must authorize local IDs in that scope before returning a directory.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
import hashlib
import inspect
import logging
import os
from pathlib import Path
import shutil
import stat
import time
import tempfile
from typing import TYPE_CHECKING

from .asset_package_builder import build_asset_package
from .asset_publish_context import publish_log_id, publish_trace_id
from .asset_publish_models import PublishIdentity
from .asset_publish_store import PublishStore, PublishStoreError
from .asset_mcp_publish_converter import CustomMcpSource, convert_mcp_config
from .hub_publish_client import PublishAuth, PublishRequest, PublishUploadError
from .hub_publish_port import HubPublishPort


if TYPE_CHECKING:
    from .asset_publish_mariadb_store import MariaDBPublishStore, SkillScope

logger = logging.getLogger(__name__)


async def resolve_store(value):
    """Keep the synchronous SQLite and SkillPack interface intact."""
    if inspect.isawaitable(value):
        return await value
    return value


class AssetPublishService:
    def __init__(
        self,
        store: PublishStore | MariaDBPublishStore,
        publisher: HubPublishPort,
        resolve_source: Callable[[str | SkillScope, str, str], Path | CustomMcpSource],
        artifact_root: Path | None,
        *,
        draft_ttl: float = 1800,
        max_drafts: int = 64,
        max_artifact_bytes: int = 512 * 1024 * 1024,
        cleanup_interval: float = 60,
        on_published: Callable | None = None,
    ):
        if draft_ttl <= 0:
            raise ValueError("draft_ttl must be positive")
        if max_drafts < 1 or max_artifact_bytes < 1 or cleanup_interval <= 0:
            raise ValueError("invalid_publish_limits")
        self._max_drafts = max_drafts
        self._max_artifact_bytes = max_artifact_bytes
        self._cleanup_interval = cleanup_interval
        self._on_published = on_published
        self._started = False
        self._maintenance_task = None
        self._prepare_lock = asyncio.Lock()
        self._prepares = set()
        self._building = False
        self._store = store
        self._publisher = publisher
        self._resolve_source = resolve_source
        self._local_root = Path(artifact_root) if artifact_root is not None else None
        self._start_lock = asyncio.Lock()
        self._draft_ttl = draft_ttl
        self._tasks: dict[asyncio.Task, tuple[str | SkillScope, str]] = {}
        self._upload_slot = asyncio.Semaphore(1)
        self._closed = False

    @property
    def _artifact_root(self) -> Path:
        if self._local_root is not None:
            return self._local_root
        from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
        from .asset_publish_artifacts import package_root

        return package_root(TenantContext.current_tenant_key())

    async def start(self) -> None:
        """Recover once before accepting work; never replay an upload after restart."""
        if self._closed:
            raise RuntimeError("publisher_closed")
        if self._started:
            return
        async with self._start_lock:
            if self._started:
                return
            if self._store.shared:
                await self._store.open()
                await self._store.maintain()
            else:
                self._store.recover_interrupted()
                self.cleanup()
            self._started = True
            self._maintenance_task = asyncio.create_task(self._maintain())

    async def _maintain(self) -> None:
        while True:
            await asyncio.sleep(self._cleanup_interval)
            if self._store.shared:
                try:
                    await self._store.maintain()
                except Exception as exc:
                    logger.warning(
                        "Skill publish maintenance unavailable: %s", type(exc).__name__
                    )
                continue
            # Building is serialized; do not collect its not-yet-recorded output.
            async with self._prepare_lock:
                self.cleanup()

    def cleanup(self, *, now: float | None = None) -> None:
        if self._building:
            return
        keep, remove = self._store.cleanup_artifacts(now=now)
        for path in remove:
            self._remove_artifact(path)
        live = {path.parent for path in keep}
        if self._artifact_root.is_dir():
            for child in self._artifact_root.iterdir():
                if (
                    child.name.startswith(("publish-", "mcp-source-"))
                    and child not in live
                ):
                    if child.is_symlink():
                        child.unlink()
                    elif child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)

    def _artifact_bytes(self) -> int:
        root = self._artifact_root
        # Private in-progress snapshots on other replicas are not completed ZIPs.
        paths = root.glob("*/artifact.zip") if self._store.shared else root.rglob("*")
        total = 0
        for path in paths:
            if path.parent.is_symlink() or path.is_symlink():
                continue
            try:
                info = path.stat()
            except FileNotFoundError:
                continue  # Another replica collected the package.
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
        return total

    def _build(self, source, identity, metadata):
        if self._store.shared:
            from .asset_publish_artifacts import build_skill_artifact

            return build_skill_artifact(source, identity, metadata, self._artifact_root)
        if isinstance(source, CustomMcpSource):
            self._artifact_root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(
                prefix="mcp-source-", dir=self._artifact_root
            ) as directory:
                root = convert_mcp_config(
                    source.config, identity, metadata, Path(directory)
                )
                package = build_asset_package(
                    root, identity, metadata, self._artifact_root
                )
                return replace(
                    package,
                    normalizations=package.normalizations
                    + (
                        "manifest.display_name: generated zh/en from confirmed display name",
                        "manifest.display_description: generated zh/en from confirmed description",
                        "mcp.json: credential values replaced with declared placeholders where present",
                        "mcp.json: remote endpoint, when present, replaced with MCP_URL for the installer to supply",
                        "README.md: generated installation instructions",
                    ),
                )
        return build_asset_package(source, identity, metadata, self._artifact_root)

    async def prepare(
        self,
        scope: str | SkillScope,
        local_id: str,
        identity: PublishIdentity,
        metadata: dict,
    ) -> dict:
        return await self._prepare_bounded(scope, local_id, identity, metadata)

    async def _prepare_bounded(
        self,
        scope: str | SkillScope,
        local_id: str,
        identity: PublishIdentity,
        metadata: dict,
        source_override: Path | None = None,
    ) -> dict:
        await self.start()
        task = asyncio.current_task()
        self._prepares.add(task)
        try:
            async with self._prepare_lock:
                if self._closed:
                    raise RuntimeError("publisher_closed")
                if self._store.shared:
                    count = await self._store.pending_draft_count(scope)
                else:
                    self.cleanup()
                    count = self._store.pending_draft_count()
                if count >= self._max_drafts:
                    raise PublishStoreError("draft_limit")
                if (
                    await asyncio.to_thread(self._artifact_bytes)
                    >= self._max_artifact_bytes
                ):
                    raise PublishStoreError("artifact_limit")
                self._building = True
                try:
                    return await self._prepare(
                        scope, local_id, identity, metadata, source_override
                    )
                finally:
                    self._building = False
        finally:
            self._prepares.discard(task)

    async def _prepare(
        self,
        scope: str | SkillScope,
        local_id: str,
        identity: PublishIdentity,
        metadata: dict,
        source_override: Path | None = None,
    ) -> dict:
        if self._closed:
            raise RuntimeError("publisher_closed")
        # Run only an authorized resolver, never accept a browser-provided path.
        source = (
            source_override
            if source_override is not None
            else self._resolve_source(scope, identity.kind, local_id)
        )
        build_task = asyncio.create_task(
            asyncio.to_thread(
                self._build,
                source,
                identity,
                metadata,
            )
        )
        try:
            package = await asyncio.shield(build_task)
        except asyncio.CancelledError:
            # A worker thread cannot be cancelled; collect and delete its eventual output.
            while not build_task.done():
                try:
                    await asyncio.shield(build_task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            try:
                package = build_task.result()
                self._remove_artifact(package.artifact_path)
            except Exception:
                logger.debug("Cancelled package cleanup failed", exc_info=True)
            raise
        try:
            if self._closed:
                raise RuntimeError("publisher_closed")
            if await asyncio.to_thread(self._artifact_bytes) > self._max_artifact_bytes:
                raise PublishStoreError("artifact_limit")
            request = PublishRequest(
                identity=identity,
                artifact_path=package.artifact_path,
                artifact_sha256=package.artifact_sha256,
                display_name=metadata.get("display_name", ""),
                description=metadata.get("description", ""),
                tags=tuple(metadata.get("tags", ())),
                version_desc=metadata.get("version_desc", ""),
                visibility=metadata.get("visibility", "public"),
                force=metadata.get("force", False),
                transport_profile=metadata.get("transport_profile"),
            )
            if self._store.shared:
                draft_id, expires_at = await self._store.save_draft(
                    scope,
                    local_id,
                    request,
                    ttl=self._draft_ttl,
                    size=package.size_bytes,
                )
            else:
                expires_at = time.time() + self._draft_ttl
                draft_id = self._store.save_draft(
                    scope, local_id, request, expires_at=expires_at
                )
        except BaseException:
            self._remove_artifact(package.artifact_path)
            raise
        return {
            "draft_id": draft_id,
            "expires_at": expires_at,
            "kind": identity.kind,
            "package_name": identity.package_name,
            "version": identity.version,
            "target_asset_id": identity.target_asset_id,
            "checksum_sha256": package.artifact_sha256,
            "size_bytes": package.size_bytes,
            "files": list(package.files),
            "excluded": list(package.excluded),
            "normalizations": list(package.normalizations),
            "dependencies": list(package.dependencies),
        }

    async def prepare_snapshot(
        self,
        scope: str | SkillScope,
        local_id: str,
        identity: PublishIdentity,
        metadata: dict,
        source: Path,
    ) -> dict:
        """Build a coordinator-owned snapshot under the same cleanup/build lock.

        This is an internal API. The web boundary never accepts a source path.
        """
        return await self._prepare_bounded(scope, local_id, identity, metadata, source)

    async def commit(
        self,
        scope: str | SkillScope,
        draft_id: str,
        request_id: str,
        *,
        auth: PublishAuth,
    ) -> dict:
        if self._closed:
            raise RuntimeError("publisher_closed")
        await self.start()
        if not isinstance(auth, PublishAuth):
            raise ValueError("publish_auth_required")
        operation_id, created = await resolve_store(
            self._store.commit_draft(scope, draft_id, request_id)
        )
        if created:
            # Credentials exist only in this task's memory, never in storage or status.
            task = asyncio.create_task(self._run(scope, operation_id, auth))
            self._tasks[task] = (scope, operation_id)
            task.add_done_callback(self._task_done)
        logger.info(
            "asset_publish_commit trace_id=%s operation_id=%s queued=%s",
            publish_trace_id(),
            publish_log_id(operation_id),
            created,
        )
        return await resolve_store(self.status(scope, operation_id))

    def _task_done(self, task: asyncio.Task) -> None:
        scope, operation_id = self._tasks.pop(task)
        if not task.cancelled():
            task.exception()  # Retrieve unexpected internal failures without logging secrets.
        # Cancellation can happen before the coroutine enters its try/finally.
        if (
            task.cancelled()
            and not self._store.shared
            and self.status(scope, operation_id)["execution_status"] == "queued"
        ):
            self._store.finish(
                scope,
                operation_id,
                execution_status="failed",
                error={"code": "interrupted", "outcome_unknown": False},
            )
            self._remove_artifact(
                self._store.operation_request(scope, operation_id).artifact_path
            )

    async def _run(
        self, scope: str | SkillScope, operation_id: str, auth: PublishAuth
    ) -> None:
        request = None
        started = False
        started_at = time.monotonic()
        trace_id = publish_trace_id()
        log_operation_id = publish_log_id(operation_id)
        heartbeat = None
        try:
            if self._store.shared:
                stop_heartbeat = asyncio.Event()
                heartbeat = asyncio.create_task(
                    self._store.renew(scope, operation_id, stop_heartbeat)
                )
            request = await resolve_store(
                self._store.operation_request(scope, operation_id)
            )
            async with self._upload_slot:
                await asyncio.to_thread(self._verify_artifact, request)
                if not await resolve_store(self._store.start(scope, operation_id)):
                    return
                started = True
                logger.info(
                    "asset_publish_upload_started trace_id=%s operation_id=%s kind=%s",
                    trace_id,
                    log_operation_id,
                    request.identity.kind,
                )
                result = await self._publisher.publish(request, auth=auth)
                saved = await resolve_store(
                    self._store.finish(
                        scope,
                        operation_id,
                        execution_status="completed",
                        result={
                            "asset_id": result.asset_id,
                            "kind": result.identity.kind,
                            "package_name": result.identity.package_name,
                            "version": result.identity.version,
                            "publish_result": result.publish_result,
                            "visibility": result.visibility,
                            "deduplicated": result.deduplicated,
                        },
                    )
                )
                callback = self._on_published if saved is not False else None
                if (
                    callback is not None
                    and result.visibility == "public"
                    and result.publish_result in {"publish_success", "published"}
                ):
                    try:
                        callback(request, result)
                    except Exception:
                        pass  # Durable Hub outcome must survive local cache failures.
        except PublishUploadError as exc:
            error = {
                "code": exc.code,
                "http_status": exc.http_status,
                "outcome_unknown": exc.outcome_unknown,
                "retry_after": exc.retry_after,
            }
            if exc.detail_key:
                error["detail_key"] = exc.detail_key
                error["detail_params"] = exc.detail_params
            elif exc.message:
                error["message"] = exc.message
            await resolve_store(
                self._store.finish(
                    scope,
                    operation_id,
                    execution_status="unknown" if exc.outcome_unknown else "failed",
                    error=error,
                )
            )
        except asyncio.CancelledError:
            await resolve_store(
                self._store.finish(
                    scope,
                    operation_id,
                    execution_status="unknown" if started else "failed",
                    error={"code": "interrupted", "outcome_unknown": started},
                )
            )
            raise
        except Exception:
            # An unexpected failure after entering the upload stage cannot prove rejection.
            await resolve_store(
                self._store.finish(
                    scope,
                    operation_id,
                    execution_status="unknown" if started else "failed",
                    error={"code": "publish_failed", "outcome_unknown": started},
                )
            )
        finally:
            if heartbeat is not None:
                # Let an in-flight database transaction close before returning its connection.
                stop_heartbeat.set()
                await asyncio.gather(heartbeat, return_exceptions=True)
            if request is not None:
                record = await resolve_store(self.status(scope, operation_id))
                outcome = record["execution_status"]
                if outcome in {"completed", "failed", "unknown"}:
                    error = record.get("error") or {}
                    logger.info(
                        "asset_publish_upload_finished trace_id=%s operation_id=%s outcome=%s "
                        "error_code=%s http_status=%s duration_ms=%d",
                        trace_id,
                        log_operation_id,
                        outcome,
                        error.get("code", ""),
                        error.get("http_status") or "",
                        int((time.monotonic() - started_at) * 1000),
                    )
                    if outcome != "unknown" or not self._store.shared:
                        await asyncio.to_thread(
                            self._remove_artifact, request.artifact_path
                        )

    @staticmethod
    def _verify_artifact(request: PublishRequest) -> None:
        try:
            before = request.artifact_path.lstat()
            fd = os.open(
                request.artifact_path,
                os.O_RDONLY
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_NONBLOCK", 0),
                0o600,
            )
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or (before.st_dev, before.st_ino) != (
                    info.st_dev,
                    info.st_ino,
                ):
                    raise PublishUploadError("artifact_changed")
                digest = hashlib.sha256()
                count = 0
                while True:
                    chunk = stream.read(65536)
                    if not chunk:
                        break
                    count += len(chunk)
                    if count > 50 * 1024 * 1024:
                        raise PublishUploadError("file_too_large")
                    digest.update(chunk)
            if digest.hexdigest() != request.artifact_sha256:
                raise PublishUploadError("artifact_changed")
        except OSError:
            raise PublishUploadError("artifact_unavailable") from None

    def _remove_artifact(self, path: Path) -> None:
        # Delete only builder-owned staging directories, never arbitrary persisted paths.
        parent = path.parent
        if self._store.shared:
            from .asset_publish_artifacts import remove_skill_artifact

            try:
                if parent.parent != self._artifact_root:
                    logger.warning("Skill artifact cleanup skipped: root mismatch")
                    return
                remove_skill_artifact(path)
            except (OSError, PublishStoreError) as exc:
                logger.warning(
                    "Skill artifact cleanup deferred: %s", type(exc).__name__
                )
            return
        if (
            parent.parent.resolve() == self._artifact_root.resolve()
            and parent.name.startswith("publish-")
        ):
            shutil.rmtree(parent, ignore_errors=True)

    def status(
        self, scope: str | SkillScope, operation_id: str
    ) -> dict | Awaitable[dict]:
        return self._store.status(scope, operation_id)

    def local_status(
        self, kind: str, local_id: str, *, scope: str | SkillScope | None
    ) -> str | Awaitable[str]:
        return self._store.local_status(kind, local_id, scope=scope)

    def records(
        self, scope: str | SkillScope, kind: str, local_id: str
    ) -> list[dict] | Awaitable[list[dict]]:
        return self._store.records(scope, kind, local_id)

    def discard_uncommitted_draft(self, scope: str, draft_id: str) -> None:
        path = self._store.discard_uncommitted_draft(scope, draft_id)
        if path is not None:
            self._remove_artifact(path)

    async def wait_idle(self) -> None:
        while self._tasks:
            await asyncio.gather(*tuple(self._tasks), return_exceptions=True)

    async def close(self) -> None:
        self._closed = True
        for task in tuple(self._tasks):
            task.cancel()
        if self._maintenance_task is not None:
            self._maintenance_task.cancel()
            await asyncio.gather(self._maintenance_task, return_exceptions=True)
        prepares = tuple(self._prepares)
        for task in prepares:
            task.cancel()
        if prepares:
            await asyncio.gather(*prepares, return_exceptions=True)
        for task in tuple(self._tasks):
            task.cancel()
        await self.wait_idle()
        if self._store.shared:
            await self._store.close()
        else:
            self.cleanup()

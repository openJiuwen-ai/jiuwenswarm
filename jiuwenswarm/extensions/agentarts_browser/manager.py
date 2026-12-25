# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""AgentArts cloud browser SessionRuntimeResourceProvider implementation."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openjiuwen.core.foundation.runtime_resource import (
    RuntimeResourceError,
    RuntimeResourceLease,
    RuntimeResourceNonRetryableError,
    RuntimeResourceScope,
)

from ._temp_files import ControlledTempConfigManager
from .client import (
    AgentArtsAuthError,
    AgentArtsClient,
    AgentArtsCreateTimeoutError,
    AgentArtsIncompleteCreateError,
    AgentArtsQuotaError,
    AgentArtsTakeoverError,
    AgentArtsTransientError,
    CloudSessionInfo,
    build_cloud_session_name,
    redact_session_id,
)
from .config import (
    AGENTARTS_SESSION_TIMEOUT_S,
    DEFAULT_DRAIN_TIMEOUT_S,
    DEFAULT_REAPER_INTERVAL_S,
    DEFAULT_REQUEST_TIMEOUT_S,
    DEFAULT_SHUTDOWN_TIMEOUT_S,
    PREWARM_TTL_MARGIN_S,
    PROVIDER_NAME,
    UNKNOWN_CREATE_COOLDOWN_S,
    AgentArtsBrowserConfig,
    build_mcp_tls_env,
    resolve_agentarts_config,
)
from .store import (
    CloudBindingRecord,
    InflightCreateRecord,
    InMemorySessionStore,
    PrewarmRecord,
)

logger = logging.getLogger(__name__)

_DEFAULT_RECREATED_NOTICE = (
    "原云端浏览器已超时或失效，系统已为您自动重建新的云端浏览器会话。"
    "请先核实当前页面与未保存草稿状态。"
)


@dataclass
class _SlotWaiter:
    owner_scope: str
    future: asyncio.Future[str]


class AgentArtsSessionManager:
    """Session-scoped cloud browser pool, ownership, queueing & lifecycle manager."""

    name: str = PROVIDER_NAME

    def __init__(
        self,
        *,
        client_factory: Callable[[AgentArtsBrowserConfig], Any] | None = None,
        store: InMemorySessionStore | None = None,
        clock: Callable[[], float] = time.monotonic,
        request_timeout_s: float = DEFAULT_REQUEST_TIMEOUT_S,
        shutdown_timeout_s: float = DEFAULT_SHUTDOWN_TIMEOUT_S,
        reaper_interval_s: float = DEFAULT_REAPER_INTERVAL_S,
        drain_timeout_s: float = DEFAULT_DRAIN_TIMEOUT_S,
        temp_root: str | Path | None = None,
    ) -> None:
        self._client_factory = client_factory
        self._store = store or InMemorySessionStore()
        self._clock = clock
        self._request_timeout_s = float(request_timeout_s)
        self._shutdown_timeout_s = float(shutdown_timeout_s)
        self._reaper_interval_s = float(reaper_interval_s)
        self._drain_timeout_s = float(drain_timeout_s)
        self._temp_mgr = ControlledTempConfigManager(temp_root=temp_root)

        self._config: AgentArtsBrowserConfig | None = None
        self._client: Any | None = None
        self._started = False
        self._shutting_down = False
        self._state_lock: asyncio.Lock | None = None
        self._state_lock_loop: asyncio.AbstractEventLoop | None = None

        self._active_use_id: dict[str, str] = {}
        self._active_use_owner: dict[str, str] = {}
        self._wait_queues: dict[str, deque[_SlotWaiter]] = {}
        self._owner_drain_events: dict[str, asyncio.Event] = {}
        self._prewarm_done_events: set[asyncio.Event] = set()
        self._inflight_changed_events: set[asyncio.Event] = set()

        self._replenish_task: asyncio.Task[None] | None = None
        self._reaper_task: asyncio.Task[None] | None = None
        self._reclaim_task: asyncio.Task[None] | None = None
        self._replenish_backoff_s: float = 2.0

    def _lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._state_lock is None or self._state_lock_loop is not loop:
            self._state_lock = asyncio.Lock()
            self._state_lock_loop = loop
        return self._state_lock

    @property
    def store(self) -> InMemorySessionStore:
        return self._store

    @property
    def temp_manager(self) -> ControlledTempConfigManager:
        return self._temp_mgr

    def _is_running(self) -> bool:
        return self._started and not self._shutting_down

    # ------------------------------------------------------------------
    # Lifecycle: start / shutdown
    # ------------------------------------------------------------------
    async def start(self, config: Mapping[str, Any] | None = None) -> None:
        """Validate config, prepare controlled temp dir, sweep orphans & start tasks."""
        async with self._lock():
            if self._started and not self._shutting_down:
                return
            resolved = resolve_agentarts_config(config)
            await self._temp_mgr.initialize()
            await self._temp_mgr.sweep_orphans()
            self._config = resolved
            self._client = (
                self._client_factory(resolved)
                if self._client_factory is not None
                else AgentArtsClient(
                    resolved,
                    request_timeout_s=self._request_timeout_s,
                )
            )
            self._shutting_down = False
            self._started = True
            self._replenish_backoff_s = 2.0

            if self._reaper_interval_s > 0:
                self._reaper_task = asyncio.create_task(
                    self._reaper_loop(),
                    name="agentarts-browser-reaper",
                )
            if resolved.prewarm_count > 0:
                self._schedule_replenish()

    async def shutdown(self) -> None:
        """Idempotently stop tasks, stop known sessions within 10s, clean temp."""
        deadline = self._clock() + self._shutdown_timeout_s
        already_stopped = False
        async with self._lock():
            if self._shutting_down and not self._started:
                already_stopped = True
            else:
                self._shutting_down = True
                self._started = False
        if already_stopped:
            await self._temp_mgr.cleanup_process_dir(
                deadline=deadline, clock=self._clock
            )
            return

        async with self._lock():
            tasks_to_cancel = [
                t
                for t in (self._replenish_task, self._reaper_task, self._reclaim_task)
                if t is not None and not t.done()
            ]
            self._replenish_task = None
            self._reaper_task = None
            self._reclaim_task = None

            # Fail all remaining queued waiters immediately.
            for queue in self._wait_queues.values():
                while queue:
                    waiter = queue.popleft()
                    if not waiter.future.done():
                        waiter.future.set_exception(
                            RuntimeResourceNonRetryableError(
                                "AgentArts browser provider is shutting down"
                            )
                        )
            self._wait_queues.clear()
            self._notify_prewarm_waiters()

            for inflight in self._store.inflight_creating.values():
                inflight.abort_on_complete = True

            lease_ids: list[str] = []
            seen: set[str] = set()
            for binding in list(self._store.bindings.values()):
                if binding.lease_id not in seen:
                    seen.add(binding.lease_id)
                    lease_ids.append(binding.lease_id)
            while self._store.prewarm_pool:
                rec = self._store.prewarm_pool.popleft()
                if rec.lease_id not in seen:
                    seen.add(rec.lease_id)
                    lease_ids.append(rec.lease_id)
            for reclaim_id in list(self._store.pending_reclaim.keys()):
                if reclaim_id not in seen:
                    seen.add(reclaim_id)
                    lease_ids.append(reclaim_id)

            self._store.bindings.clear()
            self._store.owner_to_slots.clear()
            self._store.pending_notices.clear()
            self._store.owner_to_notice_slots.clear()
            self._store.slot_revisions.clear()
            self._active_use_id.clear()
            self._active_use_owner.clear()
            temp_paths = list(self._store.use_temp_files.values())
            self._store.use_temp_files.clear()
            client = self._client
            self._client = None

        for task in tasks_to_cancel:
            task.cancel()
        if tasks_to_cancel:
            await asyncio.gather(*tasks_to_cancel, return_exceptions=True)

        # Reserve tail budget inside the shutdown deadline so local credential
        # cleanup and client.aclose() always finish before an outer host
        # wait_for(timeout=shutdown_timeout_s) cancels this coroutine.
        cleanup_reserve = min(1.0, self._shutdown_timeout_s * 0.25)
        cloud_deadline = deadline - cleanup_reserve

        try:
            if client is not None:
                attempted: set[str] = set()
                batch = list(lease_ids)
                while True:
                    wait_inflight: asyncio.Event | None = None
                    async with self._lock():
                        for lid in self._store.pending_reclaim:
                            if lid not in attempted and lid not in batch:
                                batch.append(lid)
                        if not batch and self._store.inflight_creating:
                            wait_inflight = asyncio.Event()
                            self._inflight_changed_events.add(wait_inflight)
                    if batch:
                        attempted.update(batch)
                        await self._stop_leases_within_deadline(
                            client, batch, cloud_deadline
                        )
                        batch = []
                        if cloud_deadline - self._clock() <= 0.05:
                            break
                        continue
                    if wait_inflight is None:
                        break
                    remaining = cloud_deadline - self._clock()
                    if remaining <= 0.05:
                        self._inflight_changed_events.discard(wait_inflight)
                        break
                    try:
                        await asyncio.wait_for(wait_inflight.wait(), timeout=remaining)
                    except TimeoutError:
                        break
                    finally:
                        self._inflight_changed_events.discard(wait_inflight)

                async with self._lock():
                    unconfirmed = len(self._store.pending_reclaim) + len(
                        self._store.inflight_creating
                    )
                if unconfirmed > 0:
                    logger.warning(
                        "[AgentArtsBrowser] shutdown finished with %d unconfirmed "
                        "cloud session(s)",
                        unconfirmed,
                    )
        finally:
            await self._temp_mgr.remove_files_concurrent(
                temp_paths, deadline=deadline, clock=self._clock
            )
            await self._temp_mgr.cleanup_process_dir(
                deadline=deadline, clock=self._clock, retry_pending=False
            )
            if client is not None and hasattr(client, "aclose"):
                try:
                    close_timeout = max(0.05, deadline - self._clock())
                    await asyncio.wait_for(client.aclose(), timeout=close_timeout)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[AgentArtsBrowser] client close failed: err=%s",
                        type(exc).__name__,
                    )

    async def _stop_leases_within_deadline(
        self, client: Any, lease_ids: list[str], deadline: float
    ) -> None:
        async def _stop_one(lid: str) -> None:
            remaining = deadline - self._clock()
            if remaining <= 0.05:
                logger.warning(
                    "[AgentArtsBrowser] shutdown budget exhausted before stopping %s",
                    redact_session_id(lid),
                )
                return
            per_call = max(0.05, remaining)
            try:
                ok = await asyncio.wait_for(
                    client.stop_session(lid, timeout_s=per_call),
                    timeout=per_call,
                )
                if ok:
                    self._store.pending_reclaim.pop(lid, None)
                else:
                    logger.warning(
                        "[AgentArtsBrowser] shutdown stop unconfirmed: session=%s",
                        redact_session_id(lid),
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[AgentArtsBrowser] shutdown stop failed: session=%s err=%s",
                    redact_session_id(lid),
                    type(exc).__name__,
                )

        remaining_total = max(0.1, deadline - self._clock())
        try:
            await asyncio.wait_for(
                asyncio.gather(
                    *(_stop_one(lid) for lid in lease_ids),
                    return_exceptions=True,
                ),
                timeout=remaining_total,
            )
        except TimeoutError:
            logger.warning(
                "[AgentArtsBrowser] shutdown reached hard budget (%.1fs)",
                self._shutdown_timeout_s,
            )

    # ------------------------------------------------------------------
    # Core 5 methods: acquire / mark_ready / finish_use / invalidate / release
    # ------------------------------------------------------------------
    async def acquire(
        self,
        scope: RuntimeResourceScope,
        *,
        context: Mapping[str, Any] | None = None,
    ) -> RuntimeResourceLease:
        """Acquire exclusive use of a cloud browser slot (FIFO queued per slot)."""
        del context
        if not self._is_running() or self._config is None or self._client is None:
            raise RuntimeResourceNonRetryableError(
                "AgentArts browser provider is not started"
            )

        slot_key = scope.slot_key
        owner_scope = scope.owner_scope
        use_id = await self._acquire_slot_control(owner_scope, slot_key)
        untracked_tmp_path: Path | None = None

        try:
            binding, previously_delivered = await self._ensure_slot_binding(
                owner_scope=owner_scope,
                slot_key=slot_key,
                use_id=use_id,
            )
            config = self._config
            if config is None:
                raise RuntimeResourceNonRetryableError(
                    "AgentArts browser provider is not started"
                )
            tmp_path = await self._temp_mgr.write_config_file(
                use_id=use_id,
                cdp_endpoint=binding.cdp_endpoint,
                auth_header=config.build_auth_header_value(),
                cloud_session_id=binding.lease_id,
            )
            untracked_tmp_path = tmp_path
            aborted = False
            notice = None
            async with self._lock():
                if (
                    owner_scope in self._store.closing_owners
                    or self._active_use_id.get(slot_key) != use_id
                    or self._shutting_down
                ):
                    aborted = True
                else:
                    self._store.use_temp_files[use_id] = tmp_path
                    untracked_tmp_path = None
                    notice = self._store.peek_expired_flag(slot_key)
                    binding.current_use_id = use_id
                    binding.current_notice_id = notice.notice_id if notice else ""
                    binding.idle_since = None
            if aborted:
                untracked_tmp_path = None
                self._temp_mgr.track_pending_delete(tmp_path)
                await self._temp_mgr.remove_file_with_retry(tmp_path)
                raise RuntimeResourceNonRetryableError(
                    "owner scope is closing or use superseded"
                )

            fingerprint = hashlib.sha256(
                f"{binding.lease_id}:{binding.revision}".encode()
            ).hexdigest()[:16]
            metadata: dict[str, Any] = {
                "previously_delivered": previously_delivered,
                "notice_id": notice.notice_id if notice else "",
            }

            return RuntimeResourceLease(
                lease_id=binding.lease_id,
                use_id=use_id,
                owner_scope=owner_scope,
                slot_key=slot_key,
                provider_name=self.name,
                revision=binding.revision,
                env=build_mcp_tls_env(config),
                headers={},
                extra_args=("--config", str(tmp_path)),
                fingerprint=fingerprint,
                recreated_notice=notice.message if notice else "",
                metadata=metadata,
            )
        except (Exception, asyncio.CancelledError):
            if untracked_tmp_path is not None:
                self._temp_mgr.track_pending_delete(untracked_tmp_path)
                await self._temp_mgr.remove_file_with_retry(untracked_tmp_path)
            await self._release_slot_control_on_error(owner_scope, slot_key, use_id)
            raise

    async def _acquire_slot_control(self, owner_scope: str, slot_key: str) -> str:
        loop = asyncio.get_running_loop()
        async with self._lock():
            if not self._started or self._shutting_down:
                raise RuntimeResourceNonRetryableError(
                    "AgentArts browser provider is not started"
                )
            if owner_scope in self._store.closing_owners:
                raise RuntimeResourceNonRetryableError("owner scope is closing")
            queue = self._wait_queues.get(slot_key)
            if slot_key not in self._active_use_id and not queue:
                use_id = f"u-{uuid.uuid4().hex}"
                self._active_use_id[slot_key] = use_id
                self._active_use_owner[use_id] = owner_scope
                return use_id
            waiter = _SlotWaiter(
                owner_scope=owner_scope,
                future=loop.create_future(),
            )
            self._wait_queues.setdefault(slot_key, deque()).append(waiter)

        try:
            return await waiter.future
        except asyncio.CancelledError:
            async with self._lock():
                q = self._wait_queues.get(slot_key)
                if q is not None:
                    if waiter in q:
                        q.remove(waiter)
                    if not q:
                        self._wait_queues.pop(slot_key, None)
                handed_use_id: str | None = None
                if waiter.future.done() and not waiter.future.cancelled():
                    if waiter.future.exception() is None:
                        handed_use_id = waiter.future.result()
                if (
                    handed_use_id is not None
                    and self._active_use_id.get(slot_key) == handed_use_id
                ):
                    self._handoff_or_release_slot_locked(
                        slot_key, handed_use_id, owner_scope
                    )
            raise

    def _handoff_or_release_slot_locked(
        self, slot_key: str, old_use_id: str, old_owner_scope: str
    ) -> None:
        """Atomically transfer slot control to the head FIFO waiter, or release it."""
        self._active_use_owner.pop(old_use_id, None)
        queue = self._wait_queues.get(slot_key)
        handed = False
        if queue:
            while queue:
                nxt = queue.popleft()
                if nxt.future.done():
                    continue
                if (
                    not self._started
                    or self._shutting_down
                    or nxt.owner_scope in self._store.closing_owners
                ):
                    nxt.future.set_exception(
                        RuntimeResourceNonRetryableError("owner scope is closing")
                    )
                    continue
                next_use_id = f"u-{uuid.uuid4().hex}"
                self._active_use_id[slot_key] = next_use_id
                self._active_use_owner[next_use_id] = nxt.owner_scope
                nxt.future.set_result(next_use_id)
                handed = True
                break
            if not queue:
                self._wait_queues.pop(slot_key, None)
        if not handed:
            self._active_use_id.pop(slot_key, None)
        self._signal_owner_drain_if_idle_locked(old_owner_scope)

    def _signal_owner_drain_if_idle_locked(self, owner_scope: str) -> None:
        if not owner_scope:
            return
        if owner_scope not in self._active_use_owner.values():
            ev = self._owner_drain_events.get(owner_scope)
            if ev is not None:
                ev.set()

    async def _release_slot_control_on_error(
        self, owner_scope: str, slot_key: str, use_id: str
    ) -> None:
        tmp_path: Path | None = None
        async with self._lock():
            tmp_path = self._store.use_temp_files.pop(use_id, None)
            binding = self._store.bindings.get(slot_key)
            if binding is not None and binding.current_use_id == use_id:
                binding.current_use_id = None
                binding.current_notice_id = ""
                binding.idle_since = self._clock()
            if self._active_use_id.get(slot_key) == use_id:
                self._handoff_or_release_slot_locked(slot_key, use_id, owner_scope)
        if tmp_path is not None:
            await self._temp_mgr.remove_file_with_retry(tmp_path)

    async def _ensure_slot_binding(
        self,
        *,
        owner_scope: str,
        slot_key: str,
        use_id: str,
    ) -> tuple[CloudBindingRecord, bool]:
        client = self._client
        config = self._config
        if client is None or config is None:
            raise RuntimeResourceNonRetryableError(
                "AgentArts browser provider is not started"
            )

        # Case A: slot already has a binding -> verify with GET sessions-get.
        existing: CloudBindingRecord | None = None
        async with self._lock():
            existing = self._store.bindings.get(slot_key)
            if existing is not None:
                existing.current_use_id = use_id

        if existing is not None:
            try:
                status = await client.show_session(existing.lease_id)
            except AgentArtsTakeoverError as exc:
                raise RuntimeResourceNonRetryableError(str(exc)) from exc
            except (AgentArtsAuthError, AgentArtsQuotaError) as exc:
                raise RuntimeResourceNonRetryableError(str(exc)) from exc
            except AgentArtsTransientError as exc:
                raise RuntimeResourceError(str(exc)) from exc

            if status is not None:
                if status.stream_status == "disabled":
                    raise RuntimeResourceNonRetryableError(
                        "Cloud browser automation stream disabled by manual takeover"
                    )
                async with self._lock():
                    if owner_scope in self._store.closing_owners:
                        raise RuntimeResourceNonRetryableError("owner scope is closing")
                    if self._active_use_id.get(slot_key) != use_id:
                        raise RuntimeResourceNonRetryableError("use_id superseded")
                    existing.idle_since = None
                    if status.stream_endpoint:
                        existing.cdp_endpoint = status.stream_endpoint
                    return existing, existing.delivered

            # Confirmed gone on cloud -> unify expiry unbind & notice recording.
            async with self._lock():
                self._store.record_expired_binding(
                    slot_key,
                    existing.lease_id,
                    notice_message=_DEFAULT_RECREATED_NOTICE,
                    expected_use_id=use_id,
                )

        # Case B: allocate fresh instance (pool -> realtime -> wait prewarm).
        return await self._allocate_fresh_binding(
            owner_scope=owner_scope,
            slot_key=slot_key,
            use_id=use_id,
        )

    @staticmethod
    async def _recover_incomplete_create(
        client: Any, session_id: str
    ) -> CloudSessionInfo | None:
        """Probe a known ``session_id`` once to recover a missing stream URL."""
        try:
            status = await client.show_session(session_id)
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "[AgentArtsBrowser] incomplete create probe failed: session=%s err=%s",
                redact_session_id(session_id),
                type(exc).__name__,
            )
            return None
        if status is None or not status.stream_endpoint:
            return None
        if status.stream_status == "disabled":
            return None
        return CloudSessionInfo(
            session_id=session_id,
            stream_endpoint=status.stream_endpoint,
            stream_status=status.stream_status,
        )

    def _reclaim_known_create_locked(
        self, create_id: str, session_id: str, *, reason: str
    ) -> None:
        """Move an in-flight create with known ``session_id`` to pending reclaim."""
        self._store.inflight_creating.pop(create_id, None)
        self._store.enqueue_reclaim(session_id, reason=reason, now=self._clock())
        self._schedule_reclaim()
        self._notify_inflight_changed()

    async def _allocate_fresh_binding(
        self,
        *,
        owner_scope: str,
        slot_key: str,
        use_id: str,
    ) -> tuple[CloudBindingRecord, bool]:
        client = self._client
        config = self._config
        if client is None or config is None:
            raise RuntimeResourceNonRetryableError(
                "AgentArts browser provider is not started"
            )

        while True:
            wait_prewarm_event: asyncio.Event | None = None
            create_id: str | None = None

            async with self._lock():
                now = self._clock()
                self._store.prune_expired_unknown_inflight(now)
                if not self._is_running():
                    raise RuntimeResourceNonRetryableError(
                        "AgentArts browser provider is shutting down"
                    )
                if (
                    owner_scope in self._store.closing_owners
                    or self._active_use_id.get(slot_key) != use_id
                ):
                    raise RuntimeResourceNonRetryableError("owner scope is closing")

                # 1. Pop first fresh instance from prewarm_pool.
                fresh = self._pop_fresh_prewarm_locked(now)
                if fresh is not None:
                    binding = self._store.bind_slot(
                        owner_scope=owner_scope,
                        slot_key=slot_key,
                        lease_id=fresh.lease_id,
                        cdp_endpoint=fresh.cdp_endpoint,
                        created_at=fresh.created_at,
                    )
                    binding.current_use_id = use_id
                    if config.prewarm_count > 0:
                        self._schedule_replenish()
                    return binding, False

                # 2. Check unified quota ledger for realtime creation.
                snap = self._store.quota_snapshot(
                    config.prewarm_count, config.max_sessions
                )
                if snap.remaining is None or snap.remaining > 0:
                    create_id = f"c-{uuid.uuid4().hex}"
                    self._store.inflight_creating[create_id] = InflightCreateRecord(
                        create_id=create_id,
                        source="realtime",
                        owner_scope=owner_scope,
                        slot_key=slot_key,
                        started_at=now,
                    )
                elif snap.inflight_prewarm > 0:
                    wait_prewarm_event = asyncio.Event()
                    self._prewarm_done_events.add(wait_prewarm_event)
                else:
                    raise RuntimeResourceNonRetryableError(
                        "Cloud browser capacity limit reached"
                    )

            if wait_prewarm_event is not None:
                try:
                    await wait_prewarm_event.wait()
                finally:
                    self._prewarm_done_events.discard(wait_prewarm_event)
                continue

            if create_id is None:
                raise RuntimeResourceNonRetryableError(
                    "AgentArts browser create reservation missing"
                )
            try:
                info = await client.start_session(
                    build_cloud_session_name(slot_key),
                    session_timeout=AGENTARTS_SESSION_TIMEOUT_S,
                )
            except AgentArtsIncompleteCreateError as exc:
                recovered: CloudSessionInfo | None = None
                try:
                    recovered = await self._recover_incomplete_create(
                        client, exc.session_id
                    )
                except asyncio.CancelledError:
                    async with self._lock():
                        self._reclaim_known_create_locked(
                            create_id,
                            exc.session_id,
                            reason="cancelled_incomplete_create",
                        )
                    raise
                if recovered is None:
                    async with self._lock():
                        self._reclaim_known_create_locked(
                            create_id,
                            exc.session_id,
                            reason="incomplete_create",
                        )
                    raise RuntimeResourceError(str(exc)) from exc
                info = recovered
            except AgentArtsCreateTimeoutError as exc:
                async with self._lock():
                    self._store.mark_unknown_inflight(
                        create_id,
                        now=self._clock(),
                        cooldown_s=UNKNOWN_CREATE_COOLDOWN_S,
                    )
                    self._notify_inflight_changed()
                logger.warning(
                    "[AgentArtsBrowser] realtime create timed out; 960s cooldown"
                )
                raise RuntimeResourceError(str(exc)) from exc
            except asyncio.CancelledError:
                async with self._lock():
                    self._store.mark_unknown_inflight(
                        create_id,
                        now=self._clock(),
                        cooldown_s=UNKNOWN_CREATE_COOLDOWN_S,
                    )
                    self._notify_inflight_changed()
                raise
            except (
                AgentArtsAuthError,
                AgentArtsQuotaError,
                AgentArtsTakeoverError,
            ) as exc:
                async with self._lock():
                    self._store.inflight_creating.pop(create_id, None)
                    self._notify_inflight_changed()
                raise RuntimeResourceNonRetryableError(str(exc)) from exc
            except Exception as exc:  # noqa: BLE001
                async with self._lock():
                    self._store.inflight_creating.pop(create_id, None)
                    self._notify_inflight_changed()
                raise RuntimeResourceError(str(exc)) from exc

            async with self._lock():
                inflight = self._store.inflight_creating.pop(create_id, None)
                aborted = (
                    inflight is None
                    or inflight.abort_on_complete
                    or owner_scope in self._store.closing_owners
                    or self._active_use_id.get(slot_key) != use_id
                    or self._shutting_down
                )
                if aborted:
                    self._store.enqueue_reclaim(
                        info.session_id,
                        reason="aborted_realtime_create",
                        now=self._clock(),
                    )
                    self._schedule_reclaim()
                    self._notify_inflight_changed()
                    raise RuntimeResourceNonRetryableError("owner scope is closing")

                binding = self._store.bind_slot(
                    owner_scope=owner_scope,
                    slot_key=slot_key,
                    lease_id=info.session_id,
                    cdp_endpoint=info.stream_endpoint,
                    created_at=self._clock(),
                )
                binding.current_use_id = use_id
                self._notify_inflight_changed()
                return binding, False

    def _pop_fresh_prewarm_locked(self, now: float) -> PrewarmRecord | None:
        max_age = float(AGENTARTS_SESSION_TIMEOUT_S - PREWARM_TTL_MARGIN_S)
        retired_any = False
        while self._store.prewarm_pool:
            rec = self._store.prewarm_pool.popleft()
            if now - rec.created_at < max_age:
                if retired_any:
                    self._schedule_reclaim()
                return rec
            self._store.enqueue_reclaim(rec.lease_id, reason="prewarm_aged", now=now)
            retired_any = True
        if retired_any:
            self._schedule_reclaim()
        return None

    async def mark_ready(self, slot_key: str, use_id: str) -> None:
        """Confirm delivery for matching ``use_id`` and clear its pending notice."""
        async with self._lock():
            if self._active_use_id.get(slot_key) != use_id:
                return
            binding = self._store.bindings.get(slot_key)
            if binding is None or binding.current_use_id != use_id:
                return
            binding.delivered = True
            if binding.current_notice_id:
                self._store.clear_expired_flag_if_matches(
                    slot_key, binding.current_notice_id
                )
                binding.current_notice_id = ""

    async def finish_use(self, slot_key: str, use_id: str, *, reason: str = "") -> None:
        """CAS-return use; keep binding and pending notice; remove temp file."""
        del reason
        tmp_path: Path | None = None
        async with self._lock():
            if self._active_use_id.get(slot_key) != use_id:
                return
            binding = self._store.bindings.get(slot_key)
            if binding is not None and binding.current_use_id == use_id:
                binding.current_use_id = None
                binding.current_notice_id = ""
                binding.idle_since = self._clock()
            owner_scope = self._active_use_owner.get(use_id, "")
            tmp_path = self._store.use_temp_files.pop(use_id, None)
            self._handoff_or_release_slot_locked(slot_key, use_id, owner_scope)

        if tmp_path is not None:
            await self._temp_mgr.remove_file_with_retry(tmp_path)

    async def invalidate(
        self,
        slot_key: str,
        *,
        lease_id: str | None = None,
        use_id: str | None = None,
        reason: str = "",
    ) -> None:
        """Unbind faulty lease to reclaim; keep ``active_use_id`` for finish_use."""
        tmp_path: Path | None = None
        async with self._lock():
            binding = self._store.bindings.get(slot_key)
            if binding is None:
                return
            if lease_id is not None and binding.lease_id != lease_id:
                return
            if use_id is not None and binding.current_use_id != use_id:
                return
            if use_id is not None:
                tmp_path = self._store.use_temp_files.pop(use_id, None)
            self._store.unbind_slot(slot_key)
            self._store.enqueue_reclaim(
                binding.lease_id,
                reason=reason or "invalidated",
                now=self._clock(),
            )
            if binding.delivered:
                self._store.record_notice_if_delivered(
                    binding,
                    notice_message=_DEFAULT_RECREATED_NOTICE,
                )
            self._schedule_reclaim()
            if self._config is not None and self._config.prewarm_count > 0:
                self._schedule_replenish()
        if tmp_path is not None:
            await self._temp_mgr.remove_file_with_retry(tmp_path)

    async def release_owner_scope(
        self,
        owner_scope: str,
        *,
        reason: str = "",
        on_close_local: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """Three-step deletion: closing -> close local & drain -> stop remote."""
        owner = (owner_scope or "").strip()
        if not owner:
            return

        # Step 1: atomic seal under lock.
        leases_to_stop: list[str] = []
        inflight_use_ids: list[str] = []
        drain_event: asyncio.Event | None = None
        async with self._lock():
            now = self._clock()
            self._store.closing_owners.add(owner)

            # Fail all queued waiters belonging to owner_scope.
            for slot_key in list(self._wait_queues.keys()):
                queue = self._wait_queues[slot_key]
                kept: deque[_SlotWaiter] = deque()
                while queue:
                    waiter = queue.popleft()
                    if waiter.owner_scope == owner:
                        if not waiter.future.done():
                            waiter.future.set_exception(
                                RuntimeResourceNonRetryableError(
                                    "owner scope is closing"
                                )
                            )
                    else:
                        kept.append(waiter)
                if kept:
                    self._wait_queues[slot_key] = kept
                else:
                    self._wait_queues.pop(slot_key, None)

            # Clear pending notices & revisions for this owner.
            self._notify_prewarm_waiters()
            self._store.clear_notices_for_owner(owner)
            slots = list(self._store.owner_to_slots.get(owner, ()))
            for slot_key in list(self._store.slot_revisions.keys()):
                if slot_key == owner or slot_key.startswith(f"{owner}::"):
                    self._store.slot_revisions.pop(slot_key, None)

            # Mark in-flight creates for this owner to abort & reclaim on return.
            for inflight in self._store.inflight_creating.values():
                if inflight.owner_scope == owner:
                    inflight.abort_on_complete = True

            # Move every bound slot of this owner to pending_reclaim (held until
            # Step 2 local close & drain finishes so reaper cannot stop early).
            for slot_key in slots:
                binding = self._store.unbind_slot(slot_key)
                if binding is not None:
                    self._store.enqueue_reclaim(
                        binding.lease_id,
                        reason=reason or "release_owner_scope",
                        now=now,
                        held_by_caller=True,
                    )
                    leases_to_stop.append(binding.lease_id)

            # Track active in-flight tasks for bounded drain.
            inflight_use_ids = [
                uid
                for uid, active_owner in self._active_use_owner.items()
                if active_owner == owner
            ]
            if inflight_use_ids:
                drain_event = self._owner_drain_events.setdefault(
                    owner, asyncio.Event()
                )

        try:
            # Step 2: close local MCP bindings & drain in-flight tasks (bounded).
            if on_close_local is not None:
                try:
                    await on_close_local()
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[AgentArtsBrowser] on_close_local failed during release: "
                        "err=%s",
                        type(exc).__name__,
                    )

            if drain_event is not None:
                try:
                    await asyncio.wait_for(
                        drain_event.wait(), timeout=self._drain_timeout_s
                    )
                except TimeoutError:
                    logger.warning(
                        "[AgentArtsBrowser] drain timed out for owner_scope (%.1fs)",
                        self._drain_timeout_s,
                    )
                finally:
                    async with self._lock():
                        self._owner_drain_events.pop(owner, None)

            # Force-clean any remaining temp files associated with this owner's uses.
            leftover_paths: list[Path] = []
            async with self._lock():
                for uid in inflight_use_ids:
                    path = self._store.use_temp_files.pop(uid, None)
                    if path is not None:
                        leftover_paths.append(path)
            for path in leftover_paths:
                await self._temp_mgr.remove_file_with_retry(path)

            # Step 3: stop cloud sessions concurrently (single failure never blocks).
            client = self._client
            if client is not None and leases_to_stop:

                async def _stop_one(lid: str) -> None:
                    try:
                        ok = await client.stop_session(lid)
                    except Exception as exc:  # noqa: BLE001
                        logger.debug(
                            "[AgentArtsBrowser] release stop failed: session=%s err=%s",
                            redact_session_id(lid),
                            type(exc).__name__,
                        )
                        ok = False
                    async with self._lock():
                        if ok:
                            self._store.pending_reclaim.pop(lid, None)
                        else:
                            rec = self._store.pending_reclaim.get(lid)
                            if rec is not None:
                                rec.held_by_caller = False
                                rec.attempts += 1
                                rec.next_retry_at = self._clock() + min(
                                    60.0, 2.0 ** min(rec.attempts, 5)
                                )

                await asyncio.gather(
                    *(_stop_one(lid) for lid in leases_to_stop),
                    return_exceptions=True,
                )
        finally:
            self._owner_drain_events.pop(owner, None)
            released_held = False
            for lid in leases_to_stop:
                rec = self._store.pending_reclaim.get(lid)
                if rec is not None and rec.held_by_caller:
                    rec.held_by_caller = False
                    released_held = True
            if released_held and self._is_running():
                self._schedule_reclaim()

        async with self._lock():
            if (
                self._is_running()
                and self._config is not None
                and self._config.prewarm_count > 0
            ):
                self._schedule_replenish()

    # ------------------------------------------------------------------
    # Background replenish, reclaim & 60s reaper
    # ------------------------------------------------------------------
    def _notify_prewarm_waiters(self) -> None:
        for ev in list(self._prewarm_done_events):
            ev.set()

    def _notify_inflight_changed(self) -> None:
        for ev in list(self._inflight_changed_events):
            ev.set()

    def _schedule_replenish(self) -> None:
        if not self._started or self._shutting_down:
            return
        if self._replenish_task is not None and not self._replenish_task.done():
            return
        self._replenish_task = asyncio.create_task(
            self._replenish_loop(),
            name="agentarts-browser-replenish",
        )

    def _schedule_reclaim(self) -> None:
        if not self._started or self._shutting_down:
            return
        if self._reclaim_task is not None and not self._reclaim_task.done():
            return
        self._reclaim_task = asyncio.create_task(
            self._drain_pending_reclaim(),
            name="agentarts-browser-reclaim",
        )

    async def _replenish_loop(self) -> None:
        while self._started and not self._shutting_down:
            config = self._config
            client = self._client
            if config is None or client is None or config.prewarm_count <= 0:
                return
            async with self._lock():
                now = self._clock()
                self._store.prune_expired_unknown_inflight(now)
                snap = self._store.quota_snapshot(
                    config.prewarm_count, config.max_sessions
                )
                if snap.to_replenish <= 0:
                    return
                create_id = f"pw-{uuid.uuid4().hex}"
                self._store.inflight_creating[create_id] = InflightCreateRecord(
                    create_id=create_id,
                    source="prewarm",
                    owner_scope="",
                    slot_key="",
                    started_at=now,
                )

            try:
                info = await client.start_session(
                    build_cloud_session_name("prewarm"),
                    session_timeout=AGENTARTS_SESSION_TIMEOUT_S,
                )
            except AgentArtsIncompleteCreateError as exc:
                recovered_pw: CloudSessionInfo | None = None
                try:
                    recovered_pw = await self._recover_incomplete_create(
                        client, exc.session_id
                    )
                except asyncio.CancelledError:
                    async with self._lock():
                        self._reclaim_known_create_locked(
                            create_id,
                            exc.session_id,
                            reason="cancelled_incomplete_prewarm",
                        )
                        self._notify_prewarm_waiters()
                    raise
                if recovered_pw is None:
                    async with self._lock():
                        self._reclaim_known_create_locked(
                            create_id,
                            exc.session_id,
                            reason="incomplete_prewarm_create",
                        )
                        self._notify_prewarm_waiters()
                    await asyncio.sleep(self._replenish_backoff_s)
                    self._replenish_backoff_s = min(
                        60.0, self._replenish_backoff_s * 2.0
                    )
                    continue
                info = recovered_pw
            except AgentArtsCreateTimeoutError:
                async with self._lock():
                    self._store.mark_unknown_inflight(
                        create_id,
                        now=self._clock(),
                        cooldown_s=UNKNOWN_CREATE_COOLDOWN_S,
                    )
                    self._notify_prewarm_waiters()
                    self._notify_inflight_changed()
                await asyncio.sleep(self._replenish_backoff_s)
                self._replenish_backoff_s = min(60.0, self._replenish_backoff_s * 2.0)
                continue
            except asyncio.CancelledError:
                async with self._lock():
                    self._store.mark_unknown_inflight(
                        create_id,
                        now=self._clock(),
                        cooldown_s=UNKNOWN_CREATE_COOLDOWN_S,
                    )
                    self._notify_prewarm_waiters()
                    self._notify_inflight_changed()
                raise
            except Exception as exc:  # noqa: BLE001
                async with self._lock():
                    self._store.inflight_creating.pop(create_id, None)
                    self._notify_prewarm_waiters()
                    self._notify_inflight_changed()
                logger.warning(
                    "[AgentArtsBrowser] prewarm create failed: err=%s",
                    type(exc).__name__,
                )
                await asyncio.sleep(self._replenish_backoff_s)
                self._replenish_backoff_s = min(60.0, self._replenish_backoff_s * 2.0)
                continue

            async with self._lock():
                inflight = self._store.inflight_creating.pop(create_id, None)
                if (
                    not self._is_running()
                    or inflight is None
                    or inflight.abort_on_complete
                ):
                    self._store.enqueue_reclaim(
                        info.session_id,
                        reason="aborted_prewarm",
                        now=self._clock(),
                    )
                    if not self._shutting_down:
                        self._schedule_reclaim()
                else:
                    self._store.prewarm_pool.append(
                        PrewarmRecord(
                            lease_id=info.session_id,
                            cdp_endpoint=info.stream_endpoint,
                            created_at=self._clock(),
                        )
                    )
                    self._replenish_backoff_s = 2.0
                self._notify_prewarm_waiters()
                self._notify_inflight_changed()

    async def _drain_pending_reclaim(self) -> None:
        client = self._client
        if client is None:
            return
        async with self._lock():
            now = self._clock()
            due: list[str] = []
            for rec in self._store.pending_reclaim.values():
                if not rec.held_by_caller and rec.next_retry_at <= now:
                    due.append(rec.lease_id)
        for lid in due:
            if self._shutting_down:
                return
            try:
                ok = await client.stop_session(lid)
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "[AgentArtsBrowser] reclaim stop failed: session=%s err=%s",
                    redact_session_id(lid),
                    type(exc).__name__,
                )
                ok = False
            async with self._lock():
                if ok:
                    self._store.pending_reclaim.pop(lid, None)
                else:
                    rec = self._store.pending_reclaim.get(lid)
                    if rec is not None:
                        rec.attempts += 1
                        rec.next_retry_at = self._clock() + min(
                            60.0, 2.0 ** min(rec.attempts, 5)
                        )

    async def reap_once(self) -> None:
        """Run one reaper cycle (public for deterministic unit tests)."""
        if not self._started or self._shutting_down:
            return
        client = self._client
        config = self._config
        if client is None or config is None:
            return

        max_prewarm_age = float(AGENTARTS_SESSION_TIMEOUT_S - PREWARM_TTL_MARGIN_S)
        idle_to_check: list[tuple[str, str]] = []
        async with self._lock():
            now = self._clock()
            self._store.prune_expired_unknown_inflight(now)

            # 1. Retire aged blank prewarm instances (>= 780s). Never apply to bindings!
            kept_prewarm: deque[PrewarmRecord] = deque()
            while self._store.prewarm_pool:
                rec = self._store.prewarm_pool.popleft()
                if now - rec.created_at >= max_prewarm_age:
                    self._store.enqueue_reclaim(
                        rec.lease_id, reason="prewarm_ttl", now=now
                    )
                else:
                    kept_prewarm.append(rec)
            self._store.prewarm_pool = kept_prewarm

            # 2. Collect idle bound instances for remote expiry check.
            for slot_key, binding in self._store.bindings.items():
                if (
                    binding.current_use_id is None
                    and slot_key not in self._active_use_id
                ):
                    idle_to_check.append((slot_key, binding.lease_id))

        # 3. Query cloud status for idle bindings outside lock.
        for slot_key, lease_id in idle_to_check:
            if self._shutting_down:
                return
            try:
                status = await client.show_session(lease_id)
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "[AgentArtsBrowser] reaper show_session skipped: session=%s err=%s",
                    redact_session_id(lease_id),
                    type(exc).__name__,
                )
                continue
            if status is None:
                async with self._lock():
                    self._store.record_expired_binding(
                        slot_key,
                        lease_id,
                        notice_message=_DEFAULT_RECREATED_NOTICE,
                        expected_use_id=None,
                    )

        # 4. Retry pending stops, pending temp deletes & replenish pool if needed.
        await self._drain_pending_reclaim()
        await self._temp_mgr.retry_pending_deletes()
        async with self._lock():
            if self._started and not self._shutting_down and config.prewarm_count > 0:
                snap = self._store.quota_snapshot(
                    config.prewarm_count, config.max_sessions
                )
                if snap.to_replenish > 0:
                    self._schedule_replenish()

    async def _reaper_loop(self) -> None:
        while self._started and not self._shutting_down:
            await asyncio.sleep(self._reaper_interval_s)
            if not self._started or self._shutting_down:
                return
            try:
                await self.reap_once()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[AgentArtsBrowser] reaper cycle error: err=%s",
                    type(exc).__name__,
                )


__all__ = ["AgentArtsSessionManager"]

"""Process-local pool of session-bound, ready-to-run DeepAgent instances."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import secrets
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TYPE_CHECKING

from agent_gateway.common.work_mode import (
    DEFAULT_PROJECT_ID_CODE,
    DEFAULT_PROJECT_ID_WORK,
)

from jiuwenswarm.common.eval_mode import NORMAL_MODE, is_normal_mode
from jiuwenswarm.common.paths import get_agent_sessions_dir
from jiuwenswarm.server.runtime.session import project_store

if TYPE_CHECKING:
    from jiuwenswarm.server.runtime.agent_manager import AgentManager
    from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm


logger = logging.getLogger(__name__)

# The personal worker enables full prewarming by default. Other pool callers
# can opt in to the original shared-resource prewarm.
_PREWARM_ENABLED_ENV_KEY = "JIUWENSWARM_AGENT_PREWARM"
_PREWARM_ON_VALUES = frozenset({"1", "true", "yes", "on"})
_PREWARM_OFF_VALUES = frozenset({"0", "false", "no", "off"})
_PREWARM_DRAIN_TIMEOUT_SECONDS = 5.0


def prewarm_enabled_by_env() -> bool:
    """Return whether background session prewarming is switched on.

    Returns:
        True only when the environment explicitly opts in; False when the
        switch is unset or carries an unrecognized value.
    """
    raw = str(os.environ.get(_PREWARM_ENABLED_ENV_KEY, "") or "").strip().lower()
    if raw in _PREWARM_ON_VALUES:
        return True
    if raw and raw not in _PREWARM_OFF_VALUES:
        logger.warning(
            "Ignoring unrecognized %s value %r; keeping prewarming disabled.",
            _PREWARM_ENABLED_ENV_KEY,
            raw,
        )
    return False


def prewarm_env_overridden() -> bool:
    """Return whether the environment supplies any prewarm switch value."""
    return bool(str(os.environ.get(_PREWARM_ENABLED_ENV_KEY, "") or "").strip())


def _zero_stats() -> dict[str, int]:
    """Return the pool statistics reported when nothing is being warmed.

    Returns:
        A statistics mapping with every counter set to zero.
    """
    return {"target": 0, "ready": 0, "warming": 0, "failed": 0, "stale": 0}


def _normalize_project_dir(value: str | None) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    return os.path.normcase(os.path.abspath(os.path.expanduser(raw)))


@dataclass(frozen=True, slots=True)
class WarmKey:
    channel_id: str
    project_id: str
    project_dir: str
    work_mode: str
    is_swarm: bool = False
    standalone_normal: bool = False

    @property
    def agent_mode(self) -> str:
        if self.standalone_normal:
            return NORMAL_MODE
        return "code" if self.work_mode == "code" else "agent"

    @property
    def agent_sub_mode(self) -> str | None:
        return "normal" if self.work_mode == "code" else None


@dataclass(frozen=True, slots=True)
class WarmRevision:
    boot_id: str
    config_fingerprint: str
    sequence: int


@dataclass(slots=True)
class WarmSlot:
    key: WarmKey
    session_id: str
    revision: WarmRevision
    agent: "JiuWenSwarm"
    ready_at: float


@dataclass(frozen=True, slots=True)
class WarmClaim:
    session_id: str
    prewarm_hit: bool
    prewarm_status: str


class AgentWarmPool:
    """Own a bounded set of unclaimed, initialized Agent sessions."""

    EXCLUDED_CHANNELS = frozenset({"acp", "a2a"})

    def __init__(
        self,
        manager: "AgentManager",
        *,
        max_concurrency: int = 1,
        max_ready_slots: int = 1,
        max_foreground_concurrency: int = 8,
        background_cooldown_seconds: float = 0.25,
        enabled: bool | None = None,
        default_web_work: bool = False,
        full_sessions: bool = False,
    ) -> None:
        self._manager = manager
        use_default = enabled is None and not os.environ.get(_PREWARM_ENABLED_ENV_KEY, "").strip()
        self._default_web_only = use_default and default_web_work and not full_sessions
        self._enabled = (
            (use_default and (default_web_work or full_sessions)) or prewarm_enabled_by_env()
        ) if enabled is None else enabled
        self._full_sessions = full_sessions and self._enabled
        normal_channel = os.environ.get("JIUWENSWARM_NORMAL_PREWARM_CHANNEL", "").strip().lower() or "default"
        self._normal_channel = (
            normal_channel if self._full_sessions and normal_channel not in self.EXCLUDED_CHANNELS | {"web"} else ""
        )
        self._boot_id = uuid.uuid4().hex
        self._sequence = 0
        self._revision = WarmRevision(self._boot_id, "", 0)
        self._enabled_channels: set[str] = set()
        self._desired: set[WarmKey] = set()
        self._slots: dict[WarmKey, WarmSlot] = {}
        self._tasks: dict[WarmKey, asyncio.Task[None]] = {}
        self._task_revisions: dict[WarmKey, WarmRevision] = {}
        self._task_session_ids: dict[WarmKey, str] = {}
        self._pending: dict[WarmKey, WarmRevision] = {}
        self._session_tasks: dict[str, asyncio.Task[None]] = {}
        self._draining_preparations: set[asyncio.Task[None]] = set()
        self._promoted_sessions: set[str] = set()
        self._claimed_pins: dict[str, "JiuWenSwarm"] = {}
        self._pin_release_tasks: set[asyncio.Task[None]] = set()
        self._failed: dict[WarmKey, str] = {}
        self._lock = asyncio.Lock()
        # OpenJiuwen registers tools and resources in process-global managers.
        # Never let speculative and foreground DeepAgent construction mutate
        # those registries concurrently.
        self._initialization_lock = asyncio.Lock()
        self._max_concurrency = max(1, int(max_concurrency))
        self._max_ready_slots = max(1, int(max_ready_slots))
        self._semaphore = asyncio.Semaphore(self._max_concurrency)
        self._foreground_semaphore = asyncio.Semaphore(
            max(1, int(max_foreground_concurrency))
        )
        self._foreground_count = 0
        # Shares the pool lock so promotion can wake idle waiters atomically.
        self._foreground_condition = asyncio.Condition(self._lock)
        self._background_cooldown_seconds = max(0.0, float(background_cooldown_seconds))
        self._background_pump_task: asyncio.Task[None] | None = None
        self._closed = False
        self._marker_dir = get_agent_sessions_dir() / ".prewarm"
        self._cleanup_stale_markers()

    @property
    def boot_id(self) -> str:
        return self._boot_id

    @property
    def defaults_to_web_work(self) -> bool:
        return self._default_web_only

    @property
    def warms_full_sessions(self) -> bool:
        return self._full_sessions

    @staticmethod
    def make_key(
        *,
        channel_id: str,
        project_id: str,
        project_dir: str | None,
        work_mode: str,
        is_swarm: bool = False,
        mode: str | None = None,
    ) -> WarmKey:
        standalone_normal = is_normal_mode(mode)
        return WarmKey(
            channel_id=str(channel_id or "default").strip() or "default",
            project_id=str(project_id or "").strip(),
            project_dir=_normalize_project_dir(project_dir),
            work_mode="code" if not standalone_normal and str(work_mode).strip().lower() == "code" else "work",
            is_swarm=bool(is_swarm),
            standalone_normal=standalone_normal,
        )

    @staticmethod
    def config_fingerprint(config: Any, env: Any = None) -> str:
        payload = json.dumps(
            {"config": config, "env": env if isinstance(env, dict) else {}},
            sort_keys=True,
            ensure_ascii=False,
            default=repr,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def _next_revision(self, config: Any, env: Any = None) -> WarmRevision:
        self._sequence += 1
        return WarmRevision(
            self._boot_id,
            self.config_fingerprint(config, env),
            self._sequence,
        )

    @staticmethod
    def _new_session_id(channel_id: str) -> str:
        prefix = str(channel_id or "default").strip() or "default"
        from jiuwenswarm.common.projectless_workspace import note_new_session

        session_id = f"{prefix}_{int(time.time() * 1000):x}_{secrets.token_hex(6)}"
        note_new_session(session_id)
        return session_id

    def _marker_path(self, session_id: str) -> Path:
        return self._marker_dir / f"{session_id}.json"

    def _write_marker(self, session_id: str, key: WarmKey) -> None:
        self._marker_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "boot_id": self._boot_id,
            "session_id": session_id,
            "key": {
                "channel_id": key.channel_id,
                "project_id": key.project_id,
                "project_dir": key.project_dir,
                "work_mode": key.work_mode,
                "is_swarm": key.is_swarm,
            },
        }
        self._marker_path(session_id).write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )

    def clear_marker(self, session_id: str) -> None:
        try:
            self._marker_path(session_id).unlink(missing_ok=True)
        except OSError:
            logger.warning("Failed to remove prewarm marker: session_id=%s", session_id)

    def _cleanup_stale_markers(self) -> None:
        if not self._marker_dir.exists():
            return
        for marker in self._marker_dir.glob("*.json"):
            try:
                payload = json.loads(marker.read_text(encoding="utf-8"))
                if payload.get("boot_id") != self._boot_id:
                    session_id = str(payload.get("session_id") or "").strip()
                    if not session_id or marker.name != f"{session_id}.json":
                        raise ValueError("warm marker does not match its session")
                    self._discard_unclaimed_workspace(session_id)
            except (OSError, ValueError, TypeError):
                logger.warning("Invalid prewarm marker left in place: %s", marker)

    def _discard_unclaimed_workspace(self, session_id: str) -> None:
        if not self._marker_path(session_id).is_file():
            return
        try:
            root = get_agent_sessions_dir().resolve()
            session_dir = root / session_id
            # A marker owns only its direct workspace and never owns product metadata.
            if session_dir.parent == root and session_dir.resolve() == session_dir:
                if session_dir.is_dir() and not (session_dir / "metadata.json").exists():
                    shutil.rmtree(session_dir)
        except OSError:
            logger.warning("Failed to remove unclaimed prewarm workspace: session_id=%s", session_id, exc_info=True)
            return  # Keep its marker so a restart can retry.
        self.clear_marker(session_id)

    def _desired_keys(self, enabled_channels: set[str] | None = None) -> set[WarmKey]:
        channels = (
            self._enabled_channels if enabled_channels is None else enabled_channels
        )
        if self._default_web_only:
            if "web" not in channels:
                return set()
            return {self.make_key(channel_id="web", project_id=DEFAULT_PROJECT_ID_WORK,
                                  project_dir=None, work_mode="work")}
        projects = [project for project in project_store.list_projects(cache_bust=True) if not project.hidden]
        records = [
            (p.project_id, p.project_dir, p.work_mode) for p in projects
        ]
        records.extend(
            [
                (DEFAULT_PROJECT_ID_WORK, "", "work"),
                (DEFAULT_PROJECT_ID_CODE, "", "code"),
            ]
        )
        keys = {
            self.make_key(
                channel_id=channel,
                project_id=project_id,
                project_dir=project_dir,
                work_mode=work_mode,
            )
            for channel in channels
            for project_id, project_dir, work_mode in records
        }
        if self._normal_channel:
            keys.update(
                self.make_key(
                    channel_id=self._normal_channel, project_id=project.project_id,
                    project_dir=project.project_dir, work_mode=project.work_mode, mode=NORMAL_MODE,
                )
                for project in projects if project.project_dir
            )
        return keys

    @staticmethod
    def _key_priority(key: WarmKey) -> tuple[int, str, str]:
        """Prioritize default Web sessions, then fixed-project Normal and Code."""
        if AgentWarmPool._is_default_web_work(key):
            return 0, key.channel_id, key.project_id
        if key.channel_id == "web" and key.project_id == DEFAULT_PROJECT_ID_CODE and not key.project_dir:
            return 1, key.channel_id, key.project_id
        if key.standalone_normal:
            return 2, key.channel_id, key.project_id
        if key.channel_id == "web" and key.work_mode == "code":
            return 3, key.channel_id, key.project_id
        return 4, key.channel_id, key.project_id

    @staticmethod
    def _is_default_web_work(key: WarmKey) -> bool:
        return (key.channel_id == "web" and key.work_mode == "work"
                and key.project_id == DEFAULT_PROJECT_ID_WORK and not key.project_dir
                and not key.standalone_normal)

    async def sync(
        self,
        enabled_channels: list[str],
        *,
        config: Any,
        env: Any = None,
    ) -> dict[str, int]:
        if not self._enabled:
            return _zero_stats()
        channels: set[str] = set()
        for channel in enabled_channels:
            normalized_channel = str(channel).strip().lower()
            if normalized_channel and normalized_channel not in self.EXCLUDED_CHANNELS:
                channels.add(normalized_channel)
        if self._full_sessions:
            channels.add("web")
        revision = self._next_revision(config, env)
        # Project discovery can touch persistent metadata. Keep it outside both
        # the AgentServer event loop and the pool lock, then reconcile against
        # one immutable target snapshot.
        desired = await asyncio.to_thread(self._desired_keys, channels)
        async with self._lock:
            if self._closed:
                return _zero_stats()
            if revision.sequence < self._revision.sequence:
                warming_tasks = set(self._tasks.values()) | set(
                    self._session_tasks.values()
                )
                return {
                    "target": len(self._desired),
                    "ready": len(self._slots),
                    "warming": len(warming_tasks) + len(self._pending),
                    "failed": len(self._failed),
                    "stale": 0,
                }
            config_changed = (
                self._revision.config_fingerprint != revision.config_fingerprint
            )
            self._enabled_channels = channels
            self._desired = desired
            self._revision = revision
            if config_changed:
                self._failed.clear()
            else:
                self._failed = {
                    key: error for key, error in self._failed.items() if key in desired
                }
            stale_slots: list[WarmSlot] = []
            for key, slot in list(self._slots.items()):
                fingerprint_changed = (
                    slot.revision.config_fingerprint != revision.config_fingerprint
                )
                if key not in desired or fingerprint_changed:
                    stale_slots.append(slot)
            for slot in stale_slots:
                self._slots.pop(slot.key, None)
            for key, task in list(self._tasks.items()):
                task_revision = self._task_revisions.get(key)
                if (
                    key not in desired
                    or task_revision is None
                    or task_revision.config_fingerprint != revision.config_fingerprint
                ):
                    self._cancel_background_locked(task)
                    self._tasks.pop(key, None)
                    self._task_revisions.pop(key, None)
                    self._task_session_ids.pop(key, None)
            current_pending: dict[WarmKey, WarmRevision] = {}
            for key, task_revision in self._pending.items():
                fingerprint_matches = (
                    task_revision.config_fingerprint == revision.config_fingerprint
                )
                if key in desired and fingerprint_matches:
                    current_pending[key] = task_revision
            self._pending = current_pending
            for key in sorted(desired, key=self._key_priority):
                slot = self._slots.get(key)
                if slot is None and key not in self._tasks and key not in self._pending:
                    self._enqueue_prepare_locked(key, revision)
            self._pump_background_locked()
        for slot in stale_slots:
            asyncio.create_task(self._dispose_slot(slot))
        return await self.stats()

    async def refresh(self, *, config: Any, env: Any = None) -> dict[str, int]:
        return await self.sync(
            sorted(self._enabled_channels),
            config=config,
            env=env,
        )

    def _schedule_prepare_locked(
        self,
        key: WarmKey,
        revision: WarmRevision,
        *,
        session_id: str | None = None,
        keep_as_slot: bool = True,
    ) -> tuple[str, asyncio.Task[None]]:
        sid = session_id or self._new_session_id(key.channel_id)
        task = asyncio.create_task(
            self._prepare(key, sid, revision, keep_as_slot=keep_as_slot),
            name=f"agent-prewarm-{sid}",
        )
        if keep_as_slot:
            self._tasks[key] = task
            self._task_revisions[key] = revision
            self._task_session_ids[key] = sid
        self._session_tasks[sid] = task

        def retire_if_unstarted(done: asyncio.Task[None]) -> None:
            # A Task cancelled before its first dispatch never runs _prepare's finally.
            if done.cancelled() and self._session_tasks.get(sid) is done:
                self._retire_preparation(key, sid, revision, done, keep_as_slot=keep_as_slot, cancelled=True)

        task.add_done_callback(retire_if_unstarted)
        return sid, task

    def _retire_preparation(
        self, key: WarmKey, session_id: str, revision: WarmRevision, task: asyncio.Task | None,
        *, keep_as_slot: bool, cancelled: bool,
    ) -> None:
        if self._tasks.get(key) is task:
            self._tasks.pop(key, None)
            self._task_revisions.pop(key, None)
            self._task_session_ids.pop(key, None)
        if self._session_tasks.get(session_id) is task:
            self._session_tasks.pop(session_id, None)
        self._promoted_sessions.discard(session_id)
        if keep_as_slot:
            if cancelled and key in self._desired:
                if revision.config_fingerprint == self._revision.config_fingerprint:
                    self._enqueue_prepare_locked(key, self._revision, prioritize=True)
            self._schedule_background_pump_locked()

    def _enqueue_prepare_locked(
        self,
        key: WarmKey,
        revision: WarmRevision,
        *,
        prioritize: bool = False,
    ) -> None:
        """Queue a background slot without creating an unbounded task backlog."""
        if key in self._slots or key in self._tasks or key in self._pending:
            return
        if prioritize:
            self._pending = {key: revision, **self._pending}
        else:
            self._pending[key] = revision

    def _pump_background_locked(self) -> None:
        """Start only the bounded next batch while no user chat is active."""
        if self._closed or self._foreground_count > 0:
            return
        while (
            self._pending
            and len(self._tasks) < self._max_concurrency
            and len(self._slots) + len(self._tasks) < self._max_ready_slots
        ):
            key = next(iter(self._pending))
            revision = self._pending.pop(key)
            current = self._revision
            if (
                revision.boot_id != current.boot_id
                or revision.config_fingerprint != current.config_fingerprint
                or key not in self._desired
            ):
                continue
            self._schedule_prepare_locked(key, revision)

    def _schedule_background_pump_locked(self) -> None:
        """Leave an event-loop window between expensive background sessions."""
        task = self._background_pump_task
        if self._closed or not self._pending or self._foreground_count:
            return
        if task is not None and not task.done():
            return

        async def _delayed_pump() -> None:
            try:
                await asyncio.sleep(self._background_cooldown_seconds)
                async with self._lock:
                    self._background_pump_task = None
                    self._pump_background_locked()
            except asyncio.CancelledError:
                return

        self._background_pump_task = asyncio.create_task(
            _delayed_pump(), name="agent-prewarm-background-pump"
        )

    def _cancel_background_locked(self, task: asyncio.Task[None]) -> None:
        if task.done() or task in self._draining_preparations:
            return
        self._draining_preparations.add(task)
        task.add_done_callback(self._finish_draining_preparation)
        task.cancel()

    def _finish_draining_preparation(self, task: asyncio.Task[None]) -> None:
        """Observe cleanup failures even after the foreground waiter has left."""
        self._draining_preparations.discard(task)
        if not task.cancelled():
            error = task.exception()
            if error is not None:
                logger.error("Agent prewarm cleanup failed: task=%s", task.get_name(), exc_info=error)

    async def begin_foreground(self) -> None:
        """Preempt speculative preparation while a real chat is active."""
        if not self._enabled:
            return
        async with self._lock:
            self._foreground_count += 1
            # Waiters re-check the count, so a notify is enough to pause them.
            self._foreground_condition.notify_all()
            for key, task in self._tasks.items():
                if key not in self._slots:
                    self._cancel_background_locked(task)
            draining = tuple(self._draining_preparations)
            promoted = tuple(task for sid, task in self._session_tasks.items()
                             if sid in self._promoted_sessions)
            logger.info(
                "Agent prewarm background paused: foreground=%s pending=%s cancelled=%s",
                self._foreground_count,
                len(self._pending),
                len(draining),
            )
        try:
            if draining:
                # Bound only the foreground wait. Cleanup may overlap the next build
                # and remains tracked until it finishes, without a second cancellation.
                _, pending = await asyncio.wait(draining, timeout=_PREWARM_DRAIN_TIMEOUT_SECONDS)
                if pending:
                    logger.warning("Agent prewarm cleanup still pending, continuing foreground: count=%s", len(pending))
            if promoted:
                # Promoted builds belong to live sessions and must finish before use.
                await asyncio.gather(*(asyncio.shield(task) for task in promoted), return_exceptions=True)
        except asyncio.CancelledError:
            await self.end_foreground()
            raise

    async def end_foreground(self) -> None:
        """Resume lazy background preparation after the final chat completes."""
        if not self._enabled:
            return
        async with self._lock:
            self._foreground_count = max(0, self._foreground_count - 1)
            if self._foreground_count == 0:
                self._foreground_condition.notify_all()
                self._schedule_background_pump_locked()
                logger.info(
                    "Agent prewarm background resumed: pending=%s",
                    len(self._pending),
                )

    async def _wait_for_foreground(self, session_id: str) -> None:
        """Wait for an idle foreground slot unless this session was promoted."""
        async with self._foreground_condition:
            while session_id not in self._promoted_sessions and self._foreground_count > 0:
                await self._foreground_condition.wait()

    async def _prepare(
        self,
        key: WarmKey,
        session_id: str,
        revision: WarmRevision,
        *,
        keep_as_slot: bool,
    ) -> None:
        agent: "JiuWenSwarm | None" = None
        pinned = False
        published = False
        disposed = False
        cancelled = False
        foreground_registered = False
        started_at = time.monotonic()
        try:
            if keep_as_slot:
                self._write_marker(session_id, key)
            else:
                await self.begin_foreground()
                foreground_registered = True
            semaphore = self._semaphore if keep_as_slot else self._foreground_semaphore
            if keep_as_slot:
                await self._wait_for_foreground(session_id)
            async with semaphore:
                async with self._initialization_lock:
                    if keep_as_slot:
                        await self._wait_for_foreground(session_id)
                    agent = await self._manager.get_agent(
                        channel_id=key.channel_id,
                        mode=key.agent_mode,
                        project_dir=key.project_dir or None,
                        sub_mode=key.agent_sub_mode,
                    )
                    if agent is None:
                        raise RuntimeError("agent creation returned None")
                    # Yield between root creation and session-heavy setup. If a
                    # chat arrived meanwhile, cancellation wins before shared
                    # OpenJiuwen resources are mutated again.
                    await asyncio.sleep(0)
                    if keep_as_slot:
                        await self._wait_for_foreground(session_id)
                    prepare_kernel = getattr(agent, "prepare_kernel", None)
                    full_session = self._full_sessions or self._default_web_only
                    if keep_as_slot and not full_session and callable(prepare_kernel):
                        await prepare_kernel(mode=key.agent_mode)
                    else:
                        await agent.prepare_session(
                            session_id=session_id,
                            channel_id=key.channel_id,
                            mode="code.normal" if key.agent_mode == "code" else key.agent_mode,
                            project_dir=key.project_dir or None,
                            speculative_prewarm=keep_as_slot and full_session,
                        )
            logger.info(
                "Agent prepare completed: session_id=%s foreground=%s duration_ms=%.1f",
                session_id,
                not keep_as_slot,
                (time.monotonic() - started_at) * 1000,
            )
            if not keep_as_slot:
                return
            async with self._lock:
                promoted = session_id in self._promoted_sessions
                current = self._revision
                revision_changed = (
                    current.boot_id != revision.boot_id
                    or current.config_fingerprint != revision.config_fingerprint
                )
                stale = not promoted and (
                    self._closed or revision_changed or key not in self._desired
                )
                if promoted:
                    self._manager.pin_agent(agent)
                    pinned = True
                    self._claimed_pins[session_id] = agent
                    pin_task = asyncio.create_task(
                        self._release_claim_pin_after(session_id, 300),
                        name=f"agent-prewarm-claim-pin-timeout-{session_id}",
                    )
                    self._pin_release_tasks.add(pin_task)
                    pin_task.add_done_callback(self._pin_release_tasks.discard)
                elif not stale:
                    self._manager.pin_agent(agent)
                    pinned = True
                    self._slots[key] = WarmSlot(
                        key=key,
                        session_id=session_id,
                        revision=revision,
                        agent=agent,
                        ready_at=time.time(),
                    )
                    published = True
                    self._failed.pop(key, None)
            if stale:
                await self._dispose_runtime(
                    agent, key.channel_id, session_id, pinned=pinned
                )
                pinned = False
                disposed = True
        except asyncio.CancelledError:
            cancelled = True
            if agent is not None:
                await self._dispose_runtime(
                    agent, key.channel_id, session_id, pinned=pinned
                )
                disposed = True
            raise
        except Exception as exc:
            logger.exception(
                "Agent prewarm failed: key=%s session_id=%s", key, session_id
            )
            if agent is not None:
                await self._dispose_runtime(
                    agent, key.channel_id, session_id, pinned=pinned
                )
                disposed = True
            async with self._lock:
                self._failed[key] = str(exc)
        finally:
            promoted = session_id in self._promoted_sessions
            if keep_as_slot and not published:
                if not promoted:
                    if agent is None or disposed:
                        self._discard_unclaimed_workspace(session_id)
            async with self._lock:
                self._retire_preparation(
                    key, session_id, revision, asyncio.current_task(),
                    keep_as_slot=keep_as_slot, cancelled=cancelled,
                )
            if foreground_registered:
                await self.end_foreground()

    def _bypasses_claim(self, key: WarmKey) -> bool:
        if not self._enabled or key.is_swarm:
            return True
        if key.standalone_normal and (
                not key.project_dir or key.channel_id != self._normal_channel):
            return True
        return self._default_web_only and not self._is_default_web_work(key)

    async def claim(self, key: WarmKey) -> WarmClaim:
        if self._bypasses_claim(key):
            return WarmClaim(self._new_session_id(key.channel_id), False, "bypassed")
        async with self._lock:
            if self._closed:
                raise RuntimeError("agent warm pool is closed")
            is_desired = key in self._desired
            slot = self._slots.pop(key, None)
            if slot is not None:
                self._claimed_pins[slot.session_id] = slot.agent
                pin_task = asyncio.create_task(
                    self._release_claim_pin_after(slot.session_id, 300),
                    name=f"agent-prewarm-claim-pin-timeout-{slot.session_id}",
                )
                self._pin_release_tasks.add(pin_task)
                pin_task.add_done_callback(self._pin_release_tasks.discard)
                if key not in self._tasks:
                    self._enqueue_prepare_locked(key, self._revision, prioritize=True)
                    # A create-only client may not start a foreground chat.
                    # Refill during idle time; begin_foreground still preempts it.
                    self._schedule_background_pump_locked()
                return WarmClaim(slot.session_id, True, "ready")
            if key in self._tasks and self._tasks[key] not in self._draining_preparations:
                # The speculative instance already owns its final Session ID.
                # Promote that exact task instead of creating a competing
                # foreground DeepAgent against the shared tool registry.
                task = self._tasks.pop(key)
                self._task_revisions.pop(key, None)
                sid = self._task_session_ids.pop(key)
                self._promoted_sessions.add(sid)
                # A promoted preparation must leave the foreground pause even
                # if it was already waiting when the claim arrived.
                self._foreground_condition.notify_all()
                self._session_tasks[sid] = task
                if is_desired:
                    self._enqueue_prepare_locked(key, self._revision, prioritize=True)
            else:
                if self._default_web_only or self._full_sessions:
                    if is_desired and key in self._pending:
                        # Prefer the just-requested mode on the next idle cycle.
                        revision = self._pending.pop(key)
                        self._pending = {key: revision, **self._pending}
                        self._schedule_background_pump_locked()
                    return WarmClaim(self._new_session_id(key.channel_id), False, "bypassed")
                sid, _ = self._schedule_prepare_locked(
                    key, self._revision, keep_as_slot=False
                )
                if is_desired:
                    self._enqueue_prepare_locked(key, self._revision, prioritize=True)
            return WarmClaim(sid, False, "warming")

    async def wait_for_session(self, session_id: str) -> None:
        async with self._lock:
            task = self._session_tasks.get(str(session_id))
        wait_started = time.monotonic()
        try:
            if task is not None:
                logger.info(
                    "Waiting for foreground session preparation: session_id=%s",
                    session_id,
                )
                await asyncio.shield(task)
                logger.info(
                    "Foreground session preparation ready: session_id=%s wait_ms=%.1f",
                    session_id,
                    (time.monotonic() - wait_started) * 1000,
                )
        finally:
            async with self._lock:
                pinned_agent = self._claimed_pins.pop(str(session_id), None)
            if pinned_agent is not None:
                self._manager.unpin_agent(pinned_agent)

    async def release_claim_pin(self, session_id: str) -> None:
        async with self._lock:
            pinned_agent = self._claimed_pins.pop(str(session_id), None)
        if pinned_agent is not None:
            self._manager.unpin_agent(pinned_agent)

    async def _release_claim_pin_after(
        self, session_id: str, delay_seconds: float
    ) -> None:
        await asyncio.sleep(delay_seconds)
        await self.release_claim_pin(session_id)

    async def _dispose_runtime(
        self,
        agent: "JiuWenSwarm",
        channel_id: str,
        session_id: str,
        *,
        pinned: bool,
    ) -> None:
        try:
            await agent.cleanup_session_runtime(session_id)
        finally:
            if pinned:
                self._manager.unpin_agent(agent)

    async def _dispose_slot(self, slot: WarmSlot) -> None:
        await self._dispose_runtime(slot.agent, slot.key.channel_id, slot.session_id, pinned=True)
        self._discard_unclaimed_workspace(slot.session_id)

    async def stats(self) -> dict[str, int]:
        async with self._lock:
            warming_tasks = set(self._tasks.values()) | set(
                self._session_tasks.values()
            )
            return {
                "target": len(self._desired),
                "ready": len(self._slots),
                "warming": len(warming_tasks) + len(self._pending),
                "failed": len(self._failed),
                "stale": max(0, len(self._slots) - len(self._desired)),
            }

    async def close(self) -> None:
        async with self._lock:
            self._closed = True
            self._foreground_condition.notify_all()
            tasks = list(
                {
                    *self._tasks.values(),
                    *self._session_tasks.values(),
                    *self._draining_preparations,
                    *self._pin_release_tasks,
                    *(
                        [self._background_pump_task]
                        if self._background_pump_task is not None
                        else []
                    ),
                }
            )
            slots = list(self._slots.values())
            claimed_agents = list(self._claimed_pins.values())
            self._tasks.clear()
            self._task_revisions.clear()
            self._task_session_ids.clear()
            self._pending.clear()
            self._desired.clear()
            self._session_tasks.clear()
            self._slots.clear()
            self._claimed_pins.clear()
            self._pin_release_tasks.clear()
            self._background_pump_task = None
        for task in tasks:
            if task not in self._draining_preparations:
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._promoted_sessions.clear()
        for slot in slots:
            await self._dispose_slot(slot)
        for agent in claimed_agents:
            self._manager.unpin_agent(agent)

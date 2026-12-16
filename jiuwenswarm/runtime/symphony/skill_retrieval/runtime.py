"""Host task scheduling for Core-owned taxonomy construction and discovery."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event, RLock
from typing import Any, Callable, TypeVar
from uuid import uuid4

from filelock import FileLock, Timeout
from openjiuwen.symphony import SymphonyConfig, SymphonyRuntime

from jiuwenswarm.runtime.symphony.capabilities import build_catalog_fingerprints


@dataclass
class _BuildJob:
    runtime: SymphonyRuntime
    only_if_stale: bool = False
    force: bool = False
    cancel_requested: bool = False
    building: bool = False
    requesters: list[Event] = field(default_factory=list)
    cancellation: asyncio.Task | None = None
    job_id: str = field(default_factory=lambda: uuid4().hex)
    task: asyncio.Task | None = None
    state: dict[str, Any] = field(default_factory=lambda: {
        "status": "running", "stage": "queued", "build_id": "", "progress": 0.0,
    })
    result: dict[str, Any] | None = None

    def check_requesters(self) -> None:
        """A manual request or one live automatic requester keeps the job alive."""
        if self.only_if_stale and self.requesters and all(item.is_set() for item in self.requesters):
            raise asyncio.CancelledError


_JOBS: dict[Path, _BuildJob] = {}
_JOBS_LOCK = RLock()


_Result = TypeVar("_Result")


def _binding_published(root: Path) -> bool:
    """Only worker threads may wait for an existing first-write lock."""
    marker = root / "runtime.json"
    if marker.is_file():
        return True
    lock = root / ".runtime.lock"
    if not lock.is_file() or lock.is_symlink():
        return False
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        try:
            with FileLock(str(lock), timeout=5):
                return marker.is_file()
        except Timeout as exc:
            raise TimeoutError("Timed out waiting for the initial Skill catalog publication") from exc
    return False


def read_bound_catalog(index_root: Path, read: Callable[[], _Result]) -> _Result:
    """Revalidate once if a reader saw Core's temporary first-write marker."""
    try:
        return read()
    except ValueError as exc:
        if not str(exc).startswith("Unsupported Symphony artifact layout") or not _binding_published(index_root.parent):
            raise
        # Core must verify collection identity after releasing the marker lock.
        return read()


async def drain_task(task: asyncio.Task) -> Any:
    """Collect an owned worker even if its caller is cancelled repeatedly."""
    pending = asyncio.gather(task, return_exceptions=True)
    while not pending.done():
        try:
            await asyncio.shield(pending)
        except asyncio.CancelledError:
            continue
    return pending.result()[0]


class SkillTaxonomyRuntime:
    """Schedule Core builds on the host loop and retain their cancellation owner."""

    _generation = 0
    _invalidated: dict[Path, int] = {}
    _shutdown_generation = 0

    @classmethod
    def preparation_generation(cls) -> int:
        """Capture the host generation before discovery starts in a thread."""
        with _JOBS_LOCK:
            return cls._generation

    def __init__(self, *, config: SymphonyConfig, model: Any = None,
                 disabled_capability_ids=None, source_by_id=None,
                 model_provider: Callable[[], Any] | None = None) -> None:
        self.config = config.model_copy(deep=True)
        self._runtime = SymphonyRuntime(model, self.config)
        self._model = model
        self._model_provider = model_provider
        self._disabled = disabled_capability_ids
        self._sources = source_by_id

    @property
    def index_root(self) -> Path:
        return self._runtime.retrieval.artifact_root

    def join_build(self, build_id: str, *, force: bool) -> dict[str, Any] | None:
        """Upgrade only the observed job, never create a build from stale polling data."""
        with _JOBS_LOCK:
            job = _JOBS.get(self.index_root)
            if job is None or job.job_id != build_id:
                return None
            if job.task is None or job.task.done():
                return None
            return self.start_build(force=force)

    def start_build(
        self, *, force: bool = False, only_if_stale: bool = False, generation: int | None = None,
        requester_closed: Event | None = None,
    ) -> dict[str, Any]:
        """Start only on an existing host loop; no model or loop is created here."""
        loop = asyncio.get_running_loop()
        if not self.config.retrieval.enabled:
            raise RuntimeError("Symphony retrieval is disabled")
        with _JOBS_LOCK:
            invalidated = max(self._shutdown_generation, self._invalidated.get(self.index_root, 0))
            if generation is not None and generation < invalidated:
                return {"success": False, "result": "Skill discovery was invalidated.",
                        "data": {"state": "cancelled"}, "error": {"code": "build_invalidated"}}
            current = _JOBS.get(self.index_root)
            if current is not None and current.cancellation is not None and not current.cancellation.done():
                return self._busy(current, "build_cancelling", "Skill taxonomy cancellation is pending.")
            if current is not None and current.task is not None and not current.task.done():
                if current.cancel_requested or current.task.cancelling():
                    return self._busy(current, "build_cancelling", "Skill taxonomy cancellation is pending.")
                if current.building and force and not current.force:
                    return self._busy(current, "build_in_progress", "Retry force after the active build completes.")
                if not current.building:
                    # Before Core starts, manual wins over automatic and force wins over both.
                    # Later automatic requests can join but never downgrade the job.
                    current.only_if_stale = current.only_if_stale and only_if_stale and not force
                    current.force = current.force or force
                    if requester_closed is not None:
                        current.requesters.append(requester_closed)
                return self._started_result(current, "Skill taxonomy build is already running.")
            job = _BuildJob(
                SymphonyRuntime(self._model, self.config), only_if_stale=only_if_stale and not force, force=force,
            )
            if requester_closed is not None:
                job.requesters.append(requester_closed)
            job.task = loop.create_task(self._build(job, current), name="symphony-skill-taxonomy")
            _JOBS[self.index_root] = job
        return self._started_result(job, "Skill taxonomy build queued.")

    @staticmethod
    def _busy(job: _BuildJob, code: str, message: str) -> dict[str, Any]:
        return {"success": False, "result": message, "error": {"code": code},
                "data": {"state": "running", "build_id": job.job_id}}

    @staticmethod
    def _started_result(job: _BuildJob, message: str) -> dict[str, Any]:
        return {"success": True, "result": message,
                "data": {"state": job.state["status"], "build_id": job.job_id,
                         "core_build_id": str(job.state.get("build_id") or "")}}

    async def _read_status(self, job: _BuildJob, stage: str) -> dict[str, Any]:
        job.state = {**job.state, "stage": stage, "status": "running"}
        reader = asyncio.create_task(asyncio.to_thread(
            read_bound_catalog, self.index_root,
            lambda: job.runtime.retrieval.status(disabled_capability_ids=self._disabled, source_by_id=self._sources),
        ))
        try:
            state = await asyncio.shield(reader)
        except asyncio.CancelledError:
            await drain_task(reader)
            raise
        if job.cancel_requested:
            raise asyncio.CancelledError
        return state

    async def _check_catalog(self, job: _BuildJob) -> dict[str, Any]:
        """Check global eligibility before resolving a model on the owner loop."""
        state = await self._read_status(job, "checking")
        if self._model_provider is None:
            return state
        with _JOBS_LOCK:
            job.check_requesters()
        if not state.get("build_supported") or state.get("status") == "running":
            return state
        try:
            model = self._model_provider()
        except (RuntimeError, ValueError):
            if not self.config.retrieval.index_build.task.allow_fallback_tree:
                raise
            model = None
        if model is not None:
            await job.runtime.aclose()
            job.runtime = SymphonyRuntime(model, self.config)
            # A model-free check cannot verify the identity of the prior model.
            if state.get("fresh"):
                return await self._read_status(job, "checking")
        return state

    async def _build(self, job: _BuildJob, previous: _BuildJob | None) -> dict[str, Any]:
        def progress(state):
            job.state = dict(state)
            if job.state.get("status") == "success":
                job.state["status"] = "running"

        try:
            if previous is not None:
                await previous.runtime.aclose()
            if job.cancel_requested:
                raise asyncio.CancelledError
            if job.only_if_stale or self._model_provider is not None:
                state = await self._check_catalog(job)
                with _JOBS_LOCK:
                    ineligible = self._model_provider is not None and not state.get("build_supported")
                    skip_fresh = job.only_if_stale and state.get("fresh")
                    if ineligible or state.get("status") == "running" or skip_fresh:
                        job.state = state
                        job.result = {"success": True, "data": state}
                        return job.result
                    job.state = {**job.state, "stage": "queued"}
            with _JOBS_LOCK:
                if job.cancel_requested:
                    raise asyncio.CancelledError
                job.check_requesters()
                job.requesters.clear()
                # Core consumes force before its first progress callback.
                job.building = True
            # Only the configured collection is publishable. Session overlays
            # belong exclusively to the Runtime's search binding.
            result = await job.runtime.retrieval.build(
                force=job.force, progress=progress, disabled_capability_ids=self._disabled,
                source_by_id=self._sources,
            )
            if job.cancel_requested:
                raise asyncio.CancelledError
            if result.get("success"):
                job.state = {**job.state, "status": "running", "stage": "capability_fingerprints"}
                await build_catalog_fingerprints(self.config, job.runtime.model, force=job.force)
            job.result = result
            job.state = await self._read_status(job, "finalizing")
            return result
        except asyncio.CancelledError:
            job.state = {**job.state, "status": "cancelled", "stage": "cancelled"}
            raise
        except Exception as exc:
            message = str(exc)
            job.state = {**job.state, "status": "failed", "stage": "failed", "error": message, "message": message}
            job.result = {"success": False, "result": message, "data": job.state,
                          "error": {"code": "build_failed", "message": message}}
            return job.result
        finally:
            with _JOBS_LOCK:
                job.requesters.clear()

    def status(self, *, build_id: str | None = None) -> dict[str, Any]:
        with _JOBS_LOCK:
            job = _JOBS.get(self.index_root)
        job_state = dict(job.state) if job is not None else {}
        core_build_id = str(job_state.get("build_id") or "")
        if job is not None and job.task is not None and not job.task.done():
            if job_state.get("stage") in {"queued", "checking", "finalizing"}:
                # Polling must not rescan a directory already being inspected.
                return {**job_state, "enabled": self.config.retrieval.enabled,
                        "build_id": job.job_id, "core_build_id": core_build_id}
        requested_id = core_build_id if job is not None and build_id == job.job_id else build_id
        try:
            state = read_bound_catalog(self.index_root, lambda: self._runtime.retrieval.status(
                build_id=requested_id or None, disabled_capability_ids=self._disabled, source_by_id=self._sources,
            ))
        except Exception:
            # A failed automatic probe must remain observable even when the
            # underlying inventory is still unreadable.
            if job is None or job_state.get("status") != "failed" or build_id not in (None, job.job_id):
                raise
            state = {}
        if job is not None and job.task is not None:
            if not job.task.done() or job_state.get("status") in {"failed", "cancelled"}:
                state = {**state, **job_state, "enabled": self.config.retrieval.enabled}
            # The host job ID stays stable from the queued response onward.
            # Core publication identity remains available as version/core_build_id.
            state = {**state, "build_id": job.job_id, "core_build_id": core_build_id}
        return state

    async def cancel(self, *, build_id: str | None = None) -> dict[str, Any]:
        return await self.cancel_at(self.index_root, build_id=build_id)

    @classmethod
    async def cancel_at(cls, index_root: str | Path, *, build_id: str | None = None) -> dict[str, Any]:
        root = Path(index_root).expanduser().resolve()
        with _JOBS_LOCK:
            if not build_id:
                cls._generation += 1
                cls._invalidated[root] = cls._generation
            job = _JOBS.get(root)
        if job is None or job.task is None or job.task.done():
            if job is not None:
                await job.runtime.aclose()
            return {"success": True, "result": "No running Skill taxonomy build.",
                    "data": {"state": "idle", "build_id": job.job_id if job is not None else build_id or ""}}
        active_id = str(job.state.get("build_id") or "")
        if build_id and build_id not in {active_id, job.job_id}:
            return {"success": False, "result": "Build id does not match the active taxonomy build.",
                    "data": {"state": "running", "build_id": job.job_id, "core_build_id": active_id},
                    "error": {"code": "build_id_mismatch"}}

        async def cancel_owner():
            stage = job.state.get("stage")
            if stage == "capability_fingerprints" or (stage == "queued" and not job.building):
                job.task.cancel()
            elif stage not in {"checking", "finalizing"} and not job.task.done():
                # The owner was already matched above. The Core ID may change during publication.
                await job.runtime.retrieval.cancel_build()
            await drain_task(job.task)
            job.state = {**job.state, "status": "cancelled", "stage": "cancelled"}
            await job.runtime.aclose()

        async def join_cancellation():
            if job.cancellation is None:
                job.cancellation = asyncio.create_task(cancel_owner())
            try:
                await asyncio.shield(job.cancellation)
            except asyncio.CancelledError:
                await drain_task(job.cancellation)
                raise

        with _JOBS_LOCK:
            job.cancel_requested = True
        loop = asyncio.get_running_loop()
        if job.task.get_loop() is loop:
            await join_cancellation()
        else:
            future = asyncio.run_coroutine_threadsafe(join_cancellation(), job.task.get_loop())
            await asyncio.wrap_future(future)
        return {"success": True, "result": "Skill taxonomy build cancellation completed.",
                "data": {"state": "cancelled", "build_id": job.job_id, "core_build_id": active_id}}

    @classmethod
    async def cancel_all(cls) -> None:
        with _JOBS_LOCK:
            cls._generation += 1
            cls._shutdown_generation = cls._generation
            cls._invalidated.clear()
            roots = tuple(_JOBS)
        for root in roots:
            await cls.cancel_at(root)

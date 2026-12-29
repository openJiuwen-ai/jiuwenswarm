# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Session-owned Skill state. Files are authoritative; grants are never cached."""

from __future__ import annotations

import atexit
import json
import logging
import os
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import asdict
from functools import wraps
from pathlib import Path
from typing import Any, BinaryIO
from weakref import WeakValueDictionary

import portalocker
from agent_gateway.common.protocol_ids import is_valid_session_id
from openjiuwen.core.runner.callback.errors import AbortError
from openjiuwen.harness.security.skill_authorization import (
    GrantDecision,
    GrantStatus,
    SkillGrant,
    SkillGrantStore,
)

from jiuwenswarm.common.paths import get_agent_sessions_dir, get_profile_data_dir

logger = logging.getLogger(__name__)
_SCHEMA = 2
_PRIVATE_DIR = ".skill_authorization"
_LOCK_TIMEOUT = 0.3
_MAX_BYTES = 256 * 1024
_LOCAL_LOCKS_GUARD = threading.Lock()
_LOCAL_IO_LOCKS: WeakValueDictionary = WeakValueDictionary()
_REVOCATION_LOCK = threading.Lock()
_PENDING_REVOCATIONS: dict[Path, object] = {}
_WORKER_LOCK = threading.Lock()
_WORKER_OWNERS: dict[Path, tuple[str, BinaryIO]] = {}
# Request identity only, never authorization data. Supervisor tasks do not
# automatically inherit the HTTP request's tenant path bindings.
_session_file_context: ContextVar[tuple[str, Path] | None] = ContextVar(
    "skill_session_files", default=None
)


def bind_session_file_context(session_id: str, sessions_root: Path) -> None:
    _session_file_context.set((session_id, sessions_root))


def clear_session_file_context() -> None:
    _session_file_context.set(None)


def _session_files_root() -> Path:
    context = _session_file_context.get()
    return context[1] if context else get_agent_sessions_dir()


class _TransactionStore(SkillGrantStore):
    """Use SDK transitions on a disposable snapshot, without a process cache."""

    def __init__(self, sid: str, doc: dict, generation: int) -> None:
        if (
            not isinstance(doc.get("grants", {}), dict)
            or not isinstance(doc.get("executions", {}), dict)
            or not isinstance(doc.get("invalidated", []), list)
        ):
            raise TypeError("Invalid Skill state maps")
        if doc.get("active_skill") is not None and not isinstance(
            doc["active_skill"], dict
        ):
            raise TypeError("Invalid active Skill state")
        self._lock = threading.RLock()
        self._grants = {}
        self._skill_executions = {
            (sid, scope): name for scope, name in doc.get("executions", {}).items()
        }
        self._invalidated_scopes = {
            (sid, scope) for scope in doc.get("invalidated", [])
        }
        self._retired_sessions = set()
        self.generation = generation
        for scope, records in doc.get("grants", {}).items():
            if not isinstance(scope, str) or not isinstance(records, list):
                raise TypeError("Invalid Skill grant scope")
            decoded = {}
            for fields in records:
                if not isinstance(fields, dict):
                    raise TypeError("Invalid Skill grant record")
                try:
                    grant = SkillGrant(
                        **{
                            **fields,
                            "decision": GrantDecision(fields["decision"]),
                            "status": GrantStatus(fields["status"]),
                        }
                    )
                except (TypeError, KeyError) as exc:
                    raise ValueError("Invalid Skill grant record") from exc
                decoded[grant.skill_name] = grant
            self._grants[(sid, scope)] = decoded

    @property
    def authorization_generation(self) -> int:
        return self.generation

    def has_runtime_state(self) -> bool:
        """Startup must install storage before any native grants are created."""
        with self._lock:
            return bool(self._grants or self._skill_executions)

    def snapshot(self, sid: str) -> dict:
        """Expose data, not SDK protected members, to the persistence adapter."""
        return {
            "grants": {
                scope: [asdict(grant) for grant in grants.values()]
                for (stored_sid, scope), grants in self._grants.items()
                if stored_sid == sid
            },
            "executions": {
                scope: name
                for (stored_sid, scope), name in self._skill_executions.items()
                if stored_sid == sid
            },
            "invalidated": sorted(
                scope
                for stored_sid, scope in self._invalidated_scopes
                if stored_sid == sid
            ),
        }

    def revive_scope(self, session_id: str, agent_scope_id: str) -> None:
        """Drop a cancelled scope's invalidation marker without reviving grants."""
        key = (str(session_id or "").strip(), str(agent_scope_id or "").strip())
        with self._lock:
            self._invalidated_scopes.discard(key)


def _open_at(directory: int | Path, name: str, flags: int, mode: int = 0o600) -> int:
    if isinstance(directory, int):
        return os.open(name, flags, mode, dir_fd=directory)
    target = directory / name
    if target.is_symlink():
        raise ValueError("Skill state may not be a symlink")
    return os.open(target, flags, mode)


@contextmanager
def _locked_directory(directory: Path, *, create: bool = False) -> Iterator[int | Path]:
    # Keep only locks for in-flight operations, never grants or session state.
    # Independent sessions must not queue behind each other's filesystem I/O.
    key = os.path.abspath(directory)
    with _LOCAL_LOCKS_GUARD:
        local_lock = _LOCAL_IO_LOCKS.get(key)
        if local_lock is None:
            local_lock = threading.RLock()
            _LOCAL_IO_LOCKS[key] = local_lock
    if not local_lock.acquire(timeout=_LOCK_TIMEOUT):
        raise TimeoutError("Skill state local I/O lock timed out")
    try:
        with _locked_directory_fd(directory, create=create) as fd:
            yield fd
    finally:
        local_lock.release()


@contextmanager
def _open_directory(directory: Path) -> Iterator[int | Path]:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    if (
        directory.is_symlink()
        or getattr(directory.lstat(), "st_file_attributes", 0) & 0x400
    ):
        raise ValueError("Skill state directory may not be a link")
    directory_fd = (
        directory if os.name == "nt" else os.open(directory, flags, mode=0o600)
    )
    try:
        yield directory_fd
    finally:
        if isinstance(directory_fd, int):
            os.close(directory_fd)


def _owner_file(token: str) -> str:
    if not isinstance(token, str) or len(token) != 32 or any(ch not in "0123456789abcdef" for ch in token):
        raise ValueError("Invalid Skill authorization worker owner")
    return f"owner-{token}.lock"


def _claim_worker(directory: Path) -> str:
    """Hold one liveness lock per shared profile for the lifetime of this worker."""
    with _WORKER_LOCK:
        owner = _WORKER_OWNERS.get(directory)
        if owner is not None:
            if _worker_is_live(directory, owner[0]):
                return owner[0]
            owner[1].close()
            del _WORKER_OWNERS[directory]
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        token = secrets.token_hex(16)
        name = _owner_file(token)
        with _open_directory(directory) as fd:
            lock_fd = _open_at(fd, name, os.O_CREAT | os.O_EXCL | os.O_RDWR)
            lock = os.fdopen(lock_fd, "r+b")
            try:
                portalocker.lock(lock, portalocker.LOCK_EX | portalocker.LOCK_NB)
            except (OSError, portalocker.exceptions.LockException):
                lock.close()
                with suppress(OSError):
                    (directory / name).unlink()
                raise
        _WORKER_OWNERS[directory] = (token, lock)
        return token


def _worker_is_live(directory: Path, token: str) -> bool:
    name = _owner_file(token)
    try:
        with _open_directory(directory) as fd:
            lock_fd = _open_at(fd, name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(lock_fd, "rb") as probe:
                try:
                    # Other probes can share this lock. Only a worker holding
                    # the exclusive lock can make its authorization valid.
                    portalocker.lock(probe, portalocker.LOCK_SH | portalocker.LOCK_NB)
                except portalocker.exceptions.AlreadyLocked:
                    return True
                portalocker.unlock(probe)
                return False
    except FileNotFoundError:
        return False


def _close_worker_locks(*, remove_files: bool) -> None:
    for directory, (token, lock) in list(_WORKER_OWNERS.items()):
        lock.close()
        if remove_files:
            with suppress(OSError):
                (directory / _owner_file(token)).unlink()
    _WORKER_OWNERS.clear()


def _reset_worker_locks_after_fork() -> None:
    global _WORKER_LOCK
    # Close the inherited descriptors without unlocking the parent's flock.
    _WORKER_LOCK = threading.Lock()
    _close_worker_locks(remove_files=False)


atexit.register(_close_worker_locks, remove_files=True)
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_worker_locks_after_fork)


@contextmanager
def _locked_directory_fd(
    directory: Path, *, create: bool = False
) -> Iterator[int | Path]:
    """Bounded cross-process lock, anchored to the directory opened before deletion."""
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    # Windows cannot open a directory fd. Its open lock file prevents the
    # directory from being removed while the transaction holds the handle.
    with _open_directory(directory) as directory_fd:
        locked = False
        lock_fd = _open_at(
            directory_fd,
            "state.lock",
            os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
        )
        with os.fdopen(lock_fd, "a+b") as lock_file:
            deadline = time.monotonic() + _LOCK_TIMEOUT
            try:
                while not locked:
                    try:
                        portalocker.lock(
                            lock_file, portalocker.LOCK_EX | portalocker.LOCK_NB
                        )
                        locked = True
                    except portalocker.exceptions.LockException:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(
                                "Skill state file lock timed out"
                            ) from None
                        time.sleep(0.01)
                yield directory_fd
            finally:
                if locked:
                    portalocker.unlock(lock_file)


def _read_json(directory_fd: int | Path, name: str) -> tuple[dict, str]:
    try:
        fd = _open_at(directory_fd, name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return {}, ""
    with os.fdopen(fd, "r", encoding="utf-8") as source:
        raw = source.read(_MAX_BYTES + 1)
    if len(raw.encode("utf-8")) > _MAX_BYTES:
        raise ValueError("Skill state exceeds size limit")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise TypeError("Skill state must be an object")
    return data, raw


def _atomic_json(directory_fd: int | Path, name: str, data: dict) -> None:
    """Replace within the original directory fd; never recreate a deleted session."""
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if len(raw.encode("utf-8")) > _MAX_BYTES:
        raise ValueError("Skill state exceeds size limit")
    temporary = f".{name}.{secrets.token_hex(8)}.tmp"
    fd = _open_at(directory_fd, temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            target.write(raw)
            target.flush()
            os.fsync(target.fileno())
        if isinstance(directory_fd, int):
            # POSIX rename atomically replaces the destination and advertises
            # dir_fd support, so independent directories need no global lock.
            os.rename(
                temporary, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd
            )
            os.fsync(directory_fd)
        else:
            os.replace(directory_fd / temporary, directory_fd / name)
    finally:
        try:
            if isinstance(directory_fd, int):
                os.unlink(temporary, dir_fd=directory_fd)
            else:
                os.unlink(directory_fd / temporary)
        except FileNotFoundError:
            pass


def _file_operation(method: Callable) -> Callable:
    read_only = method.__name__ in {"get_grant", "list_grants"}
    claim_owner = method.__name__ in {"create_pending_grant", "enter_skill_execution"}

    @wraps(method)
    def call(self, session_id, *args, **kwargs):
        return self.operate(
            session_id,
            lambda store, doc: method(store, session_id, *args, **kwargs),
            write=not read_only,
            claim_owner=claim_owner,
        )

    return call


class FileSkillGrantStore(SkillGrantStore):
    """Authoritative session files; no grant or active-skill dictionaries on this object."""

    def __init__(
        self,
        *,
        sessions_root: Callable[[], Path] | None = None,
        data_root: Callable[[], Path] | None = None,
    ) -> None:
        self.sessions_root = sessions_root or _session_files_root
        self.data_root = data_root or get_profile_data_dir

    def session_directory(self, session_id: str) -> Path:
        """Resolve a real session without allowing traversal or symlink substitution."""
        if session_id == "default" or not is_valid_session_id(session_id):
            raise ValueError("A real session_id is required for Skill state")
        root = self.sessions_root().resolve()
        path = root / session_id
        if path.is_symlink() or path.resolve().parent != root:
            raise ValueError("Invalid Skill state session directory")
        return path

    def epoch_directory(self) -> Path:
        """Instance-wide invalidation metadata; separate from user task files."""
        return self.data_root() / _PRIVATE_DIR

    def read_epoch(self) -> int:
        directory = self.epoch_directory()
        if not directory.exists():
            return 0
        # Writers serialize increments and atomically replace generation.json.
        # Fresh opens see an old or new complete value; readers need no global
        # file lock. operate still checks the epoch again before returning.
        with _open_directory(directory) as fd:
            data, _raw = _read_json(fd, "generation.json")
            return int(data.get("generation", 0))

    @property
    def authorization_generation(self) -> int:
        try:
            context = _session_file_context.get()
            sid = context[0] if context else None
            if not sid or sid == "default":
                raise ValueError("Skill approval requires a real session identity")
            return self.get_authorization_generation(sid)
        except (
            OSError, ValueError, TypeError, RuntimeError,
            portalocker.exceptions.LockException,
        ) as exc:
            # A normal exception is swallowed by the SDK callback dispatcher;
            # a constant fallback can compare equal across two failed reads.
            raise AbortError(
                "Skill authorization version unavailable; retry the request"
            ) from exc

    def get_authorization_generation(self, session_id: str) -> int:
        """Bind an approval to the session, the shared epoch and a live worker."""
        return self.operate(
            session_id, lambda store, doc: store.authorization_generation, claim_owner=True,
        )

    @property
    def retired_session_memory_bytes(self) -> int:
        return 0

    def _revocation_key(self, session_id: str) -> Path:
        return Path(os.path.abspath(self.sessions_root() / session_id / _PRIVATE_DIR))

    def stage_revocation(self, session_id: str) -> None:
        """Block local authorization until the revocation is visible in shared storage."""
        with _REVOCATION_LOCK:
            _PENDING_REVOCATIONS[self._revocation_key(session_id)] = object()

    @staticmethod
    def _publish_revocation(fd: int | Path, key: Path) -> None:
        with _REVOCATION_LOCK:
            pending = _PENDING_REVOCATIONS.get(key)
        if pending is None:
            return
        # Every write has a new token even after an ambiguous I/O error.
        # A retry can never restore the generation of an earlier approval.
        _atomic_json(fd, "revocation.json", {"token": secrets.token_hex(16)})
        with _REVOCATION_LOCK:
            if _PENDING_REVOCATIONS.get(key) is pending:
                del _PENDING_REVOCATIONS[key]

    def publish_revocation(self, session_id: str) -> None:
        """Publish without waiting for the grant-state transaction lock."""
        key = self._revocation_key(session_id)
        with _REVOCATION_LOCK:
            pending = _PENDING_REVOCATIONS.get(key)
        directory = self.session_directory(session_id) / _PRIVATE_DIR
        try:
            with _open_directory(directory) as fd:
                self._publish_revocation(fd, key)
        except FileNotFoundError:
            # A session without an authorization directory has no issued approval.
            # A concurrent operation that already opened the directory is fenced
            # by the pending marker until it can publish the revocation itself.
            if directory.exists():
                raise
            with _REVOCATION_LOCK:
                if pending is not None and _PENDING_REVOCATIONS.get(key) is pending:
                    del _PENDING_REVOCATIONS[key]

    def _read_revocation(self, fd: int | Path, key: Path) -> str | None:
        self._publish_revocation(fd, key)
        marker, _ = _read_json(fd, "revocation.json")
        token = marker.get("token")
        if marker and not isinstance(token, str):
            raise ValueError("Invalid Skill authorization revocation marker")
        return token

    def remember_team_challenge(
        self, session_id: str, scope: str, call_id: str, generation: int, token: str,
    ) -> None:
        """Pair the SDK checkpoint with an unanswered challenge, never a decision."""
        def save(store, doc):
            if generation != store.authorization_generation:
                raise RuntimeError("Skill authorization changed before approval")
            doc.setdefault("team_pending", {}).setdefault(scope, {})[call_id] = {"token": token}

        self.operate(session_id, save, claim_owner=True)

    def publish_team_card(self, session_id: str, scope: str, call_id: str, card: dict) -> None:
        """A delayed broadcast must never recreate a consumed challenge."""
        def publish(store, doc):
            pending = doc.get("team_pending", {}).get(scope, {}).get(call_id)
            if pending:
                pending.setdefault("card", card)

        self.operate(session_id, publish)

    def pending_team_cards(self, session_id: str) -> list[dict]:
        """Expose only the display payload, never the checkpoint token or an answer."""
        def read(store, doc):
            cards = []
            for calls in doc.get("team_pending", {}).values():
                for item in calls.values():
                    if item.get("card"):
                        cards.append(item["card"])
            return cards

        return self.operate(session_id, read, write=False)

    def has_team_challenge(self, session_id: str, call_id: str) -> bool:
        """Allow a cold team start only for a pending skill request in this session."""
        def lookup(store, doc):
            return any(call_id in calls for calls in doc.get("team_pending", {}).values())

        return self.operate(session_id, lookup, write=False)

    def consume_team_challenge(self, session_id: str, scope: str, call_id: str, token: str) -> int | None:
        """Consume once under the session lock, even if two workers resume together."""
        def consume(store, doc):
            pending = doc.get("team_pending", {})
            calls = pending.get(scope, {})
            if not token or calls.get(call_id, {}).get("token") != token:
                return None
            del calls[call_id]
            if not calls:
                del pending[scope]
            return store.authorization_generation

        return self.operate(session_id, consume, claim_owner=True)

    def disconnect_pending_team(self, session_id: str) -> bool:
        """A draining worker must drop grants without answering outstanding team questions."""
        if not (self.session_directory(session_id) / _PRIVATE_DIR / "state.json").is_file():
            return False

        def retire(store, doc):
            if not doc.get("team_pending"):
                return False
            store.clear_all()
            doc.pop("active_skill", None)
            doc["nonce"] = secrets.randbits(63)
            return True

        return self.operate(session_id, retire)

    def take_over_pending(self, session_id: str) -> tuple[int, ...]:
        """Rotate dead-owner grants and report a transition only for an unchanged policy."""
        transition = []
        self.operate(session_id, lambda store, doc: None, claim_owner=True, handoff=transition)
        return tuple(transition)

    def operate(
        self, session_id: str, action: Callable, *, write: bool = True, claim_owner: bool = False,
        handoff: list[int] | None = None,
    ) -> Any:
        """Read under lock, execute SDK transitions, persist only changed state."""
        sid = str(session_id or "").strip()
        session = self.session_directory(sid)
        directory = session / _PRIVATE_DIR
        epoch = self.read_epoch()
        if not session.is_dir():
            if write:
                raise RuntimeError(
                    f"Skill authorization session has been deleted or is not initialized: {session}"
                )
            return action(_TransactionStore(sid, {}, epoch << 64), {})
        if not directory.exists() and not write:
            return action(_TransactionStore(sid, {}, epoch << 64), {})
        with _locked_directory(directory, create=True) as fd:
            key = self._revocation_key(sid)
            revocation = self._read_revocation(fd, key)
            doc, raw = _read_json(fd, "state.json")
            if doc and (doc.get("schema") not in {1, _SCHEMA} or doc.get("session_id") != sid):
                raise ValueError("Invalid Skill authorization state schema or session")
            if doc.get("deleted"):
                raise RuntimeError("Skill authorization session has been deleted")
            if not doc or doc.get("epoch") != epoch:
                doc = {
                    "schema": _SCHEMA,
                    "session_id": sid,
                    "epoch": epoch,
                    "nonce": secrets.randbits(63),
                }
            owner = doc.get("worker_owner")
            owner_directory = self.data_root().resolve() / _PRIVATE_DIR
            owner_expired = owner is not None and not _worker_is_live(owner_directory, owner)
            revoked = doc.get("revocation") != revocation or doc["schema"] != _SCHEMA or owner_expired
            if revoked:
                previous = (epoch << 64) | int(doc["nonce"])
                unchanged = doc.get("revocation") == revocation and doc["schema"] == _SCHEMA
                # Only a worker handoff may retain unanswered team challenges.
                # Never carry grants or answers into the replacement process.
                if not unchanged:
                    doc.pop("team_pending", None)
                doc["schema"] = _SCHEMA
                doc["revocation"] = revocation
                doc["nonce"] = secrets.randbits(63)
                if handoff is not None and owner_expired and unchanged:
                    handoff.extend((previous, (epoch << 64) | int(doc["nonce"])))
                doc.pop("worker_owner", None)
                if write and owner_expired:
                    with suppress(OSError):
                        (owner_directory / _owner_file(owner)).unlink()
                owner = None
            if claim_owner and owner is None:
                owner = _claim_worker(owner_directory)
                doc["worker_owner"] = owner
            generation = (epoch << 64) | int(doc["nonce"])
            store = _TransactionStore(sid, doc, generation)
            if revoked:
                child_scopes = set(doc.get("grants", {})) | set(doc.get("executions", {}))
                for scope in child_scopes - {"main"}:
                    store.clear_scope(sid, scope)
                store.revoke_grants(sid, "main", reason="session_interrupted")
                store.exit_skill_execution(sid, "main")
                doc.pop("active_skill", None)
            result = action(store, doc)
            state = store.snapshot(sid)
            doc.update(state)
            if "main" in state["invalidated"]:
                doc.pop("active_skill", None)
            if self.read_epoch() != epoch or self._read_revocation(fd, key) != revocation:
                raise RuntimeError("Skill authorization changed during the operation")
            if owner is not None and not _worker_is_live(owner_directory, owner):
                raise RuntimeError("Skill authorization worker exited during the operation")
            if (
                write
                and json.dumps(doc, ensure_ascii=False, separators=(",", ":")) != raw
            ):
                _atomic_json(fd, "state.json", doc)
                if self._read_revocation(fd, key) != revocation:
                    raise RuntimeError("Skill authorization changed while writing state")
                if owner is not None and not _worker_is_live(owner_directory, owner):
                    raise RuntimeError("Skill authorization worker exited while writing state")
            return result

    create_pending_grant = _file_operation(SkillGrantStore.create_pending_grant)
    activate_pending = _file_operation(SkillGrantStore.activate_pending)
    get_grant = _file_operation(SkillGrantStore.get_grant)
    list_grants = _file_operation(SkillGrantStore.list_grants)
    drop_pending = _file_operation(SkillGrantStore.drop_pending)
    enter_skill_execution = _file_operation(SkillGrantStore.enter_skill_execution)
    exit_skill_execution = _file_operation(SkillGrantStore.exit_skill_execution)

    def get_active(self, session_id: str, agent_scope_id: str):
        try:
            return self.operate(
                session_id,
                lambda store, doc: store.get_active(session_id, agent_scope_id),
                write=False,
            )
        except (
            OSError,
            ValueError,
            TypeError,
            RuntimeError,
            portalocker.exceptions.LockException,
        ):
            logger.warning(
                "[skill_authorization] session file unavailable; no overlay",
                exc_info=True,
            )
            return None

    def get_active_skill_execution(self, session_id: str, agent_scope_id: str):
        try:
            return self.operate(
                session_id,
                lambda store, doc: store.get_active_skill_execution(
                    session_id, agent_scope_id
                ),
                write=False,
            )
        except (
            OSError,
            ValueError,
            TypeError,
            RuntimeError,
            portalocker.exceptions.LockException,
        ):
            logger.warning(
                "[skill_authorization] session file unavailable; no execution window",
                exc_info=True,
            )
            return None

    def invalidate_scope(
        self, session_id: str, agent_scope_id: str, *, reason: str
    ) -> None:
        def invalidate(store, doc):
            store.invalidate_scope(session_id, agent_scope_id, reason=reason)
            # Revoke outstanding tokens in the same transaction as the scope.
            doc.get("team_pending", {}).pop(agent_scope_id, None)

        self.operate(session_id, invalidate)

    def revoke_grants(
        self,
        session_id: str,
        agent_scope_id: str,
        *,
        skill_name=None,
        reason="skill_complete",
    ) -> None:
        self.operate(
            session_id,
            lambda store, doc: store.revoke_grants(
                session_id, agent_scope_id, skill_name=skill_name, reason=reason
            ),
        )

    def finish_active(self, session_id: str, agent_scope_id: str, expected: SkillGrant) -> None:
        """A late model response must never close a newer activation of the same skill."""
        def finish(store, doc):
            if store.get_active(session_id, agent_scope_id) != expected:
                raise RuntimeError("Skill grant changed during model call")
            store.revoke_grants(
                session_id, agent_scope_id, skill_name=expected.skill_name, reason="skill_step_boundary",
            )
            store.exit_skill_execution(session_id, agent_scope_id)

        self.operate(session_id, finish)

    def clear_scope(self, session_id: str, agent_scope_id: str) -> None:
        def clear(store, doc):
            store.clear_scope(session_id, agent_scope_id)
            doc.get("team_pending", {}).pop(agent_scope_id, None)
            if agent_scope_id == "main":
                doc.pop("active_skill", None)

        self.operate(session_id, clear)

    def clear_session(self, session_id: str) -> None:
        if not self.session_directory(session_id).is_dir():
            return

        def retire(store, doc):
            store.clear_all()
            doc.pop("active_skill", None)
            doc["deleted"] = True

        self.operate(session_id, retire)

    def sync_feature_state(self, session_id: str, *, enabled: bool) -> None:
        """A cold Pod observing disabled policy must retire persisted grants too."""

        def sync(store, doc):
            if doc.get("feature_enabled") is enabled:
                return
            if not enabled:
                store.clear_all()
                doc.pop("team_pending", None)
                doc.pop("active_skill", None)
                doc["nonce"] = secrets.randbits(63)
            doc["feature_enabled"] = enabled

        self.operate(session_id, sync)

    def clear_all(self) -> None:
        self.data_root().mkdir(parents=True, exist_ok=True)
        with _locked_directory(self.epoch_directory(), create=True) as fd:
            data, _raw = _read_json(fd, "generation.json")
            _atomic_json(
                fd,
                "generation.json",
                {"generation": int(data.get("generation", 0)) + 1},
            )

    def get_active_skill_state(self, session_id: str) -> dict | None:
        try:
            return self.operate(
                session_id, lambda store, doc: doc.get("active_skill"), write=False
            )
        except (
            OSError,
            ValueError,
            TypeError,
            RuntimeError,
            portalocker.exceptions.LockException,
        ):
            logger.warning(
                "[skill_authorization] session file unavailable; no active skill",
                exc_info=True,
            )
            return None

    def is_scope_invalidated(self, session_id: str, agent_scope_id: str) -> bool:
        """Read-only breaker probe for the fresh-activation pre-check.

        Never writes and never raises on missing sessions: an unreadable
        state simply reports no breaker, so the caller skips the revive
        marker and the ordinary pop guard stays in charge (fail-safe).
        """
        sid = str(session_id or "").strip()
        if not sid:
            return False
        try:
            if not self.session_directory(sid).is_dir():
                return False
            return bool(
                self.operate(
                    sid,
                    lambda store, doc: (
                        str(agent_scope_id or "").strip()
                        in doc.get("invalidated", [])
                    ),
                    write=False,
                )
            )
        except (
            OSError,
            ValueError,
            TypeError,
            RuntimeError,
            portalocker.exceptions.LockException,
        ):
            return False

    def update_active_skill_state(
        self,
        session_id: str,
        update: Callable[[dict], dict | None],
        *,
        revive_main: bool = False,
        new_task: bool = False,
    ) -> dict | None:
        """Persist activation and remove stale invalidation in one transaction."""

        def action(store, doc):
            # A grant may already be active when the worker is interrupted
            # before saving active_skill. Inspect both under the same lock.
            if new_task:
                active = store.get_active(session_id, "main")
                if active is not None:
                    store.revoke_grants(
                        session_id, "main", skill_name=active.skill_name, reason="new_task",
                    )
                    store.exit_skill_execution(session_id, "main")
                    doc.pop("active_skill", None)
            previous = dict(doc.get("active_skill") or {})
            updated = update(previous.copy())
            previous_name = previous.get("active_skill")
            next_name = updated.get("active_skill") if updated else None
            if previous_name and previous_name != next_name:
                store.revoke_grants(
                    session_id, "main", skill_name=previous_name,
                    reason="skill_lifecycle_deactivated",
                )
            if updated is None:
                doc.pop("active_skill", None)
            else:
                doc["active_skill"] = updated
                if revive_main and updated.get("active_skill"):
                    store.revive_scope(session_id, "main")
            return updated

        return self.operate(session_id, action)


def configure_shared_skill_authorization(_config: dict) -> FileSkillGrantStore:
    """Install session-file state before accepting requests; never fall back to memory."""
    from openjiuwen.harness.security.skill_authorization import (
        get_skill_grant_store,
        set_skill_grant_store,
    )

    current = get_skill_grant_store()
    if isinstance(current, FileSkillGrantStore):
        return current
    if not hasattr(SkillGrantStore, "authorization_generation"):
        raise RuntimeError(
            "Session Skill state requires SDK shared authorization_generation support"
        )
    if _TransactionStore.has_runtime_state(current):
        raise RuntimeError("Install session Skill state before serving requests")
    store = FileSkillGrantStore()
    set_skill_grant_store(store)
    logger.info(
        "[skill_authorization] session file state enabled; no process-local authorization cache"
    )
    return store

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Cross-session scoping for the team shared memory directory.

Runtime team names are session-scoped on purpose: the task board, team DB,
worktrees and member workspaces of two conversation threads must stay
isolated.  Team *memory*, however, is a logical-team artifact: every thread of
the same team (same user/tenant) should read and write the same
``TEAM_MEMORY.md``.

``openjiuwen`` derives the default team-memory directory from
``ctx.team_spec.team_name`` (the session-scoped runtime name) but honours an
explicit ``spec.memory.team_memory_dir`` override.  This module computes that
override from the *logical* team name plus a user/tenant namespace, and
serializes extraction across sessions so concurrent read-modify-write rounds
cannot lose updates.

It deliberately does **not** touch ``spec.team_name``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import weakref
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterator, TypeVar

from jiuwenswarm.common.request_identity import web_routing_identity

logger = logging.getLogger(__name__)

TEAM_MEMORY_FILENAME = "TEAM_MEMORY.md"
SHARED_MEMORY_ROOT_DIRNAME = "_shared_team_memory"
LOCKS_DIRNAME = ".locks"
TENANT_UNKNOWN = "tenant_unknown"
LOGICAL_TEAM_PREFIX_MAX = 32
USER_PREFIX_MAX = 16
GENERATION_PREFIX = "gen-"
STATE_DIRNAME = ".state"
LIFECYCLE_LOAD_TIMEOUT_SECONDS = 2
EXTRACTION_LOCK_TIMEOUT_SECONDS = 300
MEMORY_DELETE_DELETED = "deleted"
MEMORY_DELETE_ABSENT = "absent"
MEMORY_DELETE_FAILED = "failed"

_T = TypeVar("_T")
_Extraction = Callable[..., Awaitable[None]]

# One asyncio.Lock per (event loop, resolved dir).  Keying by loop keeps the
# module usable from tests that create a fresh loop per function.
_LOOP_LOCKS: "weakref.WeakKeyDictionary[Any, dict[str, asyncio.Lock]]" = (
    weakref.WeakKeyDictionary()
)
_LOOP_LOCKS_GUARD = threading.Lock()
_PATCH_GUARD = threading.Lock()
# Keep the installed wrapper and the original together for test teardown.
_EXTRACTION_PATCH: tuple[_Extraction, _Extraction] | None = None


def _full_digest(value: str) -> str:
    """Return the full 256-bit SHA-256 digest as a short URL-safe string.

    A truncated digest is a collision surface: two ids with the same readable
    prefix and a colliding short digest would share a path.  Base64url keeps
    the *full* digest down to 43 characters (no path separators).
    """
    digest = hashlib.sha256(value.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _safe_segment(value: Any, *, fallback: str = "_") -> str:
    """Return a single filesystem-safe path segment.

    Prefer ``openjiuwen``'s canonical sanitizer so host and core agree on the
    allowed character set; fall back to the same rule if the import fails.
    """
    raw = str(value or "").strip()
    try:
        from openjiuwen.agent_teams.paths import safe_path_segment

        return safe_path_segment(raw, fallback=fallback)
    except Exception:  # noqa: BLE001 - path safety must not depend on import order
        normalized = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw)
        normalized = normalized.strip("._-")
        return normalized[:96] or fallback


def _tenant_token(sessions_root: str | Path | None) -> str:
    """Hash the tenant root so equal user ids in different tenants stay apart."""
    tenant_root: Path | None = None
    if sessions_root is not None:
        try:
            candidate = Path(sessions_root).resolve()
        except OSError:
            candidate = Path(sessions_root)
        # Sessions live at ``<tenant_root>/agent/sessions``.
        tenant_root = candidate.parent.parent
    else:
        try:
            from jiuwenswarm.server.runtime.tenant_context import (
                get_bound_tenant_root,
            )

            tenant_root = get_bound_tenant_root()
        except Exception:  # noqa: BLE001
            tenant_root = None
    if tenant_root is None:
        return TENANT_UNKNOWN
    return hashlib.sha256(str(tenant_root).encode("utf-8")).hexdigest()[:12]


def _user_token(user_id: str) -> str:
    """Sanitize a user id into a collision-proof path segment.

    Always append a digest of the *raw* id.  Appending it only when
    sanitization changed would let two ids collide: ``a/b`` becomes
    ``a_b_<digest>``, and another raw id literally named ``a_b_<digest>``
    sanitizes to itself and would share the same read/write/delete path.
    """
    raw = str(user_id or "").strip()
    if not raw:
        return ""
    prefix = _safe_segment(raw, fallback="user")[:USER_PREFIX_MAX].strip("._-")
    return f"{prefix or 'user'}_{_full_digest(raw)}"


def _bound_legacy_memory_dir(runtime_team_name: str) -> Path | None:
    if not runtime_team_name:
        return None
    try:
        from openjiuwen.agent_teams.paths import team_memory_dir

        return team_memory_dir(runtime_team_name)
    except Exception:  # noqa: BLE001
        return None


def _logical_team_segment(logical_team_name: str) -> str:
    """Encode a logical team name into one collision-free path segment.

    Core's ``_safe_segment`` is lossy: ``team a`` and ``team_a`` both become
    ``team_a``, and non-ASCII names all collapse to ``team``.  Two different
    teams must never share a memory directory, so keep a readable prefix and
    append a digest of the *raw* name.
    """
    raw = str(logical_team_name or "").strip()
    if not raw:
        return ""
    prefix = _safe_segment(raw, fallback="team")[:LOGICAL_TEAM_PREFIX_MAX].strip("._-")
    return f"{prefix or 'team'}_{_full_digest(raw)}"


def _logical_team_memory_root(logical_team_name: str) -> Path | None:
    """Return the shared-memory root for one logical team.

    Kept outside ``team_home(<logical team>)`` on purpose: ``team.delete``
    recursively removes the team home, which would otherwise wipe every
    account/tenant's memory for that team when one caller deletes it.
    """
    segment = _logical_team_segment(logical_team_name)
    if not segment:
        return None
    try:
        from openjiuwen.agent_teams.paths import get_agent_teams_home

        return get_agent_teams_home() / SHARED_MEMORY_ROOT_DIRNAME / segment
    except Exception:  # noqa: BLE001
        return None


def resolve_team_memory_owner(
    *,
    request_metadata: Any = None,
    session_metadata: Any = None,
    sessions_root: str | Path | None = None,
) -> tuple[str, str] | None:
    """Return ``(tenant_token, user_token)`` for the shared memory namespace.

    Priority: request metadata user id (authoritative wire identity) then the
    session metadata copy.  A user token is mandatory: the OfficeClaw data
    directory is install-wide, so tenant-only sharing would leak one account's
    team memory to the next account using the same install.  Without a user id
    we return ``None`` and keep the previous session-scoped behavior.
    """
    resolved_user_id = web_routing_identity(request_metadata).get("user_id", "")
    if not resolved_user_id and isinstance(session_metadata, dict):
        resolved_user_id = str(session_metadata.get("user_id") or "").strip()
    user_token = _user_token(resolved_user_id)
    if not user_token:
        return None
    return _tenant_token(sessions_root), user_token


class TeamMemoryLifecycleError(RuntimeError):
    """Shared memory cannot safely complete a lifecycle operation."""

    reason = "TEAM_MEMORY_DELETE_FAILED"


class _TeamMemoryIdentityRequired(TeamMemoryLifecycleError):
    reason = "TEAM_MEMORY_IDENTITY_REQUIRED"


@contextmanager
def shared_team_memory_lifecycle(
    logical_team_name: str,
    owner: tuple[str, str] | None,
    *,
    deleting: bool = False,
    sessions_root: str | Path | None = None,
) -> Iterator[None]:
    """Serialize owner deletion and fence deletion without a known owner."""
    if owner is None and not deleting:
        yield
        return
    team_root = _logical_team_memory_root(logical_team_name)
    if team_root is None:
        raise TeamMemoryLifecycleError("Could not resolve the shared team memory directory.")
    tenant_token = owner[0] if owner is not None else _tenant_token(sessions_root)
    tenant_dir = team_root / tenant_token
    tenant_lock = team_root / LOCKS_DIRNAME / f"{tenant_token}.tenant-lifecycle.lock"
    if owner is None:
        with _memory_lifecycle_lock(tenant_lock, deleting=True, exclusive=True):
            if _tenant_memory_is_registered(team_root, tenant_token):
                raise _TeamMemoryIdentityRequired(
                    "Team memory exists for this tenant. Retry with the owner's identity."
                )
            yield
        return

    # Register the tenant before returning a spec that can later write memory.
    # An ownerless delete holds this same gate until team and session cleanup
    # finish. The directory remains after owner-specific deletion.
    if not _tenant_memory_is_registered(team_root, tenant_token):
        with _memory_lifecycle_lock(tenant_lock, deleting=deleting, exclusive=True):
            try:
                tenant_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise TeamMemoryLifecycleError("Could not register shared team memory.") from exc
    owner_digest = _full_digest(f"{tenant_token}/{owner[1]}")
    owner_lock = team_root / LOCKS_DIRNAME / f"{owner_digest}.lifecycle.lock"
    with _memory_lifecycle_lock(owner_lock, deleting=deleting):
        yield


def _tenant_memory_is_registered(team_root: Path, tenant_token: str) -> bool:
    for path in (team_root / tenant_token, team_root / STATE_DIRNAME / tenant_token):
        try:
            path.stat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise TeamMemoryLifecycleError("Could not inspect shared team memory.") from exc
        return True
    return False


@contextmanager
def _memory_lifecycle_lock(
    lock_path: Path, *, deleting: bool, exclusive: bool = False,
) -> Iterator[None]:
    import portalocker

    # Shared Windows locks can require the optional pywin32 dependency.
    flags = portalocker.LOCK_EX if exclusive or deleting or os.name == "nt" else portalocker.LOCK_SH
    lock = portalocker.Lock(
        str(lock_path),
        mode="a+",
        flags=flags | portalocker.LOCK_NB,
        timeout=0 if deleting else LIFECYCLE_LOAD_TIMEOUT_SECONDS,
        check_interval=0.05,
    )
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock.acquire()
    except portalocker.exceptions.AlreadyLocked as exc:
        raise TeamMemoryLifecycleError(
            "Shared team memory is busy. Retry the request."
        ) from exc
    except (OSError, portalocker.exceptions.LockException) as exc:
        raise TeamMemoryLifecycleError(
            "Could not lock shared team memory. Retry the request."
        ) from exc
    try:
        yield
    finally:
        try:
            lock.release()
        except (OSError, portalocker.exceptions.LockException):
            logger.exception("[TeamMemoryScope] failed to release lifecycle lock: %s", lock_path)


def _state_path(team_root: Path, tenant_token: str, user_token: str) -> Path:
    # Keyed by tenant + user: the same user id in two tenants must not share a
    # generation counter (a delete in one tenant would hide the other's memory).
    return team_root / STATE_DIRNAME / tenant_token / f"{user_token}.json"


def _read_generation(state_path: Path) -> int:
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return 0
    except (OSError, ValueError) as exc:
        raise TeamMemoryLifecycleError(f"Could not read shared memory generation: {state_path}") from exc
    generation = data.get("generation") if isinstance(data, dict) else None
    if type(generation) is not int or generation < 0:
        raise TeamMemoryLifecycleError(f"Invalid shared memory generation: {state_path}")
    return generation


def _bump_generation(state_path: Path) -> int:
    """Increment the owner's generation with an atomic file replace."""
    current = _read_generation(state_path)
    next_generation = current + 1
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=state_path.parent,
            prefix=".state_",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            json.dump({"generation": next_generation}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, state_path)
        tmp_path = None
        return next_generation
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _generation_guard(team_memory_dir: str | Path) -> tuple[Path, int] | None:
    """Map a generation directory to ``(state_path, expected_generation)``.

    Only our shared layout (``.../<user>/gen-N``) participates; legacy
    session-scoped directories return ``None`` and keep the old behavior.
    """
    path = Path(team_memory_dir)
    if not path.name.startswith(GENERATION_PREFIX):
        return None
    try:
        expected = int(path.name[len(GENERATION_PREFIX):])
    except ValueError:
        return None
    # .../<SHARED_MEMORY_ROOT>/<team>/<tenant>/<user>/gen-N
    if path.parent.parent.parent.parent.name != SHARED_MEMORY_ROOT_DIRNAME:
        return None
    team_root = path.parent.parent.parent
    tenant_token = path.parent.parent.name
    user_token = path.parent.name
    return _state_path(team_root, tenant_token, user_token), expected


def shared_team_memory_dir(
    logical_team_name: str,
    tenant_token: str,
    user_token: str,
) -> Path | None:
    """Compute the explicit team-memory directory for one owner.

    The directory is generation-scoped so an extraction that started before a
    delete/recreate can only write into its now-stale generation; new sessions
    read a fresh generation and never observe that late write.
    """
    root = _logical_team_memory_root(logical_team_name)
    if root is None:
        return None
    generation = _read_generation(_state_path(root, tenant_token, user_token))
    return root / tenant_token / user_token / f"{GENERATION_PREFIX}{generation}"


def _shared_memory_enabled(spec: Any) -> bool:
    memory = getattr(spec, "memory", None)
    if memory is None:
        return False
    lifecycle = getattr(spec, "lifecycle", "")
    lifecycle_text = str(getattr(lifecycle, "value", lifecycle) or "").strip().lower()
    if lifecycle_text != "persistent":
        return False
    return bool(getattr(memory, "enabled", False)) and bool(
        getattr(memory, "shared_memory", False)
    )


def _get_session_metadata(
    session_id: str,
    sessions_root: str | Path | None,
) -> dict[str, Any]:
    if not session_id:
        return {}
    try:
        from jiuwenswarm.server.runtime.session.session_metadata import (
            get_session_metadata,
        )

        metadata = get_session_metadata(
            session_id,
            cache_bust=False,
            sessions_root=sessions_root,
        )
        return metadata if isinstance(metadata, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _persist_user_id(
    session_id: str,
    user_id: str,
    sessions_root: str | Path | None,
) -> None:
    """Heal the session's durable ``user_id`` for later request-less rebuilds."""
    if not session_id or not user_id:
        return
    try:
        from jiuwenswarm.server.runtime.session.session_metadata import (
            update_session_metadata,
        )

        update_session_metadata(
            session_id=session_id,
            user_id=user_id,
            cache_bust=True,
            touch_last_message_at=False,
            sync=True,
            sessions_root=sessions_root,
        )
    except Exception as exc:  # noqa: BLE001 - memory scoping must not break chat
        logger.warning(
            "[TeamMemoryScope] failed to persist session user_id: "
            "session_id=%s error=%s",
            session_id,
            exc,
        )


def _lock_path(team_memory_dir: str | Path) -> Path:
    base = Path(team_memory_dir)
    # Full digest: a truncated lock key only over-serializes on collision, but
    # there is no reason to keep any collision surface here.
    digest = _full_digest(str(base.resolve()))
    if base.name.startswith(GENERATION_PREFIX):
        # <team_root>/<user>/gen-N -> <team_root>/.locks/ so deleting the
        # user directory cannot remove a lock another process is holding.
        lock_root = base.parent.parent.parent / LOCKS_DIRNAME
    else:
        lock_root = base.parent / LOCKS_DIRNAME
    return lock_root / f"{digest}.team-memory.lock"


def _publish_seed_file(shared_dir: Path, content: bytes) -> bool:
    """Atomically publish ``content`` as TEAM_MEMORY.md iff it does not exist.

    ``os.link`` is an atomic no-overwrite publish on POSIX and Windows NTFS;
    it never waits on another process (unlike the extraction file lock) and
    cannot clobber a file an extraction just wrote.
    """
    target = shared_dir / TEAM_MEMORY_FILENAME
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=shared_dir,
            prefix=".team_memory_seed_",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(tmp_path, target)
            return True
        except FileExistsError:
            return False
        except OSError as exc:
            # No hard-link support (exFAT, some network FS, ...).  Skip the
            # seed instead of falling back to a fallible create: any cleanup
            # path after a partial write could unlink a newer file written by
            # a concurrent extraction.  Seeding is best-effort.
            logger.warning(
                "[TeamMemoryScope] hard-link publish unsupported, skip legacy seed: %s",
                exc,
            )
            return False
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _seed_from_legacy(shared_dir: Path, legacy_dir: Path | None) -> None:
    """Seed a fresh shared file from this session's own legacy session dir.

    Legacy session-scoped memories carry no reliable user attribution, so we
    only copy the current session's file (which necessarily belongs to the same
    thread/owner).  Other old threads are intentionally not merged.

    Atomic publication lets seeding proceed without waiting on the extraction
    lock, which can be held across a model call.
    """
    if legacy_dir is None:
        return
    try:
        if shared_dir.resolve() == legacy_dir.resolve():
            return
    except OSError:
        pass
    target = shared_dir / TEAM_MEMORY_FILENAME
    source = legacy_dir / TEAM_MEMORY_FILENAME
    if target.exists() or not source.is_file():
        return
    try:
        shared_dir.mkdir(parents=True, exist_ok=True)
        content = source.read_bytes()
        if _publish_seed_file(shared_dir, content):
            guard = _generation_guard(shared_dir)
            if guard is not None and _read_generation(guard[0]) != guard[1]:
                # A delete raced the seed; the generation is stale and must not
                # leave a resurrected TEAM_MEMORY.md behind.
                shutil.rmtree(shared_dir, ignore_errors=True)
                return
            logger.info(
                "[TeamMemoryScope] seeded shared team memory: source=%s target=%s",
                source,
                target,
            )
    except Exception as exc:  # noqa: BLE001 - seeding is best-effort
        logger.warning(
            "[TeamMemoryScope] legacy memory seed skipped: source=%s target=%s error=%s",
            source,
            target,
            exc,
        )


async def delete_shared_team_memory_dir(
    *,
    logical_team_name: str,
    request_metadata: Any = None,
    sessions_root: str | Path | None = None,
) -> str:
    """Delete only the caller's owner namespace for one logical team.

    Returns one of ``MEMORY_DELETE_DELETED`` / ``MEMORY_DELETE_ABSENT`` /
    ``MEMORY_DELETE_FAILED``.  The caller must surface ``FAILED`` instead of
    reporting a successful team deletion: the team entity/binding should stay
    in place so the operation can be retried.

    ``team.delete`` is a logical-team operation, but the memory namespace is
    per user/tenant.  Removing the whole logical-team memory tree would erase
    other accounts' memories on a shared install; this removes exactly the
    namespace that the current caller reads and writes.

    The delete takes the same extraction lock as a running extraction and bumps
    the owner's generation before removing files.  Only generations up to the
    locked one are removed: a concurrent process may already have created
    ``gen-N+1`` after the bump, and that new content must survive.
    """
    owner = resolve_team_memory_owner(
        request_metadata=request_metadata,
        sessions_root=sessions_root,
    )
    team_root = _logical_team_memory_root(logical_team_name)
    if team_root is None:
        logger.warning(
            "[TeamMemoryScope] cannot resolve shared memory root for delete: team=%s",
            logical_team_name,
        )
        return MEMORY_DELETE_FAILED
    if owner is None:
        tenant_token = _tenant_token(sessions_root)
        try:
            if await asyncio.to_thread(_tenant_memory_is_registered, team_root, tenant_token):
                return MEMORY_DELETE_FAILED
        except TeamMemoryLifecycleError as exc:
            logger.warning("[TeamMemoryScope] %s", exc)
            return MEMORY_DELETE_FAILED
        return MEMORY_DELETE_ABSENT
    tenant_token, user_token = owner
    state_path = _state_path(team_root, tenant_token, user_token)
    owner_dir = team_root / tenant_token / user_token

    # Retry when a concurrent delete bumped the generation between our read and
    # lock acquisition: the lock must always cover the generation we delete.
    for _attempt in range(3):
        try:
            current_generation = await asyncio.to_thread(_read_generation, state_path)
        except TeamMemoryLifecycleError as exc:
            logger.warning("[TeamMemoryScope] %s", exc)
            return MEMORY_DELETE_FAILED
        generation_dir = owner_dir / f"{GENERATION_PREFIX}{current_generation}"
        path_key = str(generation_dir.resolve())
        async with _async_lock_for(path_key):
            file_lock = None
            try:
                file_lock = await _acquire_file_lock(path_key)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[TeamMemoryScope] delete lock unavailable, refusing delete: "
                    "team=%s dir=%s error=%s",
                    logical_team_name,
                    generation_dir,
                    exc,
                )
                return MEMORY_DELETE_FAILED
            try:
                removed_any = await _finish_file_operation(
                    _delete_locked_generation, state_path, owner_dir, current_generation,
                )
                if removed_any is None:
                    continue
            except (OSError, TeamMemoryLifecycleError) as exc:
                logger.warning(
                    "[TeamMemoryScope] failed to delete shared team memory: "
                    "team=%s dir=%s error=%s",
                    logical_team_name,
                    owner_dir,
                    exc,
                )
                return MEMORY_DELETE_FAILED
            finally:
                try:
                    await asyncio.to_thread(file_lock.release)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[TeamMemoryScope] delete lock release failed: dir=%s error=%s",
                        generation_dir,
                        exc,
                    )

        logger.info(
            "[TeamMemoryScope] shared team memory delete: team=%s dir=%s status=%s",
            logical_team_name,
            owner_dir,
            MEMORY_DELETE_DELETED if removed_any else MEMORY_DELETE_ABSENT,
        )
        return MEMORY_DELETE_DELETED if removed_any else MEMORY_DELETE_ABSENT

    logger.warning(
        "[TeamMemoryScope] delete kept losing a generation race: team=%s dir=%s",
        logical_team_name,
        owner_dir,
    )
    return MEMORY_DELETE_FAILED


def _delete_locked_generation(state_path: Path, owner_dir: Path, generation: int) -> bool | None:
    if _read_generation(state_path) != generation:
        return None
    _bump_generation(state_path)
    try:
        children = list(owner_dir.iterdir())
    except FileNotFoundError:
        return False
    removed_any = False
    for child in children:
        if child.is_symlink() or not child.name.startswith(GENERATION_PREFIX):
            continue
        try:
            child_generation = int(child.name[len(GENERATION_PREFIX):])
        except ValueError:
            continue
        if child_generation > generation:
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
        removed_any = True
    try:
        owner_dir.rmdir()
    except OSError:
        pass
    return removed_any


async def _finish_file_operation(operation: Callable[..., _T], *args: Any) -> _T:
    """Let a started filesystem mutation finish before callers release locks."""
    task = asyncio.create_task(asyncio.to_thread(operation, *args))
    cancelled = False
    try:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
        return task.result()
    finally:
        if cancelled:
            raise asyncio.CancelledError


def apply_shared_team_memory_dir(
    spec: Any,
    *,
    session_id: str,
    logical_team_name: str,
    runtime_team_name: str,
    request_metadata: Any = None,
    sessions_root: str | Path | None = None,
) -> str | None:
    """Set ``spec.memory.team_memory_dir`` to the logical-team owner directory.

    Returns the directory string when applied, ``None`` when the spec keeps its
    default (ineligible team, missing identity or unavailable shared storage).
    """
    if not _shared_memory_enabled(spec) or not logical_team_name:
        return None

    session_metadata = _get_session_metadata(session_id, sessions_root)
    owner = resolve_team_memory_owner(
        request_metadata=request_metadata,
        session_metadata=session_metadata,
        sessions_root=sessions_root,
    )

    if owner is None:
        logger.info(
            "[TeamMemoryScope] no reliable owner identity; keep session-scoped "
            "team memory: session_id=%s team=%s",
            session_id,
            logical_team_name,
        )
        return None

    try:
        with shared_team_memory_lifecycle(logical_team_name, owner):
            # Heal sessions created before the host persisted wire identity.
            wire_user_id = web_routing_identity(request_metadata).get("user_id")
            stored_user_id = str(session_metadata.get("user_id") or "").strip()
            if wire_user_id and stored_user_id != wire_user_id:
                _persist_user_id(session_id, wire_user_id, sessions_root)

            tenant_token, user_token = owner
            shared_dir = shared_team_memory_dir(logical_team_name, tenant_token, user_token)
            memory = getattr(spec, "memory", None)
            if shared_dir is None or memory is None:
                return None

            # Legacy files predate shared memory and carry no deletion generation.
            if shared_dir.name == f"{GENERATION_PREFIX}0":
                _seed_from_legacy(shared_dir, _bound_legacy_memory_dir(runtime_team_name))
            try:
                memory.team_memory_dir = str(shared_dir)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[TeamMemoryScope] failed to set team_memory_dir: team=%s error=%s",
                    logical_team_name,
                    exc,
                )
                return None
    except (OSError, TeamMemoryLifecycleError) as exc:
        logger.warning(
            "[TeamMemoryScope] keep session-scoped memory: session_id=%s team=%s error=%s",
            session_id,
            logical_team_name,
            exc,
        )
        return None
    install_team_memory_extraction_lock()
    logger.info(
        "[TeamMemoryScope] shared team memory: session_id=%s logical_team=%s "
        "runtime_team=%s dir=%s",
        session_id,
        logical_team_name,
        runtime_team_name,
        shared_dir,
    )
    return str(shared_dir)


def _async_lock_for(path_key: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    with _LOOP_LOCKS_GUARD:
        loop_locks = _LOOP_LOCKS.setdefault(loop, {})
        return loop_locks.setdefault(path_key, asyncio.Lock())


async def _acquire_file_lock(team_memory_dir: str | Path) -> Any:
    import portalocker

    lock_path = _lock_path(team_memory_dir)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock = portalocker.Lock(
        str(lock_path),
        mode="a+",
        timeout=EXTRACTION_LOCK_TIMEOUT_SECONDS,
    )
    await asyncio.to_thread(lock.acquire)
    return lock


async def run_serialized_team_memory_operation(
    team_memory_dir: str | Path,
    operation: Callable[[], Awaitable[_T]],
) -> _T | None:
    """Run ``operation`` while holding the per-directory extraction lock.

    Concurrent sessions of the same logical team share one TEAM_MEMORY.md.
    Core's ``TeamMemoryManager._extract_lock`` is per instance, so the whole
    read -> LLM merge -> overwrite cycle must be serialized here.  On lock
    failure we skip this round (fail-safe: never risk a lost update).
    """
    path_key = str(Path(team_memory_dir).resolve())
    guard = _generation_guard(path_key)
    async with _async_lock_for(path_key):
        try:
            file_lock = await _acquire_file_lock(path_key)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[TeamMemoryScope] extraction lock unavailable, skip round: "
                "dir=%s error=%s",
                path_key,
                exc,
            )
            return None
        try:
            try:
                current_generation = (
                    await asyncio.to_thread(_read_generation, guard[0]) if guard else None
                )
            except TeamMemoryLifecycleError as exc:
                logger.warning("[TeamMemoryScope] skip extraction: %s", exc)
                return None
            if guard is not None and current_generation != guard[1]:
                # The team was deleted/recreated while this extraction was
                # queued; writing now would resurrect deleted memory.
                logger.info(
                    "[TeamMemoryScope] stale extraction skipped: dir=%s expected_gen=%s",
                    path_key,
                    guard[1],
                )
                return None
            return await operation()
        finally:
            try:
                await asyncio.to_thread(file_lock.release)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[TeamMemoryScope] extraction lock release failed: dir=%s error=%s",
                    path_key,
                    exc,
                )


def install_team_memory_extraction_lock() -> bool:
    """Wrap core extraction with the cross-session lock (idempotent).

    ``TeamMemoryManager`` imports ``run_team_memory_extraction`` inside the
    method, so replacing the module attribute is effective for both the
    background fire-and-forget path and ``extract_team_memories``.
    """
    global _EXTRACTION_PATCH
    with _PATCH_GUARD:
        if _EXTRACTION_PATCH is not None:
            return True
        try:
            from openjiuwen.agent_teams.memory import extractor
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[TeamMemoryScope] cannot import team memory extractor; "
                "extraction lock not installed: %s",
                exc,
            )
            return False
        original = getattr(extractor, "run_team_memory_extraction", None)
        if original is None:
            logger.warning(
                "[TeamMemoryScope] extractor has no run_team_memory_extraction; "
                "extraction lock not installed"
            )
            return False

        async def _locked_run_team_memory_extraction(
            *,
            team_name: str,
            team_memory_dir: str,
            context: str,
            model: Any,
        ) -> None:
            async def _operation() -> None:
                await original(
                    team_name=team_name,
                    team_memory_dir=team_memory_dir,
                    context=context,
                    model=model,
                )

            await run_serialized_team_memory_operation(
                team_memory_dir,
                _operation,
            )

        extractor.run_team_memory_extraction = _locked_run_team_memory_extraction
        _EXTRACTION_PATCH = (_locked_run_team_memory_extraction, original)
        logger.info("[TeamMemoryScope] installed team memory extraction lock")
        return True


def _reset_extraction_patch_for_tests() -> None:
    """Restore the core extractor function (tests only)."""
    global _EXTRACTION_PATCH
    with _PATCH_GUARD:
        if _EXTRACTION_PATCH is None:
            return
        wrapper, original = _EXTRACTION_PATCH
        _EXTRACTION_PATCH = None
        try:
            from openjiuwen.agent_teams.memory import extractor
        except Exception:  # noqa: BLE001
            return
        if getattr(extractor, "run_team_memory_extraction", None) is wrapper:
            extractor.run_team_memory_extraction = original


__all__ = [
    "TEAM_MEMORY_FILENAME",
    "MEMORY_DELETE_ABSENT",
    "MEMORY_DELETE_DELETED",
    "MEMORY_DELETE_FAILED",
    "apply_shared_team_memory_dir",
    "delete_shared_team_memory_dir",
    "install_team_memory_extraction_lock",
    "resolve_team_memory_owner",
    "run_serialized_team_memory_operation",
    "shared_team_memory_dir",
]

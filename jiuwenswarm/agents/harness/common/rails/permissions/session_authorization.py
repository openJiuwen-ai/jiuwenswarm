# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Enterprise session-level authorization mode (default permissions / full access).

Design notes (consistent with the ``config_loader`` implementation of the upstream
repository, organized as a standalone module for this repository):

- The mode lives only in the Agent process memory (merged dynamically on every permission
  check) and is persisted to a dedicated file ``permissions_authorization.json`` in the
  session directory, so that it survives AgentServer restarts / Pod drift.
- It is never written to ``metadata.json``: Gateway and AgentServer are different processes,
  and metadata.json has several "read the in-process cache, then write the whole document
  back" paths that would clobber a field just written by the other process with a stale
  cache. The dedicated file is read and written only by this module and is therefore immune
  to those write-back paths.
- In multi-instance deployments another process may rewrite / delete the file, so every
  resolution first compares the ``(st_mtime_ns, st_size)`` stat pair and re-reads the file
  when it changed, instead of relying on a stale in-memory state.
- ``full_access`` / enterprise scheduled tasks (cron) do **not** rewrite ``tools`` /
  ``defaults`` / ``approval_overrides`` / guards: the engine returns ASK according to the
  real administrator configuration, and the host confirmation hook
  (``_request_permission_confirmation``) grants only the routine baseline ASK from
  ``tools.*`` or ``tiered_policy:fallback(no_config)`` once per call. Explicit ``rules``,
  built-in high-risk commands, sensitive-path guards, ``defaults.*`` and unknown sources
  always keep the confirmation.
- Every enterprise session (default / full_access / cron) appends a session-level
  supplementary rule so any ``rm`` with a target stays ASK (plain ``rm xxx`` as well as
  recursive / forced forms); see ``_ENTERPRISE_SESSION_RULES``. Host routine-ASK exemption
  still applies only to full_access / cron.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

from jiuwenswarm.enterprise import is_enterprise

logger = logging.getLogger(__name__)

# Dedicated persistence file of the session authorization mode (sibling of metadata.json in
# the session directory).
_SESSION_AUTHORIZATION_MODE_FILENAME = "permissions_authorization.json"
_SESSION_AUTHORIZATION_MODES = frozenset({"default", "full_access"})
_SESSION_AUTHORIZATION_REPLACE_ATTEMPTS = 6


def is_named_cron_execution_session(session_id: str | None) -> bool:
    """Whether a session id follows the named cron execution conventions.

    Real cron runs use ``cron_<job>`` / ``cron_<ts>_<job>`` or ``__cron___<ts>_<rand>``.
    A bare ``cron`` prefix is not enough: ordinary ids such as ``cron-session`` must stay
    interactive. The shared ``is_cron_execution_session`` helper still uses the broader
    adapter prefix and is left unchanged.
    """
    return str(session_id or "").strip().startswith(("cron_", "__cron__"))


# Tools that still require a per-call confirmation under full access: they can execute
# arbitrary commands or drive an external Agent, so they are not "routine operations" and
# are not relaxed by full access.
_FULL_ACCESS_PRESERVE_ASK_TOOLS: frozenset[str] = frozenset({
    "mcp_exec_command",
    "create_terminal",
    "acp_chat",
    "skill_acceleration_exec",
})

# Enterprise sessions (default and full_access) keep every ``rm`` with a target as ASK via a
# session-level rule. Without it:
# - under full_access, a plain ``rm file.txt`` that only hits ``tools.bash`` is treated as a
#   routine baseline ASK and auto-granted by the host;
# - under default, an administrator ``bash: allow`` baseline would skip confirmation entirely;
# - ``rm -rf build`` (bare relative, no path marker) also falls outside the built-in
#   ``shell_fs_recursive_or_forced_delete`` coverage.
#
# Matching notes:
# - ``rm`` may follow whitespace or ``;&|()``, so ``sudo rm`` / ``cd x && rm`` match as well,
#   at the cost of asking once more for unquoted text such as ``echo rm file`` (better to ask
#   once more than to miss one);
# - optional short / long flags and a ``--`` end-of-options marker are allowed;
# - at least one non-empty target is required (bare ``rm`` does not match);
# - not deny: interactive sessions can still confirm; unattended cron uses the non-interactive
#   reject branch.
_ENTERPRISE_SESSION_RULES: tuple[dict[str, Any], ...] = (
    {
        "id": "session_rm_delete",
        "description": "删除命令（含单纯 rm xxx / 递归强制删除）保持 ASK（企业版会话级规则）",
        # The engine expands category names through ``categories.shell``; concrete tool names
        # (bash etc.) never match.
        "tools": ["shell"],
        "match_type": "command",
        "pattern": (
            r"re:(?i)(?:^|[\s;&|()])rm"
            r"(?:\s+(?:-[A-Za-z0-9]+|--[A-Za-z][\w-]*))*"
            r"(?:\s+--)?"
            r"(?:\s+[^\s;&|]+)+"
        ),
        "severity": "HIGH",
        "action": "ask",
    },
)

_session_authorization_modes: dict[str, str] = {}
# Sessions whose authorization mode was hydrated (read from the session directory or written
# by this process) -> the last observed persisted file state ``(st_mtime_ns, st_size)``
# (``None`` when the file does not exist). In multi-instance deployments another process may
# rewrite / delete the file, so every resolution first compares the stat pair and re-reads on
# change, instead of reusing a stale in-memory state forever after the first hydration (for
# example after the user revoked the authorization on another instance).
# The dict preserves insertion order and evicts the oldest session above the limit, so that a
# long-running AgentServer does not grow without bound.
_session_authorization_hydrated: dict[str, tuple[int, int] | None] = {}
_MAX_TRACKED_SESSION_AUTHORIZATIONS = 4096


def _resolve_session_id(session_id: str | None) -> str:
    """Normalize a session id; composition always passes session_id explicitly here (no context fallback)."""
    return str(session_id or "").strip()


def _session_dir(session_id: str) -> Path | None:
    """Return the session directory under the sessions root; an invalid id gets ``None`` (nothing is created)."""
    stripped = _resolve_session_id(session_id)
    if not stripped or "\x00" in stripped:
        return None
    if stripped in {".", ".."} or "/" in stripped or "\\" in stripped:
        return None
    root = _sessions_root()
    try:
        base = root.resolve()
        candidate = base / stripped
        if candidate.is_symlink():
            return None
        target = candidate.resolve()
    except OSError:
        return None
    if target == base or base not in target.parents:
        return None
    return target


def _sessions_root() -> Path:
    from jiuwenswarm.common.paths import get_agent_sessions_dir

    return get_agent_sessions_dir()


def _session_authorization_mode_path(session_id: str) -> Path | None:
    """Return the authorization mode file path, or ``None`` when the session directory cannot be resolved."""
    session_dir = _session_dir(session_id)
    if session_dir is None:
        return None
    return session_dir / _SESSION_AUTHORIZATION_MODE_FILENAME


def _add_enterprise_session_rules(config: dict[str, Any]) -> None:
    """Append enterprise session-level rules to ``rules`` (idempotent, keeps administrator rules)."""
    rules = config.get("rules")
    if not isinstance(rules, list):
        rules = []
        config["rules"] = rules
    existing_ids = {
        entry.get("id") for entry in rules if isinstance(entry, dict) and entry.get("id")
    }
    for rule in _ENTERPRISE_SESSION_RULES:
        if rule["id"] not in existing_ids:
            rules.append(copy.deepcopy(rule))


def should_append_enterprise_session_rules(session_id: str | None) -> bool:
    """Whether enterprise session-level rules (e.g. ``rm`` stays ASK) should be appended.

    Applies to every enterprise session with a resolvable id, including ``default``,
    ``full_access`` and cron. Host routine-ASK exemption remains gated by
    ``should_relax_tools_for_session``.
    """
    if not is_enterprise():
        return False
    return bool(_resolve_session_id(session_id))


def _track_session_authorization_sid(sid: str, file_state: tuple[int, int] | None) -> None:
    """Record the tracked authorization state of a session; the oldest ones are evicted in insertion order."""
    _session_authorization_hydrated.pop(sid, None)
    _session_authorization_hydrated[sid] = file_state
    while len(_session_authorization_hydrated) > _MAX_TRACKED_SESSION_AUTHORIZATIONS:
        oldest = next(iter(_session_authorization_hydrated))
        _session_authorization_hydrated.pop(oldest, None)
        _session_authorization_modes.pop(oldest, None)


def _session_authorization_file_state(session_id: str) -> tuple[int, int] | None:
    """Return ``(st_mtime_ns, st_size)`` of the persisted file, or ``None`` when it is missing or stat fails."""
    try:
        path = _session_authorization_mode_path(session_id)
        if path is None:
            return None
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _load_persisted_session_authorization_mode(session_id: str) -> str | None:
    """Read the persisted authorization mode from the session directory.

    Only ``full_access`` is a meaningful persisted state; ``default`` (placeholder), invalid
    values, a missing file and read failures all return ``None`` (equivalent to not authorized).
    """
    try:
        path = _session_authorization_mode_path(session_id)
        if path is None or not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
        raw = str(data.get("mode") or "").strip() if isinstance(data, dict) else ""
        return raw if raw == "full_access" else None
    except Exception:  # noqa: BLE001
        logger.warning(
            "[permissions_config] session authorization mode load failed session_id=%s",
            session_id,
            exc_info=True,
        )
        return None


def _replace_session_authorization_mode_file(tmp_path: Path, path: Path) -> None:
    """Overwrite the target file with ``os.replace``, retrying a bounded number of times.

    On Windows a target file that is briefly opened (for reading) by another thread / process,
    or interleaved concurrent replaces, make ``MoveFileEx`` raise ``PermissionError``; on NFS a
    rename may also fail transiently. A persistent failure is re-raised and handled as a
    persistence failure by the caller.
    """
    for attempt in range(_SESSION_AUTHORIZATION_REPLACE_ATTEMPTS):
        try:
            os.replace(tmp_path, path)
            return
        except PermissionError:
            if attempt == _SESSION_AUTHORIZATION_REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(0.02 * (attempt + 1))


def _fsync_session_authorization_dir(directory: Path) -> None:
    """fsync the directory on POSIX so that the rename itself survives a crash; unsupported on Windows, skipped."""
    if os.name == "nt":
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _write_session_authorization_mode_file(session_id: str, mode: str) -> None:
    """Atomically write the authorization mode file (temp file + ``os.replace``), never leaving a partial write.

    The temp file is flushed and fsync-ed before the replace, so a crash / power loss never
    leaves an empty authorization file; on POSIX the directory is fsync-ed again so that the
    rename itself is durable.
    """
    path = _session_authorization_mode_path(session_id)
    if path is None:
        raise ValueError(f"cannot resolve session directory for {session_id!r}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"mode": mode}, ensure_ascii=False))
            fh.flush()
            os.fsync(fh.fileno())
        _replace_session_authorization_mode_file(tmp_path, path)
        _fsync_session_authorization_dir(path.parent)
    finally:
        tmp_path.unlink(missing_ok=True)


def _persist_session_authorization_mode(session_id: str, mode: str) -> bool:
    """Persist the session authorization mode into the session directory (restart / Pod drift recovery).

    The file is written only when the session already exists (sessions are created by the Gateway
    process; the disk is read here with ``cache_bust=True`` to confirm, so that no directory is
    created for a missing session). Returns whether the mode was really persisted.
    """
    try:
        from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

        existing = get_session_metadata(session_id, cache_bust=True, enable_writeback=False)
        if not isinstance(existing, dict) or not existing:
            logger.warning(
                "[permissions_config] session authorization mode not persisted: "
                "session not found session_id=%s",
                session_id,
            )
            return False
        _write_session_authorization_mode_file(session_id, mode)
        return True
    except Exception:  # noqa: BLE001
        logger.warning(
            "[permissions_config] session authorization mode persist failed session_id=%s",
            session_id,
            exc_info=True,
        )
        return False


def set_session_authorization_mode(session_id: str, mode: str) -> bool:
    """Set the authorization mode of a verified session (memory + dedicated file in the session directory).

    Returns whether it was persisted. When persistence fails, the in-memory state is rolled back
    to the persisted result, so that the UI never shows "default" while this process still runs
    with full access; callers should report the failure to the user.
    """
    sid = _resolve_session_id(session_id)
    if not is_enterprise() or not sid or mode not in _SESSION_AUTHORIZATION_MODES:
        raise ValueError("Invalid enterprise session authorization mode")
    if mode == "full_access":
        _session_authorization_modes[sid] = mode
    else:
        _session_authorization_modes.pop(sid, None)
    persisted_ok = _persist_session_authorization_mode(sid, mode)
    if not persisted_ok:
        # Roll the in-memory state back to the persisted result: keep this process consistent with
        # other processes and with what the UI shows.
        persisted = _load_persisted_session_authorization_mode(sid)
        if persisted is None:
            _session_authorization_modes.pop(sid, None)
        else:
            _session_authorization_modes[sid] = persisted
    # Record the file state after the write / rollback: later resolutions only compare the stat
    # pair instead of re-reading the disk; a later rewrite by another process triggers a re-read.
    _track_session_authorization_sid(sid, _session_authorization_file_state(sid))
    return persisted_ok


def resolve_session_authorization_mode(session_id: str | None = None) -> tuple[str, str]:
    """Return ``(mode, source)``; ``source`` tells where the state came from.

    - ``memory``: set in this process (including the cache restored from the session directory);
    - ``metadata``: restored from the persisted file in the session directory during this call
      (including re-hydration after another process rewrote it);
    - ``unset``: never set (equivalent to ``default``).

    Every resolution first stats the persisted file and compares it with the last observed
    state: in multi-instance deployments another process may already have rewritten / deleted
    the file, and any change re-hydrates from disk; the in-memory cache is only used while the
    file is unchanged.
    """
    sid = _resolve_session_id(session_id)
    if not is_enterprise() or not sid:
        return "default", "unset"
    file_state = _session_authorization_file_state(sid)
    if sid in _session_authorization_hydrated and _session_authorization_hydrated[sid] == file_state:
        mode = _session_authorization_modes.get(sid)
        return (mode, "memory") if mode is not None else ("default", "unset")
    # First resolution, or another process rewrote / deleted the persisted file: re-hydrate from disk.
    persisted = _load_persisted_session_authorization_mode(sid)
    # Record the state observed before the read: when the file is rewritten during the read, the
    # next resolution detects the change and reads again.
    _track_session_authorization_sid(sid, file_state)
    if persisted is None:
        _session_authorization_modes.pop(sid, None)
        return "default", "unset"
    _session_authorization_modes[sid] = persisted
    return persisted, "metadata"


def get_session_authorization_mode(session_id: str | None = None) -> str:
    return resolve_session_authorization_mode(session_id)[0]


def should_relax_tools_for_session(session_id: str | None) -> bool:
    """Whether the host routine-ASK exemption applies to this session.

    It applies to an explicitly authorized session (full_access) and to enterprise scheduled tasks
    (unattended: nobody can answer the approval card). The derivation is not registered as a
    session authorization and does not rewrite ``tools`` / ``defaults`` / ``approval_overrides`` /
    ``rules`` / guards. A routine baseline ASK is granted once by
    ``_request_permission_confirmation``; a red line under cron is rejected non-interactively.
    Session-level ``rm`` ASK rules are appended separately via
    ``should_append_enterprise_session_rules`` for every enterprise session (including default).
    The name is kept for the historical call sites, while the semantics changed from "relax
    tools" to "host exemption".
    """
    if not is_enterprise():
        return False
    sid = _resolve_session_id(session_id)
    if not sid:
        return False
    return get_session_authorization_mode(sid) == "full_access" or is_named_cron_execution_session(sid)


def _revoke_persisted_session_authorization_mode(session_id: str) -> None:
    """Delete the authorization file in the session directory (revokes a persisted full access).

    When the deletion fails, the in-memory state is refilled from the disk truth and a warning is
    logged, so that the decision of this process and the UI stay consistent with other processes
    and with the next restart, instead of "cleared in memory, resurrected on the next resolution".
    """
    if not is_enterprise():
        return
    path = _session_authorization_mode_path(session_id)
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
        _track_session_authorization_sid(session_id, None)
    except OSError:
        logger.warning(
            "[permissions_config] session authorization mode revoke failed session_id=%s",
            session_id,
            exc_info=True,
        )
        persisted = _load_persisted_session_authorization_mode(session_id)
        if persisted is None:
            _session_authorization_modes.pop(session_id, None)
        else:
            _session_authorization_modes[session_id] = persisted
        _track_session_authorization_sid(session_id, _session_authorization_file_state(session_id))


def clear_session_authorization_modes(session_id: str | None = None) -> None:
    """Clear the in-memory authorization modes (optionally for a single session or for all).

    With a session id the persisted full access of that session is revoked as well (its
    authorization file in the session directory is deleted), otherwise the next resolution would
    re-hydrate from disk and resurrect the authorization. Clearing everything without a
    ``session_id`` only drops the in-memory cache and never touches the disk: the persisted truth
    must survive process restarts.
    """
    if session_id is None:
        _session_authorization_modes.clear()
        _session_authorization_hydrated.clear()
        return
    normalized = _resolve_session_id(session_id)
    if normalized:
        _session_authorization_modes.pop(normalized, None)
        _session_authorization_hydrated.pop(normalized, None)
        _revoke_persisted_session_authorization_mode(normalized)


__all__ = [
    "clear_session_authorization_modes",
    "get_session_authorization_mode",
    "is_named_cron_execution_session",
    "resolve_session_authorization_mode",
    "set_session_authorization_mode",
    "should_append_enterprise_session_rules",
    "should_relax_tools_for_session",
]

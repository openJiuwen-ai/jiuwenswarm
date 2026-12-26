# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""L2: checkpoint restore governance for cron runs (issue #5018, design §3.3).

Rules (ledger-driven, reversible):

* Interactive requests are never rejected, quarantined, or cleared.
* A ``scheduled_run`` whose *prior* ledger row for the same sid is in
  ``{tripped, orphaned}`` is an abnormal resurrection: the checkpoint blobs
  are copied into a ``quarantine:{ts}:{sid}:`` namespace and the original
  keys are cleared (copy verified first — never destroy without backup).
* ``finished`` priors are allowed (stable cron sids legitimately reuse
  context across runs).
* Quarantine copies expire after ``checkpoint.quarantine_retention_days``.
* Guard-internal failures are fail-open (allow + warn).  Quarantine failures
  (backup write failed) never clear the original keys.

The checkpoint store is the upstream SQLite ``kv_store`` table at
``~/.jiuwenswarm/agent/.checkpoint/checkpoint.db`` with keys of the form
``{sid}:agent:{entity}:{suffix}``.  We operate on the key namespace
directly (prefix copy + delete), which is storage-format agnostic.
"""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

from jiuwenswarm.common.edition import is_enterprise
from jiuwenswarm.common.utils import logger

from .ledger import (
    STATE_ORPHANED,
    STATE_TRIPPED,
    default_ledger_path,
    get_run_ledger,
)

_ABNORMAL_PRIOR_STATES = frozenset({STATE_TRIPPED, STATE_ORPHANED})


def _like_escape(value: str) -> str:
    # review root 200900678: sids are session-controlled strings where "_"
    # is common ("cron_xxx_1"); unescaped they act as LIKE wildcards and
    # glob across sessions (cross-session copy + DELETE = data loss).
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


_LIKE_ESC = " ESCAPE '\\'"

_QUARANTINE_NS = "quarantine"
# Reconciliation marker kept out of the returned prefix: operators pass the
# prefix straight to ``restore_quarantined``, and the quarantined rows never
# carry this suffix (review SF-12160-R1-001).
PARTIAL_MARKER = ":quarantine_partial"
_ON_TRIP_MODES = frozenset({"warn", "quarantine_and_fail", "quarantine_and_fresh"})
_DEFAULT_RETENTION_DAYS = 30


class CronCheckpointQuarantined(Exception):
    """Raised when a scheduled run is refused because its checkpoint was quarantined."""


def _checkpoint_refused_message() -> str:
    from jiuwenswarm.common.i18n import t, to_runtime_language
    from jiuwenswarm.common.model_retry import resolve_ui_runtime_language

    language = "zh" if to_runtime_language(resolve_ui_runtime_language()) == "cn" else "en"
    return t("execution_guard.cron_checkpoint_refused", language=language)


def checkpoint_db_path() -> Path:
    base = default_ledger_path().parent
    return base / "checkpoint.db"


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=2.0)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _retention_days(value: int | None) -> int:
    if value is not None:
        return int(value)
    try:
        from .config import get_cron_guard_config

        cp_cfg = get_cron_guard_config().get("checkpoint") or {}
        return int(cp_cfg.get("quarantine_retention_days", _DEFAULT_RETENTION_DAYS))
    except Exception:  # noqa: BLE001
        return _DEFAULT_RETENTION_DAYS


def _purge_expired_quarantine(conn: sqlite3.Connection, days: int) -> int:
    """Drop quarantine copies older than ``days`` (review SF-12160-R1-003).

    Quarantine keys embed the epoch second they were taken:
    ``quarantine:{ts}:{sid}:{original}``.  Keys whose timestamp falls outside
    the window are deleted; a key whose second segment is not an integer is
    not ours and is left alone.  Best effort: a purge failure must never fail
    the quarantine itself, so callers wrap this and only log.
    """
    if days <= 0:
        return 0
    cutoff = int(time.time()) - int(days) * 86400
    rows = conn.execute(
        "SELECT key FROM kv_store WHERE key LIKE ?" + _LIKE_ESC,
        (_like_escape(_QUARANTINE_NS) + ":%",),
    ).fetchall()
    expired = []
    for (key,) in rows:
        parts = key.split(":", 2)
        if len(parts) < 3 or parts[0] != _QUARANTINE_NS:
            continue
        try:
            taken_at = int(parts[1])
        except ValueError:
            continue
        if taken_at < cutoff:
            expired.append((key,))
    if not expired:
        return 0
    conn.executemany("DELETE FROM kv_store WHERE key = ?", expired)
    conn.commit()
    return len(expired)


def has_checkpoint_blob(sid: str, db_path: Path | None = None) -> bool:
    path = db_path or checkpoint_db_path()
    if not path.exists():
        return False
    try:
        conn = _connect(path)
        try:
            cur = conn.execute(
                "SELECT 1 FROM kv_store WHERE key LIKE ?" + _LIKE_ESC + " LIMIT 1",
                (f"{_like_escape(sid)}:agent:%",),
            )
            return cur.fetchone() is not None
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[cron_guard] checkpoint probe failed (fail-open): %s", exc)
        return False


def quarantine_checkpoint(
    sid: str, db_path: Path | None = None, retention_days: int | None = None
) -> tuple[bool, str | None]:
    """Copy ``{sid}:agent:*`` keys into ``quarantine:{ts}:{sid}:*`` then clear.

    Returns ``(success, quarantine_prefix)`` with three distinct outcomes
    (review root 200900674 — the failure classes were previously conflated):

    * ``(True, prefix)`` — quarantine completed.  The prefix is always usable
      by :func:`restore_quarantined`; a delete that only partly cleared the
      original keys is reported through the log instead of being appended to
      the prefix (review SF-12160-R1-001).
    * ``(True, None)`` — benign no-op: the checkpoint DB is missing or holds
      no keys for this sid (e.g. another process already cleaned them, or a
      TOCTOU gap behind ``has_checkpoint_blob``).  Fail-open: there is
      nothing to quarantine, the caller allows the run.
    * ``(False, None)`` — a real backup failure (copy/verify/clear failed);
      the original keys are left untouched and the caller refuses the run.

    ``retention_days`` bounds how long quarantine copies live: copies older
    than the window are dropped in the same connection (review
    SF-12160-R1-003).  ``None`` reads ``DEFAULTS.checkpoint``.
    """
    path = db_path or checkpoint_db_path()
    if not path.exists():
        # review root 200900674: benign — nothing to quarantine.
        logger.warning(
            "[cron_guard] checkpoint db missing for sid=%s — nothing to quarantine (fail-open)",
            sid,
        )
        return True, None
    ts = int(time.time())
    prefix = f"quarantine:{ts}:{sid}"
    try:
        conn = _connect(path)
        try:
            cur = conn.execute(
                "SELECT key, value FROM kv_store WHERE key LIKE ?" + _LIKE_ESC,
                (f"{_like_escape(sid)}:agent:%",),
            )
            rows = cur.fetchall()
            if not rows:
                # review root 200900674: benign — keys vanished between
                # ``has_checkpoint_blob`` and here (TOCTOU / other-process
                # cleanup); fail-open instead of judging the run dead.
                logger.warning(
                    "[cron_guard] no checkpoint rows for sid=%s — nothing to quarantine (fail-open)",
                    sid,
                )
                return True, None
            conn.executemany(
                "INSERT OR REPLACE INTO kv_store (key, value) VALUES (?, ?)",
                [(f"{prefix}:{k}", v) for k, v in rows],
            )
            # Verify the copy before committing or deleting anything — a
            # rollback only discards work that was never committed.
            verify = conn.execute(
                "SELECT COUNT(*) FROM kv_store WHERE key LIKE ?" + _LIKE_ESC,
                (f"{_like_escape(prefix)}:%",),
            ).fetchone()[0]
            if int(verify) < len(rows):
                conn.rollback()
                logger.error(
                    "[cron_guard] quarantine copy verify failed for sid=%s — original keys untouched",
                    sid,
                )
                return False, None
            conn.commit()
            conn.executemany(
                "DELETE FROM kv_store WHERE key = ?",
                [(k,) for k, _ in rows],
            )
            conn.commit()
            remaining = conn.execute(
                "SELECT COUNT(*) FROM kv_store WHERE key LIKE ?" + _LIKE_ESC,
                (f"{_like_escape(sid)}:agent:%",),
            ).fetchone()[0]
            if int(remaining) > 0:
                # The prefix stays restorable; the incomplete clear is a
                # reconciliation signal, not part of the credential.
                logger.error(
                    "[cron_guard] quarantine left %s row(s) for sid=%s under %s"
                    " (partial clear, restore still usable)",
                    remaining, sid, prefix,
                )
            try:
                purged = _purge_expired_quarantine(conn, _retention_days(retention_days))
                if purged:
                    logger.info(
                        "[cron_guard] purged %s expired quarantine copy row(s)", purged
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning("[cron_guard] quarantine retention purge failed: %s", exc)
            return True, prefix
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        # review root 200900674: a guard-internal error during the backup
        # itself is a real backup failure — original keys stay untouched and
        # the caller refuses the run (design §3.3.4), unlike the benign
        # no-op branches above.
        logger.error("[cron_guard] quarantine backup failed for sid=%s: %s", sid, exc)
        return False, None


def restore_quarantined(sid: str, quarantine_prefix: str, db_path: Path | None = None) -> bool:
    """Operator-side reversible restore: copy quarantined keys back.

    Not called by the agent automatically (design §3.3.5).

    A prefix captured before the partial marker was moved out of the return
    value may still carry it; strip it so those credentials keep working
    (review SF-12160-R1-001).
    """
    if quarantine_prefix.endswith(PARTIAL_MARKER):
        quarantine_prefix = quarantine_prefix[: -len(PARTIAL_MARKER)]
    path = db_path or checkpoint_db_path()
    try:
        conn = _connect(path)
        try:
            cur = conn.execute(
                "SELECT key, value FROM kv_store WHERE key LIKE ?" + _LIKE_ESC,
                (f"{_like_escape(quarantine_prefix)}:%",),
            )
            rows = cur.fetchall()
            if not rows:
                return False
            conn.executemany(
                "INSERT OR REPLACE INTO kv_store (key, value) VALUES (?, ?)",
                [(k[len(quarantine_prefix) + 1:], v) for k, v in rows],
            )
            conn.commit()
            return True
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[cron_guard] quarantine restore failed: %s", exc)
        return False


def _remote_checkpoint_backend() -> str | None:
    """Return the configured MySQL/PG checkpoint backend, else ``None``.

    Mirrors ``runtime/checkpointer.py:_enterprise_db_client``: the edition gate
    comes first (community builds always checkpoint into local SQLite, even
    when a stray MySQL/PG db type lingers in the environment), then the
    backend type is ``CHECKPOINT_DB_TYPE`` with ``GATEWAY_DB_TYPE`` as
    fallback.
    """
    if not is_enterprise():
        return None
    db_type = (os.getenv("CHECKPOINT_DB_TYPE") or os.getenv("GATEWAY_DB_TYPE") or "").strip().lower()
    if not db_type or db_type in {"sqlite", "sqlite3"}:
        return None
    return db_type


def govern_restore_at_entry(ctx) -> None:
    """L2 decision at scheduled-run entry (design §3.3.3/§3.3.4).

    Raises :class:`CronCheckpointQuarantined` for ``quarantine_and_fail``
    with a successful quarantine, and for a real quarantine backup failure
    (review root 200900674).  Benign no-op branches (db missing / rows
    already gone) and every other path return normally (allow / fresh /
    warn / fail-open).
    """
    from .config import get_cron_guard_config

    cfg = get_cron_guard_config()
    cp_cfg = cfg.get("checkpoint") or {}
    if not cfg.get("enabled") or not cp_cfg.get("enabled"):
        return
    if _remote_checkpoint_backend():
        # L2 reads the local SQLite kv_store only: with a MySQL/PG checkpoint
        # backend the probe below would always miss and L2 would silently stop
        # working (review SF-12160-R1-004).  Say so once per entry.
        logger.warning(
            "[cron_guard] checkpoint backend is %s (remote) — L2 quarantine is"
            " not enforced for sid=%s, run allowed",
            _remote_checkpoint_backend(), ctx.sid,
        )
        return
    if not ctx.trusted:
        # Untrusted identity: state-changing actions disabled (log only).
        logger.info(
            "[cron_guard] untrusted scheduled_run sid=%s — checkpoint governance log-only",
            ctx.sid,
        )
        return

    ledger = get_run_ledger()
    prior = ledger.latest_for_sid(ctx.sid, exclude_run_id=ctx.run_id)
    if prior is None:
        return  # first run for this sid
    if prior.get("state") not in _ABNORMAL_PRIOR_STATES:
        return  # finished (or same-run) — legitimate reuse

    on_trip = str(cp_cfg.get("on_trip", "quarantine_and_fail"))
    # Aliases from v1 keep the quarantine semantics.
    if on_trip == "reset_and_fail":
        on_trip = "quarantine_and_fail"
    elif on_trip == "reset_and_fresh":
        on_trip = "quarantine_and_fresh"
    if on_trip not in _ON_TRIP_MODES:
        # A typo used to fall through into the fresh path, which is the
        # opposite of the documented default (review SF-12160-R1-002).
        logger.warning(
            "[cron_guard] unknown checkpoint.on_trip=%r for sid=%s — falling back"
            " to quarantine_and_fail",
            on_trip, ctx.sid,
        )
        on_trip = "quarantine_and_fail"

    if not has_checkpoint_blob(ctx.sid):
        logger.debug("[cron_guard] no checkpoint blob for sid=%s, allow", ctx.sid)
        return

    if on_trip == "warn":
        logger.error(
            "[cron_guard] (warn) abnormal checkpoint resurrection sid=%s prior_state=%s",
            ctx.sid, prior.get("state"),
        )
        return

    # Retention comes from ``checkpoint.quarantine_retention_days`` inside
    # the quarantine itself, so callers (and their fakes) keep the old shape.
    ok, prefix = quarantine_checkpoint(ctx.sid)
    if ok and prefix is None:
        # review root 200900674: benign no-op (db missing / rows already
        # cleaned by another process) — fail-open, allow the run.
        logger.warning(
            "[cron_guard] nothing to quarantine for sid=%s prior_state=%s — allowing (fail-open)",
            ctx.sid, prior.get("state"),
        )
        return
    if not ok:
        # Real backup failure → never clear; fail the run (design §3.3.4).
        logger.error(
            "[cron_guard] quarantine backup failed for sid=%s — failing run without clearing",
            ctx.sid,
        )
        raise CronCheckpointQuarantined(_checkpoint_refused_message())
    logger.warning(
        "[cron_guard] quarantined checkpoint sid=%s prior_state=%s -> %s (on_trip=%s)",
        ctx.sid, prior.get("state"), prefix, on_trip,
    )
    if on_trip == "quarantine_and_fail":
        raise CronCheckpointQuarantined(_checkpoint_refused_message())
    # quarantine_and_fresh: fall through — execution continues with empty state.

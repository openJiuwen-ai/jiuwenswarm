# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for the cron runaway guard (issue #5018)."""

from __future__ import annotations

import sqlite3
import time
from types import SimpleNamespace

import pytest

# 本单依赖地基单 !12159 的 config/identity/ledger；地基未合入时整文件跳过，
# 免得缺包 ImportError 把整份 UT 报告带红。
pytest.importorskip("jiuwenswarm.common.cron_guard.config", reason="needs !12159")

from jiuwenswarm.common.cron_guard import config as cfg_mod
from jiuwenswarm.common.cron_guard.identity import (
    CronRunContext,
    RunBudget,
    current_cron_run,
)
from jiuwenswarm.common.cron_guard.ledger import (
    STATE_FINISHED,
    STATE_ORPHANED,
    STATE_TRIPPED,
    CronRunLedger,
)


# ---------------------------------------------------------------- fixtures

@pytest.fixture
def cron_ctx(tmp_path, monkeypatch):
    """An enabled-guard, trusted cron run context bound via ContextVar."""
    monkeypatch.setenv("JIUWENSWARM_CRON_RUN_SECRET", "test-secret")
    ctx = CronRunContext(
        run_id="run-1",
        job_id="job-1",
        sid="sid-1",
        trusted=True,
        max_iterations=30,
        base_timeout_seconds=3600,
        deadline_soft=time.monotonic() + 3000,
        deadline_hard=time.monotonic() + 3400,
        budget=RunBudget(run_id="run-1", max_iterations=30),
    )
    token = current_cron_run.set(ctx)
    yield ctx
    current_cron_run.reset(token)


@pytest.fixture
def guard_enabled(monkeypatch):
    """Force get_cron_guard_config to return enabled defaults."""
    import copy

    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)
    # sleep_guard imports the function lazily from the module — patch there too.
    return base


@pytest.fixture
def guard_config(guard_enabled):
    """Mutable enabled config for per-test tweaks."""
    return guard_enabled


def _make_checkpoint_db(path, sid, keys=None):
    conn = sqlite3.connect(str(path))
    conn.execute('CREATE TABLE kv_store ("key" VARCHAR(255) PRIMARY KEY, value VARCHAR(4096))')
    keys = keys or {
        f"{sid}:agent:jiuwenswarm:agent_state_blobs": "BLOB1",
        f"{sid}:agent:jiuwenswarm:agent_state_blobs_dump_type": "pickle",
    }
    conn.executemany("INSERT INTO kv_store VALUES (?, ?)", list(keys.items()))
    conn.commit()
    conn.close()


def _db_keys(path):
    conn = sqlite3.connect(str(path))
    try:
        return {row[0] for row in conn.execute("SELECT key FROM kv_store")}
    finally:
        conn.close()


def test_quarantine_reversible(tmp_path):
    from jiuwenswarm.common.cron_guard import checkpoint_guard as cg

    db = tmp_path / "checkpoint.db"
    sid = "cron_job1"
    _make_checkpoint_db(db, sid)
    ok, prefix = cg.quarantine_checkpoint(sid, db_path=db)
    assert ok is True and prefix
    keys = _db_keys(db)
    assert not any(k.startswith(f"{sid}:agent:") for k in keys)
    assert any(k.startswith(f"{prefix}:") for k in keys)
    # reversible
    assert cg.restore_quarantined(sid, prefix, db_path=db) is True
    keys = _db_keys(db)
    assert f"{sid}:agent:jiuwenswarm:agent_state_blobs" in keys


def test_quarantine_missing_blob(tmp_path):
    """Review root 200900674: empty rows (other session / TOCTOU cleanup) are
    a benign no-op — success with no quarantine prefix, not a backup failure."""
    from jiuwenswarm.common.cron_guard import checkpoint_guard as cg

    db = tmp_path / "checkpoint.db"
    _make_checkpoint_db(db, "other_sid")
    ok, prefix = cg.quarantine_checkpoint("cron_missing", db_path=db)
    assert ok is True and prefix is None


def test_quarantine_missing_db_is_benign(tmp_path):
    """Review root 200900674: a missing checkpoint DB is a benign no-op."""
    from jiuwenswarm.common.cron_guard import checkpoint_guard as cg

    ok, prefix = cg.quarantine_checkpoint("cron_missing", db_path=tmp_path / "nope.db")
    assert ok is True and prefix is None


def test_govern_restore_at_entry_tripped_prior(monkeypatch, tmp_path):
    from jiuwenswarm.common.cron_guard import checkpoint_guard as cg
    import copy

    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)

    db = tmp_path / "checkpoint.db"
    sid = "cron_jobX"
    _make_checkpoint_db(db, sid)

    fake_ledger = SimpleNamespace(
        latest_for_sid=lambda s, exclude_run_id=None: {
            "run_id": "old-run", "state": STATE_TRIPPED, "sid": s
        }
    )
    monkeypatch.setattr(cg, "get_run_ledger", lambda: fake_ledger)
    monkeypatch.setattr(cg, "checkpoint_db_path", lambda: db)

    ctx = CronRunContext(
        run_id="new-run", job_id="j", sid=sid, trusted=True,
        budget=RunBudget(run_id="new-run"),
    )
    with pytest.raises(cg.CronCheckpointQuarantined):
        cg.govern_restore_at_entry(ctx)
    # blob moved to quarantine, original cleared
    keys = _db_keys(db)
    assert not any(k.startswith(f"{sid}:agent:") for k in keys)


def test_govern_finished_prior_allowed(monkeypatch, tmp_path):
    from jiuwenswarm.common.cron_guard import checkpoint_guard as cg
    import copy

    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)
    fake_ledger = SimpleNamespace(
        latest_for_sid=lambda s, exclude_run_id=None: {
            "run_id": "old-run", "state": STATE_FINISHED, "sid": s
        }
    )
    monkeypatch.setattr(cg, "get_run_ledger", lambda: fake_ledger)
    ctx = CronRunContext(
        run_id="new-run", job_id="j", sid="cron_jobY", trusted=True,
        budget=RunBudget(run_id="new-run"),
    )
    cg.govern_restore_at_entry(ctx)  # must not raise


def test_govern_untrusted_log_only(monkeypatch, tmp_path):
    from jiuwenswarm.common.cron_guard import checkpoint_guard as cg
    import copy

    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)
    calls = []
    fake_ledger = SimpleNamespace(
        latest_for_sid=lambda s, exclude_run_id=None: calls.append(1) or {
            "run_id": "old", "state": STATE_TRIPPED, "sid": s
        }
    )
    monkeypatch.setattr(cg, "get_run_ledger", lambda: fake_ledger)
    ctx = CronRunContext(
        run_id="new-run", job_id="j", sid="cron_jobZ", trusted=False,
        budget=RunBudget(run_id="new-run"),
    )
    cg.govern_restore_at_entry(ctx)  # untrusted: no state change, no raise
    assert calls == []


def test_govern_quarantine_and_fresh_continues(monkeypatch, tmp_path):
    from jiuwenswarm.common.cron_guard import checkpoint_guard as cg
    import copy

    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    base["checkpoint"]["on_trip"] = "quarantine_and_fresh"
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)
    db = tmp_path / "checkpoint.db"
    sid = "cron_jobF"
    _make_checkpoint_db(db, sid)
    fake_ledger = SimpleNamespace(
        latest_for_sid=lambda s, exclude_run_id=None: {
            "run_id": "old", "state": STATE_ORPHANED, "sid": s
        }
    )
    monkeypatch.setattr(cg, "get_run_ledger", lambda: fake_ledger)
    monkeypatch.setattr(cg, "checkpoint_db_path", lambda: db)
    ctx = CronRunContext(
        run_id="new-run", job_id="j", sid=sid, trusted=True,
        budget=RunBudget(run_id="new-run"),
    )
    cg.govern_restore_at_entry(ctx)  # fresh: quarantine happened, no raise
    assert not any(k.startswith(f"{sid}:agent:") for k in _db_keys(db))


def test_govern_backup_failure_fails_run(monkeypatch, tmp_path):
    from jiuwenswarm.common.cron_guard import checkpoint_guard as cg
    import copy

    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)
    db = tmp_path / "checkpoint.db"
    sid = "cron_jobQ"
    _make_checkpoint_db(db, sid)
    fake_ledger = SimpleNamespace(
        latest_for_sid=lambda s, exclude_run_id=None: {
            "run_id": "old", "state": STATE_TRIPPED, "sid": s
        }
    )
    monkeypatch.setattr(cg, "get_run_ledger", lambda: fake_ledger)
    monkeypatch.setattr(cg, "checkpoint_db_path", lambda: db)
    monkeypatch.setattr(cg, "quarantine_checkpoint", lambda s, db_path=None: (False, None))
    ctx = CronRunContext(
        run_id="new-run", job_id="j", sid=sid, trusted=True,
        budget=RunBudget(run_id="new-run"),
    )
    with pytest.raises(cg.CronCheckpointQuarantined):
        cg.govern_restore_at_entry(ctx)
    # backup failed → original keys must NOT be cleared
    assert f"{sid}:agent:jiuwenswarm:agent_state_blobs" in _db_keys(db)


def test_govern_quarantine_benign_noop_allows_run(monkeypatch, tmp_path):
    """Review root 200900674: a benign quarantine no-op ((True, None) — db
    missing / rows already cleaned by another process) must allow the run;
    only a real backup failure ((False, None)) judges it dead."""
    from jiuwenswarm.common.cron_guard import checkpoint_guard as cg
    import copy

    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)
    monkeypatch.setattr(
        cg, "quarantine_checkpoint", lambda s, db_path=None: (True, None)
    )
    fake_ledger = SimpleNamespace(
        latest_for_sid=lambda s, exclude_run_id=None: {
            "run_id": "old", "state": STATE_TRIPPED, "sid": s
        }
    )
    monkeypatch.setattr(cg, "get_run_ledger", lambda: fake_ledger)
    monkeypatch.setattr(cg, "has_checkpoint_blob", lambda s, db_path=None: True)
    ctx = CronRunContext(
        run_id="new-run", job_id="j", sid="cron_benign", trusted=True,
        budget=RunBudget(run_id="new-run"),
    )
    cg.govern_restore_at_entry(ctx)  # benign branch: must not raise


# ---------------------------------------------------------------- LIKE escaping (review root 200900678)


def test_quarantine_sid_like_wildcards_do_not_cross_sessions(tmp_path):
    """Review root 200900678: a sid containing ``_`` must not glob other
    sessions' checkpoint rows into quarantine (copy + DELETE = data loss)."""
    from jiuwenswarm.common.cron_guard import checkpoint_guard as cg

    db = tmp_path / "checkpoint.db"
    _make_checkpoint_db(db, "cron_a", keys={
        "cron_a:agent:jiuwenswarm:agent_state_blobs": "BLOB_A",
        "cronxa:agent:jiuwenswarm:agent_state_blobs": "BLOB_X",
        "cron%a:agent:jiuwenswarm:agent_state_blobs": "BLOB_PCT",
    })
    ok, prefix = cg.quarantine_checkpoint("cron_a", db_path=db)
    assert ok is True and prefix
    keys = _db_keys(db)
    # other sessions' rows stay untouched
    assert "cronxa:agent:jiuwenswarm:agent_state_blobs" in keys
    assert "cron%a:agent:jiuwenswarm:agent_state_blobs" in keys
    # only the exact session's rows moved
    assert not any(k.startswith("cron_a:agent:") for k in keys)
    assert any(k.startswith(f"{prefix}:cron_a:agent:") for k in keys)
    # reversible restore also uses the escaped prefix pattern
    assert cg.restore_quarantined("cron_a", prefix, db_path=db) is True
    keys = _db_keys(db)
    assert "cron_a:agent:jiuwenswarm:agent_state_blobs" in keys
    assert "cronxa:agent:jiuwenswarm:agent_state_blobs" in keys


def test_has_checkpoint_blob_sid_wildcards_escaped(tmp_path):
    """Review root 200900678: probing a sid whose ``_``/``%`` would wildcard
    match another session's keys must return False (exact namespace only)."""
    from jiuwenswarm.common.cron_guard import checkpoint_guard as cg

    db = tmp_path / "checkpoint.db"
    _make_checkpoint_db(db, "cronxa")
    assert cg.has_checkpoint_blob("cronxa", db_path=db) is True
    assert cg.has_checkpoint_blob("cron_a", db_path=db) is False  # _ must not match
    assert cg.has_checkpoint_blob("cron%a", db_path=db) is False  # % must not match


def test_ledger_finish_run_backfill_carries_job_sid(tmp_path):
    """atomgit 2026-11-18 #10210：start 早先写失败时 finish_run 补插的终态行
    必须携带真实 job_id/sid。

    写死空串＝终态行永远无法按 sid 聚合，checkpoint_guard.govern_restore_at_entry
    的 latest_for_sid 视其为「首次运行」直接放行，「上一轮 tripped/failed 后
    检查点被原样复活」这一 issue #5018 核心场景检测失效。
    """
    led = CronRunLedger(tmp_path / "ledger.db")
    # 无 start_run —— 模拟「start 写失败」面：finish_run 直接补插终态行。
    led.finish_run("r-nostart", STATE_TRIPPED, trip_reason="deadline_exceeded",
                   job_id="j-backfill", sid="s-backfill")
    prior = led.latest_for_sid("s-backfill", exclude_run_id="other")
    assert prior is not None
    assert prior["job_id"] == "j-backfill"
    assert prior["trip_reason"] == "deadline_exceeded"


# ---------------------------------------------------------------- review SF-12160-R1-001..004


def test_partial_clear_returns_restorable_prefix(tmp_path):
    """SF-12160-R1-001: a partly cleared delete must not pollute the prefix.

    The returned prefix is what operators hand to ``restore_quarantined``; the
    quarantined rows never carry a ``:quarantine_partial`` suffix, so the
    prefix must not either.  A trigger re-inserting one sid row after every
    delete reproduces the concurrent-writer case.
    """
    from jiuwenswarm.common.cron_guard import checkpoint_guard as cg

    db = tmp_path / "checkpoint.db"
    sid = "cron_partial"
    _make_checkpoint_db(db, sid)
    conn = sqlite3.connect(str(db))
    conn.execute(
        "CREATE TRIGGER keep_sid AFTER DELETE ON kv_store"
        f" WHEN old.key LIKE '{sid}:%'"
        " BEGIN INSERT OR REPLACE INTO kv_store (key, value)"
        f" VALUES ('{sid}:agent:jiuwenswarm:leftover', 'X'); END"
    )
    conn.commit()
    conn.close()

    ok, prefix = cg.quarantine_checkpoint(sid, db_path=db)
    assert ok is True and prefix
    assert cg.PARTIAL_MARKER not in prefix
    assert any(k.startswith(f"{prefix}:") for k in _db_keys(db))
    # the prefix alone restores; the legacy suffixed form still works too
    assert cg.restore_quarantined(sid, prefix + cg.PARTIAL_MARKER, db_path=db) is True


def test_unknown_on_trip_falls_back_to_fail(monkeypatch, tmp_path):
    """SF-12160-R1-002: a typo in ``on_trip`` must not silently turn the
    fail direction into the fresh direction."""
    from jiuwenswarm.common.cron_guard import checkpoint_guard as cg
    import copy

    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    base["checkpoint"]["on_trip"] = "quarantine_and_fial"  # typo
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)
    db = tmp_path / "checkpoint.db"
    sid = "cron_typo"
    _make_checkpoint_db(db, sid)
    fake_ledger = SimpleNamespace(
        latest_for_sid=lambda s, exclude_run_id=None: {
            "run_id": "old", "state": STATE_TRIPPED, "sid": s
        }
    )
    monkeypatch.setattr(cg, "get_run_ledger", lambda: fake_ledger)
    monkeypatch.setattr(cg, "checkpoint_db_path", lambda: db)
    ctx = CronRunContext(
        run_id="new-run", job_id="j", sid=sid, trusted=True,
        budget=RunBudget(run_id="new-run"),
    )
    with pytest.raises(cg.CronCheckpointQuarantined):
        cg.govern_restore_at_entry(ctx)
    assert not any(k.startswith(f"{sid}:agent:") for k in _db_keys(db))


def test_quarantine_purges_expired_copies(tmp_path):
    """SF-12160-R1-003: copies older than the retention window are dropped."""
    from jiuwenswarm.common.cron_guard import checkpoint_guard as cg

    db = tmp_path / "checkpoint.db"
    sid = "cron_retain"
    now = int(time.time())
    stale = f"quarantine:{now - 40 * 86400}:old_sid:agent:jiuwenswarm:blob"
    fresh = f"quarantine:{now - 86400}:newer_sid:agent:jiuwenswarm:blob"
    _make_checkpoint_db(db, sid, keys={
        f"{sid}:agent:jiuwenswarm:agent_state_blobs": "BLOB",
        stale: "OLD",
        fresh: "FRESH",
    })

    ok, prefix = cg.quarantine_checkpoint(sid, db_path=db, retention_days=30)
    assert ok is True and prefix
    keys = _db_keys(db)
    assert stale not in keys
    assert fresh in keys
    assert any(k.startswith(f"{prefix}:") for k in keys)


def test_enterprise_backend_warns_and_allows(monkeypatch, tmp_path):
    """SF-12160-R1-004: with a MySQL/PG backend the local SQLite probe cannot
    see the blobs, so L2 must say it is not enforced instead of failing
    silently."""
    from jiuwenswarm.common.cron_guard import checkpoint_guard as cg
    import copy

    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("CHECKPOINT_DB_TYPE", "postgresql")
    db = tmp_path / "checkpoint.db"
    sid = "cron_ent"
    _make_checkpoint_db(db, sid)
    fake_ledger = SimpleNamespace(
        latest_for_sid=lambda s, exclude_run_id=None: {
            "run_id": "old", "state": STATE_TRIPPED, "sid": s
        }
    )
    monkeypatch.setattr(cg, "get_run_ledger", lambda: fake_ledger)
    monkeypatch.setattr(cg, "checkpoint_db_path", lambda: db)
    ctx = CronRunContext(
        run_id="new-run", job_id="j", sid=sid, trusted=True,
        budget=RunBudget(run_id="new-run"),
    )
    cg.govern_restore_at_entry(ctx)  # allowed, no quarantine
    assert f"{sid}:agent:jiuwenswarm:agent_state_blobs" in _db_keys(db)


def test_community_edition_ignores_stray_enterprise_db_type(monkeypatch, tmp_path):
    """CR-12160-R3-001: community builds checkpoint into local SQLite, so a
    leftover MySQL/PG db type must not be mistaken for a remote backend."""
    from jiuwenswarm.common.cron_guard import checkpoint_guard as cg
    import copy

    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    base["checkpoint"] = dict(base.get("checkpoint") or {}, enabled=True)
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)
    monkeypatch.setenv("JIUWENSWARM_EDITION", "")
    monkeypatch.setenv("CHECKPOINT_DB_TYPE", "mysql")
    monkeypatch.delenv("GATEWAY_DB_TYPE", raising=False)

    assert cg._remote_checkpoint_backend() is None

    db = tmp_path / "checkpoint.db"
    sid = "cron_community"
    _make_checkpoint_db(db, sid)
    fake_ledger = SimpleNamespace(
        latest_for_sid=lambda s, exclude_run_id=None: {
            "run_id": "old", "state": STATE_TRIPPED, "sid": s
        }
    )
    monkeypatch.setattr(cg, "get_run_ledger", lambda: fake_ledger)
    monkeypatch.setattr(cg, "checkpoint_db_path", lambda: db)
    ctx = CronRunContext(
        run_id="new-run", job_id="j", sid=sid, trusted=True,
        budget=RunBudget(run_id="new-run"),
    )
    with pytest.raises(cg.CronCheckpointQuarantined):
        cg.govern_restore_at_entry(ctx)
    assert sid + ":agent:jiuwenswarm:agent_state_blobs" not in _db_keys(db)

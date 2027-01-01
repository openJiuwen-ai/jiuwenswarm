# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for per-session trajectory database routing."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.observability.config import (
    TrajectoryStoreSettings,
    database_files,
    session_database_path,
)
from jiuwenswarm.observability.models import (
    StreamFrameData,
    TraceRecordData,
    WriteBatchResult,
)
from jiuwenswarm.observability.sink import (
    _SESSION_WRITER_IDLE_SECONDS,
    CommitCallback,
    TrajectoryRecordSink,
    TrajectorySessionSinkRouter,
    _SessionWriter,
)
from jiuwenswarm.observability.store import AsyncTrajectoryReader, TrajectoryStore

test_logger = logging.getLogger("tests.session_trajectory_routing")

# The orphan-recycle grace period (one sweep interval, mirrored from the sink
# module); a literal keeps this file importable on the unfixed tree, where the
# sink does not define the constant yet.
_ORPHAN_GRACE_SECONDS = 3600


def _settings(database_root: Path, *, flush_interval_ms: int = 20) -> TrajectoryStoreSettings:
    return TrajectoryStoreSettings(
        enabled=True,
        database_path=database_root,
        retention_days=7,
        queue_size=64,
        batch_size=8,
        flush_interval_ms=flush_interval_ms,
    )


def _record(
    session_id: str,
    trace_id: str,
    span_id: str,
    *,
    revision: int = 1,
) -> SimpleNamespace:
    raw_json = json.dumps(
        {
            "resourceSpans": [
                {
                    "resource": {},
                    "scopeSpans": [
                        {
                            "scope": {},
                            "spans": [
                                {
                                    "traceId": trace_id,
                                    "spanId": span_id,
                                    "parentSpanId": "",
                                    "name": "agent.run",
                                    "startTimeUnixNano": "100",
                                    "endTimeUnixNano": "200",
                                    "status": {},
                                }
                            ],
                        }
                    ],
                }
            ]
        },
        separators=(",", ":"),
    ).encode("utf-8")
    return SimpleNamespace(
        raw_json=raw_json,
        trace_id=trace_id,
        span_id=span_id,
        parent_span_id=None,
        start_time_unix_nano=100,
        end_time_unix_nano=200,
        session_id=session_id,
        request_id=f"request-{session_id}",
        run_id=f"run-{session_id}",
        agent_mode="agent.work.normal",
        schema_version="2",
        record_revision=revision,
        observed_time_unix_nano=100 + revision,
    )


def _snapshot(
    session_id: str,
    trace_id: str,
    span_id: str,
    revision: int,
) -> SimpleNamespace:
    record = _record(
        session_id,
        trace_id,
        span_id,
        revision=revision,
    )
    record.lifecycle = "running"
    record.update_kind = "stream_chunk"
    return record


@pytest.mark.asyncio
async def test_router_writes_and_reads_each_session_database(
    tmp_path: Path,
) -> None:
    root = tmp_path / "sessions"
    router = TrajectorySessionSinkRouter(_settings(root))
    first_trace = "1" * 32
    second_trace = "2" * 32

    router.start()
    router.consume(_record("session-a", first_trace, "a" * 16))
    router.consume(_record("session-b", second_trace, "b" * 16))
    assert router.close(timeout=5) is True

    first_path = session_database_path(root, "session-a")
    second_path = session_database_path(root, "session-b")
    assert first_path != second_path
    assert first_path.is_file()
    assert second_path.is_file()
    reader = AsyncTrajectoryReader(root, session_scoped=True)
    first_items, _epoch, _cursor = await reader.list_subjects("session-a")
    second_items, _epoch, _cursor = await reader.list_subjects("session-b")
    # Each session owns its own database, so each side sees exactly one chain
    # and that chain holds only its own session's record.
    assert [item["subject_id"] for item in first_items] == ["main"]
    assert [item["subject_id"] for item in second_items] == ["main"]
    assert [item["record_count"] for item in first_items] == [1]
    assert [item["record_count"] for item in second_items] == [1]
    first_chain = await reader.get_subject_records(
        "session-a", "main", since_revision=0, limit=10
    )
    second_chain = await reader.get_subject_records(
        "session-b", "main", since_revision=0, limit=10
    )
    assert [record["trace_id"] for record in first_chain["records"]] == [first_trace]
    assert [record["trace_id"] for record in second_chain["records"]] == [second_trace]
    assert router.stats().queued == 0
    test_logger.info("router drained two sessions into independently readable files")


@pytest.mark.asyncio
async def test_router_holds_sessionless_child_until_owned_root_arrives(
    tmp_path: Path,
) -> None:
    root = tmp_path / "sessions"
    router = TrajectorySessionSinkRouter(_settings(root))
    trace_id = "6" * 32
    child = _record("", trace_id, "1" * 16)
    owned_root = _record("session-owner", trace_id, "2" * 16)

    router.start()
    router.consume(child)
    router.consume(owned_root)
    assert router.close(timeout=5) is True

    reader = AsyncTrajectoryReader(root, session_scoped=True)
    detail = await reader.get_subject_records(
        "session-owner",
        "main",
        since_revision=0,
        limit=10,
    )
    assert detail is not None
    assert [record["span_id"] for record in detail["records"]] == [
        "1" * 16,
        "2" * 16,
    ]
    test_logger.info("sessionless child retained its order before the owned root")


class _ControlledStore:
    def __init__(self, *, blocked: bool) -> None:
        self.blocked = blocked
        self.write_started = threading.Event()
        self.release_write = threading.Event()

    def initialize(self) -> None:
        return

    def delete_expired(self, *, now: int | None = None) -> int:
        return 0

    def write_records(
        self,
        records: Sequence[TraceRecordData],
        frames: Sequence[StreamFrameData] = (),
    ) -> WriteBatchResult:
        self.write_started.set()
        if self.blocked:
            self.release_write.wait(timeout=10)
        return WriteBatchResult(
            inserted=len(records),
            conflicts=0,
            updates=(),
        )

    def close(self) -> None:
        return


def test_blocked_session_writer_does_not_delay_another_session(
    tmp_path: Path,
) -> None:
    root = tmp_path / "sessions"
    blocked_store = _ControlledStore(blocked=True)
    other_store = _ControlledStore(blocked=False)
    blocked_path = session_database_path(root, "session-blocked")

    def _sink_factory(
        settings: TrajectoryStoreSettings,
        on_commit: CommitCallback | None,
    ) -> TrajectoryRecordSink:
        store = blocked_store if settings.database_path == blocked_path else other_store
        return TrajectoryRecordSink(settings, on_commit=on_commit, store=store)

    router = TrajectorySessionSinkRouter(
        _settings(root),
        sink_factory=_sink_factory,
    )
    router.start()
    try:
        router.consume(
            _record("session-blocked", "3" * 32, "c" * 16),
        )
        assert blocked_store.write_started.wait(timeout=5)
        router.consume(
            _record("session-free", "4" * 32, "d" * 16),
        )
        assert other_store.write_started.wait(timeout=2)
    finally:
        blocked_store.release_write.set()
        assert router.close(timeout=5) is True
    assert router.stats().committed == 2
    test_logger.info("one blocked session did not head-of-line block another writer")


def test_same_session_snapshots_coalesce_and_final_record_wins(
    tmp_path: Path,
) -> None:
    root = tmp_path / "sessions"
    settings = _settings(root, flush_interval_ms=100)
    router = TrajectorySessionSinkRouter(settings)
    trace_id = "5" * 32
    span_id = "e" * 16
    final_record = _record("session-one", trace_id, span_id, revision=51)

    router.start()
    for revision in range(1, 51):
        router.consume_snapshot(
            _snapshot("session-one", trace_id, span_id, revision),
        )
    router.consume(final_record)
    assert router.close(timeout=5) is True

    store = TrajectoryStore(session_database_path(root, "session-one"))
    store.initialize()
    try:
        assert store.fetch_raw(trace_id, span_id) == final_record.raw_json
    finally:
        store.close()
    stats = router.stats()
    assert stats.coalesced > 0
    assert stats.dropped_final == 0
    test_logger.info("same-session snapshot burst coalesced before its ordered final")


def test_session_delete_waits_only_for_target_ingress(tmp_path: Path) -> None:
    router = TrajectorySessionSinkRouter(_settings(tmp_path / "sessions"))

    class _JoinMustNotRunQueue:
        def join(self) -> None:
            raise AssertionError("global ingress join must not be used")

    router._queue = _JoinMustNotRunQueue()
    router._ingress_pending["session-b"] = 1
    router.begin_session_delete("session-a", timeout=0.1)
    test_logger.info("Session deletion did not join the process-wide ingress queue")


def test_idle_retirement_waits_for_commit_but_not_for_another_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _settings(tmp_path / "sessions", flush_interval_ms=60_000)
    router = TrajectorySessionSinkRouter(settings)
    store = _ControlledStore(blocked=True)
    sink = TrajectoryRecordSink(settings, store=store)
    waiting_after_write = threading.Event()
    wait = sink._work_available.wait

    def observe_wait(timeout: float | None = None) -> bool:
        if store.write_started.is_set():
            waiting_after_write.set()
        return wait(timeout)

    monkeypatch.setattr(sink._work_available, "wait", observe_wait)
    sink.start()
    try:
        router._writers["session-a"] = _SessionWriter(
            sink=sink,
            last_activity=time.monotonic() - _SESSION_WRITER_IDLE_SECONDS - 1,
        )
        sink.consume(_record("session-a", "1" * 32, "2" * 16))
        assert store.write_started.wait(timeout=5)
        router._retire_idle_routes()
        assert not router._writers["session-a"].stopping

        store.release_write.set()
        assert waiting_after_write.wait(timeout=5)
        router._retire_idle_routes()
        assert "session-a" not in router._writers
        assert sink.stats().committed == 1
    finally:
        store.release_write.set()
        assert sink.close(timeout=5)


def test_idle_retirement_keeps_writer_registered_when_close_times_out(
    tmp_path: Path,
) -> None:
    router = TrajectorySessionSinkRouter(_settings(tmp_path / "sessions"))

    class _TimedOutSink:
        def __init__(self) -> None:
            self.stop_requested = False

        def is_idle(self) -> bool:
            return True

        def request_stop(self) -> None:
            self.stop_requested = True

        def close(self, *, timeout: float = 15.0) -> bool:
            return False

    sink = _TimedOutSink()
    writer = _SessionWriter(
        sink=sink,
        last_activity=time.monotonic() - _SESSION_WRITER_IDLE_SECONDS - 1,
    )
    router._writers["session-a"] = writer

    router._retire_idle_routes()

    assert sink.stop_requested is True
    assert router._writers["session-a"] is writer
    test_logger.info("timed-out idle writer stayed registered against duplication")


def _session_database_with_age(root: Path, session_id: str, *, age_days: float) -> Path:
    database = session_database_path(root, session_id)
    database.parent.mkdir(parents=True, exist_ok=True)
    stamp = time.time() - age_days * 86400
    for candidate in (
        database,
        database.with_name(f"{database.name}-wal"),
        database.with_name(f"{database.name}-shm"),
    ):
        candidate.write_bytes(b"")
        os.utime(candidate, (stamp, stamp))
    return database


def test_stale_session_database_is_swept_by_mtime(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    stale = _session_database_with_age(root, "session-stale", age_days=8)
    fresh = _session_database_with_age(root, "session-fresh", age_days=1)
    router = TrajectorySessionSinkRouter(_settings(root))

    assert router.sweep_stale_databases() == 1

    assert not stale.exists()
    assert not stale.with_name(f"{stale.name}-wal").exists()
    assert not stale.with_name(f"{stale.name}-shm").exists()
    assert fresh.exists()
    if stale.parent != fresh.parent:
        assert not stale.parent.exists()
    test_logger.info("a session database idle past retention was removed with its sidecars")


def test_sweep_skips_session_with_live_writer(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    stale = _session_database_with_age(root, "session-live", age_days=30)
    router = TrajectorySessionSinkRouter(_settings(root))
    router._writers["session-live"] = _SessionWriter(
        sink=SimpleNamespace(),
        last_activity=time.monotonic(),
    )

    assert router.sweep_stale_databases() == 0
    assert stale.exists()
    test_logger.info("a session with a live writer kept its database")


def test_router_start_runs_initial_sweep(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    stale = _session_database_with_age(root, "session-dormant", age_days=8)
    router = TrajectorySessionSinkRouter(_settings(root))
    router.start()
    try:
        deadline = time.monotonic() + 5
        while stale.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        assert router.close(timeout=5) is True
    assert not stale.exists()
    test_logger.info("router startup swept a dormant session database")


def test_forever_retention_keeps_stale_databases_and_sidecars(tmp_path: Path) -> None:
    """Neither startup nor periodic sweeping may remove retained databases."""
    from dataclasses import replace

    from jiuwenswarm.observability.config import database_files

    root = tmp_path / "sessions"
    stale = _session_database_with_age(root, "session-forever", age_days=999)
    router = TrajectorySessionSinkRouter(replace(_settings(root), retention_days=0))
    router.start()
    try:
        assert router.sweep_stale_databases() == 0
        assert all(path.exists() for path in database_files(stale))
    finally:
        assert router.close(timeout=5) is True
    test_logger.info("indefinite retention kept stale databases and WAL sidecars")


def test_stale_sweep_deletes_schema_archives_with_database(tmp_path: Path) -> None:
    """Schema archives follow their session database through the retention sweep."""
    root = tmp_path / "sessions"
    database = _session_database_with_age(root, "old-schema", age_days=999)
    archive_dir = database.with_name(f"{database.name}.schema-3.saved.archive")
    archive_dir.mkdir()
    archive = archive_dir / database.name
    archive.write_bytes(b"historical database")

    router = TrajectorySessionSinkRouter(_settings(root))
    assert router.sweep_stale_databases() == 1
    assert not database.exists()
    assert not archive_dir.exists()
    assert not database.parent.exists()
    test_logger.info("stale database sweeping recycled its historical schema archive")


def test_stale_sweep_keeps_archives_of_retained_databases(tmp_path: Path) -> None:
    """Archives of sessions the sweep retains are not touched."""
    root = tmp_path / "sessions"
    fresh = _session_database_with_age(root, "fresh-schema", age_days=1)
    archive_dir = fresh.with_name(f"{fresh.name}.schema-2.fresh.archive")
    archive_dir.mkdir()
    (archive_dir / fresh.name).write_bytes(b"historical database")

    router = TrajectorySessionSinkRouter(_settings(root))
    assert router.sweep_stale_databases() == 0
    assert fresh.exists()
    assert (archive_dir / fresh.name).read_bytes() == b"historical database"
    test_logger.info("sweeping kept the archive of a session within its retention window")


def test_stale_sweep_recycles_orphan_schema_archives(tmp_path: Path) -> None:
    """Archives whose session database no longer exists are recycled too."""
    root = tmp_path / "sessions"
    database = _session_database_with_age(root, "session-orphaned", age_days=1)
    archive_dir = database.with_name(f"{database.name}.schema-3.saved.archive")
    archive_dir.mkdir()
    (archive_dir / database.name).write_bytes(b"historical database")
    stamp = time.time() - 2 * _ORPHAN_GRACE_SECONDS
    os.utime(archive_dir, (stamp, stamp))
    for candidate in database_files(database):
        candidate.unlink()
    live = _session_database_with_age(root, "session-fresh", age_days=1)

    router = TrajectorySessionSinkRouter(_settings(root))
    assert router.sweep_stale_databases() == 0
    assert not archive_dir.exists()
    assert live.exists()
    test_logger.info("orphaned schema archives without their session database were recycled")


def test_stale_sweep_spares_orphan_archives_of_live_writers(tmp_path: Path) -> None:
    """A schema-rebuild window looks orphaned but its writer owns the archive."""
    root = tmp_path / "sessions"
    database = session_database_path(root, "session-rebuilding")
    database.parent.mkdir(parents=True)
    archive_dir = database.with_name(f"{database.name}.schema-2.saved.archive")
    archive_dir.mkdir()
    (archive_dir / database.name).write_bytes(b"historical database")
    stamp = time.time() - 2 * _ORPHAN_GRACE_SECONDS
    os.utime(archive_dir, (stamp, stamp))

    router = TrajectorySessionSinkRouter(_settings(root))
    router._writers["session-rebuilding"] = _SessionWriter(
        sink=SimpleNamespace(),
        last_activity=time.monotonic(),
    )

    assert router.sweep_stale_databases() == 0
    assert (archive_dir / database.name).read_bytes() == b"historical database"
    test_logger.info("the archive of a rebuilding session with a live writer survived orphan recycling")


def test_stale_sweep_spares_fresh_orphan_archives(tmp_path: Path) -> None:
    """An archive written moments ago is left even without its database."""
    root = tmp_path / "sessions"
    database = session_database_path(root, "session-crashed")
    database.parent.mkdir(parents=True)
    archive_dir = database.with_name(f"{database.name}.schema-2.saved.archive")
    archive_dir.mkdir()
    (archive_dir / database.name).write_bytes(b"historical database")
    live = _session_database_with_age(root, "session-fresh", age_days=1)

    router = TrajectorySessionSinkRouter(_settings(root))
    assert router.sweep_stale_databases() == 0
    assert (archive_dir / database.name).read_bytes() == b"historical database"
    assert live.exists()
    test_logger.info("a fresh archive was left for a later sweep instead of being recycled")


def test_commit_session_delete_reports_archive_removal_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed archive removal is logged, not swallowed silently."""
    from jiuwenswarm.observability import config as trajectory_config

    root = tmp_path / "sessions"
    database = session_database_path(root, "session-closed")
    database.parent.mkdir(parents=True)
    database.write_bytes(b"")
    archive_dir = database.with_name(f"{database.name}.schema-2.saved.archive")
    archive_dir.mkdir()
    (archive_dir / database.name).write_bytes(b"historical database")

    class _FailingShutil:
        @staticmethod
        def rmtree(path, *args, **kwargs) -> None:
            raise PermissionError(13, "archive locked", str(path))

    monkeypatch.setattr(trajectory_config, "shutil", _FailingShutil())

    router = TrajectorySessionSinkRouter(_settings(root))
    with caplog.at_level(logging.WARNING, logger="jiuwenswarm.observability.config"):
        router.commit_session_delete("session-closed")

    assert not database.exists()
    assert archive_dir.exists()
    assert any(
        "could not be removed" in record.getMessage() for record in caplog.records
    )
    test_logger.info("archive removal failure was reported without failing the deletion")


def test_commit_session_delete_removes_schema_archives(tmp_path: Path) -> None:
    """Committing a session delete also removes the session's schema archives."""
    root = tmp_path / "sessions"
    database = session_database_path(root, "session-closed")
    database.parent.mkdir(parents=True)
    database.write_bytes(b"")
    archive_dir = database.with_name(f"{database.name}.schema-2.saved.archive")
    archive_dir.mkdir()
    (archive_dir / database.name).write_bytes(b"historical database")

    router = TrajectorySessionSinkRouter(_settings(root))
    router.commit_session_delete("session-closed")

    assert not database.exists()
    assert not archive_dir.exists()
    test_logger.info("committed session deletion recycled the session's schema archive")

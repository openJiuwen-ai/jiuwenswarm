# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise project queries against real temporary session directories."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from jiuwenswarm.common import paths
from jiuwenswarm.server.control.store import project_queries as pq
from jiuwenswarm.server.runtime.session import lifecycle as lc
from jiuwenswarm.server.runtime.session import project_index as idx
from jiuwenswarm.server.runtime.session import session_metadata as sm


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(paths, "get_agent_root_dir", lambda tenant_key=None: tmp_path)
    monkeypatch.setattr(pq.project_store, "list_projects", lambda **_: [])
    for sid in ("a", "b", "p", "hidden", "legacy", "heartbeat_test"):
        directory = paths.get_agent_sessions_dir() / sid
        directory.mkdir(parents=True)
        if sid != "legacy":
            lc.atomic_json(
                directory / "metadata.json",
                {
                    "session_id": sid,
                    "channel_id": "web",
                    "work_mode": "work",
                    "project_id": "default",
                    "last_user_message_at": 42,
                    "last_message_at": 43,
                    "message_count": 5,
                    "pinned": sid == "p",
                    "ephemeral": sid == "hidden",
                    "title": sid,
                    "model_selection": {"name": "kept"},
                    "type": "chat",
                },
            )
    return paths.get_agent_sessions_index_dir()


def _views() -> tuple:
    params = {"project_id": pq.DEFAULT_PROJECT_ID_WORK, "limit": 1}
    return (
        pq.load_project_list({}),
        pq.load_project_info(params),
        pq.load_pinned_sessions(),
        pq.load_project_sessions(params, "u"),
        pq.load_project_sessions(dict(params, offset=1), "u"),
    )


def test_cold_build_then_page_only(root, monkeypatch):
    for sid, tags in (("b", ["待处理", "Review"]), ("p", ["Pinned"])):
        path = paths.get_agent_sessions_dir() / sid / "metadata.json"
        lc.atomic_json(path, {**json.loads(path.read_bytes()), "tags": tags})
    with monkeypatch.context() as patch:
        patch.setattr(idx, "_rows", lambda directory: None)
        reference = _views()
    assert not (root / "meta.json").exists()
    monkeypatch.setattr(idx, "_schedule", idx._build)
    assert pq.load_project_list({}) == reference[0]
    assert (root / "meta.json").exists()
    monkeypatch.setattr(
        pq, "collect_all_sessions_metadata", lambda: pytest.fail("unexpected scan")
    )
    assert _views() == reference
    assert reference[3][0]["total"] == 2
    assert reference[3][0]["sessions"][0]["session_id"] == "b"
    assert reference[2]["sessions"][0]["tags"] == ["Pinned"]
    assert reference[3][0]["sessions"][0]["tags"] == ["待处理", "Review"]
    assert reference[4][0]["sessions"][0]["tags"] == []


@pytest.mark.parametrize("indexed", [False, True])
def test_invalid_pin_order_keeps_pinned_sessions_visible(root, monkeypatch, indexed):
    sessions = paths.get_agent_sessions_dir()
    for sid, pin_order in (("a", "invalid"), ("b", "2")):
        path = sessions / sid / "metadata.json"
        lc.atomic_json(
            path,
            {**json.loads(path.read_bytes()), "pinned": True, "pin_order": pin_order},
        )

    if indexed:
        idx._build(root)
        monkeypatch.setattr(
            pq, "collect_all_sessions_metadata", lambda: pytest.fail("unexpected scan")
        )
    else:
        monkeypatch.setattr(idx, "_rows", lambda directory: None)

    items = pq.load_pinned_sessions()["sessions"]
    tied = [path.name for path in sessions.iterdir() if path.name in {"a", "p"}]
    assert [item["session_id"] for item in items] == [*tied, "b"]
    assert [item["pin_order"] for item in items] == [0, 0, 2]
    assert (
        json.loads((sessions / "a" / "metadata.json").read_bytes())["pin_order"]
        == "invalid"
    )


def test_dirty_updates_and_logical_deletion(root, monkeypatch):
    idx._build(root)
    with lc.resource_lock("session", "a"):
        path = paths.get_agent_sessions_dir() / "a" / "metadata.json"
        sm._atomic_write_metadata(
            path, dict(json.loads(path.read_bytes()), pinned=True, pin_order=1)
        )
    assert [s["session_id"] for s in pq.load_pinned_sessions()["sessions"]] == [
        "p",
        "a",
    ]
    with lc.resource_lock("session", "a"):
        lc.save_locked("session", "a", {"deleted": True})
    assert [s["session_id"] for s in pq.load_pinned_sessions()["sessions"]] == ["p"]
    assert not list((root / "dirty").iterdir())


def test_damage_falls_back(root):
    idx._build(root)
    (root / "00.json").write_text("broken", encoding="utf-8")
    assert idx.query(lambda: [2], lambda rows, indexed: rows) == [2]
    assert root not in idx._checked


def test_restart_and_rolling_check_reconcile_bypassed_writes(root):
    idx._build(root)
    path = paths.get_agent_sessions_dir() / "a" / "metadata.json"
    data = json.loads(path.read_bytes())
    lc.atomic_json(path, dict(data, pinned=True))
    idx._build(root)
    assert {r["session_id"] for r in pq.load_pinned_sessions()["sessions"]} == {
        "a",
        "p",
    }
    lc.atomic_json(path, data)
    idx._checked[root] = (-100, idx._bucket("a"))
    assert [s["session_id"] for s in pq.load_pinned_sessions()["sessions"]] == ["p"]


def test_newer_dirty_token_survives_publication(root, monkeypatch):
    idx._build(root)
    idx.mark_dirty("a")
    publish = idx._publish

    def publish_and_write(directory, shards, manifest, changed):
        publish(directory, shards, manifest, changed)
        with lc.resource_lock("session", "a"):
            lc.save_locked("session", "a", {"deleted": True})

    monkeypatch.setattr(idx, "_publish", publish_and_write)
    idx._rows(root)
    assert (root / "dirty" / "a").exists()
    monkeypatch.setattr(idx, "_publish", publish)
    assert "a" not in {row["session_id"] for row in idx._rows(root)}


def test_corrupt_metadata_degrades_one_row_and_recovers(root, monkeypatch):
    path = paths.get_agent_sessions_dir() / "a" / "metadata.json"
    original = path.read_bytes()
    path.write_text("{broken", encoding="utf-8")
    reference = sm.collect_all_sessions_metadata(enable_writeback=False)
    idx._build(root)
    monkeypatch.setattr(
        pq, "collect_all_sessions_metadata", lambda: pytest.fail("unexpected scan")
    )
    rows = {row["session_id"]: row for row in idx._rows(root)}
    assert rows.keys() == {row["session_id"] for row in reference}
    expected = next(row for row in reference if row["session_id"] == "a")
    assert {key: rows["a"].get(key) for key in idx._FIELDS} == {
        key: expected.get(key) for key in idx._FIELDS
    }
    assert _views()[3][0]["total"] == 1
    path.write_bytes(original)
    idx._checked[root] = (-100, idx._bucket("a"))
    assert _views()[3][0]["total"] == 2


def test_transient_read_failure_retries_even_with_unchanged_stamp(root, monkeypatch):
    original = sm._read_metadata_with_status

    def read(sid, cache_bust, *, lifecycle_state, archived):
        if sid == "a":
            return {}, True
        return original(
            sid, cache_bust, lifecycle_state=lifecycle_state, archived=archived
        )

    with monkeypatch.context() as patch:
        patch.setattr(sm, "_read_metadata_with_status", read)
        idx._build(root)
        assert _views()[3][0]["total"] == 1
    idx._checked[root] = (-100, idx._bucket("a"))
    assert _views()[3][0]["total"] == 2


def test_mismatched_id_reads_details_from_original_directory(root, monkeypatch):
    path = paths.get_agent_sessions_dir() / "a" / "metadata.json"
    lc.atomic_json(path, dict(json.loads(path.read_bytes()), session_id="old-id"))
    idx._build(root)
    monkeypatch.setattr(
        pq, "collect_all_sessions_metadata", lambda: pytest.fail("unexpected scan")
    )
    result, error, _ = pq.load_project_sessions(
        {"project_id": pq.DEFAULT_PROJECT_ID_WORK}, "u"
    )
    assert error is None
    assert {(row["session_id"], row["title"]) for row in result["sessions"]} == {
        ("old-id", "a"),
        ("b", "b"),
    }


def test_repeated_page_race_falls_back_once_without_invalidating_index(
    root, monkeypatch
):
    idx._build(root)
    scan = Mock(wraps=pq.collect_all_sessions_metadata)
    monkeypatch.setattr(pq, "collect_all_sessions_metadata", scan)
    hydrate = Mock(side_effect=idx._StalePage(("a",)))
    monkeypatch.setattr(idx, "hydrate", hydrate)
    result, error, _ = pq.load_project_sessions(
        {"project_id": pq.DEFAULT_PROJECT_ID_WORK}, "u"
    )
    assert error is None
    assert result["total"] == 2
    assert hydrate.call_count == 2
    scan.assert_called_once_with()
    assert root in idx._checked


def test_stale_page_refreshes_candidates_without_rebuilding(root, monkeypatch):
    monkeypatch.setattr(
        pq, "collect_all_sessions_metadata", lambda: pytest.fail("unexpected scan")
    )
    idx._build(root)
    lc.atomic_json(
        paths.get_agent_sessions_dir() / "b" / "metadata.json", {"ephemeral": True}
    )
    result, error, _ = pq.load_project_sessions(
        {"project_id": pq.DEFAULT_PROJECT_ID_WORK}, "u"
    )
    assert error is None
    assert result["total"] == 1
    assert result["sessions"][0]["session_id"] == "a"


def test_failed_first_build_never_publishes(root, monkeypatch):
    def fail(path, value):
        raise OSError("disk full")

    monkeypatch.setattr(lc, "atomic_json", fail)
    with pytest.raises(OSError):
        idx._build(root)
    assert not (root / "meta.json").exists()
    assert root not in idx._checked


def test_background_build_coalesces_and_catches_changes(root, monkeypatch):
    import threading

    started = threading.Event()
    resume = threading.Event()
    finished = threading.Event()
    build = idx._build
    calls = []

    def delayed(directory):
        calls.append(directory)
        started.set()
        assert resume.wait(5)
        build(directory)
        finished.set()

    monkeypatch.setattr(idx, "_build", delayed)
    try:
        from jiuwenswarm.server.front.router import _prepare_project_service

        _prepare_project_service()
        assert started.wait(5)
        assert idx._rows(root) is None
        with lc.resource_lock("session", "a"):
            lc.save_locked("session", "a", {"deleted": True})
    finally:
        resume.set()
    assert finished.wait(5)
    assert calls == [root]
    assert "a" not in {row["session_id"] for row in idx._rows(root)}


def test_legacy_ownership_resolved_at_query_time(root, monkeypatch):
    path = paths.get_agent_sessions_dir() / "a" / "metadata.json"
    directory = str(root.parent)
    lc.atomic_json(
        path, {"channel_id": "web", "project_dir": directory, "project_id": ""}
    )
    idx._build(root)
    key = sm._normalize_path_for_match_safe(directory)
    for pid in ("one", "two"):
        monkeypatch.setattr(
            sm, "_build_project_lookup", lambda: ({key: [(pid, "work")]}, {pid: "work"})
        )
        row = next(r for r in idx._rows(root) if r["session_id"] == "a")
        assert row["project_id"] == pid
    assert json.loads(path.read_bytes())["project_id"] == ""


def test_reusing_process_across_roots_does_not_mix_rows(root, tmp_path, monkeypatch):
    idx._build(root)
    other = tmp_path / "tenant-b"
    monkeypatch.setattr(paths, "get_agent_root_dir", lambda tenant_key=None: other)
    path = paths.get_agent_sessions_dir() / "a" / "metadata.json"
    lc.atomic_json(path, {"channel_id": "web", "project_id": "another"})
    second = paths.get_agent_sessions_index_dir()
    idx._build(second)
    assert [r["project_id"] for r in idx._rows(second)] == ["another"]


def test_empty_install_builds_before_first_request(tmp_path, monkeypatch):
    import threading

    monkeypatch.setattr(paths, "get_agent_root_dir", lambda tenant_key=None: tmp_path)
    ready = threading.Event()
    build = idx._build

    def observed(root):
        build(root)
        ready.set()

    monkeypatch.setattr(idx, "_build", observed)
    idx.start_background_build()
    assert ready.wait(5)
    root = paths.get_agent_sessions_index_dir()
    assert json.loads((root / "meta.json").read_bytes())["backfill_done"]
    assert not paths.get_agent_sessions_dir().exists()
    assert idx._rows(root) == []


def test_cron_page_uses_index_and_repairs_legacy_binding(root, monkeypatch):
    for sid, job in (("cron_123_job", ""), ("scheduled", "job")):
        path = paths.get_agent_sessions_dir() / sid / "metadata.json"
        lc.atomic_json(
            path,
            {
                "session_id": sid,
                "channel_id": "__cron__",
                "cron_id": job,
                "work_mode": "work",
                "last_user_message_at": 10,
                "title": sid,
                "message_count": 9,
                **({"tags": ["日报", "Review"]} if job else {}),
            },
        )
    idx._build(root)
    monkeypatch.setattr(
        pq, "collect_all_sessions_metadata", lambda: pytest.fail("unexpected scan")
    )
    calls = []
    monkeypatch.setattr(
        pq, "sync_session_request_metadata", lambda **fields: calls.append(fields)
    )
    params = {"project_id": pq.DEFAULT_PROJECT_ID_WORK, "cron_id": "job"}
    result, error, _ = pq.load_project_cron_sessions(params, "u")
    assert error is None
    assert result["total"] == 2
    assert [row["title"] for row in result["sessions"]] == ["scheduled", "cron_123_job"]
    assert [row["tags"] for row in result["sessions"]] == [["日报", "Review"], []]
    assert all(row["cron_id"] == "job" for row in result["sessions"])
    assert calls == [
        {
            "session_id": "cron_123_job",
            "cron_id": "job",
            "project_id": params["project_id"],
            "is_chat_turn": False,
        }
    ]


def test_startup_prepares_all_existing_enterprise_tenants(tmp_path, monkeypatch):
    import threading

    from jiuwenswarm import enterprise
    from jiuwenswarm.enterprise.tenant import tenant_paths
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

    monkeypatch.setattr(enterprise, "is_enterprise", lambda: True)
    monkeypatch.setattr(tenant_paths, "is_enterprise", lambda: True)
    monkeypatch.setattr(paths, "get_profile_data_dir", lambda: tmp_path)
    for key in ("alpha", "beta"):
        with TenantContext.scoped(key):
            lc.atomic_json(
                paths.get_agent_sessions_dir() / key / "metadata.json",
                {"session_id": key},
            )
    ready = threading.Event()
    built = set()
    build = idx._build

    def observed(root):
        build(root)
        built.add(root)
        if len(built) == 2:
            ready.set()

    monkeypatch.setattr(idx, "_build", observed)
    idx.start_background_build()
    assert ready.wait(5)
    for key in ("alpha", "beta"):
        with TenantContext.scoped(key):
            shards, _ = idx._read(paths.get_agent_sessions_index_dir())
            assert [sid for shard in shards for sid in shard] == [key]


def test_pin_reorders_only_indexed_candidates(root, monkeypatch):
    idx._build(root)
    read = Mock(wraps=sm._read_metadata_with_status)
    monkeypatch.setattr(sm, "_read_metadata_with_status", read)
    assert sm.set_session_pinned("a", True) == (True, 2)
    assert {call.args[0] for call in read.call_args_list} == {"a", "p"}
    assert sm.set_session_pinned("p", False) == (False, 0)
    assert [row["session_id"] for row in pq.load_pinned_sessions()["sessions"]] == ["a"]
    assert (
        json.loads(
            (paths.get_agent_sessions_dir() / "a" / "metadata.json").read_bytes()
        )["pin_order"]
        == 1
    )


def test_pin_falls_back_to_scan_on_corrupt_shard(root):
    idx._build(root)
    (root / "00.json").write_text("broken", encoding="utf-8")
    assert sm.set_session_pinned("a", True) == (True, 2)
    assert (
        json.loads(
            (paths.get_agent_sessions_dir() / "p" / "metadata.json").read_bytes()
        )["pin_order"]
        == 1
    )


def test_temporary_directories_are_pruned_without_losing_legacy_sessions(root):
    sessions = paths.get_agent_sessions_dir()
    (sessions / "temporary").mkdir()
    (sessions / "unclaimed").mkdir()
    lc.atomic_json(
        sessions / ".prewarm" / "unclaimed.json", {"session_id": "unclaimed"}
    )
    idx._build(root)
    before = {row["session_id"] for row in idx._rows(root)}
    assert {"temporary", "legacy"} <= before
    assert "unclaimed" not in before
    (sessions / "temporary").rmdir()
    assert {row["session_id"] for row in idx._rows(root)} == before - {"temporary"}
    shards, _ = idx._read(root)
    assert "temporary" not in shards[idx._bucket("temporary")]


def test_pin_rechecks_unknown_candidate_before_assigning_first_place(root, monkeypatch):
    path = paths.get_agent_sessions_dir() / "p" / "metadata.json"
    lc.atomic_json(path, dict(json.loads(path.read_bytes()), pin_order=1))
    original = sm._read_metadata_with_status

    def read(sid, cache_bust, *, lifecycle_state, archived):
        if sid == "p":
            return {}, True
        return original(
            sid, cache_bust, lifecycle_state=lifecycle_state, archived=archived
        )

    with monkeypatch.context() as patch:
        patch.setattr(sm, "_read_metadata_with_status", read)
        idx._build(root)
    assert sm.set_session_pinned("a", True) == (True, 1)
    assert [lc.raw_metadata(sid)["pin_order"] for sid in ("a", "p")] == [1, 2]


@pytest.mark.parametrize("indexed", [True, False])
def test_unreadable_candidate_aborts_pin_before_any_write(root, indexed, monkeypatch):
    path = paths.get_agent_sessions_dir() / "p" / "metadata.json"
    path.write_text("{broken", encoding="utf-8")
    if indexed:
        idx._build(root)
    monkeypatch.setattr(
        sm,
        "update_session_metadata",
        Mock(side_effect=AssertionError("unexpected write")),
    )
    with pytest.raises(sm.SessionPinReadError):
        sm.set_session_pinned("a", True)
    assert not lc.raw_metadata("a")["pinned"]


def test_manifest_contention_falls_back_without_waiting_or_invalidating(
    root, monkeypatch
):
    idx._build(root)
    with idx.file_lock(root / "meta.json"):

        def nonblocking(path, *, blocking=True):
            assert not blocking
            return lc.file_lock(path, blocking=blocking)

        lock = Mock(side_effect=nonblocking)
        monkeypatch.setattr(idx, "file_lock", lock)
        assert idx.query(lambda: [], lambda rows, indexed: indexed) is False
        assert idx.pin_candidates(paths.get_agent_sessions_dir()) is None
        assert lock.call_count == 2
        assert all(call.kwargs == {"blocking": False} for call in lock.call_args_list)
        assert root in idx._checked
    assert idx.query(
        lambda: pytest.fail("unexpected scan"), lambda rows, indexed: indexed
    )


def test_overlapping_reads_share_snapshot_and_pin_uses_fresh_read(root, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    idx._build(root)
    entered = threading.Event()
    release = threading.Event()
    joined = threading.Event()
    read = idx._read

    def slow_read(directory):
        entered.set()
        assert release.wait(3)
        return read(directory)

    monkeypatch.setattr(idx, "_read", slow_read)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(idx._rows, root)
        try:
            assert entered.wait(3)
            pending = idx._reads[root]
            result = pending.result

            def wait(timeout):
                joined.set()
                return result(timeout)

            monkeypatch.setattr(pending, "result", wait)
            assert idx.pin_candidates(paths.get_agent_sessions_dir()) is None
            second = pool.submit(idx._rows, root)
            assert joined.wait(3)
        finally:
            release.set()
        assert first.result() == second.result()
        assert root not in idx._reads


def test_session_lock_retry_releases_manifest_before_sleep(root, monkeypatch):
    idx._build(root)
    idx.mark_dirty("a")
    attempts = Mock(side_effect=[BlockingIOError(), None])
    monkeypatch.setattr(idx, "_refresh", attempts)

    def check_unlocked(delay):
        with idx.file_lock(root / "meta.json", blocking=False):
            assert delay > 0

    monkeypatch.setattr(idx.time, "sleep", check_unlocked)
    assert idx._snapshot(root) is not None
    assert attempts.call_count == 2


@pytest.mark.parametrize("consume_before_resume", [False, True])
def test_joined_pinned_list_sees_pin_committed_during_publication(
    root, monkeypatch, consume_before_resume
):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    path = paths.get_agent_sessions_dir() / "p" / "metadata.json"
    lc.atomic_json(path, dict(json.loads(path.read_bytes()), pinned=False))
    idx._build(root)
    idx.mark_dirty("b")
    publishing = threading.Event()
    release = threading.Event()
    publish = idx._publish

    def pause_once(directory, shards, meta, changed):
        if not publishing.is_set():
            publishing.set()
            assert release.wait(5)
        publish(directory, shards, meta, changed)

    monkeypatch.setattr(idx, "_publish", pause_once)
    with ThreadPoolExecutor(1) as pool:
        owner = pool.submit(pq.load_pinned_sessions)
        try:
            assert publishing.wait(5)
            assert sm.set_session_pinned("a", True)[0]
            pending = idx._reads[root]
            result = pending.result

            def resume(timeout):
                release.set()
                snapshot = result(timeout=3)
                if consume_before_resume:
                    # Another reader may publish a newer manifest and remove the token.
                    assert idx._snapshot(root) is not None
                    assert not (root / "dirty" / "a").exists()
                return snapshot

            monkeypatch.setattr(pending, "result", resume)
            monkeypatch.setattr(
                pq,
                "collect_all_sessions_metadata",
                lambda: pytest.fail("unexpected scan"),
            )
            rows = pq.load_pinned_sessions()["sessions"]
            assert [row["session_id"] for row in rows] == ["a"]
        finally:
            release.set()
        owner.result()


@pytest.mark.asyncio
async def test_pin_read_error_has_same_code_on_control_and_worker(root):
    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.control.repositories.session_repository import (
        handle_session_request,
    )
    from jiuwenswarm.server.runtime.gateway_adapter.session_adapter import (
        SessionAdapter,
    )

    (paths.get_agent_sessions_dir() / "p" / "metadata.json").write_text(
        "{broken", encoding="utf-8"
    )
    idx._build(root)
    request = AgentRequest(
        request_id="pin-error",
        channel_id="web",
        req_method=ReqMethod.SESSION_PIN,
        params={"session_id": "a", "pinned": True},
    )
    adapter = SessionAdapter()
    for handler in (handle_session_request, adapter.handle, adapter._handle_pin):
        response = await handler(request)
        assert not response.ok
        assert response.payload["code"] == "PIN_METADATA_UNREADABLE"
        assert response.payload["detail_key"] == sm.SessionPinReadError.detail_key
    assert not lc.raw_metadata("a")["pinned"]

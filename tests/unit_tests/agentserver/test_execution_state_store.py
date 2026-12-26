"""Durable execution projection behavior across store instances."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from jiuwenswarm.server.execution_state import SessionExecutionStateStore, StaleExecutionOwnerError
from jiuwenswarm.server.runtime.session import lifecycle


@pytest.fixture
def isolated_sessions(tmp_path, monkeypatch):
    sessions = tmp_path / "profile" / "agent" / "sessions"
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: sessions)
    return sessions


def test_concurrent_execution_projection_and_reopen(isolated_sessions) -> None:
    store = SessionExecutionStateStore()
    first = store.apply(session_id="s", execution_id="e1", request_id="r1",
                        owner_instance="worker-1", state="accepted")
    second = store.apply(session_id="s", execution_id="e2", request_id="r2",
                         owner_instance="worker-1", state="running")
    assert (first.revision, first.is_processing) == (1, True)
    assert (second.revision, second.is_processing) == (2, True)

    completed = store.apply(session_id="s", execution_id="e1", request_id="r1",
                            owner_instance="worker-1", state="succeeded")
    assert (completed.revision, completed.is_processing) == (3, True)
    assert store.apply(session_id="s", execution_id="e1", request_id="r1",
                       owner_instance="worker-1", state="succeeded") == completed

    settled = store.apply(session_id="s", execution_id="e2", request_id="r2",
                          owner_instance="worker-1", state="interrupted", reason="worker_exited")
    assert (settled.revision, settled.is_processing) == (4, False)
    assert SessionExecutionStateStore().get("s") == settled
    assert lifecycle.state("session", "s")["execution_state"]["projection"]["revision"] == 4
    assert store.get("other") is None


def test_old_owner_and_terminal_rewrite_are_rejected(isolated_sessions) -> None:
    store = SessionExecutionStateStore()
    store.apply(session_id="s", execution_id="e", request_id="r",
                owner_instance="worker-1", state="succeeded")
    with pytest.raises(StaleExecutionOwnerError):
        store.apply(session_id="s", execution_id="e", request_id="r",
                    owner_instance="worker-2", state="running")
    with pytest.raises(ValueError, match="terminal"):
        store.apply(session_id="s", execution_id="e", request_id="r",
                    owner_instance="worker-1", state="running")
    assert store.get("s").revision == 1


def test_control_wait_kind_is_durable_and_other_work_still_counts(isolated_sessions) -> None:
    store = SessionExecutionStateStore()

    def wait(kind: str | None):
        return store.apply(
            session_id="s", execution_id="e", request_id="r", owner_instance="worker",
            state="waiting_for_control", wait_kind=kind,
        )

    assert wait(None).is_processing
    parked = wait("user_input")
    assert parked.revision == 2 and not parked.is_processing and parked.has_unfinished
    assert wait("user_input") == parked
    assert SessionExecutionStateStore().get("s") == parked
    assert wait("client_tool").is_processing
    assert not wait("user_input").is_processing
    assert store.apply(
        session_id="s", execution_id="other", request_id="r2", owner_instance="worker-2",
        state="running",
    ).is_processing
    store.reconcile_exited_owner("worker-2")
    assert not store.get("s").is_processing
    assert store.get("s").has_unfinished


def test_two_store_instances_assign_unique_revisions(isolated_sessions) -> None:
    stores = [SessionExecutionStateStore(), SessionExecutionStateStore()]

    def accept(index: int) -> int:
        projection = stores[index % 2].apply(
            session_id="s", execution_id=f"e{index}", request_id=f"r{index}",
            owner_instance="worker-1", state="accepted",
        )
        return projection.revision

    with ThreadPoolExecutor(max_workers=4) as pool:
        revisions = list(pool.map(accept, range(12)))

    assert sorted(revisions) == list(range(1, 13))
    assert stores[0].get("s").is_processing is True


def test_execution_update_preserves_existing_lifecycle_fields(isolated_sessions) -> None:
    with lifecycle.resource_lock("session", "s"):
        lifecycle.save_locked("session", "s", {"generation": 7, "blocked": True})

    projection = SessionExecutionStateStore().apply(
        session_id="s", execution_id="e", request_id="r",
        owner_instance="worker-1", state="queued",
    )

    resource = lifecycle.state("session", "s")
    assert resource["generation"] == 7
    assert resource["blocked"] is True
    assert resource["execution_state"]["projection"]["revision"] == projection.revision


def test_admission_is_idempotent_and_runtime_claim_keeps_session_busy(isolated_sessions) -> None:
    store = SessionExecutionStateStore()
    admitted, fresh = store.accept_once("s", "request")
    repeated, repeated_fresh = SessionExecutionStateStore().accept_once("s", "request")
    assert fresh is True
    assert repeated_fresh is False
    assert repeated == admitted

    queued = store.apply(
        session_id="s", execution_id="runtime-execution", request_id="request",
        owner_instance="worker-1", state="queued",
    )
    assert queued.is_processing is True
    assert lifecycle.state("session", "s")["execution_state"]["executions"][
        "admission:request"
    ]["state"] == "claimed"
    settled = store.apply(
        session_id="s", execution_id="runtime-execution", request_id="request",
        owner_instance="worker-1", state="succeeded",
    )
    assert settled.is_processing is False


def test_unclaimed_admission_settles_only_before_runtime_claim(isolated_sessions) -> None:
    store = SessionExecutionStateStore()
    store.accept_once("s", "early-error")
    stopped = store.settle_unclaimed("s", "early-error")
    assert stopped is not None and stopped.state == "interrupted"
    assert stopped.is_processing is False
    assert store.settle_unclaimed("s", "early-error") is None

    store.accept_once("s", "active")
    running = store.apply(
        session_id="s", execution_id="execution", request_id="active",
        owner_instance="worker-1", state="running",
    )
    assert store.settle_unclaimed("s", "active") is None
    assert store.get("s").is_processing is True


def test_waiting_input_keeps_unfinished_fact_after_another_execution_ends(isolated_sessions) -> None:
    store = SessionExecutionStateStore()
    store.apply(session_id="s", execution_id="waiting", request_id="r1",
                owner_instance="worker-1", state="waiting_for_input")
    store.apply(session_id="s", execution_id="other", request_id="r2",
                owner_instance="worker-1", state="running")
    projection = store.apply(session_id="s", execution_id="other", request_id="r2",
                             owner_instance="worker-1", state="succeeded")
    assert projection.is_processing is False
    assert projection.has_unfinished is True


def test_confirmed_owner_exit_interrupts_only_its_unfinished_work(isolated_sessions) -> None:
    store = SessionExecutionStateStore()
    store.apply(session_id="s", execution_id="dead-running", request_id="r1",
                owner_instance="dead-worker", state="running", channel_id="web")
    store.apply(session_id="s", execution_id="dead-done", request_id="r2",
                owner_instance="dead-worker", state="succeeded", channel_id="web")
    before = store.apply(session_id="s", execution_id="live-running", request_id="r3",
                         owner_instance="live-worker", state="running", channel_id="im")
    assert store.get_with_owner_check("s", "live-worker")[1] is True

    recovered = store.reconcile_exited_owner("dead-worker")

    assert len(recovered) == 1
    assert recovered[0].channel_ids == ("web",)
    assert recovered[0].projection.revision == before.revision + 1
    assert recovered[0].projection.is_processing is True
    facts = lifecycle.state("session", "s")["execution_state"]["executions"]
    assert facts["dead-running"]["state"] == "interrupted"
    assert facts["dead-done"]["state"] == "succeeded"
    assert facts["live-running"]["state"] == "running"
    assert store.get_with_owner_check("s", "live-worker")[1] is False

    resource_revision = lifecycle.state("session", "s")["revision"]
    assert store.reconcile_exited_owner("dead-worker") == []
    assert lifecycle.state("session", "s")["revision"] == resource_revision
    with pytest.raises(StaleExecutionOwnerError):
        store.apply(session_id="s", execution_id="late", request_id="r4",
                    owner_instance="dead-worker", state="running")
    store.apply(session_id="s", execution_id="new", request_id="r5",
                owner_instance="new-worker", state="running")


def test_confirmed_owner_exit_settles_session_without_other_work(isolated_sessions) -> None:
    store = SessionExecutionStateStore()
    store.apply(session_id="s", execution_id="running", request_id="r",
                owner_instance="dead-worker", state="waiting_for_input", channel_id="web")

    recovered = store.reconcile_exited_owner("dead-worker")

    assert len(recovered) == 1
    projection = recovered[0].projection
    assert projection.is_processing is False
    assert projection.has_unfinished is False
    assert projection.state == "interrupted"
    assert SessionExecutionStateStore().get("s") == projection


def test_repeated_recovery_from_two_store_instances_commits_once(isolated_sessions) -> None:
    store = SessionExecutionStateStore()
    store.apply(session_id="s", execution_id="e", request_id="r",
                owner_instance="dead-worker", state="running", channel_id="web")

    with ThreadPoolExecutor(max_workers=2) as pool:
        recovered = list(pool.map(
            lambda _: SessionExecutionStateStore().reconcile_exited_owner("dead-worker"),
            range(2),
        ))

    assert sorted(len(result) for result in recovered) == [0, 1]
    assert store.get("s").revision == 2


def test_recovery_scans_each_enterprise_tenant_workspace(monkeypatch, tmp_path) -> None:
    import jiuwenswarm.enterprise as enterprise
    from jiuwenswarm.common import paths
    from jiuwenswarm.enterprise.tenant import tenant_paths
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

    monkeypatch.setattr(enterprise, "is_enterprise", lambda: True)
    monkeypatch.setattr(tenant_paths, "is_enterprise", lambda: True)
    monkeypatch.setattr(paths, "get_profile_data_dir", lambda: tmp_path / "profile")
    store = SessionExecutionStateStore()
    with TenantContext.scoped("tenant-a"):
        store.apply(session_id="same-id", execution_id="a", request_id="a",
                    owner_instance="dead-worker", state="running", channel_id="web")
    with TenantContext.scoped("tenant-b"):
        store.apply(session_id="same-id", execution_id="b", request_id="b",
                    owner_instance="dead-worker", state="running", channel_id="web")

    recovered = store.reconcile_exited_owner("dead-worker")

    assert len(recovered) == 2
    assert {item.tenant_key for item in recovered} == {"tenant-a", "tenant-b"}
    with TenantContext.scoped("tenant-a"):
        assert store.get("same-id").state == "interrupted"
    with TenantContext.scoped("tenant-b"):
        assert store.get("same-id").state == "interrupted"


def test_front_restart_settles_only_foreign_unclaimed_admissions(isolated_sessions) -> None:
    import os

    from jiuwenswarm.common.process_identity import read_process_identity

    store = SessionExecutionStateStore()
    current_boot = read_process_identity(os.getpid())
    abandoned, _ = store.accept_once("s", "stale-request", "web", owner_boot=12345.5)
    assert abandoned.is_processing is True
    store.accept_once("s", "live-request", "web", owner_boot=current_boot)

    recovered = store.reconcile_front_restart({"worker-1"})

    assert len(recovered) == 1
    projection = recovered[0].projection
    assert projection.state == "interrupted"
    assert projection.reason == "execution_not_started"
    # The current Front's in-flight admission keeps the session busy.
    assert projection.is_processing is True
    facts = lifecycle.state("session", "s")["execution_state"]["executions"]
    assert facts["admission:stale-request"]["state"] == "interrupted"
    assert facts["admission:live-request"]["state"] == "accepted"
    assert store.reconcile_front_restart({"worker-1"}) == []


def test_front_restart_interrupts_only_provably_dead_owners(isolated_sessions) -> None:
    import os

    from jiuwenswarm.common.process_identity import read_process_identity

    store = SessionExecutionStateStore()
    before = store.apply(
        session_id="s", execution_id="dead-work", request_id="r1",
        owner_instance="dead-worker", state="running", channel_id="web",
        owner_pid=4194304, owner_identity=99999.0,
    )
    store.apply(
        session_id="s", execution_id="live-work", request_id="r2",
        owner_instance="live-worker", state="running",
        owner_pid=os.getpid(), owner_identity=read_process_identity(os.getpid()),
    )
    store.apply(session_id="s", execution_id="unknown-work", request_id="r3",
                owner_instance="legacy-worker", state="running")
    # A same-request admission claimed by the runtime is not touched again.
    store.accept_once("s", "r1", owner_boot=1.0)
    store.apply(session_id="s", execution_id="runtime-claim", request_id="r1",
                owner_instance="dead-worker", state="queued")

    before_scan = store.get("s")
    recovered = store.reconcile_front_restart({"live-worker", "legacy-worker"})

    assert len(recovered) == 1
    assert recovered[0].projection.revision == before_scan.revision + 1
    facts = lifecycle.state("session", "s")["execution_state"]["executions"]
    assert facts["dead-work"]["state"] == "interrupted"
    assert facts["runtime-claim"]["state"] == "interrupted"
    assert facts["live-work"]["state"] == "running"
    assert facts["unknown-work"]["state"] == "running"
    assert facts["admission:r1"]["state"] == "claimed"
    with pytest.raises(StaleExecutionOwnerError):
        store.apply(session_id="s", execution_id="late", request_id="r4",
                    owner_instance="dead-worker", state="running")
    assert store.get("s").is_processing is True


def test_enterprise_front_restart_does_not_probe_foreign_pids(monkeypatch, tmp_path) -> None:
    import jiuwenswarm.enterprise as enterprise
    from jiuwenswarm.common import paths
    from jiuwenswarm.enterprise.tenant import tenant_paths
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

    monkeypatch.setattr(enterprise, "is_enterprise", lambda: True)
    monkeypatch.setattr(tenant_paths, "is_enterprise", lambda: True)
    monkeypatch.setattr(paths, "get_profile_data_dir", lambda: tmp_path / "profile")
    store = SessionExecutionStateStore()
    with TenantContext.scoped("tenant-a"):
        store.accept_once("same-id", "old-request", "web", owner_boot=777.0)
    with TenantContext.scoped("tenant-b"):
        store.apply(session_id="same-id", execution_id="ex", request_id="r",
                    owner_instance="foreign-worker", state="running",
                    owner_pid=4194304, owner_identity=123.0)

    def unexpected_probe(*args):
        pytest.fail("local PID observation cannot establish a foreign Worker exit")

    monkeypatch.setattr(store, "_owner_process_dead", unexpected_probe)
    assert store.reconcile_front_restart(set()) == []
    with TenantContext.scoped("tenant-a"):
        assert store.get("same-id").state == "accepted"
    with TenantContext.scoped("tenant-b"):
        assert store.get("same-id").state == "running"


def test_projection_owner_request_id_tracks_latest_committed_execution(isolated_sessions) -> None:
    store = SessionExecutionStateStore()
    assert store.projection_owner_request_id("s") is None

    store.apply(session_id="s", execution_id="e1", request_id="r1",
                owner_instance="worker-1", state="succeeded")
    assert store.projection_owner_request_id("s") == "r1"

    # 上一轮 succeeded 之后新轮派发返回：RUNNING 事实未提交前，投影仍属上一轮。
    store.apply(session_id="s", execution_id="e2", request_id="r2",
                owner_instance="worker-1", state="running")
    assert store.projection_owner_request_id("s") == "r2"

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Manual approval handoff across Worker boundaries."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from unittest.mock import Mock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime.session.model import NoControlTargetError
from jiuwenswarm.server import web_approval
from jiuwenswarm.server.execution_state import SessionExecutionStateStore
from jiuwenswarm.server.ipc.protocol import dump_agent_request, load_agent_request
from jiuwenswarm.server.runtime.session import lifecycle


@pytest.fixture
def paused(tmp_path, monkeypatch):
    monkeypatch.setattr(
        lifecycle, "get_agent_sessions_dir", lambda: tmp_path / "sessions"
    )
    monkeypatch.setattr(web_approval, "is_enterprise", lambda: True)
    identity = {
        "source": "permission_interrupt",
        "request_id": "call",
        "interrupt_id": "intr",
    }
    req = AgentRequest(
        request_id="root",
        channel_id="web",
        session_id="web_1",
        req_method=ReqMethod.CHAT_SEND,
        is_stream=True,
        params={"mode": "agent.work.normal", "work_mode": "work"},
    )
    store = SessionExecutionStateStore()
    fact = {
        "session_id": "web_1",
        "execution_id": "e",
        "request_id": "root",
        "owner_instance": "old",
        "channel_id": "web",
    }
    store.apply(**fact, state="running")
    payload = dict(identity, questions=[{"question": "allow once?"}], execution_id="e")
    web_approval.remember(req.session_id, web_approval.approval_entry(req, payload))
    store.apply(**fact, state="waiting_for_control")
    return (
        replace(
            req,
            request_id="answer",
            params=dict(
                req.params,
                **identity,
                query="",
                answers=[{"selected_options": ["本次允许"]}],
            ),
        ),
        store,
        fact,
    )


@pytest.mark.parametrize("live", [True, False])
def test_handoff_is_local_to_the_claiming_request(paused, live):
    request, store, _ = paused
    assert request.approval_handoff is None
    assert web_approval.claim(request, live=live) is (not live)
    assert request.approval_handoff == (None if live else ())
    projection = store.get(request.session_id)
    assert projection.state == ("waiting_for_control" if live else "interrupted")
    if not live:
        assert projection.reason == "worker_exited"
    assert replace(request).approval_handoff is None
    assert "approval_handoff" not in asdict(request)
    payload = dump_agent_request(request)
    assert "approval_handoff" not in payload
    payload["approval_handoff"] = [1, 2]
    assert load_agent_request(payload).approval_handoff is None


@pytest.mark.parametrize("retired", [False, True])
def test_restart_restores_exact_pause_and_only_one_tab_can_claim(paused, retired):
    req, store, _ = paused
    if retired:
        assert store.reconcile_exited_owner("old")
    snapshot = {"revision": store.get("web_1").revision}
    assert web_approval.restore_snapshot("web_1", snapshot, req)
    assert snapshot["execution_state"] == "waiting_for_control"
    (card,) = snapshot["dispatches"][0]["pending_interactions"]
    assert (card["execution_id"], card["request_id"], card["interrupt_id"]) == (
        "e",
        "call",
        "intr",
    )

    def submit(index):
        try:
            web_approval.claim(replace(req, request_id=str(index)), live=index % 2 == 0)
            return True
        except NoControlTargetError:
            return False

    with ThreadPoolExecutor(max_workers=6) as pool:
        assert sum(pool.map(submit, range(12))) == 1
    assert not web_approval.restore_snapshot("web_1", snapshot, req)


@pytest.mark.parametrize(
    "param",
    [
        {"request_id": "other"},
        {"interrupt_id": "other"},
        {"query": "new work"},
        {"mode": "agent.code.normal"},
    ],
)
def test_wrong_answer_leaves_original_card_actionable(paused, param):
    req, _, _ = paused
    with pytest.raises(NoControlTargetError):
        web_approval.claim(replace(req, params={**req.params, **param}), live=False)
    assert web_approval.claim(req, live=False)
    with pytest.raises(NoControlTargetError):
        web_approval.validate_checkpoint(
            req, [dict(req.params, interrupt_id="other")], Mock()
        )


@pytest.mark.parametrize("state", ["cancelled", "failed", "succeeded"])
def test_terminal_execution_never_reopens(paused, state):
    req, store, fact = paused
    revision = store.apply(**fact, state=state).revision
    assert not web_approval.restore_snapshot(
        req.session_id, {"revision": revision}, req
    )
    with pytest.raises(NoControlTargetError):
        web_approval.claim(req, live=False)


def test_personal_and_smart_permissions_keep_their_control_path(paused, monkeypatch):
    req, _, _ = paused
    smart = dict(req.params, answers=[{"card_id": "card"}])
    assert not web_approval.claim(replace(req, params=smart), live=False)
    monkeypatch.setattr(web_approval, "is_enterprise", lambda: False)
    assert not web_approval.claim(req, live=False)


def test_cross_user_and_stale_snapshots_are_refused(paused):
    req, store, _ = paused
    other = replace(req, user_id="other")
    revision = store.get("web_1").revision
    assert not web_approval.restore_snapshot("web_1", {"revision": revision}, other)
    assert not web_approval.restore_snapshot("web_1", {"revision": revision - 1}, req)
    with pytest.raises(NoControlTargetError):
        web_approval.claim(other, live=False)
    assert web_approval.claim(req, live=False)


def test_unpublished_card_cannot_override_a_pause_or_bypass_a_failed_claim(
    paused, monkeypatch
):
    request, _, _ = paused
    payload = dict(
        request.params,
        execution_id="e",
        interrupt_id="next",
        questions=[{"question": "allow?"}],
    )
    local = web_approval.approval_entry(request, payload)
    answer = replace(request, params=dict(request.params, interrupt_id="next"))
    with pytest.raises(NoControlTargetError):
        web_approval.claim(answer, live=True, local=local)
    assert not web_approval.claim(request, live=True)
    with monkeypatch.context() as fault:
        fault.setattr(
            lifecycle, "save_locked", Mock(side_effect=OSError("unavailable"))
        )
        with pytest.raises(OSError):
            web_approval.claim(answer, live=True, local=local)
    assert not web_approval.claim(answer, live=True, local=local)
    with pytest.raises(NoControlTargetError):
        web_approval.claim(answer, live=True, local=local)
    with pytest.raises(NoControlTargetError):
        web_approval.claim(answer, live=False, local=local)

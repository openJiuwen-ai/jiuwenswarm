"""Permanent ownership regressions for the optional public supplement decision.

Only the native worker is scripted. The real frozen snapshot, model stage
receipts, criterion store, supplement marker and first-party fixtures are used.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from jiuwenswarm.long_horizon.clarification import snapshot_workspace
from jiuwenswarm.long_horizon.clarification.budget import SideCallBudgetExhausted
from jiuwenswarm.long_horizon.clarification.model import PublicEvidenceUnavailable

from test_public_supplement import (
    CRITERION,
    ScriptedWorker,
    _bench_admission,
    frozen,  # noqa: F401 - imported as the first-party pytest fixture
    model_for,
    payload,
    unavailable,
)


def _stage_receipt(tmp_path, name="public-stage-public-verification-ac1-0001.json"):
    return json.loads((tmp_path / "model" / name).read_text())


@pytest.mark.parametrize("outcome", ["no_progress", "timeout"])
def test_fresh_attempt_outcome_survives_a_later_consumed_skip(frozen, tmp_path, outcome):
    """The first real attempt owns the decision; a second trigger is only a skip.

    The first synthesis opens the optional attempt with an unread-test artifact;
    the mandatory correction then returns structured unavailable. That second
    trigger finds the immutable opportunity already spent, so its supplement is
    skipped and the stage genuinely fails unavailable without rewriting the
    attempt's real result as ``consumed``.
    """
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    invalid = payload("python3 -m pytest tests/other.py")
    grep = ["src/api.py", "src/extra.py", "tests/test_api.py", "tests/other.py"]
    synthesis = [invalid, unavailable()]
    if outcome == "no_progress":
        worker = ScriptedWorker(
            workspace, synthesis=synthesis, supplement_reads=[],
            investigation_grep=grep,
        )
    else:
        worker = ScriptedWorker(
            workspace, synthesis=synthesis, supplement_reads=["src/extra.py"],
            investigation_grep=grep,
        )
        original_run = worker.run

        async def run(**kwargs):
            if "targeted evidence supplement" in kwargs["prompt"]:
                worker.calls.append({
                    "stage": kwargs["stage"], "prompt": kwargs["prompt"],
                    "session_id": kwargs["session_id"], "tool_policy": "configured",
                })
                raise TimeoutError("scripted optional supplement timeout")
            return await original_run(**kwargs)

        worker.run = run

    model = model_for(snapshot, worker, tmp_path / "model")
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model.generate_public_verification(
            "Verify value", acceptance_criteria=(CRITERION,)))

    assert model.public_supplement_decision("ac1", "generation") == outcome
    receipt = _stage_receipt(tmp_path)
    assert receipt["supplement_used"] is True
    assert receipt["supplement_attempts"] == 1
    assert receipt["supplement_new_files"] == 0
    assert receipt["supplement"]["delivered"] == []
    # Exactly one real optional dispatch; the later unavailable trigger is a
    # consumed skip. The two native syntheses are the rejected first reply and
    # the mandatory structured-unavailable correction.
    assert len([call for call in worker.calls
                if "targeted evidence supplement" in call["prompt"]]) == 1
    assert len([call for call in worker.calls
                if call["stage"] == "public-verification-ac1-synthesis"]) == 2
    assert [step["status"] for step in receipt["steps"]
            if step.get("phase") == "synthesis"] == ["rejected", "unavailable"]
    terminal_supplements = [
        step for step in receipt["steps"]
        if step.get("phase") == "supplement" and step.get("status") != "started"
    ]
    if outcome == "timeout":
        assert [(step["status"], step.get("reason")) for step in terminal_supplements] == [
            ("failed", "timeout"),
        ]
    else:
        assert [(step["status"], step.get("reason")) for step in terminal_supplements] == [
            ("no_progress", None),
        ]


def test_no_candidate_then_public_unavailable_stays_no_candidate(frozen, tmp_path):
    """A skipped trigger with no candidate is not rewritten by the terminal stop.

    The cited unread path was never discovered by a successful grep, so both the
    typed unread-reference trigger and the later structured-unavailable trigger
    have an empty frozen candidate set.
    """
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(
        workspace,
        synthesis=[payload("python3 -m pytest tests/other.py"), unavailable()],
        supplement_reads=[],
        investigation_grep=["src/api.py", "tests/test_api.py"],
    )
    model = model_for(snapshot, worker, tmp_path / "model")
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model.generate_public_verification(
            "Verify value", acceptance_criteria=(CRITERION,)))

    assert model.public_supplement_decision("ac1", "generation") == "no_candidate"
    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)
    receipt = _stage_receipt(tmp_path)
    assert receipt["supplement_used"] is False
    assert receipt["supplement_attempts"] == 0
    assert [step.get("reason") for step in receipt["steps"]
            if step.get("phase") == "supplement"] == ["no_candidate", "no_candidate"]


def test_prior_no_candidate_does_not_block_a_later_real_attempt(frozen, tmp_path):
    """A skip is not sticky: a later trigger may still record a valid attempt."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(
        workspace,
        synthesis=[
            payload("python3 -m pytest tests/hidden.py"),
            unavailable(),
            payload(),
        ],
        supplement_reads=["tests/other.py"],
        investigation_grep=["src/api.py", "tests/test_api.py", "tests/other.py"],
    )
    model = model_for(snapshot, worker, tmp_path / "model")
    value, _ = asyncio.run(model.generate_public_verification(
        "Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"

    assert model.public_supplement_decision("ac1", "generation") == "new_evidence"
    receipt = _stage_receipt(tmp_path)
    assert receipt["supplement_used"] is True
    assert receipt["supplement_attempts"] == 1
    assert receipt["supplement_new_files"] == 1
    # The first typed trigger had no candidate; the later unavailable trigger
    # dispatched the real attempt and its evidence reached the synthesis.
    assert [step.get("reason") for step in receipt["steps"]
            if step.get("phase") == "supplement" and step.get("status") == "skipped"] == [
        "no_candidate",
    ]


def test_attempt_terminal_unavailable_refines_its_own_new_evidence(frozen, tmp_path):
    """An attempt's own terminal result may refine its provisional value."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(
        workspace,
        synthesis=[payload("python3 -m pytest tests/other.py"), unavailable()],
        supplement_reads=["tests/other.py"],
        investigation_grep=["src/api.py", "tests/test_api.py", "tests/other.py"],
    )
    model = model_for(snapshot, worker, tmp_path / "model")
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model.generate_public_verification(
            "Verify value", acceptance_criteria=(CRITERION,)))

    assert model.public_supplement_decision("ac1", "generation") == "unavailable"
    receipt = _stage_receipt(tmp_path)
    assert receipt["supplement_used"] is True
    assert receipt["supplement_new_files"] == 1
    assert any(step.get("phase") == "supplement" and step.get("status") == "progressed"
               for step in receipt["steps"])


class _UnhashableStr(str):
    """A str subclass whose hash raises, proving the type check comes first."""

    def __hash__(self) -> int:
        raise TypeError("offline unhashable stop reason")


@pytest.mark.parametrize("mode", ["preflight", "after_dispatch"])
@pytest.mark.parametrize(
    "stop_reason",
    [
        pytest.param(["trial_budget_exhausted"], id="unhashable-list"),
        pytest.param(_UnhashableStr("trial_budget_exhausted"), id="str-subclass"),
    ],
)
def test_malformed_stop_reason_preserves_the_hard_stop(
    frozen, tmp_path, monkeypatch, mode, stop_reason,
):
    """Classification must not raise a TypeError over the authoritative stop.

    The first-party bench admission is kept intact; only its read-only
    ``raise_if_optional_stopped`` probe is fault-injected. ``preflight`` faults
    before dispatch and ``after_dispatch`` faults while handling the optional
    call's own local timeout.
    """
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(
        workspace,
        synthesis=[payload("python3 -m pytest tests/other.py"), payload()],
        supplement_reads=["tests/other.py"],
        investigation_grep=["src/api.py", "tests/test_api.py", "tests/other.py"],
    )
    original_run = worker.run

    async def run(**kwargs):
        if "targeted evidence supplement" in kwargs["prompt"]:
            worker.calls.append({
                "stage": kwargs["stage"], "prompt": kwargs["prompt"],
                "session_id": kwargs["session_id"], "tool_policy": "configured",
            })
            raise TimeoutError("scripted optional supplement timeout")
        return await original_run(**kwargs)

    worker.run = run
    _, inner, admission = _bench_admission(
        tmp_path, workspace, name=f"malformed-{mode}-{type(stop_reason).__name__}",
        max_role_calls=None,
    )
    error = SideCallBudgetExhausted("scripted malformed hard stop")
    error.stop_reason = stop_reason
    real_check = inner.raise_if_optional_stopped
    checks = 0

    def malformed_check(stage):
        nonlocal checks
        checks += 1
        if mode == "preflight" or checks > 1:
            raise error
        return real_check(stage)

    monkeypatch.setattr(inner, "raise_if_optional_stopped", malformed_check)
    model = model_for(
        snapshot, worker, tmp_path / "model", admission=admission,
        consumption_root=tmp_path / "consumption",
    )
    with pytest.raises(SideCallBudgetExhausted) as raised:
        asyncio.run(model.generate_public_verification(
            "Verify value", acceptance_criteria=(CRITERION,)))

    assert raised.value is error
    # The type proves only a budget stop; a malformed reason cannot prove the
    # more specific timeout label.
    assert model.public_supplement_decision("ac1", "generation") == "native_budget"


def test_supplement_decision_allowlists_do_not_drift():
    """The model's closed vocabulary and the public projection must agree.

    ``test_pair_stop_decisions_use_a_closed_allowlist`` already covers the pair
    stop mapping values; this guards the two frozensets themselves.
    """
    from jiuwenswarm.long_horizon.clarification import model as model_module
    from jiuwenswarm.lh.public_review import PUBLIC_SUPPLEMENT_DECISIONS

    assert model_module._PUBLIC_SUPPLEMENT_DECISIONS == PUBLIC_SUPPLEMENT_DECISIONS
    assert set(model_module._PAIR_STOP_DECISIONS.values()) <= PUBLIC_SUPPLEMENT_DECISIONS

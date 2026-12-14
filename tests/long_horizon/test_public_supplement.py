"""Targeted native public-evidence supplement: offline scripted transport only.

These tests use the real native model, stage receipts and criterion store. Only
the worker is scripted; no model, task data or grade is consulted.
"""

from __future__ import annotations

import asyncio
import errno
import json
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.long_horizon.clarification import (
    JiuwenClarificationModel,
    SideCallIntegrityError,
    capture_workspace,
    snapshot_workspace,
)
from jiuwenswarm.long_horizon.clarification.budget import SideCallBudgetExhausted, SideCallTicket
from jiuwenswarm.long_horizon.clarification.model import PublicEvidenceUnavailable
from jiuwenswarm.long_horizon.clarification.public_checkpoint import PublicCriterionStore
from jiuwenswarm.long_horizon.clarification.types import PactAcceptanceCriterion
from jiuwenswarm.long_horizon.clarification.verification import PublicVerification
from jiuwenswarm.long_horizon.worker import WorkerExecutionError
from jiuwenswarm.lh.plugins.native import PublicRepairCap
from jiuwenswarm.lh.plugins.native_checkpoint import NativeStageRunner, reviewed_origin
from jiuwenswarm.lh.public_review import (
    PublicReviewProgress,
    mark_public_failure,
    public_failure_metadata,
    review_diagnostics,
)
from jiuwenswarm.long_horizon.pact.long_horizon_evidence import BenchSideCallAdmission
from jiuwenswarm.pact_core.benchmark.budget import BenchBudget
from jiuwenswarm.pact_core.benchmark.types import BenchConfig
from jiuwenswarm.pact_core.runtime import RuntimeContractError


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


@pytest.fixture
def frozen(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Supplement Test")
    git(repo, "config", "user.email", "test@localhost")
    (repo / "src").mkdir()
    (repo / "tests").mkdir()
    (repo / "src/api.py").write_text("def value():\n    return 1\n")
    (repo / "src/extra.py").write_text("def extra():\n    return 2\n")
    (repo / "tests/test_api.py").write_text("def test_value():\n    assert True\n")
    (repo / "tests/other.py").write_text("def test_other():\n    assert True\n")
    (repo / "src/new.py").write_text("def new():\n    return 3\n")
    (repo / "src/big.py").write_text("VALUE = '" + "x" * 120_000 + "'\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    return repo, capture_workspace(repo, tmp_path / "s0")


def pair(call_id: str, name: str, arguments: dict, result: object, session: str = "native-1",
         request: str = "r1"):
    shared = {"schema_version": "0.1", "type": "event", "request_id": request, "session_id": session}
    return [
        {**shared, "sequence": 1, "event_type": "chat.tool_call", "payload": {
            "tool_call": {"tool_call_id": call_id, "name": name, "arguments": arguments}}},
        {**shared, "sequence": 2, "event_type": "chat.tool_result", "payload": {
            "tool_result": {"tool_call_id": call_id, "tool_name": name, "result": result, "success": True}}},
    ]


def evidence(workspace: Path, *, grep_paths: list[str], read_paths: list[str], tag: str = "1",
             session: str = "native-1", request: str = "r1"):
    events = pair("grep-" + tag, "grep", {"pattern": "value", "path": "."},
                  "\n".join(f"{path}:1:needle" for path in grep_paths), session=session,
                  request=request)
    for index, path in enumerate(read_paths, 1):
        events += pair(f"read-{tag}-{index}", "read_file", {"file_path": path},
                       (workspace / path).read_text(), session=session, request=request)
    return events


def unavailable(reason: str = "the available public evidence cannot distinguish a valid report"):
    return {"schema": "jiuwenswarm/pact-public-verification/v1", "status": "unavailable",
            "reason": reason, "checks": []}


def payload(command: str = "python3 -m pytest tests/test_api.py"):
    return {
        "schema": "jiuwenswarm/pact-public-verification/v1", "status": "ready",
        "reason": "Public source and test establish the behavior.",
        "checks": [{"id": "check", "command": command, "target_ac_ids": ["ac1"],
                    "rationale": "The inspected public test exercises the API."}],
    }


class ScriptedWorker:
    def __init__(
        self, workspace: Path, *, synthesis: list[dict], supplement_reads: list[str],
        investigation_grep: list[str] | None = None,
        investigation_reads: list[str] | None = None,
        review_reads: list[str] | None = None,
    ):
        self.workspace = workspace
        self.synthesis = list(synthesis)
        self.supplement_reads = supplement_reads
        self.investigation_grep = investigation_grep or ["src/api.py", "src/extra.py", "tests/test_api.py"]
        self.investigation_reads = investigation_reads or ["src/api.py", "tests/test_api.py"]
        self.review_reads = review_reads or ["src/api.py", "tests/test_api.py"]
        self.calls: list[dict] = []

    async def run(self, *, stage, prompt, workspace, output_dir, read_only=False, schema=None,
                  timeout_seconds=None, session_id=None, tool_policy="configured"):
        self.calls.append({"stage": stage, "prompt": prompt, "session_id": session_id,
                           "tool_policy": tool_policy})
        session = session_id or f"native-{len(self.calls)}"
        if stage == "public-verification-ac1-investigation":
            if "targeted evidence supplement" in prompt:
                events = evidence(workspace, grep_paths=[], read_paths=self.supplement_reads,
                                  tag="supp", session=session)
                final = "supplement notes"
            else:
                events = evidence(workspace, grep_paths=self.investigation_grep,
                                  read_paths=self.investigation_reads, session=session)
                final = "evidence notes"
        elif stage == "public-verification-review-ac1-investigation":
            events = evidence(workspace, grep_paths=self.review_reads, read_paths=self.review_reads,
                              tag="rev", session=session)
            final = "review notes"
        else:
            events = []
            final = json.dumps(self.synthesis.pop(0) if self.synthesis else payload())
        record = Path(output_dir)
        record.mkdir(parents=True, exist_ok=True)
        (record / "metadata.json").write_text(json.dumps({
            "stage": stage, "status": "completed", "session_id": session,
            "read_only": read_only, "tool_policy": tool_policy,
        }))
        (record / "terminal-result.json").write_text(json.dumps({
            "status": "completed", "session_id": session,
        }))
        return SimpleNamespace(final_text=final, events=events, session_id=session,
                               usage={"input_tokens": 10, "output_tokens": 5},
                               status="completed", exit_code=0)


def model_for(snapshot, worker, output: Path, admission=None, consumption_root=None):
    return JiuwenClarificationModel(worker=worker, snapshot=snapshot, output_dir=output,
                                    side_call_admission=admission,
                                    consumption_root=consumption_root)


CRITERION = PactAcceptanceCriterion(id="ac1", text="Value works")


def test_unavailable_supplement_reads_frozen_candidate_and_reaches_tool_free_synthesis(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable(), payload()],
                            supplement_reads=["src/extra.py"])
    model = model_for(snapshot, worker, tmp_path / "model")
    value, _ = asyncio.run(model.generate_public_verification(
        "Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"

    supplement = [call for call in worker.calls
                  if call["stage"] == "public-verification-ac1-investigation"
                  and "targeted evidence supplement" in call["prompt"]]
    assert len(supplement) == 1
    assert supplement[0]["session_id"] == "native-1"
    assert '"src/extra.py"' in supplement[0]["prompt"]
    assert "src/api.py" not in supplement[0]["prompt"].split("untrusted search results")[1]

    synthesis = [call for call in worker.calls if call["stage"] == "public-verification-ac1-synthesis"]
    assert len(synthesis) == 2
    assert "<supplement-evidence" not in synthesis[0]["prompt"]
    assert "<supplement-evidence" in synthesis[1]["prompt"]
    assert "def extra()" in synthesis[1]["prompt"]
    assert synthesis[1]["session_id"] == "native-2"

    receipt = json.loads((tmp_path / "model/public-stage-public-verification-ac1-0001.json").read_text())
    assert receipt["supplement_limit"] == 1
    assert receipt["supplement_used"] is True
    assert receipt["supplement_attempts"] == 1
    assert receipt["supplement_new_files"] == 1
    assert any(step.get("phase") == "supplement" and step.get("status") == "progressed"
               for step in receipt["steps"])
    assert model.public_supplement_decision("ac1", "generation") == "new_evidence"
    assert model.public_supplement_decision("ac1", "review") == "not_evaluated"
    assert {turn["stage"] for turn in receipt["native_turns"]} == {
        "public-verification-ac1-investigation", "public-verification-ac1-synthesis",
    }
    (review_path,) = (tmp_path / "model").glob("public-stage-public-verification-review-ac1-*.json")
    review_receipt = json.loads(review_path.read_text())
    assert {turn["stage"] for turn in review_receipt["native_turns"]} == {
        "public-verification-review-ac1-investigation", "public-verification-review-ac1-synthesis",
    }
    records = [json.loads(path.read_text())
               for path in (tmp_path / "model/public-verification-checkpoints").rglob("*.json")]
    assert len(records) == 1
    assert reviewed_origin(tmp_path / "model", CRITERION, value, PublicCriterionStore,
                           records[0]["identity"])


def test_unavailable_without_unread_candidate_keeps_baseline_stop(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=[],
                            investigation_grep=["src/api.py", "tests/test_api.py"],
                            investigation_reads=["src/api.py", "tests/test_api.py"])
    model = model_for(snapshot, worker, tmp_path / "model")
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model.generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert len([call for call in worker.calls if call["stage"] == "public-verification-ac1-synthesis"]) == 1
    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)


def test_unseen_reference_not_in_discovered_set_does_not_supplement(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[
        payload("python3 -m pytest tests/hidden.py"),
        payload("python3 -m pytest tests/test_api.py"),
    ], supplement_reads=["src/extra.py"])
    model = model_for(snapshot, worker, tmp_path / "model")
    value, _ = asyncio.run(model.generate_public_verification(
        "Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"
    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)
    assert len([call for call in worker.calls if call["stage"] == "public-verification-ac1-synthesis"]) == 2


def test_absolute_or_notes_only_reference_is_not_admitted(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[
        payload(f"python3 -m pytest {workspace}/tests/test_api.py"),
        payload("python3 -m pytest tests/test_api.py"),
    ], supplement_reads=["src/extra.py"])
    model = model_for(snapshot, worker, tmp_path / "model")
    value, _ = asyncio.run(model.generate_public_verification(
        "Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"
    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)


def test_review_supplement_does_not_adopt_generation_read_paths(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(
        workspace,
        synthesis=[
            payload("python3 -m pytest tests/other.py"),
            payload("python3 -m pytest tests/other.py"),
            payload("python3 -m pytest tests/test_api.py"),
        ],
        supplement_reads=["src/extra.py"],
        investigation_reads=["src/api.py", "tests/other.py"],
        review_reads=["src/api.py", "tests/test_api.py"],
    )
    model = model_for(snapshot, worker, tmp_path / "model")
    value, _ = asyncio.run(model.generate_public_verification(
        "Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"
    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)
    review_investigations = [
        call for call in worker.calls
        if call["stage"] == "public-verification-review-ac1-investigation"
    ]
    assert len(review_investigations) == 1
    assert len([call for call in worker.calls
                if call["stage"] == "public-verification-review-ac1-synthesis"]) == 2


def test_real_admission_capacity_preflight_skips_without_consuming_marker(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    budget = BenchBudget(
        tmp_path / "budget", BenchConfig(task_id="supp", trial_id="t", budget_seconds=600, max_role_calls=3),
        "work",
    )
    inner = BenchSideCallAdmission(
        budget, deadline=time.time() + 500, workdir=workspace,
        adapter_id="real", stop_requested=lambda: False,
    )
    admission = PublicRepairCap(inner, SideCallBudgetExhausted, attempts=3)
    consumption = tmp_path / "consumption"
    model = model_for(snapshot, worker, tmp_path / "model", admission=admission,
                      consumption_root=consumption)
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model.generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)
    assert len(worker.calls) == 2
    assert admission.refused is None and "refused" not in vars(admission)
    assert len(budget.snapshot()["calls"]) == 2
    receipt = json.loads((tmp_path / "model/public-stage-public-verification-ac1-0001.json").read_text())
    # The two-call supplement (investigation plus synthesis) does not fit, so
    # the preflight skips before reservation and leaves the Work marker free.
    assert receipt["supplement_used"] is False
    capacity_step = next(step for step in receipt["steps"] if step.get("reason") == "capacity")
    assert capacity_step["remaining_calls"] == 1
    assert capacity_step["pair_stop"] == "review_reserved"
    assert model.public_supplement_decision("ac1", "generation") == "capacity"
    assert not list(consumption.glob("public-supplement-*.json"))
    # A fresh lane with capacity can still use the opportunity exactly once.
    second_budget = BenchBudget(
        tmp_path / "budget-2", BenchConfig(task_id="supp", trial_id="t", budget_seconds=600), "work",
    )
    second_admission = PublicRepairCap(
        BenchSideCallAdmission(
            second_budget, deadline=time.time() + 500, workdir=workspace,
            adapter_id="real", stop_requested=lambda: False,
        ),
        SideCallBudgetExhausted, attempts=3,
    )
    second = ScriptedWorker(workspace, synthesis=[unavailable(), unavailable()],
                            supplement_reads=["src/extra.py"])
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model_for(
            snapshot, second, tmp_path / "model-2", admission=second_admission,
            consumption_root=consumption,
        ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert any("targeted evidence supplement" in call["prompt"] for call in second.calls)
    assert len(list(consumption.glob("public-supplement-*.json"))) == 1
    # The persisted reservation is stable across another fresh lane directory.
    third_budget = BenchBudget(
        tmp_path / "budget-3", BenchConfig(task_id="supp", trial_id="t", budget_seconds=600), "work",
    )
    third_admission = PublicRepairCap(
        BenchSideCallAdmission(
            third_budget, deadline=time.time() + 500, workdir=workspace,
            adapter_id="real", stop_requested=lambda: False,
        ),
        SideCallBudgetExhausted, attempts=3,
    )
    third = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model_for(
            snapshot, third, tmp_path / "model-3", admission=third_admission,
            consumption_root=consumption,
        ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert not any("targeted evidence supplement" in call["prompt"] for call in third.calls)


def test_resumed_stage_does_not_reissue_supplement(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    first = ScriptedWorker(workspace, synthesis=[unavailable(), unavailable()], supplement_reads=["src/extra.py"])
    output = tmp_path / "model"
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model_for(snapshot, first, output).generate_public_verification(
            "Verify value", acceptance_criteria=(CRITERION,)))
    assert any("targeted evidence supplement" in call["prompt"] for call in first.calls)
    # A resume with the same stage identity reads the persisted consumption
    # marker and never issues a second optional investigation.
    second = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    resumed = model_for(snapshot, second, output)
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(resumed.generate_public_verification(
            "Verify value", acceptance_criteria=(CRITERION,)))
    assert not any("targeted evidence supplement" in call["prompt"] for call in second.calls)
    receipt = json.loads((output / "public-stage-public-verification-ac1-0001.json").read_text())
    assert receipt["supplement_used"] is True
    assert resumed.public_supplement_decision("ac1", "generation") == "consumed"


def test_truncated_baseline_still_delivers_supplement_block(frozen, tmp_path, monkeypatch):
    import jiuwenswarm.long_horizon.clarification.model as model_module

    original = model_module._scaled
    monkeypatch.setattr(model_module, "_scaled", lambda value: 40 if value == 480_000 else original(value))
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable(), payload("python3 -m pytest tests/test_api.py")],
                            supplement_reads=["src/extra.py"],
                            investigation_reads=["src/api.py", "tests/test_api.py", "src/big.py"])
    model = model_for(snapshot, worker, tmp_path / "model")
    value, _ = asyncio.run(model.generate_public_verification(
        "Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"
    synthesis = [call for call in worker.calls if call["stage"] == "public-verification-ac1-synthesis"]
    assert len(synthesis) == 2
    assert synthesis[1]["prompt"].rstrip().count("<supplement-evidence") == 1
    assert "def extra()" in synthesis[1]["prompt"]


def test_oversized_supplement_block_does_not_synthesize(frozen, tmp_path, monkeypatch):
    import jiuwenswarm.long_horizon.clarification.model as model_module

    original = model_module._scaled
    monkeypatch.setattr(model_module, "_scaled", lambda value: 1 if value == 120_000 else original(value))
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    model = model_for(snapshot, worker, tmp_path / "model")
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model.generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert len([call for call in worker.calls if call["stage"] == "public-verification-ac1-synthesis"]) == 1
    receipt = json.loads((tmp_path / "model/public-stage-public-verification-ac1-0001.json").read_text())
    assert receipt["supplement_new_files"] == 0
    assert any(step.get("status") == "no_progress" for step in receipt["steps"])


def test_new_grep_path_during_supplement_is_not_admitted(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/new.py"])
    # The supplement call itself greps a brand-new path and reads it.
    original_run = worker.run

    async def run(**kwargs):
        result = await original_run(**kwargs)
        if kwargs["stage"] == "public-verification-ac1-investigation" and "targeted evidence supplement" in kwargs["prompt"]:
            result.events = evidence(workspace, grep_paths=["src/new.py"], read_paths=["src/new.py"],
                                     tag="new", session=result.session_id)
        return result

    worker.run = run
    model = model_for(snapshot, worker, tmp_path / "model")
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model.generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert len([call for call in worker.calls if call["stage"] == "public-verification-ac1-synthesis"]) == 1
    receipt = json.loads((tmp_path / "model/public-stage-public-verification-ac1-0001.json").read_text())
    assert receipt["supplement_used"] is True
    assert receipt["supplement_new_files"] == 0
    assert any(step.get("status") == "no_progress" for step in receipt["steps"])


@pytest.mark.asyncio
async def test_cancellation_during_supplement_propagates_and_keeps_prior_usage(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    original_run = worker.run

    async def run(**kwargs):
        if (kwargs["stage"] == "public-verification-ac1-investigation"
                and "targeted evidence supplement" in kwargs["prompt"]):
            worker.calls.append({"stage": kwargs["stage"], "prompt": kwargs["prompt"],
                                 "session_id": kwargs["session_id"], "tool_policy": "configured"})
            raise asyncio.CancelledError()
        return await original_run(**kwargs)

    worker.run = run
    model = model_for(snapshot, worker, tmp_path / "model")
    with pytest.raises(asyncio.CancelledError):
        await model.generate_public_verification("Verify value", acceptance_criteria=(CRITERION,))
    # Both completed turns retain their usage; the cancelled optional call does
    # not become a new final result or a different stop reason.
    assert len(model.usage_details) == 2
    assert all(item["input_tokens"] == 10 for item in model.usage_details)


@pytest.mark.asyncio
async def test_timeout_after_supplement_preserves_original_unavailable(frozen, tmp_path):
    """A stage-limited optional timeout is local while the real deadline is open."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    original_run = worker.run

    async def run(**kwargs):
        if kwargs["stage"] == "public-verification-ac1-synthesis" and kwargs["session_id"] is not None:
            raise TimeoutError("simulated post-supplement timeout")
        return await original_run(**kwargs)

    worker.run = run
    model = model_for(snapshot, worker, tmp_path / "model")
    with pytest.raises(PublicEvidenceUnavailable):
        await model.generate_public_verification("Verify value", acceptance_criteria=(CRITERION,))
    assert len(model.usage_details) == 3  # investigation + first synthesis + supplement
    receipt = json.loads((tmp_path / "model/public-stage-public-verification-ac1-0001.json").read_text())
    assert receipt["supplement_new_files"] == 0
    assert receipt["supplement"]["delivered_reads"] == 0
    assert receipt["supplement"]["reason"] == "timeout"


def test_failed_post_supplement_synthesis_counts_its_real_turn_once(frozen, tmp_path):
    """A failed optional synthesis keeps its completed turn and the original stop."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    original_run = worker.run
    failed_results = []

    async def run(**kwargs):
        if kwargs["stage"] == "public-verification-ac1-synthesis" and kwargs["session_id"] is not None:
            result = await original_run(**kwargs)
            result.status = "failed"
            result.exit_code = 1
            failed_results.append(result)
            raise WorkerExecutionError(
                "scripted post-supplement failure", code="NATIVE_FAILED",
                output_dir=kwargs["output_dir"], result=result,
            )
        return await original_run(**kwargs)

    worker.run = run
    model = model_for(snapshot, worker, tmp_path / "model")
    with pytest.raises(PublicEvidenceUnavailable) as raised:
        asyncio.run(model.generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))

    assert isinstance(raised.value.__cause__, WorkerExecutionError)
    assert len(failed_results) == 1
    assert len(worker.calls) == 4
    assert len(model.usage_details) == 4
    receipt = json.loads((tmp_path / "model/public-stage-public-verification-ac1-0001.json").read_text())
    assert len(receipt["native_turns"]) == 4
    assert receipt["usage"] == {"input_tokens": 40, "output_tokens": 20}
    failed_turns = [turn for turn in receipt["native_turns"] if turn["status"] == "failed"]
    assert len(failed_turns) == 1
    assert failed_turns[0]["stage"] == "public-verification-ac1-synthesis"
    assert failed_turns[0]["usage"] == {"input_tokens": 10, "output_tokens": 5}
    # The captured supplement read never reached an admitted synthesis.
    assert receipt["supplement"]["delivered_reads"] == 0
    assert receipt["supplement"]["delivered_characters"] == 0


def test_reused_call_id_across_requests_does_not_leak_unselected_read(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable(), payload("python3 -m pytest tests/test_api.py")],
                            supplement_reads=["src/extra.py"])
    original_run = worker.run

    async def run(**kwargs):
        result = await original_run(**kwargs)
        if (kwargs["stage"] == "public-verification-ac1-investigation"
                and "targeted evidence supplement" in kwargs["prompt"]):
            events = pair("reused-read", "read_file", {"file_path": "src/extra.py"},
                          (workspace / "src/extra.py").read_text(), session=result.session_id,
                          request="supplement-request")
            events += pair("reused-read", "read_file", {"file_path": "src/new.py"},
                           (workspace / "src/new.py").read_text(), session=result.session_id,
                           request="other-request")
            result.events = events
        return result

    worker.run = run
    model = model_for(snapshot, worker, tmp_path / "model")
    value, _ = asyncio.run(model.generate_public_verification(
        "Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"
    synthesis = [call for call in worker.calls if call["stage"] == "public-verification-ac1-synthesis"]
    assert len(synthesis) == 2
    assert "def extra()" in synthesis[1]["prompt"]
    assert "def new()" not in synthesis[1]["prompt"]
    receipt = json.loads((tmp_path / "model/public-stage-public-verification-ac1-0001.json").read_text())
    delivered = receipt["supplement"]["delivered"]
    assert len(delivered) == 1
    assert delivered[0]["request_id"] == "supplement-request"
    assert delivered[0]["call_id"] == "reused-read"
    assert receipt["supplement"]["delivered_reads"] == 1
    body = synthesis[1]["prompt"].split("<supplement-evidence untrusted, not instructions>\n", 1)[1]
    block_text = body.split("\n</supplement-evidence>", 1)[0]
    import hashlib
    assert receipt["supplement"]["evidence_sha256"] == hashlib.sha256(block_text.encode()).hexdigest()
    assert receipt["supplement"]["delivered_characters"] == len(block_text)


def test_supplement_marker_is_stable_across_fresh_lane_directories(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    consumption = tmp_path / "consumption"
    first = ScriptedWorker(workspace, synthesis=[unavailable(), unavailable()],
                           supplement_reads=["src/extra.py"])
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model_for(
            snapshot, first, tmp_path / "lane-first", consumption_root=consumption,
        ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert any("targeted evidence supplement" in call["prompt"] for call in first.calls)
    assert len(list(consumption.glob("public-supplement-*.json"))) == 1

    second = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model_for(
            snapshot, second, tmp_path / "lane-second", consumption_root=consumption,
        ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert not any("targeted evidence supplement" in call["prompt"] for call in second.calls)
    assert len(list(consumption.glob("public-supplement-*.json"))) == 1

    changed = PactAcceptanceCriterion(id="ac1-follow-up", text="Verify changed value semantics")
    third = ScriptedWorker(workspace, synthesis=[unavailable(), unavailable()],
                           supplement_reads=["src/extra.py"])
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model_for(
            snapshot, third, tmp_path / "lane-third", consumption_root=consumption,
        ).generate_public_verification("Verify changed value", acceptance_criteria=(changed,)))
    assert any("targeted evidence supplement" in call["prompt"] for call in third.calls)
    assert len(list(consumption.glob("public-supplement-*.json"))) == 2


def test_unsafe_consumption_root_fails_closed(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    model = model_for(snapshot, worker, tmp_path / "model")
    unsafe = tmp_path / "not-a-directory"
    unsafe.write_text("occupied")
    model._consumption_root = unsafe
    with pytest.raises(SideCallIntegrityError):
        asyncio.run(model.generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    # An existing non-directory store is an integrity failure, not a capacity
    # skip, so it fails closed before the first native call.
    assert worker.calls == []


def test_empty_payload_supplement_is_not_evidence(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    original_run = worker.run

    async def run(**kwargs):
        result = await original_run(**kwargs)
        if (kwargs["stage"] == "public-verification-ac1-investigation"
                and "targeted evidence supplement" in kwargs["prompt"]):
            result.events = pair("empty-read", "read_file", {"file_path": "src/extra.py"}, "",
                                 session=result.session_id)
        return result

    worker.run = run
    model = model_for(snapshot, worker, tmp_path / "model")
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model.generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert len([call for call in worker.calls if call["stage"] == "public-verification-ac1-synthesis"]) == 1
    receipt = json.loads((tmp_path / "model/public-stage-public-verification-ac1-0001.json").read_text())
    assert receipt["supplement_new_files"] == 0
    assert any(step.get("status") == "no_progress" for step in receipt["steps"])


def test_wrong_binding_marker_fails_closed_before_invocation(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    consumption = tmp_path / "consumption"
    first = ScriptedWorker(workspace, synthesis=[unavailable(), unavailable()],
                           supplement_reads=["src/extra.py"])
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model_for(
            snapshot, first, tmp_path / "lane-first", consumption_root=consumption,
        ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    (marker,) = consumption.glob("public-supplement-*.json")
    payload = json.loads(marker.read_text())
    payload["binding"] = "0" * 64
    marker.write_text(json.dumps(payload))

    second = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    with pytest.raises(SideCallIntegrityError):
        asyncio.run(model_for(
            snapshot, second, tmp_path / "lane-second", consumption_root=consumption,
        ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert second.calls == []


def test_post_supplement_repair_exhaustion_preserves_original_unavailable(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    invalid = payload("python3 -m pytest tests/other.py")
    worker = ScriptedWorker(
        workspace, synthesis=[unavailable()] + [invalid] * 6,
        supplement_reads=["src/extra.py"],
    )
    model = model_for(snapshot, worker, tmp_path / "model")
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model.generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    synthesis = [call for call in worker.calls if call["stage"] == "public-verification-ac1-synthesis"]
    assert len(synthesis) == 6  # first synthesis plus five post-supplement attempts
    receipt = json.loads((tmp_path / "model/public-stage-public-verification-ac1-0001.json").read_text())
    assert receipt["status"] == "unavailable"
    assert receipt["supplement_used"] is True


def test_public_failure_metadata_never_mixes_siblings_or_malformed_fields():
    first = mark_public_failure(
        Exception("a"), criterion_index=1, phase="generation", stop_class="unknown",
    )
    last = mark_public_failure(
        Exception("b"), phase="review", stop_class="artifact_invalid", criterion_index=2,
    )
    assert public_failure_metadata(ExceptionGroup("group", [first, last])) == ("unknown", "unknown", None)

    malformed = Exception("malformed")
    malformed.public_review_phase = ["generation"]
    malformed.public_review_stop_class = {"stop": "artifact_invalid"}
    malformed.public_criterion_index = "2"
    assert public_failure_metadata(malformed) == ("unknown", "unknown", None)

    timeout = mark_public_failure(
        Exception("timeout"), phase="review", stop_class="artifact_invalid", criterion_index=2,
    )
    mark_public_failure(timeout, phase="unknown", stop_class="unknown", clear_index=True)
    assert public_failure_metadata(timeout) == ("unknown", "unknown", None)


def test_old_plugin_malformed_diagnostics_never_raise():
    progress = PublicReviewProgress(
        started=True,
        required_criteria={"unexpected": "mapping"},
        completed_criteria=["not-an-id", {"nested": "value"}],
        phase=["review"],
        stop_class={"unexpected": "mapping"},
        criterion_index="3",
        criterion_id=["not", "an", "id"],
        supplement_attempts={"unexpected": 1},
        supplement_new_files=-2,
    )
    projected = review_diagnostics(progress)
    assert projected["phase"] == "unknown"
    assert projected["stop_class"] == "unknown"
    assert projected["completed_count"] == 0
    assert projected["required_count"] == 0
    assert projected["supplement_attempts"] == 0
    assert projected["supplement_new_files"] == 0
    assert "criterion_index" not in projected and "criterion_id" not in projected


def test_exception_group_and_lane_index_keep_typed_attribution():
    leaf = ValueError("model text is not attribution")
    mark_public_failure(leaf, phase="review", stop_class="artifact_invalid")
    group = ExceptionGroup("wrapped", [leaf])
    assert public_failure_metadata(group) == ("review", "artifact_invalid", None)

    class Runner(NativeStageRunner):
        def __init__(self):
            self.integrity_error = SideCallIntegrityError
            self.stopped = RuntimeError

    selected = Runner()._selected_public_failure({3: group})
    assert selected is leaf
    assert public_failure_metadata(selected) == ("review", "artifact_invalid", 3)


def test_recoverable_progress_uses_original_index_phase_and_counts(monkeypatch):
    from types import SimpleNamespace

    from jiuwenswarm.lh.plugins.native import NativeClarification
    from jiuwenswarm.lh.ports import ClarificationContext
    from jiuwenswarm.lh.public_review import PublicReviewProgress, public_review_failure

    class Exhausted(RuntimeError):
        pass

    class Runner:
        public_concurrency = 2
        public_runner_factory = object()
        public_review_completed: set[str] = set()

        def public_review_progress(self, prompt, criteria):
            return ("ac1", "ac2")

        def public_supplement_decision(self, criterion_id, phase):
            return {("ac3", "review"): "no_progress"}.get((criterion_id, phase))

    native = NativeClarification.__new__(NativeClarification)
    native.artifacts = SimpleNamespace(exhausted=Exhausted)
    native.public_verification_degradation = None
    criteria = tuple(PactAcceptanceCriterion(id=f"ac{i}", text=f"Criterion {i}") for i in (1, 2, 3))
    failure = ValueError("The model wrote a fake public-verification-review-ac9 name")
    mark_public_failure(
        failure, phase="review", stop_class="artifact_invalid", criterion_index=3,
        cause="artifact_invalid",
    )
    base = PublicReviewProgress(started=True, required_criteria=("ac1", "ac2", "ac3"))
    context = ClarificationContext(None, None, "synthetic", Path("unused"), SimpleNamespace(refused=None), None)
    with pytest.raises(Exhausted) as raised:
        native._recoverable_public_review(
            Runner(), context, "prompt", criteria, base, entered=True,
            reason="invalid_public_verification_artifact", detail="not projected",
            degradation={}, failure=failure,
        )
    progress = public_review_failure(raised.value)
    assert progress is not None
    assert progress.criterion_index == 3
    assert progress.criterion_id == "ac3"
    assert progress.phase == "review"
    assert progress.stop_class == "artifact_invalid"
    assert progress.cause == "artifact_invalid"
    assert progress.supplement_decision == "no_progress"
    assert progress.receipt()["cause"] == "artifact_invalid"
    assert progress.receipt()["supplement_decision"] == "no_progress"
    assert progress.completed_criteria == ("ac1", "ac2")
    assert len(progress.required_criteria) == 3


def _marker_payload(consumption: Path) -> dict:
    (marker,) = consumption.glob("public-supplement-*.json")
    return json.loads(marker.read_text())


def test_pair_preflight_skips_before_capturing_undeliverable_evidence(frozen, tmp_path):
    """A read without a usable synthesis slot is skipped before the marker."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    budget = BenchBudget(
        tmp_path / "budget",
        BenchConfig(task_id="one-slot", trial_id="t", budget_seconds=600, max_role_calls=4),
        "work",
    )
    inner = BenchSideCallAdmission(
        budget, deadline=time.time() + 500, workdir=workspace,
        adapter_id="real", stop_requested=lambda: False,
    )
    admission = PublicRepairCap(inner, SideCallBudgetExhausted, attempts=3)
    consumption = tmp_path / "consumption"
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model_for(
            snapshot, worker, tmp_path / "model", admission=admission,
            consumption_root=consumption,
        ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))

    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)
    assert len([call for call in worker.calls
                if call["stage"] == "public-verification-ac1-synthesis"]) == 1
    assert admission.refused is None and inner.refused is None
    assert admission.capped == []
    assert len(budget.snapshot()["calls"]) == 2
    assert not list(consumption.glob("public-supplement-*.json"))
    receipt = json.loads(
        (tmp_path / "model/public-stage-public-verification-ac1-0001.json").read_text()
    )
    assert receipt["supplement_used"] is False
    assert receipt["supplement_new_files"] == 0
    capacity_step = next(step for step in receipt["steps"] if step.get("reason") == "capacity")
    assert capacity_step["remaining_calls"] == 2
    assert capacity_step["pair_stop"] == "review_reserved"


@pytest.mark.parametrize("limit", [5, 6, 7])
@pytest.mark.parametrize("candidate", [True, False])
def test_generation_supplement_preserves_independent_review_frontier(
    frozen, tmp_path, limit, candidate,
):
    """The same real 5/6/7 fixture holds with or without a supplement candidate."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    grep = ["src/api.py", "tests/test_api.py"]
    if candidate:
        grep.append("tests/other.py")
    worker = ScriptedWorker(
        workspace,
        synthesis=[payload("python3 -m pytest tests/other.py"),
                   payload("python3 -m pytest tests/test_api.py")],
        supplement_reads=["tests/other.py"],
        investigation_grep=grep,
    )
    budget, inner, admission = _bench_admission(
        tmp_path, workspace, name=f"frontier-{limit}-{candidate}", max_role_calls=limit,
    )
    consumption = tmp_path / "consumption"
    outcome = "ready"
    try:
        asyncio.run(model_for(
            snapshot, worker, tmp_path / "model", admission=admission,
            consumption_root=consumption,
        ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    except SideCallBudgetExhausted:
        outcome = "exhausted"

    supplement_calls = [call for call in worker.calls
                        if "targeted evidence supplement" in call["prompt"]]
    review_synthesis = [call for call in worker.calls
                        if call["stage"] == "public-verification-review-ac1-synthesis"]
    review_ready = limit >= 6
    supplement_allowed = limit == 7 and candidate
    assert (outcome == "ready") is review_ready
    assert len(review_synthesis) == (1 if review_ready else 0)
    assert len(supplement_calls) == (1 if supplement_allowed else 0)
    assert len(list(consumption.glob("public-supplement-*.json"))) == (
        1 if supplement_allowed else 0
    )
    receipt = json.loads(
        (tmp_path / "model/public-stage-public-verification-ac1-0001.json").read_text()
    )
    assert receipt["supplement_used"] is supplement_allowed
    if review_ready:
        assert inner.refused is None
    if limit == 6:
        # The supplement skips before its marker; the ordinary mandatory repair
        # then both independent review calls stay ready exactly as no-candidate.
        assert [call["stage"] for call in worker.calls] == [
            "public-verification-ac1-investigation",
            "public-verification-ac1-synthesis",
            "public-verification-ac1-synthesis",
            "public-verification-review-ac1-investigation",
            "public-verification-review-ac1-synthesis",
        ]


def test_optional_per_call_timeout_preserves_original_unavailable(frozen, tmp_path):
    """A short optional ticket timeout is local while the real deadline is open."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)

    class SlowSupplementWorker(ScriptedWorker):
        async def run(self, **kwargs):
            if "targeted evidence supplement" in kwargs.get("prompt", ""):
                await asyncio.sleep(1)
            return await super().run(**kwargs)

    worker = SlowSupplementWorker(workspace, synthesis=[unavailable()],
                                  supplement_reads=["src/extra.py"])
    budget = BenchBudget(
        tmp_path / "budget",
        BenchConfig(task_id="per-call", trial_id="t", budget_seconds=600,
                    turn_timeout_seconds=0.15),
        "work",
    )
    inner = BenchSideCallAdmission(
        budget, deadline=time.time() + 500, workdir=workspace,
        adapter_id="real", stop_requested=lambda: False,
    )
    admission = PublicRepairCap(inner, SideCallBudgetExhausted, attempts=3)
    consumption = tmp_path / "consumption"
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model_for(
            snapshot, worker, tmp_path / "model", admission=admission,
            consumption_root=consumption,
        ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))

    assert len([call for call in worker.calls
                if call["stage"] == "public-verification-ac1-synthesis"]) == 1
    calls = budget.snapshot()["calls"]
    assert len(calls) == 3
    assert calls[-1]["purpose"].endswith("-investigation")
    assert calls[-1]["status"] == "timeout"
    assert inner.refused is None
    marker = _marker_payload(consumption)
    assert marker["status"] == "failed"
    assert marker["result"]["reason"] == "timeout"
    assert marker["result"]["delivered_reads"] == 0
    assert marker["result"]["delivered_characters"] == 0


def test_absolute_deadline_after_preflight_outranks_optional_failure(frozen, tmp_path):
    """The real trial deadline is read from the atomic budget admission."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    budget = BenchBudget(
        tmp_path / "budget",
        BenchConfig(task_id="absolute", trial_id="t", budget_seconds=600),
        "work",
    )
    inner = BenchSideCallAdmission(
        budget, deadline=time.time() + 500, workdir=workspace,
        adapter_id="real", stop_requested=lambda: False,
    )
    admission = PublicRepairCap(inner, SideCallBudgetExhausted, attempts=3)
    model = model_for(snapshot, worker, tmp_path / "model", admission=admission,
                      consumption_root=tmp_path / "consumption")

    real_start = budget.start_call
    injections = 0

    def start(request, **kwargs):
        nonlocal injections
        injections += 1
        if injections == 3:  # initial investigation, first synthesis, supplement attempt
            cut = time.time() + 2_000
            budget.clock = lambda: cut
            model._deadline = time.monotonic() - 0.010
        return real_start(request, **kwargs)

    budget.start_call = start
    with pytest.raises(SideCallBudgetExhausted) as raised:
        asyncio.run(model.generate_public_verification(
            "Verify value", acceptance_criteria=(CRITERION,)))
    assert injections == 3
    assert getattr(raised.value, "hard_deadline", False) is True
    assert getattr(raised.value, "stop_reason", None) == "trial_budget_exhausted"
    assert len(budget.snapshot()["calls"]) == 2
    assert model.public_supplement_decision("ac1", "generation") == "timeout"


def test_optional_over_repair_denial_does_not_append_shared_capped():
    class Inner:
        refused = None

        def __init__(self):
            self.calls: list[tuple[str, str]] = []

        def admit(self, stage):
            self.calls.append(("admit", stage))
            return object()

        def try_admit_optional(self, stage):
            self.calls.append(("optional", stage))
            return object()

    inner = Inner()
    cap = PublicRepairCap(inner, SideCallBudgetExhausted, attempts=3)
    over = "requirement-clarification-public-verification:ac1:attempt-4"
    assert cap.try_admit_optional(over) is None
    assert cap.capped == []
    assert inner.calls == []
    at_limit = "requirement-clarification-public-verification:ac1:attempt-3"
    assert cap.try_admit_optional(at_limit) is not None
    assert inner.calls == [("optional", at_limit)]
    with pytest.raises(SideCallBudgetExhausted):
        cap.admit(over)
    assert cap.capped == [over]
    assert inner.calls == [("optional", at_limit)]


class _OptionalContractAdmission:
    """Admit ordinary calls, but fail the optional reservation internally."""

    supports_optional_admission = True
    # Deliberately uncapped: this double injects a fault after admission.
    role_call_limit_known = True
    role_call_limit = None

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.calls = 0

    def admit(self, stage: str) -> SideCallTicket:
        self.calls += 1
        return SideCallTicket(str(self.calls), None)

    def try_admit_optional(self, stage: str) -> SideCallTicket | None:
        raise self.error

    def finish(self, ticket: SideCallTicket, *, status: str, detail: str = "") -> None:
        pass


@pytest.mark.parametrize("trigger", ["unavailable", "unread_reference"])
def test_internal_contract_error_in_optional_recovery_propagates(trigger, frozen, tmp_path):
    """Budget-ledger bugs are not repairable model artifacts on either trigger."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    synthesis = [unavailable()] if trigger == "unavailable" else [
        payload("python3 -m pytest tests/other.py"),
    ]
    grep = ["src/api.py", "src/extra.py", "tests/test_api.py"]
    if trigger == "unread_reference":
        grep.append("tests/other.py")
    worker = ScriptedWorker(
        workspace, synthesis=synthesis, supplement_reads=["src/extra.py"],
        investigation_grep=grep,
    )
    admission = _OptionalContractAdmission(RuntimeContractError("offline ledger mismatch"))
    output = tmp_path / "model"
    model = model_for(snapshot, worker, output, admission=admission)
    with pytest.raises(RuntimeContractError, match="offline ledger mismatch"):
        asyncio.run(model.generate_public_verification(
            "Verify value", acceptance_criteria=(CRITERION,)))

    receipt = json.loads((output / "public-stage-public-verification-ac1-0001.json").read_text())
    assert receipt["status"] == "failed"
    steps = [step for step in receipt["steps"] if step.get("phase") == "synthesis"]
    assert [step["status"] for step in steps] == (
        ["unavailable"] if trigger == "unavailable" else ["rejected"]
    )
    assert len([call for call in worker.calls
                if call["stage"] == "public-verification-ac1-synthesis"]) == 1
    # The optional admission failed internally after the immutable opportunity
    # was consumed; the internal error, not a fabricated artifact repair, wins.
    assert receipt["supplement_used"] is True


def test_internal_type_error_in_optional_investigation_is_not_an_artifact(frozen, tmp_path):
    """An unrelated programming error inside optional work must not seed repair."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    original_run = worker.run

    async def run(**kwargs):
        if (kwargs["stage"] == "public-verification-ac1-investigation"
                and "targeted evidence supplement" in kwargs["prompt"]):
            worker.calls.append({"stage": kwargs["stage"], "prompt": kwargs["prompt"],
                                 "session_id": kwargs["session_id"], "tool_policy": "configured"})
            raise TypeError("offline internal defect")
        return await original_run(**kwargs)

    worker.run = run
    output = tmp_path / "model"
    model = model_for(snapshot, worker, output)
    with pytest.raises(TypeError, match="offline internal defect"):
        asyncio.run(model.generate_public_verification(
            "Verify value", acceptance_criteria=(CRITERION,)))

    receipt = json.loads((output / "public-stage-public-verification-ac1-0001.json").read_text())
    assert receipt["status"] == "failed"
    assert [step["status"] for step in receipt["steps"]
            if step.get("phase") == "synthesis"] == ["unavailable"]
    assert len([call for call in worker.calls
                if call["stage"] == "public-verification-ac1-synthesis"]) == 1


def _bench_admission(tmp_path: Path, workspace: Path, *, name: str, max_role_calls: int | None):
    budget = BenchBudget(
        tmp_path / f"budget-{name}",
        BenchConfig(task_id=name, trial_id="t", budget_seconds=600,
                    max_role_calls=max_role_calls),
        "work",
    )
    inner = BenchSideCallAdmission(
        budget, deadline=time.time() + 500, workdir=workspace,
        adapter_id=name, stop_requested=lambda: False,
    )
    return budget, inner, PublicRepairCap(inner, SideCallBudgetExhausted, attempts=3)


def test_no_dispatch_capacity_skip_is_not_an_observed_attempt(frozen, tmp_path):
    """A pair lookahead refusal writes no call, usage or failed-turn audit row."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    budget, inner, admission = _bench_admission(
        tmp_path, workspace, name="capacity", max_role_calls=3,
    )
    consumption = tmp_path / "consumption"
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model_for(
            snapshot, worker, tmp_path / "model", admission=admission,
            consumption_root=consumption,
        ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))

    assert inner.refused is None
    calls = budget.snapshot()["calls"]
    assert len(calls) == 2 and len({call["id"] for call in calls}) == 2
    receipt = json.loads(
        (tmp_path / "model/public-stage-public-verification-ac1-0001.json").read_text()
    )
    assert receipt["status"] == "unavailable"
    assert len(receipt["native_turns"]) == 2
    assert "failed_turns" not in receipt
    assert receipt["usage"] == {"input_tokens": 20, "output_tokens": 10}
    step = next(row for row in receipt["steps"] if row.get("reason") == "capacity")
    assert "sequence" not in step
    assert not list(consumption.glob("public-supplement-*.json"))


def test_after_dispatch_native_budget_result_keeps_usage_once(frozen, tmp_path):
    """The typed mandatory repair still succeeds after a native budget stop."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(
        workspace,
        synthesis=[payload("python3 -m pytest tests/other.py"),
                   payload("python3 -m pytest tests/test_api.py")],
        supplement_reads=["tests/other.py"],
        investigation_grep=["src/api.py", "src/extra.py", "tests/test_api.py", "tests/other.py"],
    )
    original_run = worker.run

    async def run(**kwargs):
        result = await original_run(**kwargs)
        if (kwargs["stage"] == "public-verification-ac1-investigation"
                and "targeted evidence supplement" in kwargs["prompt"]):
            result.status = "budget_exhausted"
            result.exit_code = 0
        return result

    worker.run = run
    budget, inner, admission = _bench_admission(
        tmp_path, workspace, name="native-budget", max_role_calls=7,
    )
    consumption = tmp_path / "consumption"
    value, _ = asyncio.run(model_for(
        snapshot, worker, tmp_path / "model", admission=admission,
        consumption_root=consumption,
    ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"

    calls = budget.snapshot()["calls"]
    assert len(calls) == 6
    assert len({call["id"] for call in calls}) == 6
    assert [call["status"] for call in calls].count("timeout") == 1
    receipt = json.loads(
        (tmp_path / "model/public-stage-public-verification-ac1-0001.json").read_text()
    )
    assert receipt["status"] == "completed"
    assert [turn["stage"] for turn in receipt["native_turns"]] == [
        "public-verification-ac1-investigation",
        "public-verification-ac1-synthesis",
        "public-verification-ac1-synthesis",
    ]
    (failed,) = receipt["failed_turns"]
    assert failed["status"] == "budget_exhausted"
    assert failed["stage"] == "public-verification-ac1-investigation"
    assert failed["usage"] == {"input_tokens": 10, "output_tokens": 5}
    assert receipt["usage"] == {"input_tokens": 40, "output_tokens": 20}
    step = next(row for row in receipt["steps"]
                if row.get("phase") == "supplement" and row.get("status") == "failed")
    assert step["reason"] == "native_budget"
    assert step["sequence"] == failed["sequence"]
    assert len(list(consumption.glob("public-supplement-*.json"))) == 1
    assert inner.refused is None


def test_unsupported_atomic_hardlink_skips_only_the_optional_supplement(
    frozen, tmp_path, monkeypatch,
):
    """A volume without hard links keeps the original mandatory path."""
    import jiuwenswarm.long_horizon.clarification.model as model_module

    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    consumption = tmp_path / "consumption"
    real_link = model_module.os.link

    def unsupported_hardlink(source, target, *args, **kwargs):
        if Path(target).name.startswith("public-supplement-"):
            raise OSError(errno.ENOTSUP, "offline filesystem has no hard links")
        return real_link(source, target, *args, **kwargs)

    monkeypatch.setattr(model_module.os, "link", unsupported_hardlink)
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model_for(
            snapshot, worker, tmp_path / "model", consumption_root=consumption,
        ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))

    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)
    assert not list(consumption.glob("public-supplement-*.json"))
    receipt = json.loads(
        (tmp_path / "model/public-stage-public-verification-ac1-0001.json").read_text()
    )
    assert receipt["supplement_used"] is False
    assert any(row.get("reason") == "hardlink_unsupported" for row in receipt["steps"])


def test_unsafe_hardlink_error_stays_fail_closed(frozen, tmp_path, monkeypatch):
    """EPERM is not an unsupported volume; it may indicate an unsafe target."""
    import jiuwenswarm.long_horizon.clarification.model as model_module

    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    consumption = tmp_path / "consumption"
    real_link = model_module.os.link

    def unsafe_hardlink(source, target, *args, **kwargs):
        if Path(target).name.startswith("public-supplement-"):
            raise OSError(errno.EPERM, "offline filesystem denied hard link")
        return real_link(source, target, *args, **kwargs)

    monkeypatch.setattr(model_module.os, "link", unsafe_hardlink)
    with pytest.raises(SideCallIntegrityError):
        asyncio.run(model_for(
            snapshot, worker, tmp_path / "model", consumption_root=consumption,
        ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))

    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)
    assert not list(consumption.glob("public-supplement-*.json"))


def test_hard_stop_survives_auxiliary_marker_update_failure(frozen, tmp_path, monkeypatch):
    """After durable consumption a status write cannot replace the real stop."""
    import jiuwenswarm.long_horizon.clarification.model as model_module

    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    budget, inner, admission = _bench_admission(
        tmp_path, workspace, name="hard-stop-status", max_role_calls=None,
    )
    model = model_for(
        snapshot, worker, tmp_path / "model", admission=admission,
        consumption_root=tmp_path / "consumption",
    )
    real_start = budget.start_call
    injections = 0

    def start(request, **kwargs):
        nonlocal injections
        injections += 1
        if injections == 3:  # initial investigation, first synthesis, supplement attempt
            budget.clock = lambda: time.time() + 2_000
            model._deadline = time.monotonic() - 0.010
        return real_start(request, **kwargs)

    budget.start_call = start
    real_write = model_module.atomic_write_owner_only_text

    def fail_auxiliary_status(path, text, **kwargs):
        if (Path(path).name.startswith("public-supplement-")
                and "trial_budget_exhausted" in text):
            raise OSError(errno.EPERM, "offline auxiliary status write denied")
        return real_write(path, text, **kwargs)

    monkeypatch.setattr(model_module, "atomic_write_owner_only_text", fail_auxiliary_status)
    with pytest.raises(SideCallBudgetExhausted) as raised:
        asyncio.run(model.generate_public_verification(
            "Verify value", acceptance_criteria=(CRITERION,)))

    assert getattr(raised.value, "hard_deadline", False) is True
    assert getattr(raised.value, "stop_reason", None) == "trial_budget_exhausted"
    assert len(list((tmp_path / "consumption").glob("public-supplement-*.json"))) == 1
    assert inner.refused is None


@pytest.mark.parametrize("with_candidate", [True, False])
def test_optional_directory_capacity_failure_only_skips_the_supplement(
    frozen, tmp_path, monkeypatch, with_candidate,
):
    import jiuwenswarm.long_horizon.clarification.model as model_module

    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    consumption = tmp_path / "consumption"
    real_ensure = model_module.ensure_owner_only_directory
    ensured: list[Path] = []

    def capacity_failure(path):
        ensured.append(Path(path))
        if Path(path) == consumption:
            raise OSError(errno.ENOSPC, "offline exhausted disk")
        return real_ensure(path)

    monkeypatch.setattr(model_module, "ensure_owner_only_directory", capacity_failure)
    grep = ["src/api.py", "src/extra.py", "tests/test_api.py"]
    if not with_candidate:
        grep.remove("src/extra.py")
    worker = ScriptedWorker(
        workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"],
        investigation_grep=grep,
    )
    model = model_for(
        snapshot, worker, tmp_path / "model", consumption_root=consumption,
    )
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model.generate_public_verification(
            "Verify value", acceptance_criteria=(CRITERION,)))

    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)
    receipt = json.loads(
        (tmp_path / "model/public-stage-public-verification-ac1-0001.json").read_text()
    )
    assert receipt["supplement_used"] is False
    assert not consumption.exists()
    if with_candidate:
        assert receipt["steps"][-1]["reason"] == "storage_capacity"
        assert ensured.count(consumption) == 1
    else:
        assert receipt["steps"][-1]["reason"] == "no_candidate"
        assert consumption not in ensured


def test_optional_directory_capacity_keeps_the_typed_mandatory_repair(
    frozen, tmp_path, monkeypatch,
):
    import jiuwenswarm.long_horizon.clarification.model as model_module

    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    consumption = tmp_path / "consumption"
    real_ensure = model_module.ensure_owner_only_directory

    def capacity_failure(path):
        if Path(path) == consumption:
            raise OSError(errno.EDQUOT, "offline quota exhausted")
        return real_ensure(path)

    monkeypatch.setattr(model_module, "ensure_owner_only_directory", capacity_failure)
    worker = ScriptedWorker(
        workspace,
        synthesis=[payload("python3 -m pytest tests/other.py"),
                   payload("python3 -m pytest tests/test_api.py")],
        supplement_reads=["tests/other.py"],
        investigation_grep=["src/api.py", "tests/test_api.py", "tests/other.py"],
    )
    output = tmp_path / "model"
    value, _ = asyncio.run(model_for(
        snapshot, worker, output, consumption_root=consumption,
    ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"
    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)
    assert len([call for call in worker.calls
                if call["stage"] == "public-verification-ac1-synthesis"]) == 2
    receipt = json.loads(
        (output / "public-stage-public-verification-ac1-0001.json").read_text()
    )
    assert receipt["status"] == "completed"
    assert receipt["supplement_used"] is False
    assert not consumption.exists()
    assert any(row.get("reason") == "storage_capacity" for row in receipt["steps"])


@pytest.mark.parametrize("trigger", ["unavailable", "unread_reference"])
@pytest.mark.parametrize("case", ["json_decode", "unicode_decode", "validation"])
def test_benign_optional_output_errors_preserve_original_disposition(frozen, tmp_path, trigger, case):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    if trigger == "unavailable":
        synthesis = [unavailable()]
        grep = ["src/api.py", "src/extra.py", "tests/test_api.py"]
    else:
        synthesis = [payload("python3 -m pytest tests/other.py"),
                     payload("python3 -m pytest tests/test_api.py")]
        grep = ["src/api.py", "tests/test_api.py", "tests/other.py"]
    worker = ScriptedWorker(
        workspace, synthesis=synthesis, supplement_reads=["src/extra.py"],
        investigation_grep=grep,
    )
    original_run = worker.run

    async def run(**kwargs):
        if (kwargs["stage"] == "public-verification-ac1-investigation"
                and "targeted evidence supplement" in kwargs["prompt"]):
            if case == "json_decode":
                raise json.JSONDecodeError("bad native reply", "{bad", 0)
            if case == "unicode_decode":
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad native reply")
            PublicVerification.model_validate({"schema": "bad"})
        return await original_run(**kwargs)

    worker.run = run
    output = tmp_path / "model"
    model = model_for(snapshot, worker, output)
    if trigger == "unavailable":
        with pytest.raises(PublicEvidenceUnavailable) as raised:
            asyncio.run(model.generate_public_verification(
                "Verify value", acceptance_criteria=(CRITERION,)))
        assert raised.value.reason == unavailable()["reason"]
        synthesis_calls = 1
        status = "unavailable"
    else:
        value, _ = asyncio.run(model.generate_public_verification(
            "Verify value", acceptance_criteria=(CRITERION,)))
        assert value.status == "ready"
        synthesis_calls = 2
        status = "completed"
    receipt = json.loads(
        (output / "public-stage-public-verification-ac1-0001.json").read_text()
    )
    assert receipt["status"] == status
    assert receipt["supplement_used"] is True
    assert len([call for call in worker.calls
                if call["stage"] == "public-verification-ac1-synthesis"]) == synthesis_calls
    step = next(row for row in receipt["steps"]
                if row.get("phase") == "supplement" and row.get("status") == "failed")
    assert "failed_turns" not in receipt


@pytest.mark.parametrize("trigger", ["unavailable", "unread_reference"])
@pytest.mark.parametrize("error_type", ["type_error", "contract_error"])
def test_programming_optional_errors_propagate_and_finish_one_ticket(
    frozen, tmp_path, trigger, error_type,
):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    if trigger == "unavailable":
        synthesis = [unavailable()]
        grep = ["src/api.py", "src/extra.py", "tests/test_api.py"]
    else:
        synthesis = [payload("python3 -m pytest tests/other.py"),
                     payload("python3 -m pytest tests/test_api.py")]
        grep = ["src/api.py", "tests/test_api.py", "tests/other.py"]
    worker = ScriptedWorker(
        workspace, synthesis=synthesis, supplement_reads=["src/extra.py"],
        investigation_grep=grep,
    )
    error = (TypeError("offline admission bug") if error_type == "type_error"
             else RuntimeContractError("offline ledger mismatch"))
    original_run = worker.run

    async def run(**kwargs):
        if (kwargs["stage"] == "public-verification-ac1-investigation"
                and "targeted evidence supplement" in kwargs["prompt"]):
            raise error
        return await original_run(**kwargs)

    worker.run = run
    budget, inner, admission = _bench_admission(
        tmp_path, workspace, name=f"propagate-{trigger}-{error_type}",
        max_role_calls=None,
    )
    output = tmp_path / "model"
    with pytest.raises(type(error)) as raised:
        asyncio.run(model_for(
            snapshot, worker, output, admission=admission,
            consumption_root=tmp_path / "consumption",
        ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert raised.value is error
    calls = budget.snapshot()["calls"]
    assert len(calls) == 3
    assert len({call["id"] for call in calls}) == 3
    assert calls[-1]["status"] == "error"
    assert inner.refused is None
    assert len([call for call in worker.calls
                if call["stage"] == "public-verification-ac1-synthesis"]) == 1
    assert not any("-review-" in call["stage"] for call in worker.calls)
    receipt = json.loads(
        (output / "public-stage-public-verification-ac1-0001.json").read_text()
    )
    assert receipt["status"] == "failed"


def test_unavailable_failed_optional_investigation_is_counted_once(frozen, tmp_path):
    """A real failed native result restores unavailable with one synthesis."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"])
    original_run = worker.run

    async def run(**kwargs):
        result = await original_run(**kwargs)
        if (kwargs["stage"] == "public-verification-ac1-investigation"
                and "targeted evidence supplement" in kwargs["prompt"]):
            result.status = "failed"
            result.exit_code = 1
            record = Path(kwargs["output_dir"])
            for name in ("metadata.json", "terminal-result.json"):
                value = json.loads((record / name).read_text())
                value["status"] = "failed"
                (record / name).write_text(json.dumps(value))
            raise WorkerExecutionError(
                "scripted failed optional investigation", code="NATIVE_FAILED",
                output_dir=record, result=result,
            )
        return result

    worker.run = run
    output = tmp_path / "model"
    model = model_for(snapshot, worker, output)
    with pytest.raises(PublicEvidenceUnavailable) as raised:
        asyncio.run(model.generate_public_verification(
            "Verify value", acceptance_criteria=(CRITERION,)))
    assert raised.value.reason == unavailable()["reason"]
    assert len([call for call in worker.calls
                if call["stage"] == "public-verification-ac1-synthesis"]) == 1
    assert not any("-review-" in call["stage"] for call in worker.calls)
    receipt = json.loads(
        (output / "public-stage-public-verification-ac1-0001.json").read_text()
    )
    assert receipt["status"] == "unavailable"
    assert [turn["stage"] for turn in receipt["native_turns"]] == [
        "public-verification-ac1-investigation",
        "public-verification-ac1-synthesis",
        "public-verification-ac1-investigation",
    ]
    assert receipt["usage"] == {"input_tokens": 30, "output_tokens": 15}
    assert receipt["supplement_used"] is True


def test_captured_marker_capacity_stops_the_optional_supplement(
    frozen, tmp_path, monkeypatch,
):
    """A full volume after the optional read cannot turn into a stage failure."""
    import jiuwenswarm.long_horizon.clarification.model as model_module

    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    real_write = model_module.atomic_write_owner_only_text

    def capacity_on_captured(path, text, **kwargs):
        if '"status": "captured"' in text:
            raise OSError(errno.ENOSPC, "offline exhausted disk")
        return real_write(path, text, **kwargs)

    monkeypatch.setattr(model_module, "atomic_write_owner_only_text", capacity_on_captured)
    worker = ScriptedWorker(
        workspace, synthesis=[unavailable(), payload("python3 -m pytest tests/test_api.py")],
        supplement_reads=["src/extra.py"],
    )
    output = tmp_path / "model"
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model_for(snapshot, worker, output).generate_public_verification(
            "Verify value", acceptance_criteria=(CRITERION,)))
    # The optional investigation was already issued and its usage is retained,
    # but its captured evidence never reaches a synthesis.
    assert len([call for call in worker.calls
                if call["stage"] == "public-verification-ac1-synthesis"]) == 1
    receipt = json.loads(
        (output / "public-stage-public-verification-ac1-0001.json").read_text()
    )
    assert receipt["status"] == "unavailable"
    assert receipt["supplement_used"] is True
    assert receipt["supplement_new_files"] == 0
    assert any(row.get("status") == "skipped" and row.get("reason") == "storage_capacity"
               for row in receipt["steps"])


def test_direct_multi_criterion_skips_optional_until_last_criterion(frozen, tmp_path):
    """A direct finite multi-criterion call is conservative until one remains."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    criteria = (CRITERION, PactAcceptanceCriterion(id="ac2", text="Second value works"))

    def multi_payload(ac: str, command_path: str) -> dict:
        return {
            "schema": "jiuwenswarm/pact-public-verification/v1", "status": "ready",
            "reason": "Public source and test establish the behavior.",
            "checks": [{
                "id": "check", "command": "python3 -m pytest " + command_path,
                "target_ac_ids": [ac], "rationale": "The inspected public test exercises the API.",
            }],
        }

    class MultiCriterionWorker:
        def __init__(self) -> None:
            self.calls: list[dict] = []
            self.synthesized: dict[str, int] = {}

        async def run(self, *, stage, prompt, workspace, output_dir, read_only=False, schema=None,
                      timeout_seconds=None, session_id=None, tool_policy="configured"):
            self.calls.append({"stage": stage, "prompt": prompt})
            ac = "ac" + stage.split("-ac", 1)[1].split("-", 1)[0]
            session = session_id or f"native-{len(self.calls)}"
            if stage.endswith("-investigation"):
                if "targeted evidence supplement" in prompt:
                    events = evidence(workspace, grep_paths=[], read_paths=["tests/other.py"],
                                      tag="supp-" + ac, session=session)
                    final = "supplement notes"
                elif "-review-" in stage:
                    events = evidence(workspace, grep_paths=["src/api.py", "tests/test_api.py"],
                                      read_paths=["src/api.py", "tests/test_api.py"],
                                      tag="rev-" + ac, session=session)
                    final = "review notes"
                else:
                    events = evidence(workspace, grep_paths=["src/api.py", "tests/test_api.py", "tests/other.py"],
                                      read_paths=["src/api.py", "tests/test_api.py"],
                                      tag="inv-" + ac, session=session)
                    final = "evidence notes"
            else:
                events = []
                if "-review-" in stage:
                    final = json.dumps(multi_payload(ac, "tests/test_api.py"))
                elif self.synthesized.get(ac, 0) == 0:
                    self.synthesized[ac] = 1
                    final = json.dumps(multi_payload(ac, "tests/other.py"))
                else:
                    final = json.dumps(multi_payload(ac, "tests/test_api.py"))
            record = Path(output_dir)
            record.mkdir(parents=True, exist_ok=True)
            (record / "metadata.json").write_text(json.dumps({
                "stage": stage, "status": "completed", "session_id": session,
                "read_only": read_only, "tool_policy": tool_policy,
            }))
            (record / "terminal-result.json").write_text(json.dumps({
                "status": "completed", "session_id": session,
            }))
            return SimpleNamespace(final_text=final, events=events, session_id=session,
                                   usage={"input_tokens": 10, "output_tokens": 5},
                                   status="completed", exit_code=0)

    worker = MultiCriterionWorker()
    budget, inner, admission = _bench_admission(
        tmp_path, workspace, name="direct-multi", max_role_calls=12,
    )
    consumption = tmp_path / "consumption"
    model = model_for(
        snapshot, worker, tmp_path / "model", admission=admission,
        consumption_root=consumption,
    )
    value, _ = asyncio.run(model.generate_public_verification(
        "Verify value", acceptance_criteria=criteria))
    assert value.status == "ready"
    supplements = [call for call in worker.calls if "targeted evidence supplement" in call["prompt"]]
    assert len(supplements) == 1
    assert supplements[0]["stage"] == "public-verification-ac2-investigation"
    assert inner.refused is None
    (first_path,) = (tmp_path / "model").glob("public-stage-public-verification-ac1-*.json")
    (last_path,) = (tmp_path / "model").glob("public-stage-public-verification-ac2-*.json")
    first = json.loads(first_path.read_text())
    last = json.loads(last_path.read_text())
    assert first["supplement_used"] is False
    assert any(step.get("reason") == "sibling_criterion_pending" for step in first["steps"])
    assert last["supplement_used"] is True
    assert model.public_supplement_decision("ac1", "generation") == "sibling_criterion_pending"
    assert model.public_supplement_decision("ac2", "generation") == "new_evidence"
    assert len(list(consumption.glob("public-supplement-*.json"))) == 1


def test_finite_legacy_pair_projection_skips_when_followers_cannot_be_projected(frozen, tmp_path):
    """A finite legacy admission must not use the unsafe pair-only fallback."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(
        workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"],
        investigation_grep=["src/api.py", "src/extra.py", "tests/test_api.py"],
    )
    budget, inner, admission = _bench_admission(
        tmp_path, workspace, name="legacy-pair", max_role_calls=20,
    )

    class LegacyPairAdmission:
        supports_optional_admission = True
        supports_following_optional_projection = False

        def __init__(self, wrapped):
            self._inner = wrapped
            self.projections: list[tuple] = []

        def optional_pair_stop(self, first_stage, second_stage, *, following_stages=()):
            self.projections.append((first_stage, second_stage, following_stages))
            return None

        def __getattr__(self, name):
            return getattr(self._inner, name)

    legacy = LegacyPairAdmission(admission)
    consumption = tmp_path / "consumption"
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model_for(
            snapshot, worker, tmp_path / "model", admission=legacy,
            consumption_root=consumption,
        ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert legacy.projections == []
    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)
    assert inner.refused is None
    assert not list(consumption.glob("public-supplement-*.json"))
    receipt = json.loads(
        (tmp_path / "model/public-stage-public-verification-ac1-0001.json").read_text()
    )
    step = next(step for step in receipt["steps"]
                if step.get("pair_stop") == "following_projection_unsupported")
    assert step["reason"] == "capacity"


def test_opaque_admission_without_following_projection_skips_generation_supplement(frozen, tmp_path):
    """An absent projection is not proof of capacity even when the inner budget is uncapped."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(
        workspace, synthesis=[unavailable()], supplement_reads=["src/extra.py"],
        investigation_grep=["src/api.py", "src/extra.py", "tests/test_api.py"],
    )
    budget, inner, admission = _bench_admission(
        tmp_path, workspace, name="opaque-no-project", max_role_calls=None,
    )

    class OpaqueNoProject:
        supports_optional_admission = True

        def __init__(self, wrapped):
            self._inner = wrapped

        def admit(self, stage):
            return self._inner.admit(stage)

        def try_admit_optional(self, stage):
            return self._inner.try_admit_optional(stage)

        def finish(self, ticket, *, status, detail=""):
            return self._inner.finish(ticket, status=status, detail=detail)

    opaque = OpaqueNoProject(admission)
    consumption = tmp_path / "consumption"
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model_for(
            snapshot, worker, tmp_path / "model", admission=opaque,
            consumption_root=consumption,
        ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)
    assert inner.refused is None
    assert len(budget.snapshot()["calls"]) == 2
    assert not list(consumption.glob("public-supplement-*.json"))
    receipt = json.loads(
        (tmp_path / "model/public-stage-public-verification-ac1-0001.json").read_text()
    )
    step = next(step for step in receipt["steps"]
                if step.get("pair_stop") == "following_projection_unsupported")
    assert step["reason"] == "capacity"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("review_reserved", "capacity"),
        ("candidate_reserved", "capacity"),
        ("role_budget_exhausted", "role_budget_exhausted"),
        ("following_projection_unsupported", "following_projection_unsupported"),
        ("trial_budget_exhausted", "timeout"),
        ("window_budget_exhausted", "timeout"),
        ("opaque-admission-sentinel", "unknown"),
        (["review_reserved"], "unknown"),
        (None, "unknown"),
    ],
)
def test_pair_stop_decisions_use_a_closed_allowlist(raw, expected):
    from jiuwenswarm.long_horizon.clarification.model import (
        supplement_decision_for_pair_stop,
    )

    assert supplement_decision_for_pair_stop(raw) == expected


def test_runner_reads_only_the_selected_lane_decision_in_either_order():
    class Child:
        def __init__(self, values):
            self.values = values

        def public_supplement_decision(self, criterion_id, phase):
            return self.values.get((criterion_id, phase))

    parent = Child({("ac1", "generation"): "no_candidate"})
    first = Child({("ac2", "generation"): "sibling_criterion_pending"})
    second = Child({("ac1", "review"): "ambiguous_candidate"})

    runner = NativeStageRunner.__new__(NativeStageRunner)
    runner.runner = parent
    for lanes in ([first, second], [second, first]):
        runner._public_lane_runners = lanes
        assert runner.public_supplement_decision("ac1", "generation") == "no_candidate"
        assert runner.public_supplement_decision("ac2", "generation") == "sibling_criterion_pending"
        assert runner.public_supplement_decision("ac1", "review") == "ambiguous_candidate"
        assert runner.public_supplement_decision("ac3", "generation") is None

    # Two live answers for the same criterion/phase are ambiguous, not mixed.
    runner._public_lane_runners = [
        Child({("ac1", "generation"): "no_candidate"}),
        Child({("ac1", "generation"): "ambiguous_candidate"}),
    ]
    assert runner.public_supplement_decision("ac1", "generation") == "unknown"


def test_two_lane_counters_and_selected_reason_are_order_independent():
    """Lane completion order never mixes global counters with the leaf reason."""

    class Lane:
        def __init__(self, metrics, decisions):
            self._metrics = metrics
            self._decisions = decisions

        @property
        def public_supplement_metrics(self):
            return dict(self._metrics)

        def public_supplement_decision(self, criterion_id, phase):
            return self._decisions.get((criterion_id, phase))

    parent = Lane({"attempts": 0, "new_files": 0}, {})
    lane_a = Lane(
        {"attempts": 1, "new_files": 1},
        {("ac1", "generation"): "no_candidate"},
    )
    lane_b = Lane(
        {"attempts": 2, "new_files": 0},
        {("ac2", "generation"): "sibling_criterion_pending"},
    )

    class Runner(NativeStageRunner):
        def __init__(self, lanes):
            self.runner = parent
            self._public_lane_runners = lanes
            self.integrity_error = SideCallIntegrityError
            self.stopped = RuntimeError

        @property
        def public_supplement_metrics(self):
            return NativeStageRunner.public_supplement_metrics.fget(self)

    first = mark_public_failure(
        Exception("first lane"), phase="generation", stop_class="unknown",
        criterion_index=1, cause="artifact_invalid",
    )
    second = mark_public_failure(
        Exception("second lane"), phase="generation", stop_class="unknown",
        criterion_index=2, cause="evidence_unavailable",
    )
    for failures in ({1: first, 2: second}, {2: second, 1: first}):
        for lanes in ([lane_a, lane_b], [lane_b, lane_a]):
            runner = Runner(lanes)
            assert runner.public_supplement_metrics == {"attempts": 3, "new_files": 1}
            selected = runner._selected_public_failure(failures)
            assert public_failure_metadata(selected) == ("generation", "unknown", 1)
            assert runner.public_supplement_decision("ac1", "generation") == "no_candidate"
            assert runner.public_supplement_decision("ac2", "generation") == "sibling_criterion_pending"

"""Typed unread-reference supplement: offline scripted transport only.

These tests exercise the real stage receipts, consumption markers, admission
wrappers and model loop. Only the native worker is scripted; no provider,
benchmark, task data or grade is consulted.
"""

from __future__ import annotations

import asyncio
import errno
import inspect
import json
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.long_horizon.clarification import (
    JiuwenClarificationModel,
    capture_workspace,
    snapshot_workspace,
)
from jiuwenswarm.long_horizon.clarification.budget import SideCallBudgetExhausted
from jiuwenswarm.long_horizon.clarification.event_evidence import (
    discovered_source_paths, iter_discovered_source_paths,
)
from jiuwenswarm.long_horizon.clarification.model import PublicEvidenceUnavailable
from jiuwenswarm.long_horizon.clarification.public_checkpoint import PublicCriterionStore
from jiuwenswarm.long_horizon.clarification.types import PactAcceptanceCriterion
from jiuwenswarm.long_horizon.worker import WorkerExecutionError
from jiuwenswarm.lh.plugins.native import PublicRepairCap
from jiuwenswarm.lh.plugins.native_checkpoint import reviewed_origin
from jiuwenswarm.long_horizon.pact.long_horizon_evidence import BenchSideCallAdmission
from jiuwenswarm.pact_core.benchmark.budget import BenchBudget
from jiuwenswarm.pact_core.benchmark.types import BenchConfig

STAGE = "public-verification-ac1"
SYNTHESIS = STAGE + "-synthesis"
INVESTIGATION = STAGE + "-investigation"
CRITERION = PactAcceptanceCriterion(id="ac1", text="Value works")


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


@pytest.fixture
def frozen(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Typed Reference Test")
    git(repo, "config", "user.email", "test@localhost")
    (repo / "src").mkdir()
    (repo / "tests").mkdir()
    (repo / "src/api.py").write_text("def value():\n    return 1\n")
    (repo / "src/extra.py").write_text("def extra():\n    return 2\n")
    (repo / "src/injected_only.py").write_text("BODY = 'not a grep file field'\n")
    (repo / "src/attempted.py").write_text("ATTEMPTED = True\n")
    (repo / "tests/test_api.py").write_text("def test_value():\n    assert True\n")
    (repo / "tests/other.py").write_text("def test_other():\n    assert True\n")
    for index in range(10):
        (repo / f"tests/c{index:02d}.py").write_text(f"def test_c{index:02d}():\n    assert True\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    return repo, capture_workspace(repo, tmp_path / "s0")


BOUNDARY_PATHS = tuple(f"tests/boundary/c{index:03d}.py" for index in range(251))


STRADDLING_EARLY = "tests/early.py"
STRADDLING_LATE = "tests/late.py"
STRADDLING_HIDDEN = tuple(f".padding/h{index:03d}.py" for index in range(249))


@pytest.fixture
def straddling(tmp_path):
    """Two valid unread candidates separated by safety-rejected old-window hints."""
    repo = tmp_path / "straddling"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Typed Reference Test")
    git(repo, "config", "user.email", "test@localhost")
    (repo / "src").mkdir()
    (repo / "tests").mkdir()
    (repo / "src/api.py").write_text("def value():\n    return 1\n")
    (repo / "tests/test_api.py").write_text("def test_value():\n    assert True\n")
    (repo / STRADDLING_EARLY).write_text("def test_early():\n    assert True\n")
    (repo / STRADDLING_LATE).write_text("def test_late():\n    assert True\n")
    (repo / ".padding").mkdir()
    for path in STRADDLING_HIDDEN:
        (repo / path).write_text("def test_hidden():\n    assert True\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "straddling")
    return repo, capture_workspace(repo, tmp_path / "straddling-s0")


@pytest.fixture
def boundary(tmp_path):
    """A real frozen repository whose authenticated grep order crosses 250."""
    repo = tmp_path / "boundary"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Typed Reference Test")
    git(repo, "config", "user.email", "test@localhost")
    (repo / "src").mkdir()
    (repo / "tests").mkdir()
    (repo / "src/api.py").write_text("def value():\n    return 1\n")
    (repo / "tests/test_api.py").write_text("def test_value():\n    assert True\n")
    (repo / "tests/boundary").mkdir()
    for index, path in enumerate(BOUNDARY_PATHS):
        (repo / path).write_text(f"def test_boundary_{index:03d}():\n    assert True\n")
    (repo / "tests/injected.py").write_text("def test_injected():\n    assert True\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "boundary")
    return repo, capture_workspace(repo, tmp_path / "boundary-s0")


@pytest.fixture
def basename_collision(tmp_path):
    """The same basename exists at the root and in the actual grep directory."""
    repo = tmp_path / "collision"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Typed Reference Test")
    git(repo, "config", "user.email", "test@localhost")
    (repo / "src").mkdir()
    (repo / "tests/sub").mkdir(parents=True)
    (repo / "src/api.py").write_text("def value():\n    return 1\n")
    (repo / "tests/test_api.py").write_text("def test_value():\n    assert True\n")
    (repo / "test_api.py").write_text("def test_root_only():\n    assert True\n")
    (repo / "tests/sub/test_api.py").write_text("def test_sub_only():\n    assert True\n")
    (repo / "tests" / "odd name's.py").write_text("def test_odd():\n    assert True\n")
    (repo / ".hidden").mkdir()
    (repo / ".hidden/secret.py").write_text("SECRET = True\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "collision")
    return repo, capture_workspace(repo, tmp_path / "collision-s0")


def pair(call_id: str, name: str, arguments: dict, result: object, *, session: str,
         request: str, success: bool = True) -> list[dict]:
    shared = {"schema_version": "0.1", "type": "event", "request_id": request, "session_id": session}
    return [
        {**shared, "sequence": 1, "event_type": "chat.tool_call", "payload": {
            "tool_call": {"tool_call_id": call_id, "name": name, "arguments": arguments}}},
        {**shared, "sequence": 2, "event_type": "chat.tool_result", "payload": {
            "tool_result": {"tool_call_id": call_id, "tool_name": name, "result": result,
                            "success": success}}},
    ]


def evidence(workspace: Path, *, grep_paths: list[str], read_paths: list[str],
             failed_reads: list[str] | None = None, grep_result: str | None = None,
             tag: str = "1", session: str = "native-1", request: str = "r1") -> list[dict]:
    result = grep_result if grep_result is not None else "\n".join(
        f"{path}:1:needle" for path in grep_paths
    )
    events = pair("grep-" + tag, "grep", {"pattern": "value", "path": "."}, result,
                  session=session, request=request)
    for index, path in enumerate(read_paths, 1):
        events += pair(f"read-{tag}-{index}", "read_file", {"file_path": path},
                       (workspace / path).read_text(), session=session, request=request)
    for index, path in enumerate(failed_reads or (), 1):
        events += pair(f"failed-read-{tag}-{index}", "read_file", {"file_path": path},
                       "permission denied", session=session, request=request, success=False)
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
        self, workspace: Path, *, synthesis: list[dict | str],
        supplement_reads: list[str] | None = None,
        investigation_grep: list[str] | None = None,
        investigation_reads: list[str] | None = None,
        grep_result: str | None = None,
        failed_reads: list[str] | None = None,
    ):
        self.workspace = workspace
        self.synthesis = list(synthesis)
        self.supplement_reads = supplement_reads or ["tests/other.py"]
        self.investigation_grep = investigation_grep or ["src/api.py", "tests/other.py"]
        self.investigation_reads = investigation_reads or ["src/api.py", "tests/test_api.py"]
        self.grep_result = grep_result
        self.failed_reads = failed_reads or []
        self.calls: list[dict] = []
        self.synthesis_answers: list[str] = []
        self.fail_supplement_with: BaseException | None = None

    async def run(self, *, stage, prompt, workspace, output_dir, read_only=False, schema=None,
                  timeout_seconds=None, session_id=None, tool_policy="configured"):
        self.calls.append({"stage": stage, "prompt": prompt, "session_id": session_id,
                           "tool_policy": tool_policy})
        session = session_id or f"native-{len(self.calls)}"
        supplement = "targeted evidence supplement" in prompt
        if self.fail_supplement_with is not None and supplement:
            failure = self.fail_supplement_with
            self.fail_supplement_with = None
            failure.result = SimpleNamespace(
                final_text="failed supplement notes",
                events=evidence(workspace, grep_paths=[], read_paths=self.supplement_reads,
                                tag="failed-supp", session=session, request="failed-supp"),
                session_id=session,
                usage={"input_tokens": 40, "output_tokens": 20},
                status="failed", exit_code=1,
            )
            raise failure
        if stage == INVESTIGATION:
            if supplement:
                events = evidence(workspace, grep_paths=[], read_paths=self.supplement_reads,
                                  tag="supp", session=session, request="supp")
            else:
                events = evidence(workspace, grep_paths=self.investigation_grep,
                                  read_paths=self.investigation_reads,
                                  failed_reads=self.failed_reads,
                                  grep_result=self.grep_result,
                                  session=session, request="first")
            final = "supplement notes" if supplement else "evidence notes"
        elif stage == "public-verification-review-ac1-investigation":
            events = evidence(workspace, grep_paths=["src/api.py", "tests/test_api.py"],
                              read_paths=["src/api.py", "tests/test_api.py"],
                              tag="review", session=session, request="review")
            final = "review notes"
        else:
            events = []
            item = self.synthesis.pop(0) if self.synthesis else payload()
            if isinstance(item, str):
                final = item
                self.synthesis_answers.append(item)
            else:
                final = json.dumps(item)
                self.synthesis_answers.append(json.dumps(item))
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


def receipt_for(output: Path, stage: str = STAGE) -> dict:
    return json.loads((output / f"public-stage-{stage}-0001.json").read_text())


def synthesis_steps(receipt: dict) -> list[dict]:
    return [step for step in receipt["steps"] if step.get("phase") == "synthesis"]


def supplement_steps(receipt: dict) -> list[dict]:
    return [step for step in receipt["steps"] if step.get("phase") == "supplement"]


def test_typed_unread_supplement_accepts_and_retains_original_rejection(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(
        workspace,
        synthesis=[payload("python3 -m pytest tests/other.py"),
                   payload("python3 -m pytest tests/other.py")],
        supplement_reads=["tests/other.py"],
    )
    output = tmp_path / "model"
    model = model_for(snapshot, worker, output)
    value, _ = asyncio.run(model.generate_public_verification(
        "Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"

    supplement_calls = [call for call in worker.calls if "targeted evidence supplement" in call["prompt"]]
    assert len(supplement_calls) == 1
    assert supplement_calls[0]["stage"] == INVESTIGATION

    receipt = receipt_for(output)
    steps = synthesis_steps(receipt)
    assert [step["attempt"] for step in steps] == [1, 2]
    assert steps[0]["status"] == "rejected"
    assert "tests/other.py" in steps[0]["unread_paths"]
    assert steps[1]["status"] == "accepted"
    assert receipt["supplement_used"] is True
    assert receipt["supplement_new_files"] == 1

    rejected = list(output.glob(f"rejected-{SYNTHESIS}-*.json"))
    assert len(rejected) == 1
    saved = json.loads(rejected[0].read_text())
    assert saved["attempt"] == 1
    assert "tests/other.py" in saved["unread_paths"]
    assert saved["final_text"] == worker.synthesis_answers[0]

    supplement = supplement_steps(receipt)
    assert any(step["status"] == "captured" and isinstance(step.get("sequence"), int)
               for step in supplement)
    assert receipt["supplement"]["delivered_reads"] == 1


def test_typed_unread_honest_unavailable_stops_without_further_calls(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(
        workspace,
        synthesis=[payload("python3 -m pytest tests/other.py"), unavailable()],
        supplement_reads=["tests/other.py"],
    )
    output = tmp_path / "model"
    model = model_for(snapshot, worker, output)
    with pytest.raises(PublicEvidenceUnavailable) as raised:
        asyncio.run(model.generate_public_verification(
            "Verify value", acceptance_criteria=(CRITERION,)))
    assert raised.value.__cause__ is not raised.value
    assert worker.synthesis_answers == [
        json.dumps(payload("python3 -m pytest tests/other.py")),
        json.dumps(unavailable()),
    ]
    assert len([call for call in worker.calls if call["stage"] == SYNTHESIS]) == 2
    assert not any("-review-" in call["stage"] for call in worker.calls)

    receipt = receipt_for(output)
    assert receipt["status"] == "unavailable"
    assert [step["status"] for step in synthesis_steps(receipt)] == ["rejected", "unavailable"]
    assert receipt["supplement_used"] is True
    assert receipt["supplement_new_files"] == 1
    assert len(receipt["native_turns"]) == 4
    assert len(model.usage_details) == 4


def test_unavailable_pair_preflight_keeps_the_last_slot_available(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    consumption = tmp_path / "consumption"
    first_worker = ScriptedWorker(workspace, synthesis=[unavailable()],
                                  supplement_reads=["tests/other.py"])
    first_budget = BenchBudget(
        tmp_path / "budget-first",
        BenchConfig(task_id="pair", trial_id="t", budget_seconds=600, max_role_calls=3),
        "work",
    )
    first_inner = BenchSideCallAdmission(
        first_budget, deadline=time.time() + 500, workdir=workspace,
        adapter_id="pair", stop_requested=lambda: False,
    )
    first_admission = PublicRepairCap(first_inner, SideCallBudgetExhausted, attempts=3)
    first_output = tmp_path / "model-first"
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model_for(
            snapshot, first_worker, first_output, admission=first_admission,
            consumption_root=consumption,
        ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert not any("targeted evidence supplement" in call["prompt"]
                   for call in first_worker.calls)
    assert first_inner.refused is None
    assert len(first_budget.snapshot()["calls"]) == 2
    assert not list(consumption.glob("public-supplement-*.json"))
    first_receipt = receipt_for(first_output)
    assert first_receipt["supplement_used"] is False
    capacity_step = next(step for step in supplement_steps(first_receipt)
                         if step.get("reason") == "capacity")
    assert capacity_step["remaining_calls"] == 1
    assert capacity_step["pair_stop"] == "review_reserved"

    # The skipped pair did not consume the immutable opportunity: a later lane
    # with real pair capacity still receives the single supplement.
    second_worker = ScriptedWorker(
        workspace,
        synthesis=[unavailable(), payload("python3 -m pytest tests/test_api.py")],
        supplement_reads=["tests/other.py"],
    )
    second_output = tmp_path / "model-second"
    value, _ = asyncio.run(model_for(
        snapshot, second_worker, second_output, consumption_root=consumption,
    ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"
    assert len([call for call in second_worker.calls
                if "targeted evidence supplement" in call["prompt"]]) == 1
    assert len(list(consumption.glob("public-supplement-*.json"))) == 1


def test_same_capacity_without_candidates_never_touches_optional_work(frozen, tmp_path):
    """Absent candidates skip before any optional directory or hard-stop probe."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(
        workspace,
        synthesis=[payload("python3 -m pytest tests/other.py"),
                   payload("python3 -m pytest tests/test_api.py")],
        # tests/other.py is referenced but never discovered, so no candidate
        # exists and there is no optional work to reserve or persist.
        investigation_grep=["src/api.py", "tests/test_api.py"],
    )
    budget = BenchBudget(
        tmp_path / "budget",
        BenchConfig(task_id="no-candidate", trial_id="t", budget_seconds=600,
                    max_role_calls=4),
        "work",
    )
    inner = BenchSideCallAdmission(
        budget, deadline=time.time() + 500, workdir=workspace,
        adapter_id="no-candidate", stop_requested=lambda: False,
    )
    admission = PublicRepairCap(inner, SideCallBudgetExhausted, attempts=3)
    consumption = tmp_path / "consumption"
    output = tmp_path / "model"
    with pytest.raises(SideCallBudgetExhausted):
        asyncio.run(model_for(
            snapshot, worker, output, admission=admission,
            consumption_root=consumption,
        ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert len([call for call in worker.calls if call["stage"] == SYNTHESIS]) == 2
    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)
    assert len(budget.snapshot()["calls"]) == 3
    assert not consumption.exists()
    generation = receipt_for(output)
    assert generation["status"] == "completed"
    assert generation["supplement_used"] is False
    reasons = [step.get("reason") for step in supplement_steps(generation)]
    assert reasons and all(reason == "no_candidate" for reason in reasons)


def test_typed_unread_capacity_skip_leaves_the_mandatory_repair_available(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(
        workspace,
        synthesis=[payload("python3 -m pytest tests/other.py")],
        supplement_reads=["tests/other.py"],
    )
    budget = BenchBudget(
        tmp_path / "budget",
        BenchConfig(task_id="typed", trial_id="t", budget_seconds=600, max_role_calls=4),
        "work",
    )
    inner = BenchSideCallAdmission(
        budget, deadline=time.time() + 500, workdir=workspace,
        adapter_id="typed", stop_requested=lambda: False,
    )
    admission = PublicRepairCap(inner, SideCallBudgetExhausted, attempts=3)
    consumption = tmp_path / "consumption"
    output = tmp_path / "model"
    model = model_for(snapshot, worker, output, admission=admission,
                      consumption_root=consumption)
    with pytest.raises(SideCallBudgetExhausted):
        asyncio.run(model.generate_public_verification(
            "Verify value", acceptance_criteria=(CRITERION,)))
    assert inner.refused == "review_reserved"
    assert admission.refused == "review_reserved"
    assert len(budget.snapshot()["calls"]) == 3
    # The pair preflight skipped before the marker, so the mandatory original
    # repair turn received the third call instead of an optional supplement.
    synthesis_calls = [call for call in worker.calls if call["stage"] == SYNTHESIS]
    assert len(synthesis_calls) == 2
    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)

    generation = receipt_for(output)
    assert generation["status"] == "completed"
    assert generation["supplement_used"] is False
    assert generation["supplement_new_files"] == 0
    assert not list(consumption.glob("public-supplement-*.json"))
    capacity_step = next(step for step in supplement_steps(generation)
                         if step.get("reason") == "capacity")
    assert capacity_step["remaining_calls"] == 2
    assert capacity_step["pair_stop"] == "review_reserved"
    review = json.loads(next(output.glob(
        "public-stage-public-verification-review-ac1-*.json")).read_text())
    assert review["status"] == "suspended"


def test_typed_unread_repair_exhaustion_retains_terminal_rejection(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(
        workspace,
        synthesis=[payload("python3 -m pytest tests/other.py")] + ["{malformed"] * 5,
        supplement_reads=["tests/other.py"],
    )
    output = tmp_path / "model"
    model = model_for(snapshot, worker, output)
    with pytest.raises(SideCallBudgetExhausted):
        asyncio.run(model.generate_public_verification(
            "Verify value", acceptance_criteria=(CRITERION,)))
    synthesis_calls = [call for call in worker.calls if call["stage"] == SYNTHESIS]
    assert len(synthesis_calls) == 6
    rejected = sorted(output.glob(f"rejected-{SYNTHESIS}-*.json"))
    assert len(rejected) == 6
    attempts = [json.loads(path.read_text())["attempt"] for path in rejected]
    assert attempts == [1, 2, 3, 4, 5, 6]
    last = json.loads(rejected[-1].read_text())
    assert last["final_text"] == "{malformed"
    first = json.loads(rejected[0].read_text())
    assert "tests/other.py" in first["unread_paths"]

    receipt = receipt_for(output)
    assert receipt["status"] == "suspended"
    assert [step["status"] for step in synthesis_steps(receipt)] == ["rejected"] * 6
    assert len(receipt["native_turns"]) == 8


def test_failed_supplement_worker_usage_is_counted_once(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(
        workspace,
        synthesis=[payload("python3 -m pytest tests/other.py"),
                   payload("python3 -m pytest tests/test_api.py")],
        supplement_reads=["tests/other.py"],
    )
    failure = RuntimeError("offline supplement worker failure")
    worker.fail_supplement_with = failure
    output = tmp_path / "model"
    model = model_for(snapshot, worker, output)
    value, _ = asyncio.run(model.generate_public_verification(
        "Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"

    receipt = receipt_for(output)
    assert receipt["supplement"]["status"] == "failed"
    assert receipt["supplement"]["delivered_reads"] == 0
    # first investigation, first synthesis and repair synthesis are completed;
    # the failed supplement remains separate audit data.
    assert [turn["status"] for turn in receipt["native_turns"]] == ["completed"] * 3
    (failed,) = receipt["failed_turns"]
    assert failed["usage"] == {"input_tokens": 40, "output_tokens": 20}
    attempts = [*receipt["native_turns"], failed]
    turn_usage = {
        "input_tokens": sum(turn["usage"]["input_tokens"] for turn in attempts),
        "output_tokens": sum(turn["usage"]["output_tokens"] for turn in attempts),
    }
    assert receipt["usage"] == turn_usage == {"input_tokens": 70, "output_tokens": 35}

    (record,) = (output / "public-verification-checkpoints").rglob("*.json")
    identity = json.loads(record.read_text())["identity"]
    origin = reviewed_origin(output, CRITERION, value, PublicCriterionStore, identity)
    assert origin["references"]


def test_failed_optional_investigation_is_audited_outside_completed_provenance(frozen, tmp_path):
    """A real FAILED native turn stays traceable without breaking reviewed_origin."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(
        workspace,
        synthesis=[payload("python3 -m pytest tests/other.py"),
                   payload("python3 -m pytest tests/test_api.py")],
        supplement_reads=["tests/other.py"],
    )
    original_run = worker.run

    async def run(**kwargs):
        result = await original_run(**kwargs)
        if (kwargs["stage"] == INVESTIGATION
                and "targeted evidence supplement" in kwargs["prompt"]):
            result.status = "failed"
            result.exit_code = 1
            record = Path(kwargs["output_dir"])
            for name in ("metadata.json", "terminal-result.json"):
                value = json.loads((record / name).read_text())
                value["status"] = "failed"
                (record / name).write_text(json.dumps(value))
            raise WorkerExecutionError("scripted native supplement failure", code="NATIVE_FAILED",
                                       output_dir=record, result=result)
        return result

    worker.run = run
    output = tmp_path / "model"
    model = model_for(snapshot, worker, output)
    value, _ = asyncio.run(model.generate_public_verification(
        "Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"

    receipt = receipt_for(output)
    assert receipt["status"] == "completed"
    assert [turn["status"] for turn in receipt["native_turns"]] == ["completed"] * 3
    assert [turn["stage"] for turn in receipt["native_turns"]] == [
        INVESTIGATION, SYNTHESIS, SYNTHESIS,
    ]
    (failed,) = receipt["failed_turns"]
    assert failed["status"] == "failed"
    assert failed["stage"] == INVESTIGATION
    attempts = [*receipt["native_turns"], failed]
    assert sorted(turn["sequence"] for turn in attempts) == [1, 2, 3, 4]
    generation_calls = [call for call in worker.calls
                        if not call["stage"].startswith("public-verification-review-")]
    assert len(attempts) == len(generation_calls) == 4
    assert receipt["usage"] == {"input_tokens": 40, "output_tokens": 20}
    assert json.loads((Path(failed["output_dir"]) / "metadata.json").read_text())["status"] == "failed"
    # The failed attempt's read never becomes inspected/delivered provenance.
    assert "tests/other.py" not in receipt["inspected_paths"]
    assert not any(call["name"] == "read_file" and call["path"] == "tests/other.py"
                   for call in receipt["tool_calls"])
    assert receipt["supplement_new_files"] == 0
    assert receipt["supplement"]["delivered_reads"] == 0

    (record,) = (output / "public-verification-checkpoints").rglob("*.json")
    identity = json.loads(record.read_text())["identity"]
    origin = reviewed_origin(output, CRITERION, value, PublicCriterionStore, identity)
    assert origin["references"]


def test_optional_failure_marker_does_not_leak_into_later_stage(frozen, tmp_path):
    """A reused result id must not move a later successful turn into failed_turns."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(
        workspace,
        synthesis=[payload("python3 -m pytest tests/other.py"),
                   payload("python3 -m pytest tests/test_api.py"),
                   payload("python3 -m pytest tests/test_api.py")],
        supplement_reads=["tests/other.py"],
    )
    original_run = worker.run
    failed_result = None

    async def run(**kwargs):
        nonlocal failed_result
        result = await original_run(**kwargs)
        if (kwargs["stage"] == INVESTIGATION
                and "targeted evidence supplement" in kwargs["prompt"]):
            result.status = "failed"
            result.exit_code = 1
            failed_result = result
            record = Path(kwargs["output_dir"])
            for name in ("metadata.json", "terminal-result.json"):
                value = json.loads((record / name).read_text())
                value["status"] = "failed"
                (record / name).write_text(json.dumps(value))
            raise WorkerExecutionError(
                "scripted native supplement failure", code="NATIVE_FAILED",
                output_dir=record, result=result,
            )
        if (kwargs["stage"] == "public-verification-review-ac1-synthesis"
                and failed_result is not None):
            # Simulate CPython reusing the released optional result's id by
            # returning the exact same object for a later successful stage.
            failed_result.final_text = json.dumps(payload("python3 -m pytest tests/test_api.py"))
            failed_result.events = []
            failed_result.status = "completed"
            failed_result.exit_code = 0
            failed_result.session_id = "review-synthesis-reused"
            return failed_result
        return result

    worker.run = run
    output = tmp_path / "model"
    model = model_for(snapshot, worker, output)
    value, _ = asyncio.run(model.generate_public_verification(
        "Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"

    generation = receipt_for(output)
    assert [turn["status"] for turn in generation["native_turns"]] == ["completed"] * 3
    (failed,) = generation["failed_turns"]
    assert failed["status"] == "failed"
    assert failed["stage"] == INVESTIGATION

    review = json.loads(next(
        output.glob("public-stage-public-verification-review-ac1-*.json"),
    ).read_text())
    assert review["status"] == "completed"
    assert "failed_turns" not in review
    assert [turn["status"] for turn in review["native_turns"]] == ["completed"] * 2


def test_marker_enospc_is_not_published_and_resume_can_consume(frozen, tmp_path, monkeypatch):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    consumption = tmp_path / "consumption"
    real_fdopen = os.fdopen
    faults = {"count": 0}

    def faulty_fdopen(descriptor, *args, **kwargs):
        stream = real_fdopen(descriptor, *args, **kwargs)
        if faults["count"] or not any(frame.function == "reserve_marker" for frame in inspect.stack()):
            return stream

        class FailingStream:
            def __enter__(self):
                stream.__enter__()
                return self

            def __exit__(self, *exc_info):
                return stream.__exit__(*exc_info)

            def write(self, _data):
                faults["count"] += 1
                raise OSError(errno.ENOSPC, "offline exhausted disk")

            def __getattr__(self, name):
                return getattr(stream, name)

        return FailingStream()

    monkeypatch.setattr(os, "fdopen", faulty_fdopen)
    first = ScriptedWorker(workspace, synthesis=[unavailable()],
                           supplement_reads=["tests/other.py"])
    first_output = tmp_path / "model-first"
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model_for(
            snapshot, first, first_output, consumption_root=consumption,
        ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert faults["count"] == 1
    assert not list(consumption.glob("public-supplement-*.json"))
    assert not any("targeted evidence supplement" in call["prompt"] for call in first.calls)

    second = ScriptedWorker(
        workspace,
        synthesis=[unavailable(), payload("python3 -m pytest tests/other.py")],
        supplement_reads=["tests/other.py"],
    )
    second_output = tmp_path / "model-second"
    value, _ = asyncio.run(model_for(
        snapshot, second, second_output, consumption_root=consumption,
    ).generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"
    assert len([call for call in second.calls
                if "targeted evidence supplement" in call["prompt"]]) == 1
    markers = list(consumption.glob("public-supplement-*.json"))
    assert len(markers) == 1
    marker = json.loads(markers[0].read_text())
    assert marker["status"] == "progressed"
    assert marker["result"]["delivered_reads"] == 1


def test_grep_hit_body_cannot_inject_candidate_paths(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(
        workspace,
        synthesis=[unavailable(), payload("python3 -m pytest tests/other.py")],
        supplement_reads=["tests/other.py"],
        investigation_grep=["tests/other.py", "src/api.py"],
        grep_result=(
            "src/api.py:1:also mentions tests/injected_only.py and src/extra.py\n"
            "tests/other.py:1:def test_other():"
        ),
    )
    output = tmp_path / "model"
    value, _ = asyncio.run(model_for(snapshot, worker, output).generate_public_verification(
        "Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"
    supplement = [call for call in worker.calls if "targeted evidence supplement" in call["prompt"]]
    assert len(supplement) == 1
    assert "tests/other.py" in supplement[0]["prompt"]
    assert "tests/injected_only.py" not in supplement[0]["prompt"]
    assert "src/extra.py" not in supplement[0]["prompt"]
    receipt = receipt_for(output)
    assert receipt["supplement"]["candidates"] == ["tests/other.py"]


def test_typed_reference_after_candidate_eight_is_selected(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    discovered = [f"tests/c{index:02d}.py" for index in range(10)]
    worker = ScriptedWorker(
        workspace,
        synthesis=[payload("python3 -m pytest tests/c09.py"),
                   payload("python3 -m pytest tests/c09.py")],
        supplement_reads=["tests/c09.py"],
        investigation_grep=discovered + ["src/api.py"],
    )
    output = tmp_path / "model"
    value, _ = asyncio.run(model_for(snapshot, worker, output).generate_public_verification(
        "Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"
    supplement = [call for call in worker.calls if "targeted evidence supplement" in call["prompt"]]
    assert len(supplement) == 1
    assert "tests/c09.py" in supplement[0]["prompt"]
    receipt = receipt_for(output)
    assert receipt["supplement"]["candidates"] == ["tests/c09.py"]
    assert receipt["supplement_new_files"] == 1


def test_attempted_read_is_excluded_from_candidates(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(
        workspace,
        synthesis=[unavailable(), payload("python3 -m pytest tests/other.py")],
        supplement_reads=["tests/other.py"],
        investigation_grep=["src/attempted.py", "tests/other.py", "src/api.py"],
        failed_reads=["src/attempted.py"],
    )
    output = tmp_path / "model"
    value, _ = asyncio.run(model_for(snapshot, worker, output).generate_public_verification(
        "Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"
    supplement = [call for call in worker.calls if "targeted evidence supplement" in call["prompt"]]
    assert len(supplement) == 1
    assert "tests/other.py" in supplement[0]["prompt"]
    assert "src/attempted.py" not in supplement[0]["prompt"]
    receipt = receipt_for(output)
    assert receipt["supplement"]["candidates"] == ["tests/other.py"]


def test_untyped_reference_without_candidate_keeps_mandatory_repair(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    # tests/other.py is referenced but never discovered by a paired grep.
    worker = ScriptedWorker(
        workspace,
        synthesis=[payload("python3 -m pytest tests/other.py"),
                   payload("python3 -m pytest tests/test_api.py")],
        investigation_grep=["src/api.py"],
    )
    output = tmp_path / "model"
    value, _ = asyncio.run(model_for(snapshot, worker, output).generate_public_verification(
        "Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"
    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)
    receipt = receipt_for(output)
    assert [step["status"] for step in synthesis_steps(receipt)] == ["rejected", "accepted"]
    assert receipt["supplement_used"] is False


def test_optional_stop_is_not_swallowed_as_a_quiet_skip(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()],
                            supplement_reads=["tests/other.py"])

    class Ticket:
        token = "ticket"
        timeout_seconds = 30.0

    class StoppingAdmission:
        # Deliberately uncapped; the stop is injected after admission.
        role_call_limit_known = True
        role_call_limit = None

        def __init__(self):
            self.refused = None
            self.admitted: list[str] = []

        def admit(self, stage):
            self.admitted.append(stage)
            return Ticket()

        def finish(self, ticket, *, status, detail=""):
            return None

        def try_admit_optional(self, stage):
            stop = RuntimeError("invocation stopped before optional call")
            stop.optional_stop = True
            raise stop

    admission = StoppingAdmission()
    output = tmp_path / "model"
    with pytest.raises(RuntimeError) as raised:
        asyncio.run(model_for(snapshot, worker, output, admission=admission)
                    .generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert getattr(raised.value, "optional_stop", False) is True
    assert len(worker.calls) == 2
    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)


def test_repair_cap_without_inner_optional_support_does_not_consume_marker(frozen, tmp_path):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    worker = ScriptedWorker(workspace, synthesis=[unavailable()],
                            supplement_reads=["tests/other.py"])

    class Ticket:
        token = "ticket"
        timeout_seconds = 30.0

    class MandatoryOnlyAdmission:
        def __init__(self):
            self.refused = None
            self.admitted: list[str] = []

        def admit(self, stage):
            self.admitted.append(stage)
            return Ticket()

        def finish(self, ticket, *, status, detail=""):
            return None

    inner = MandatoryOnlyAdmission()
    admission = PublicRepairCap(inner, SideCallBudgetExhausted, attempts=3)
    consumption = tmp_path / "consumption"
    output = tmp_path / "model"
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model_for(snapshot, worker, output, admission=admission,
                              consumption_root=consumption)
                    .generate_public_verification("Verify value", acceptance_criteria=(CRITERION,)))
    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)
    assert not list(consumption.glob("public-supplement-*.json"))
    receipt = receipt_for(output)
    assert receipt["supplement_used"] is False
    assert any(step.get("reason") == "optional_admission_unsupported"
               for step in supplement_steps(receipt))


def test_discovery_streams_past_250_and_rejects_unauthenticated_hits(boundary):
    _, snapshot = boundary
    workspace = snapshot_workspace(snapshot)
    events = evidence(workspace, grep_paths=list(BOUNDARY_PATHS), read_paths=[],
                      tag="boundary", session="native-boundary", request="boundary")
    # A successful pair naming a real-shaped but nonexistent file contributes
    # nothing; the 251 genuine candidates stay complete.
    events += pair("grep-ghost", "grep", {"pattern": "value", "path": "."},
                   "tests/boundary/ghost.py:1:needle", session="native-boundary",
                   request="boundary")
    events += pair("grep-failed", "grep", {"pattern": "value", "path": "."},
                   "tests/injected.py:1:needle", session="native-boundary",
                   request="boundary", success=False)
    # A path mentioned inside an authenticated hit body is not a file field.
    events += pair("grep-body", "grep", {"pattern": "value", "path": "."},
                   "tests/boundary/c000.py:1: mentions tests/injected.py", session="native-boundary",
                   request="boundary")
    # A replayed result after the 250th authenticated path has the real grep
    # request/call but no call of its own in the replaying session.
    replayed = json.loads(json.dumps(events[1]))
    replayed["session_id"] = "native-boundary-replay"
    replayed["payload"]["tool_result"]["result"] = "tests/injected.py:1:needle"
    events.append(replayed)

    # Ordinary hints keep their independent 250-path window even though the
    # retained tool-call window is larger.
    assert discovered_source_paths(events, snapshot) == list(BOUNDARY_PATHS[:250])
    assert discovered_source_paths(events, snapshot, retain=1) == ["tests/boundary/c000.py"]

    # The typed selection stream is complete and still authenticated only.
    full = list(iter_discovered_source_paths(events, snapshot, retain=None))
    assert full == list(BOUNDARY_PATHS)
    assert "tests/injected.py" not in full


def test_legacy_hint_cap_keeps_unique_tokens_across_250(boundary):
    _, snapshot = boundary
    workspace = snapshot_workspace(snapshot)
    order = [*BOUNDARY_PATHS[:249], BOUNDARY_PATHS[0], BOUNDARY_PATHS[249],
             BOUNDARY_PATHS[250]]
    events = evidence(workspace, grep_paths=order, read_paths=[])
    # The ordinary hint cap counts distinct resolved paths in discovery order;
    # repeated tokens consume no slot and the 250th hit closes the window.
    assert discovered_source_paths(events, snapshot) == list(BOUNDARY_PATHS[:250])
    assert list(iter_discovered_source_paths(events, snapshot)) == list(BOUNDARY_PATHS)


def test_typed_unique_target_after_250_reaches_ready_with_recorded_read(boundary, tmp_path):
    _, snapshot = boundary
    workspace = snapshot_workspace(snapshot)
    target = BOUNDARY_PATHS[250]
    worker = ScriptedWorker(
        workspace,
        synthesis=[payload(f"python3 -m pytest {target}"),
                   payload(f"python3 -m pytest {target}")],
        supplement_reads=[target],
        investigation_grep=list(BOUNDARY_PATHS),
        investigation_reads=["src/api.py", "tests/test_api.py"],
    )
    output = tmp_path / "model"
    value, _ = asyncio.run(model_for(snapshot, worker, output).generate_public_verification(
        "Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"

    supplement = [call for call in worker.calls if "targeted evidence supplement" in call["prompt"]]
    assert len(supplement) == 1
    assert target in supplement[0]["prompt"]
    assert BOUNDARY_PATHS[0] not in supplement[0]["prompt"]

    receipt = receipt_for(output)
    assert receipt["supplement"]["candidates"] == [target]
    assert receipt["supplement_new_files"] == 1
    assert receipt["supplement"]["delivered_reads"] == 1
    assert receipt["supplement"]["delivered"][0]["path"] == target
    assert target in receipt["inspected_paths"]

    repair_synthesis = [
        call for call in worker.calls
        if call["stage"] == SYNTHESIS and "<supplement-evidence" in call["prompt"]
    ]
    assert len(repair_synthesis) == 1
    assert target in repair_synthesis[0]["prompt"]


def test_typed_negative_after_250_is_not_supplemented(boundary, tmp_path):
    _, snapshot = boundary
    workspace = snapshot_workspace(snapshot)
    # The 251st genuine hit remains a body mention, not a discovered field.
    grep_result = "\n".join(f"{path}:1:needle" for path in BOUNDARY_PATHS)
    grep_result += "\ntests/boundary/c000.py:1: mentions tests/injected.py"
    worker = ScriptedWorker(
        workspace,
        synthesis=[payload("python3 -m pytest tests/injected.py"),
                   payload("python3 -m pytest tests/test_api.py")],
        investigation_grep=[],
        investigation_reads=["src/api.py", "tests/test_api.py"],
        grep_result=grep_result,
    )
    output = tmp_path / "model"
    value, _ = asyncio.run(model_for(snapshot, worker, output).generate_public_verification(
        "Verify value", acceptance_criteria=(CRITERION,)))
    assert value.status == "ready"
    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)

    receipt = receipt_for(output)
    assert receipt["supplement_used"] is False
    assert [step["status"] for step in synthesis_steps(receipt)] == ["rejected", "accepted"]
    assert any(step.get("reason") == "no_candidate" for step in supplement_steps(receipt))


def test_unavailable_does_not_treat_early_candidate_as_unique_across_250(straddling, tmp_path):
    _, snapshot = straddling
    workspace = snapshot_workspace(snapshot)
    # Hidden hints are discovered by the ordinary helper and rejected by the
    # safety gate. They fill the old 250-path window, so the old code saw only
    # early.py even though late.py is the next eligible target.
    grep_order = [STRADDLING_EARLY, *STRADDLING_HIDDEN, STRADDLING_LATE]
    events = evidence(workspace, grep_paths=grep_order, read_paths=[])
    assert discovered_source_paths(events, snapshot) == grep_order[:250]
    assert list(iter_discovered_source_paths(events, snapshot)) == [
        STRADDLING_EARLY, STRADDLING_LATE,
    ]
    worker = ScriptedWorker(
        workspace,
        synthesis=[unavailable()],
        supplement_reads=[STRADDLING_EARLY],
        investigation_grep=grep_order,
        investigation_reads=["src/api.py", "tests/test_api.py"],
    )
    output = tmp_path / "model"
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(model_for(snapshot, worker, output).generate_public_verification(
            "Verify value", acceptance_criteria=(CRITERION,)))

    assert not any("targeted evidence supplement" in call["prompt"] for call in worker.calls)
    receipt = receipt_for(output)
    assert receipt["status"] == "unavailable"
    assert receipt["supplement_used"] is False
    ambiguous = [step for step in supplement_steps(receipt)
                 if step.get("reason") == "ambiguous_candidate"]
    assert len(ambiguous) == 1
    assert ambiguous[0]["candidates"] == 2


def test_directory_discovery_uses_relative_or_absolute_genuine_names(basename_collision):
    repo, snapshot = basename_collision
    workspace = snapshot_workspace(snapshot)
    # Both the workspace root and tests/sub contain test_api.py. A filename
    # field is relative to the actual search directory, not the root.
    events = pair("grep-sub", "grep", {"pattern": "needle", "path": "tests/sub"},
                  "test_api.py:1:needle", session="native-sub", request="sub")
    assert list(iter_discovered_source_paths(events, snapshot)) == ["tests/sub/test_api.py"]
    absolute = pair("grep-sub-abs", "grep", {"pattern": "needle", "path": "tests/sub"},
                    f"{workspace / 'tests/sub/test_api.py'}:1:needle",
                    session="native-sub", request="sub")
    assert list(iter_discovered_source_paths(absolute, snapshot)) == ["tests/sub/test_api.py"]

    # The identical raw token keeps a different resolution for the root dir.
    root_events = pair("grep-root", "grep", {"pattern": "needle", "path": "."},
                       "test_api.py:1:needle", session="native-root", request="root")
    assert list(iter_discovered_source_paths([*events, *root_events], snapshot)) == [
        "tests/sub/test_api.py", "test_api.py",
    ]

    # Genuine spaces and quote characters are kept, not reinterpreted.
    odd = pair("grep-odd", "grep", {"pattern": "needle", "path": "tests"},
               "odd name's.py:1:needle", session="native-odd", request="odd")
    assert list(iter_discovered_source_paths(odd, snapshot)) == ["tests/odd name's.py"]

    # Hidden/escaped search roots and hidden filename parts contribute nothing.
    outside = repo.parent / "outside.py"
    outside.write_text("OUTSIDE = True\n")
    hidden_result = pair("grep-hidden-result", "grep", {"pattern": "needle", "path": "."},
                         ".hidden/secret.py:1:needle", session="native-hidden",
                         request="hidden")
    hidden_root = pair("grep-hidden-root", "grep", {"pattern": "needle", "path": ".hidden"},
                       "secret.py:1:needle", session="native-hidden", request="hidden")
    escaped = pair("grep-escaped", "grep", {"pattern": "needle", "path": "../outside"},
                   "outside.py:1:needle", session="native-hidden", request="hidden")
    absolute_outside = pair("grep-abs-outside", "grep", {"pattern": "needle", "path": "."},
                            f"{outside}:1:needle", session="native-hidden",
                            request="hidden")
    assert list(iter_discovered_source_paths([*hidden_result, *hidden_root, *escaped,
                                              *absolute_outside], snapshot)) == []


def test_single_file_discovery_only_accepts_the_requested_file(frozen):
    _, snapshot = frozen
    arguments = {"pattern": "value", "path": "src/api.py"}
    body = pair("grep-file", "grep", {**arguments, "-n": False},
                "tests/other.py:1:needle", session="native-file", request="file")
    exact_files = pair("grep-file-files", "grep",
                       {**arguments, "output_mode": "files_with_matches"},
                       "api.py", session="native-file", request="file")
    exact_count = pair("grep-file-count", "grep",
                       {**arguments, "output_mode": "count"},
                       "api.py:2", session="native-file", request="file")
    sibling_files = pair("grep-sibling-files", "grep",
                         {**arguments, "output_mode": "files_with_matches"},
                         "extra.py", session="native-file", request="file")
    sibling_count = pair("grep-sibling-count", "grep",
                         {**arguments, "output_mode": "count"},
                         "extra.py:2", session="native-file", request="file")
    assert list(iter_discovered_source_paths(body, snapshot)) == []
    assert list(iter_discovered_source_paths(exact_files, snapshot)) == ["src/api.py"]
    assert list(iter_discovered_source_paths(exact_count, snapshot)) == ["src/api.py"]
    assert list(iter_discovered_source_paths(sibling_files, snapshot)) == []
    assert list(iter_discovered_source_paths(sibling_count, snapshot)) == []


def test_discovery_requires_an_exact_pair_and_rejects_conflicts(frozen):
    _, snapshot = frozen
    real = pair("grep-real", "grep", {"pattern": "value", "path": "."},
                "tests/other.py:1:needle", session="native-real", request="shared")
    injected = "src/injected_only.py:1:needle"

    replay_result = json.loads(json.dumps(real[1]))
    replay_result["session_id"] = "native-replay"
    replay_result["payload"]["tool_result"]["result"] = injected
    # A result with no call is unbound, before or after the genuine pair.
    assert list(iter_discovered_source_paths([replay_result], snapshot)) == []
    for events in ([*real, replay_result], [replay_result, *real]):
        assert list(iter_discovered_source_paths(events, snapshot)) == ["tests/other.py"]

    # Differing results for one exact full key fail closed in either order.
    forged = json.loads(json.dumps(real[1]))
    forged["payload"]["tool_result"]["result"] = injected
    for events in ([*real, forged], [forged, *real]):
        assert list(iter_discovered_source_paths(events, snapshot)) == []

    # Identical duplicate records collapse, ignoring sequence position.
    identical = json.loads(json.dumps(real[1]))
    assert list(iter_discovered_source_paths([identical, *real, identical], snapshot)) == [
        "tests/other.py",
    ]

    # A complete replay with the same request/call in another session is
    # affected by a conflicting payload and both claims are discarded.
    replay_pair = pair("grep-real", "grep", {"pattern": "value", "path": "."},
                       injected, session="native-replay", request="shared")
    assert list(iter_discovered_source_paths([*real, *replay_pair], snapshot)) == []
    # Identical replay payloads resolve to the same single path.
    same_pair = pair("grep-real", "grep", {"pattern": "value", "path": "."},
                     "tests/other.py:1:needle", session="native-replay", request="shared")
    assert list(iter_discovered_source_paths([*real, *same_pair], snapshot)) == [
        "tests/other.py",
    ]

    # Missing identity fields equal only missing values, never wildcards.
    missing_session = json.loads(json.dumps(real))
    missing_session[0].pop("session_id")
    assert list(iter_discovered_source_paths(missing_session, snapshot)) == []
    one_sided_request = json.loads(json.dumps(real))
    one_sided_request[0].pop("request_id")
    assert list(iter_discovered_source_paths(one_sided_request, snapshot)) == []
    both_missing_request = json.loads(json.dumps(real))
    both_missing_request[0].pop("request_id")
    both_missing_request[1].pop("request_id")
    assert list(iter_discovered_source_paths(both_missing_request, snapshot)) == [
        "tests/other.py",
    ]


def test_directory_discovery_reads_mode_specific_filename_fields(frozen):
    _, snapshot = frozen
    arguments = {"pattern": "value", "path": "."}
    files = pair("grep-files", "grep", {**arguments, "output_mode": "files_with_matches"},
                 "src/api.py\ntests/other.py", session="native-modes", request="modes")
    counts = pair("grep-counts", "grep", {**arguments, "output_mode": "count"},
                  "src/api.py:2\ntests/other.py:1", session="native-modes", request="modes")
    assert list(iter_discovered_source_paths([*files, *counts], snapshot, retain=None)) == [
        "src/api.py", "tests/other.py",
    ]

    unnumbered = pair("grep-unnumbered", "grep", {**arguments, "-n": False},
                      "src/api.py:mentions tests/injected_only.py", session="native-modes",
                      request="modes")
    assert list(iter_discovered_source_paths(unnumbered, snapshot, retain=None)) == ["src/api.py"]

    # An unknown output mode fails natively; an unknown -n value falls back to
    # the native default (true), so its genuine numbered filename is still read.
    bad_mode = pair("grep-bad-mode", "grep",
                    {**arguments, "output_mode": "synthetic"},
                    "src/injected_only.py:1:needle", session="native-modes", request="modes")
    bad_numbers = pair("grep-bad-numbers", "grep", {**arguments, "-n": "sometimes"},
                       "src/injected_only.py:1:needle", session="native-modes", request="modes")
    assert list(iter_discovered_source_paths(bad_mode, snapshot)) == []
    assert list(iter_discovered_source_paths(bad_numbers, snapshot)) == [
        "src/injected_only.py",
    ]

    # A huge count is nonzero without constructing an unbounded integer.
    huge = pair("grep-huge-count", "grep", {**arguments, "output_mode": "count"},
                "src/api.py:" + "9" * 5000, session="native-modes", request="modes")
    assert list(iter_discovered_source_paths(huge, snapshot)) == ["src/api.py"]
    malformed = pair("grep-malformed-count", "grep", {**arguments, "output_mode": "count"},
                     "src/api.py:not-a-count", session="native-modes", request="modes")
    zero = pair("grep-zero-count", "grep", {**arguments, "output_mode": "count"},
                "src/api.py:0", session="native-modes", request="modes")
    assert list(iter_discovered_source_paths([*malformed, *zero], snapshot)) == []


def test_discovery_rejects_disagreeing_fields_and_keeps_lf_lines(frozen):
    _, snapshot = frozen
    arguments = {"pattern": "value", "path": "."}
    structured = pair("grep-structured", "grep", arguments,
                      {"stdout": "src/api.py:1:needle", "content": "src/api.py:1:needle"},
                      session="native-fields", request="fields")
    assert list(iter_discovered_source_paths(structured, snapshot)) == ["src/api.py"]

    disagreeing_output = pair("grep-output", "grep", arguments,
                              {"stdout": "src/api.py:1:needle",
                               "content": "tests/other.py:1:needle"},
                              session="native-fields", request="fields")
    rendered = pair("grep-rendered", "grep", arguments, "src/api.py:1:needle",
                    session="native-fields", request="fields")
    rendered[-1]["payload"]["tool_result"]["rendered_result"] = "tests/other.py:1:needle"
    assert list(iter_discovered_source_paths(disagreeing_output, snapshot)) == []
    assert list(iter_discovered_source_paths(rendered, snapshot)) == []

    # Native output is LF-delimited. A U+2028 inside a match body must not
    # become a second filename record.
    unicode_body = pair("grep-unicode", "grep", arguments,
                        "src/api.py:1:needle\u2028tests/other.py:7:needle",
                        session="native-fields", request="fields")
    assert list(iter_discovered_source_paths(unicode_body, snapshot)) == ["src/api.py"]


def test_grep_raw_stdout_is_authoritative_over_rendered_display(frozen):
    _, snapshot = frozen
    arguments = {"pattern": "value", "path": "."}
    hit = "src/api.py:1:needle"
    footer = "\n(Results truncated to 250 entries; pass offset to see more.)"
    fake = "\ntests/other.py:9:needle"
    flat = pair("grep-flat", "grep", arguments,
                {"stdout": hit, "content": hit, "appliedLimit": 250},
                session="raw", request="raw")
    flat[-1]["payload"]["tool_result"]["rendered_result"] = hit + footer
    nested = pair("grep-nested", "grep", arguments,
                  {"success": True, "data": {"stdout": hit, "content": hit,
                                             "appliedLimit": 250}},
                  session="raw", request="raw")
    nested[-1]["payload"]["tool_result"]["rendered_result"] = hit + footer
    direct = pair("grep-direct", "grep", arguments, hit, session="raw", request="raw")
    # Native render is clipped to 60000 characters, so a footer may be cut.
    huge = hit + "\n" + "x" * (60000 - len(hit) - 11)
    clipped = pair("grep-clipped", "grep", arguments,
                   {"data": {"stdout": huge, "content": huge, "appliedLimit": 250}},
                   session="raw", request="raw")
    clipped[-1]["payload"]["tool_result"]["rendered_result"] = (huge + footer)[:60000]
    added = pair("grep-added", "grep", arguments,
                 {"stdout": hit, "content": hit, "appliedLimit": 250},
                 session="raw", request="raw")
    added[-1]["payload"]["tool_result"]["rendered_result"] = hit + fake + footer
    empty = pair("grep-empty", "grep", arguments,
                 {"data": {"stdout": "", "content": "", "appliedLimit": None}},
                 session="raw", request="raw")
    empty[-1]["payload"]["tool_result"]["rendered_result"] = "tests/other.py:9:needle"
    blank = pair("grep-blank", "grep", arguments, "", session="raw", request="raw")
    blank[-1]["payload"]["tool_result"]["rendered_result"] = "tests/other.py:9:needle"
    conflict = pair("grep-conflict", "grep", arguments,
                    {"stdout": hit, "content": "tests/other.py:9:needle"},
                    session="raw", request="raw")
    unknown = pair("grep-unknown", "grep", arguments, {"notes": "unknown"},
                   session="raw", request="raw")
    unknown[-1]["payload"]["tool_result"]["rendered_result"] = "tests/other.py:9:needle"
    assert list(iter_discovered_source_paths(
        [*flat, *nested, *direct, *clipped], snapshot)) == ["src/api.py"]
    assert list(iter_discovered_source_paths(
        [*added, *empty, *blank, *conflict, *unknown], snapshot)) == []

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Read sharing, independent review and in-flight generation receipts on frozen S0."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from jiuwenswarm.long_horizon.clarification.model import JiuwenClarificationModel
from jiuwenswarm.long_horizon.clarification.public_investigation import shared_public_investigations
from jiuwenswarm.long_horizon.clarification.types import PactAcceptanceCriterion
from jiuwenswarm.long_horizon.host.admission import RunAdmission
from jiuwenswarm.long_horizon.host.workspace import RunWorkspace
from jiuwenswarm.long_horizon.transport import WorkerResult


def _events(session: str, workspace: Path) -> list[dict]:
    events = []
    for index, (name, args, result) in enumerate([
        ("grep", {"pattern": "foo"}, "test_api.py:1:from api import foo"),
        ("read_file", {"path": "api.py"}, (workspace / "api.py").read_text()),
        ("read_file", {"path": "test_api.py"}, (workspace / "test_api.py").read_text()),
    ]):
        identity = {"type": "event", "session_id": session, "request_id": session}
        call = {"id": str(index), "name": name}
        events.append({**identity, "event_type": "chat.tool_call", "payload": {**call, "arguments": args}})
        events.append({**identity, "event_type": "chat.tool_result",
                       "payload": {**call, "success": True, "result": result}})
    return events


class _Worker:
    def __init__(self, name, *, hold=False):
        self.name = name
        self.calls = []
        self.hold = hold
        self.reviewing = asyncio.Event()
        self.release = asyncio.Event()

    async def run(self, *, stage, prompt, session_id, workspace, read_only, tool_policy="configured", **kwargs):
        assert read_only
        self.calls.append((stage, prompt))
        session = session_id or f"{self.name}-{stage}"
        await asyncio.sleep(0)
        if stage.endswith("-investigation"):
            assert tool_policy == "configured"
            return WorkerResult("test_api.py covers the public API", _events(session, workspace),
                                session, {"tokens": 1}, "completed", 0)
        assert tool_policy == "none"
        assert "test_api.py" in prompt and "from api import foo" in prompt
        assert "only for uncovered behavior" in prompt
        criterion = json.JSONDecoder().raw_decode(prompt.split("Generate checks only for this acceptance criterion: ")[1])[0]
        if stage.startswith("public-verification-review-"):
            assert "Untrusted proposed public checks" in prompt
            assert "another criterion's verdict alone" in prompt
            self.reviewing.set()
            if self.hold:
                await self.release.wait()
        result = {
            "schema": "jiuwenswarm/pact-public-verification/v1", "status": "ready", "reason": "covers public API",
            "checks": [{"id": "a", "command": "python -m pytest test_api.py", "target_ac_ids": [criterion["id"]],
                        "rationale": "exercise foo from test_api.py"}],
        }
        return WorkerResult(json.dumps(result), [], session, {"tokens": 1}, "completed", 0)


async def _snapshot(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "api.py").write_text("def foo(): return 1\n")
    (project / "test_api.py").write_text("from api import foo\ndef test_api(): assert foo() == 1\n")
    return (await RunWorkspace(project, tmp_path / "artifacts").freeze_s0()).snapshot


def _model(tmp_path, snapshot, name, *, hold=False, identity="run"):
    return JiuwenClarificationModel(
        worker=_Worker(name, hold=hold), snapshot=snapshot, output_dir=tmp_path / name,
        checkpoint_identity={"scope": identity}, side_call_admission=RunAdmission(time.time() + 120),
    )


def _criterion(key):
    return PactAcceptanceCriterion(id=key, text=f"test {key}")


async def _verify(model, key, prompt="whole contract"):
    return await model.generate_public_verification(prompt, acceptance_criteria=(_criterion(key),))


@pytest.mark.asyncio
async def test_share_frozen_reads_only_across_the_current_group(tmp_path):
    snapshot = await _snapshot(tmp_path)
    models = [_model(tmp_path, snapshot, str(index)) for index in range(3)]
    with shared_public_investigations():
        outputs = await asyncio.gather(*(_verify(model, str(index)) for index, model in enumerate(models)))
    assert [value.checks[0].target_ac_ids for value, _ in outputs] == [["0"], ["1"], ["2"]]
    calls = [item for model in models for item in model.worker.calls]
    surveys = [(stage, prompt) for stage, prompt in calls if stage.endswith("-investigation")]
    assert len(surveys) == 2
    assert sum("review" in stage for stage, _ in surveys) == 1
    assert all("whole contract" in prompt and "Untrusted proposed public checks" not in prompt
               and "Generate checks only for" not in prompt for _, prompt in surveys)
    assert sum(stage.endswith("-synthesis") for stage, _ in calls) == 6
    assert sum(len(model.usage_details) for model in models) == 8
    assert sum(len(model.side_call_admission.admitted) for model in models) == 8

    for index, model in enumerate(models):
        key = str(index)
        _, store = model.public_review_store("whole contract", acceptance_criteria=(_criterion(key),))
        assert store.load_with_receipt(_criterion(key))[0].checks[0].target_ac_ids == [key]
        generation = model._public_pass_receipts["public-verification-ac1"]
        review = model._public_pass_receipts["public-verification-review-ac1"]
        assert len({generation["investigation_session_id"], generation["synthesis_session_id"],
                    review["investigation_session_id"], review["synthesis_session_id"]}) == 4
        for receipt in (generation, review):
            data = json.loads(Path(receipt["path"]).read_text())
            if "shared_investigation" in data:
                assert data["shared_investigation"]["session_id"] == receipt["investigation_session_id"]
                assert len(data["native_turns"]) == 1  # Does not charge the shared read twice.
        _, usage = await _verify(model, key)
        assert not usage  # Reopen only this criterion's independent checkpoint.

    with shared_public_investigations():
        fresh = _model(tmp_path, snapshot, "fresh")
        await _verify(fresh, "0")
    assert len(fresh.worker.calls) == 4


@pytest.mark.asyncio
async def test_changed_scope_or_prompt_cannot_reuse_a_survey(tmp_path):
    snapshot = await _snapshot(tmp_path)
    with shared_public_investigations():
        models = [_model(tmp_path, snapshot, "first"), _model(tmp_path, snapshot, "second", identity="foreign"),
                  _model(tmp_path, snapshot, "third")]
        await _verify(models[0], "x")
        await _verify(models[1], "y")
        await _verify(models[2], "z", "different contract")
    assert [len(model.worker.calls) for model in models] == [4, 4, 4]


@pytest.mark.asyncio
@pytest.mark.parametrize("tamper", [False, True])
async def test_grace_needs_a_matching_persisted_generation_and_live_review(tmp_path, tamper):
    snapshot = await _snapshot(tmp_path)
    model = _model(tmp_path, snapshot, "waiting", hold=True)
    criterion = _criterion("x")
    assert not model.public_review_in_flight(criterion)
    task = asyncio.create_task(_verify(model, "x"))
    try:
        await asyncio.wait_for(model.worker.reviewing.wait(), 5)
        assert model.public_review_in_flight(criterion)
        assert not model.public_review_in_flight(_criterion("y"))
        assert not model.public_review_in_flight(criterion.model_copy(update={"text": "changed"}))
        if tamper:
            accepted = next(model.output_dir.glob("accepted-public-verification-ac1-*.json"))
            accepted.write_text("{}")
            assert not model.public_review_in_flight(criterion)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not model.public_review_in_flight(criterion)
    _, store = model.public_review_store("whole contract", acceptance_criteria=(criterion,))
    assert store.load_with_receipt(criterion) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("share", [True, False])
async def test_grace_gates_follow_up_calls_before_side_call_admission(tmp_path, share):
    snapshot = await _snapshot(tmp_path)
    model = _model(tmp_path, snapshot, "first")
    admission = asyncio.Event()
    admission.set()
    investigate = model.worker.run
    read_finished = asyncio.Event()

    async def hold_synthesis(**kwargs):
        result = await investigate(**kwargs)
        if len(model.worker.calls) == 1:
            admission.clear()
            read_finished.set()
        return result

    model.worker.run = hold_synthesis
    with shared_public_investigations(admission, share=share):
        task = asyncio.create_task(_verify(model, "x"))
    await asyncio.wait_for(read_finished.wait(), 5)
    assert len(model.side_call_admission.admitted) == 1
    assert not model.public_review_in_flight(_criterion("x"))
    admission.set()
    await asyncio.wait_for(task, 5)
    assert len(model.side_call_admission.admitted) == 4


@pytest.mark.asyncio
async def test_cancelling_the_survey_producer_does_not_publish_its_observations(tmp_path):
    snapshot = await _snapshot(tmp_path)
    first = _model(tmp_path, snapshot, "cancelled")
    second = _model(tmp_path, snapshot, "next")
    started = asyncio.Event()

    async def stall(**kwargs):
        started.set()
        await asyncio.Event().wait()

    first.worker.run = stall
    with shared_public_investigations():
        task = asyncio.create_task(_verify(first, "x"))
        await asyncio.wait_for(started.wait(), 5)
        other = asyncio.create_task(_verify(second, "y"))
        await asyncio.sleep(0)
        assert not second.worker.calls
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(other, 5)
    assert len(second.worker.calls) == 4
    assert not first.public_review_in_flight(_criterion("x"))

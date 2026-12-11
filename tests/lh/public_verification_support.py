# Copyright (c) 2026 Chrys. All rights reserved.

"""Synthetic native doubles shared by the public-verification tests.

The fixture deliberately executes the real bounded public stage; the doubles
only supply native service/runner shapes. Importing this module from test
modules keeps one fixture identity even when pytest imports those modules by
their file names.
"""

from __future__ import annotations

import sys
import types
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.lh.planning_checkpoint import NativeArtifactInvalid
from jiuwenswarm.lh.plugins.native import NativeClarification
from jiuwenswarm.lh.ports import ClarificationContext

CONTRACT = {
    "schema": "pact-runtime/goal-contract/v1",
    "goal": "Synthetic original requirement",
    "acceptance_criteria": [{"id": "ac1", "text": "The synthetic behavior holds."}],
    "non_goals": [],
}
PLAN = {
    "schema": "pact-runtime/initial-plan/v1",
    "constraints": [],
    "missions": [
        {
            "id": "m1",
            "objective": "Implement the synthetic behavior.",
            "target_ac_ids": ["ac1"],
            "dependencies": [],
            "verification_intent": "Check the synthetic behavior.",
        }
    ],
}


class Exhausted(RuntimeError):
    pass


class Stopped(Exhausted):
    pass


class NativeIntegrity(RuntimeError):
    pass


budget_module = types.ModuleType("synthetic_native_clarification.budget")
budget_module.SideCallIntegrityError = NativeIntegrity
sys.modules.setdefault("synthetic_native_clarification", types.ModuleType("synthetic_native_clarification"))
sys.modules.setdefault("synthetic_native_clarification.budget", budget_module)


class Model:
    def __init__(self, value):
        self.value = value
        self.acceptance_criteria = [SimpleNamespace(**row) for row in value.get("acceptance_criteria", [])]

    def model_dump(self, **kwargs):
        return dict(self.value)

    def model_dump_json(self, **kwargs):
        return str(self.value)


@dataclass
class Admission:
    refuse_at: int | None = None
    admitted: list[str] = field(default_factory=list)
    refused: str | None = None

    def admit(self, stage):
        if self.refuse_at is not None and len(self.admitted) >= self.refuse_at:
            self.refused = "deadline"
            raise Exhausted("trial budget refused " + stage)
        self.admitted.append(stage)
        return SimpleNamespace(token=stage)

    def finish(self, ticket, *, status, detail=""):
        pass


class Verification:
    def __init__(self, checks):
        self.checks = checks

    def validate_coverage(self, ids):
        assert {check["target_ac_ids"][0] for check in self.checks} == ids

    def model_dump(self, **kwargs):
        return {"status": "ready", "checks": self.checks}


class Runner:
    """Mimics a native per-criterion verifier: every reply is admitted, then repaired."""

    def __init__(self, context, mode):
        self.context, self.mode = context, mode

    async def generate_public_verification(self, prompt, *, acceptance_criteria):
        assert "Goal Contract" in prompt and "Initial Plan" in prompt
        if self.mode == "stopped":
            raise Stopped("invocation stopped")
        if self.mode == "integrity":
            raise NativeIntegrity("frozen view changed")
        if self.mode == "invalid_native":
            raise NativeArtifactInvalid("native public verification did not pass its own contract")
        for attempt in range(1, 7):
            self.context.admission.admit(f"requirement-clarification-public-verification:ac1:attempt-{attempt}")
            if self.mode == "valid":
                checks = [{"id": "ac1-check1", "command": "python3 -c 'assert 1'", "target_ac_ids": ["ac1"]}]
                return Verification(checks), {}
        raise Exhausted("Public verifier repair budget exhausted")


class Service:
    def __init__(self, runner):
        self.runner = runner

    async def generate_pact_input(self, *, generate_public_verification, **kwargs):
        # Goal/Plan never wait for the optional verification stage.
        assert generate_public_verification is False
        return SimpleNamespace(
            goal_contract=Model(CONTRACT),
            initial_plan=Model(PLAN),
            public_verification=None,
        ), ()


def plugin(mode):
    value = NativeClarification.__new__(NativeClarification)
    value.artifacts = SimpleNamespace(exhausted=Exhausted, stopped=Stopped)
    value._service = Service
    value._types = SimpleNamespace(__package__="synthetic_native_clarification")
    value._revision = lambda **kwargs: SimpleNamespace(rendered="Synthetic original requirement")
    value._side_args = SimpleNamespace(verify_command=None)
    value._active_clarification = None
    value.public_verification_degradation = None

    async def planning_runner(context, original_task):
        return Runner(context, mode)

    async def frozen_input_options(runner, original_task):
        return {}

    value.planning_runner = planning_runner
    value.frozen_input_options = frozen_input_options
    return value


def context(admission, deadline=None):
    return ClarificationContext(None, None, "synthetic", Path("unused"), admission, deadline)


async def run(mode, admission=None, deadline=None):
    native = plugin(mode)
    admission = admission or Admission()
    payload = await native.generate_pact_input(
        context(admission, deadline), SimpleNamespace(delta=""), "Synthetic original requirement", hints=""
    )
    return native, admission, payload


class RaisingRunner(Runner):
    """Raises an exact exception from the full parallel-review path."""

    public_concurrency = 2
    public_runner_factory = staticmethod(lambda: None)

    def __init__(self, context, behavior):
        super().__init__(context, "raising")
        self.behavior = behavior
        self.raised = None

    async def generate_public_verification(self, prompt, *, acceptance_criteria):
        assert "Goal Contract" in prompt and "Initial Plan" in prompt
        self.raised = self.behavior(self)
        raise self.raised


def raising_plugin(behavior):
    native = plugin("raise")
    # Only the full-suite opt-in and exception hook differ from the shared fake.
    native._side_args = SimpleNamespace(
        verify_command=None, workflow="suite", external_regression_context="",
    )
    native.public_criterion_concurrency = 2
    native.resume_completed_planning = True
    native._runner_factory = None
    native._test_runner = None

    async def planning_runner(context, original_task):
        native._test_runner = RaisingRunner(context, behavior)
        return native._test_runner

    native.planning_runner = planning_runner
    return native


async def run_raising(behavior):
    native = raising_plugin(behavior)
    admission = Admission()
    with pytest.raises(Exhausted) as caught:
        await native.generate_pact_input(
            context(admission), SimpleNamespace(delta=""), "Synthetic original requirement", hints=""
        )
    return native, admission, native._test_runner, caught.value.public_review

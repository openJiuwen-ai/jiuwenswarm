# Copyright (c) 2026 Chrys. All rights reserved.

"""Invalid generated public verification degrades; it never stops PACT planning.

Synthetic native service/runner doubles; no model, task data or grade.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.lh.plugins.native import PUBLIC_VERIFICATION_ATTEMPTS
from jiuwenswarm.lh.suite import validate_pair
from tests.lh.public_verification_support import (
    CONTRACT,
    PLAN,
    Admission,
    NativeIntegrity,
    Stopped,
    run,
)


@pytest.mark.asyncio
async def test_repeated_invalid_verifier_is_capped_and_degrades_to_unavailable():
    native, admission, payload = await run("invalid")
    assert len(admission.admitted) == PUBLIC_VERIFICATION_ATTEMPTS == 3
    verification = payload["public_verification"]
    assert verification["status"] == "unavailable" and verification["checks"] == []
    assert verification["degradation"]["reason"] == "repair_cap_reached"
    assert native.public_verification_degradation["capped_stages"] == [
        "requirement-clarification-public-verification:ac1:attempt-4"
    ]
    # The validated pair proceeds to PACT; no check is fabricated or registered.
    pair = validate_pair(payload)
    assert pair["goal_contract"]["acceptance_criteria"][0]["id"] == "ac1"
    assert pair["initial_plan"]["missions"][0]["target_ac_ids"] == ["ac1"]


@pytest.mark.asyncio
async def test_valid_verifier_is_kept_unchanged():
    native, admission, payload = await run("valid")
    assert payload["public_verification"]["status"] == "ready"
    assert native.public_verification_degradation is None
    assert validate_pair(payload)["public_verification"]["checks"][0]["target_ac_ids"] == ["ac1"]


@pytest.mark.asyncio
async def test_trial_budget_refusal_and_invalid_native_artifact_degrade_with_reason():
    _, _, refused = await run("invalid", admission=Admission(refuse_at=1))
    assert refused["public_verification"]["degradation"]["reason"] == "trial_budget_refused"
    _, _, invalid = await run("invalid_native")
    assert invalid["public_verification"]["degradation"]["reason"] == "invalid_public_verification_artifact"


@pytest.mark.asyncio
async def test_no_time_before_planning_deadline_skips_verification():
    import time

    _, admission, payload = await run("valid", deadline=time.time() + 1)
    assert admission.admitted == []
    assert payload["public_verification"]["degradation"]["reason"] == "no_time_before_planning_deadline"


@pytest.mark.parametrize("mode,error", [("stopped", Stopped), ("integrity", NativeIntegrity)])
@pytest.mark.asyncio
async def test_stop_and_integrity_failures_still_propagate(mode, error):
    with pytest.raises(error):
        await run(mode)


@pytest.mark.asyncio
async def test_portable_plugin_keeps_validated_pair_when_verifier_is_invalid():
    import json

    from jiuwenswarm.lh.plugins.generic import GenericPlugin
    from jiuwenswarm.lh.ports import Capabilities, ExecutionBinding

    value = GenericPlugin(
        name="synthetic",
        capabilities=Capabilities(True, True, True, True),
        resolve=lambda w, a: ExecutionBinding("synthetic-v1", {}),
        adapter_factory=lambda role, **kwargs: None,
    )
    value._args = SimpleNamespace(verify_command=None, workflow="suite")
    stages = []

    async def investigate(context, prompt, *, stage):
        stages.append(stage)
        if stage == "goal-contract":
            return json.dumps(CONTRACT)
        if stage.startswith("initial-plan"):
            return json.dumps(PLAN)
        return '{"status": "ready", "checks": [{"id": "x", "command": "true", "target_ac_ids": ["ac1"]}]}'

    value.investigate = investigate
    pair = await value.generate_pact_input(None, SimpleNamespace(text=""), "Synthetic original requirement", hints="")
    assert stages == ["goal-contract", "initial-plan-1", "public-verification"]  # no plan regeneration
    assert pair["goal_contract"]["acceptance_criteria"][0]["id"] == "ac1"
    assert pair["public_verification"]["status"] == "unavailable" and pair["public_verification"]["checks"] == []
    assert value.public_verification_degradation["type"] == "RuntimeContractError"

# Copyright (c) 2026 Chrys. All rights reserved.

"""The additive public-worker cause is typed from real exception handling.

The shared fake runner only raises; it never pre-stamps the degradation.
Sentinels prove the terminal diagnostic is a closed, free-text-free allowlist.
The worker cause is attached only when the legacy selector also picks the same
outer exception, so a wrapped WorkerError cannot claim an inner criterion.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jiuwenswarm.lh.planning_checkpoint import NativeArtifactInvalid
from jiuwenswarm.lh.plugins.native import NativeClarification
from jiuwenswarm.lh.public_review import (
    PUBLIC_REVIEW_CAUSES,
    PublicModelOutputStop,
    PublicTransportStop,
    mark_public_failure,
    public_failure_cause,
    public_failure_metadata,
    review_diagnostics,
    sanitize_review_diagnostics,
)
from jiuwenswarm.long_horizon.worker import (
    WorkerBudgetExhaustedError,
    WorkerConfigurationError,
    WorkerError,
    WorkerExecutionError,
    WorkerProtocolError,
    WorkerTimeoutError,
)
from tests.lh.public_verification_support import Exhausted, run_raising

_ALLOWED_BLOCK_KEYS = {
    "schema",
    "available",
    "phase",
    "stop_class",
    "completed_count",
    "required_count",
    "supplement_attempts",
    "supplement_new_files",
    "criterion_index",
    "cause",
    "supplement_decision",
}


def _assert_terminal_block(runner, progress, expected_metadata, expected_cause):
    # The legacy triple is preserved independently of the additive cause.
    assert public_failure_metadata(runner.raised) == expected_metadata
    assert public_failure_cause(runner.raised) == expected_cause
    assert (progress.phase, progress.stop_class, progress.criterion_index) == expected_metadata
    block = review_diagnostics(progress)
    assert sanitize_review_diagnostics(block) == block
    assert set(block) <= _ALLOWED_BLOCK_KEYS
    if expected_cause is None:
        assert "cause" not in block
    else:
        assert block["cause"] == expected_cause
        assert block["cause"] in PUBLIC_REVIEW_CAUSES
    return block


def _worker(error_type=WorkerProtocolError):
    return error_type(
        "SENTINEL-worker-message-9d2", code="SENTINEL-worker-code-9d2", output_dir=Path("unused"),
    )


def _indexed_inner(cause=None):
    inner = ValueError("SENTINEL-inner-message-9d2")
    mark_public_failure(
        inner, phase="review", stop_class="artifact_invalid", criterion_index=2, cause=cause,
    )
    return inner


def _cap(runner):
    for attempt in range(1, 7):
        try:
            runner.context.admission.admit(
                f"requirement-clarification-public-verification:ac1:attempt-{attempt}"
            )
        except Exhausted as exc:
            return exc
    raise AssertionError("the repair cap did not refuse")


@pytest.mark.asyncio
async def test_cap_only_keeps_the_original_triple_without_an_artifact_claim():
    native, admission, runner, progress = await run_raising(_cap)
    assert len(admission.admitted) == 3
    assert native.public_verification_degradation["reason"] == "repair_cap_reached"
    assert "cause" not in native.public_verification_degradation
    assert native.public_verification_degradation["capped_stages"] == [
        "requirement-clarification-public-verification:ac1:attempt-4"
    ]
    _assert_terminal_block(runner, progress, ("aggregate", "artifact_invalid", None), None)


@pytest.mark.asyncio
async def test_real_artifact_invalid_remains_an_artifact_cause():
    _, _, runner, progress = await run_raising(
        lambda _: NativeArtifactInvalid("SENTINEL-artifact-message-9d2")
    )
    _assert_terminal_block(runner, progress, ("aggregate", "artifact_invalid", None), "artifact_invalid")


@pytest.mark.asyncio
async def test_transport_receipt_keeps_its_known_cause_and_receipt():
    def transport(_runner):
        failure = RuntimeError("SENTINEL-transport-message-9d2")
        failure.public_transport_stop = PublicTransportStop(
            "public_transport_retry_no_time",
            "ac1",
            {"stage": "SENTINEL-transport-stage-9d2", "reason": "SENTINEL-transport-reason-9d2"},
        )
        return failure

    native, _, runner, progress = await run_raising(transport)
    block = _assert_terminal_block(runner, progress, ("aggregate", "unknown", None), "transport_unavailable")
    assert native.public_verification_degradation["transport"]["reason"] == "public_transport_retry_no_time"
    assert "SENTINEL-transport-message-9d2" not in json.dumps(block)
    assert "SENTINEL-transport-stage-9d2" not in json.dumps(block)


@pytest.mark.asyncio
async def test_model_output_receipt_keeps_its_known_cause_and_receipt():
    def model_output(_runner):
        failure = RuntimeError("SENTINEL-output-message-9d2")
        failure.public_model_output_stop = PublicModelOutputStop(
            "ac1",
            {
                "stage": "SENTINEL-output-stage-9d2",
                "field": "SENTINEL-output-field-9d2",
                "repeat_count": 2,
                "reason": "native_repeated_stream_output",
            },
        )
        return failure

    native, _, runner, progress = await run_raising(model_output)
    block = _assert_terminal_block(
        runner, progress, ("aggregate", "artifact_invalid", None), "receipt_proven_invalid_output"
    )
    assert native.public_verification_degradation["model_output"]["failure"]["reason"] == (
        "native_repeated_stream_output"
    )
    assert "SENTINEL-output-message-9d2" not in json.dumps(block)


@pytest.mark.parametrize(
    ("error_type", "expected"),
    [
        (WorkerConfigurationError, "worker_configuration"),
        (WorkerProtocolError, "worker_protocol"),
        (WorkerExecutionError, "worker_execution"),
        (WorkerTimeoutError, "worker_timeout"),
        (WorkerBudgetExhaustedError, "worker_budget"),
        (WorkerError, "unknown"),
    ],
)
@pytest.mark.asyncio
async def test_real_worker_types_are_source_classified(error_type, expected):
    _, _, runner, progress = await run_raising(lambda _: _worker(error_type))
    block = _assert_terminal_block(runner, progress, ("unknown", "unknown", None), expected)
    assert "SENTINEL-worker-message-9d2" not in json.dumps(block)


_LOOKALIKE = type("WorkerExecutionError", (RuntimeError,), {})


@pytest.mark.parametrize(
    ("error_type", "sentinel"),
    [
        (RuntimeError, "SENTINEL-runtime-message-9d2"),
        (ValueError, "SENTINEL-generic-message-9d2"),
        (TypeError, "SENTINEL-generic-message-9d2"),
        (_LOOKALIKE, "SENTINEL-lookalike-message-9d2"),
    ],
)
@pytest.mark.asyncio
async def test_lookalike_and_non_worker_errors_stay_unknown(error_type, sentinel):
    _, _, runner, progress = await run_raising(lambda _: error_type(sentinel))
    block = _assert_terminal_block(runner, progress, ("unknown", "unknown", None), "unknown")
    assert sentinel not in json.dumps(block)


@pytest.mark.parametrize("edge", ["__cause__", "__context__"])
@pytest.mark.parametrize(("inner_cause", "expected"), [(None, "unknown"), ("artifact_invalid", "artifact_invalid")])
@pytest.mark.asyncio
async def test_wrapped_worker_never_claims_an_unrelated_indexed_inner(edge, inner_cause, expected):
    inner = _indexed_inner(inner_cause)
    outer = _worker()
    setattr(outer, edge, inner)
    _, _, runner, progress = await run_raising(lambda _: outer)
    block = _assert_terminal_block(runner, progress, ("review", "artifact_invalid", 2), expected)
    assert "worker_protocol" not in json.dumps(block)
    assert public_failure_metadata(inner) == ("review", "artifact_invalid", 2)
    assert public_failure_cause(inner) == expected


@pytest.mark.asyncio
async def test_non_worker_wrapper_around_a_worker_leaf_stays_unknown():
    inner = _worker()
    mark_public_failure(inner, phase="review", stop_class="artifact_invalid", criterion_index=2)
    outer = RuntimeError("SENTINEL-wrapper-message-9d2")
    outer.__cause__ = inner
    _, _, runner, progress = await run_raising(lambda _: outer)
    block = _assert_terminal_block(runner, progress, ("review", "artifact_invalid", 2), "unknown")
    assert "worker_protocol" not in json.dumps(block)


@pytest.mark.asyncio
async def test_worker_with_an_unstamped_chained_cause_remains_classified():
    outer = _worker()
    outer.__cause__ = ValueError("SENTINEL-inner-message-9d2")
    _, _, runner, progress = await run_raising(lambda _: outer)
    block = _assert_terminal_block(runner, progress, ("unknown", "unknown", None), "worker_protocol")
    assert "SENTINEL-inner-message-9d2" not in json.dumps(block)


def test_known_receipt_cause_is_not_overwritten_by_a_worker_subtype():
    failure = _worker(WorkerExecutionError)
    mark_public_failure(
        failure, phase="aggregate", stop_class="artifact_invalid",
        cause="receipt_proven_invalid_output",
    )
    mark_public_failure(
        failure, phase="unknown", stop_class="unknown",
        cause=NativeClarification._worker_failure_cause(failure) or "unknown",
    )
    assert public_failure_metadata(failure) == ("aggregate", "artifact_invalid", None)
    assert public_failure_cause(failure) == "receipt_proven_invalid_output"

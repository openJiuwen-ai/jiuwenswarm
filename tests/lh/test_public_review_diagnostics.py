"""Regression tests for the typed public-review block on ``lh.finished``.

The JSONL tests drive the real ``run_lh_document`` path and reuse the small
repository/run-document helpers from ``test_lh_run_json.py`` so the event shape,
outcome keys and exit path stay the ones the adapter actually emits.
"""

from __future__ import annotations

import asyncio
import io
import json
import runpy
from pathlib import Path
from unittest.mock import patch

import pytest

from jiuwenswarm.channels.process_cli.machine_io import OneShotWriter
from jiuwenswarm.lh import cli, run_json
from jiuwenswarm.lh.controller import BenchmarkOutcome
from jiuwenswarm.lh.plugins.native import PublicModelOutputStop
from jiuwenswarm.lh.plugins.native_checkpoint import NativeStageRunner
from jiuwenswarm.lh.public_review import (
    PUBLIC_REVIEW_DIAGNOSTICS_SCHEMA,
    PublicReviewProgress,
    mark_public_failure,
    public_failure_cause,
    public_failure_metadata,
    review_diagnostics,
    sanitize_review_diagnostics,
)
from jiuwenswarm.lh.side_calls import SideCallIntegrityError
from jiuwenswarm.lh.suite import _incomplete_public_review
from jiuwenswarm.long_horizon.clarification.model import (
    PublicEvidenceUnavailable,
    _EvidenceDefect,
)

_FIXTURES = runpy.run_path(str(Path(__file__).with_name("test_lh_run_json.py")))
_SCHEMA = PUBLIC_REVIEW_DIAGNOSTICS_SCHEMA


def _block(**overrides):
    block = {
        "schema": _SCHEMA,
        "available": True,
        "phase": "review",
        "stop_class": "evidence_unavailable",
        "required_count": 2,
        "completed_count": 1,
        "criterion_index": 1,
        "supplement_attempts": 0,
        "supplement_new_files": 0,
    }
    block.update(overrides)
    return block


def _run_finished(tmp_path: Path, block):
    """Run one fake controller through the actual run_lh_document JSONL path."""
    repo = _FIXTURES["_repo"](tmp_path)
    document = _FIXTURES["_run_doc"](tmp_path, repo)

    async def fake_controller(options):
        return BenchmarkOutcome(
            None,
            False,
            "public_evidence_unavailable",
            "work-diagnostics",
            public_review_diagnostics=block,
        )

    stream = io.StringIO()
    with patch.object(cli, "run_controller", fake_controller):
        asyncio.run(
            run_json.run_lh_document(
                str(document),
                _FIXTURES["_support"](tmp_path),
                OneShotWriter(stream, request_id="req-diagnostics"),
            )
        )
    records = _FIXTURES["_records"](stream)
    finished = next(
        record["payload"]
        for record in records
        if record.get("type") == "event" and record.get("event_type") == "lh.finished"
    )
    return finished, stream.getvalue()


@pytest.mark.parametrize(
    ("phase", "stop_class"),
    [
        ([], {}),
        (["review"], {"evidence_unavailable"}),
        (("review",), ()),
        ({"name": "review"}, {"name": "evidence_unavailable"}),
    ],
)
def test_unhashable_enum_shapes_fall_back_without_crashing_terminal(tmp_path, phase, stop_class):
    finished, _ = _run_finished(tmp_path, _block(phase=phase, stop_class=stop_class))
    projected = finished["public_review"]
    assert projected["phase"] == "unknown"
    assert projected["stop_class"] == "unknown"
    assert projected["criterion_index"] == 1
    assert finished["outcome"]["stop_reason"] == "public_evidence_unavailable"


def test_untrusted_criterion_id_and_free_text_never_reach_terminal(tmp_path):
    private_detail = "SENTINEL-private-detail-4f2"
    nested_text = "SENTINEL-nested-free-text-4f2"
    forged_id = "synthetic-unrelated-private-id"
    block = _block(
        criterion_id=forged_id,
        detail=private_detail,
        nested={"inner": nested_text},
    )
    finished, wire = _run_finished(tmp_path, block)
    projected = finished["public_review"]
    assert projected["criterion_index"] == 1
    assert "criterion_id" not in projected
    assert forged_id not in wire
    assert private_detail not in wire
    assert nested_text not in wire


def test_typed_projection_counts_only_distinct_verified_completed(tmp_path):
    progress = PublicReviewProgress(
        started=True,
        required_criteria=("one", "two"),
        completed_criteria=("intruder", "intruder", "one", "one"),
        criterion_index=1,
        criterion_id="two",
        phase="review",
        stop_class="artifact_invalid",
    )
    block = review_diagnostics(progress)
    assert block["required_count"] == 2
    assert block["completed_count"] == 1
    assert block["criterion_index"] == 1
    assert "criterion_id" not in block
    finished, _ = _run_finished(tmp_path, block)
    assert finished["public_review"] == block


def test_ordinal_uses_original_ordered_required_set(tmp_path):
    progress = PublicReviewProgress(
        started=True,
        required_criteria=("first", "second", "third"),
        completed_criteria=("third",),
        criterion_index=3,
        criterion_id="third",
        phase="generation",
        stop_class="unknown",
    )
    block = review_diagnostics(progress)
    assert block["required_count"] == 3
    assert block["completed_count"] == 1
    assert block["criterion_index"] == 3
    assert "criterion_id" not in block
    finished, _ = _run_finished(tmp_path, block)
    assert finished["public_review"]["criterion_index"] == 3


def test_invalid_required_slot_does_not_shift_later_ordinal(tmp_path):
    progress = PublicReviewProgress(
        started=True,
        required_criteria=("bad id!", "second"),
        completed_criteria=("second",),
        criterion_index=2,
        phase="review",
        stop_class="artifact_invalid",
    )
    block = review_diagnostics(progress)
    assert block["required_count"] == 2
    assert block["completed_count"] == 1
    assert block["criterion_index"] == 2
    finished, _ = _run_finished(tmp_path, block)
    assert finished["public_review"]["criterion_index"] == 2


def test_ordinal_outside_original_required_set_is_omitted(tmp_path):
    progress = PublicReviewProgress(
        started=True,
        required_criteria=("only",),
        completed_criteria=("only",),
        criterion_index=2,
        phase="review",
        stop_class="artifact_invalid",
    )
    block = review_diagnostics(progress)
    assert block["required_count"] == 1
    assert "criterion_index" not in block
    assert "criterion_id" not in block


def test_legacy_mapping_is_bounded_and_keeps_normal_outcome(tmp_path):
    finished, _ = _run_finished(
        tmp_path,
        _block(
            completed_count=9,
            required_count=3,
            supplement_attempts=-4,
            supplement_new_files=10**9,
            criterion_index=99,
            unknown_key="ignored",
        ),
    )
    projected = finished["public_review"]
    assert projected["completed_count"] == 3
    assert projected["required_count"] == 3
    assert projected["supplement_attempts"] == 0
    assert projected["supplement_new_files"] == 0
    assert "criterion_index" not in projected
    assert "criterion_id" not in projected
    assert set(projected) == {
        "schema",
        "available",
        "phase",
        "stop_class",
        "completed_count",
        "required_count",
        "supplement_attempts",
        "supplement_new_files",
    }
    assert finished["outcome"]["stop_reason"] == "public_evidence_unavailable"
    assert "public_review_diagnostics" not in finished["outcome"]


@pytest.mark.parametrize(
    "block",
    [
        None,
        [],
        "not-a-mapping",
        {},
        {"schema": "other", "available": True},
        _block(available=False),
    ],
)
def test_invalid_legacy_block_omits_public_review_and_keeps_outcome(tmp_path, block):
    finished, _ = _run_finished(tmp_path, block)
    assert "public_review" not in finished
    assert finished["outcome"]["stop_reason"] == "public_evidence_unavailable"


def test_unhashable_failure_stamps_fall_back_to_unknown():
    exc = RuntimeError("legacy")
    exc.public_review_phase = []
    exc.public_review_stop_class = {}
    assert public_failure_metadata(exc) == ("unknown", "unknown", None)

    target = RuntimeError("legacy")
    mark_public_failure(target, phase=[], stop_class={}, criterion_index=1)
    assert public_failure_metadata(target) == ("unknown", "unknown", 1)


def test_receipt_tolerates_unhashable_enum_metadata():
    receipt = PublicReviewProgress(started=True, phase=[], stop_class={}).receipt()
    assert receipt["phase"] == "unknown"
    assert receipt["stop_class"] == "unknown"


def test_receipt_preserves_explicit_counts_when_lists_are_unavailable():
    progress = PublicReviewProgress(
        started=True,
        completed_criteria={"unexpected": "mapping"},
        required_criteria="not-an-ordered-list",
        completed_count=2,
        required_count=3,
    )
    receipt = progress.receipt()
    assert receipt["completed_count"] == 2
    assert receipt["required_count"] == 3
    assert receipt["completed_criteria"] == []
    assert receipt["required_criteria"] == []


def test_receipt_counts_intersect_lists_with_the_original_required_set():
    progress = PublicReviewProgress(
        started=True,
        required_criteria=("one", "two", "three"),
        completed_criteria=("three", "intruder", "three"),
    )
    receipt = progress.receipt()
    assert receipt["required_count"] == 3
    assert receipt["completed_count"] == 1


def test_receipt_counts_original_slots_without_renumbering():
    progress = PublicReviewProgress(
        started=True,
        required_criteria=("bad id!", "second"),
        completed_criteria=("second",),
    )
    receipt = progress.receipt()
    assert receipt["required_count"] == 2
    assert receipt["completed_count"] == 1


def _raised(exception):
    try:
        raise exception
    except BaseException as exc:  # noqa: BLE001 - return the exact caught object
        return exc


def _wrapped(outer, inner):
    try:
        raise inner
    except Exception as cause:
        try:
            raise outer from cause
        except Exception as wrapped:
            return wrapped


@pytest.mark.parametrize(
    "factory",
    [
        lambda: ValueError("legacy value"),
        lambda: TypeError("legacy type"),
        lambda: RuntimeError("legacy runtime"),
        lambda: _wrapped(TypeError("outer type"), ValueError("inner value")),
        lambda: _wrapped(RuntimeError("outer runtime"), ValueError("inner value")),
        lambda: _EvidenceDefect("legacy evidence defect"),
        lambda: PublicEvidenceUnavailable("legacy unavailable", stage="public-verification-ac1"),
    ],
    ids=["value", "type", "runtime", "type-from-value", "runtime-from-value", "defect", "unavailable"],
)
def test_additive_cause_never_rewrites_legacy_metadata_for_generic_shapes(factory):
    exc = factory()
    assert public_failure_metadata(exc) == ("unknown", "unknown", None)
    assert public_failure_cause(exc) is None
    mark_public_failure(
        exc, phase="unknown", stop_class="unknown", criterion_index=1, cause="unknown",
    )
    assert public_failure_metadata(exc) == ("unknown", "unknown", 1)
    assert public_failure_cause(exc) == "unknown"


def test_cause_is_taken_from_the_same_selected_leaf_and_cleared_with_index():
    leaf = mark_public_failure(
        RuntimeError("private text"),
        phase="review", stop_class="artifact_invalid", criterion_index=2,
        cause="artifact_invalid",
    )
    group = ExceptionGroup("wrapped", [leaf])
    assert public_failure_metadata(group) == ("review", "artifact_invalid", 2)
    assert public_failure_cause(group) == "artifact_invalid"

    sibling = mark_public_failure(
        RuntimeError("sibling"), phase="generation", stop_class="unknown",
        criterion_index=1, cause="evidence_unavailable",
    )
    ambiguous = ExceptionGroup("siblings", [sibling, leaf])
    assert public_failure_metadata(ambiguous) == ("unknown", "unknown", None)
    assert public_failure_cause(ambiguous) is None

    mark_public_failure(
        group, phase="unknown", stop_class="unknown", clear_index=True,
    )
    assert public_failure_metadata(group) == ("unknown", "unknown", None)
    assert public_failure_cause(group) is None


def test_receipt_proof_enriches_only_the_selected_unknown_leaf():
    class Runner(NativeStageRunner):
        def __init__(self):
            self.integrity_error = SideCallIntegrityError
            self.stopped = RuntimeError

    sentinel = "SENTINEL-native-message-must-not-leak"
    leaf = RuntimeError(sentinel)
    mark_public_failure(leaf, phase="aggregate", stop_class="unknown")
    leaf.public_model_output_stop = PublicModelOutputStop(
        "ac1", {"reason": "native_repeated_stream_output"},
    )
    selected = Runner()._selected_public_failure({3: leaf})
    assert selected is leaf
    # Legacy attribution is byte-for-byte unchanged; the typed proof is additive.
    assert public_failure_metadata(selected) == ("aggregate", "unknown", 3)
    assert public_failure_cause(selected) == "receipt_proven_invalid_output"
    block = review_diagnostics(
        PublicReviewProgress(
            started=True,
            required_criteria=("ac1", "ac2", "ac3"),
            completed_criteria=("ac1",),
            criterion_index=3,
            phase="aggregate",
            stop_class="unknown",
            cause=public_failure_cause(selected),
        )
    )
    assert sentinel not in json.dumps(block)

    # A known conflicting cause is never overwritten by a sibling proof.
    known = RuntimeError("known")
    mark_public_failure(
        known, phase="review", stop_class="artifact_invalid", cause="evidence_unavailable",
    )
    known.public_model_output_stop = PublicModelOutputStop(
        "ac1", {"reason": "native_repeated_stream_output"},
    )
    Runner()._selected_public_failure({1: known})
    assert public_failure_metadata(known) == ("review", "artifact_invalid", 1)
    assert public_failure_cause(known) == "evidence_unavailable"


def test_runtime_error_cause_is_closed_and_text_free():
    sentinel = "SENTINEL-runtime-public-verification"
    failure = RuntimeError(sentinel)
    mark_public_failure(
        failure, phase="generation", stop_class="unknown", criterion_index=1,
        cause="unknown",
    )
    progress = PublicReviewProgress(
        started=True,
        required_criteria=("one",),
        completed_criteria=(),
        criterion_index=1,
        phase=public_failure_metadata(failure)[0],
        stop_class=public_failure_metadata(failure)[1],
        cause=public_failure_cause(failure),
    )
    block = review_diagnostics(progress)
    assert block["cause"] == "unknown"
    assert sentinel not in json.dumps(block)


_LEGACY_DEGRADATION = {
    "reason": "invalid_public_verification_artifact",
    "detail": "SENTINEL-detail-not-projected",
    "phase": "review",
    "stop_class": "artifact_invalid",
    "criterion_index": 2,
    "supplement_attempts": 1,
    "supplement_new_files": 1,
    "completed_count": 1,
    "required_count": 2,
}


def test_legacy_v1_degradation_maps_to_identical_diagnostics(tmp_path):
    progress = _incomplete_public_review(
        {
            "public_verification": {
                "requires_complete_review": True,
                "status": "unavailable",
                "degradation": dict(_LEGACY_DEGRADATION),
            }
        }
    )
    assert progress is not None
    assert progress.cause is None
    assert progress.supplement_decision is None
    block = review_diagnostics(progress)
    assert set(block) == {
        "schema", "available", "phase", "stop_class", "completed_count",
        "required_count", "supplement_attempts", "supplement_new_files",
        "criterion_index",
    }
    assert sanitize_review_diagnostics(block) == block
    finished, _ = _run_finished(tmp_path, block)
    assert finished["public_review"] == block


def test_optional_keys_survive_all_four_hops_and_terminal_sanitizer(tmp_path):
    degradation = {
        **_LEGACY_DEGRADATION,
        "cause": "receipt_proven_invalid_output",
        "supplement_decision": "no_progress",
    }
    progress = _incomplete_public_review(
        {
            "public_verification": {
                "requires_complete_review": True,
                "status": "unavailable",
                "degradation": degradation,
            }
        }
    )
    assert progress is not None
    assert progress.cause == "receipt_proven_invalid_output"
    assert progress.supplement_decision == "no_progress"
    block = review_diagnostics(progress)
    assert block["cause"] == "receipt_proven_invalid_output"
    assert block["supplement_decision"] == "no_progress"
    assert sanitize_review_diagnostics(block) == block
    finished, wire = _run_finished(tmp_path, block)
    assert finished["public_review"] == block
    assert "SENTINEL-detail-not-projected" not in wire

    receipt = progress.receipt()
    assert receipt["cause"] == "receipt_proven_invalid_output"
    assert receipt["supplement_decision"] == "no_progress"
    assert receipt["degradation"]["cause"] == "receipt_proven_invalid_output"
    assert "cause" not in PublicReviewProgress(started=True).receipt()
    assert "supplement_decision" not in PublicReviewProgress(started=True).receipt()


@pytest.mark.parametrize(
    "bad",
    [
        [],
        {},
        True,
        1,
        "not-in-the-closed-vocabulary",
        "x" * 4096,
        type("StrSubclass", (str,), {})("artifact_invalid"),
    ],
    ids=["list", "dict", "bool", "int", "unknown-str", "overlong", "str-subclass"],
)
def test_malformed_optional_values_drop_only_the_new_key(bad):
    projected = sanitize_review_diagnostics(
        _block(cause=bad, supplement_decision=bad)
    )
    assert projected is not None
    assert "cause" not in projected
    assert "supplement_decision" not in projected
    assert projected["phase"] == "review"
    assert projected["stop_class"] == "evidence_unavailable"
    assert projected["criterion_index"] == 1


def test_criterion_specific_decision_is_omitted_without_an_ordinal():
    projected = sanitize_review_diagnostics(
        _block(criterion_index=0, cause="unknown", supplement_decision="no_progress")
    )
    assert projected is not None
    assert "criterion_index" not in projected
    assert projected["cause"] == "unknown"
    assert "supplement_decision" not in projected

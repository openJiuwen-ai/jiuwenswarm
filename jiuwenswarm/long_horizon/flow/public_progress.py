# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Pin native reviewed-criterion receipts for a single interrupted LH run."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from typing import Any

from jiuwenswarm.long_horizon.clarification.event_evidence import validate_model_view
from jiuwenswarm.long_horizon.clarification.public_checkpoint import PublicCheckpointError
from jiuwenswarm.long_horizon.flow.run import LHRun
from jiuwenswarm.long_horizon.flow.understand import build_model
from jiuwenswarm.long_horizon.host.worker import SwarmflowWorker
from jiuwenswarm.long_horizon.host.workspace import Candidate

PROGRESS = "public_review_progress"


def _binding(run: LHRun, s0: Candidate, prompt: str, criteria: dict[int, Any]) -> str:
    """Bind the complete group, including the original numbering after process routing."""
    config = getattr(run.ctx.build_context, "config", None)
    if not isinstance(config, Mapping):
        config = {}
    payload = [
        run.run_id, s0.commit, s0.tree, prompt,
        [(index, item.model_dump(mode="json")) for index, item in criteria.items()],
        config.get("models"), config.get("model_name"),
    ]
    # Only the digest is retained. Model settings can contain credentials.
    encoded = json.dumps(payload, ensure_ascii=True, sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _reviewed(model: Any, prompt: str, criterion: Any) -> tuple[Any, str]:
    """Reopen the exact native receipt, as in LH NativeStageRunner.public_identity."""
    _, store = model.public_review_store(prompt, acceptance_criteria=(criterion,))
    loaded = store.load_with_receipt(criterion)
    if loaded is None:
        raise PublicCheckpointError("missing bound public review receipt")
    reviewed, receipt = loaded
    return reviewed, receipt["sha256"]


def pin_review(run: LHRun, model: Any, prompt: str, criterion: Any, verification: Any) -> bool:
    """Pin the exact reviewed bytes before session cleanup can be interrupted."""
    try:
        reviewed, digest = _reviewed(model, prompt, criterion)
    except (OSError, PublicCheckpointError):
        # The original independently reviewed in-memory value remains usable.
        return False
    # The one-criterion model renumbers the reviewed checks before returning.
    checks = [check.model_copy(update={"id": f"ac1-check{i}"}) for i, check in enumerate(reviewed.checks, 1)]
    if checks != verification.checks:
        return False
    receipts = run.outcomes[PROGRESS]["receipts"]
    receipts[criterion.id] = {"attempt": model.output_dir.name, "sha256": digest}
    if run.checkpoint():
        return True
    del receipts[criterion.id]
    return False


def restore_reviews(run: LHRun, s0: Candidate, prompt: str, criteria: dict[int, Any],
                    deadline: float) -> dict[int, Any]:
    """Only reuse a matching, independently reviewed value with its original file digest."""
    binding = _binding(run, s0, prompt, criteria)
    prior = run.outcomes.get(PROGRESS)
    if not isinstance(prior, dict) or prior.get("binding") != binding or not isinstance(prior.get("receipts"), dict):
        run.outcomes[PROGRESS] = {"binding": binding, "receipts": {}, "extension_seconds": 0.0}
        return {}
    receipts = prior["receipts"]
    extension = prior.get("extension_seconds")
    credited = prior.get("credited", [])
    until = prior.get("review_until", deadline)
    if (not isinstance(credited, list) or not all(isinstance(key, str) and key in receipts for key in credited)
            or type(until) not in (float, int) or not math.isfinite(until)
            or not receipts or type(extension) not in (float, int) or not math.isfinite(extension)
            or extension < 0 or not receipts.keys() <= {criterion.id for criterion in criteria.values()}):
        prior["extension_seconds"] = 0.0
    if not receipts:
        return {}
    validate_model_view(s0.snapshot)
    restored = {}
    for index, criterion in criteria.items():
        reviewed = pinned_review(run, s0, prompt, criterion, deadline)
        if reviewed is not None:
            restored[index] = reviewed
    return restored


def pinned_review(run: LHRun, s0: Candidate, prompt: str, criterion: Any, deadline: float) -> Any | None:
    """Recover a sealed review after a pause or when cleanup outlives the review window."""
    prior = run.outcomes[PROGRESS]
    receipts = prior["receipts"]
    if criterion.id not in receipts:
        return None
    entry = receipts[criterion.id]
    try:
        attempt = entry.get("attempt") if isinstance(entry, dict) else None
        if not isinstance(attempt, str) or not re.fullmatch(r"[a-f0-9]{32}", attempt):
            raise PublicCheckpointError("invalid native attempt id")
        root = run.ctx.artifacts_root / "clarification" / "native-attempts" / attempt
        worker = SwarmflowWorker(run.ctx, phase="Public checks")
        model = build_model(run, s0, worker, deadline, output_dir=root)
        reviewed, digest = _reviewed(model, prompt, criterion)
        if entry.get("sha256") != digest:
            raise PublicCheckpointError("public review receipt changed")
        return reviewed
    except (OSError, ValueError) as exc:
        # Never repair in place. Only the failed criterion gets a new attempt.
        run.note(f"public review receipt rejected for {criterion.id} ({type(exc).__name__})")
        del receipts[criterion.id]
        prior["extension_seconds"] = 0.0
        return None

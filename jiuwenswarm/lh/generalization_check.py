# Copyright (c) 2026 Chrys. All rights reserved.

"""Advisory guidance: validate behavior on inputs beyond the public fixtures."""

from __future__ import annotations

GENERALIZATION_CHECK_GUIDANCE_VERSION = "generalization-self-check/v2"


def worker_generalization_check_guidance() -> str:
    return (
        "\n\n## Generalization self-check (hidden inputs)\n"
        "Evaluation normally uses hidden inputs that are not the public examples. Do not special-case, table lookup "
        "or hardcode public fixtures, golden files or expected outputs.\n"
        "Before finishing, construct several new inputs absent from the public fixtures (new source files, modules, "
        "data and combinations covering cross-file, boundary and rare structures) and confirm the behavior is "
        "equally correct on them.\n"
        "Derive expected observable behavior from the original public request, an existing consumer or caller, or "
        "upstream public tests, not from a new helper or your own tests: a self-test can repeat the same wrong "
        "contract. After adding or changing a helper or contract, exercise the actual existing caller or public entry "
        "point on the final candidate and compare it with that independent expectation. Where the task has a "
        "relevant boundary or transition (multiple callers, error or empty input, before/after state), include it. "
        "For each check, report the command, expected result and observed outcome; report an unavailable, unrun or "
        "failed check honestly.\n"
    )


def reviewer_generalization_check_guidance() -> str:
    return (
        "\n\n## Novel-input generalization gate (blocking)\n"
        "Beyond the public tests, in a temporary directory outside the deliverable tree, construct several new "
        "inputs absent from the public fixtures and cover every function class the task names, especially "
        "cross-file and cross-module relational behavior (references, call relationships, dependencies). Judge "
        "results by the task specification; any mismatch is a blocking gap.\n"
        "Derive expected observable behavior from the original public request, an existing consumer or caller, or "
        "upstream public tests, independently of the candidate implementation and its self-tests. Passing candidate "
        "tests can encode the same wrong new helper or contract, so they are not independent evidence. Exercise the "
        "actual existing caller or public entry point on the final candidate and compare the observed result with "
        "that expectation; where the task has a relevant boundary or transition (multiple callers, error or empty "
        "input, before/after state), include it. Any mismatch is a blocking gap.\n"
        "Mark each checked item 'novel-input-tested' or 'public-fixture-only'; a function class validated only on "
        "public fixtures cannot alone support a clean verdict. Record the command, expectation and observed "
        "outcome for each check; an unavailable, unrun or failed check cannot support a clean verdict.\n"
        "Special-casing, table lookup or hardcoding public examples is a blocking gap: return the candidate to the "
        "Worker.\n"
    )


def audit_generalization_check_guidance() -> str:
    """The bounded coverage audit applies the same novel-input gate as review."""
    return reviewer_generalization_check_guidance()

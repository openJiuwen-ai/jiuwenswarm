# Copyright (c) 2026 Chrys. All rights reserved.
"""Route current Core check evidence while preserving the original requirements."""

from __future__ import annotations

from .public_reference_evidence import direct_reference_failure

# Prerequisites the check wrapper records on a derived row (``dependency_prerequisite``):
# a project tool the verification checkout lacked, or copied dependencies that could not
# be returned to the captured state. Either way the row says nothing about the candidate.
_ENVIRONMENT_KINDS = frozenset({"project_tool", "dependency_integrity"})
# What the wrapper records on a derived row as ``method_prerequisite``: the shell lacked an
# option, a runtime tool or a temporary directory the command needs, or refused to read
# the command at all. The method has to change before its row says anything.
_METHOD_KINDS = frozenset({"shell_option", "tool_lookup", "temp_directory", "shell_syntax"})


def recorded_environment(row):
    """The wrapper's witness that a failed derived row ran without its own prerequisite.

    Only a failed row with an integer exit code and a well-formed witness counts. The
    feedback stage, the P1 routing and the regression handoff all decide with this, so
    one recorded row gets one decision; binding the row to its registered definition
    and to the current candidate stays each caller's part.
    """
    witness = row.get("dependency_prerequisite")
    if (
        not isinstance(witness, dict)
        or row.get("status") != "failed"
        or type(row.get("exit_code")) is not int
        or witness.get("kind") not in _ENVIRONMENT_KINDS
        or not isinstance(witness.get("value"), str)
        or not witness["value"].strip()
    ):
        return None
    return witness


def method_diagnosis(state):
    verification = getattr(state, "verification", None)
    if (
        verification is None
        or getattr(verification, "candidate", None) != getattr(state, "candidate", None)
        or getattr(verification, "status", None) != "failed"
    ):
        return {}, False
    active = {c["name"]: c for c in getattr(state, "checks", ()) if c["disposition"] != "suspended"}
    methods = {}
    other = False
    seen = set()
    rows = getattr(verification, "check_results", ())
    if not rows:
        # With only a supplied --verify command, Core stores its sole result directly.
        required = getattr(getattr(state, "policy", None), "verify_command", None)
        if not required:
            return {}, False
        row = {"command": required, "exit_code": verification.exit_code, "stdout_tail": verification.stdout_tail}
        reason = direct_reference_failure(row)
        return ({"public-1": {"kind": "required_public_reference", "value": reason}}, False) if reason else ({}, False)
    for row in rows:
        definition = active.get(row.get("name"))
        derived = (
            row.get("source") == "derived"
            and definition
            and row.get("fingerprint")
            and row["fingerprint"] == definition.get("fingerprint")
            and row["command"] == definition["command"]
        )
        if derived:
            seen.add(row["name"])
        if row.get("status") == "passed":
            continue
        if row.get("source") == "supplied" and row.get("command") == getattr(
            getattr(state, "policy", None), "verify_command", None
        ):
            reason = direct_reference_failure(row)
            if reason:
                methods[row["name"]] = {"kind": "required_public_reference", "value": reason}
                continue
        witness = row.get("method_prerequisite")
        if derived and row.get("status") == "failed":
            if (
                isinstance(witness, dict)
                and witness.get("kind") in _METHOD_KINDS
                and isinstance(witness.get("value"), str)
            ):
                methods[row["name"]] = witness
                other |= witness["kind"] == "temp_directory"
                continue
            environment = recorded_environment(row)
            if environment is not None:
                # The same decision the feedback stage makes for this row: the
                # environment failed, so neither a Worker nor this row's own
                # result can show anything about the candidate.
                methods[row["name"]] = dict(environment)
                continue
            reference_failure = direct_reference_failure(row)
            if reference_failure:
                methods[row["name"]] = {"kind": "public_reference", "value": reference_failure}
                continue
            # Both supported Core runners reserve a null code for an error
            # before shell launch. A subprocess printing this text has a code.
            if row.get("exit_code", 0) is None and any(
                row.get("stderr_tail") == f"definition_changed: {path}; register the revised check with its reason"
                for path in definition.get("files", {})
            ):
                methods[row["name"]] = {"kind": "definition_changed"}
                # The runner establishes a pin mismatch. The original task
                # may require the implementation to preserve the pinned file.
                other = True
                continue
        other = True
    return methods, other or seen != active.keys()


def only_method_failures(state):
    methods, other_failures = method_diagnosis(state)
    return bool(methods) and not other_failures

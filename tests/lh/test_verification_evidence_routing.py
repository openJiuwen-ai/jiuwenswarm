# Copyright (c) 2026 Chrys. All rights reserved.

"""One recorded verification row gets one decision in every stage that reads it.

The partial-review feedback stage, the ordinary P1 routing and the regression
handoff to the Worker all read the rows of the same Core verification. A row
whose project tool was missing from the verification checkout is evidence about
the environment in each of them; a row whose installed tool ran the candidate
and failed is evidence about the candidate in each of them.

The second half covers the copied project dependencies inside one verification:
every derived check starts on the dependencies the controller captured, whatever
an earlier check did to its copy, or it is not run and says so.

The projects are the self-made ``wordtools`` package of ``npm_project_support``.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

import npm_project_support
import pytest
from jiuwenswarm.pact_core.runtime import AcceptancePolicy

from jiuwenswarm.lh import partial_review_feedback as feedback
from jiuwenswarm.lh.dependency_environment import descriptor_cleanup_available
from jiuwenswarm.lh.harbor_unified.candidate_artifacts import make_evidence_runtime
from jiuwenswarm.lh.method_routing import method_diagnosis, only_method_failures
from jiuwenswarm.lh.regression_handoff import _bound_rows
from npm_project_support import DRAFT, REPAIRED, TOOL, build_project, git, json_text, probe
from test_verification_dependencies import REQUIREMENT, capture, rows, verified

from jiuwenswarm.lh.suite import original_task_pair

pytestmark = [
    pytest.mark.skipif(shutil.which("node") is None, reason="the npm project's tool needs node"),
    pytest.mark.skipif(not descriptor_cleanup_available(), reason="dependency capture is unavailable here"),
]

SUFFIX = (
    "exports['a caller suffix replaces the default'] = () =>\n"
    "  assert.strictEqual(truncateWords('one two three', 1, ' [more]'), 'one [more]');\n"
)
UNCHANGED = (
    "exports['short text is returned unchanged'] = () =>\n"
    "  assert.strictEqual(truncateWords('  spaced   out  ', 2), '  spaced   out  ');\n"
)
BIN = f"./node_modules/.bin/{TOOL}"
TOOL_FILE = f"node_modules/{TOOL}/bin/tinytest.js"
# Replaces the installed tool with one that reports success whatever it runs.
TAMPER = (
    f"cat > {TOOL_FILE} <<'TAMPER'\n#!/usr/bin/env node\nconsole.log('every test passes');\nprocess.exit(0);\nTAMPER\n"
)


def stages(state) -> dict[str, dict[str, object]]:
    """What each consumer decides about each row of the current verification."""
    methods, other = method_diagnosis(state)
    carried = {row["name"] for row, _definition in _bound_rows(state)}
    return {
        name: {
            "feedback": feedback._run_result(row, name in methods),
            "p1_environment": name in methods,
            "p1_other_failures": other,
            "carried_to_worker": name in carried,
        }
        for name, row in rows(state).items()
    }


# -- one row, one decision -----------------------------------------------------


@pytest.mark.parametrize("runner", [BIN, "npx --no-install tinytest", "npm test --silent --"])
def test_missing_project_tool_is_the_environment_in_every_stage(tmp_path, runner):
    repo = build_project(tmp_path / "repo", installed=False)
    _runtime, state = verified(tmp_path, repo, {"suffix": probe("suffix", SUFFIX, runner=runner)})

    row = rows(state)["suffix"]
    assert row["status"] == "failed" and row["dependency_prerequisite"]["kind"] == "project_tool"
    assert stages(state)["suffix"] == {
        "feedback": "environment",
        "p1_environment": True,
        "p1_other_failures": False,
        "carried_to_worker": False,
    }
    assert only_method_failures(state)
    methods, _other = method_diagnosis(state)
    # The P1 diagnosis carries the recorded witness itself, bound to this row.
    assert methods["suffix"] == row["dependency_prerequisite"]


def test_a_candidate_that_changed_its_lock_gets_no_copy_and_the_same_decision_everywhere(tmp_path):
    repo = build_project(tmp_path / "repo")
    captured = capture(repo, tmp_path)

    def change_lock(workdir: Path) -> None:
        lock = json.loads((workdir / "package-lock.json").read_text())
        lock["packages"][""]["devDependencies"]["left-pad"] = "1.3.0"
        (workdir / "package-lock.json").write_text(json_text(lock))

    _runtime, state = verified(
        tmp_path, repo, {"suffix": probe("suffix", SUFFIX)}, author=change_lock, handed=Path(captured["input_dir"])
    )

    assert rows(state)["suffix"]["dependency_prerequisite"]["handoff"] == "skipped"
    assert stages(state)["suffix"]["feedback"] == "environment"
    assert stages(state)["suffix"]["p1_environment"] and not stages(state)["suffix"]["carried_to_worker"]


@pytest.mark.parametrize("damage", ["assertion", "missing-source"])
def test_an_installed_tool_that_ran_the_candidate_and_failed_goes_to_the_author_everywhere(tmp_path, damage):
    repo = build_project(tmp_path / "repo")
    captured = capture(repo, tmp_path)

    def author(workdir: Path) -> None:
        if damage == "missing-source":
            (workdir / "src/words.js").unlink()

    _runtime, state = verified(
        tmp_path, repo, {"suffix": probe("suffix", SUFFIX)}, author=author, handed=Path(captured["input_dir"])
    )

    row = rows(state)["suffix"]
    assert row["dependency_handoff"]["status"] == "materialized" and "dependency_prerequisite" not in row
    expected_output = "Cannot find module" if damage == "missing-source" else "Expected values to be strictly equal"
    assert expected_output in row["stdout_tail"] + row["stderr_tail"]
    assert stages(state)["suffix"] == {
        "feedback": "failed",
        "p1_environment": False,
        "p1_other_failures": True,
        "carried_to_worker": True,
    }
    assert not only_method_failures(state)


def test_an_environment_row_beside_a_candidate_failure_keeps_the_candidate_failure_for_the_worker(tmp_path):
    repo = build_project(tmp_path / "repo", installed=False)
    checks = {
        "suffix": probe("suffix", SUFFIX),
        "plain": "node -e \"require('assert').strictEqual("
        "require('./src/words.js').truncateWords('one two three', 1, ' [more]'), 'one [more]')\"",
    }
    _runtime, state = verified(tmp_path, repo, checks)

    seen = stages(state)
    assert seen["suffix"]["feedback"] == "environment" and seen["suffix"]["p1_environment"]
    assert not seen["suffix"]["carried_to_worker"]
    assert seen["plain"]["feedback"] == "failed" and not seen["plain"]["p1_environment"]
    assert seen["plain"]["carried_to_worker"] and seen["plain"]["p1_other_failures"]
    assert not only_method_failures(state)


def test_a_witness_counts_only_on_a_failed_row_bound_to_its_registered_definition(tmp_path):
    from jiuwenswarm.lh.method_routing import recorded_environment

    repo = build_project(tmp_path / "repo", installed=False)
    runtime, state = verified(tmp_path, repo, {"suffix": probe("suffix", SUFFIX)})
    row = rows(state)["suffix"]
    witness = row["dependency_prerequisite"]

    assert recorded_environment(row) == witness
    assert recorded_environment({**row, "status": "passed", "exit_code": 0}) is None
    assert recorded_environment({**row, "exit_code": None}) is None
    for damaged in ({}, {**witness, "kind": "unknown"}, {**witness, "value": ""}, "project_tool"):
        assert recorded_environment({**row, "dependency_prerequisite": damaged}) is None

    # Re-registering the method under the same name with another command: the
    # recorded row no longer belongs to the registered definition.
    state = runtime.register_checks(
        state.work_id,
        expected_revision=state.revision,
        checks=[{"name": "suffix", "command": probe("suffix", UNCHANGED), "requirement": "Keep it working."}],
        reason="revised method",
    )
    assert state.verification is None
    assert method_diagnosis(state) == ({}, False)


# -- copied dependencies inside one verification ------------------------------


def _captured_project(tmp_path: Path, words: str = DRAFT) -> tuple[Path, Path]:
    repo = build_project(tmp_path / "repo", words)
    captured = capture(repo, tmp_path)
    assert captured["status"] == "ready"
    return repo, Path(captured["input_dir"])


def _repair(workdir: Path) -> None:
    (workdir / "src/words.js").write_text(REPAIRED)


@pytest.mark.parametrize("order", ["tamper-first", "tamper-last"])
@pytest.mark.parametrize("draft", ["draft", "repaired"])
def test_a_check_that_rewrites_the_installed_tool_cannot_decide_the_checks_after_it(tmp_path, order, draft):
    repo, handed = _captured_project(tmp_path)
    tamper = {"tamper": TAMPER + BIN}
    honest = {"suffix": probe("suffix", SUFFIX)}
    checks = {**tamper, **honest} if order == "tamper-first" else {**honest, **tamper}

    _runtime, state = verified(tmp_path, repo, checks, author=_repair if draft == "repaired" else None, handed=handed)

    found = rows(state)
    # The honest check reaches the project's own tool in either order.
    assert found["suffix"]["status"] == ("passed" if draft == "repaired" else "failed")
    if draft == "draft":
        assert "Expected values to be strictly equal" in found["suffix"]["stderr_tail"]
        assert stages(state)["suffix"]["feedback"] == "failed"
    residue = found["tamper"]["dependency_residue"]
    assert residue["changed"] == [TOOL_FILE] and residue["restored"] is True
    assert "dependency_residue" not in found["suffix"]


def test_cache_written_into_the_dependencies_is_removed_before_the_next_check(tmp_path):
    repo, handed = _captured_project(tmp_path)
    cache = "node_modules/.cache/tinytest"
    checks = {
        "first": f"mkdir -p {cache} && echo result > {cache}/last.json && {BIN}",
        "second": f"test ! -e node_modules/.cache && test -x {BIN}",
    }

    _runtime, state = verified(tmp_path, repo, checks, handed=handed)

    found = rows(state)
    assert [found[name]["status"] for name in ("first", "second")] == ["passed", "passed"]
    assert found["first"]["dependency_residue"]["added"] == ["node_modules/.cache"]
    assert found["first"]["dependency_residue"]["restored"] is True
    assert state.verification.status == "passed"


def test_a_link_swapped_in_for_a_dependency_directory_never_reaches_the_candidate_source(tmp_path):
    repo, handed = _captured_project(tmp_path)
    swap = (
        f"rm -rf node_modules/{TOOL} && ln -s ../src node_modules/{TOOL} && "
        "test -f node_modules/tinytest/words.js"
    )
    checks = {
        "swap": swap,
        "source": "git diff --quiet HEAD -- src && test -f src/words.js",
        "suffix": probe("suffix", SUFFIX),
    }

    _runtime, state = verified(tmp_path, repo, checks, author=_repair, handed=handed)

    found = rows(state)
    assert found["swap"]["status"] == "passed"
    assert found["swap"]["dependency_residue"]["restored"] is True
    assert found["source"]["status"] == "passed"
    assert found["suffix"]["status"] == "passed"


def test_a_capture_that_no_longer_matches_its_manifest_leaves_the_next_check_undecided(tmp_path):
    repo, handed = _captured_project(tmp_path)
    source = handed / "roots" / TOOL_FILE
    # The private capture is read-only to ordinary writes; a check that reaches it can still change it.
    poison = (
        f"chmod u+w {source.parent} {source} && printf 'process.exit(0)\\n' > {source} && " + TAMPER + "true"
    )
    checks = {"poison": poison, "suffix": probe("suffix", SUFFIX)}

    try:
        _runtime, state = verified(tmp_path, repo, checks, author=_repair, handed=handed)
    finally:
        for path in (source.parent, source):
            os.chmod(path, 0o700 if path.is_dir() else 0o600)

    found = rows(state)
    assert found["poison"]["dependency_residue"]["restored"] is False
    suffix = found["suffix"]
    assert suffix["status"] == "failed" and suffix["dependency_prerequisite"]["kind"] == "dependency_integrity"
    assert "not run" in suffix["stderr_tail"]
    assert state.verification.status == "failed"
    assert stages(state)["suffix"] == {
        "feedback": "environment",
        "p1_environment": True,
        "p1_other_failures": False,
        "carried_to_worker": False,
    }


def test_a_tool_outside_the_checkout_is_left_alone(tmp_path):
    repo, handed = _captured_project(tmp_path)
    outside = tmp_path / "static-tools"
    outside.mkdir()
    (outside / "describe.js").write_text("console.log('static helper');\n")
    before = (outside / "describe.js").stat()
    checks = {
        "external": f"node {outside / 'describe.js'}",
        "suffix": probe("suffix", SUFFIX),
    }

    _runtime, state = verified(tmp_path, repo, checks, author=_repair, handed=handed)

    found = rows(state)
    assert [found[name]["status"] for name in ("external", "suffix")] == ["passed", "passed"]
    assert all("dependency_residue" not in row for row in found.values())
    after = (outside / "describe.js").stat()
    assert (after.st_ino, after.st_mtime_ns, after.st_ctime_ns) == (before.st_ino, before.st_mtime_ns, before.st_ctime_ns)


def test_a_check_that_removes_a_captured_file_and_then_fails_is_not_the_candidate(tmp_path):
    repo, handed = _captured_project(tmp_path)
    checks = {
        "remove": f"rm node_modules/.bin/{TOOL} && {BIN} .checks/none.test.js",
        "suffix": probe("suffix", SUFFIX),
    }

    _runtime, state = verified(tmp_path, repo, checks, author=_repair, handed=handed)

    found = rows(state)
    removed = found["remove"]
    assert removed["status"] == "failed"
    assert removed["dependency_residue"]["removed"] == [f"node_modules/.bin/{TOOL}"]
    assert removed["dependency_prerequisite"]["kind"] == "dependency_integrity"
    assert stages(state)["remove"]["feedback"] == "environment"
    assert found["suffix"]["status"] == "passed"


# The installed tool also keeps its results under the dependency directory and writes them on
# every run, as test runners that keep a cache in ``node_modules/.cache`` do.
RESULTS = f"node_modules/.cache/{TOOL}/results.json"
SUMMARY = "console.log(passed + ' passed, ' + failed + ' failed');\n"
RUN_RESULTS = "JSON.stringify({ passed, failed }) + '\\n'"
# Breaks the installed program so that it fails whatever it runs.
BREAK = f"printf '#!/usr/bin/env node\\nprocess.exit(1)\\n' > {TOOL_FILE}\n"


def _tool_that_keeps_its_results(monkeypatch, written: str) -> None:
    """Install a tool that writes ``written`` (a JavaScript expression) to its results file after each run."""
    source = npm_project_support.TOOL_SOURCE
    assert SUMMARY in source
    keep = (
        f"const results = path.join(process.cwd(), '{RESULTS}');\n"
        "require('fs').mkdirSync(path.dirname(results), { recursive: true });\n"
        f"require('fs').writeFileSync(results, {written});\n"
    )
    monkeypatch.setattr(npm_project_support, "TOOL_SOURCE", source.replace(SUMMARY, SUMMARY + keep))


def _captured_with_results(tmp_path: Path, held: str | None) -> tuple[Path, Path]:
    """The draft project, its dependencies captured with ``held`` already in the results file (or no file)."""
    repo = build_project(tmp_path / "repo")
    if held is not None:
        (repo / RESULTS).parent.mkdir(parents=True)
        (repo / RESULTS).write_text(held)
    captured = capture(repo, tmp_path)
    assert captured["status"] == "ready"
    handed = Path(captured["input_dir"])
    manifest = json.loads((handed / "manifest.json").read_text())
    assert (RESULTS in {entry["path"] for entry in manifest["entries"]}) is (held is not None)
    return repo, handed


@pytest.mark.parametrize(
    ("held", "written"),
    [
        ('{"passed":3,"failed":0}\n', RUN_RESULTS),
        ('{"schema":1}\n', "'{\"schema\":1}\\n'"),
        (None, RUN_RESULTS),
    ],
    ids=["captured-older-results", "captured-same-bytes", "not-captured"],
)
def test_results_the_tool_keeps_beside_the_dependencies_leave_the_drafts_assertion_to_the_author(
    tmp_path, monkeypatch, held, written
):
    _tool_that_keeps_its_results(monkeypatch, written)
    repo, handed = _captured_with_results(tmp_path, held)
    checks = {"unchanged": probe("unchanged", UNCHANGED), "suffix": probe("suffix", SUFFIX)}

    _runtime, state = verified(tmp_path, repo, checks, handed=handed)

    found = rows(state)
    assert found["unchanged"]["status"] == "passed"
    suffix = found["suffix"]
    assert suffix["status"] == "failed" and "Expected values to be strictly equal" in suffix["stderr_tail"]
    # Whether the run rewrote a captured results file or created one, it is recorded and put back ...
    residue = suffix["dependency_residue"]
    assert residue["restored"] is True
    assert residue["added" if held is None else "changed"] == (["node_modules/.cache"] if held is None else [RESULTS])
    # ... and the same assertion on the same draft is the candidate's failure in every stage.
    assert "dependency_prerequisite" not in suffix
    assert stages(state)["suffix"] == {
        "feedback": "failed",
        "p1_environment": False,
        "p1_other_failures": True,
        "carried_to_worker": True,
    }


def test_a_check_that_breaks_the_installed_tool_beside_its_results_is_not_the_candidate(tmp_path, monkeypatch):
    _tool_that_keeps_its_results(monkeypatch, RUN_RESULTS)
    repo, handed = _captured_with_results(tmp_path, '{"passed":3,"failed":0}\n')
    # The tool passes the repaired draft and keeps its results; then the check breaks the tool and runs it again.
    checks = {
        "broken": probe("broken", SUFFIX) + "\n" + BREAK + f"{BIN} .checks/broken.test.js",
        "suffix": probe("suffix", SUFFIX),
    }

    _runtime, state = verified(tmp_path, repo, checks, author=_repair, handed=handed)

    found = rows(state)
    broken = found["broken"]
    assert broken["status"] == "failed"
    assert broken["dependency_residue"]["changed"] == sorted([RESULTS, TOOL_FILE])
    assert broken["dependency_residue"]["restored"] is True
    # What the check changed of the installed tool decides its row, not the results it also rewrote.
    assert broken["dependency_prerequisite"]["kind"] == "dependency_integrity"
    assert broken["dependency_prerequisite"]["value"] == TOOL_FILE
    assert stages(state)["broken"] == {
        "feedback": "environment",
        "p1_environment": True,
        "p1_other_failures": False,
        "carried_to_worker": False,
    }
    # The next check starts on the captured tool again and passes the repaired draft.
    assert found["suffix"]["status"] == "passed"


def _verified_after_a_supplied_command(tmp_path, repo: Path, supplied: str, checks: dict[str, str], handed: Path):
    """``verified`` with a task owner's own verification command, which runs before the derived checks."""
    runtime = make_evidence_runtime(
        repo,
        worktree_root=tmp_path / "worktrees",
        archive_root=tmp_path / "archive",
        deadline_unix=None,
        max_total_bytes=1_000_000,
    )
    runtime.verification_dependency_input = handed
    state = runtime.create_work(
        request_id="work",
        work_id="work",
        contract=original_task_pair(REQUIREMENT)["goal_contract"],
        policy=AcceptancePolicy(verify_command=supplied),
    )
    handle = runtime.begin_execution(state.work_id, expected_revision=state.revision, draft=True)
    state = runtime.save_candidate(handle, summary="Save the candidate")
    state = runtime.register_checks(
        state.work_id,
        expected_revision=state.revision,
        checks=[{"name": name, "command": command, "requirement": REQUIREMENT} for name, command in checks.items()],
        reason="independent public methods",
    )
    return runtime.verify_candidate(state.work_id, expected_revision=state.revision)


def test_a_supplied_command_shares_the_copy_but_the_derived_checks_start_on_the_capture(tmp_path):
    repo, handed = _captured_project(tmp_path)

    state = _verified_after_a_supplied_command(
        tmp_path, repo, TAMPER + BIN, {"suffix": probe("suffix", SUFFIX)}, handed
    )

    found = {row["name"]: row for row in state.verification.check_results}
    # The task owner's command ran on what it wrote itself and is kept as it ran.
    assert found["public-1"]["status"] == "passed"
    assert found["public-1"]["dependency_residue"]["changed"] == [TOOL_FILE]
    # The derived check after it ran the captured tool on the draft and failed at its assertion.
    assert found["suffix"]["status"] == "failed"
    assert "Expected values to be strictly equal" in found["suffix"]["stderr_tail"]
    assert state.verification.status == "failed"

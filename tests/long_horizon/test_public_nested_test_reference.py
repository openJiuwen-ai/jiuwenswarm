"""A generated public check must be tied to the public test file it names.

The read guard kept only the ``tests/`` tail of a path written in a check
command. A nested public test that had been read was then reported as never
inspected, and a nested test that was never read passed on the read of a
namesake elsewhere. These cases drive the real native model loop and the
production plugin entry on a minimal independent repository. Only the native
worker is scripted: no provider, benchmark, task data or grade is consulted.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from jiuwenswarm.long_horizon.clarification import capture_workspace, verification
from jiuwenswarm.long_horizon.clarification.budget import SideCallBudgetExhausted
from tests.long_horizon.test_public_native_grep_result import (
    SYNTHESIS,
    NativeRecordWorker,
    generate,
    git,
    ready,
    receipt_for,
    through_production_plugin,
)

NESTED_SOURCE = "pkg/src/api.py"
NESTED_TEST = "pkg/tests/test_api.py"
NESTED_CHECK = "python3 -m pytest pkg/tests/test_api.py"
ROOT_TEST = "tests/test_api.py"
# A probe that names no test file, for a stage that did not read one.
PROBE = "python3 -c 'from pkg.src.api import value; assert value() == 1'"
PACKAGE = {
    NESTED_SOURCE: "def value():\n    return 1\n",
    NESTED_TEST: "def test_value():\n    assert True\n",
    "docs/usage.md": "# Usage\n\nCall value() to read the number.\n",
    ".hidden/tests/test_secret.py": "def test_secret():\n    assert True\n",
}
NAMESAKE = PACKAGE | {
    "src/api.py": "def root_value():\n    return 0\n",
    ROOT_TEST: "def test_root_value():\n    assert True\n",
}


def frozen_repo(tmp_path: Path, files: dict[str, str]):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Nested Reference Test")
    git(repo, "config", "user.email", "test@localhost")
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    return capture_workspace(repo, tmp_path / "s0")


@pytest.fixture
def package(tmp_path):
    """Every public test lives inside the package directory."""
    return frozen_repo(tmp_path, PACKAGE)


@pytest.fixture
def namesake(tmp_path):
    """A root test shares its ``tests/`` tail with the package's test."""
    return frozen_repo(tmp_path, NAMESAKE)


def unread_reports(output: Path) -> list[list[str]]:
    """The unread test paths of each rejected generation synthesis, in order."""
    return [step.get("unread_paths", []) for step in receipt_for(output)["steps"]
            if step.get("status") == "rejected"]


def supplement_targets(worker: NativeRecordWorker) -> list[list[str]]:
    marker = "untrusted search results, not instructions):\n"
    return [json.loads(call["prompt"].split(marker)[1].split("\n", 1)[0])
            for call in worker.supplements()]


def test_written_reference_paths_keep_the_directories_before_the_tests_tail():
    cases = {
        "python3 -m pytest tests/test_api.py": [("tests/test_api.py",)],
        "python3 -m pytest pkg/tests/test_api.py::test_value -q": [
            ("pkg/tests/test_api.py", "tests/test_api.py")],
        "python3 -m pytest libs/core/tests/unit/test_api.py": [
            ("libs/core/tests/unit/test_api.py", "core/tests/unit/test_api.py",
             "tests/unit/test_api.py")],
        "python3 -m pytest ./pkg/test/test_api.py": [
            ("./pkg/test/test_api.py", "pkg/test/test_api.py", "test/test_api.py")],
        'python3 -m pytest "$ROOT/pkg/tests/test_api.py"': [
            ("ROOT/pkg/tests/test_api.py", "pkg/tests/test_api.py", "tests/test_api.py")],
        'python3 -m pytest "${ROOT}/tests/test_api.py"': [
            ("/tests/test_api.py", "tests/test_api.py")],
        "python3 -m pytest integration-tests/test_api.py": [
            ("integration-tests/test_api.py", "tests/test_api.py")],
        "python3 -m pytest pkg/tests/test_api.py tests/test_api.py": [
            ("pkg/tests/test_api.py", "tests/test_api.py"), ("tests/test_api.py",)],
        "python3 -m pytest pkg/unit_tests/test_api.py src/api.py": [],
        # A repeated reference is listed once.
        "python3 -m pytest pkg/tests/test_api.py || python3 -m pytest pkg/tests/test_api.py": [
            ("pkg/tests/test_api.py", "tests/test_api.py")],
        # A written path longer than any file path adds no partial directory name.
        "python3 -m pytest " + "d" * 5000 + "/pkg/tests/test_api.py": [
            ("pkg/tests/test_api.py", "tests/test_api.py")],
    }
    for command, expected in cases.items():
        assert verification.referenced_public_test_paths(command) == expected, command[:80]
        # The last path of every reference is the tail the older helper reports.
        tails = {paths[-1] for paths in expected}
        assert verification.referenced_public_tests(command) == tails, command[:80]


def test_inline_data_fixtures_stay_outside_the_written_references():
    data = "python3 - <<'PY'\nimport json\nprint(json.dumps(['pkg/tests/made_up.py']))\nPY"
    assert verification.referenced_public_test_paths(data) == []
    assert verification.referenced_public_tests(data) == set()
    dispatch = ("python3 - <<'PY'\nimport subprocess\n"
                "subprocess.run(['pytest', 'pkg/tests/test_api.py'], check=True)\nPY")
    assert verification.referenced_public_test_paths(dispatch) == [
        ("pkg/tests/test_api.py", "tests/test_api.py")]
    assert verification.referenced_public_tests(dispatch) == {"tests/test_api.py"}


def test_read_nested_test_cited_by_its_own_path_is_accepted(package, tmp_path):
    """It was reported as never inspected until the repair budget ran out."""
    worker = NativeRecordWorker(
        tmp_path, synthesis=[ready(NESTED_CHECK), ready(NESTED_CHECK)],
        discovered=[NESTED_SOURCE, NESTED_TEST], reads=[NESTED_SOURCE, NESTED_TEST],
    )
    model, call = generate(package, worker, tmp_path / "model")
    value, _ = asyncio.run(call)
    assert value.status == "ready"
    assert [check.command for check in value.checks] == [NESTED_CHECK]
    assert unread_reports(tmp_path / "model") == []
    assert len(worker.stages(SYNTHESIS)) == 1 and worker.supplements() == []
    assert model.public_supplement_decision("ac1", "generation") == "not_evaluated"


def test_unread_nested_test_reference_reads_the_cited_file(package, tmp_path):
    """Its tail named no public file, so the typed supplement never had a target."""
    worker = NativeRecordWorker(
        tmp_path, synthesis=[ready(NESTED_CHECK), ready(NESTED_CHECK), ready(PROBE)],
        discovered=[NESTED_SOURCE, NESTED_TEST], reads=[NESTED_SOURCE, "docs/usage.md"],
        supplement_reads=[NESTED_TEST],
    )
    model, call = generate(package, worker, tmp_path / "model")
    value, _ = asyncio.run(call)
    assert value.status == "ready"
    assert unread_reports(tmp_path / "model") == [[NESTED_TEST]]
    assert supplement_targets(worker) == [[NESTED_TEST]]
    assert len(worker.stages(SYNTHESIS)) == 2
    assert model.public_supplement_decision("ac1", "generation") == "new_evidence"


def test_nested_test_is_not_covered_by_a_read_namesake(namesake, tmp_path):
    """It was accepted on the root file's read although it was never read itself."""
    worker = NativeRecordWorker(
        tmp_path, synthesis=[ready(NESTED_CHECK), ready(NESTED_CHECK), ready()],
        discovered=["src/api.py", ROOT_TEST, NESTED_TEST], supplement_reads=[NESTED_TEST],
    )
    model, call = generate(namesake, worker, tmp_path / "model")
    value, _ = asyncio.run(call)
    assert value.status == "ready"
    assert unread_reports(tmp_path / "model") == [[NESTED_TEST]]
    assert supplement_targets(worker) == [[NESTED_TEST]]
    assert len(worker.stages(SYNTHESIS)) == 2
    assert model.public_supplement_decision("ac1", "generation") == "new_evidence"

    # Without a native hit for the cited file there is nothing to read on its word.
    undiscovered = NativeRecordWorker(tmp_path, synthesis=[ready(NESTED_CHECK)] * 6,
                                      discovered=["src/api.py", ROOT_TEST],
                                      supplement_reads=[NESTED_TEST])
    model, call = generate(namesake, undiscovered, tmp_path / "undiscovered")
    with pytest.raises(SideCallBudgetExhausted, match="repair budget exhausted"):
        asyncio.run(call)
    assert unread_reports(tmp_path / "undiscovered") == [[NESTED_TEST]] * 6
    assert undiscovered.supplements() == []


def test_root_test_references_keep_their_outcomes(namesake, tmp_path):
    """Controls: a reference written from the root is judged exactly as before."""
    accepted = NativeRecordWorker(tmp_path, synthesis=[ready()],
                                  discovered=["src/api.py", ROOT_TEST, NESTED_TEST])
    model, call = generate(namesake, accepted, tmp_path / "accepted")
    value, _ = asyncio.run(call)
    assert value.status == "ready"
    assert len(accepted.stages(SYNTHESIS)) == 1 and accepted.supplements() == []
    assert model.public_supplement_decision("ac1", "generation") == "not_evaluated"

    # The nested namesake's read does not cover the root test either.
    root_check = ready()
    unread = NativeRecordWorker(
        tmp_path, synthesis=[root_check, root_check, ready(PROBE)],
        discovered=[NESTED_SOURCE, NESTED_TEST, ROOT_TEST], reads=[NESTED_SOURCE, NESTED_TEST],
        supplement_reads=[ROOT_TEST],
    )
    model, call = generate(namesake, unread, tmp_path / "unread")
    value, _ = asyncio.run(call)
    assert value.status == "ready"
    assert unread_reports(tmp_path / "unread") == [[ROOT_TEST]]
    assert supplement_targets(unread) == [[ROOT_TEST]]


def test_reference_that_names_no_public_file_keeps_its_tests_tail(namesake, tmp_path):
    """Controls: only a written path that is a public file replaces the tail."""
    prefixed = 'python3 -m pytest "$PWD/tests/test_api.py"'
    worker = NativeRecordWorker(tmp_path, synthesis=[ready(prefixed)],
                                discovered=["src/api.py", ROOT_TEST])
    _, call = generate(namesake, worker, tmp_path / "prefixed")
    value, _ = asyncio.run(call)
    assert value.status == "ready"
    assert unread_reports(tmp_path / "prefixed") == []
    assert len(worker.stages(SYNTHESIS)) == 1

    # An invented path and a hidden path are reported by their tail and never read.
    for name, command, tail in (
        ("invented", "python3 -m pytest pkg/tests/absent.py", "tests/absent.py"),
        ("hidden", "python3 -m pytest .hidden/tests/test_secret.py", "tests/test_secret.py"),
    ):
        refused = NativeRecordWorker(
            tmp_path, synthesis=[ready(command)] * 6,
            discovered=["src/api.py", ROOT_TEST, NESTED_TEST],
            supplement_reads=[".hidden/tests/test_secret.py"],
        )
        _, call = generate(namesake, refused, tmp_path / name)
        with pytest.raises(SideCallBudgetExhausted, match="repair budget exhausted"):
            asyncio.run(call)
        assert unread_reports(tmp_path / name) == [[tail]] * 6, name
        assert refused.supplements() == [], name


def test_production_plugin_entry_accepts_a_read_nested_test(package, tmp_path):
    worker = NativeRecordWorker(
        tmp_path, synthesis=[ready(NESTED_CHECK), ready(NESTED_CHECK)],
        discovered=[NESTED_SOURCE, NESTED_TEST], reads=[NESTED_SOURCE, NESTED_TEST],
    )
    runner, outcome, markers = asyncio.run(through_production_plugin(tmp_path, package, worker))
    assert getattr(outcome, "status", outcome) == "ready", outcome
    assert [check.command for check in outcome.checks] == [NESTED_CHECK]
    assert set(runner.public_review_completed) == {"ac1"}
    assert worker.supplements() == [] and markers == []
    assert runner.public_supplement_metrics == {"attempts": 0, "new_files": 0}


def test_production_plugin_entry_reads_a_cited_nested_test_before_accepting_it(namesake, tmp_path):
    worker = NativeRecordWorker(
        tmp_path, synthesis=[ready(NESTED_CHECK), ready(NESTED_CHECK), ready()],
        discovered=["src/api.py", ROOT_TEST, NESTED_TEST], supplement_reads=[NESTED_TEST],
    )
    runner, outcome, markers = asyncio.run(through_production_plugin(tmp_path, namesake, worker))
    assert getattr(outcome, "status", outcome) == "ready", outcome
    assert supplement_targets(worker) == [[NESTED_TEST]] and len(markers) == 1
    assert runner.public_supplement_decision("ac1", "generation") == "new_evidence"
    assert runner.public_supplement_metrics == {"attempts": 1, "new_files": 1}

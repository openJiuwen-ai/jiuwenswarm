# Copyright (c) 2026 Chrys. All rights reserved.

"""Each derived public check starts from the committed candidate, not from another check's leftovers."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from jiuwenswarm.pact_core.runtime import AcceptancePolicy, check_runner

from jiuwenswarm.lh import check_prerequisites
from jiuwenswarm.lh.harbor_unified.candidate_artifacts import make_evidence_runtime
from jiuwenswarm.lh.suite import original_task_pair

REQUIREMENT = "Keep the notes tool working and commit everything."
CLEAN = 'test -z "$(git status --porcelain)"'
COMMANDS = {
    # Creates a fixture directory in the checkout and leaves it there.
    "fixture": "mkdir -p checks && printf 'expected\\n' > checks/expected.txt && test -f src/README.md",
    "clean": CLEAN,
    # Appends to a tracked file, as a lock file refresh would.
    "edit": "printf 'more\\n' >> src/README.md",
    "intact": 'test "$(cat src/README.md)" = "Baseline repository."',
    # Changes the file another check is defined by.
    "edit_definition": "printf '# touched\\n' >> spec/notes.sh",
    "defined": "sh spec/notes.sh",
    "build_ignored": "mkdir -p cache && printf 'built\\n' > cache/product.txt",
    "use_ignored": "test -f cache/product.txt",
    # Runs the delivered tool and then requires that the tool left the tree clean.
    "run_then_clean": "sh tool.sh > /dev/null && " + CLEAN,
}


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL
    )
    return done.stdout.rstrip("\n")


def author_baseline(workdir: Path) -> None:
    (workdir / ".gitignore").write_text("cache/\n")
    (workdir / "tool.sh").write_text("cat src/README.md\n")
    (workdir / "spec").mkdir()
    (workdir / "spec/notes.sh").write_text('test "$(sh tool.sh)" = "Baseline repository."\n')


def verified(tmp_path, git_repo_factory, order, *, author=author_baseline, revise=None, before_work=None):
    """Save a candidate, register ``order`` and run it through the real verification entry."""
    repo = git_repo_factory(tmp_path / "repo")
    if before_work is not None:
        before_work(repo)
    runtime = make_evidence_runtime(
        repo,
        worktree_root=tmp_path / "worktrees",
        archive_root=tmp_path / "archive",
        deadline_unix=None,
        max_total_bytes=1_000_000,
    )
    state = runtime.create_work(
        request_id="work",
        work_id="work",
        contract=original_task_pair(REQUIREMENT)["goal_contract"],
        policy=AcceptancePolicy(),
    )
    handle = runtime.begin_execution(state.work_id, expected_revision=state.revision, draft=True)
    author(handle.workdir)
    state = runtime.save_candidate(handle, summary="Save the candidate")
    checks = []
    for name in order:
        check = {"name": name, "command": COMMANDS[name], "requirement": REQUIREMENT}
        if name == "defined":
            check["files"] = ["spec/notes.sh"]
        checks.append(check)
    state = runtime.register_checks(
        state.work_id, expected_revision=state.revision, checks=checks, reason="independent public methods"
    )
    if revise is not None:
        handle = runtime.begin_execution(state.work_id, expected_revision=state.revision)
        revise(handle.workdir)
        state = runtime.save_candidate(handle, summary="Revise the candidate")
    state = runtime.verify_candidate(state.work_id, expected_revision=state.revision)
    return repo, state


def statuses(state) -> dict[str, str]:
    return {row["name"]: row["status"] for row in state.verification.check_results}


@pytest.mark.parametrize("order", [("fixture", "clean"), ("clean", "fixture"), ("clean",)])
def test_cleanliness_reader_gets_the_same_verdict_in_every_order(tmp_path, git_repo_factory, order):
    _, state = verified(tmp_path, git_repo_factory, order)

    assert statuses(state) == dict.fromkeys(order, "passed")
    assert state.verification.status == "passed"


def test_tracked_file_edited_by_an_earlier_check_is_the_candidate_file_again(tmp_path, git_repo_factory):
    _, state = verified(tmp_path, git_repo_factory, ("edit", "intact", "clean"))

    assert statuses(state) == {"edit": "passed", "intact": "passed", "clean": "passed"}


def test_pinned_definition_edited_by_an_earlier_check_still_runs(tmp_path, git_repo_factory):
    _, state = verified(tmp_path, git_repo_factory, ("edit_definition", "defined"))

    assert statuses(state) == {"edit_definition": "passed", "defined": "passed"}


def test_pinned_definition_changed_by_the_candidate_is_still_refused(tmp_path, git_repo_factory):
    def revise(workdir: Path) -> None:
        (workdir / "spec/notes.sh").write_text("true\n")

    _, state = verified(tmp_path, git_repo_factory, ("fixture", "defined"), revise=revise)

    row = state.verification.check_results[1]
    assert (row["name"], row["status"], row["exit_code"]) == ("defined", "failed", None)
    assert row["stderr_tail"].startswith("definition_changed: spec/notes.sh")


def test_ignored_product_of_an_earlier_check_is_kept(tmp_path, git_repo_factory):
    _, state = verified(tmp_path, git_repo_factory, ("build_ignored", "use_ignored", "clean"))

    assert statuses(state) == {"build_ignored": "passed", "use_ignored": "passed", "clean": "passed"}


def test_file_left_by_the_delivered_tool_still_fails_the_check_that_ran_it(tmp_path, git_repo_factory):
    def author(workdir: Path) -> None:
        author_baseline(workdir)
        (workdir / "tool.sh").write_text("date > last-run.log\ncat src/README.md\n")

    _, state = verified(tmp_path, git_repo_factory, ("fixture", "run_then_clean"), author=author)

    assert statuses(state) == {"fixture": "passed", "run_then_clean": "failed"}
    assert state.verification.check_results[1]["exit_code"] == 1


def test_leftovers_are_recorded_on_the_check_that_left_them(tmp_path, git_repo_factory):
    _, state = verified(tmp_path, git_repo_factory, ("fixture", "clean", "intact"))

    left, clean, intact = state.verification.check_results
    assert left.get("checkout_residue") == {
        "entries": ["?? checks/"],
        "omitted": 0,
        "head_moved": False,
        "restored": True,
    }
    assert "checkout_residue" not in clean
    assert "checkout_residue" not in intact


def test_caller_files_that_were_never_committed_survive_a_verification(tmp_path, git_repo_factory):
    def caller_edits(repo: Path) -> None:
        (repo / "scratch").mkdir()
        (repo / "scratch/note.txt").write_text("Caller's untracked note.\n")
        with (repo / "src/README.md").open("a") as handle:
            handle.write("Caller's unstaged edit.\n")
        (repo / "staged.txt").write_text("Caller's staged file.\n")
        git(repo, "add", "staged.txt")

    repo, state = verified(tmp_path, git_repo_factory, ("fixture", "clean"), before_work=caller_edits)

    assert statuses(state) == {"fixture": "passed", "clean": "passed"}
    outside_ledger = [line for line in git(repo, "status", "--porcelain").splitlines() if ".pact" not in line]
    assert outside_ledger == [" M src/README.md", "A  staged.txt", "?? scratch/"]
    assert (repo / "scratch/note.txt").read_text() == "Caller's untracked note.\n"
    assert (repo / "src/README.md").read_text() == "Baseline repository.\nCaller's unstaged edit.\n"
    assert (repo / "staged.txt").read_text() == "Caller's staged file.\n"


# --- the sealed runner command itself, in directories this test controls ---


def derived(name: str, command: str) -> dict[str, object]:
    return {"name": name, "command": command, "source": "derived", "fingerprint": name}


def supplied(name: str, command: str) -> dict[str, object]:
    return {"name": name, "command": command, "source": "supplied"}


def run_sealed(tmp_path: Path, directory: Path, candidate: str, checks: list[dict[str, object]]):
    """Run exactly the command ``observed_command`` builds, with ``directory`` as its checkout."""
    manifest = tmp_path / "sealed.checks.json"
    manifest.write_text(
        json.dumps(
            {
                "schema": "pact-runtime/check-run/v1",
                "candidate": candidate,
                "checks": checks,
                "checks_fingerprint": "f" * 64,
                "deadline": None,
            }
        )
    )
    loop = tmp_path / "loop"
    loop.mkdir()
    subprocess.run(
        [
            sys.executable,
            "-I",
            check_prerequisites.__file__,
            check_runner.__file__,
            str(manifest),
            hashlib.sha256(manifest.read_bytes()).hexdigest(),
        ],
        cwd=directory,
        env={**os.environ, "PACT_LOOP_DIR": str(loop)},
        capture_output=True,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    return json.loads((loop / "check-results.json").read_text())["results"]


def detached_checkout(repo: Path, directory: Path) -> str:
    """A linked, detached checkout of the repository head, as Core creates for verification."""
    candidate = git(repo, "rev-parse", "HEAD")
    git(repo, "worktree", "add", "--detach", str(directory), candidate)
    return candidate


def test_supplied_commands_share_the_checkout_until_the_first_derived_check(tmp_path, git_repo_factory):
    repo = git_repo_factory(tmp_path / "repo")
    checkout = tmp_path / "verification"
    candidate = detached_checkout(repo, checkout)

    rows = run_sealed(
        tmp_path,
        checkout,
        candidate,
        [
            supplied("public-1", "mkdir -p out && printf 'built\\n' > out/product.txt"),
            supplied("public-2", "test -f out/product.txt"),
            derived("clean", CLEAN),
        ],
    )

    assert [row["status"] for row in rows] == ["passed", "passed", "passed"]
    assert "checkout_residue" not in rows[0]
    assert rows[1].get("checkout_residue", {}).get("entries") == ["?? out/"]


def test_branch_a_check_created_is_left_where_the_check_put_it(tmp_path, git_repo_factory):
    repo = git_repo_factory(tmp_path / "repo")
    checkout = tmp_path / "verification"
    candidate = detached_checkout(repo, checkout)
    commit = "git -c user.name=check -c user.email=check@example.invalid commit -q --allow-empty -m probe"

    rows = run_sealed(
        tmp_path,
        checkout,
        candidate,
        [
            derived("branches", f"git checkout -q -b probe && {commit}"),
            derived("head", f'test "$(git rev-parse HEAD)" = {candidate} && ! git symbolic-ref -q HEAD'),
        ],
    )

    assert [row["status"] for row in rows] == ["passed", "passed"]
    assert rows[0].get("checkout_residue") == {"entries": [], "omitted": 0, "head_moved": True, "restored": True}
    probe = git(repo, "rev-parse", "refs/heads/probe")
    assert probe != candidate
    assert git(repo, "rev-parse", "refs/heads/probe^") == candidate


def test_checkout_that_cannot_be_put_back_is_reported_and_stays_visible(tmp_path, git_repo_factory):
    repo = git_repo_factory(tmp_path / "repo")
    checkout = tmp_path / "verification"
    candidate = detached_checkout(repo, checkout)
    # A stale index lock, as a Git process killed inside a check leaves it, refuses the checkout.
    blocks = "printf 'more\\n' >> src/README.md && : > \"$(git rev-parse --git-dir)/index.lock\""

    rows = run_sealed(
        tmp_path,
        checkout,
        candidate,
        [derived("blocks", blocks), derived("clean", CLEAN), derived("present", "test -f src/README.md")],
    )

    assert [row["status"] for row in rows] == ["passed", "failed", "passed"]
    residue = rows[0].get("checkout_residue", {})
    assert (residue.get("entries"), residue.get("restored")) == ([" M src/README.md"], False)
    # The edit belongs to the first check only: later rows do not repeat it as their own.
    assert "checkout_residue" not in rows[1]
    assert (checkout / "src/README.md").read_text() == "Baseline repository.\nmore\n"


def test_restoring_the_checkout_runs_no_repository_hook(tmp_path, git_repo_factory):
    repo = git_repo_factory(tmp_path / "repo")
    marker = tmp_path / "hook-ran"
    hook = repo / ".git/hooks/post-checkout"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\necho ran >> '{marker}'\n")
    hook.chmod(0o755)
    checkout = tmp_path / "verification"
    candidate = detached_checkout(repo, checkout)
    after_checkout = marker.read_text()

    rows = run_sealed(
        tmp_path,
        checkout,
        candidate,
        [derived("edit", "printf 'more\\n' >> src/README.md"), derived("clean", CLEAN)],
    )

    assert [row["status"] for row in rows] == ["passed", "passed"]
    assert marker.read_text() == after_checkout == "ran\n"


def _main_worktree(repo: Path, tmp_path: Path) -> tuple[Path, str]:
    return repo, git(repo, "rev-parse", "HEAD")


def _attached_worktree(repo: Path, tmp_path: Path) -> tuple[Path, str]:
    directory = tmp_path / "attached"
    git(repo, "worktree", "add", "-b", "feature", str(directory))
    return directory, git(repo, "rev-parse", "HEAD")


def _other_commit(repo: Path, tmp_path: Path) -> tuple[Path, str]:
    directory = tmp_path / "other"
    detached_checkout(repo, directory)
    (repo / "src/README.md").write_text("Later commit.\n")
    git(repo, "commit", "-am", "Later")
    return directory, git(repo, "rev-parse", "HEAD")


def _already_holding_files(repo: Path, tmp_path: Path) -> tuple[Path, str]:
    directory = tmp_path / "holding"
    candidate = detached_checkout(repo, directory)
    (directory / "mine.txt").write_text("Not the product's file.\n")
    with (directory / "src/README.md").open("a") as handle:
        handle.write("Not the product's edit.\n")
    return directory, candidate


@pytest.mark.parametrize(
    "directory_of", [_main_worktree, _attached_worktree, _other_commit, _already_holding_files]
)
def test_directory_that_is_not_the_clean_sealed_checkout_is_left_alone(tmp_path, git_repo_factory, directory_of):
    repo = git_repo_factory(tmp_path / "repo")
    directory, candidate = directory_of(repo, tmp_path)
    head = git(directory, "rev-parse", "HEAD")
    branch = subprocess.run(
        ["git", "symbolic-ref", "-q", "HEAD"], cwd=directory, capture_output=True, text=True, check=False
    ).stdout
    present = [item for item in (directory / "mine.txt", directory / "src/README.md") if item.exists()]
    files = {item.name: item.read_bytes() for item in present}
    leaves = "printf 'x\\n' > left.txt && printf 'more\\n' >> src/README.md"

    rows = run_sealed(tmp_path, directory, candidate, [derived("leaves", leaves), derived("clean", CLEAN)])

    assert [row["status"] for row in rows] == ["passed", "failed"]
    assert all("checkout_residue" not in row for row in rows)
    assert (directory / "left.txt").read_text() == "x\n"
    assert (directory / "src/README.md").read_bytes() == files["README.md"] + b"more\n"
    if "mine.txt" in files:
        assert (directory / "mine.txt").read_bytes() == files["mine.txt"]
    assert git(directory, "rev-parse", "HEAD") == head
    assert (
        subprocess.run(
            ["git", "symbolic-ref", "-q", "HEAD"], cwd=directory, capture_output=True, text=True, check=False
        ).stdout
        == branch
    )

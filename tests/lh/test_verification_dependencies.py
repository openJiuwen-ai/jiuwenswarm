# Copyright (c) 2026 Chrys. All rights reserved.

"""Public checks reach their assertions with the project's own installed tools.

The npm project of ``npm_project_support`` keeps its test tool in the ignored
``node_modules``. A Git checkout of a candidate has none of it. These tests run
the real capture, Core's real verification entry and the real check wrapper.
"""

from __future__ import annotations

import json
import shlex
import shutil
import time
from pathlib import Path

import pytest
from jiuwenswarm.pact_core.runtime import AcceptancePolicy

from jiuwenswarm.lh import check_prerequisites, dependency_environment
from jiuwenswarm.lh.dependency_environment import (
    DependencySession,
    capture_dependency_input,
    descriptor_cleanup_available,
    verification_dependency_input,
)
from jiuwenswarm.lh.harbor_unified.candidate_artifacts import make_evidence_runtime
from jiuwenswarm.lh.suite import original_task_pair
from npm_project_support import (
    DEFAULT_PROBE,
    LOCK,
    REPAIRED,
    SUFFIX_PROBE,
    TOOL,
    TOOL_SOURCE,
    UNCHANGED_PROBE,
    build_project,
    git,
    install_tool,
    json_text,
    probe,
)

pytestmark = [
    pytest.mark.skipif(shutil.which("node") is None, reason="the npm project's tool needs node"),
    pytest.mark.skipif(not descriptor_cleanup_available(), reason="dependency capture is unavailable here"),
]
REQUIREMENT = "Keep truncateWords working as documented."
ASSERTION = "Expected values to be strictly equal"


def capture(repo: Path, tmp_path: Path) -> dict:
    return capture_dependency_input(repo, tmp_path / "dependency-input", deadline=time.time() + 60)


def verified(tmp_path, repo: Path, checks: dict[str, str], *, author=None, handed: Path | None = None):
    """Save the author's candidate, register ``checks`` and run Core's verification of it."""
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
        policy=AcceptancePolicy(),
    )
    handle = runtime.begin_execution(state.work_id, expected_revision=state.revision, draft=True)
    if author is not None:
        author(handle.workdir)
    state = runtime.save_candidate(handle, summary="Save the candidate")
    state = runtime.register_checks(
        state.work_id,
        expected_revision=state.revision,
        checks=[
            {"name": name, "command": command, "requirement": REQUIREMENT} for name, command in checks.items()
        ],
        reason="independent public methods",
    )
    state = runtime.verify_candidate(state.work_id, expected_revision=state.revision)
    return runtime, state


def rows(state) -> dict[str, dict]:
    return {row["name"]: row for row in state.verification.check_results}


def repair(workdir: Path) -> None:
    (workdir / "src/words.js").write_text(REPAIRED)


# -- capture -------------------------------------------------------------------


def test_npm_install_is_captured_out_of_the_arena_with_a_readable_manifest(tmp_path):
    repo = build_project(tmp_path / "repo")

    result = capture(repo, tmp_path)

    assert (result["status"], result["layout"], result["roots"]) == ("ready", "npm", ["node_modules"])
    assert not (repo / "node_modules").exists()
    assert set(result["identity"]) == {"package.json", "package-lock.json"}
    manifest = Path(result["input_dir"]) / "manifest.json"
    # One compact encoding, read back under the same bound it was written under.
    assert manifest.stat().st_size <= dependency_environment.DEFAULT_MAX_MANIFEST_BYTES
    assert "\n " not in manifest.read_text()
    paths = {entry["path"] for entry in json.loads(manifest.read_text())["entries"]}
    assert {"node_modules/.bin/" + TOOL, "node_modules/" + TOOL + "/bin/tinytest.js"} <= paths


@pytest.mark.parametrize(
    "mutation", ["other-version", "unlocked-package", "nested-root", "no-install-record", "two-locks"]
)
def test_npm_install_that_is_not_the_locked_one_is_left_alone(tmp_path, mutation):
    repo = build_project(tmp_path / "repo", installed=mutation != "other-version")
    if mutation == "other-version":
        install_tool(repo, installed_version="1.0.1")
    elif mutation == "unlocked-package":
        hidden = json.loads((repo / "node_modules/.package-lock.json").read_text())
        hidden["packages"]["node_modules/left-pad"] = {"version": "1.3.0"}
        (repo / "node_modules/.package-lock.json").write_text(json_text(hidden))
    elif mutation == "nested-root":
        (repo / "src/node_modules").mkdir()
    elif mutation == "no-install-record":
        (repo / "node_modules/.package-lock.json").unlink()
    else:
        (repo / "npm-shrinkwrap.json").write_text(json_text(LOCK))
        git(repo, "add", "npm-shrinkwrap.json")
        git(repo, "commit", "-q", "-m", "Shrinkwrap too")

    result = capture(repo, tmp_path)

    assert result["status"] in {"rejected", "skipped"}
    assert (repo / "node_modules").is_dir()


def test_manifest_beyond_its_read_bound_restores_the_arena(tmp_path, monkeypatch):
    repo = build_project(tmp_path / "repo")
    monkeypatch.setattr(dependency_environment, "DEFAULT_MAX_MANIFEST_BYTES", 200)

    result = capture(repo, tmp_path)

    assert (result["status"], result["reason"]) == ("skipped", "dependency manifest exceeds its read bound")
    assert (repo / "node_modules/.bin" / TOOL).is_symlink()
    assert not (tmp_path / "dependency-input").exists()


def test_writer_checkout_receives_the_npm_install_and_gives_it_back(tmp_path):
    repo = build_project(tmp_path / "repo")
    result = capture(repo, tmp_path)
    git(repo, "worktree", "add", "-q", "--detach", str(tmp_path / "writer"), "HEAD")

    with DependencySession(result, tmp_path / "writer", "P0", deadline=time.time() + 60) as session:
        assert (tmp_path / "writer/node_modules/.bin" / TOOL).exists()
        assert session.report()["status"] == "materialized"
    assert not (tmp_path / "writer/node_modules").exists()
    assert session.report()["status"] == "clean"


def test_wrapper_and_capture_agree_on_identity_files_and_the_manifest_bound():
    assert check_prerequisites._DEPENDENCY_IDENTITY_NAMES == dependency_environment._IDENTITY_NAMES
    assert check_prerequisites._DEPENDENCY_MANIFEST_BYTES == dependency_environment.DEFAULT_MAX_MANIFEST_BYTES
    assert check_prerequisites._DEPENDENCY_MANIFEST_SCHEMA == dependency_environment.MANIFEST_SCHEMA


def test_only_a_ready_hosted_suite_capture_reaches_verification(tmp_path):
    ready = {"schema": dependency_environment.CAPTURE_SCHEMA, "status": "ready", "input_dir": str(tmp_path)}

    def args(**changes):
        values = {"dependency_capture": ready, "dependency_materialization": True, "hosted_run_json": True,
                  "workflow": "suite"}
        values.update(changes)
        return type("Args", (), values)()

    assert verification_dependency_input(args()) == tmp_path
    for change in (
        {"dependency_materialization": False},
        {"hosted_run_json": False},
        {"workflow": "benchmark"},
        {"dependency_capture": None},
        {"dependency_capture": {**ready, "status": "skipped"}},
    ):
        assert verification_dependency_input(args(**change)) is None


# -- verification ---------------------------------------------------------------


def test_checks_run_the_project_tool_and_the_draft_fails_at_its_assertion(tmp_path):
    repo = build_project(tmp_path / "repo")
    handed = Path(capture(repo, tmp_path)["input_dir"])

    _, state = verified(tmp_path, repo, {"suffix": SUFFIX_PROBE, "unchanged": UNCHANGED_PROBE}, handed=handed)

    suffix, unchanged = rows(state)["suffix"], rows(state)["unchanged"]
    assert (unchanged["status"], unchanged["exit_code"]) == ("passed", 0)
    assert (suffix["status"], suffix["exit_code"]) == ("failed", 1)
    assert ASSERTION in suffix["stderr_tail"] and "'one...'" in suffix["stderr_tail"]
    assert "not ok - a caller suffix replaces the default" in suffix["stdout_tail"]
    assert "dependency_prerequisite" not in suffix
    assert suffix["dependency_handoff"]["status"] == "materialized"
    assert suffix["dependency_handoff"]["roots"] == ["node_modules"]


def test_the_same_tool_passes_the_repaired_candidate(tmp_path):
    repo = build_project(tmp_path / "repo")
    handed = Path(capture(repo, tmp_path)["input_dir"])

    _, state = verified(
        tmp_path, repo, {"suffix": SUFFIX_PROBE, "default": DEFAULT_PROBE}, author=repair, handed=handed
    )

    assert {name: row["status"] for name, row in rows(state).items()} == {"suffix": "passed", "default": "passed"}
    assert state.verification.status == "passed"


def test_probe_left_by_a_failing_check_does_not_reach_the_next_one(tmp_path):
    repo = build_project(tmp_path / "repo")
    handed = Path(capture(repo, tmp_path)["input_dir"])
    clean = 'test -z "$(git status --porcelain)"'

    _, state = verified(
        tmp_path, repo, {"suffix": SUFFIX_PROBE, "unchanged": UNCHANGED_PROBE, "clean": clean}, handed=handed
    )

    result = rows(state)
    assert [result[name]["status"] for name in ("suffix", "unchanged", "clean")] == ["failed", "passed", "passed"]
    # The next check started from the committed candidate, with the copied tools still in place.
    assert result["suffix"]["checkout_residue"]["entries"] == ["?? .checks/"]
    assert result["suffix"]["checkout_residue"]["restored"] is True


def test_candidate_never_carries_the_copied_dependencies(tmp_path):
    repo = build_project(tmp_path / "repo")
    handed = Path(capture(repo, tmp_path)["input_dir"])

    runtime, state = verified(tmp_path, repo, {"suffix": SUFFIX_PROBE}, author=repair, handed=handed)

    tree = git(repo, "ls-tree", "-r", "--name-only", state.candidate.checkpoint)
    assert "node_modules" not in tree and ".checks" not in tree
    assert not list((tmp_path / "worktrees").rglob("node_modules"))
    # The captured input is still sealed and complete for the next checkout.
    assert (handed / "roots/node_modules/.bin" / TOOL).is_symlink()


@pytest.mark.parametrize(
    "runner",
    [f"./node_modules/.bin/{TOOL}", f"sh -c './node_modules/.bin/{TOOL} \"$1\" || exit 1' probe"],
    ids=["not-found-127", "wrapped-into-1"],
)
def test_candidate_with_a_changed_lock_gets_no_copy_and_fails_as_environment(tmp_path, runner):
    repo = build_project(tmp_path / "repo")
    handed = Path(capture(repo, tmp_path)["input_dir"])

    def author(workdir: Path) -> None:
        repair(workdir)
        lock = json.loads((workdir / "package-lock.json").read_text())
        lock["packages"]["node_modules/" + TOOL]["version"] = "1.0.2"
        (workdir / "package-lock.json").write_text(json_text(lock))

    check = probe("suffix", "exports.suffix = () => assert.ok(truncateWords);\n", runner=runner)
    _, state = verified(tmp_path, repo, {"suffix": check}, author=author, handed=handed)

    row = rows(state)["suffix"]
    assert row["status"] == "failed" and row["exit_code"] in (1, 127)
    assert row["dependency_handoff"]["status"] == "skipped"
    assert "lock files are not the ones" in row["dependency_handoff"]["reason"]
    assert row["dependency_prerequisite"] == {
        "kind": "project_tool", "value": TOOL, "tools": [TOOL], "handoff": "skipped",
    }


def test_project_that_never_installed_its_tools_fails_as_environment(tmp_path):
    repo = build_project(tmp_path / "repo", installed=False)
    assert capture(repo, tmp_path)["status"] == "empty"

    _, state = verified(tmp_path, repo, {"suffix": SUFFIX_PROBE}, author=repair, handed=None)

    row = rows(state)["suffix"]
    assert (row["status"], row["exit_code"]) == ("failed", 127)
    assert "dependency_handoff" not in row
    assert row["dependency_prerequisite"]["value"] == TOOL
    assert row["dependency_prerequisite"]["handoff"] == "not_captured"


@pytest.mark.parametrize(
    ("provides", "witnessed"),
    [
        # Like an install from a local cache: the tool is there when the check runs it.
        ("cp {tool} node_modules/.bin/tinytest && chmod +x node_modules/.bin/tinytest", False),
        # A link to a package that is not installed provides nothing.
        ("ln -s ../tinytest/bin/tinytest.js node_modules/.bin/tinytest", True),
    ],
    ids=["tool-in-place", "dangling-link"],
)
def test_a_check_that_provides_the_tool_itself_is_judged_by_what_it_provided(tmp_path, provides, witnessed):
    repo = build_project(tmp_path / "repo", installed=False)
    tool = tmp_path / "local-cache/tinytest.js"
    tool.parent.mkdir()
    tool.write_text(TOOL_SOURCE)
    setup = "mkdir -p node_modules/.bin && " + provides.format(tool=shlex.quote(str(tool))) + " && "

    _, state = verified(tmp_path, repo, {"suffix": setup + SUFFIX_PROBE}, handed=None)

    row = rows(state)["suffix"]
    if witnessed:
        assert (row["status"], row["exit_code"]) == ("failed", 127)
        assert row["dependency_prerequisite"]["tools"] == [TOOL]
    else:
        # The draft's own defect, reached with the tool the check put in place.
        assert (row["status"], row["exit_code"]) == ("failed", 1)
        assert ASSERTION in row["stderr_tail"]
        assert "dependency_prerequisite" not in row


def test_a_missing_executable_the_project_itself_must_provide_stays_a_candidate_failure(tmp_path):
    repo = build_project(tmp_path / "repo")
    handed = Path(capture(repo, tmp_path)["input_dir"])
    cli = "./bin/wordtools.js 'one two three' 1"

    _, state = verified(tmp_path, repo, {"cli": cli, "suffix": SUFFIX_PROBE}, author=repair, handed=handed)

    row = rows(state)["cli"]
    assert (row["status"], row["exit_code"]) == ("failed", 127)
    assert "dependency_prerequisite" not in row
    assert rows(state)["suffix"]["status"] == "passed"


# -- a tool started by the path of its program file ------------------------------------

SUFFIX_BODY = (
    "exports['a caller suffix replaces the default'] = () =>\n"
    "  assert.strictEqual(truncateWords('one two three', 1, ' [more]'), 'one [more]');\n"
)
PROGRAM = f"node_modules/{TOOL}/bin/tinytest.js"
# The draft's own module needs a file the draft never delivered.
NEEDS_SPLIT = REPAIRED.replace(
    "'use strict';\n", "'use strict';\n\nconst split = require('./split');\n"
).replace("text.split(/\\s+/).filter(Boolean)", "split(text)")


def redeclare(repo: Path, *, package: str | None = None, lock: bool = True, transitive: bool = False) -> str:
    """Declare the test tool as ``package`` (program ``lib/run.js``), drop the lock file, or run the
    program of a package only the lock file names (a dependency of a dependency); commit."""
    program = PROGRAM
    if transitive:
        locked = json.loads((repo / "package-lock.json").read_text())
        locked["packages"]["node_modules/run-helper"] = {"version": "2.0.0", "dev": True}
        (repo / "package-lock.json").write_text(json_text(locked))
        git(repo, "commit", "-q", "-am", "Lock a dependency of the test tool")
        return "node_modules/run-helper/bin/run.js"
    if package is None and lock:
        return program
    if package is not None:
        program = f"node_modules/{package}/lib/run.js"
        manifest = json.loads((repo / "package.json").read_text())
        manifest["devDependencies"] = {package: "1.0.0"}
        (repo / "package.json").write_text(json_text(manifest))
        locked = json.loads((repo / "package-lock.json").read_text())
        entry = locked["packages"].pop("node_modules/" + TOOL)
        locked["packages"][""]["devDependencies"] = {package: "1.0.0"}
        locked["packages"]["node_modules/" + package] = {**entry, "bin": {"wordcheck": "lib/run.js"}}
        (repo / "package-lock.json").write_text(json_text(locked))
    if not lock:
        (repo / "package-lock.json").unlink()
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "Declare the test tool")
    return program


@pytest.mark.parametrize(
    ("runner_prefix", "package", "lock", "transitive"),
    [
        ("", None, True, False),
        ("./", None, True, False),
        ("", "@acme/wordcheck", True, False),
        ("", None, False, False),
        ("", None, True, True),
    ],
    ids=["program-path", "dot-slash", "scoped-package", "declared-without-a-lock", "locked-dependency-of-a-dependency"],
)
def test_tool_started_by_its_program_path_without_an_install_fails_as_environment(
    tmp_path, runner_prefix, package, lock, transitive
):
    repo = build_project(tmp_path / "repo", installed=False)
    program = redeclare(repo, package=package, lock=lock, transitive=transitive)
    check = probe("suffix", SUFFIX_BODY, runner=f"node {runner_prefix}{program}")

    _, state = verified(tmp_path, repo, {"suffix": check}, author=repair, handed=None)

    row = rows(state)["suffix"]
    assert (row["status"], row["exit_code"]) == ("failed", 1)
    assert row["dependency_prerequisite"] == {
        "kind": "project_tool", "value": program, "tools": [program], "handoff": "not_captured",
    }


def test_tool_started_by_its_program_path_reaches_the_drafts_assertion(tmp_path):
    repo = build_project(tmp_path / "repo")
    handed = Path(capture(repo, tmp_path)["input_dir"])
    check = probe("suffix", SUFFIX_BODY, runner=f"node {PROGRAM}")

    _, state = verified(tmp_path, repo, {"suffix": check}, handed=handed)

    row = rows(state)["suffix"]
    assert (row["status"], row["exit_code"]) == ("failed", 1)
    assert ASSERTION in row["stderr_tail"] and "'one...'" in row["stderr_tail"]
    assert "dependency_prerequisite" not in row


def test_module_the_candidate_never_delivered_stays_a_candidate_failure(tmp_path):
    repo = build_project(tmp_path / "repo")
    handed = Path(capture(repo, tmp_path)["input_dir"])
    check = probe("suffix", SUFFIX_BODY, runner=f"node {PROGRAM}")

    def author(workdir: Path) -> None:
        (workdir / "src/words.js").write_text(NEEDS_SPLIT)

    _, state = verified(tmp_path, repo, {"suffix": check}, author=author, handed=handed)

    row = rows(state)["suffix"]
    assert (row["status"], row["exit_code"]) == ("failed", 1)
    # Node reports the draft's missing module the way it would report a missing tool.
    assert "Cannot find module './split'" in row["stderr_tail"]
    assert "dependency_prerequisite" not in row


def test_program_path_of_a_package_the_project_never_declared_is_no_project_tool(tmp_path):
    repo = build_project(tmp_path / "repo", installed=False)
    check = probe("suffix", SUFFIX_BODY, runner="node node_modules/other-runner/bin/run.js")

    _, state = verified(tmp_path, repo, {"suffix": check}, author=repair, handed=None)

    row = rows(state)["suffix"]
    assert (row["status"], row["exit_code"]) == ("failed", 1)
    assert "dependency_prerequisite" not in row


def test_tool_the_project_keeps_in_version_control_and_the_candidate_deleted_is_the_candidates(tmp_path):
    repo = build_project(tmp_path / "repo", installed=False)
    (repo / ".gitignore").write_text("")
    install_tool(repo)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "Vendor the test tool")
    check = probe("suffix", SUFFIX_BODY, runner=f"node {PROGRAM}")

    def author(workdir: Path) -> None:
        repair(workdir)
        shutil.rmtree(workdir / "node_modules" / TOOL)

    _, state = verified(tmp_path, repo, {"suffix": check}, author=author, handed=None)

    row = rows(state)["suffix"]
    assert (row["status"], row["exit_code"]) == ("failed", 1)
    assert "dependency_prerequisite" not in row


def test_check_that_puts_the_program_in_place_itself_is_judged_by_what_it_ran(tmp_path):
    repo = build_project(tmp_path / "repo", installed=False)
    tool = tmp_path / "local-cache/tinytest.js"
    tool.parent.mkdir()
    tool.write_text(TOOL_SOURCE)
    setup = f"mkdir -p node_modules/{TOOL}/bin && cp {shlex.quote(str(tool))} {PROGRAM} && "

    _, state = verified(tmp_path, repo, {"suffix": setup + probe("suffix", SUFFIX_BODY, runner=f"node {PROGRAM}")})

    row = rows(state)["suffix"]
    # The draft's own defect, reached with the program the check put in place.
    assert (row["status"], row["exit_code"]) == ("failed", 1)
    assert ASSERTION in row["stderr_tail"]
    assert "dependency_prerequisite" not in row


def test_dependency_path_that_resolves_into_the_projects_own_files_is_the_candidates(tmp_path):
    repo = build_project(tmp_path / "repo", installed=False)
    manifest = json.loads((repo / "package.json").read_text())
    manifest["dependencies"] = {"mylib": "file:lib/mylib"}
    (repo / "package.json").write_text(json_text(manifest))
    git(repo, "commit", "-q", "-am", "Depend on the project's own library")
    # Installed the way npm links a local package; the draft never delivered lib/mylib/index.js.
    check = "mkdir -p node_modules && ln -s ../lib/mylib node_modules/mylib && node node_modules/mylib/index.js"

    _, state = verified(tmp_path, repo, {"mylib": check}, author=repair, handed=None)

    row = rows(state)["mylib"]
    assert (row["status"], row["exit_code"]) == ("failed", 1)
    assert "dependency_prerequisite" not in row


# -- the same program reached through a directory the shell supplies -------------------------

# Each one is the checkout's own program file once the shell has run; the wrapper reads no shell.
CHECKOUT_SPELLINGS = {
    "pwd-variable": 'node "$PWD/{program}"',
    "braced-variable": 'node "${{PWD}}/{program}"',
    "command-substitution": 'node "$(pwd)/{program}"',
    "assigned-variable": 'here=$(pwd); node "$here/{program}"',
    "git-toplevel": 'node "$(git rev-parse --show-toplevel)/{program}"',
    "from-a-subdirectory": "cd src && node ../{program}",
}
# The same launch with everything the check prints thrown away.
SILENCED = 'exec >/dev/null 2>&1; node "$PWD/{program}"'


@pytest.mark.parametrize(
    ("spelling", "package"),
    [*((name, None) for name in CHECKOUT_SPELLINGS), ("pwd-variable", "@acme/wordcheck")],
    ids=[*CHECKOUT_SPELLINGS, "pwd-variable-scoped-package"],
)
def test_tool_started_through_a_directory_the_shell_supplies_fails_as_environment(tmp_path, spelling, package):
    repo = build_project(tmp_path / "repo", installed=False)
    program = redeclare(repo, package=package)
    check = probe("suffix", SUFFIX_BODY, runner=CHECKOUT_SPELLINGS[spelling].format(program=program))

    _, state = verified(tmp_path, repo, {"suffix": check}, author=repair, handed=None)

    row = rows(state)["suffix"]
    assert (row["status"], row["exit_code"]) == ("failed", 1)
    # The run's own record names the checkout's copy of the program, which is not there.
    assert "/" + program in row["stderr_tail"]
    assert row["dependency_prerequisite"] == {
        "kind": "project_tool", "value": program, "tools": [program], "handoff": "not_captured",
    }


@pytest.mark.parametrize("spelling", ["pwd-variable", "command-substitution"])
def test_tool_reached_through_a_directory_the_shell_supplies_reaches_the_drafts_assertion(tmp_path, spelling):
    repo = build_project(tmp_path / "repo")
    handed = Path(capture(repo, tmp_path)["input_dir"])
    check = probe("suffix", SUFFIX_BODY, runner=CHECKOUT_SPELLINGS[spelling].format(program=PROGRAM))

    _, state = verified(tmp_path, repo, {"suffix": check}, handed=handed)

    row = rows(state)["suffix"]
    assert (row["status"], row["exit_code"]) == ("failed", 1)
    assert ASSERTION in row["stderr_tail"] and "'one...'" in row["stderr_tail"]
    assert "dependency_prerequisite" not in row


def test_module_the_candidate_never_delivered_stays_its_failure_through_a_directory_the_shell_supplies(tmp_path):
    repo = build_project(tmp_path / "repo")
    handed = Path(capture(repo, tmp_path)["input_dir"])
    check = probe("suffix", SUFFIX_BODY, runner=CHECKOUT_SPELLINGS["pwd-variable"].format(program=PROGRAM))

    def author(workdir: Path) -> None:
        (workdir / "src/words.js").write_text(NEEDS_SPLIT)

    _, state = verified(tmp_path, repo, {"suffix": check}, author=author, handed=handed)

    row = rows(state)["suffix"]
    assert (row["status"], row["exit_code"]) == ("failed", 1)
    # The record names the installed program too: it is there, and it ran.
    assert "Cannot find module './split'" in row["stderr_tail"] and "/" + PROGRAM in row["stderr_tail"]
    assert "dependency_prerequisite" not in row


def test_launch_whose_record_names_no_copy_of_the_program_stays_undecided(tmp_path):
    repo = build_project(tmp_path / "repo", installed=False)
    check = probe("suffix", SUFFIX_BODY, runner=SILENCED.format(program=PROGRAM))

    _, state = verified(tmp_path, repo, {"suffix": check}, author=repair, handed=None)

    row = rows(state)["suffix"]
    assert (row["status"], row["exit_code"], row["stdout_tail"], row["stderr_tail"]) == ("failed", 1, "", "")
    assert row["dependency_prerequisite"] == {
        "kind": "project_tool", "value": PROGRAM, "tools": [PROGRAM], "handoff": "not_captured",
        "launch": "unconfirmed",
    }


def test_silenced_launch_of_an_installed_tool_stays_the_drafts_failure(tmp_path):
    repo = build_project(tmp_path / "repo")
    handed = Path(capture(repo, tmp_path)["input_dir"])
    check = probe("suffix", SUFFIX_BODY, runner=SILENCED.format(program=PROGRAM))

    _, state = verified(tmp_path, repo, {"suffix": check}, handed=handed)

    row = rows(state)["suffix"]
    assert (row["status"], row["exit_code"]) == ("failed", 1)
    assert "dependency_prerequisite" not in row


@pytest.mark.parametrize(
    ("runner", "prints"),
    [
        ('node {copy}', "message"),
        ('tools={outside}; node "$tools/{program}"', "stack"),
    ],
    ids=["literal-path", "through-a-variable-printing-its-stack"],
)
def test_tool_that_runs_from_a_copy_outside_the_checkout_keeps_the_drafts_failure(tmp_path, runner, prints):
    repo = build_project(tmp_path / "repo", installed=False)
    outside = tmp_path / "outside"
    copy = outside / PROGRAM
    copy.parent.mkdir(parents=True)
    source = TOOL_SOURCE
    if prints == "stack":
        source = TOOL_SOURCE.replace("console.error(name + ': ' + error.message);", "console.error(error.stack);")
        assert source != TOOL_SOURCE
    copy.write_text(source)
    command = runner.format(copy=shlex.quote(str(copy)), outside=shlex.quote(str(outside)), program=PROGRAM)

    _, state = verified(tmp_path, repo, {"suffix": probe("suffix", SUFFIX_BODY, runner=command)}, handed=None)

    row = rows(state)["suffix"]
    # The draft's own defect, reached with a copy of the program that is where the run used it.
    assert (row["status"], row["exit_code"]) == ("failed", 1)
    assert ASSERTION in row["stderr_tail"]
    assert "dependency_prerequisite" not in row


def test_record_naming_only_a_missing_copy_elsewhere_stays_undecided(tmp_path):
    repo = build_project(tmp_path / "repo", installed=False)
    elsewhere = tmp_path / "never-installed"
    check = probe("suffix", SUFFIX_BODY, runner=f"tools={shlex.quote(str(elsewhere))}; node \"$tools/{PROGRAM}\"")

    _, state = verified(tmp_path, repo, {"suffix": check}, author=repair, handed=None)

    row = rows(state)["suffix"]
    assert (row["status"], row["exit_code"]) == ("failed", 1)
    assert str(elsewhere / PROGRAM) in row["stderr_tail"]
    assert row["dependency_prerequisite"]["launch"] == "unconfirmed"
    assert row["dependency_prerequisite"]["value"] == PROGRAM


def test_check_that_puts_the_program_in_place_under_a_directory_the_shell_supplies_is_judged_by_what_it_ran(tmp_path):
    repo = build_project(tmp_path / "repo", installed=False)
    tool = tmp_path / "local-cache/tinytest.js"
    tool.parent.mkdir()
    tool.write_text(TOOL_SOURCE)
    setup = f'mkdir -p "$PWD/node_modules/{TOOL}/bin" && cp {shlex.quote(str(tool))} "$PWD/{PROGRAM}" && '
    check = setup + probe("suffix", SUFFIX_BODY, runner=CHECKOUT_SPELLINGS["pwd-variable"].format(program=PROGRAM))

    _, state = verified(tmp_path, repo, {"suffix": check})

    row = rows(state)["suffix"]
    # The draft's own defect, reached with the program the check put in place.
    assert (row["status"], row["exit_code"]) == ("failed", 1)
    assert ASSERTION in row["stderr_tail"]
    assert "dependency_prerequisite" not in row


@pytest.mark.parametrize("vendored", [False, True], ids=["undeclared-package", "tracked-dependency-directory"])
def test_file_the_candidate_could_owe_stays_its_failure_through_a_directory_the_shell_supplies(tmp_path, vendored):
    repo = build_project(tmp_path / "repo", installed=False)
    program = PROGRAM
    if vendored:
        (repo / ".gitignore").write_text("")
        install_tool(repo)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "Vendor the test tool")
    else:
        program = "node_modules/other-runner/bin/run.js"

    def author(workdir: Path) -> None:
        repair(workdir)
        if vendored:
            shutil.rmtree(workdir / "node_modules" / TOOL)

    check = probe("suffix", SUFFIX_BODY, runner=CHECKOUT_SPELLINGS["pwd-variable"].format(program=program))
    _, state = verified(tmp_path, repo, {"suffix": check}, author=author, handed=None)

    row = rows(state)["suffix"]
    assert (row["status"], row["exit_code"]) == ("failed", 1)
    assert "dependency_prerequisite" not in row


def test_package_the_original_workspace_installed_counts_after_the_candidate_dropped_its_declaration(tmp_path):
    repo = build_project(tmp_path / "repo")
    handed = Path(capture(repo, tmp_path)["input_dir"])

    def author(workdir: Path) -> None:
        repair(workdir)
        manifest = json.loads((workdir / "package.json").read_text())
        manifest.pop("devDependencies")
        (workdir / "package.json").write_text(json_text(manifest))
        locked = json.loads((workdir / "package-lock.json").read_text())
        del locked["packages"]["node_modules/" + TOOL]
        locked["packages"][""].pop("devDependencies")
        (workdir / "package-lock.json").write_text(json_text(locked))

    check = probe("suffix", SUFFIX_BODY, runner=f"node {PROGRAM}")
    _, state = verified(tmp_path, repo, {"suffix": check}, author=author, handed=handed)

    row = rows(state)["suffix"]
    assert (row["status"], row["exit_code"]) == ("failed", 1)
    # Only the captured install of the original workspace still declares the package.
    assert row["dependency_handoff"]["status"] == "skipped"
    assert row["dependency_prerequisite"] == {
        "kind": "project_tool", "value": PROGRAM, "tools": [PROGRAM], "handoff": "skipped",
    }

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Behavioral checks for the decentralized evidence gate."""

import argparse
from datetime import datetime, timezone
import importlib.util
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


test_logger = logging.getLogger(__name__)
_ROOT = Path(__file__).resolve().parents[3]
_DOCKERFILE = _ROOT / ".agents/skills/local-ut/assets/Dockerfile"
_SPEC = importlib.util.spec_from_file_location("local_ut_proof", _ROOT / "scripts/local_ut/proof.py")
proof = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(proof)


@pytest.mark.parametrize("available,accepted", [(4 * 1024**3, False), (8 * 1024**3 - 256 * 1024**2, True)])
def test_runner_checks_usable_memory_before_testing(available: int, accepted: bool) -> None:
    """Reject the observed OOM budget and accept a provisioned native VM."""
    if shutil.which("bash") is None:
        pytest.skip("The Docker runner requires Bash or WSL2")
    result = subprocess.run(
        [
            "bash", "-c",
            'source "$1"; available=$2; docker() { echo "$available"; }; ut_runner_check_resources',
            "_", str(_ROOT / "scripts/local_ut/runner.sh"), str(available),
        ],
        capture_output=True, text=True, check=False,
    )
    assert (result.returncode == 0) is accepted
    if not accepted:
        assert "Configure Docker Desktop with 8 GiB" in result.stderr
    test_logger.info("Checked usable Docker memory: %s bytes, accepted=%s", available, accepted)


@pytest.fixture
def evidence_case(tmp_path: Path) -> tuple:
    """Create actual Git inputs and a minimally complete successful evidence bundle."""
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "--quiet", str(repo)], check=True)
    proof.git(repo, "config", "user.name", "Developer")
    proof.git(repo, "config", "user.email", "developer@example.com")
    (repo / "uv.lock").write_text("version = 1\n")
    proof.git(repo, "add", ".")
    proof.git(repo, "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "base")
    base = proof.git(repo, "rev-parse", "HEAD")
    (repo / "feature.txt").write_text("feature\n")
    proof.git(repo, "add", ".")
    proof.git(repo, "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "source")
    source = proof.git(repo, "rev-parse", "HEAD")
    policy = tmp_path / "policy.json"
    proof.dump(policy, {
        "schema": 3, "scope": "tests/unit_tests",
        "max_age_days": 90, "platforms": ["linux/amd64"],
        "framework": {
            "Dockerfile": "approved-dockerfile",
            **{name: proof.digest(proof.FRAMEWORK / name) for name in proof.FRAMEWORK_FILES},
        },
    })
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "junit.xml").write_text('<testsuites><testsuite tests="1" failures="0" errors="0" skipped="0"><testcase name="test_one"/></testsuite></testsuites>')
    proof.dump(evidence / "collection.json", {"workers": {"gw0": ["test_one"], "gw1": ["test_one"]}, "skipped_modules": []})
    for name in ("dependencies.txt", "execution.log.gz", "report.html.gz"):
        (evidence / name).write_bytes(b"artifact")
    args = argparse.Namespace(repo=repo, source=source, base=base, target="develop", fork="https://example.com/developer/swarm.git", policy=policy, evidence=evidence)
    now = datetime.now(timezone.utc).isoformat()
    manifest = {
        "schema": 1, "inputs": proof.inputs(repo, source, base, "develop", args.fork),
        "policy_sha256": proof.digest(policy), "dockerfile": "approved-dockerfile", "platform": "linux/amd64",
        "scope": "tests/unit_tests", "run_id": "run-one", "started": now, "finished": now,
        "exit_code": 0, "statistics": proof.statistics(evidence),
        "artifacts": {name: proof.digest(evidence / name) for name in proof.ARTIFACTS},
    }
    proof.dump(evidence / "manifest.json", manifest)
    return args, evidence, manifest


def _diverged_repository(root: Path, source_line: str) -> tuple[Path, str, str]:
    """Create branches with independent edits, including a rename on the source side."""
    repo = root / "diverged"
    subprocess.run(["git", "init", "--quiet", str(repo)], check=True)
    proof.git(repo, "config", "user.name", "Developer")
    proof.git(repo, "config", "user.email", "developer@example.com")

    def commit(message: str) -> str:
        proof.git(repo, "add", "--all")
        proof.git(repo, "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", message)
        return proof.git(repo, "rev-parse", "HEAD")

    lines = [f"line {number}\n" for number in range(20)]
    (repo / "module.txt").write_text("".join(lines))
    (repo / "uv.lock").write_text("version = 1\n")
    root_commit = commit("root")
    (repo / "module.txt").write_text("".join(["base edit\n", *lines[1:]]))
    base = commit("base")
    proof.git(repo, "checkout", "--quiet", "--detach", root_commit)
    edited = [source_line, *lines[1:]] if source_line else [*lines[:-1], "source edit\n"]
    (repo / "module.txt").unlink()
    (repo / "renamed.txt").write_text("".join(edited))
    return repo, base, commit("source")


def test_old_git_computes_the_same_merge_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Evidence from new Git must verify on a CI host whose Git lacks merge-tree --write-tree."""
    repo, base, source = _diverged_repository(tmp_path, "")
    head = proof.git(repo, "rev-parse", "HEAD")
    expected = proof.merge_tree(repo, base, source) if proof.supports_merge_tree() else None
    monkeypatch.setattr(proof, "supports_merge_tree", lambda: False)
    tree = proof.merge_tree(repo, base, source)
    if expected is not None:
        assert tree == expected
    merged = proof.git(repo, "show", f"{tree}:renamed.txt").splitlines()
    assert (merged[0], merged[-1]) == ("base edit", "source edit")
    assert proof.git(repo, "rev-parse", "HEAD") == head
    assert proof.git(repo, "status", "--porcelain") == ""
    assert len(proof.git(repo, "worktree", "list").splitlines()) == 1
    test_logger.info("Computed merge tree %s without merge-tree --write-tree", tree)


@pytest.mark.parametrize("force_old_git", [False, True])
def test_conflicting_merge_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    force_old_git: bool,
) -> None:
    """Never bind evidence to a conflicted tree, and clean up the temporary worktree."""
    repo, base, source = _diverged_repository(tmp_path, "conflicting edit\n")
    if force_old_git:
        monkeypatch.setattr(proof, "supports_merge_tree", lambda: False)
    with pytest.raises(subprocess.CalledProcessError):
        proof.merge_tree(repo, base, source)
    assert len(proof.git(repo, "worktree", "list").splitlines()) == 1
    test_logger.info("Rejected a conflicting merge with force_old_git=%s", force_old_git)


@pytest.mark.parametrize("version,supported", [
    ("git version 2.27.0", False), ("git version 2.37.9", False),
    ("git version 2.38.0", True), ("git version 2.50.1 (Apple Git-155)", True), ("git version 3.0.0", True),
])
def test_merge_tree_support_follows_the_git_version(
    monkeypatch: pytest.MonkeyPatch,
    version: str,
    supported: bool,
) -> None:
    """Select the direct merge only on Git 2.38 or newer."""
    monkeypatch.setattr(proof, "command", lambda args: version)
    assert proof.supports_merge_tree() is supported
    test_logger.info("Selected merge support %s for %s", supported, version)


def test_matching_evidence_is_accepted(evidence_case: tuple) -> None:
    """A matching full-scope report passes with the source commit's identity."""
    args, evidence, _ = evidence_case
    result = proof.verify_directory(args, evidence)
    assert result["statistics"]["passed"] == 1
    assert result["inputs"]["identity"]["committer_email"] == "developer@example.com"
    test_logger.info("Verified evidence against real Git merge inputs")


def test_evidence_from_another_dockerfile_is_rejected(evidence_case: tuple) -> None:
    """Locally built images are trusted through the Dockerfile they came from."""
    args, evidence, manifest = evidence_case
    manifest["dockerfile"] = "edited-dockerfile"
    proof.dump(evidence / "manifest.json", manifest)
    with pytest.raises(ValueError, match="unapproved policy or runner Dockerfile"):
        proof.verify_directory(args, evidence)


def test_unapproved_platform_is_rejected(evidence_case: tuple) -> None:
    """The shared Dockerfile does not authorize a platform the policy leaves out."""
    args, evidence, manifest = evidence_case
    manifest["platform"] = "linux/arm64"
    proof.dump(evidence / "manifest.json", manifest)
    with pytest.raises(ValueError, match="Wrong platform"):
        proof.verify_directory(args, evidence)


def test_committed_policy_matches_the_committed_files() -> None:
    """A framework or Dockerfile edit without a policy update would block every developer."""
    policy = proof.policy_data(proof.FRAMEWORK / "policy.json")
    assert policy["framework"]["Dockerfile"] == proof.digest(_DOCKERFILE)


@pytest.mark.parametrize("already_built", [True, False])
def test_runner_image_is_built_once_per_dockerfile(tmp_path: Path, already_built: bool) -> None:
    """An unchanged Dockerfile reuses its image; an edited one gets a new tag."""
    if shutil.which("bash") is None:
        pytest.skip("The Docker runner requires Bash or WSL2")
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text("FROM one\n")

    def image() -> tuple[str, str]:
        result = subprocess.run(
            [
                "bash", "-c",
                'source "$1"; docker() { case "$1" in image) return "$BUILT" ;; build) echo "build $*" ;; esac; }; '
                'ut_runner_image "$2" linux/arm64',
                "_", str(_ROOT / "scripts/local_ut/runner.sh"), str(dockerfile),
            ],
            capture_output=True, text=True, check=True,
            env={
                **os.environ, "BUILT": "0" if already_built else "1",
                "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
            },
        )
        return result.stdout.strip(), result.stderr

    tag, log = image()
    digest = proof.digest(dockerfile)
    assert tag == f"swarm-ut-runner:{digest[:16]}"
    assert (f"UT_DOCKERFILE_SHA256={digest}" in log) is not already_built
    dockerfile.write_text("FROM two\n")
    assert image()[0] != tag


@pytest.mark.parametrize("field", ["source", "fork"])
def test_different_pr_inputs_are_rejected(evidence_case: tuple, field: str) -> None:
    """A proof cannot be reused for another source or fork."""
    args, evidence, _ = evidence_case
    if field == "source":
        args.source = args.base
    else:
        args.fork = "https://example.com/other/swarm.git"
    with pytest.raises(ValueError, match="PR inputs"):
        proof.verify_directory(args, evidence)


def _advance_target(args: argparse.Namespace, hours_ago: list[float], files: dict[str, str] | None = None) -> None:
    """Land one commit per entry on the target branch and make the last one the current tip."""
    policy = json.loads(args.policy.read_text())
    policy["max_base_lag_hours"] = 24
    proof.dump(args.policy, policy)
    manifest_path = args.evidence / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["policy_sha256"] = proof.digest(args.policy)
    proof.dump(manifest_path, manifest)
    proof.git(args.repo, "checkout", "--quiet", "--detach", args.base)
    for number, hours in enumerate(hours_ago):
        for name, content in (files or {f"landed-{number}.txt": "landed\n"}).items():
            (args.repo / name).write_text(content)
        proof.git(args.repo, "add", ".")
        landed = int(datetime.now(timezone.utc).timestamp() - hours * 3600)
        subprocess.run(
            ["git", "-C", str(args.repo), "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "landed"],
            check=True, env={**os.environ, "GIT_COMMITTER_DATE": f"{landed} +0000"},
        )
    args.base = proof.git(args.repo, "rev-parse", "HEAD")


@pytest.mark.parametrize("hours_ago,accepted", [
    ([1], True), ([23.9, 5, 0], True), ([24.1], False), ([30, 1], False),
])
def test_baseline_lag_counts_from_the_change_that_superseded_it(
    evidence_case: tuple, hours_ago: list[float], accepted: bool,
) -> None:
    """The first later change starts the clock, no matter how recent the current tip is."""
    args, evidence, _ = evidence_case
    _advance_target(args, hours_ago)
    if accepted:
        assert proof.verify_directory(args, evidence)["inputs"]["base"] != args.base
    else:
        with pytest.raises(ValueError, match="superseded"):
            proof.verify_directory(args, evidence)
    test_logger.info("Baseline superseded %s hours ago, accepted=%s", hours_ago[0], accepted)


def test_policy_without_a_lag_limit_requires_the_current_target(evidence_case: tuple) -> None:
    """Relaxing the baseline is an explicit policy decision, not a default."""
    args, evidence, manifest = evidence_case
    original = args.policy.read_text()
    _advance_target(args, [0])
    args.policy.write_text(original)
    proof.dump(evidence / "manifest.json", manifest)
    with pytest.raises(ValueError, match="superseded"):
        proof.verify_directory(args, evidence)


def test_lagging_baseline_must_still_merge_cleanly(evidence_case: tuple) -> None:
    """A conflict with the current target needs a new source commit and new evidence."""
    args, evidence, _ = evidence_case
    _advance_target(args, [1], {"feature.txt": "conflicting\n"})
    with pytest.raises(ValueError, match="merges cleanly"):
        proof.verify_directory(args, evidence)


@pytest.mark.parametrize("kind,message", [
    ("side", "never the target branch tip"), ("source", "never the target branch tip"),
    ("unknown", "not in the target history"), ("option", "not a commit SHA"),
])
def test_baseline_outside_the_target_line_is_rejected(evidence_case: tuple, kind: str, message: str) -> None:
    """Merged side commits, foreign commits, and malformed values never were a target tip."""
    args, evidence, _ = evidence_case
    _advance_target(args, [1])
    baseline = {"source": args.source, "unknown": "0" * 40, "option": "--all"}.get(kind)
    if kind == "side":
        tip = args.base
        _advance_target(args, [1], {"side.txt": "side\n"})
        baseline = args.base
        proof.git(args.repo, "checkout", "--quiet", "--detach", tip)
        proof.git(args.repo, "-c", "commit.gpgsign=false", "merge", "--quiet", "--no-ff", "--no-edit", baseline)
        args.base = proof.git(args.repo, "rev-parse", "HEAD")
    manifest = json.loads((evidence / "manifest.json").read_text())
    manifest["inputs"]["base"] = baseline
    proof.dump(evidence / "manifest.json", manifest)
    with pytest.raises(ValueError, match=message):
        proof.verify_directory(args, evidence)


@pytest.mark.parametrize("hours,accepted", [(1, True), (25, False)])
def test_gate_finds_published_evidence_after_the_target_moves(
    evidence_case: tuple, tmp_path: Path, hours: int, accepted: bool,
) -> None:
    """Publishing and fetching both apply the lag rule and keep the tested baseline's path."""
    args, evidence, manifest = evidence_case
    fork = tmp_path / "fork.git"
    subprocess.run(["git", "init", "--quiet", "--bare", str(fork)], check=True)
    args.fork = manifest["inputs"]["fork"] = str(fork)
    proof.dump(evidence / "manifest.json", manifest)
    tested = args.base
    _advance_target(args, [hours])
    if not accepted:
        with pytest.raises(ValueError, match="superseded"):
            proof.publish(args)
        args.base, current = tested, args.base
        proof.publish(args)
        args.base = current
    else:
        proof.publish(args)
    paths = proof.git(fork, "ls-tree", "-r", "--name-only", "ut-evidence")
    assert f"proofs/{args.source}/{tested}/run-one/manifest.json" in paths
    args.evidence = None
    if accepted:
        proof.verify(args)
    else:
        with pytest.raises(ValueError, match="superseded"):
            proof.verify(args)


def test_artifact_damage_is_rejected(evidence_case: tuple) -> None:
    """Changing a report after issuance invalidates its checksum."""
    args, evidence, _ = evidence_case
    (evidence / "dependencies.txt").write_text("different")
    with pytest.raises(ValueError, match="checksum"):
        proof.verify_directory(args, evidence)


def test_failed_nested_suite_is_rejected(evidence_case: tuple) -> None:
    """Check every suite rather than trusting only the first successful suite."""
    args, evidence, manifest = evidence_case
    (evidence / "junit.xml").write_text('<testsuites><testsuite tests="0"/><testsuite tests="1" errors="1"><testcase name="broken"><error/></testcase></testsuite></testsuites>')
    manifest["artifacts"]["junit.xml"] = proof.digest(evidence / "junit.xml")
    proof.dump(evidence / "manifest.json", manifest)
    with pytest.raises(ValueError, match="JUnit"):
        proof.verify_directory(args, evidence)


def test_worker_collection_mismatch_is_rejected(evidence_case: tuple) -> None:
    """Both workers must see exactly the same complete test collection."""
    args, evidence, manifest = evidence_case
    proof.dump(evidence / "collection.json", {"workers": {"gw0": ["test_one"], "gw1": ["test_other"]}, "skipped_modules": []})
    manifest["artifacts"]["collection.json"] = proof.digest(evidence / "collection.json")
    proof.dump(evidence / "manifest.json", manifest)
    with pytest.raises(ValueError, match="worker collections"):
        proof.verify_directory(args, evidence)


@pytest.mark.parametrize("passed", [-1, 1])
def test_unrecorded_or_invalid_subtest_counts_are_rejected(evidence_case: tuple, passed: int) -> None:
    """Subtest totals must be nonnegative and exactly explain the JUnit count."""
    _, evidence, _ = evidence_case
    record = json.loads((evidence / "collection.json").read_text())
    record["subtests"] = {"passed": passed, "failed": 0, "skipped": 0}
    proof.dump(evidence / "collection.json", record)
    with pytest.raises(ValueError, match="subtest"):
        proof.statistics(evidence)
    test_logger.info("Rejected unexplained or invalid subtest totals: %s", passed)


def test_unapproved_framework_is_rejected(evidence_case: tuple) -> None:
    """Changing the trusted policy's framework identity is not silently accepted."""
    args, evidence, _ = evidence_case
    policy = json.loads(args.policy.read_text())
    policy["framework"]["run_tests.sh"] = "different"
    proof.dump(args.policy, policy)
    with pytest.raises(ValueError, match="Framework"):
        proof.verify_directory(args, evidence)


def test_publication_preserves_existing_evidence(evidence_case: tuple, tmp_path: Path) -> None:
    """Repeated publication appends records without rewriting branch history."""
    args, evidence, manifest = evidence_case
    fork = tmp_path / "fork.git"
    subprocess.run(["git", "init", "--quiet", "--bare", str(fork)], check=True)
    args.fork = str(fork)
    manifest["inputs"]["fork"] = str(fork)
    proof.dump(evidence / "manifest.json", manifest)
    proof.publish(args)
    previous = proof.git(args.repo, "ls-remote", str(fork), "refs/heads/ut-evidence").split()[0]
    manifest["run_id"] = "run-two"
    proof.dump(evidence / "manifest.json", manifest)
    proof.publish(args)
    checkout = tmp_path / "evidence-checkout"
    subprocess.run(["git", "clone", "--quiet", "--branch", "ut-evidence", str(fork), str(checkout)], check=True)
    assert proof.git(checkout, "rev-parse", "HEAD^1") == previous
    assert len(list((checkout / "proofs").glob("*/*/*/manifest.json"))) == 2


def test_collection_skip_is_recorded_and_verified(tmp_path: Path) -> None:
    """Real xdist collection skips must not invalidate an otherwise successful run."""
    import os
    import sys

    pytest.importorskip("xdist")
    (tmp_path / "test_pass.py").write_text("def test_one():\n    assert True\n")
    (tmp_path / "test_skip.py").write_text('import pytest\npytest.skip("platform unsupported", allow_module_level=True)\n')
    env = os.environ.copy()
    env.update(UT_OUTPUT=str(tmp_path), PYTHONPATH=str(proof.FRAMEWORK))
    env.pop("PYTEST_ADDOPTS", None)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "collection_record", "-n2", "--junitxml=junit.xml", "-q"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    stats = proof.statistics(tmp_path)
    assert stats["tests"] == 2
    assert stats["passed"] == 1
    assert stats["collection_skipped"] == 1
    test_logger.info("Verified a real collection-stage skip with two workers")


@pytest.mark.parametrize("failing", [False, True])
def test_real_subtests_are_recorded_and_verified(tmp_path: Path, failing: bool) -> None:
    """Reconcile real subtest totals and reject a failed child assertion."""
    import os
    import sys

    pytest.importorskip("xdist")
    pytest.importorskip("_pytest.subtests")
    expectation = "3 * value" if failing else "2 * value"
    (tmp_path / "test_children.py").write_text(
        'import unittest\n'
        'class TestChildren(unittest.TestCase):\n'
        '    def test_children(self):\n'
        '        for value in range(2):\n'
        '            with self.subTest(value=value):\n'
        f'                self.assertEqual(value + value, {expectation})\n'
        '        with self.subTest(value="optional"):\n'
        '            self.skipTest("optional subtest")\n'
        'def test_normal():\n'
        '    assert True\n'
    )
    env = os.environ.copy()
    env.update(UT_OUTPUT=str(tmp_path), PYTHONPATH=str(proof.FRAMEWORK))
    env.pop("PYTEST_ADDOPTS", None)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "collection_record", "-n2", "--junitxml=junit.xml", "-q"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,
    )
    if failing:
        assert result.returncode != 0
        with pytest.raises(ValueError, match="JUnit"):
            proof.statistics(tmp_path)
        test_logger.info("Rejected a real failed subtest reported through xdist")
        return
    assert result.returncode == 0, result.stdout + result.stderr
    stats = proof.statistics(tmp_path)
    assert stats["tests"] == 2
    assert stats["passed"] == 2
    assert stats["reported_tests"] == 5
    assert stats["subtests"] == {"passed": 2, "failed": 0, "skipped": 1}
    test_logger.info("Verified real subtest outcomes against the JUnit summary")

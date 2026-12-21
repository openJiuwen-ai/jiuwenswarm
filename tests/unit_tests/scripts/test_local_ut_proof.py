# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Behavioral checks for the decentralized evidence gate."""

import argparse
from datetime import datetime, timezone
import importlib.util
import json
import logging
from pathlib import Path
import subprocess

import pytest


test_logger = logging.getLogger(__name__)
_ROOT = Path(__file__).resolve().parents[3]
_SPEC = importlib.util.spec_from_file_location("local_ut_proof", _ROOT / "scripts/local_ut/proof.py")
proof = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(proof)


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
        "schema": 1, "scope": "tests/unit_tests", "platform": "linux/amd64",
        "max_age_days": 90, "image": "sha256:approved",
        "framework": {name: proof.digest(proof.FRAMEWORK / name) for name in ("proof.py", "run_tests.sh", "collection_record.py", "Dockerfile")},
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
        "policy_sha256": proof.digest(policy), "image": "sha256:approved", "platform": "linux/amd64",
        "scope": "tests/unit_tests", "run_id": "run-one", "started": now, "finished": now,
        "exit_code": 0, "statistics": proof.statistics(evidence),
        "artifacts": {name: proof.digest(evidence / name) for name in proof.ARTIFACTS},
    }
    proof.dump(evidence / "manifest.json", manifest)
    return args, evidence, manifest


def test_matching_evidence_is_accepted(evidence_case: tuple) -> None:
    """A matching full-scope report passes with the source commit's identity."""
    args, evidence, _ = evidence_case
    result = proof.verify_directory(args, evidence)
    assert result["statistics"]["passed"] == 1
    assert result["inputs"]["identity"]["committer_email"] == "developer@example.com"
    test_logger.info("Verified evidence against real Git merge inputs")


@pytest.mark.parametrize("field", ["source", "base", "fork"])
def test_different_pr_inputs_are_rejected(evidence_case: tuple, field: str) -> None:
    """A proof cannot be reused for another source, baseline, or fork."""
    args, evidence, _ = evidence_case
    if field == "source":
        args.source = args.base
    elif field == "base":
        args.base = args.source
    else:
        args.fork = "https://example.com/other/swarm.git"
    with pytest.raises(ValueError, match="PR inputs"):
        proof.verify_directory(args, evidence)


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

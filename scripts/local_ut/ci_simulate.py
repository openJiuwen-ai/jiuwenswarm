# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Simulate a PR gate and merge against disposable bare repositories."""

import argparse
import copy
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from proof import (
    FRAMEWORK, configure_logging, digest, dump, executable, git, inputs, verify, verify_directory,
)

LOGGER = logging.getLogger(__name__)
FAILED_REPORT = (
    '<testsuites><testsuite tests="1" failures="1">'
    '<testcase name="failed"><failure/></testcase></testsuite></testsuites>'
)


def main() -> None:
    """Verify evidence, exercise rejection paths, and merge only a verified candidate."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exchange", type=Path, required=True)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--expect-rejection", action="store_true")
    args = parser.parse_args()
    started = time.monotonic()
    exchange = args.exchange
    fork = str(exchange / "fork.git")
    upstream = exchange / "upstream.git"
    repo = exchange / "ci-checkout"
    subprocess.run([executable("git"), "clone", "--quiet", str(upstream), str(repo)], check=True)
    git(repo, "fetch", "--quiet", fork, "refs/heads/feature/local-ut:refs/remotes/fork/pr")
    source = git(repo, "rev-parse", "refs/remotes/fork/pr")
    base = git(repo, "rev-parse", "refs/remotes/origin/develop")
    request = argparse.Namespace(
        repo=repo, source=source, base=base, target="develop", fork=fork, policy=args.policy, evidence=None,
    )
    subprocess.run([executable("uv"), "venv", "--python", sys.executable, str(repo / ".venv")], check=True)
    event = os.environ.copy()
    event.update(
        PR_SOURCE_URL=fork, PR_SOURCE_BRANCH="feature/local-ut", PR_SOURCE_SHA=source,
        PR_TARGET_BRANCH="develop", UT_APPROVED_FRAMEWORK=str(FRAMEWORK),
        UT_APPROVED_POLICY=str(args.policy),
    )
    gate_started = time.monotonic()
    gate = subprocess.run(
        [executable("bash"), str(FRAMEWORK / "ci.sh")], cwd=repo, env=event,
        capture_output=True, text=True, check=False,
    )
    LOGGER.info("%s", gate.stdout.rstrip())
    if gate.stderr:
        LOGGER.warning("%s", gate.stderr.rstrip())
    gate_seconds = time.monotonic() - gate_started
    if args.expect_rejection:
        if gate.returncode == 0:
            raise ValueError("CI accepted evidence after the local UT stage failed")
        if git(repo, "ls-remote", str(upstream), "refs/heads/develop").split()[0] != base:
            raise ValueError("Rejected PR unexpectedly changed upstream")
        dump(exchange / "e2e-result.json", {
            "verified": False, "rejected": True, "merged": None,
            "source": source, "base": base, "gate_exit_code": gate.returncode,
            "gate_seconds": round(gate_seconds, 3),
            "ci_seconds": round(time.monotonic() - started, 3),
            "ci_installed_project_dependencies": False, "ci_ran_ut": False,
        })
        LOGGER.info("%s", (exchange / "e2e-result.json").read_text(encoding="utf-8"))
        return
    gate.check_returncode()
    evidence_checkout = exchange / "ci-evidence"
    subprocess.run([
        executable("git"), "clone", "--quiet", "--single-branch", "--branch", "ut-evidence",
        fork, str(evidence_checkout),
    ], check=True)
    original = next((evidence_checkout / "proofs" / source / base).glob("*/manifest.json")).parent
    rejected = []
    missing = copy.copy(request)
    missing.source = base
    try:
        verify(missing)
    except ValueError:
        rejected.append("missing_evidence")
    else:
        raise ValueError("Gate incorrectly accepted a PR without evidence")
    scenarios = (
        "source", "base", "identity", "runner", "scope", "expired",
        "checksum", "failed_report", "missing_report", "empty_collection",
    )
    for scenario in scenarios:
        with tempfile.TemporaryDirectory() as temporary:
            proof = Path(temporary) / "proof"
            shutil.copytree(original, proof)
            manifest = json.loads((proof / "manifest.json").read_text())
            altered = copy.copy(request)
            if scenario == "source":
                altered.source = base
            elif scenario == "base":
                manifest["inputs"]["base"] = source
            elif scenario == "identity":
                manifest["inputs"]["identity"]["committer_email"] = "different@example.com"
            elif scenario == "runner":
                manifest["dockerfile"] = "unapproved"
            elif scenario == "scope":
                manifest["scope"] = "tests/unit_tests/subset"
            elif scenario == "expired":
                manifest["finished"] = (datetime.now(timezone.utc) - timedelta(days=91)).isoformat()
                manifest["started"] = manifest["finished"]
            elif scenario == "checksum":
                (proof / "dependencies.txt").write_text("modified\n")
            elif scenario == "failed_report":
                (proof / "junit.xml").write_text(FAILED_REPORT)
                manifest["artifacts"]["junit.xml"] = digest(proof / "junit.xml")
            elif scenario == "missing_report":
                (proof / "junit.xml").unlink()
            elif scenario == "empty_collection":
                dump(proof / "collection.json", {"workers": {"gw0": [], "gw1": []}, "skipped_modules": []})
                manifest["artifacts"]["collection.json"] = digest(proof / "collection.json")
            dump(proof / "manifest.json", manifest)
            try:
                verify_directory(altered, proof)
            except (ValueError, KeyError, OSError):
                rejected.append(scenario)
            else:
                raise ValueError(f"Gate incorrectly accepted {scenario}")
    # Verify the remote tips again before advancing the simulated protected branch.
    if git(repo, "ls-remote", str(upstream), "refs/heads/develop").split()[0] != base:
        raise ValueError("Target changed before merge")
    if git(repo, "ls-remote", fork, "refs/heads/feature/local-ut").split()[0] != source:
        raise ValueError("Source changed before merge")
    expected = inputs(repo, source, base, "develop", fork)["merge_tree"]
    git(repo, "checkout", "--quiet", "-B", "develop", base)
    git(
        repo, "-c", "user.name=Simulated CI", "-c", "user.email=ci@localhost",
        "merge", "--no-ff", "--no-edit", "--no-gpg-sign", source,
    )
    if git(repo, "rev-parse", "HEAD^{tree}") != expected:
        raise ValueError("Merge differs from verified tree")
    git(repo, "push", "origin", "HEAD:refs/heads/develop")
    merged = git(repo, "rev-parse", "HEAD")
    if git(repo, "ls-remote", str(upstream), "refs/heads/develop").split()[0] != merged:
        raise ValueError("Simulated upstream did not advance")
    dump(exchange / "e2e-result.json", {
        "verified": True, "merged": merged, "source": source, "base": base,
        "tree": expected, "rejection_cases": rejected,
        "ci_seconds": round(time.monotonic() - started, 3),
        "gate_seconds": round(gate_seconds, 3),
        "ci_installed_project_dependencies": False, "ci_ran_ut": False,
    })
    LOGGER.info("%s", (exchange / "e2e-result.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    configure_logging()
    main()

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Generate and verify decentralized UT evidence using only the Python standard library."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
import logging
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET

FRAMEWORK = Path(__file__).resolve().parent
EVIDENCE_BRANCH = "ut-evidence"
ARTIFACTS = ("junit.xml", "collection.json", "dependencies.txt", "execution.log.gz", "report.html.gz")
LOGGER = logging.getLogger(__name__)


def configure_logging() -> None:
    """Send plain results to stdout, which shell callers capture, and problems to stderr."""
    results = logging.StreamHandler(sys.stdout)
    results.addFilter(lambda record: record.levelno < logging.WARNING)
    problems = logging.StreamHandler(sys.stderr)
    problems.setLevel(logging.WARNING)
    logging.basicConfig(level=logging.INFO, format="%(message)s", handlers=[results, problems])


def executable(name: str) -> str:
    """Resolve a required tool to its absolute path."""
    path = shutil.which(name)
    if path is None:
        raise ValueError(f"Required executable not found: {name}")
    return path


def command(args: list[str], *, cwd: Path | None = None) -> str:
    """Run a checked command without shell interpolation."""
    resolved = [executable(args[0]), *args[1:]]
    return subprocess.check_output(resolved, cwd=cwd, text=True, stderr=subprocess.PIPE).strip()


def git(repo: Path, *args: str) -> str:
    """Run Git without repository hooks or external configuration."""
    return command(["git", "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args])


def digest(path: Path) -> str:
    """Hash a file with bounded memory usage."""
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def dump(path: Path, data: object) -> None:
    """Write stable JSON for human inspection and reproducible hashing."""
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def policy_data(path: Path) -> dict:
    """Read the independently configured CI policy."""
    policy = json.loads(path.read_text(encoding="utf-8"))
    if policy["schema"] != 2 or policy["scope"] != "tests/unit_tests":
        raise ValueError("Unsupported UT policy")
    profiles = policy["profiles"]
    if not profiles or set(profiles) - {"linux/amd64", "linux/arm64"}:
        raise ValueError("Unsupported runner platforms")
    for name in ("proof.py", "run_tests.sh", "collection_record.py", "Dockerfile"):
        if policy["framework"][name] != digest(FRAMEWORK / name):
            raise ValueError(f"Framework differs from approved policy: {name}")
    return policy


def runtime_platform() -> str:
    """Identify the Linux runner architecture recorded in the evidence."""
    machines = {"x86_64": "amd64", "aarch64": "arm64"}
    if sys.platform != "linux" or platform.machine() not in machines:
        raise ValueError("UT execution requires an approved Linux runner")
    return f"linux/{machines[platform.machine()]}"


def identity(repo: Path, source: str) -> dict:
    """Read responsibility identity from the tested source commit, not local config."""
    values = git(repo, "show", "-s", "--format=%an%x00%ae%x00%cn%x00%ce", source).split("\0")
    return dict(zip(("author_name", "author_email", "committer_name", "committer_email"), values))


def supports_merge_tree() -> bool:
    """Report whether Git can write a merge tree directly, which needs 2.38 or newer."""
    version = re.search(r"(\d+)\.(\d+)", command(["git", "--version"]))
    return version is not None and tuple(map(int, version.groups())) >= (2, 38)


def merge_tree(repo: Path, base: str, source: str) -> str:
    """Return the merged tree, rejecting conflicts and leaving the current checkout untouched."""
    if supports_merge_tree():
        return git(repo, "merge-tree", "--write-tree", base, source).splitlines()[0]
    # Older Git merges only in a working tree, so use a disposable one sharing this object store.
    with tempfile.TemporaryDirectory(prefix="ut-merge-") as temporary:
        checkout = Path(temporary) / "checkout"
        git(repo, "worktree", "add", "--quiet", "--detach", str(checkout), base)
        try:
            git(
                checkout, "-c", "user.name=UT Framework", "-c", "user.email=ut@localhost",
                "merge", "--quiet", "--no-ff", "--no-commit", source,
            )
            return git(checkout, "write-tree")
        finally:
            git(repo, "worktree", "remove", "--force", str(checkout))


def inputs(repo: Path, source: str, base: str, target: str, fork: str) -> dict:
    """Bind evidence to the exact source, target, merge tree, and dependency lock."""
    if target not in ("develop", "dev-stable"):
        raise ValueError("Unsupported target branch")
    source = git(repo, "rev-parse", "--verify", f"{source}^{{commit}}")
    base = git(repo, "rev-parse", "--verify", f"{base}^{{commit}}")
    tree = merge_tree(repo, base, source)
    return {
        "source": source, "base": base, "target": target, "fork": fork,
        "merge_tree": tree, "identity": identity(repo, source),
        "lock_blob": git(repo, "rev-parse", f"{tree}:uv.lock"),
    }


def check_baseline(repo: Path, tested: str, current: str, source: str, max_lag: timedelta) -> None:
    """Accept the current target tip, or an earlier tip that was superseded recently enough."""
    if tested == current:
        return
    if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", tested) is None:
        raise ValueError("Evidence baseline is not a commit SHA")
    try:
        later = git(repo, "rev-list", "--first-parent", "--parents", "--timestamp", f"{tested}..{current}")
        superseding = later.splitlines()[-1].split() if later else []
        # Only a tip that the target branch itself moved on from has its next commit parented on it.
        if len(superseding) < 3 or superseding[2] != tested:
            raise ValueError(f"Evidence baseline {tested} was never the target branch tip")
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"Evidence baseline {tested} is not in the target history") from exc
    # Lag starts when the next change landed, so a quiet branch does not expire its own tip.
    lag = datetime.now(timezone.utc) - datetime.fromtimestamp(int(superseding[0]), timezone.utc)
    if lag > max_lag:
        raise ValueError(f"Evidence baseline {tested} was superseded {lag} ago; the limit is {max_lag}")
    try:
        merge_tree(repo, current, source)
    except subprocess.CalledProcessError as exc:
        raise ValueError("PR source no longer merges cleanly into the current target") from exc


def statistics(directory: Path) -> dict:
    """Check all JUnit suites and consistent nonempty worker collections."""
    root = ET.parse(directory / "junit.xml").getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    if not suites:
        raise ValueError("JUnit contains no suites")
    result = {name: sum(int(s.get(name, "0")) for s in suites) for name in ("tests", "failures", "errors", "skipped")}
    cases = list(root.iter("testcase"))
    if result["failures"] or result["errors"]:
        raise ValueError("Failed or inconsistent JUnit report")
    if any(case.find("failure") is not None or case.find("error") is not None for case in cases):
        raise ValueError("JUnit has unsuccessful test cases")
    record = json.loads((directory / "collection.json").read_text(encoding="utf-8"))
    subtests = record.get("subtests", {"passed": 0, "failed": 0, "skipped": 0})
    invalid_counts = any(type(value) is not int or value < 0 for value in subtests.values())
    if set(subtests) != {"passed", "failed", "skipped"} or invalid_counts:
        raise ValueError("Invalid subtest counters")
    if subtests["failed"] or result["tests"] != len(cases) + sum(subtests.values()):
        raise ValueError("Failed or inconsistent JUnit subtest accounting")
    if not 0 <= result["skipped"] - subtests["skipped"] <= len(cases):
        raise ValueError("JUnit skips disagree with subtest counters")
    result["reported_tests"] = result["tests"]
    result["tests"] = len(cases)
    result["skipped"] -= subtests["skipped"]
    result["subtests"] = subtests
    collections = list(record["workers"].values())
    if len(collections) != 2 or not collections[0] or any(ids != collections[0] for ids in collections):
        raise ValueError("Missing, empty, or inconsistent worker collections")
    skips = [case.find("skipped") for case in cases]
    collection_skips = [skip for skip in skips if skip is not None and skip.get("message") == "collection skipped"]
    if len(collection_skips) != len(set(record["skipped_modules"])):
        raise ValueError("Collection skips disagree with JUnit")
    if len(collections[0]) + len(collection_skips) != result["tests"] or result["tests"] <= result["skipped"]:
        raise ValueError("Collection and execution count differ, or all tests were skipped")
    result["collection_skipped"] = len(collection_skips)
    result["passed"] = result["tests"] - result["skipped"]
    return result


def run(args: argparse.Namespace) -> None:
    """Run full UT in a fresh repository and issue evidence only after success."""
    policy = policy_data(args.policy)
    runner_platform = runtime_platform()
    if args.image != policy["profiles"].get(runner_platform):
        raise ValueError("Runner image differs from approved policy")
    directory = args.output.resolve()
    directory.mkdir(parents=True, exist_ok=False)
    started = datetime.now(timezone.utc)
    with tempfile.TemporaryDirectory(prefix="swarm-ut-") as temporary:
        repo = Path(temporary) / "repo"
        command(["git", "clone", "--quiet", str(args.bundle), str(repo)])
        bound = inputs(repo, args.source, args.base, args.target, args.fork)
        git(repo, "checkout", "--detach", bound["base"])
        git(
            repo, "-c", "user.name=UT Framework", "-c", "user.email=ut@localhost",
            "merge", "--no-ff", "--no-edit", "--no-gpg-sign", bound["source"],
        )
        if git(repo, "rev-parse", "HEAD^{tree}") != bound["merge_tree"]:
            raise ValueError("Unexpected merge tree")
        env = os.environ.copy()
        for name in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONPATH", "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT"):
            env.pop(name, None)
        env.update(UT_OUTPUT=str(directory), UT_FRAMEWORK=str(FRAMEWORK), UT_TARGET=args.target)
        log = directory / "execution.log"
        with log.open("wb") as stream:
            result = subprocess.run(
                [executable("bash"), str(FRAMEWORK / "run_tests.sh")],
                cwd=repo, env=env, stdout=stream, stderr=subprocess.STDOUT, check=False,
            )
        with log.open("rb") as source, gzip.open(directory / "execution.log.gz", "wb") as destination:
            shutil.copyfileobj(source, destination)
        log.unlink()
        if result.returncode:
            raise ValueError(f"UT failed with exit code {result.returncode}; see {directory}/execution.log.gz")
        stats = statistics(directory)
        dump(directory / "manifest.json", {
            "schema": 1, "inputs": bound, "policy_sha256": digest(args.policy),
            "image": args.image, "platform": runner_platform, "scope": policy["scope"],
            "install_offline": env.get("UT_INSTALL_OFFLINE", "0") == "1",
            "run_id": str(uuid.uuid4()), "started": started.isoformat(),
            "finished": datetime.now(timezone.utc).isoformat(), "exit_code": 0,
            "statistics": stats, "artifacts": {name: digest(directory / name) for name in ARTIFACTS},
        })
        LOGGER.info("UT evidence generated: %s; %s", directory, stats)


def verify_directory(args: argparse.Namespace, directory: Path) -> dict:
    """Reject stale, damaged, failed, or differently scoped evidence."""
    policy = policy_data(args.policy)
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    tested = manifest["inputs"]["base"]
    current = git(args.repo, "rev-parse", "--verify", f"{args.base}^{{commit}}")
    check_baseline(args.repo, tested, current, args.source, timedelta(hours=policy.get("max_base_lag_hours", 0)))
    expected = inputs(args.repo, args.source, tested, args.target, args.fork)
    if manifest["schema"] != 1 or manifest["inputs"] != expected:
        raise ValueError("Evidence does not match the current PR inputs")
    approved_image = policy["profiles"].get(manifest["platform"])
    if manifest["policy_sha256"] != digest(args.policy) or manifest["image"] != approved_image:
        raise ValueError("Evidence uses an unapproved policy or runner image")
    if approved_image is None or manifest["scope"] != policy["scope"] or manifest["exit_code"] != 0:
        raise ValueError("Wrong platform, test scope, or unsuccessful execution")
    now = datetime.now(timezone.utc)
    started = datetime.fromisoformat(manifest["started"])
    finished = datetime.fromisoformat(manifest["finished"])
    if not started <= finished <= now + timedelta(minutes=5) or now - finished > timedelta(days=policy["max_age_days"]):
        raise ValueError("Evidence timestamps are invalid or expired")
    if manifest["artifacts"] != {name: digest(directory / name) for name in ARTIFACTS}:
        raise ValueError("Evidence artifact checksum mismatch")
    if manifest["statistics"] != statistics(directory):
        raise ValueError("Evidence statistics disagree with the report")
    return manifest


def verify(args: argparse.Namespace) -> None:
    """Verify a local proof or fetch evidence from the PR's fork branch."""
    if args.evidence:
        manifest = verify_directory(args, args.evidence)
    else:
        # The caller supplies the fork URL and SHAs from trusted PR metadata.
        with tempfile.TemporaryDirectory(prefix="ut-evidence-") as temporary:
            checkout = Path(temporary) / "evidence"
            command([
                "git", "clone", "--quiet", "--filter=blob:none", "--no-checkout", "--depth=1",
                "--single-branch", "--branch", EVIDENCE_BRANCH, args.fork, str(checkout),
            ])
            git(checkout, "sparse-checkout", "set", f"proofs/{args.source}")
            git(checkout, "checkout", "--quiet", EVIDENCE_BRANCH)
            candidates = sorted((checkout / "proofs" / args.source).glob("*/*/manifest.json"), reverse=True)
            if not candidates:
                raise ValueError("No evidence for this PR source")
            failures = []
            for candidate in candidates:
                try:
                    manifest = verify_directory(args, candidate.parent)
                    break
                except (ValueError, KeyError, OSError, ET.ParseError, subprocess.CalledProcessError) as exc:
                    failures.append(str(exc))
            else:
                raise ValueError(f"No valid evidence: {failures}")
    LOGGER.info("%s", json.dumps({
        "verified": True, "run_id": manifest["run_id"], "base": manifest["inputs"]["base"],
        "identity": manifest["inputs"]["identity"], "statistics": manifest["statistics"],
    }, sort_keys=True))


def publish(args: argparse.Namespace) -> None:
    """Append evidence on the fork branch without force pushes or branch switching."""
    verify_directory(args, args.evidence)
    manifest = json.loads((args.evidence / "manifest.json").read_text(encoding="utf-8"))
    bound = manifest["inputs"]
    signer = identity(args.repo, args.source)
    for attempt in range(3):
        with tempfile.TemporaryDirectory(prefix="ut-publish-") as temporary:
            repo = Path(temporary) / "evidence"
            command(["git", "init", "--quiet", str(repo)])
            git(repo, "remote", "add", "origin", args.fork)
            refs = git(repo, "ls-remote", "--heads", "origin", f"refs/heads/{EVIDENCE_BRANCH}")
            if refs:
                git(repo, "fetch", "--quiet", "--depth=1", "origin", f"refs/heads/{EVIDENCE_BRANCH}")
                git(repo, "checkout", "--quiet", "-B", EVIDENCE_BRANCH, "FETCH_HEAD")
            else:
                git(repo, "checkout", "--orphan", EVIDENCE_BRANCH)
            destination = repo / "proofs" / bound["source"] / bound["base"] / manifest["run_id"]
            if destination.exists():
                if (destination / "manifest.json").read_bytes() == (args.evidence / "manifest.json").read_bytes():
                    LOGGER.info("Evidence already published to %s", EVIDENCE_BRANCH)
                    return
                raise ValueError("Evidence run ID already exists with different contents")
            shutil.copytree(args.evidence, destination)
            git(repo, "add", "proofs")
            git(
                repo, "-c", f"user.name={signer['committer_name']}", "-c", f"user.email={signer['committer_email']}",
                "commit", "--quiet", "--no-gpg-sign", "-m", f"test(ut): record evidence for {bound['source']}",
            )
            try:
                git(repo, "push", "origin", f"HEAD:refs/heads/{EVIDENCE_BRANCH}")
                LOGGER.info("Evidence published to %s", EVIDENCE_BRANCH)
                return
            except subprocess.CalledProcessError:
                if attempt == 2:
                    raise
    raise ValueError("Evidence publication failed")


def main() -> None:
    """Expose atomic generation, publication, and CI verification commands."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    policy = commands.add_parser("policy", help="Bootstrap an explicitly reviewed runner policy")
    policy.add_argument("--runner", action="append", required=True, help="Approved platform=image pair")
    policy.add_argument("--output", type=Path, required=True)
    image = commands.add_parser("image", help="Select an approved native runner image")
    image.add_argument("--policy", type=Path, required=True)
    image.add_argument("--platform", choices=("linux/amd64", "linux/arm64"), required=True)
    for name in ("run", "verify", "publish"):
        child = commands.add_parser(name)
        child.add_argument("--policy", type=Path, required=True)
        child.add_argument("--source", required=True)
        child.add_argument("--base", required=True)
        child.add_argument("--target", choices=("develop", "dev-stable"), default="develop")
        child.add_argument("--fork", required=True)
        if name == "run":
            child.add_argument("--bundle", type=Path, required=True)
            child.add_argument("--output", type=Path, required=True)
            child.add_argument("--image", required=True)
        else:
            child.add_argument("--repo", type=Path, required=True)
            child.add_argument("--evidence", type=Path, required=name == "publish")
    args = parser.parse_args()
    if args.command == "image":
        selected = policy_data(args.policy)["profiles"].get(args.platform)
        if not selected:
            raise ValueError(f"No approved native runner for {args.platform}")
        LOGGER.info("%s", selected)
        return
    if args.command == "policy":
        profiles = {}
        for runner in args.runner:
            runner_platform, image_id = runner.split("=", 1)
            if runner_platform not in {"linux/amd64", "linux/arm64"} or not image_id.startswith("sha256:"):
                raise ValueError("Expected an approved platform=sha256:image pair")
            if runner_platform in profiles:
                raise ValueError("Duplicate runner platform")
            profiles[runner_platform] = image_id
        dump(args.output, {
            "schema": 2, "profiles": profiles,
            "scope": "tests/unit_tests", "max_age_days": 90, "max_base_lag_hours": 24,
            "framework": {
                name: digest(FRAMEWORK / name)
                for name in ("proof.py", "run_tests.sh", "collection_record.py", "Dockerfile")
            },
        })
        return
    {"run": run, "verify": verify, "publish": publish}[args.command](args)


if __name__ == "__main__":
    configure_logging()
    try:
        main()
    except (ValueError, KeyError, OSError, ET.ParseError, subprocess.CalledProcessError) as error:
        LOGGER.error("UT evidence rejected: %s", error)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            LOGGER.error("%s", error.stderr)
        sys.exit(1)

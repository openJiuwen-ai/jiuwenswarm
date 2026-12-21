# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Generate and verify decentralized UT evidence using only the Python standard library."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET

FRAMEWORK = Path(__file__).resolve().parent
EVIDENCE_BRANCH = "ut-evidence"
ARTIFACTS = ("junit.xml", "collection.json", "dependencies.txt", "execution.log.gz", "report.html.gz")


def command(args: list[str], *, cwd: Path | None = None) -> str:
    """Run a checked command without shell interpolation."""
    return subprocess.check_output(args, cwd=cwd, text=True, stderr=subprocess.PIPE).strip()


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


def inputs(repo: Path, source: str, base: str, target: str, fork: str) -> dict:
    """Bind evidence to the exact source, target, merge tree, and dependency lock."""
    if target not in ("develop", "dev-stable"):
        raise ValueError("Unsupported target branch")
    source = git(repo, "rev-parse", "--verify", f"{source}^{{commit}}")
    base = git(repo, "rev-parse", "--verify", f"{base}^{{commit}}")
    tree = git(repo, "merge-tree", "--write-tree", base, source).splitlines()[0]
    return {
        "source": source, "base": base, "target": target, "fork": fork,
        "merge_tree": tree, "identity": identity(repo, source),
        "lock_blob": git(repo, "rev-parse", f"{tree}:uv.lock"),
    }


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
    if set(subtests) != {"passed", "failed", "skipped"} or any(type(value) is not int or value < 0 for value in subtests.values()):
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
    collection_skips = [case for case in cases if case.find("skipped") is not None and case.find("skipped").get("message") == "collection skipped"]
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
        git(repo, "-c", "user.name=UT Framework", "-c", "user.email=ut@localhost", "merge", "--no-ff", "--no-edit", "--no-gpg-sign", bound["source"])
        if git(repo, "rev-parse", "HEAD^{tree}") != bound["merge_tree"]:
            raise ValueError("Unexpected merge tree")
        env = os.environ.copy()
        for name in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONPATH", "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT"):
            env.pop(name, None)
        env.update(UT_OUTPUT=str(directory), UT_FRAMEWORK=str(FRAMEWORK), UT_TARGET=args.target)
        log = directory / "execution.log"
        with log.open("wb") as stream:
            result = subprocess.run(["bash", str(FRAMEWORK / "run_tests.sh")], cwd=repo, env=env, stdout=stream, stderr=subprocess.STDOUT, check=False)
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
        print(f"UT evidence generated: {directory}; {stats}")


def verify_directory(args: argparse.Namespace, directory: Path) -> dict:
    """Reject stale, damaged, failed, or differently scoped evidence."""
    policy = policy_data(args.policy)
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    expected = inputs(args.repo, args.source, args.base, args.target, args.fork)
    if manifest["schema"] != 1 or manifest["inputs"] != expected:
        raise ValueError("Evidence does not match the current PR inputs")
    if manifest["policy_sha256"] != digest(args.policy) or manifest["image"] != policy["profiles"].get(manifest["platform"]):
        raise ValueError("Evidence uses an unapproved policy or runner image")
    if manifest["platform"] not in policy["profiles"] or manifest["scope"] != policy["scope"] or manifest["exit_code"] != 0:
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
            command(["git", "clone", "--quiet", "--filter=blob:none", "--no-checkout", "--depth=1", "--single-branch", "--branch", EVIDENCE_BRANCH, args.fork, str(checkout)])
            git(checkout, "sparse-checkout", "set", f"proofs/{args.source}/{args.base}")
            git(checkout, "checkout", "--quiet", EVIDENCE_BRANCH)
            candidates = sorted((checkout / "proofs" / args.source / args.base).glob("*/manifest.json"), reverse=True)
            if not candidates:
                raise ValueError("No evidence for this PR source and target baseline")
            failures = []
            for candidate in candidates:
                try:
                    manifest = verify_directory(args, candidate.parent)
                    break
                except (ValueError, KeyError, OSError, ET.ParseError) as exc:
                    failures.append(str(exc))
            else:
                raise ValueError(f"No valid evidence: {failures}")
    print(json.dumps({"verified": True, "run_id": manifest["run_id"], "identity": manifest["inputs"]["identity"], "statistics": manifest["statistics"]}, sort_keys=True))


def publish(args: argparse.Namespace) -> None:
    """Append evidence on the fork branch without force pushes or branch switching."""
    verify_directory(args, args.evidence)
    bound = json.loads((args.evidence / "manifest.json").read_text())["inputs"]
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
            destination = repo / "proofs" / bound["source"] / bound["base"] / json.loads((args.evidence / "manifest.json").read_text())["run_id"]
            if destination.exists():
                if (destination / "manifest.json").read_bytes() == (args.evidence / "manifest.json").read_bytes():
                    print(f"Evidence already published to {EVIDENCE_BRANCH}")
                    return
                raise ValueError("Evidence run ID already exists with different contents")
            shutil.copytree(args.evidence, destination)
            git(repo, "add", "proofs")
            git(repo, "-c", f"user.name={signer['committer_name']}", "-c", f"user.email={signer['committer_email']}", "commit", "--quiet", "--no-gpg-sign", "-m", f"test(ut): record evidence for {bound['source']}")
            try:
                git(repo, "push", "origin", f"HEAD:refs/heads/{EVIDENCE_BRANCH}")
                print(f"Evidence published to {EVIDENCE_BRANCH}")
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
        print(selected)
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
            "scope": "tests/unit_tests", "max_age_days": 90,
            "framework": {name: digest(FRAMEWORK / name) for name in ("proof.py", "run_tests.sh", "collection_record.py", "Dockerfile")},
        })
        return
    {"run": run, "verify": verify, "publish": publish}[args.command](args)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, ET.ParseError, subprocess.CalledProcessError) as error:
        print(f"UT evidence rejected: {error}", file=sys.stderr)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            print(error.stderr, file=sys.stderr)
        sys.exit(1)

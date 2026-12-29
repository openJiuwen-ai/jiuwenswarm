# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Drive the local UT loop: check, run, collect failures, publish gate evidence."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

UNIT_ROOT = "tests/unit_tests"
FULL_RUN_BYTES = 7 * 1024**3
PROTECTED = {"main", "master", "develop", "dev-stable", "ut-evidence"}
CONTAINER_SCRIPT = Path(__file__).resolve().parent / "container_targeted.sh"
# Characters pytest replaces when it writes test names to JUnit XML.
ILLEGAL_XML = re.compile("[^\t\n\r -~\x80-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


class LoopError(Exception):
    """A condition the caller must resolve before the loop can continue."""


def output(args: list[str], *, cwd: Path | None = None) -> str:
    """Run a checked command and return its stripped stdout."""
    done = subprocess.run(args, cwd=cwd, text=True, capture_output=True, check=False)
    if done.returncode:
        raise LoopError(f"{' '.join(args)}: {done.stderr.strip() or done.stdout.strip()}")
    return done.stdout.strip()


def git(repo: Path, *args: str) -> str:
    """Run Git in the product checkout."""
    return output(["git", *args], cwd=repo)


def framework(repo: Path) -> Path:
    """Locate the evidence framework shipped by the product repository."""
    path = repo / "scripts/local_ut"
    if not (path / "proof.py").is_file():
        raise LoopError(f"{path} is missing; rebase onto a baseline that contains the local UT framework")
    return path


def product_python(repo: Path) -> str:
    """Return the checkout's own interpreter, as the framework requires."""
    path = repo / ".venv/bin/python"
    if not path.exists():
        raise LoopError(f"{path} is missing; create the checkout's .venv first")
    return str(path)


def native_platform() -> str:
    """Return the Docker server's native Linux platform."""
    arch = output(["docker", "version", "--format", "{{.Server.Arch}}"])
    names = {"amd64": "amd64", "x86_64": "amd64", "arm64": "arm64", "aarch64": "arm64"}
    if arch not in names:
        raise LoopError(f"Unsupported Docker server architecture: {arch}")
    return f"linux/{names[arch]}"


def approved_image(repo: Path) -> str:
    """Return the runner image the committed policy accepts for this machine."""
    base = framework(repo)
    return output([
        product_python(repo), str(base / "proof.py"), "image",
        "--policy", str(base / "policy.json"), "--platform", native_platform(),
    ])


def image_present(image: str) -> bool:
    """Report whether an image exists locally, without pulling it."""
    done = subprocess.run(["docker", "image", "inspect", image], capture_output=True, check=False)
    return done.returncode == 0


def other_container_bytes() -> int:
    """Sum memory held by running containers, which competes with a full run."""
    units = {"B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3}
    total = 0.0
    for line in output(["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}"]).splitlines():
        match = re.match(r"([\d.]+)([KMG]?i?B)", line.strip())
        if match:
            total += float(match.group(1)) * units.get(match.group(2), 1)
    return int(total)


def require_clean(repo: Path) -> None:
    """Refuse to test a commit that differs from the working tree."""
    status = git(repo, "status", "--porcelain")
    if status:
        raise LoopError(f"Working tree is not clean; the run tests commits only:\n{status}")


def check(repo: Path, target: str) -> int:
    """Report every precondition at once and return 1 if gate evidence is impossible."""
    git(repo, "fetch", "--no-tags", "upstream", f"refs/heads/{target}:refs/remotes/upstream/{target}")
    branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    image = approved_image(repo)
    total = int(output(["docker", "info", "--format", "{{.MemTotal}}"]))
    free = total - other_container_bytes()
    ahead = git(repo, "rev-list", "--count", f"upstream/{target}..HEAD")
    problems = []
    if git(repo, "status", "--porcelain"):
        problems.append("working tree is not clean")
    if branch in PROTECTED or branch == "HEAD":
        problems.append(f"{branch} cannot be published; use a feature branch")
    if ahead == "0":
        problems.append(f"no commits on top of upstream/{target}")
    if not image_present(image):
        problems.append(f"approved runner image {image} is not loaded; docker load it (see references/environment.md)")
    if free < FULL_RUN_BYTES:
        problems.append(f"only {free / 1024**3:.1f} GiB Docker memory is free of other containers; a full run needs 7")
    print(json.dumps({
        "repo": str(repo), "branch": branch, "source": git(repo, "rev-parse", "HEAD"),
        "base": git(repo, "rev-parse", f"upstream/{target}"), "commits_ahead": int(ahead),
        "approved_image": image, "gate_ready": not problems, "problems": problems,
    }, indent=2, ensure_ascii=False))
    return 1 if problems else 0


def junit_key(nodeid: str) -> tuple[str, str]:
    """Map a pytest node ID to the (classname, name) pair JUnit records."""
    path, bracket, params = nodeid.partition("[")
    names = path.split("::")
    names[0] = names[0].replace("/", ".").removesuffix(".py")
    names[-1] += bracket + params

    def escape(match: re.Match[str]) -> str:
        code = ord(match.group())
        return f"#x{code:02X}" if code <= 0xFF else f"#x{code:04X}"

    return ILLEGAL_XML.sub(escape, ".".join(names[:-1])), ILLEGAL_XML.sub(escape, names[-1])


def collection_path(name: str) -> str:
    """Recover the path of a module or package that failed to collect."""
    path = name.replace(".", "/")
    stem = path.rsplit("/", 1)[-1]
    return f"{path}.py" if stem.startswith("test_") or stem.endswith("_test") else path


def summarize(directory: Path) -> dict:
    """Collect every failed, errored and never-executed test from one run."""
    junit = directory / "junit.xml"
    if not junit.is_file():
        return {
            "directory": str(directory), "complete": False, "failures": [], "not_run": [],
            "files": [], "reason": "no JUnit report: installation, collection or merge failed; read the log",
        }
    root = ET.parse(junit).getroot()
    nodeids: set[str] = set()
    record = directory / "collection.json"
    if record.is_file():
        workers = json.loads(record.read_text(encoding="utf-8"))["workers"]
        nodeids = {nodeid for ids in workers.values() for nodeid in ids}
    by_key = {junit_key(nodeid): nodeid for nodeid in nodeids}
    failures: dict[str, dict] = {}
    seen = set()
    uncollected = set()
    for case in root.iter("testcase"):
        key = (case.get("classname", ""), case.get("name", ""))
        seen.add(key)
        for kind in ("failure", "error"):
            detail = case.find(kind)
            if detail is not None:
                nodeid = by_key.get(key, "::".join(part for part in key if part))
                message = (detail.get("message") or detail.text or "").strip().splitlines()
                if detail.get("message") == "collection failure":
                    # Each worker reports it once, and its tests are absent from the collection record.
                    nodeid = collection_path(key[1])
                    uncollected.add(nodeid)
                    message = [line[1:].strip() for line in (detail.text or "").splitlines() if line.startswith("E ")]
                failures[nodeid] = {"nodeid": nodeid, "kind": kind, "message": message[0][:300] if message else ""}
    not_run = sorted(nodeid for key, nodeid in by_key.items() if key not in seen)
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    counts = {name: sum(int(s.get(name, "0")) for s in suites) for name in ("tests", "failures", "errors", "skipped")}
    files = sorted({nodeid.split("::")[0] for nodeid in failures if nodeid.startswith("tests/")})
    return {
        "directory": str(directory), "complete": bool(nodeids) and not not_run and not uncollected,
        "counts": counts, "uncollected": sorted(uncollected),
        "failures": sorted(failures.values(), key=lambda item: item["nodeid"]), "not_run": not_run, "files": files,
    }


def report(directory: Path) -> int:
    """Print a bounded overview and store the failure list unless everything passed."""
    result = summarize(directory)
    passed = result["complete"] and not result["failures"] and not any(
        result["counts"][name] for name in ("failures", "errors"))
    if not passed:
        # Passing directories are published verbatim, so they stay free of loop files.
        (directory / "failures.json").write_text(
            json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (directory / "failed-files.txt").write_text("".join(f"{name}\n" for name in result["files"]), encoding="utf-8")
    print(f"{'PASSED' if passed else 'NOT PASSED'}: {result.get('counts', result.get('reason'))}")
    if result["not_run"]:
        print(f"INCOMPLETE: {len(result['not_run'])} collected tests never ran (worker crash or abort)")
    if result.get("uncollected"):
        print(f"INCOMPLETE: {len(result['uncollected'])} paths failed to collect; their tests never ran")
    for item in result["failures"][:50]:
        print(f"  {item['kind']}: {item['nodeid']}\n      {item['message']}")
    if len(result["failures"]) > 50:
        print(f"  ... {len(result['failures']) - 50} more in failures.json")
    print(f"Directory: {directory}\nGate evidence: {(directory / 'manifest.json').is_file()}")
    return 0 if passed else 1


def run_full(repo: Path, target: str) -> int:
    """Run the official entry point, whose success issues the evidence."""
    image = approved_image(repo)
    if not image_present(image):
        raise LoopError(f"Approved runner image {image} is not loaded; see references/environment.md")
    process = subprocess.Popen(
        ["bash", str(framework(repo) / "local.sh"), "run", target],
        cwd=repo, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    directory = None
    for line in process.stdout:
        print(line, end="", flush=True)
        match = re.match(r"UT logs: (.+)/execution\.log ", line)
        if match:
            directory = Path(match.group(1))
    status = process.wait()
    if directory is None or not directory.is_dir():
        raise LoopError(f"local.sh stopped before testing started (exit {status})")
    # Issued evidence and a passing report must agree before anyone may rely on either.
    passed = report(directory) == 0
    return 0 if status == 0 and passed and (directory / "manifest.json").is_file() else 1


def run_targeted(repo: Path, target: str, scope: str, files: list[str], image: str | None, at_base: bool) -> int:
    """Run selected files in the same container setup; this never issues evidence."""
    git(repo, "fetch", "--no-tags", "upstream", f"refs/heads/{target}:refs/remotes/upstream/{target}")
    base = git(repo, "rev-parse", f"upstream/{target}")
    source = base if at_base else git(repo, "rev-parse", "HEAD")
    image = image or approved_image(repo)
    if not image_present(image):
        raise LoopError(f"Runner image {image} is not loaded; see references/environment.md")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    directory = repo / "outputs/local-ut-loop" / source[:12] / f"{stamp}-{os.getpid()}-{scope}"
    directory.mkdir(parents=True)
    print(f"Log: {directory}/execution.log", flush=True)
    with tempfile.TemporaryDirectory() as exchange:
        git(repo, "bundle", "create", f"{exchange}/source.bundle", "HEAD", f"refs/remotes/upstream/{target}")
        Path(exchange, "paths.txt").write_text("\n".join(files), encoding="utf-8")
        environment = {
            "UT_SOURCE": source, "UT_BASE": base, "UT_SCOPE": scope, "UT_TARGET": target,
            "UT_INSTALL_OFFLINE": os.environ.get("UT_INSTALL_OFFLINE", "0"),
        }
        args = ["docker", "run", "--rm", "--platform", native_platform()]
        for name, value in environment.items():
            args += ["--env", f"{name}={value}"]
        for host, guest in ((framework(repo), "/framework"), (exchange, "/input"), (CONTAINER_SCRIPT.parent, "/loop")):
            args += ["--mount", f"type=bind,source={host},target={guest},readonly"]
        args += [
            "--mount", f"type=bind,source={directory},target=/evidence",
            "--mount", "type=volume,source=swarm-ut-uv-cache,target=/root/.cache/uv",
            image, "bash", f"/loop/{CONTAINER_SCRIPT.name}",
        ]
        with (directory / "execution.log").open("wb") as log:
            status = subprocess.run(args, stdout=log, stderr=subprocess.STDOUT, check=False).returncode
    passed = report(directory) == 0
    return 0 if status == 0 and passed else 1


def publish(repo: Path, evidence: Path) -> int:
    """Publish existing evidence, then the exact tested commit, without re-running."""
    require_clean(repo)
    manifest_path = evidence / "manifest.json"
    if not manifest_path.is_file():
        raise LoopError(f"{evidence} holds no manifest; only a passing full run issues gate evidence")
    bound = json.loads(manifest_path.read_text(encoding="utf-8"))["inputs"]
    source, base, target = bound["source"], bound["base"], bound["target"]
    branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    if branch in PROTECTED or branch == "HEAD":
        raise LoopError(f"{branch} cannot be published; use a feature branch")
    if git(repo, "rev-parse", "HEAD") != source:
        raise LoopError("HEAD changed after the full run; run it again")
    fork = git(repo, "remote", "get-url", "origin")
    if fork != bound["fork"] or git(repo, "remote", "get-url", "--push", "origin") != fork:
        raise LoopError("origin differs from the fork recorded in the evidence")
    git(repo, "fetch", "--no-tags", "upstream", f"refs/heads/{target}:refs/remotes/upstream/{target}")
    if git(repo, "rev-parse", f"upstream/{target}") != base:
        raise LoopError(f"upstream/{target} moved after the full run; CI would reject this evidence, run it again")
    base_dir = framework(repo)
    print(output([
        product_python(repo), str(base_dir / "proof.py"), "publish", "--repo", str(repo), "--source", source,
        "--base", base, "--target", target, "--fork", fork, "--policy", str(base_dir / "policy.json"),
        "--evidence", str(evidence),
    ]))
    # Evidence goes first so a PR pipeline triggered by the code push can find it.
    git(repo, "-c", "core.hooksPath=/dev/null", "push", "origin", f"{source}:refs/heads/{branch}")
    print(f"Pushed {source} to origin/{branch}")
    return 0


def main() -> int:
    """Parse the loop step and execute it."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Swarm checkout (default: current directory)")
    steps = parser.add_subparsers(dest="step", required=True)
    run = steps.add_parser("run", help="Run full, affected or selected unit tests")
    run.add_argument("--scope", choices=("full", "affected", "files"), required=True)
    run.add_argument("--files-from", type=Path, help="failed-files.txt from an earlier run")
    run.add_argument("--at-base", action="store_true", help="Test the untouched baseline to spot existing failures")
    run.add_argument("--image", help="Unapproved image for diagnosis; the result is never gate evidence")
    run.add_argument("files", nargs="*")
    for child in (steps.add_parser("check", help="Report all preconditions"), run):
        child.add_argument("--target", choices=("develop", "dev-stable"), default="develop")
    for name in ("report", "publish"):
        steps.add_parser(name).add_argument("directory", type=Path)
    args = parser.parse_args()
    if args.step == "report":
        return report(args.directory.resolve())
    repo = Path(output(["git", "rev-parse", "--show-toplevel"], cwd=args.repo))
    if args.step == "check":
        return check(repo, args.target)
    if args.step == "publish":
        return publish(repo, args.directory.resolve())
    require_clean(repo)
    files = list(args.files)
    if args.files_from:
        files += args.files_from.read_text(encoding="utf-8").split()
    if (args.scope == "files") != bool(files):
        raise LoopError("--scope files needs test files, and only that scope accepts them")
    if args.at_base and args.scope != "files":
        raise LoopError("--at-base applies to --scope files only")
    if args.scope == "full" and not args.image:
        return run_full(repo, args.target)
    if args.scope == "full":
        return run_targeted(repo, args.target, "full", [UNIT_ROOT], args.image, False)
    return run_targeted(repo, args.target, args.scope, files, args.image, args.at_base)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except LoopError as error:
        print(f"local-ut: {error}", file=sys.stderr)
        sys.exit(2)

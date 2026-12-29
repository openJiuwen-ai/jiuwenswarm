# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Behaviour of the failure collector and publication guards."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import local_ut

A = "tests/unit_tests/a/test_x.py"


def write_run(directory: Path, nodeids: list[str], cases: str, *, failures: int = 0, errors: int = 0) -> None:
    """Store the two files a container run leaves behind."""
    (directory / "collection.json").write_text(json.dumps({"workers": {"gw0": nodeids, "gw1": nodeids}}))
    (directory / "junit.xml").write_text(
        f'<testsuites><testsuite tests="{cases.count("<testcase")}" failures="{failures}" errors="{errors}" '
        f'skipped="0">{cases}</testsuite></testsuites>')


def test_all_failures_are_mapped_back_to_node_ids(tmp_path: Path) -> None:
    nodeids = [f"{A}::TestC::test_m[a/b.py::c]", f"{A}::test_f", f"{A}::test_ok"]
    write_run(tmp_path, nodeids, (
        '<testcase classname="tests.unit_tests.a.test_x.TestC" name="test_m[a/b.py::c]"><failure message="boom"/></testcase>'
        '<testcase classname="tests.unit_tests.a.test_x" name="test_f"><error message="setup"/></testcase>'
        '<testcase classname="tests.unit_tests.a.test_x" name="test_ok"/>'), failures=1, errors=1)
    result = local_ut.summarize(tmp_path)
    assert [item["nodeid"] for item in result["failures"]] == nodeids[:2]
    assert result["complete"] and result["files"] == [A]
    assert local_ut.report(tmp_path) == 1
    assert (tmp_path / "failed-files.txt").read_text() == f"{A}\n"


def test_tests_lost_to_a_worker_crash_are_not_a_pass(tmp_path: Path) -> None:
    write_run(tmp_path, [f"{A}::test_f", f"{A}::test_lost"],
              '<testcase classname="tests.unit_tests.a.test_x" name="test_f"/>')
    assert local_ut.summarize(tmp_path)["not_run"] == [f"{A}::test_lost"]
    assert local_ut.report(tmp_path) == 1


@pytest.mark.parametrize(("name", "path"), [
    ("tests.unit_tests.a.test_x", A), ("tests.unit_tests.a", "tests/unit_tests/a"),
])
def test_collection_failure_is_listed_and_marks_the_run_incomplete(tmp_path: Path, name: str, path: str) -> None:
    error = '<error message="collection failure">trace\nE   ModuleNotFoundError: gone</error>'
    write_run(tmp_path, ["tests/unit_tests/b/test_y.py::test_ok"], (
        f'<testcase classname="" name="{name}">{error}{error}</testcase>'
        '<testcase classname="tests.unit_tests.b.test_y" name="test_ok"/>'), errors=2)
    result = local_ut.summarize(tmp_path)
    assert not result["complete"] and result["files"] == [path]
    assert [item["message"] for item in result["failures"]] == ["ModuleNotFoundError: gone"]
    assert local_ut.report(tmp_path) == 1


def test_missing_report_is_not_a_pass(tmp_path: Path) -> None:
    assert local_ut.report(tmp_path) == 1


def test_clean_run_passes(tmp_path: Path) -> None:
    write_run(tmp_path, [f"{A}::test_f[\x1b]"], '<testcase classname="tests.unit_tests.a.test_x" name="test_f[#x1B]"/>')
    assert local_ut.report(tmp_path) == 0
    assert {path.name for path in tmp_path.iterdir()} == {"junit.xml", "collection.json"}


@pytest.fixture
def checkout(tmp_path: Path) -> tuple[Path, Path, dict]:
    """Create a fork checkout with evidence bound to its HEAD."""
    def git(*args: str, cwd: Path) -> str:
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    for name in ("upstream.git", "fork.git"):
        git("init", "-q", "--bare", "-b", "develop", str(tmp_path / name), cwd=tmp_path)
    repo = tmp_path / "repo"
    git("init", "-q", "-b", "develop", str(repo), cwd=tmp_path)
    git("commit", "-q", "--allow-empty", "-m", "base", cwd=repo)
    git("remote", "add", "origin", str(tmp_path / "fork.git"), cwd=repo)
    git("remote", "add", "upstream", str(tmp_path / "upstream.git"), cwd=repo)
    git("push", "-q", "upstream", "develop", cwd=repo)
    base = git("rev-parse", "HEAD", cwd=repo)
    git("checkout", "-q", "-b", "feature", cwd=repo)
    git("commit", "-q", "--allow-empty", "-m", "work", cwd=repo)
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    bound = {"source": git("rev-parse", "HEAD", cwd=repo), "base": base, "target": "develop",
             "fork": str(tmp_path / "fork.git")}
    (evidence / "manifest.json").write_text(json.dumps({"inputs": bound}))
    return repo, evidence, {"git": git}


@pytest.mark.parametrize(("change", "message"), [
    ("manifest", "no manifest"), ("head", "HEAD changed"), ("branch", "feature branch"),
    ("dirty", "not clean"),
])
def test_publish_refuses_evidence_ci_would_reject(
    checkout: tuple[Path, Path, dict], change: str, message: str,
) -> None:
    repo, evidence, tools = checkout
    git = tools["git"]
    if change == "manifest":
        (evidence / "manifest.json").unlink()
    elif change == "head":
        git("commit", "-q", "--allow-empty", "-m", "fix", cwd=repo)
    elif change == "branch":
        git("checkout", "-q", "develop", cwd=repo)
    else:
        (repo / "stray").write_text("x")
    with pytest.raises(local_ut.LoopError, match=message):
        local_ut.publish(repo, evidence)
    assert not git("ls-remote", "origin", cwd=repo)


@pytest.mark.parametrize("accepted", [True, False])
def test_publish_checks_evidence_against_the_moved_target(
    checkout: tuple[Path, Path, dict], monkeypatch: pytest.MonkeyPatch, accepted: bool,
) -> None:
    """The framework judges a moved target, and its refusal keeps the code unpushed."""
    repo, evidence, tools = checkout
    git = tools["git"]
    git("checkout", "-q", "develop", cwd=repo)
    git("commit", "-q", "--allow-empty", "-m", "other PR", cwd=repo)
    git("push", "-q", "upstream", "develop", cwd=repo)
    current = git("rev-parse", "HEAD", cwd=repo)
    git("checkout", "-q", "feature", cwd=repo)
    received = []

    def fake_output(command: list[str], *args: object, **kwargs: object) -> str:
        if "publish" not in command:
            return real_output(command, *args, **kwargs)
        received.append(command[command.index("--base") + 1])
        if not accepted:
            raise local_ut.LoopError("superseded")
        return "published"

    real_output = local_ut.output
    monkeypatch.setattr(local_ut, "output", fake_output)
    monkeypatch.setattr(local_ut, "framework", lambda path: path)
    monkeypatch.setattr(local_ut, "product_python", lambda path: "python")
    if accepted:
        assert local_ut.publish(repo, evidence) == 0
    else:
        with pytest.raises(local_ut.LoopError, match="superseded"):
            local_ut.publish(repo, evidence)
    assert received == [current]
    assert bool(git("ls-remote", "origin", cwd=repo)) is accepted

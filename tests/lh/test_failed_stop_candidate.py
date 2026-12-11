"""A failed stop reports a candidate only when sealed work differs from the frozen source.

A Work owns a sealed candidate from creation: its unchanged input. When a run
failed before any role edit was sealed, because the controller refused the
checkpoint under memory pressure or the only draft could not be exported, that
input was exported, reported as an available candidate and published as a
no-op. The terminal record then claimed a candidate while nothing was delivered.

These cases drive ``run_lh_document`` with the evaluated job arguments. Only the
model-driven role agents are scripted, and a directory stands in for the
container cgroup through the product's ``LONG_HORIZON_MEMORY_CGROUP`` hook: no
provider, benchmark, task data or grade is consulted.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shlex
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest
from jiuwenswarm.channels.process_cli.machine_io import OneShotWriter

from jiuwenswarm.lh import Capabilities, ExecutionBinding, cli, run_json
from jiuwenswarm.lh.harbor_unified.candidate_artifacts import CandidateArchive
from jiuwenswarm.lh.memory_guard import ENV_CGROUP, ENV_LIMIT, ENV_RESERVE
from jiuwenswarm.lh.plugins.generic import GenericPlugin
from jiuwenswarm.lh.run_json import run_lh_document
from test_lh_run_json import _OUTCOME_KEYS
from test_run_json_host_budget import _doc, _finished, _records
from test_unchanged_draft_retry import JOB_EXTRA_ARGS, RETRY_SOURCE, RetryAgent, stop_after_retry

GIB = 1024**3
LIMIT = 8 * GIB
RESERVE = 1288490188  # the default 15% reserve of an 8 GiB limit
AT_LIMIT = LIMIT - 53248
CLEAN_CACHE = 14319616
# The public record of a container at its limit with almost no clean page cache.
PRESSURE = {
    "scope": "controller_checkpoint",
    "stage": "save_candidate_before",
    "usage_basis": "memory.stat",
    "limit_bytes": LIMIT,
    "current_bytes": AT_LIMIT,
    "effective_bytes": AT_LIMIT - CLEAN_CACHE,
    "reserve_bytes": RESERVE,
    "threshold_bytes": LIMIT - RESERVE,
}
DRAFT = {"src/production.py": RETRY_SOURCE}
LATER = {"src/later.py": "LATER_VALUE = 'refused before it was sealed'\n"}
BENCHMARK_ROUNDS = ("--workflow", "benchmark", "--max-turns", "3", "--max-role-calls", "8", "--turn-timeout", "20")


@dataclass(frozen=True)
class Script:
    """What the scripted worker does in each labelled turn."""

    first_draft: dict[str, str] = field(default_factory=dict)
    extra_draft: dict[str, str] = field(default_factory=dict)
    later_round: dict[str, str] = field(default_factory=dict)
    first_draft_also: Callable[[Path], None] | None = None
    pressure_after: str | None = None


def _container(root: Path, *, current: int, clean_cache: int) -> Path:
    """Write the cgroup files the controller reads for its memory admission."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "memory.max").write_text(f"{LIMIT}\n")
    (root / "memory.current").write_text(f"{current}\n")
    (root / "memory.stat").write_text(f"anon 0\nfile {clean_cache}\nfile_dirty 0\nfile_writeback 0\n")
    return root


def _escaping_link(workdir: Path) -> None:
    os.symlink("/outside-the-snapshot", workdir / "escape")


class ScriptedRole(RetryAgent):
    """A role whose labelled turn may leave the container at its memory limit."""

    def __init__(self, role: str, calls: list, script: Script, container: Path) -> None:
        super().__init__(role, calls, p0_writes=script.first_draft, retry_writes=script.extra_draft)
        self.script, self.container = script, container

    def run_turn(self, request):
        result = super().run_turn(request)
        label = self.calls[-1][0]
        if self.role != "worker":
            return result
        if label == "p1":
            for name, value in self.script.later_round.items():
                (request.workdir / name).write_text(value)
        if label == "p0" and self.script.first_draft_also is not None:
            self.script.first_draft_also(request.workdir)
        if label == self.script.pressure_after:
            _container(self.container, current=AT_LIMIT, clean_cache=CLEAN_CACHE)
        return result


def _plugin(calls: list, script: Script, container: Path) -> GenericPlugin:
    return GenericPlugin(
        name="failed-stop",
        capabilities=Capabilities(True, True, True, True),
        resolve=lambda workspace, args: ExecutionBinding("failed-stop-v1", {"runtime": "scripted"}),
        adapter_factory=lambda role, **kwargs: ScriptedRole(role, calls, script, container),
    )


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def _caller(repo: Path) -> dict[str, object]:
    """Everything a publication could change in the caller's repository."""
    files: dict[str, str] = {}
    for path in sorted(repo.rglob("*")):
        relative = path.relative_to(repo)
        if ".git" in relative.parts:
            continue
        if path.is_symlink():
            files[relative.as_posix()] = "link:" + os.readlink(path)
        elif path.is_file():
            files[relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {
        "head": _git(repo, "rev-parse", "HEAD"),
        "index": _git(repo, "ls-files", "--stage"),
        "status": _git(repo, "status", "--porcelain", "--untracked-files=all"),
        "files": files,
    }


async def _hosted(tmp_path, git_repo_factory, monkeypatch, script: Script, *, extra_args: tuple[str, ...] = ()):
    """Run the evaluated job through the production entry and return its terminal record."""
    monkeypatch.setattr("jiuwenswarm.lh.suite.prepare_suite", stop_after_retry)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(cli, "_default_worker_bin", lambda: tmp_path / "jiuwenswarm-process")
    monkeypatch.setattr(cli, "_default_config_template", lambda: tmp_path / "config.yaml")
    monkeypatch.delenv(run_json.HOST_DEADLINE_ENV, raising=False)
    container = _container(tmp_path / "cgroup", current=2 * GIB, clean_cache=GIB)
    monkeypatch.setenv(ENV_CGROUP, str(container))
    monkeypatch.setenv(ENV_LIMIT, str(LIMIT))
    monkeypatch.delenv(ENV_RESERVE, raising=False)

    repo = git_repo_factory(tmp_path / "repo")
    before = _caller(repo)
    source = _doc(tmp_path, repo, timeout=None, name="request.json")
    argv = [value for value in shlex.split(JOB_EXTRA_ARGS) if value != "--lh"]
    calls: list = []
    monkeypatch.setattr(cli, "load_plugin", lambda _options: _plugin(calls, script, container))
    stream = io.StringIO()
    result = await run_lh_document(
        str(source), [*argv, *extra_args], OneShotWriter(stream, request_id="failed-stop")
    )
    finished = _finished(_records(stream))
    return SimpleNamespace(
        result=result,
        finished=finished,
        outcome=finished["outcome"],
        report=json.loads(Path(finished["outcome"]["selection"]).read_text()),
        labels=[row[0] for row in calls],
        repo=repo,
        before=before,
        wire=stream.getvalue(),
        container=container,
    )


def _assert_memory_failure(run) -> None:
    """The terminal failure and its bounded diagnostic stay as they were."""
    assert run.result.exit_code == 3
    assert run.result.error.code == "LH_INTERNAL_FAILURE"
    assert run.outcome["internal_failure"] is True
    assert run.outcome["stop_reason"] == "memory_pressure"
    assert set(run.outcome) == _OUTCOME_KEYS
    assert run.finished["memory_pressure"] == PRESSURE
    assert str(run.container) not in run.wire


def _assert_nothing_delivered(run) -> None:
    """No candidate is claimed, nothing is published and the caller is untouched."""
    assert run.outcome["candidate_available"] is False
    assert "publication" not in run.finished
    assert run.finished["applied_files"] == []
    assert run.finished["apply_error"] is None
    assert run.finished["verified_workspace_tree"] is None
    assert _caller(run.repo) == run.before
    report = run.report
    assert report["export_status"] == "exported_without_task_changes"
    source_tree = report["export"]["source_basis"]["workspace_tree"]
    assert report["candidate"]["tree"] == source_tree
    assert report["long_horizon"]["stages"]["s0"]["candidate_tree"] == source_tree
    assert not (Path(report["export"]["snapshot"]) / "src" / "production.py").exists()


@pytest.mark.asyncio
async def test_refused_first_draft_is_not_reported_as_a_candidate(tmp_path, git_repo_factory, monkeypatch):
    script = Script(first_draft=DRAFT, pressure_after="p0")
    run = await _hosted(tmp_path, git_repo_factory, monkeypatch, script)

    assert run.labels == ["p0"]
    _assert_memory_failure(run)
    _assert_nothing_delivered(run)
    # The draft was refused before it was sealed: no P0 stage was ever recorded.
    progress = run.report["long_horizon"]
    assert progress["phase"] == "p0_started"
    assert "p0" not in progress["stages"]


@pytest.mark.asyncio
async def test_refused_extra_draft_leaves_the_unchanged_original_unreported(
    tmp_path, git_repo_factory, monkeypatch
):
    script = Script(extra_draft=DRAFT, pressure_after="retry")
    run = await _hosted(tmp_path, git_repo_factory, monkeypatch, script)

    assert run.labels == ["p0", "retry"]
    _assert_memory_failure(run)
    _assert_nothing_delivered(run)
    # The original draft was sealed and is still the unchanged frozen source.
    stages = run.report["long_horizon"]["stages"]
    assert stages["p0"]["candidate_tree"] == stages["s0"]["candidate_tree"]
    assert stages["p0"]["patch_empty"] is True


@pytest.mark.asyncio
async def test_sealed_draft_is_still_published_when_a_later_save_is_refused(
    tmp_path, git_repo_factory, monkeypatch
):
    script = Script(first_draft=DRAFT, later_round=LATER, pressure_after="p1")
    run = await _hosted(tmp_path, git_repo_factory, monkeypatch, script, extra_args=BENCHMARK_ROUNDS)

    assert run.labels == ["p0", "clarify", "review", "p1"]
    _assert_memory_failure(run)
    assert run.outcome["candidate_available"] is True
    assert run.report["export_status"] == "exported"
    stages = run.report["long_horizon"]["stages"]
    assert stages["p0"]["candidate_tree"] != stages["s0"]["candidate_tree"]
    assert run.finished["publication"] == {
        "selected_tree": stages["p0"]["candidate_tree"],
        "has_task_changes": True,
    }
    assert run.finished["applied_files"] == ["src/production.py"]
    assert run.finished["apply_error"] is None
    # Only the sealed draft reaches the caller; the refused later edit does not.
    assert (run.repo / "src" / "production.py").read_text() == RETRY_SOURCE
    assert not (run.repo / "src" / "later.py").exists()
    after = _caller(run.repo)
    assert (after["head"], after["index"]) == (run.before["head"], run.before["index"])
    assert sorted(set(after["files"]) - set(run.before["files"])) == ["src/production.py"]


@pytest.mark.asyncio
async def test_draft_sealed_just_before_the_pressure_stop_is_published(tmp_path, git_repo_factory, monkeypatch):
    seal = CandidateArchive.capture

    def seal_then_fill_the_container(archive, runtime, state):
        seal(archive, runtime, state)
        _container(tmp_path / "cgroup", current=AT_LIMIT, clean_cache=CLEAN_CACHE)

    monkeypatch.setattr(CandidateArchive, "capture", seal_then_fill_the_container)
    run = await _hosted(tmp_path, git_repo_factory, monkeypatch, Script(first_draft=DRAFT))

    assert run.labels == ["p0"]
    assert run.result.exit_code == 3
    assert run.outcome["internal_failure"] is True
    assert run.outcome["stop_reason"] == "memory_pressure"
    assert run.finished["memory_pressure"] == {**PRESSURE, "stage": "save_candidate_after"}
    # The same pressure after the seal keeps the draft: it is owned and exportable.
    assert run.outcome["candidate_available"] is True
    assert run.report["export_status"] == "exported"
    assert run.finished["publication"]["has_task_changes"] is True
    assert run.finished["applied_files"] == ["src/production.py"]
    assert (run.repo / "src" / "production.py").read_text() == RETRY_SOURCE


@pytest.mark.asyncio
async def test_unexportable_draft_is_not_replaced_by_the_frozen_source(tmp_path, git_repo_factory, monkeypatch):
    script = Script(first_draft=DRAFT, first_draft_also=_escaping_link)
    run = await _hosted(tmp_path, git_repo_factory, monkeypatch, script)

    assert run.labels == ["p0"]
    assert run.result.exit_code == 3
    assert run.outcome["internal_failure"] is True
    assert run.outcome["stop_reason"] == "runtime_error"
    assert set(run.outcome) == _OUTCOME_KEYS
    assert "memory_pressure" not in run.finished
    _assert_nothing_delivered(run)
    # The sealed draft stays out: its link leaves the exported snapshot.
    skipped = run.report["export_diagnostics"]
    assert [row["code"] for row in skipped] == ["external_symlink"]
    assert skipped[0]["candidate"]["tree"] == run.report["core_candidate"]["tree"]
    assert run.report["core_candidate"]["tree"] != run.report["candidate"]["tree"]


@pytest.mark.asyncio
async def test_clean_stop_with_an_unchanged_draft_keeps_its_report(tmp_path, git_repo_factory, monkeypatch):
    run = await _hosted(tmp_path, git_repo_factory, monkeypatch, Script())

    assert run.labels == ["p0", "retry"]
    assert run.result.exit_code == 0
    assert run.outcome["internal_failure"] is False
    assert run.outcome["candidate_available"] is True
    assert run.report["export_status"] == "exported"
    assert run.finished["publication"]["has_task_changes"] is False
    assert "memory_pressure" not in run.finished
    assert _caller(run.repo) == run.before


@pytest.mark.asyncio
async def test_draft_is_published_while_the_container_has_headroom(tmp_path, git_repo_factory, monkeypatch):
    run = await _hosted(tmp_path, git_repo_factory, monkeypatch, Script(first_draft=DRAFT))

    assert run.labels == ["p0"]
    assert run.result.exit_code == 0
    assert run.outcome["internal_failure"] is False
    assert run.outcome["candidate_available"] is True
    assert run.report["export_status"] == "exported"
    assert run.finished["publication"]["has_task_changes"] is True
    assert run.finished["applied_files"] == ["src/production.py"]
    assert "memory_pressure" not in run.finished
    assert (run.repo / "src" / "production.py").read_text() == RETRY_SOURCE

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Event

import pytest

from jiuwenswarm.lh import publication
from jiuwenswarm.lh.publication import PublicationWriteError, apply_candidate
from jiuwenswarm.pact_core._runtime_serialization import encode
from jiuwenswarm.pact_core.runtime import WorkRuntime
from test_lh_run_json import accepted_export  # noqa: F401 - shared real accepted export


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "src").mkdir()
    (repo / "src/README.md").write_text("baseline src\n")
    (repo / "note.txt").write_text("baseline note\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "baseline")
    return repo


def _mutate(workdir: Path) -> None:
    """Turn one directory into a file and one file into a directory."""
    shutil.rmtree(workdir / "src")
    (workdir / "src").write_text("file now\n")
    (workdir / "note.txt").unlink()
    (workdir / "note.txt").mkdir()
    (workdir / "note.txt/child.txt").write_text("child\n")


@dataclass(frozen=True)
class Export:
    selection: Path
    work_id: str
    tree: str


@dataclass(frozen=True)
class PartialExports:
    live: Path
    baseline: str
    changed_core: Path
    changed: Export
    noop_core: Path
    noop: Export


def _export(core: Path, destination: Path, *, mutate: bool) -> Export:
    runtime = WorkRuntime(core, worktree_root=destination / "worktrees")
    work = runtime.create_work(
        request_id=destination.name,
        contract={
            "schema": "pact-runtime/goal-contract/v1",
            "goal": "Publish a partial candidate",
            "acceptance_criteria": [{"id": "layout", "text": "The requested layout exists"}],
            "non_goals": [],
        },
    )
    with runtime.begin_execution(work.work_id, expected_revision=work.revision, draft=True) as handle:
        if mutate:
            _mutate(handle.workdir)
        work = runtime.save_candidate(handle, summary="partial publication fixture")
    receipt = runtime.export_candidate(work.candidate, destination / "export")
    selection = destination / "selection.json"
    selection.write_text(
        json.dumps(
            {
                "work_id": work.work_id,
                "candidate": encode(work.candidate),
                "export": encode(receipt),
                "internal_accepted": False,
                "delivered": False,
            }
        )
    )
    return Export(selection, work.work_id, work.candidate.tree)


@pytest.fixture(scope="module")
def partial_exports(tmp_path_factory: pytest.TempPathFactory) -> PartialExports:
    root = tmp_path_factory.mktemp("partial-publication")
    repo = _repo(root)
    live = root / "live"
    shutil.copytree(repo, live, ignore=shutil.ignore_patterns(".git"))
    baseline = _git(repo, "rev-parse", "HEAD^{tree}").strip()
    changed_core = root / "changed-core"
    noop_core = root / "noop-core"
    shutil.copytree(repo, changed_core)
    shutil.copytree(repo, noop_core)
    changed = _export(changed_core, root / "changed", mutate=True)
    noop = _export(noop_core, root / "noop", mutate=False)
    assert changed.tree != baseline and noop.tree == baseline
    return PartialExports(live, baseline, changed_core, changed, noop_core, noop)


def _target(tmp_path: Path, live: Path) -> Path:
    target = tmp_path / "target"
    shutil.copytree(live, target)
    return target


def _apply(
    exported: Export,
    core: Path,
    baseline: str,
    target: Path,
    **kwargs: object,
) -> tuple[list[str], str | None]:
    kwargs.setdefault("deadline", None)
    return apply_candidate(exported.selection, target, core, baseline, work_id=exported.work_id, **kwargs)


def test_partial_publication_records_verified_tree(partial_exports: PartialExports, tmp_path: Path) -> None:
    target = _repo(tmp_path)
    index_before = (target / ".git/index").read_bytes()
    head_before = _git(target, "rev-parse", "HEAD")
    evidence: dict[str, object] = {}
    changed, tree = _apply(
        partial_exports.changed,
        partial_exports.changed_core,
        partial_exports.baseline,
        target,
        deadline=time.time() - 60,
        hard_deadline=time.time() + 60,
        publication_evidence=evidence,
    )

    assert tree is None
    assert set(changed) == {"src", "src/README.md", "note.txt", "note.txt/child.txt"}
    assert (target / "src").read_text() == "file now\n"
    assert (target / "note.txt/child.txt").read_text() == "child\n"
    assert evidence == {"selected_tree": partial_exports.changed.tree, "has_task_changes": True}
    assert (target / ".git/index").read_bytes() == index_before
    assert _git(target, "rev-parse", "HEAD") == head_before

    repeated: dict[str, object] = {}
    assert _apply(
        partial_exports.changed,
        partial_exports.changed_core,
        partial_exports.baseline,
        target,
        publication_evidence=repeated,
    ) == ([], None)
    # An already-published tree is still task-changing even with no changed paths.
    assert repeated == {"selected_tree": partial_exports.changed.tree, "has_task_changes": True}


def test_partial_noop_records_no_task_changes(partial_exports: PartialExports, tmp_path: Path) -> None:
    target = _target(tmp_path, partial_exports.live)
    evidence: dict[str, object] = {}
    assert _apply(
        partial_exports.noop,
        partial_exports.noop_core,
        partial_exports.baseline,
        target,
        publication_evidence=evidence,
    ) == ([], None)
    assert evidence == {"selected_tree": partial_exports.baseline, "has_task_changes": False}
    assert (target / "src/README.md").read_text() == "baseline src\n"


_FAILURES = {
    "drift": ValueError,
    "timeout": TimeoutError,
    "cancel-in-apply": asyncio.CancelledError,
    "cancel-after-apply": asyncio.CancelledError,
    "apply-error": PublicationWriteError,
    "hard-after": PublicationWriteError,
    "after-apply": PublicationWriteError,
}


@pytest.mark.parametrize("failure", list(_FAILURES))
def test_unverified_publication_leaves_evidence_empty(
    failure: str,
    partial_exports: PartialExports,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _target(tmp_path, partial_exports.live)
    evidence: dict[str, object] = {}
    kwargs: dict[str, object] = {"publication_evidence": evidence}

    if failure == "drift":
        (target / "note.txt").write_text("caller edit\n")
    elif failure == "timeout":
        kwargs["hard_deadline"] = time.time() - 1
    elif failure == "cancel-in-apply":
        cancelled = Event()
        real_git = publication._git

        def cancel_during_apply(*args: object, **options: object) -> bytes:
            result = real_git(*args, **options)
            if len(args) > 2 and args[2] == "apply" and "--check" not in args[3:]:
                cancelled.set()
                raise asyncio.CancelledError()
            return result

        monkeypatch.setattr(publication, "_git", cancel_during_apply)
        kwargs["cancelled"] = cancelled
    elif failure == "cancel-after-apply":
        real_matches = publication._matches

        def cancel_after_apply(*args: object, **options: object) -> bool:
            if (target / "src").is_file():
                raise asyncio.CancelledError()
            return real_matches(*args, **options)

        monkeypatch.setattr(publication, "_matches", cancel_after_apply)
    elif failure == "apply-error":
        real_git = publication._git

        def fail_after_apply(*args: object, **options: object) -> bytes:
            result = real_git(*args, **options)
            if len(args) > 2 and args[2] == "apply" and "--check" not in args[3:]:
                raise RuntimeError("apply stream interrupted")
            return result

        monkeypatch.setattr(publication, "_git", fail_after_apply)
    elif failure == "hard-after":
        real_matches = publication._matches

        def expire_after_apply(*args: object, **options: object) -> bool:
            if (target / "src").is_file():
                raise TimeoutError("candidate publication exceeded its hard deadline")
            return real_matches(*args, **options)

        monkeypatch.setattr(publication, "_matches", expire_after_apply)
        kwargs["hard_deadline"] = time.time() + 60
    else:
        real_git = publication._git

        def edit_after_apply(*args: object, **options: object) -> bytes:
            result = real_git(*args, **options)
            if len(args) > 2 and args[2] == "apply" and "--check" not in args[3:]:
                (target / "src").write_text("concurrent edit\n")
            return result

        monkeypatch.setattr(publication, "_git", edit_after_apply)

    with pytest.raises(_FAILURES[failure]) as raised:
        _apply(
            partial_exports.changed,
            partial_exports.changed_core,
            partial_exports.baseline,
            target,
            **kwargs,
        )

    assert evidence == {}
    if failure == "cancel-in-apply":
        assert isinstance(raised.value, asyncio.CancelledError)
        note = " ".join(getattr(raised.value, "__notes__", []))
        assert "cancelled after git apply began but before it completed" in note
        assert "working tree may be partially updated" in note
        assert (target / "src").read_text() == "file now\n"
    elif failure == "cancel-after-apply":
        assert isinstance(raised.value, asyncio.CancelledError)
        note = " ".join(getattr(raised.value, "__notes__", []))
        assert "cancelled after git apply completed" in note
        assert "tree could not be verified" in note
        assert "may be partially updated" not in note
        assert (target / "src").read_text() == "file now\n"
    elif failure == "apply-error":
        assert raised.value.stage == "apply"
        assert raised.value.write_completed is False
        assert set(raised.value.changed_paths) == {"src", "src/README.md", "note.txt", "note.txt/child.txt"}
        assert "working tree may be partially updated" in str(raised.value)
        assert (target / "src").read_text() == "file now\n"
    elif failure in {"after-apply", "hard-after"}:
        assert raised.value.stage == "verify"
        assert raised.value.write_completed is True
        assert set(raised.value.changed_paths) == {"src", "src/README.md", "note.txt", "note.txt/child.txt"}
        assert "index and HEAD were not modified" in str(raised.value)
        assert (target / "src").read_text() == ("file now\n" if failure == "hard-after" else "concurrent edit\n")
    else:
        assert (target / "src").is_dir() and (target / "note.txt").is_file()


def test_write_timeout_uses_effective_deadline(
    partial_exports: PartialExports,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _target(tmp_path, partial_exports.live)
    observed: dict[str, float | None] = {}
    real_git = publication._git

    def record_remaining(*args: object, **options: object) -> bytes:
        remaining = options["remaining"]
        if len(args) > 2 and args[2] == "apply":
            key = "check" if "--check" in args[3:] else "write"
            observed[key] = remaining()
        return real_git(*args, **options)

    monkeypatch.setattr(publication, "_git", record_remaining)
    _apply(
        partial_exports.changed,
        partial_exports.changed_core,
        partial_exports.baseline,
        target,
        hard_deadline=time.time() + 120,
    )

    assert observed["write"] > 30
    assert observed["check"] <= 30


def test_accepted_publication_still_returns_verified_tree(
    accepted_export: tuple[Path, Path, str, Path, str], tmp_path: Path
) -> None:
    live, core, baseline, selection, work_id = accepted_export
    target = _target(tmp_path, live)
    expected_tree = json.loads(selection.read_text())["candidate"]["tree"]
    evidence: dict[str, object] = {}

    changed, tree = apply_candidate(
        selection,
        target,
        core,
        baseline,
        work_id=work_id,
        deadline=None,
        publication_evidence=evidence,
    )
    assert tree == expected_tree
    assert changed == ["greeting.txt"]
    assert evidence == {"selected_tree": expected_tree, "has_task_changes": True}

    repeated: dict[str, object] = {}
    assert apply_candidate(
        selection,
        target,
        core,
        baseline,
        work_id=work_id,
        deadline=None,
        publication_evidence=repeated,
    ) == ([], expected_tree)
    assert repeated == evidence


@pytest.mark.parametrize("bound", ["model", "hard"])
def test_accepted_deadline_failure_leaves_evidence_empty(
    bound: str,
    accepted_export: tuple[Path, Path, str, Path, str],
    tmp_path: Path,
) -> None:
    live, core, baseline, selection, work_id = accepted_export
    target = _target(tmp_path, live)
    evidence: dict[str, object] = {}
    deadline = time.time() + 60
    hard_deadline = time.time() + 60
    if bound == "model":
        deadline = time.time() - 1
    else:
        hard_deadline = time.time() - 1

    with pytest.raises(TimeoutError, match="deadline"):
        apply_candidate(
            selection,
            target,
            core,
            baseline,
            work_id=work_id,
            deadline=deadline,
            hard_deadline=hard_deadline,
            publication_evidence=evidence,
        )

    assert evidence == {}
    assert not (target / "greeting.txt").exists()

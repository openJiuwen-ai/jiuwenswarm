"""Publication into a caller whose index holds a submodule.

The S0 copy drops every nested ``.git``, so it records a submodule checkout as
the files inside it. The caller's own index records the same checkout as one
gitlink. Publication has to compare the caller with S0 in the frozen view:
the unedited checkout is not drift, and every file in it stays protected.
"""

from __future__ import annotations

import asyncio
import io
import json
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from jiuwenswarm.channels.process_cli.machine_io import OneShotWriter
from jiuwenswarm.lh import cli, publication, run_json
from jiuwenswarm.lh.controller import BenchmarkOutcome
from jiuwenswarm.lh.publication import apply_candidate
from jiuwenswarm.pact_core._runtime_serialization import encode
from jiuwenswarm.pact_core.runtime import WorkRuntime
from test_lh_run_json import _records, _run_doc, _support

_CONTRACT = {
    "schema": "pact-runtime/goal-contract/v1",
    "goal": "Publish into a checkout that holds a submodule",
    "acceptance_criteria": [{"id": "published", "text": "The caller receives the exported files"}],
    "non_goals": [],
}
# The hosted trial's own LH arguments.
_HOSTED_ARGUMENTS = ["--host-timeout-seconds", "10560", "--retry-unchanged-draft"]
_REFUSAL = "caller workspace differs from both S0"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        # Git only clones a submodule from a local path when the file transport is allowed.
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "protocol.file.allow=always", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _library(root: Path) -> Path:
    library = root / "library-origin"
    library.mkdir()
    _git(library, "init", "-q")
    (library / "data.txt").write_text("library data\n")
    tool = library / "tool.sh"
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    _git(library, "add", "-A")
    _git(library, "commit", "-q", "-m", "library")
    return library


def _caller(root: Path, layout: str = "submodule") -> Path:
    """A committed caller checkout whose index lists ``vendor/library`` as a gitlink."""
    library = _library(root)
    caller = root / "caller"
    caller.mkdir()
    _git(caller, "init", "-q")
    (caller / "README.md").write_text("caller readme\n")
    (caller / "app.py").write_text("VALUE = 1\n")
    (caller / ".gitignore").write_text("*.cache\n")
    if layout == "submodule":
        # `.gitmodules` plus a `.git` file that points into the caller's own Git directory.
        _git(caller, "submodule", "add", "-q", str(library), "vendor/library")
    else:
        # A clone added as it is: the same gitlink, with its own `.git` directory.
        (caller / "vendor").mkdir()
        _git(caller / "vendor", "clone", "-q", str(library), "library")
    _git(caller, "add", "-A")
    _git(caller, "commit", "-q", "-m", "base")
    return caller


def _entries(repo: Path, treeish: str, prefix: str) -> list[tuple[str, str]]:
    listed = []
    for line in _git(repo, "ls-tree", "-r", treeish).splitlines():
        metadata, name = line.split("\t", 1)
        if name.startswith(prefix):
            listed.append((metadata.split()[0], name))
    return listed


@dataclass(frozen=True)
class Export:
    selection: Path
    work_id: str
    tree: str


def _export(core: Path, destination: Path, edit: Callable[[Path], None]) -> Export:
    """Seal one draft candidate with the real Core."""
    runtime = WorkRuntime(core, worktree_root=destination / "worktrees")
    work = runtime.create_work(request_id=destination.name, contract=_CONTRACT)
    with runtime.begin_execution(work.work_id, expected_revision=work.revision, draft=True) as handle:
        edit(handle.workdir)
        work = runtime.save_candidate(handle, summary="publication fixture")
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


def _unchanged(_workdir: Path) -> None:
    return None


def _document_and_new_file(workdir: Path) -> None:
    (workdir / "README.md").write_text("caller readme\none more line\n")
    (workdir / "NOTES.md").write_text("candidate notes\n")


def _library_data(workdir: Path) -> None:
    (workdir / "vendor/library/data.txt").write_text("candidate data\n")


@dataclass(frozen=True)
class Frozen:
    caller: Path
    core: Path
    baseline: str
    unchanged: Export
    changed: Export
    inside: Export


@pytest.fixture(scope="module")
def frozen(tmp_path_factory: pytest.TempPathFactory) -> Frozen:
    """One freeze of the pristine caller and three sealed exports; tests publish into copies."""
    root = tmp_path_factory.mktemp("submodule-checkout")
    caller = _caller(root)
    core = run_json.prepare_arena(caller, root / "arena")
    baseline = _git(core, "rev-parse", "HEAD^{tree}").strip()
    unchanged = _export(core, root / "unchanged", _unchanged)
    changed = _export(core, root / "changed", _document_and_new_file)
    inside = _export(core, root / "inside", _library_data)
    assert unchanged.tree == baseline and changed.tree != baseline and inside.tree != baseline
    return Frozen(caller, core, baseline, unchanged, changed, inside)


def _target(frozen: Frozen, tmp_path: Path) -> Path:
    target = tmp_path / "caller"
    shutil.copytree(frozen.caller, target, symlinks=True)
    return target


def _apply(frozen: Frozen, exported: Export, target: Path) -> tuple[list[str], str | None]:
    return apply_candidate(
        exported.selection, target, frozen.core, frozen.baseline, work_id=exported.work_id, deadline=None
    )


def _git_state(caller: Path) -> dict[str, object]:
    """What publication must leave alone in the caller and in the submodule."""
    return {
        "head": _git(caller, "rev-parse", "HEAD"),
        "index": (caller / ".git/index").read_bytes(),
        "staged": _git(caller, "diff", "--cached", "--name-only"),
        "library_head": _git(caller / "vendor/library", "rev-parse", "HEAD"),
        "library_index_tree": _git(caller / "vendor/library", "write-tree"),
    }


@pytest.mark.parametrize("layout", ["submodule", "added-clone"])
def test_unedited_submodule_checkout_matches_its_own_freeze(tmp_path: Path, layout: str) -> None:
    caller = _caller(tmp_path, layout)
    core = run_json.prepare_arena(caller, tmp_path / "arena")
    tree = _git(core, "rev-parse", "HEAD^{tree}").strip()

    # Two views of one checkout: the caller's HEAD lists a gitlink, S0 lists the files.
    assert _entries(caller, "HEAD", "vendor/library") == [("160000", "vendor/library")]
    assert _entries(core, tree, "vendor/library") == [
        ("100644", "vendor/library/data.txt"),
        ("100755", "vendor/library/tool.sh"),
    ]
    assert _git(caller, "status", "--porcelain") == ""
    assert publication._matches(caller, core, tree, lambda: None)


def _run_lh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caller: Path, edit: Callable[[Path], None]):
    """The run-json entry with the model-driven controller replaced by one sealed draft."""
    seen: dict[str, str] = {}

    async def controller(options):
        seen["baseline"] = _git(options.workdir, "rev-parse", "HEAD^{tree}").strip()
        exported = _export(options.workdir, options.output, edit)
        seen["selected"] = exported.tree
        return BenchmarkOutcome(
            exported.selection, False, "public_evidence_unavailable", exported.work_id, candidate_available=True
        )

    monkeypatch.setattr(cli, "run_controller", controller)
    stream = io.StringIO()
    writer = OneShotWriter(stream, request_id="submodule-checkout")
    source = _run_doc(tmp_path, caller)
    result = asyncio.run(run_json.run_lh_document(str(source), [*_support(tmp_path), *_HOSTED_ARGUMENTS], writer))
    writer.write_result(result)
    records = _records(stream)
    finished = next(r["payload"] for r in records if r.get("event_type") == "lh.finished")
    return seen, finished, records[-1]


def test_lh_run_on_an_unedited_submodule_checkout_reports_a_verified_no_op(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    caller = _caller(tmp_path)
    before = _git_state(caller)

    seen, finished, final = _run_lh(tmp_path, monkeypatch, caller, _unchanged)

    assert finished["apply_error"] is None
    assert finished["applied_files"] == []
    assert finished["publication"] == {"selected_tree": seen["baseline"], "has_task_changes": False}
    assert final["status"] == "completed" and final["exit_code"] == 0
    assert _git_state(caller) == before
    assert _git(caller, "status", "--porcelain") == ""


def test_lh_run_publishes_one_document_edit_and_keeps_the_callers_own_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    caller = _caller(tmp_path)
    # The user's own work in progress: one staged edit and one untracked note.
    (caller / "app.py").write_text("VALUE = 2  # staged by the user\n")
    _git(caller, "add", "app.py")
    (caller / "todo.txt").write_text("the user's note\n")
    before = _git_state(caller)

    def one_line(workdir: Path) -> None:
        (workdir / "README.md").write_text("caller readme\none more line\n")

    seen, finished, final = _run_lh(tmp_path, monkeypatch, caller, one_line)

    assert finished["apply_error"] is None
    assert finished["applied_files"] == ["README.md"]
    assert finished["publication"] == {"selected_tree": seen["selected"], "has_task_changes": True}
    assert final["status"] == "completed" and final["exit_code"] == 0
    assert (caller / "README.md").read_text() == "caller readme\none more line\n"
    assert (caller / "app.py").read_text() == "VALUE = 2  # staged by the user\n"
    assert (caller / "todo.txt").read_text() == "the user's note\n"
    assert _git_state(caller) == before
    assert before["staged"] == "app.py\n"
    assert _git(caller, "status", "--porcelain").splitlines() == [" M README.md", "M  app.py", "?? todo.txt"]
    assert _git(caller / "vendor/library", "status", "--porcelain") == ""


def test_an_edit_inside_the_checkout_is_published_as_working_files(frozen: Frozen, tmp_path: Path) -> None:
    target = _target(frozen, tmp_path)
    before = _git_state(target)

    assert _apply(frozen, frozen.inside, target) == (["vendor/library/data.txt"], None)

    assert (target / "vendor/library/data.txt").read_text() == "candidate data\n"
    # Neither repository's HEAD or index moved; the submodule only shows a modified working file.
    assert _git_state(target) == before
    assert _git(target / "vendor/library", "status", "--porcelain").splitlines() == [" M data.txt"]
    assert _apply(frozen, frozen.inside, target) == ([], None)


def test_a_checkout_whose_files_git_did_not_list_is_not_skipped(frozen: Frozen, tmp_path: Path) -> None:
    target = _target(frozen, tmp_path)
    core = tmp_path / "core"
    shutil.copytree(frozen.core, core, symlinks=True)
    # A discovery index that records the checkout as a gitlink makes Git list
    # nothing below it, so a new file there would go unseen.
    commit = _git(target / "vendor/library", "rev-parse", "HEAD").strip()
    _git(core, "rm", "-r", "-q", "--cached", "vendor/library")
    _git(core, "update-index", "--add", "--cacheinfo", f"160000,{commit},vendor/library")
    (target / "vendor/library/extra.txt").write_text("caller file\n")

    assert not publication._matches(target, core, frozen.baseline, lambda: None)


def _replace_with_symlink(caller: Path) -> None:
    (caller / "vendor/library/data.txt").unlink()
    (caller / "vendor/library/data.txt").symlink_to("tool.sh")


def _replace_checkout_with_file(caller: Path) -> None:
    shutil.rmtree(caller / "vendor/library")
    (caller / "vendor/library").write_text("no longer a checkout\n")


def _new_repository(caller: Path) -> None:
    clone = caller / "scratch-clone"
    clone.mkdir()
    _git(clone, "init", "-q")
    (clone / "untracked.txt").write_text("appeared after the freeze\n")


_DRIFTS: dict[str, Callable[[Path], object]] = {
    "bytes-inside-checkout": lambda caller: (caller / "vendor/library/data.txt").write_text("caller edit\n"),
    "new-file-inside-checkout": lambda caller: (caller / "vendor/library/extra.txt").write_text("caller file\n"),
    "executable-bit-inside-checkout": lambda caller: (caller / "vendor/library/data.txt").chmod(0o755),
    "symlink-inside-checkout": _replace_with_symlink,
    "deleted-inside-checkout": lambda caller: (caller / "vendor/library/tool.sh").unlink(),
    "checkout-replaced-by-file": _replace_checkout_with_file,
    "bytes-outside-checkout": lambda caller: (caller / "app.py").write_text("caller edit\n"),
    "same-name-as-candidate-file": lambda caller: (caller / "NOTES.md").write_text("caller notes\n"),
    "new-repository-with-a-file": _new_repository,
}


@pytest.mark.parametrize("candidate", ["unchanged", "changed"])
@pytest.mark.parametrize("drift", list(_DRIFTS))
def test_real_drift_around_a_submodule_checkout_is_still_refused(
    frozen: Frozen, tmp_path: Path, drift: str, candidate: str
) -> None:
    target = _target(frozen, tmp_path)
    # The refusal below must come from the drift, not from the checkout itself.
    assert publication._matches(target, frozen.core, frozen.baseline, lambda: None)
    _DRIFTS[drift](target)
    notes = (target / "NOTES.md").read_text() if (target / "NOTES.md").exists() else None

    with pytest.raises(ValueError, match=_REFUSAL):
        _apply(frozen, getattr(frozen, candidate), target)

    # Nothing of the candidate was written over the caller.
    assert (target / "README.md").read_text() == "caller readme\n"
    assert ((target / "NOTES.md").read_text() if (target / "NOTES.md").exists() else None) == notes
    assert notes == ("caller notes\n" if drift == "same-name-as-candidate-file" else None)

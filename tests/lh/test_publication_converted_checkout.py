"""Publication into a caller whose checkout Git converts.

The S0 freeze stores what ``git add`` stores. A file that ``.gitattributes``
checks out with CRLF is LF in S0, so its working bytes never equal the tree
blob. Publication has to accept such a file in the form Git checks the blob
out in: the unedited checkout is not drift, and every other byte the caller's
user changed stays protected.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from jiuwenswarm.lh import publication, run_json
from jiuwenswarm.lh.publication import apply_candidate
from test_publication_submodule_checkout import _REFUSAL, Export, _export, _git, _run_lh, _unchanged

_CONVERTED = "fixtures/crlf-lines.js"
# One file in two forms: as Git checks it out, and as Git stores it.
_CHECKED_OUT = b"export const first = 1\r\nexport const second = 2\r\n"
_STORED = b"export const first = 1\nexport const second = 2\n"
# Bytes Git stores as they are: binary files and text files marked ``-text``, with either line ending.
_AS_THEY_ARE = {
    "fixtures/crlf.bin": b"\x00\x01payload\r\nmore payload\r\n\x00",
    "fixtures/lf.bin": b"\x00\x01payload\nmore payload\n\x00",
    "fixtures/as-is-crlf.txt": b"kept as it is\r\nsecond line\r\n",
    "fixtures/as-is-lf.txt": b"kept as it is\nsecond line\n",
}
_OTHER_TEXT = _CHECKED_OUT.replace(b"first = 1", b"first = 9")


def _blob(repo: Path, spec: str) -> bytes:
    return subprocess.run(["git", "cat-file", "blob", spec], cwd=repo, check=True, capture_output=True).stdout


def _caller(root: Path) -> Path:
    """A committed checkout with one file that ``.gitattributes`` checks out with CRLF."""
    caller = root / "caller"
    (caller / "fixtures").mkdir(parents=True)
    _git(caller, "init", "-q")
    (caller / ".gitattributes").write_bytes(
        b"* text=auto eol=lf\n\nfixtures/crlf-lines.js eol=crlf\nfixtures/as-is-*.txt -text\n"
        b"fixtures/two-line-link text eol=crlf\n"
    )
    (caller / "README.md").write_bytes(b"caller readme\n")
    (caller / "app.py").write_bytes(b"VALUE = 1\n")
    (caller / _CONVERTED).write_bytes(_CHECKED_OUT)
    for name, data in _AS_THEY_ARE.items():
        (caller / name).write_bytes(data)
    (caller / "fixtures/link").symlink_to("crlf-lines.js")
    # A link whose target text has a line ending, at a path whose attributes convert line endings.
    (caller / "fixtures/two-line-link").symlink_to("first\nsecond")
    _git(caller, "add", "-A")
    _git(caller, "commit", "-q", "-m", "base")
    return caller


def _document(workdir: Path) -> None:
    (workdir / "README.md").write_bytes(b"caller readme\none more line\n")


def _converted_source(workdir: Path) -> None:
    # A role edits the file as its own checkout holds it: with CRLF line endings.
    assert (workdir / _CONVERTED).read_bytes() == _CHECKED_OUT
    (workdir / _CONVERTED).write_bytes(_CHECKED_OUT + b"export const third = 3\r\n")


@dataclass(frozen=True)
class Frozen:
    caller: Path
    core: Path
    baseline: str
    unchanged: Export
    document: Export
    converted: Export


@pytest.fixture(scope="module")
def frozen(tmp_path_factory: pytest.TempPathFactory) -> Frozen:
    """One freeze of the pristine caller and three sealed exports; tests publish into copies."""
    root = tmp_path_factory.mktemp("converted-checkout")
    caller = _caller(root)
    core = run_json.prepare_arena(caller, root / "arena")
    baseline = _git(core, "rev-parse", "HEAD^{tree}").strip()
    unchanged = _export(core, root / "unchanged", _unchanged)
    document = _export(core, root / "document", _document)
    converted = _export(core, root / "converted", _converted_source)
    assert unchanged.tree == baseline and document.tree != baseline and converted.tree != baseline
    return Frozen(caller, core, baseline, unchanged, document, converted)


def _target(frozen: Frozen, tmp_path: Path) -> Path:
    target = tmp_path / "caller"
    shutil.copytree(frozen.caller, target, symlinks=True)
    return target


def _apply(frozen: Frozen, exported: Export, target: Path) -> tuple[list[str], str | None]:
    return apply_candidate(
        exported.selection, target, frozen.core, frozen.baseline, work_id=exported.work_id, deadline=None
    )


def _git_state(caller: Path) -> tuple[str, bytes]:
    return _git(caller, "rev-parse", "HEAD"), (caller / ".git/index").read_bytes()


def _stored_as_they_are(caller: Path) -> dict[str, bytes]:
    return {name: (caller / name).read_bytes() for name in _AS_THEY_ARE}


# The two attribute shapes seen in public task checkouts (line endings of detected text and of
# declared text), and the same rule declared next to the file instead of at the top.
_SHAPES: dict[str, dict[str, bytes]] = {
    "detected-text": {".gitattributes": b"* text=auto eol=lf\n\nfixtures/crlf-lines.js eol=crlf\n"},
    "declared-text": {".gitattributes": b"* text eol=lf\n*.js text eol=crlf\n"},
    "declared-in-the-subdirectory": {
        ".gitattributes": b"* text=auto eol=lf\n",
        "fixtures/.gitattributes": b"crlf-lines.js eol=crlf\n",
    },
}


@pytest.mark.parametrize("shape", list(_SHAPES))
def test_unedited_converted_checkout_matches_its_own_freeze(tmp_path: Path, shape: str) -> None:
    caller = tmp_path / "caller"
    (caller / "fixtures").mkdir(parents=True)
    _git(caller, "init", "-q")
    for name, rules in _SHAPES[shape].items():
        (caller / name).write_bytes(rules)
    (caller / "README.md").write_bytes(b"caller readme\n")
    (caller / _CONVERTED).write_bytes(_CHECKED_OUT)
    _git(caller, "add", "-A")
    _git(caller, "commit", "-q", "-m", "base")
    core = run_json.prepare_arena(caller, tmp_path / "arena")
    tree = _git(core, "rev-parse", "HEAD^{tree}").strip()

    # Two forms of one file: CRLF in the checkout, LF in the caller's HEAD and in S0.
    assert _git(caller, "ls-files", "--eol", "--", _CONVERTED).split()[:2] == ["i/lf", "w/crlf"]
    assert (caller / _CONVERTED).read_bytes() == _CHECKED_OUT
    assert _blob(caller, f"HEAD:{_CONVERTED}") == _STORED
    assert _blob(core, f"{tree}:{_CONVERTED}") == _STORED
    assert _git(caller, "status", "--porcelain") == ""
    assert publication._matches(caller, core, tree, lambda: None)
    (caller / _CONVERTED).write_bytes(_OTHER_TEXT)
    assert not publication._matches(caller, core, tree, lambda: None)


def test_lh_run_on_an_unedited_converted_checkout_reports_a_verified_no_op(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    caller = _caller(tmp_path)
    before = _git_state(caller)

    seen, finished, final = _run_lh(tmp_path, monkeypatch, caller, _unchanged)

    assert finished["apply_error"] is None
    assert finished["applied_files"] == []
    assert finished["publication"] == {"selected_tree": seen["baseline"], "has_task_changes": False}
    assert final["status"] == "completed" and final["exit_code"] == 0
    assert (caller / _CONVERTED).read_bytes() == _CHECKED_OUT
    assert _git_state(caller) == before
    assert _git(caller, "status", "--porcelain") == ""


def test_lh_run_publishes_a_document_edit_and_leaves_converted_files_as_checked_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    caller = _caller(tmp_path)
    before = _git_state(caller)

    seen, finished, final = _run_lh(tmp_path, monkeypatch, caller, _document)

    assert finished["apply_error"] is None
    assert finished["applied_files"] == ["README.md"]
    assert finished["publication"] == {"selected_tree": seen["selected"], "has_task_changes": True}
    assert final["status"] == "completed" and final["exit_code"] == 0
    assert (caller / "README.md").read_bytes() == b"caller readme\none more line\n"
    # Publication wrote the one file of the patch and nothing else.
    assert (caller / _CONVERTED).read_bytes() == _CHECKED_OUT
    assert _stored_as_they_are(caller) == _AS_THEY_ARE
    assert _git_state(caller) == before
    assert _git(caller, "status", "--porcelain").splitlines() == [" M README.md"]


def test_an_edit_of_a_converted_file_is_published_in_its_checkout_form(frozen: Frozen, tmp_path: Path) -> None:
    target = _target(frozen, tmp_path)
    before = _git_state(target)

    assert _apply(frozen, frozen.converted, target) == ([_CONVERTED], None)

    # The caller holds the new line the way Git checks this file out, and Git sees one added line.
    assert (target / _CONVERTED).read_bytes() == _CHECKED_OUT + b"export const third = 3\r\n"
    assert _git_state(target) == before
    assert _git(target, "diff", "--numstat") == f"1\t0\t{_CONVERTED}\n"
    assert _apply(frozen, frozen.converted, target) == ([], None)
    # What the caller records from here, as the hosted adapter's capture does with `git add -A`.
    _git(target, "add", "-A")
    assert _blob(target, f":{_CONVERTED}") == _STORED + b"export const third = 3\n"
    assert _git(target, "status", "--porcelain").splitlines() == [f"M  {_CONVERTED}"]


def _behind_a_symlink(caller: Path) -> None:
    # The same bytes, reachable through the name only by following a link out of the caller.
    elsewhere = caller.parent / "elsewhere.js"
    elsewhere.write_bytes(_CHECKED_OUT)
    (caller / _CONVERTED).unlink()
    (caller / _CONVERTED).symlink_to(elsewhere)


def _retargeted_symlink(caller: Path) -> None:
    # The file behind the new target holds the text of the old target, which is the link's blob.
    decoy = caller.parent / "decoy"
    decoy.write_bytes(b"crlf-lines.js")
    (caller / "fixtures/link").unlink()
    (caller / "fixtures/link").symlink_to(decoy)


def _link_target_with_crlf(caller: Path) -> None:
    # A link has no checkout form of its own: its target text is compared as it is.
    (caller / "fixtures/two-line-link").unlink()
    (caller / "fixtures/two-line-link").symlink_to("first\r\nsecond")


def _rewrite(caller: Path, name: str, old: bytes, new: bytes) -> None:
    (caller / name).write_bytes(_AS_THEY_ARE[name].replace(old, new))


def _new_repository(caller: Path) -> None:
    clone = caller / "scratch-clone"
    clone.mkdir()
    _git(clone, "init", "-q")
    (clone / "untracked.txt").write_bytes(b"appeared after the freeze\n")


_DRIFTS: dict[str, Callable[[Path], object]] = {
    "text-of-converted-file": lambda caller: (caller / _CONVERTED).write_bytes(_OTHER_TEXT),
    # Rewrites Git stores as the same blob: the bytes are neither the blob nor its checkout.
    "one-line-of-converted-file-saved-with-lf": lambda caller: (caller / _CONVERTED).write_bytes(
        _CHECKED_OUT.replace(b"\r\n", b"\n", 1)
    ),
    "ordinary-file-saved-with-crlf": lambda caller: (caller / "app.py").write_bytes(b"VALUE = 1\r\n"),
    "text-of-converted-file-saved-with-lf": lambda caller: (caller / _CONVERTED).write_bytes(
        _OTHER_TEXT.replace(b"\r\n", b"\n")
    ),
    "line-added-to-converted-file": lambda caller: (caller / _CONVERTED).write_bytes(_CHECKED_OUT + b"\r\n"),
    "executable-bit-of-converted-file": lambda caller: (caller / _CONVERTED).chmod(0o755),
    "converted-file-behind-a-symlink": _behind_a_symlink,
    "converted-file-deleted": lambda caller: (caller / _CONVERTED).unlink(),
    "symlink-retargeted-to-a-file-holding-its-old-target": _retargeted_symlink,
    "symlink-target-rewritten-with-crlf": _link_target_with_crlf,
    # Git stores these files as they are, so a line ending added or removed is a change.
    "crlf-removed-inside-binary-file": lambda caller: _rewrite(caller, "fixtures/crlf.bin", b"\r\n", b"\n"),
    "crlf-added-inside-binary-file": lambda caller: _rewrite(caller, "fixtures/lf.bin", b"\n", b"\r\n"),
    "crlf-removed-from-file-stored-as-it-is": lambda caller: _rewrite(
        caller, "fixtures/as-is-crlf.txt", b"\r\n", b"\n"
    ),
    "crlf-added-to-file-stored-as-it-is": lambda caller: _rewrite(caller, "fixtures/as-is-lf.txt", b"\n", b"\r\n"),
    "text-of-ordinary-file": lambda caller: (caller / "app.py").write_bytes(b"caller edit\n"),
    "untracked-user-file": lambda caller: (caller / "notes.txt").write_bytes(b"the user's note\n"),
    "new-repository-with-a-file": _new_repository,
}


@pytest.mark.parametrize("candidate", ["unchanged", "document", "converted"])
@pytest.mark.parametrize("drift", list(_DRIFTS))
def test_real_drift_in_a_converted_checkout_is_still_refused(
    frozen: Frozen, tmp_path: Path, drift: str, candidate: str
) -> None:
    target = _target(frozen, tmp_path)
    # The refusal below must come from the drift, not from the converted file itself.
    assert publication._matches(target, frozen.core, frozen.baseline, lambda: None)
    _DRIFTS[drift](target)
    drifted = None if drift.startswith("converted-file-") else (target / _CONVERTED).read_bytes()
    ordinary = (target / "app.py").read_bytes()

    with pytest.raises(ValueError, match=_REFUSAL):
        _apply(frozen, getattr(frozen, candidate), target)

    # Nothing of the candidate was written over the caller, also when it edits the drifted file.
    assert (target / "README.md").read_bytes() == b"caller readme\n"
    assert (target / "app.py").read_bytes() == ordinary
    if drifted is not None:
        assert (target / _CONVERTED).read_bytes() == drifted


def test_a_converted_file_held_in_its_stored_form_is_left_alone_by_an_edit_elsewhere(
    frozen: Frozen, tmp_path: Path
) -> None:
    # The blob bytes themselves stay an accepted form of the file, as they always were.
    target = _target(frozen, tmp_path)
    (target / _CONVERTED).write_bytes(_STORED)

    assert _apply(frozen, frozen.document, target) == (["README.md"], None)

    assert (target / _CONVERTED).read_bytes() == _STORED
    assert (target / "README.md").read_bytes() == b"caller readme\none more line\n"


def test_an_edit_of_a_converted_file_held_in_its_stored_form_is_written_in_the_checkout_form(
    frozen: Frozen, tmp_path: Path
) -> None:
    target = _target(frozen, tmp_path)
    (target / _CONVERTED).write_bytes(_STORED)

    assert _apply(frozen, frozen.converted, target) == ([_CONVERTED], None)

    # Git writes the patched file the way its attributes check it out; no text of the file is lost.
    assert (target / _CONVERTED).read_bytes() == _CHECKED_OUT + b"export const third = 3\r\n"
    _git(target, "add", "-A")
    assert _blob(target, f":{_CONVERTED}") == _STORED + b"export const third = 3\n"
    assert _git(target, "diff", "--cached", "--numstat") == f"1\t0\t{_CONVERTED}\n"


_FILTER_PROGRAM = """
import os, sys
operation = sys.argv[1]
data = sys.stdin.buffer.read()
header = b"# checked out by the filter\\n"
if operation == "clean":
    lines = data.splitlines(keepends=True)
    data = b"".join(line for line in lines if line != header and not line.startswith(b"# local:"))
else:
    data = header + data
with open(os.environ["FILTER_CALLS"], "a") as log:
    log.write(operation + "\\n")
sys.stdout.buffer.write(data)
"""
_FILTERED_CHECKOUT = b"# checked out by the filter\nkey = 1\n"


@dataclass(frozen=True)
class Filtered:
    caller: Path
    core: Path
    tree: str
    exported: Export
    calls: Path


def _filtered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Filtered:
    """A caller with one file behind a filter driver, frozen, and a sealed edit of that file."""
    home = tmp_path / "home"
    home.mkdir()
    program = tmp_path / "filter.py"
    program.write_text(_FILTER_PROGRAM)
    command = f"{shlex.quote(sys.executable)} {shlex.quote(str(program))}"
    (home / ".gitconfig").write_text(
        f'[filter "tagged"]\n\tclean = {command} clean\n\tsmudge = {command} smudge\n\trequired = true\n'
    )
    calls = tmp_path / "filter-calls"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("FILTER_CALLS", str(calls))
    caller = tmp_path / "caller"
    caller.mkdir()
    _git(caller, "init", "-q")
    (caller / ".gitattributes").write_bytes(b"*.cfg filter=tagged\n")
    (caller / "README.md").write_bytes(b"caller readme\n")
    (caller / "settings.cfg").write_bytes(_FILTERED_CHECKOUT)
    _git(caller, "add", "-A")
    _git(caller, "commit", "-q", "-m", "base")
    core = run_json.prepare_arena(caller, tmp_path / "arena")
    tree = _git(core, "rev-parse", "HEAD^{tree}").strip()
    assert _blob(core, f"{tree}:settings.cfg") == b"key = 1\n"

    def edit(workdir: Path) -> None:
        (workdir / "settings.cfg").write_bytes(_FILTERED_CHECKOUT + b"other = 2\n")

    return Filtered(caller, core, tree, _export(core, tmp_path / "exported", edit), calls)


_POSIX_FILTER = pytest.mark.skipif(os.name == "nt", reason="the filter command is written for a POSIX shell")


@_POSIX_FILTER
def test_an_edit_of_a_file_behind_a_filter_is_published_in_its_checkout_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _filtered(tmp_path, monkeypatch)

    # The checkout itself is no drift, and comparing it hands no working file to the clean filter.
    case.calls.write_text("")
    assert case.caller.joinpath("settings.cfg").read_bytes() == _FILTERED_CHECKOUT
    assert publication._matches(case.caller, case.core, case.tree, lambda: None)
    assert "clean" not in case.calls.read_text().split()

    published = apply_candidate(
        case.exported.selection, case.caller, case.core, case.tree, work_id=case.exported.work_id, deadline=None
    )

    assert published == (["settings.cfg"], None)
    assert case.caller.joinpath("settings.cfg").read_bytes() == _FILTERED_CHECKOUT + b"other = 2\n"
    assert _git(case.caller, "diff", "--numstat") == "1\t0\tsettings.cfg\n"


@_POSIX_FILTER
def test_content_a_clean_filter_would_drop_is_still_drift(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case = _filtered(tmp_path, monkeypatch)
    # A line the user keeps in the working file only: Git would store the same blob for the file.
    kept_locally = b"# local: a note the user keeps out of commits\n" + _FILTERED_CHECKOUT
    case.caller.joinpath("settings.cfg").write_bytes(kept_locally)
    assert _git(case.caller, "diff", "--numstat") == ""

    assert not publication._matches(case.caller, case.core, case.tree, lambda: None)
    with pytest.raises(ValueError, match=_REFUSAL):
        apply_candidate(
            case.exported.selection, case.caller, case.core, case.tree, work_id=case.exported.work_id, deadline=None
        )

    assert case.caller.joinpath("settings.cfg").read_bytes() == kept_locally


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot create these file names")
def test_converted_files_with_unusual_names_are_compared(tmp_path: Path) -> None:
    names = [
        "with space.js",
        "café.js",
        'quote".js',
        '"leading-quote.js',
        "back\\slash.js",
        "tab\tname.js",
        "line\nbreak.js",
        "-dash.js",
    ]
    caller = tmp_path / "caller"
    (caller / "odd").mkdir(parents=True)
    _git(caller, "init", "-q")
    (caller / ".gitattributes").write_bytes(b"odd/* eol=crlf\n")
    for name in names:
        (caller / "odd" / name).write_bytes(_CHECKED_OUT)
    _git(caller, "add", "-A")
    _git(caller, "commit", "-q", "-m", "base")
    core = run_json.prepare_arena(caller, tmp_path / "arena")
    tree = _git(core, "rev-parse", "HEAD^{tree}").strip()

    assert publication._matches(caller, core, tree, lambda: None)
    # Each name is compared for itself: a changed line in any one of them is seen.
    for name in names:
        (caller / "odd" / name).write_bytes(_OTHER_TEXT)
        assert not publication._matches(caller, core, tree, lambda: None), name
        (caller / "odd" / name).write_bytes(_CHECKED_OUT)
    assert publication._matches(caller, core, tree, lambda: None)


def test_a_converted_file_inside_a_submodule_checkout_is_compared_in_its_checkout_form(tmp_path: Path) -> None:
    library = tmp_path / "library-origin"
    library.mkdir()
    _git(library, "init", "-q")
    (library / ".gitattributes").write_bytes(b"*.js eol=crlf\n")
    (library / "lines.js").write_bytes(_CHECKED_OUT)
    _git(library, "add", "-A")
    _git(library, "commit", "-q", "-m", "library")
    caller = tmp_path / "caller"
    caller.mkdir()
    _git(caller, "init", "-q")
    (caller / "README.md").write_bytes(b"caller readme\n")
    _git(caller, "add", "-A")
    _git(caller, "submodule", "add", "-q", str(library), "vendor/library")
    _git(caller, "commit", "-q", "-m", "base")
    core = run_json.prepare_arena(caller, tmp_path / "arena")
    tree = _git(core, "rev-parse", "HEAD^{tree}").strip()

    # The gitlink of the caller index and the converted file below it, in one checkout.
    assert (caller / "vendor/library/lines.js").read_bytes() == _CHECKED_OUT
    assert _blob(core, f"{tree}:vendor/library/lines.js") == _STORED
    assert publication._matches(caller, core, tree, lambda: None)
    (caller / "vendor/library/lines.js").write_bytes(_OTHER_TEXT)
    assert not publication._matches(caller, core, tree, lambda: None)

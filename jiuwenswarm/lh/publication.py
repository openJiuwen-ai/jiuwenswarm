"""Publish a sealed Core export into the caller's workspace without touching its Git index."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from threading import Event

from jiuwenswarm.pact_core._runtime_serialization import decode
from jiuwenswarm.pact_core.runtime.export import ExportReceipt, verify_export
from jiuwenswarm.pact_core.runtime.types import AcceptanceReceipt, CandidateRef

_MAX_REPORTED_PATHS = 20
_READ_TIMEOUT = 30.0
_GITLINK = b"160000"


def git_env() -> dict[str, str]:
    return {
        **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_NO_REPLACE_OBJECTS": "1",
    }


def _git(
    core: Path, live: Path, *args: str, data: bytes | None = None, remaining: Callable[[], float | None]
) -> bytes:
    # The caller can be a subdirectory, an ordinary directory, or a dirty checkout.
    return subprocess.run(
        ["git", f"--git-dir={core / '.git'}", f"--work-tree={live}", *args],
        cwd=live,
        env=git_env(),
        input=data,
        stdin=subprocess.DEVNULL if data is None else None,
        capture_output=True,
        check=True,
        timeout=remaining(),
    ).stdout


def caller_index(
    live: Path,
    *,
    ignored_only: bool = False,
    remaining: Callable[[], float | None] = lambda: None,
) -> list[tuple[bytes, bytes]]:
    """List ``(mode, path)`` of the caller index for discovery, including force-added ignored files."""
    options = dict(cwd=live, env={**git_env(), "LC_ALL": "C"}, stdin=subprocess.DEVNULL, capture_output=True)
    probe = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"], **options, check=False, timeout=remaining()
    )
    if probe.stdout.strip() != b"true":
        if probe.returncode and b"not a git repository" not in probe.stderr.lower():
            raise ValueError("cannot inspect caller repository")
        return []
    flags = ["--ignored", "--exclude-standard"] if ignored_only else []
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--stage", *flags, "-z", "--", "."],
        **options,
        check=True,
        timeout=remaining(),
    )
    entries = []
    for entry in result.stdout.split(b"\0")[:-1]:
        metadata, name = entry.split(b"\t", 1)
        entries.append((metadata.split(b" ", 1)[0], name))
    return entries


def caller_tracked(
    live: Path,
    *,
    ignored_only: bool = False,
    remaining: Callable[[], float | None] = lambda: None,
) -> list[bytes]:
    """List the caller index for discovery, including force-added ignored files."""
    return [name for _, name in caller_index(live, ignored_only=ignored_only, remaining=remaining)]


def _open_blob(path: str, flags: int) -> int:
    return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))


def _checked_out_as(
    live: Path,
    core: Path,
    name: bytes,
    oid: bytes,
    working: str,
    remaining: Callable[[], float | None],
) -> bool:
    """Tell whether a working file holds the bytes Git checks this blob out as.

    Git converts some files between the object store and the working tree, for
    example one that ``.gitattributes`` checks out with CRLF, so an unedited
    checkout of such a file never has the bytes of its blob. Git converts the
    blob here; the caller's file is not handed to Git or to a filter program.

    Args:
        live: The caller workspace, whose attributes decide the conversion.
        core: The private repository that holds the blob.
        name: Path of the file below the workspace.
        oid: Id of the blob the tree records for that path.
        working: Blob id of the working bytes as they are.
        remaining: Returns the timeout for the next step.

    Returns:
        True when the working bytes are exactly the checkout of the blob.
    """
    data = _git(
        core,
        live,
        "cat-file",
        "--filters",
        f"--path={os.fsdecode(name)}",
        oid.decode("ascii"),
        remaining=remaining,
    )
    digest = hashlib.new("sha1" if len(oid) == 40 else "sha256", f"blob {len(data)}\0".encode() + data)
    return digest.hexdigest() == working


def _matches(live: Path, core: Path, tree: str, remaining: Callable[[], float | None]) -> bool:
    expected = {}
    for entry in _git(core, core, "ls-tree", "-rz", tree, remaining=remaining).split(b"\0")[:-1]:
        metadata, name = entry.split(b"\t", 1)
        mode, kind, oid = metadata.split()
        if kind != b"blob":
            return False
        expected[name] = mode, oid

    # Use indexes only for discovery. Read all expected files even if
    # newly ignored. The S0 copy explicitly excludes .pact control directories.
    visible = _git(core, live, "ls-files", "--cached", "--others", "--exclude-standard", "-z", remaining=remaining)
    listed = set(visible.split(b"\0")[:-1])
    tracked = caller_index(live, remaining=remaining)
    gitlinks = {name for mode, name in tracked if mode == _GITLINK}
    names = listed | expected.keys() | {name for _, name in tracked}
    for name in names:
        remaining()
        relative = Path(os.fsdecode(name))
        if ".pact" in relative.parts:
            continue
        path = live / relative
        if path.parent.resolve() != path.parent:
            # The baseline index can still list descendants of a directory that
            # the accepted tree replaced with a symlink. Never follow that link.
            if name not in expected and any(
                expected.get(os.fsencode(parent), (None,))[0] == b"120000" for parent in relative.parents
            ):
                continue
            return False
        try:
            info = path.lstat()
        except (FileNotFoundError, NotADirectoryError):
            if name in expected:
                return False
            continue
        if name not in expected:
            # The S0 copy records a submodule checkout as the files in it; the
            # caller index names the checkout with one gitlink, which is no
            # file. Skip that name only when Git compared the files below it
            # and did not report the directory itself.
            if stat.S_ISDIR(info.st_mode) and (
                not os.path.lexists(path / ".git")
                or (name in gitlinks and name not in listed and name + b"/" not in listed)
            ):
                continue
            return False
        mode, oid = expected[name]
        if stat.S_ISLNK(info.st_mode) and mode == b"120000":
            data = os.fsencode(os.readlink(path))
            digest = hashlib.new("sha1" if len(oid) == 40 else "sha256", f"blob {len(data)}\0".encode() + data)
        elif stat.S_ISREG(info.st_mode) and mode == (b"100755" if info.st_mode & stat.S_IXUSR else b"100644"):
            digest = hashlib.new("sha1" if len(oid) == 40 else "sha256", f"blob {info.st_size}\0".encode())
            with open(path, "rb", opener=_open_blob) as stream:
                if not os.path.samestat(info, os.fstat(stream.fileno())):
                    return False
                while chunk := stream.read(1024 * 1024):
                    remaining()
                    digest.update(chunk)
        else:
            return False
        current = path.lstat()
        if (
            not os.path.samestat(info, current)
            or info.st_ctime_ns != current.st_ctime_ns
            or info.st_mode != current.st_mode
        ):
            return False
        if digest.hexdigest().encode() != oid:
            # The tree holds what `git add` stored. A file Git converts on the
            # way out is accepted in exactly one more form: its checkout.
            if not stat.S_ISREG(info.st_mode) or not _checked_out_as(
                live, core, name, oid, digest.hexdigest(), remaining
            ):
                return False
    remaining()
    return True


def _path_summary(changed: list[bytes]) -> tuple[str, int]:
    """Describe affected paths within a bounded length while keeping the total."""
    total = len(changed)
    shown = [os.fsdecode(name) for name in changed[:_MAX_REPORTED_PATHS]]
    suffix = f"{total} total" if total <= len(shown) else f"{total} total, showing {len(shown)}"
    return f"{suffix}: {', '.join(shown) or '(none)'}", total


class PublicationWriteError(RuntimeError):
    """The caller worktree may have changed and could not be verified.

    ``stage == "apply"`` means the write may only be partial.
    ``stage == "verify"`` means git apply returned but final verification failed.
    The caller's Git index and HEAD are never modified by publication.
    """

    def __init__(self, stage: str, changed: list[bytes], cause: BaseException) -> None:
        paths, total = _path_summary(changed)
        if stage == "apply":
            summary = "git apply did not complete; the working tree may be partially updated"
        else:
            summary = "git apply completed but the published tree could not be verified"
        super().__init__(
            f"{summary} (the caller's Git index and HEAD were not modified). "
            f"Affected paths ({paths}). Cause: {type(cause).__name__}: {cause}"
        )
        self.stage = stage
        self.changed_paths = tuple(os.fsdecode(name) for name in changed[:_MAX_REPORTED_PATHS])
        self.changed_total = total
        self.write_completed = stage == "verify"


def _remaining(
    limit: float | None,
    cancelled: Event | None,
    message: str,
    *,
    cap: float | None = _READ_TIMEOUT,
) -> float | None:
    """Return the next timeout, preferring cancellation over deadline expiry."""
    if cancelled is not None and cancelled.is_set():
        raise asyncio.CancelledError()
    if limit is None:
        return None
    left = limit - time.time()
    if left <= 0:
        raise TimeoutError(message)
    return left if cap is None else min(left, cap)


def _cancelled_note(changed: list[bytes], *, completed: bool) -> str:
    paths, _ = _path_summary(changed)
    if completed:
        state = (
            "publication was cancelled after git apply completed but the published tree "
            "could not be verified"
        )
    else:
        state = (
            "publication was cancelled after git apply began but before it completed; "
            "the working tree may be partially updated"
        )
    return f"{state} (the caller's Git index and HEAD were not modified). Affected paths ({paths})."


def _record_publication(evidence: dict[str, object] | None, tree: str, baseline: str) -> None:
    """Publish evidence only after the caller tree matched the selected tree."""
    if evidence is not None:
        evidence.update({"selected_tree": tree, "has_task_changes": tree != baseline})


def apply_candidate(
    selection: Path,
    live: Path,
    core: Path,
    baseline: str,
    *,
    work_id: str,
    deadline: float | None,
    cancelled: Event | None = None,
    hard_deadline: float | None = None,
    publication_evidence: dict[str, object] | None = None,
) -> tuple[list[str], str | None]:
    """Return changed paths and, for accepted work, the verified caller tree.

    ``deadline`` is the model budget for accepted work and is intentionally
    ignored for partial exports. ``hard_deadline`` always applies. When both
    apply, the earlier one wins. Cancellation always wins over a deadline.
    ``publication_evidence`` is filled only after the caller tree is verified.
    """

    core = core.resolve(strict=True)
    report = json.loads(selection.read_bytes())
    if not isinstance(report, dict):
        raise ValueError("selection must be a Core report")
    receipt = decode(ExportReceipt, report["export"])
    candidate = receipt.candidate
    if (
        receipt.source_workspace != core
        or receipt.source_basis.get("workspace_tree") != baseline
        or receipt.work_id != work_id
        or report.get("work_id") != work_id
        or candidate.work_id != work_id
        or decode(CandidateRef, report["candidate"]) != candidate
        or report.get("internal_accepted") is not receipt.accepted
    ):
        raise ValueError("selection does not bind this Work, baseline and exported candidate")

    model_deadline = deadline if receipt.accepted else None
    if hard_deadline is not None and (model_deadline is None or hard_deadline <= model_deadline):
        limit = hard_deadline
        limit_message = "candidate publication exceeded its hard deadline"
    else:
        limit = model_deadline
        limit_message = "accepted candidate publication exceeded its deadline"

    def remaining(cap: float | None = _READ_TIMEOUT) -> float | None:
        return _remaining(limit, cancelled, limit_message, cap=cap)

    remaining()
    payload = verify_export(receipt)
    if payload.get("candidate_artifact") != str(candidate.artifact):
        raise ValueError("export refers to a different candidate artifact")
    if receipt.accepted:
        acceptance = decode(AcceptanceReceipt, report.get("acceptance"))
        if acceptance.work_id != work_id or acceptance.candidate != candidate:
            raise ValueError("acceptance refers to a different candidate")
    if report.get("delivered") or report.get("delivery") is not None:
        delivery = report.get("delivery") or {}
        if (
            not isinstance(delivery, dict)
            or not receipt.accepted
            or report.get("delivered") is not True
            or delivery.get("checkpoint") != candidate.checkpoint
            or delivery.get("status") not in {"applied", "no_changes"}
        ):
            raise ValueError("delivery does not bind the accepted checkpoint")
    tree = (
        _git(
            core,
            core,
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{candidate.checkpoint}^{{tree}}",
            remaining=remaining,
        )
        .decode("ascii")
        .strip()
    )
    if tree != candidate.tree:
        raise ValueError("exported checkpoint tree differs from the selected tree")

    target_kind = "accepted candidate" if receipt.accepted else "selected candidate"
    if baseline == tree:
        # No-op exports need a single full check; there is no second tree state.
        if not _matches(live, core, tree, remaining):
            raise ValueError(f"caller workspace differs from both S0 and the {target_kind}")
        _record_publication(publication_evidence, tree, baseline)
        return [], tree if receipt.accepted else None
    if not _matches(live, core, baseline, remaining):
        if not _matches(live, core, tree, remaining):
            raise ValueError(f"caller workspace differs from both S0 and the {target_kind}")
        _record_publication(publication_evidence, tree, baseline)
        return [], tree if receipt.accepted else None

    patch = receipt.patch.read_bytes()
    if hashlib.sha256(patch).hexdigest() != receipt.artifact_hashes["candidate.patch"]:
        raise ValueError("candidate patch changed after export verification")
    if not patch:
        raise ValueError("candidate patch is empty but exported trees differ")
    names = _git(core, core, "diff", "--name-only", "--no-renames", "-z", baseline, tree, remaining=remaining)
    changed = names.split(b"\0")[:-1]

    apply_started = False
    apply_completed = False
    try:
        _git(
            core,
            live,
            "apply",
            "--check",
            "--binary",
            "--whitespace=nowarn",
            "-",
            data=patch,
            remaining=remaining,
        )
        # Sample the real budget once, immediately before the only writing step.
        write_timeout = remaining(cap=None)
        apply_started = True
        _git(
            core,
            live,
            "apply",
            "--binary",
            "--whitespace=nowarn",
            "-",
            data=patch,
            remaining=lambda: write_timeout,
        )
        apply_completed = True
        remaining()
        if not _matches(live, core, tree, remaining):
            raise ValueError(f"published workspace differs from the {target_kind}")
    except asyncio.CancelledError as exc:
        if apply_started:
            add_note = getattr(exc, "add_note", None)
            if add_note is not None:
                add_note(_cancelled_note(changed, completed=apply_completed))
        raise
    except Exception as exc:
        if apply_started:
            raise PublicationWriteError("verify" if apply_completed else "apply", changed, exc) from exc
        raise
    _record_publication(publication_evidence, tree, baseline)
    return [os.fsdecode(name) for name in changed], tree if receipt.accepted else None

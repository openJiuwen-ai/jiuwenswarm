# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Deployment-wide, in-place publication of the JEV consultation skill."""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import TYPE_CHECKING, Any

from filelock import FileLock
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.moa.builtin_skills import get_builtin_skill_dir
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.common.utils import get_user_workspace_dir

if TYPE_CHECKING:
    from openjiuwen.core.session.agent import Session
    from openjiuwen.harness.moa.skillopt import PolicyEdit

SKILL_NAME = "consult-reference-models"
SKILL_FILE = "SKILL.md"
_STATE_SCHEMA = 2
_LEGACY_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")


def skill_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _atomic_text(
    path: Path, value: str, *,
    mode: int | None = None,
    owner: tuple[int, int] | None = None,
    before_replace: Callable[[], bool] | None = None,
) -> bool:
    with tempfile.TemporaryDirectory(prefix=".moa-", dir=path.parent) as temporary_directory:
        temporary = Path(temporary_directory) / path.name
        temporary.touch(mode=0o600, exist_ok=False)
        with temporary.open("wb") as stream:
            stream.write(value.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        if owner is not None and hasattr(os, "chown"):
            staged = temporary.stat()
            if (staged.st_uid, staged.st_gid) != owner:
                os.chown(temporary, *owner)
        if mode is not None:
            os.chmod(temporary, mode)
        if before_replace is not None and not before_replace():
            return False
        os.replace(temporary, path)
        return True


def _read_policy_file(path: Path, *, bounded: bool = True) -> str:
    from openjiuwen.harness.moa.skillopt import MAX_SKILL_BYTES

    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        raise ValueError("Invalid consultation policy file")
    with path.open("rb") as stream:
        data = stream.read(2 * MAX_SKILL_BYTES + 1) if bounded else stream.read()
    if bounded and len(data) > 2 * MAX_SKILL_BYTES:
        raise ValueError("Consultation skill is too large")
    # The old registry hashed the universal-newline view returned by read_text().
    return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def legacy_policy_root() -> Path:
    return Path.home() / ".jiuwenswarm-moa-skillopt" / "versions" / SKILL_NAME


def is_legacy_policy_directory(directory: Path) -> bool:
    directory = directory.resolve()
    if directory == get_builtin_skill_dir(SKILL_NAME).resolve():
        return True
    return (
        directory.name == SKILL_NAME
        and directory.parent.parent == legacy_policy_root().resolve()
        and _LEGACY_VERSION.fullmatch(directory.parent.name) is not None
    )


class PolicyBaselineRail(DeepAgentRail):
    """Rebind a persisted consultation entry before the native MoA rail validates it."""

    inherit_to_subagents = False
    priority = 20

    def __init__(self, skill_dir: Path) -> None:
        super().__init__()
        self._skill_dir = skill_dir

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        self._migrate_skill_baseline(ctx.session)

    def _migrate_skill_baseline(self, session: Session | None) -> None:
        if session is None:
            return
        state = session.get_state("skill_use")
        if not isinstance(state, dict) or state.get("schema_version") != 1:
            return
        baseline = state.get("baseline_skills")
        if not isinstance(baseline, list):
            return
        for index, entry in enumerate(baseline):
            if not isinstance(entry, dict) or entry.get("name") != SKILL_NAME:
                continue
            directory = entry.get("directory")
            if isinstance(directory, str) and is_legacy_policy_directory(Path(directory)):
                updated = list(baseline)
                updated[index] = {**entry, "directory": str(self._skill_dir)}
                session.update_state({"skill_use": {**state, "baseline_skills": updated}})
                return


class ConsultationPolicyStore:
    """The active file is the only source read by product sessions."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root if root is not None else get_user_workspace_dir() / "moa"
        self.directory = self.root / SKILL_NAME
        self.path = self.directory / SKILL_FILE
        self._archive = self.root / "versions"
        self._lock = FileLock(str(self.root / ".publish.lock"), timeout=10)
        self._state = self.root / "publication.json"
        self._pending = self.root / "publication.pending.json"

    def initialize(self) -> Path:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self._lock:
            self.directory.mkdir(exist_ok=True)
            if self.directory.is_symlink():
                raise ValueError("Consultation policy directory is a symlink")
            if self._pending.exists():
                try:
                    self._recover_publication()
                except (OSError, ValueError):
                    if not self.path.is_file():
                        raise
            if not self.path.exists() and not self.path.is_symlink() and self._read_state() is None:
                builtin = _read_policy_file(get_builtin_skill_dir(SKILL_NAME) / SKILL_FILE)
                self._replace(None, builtin, revision=1, previous=None)
        return self.directory.resolve()

    def read(self) -> str:
        return _read_policy_file(self.path)

    def _read_state(self) -> dict[str, Any] | None:
        if not self._state.exists():
            return None
        state = json.loads(self._state.read_text(encoding="utf-8"))
        return state if state.get("schema") == _STATE_SCHEMA else None

    def revision_hint(self) -> int | None:
        """Read the committed revision, or zero for an existing untracked Skill."""
        state = self._read_state()
        if state is not None:
            return state["revision"]
        return 0 if self.path.is_file() else None

    def snapshot(self, expected_revision: int | None = None) -> tuple[int, str] | None:
        """Read the active base, adopting a direct edit before optimization starts."""
        with self._lock:
            self._recover_publication()
            if expected_revision is not None and self.revision_hint() != expected_revision:
                return None
            state, content = self._snapshot()
            return state["revision"], content

    def _snapshot(self, *, bounded: bool = True) -> tuple[dict[str, Any], str]:
        state = self._read_state()
        content = _read_policy_file(self.path, bounded=bounded)
        digest = self._archive_policy(content)
        if state is not None and state["current"] == digest:
            return state, content
        previous = self._known_previous(state) if state is not None else None
        revision = state["revision"] + 1 if state is not None else 1
        adopted = self._publication(revision, digest, previous)
        _atomic_text(self._state, json.dumps(adopted))
        return adopted, content

    def _known_previous(self, state: dict[str, Any]) -> str | None:
        current = state["current"]
        if isinstance(current, str) and _DIGEST.fullmatch(current) and (self._archive / (current + ".md")).is_file():
            return current
        return state.get("previous")

    def publish(self, revision: int, edit: PolicyEdit) -> bool:
        from openjiuwen.harness.moa.skillopt import apply_policy_edit

        edit.validate()
        with self._lock:
            self._recover_publication()
            state, current = self._snapshot()
            if revision != state["revision"]:
                return False
            candidate = apply_policy_edit(current, edit)
            if candidate == current:
                return False
            return self._replace(current, candidate, revision=revision + 1, previous=state["current"])

    def import_approved(self, source: Path) -> None:
        """Import an administrator-reviewed policy at the existing serving path."""
        from openjiuwen.harness.moa.skillopt import validate_consultation_skill

        candidate = _read_policy_file(source)
        validate_consultation_skill(candidate)
        self.initialize()
        with self._lock:
            self._recover_publication()
            state, current = self._snapshot()
            if candidate != current:
                self._replace(current, candidate, revision=state["revision"] + 1, previous=state["current"])

    def rollback(self) -> bool:
        with self._lock:
            self._recover_publication(bounded=False)
            if not self.path.is_file():
                return False
            state, current = self._snapshot(bounded=False)
            if state["previous"] is None:
                return False
            previous = self._read_archived(state["previous"])
            return self._replace(
                current, previous, revision=state["revision"] + 1, previous=state["current"], bounded=False,
            )

    def _read_archived(self, digest: str) -> str:
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise ValueError("Invalid archived consultation policy hash")
        content = _read_policy_file(self._archive / (digest + ".md"), bounded=False)
        if skill_hash(content) != digest:
            raise ValueError("Archived consultation policy hash mismatch")
        return content

    def _archive_policy(self, content: str) -> str:
        self._archive.mkdir(mode=0o700, exist_ok=True)
        digest = skill_hash(content)
        archive = self._archive / (digest + ".md")
        if archive.exists():
            self._read_archived(digest)
        else:
            _atomic_text(archive, content)
        return digest

    @staticmethod
    def _publication(revision: int, digest: str, previous: str | None) -> dict[str, Any]:
        return {"schema": _STATE_SCHEMA, "revision": revision, "current": digest, "previous": previous}

    def _replace(
        self, current: str | None, candidate: str, *, revision: int, previous: str | None, bounded: bool = True,
    ) -> bool:
        metadata = self.path.stat() if current is not None else None
        mode = stat.S_IMODE(metadata.st_mode) if metadata is not None else 0o644
        owner = (metadata.st_uid, metadata.st_gid) if metadata is not None else None

        def still_current() -> bool:
            if current is None:
                return not self.path.exists() and not self.path.is_symlink()
            try:
                current_text = _read_policy_file(self.path, bounded=bounded)
                latest = self.path.stat()
                return (current_text == current and stat.S_IMODE(latest.st_mode) == mode
                        and (latest.st_uid, latest.st_gid) == owner)
            except (OSError, ValueError):
                return False

        pending = self._publication(revision, skill_hash(candidate), previous)
        pending["base"] = skill_hash(current) if current is not None else None
        transaction = json.dumps(pending)
        _atomic_text(self._pending, transaction)
        if not _atomic_text(self.path, candidate, mode=mode, owner=owner, before_replace=still_current):
            self._pending.unlink()
            return False
        self._archive_policy(candidate)
        _atomic_text(self._state, transaction)
        self._pending.unlink()
        return True

    def _recover_publication(self, *, bounded: bool = True) -> None:
        if not self._pending.exists():
            return
        transaction = self._pending.read_text(encoding="utf-8")
        pending = json.loads(transaction)
        content = _read_policy_file(self.path, bounded=bounded) if self.path.exists() else None
        active_hash = skill_hash(content) if content is not None else None
        if content is not None and active_hash == pending["current"]:
            self._archive_policy(content)
            _atomic_text(self._state, transaction)
        elif content is not None and active_hash != pending.get("base", pending.get("previous")):
            # An ordinary edit landed during the transaction. Preserve the serving file,
            # including when recovery already recorded that edit before a second restart.
            state = self._read_state()
            if (state is None or state["current"] != active_hash or state["revision"] <= pending["revision"]):
                previous = self._known_previous(state) if state is not None else pending.get("previous")
                revision = max(pending["revision"], state["revision"] if state is not None else 0) + 1
                adopted = self._publication(revision, self._archive_policy(content), previous)
                _atomic_text(self._state, json.dumps(adopted))
        self._pending.unlink()

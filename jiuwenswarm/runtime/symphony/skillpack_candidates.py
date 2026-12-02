"""Host-owned evidence scope and confirmation snapshots for SkillPack creation."""

from __future__ import annotations

from copy import deepcopy
from collections.abc import Callable
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any

from filelock import FileLock
from openjiuwen.symphony.flow import FlowStore, RecipeEvidence

from jiuwenswarm.server.runtime.skill.skillpack import SkillPackDefinition, load_skillpack
from jiuwenswarm.server.runtime.skill.skill_type import resolve_skillpack_member_type


def trusted_session_user(session_id: str) -> str:
    """Read owner identity from Host routing or pinned session metadata."""
    from jiuwenswarm.agents.harness.common.tools.session_messaging_toolkit import current_session_messaging_route
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    route = current_session_messaging_route()
    if route is not None and route.session_id == session_id and route.user_id:
        return route.user_id
    metadata = get_session_metadata(session_id, enable_writeback=False)
    return str(metadata.get("user_id") or "") if isinstance(metadata, dict) else ""


def _local_web_workspace(session_id: str) -> str:
    """Resolve an anonymous desktop session only inside its personal Host root."""
    from jiuwenswarm.common.agentos_runtime import is_agentos_runtime
    from jiuwenswarm.common.utils import get_agent_root_dir, get_agent_sessions_dir, get_user_workspace_dir
    from jiuwenswarm.enterprise.edition import is_enterprise
    from jiuwenswarm.server.runtime.session import lifecycle

    if is_enterprise() or is_agentos_runtime():
        return ""
    try:
        lifecycle.validate_id(session_id)
        root = (get_user_workspace_dir() / "agent").resolve()
        if get_agent_root_dir().resolve() != root or get_agent_sessions_dir().resolve() != root / "sessions":
            return ""
        session_dir = lifecycle.resolve_session(session_id)
        if session_dir.resolve().parent not in {root / "sessions", root / "sessions_archived"}:
            return ""
        metadata_file = session_dir / "metadata.json"
        if metadata_file.is_symlink() or metadata_file.resolve().parent != session_dir.resolve():
            return ""
        metadata = lifecycle.raw_metadata(session_id)
    except (OSError, ValueError, lifecycle.LifecycleError):
        return ""
    if (
        metadata.get("session_id") != session_id
        or metadata.get("channel_id") != "web"
        or metadata.get("user_id") != ""
    ):
        return ""
    return hashlib.sha256(f"personal-web-v1:{root}".encode()).hexdigest()


def _is_personal_flow(flow_root: Path | None) -> bool:
    """Legacy anonymous traces have no origin binding outside managed storage."""
    from jiuwenswarm.common.utils import get_user_workspace_dir

    if flow_root is None:
        return False
    expected = (get_user_workspace_dir() / "agent").resolve() / "workspace" / "symphony" / "runtime" / "flow"
    return flow_root.resolve() == expected


def member_snapshot(skills_root: Path, members: list[str], disabled: list[str]) -> dict[str, str]:
    """Hash ordinary, enabled member content without following any symlink."""
    snapshots: dict[str, str] = {}
    for name in members:
        if not name or name in {".", ".."} or any(char in name for char in "/\\:"):
            raise ValueError("invalid_member")
        directory = skills_root / name
        if directory.is_symlink() or directory.resolve().parent != skills_root.resolve():
            raise ValueError("invalid_member_path")
        if resolve_skillpack_member_type(directory) != "skill":
            raise ValueError("non_ordinary_member")
        if name in disabled:
            raise ValueError("member_disabled")
        digest = hashlib.sha256()
        for path in sorted(directory.rglob("*")):
            relative = path.relative_to(directory)
            if relative.parts[0] in {".archive", ".git"}:
                continue
            if path.is_symlink():
                raise ValueError("member_symlink")
            if path.is_file():
                digest.update(relative.as_posix().encode())
                digest.update(b"\0")
                digest.update(hashlib.sha256(path.read_bytes()).digest())
        snapshots[name] = digest.hexdigest()
    return snapshots


def annotate_member_types(execution: dict[str, Any], skills_root: Path) -> dict[str, Any]:
    """Add server-resolved member types to a detached real execution graph."""
    annotated = deepcopy(execution)
    graph = annotated.get("graph")
    nodes = graph.get("nodes") if isinstance(graph, dict) else None
    if not isinstance(nodes, dict):
        return annotated
    for raw_id, node in nodes.items():
        if not isinstance(node, dict):
            continue
        name = str(raw_id).removeprefix("skill:").removeprefix("capability:")
        metadata = node.setdefault("metadata", {})
        if not isinstance(metadata, dict):
            continue
        safe_name = bool(name) and name not in {".", ".."} and not any(char in name for char in "/\\:")
        metadata["skill_type"] = (
            resolve_skillpack_member_type(skills_root / name) if safe_name else "unknown"
        )
    return annotated


def candidate_members(recipe: Any) -> list[str]:
    """Return canonical member IDs from a persisted Core recipe."""
    nodes = recipe.combination_structure.get("nodes")
    return list(nodes) if isinstance(nodes, dict) else []


def _installed_chain_structure(definition: SkillPackDefinition) -> tuple[tuple[str, str, str], ...]:
    """Recognize only a complete, unambiguous installed linear workflow."""
    if definition.workflow_graph is None:
        return ()
    graph = definition.workflow_graph["graph"]
    nodes = graph["nodes"]
    skills = {node_id: node["metadata"]["skill"] for node_id, node in nodes.items()}
    if len(skills) != len(definition.members) or set(skills.values()) != set(definition.members):
        return ()
    edges = tuple(sorted(
        (skills[edge["source"]], skills[edge["target"]], edge["relation"])
        for edge in graph["edges"]
    ))
    # Match the declared execution order as well as the graph. Missing edges,
    # duplicate mappings, branches, cycles and contradictory order are not a
    # reliable basis for suppressing a new creation offer.
    expected = tuple(sorted(
        (source, target, "can_feed")
        for source, target in zip(definition.members, definition.members[1:])
    ))
    return edges if edges == expected else ()


def installed_candidate_structures(skills_root: Path) -> set[tuple[tuple[str, str, str], ...]]:
    """Read current inventory for automatic-offer deduplication, not approval.

    Core identifies a candidate by its directed structure, not its generated
    title or description. Read installed roots so older installations and
    later sessions work without migrating session-bound confirmation keys.
    Disabled Packs still exist; do not recreate them behind the user's back.
    """
    structures: set[tuple[tuple[str, str, str], ...]] = set()
    if not skills_root.is_dir():
        return structures
    for directory in skills_root.iterdir():
        if directory.name.startswith((".", "_")) or directory.is_symlink() or not directory.is_dir():
            continue
        if (directory / "SKILL.md").is_symlink():
            continue
        try:
            definition = load_skillpack(directory, expected_name=directory.name)
        except (OSError, ValueError):
            continue
        structure = _installed_chain_structure(definition)
        if structure:
            structures.add(structure)
    return structures


@dataclass(frozen=True)
class CandidateEvidenceScope:
    """Host-resolved identity and the exact optional evidence restriction."""

    session_id: str
    user_id: str
    scope: str
    source_refs: tuple[str, ...] | None = None
    local_workspace: str = ""

    @classmethod
    def resolve(
        cls, session_id: str, user_id: str, scope: str, source_refs: list[str] | None,
        *, flow_root: Path | None = None,
    ) -> CandidateEvidenceScope:
        if not session_id or scope not in {"current_user", "current_session"}:
            raise ValueError("invalid_scope")
        local_workspace = (
            _local_web_workspace(session_id)
            if not user_id and scope == "current_user" and _is_personal_flow(flow_root)
            else ""
        )
        return cls(
            session_id, user_id, scope if user_id or local_workspace else "current_session",
            tuple(sorted(set(source_refs))) if source_refs is not None else None,
            local_workspace,
        )

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        # Keep pre-existing authenticated/session scope and approval keys stable.
        if not self.local_workspace:
            payload.pop("local_workspace")
        return payload

    @property
    def key(self) -> str:
        """Keep the session-bound identity used by existing confirmations."""
        encoded = json.dumps(self.to_dict(), sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(encoded.encode()).hexdigest()

    @property
    def storage_key(self) -> str:
        """Share only the default view of a trusted personal Web workspace."""
        if self.local_workspace and self.source_refs is None:
            value = f"personal-skillpack-candidates-v1:{self.local_workspace}"
            return hashlib.sha256(value.encode()).hexdigest()
        return self.key

    def allows(
        self, trace_id: str, record: dict[str, Any], *, workspaces: dict[str, str] | None = None,
    ) -> bool:
        if self.source_refs is not None and trace_id not in self.source_refs:
            return False
        if self.local_workspace:
            session_id = record.get("session_id")
            if record.get("user_id") != "" or not isinstance(session_id, str):
                return False
            # Callers may deduplicate one synchronous scan, never an approval
            # or a later operation. Cache failures as well as valid owners.
            if workspaces is None:
                workspace = _local_web_workspace(session_id)
            else:
                if session_id not in workspaces:
                    workspaces[session_id] = _local_web_workspace(session_id)
                workspace = workspaces[session_id]
            return workspace == self.local_workspace
        same_session = record.get("session_id") == self.session_id
        same_user = bool(self.user_id) and record.get("user_id") == self.user_id
        allowed = (
            same_user or (same_session and not record.get("user_id"))
            if self.scope == "current_user" and self.user_id
            else same_session and (same_user or not record.get("user_id"))
        )
        return allowed


class ScopedCandidateStore(FlowStore):
    """Persist derived candidates while reading only eligible original evidence."""

    def __init__(
        self, source: FlowStore, scope: CandidateEvidenceScope, skills_root: Path,
        disabled_for: Callable[[], list[str]], *,
        root: Path, initial_evidence: list[RecipeEvidence] | None = None,
    ) -> None:
        super().__init__(root)
        self.source = source
        self.scope = scope
        self.skills_root = skills_root
        self.disabled_for = disabled_for
        self._initial_evidence = initial_evidence

    def append_evidence(self, evidence: RecipeEvidence) -> bool:
        raise ValueError("Scoped candidates cannot create or modify execution evidence")

    def read_evidence(self) -> list[RecipeEvidence]:
        if self._initial_evidence is not None:
            # Reuse the preflight scan for Flow.start's initial emptiness check.
            evidence, self._initial_evidence = self._initial_evidence, None
            return evidence
        return self.read_eligible_evidence(self.source, self.scope, self.skills_root, self.disabled_for)

    @staticmethod
    def read_eligible_evidence(
        source: FlowStore, scope: CandidateEvidenceScope, skills_root: Path, disabled_for: Callable[[], list[str]],
    ) -> list[RecipeEvidence]:
        """Read the authorized evidence without opening a candidate directory."""
        ownership = CandidateScopeStore(source.root).trace_ownership()
        workspaces: dict[str, str] = {}
        snapshots: dict[tuple[str, ...], dict[str, str] | None] = {}
        disabled = disabled_for()
        result = []
        for evidence in source.read_evidence():
            record = ownership.get(evidence.trace_id, {})
            if not isinstance(record, dict) or not scope.allows(
                evidence.trace_id, record, workspaces=workspaces,
            ):
                continue
            members = tuple(sorted(evidence.graph.get("nodes", {})))
            if members not in snapshots:
                try:
                    snapshots[members] = member_snapshot(skills_root, list(members), disabled)
                except (OSError, ValueError):
                    snapshots[members] = None
            snapshot = snapshots[members]
            if snapshot is not None and snapshot == record.get("members"):
                result.append(evidence)
        return result

    def contains_evidence(self, trace_ids: list[str]) -> bool:
        """A retained recipe is insufficient if its original evidence disappeared."""
        return bool(trace_ids) and set(trace_ids).issubset({item.trace_id for item in self.read_evidence()})


class CandidateScopeStore:
    """Persist trusted trace ownership and approvals in the user's Flow store."""

    def __init__(self, flow_root: Path) -> None:
        self.root = flow_root
        self.path = flow_root / "skillpack_scopes.json"

    def _read(self) -> dict[str, Any]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"traces": {}, "approvals": {}}
        return payload if isinstance(payload, dict) else {"traces": {}, "approvals": {}}

    def _update(self, section: str, key: str, value: dict[str, Any], *, immutable: bool = False) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with FileLock(str(self.path) + ".lock", timeout=0):
            payload = self._read()
            previous = payload.get(section, {}).get(key)
            if immutable and previous is not None:
                if previous != value:
                    raise ValueError("trace_scope_changed")
                return
            payload.setdefault(section, {})[key] = value
            descriptor, temporary = tempfile.mkstemp(prefix=".skillpack-scopes-", dir=self.root)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)

    def record_trace(self, trace_id: str, session_id: str, snapshot: dict[str, str], user_id: str = "") -> None:
        self._update(
            "traces", trace_id, {"session_id": session_id, "user_id": user_id, "members": snapshot}, immutable=True,
        )

    def trace_ownership(self) -> dict[str, Any]:
        """Return a detached ownership snapshot without exposing approval records."""
        records = self._read().get("traces", {})
        return records if isinstance(records, dict) else {}

    def scoped_evidence(
        self, recipe: Any, session_id: str, snapshot: dict[str, str], *,
        user_id: str = "", scope: str = "current_user", source_refs: list[str] | None = None,
    ) -> list[str]:
        traces = recipe.provenance.get("evidence_trace_ids") or []
        records = self._read().get("traces", {})
        if not traces or not session_id:
            return []
        identity = CandidateEvidenceScope.resolve(session_id, user_id, scope, source_refs, flow_root=self.root)
        workspaces: dict[str, str] = {}
        for trace_id in traces:
            record = records.get(trace_id, {})
            if not identity.allows(trace_id, record, workspaces=workspaces) or record.get("members") != snapshot:
                return []
        return list(traces)

    def grant(self, request_id: str, approval: dict[str, Any]) -> None:
        self._update("approvals", request_id, approval)

    def approval(self, request_id: str) -> dict[str, Any] | None:
        value = self._read().get("approvals", {}).get(request_id)
        return value if isinstance(value, dict) else None


def candidate_request_id(recipe_id: str, version: int, session_id: str, scope_key: str = "") -> str:
    digest = hashlib.sha256(f"{session_id}:{recipe_id}:{version}:{scope_key}".encode()).hexdigest()[:20]
    return f"symphony_experience_tool_{digest}"

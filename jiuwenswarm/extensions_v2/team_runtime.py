# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""AgentServer grants for team actors, execution snapshots and shared evolution resources."""
from __future__ import annotations

import logging
import re
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jiuwenswarm.common.paths import get_agent_workspace_dir

logger = logging.getLogger(__name__)
# Raw execution history is a privileged resource. Installing an arbitrary
# observer of team.completed never grants access to its snapshot.
_EVOLUTION_READERS = frozenset({"team-ttse"})
_ACTORS: dict[int, tuple[weakref.ReferenceType, Any, Path]] = {}
_CAPTURES: dict[str, Capture] = {}
_CLEANUP: dict[tuple[str, int], Any] = {}
_SECRET = re.compile(
    r'(?i)((?:authorization|api[_-]?key|password|secret|access[_-]?token|cookie)["\x27 ]*\s*[:=]\s*'
    r'["\x27 ]*(?:bearer\s+)?|bearer\s+|sk-)[^\s,"\x27}]+'
)


def bind_actor(agent: Any, context: Any) -> None:
    key = id(agent)
    ref = weakref.ref(agent, lambda _: _ACTORS.pop(key, None))
    _ACTORS[key] = ref, context, get_agent_workspace_dir()


def unbind_actor(agent: Any) -> None:
    _ACTORS.pop(id(agent), None)


def _generation(package_id: str) -> int | None:
    from jiuwenswarm.extensions_v2.assembly import get_extension_manager

    manager = get_extension_manager()
    if manager is None or not manager.registry.is_ready:
        return None
    active = manager.registry.runtime.get_active(package_id)
    return active.generation if active is not None else None


def caller(ops: Any, cleanup: Any) -> tuple[str, int]:
    from jiuwenswarm.extensions_v2.assembly import get_extension_manager

    manager = get_extension_manager()
    meta = ops.package_metadata
    if (not meta or meta.package_id not in _EVOLUTION_READERS or not manager
            or not manager.is_active_invocation(ops)):
        raise PermissionError("No team resource grant")
    generation = manager.registry.runtime.invocation_generation(ops)
    if generation is None or _generation(meta.package_id) != generation:
        raise PermissionError("Inactive team resource grant")
    key = meta.package_id, generation
    if cleanup:
        _CLEANUP[key] = cleanup
    return key


async def revoke_package(package_id: str, generation: int) -> None:
    close = _CLEANUP.pop((package_id, generation), None)
    if close:
        await close()


@dataclass(frozen=True)
class Resources:
    owner: tuple[str, int]
    root: Path
    context: Any

    def active(self) -> bool:
        return self.root == get_agent_workspace_dir() and _generation(self.owner[0]) == self.owner[1]

    def bank_config(self) -> Any:
        from agent_gateway.common.mode_matrix import is_code_profile_mode
        from openjiuwen.agent_evolving.ttse import TTSEConfig
        from jiuwenswarm.common.config import get_ttse_embedding_config
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import _ttse_induce_llm_policy

        if not self.active():
            raise PermissionError("Team resource grant expired")
        profile = "code" if is_code_profile_mode(self.context.mode) else "work"
        cfg = TTSEConfig(
            store_path=str(self.root / ".ttse" / profile / "bank.json"),
            batch_size=1, induce_llm_policy=_ttse_induce_llm_policy(),
        )
        embedding = get_ttse_embedding_config(self.context.config or {})
        if embedding:
            from jiuwenswarm.agents.harness.common.memory.embeddings import OpenAICompatibleEmbeddingProvider

            cfg.embedding = OpenAICompatibleEmbeddingProvider(
                api_key=embedding["api_key"], base_url=embedding["base_url"], model=embedding["model"],
            )
        return cfg

    def model(self) -> tuple[Any, str]:
        from jiuwenswarm.agents.harness.team.team_runtime_inheritance import build_evolution_llm

        if not self.active():
            raise PermissionError("Team resource grant expired")
        return build_evolution_llm(self.context.config or None)


def current_actor(ops: Any, cleanup: Any) -> tuple[Any, Resources] | None:
    from openjiuwen.core.single_agent.agent_runtime import get_agent_runtime

    session = ops.session_context
    if not session or not session.agent_id:
        return None
    agent = get_agent_runtime().get(session.session_id, agent_id=session.agent_id)
    entry = _ACTORS.get(id(agent))
    if not entry or entry[0]() is not agent or entry[2] != get_agent_workspace_dir():
        return None
    context = entry[1]
    if context.session_id != session.session_id or not context.team_id:
        return None
    owner = caller(ops, cleanup)
    for capture in tuple(_CAPTURES.values()):
        if (capture.root == entry[2] and capture.team == context.team_id
                and capture.session == session.session_id):
            capture.add(context)
    return agent, Resources(owner, entry[2], context)


def _clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items()
                if key not in {"reasoning_content", "reasoning", "thinking", "api_key", "password"}}
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, str):
        return _SECRET.sub(r"\1[REDACTED]", value)
    return value


@dataclass
class Capture:
    session: str
    team: str
    uid: str
    root: Path
    readers: set[tuple[str, int]]
    actors: dict[str, Any] = field(default_factory=dict)

    def add(self, context: Any) -> None:
        self.actors[context.member_name] = context

    def authorize(self, ops: Any, event: Any) -> set[str]:
        if (event.round_id != self.uid or event.team_name != self.team or event.session_id != self.session
                or self.root != get_agent_workspace_dir() or caller(ops, None) not in self.readers):
            raise PermissionError("Snapshot outside authorized scope")
        return set(self.actors)

    def filter_messages(self, name: str, role: str, messages: list) -> list:
        from jiuwenswarm.agents.harness.team.config_loader import resolve_team_hide_dm

        context = self.actors.get(name)
        if not context or (context.role == "leader") != (role == "leader"):
            logger.warning("No trusted team actor for %s", name)
            return []
        if resolve_team_hide_dm(context.config):
            # A model output can quote any private exchange in this round.
            logger.info("Skipping restricted team trajectory")
            return []
        return [_clean(m) for m in messages if m.get("role") in {"user", "assistant", "tool"}]

    def close(self) -> None:
        _CAPTURES.pop(self.uid, None)


def open_capture(session: str, team: str, uid: str) -> Capture | None:
    readers = set()
    for name in _EVOLUTION_READERS:
        generation = _generation(name)
        if generation is not None:
            readers.add((name, generation))
    if not readers:
        return None
    capture = Capture(session, team, uid, get_agent_workspace_dir(), readers)
    for ref, context, root in tuple(_ACTORS.values()):
        if (ref() is not None and context.session_id == session and context.team_id == team
                and root == capture.root):
            capture.add(context)
    _CAPTURES[uid] = capture
    return capture


def completion_resources(ops: Any, event: Any, cleanup: Any) -> Resources:
    capture = _CAPTURES.get(event.round_id)
    if not capture or not capture.authorize(ops, event):
        raise PermissionError("Missing team snapshot")
    context = next(c for c in capture.actors.values() if c.role == "leader")
    return Resources(caller(ops, cleanup), capture.root, context)

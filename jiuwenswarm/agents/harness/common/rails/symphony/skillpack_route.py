"""Request-local SkillPack selection, confirmation and execution boundaries."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

ROUTING_SECTIONS = (
    "when_to_use", "do_not_use", "required_inputs", "side_effects", "final_output",
)
COMPOSE_CHOICE = "继续智能编排"


def direct_route_mode(config: dict[str, Any] | None) -> str:
    """Allow automatic reuse only when discovery is enabled."""
    from jiuwenswarm.common.config import get_symphony_evolution_enabled

    return "auto" if get_symphony_evolution_enabled(config) else "off"


@dataclass(frozen=True)
class DirectRouteToken:
    """Server-issued selection, never accepted from model tool arguments."""

    pack_id: str
    allowed_member_ids: tuple[str, ...]
    inventory_revision: str
    source: str
    validation_revision: str = ""


@dataclass
class PackRoute:
    """Mutable progress owned by one outer request and its HITL resumes."""

    candidates: list[dict[str, Any]] = field(default_factory=list)
    inventory_revision: str = ""
    token: DirectRouteToken | None = None
    root_started: bool = False
    root_loaded: bool = False
    execution_failed: bool = False
    failure_code: str = ""
    stopped_at: str = ""
    completed_calls: list[str] = field(default_factory=list)
    written_files: list[str] = field(default_factory=list)
    member_started: bool = False
    declined: bool = False
    changed: bool = False
    blocked: bool = False
    question: str = ""
    confirmation_call_id: str = ""
    source: str = "compose_experience"
    validation_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False, compare=False)

    def experience_metadata(self) -> list[dict[str, Any]]:
        """Only declarative routing facts cross the Core boundary."""
        return [
            {
                "id": item["id"],
                "description": item.get("description", ""),
                "members": list(item["members"]),
                **{key: item["routing"][key] for key in ROUTING_SECTIONS},
            }
            for item in self.candidates
        ]

    def ask_args(self) -> dict[str, Any]:
        """Build the exact existing ask_user contract for this selection."""
        if not self.question:
            self.question = (
                "本地 SkillPack 可以完成该任务，请选择使用方式。"
                if not self.changed else "SkillPack 或成员状态已变化，请重新选择。"
            )
        options = [
            {
                "label": f"使用 {item['id']}",
                "description": "成员：" + "、".join(item["members"]),
            }
            for item in self.candidates
        ]
        options.append({"label": COMPOSE_CHOICE, "description": "按普通 Skills 继续处理任务"})
        question_payload = {"header": "SkillPack", "question": self.question}
        if 2 <= len(options) <= 4:
            question_payload["options"] = options
        elif "请输入一个选项：" not in self.question:
            # The shared question UI accepts at most four options. Keep every
            # candidate selectable instead of silently taking the first three.
            self.question += "\n请输入一个选项：" + "；".join(item["label"] for item in options)
            question_payload["question"] = self.question
        return {"query": self.question, "questions": [question_payload]}


class SkillPackRouter:
    """Combine the existing discovery corpus with fresh SkillManager facts."""

    def __init__(
        self,
        manager: Callable[[], Any],
        toolkit: Callable[[], Any],
        model: Callable[[], Any],
        *,
        skills_for_session: Callable[[Any], list[Any]] | None = None,
    ) -> None:
        self.manager = manager
        self.toolkit = toolkit
        self.model = model
        self.skills_for_session = skills_for_session

    async def snapshot(self) -> dict[str, Any]:
        # Keep the inventory lock and full content scan in the same worker.
        # A TTL/stat cache would miss changes made outside SkillManager.
        return await asyncio.to_thread(self.manager().skillpack_inventory_snapshot, lock_timeout=5)

    async def unconfirmed_pack_summary(
        self, identifier: str, *, session: Any = None,
    ) -> dict[str, Any] | None:
        """Allow inspection without loading a Pack's executable instructions."""
        if self.skills_for_session is None:
            raise RuntimeError("The SkillTool session view is unavailable")
        # Match SkillTool's actual session view, including restored directories
        # and external Skills. Inventory membership is not an execution identity.
        skills = self.skills_for_session(session) or []
        skill = {item.name: item for item in skills}.get(identifier)
        if skill is None:
            return None  # SkillTool itself rejects names absent from this view.
        return await asyncio.to_thread(self._read_pack_summary, identifier, Path(skill.directory))

    @staticmethod
    def _read_pack_summary(identifier: str, directory: Path) -> dict[str, Any] | None:
        from jiuwenswarm.server.runtime.skill.skillpack import load_skillpack, read_skill_kind

        # A fresh target-only read avoids unrelated inventory failures and stale
        # type caches. Read/parse failures must never imply an ordinary Skill.
        if read_skill_kind(directory, strict=True) != "skillpack":
            return None
        definition = load_skillpack(directory, expected_name=directory.name)
        return {
            "success": True, "read_only": True, "skill_type": "skillpack",
            "skill_name": identifier, "description": definition.description,
            "members": list(definition.members),
            "reason": "skillpack_confirmation_required",
            "detail": (
                "This is a read-only SkillPack summary, not execution instructions or authorization. "
                "Do not execute the whole Pack or read its files through another tool to bypass confirmation. "
                "To run this Pack, ask the user to select it in the Skills picker in a new message. "
                "Otherwise use ordinary member Skills through the normal task planning path. "
                "Do not repeat a declined SkillPack question in this request."
            ),
        }

    @staticmethod
    def eligible(snapshot: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
        candidates = {}
        for item in snapshot.get("skills", []):
            if not isinstance(item, dict):
                continue
            members = item.get("members")
            identifier = item.get("id")
            if not isinstance(identifier, str) or not identifier.strip():
                continue
            if item.get("skill_type") != "skillpack" or item.get("enabled") is not True:
                continue
            if item.get("blocked_members") or not isinstance(members, list) or len(members) < 2:
                continue
            if not all(isinstance(member, str) and member.strip() for member in members):
                continue
            if identifier in members or len(set(members)) != len(members):
                continue
            if not isinstance(item.get("validation_revision"), str) or not item["validation_revision"]:
                continue
            candidates[identifier] = dict(item)
        return candidates

    async def choose(
        self, query: str, selected: list[str], *, mode: str, model_reference: str = "",
    ) -> PackRoute | None:
        """Resolve picker selections. Automatic candidates carry no execution authority."""
        if not selected:
            return await self.recall(query) if mode not in {"off", "shadow"} else None
        if not query:
            return None
        try:
            snapshot = await self.snapshot()
            revision = str(snapshot.get("inventory_revision") or "")
            if not revision:
                return None
            eligible = self.eligible(snapshot)
            selected_pack_ids: set[str] = set()
            for item in snapshot.get("skills", []):
                if not isinstance(item, dict) or item.get("skill_type") != "skillpack":
                    continue
                identifier = item.get("id")
                if isinstance(identifier, str) and identifier in selected:
                    selected_pack_ids.add(identifier)
            if selected_pack_ids - eligible.keys():
                return PackRoute(blocked=True, source="explicit_picker")
            selected_packs = [eligible[name] for name in selected if name in eligible]
            if selected_packs:
                route = PackRoute(
                    candidates=selected_packs, inventory_revision=revision, source="explicit_picker",
                )
                if len(selected) == 1 and mode != "shadow":
                    try:
                        await self.confirm(route, selected[0], source="explicit_picker")
                    except Exception:
                        route.blocked = True
                return route if mode != "shadow" else None
        except Exception:
            logger.warning("SkillPack picker unavailable", exc_info=True)
        return None

    def visible_ids(self, session: Any, names: set[str]) -> set[str] | None:
        """Use the same local identities as skill_tool, including restored sessions."""
        if self.skills_for_session is None:
            return None
        root = getattr(self.manager(), "skills_dir", None)
        skills = {item.name: item for item in self.skills_for_session(session) or () if item.name in names}
        return {
            name for name, item in skills.items()
            if root is None or Path(item.directory).resolve() == (Path(root) / name).resolve()
        }

    async def recall(self, query: str, *, session: Any = None) -> PackRoute | None:
        """Recall installed, usable Packs. Core alone decides whether a Pack covers the task."""
        if not query.strip():
            return None
        try:
            snapshot = await self.snapshot()
            revision = snapshot.get("inventory_revision")
            eligible = self.eligible(snapshot)
            if not revision or not eligible:
                return None
            names = {name for item in eligible.values() for name in (item["id"], *item["members"])}
            visible = self.visible_ids(session, names) if session is not None else None
            environment = self.toolkit().environment
            recalled = await asyncio.to_thread(self._search, environment, query)
            candidates = []
            for name in dict.fromkeys(recalled):
                item = eligible.get(name)
                if not item or (visible is not None and not {name, *item["members"]} <= visible):
                    continue
                routing = item.get("routing")
                if not isinstance(routing, Mapping) or not all(
                    isinstance(routing.get(key), str) and routing[key].strip() for key in ROUTING_SECTIONS
                ):
                    continue
                candidates.append(item)
                if len(candidates) == 12:
                    break
            if candidates:
                return PackRoute(candidates=candidates, inventory_revision=revision)
        except Exception:
            logger.warning("SkillPack recall unavailable; continuing ordinary planning", exc_info=True)
        return None

    @staticmethod
    def _search(environment: Any, query: str) -> list[str]:
        records = environment.directory.scoped_records(["/"])
        return list(environment.search_content(
            records, query, case_insensitive=True, fixed_strings=True, term_mode=True,
        ))

    async def confirm(self, route: PackRoute, identifier: str, *, source: str) -> bool:
        """Revalidate the selected Pack's closure before minting the token."""
        snapshot = await self.snapshot()
        eligible = self.eligible(snapshot)
        selected = next((item for item in route.candidates if item["id"] == identifier), None)
        if selected is None:
            return False
        current = eligible.get(identifier)
        if (current is None or selected.get("validation_revision") != current["validation_revision"]
                or tuple(selected["members"]) != tuple(current["members"])):
            route.candidates = [eligible[item["id"]] for item in route.candidates if item["id"] in eligible]
            route.inventory_revision = str(snapshot.get("inventory_revision") or "")
            route.changed = True
            route.question = ""
            route.confirmation_call_id = ""
            route.token = None
            return False
        route.inventory_revision = str(snapshot.get("inventory_revision") or "")
        route.token = DirectRouteToken(
            identifier, tuple(eligible[identifier]["members"]), route.inventory_revision, source,
            current["validation_revision"],
        )
        logger.info(
            "skillpack.route confirmed pack=%s source=%s revision=%s", identifier, source, route.inventory_revision,
        )
        return True

    async def is_current(self, route: PackRoute) -> bool:
        # Parallel tools in one request must not spend the file-lock acquisition
        # budget waiting on each other's full scans. Each tool still reads fresh
        # contents after queuing; a previous successful check is not cached.
        scan_started = False
        try:
            async with route.validation_lock:
                if route.blocked or route.token is None:
                    return False
                try:
                    scan_started = True
                    snapshot = await self.snapshot()
                except Exception:
                    route.blocked = True
                    raise
                if route.blocked:
                    return False
                current = self.eligible(snapshot).get(route.token.pack_id)
                valid = (
                    current is not None
                    and bool(route.token.validation_revision)
                    and current["validation_revision"] == route.token.validation_revision
                    and tuple(current["members"]) == route.token.allowed_member_ids
                )
                if not valid:
                    route.blocked = True
                    logger.warning(
                        "skillpack.route inventory_changed pack=%s revision_changed=%s eligible=%s "
                        "members_changed=%s validation_changed=%s",
                        route.token.pack_id,
                        snapshot.get("inventory_revision") != route.token.inventory_revision,
                        current is not None,
                        current is not None and tuple(current["members"]) != route.token.allowed_member_ids,
                        current is not None and current["validation_revision"] != route.token.validation_revision,
                    )
                return valid
        except asyncio.CancelledError:
            # A started to_thread scan may still own the file lock. Cancelling
            # only a waiter (e.g. a nested tool's deadline) owns no scan and
            # must not revoke the other live tools' authorization.
            if scan_started:
                route.blocked = True
            raise


__all__ = ["DirectRouteToken", "PackRoute", "SkillPackRouter", "direct_route_mode"]

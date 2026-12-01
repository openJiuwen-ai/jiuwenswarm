# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host ExpertTeamLauncher: base Spec + enrich + activate (+ stop rollback)."""

from __future__ import annotations

import logging
import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

from jiuwenswarm.agents.harness.common.rails.permissions.root_context import (
    HOST_USER_ORIGIN_EXTERNAL, HOST_USER_ORIGIN_INTERNAL,
)
from jiuwenswarm.agents.harness.team.expert_org.turn_diagnostics import OrganizationTurnDiagnostics
from jiuwenswarm.common.team_memory_binding import team_memory_user_context
from jiuwenswarm.server.runtime.team_organization_identity_store import save_organization_team_identity

if TYPE_CHECKING:
    from openjiuwen.agent_teams.experts import ExpertCatalog
    from openjiuwen.agent_teams.interaction import DeliverResult
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import _UnattendedTeamRoundHistoryWriter

logger = logging.getLogger(__name__)
_recovery_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


class ExpertTeamSessionError(RuntimeError):
    """A directed expert turn could not establish session admission."""

    def __init__(self, *, stopped: bool) -> None:
        self.stopped = stopped
        super().__init__("TEAM_STOPPED" if stopped else "TEAM_STATUS_UNAVAILABLE")


async def ensure_expert_session_admitted(session_id: str) -> None:
    """Check the Enterprise Team Stop state for the owning session."""
    from jiuwenswarm.enterprise.team.control_bridge import is_team_session_stopped

    stopped = await is_team_session_stopped(session_id)
    if stopped is not False:
        raise ExpertTeamSessionError(stopped=stopped is True)


@asynccontextmanager
async def directed_expert_startup(
    session_id: str, *, enabled: bool = True,
) -> AsyncIterator[Callable[[], Awaitable[None]] | None]:
    """Serialize directed expert activation with Stop, up to activation completion."""
    from jiuwenswarm.enterprise.edition import is_enterprise

    if not enabled or not is_enterprise():
        yield None
        return
    from jiuwenswarm.agents.harness.team import get_team_manager

    async with AsyncExitStack() as startup:
        await startup.enter_async_context(get_team_manager().get_startup_lock(session_id))
        await ensure_expert_session_admitted(session_id)
        yield startup.aclose


@dataclass(frozen=True)
class LaunchedExpertTeam:
    """Result of launching one expert Team (duck-typed for agent-core Protocol)."""

    team_id: str
    leader_id: str
    capabilities: tuple[str, ...] = ()
    agent_group_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["capabilities"] = list(self.capabilities)
        return data


def _is_group_organization_owner(session_id: str, team_id: str) -> bool:
    if not str(team_id or "").strip():
        return False
    try:
        from jiuwenswarm.server.runtime.group_service import (
            group_organization_owner_team_ids,
        )

        return team_id in group_organization_owner_team_ids(session_id)
    except Exception:
        logger.debug(
            "[ExpertTeamLauncher] group owner lookup failed session=%s team=%s",
            session_id,
            team_id,
            exc_info=True,
        )
        return False


def _leader_id_from_agent(agent: Any, team_id: str) -> str:
    backend = getattr(agent, "team_backend", None)
    for attr in ("leader_member_name", "member_name"):
        value = getattr(backend, attr, None) if backend is not None else None
        if isinstance(value, str) and value.strip():
            return value.strip()
    member_name = getattr(agent, "member_name", None)
    if isinstance(member_name, str) and member_name.strip():
        return member_name.strip()
    return f"leader-{team_id}"


def _capabilities_from_agent(agent: Any) -> tuple[str, ...]:
    spec = getattr(agent, "spec", None)
    metadata = getattr(spec, "metadata", None)
    if not isinstance(metadata, dict):
        return ()
    raw = metadata.get("capabilities", [])
    if not isinstance(raw, list):
        return ()
    names: list[str] = []
    seen: set[str] = set()
    for item in raw:
        name = str(item or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        names.append(name)
    return tuple(names)


def _align_spec_storage(spec: Any, donor_db: Any) -> None:
    """Point spec.storage at the donor DB so build uses the same TeamDatabase instance."""
    config = getattr(donor_db, "config", None)
    if config is None:
        raise ValueError("donor TeamDatabase has no config")

    from openjiuwen.agent_teams.schema.blueprint import StorageSpec

    db_type = str(getattr(config, "db_type", "") or "sqlite").strip() or "sqlite"
    params: dict[str, Any] = {
        "connection_string": str(getattr(config, "connection_string", "") or ""),
    }
    for key in ("db_timeout", "db_enable_wal"):
        if hasattr(config, key):
            params[key] = getattr(config, key)

    spec.storage = StorageSpec(type=db_type, params=params)


def _team_build_labels(
    *,
    team_id: str,
    agent_group_name: str,
    instruction: str,
    display_name: str | None,
    spec: Any,
) -> tuple[str, str, str, str]:
    team_display = str(display_name or "").strip() or agent_group_name or team_id
    team_desc = instruction or team_display
    leader = getattr(spec, "leader", None)
    leader_display = str(getattr(leader, "display_name", "") or "").strip() or "leader"
    leader_desc = str(getattr(leader, "desc", "") or "").strip()
    return team_display, team_desc, leader_display, leader_desc


async def _resolve_expert_member_quota(
    *,
    session_id: str,
    spec: Any,
    predefined_non_leaders: int | None = None,
) -> tuple[int, Any | None]:
    """``(member cap, owner)`` for an expert Team, refusing an oversized package.

    Runs before activation so both shared-DB and standalone expert launches are
    covered. Framework bootstrap materializes the roster inside activation, so
    the refusal must happen before ``runtime.activate``.
    """
    from jiuwenswarm.enterprise.edition import is_enterprise
    from jiuwenswarm.enterprise.team.quota import team_quota_enabled

    if not is_enterprise() or not team_quota_enabled():
        return 0, None
    from jiuwenswarm.enterprise.team.member_limits import (
        count_predefined_quota_members,
        predefined_team_size_user_message,
        resolve_session_member_limit,
    )

    if predefined_non_leaders is None:
        predefined_non_leaders = count_predefined_quota_members(
            getattr(spec, "predefined_members", []) or []
        )
    limit, owner = await resolve_session_member_limit(session_id)
    team_size = max(int(predefined_non_leaders), 0) + 1
    if limit > 0 and team_size > limit:
        raise ValueError(predefined_team_size_user_message(team_size, limit))
    return limit, owner


def _attach_expert_member_guard(
    agent: Any,
    *,
    team_id: str,
    limit: int,
    owner: Any,
) -> None:
    """Bind the same per-member cap to later ``spawn_*`` calls on this Team.

    A real ``team_id`` is passed so admission uses the shared lease instead of
    the non-atomic roster count. Without a resolved owner the lease cannot be
    keyed, so fall back to the roster guard rather than fail every spawn.
    """
    if limit <= 0:
        return
    from jiuwenswarm.enterprise.team.member_limits import attach_teammate_limit_guard

    owner_user_id = str(getattr(owner, "user_id", "") or "").strip()
    attach_teammate_limit_guard(
        agent,
        max_teammates=limit,
        team_id=str(team_id or "") if owner_user_id else "",
        owner=owner,
    )


def _resolve_launch_channel_id(channel_id: str | None, session_id: str) -> str:
    """Resolve the delivery channel when agent-core omits it from expert launch."""
    explicit = str(channel_id or "").strip().lower()
    if explicit:
        return explicit

    try:
        from jiuwenswarm.server.runtime.session.session_metadata import (
            get_session_metadata,
        )

        metadata = get_session_metadata(session_id, enable_writeback=False)
        inferred = str(metadata.get("channel_id") or "").strip().lower()
        if inferred:
            return inferred
    except Exception:
        logger.debug(
            "[ExpertTeamLauncher] session channel lookup failed session=%s",
            session_id,
            exc_info=True,
        )

    session_prefix = str(session_id or "").partition("_")[0].strip().lower()
    if session_prefix in {
        "web",
        "tui",
        "acp",
        "feishu",
        "wecom",
        "wechat",
        "dingtalk",
        "telegram",
        "discord",
        "slack",
    }:
        return session_prefix
    return "web"


class JiuwenExpertTeamLauncher:
    """Build an independent Team from an AgentGroup package and activate it.

    Flow:
      validate package → resolve donor DB → allocate team_id → enriched Spec
      → activate → build_team on shared DB → verify DB refs → pause

    On failure after a team_id is allocated, ``stop`` is called for rollback.
    """

    def __init__(
        self,
        *,
        runtime_manager: Any | None = None,
        push_transport: Any | None = None,
        organization_runtime: Any | None = None,
    ) -> None:
        self._runtime_manager = runtime_manager
        self._push_transport = push_transport
        self._organization_runtime = organization_runtime
        self._team_channels: dict[tuple[str, str], str] = {}
        self._history_writers: dict[
            tuple[str, str, str, str, str], _UnattendedTeamRoundHistoryWriter
        ] = {}

    def _get_runtime(self) -> Any:
        if self._runtime_manager is not None:
            return self._runtime_manager
        from openjiuwen.core.runner.runner import GLOBAL_RUNNER
        from jiuwenswarm.agents.harness.team.team_manager import (
            _runner_team_runtime_manager,
        )

        return _runner_team_runtime_manager(GLOBAL_RUNNER)

    @staticmethod
    def _expert_catalog() -> ExpertCatalog:
        from openjiuwen.agent_teams.experts import get_process_expert_catalog

        catalog = get_process_expert_catalog()
        if catalog is None:
            from jiuwenswarm.server.runtime.extension_package_manager import AgentGroupPackageError

            raise AgentGroupPackageError(
                "[AGENT_GROUP_CATALOG_NOT_CONFIGURED] expert catalog is not configured; "
                "run configure_agent_teams_home() in this process and verify the openjiuwen version",
                "AGENT_GROUP_CATALOG_NOT_CONFIGURED",
            )
        return catalog

    async def _locate_group(self, name: str) -> Path:
        return (await self._expert_catalog().locate_group(name)).path

    async def _legacy_group_name(self, label: str) -> str:
        """Recover a missing package identity from a unique installed card."""
        from openjiuwen.agent_teams.experts import read_agent_group_card
        from openjiuwen.harness.resources.template_card import localized_text

        candidates = []
        for location in await self._expert_catalog().list_group_packages():
            try:
                card = await read_agent_group_card(location.path)
            except (ValueError, OSError) as exc:
                logger.warning("[ExpertTeamLauncher] skip unreadable group %s: %s", location.name, exc)
                continue
            labels = {location.name, card.name, card.display_label("cn"), card.display_label("en")}
            if not localized_text(card.display_name, "cn"):
                leader = card.member("leader")
                if leader is not None:
                    labels.update((leader.card.name, leader.display_label("cn"), leader.display_label("en")))
            if label and label in labels:
                candidates.append(location.name)
        if len(candidates) != 1:
            raise ValueError("historical expert package identity is missing or ambiguous")
        return candidates[0]

    async def _allocate_team_id(self) -> str:
        return f"org-expert-{uuid.uuid4().hex[:12]}"

    def _get_push_transport(self) -> Any:
        if self._push_transport is not None:
            return self._push_transport
        from jiuwenswarm.server.gateway_push.transport import (
            WebSocketGatewayPushTransport,
        )

        self._push_transport = WebSocketGatewayPushTransport()
        return self._push_transport

    def ensure_turn_runner_installed(self) -> None:
        """Reassert the host runner after any late Runner initialization."""
        setter = getattr(self._organization_runtime, "set_leader_turn_runner", None)
        if callable(setter):
            setter(self.run_organization_turn)

    async def _interact_with_expert(
        self,
        team_id: str,
        session_id: str,
        inputs: object,
        *,
        channel_id: str,
        language: str,
        origin_kind: str,
    ) -> DeliverResult:
        """Submit user input without taking ownership of the existing stream."""
        from jiuwenswarm.server.runtime.agent_adapter.user_turn import UserTurn

        query = inputs.get("query", "") if isinstance(inputs, dict) else inputs
        files = dict(inputs.get("files") or {}) if isinstance(inputs, dict) else {}
        if isinstance(inputs, dict) and inputs.get("media_items"):
            files["media_items"] = inputs["media_items"]
        message = UserTurn(
            text=query,
            channel=channel_id,
            language="en" if language == "en" else "zh",
            files=files,
            origin_kind=origin_kind,
        ).render()
        context = (
            {"run_context": team_memory_user_context(None, query)}
            if origin_kind == HOST_USER_ORIGIN_EXTERNAL and isinstance(query, str)
            else {}
        )
        result = await self._get_runtime().interact(
            message, team_name=team_id, session_id=session_id, **context,
        )
        if not result:
            logger.warning(
                "[ExpertTeamLauncher] expert input rejected team=%s session=%s reason=%s",
                team_id, session_id, getattr(result, "reason", None),
            )
        return result

    async def run_organization_turn(
        self,
        team_id: str,
        session_id: str,
        inputs: object,
        *,
        source: str = "org_expert_background",
        channel_id: str | None = None,
        request_id: str | None = None,
        origin_kind: str = HOST_USER_ORIGIN_INTERNAL,
    ) -> bool:
        """Check directed input admission and bind authority for background turns."""
        from jiuwenswarm.enterprise.capabilities.experts.request_packages import bind_background_subject

        if source == "org_expert_direct":
            await ensure_expert_session_admitted(session_id)
        async with bind_background_subject(session_id, enabled=source != "org_expert_direct"):
            return await self._run_organization_turn(
                team_id, session_id, inputs, source=source, channel_id=channel_id,
                request_id=request_id, origin_kind=origin_kind,
            )

    async def _run_organization_turn(
        self,
        team_id: str,
        session_id: str,
        inputs: object,
        *,
        source: str = "org_expert_background",
        channel_id: str | None = None,
        request_id: str | None = None,
        origin_kind: str = HOST_USER_ORIGIN_INTERNAL,
    ) -> bool:
        """Run an org background turn and relay expert output to its Web session."""
        from jiuwenswarm.server.runtime.organization_execution import (
            OrganizationTurn, is_stopping, owner_is_stopped, register_turn, unregister_turn,
        )

        relay_source = str(inputs.get("_org_relay_source") or "") if isinstance(inputs, dict) else ""
        is_root_relay = relay_source in {"org_root_background", "org_root_delivery"}
        turn_inputs = dict(inputs) if isinstance(inputs, dict) else inputs
        if isinstance(turn_inputs, dict):
            turn_inputs.pop("_org_relay_source", None)
            if origin_kind == HOST_USER_ORIGIN_EXTERNAL and isinstance(turn_inputs.get("query"), str):
                turn_inputs["run_context"] = team_memory_user_context(
                    turn_inputs.get("run_context"), turn_inputs["query"],
                )
        if is_root_relay:
            source = relay_source
        if source in {"org_root_background", "org_root_delivery"}:
            from jiuwenswarm.server.runtime.organization_owner_results import queue_owner_notification

            if is_stopping(session_id, team_id) and not owner_is_stopped(session_id, team_id):
                return False
            receipt = await queue_owner_notification(session_id, team_id, source, inputs)
            if owner_is_stopped(session_id, team_id):
                return True
            if receipt is not None:
                if receipt["acknowledged_at"] is not None:
                    return True
                if not isinstance(turn_inputs, dict):
                    turn_inputs = {}
                turn_inputs["query"] = (
                    "Continue the current user's organization task using the ordered Owner result inbox. "
                    "Process each received result and explicitly acknowledge it after handling. "
                    "Do not repeat already completed task actions."
                )
        if is_stopping(session_id, team_id):
            return False
        runtime = self._get_runtime()
        entry = await runtime.pool.get(team_id)
        if entry is None or entry.current_session_id != session_id:
            logger.warning(
                "[ExpertTeamLauncher] skip org turn team=%s session=%s source=%s "
                "reason=%s state=%s entry_session=%s",
                team_id,
                session_id,
                source,
                "missing_entry" if entry is None else "session_mismatch",
                getattr(entry, "state", None),
                getattr(entry, "current_session_id", None),
            )
            return False
        spec = getattr(getattr(entry, "agent", None), "spec", None)
        spec_metadata = getattr(spec, "metadata", None)
        from jiuwenswarm.server.runtime.organization_packages import team_package_availability

        group_name = str((spec_metadata or {}).get("agent_group_name") or "")
        if team_package_availability(team_id, group_name).get("available") is False:
            logger.warning("[ExpertTeamLauncher] package unavailable team=%s group=%s", team_id, group_name)
            return False
        if group_name:
            from jiuwenswarm.enterprise.capabilities.experts.request_packages import allows

            if not allows("agent_group", group_name):
                logger.warning(
                    "[ExpertTeamLauncher] package not in current expansion team=%s group=%s",
                    team_id,
                    group_name,
                )
                return False
        is_relayed_team = isinstance(spec_metadata, dict) and (
            spec_metadata.get("expert_team") is True
            or (source == "org_summary_background" and spec_metadata.get("summary_team") is True)
            or is_root_relay
        )
        if not is_relayed_team:
            if source == "org_expert_direct":
                logger.warning(
                    "[ExpertTeamLauncher] skip org turn team=%s session=%s source=%s "
                    "reason=not_expert_team",
                    team_id,
                    session_id,
                    source,
                )
                return False
            # Ordinary teams still use the default runner; Root delivery and
            # Summary Team output keep the host relay for their Web session.
            return await runtime.run_organization_turn(
                team_name=team_id,
                session_id=session_id,
                inputs=turn_inputs,
            )
        resolved_channel_id = (
            str(channel_id or "").strip()
            or self._team_channels.get((session_id, team_id))
            or str(spec_metadata.get("channel_id") or "").strip()
            or (_resolve_launch_channel_id(None, session_id) if is_root_relay else "")
        )
        if not resolved_channel_id:
            logger.warning(
                "[ExpertTeamLauncher] fallback to default org runner team=%s "
                "session=%s source=%s reason=missing_channel",
                team_id,
                session_id,
                source,
            )
            async with directed_expert_startup(
                session_id, enabled=source == "org_expert_direct",
            ) as release_startup:
                if release_startup is not None:
                    # Core calls this between a successful activation and streaming.
                    return await runtime.run_organization_turn(
                        team_name=team_id, session_id=session_id, inputs=turn_inputs,
                        on_activated=release_startup,
                    )
                return await runtime.run_organization_turn(
                    team_name=team_id, session_id=session_id, inputs=turn_inputs,
                )

        from openjiuwen.agent_teams.runtime.dispatch import RunActionKind
        from openjiuwen.agent_teams.runtime.pool import RuntimeState

        if source == "org_expert_direct" and entry.state is RuntimeState.RUNNING:
            try:
                result = await self._interact_with_expert(
                    team_id, session_id, turn_inputs,
                    channel_id=resolved_channel_id, language=getattr(spec, "language", "cn"),
                    origin_kind=origin_kind,
                )
            except Exception:
                logger.exception(
                    "[ExpertTeamLauncher] expert input failed team=%s session=%s", team_id, session_id,
                )
                return False
            if result:
                # The original stream retains output, history and finalization.
                # This request acknowledges admission, not Team completion.
                return True
            if getattr(result, "reason", None) not in {"gate_closed", "not_active"}:
                return False
            entry = await runtime.pool.get(team_id)
            # A rejected admission is safe to resume only after the same Team
            # has paused. Never replay an input that was already accepted.
            if entry is None or getattr(getattr(entry, "agent", None), "spec", None) is not spec:
                return False

        if (
            entry is None
            or entry.current_session_id != session_id
            or entry.state is not RuntimeState.PAUSED
        ):
            logger.warning(
                "[ExpertTeamLauncher] skip org turn team=%s session=%s source=%s "
                "reason=not_paused state=%s",
                team_id,
                session_id,
                source,
                getattr(entry, "state", None),
            )
            return False
        activation = None
        ran_turn = False
        finalized = False
        round_id = str(request_id or "").strip() or f"org-{uuid.uuid4().hex}"
        frame_sequence = 0
        summary_key = turn_inputs.get("_org_summary_key") if isinstance(turn_inputs, dict) else None
        summary_task_id = (
            str(summary_key[2])
            if isinstance(summary_key, (list, tuple)) and len(summary_key) == 3
            else None
        )
        leader_text_parts: list[str] = []
        leader_final_parts: list[str] = []
        saw_leader_final = False
        registered = False
        diagnostics = OrganizationTurnDiagnostics(team_id, session_id, round_id, source)
        diagnostics.mark("activate_begin")
        try:
            async with directed_expert_startup(session_id, enabled=source == "org_expert_direct"):
                activation = await runtime.activate(spec, session_id, turn_inputs)
            diagnostics.mark("activate_end")
            agent = getattr(activation, "agent", None)
            action_kind = getattr(getattr(activation, "action", None), "kind", None)
            if agent is None or action_kind in {
                RunActionKind.REJECT_RUNNING,
                RunActionKind.REJECT_ORPHANED,
                RunActionKind.REJECT_INCONSISTENT,
            }:
                if source == "org_expert_direct" and action_kind is RunActionKind.REJECT_RUNNING:
                    return bool(await self._interact_with_expert(
                        team_id, session_id, turn_inputs,
                        channel_id=resolved_channel_id, language=getattr(spec, "language", "cn"),
                        origin_kind=origin_kind,
                    ))
                reject_reason = (
                    "no_agent"
                    if agent is None
                    else f"reject_{str(getattr(action_kind, 'name', action_kind)).lower()}"
                )
                logger.warning(
                    "[ExpertTeamLauncher] skip org turn team=%s session=%s source=%s "
                    "reason=%s",
                    team_id,
                    session_id,
                    source,
                    reject_reason,
                )
                return False
            ran_turn = True
            if source in {"org_root_background", "org_root_delivery"} and owner_is_stopped(session_id, team_id):
                from jiuwenswarm.server.runtime.organization_owner_results import queue_owner_notification

                await queue_owner_notification(session_id, team_id, source, inputs)
                return True
            if team_package_availability(team_id, group_name).get("available") is False:
                await runtime.stop_team(team_name=team_id, session_id=session_id)
                return False
            register_turn(OrganizationTurn(session_id, team_id, round_id, source))
            registered = True
            diagnostics.start(agent, summary_task_id)
            diagnostics.mark("processing_start_push_begin")
            await self.push_expert_payload(
                {"event_type": "chat.processing_status", "is_processing": True},
                team_id=team_id, session_id=session_id, channel_id=resolved_channel_id,
                round_id=round_id, frame_sequence=frame_sequence, source=source,
            )
            diagnostics.mark("processing_start_push_end")
            frame_sequence += 1
            stream = agent.stream(turn_inputs, session=activation.session)
            try:
                diagnostics.mark("stream_wait")
                async for chunk in stream:
                    diagnostics.observe_chunk()
                    payload = getattr(chunk, "payload", None)
                    if isinstance(payload, dict) and payload.get("event_type") in {
                        "team.idle",
                        "team.completed",
                    }:
                        finalized = True
                        logger.info(
                            "[ExpertTeamLauncher] org turn finalize team=%s session=%s "
                            "source=%s trigger=%s",
                            team_id,
                            session_id,
                            source,
                            payload.get("event_type"),
                        )
                        diagnostics.mark(f"{payload.get('event_type')}_received_finalize_begin")
                        await runtime.finalize(team_name=team_id, session_id=session_id)
                        diagnostics.mark("finalize_end")
                        break
                    diagnostics.phase = "stream_relay"
                    relayed = await self._relay_expert_chunk(
                        chunk,
                        team_id=team_id,
                        session_id=session_id,
                        channel_id=resolved_channel_id,
                        round_id=round_id,
                        frame_sequence=frame_sequence,
                        source=source,
                        summary_task_id=summary_task_id,
                    )
                    diagnostics.phase = "stream_wait"
                    if relayed is not None:
                        if relayed.get("event_type") in {
                            "chat.llm_call_end", "chat.tool_call", "chat.tool_result", "chat.final", "chat.error",
                        }:
                            logger.info(
                                "[OrgTurnDiagnostics] team=%s session=%s request=%s source=%s "
                                "event=%s tool=%s frame=%s",
                                team_id, session_id, round_id, source, relayed.get("event_type"),
                                relayed.get("tool_name"), frame_sequence,
                            )
                        frame_sequence += 1
                        if relayed.get("role") == "leader":
                            event_type = relayed.get("event_type")
                            content = relayed.get("content")
                            if event_type == "chat.delta" and isinstance(content, str):
                                leader_text_parts.append(content)
                            elif event_type == "chat.final":
                                saw_leader_final = True
                                if isinstance(content, str):
                                    leader_final_parts.append(content)
                diagnostics.mark("stream_loop_exited")
            finally:
                close = getattr(stream, "aclose", None)
                if callable(close):
                    diagnostics.mark("stream_close_begin")
                    await close()
                    diagnostics.mark("stream_close_end")
            if not saw_leader_final and (
                leader_text_parts or source == "org_expert_direct"
            ):
                await self.push_expert_payload(
                    {
                        "event_type": "chat.final",
                        "content": "".join(leader_text_parts),
                        "role": "leader",
                    },
                    team_id=team_id,
                    session_id=session_id,
                    channel_id=resolved_channel_id,
                    round_id=round_id,
                    frame_sequence=frame_sequence,
                    source=source,
                )
                frame_sequence += 1
            # Commit results before acknowledging this turn to the scheduler.
            from jiuwenswarm.server.runtime.organization_owner_results import capture_child_completion

            try:
                diagnostics.mark("result_capture_begin")
                await capture_child_completion(
                    session_id, team_id, getattr(agent, "team_backend", None),
                    "\n".join(leader_final_parts) if leader_final_parts else "".join(leader_text_parts),
                    round_id,
                )
                diagnostics.mark("result_capture_end")
            except Exception:
                logger.warning("[ExpertTeamLauncher] result capture failed team=%s session=%s",
                               team_id, session_id, exc_info=True)
            # A final segment can precede a last tool call; end the Team turn explicitly.
            diagnostics.mark("turn_completed_push_begin")
            await self.push_expert_payload(
                {"event_type": "org.turn_completed", "team_id": team_id},
                team_id=team_id,
                session_id=session_id,
                channel_id=resolved_channel_id,
                round_id=round_id,
                frame_sequence=frame_sequence,
                source=source,
            )
            diagnostics.mark("turn_completed_push_end")
            frame_sequence += 1
            return True
        except ExpertTeamSessionError:
            raise
        except Exception as exc:
            logger.warning(
                "[ExpertTeamLauncher] organization background turn failed "
                "team=%s session=%s source=%s",
                team_id,
                session_id,
                source,
                exc_info=True,
            )
            if source != "org_expert_direct":
                await self.push_expert_payload(
                    {
                        "event_type": "chat.error",
                        "error": str(exc),
                        "role": "leader",
                    },
                    team_id=team_id,
                    session_id=session_id,
                    channel_id=resolved_channel_id,
                    round_id=round_id,
                    frame_sequence=frame_sequence,
                    source=source,
                )
                frame_sequence += 1
            return False
        finally:
            diagnostics.mark("cleanup_begin")
            try:
                try:
                    if source in {"org_root_background", "org_root_delivery"} and registered:
                        if owner_is_stopped(session_id, team_id):
                            from jiuwenswarm.server.runtime.organization_owner_results import queue_owner_notification

                            try:
                                await queue_owner_notification(session_id, team_id, source, inputs)
                            except Exception:
                                logger.warning("[ExpertTeamLauncher] cleanup notification failed team=%s session=%s",
                                               team_id, session_id, exc_info=True)
                    diagnostics.mark("history_flush_begin")
                    await self._flush_expert_history(session_id, team_id, round_id)
                    diagnostics.mark("history_flush_end")
                finally:
                    if ran_turn and activation is not None:
                        if not finalized:
                            logger.info(
                                "[ExpertTeamLauncher] org turn finalize team=%s session=%s "
                                "source=%s trigger=finally",
                                team_id,
                                session_id,
                                source,
                            )
                            diagnostics.mark("cleanup_finalize_begin")
                            await runtime.finalize(team_name=team_id, session_id=session_id)
                            diagnostics.mark("cleanup_finalize_end")
                        current = await runtime.pool.get(team_id)
                        interact_gate = getattr(current, "interact_gate", None)
                        close_and_drain = getattr(interact_gate, "close_and_drain", None)
                        if callable(close_and_drain):
                            diagnostics.mark("interact_gate_drain_begin")
                            await close_and_drain()
                            diagnostics.mark("interact_gate_drain_end")
                        diagnostics.mark("session_post_run_begin")
                        await activation.session.post_run()
                        diagnostics.mark("session_post_run_end")
            finally:
                try:
                    if registered:
                        diagnostics.mark("processing_end_push_begin")
                        await self.push_expert_payload(
                            {"event_type": "chat.processing_status", "is_processing": False},
                            team_id=team_id, session_id=session_id, channel_id=resolved_channel_id,
                            round_id=round_id, frame_sequence=frame_sequence, source=source,
                        )
                        diagnostics.mark("processing_end_push_end")
                except Exception:
                    # Cleanup delivery must not replace the turn's outcome.
                    logger.warning("[ExpertTeamLauncher] turn cleanup status delivery failed team=%s session=%s",
                                   team_id, session_id, exc_info=True)
                finally:
                    if registered:
                        # Both operations are keyed by asyncio.current_task().
                        unregister_turn()
                    diagnostics.mark("cleanup_end")
                    try:
                        await diagnostics.stop()
                    except Exception:
                        logger.warning("Diagnostic cleanup failed: team=%s", team_id, exc_info=True)

    async def _relay_expert_chunk(
        self,
        chunk: Any,
        *,
        team_id: str,
        session_id: str,
        channel_id: str,
        round_id: str,
        frame_sequence: int = 0,
        source: str = "org_expert_background",
        summary_task_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Convert one Team output frame to a team-attributed server push."""
        from openjiuwen.agent_teams.schema.team import TeamRole

        from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
            _TEAM_ATTRIBUTED_EVENT_TYPES,
            _enrich_teammate_event,
            _is_leader_output,
            _is_teammate_output,
            _truncate_team_tool_result_event,
        )
        from jiuwenswarm.server.utils.stream_utils import decode_stream_chunk
        from jiuwenswarm.server.runtime.session.history_io import run_stream_parser

        is_leader = _is_leader_output(chunk)
        is_teammate = _is_teammate_output(chunk)
        if not is_leader and not is_teammate:
            return None
        parsed = await run_stream_parser(
            decode_stream_chunk, chunk, projection_parent_session_id=session_id,
        )
        if parsed is None or parsed.get("event_type") not in _TEAM_ATTRIBUTED_EVENT_TYPES:
            return None

        if is_teammate:
            parsed = _enrich_teammate_event(parsed, chunk)
        else:
            parsed["role"] = TeamRole.LEADER.value
        parsed = _truncate_team_tool_result_event(parsed)
        if source == "org_summary_background" and parsed.get("event_type") == "chat.error":
            notify = getattr(self._organization_runtime, "notify_summary_member_failure", None)
            if callable(notify):
                try:
                    await notify(
                        team_id=team_id, session_id=session_id,
                        member_name=str(parsed.get("member_name") or "summary-leader"),
                        reason=str(parsed.get("error") or "Summary execution failed"),
                        turn_id=f"{round_id}:{frame_sequence}",
                        summary_task_id=summary_task_id,
                    )
                except Exception:
                    logger.exception("[ExpertTeamLauncher] Summary failure notification failed team=%s", team_id)
        await self.push_expert_payload(
            parsed,
            team_id=team_id,
            session_id=session_id,
            channel_id=channel_id,
            round_id=round_id,
            frame_sequence=frame_sequence,
            source=source,
        )
        return parsed

    async def push_expert_payload(
        self,
        payload: dict[str, Any],
        *,
        team_id: str,
        session_id: str,
        channel_id: str,
        round_id: str,
        frame_sequence: int,
        source: str = "org_expert_background",
    ) -> bool:
        from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
            _tag_team_output_origin,
        )

        from jiuwenswarm.server.runtime.group_execution import project_group_stream_event

        parsed = await project_group_stream_event(session_id, dict(payload))
        if parsed is None:
            return True
        parsed["rid"] = round_id
        # WebGateway preserves request_id, not rid. Keep the browser turn
        # stable while the outer push ID remains unique for each frame.
        parsed["request_id"] = round_id
        parsed["source"] = source
        parsed = _tag_team_output_origin(parsed, team_id)
        # Lifecycle frames are outside the model-output tagger's allowlist.
        # They still need the same team identity as the corresponding output.
        parsed["team_id"] = team_id
        parsed["team_name"] = team_id
        if _is_group_organization_owner(session_id, team_id):
            parsed["swarm_group_owner"] = True
        await self._persist_expert_history(
            parsed,
            team_id=team_id,
            session_id=session_id,
            channel_id=channel_id,
            round_id=round_id,
        )

        try:
            delivered = await self._get_push_transport().send_push(
                {
                    "request_id": f"{round_id}:{frame_sequence}",
                    "channel_id": channel_id,
                    "session_id": session_id,
                    "payload": parsed,
                    "is_complete": False,
                }
            )
            if parsed.get("event_type") in {"chat.processing_status", "org.turn_completed"}:
                logger.info(
                    "[OrgTurnDiagnostics] team=%s session=%s request=%s source=%s "
                    "event=%s is_processing=%s delivered=%s frame=%s",
                    team_id, session_id, round_id, source, parsed.get("event_type"),
                    parsed.get("is_processing"), delivered, frame_sequence,
                )
        except Exception as exc:
            logger.warning(
                "[ExpertTeamLauncher] expert output push raised team=%s session=%s",
                team_id,
                session_id,
                exc_info=True,
            )
            if source == "org_expert_direct":
                raise RuntimeError("failed to deliver direct expert output") from exc
            return False
        if not delivered:
            logger.warning(
                "[ExpertTeamLauncher] expert output push failed team=%s session=%s",
                team_id,
                session_id,
            )
            if source == "org_expert_direct":
                raise RuntimeError("failed to deliver direct expert output")
            return False

        return True

    async def _persist_expert_history(
        self,
        payload: dict[str, Any],
        *,
        team_id: str,
        session_id: str,
        channel_id: str,
        round_id: str,
    ) -> None:
        """Persist organization output independently of Web delivery."""
        from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
            _TEAM_ATTRIBUTED_EVENT_TYPES,
            _UnattendedTeamRoundHistoryWriter,
        )

        event_type = str(payload.get("event_type") or "")
        if event_type == "org.turn_completed":
            await self._flush_expert_history(session_id, team_id, round_id)
            return
        if event_type not in _TEAM_ATTRIBUTED_EVENT_TYPES:
            return
        role = str(payload.get("role") or "leader")
        member_name = str(payload.get("member_name") or "team_leader")
        key = (session_id, team_id, round_id, role, member_name)
        writer = self._history_writers.get(key)
        if writer is None:
            writer = _UnattendedTeamRoundHistoryWriter(
                channel_id=channel_id,
                session_id=session_id,
                request_id=f"{round_id}:{team_id}:{role}:{member_name}",
                cross_session_marker=None,
                event_metadata={
                    "team_id": team_id,
                    "team_name": team_id,
                    "source": payload.get("source"),
                    "role": role,
                    "member_name": member_name,
                    "request_id": round_id,
                    "rid": round_id,
                    **({"swarm_group_owner": True} if payload.get("swarm_group_owner") else {}),
                },
            )
            self._history_writers[key] = writer
        try:
            await writer.observe(payload)
        except Exception:
            logger.warning(
                "[ExpertTeamLauncher] history persist failed team=%s session=%s round=%s",
                team_id, session_id, round_id, exc_info=True,
            )

    async def _flush_expert_history(self, session_id: str, team_id: str, round_id: str) -> None:
        """Close each member's history buffer when a turn finishes or fails."""
        keys = [key for key in self._history_writers if key[:3] == (session_id, team_id, round_id)]
        for key in keys:
            writer = self._history_writers.pop(key)
            try:
                await writer.flush_pending_final()
                await writer.flush_pending_reasoning()
            except Exception:
                logger.warning(
                    "[ExpertTeamLauncher] history flush failed team=%s session=%s round=%s",
                    team_id, session_id, round_id, exc_info=True,
                )

    async def _resolve_donor_backend(
        self,
        *,
        session_id: str,
        team_id: str,
        share_db_from_team_id: str | None,
    ) -> Any | None:
        runtime = self._get_runtime()
        donor_id = str(share_db_from_team_id or "").strip()
        donor_backend = None
        if donor_id:
            entry = await runtime.pool.get(donor_id)
            if entry is not None:
                donor_backend = getattr(entry.agent, "team_backend", None)
        if donor_backend is None or getattr(donor_backend, "db", None) is None:
            teams_for_session = getattr(runtime.pool, "teams_for_session", None)
            if callable(teams_for_session):
                for entry in await teams_for_session(session_id):
                    if getattr(entry, "team_name", None) == team_id:
                        continue
                    candidate = getattr(entry.agent, "team_backend", None)
                    if candidate is not None and getattr(candidate, "db", None) is not None:
                        donor_backend = candidate
                        break
        if donor_backend is None or getattr(donor_backend, "db", None) is None:
            logger.warning(
                "[ExpertTeamLauncher] no donor TeamDatabase session=%s team=%s "
                "share_db_from=%s",
                session_id,
                team_id,
                donor_id or None,
            )
        return donor_backend

    async def _build_enriched_spec(
        self,
        *,
        team_id: str,
        session_id: str,
        agent_group_name: str,
        agent_group_package: Any,
        display_name: str | None,
        channel_id: str | None = None,
        shared_db: Any | None = None,
        enable_organization: bool | None = None,
        leader_tools: list[Any] | None = None,
        leader_rails: list[Any] | None = None,
        leader_prompt_suffix: str = "",
        extra_capabilities: list[str] | None = None,
    ) -> Any:
        """Base Team Spec from config, then AgentGroup overlay via assembly."""
        from jiuwenswarm.agents.harness.team.team_manager import TeamManager
        from jiuwenswarm.agents.swarm.assembly import enrich_team_spec_for_swarm
        from jiuwenswarm.agents.swarm.config import resolve_team_config
        from jiuwenswarm.server.runtime.extension_package_manager import (
            resolve_agent_group_display_identity,
        )

        config_base = await resolve_team_config(session_id)
        spec = TeamManager.load_default_team_spec(session_id, config_base=config_base)
        updates: dict[str, Any] = {"team_name": team_id, "lifecycle": "persistent"}
        metadata = dict(getattr(spec, "metadata", None) or {})
        metadata["agent_group_name"] = agent_group_name
        identity = resolve_agent_group_display_identity(agent_group_name)
        if identity is not None:
            # Team specs are checkpointed by the runtime, including metadata.
            metadata["team_group_identity"] = identity
        metadata["expert_team"] = True
        metadata["capabilities"] = list(agent_group_package.capabilities)
        if channel_id:
            metadata["channel_id"] = str(channel_id)
        if display_name:
            metadata["display_name"] = display_name
        updates["metadata"] = metadata
        spec = spec.model_copy(update=updates)

        # NOTE (D-20261105-1041 KD3, documented semantics): this launch path
        # carries no project_dir concept, so expert-org member sandboxes mount
        # no project directory — the policy builder's project-dir slot stays
        # unset here (NOT the agent-server cwd: no project_dir is threaded and
        # the injection itself passes None, which skips the cwd fallback only
        # when the request carried none; see _build_member_sandbox_specs).
        # Members still see team mounts. Threading project_dir through the
        # expert-org launch chain is tracked as a follow-up.
        enrich_team_spec_for_swarm(
            spec,
            session_id=session_id,
            mode="team",
            channel_id=channel_id,
            request_metadata={"mode": "team", "agent_group_name": agent_group_name},
            agent_group_name=agent_group_name,
            agent_group_package=agent_group_package,
            config_base=config_base,
        )
        metadata = dict(getattr(spec, "metadata", None) or {})
        metadata["capabilities"] = list(
            dict.fromkeys(
                [
                    *metadata.get("capabilities", []),
                    *(extra_capabilities or []),
                ]
            )
        )
        spec.metadata = metadata
        if shared_db is not None:
            _align_spec_storage(spec, shared_db)
        if (
            enable_organization is not None
            and "enable_organization" in type(spec).model_fields
        ):
            spec.enable_organization = enable_organization
        if leader_tools:
            leader_agent = spec.agents["leader"]
            leader_agent.tools = [*(leader_agent.tools or []), *leader_tools]
        if leader_rails:
            leader_agent = spec.agents["leader"]
            leader_agent.rails = [*(leader_agent.rails or []), *leader_rails]
        if leader_prompt_suffix:
            spec.leader = spec.leader.model_copy(
                update={
                    "prompt": (spec.leader.prompt or "")
                    + "\n"
                    + leader_prompt_suffix
                }
            )
        from jiuwenswarm.agents.harness.common.memory.team_memory_members import prepare_team_memory

        await prepare_team_memory(
            getattr(spec, "build_context", None), seed=getattr(spec, "build_context_seed", None),
        )
        return spec

    async def _materialize_expert_team_in_db(
        self,
        agent: Any,
        *,
        team_id: str,
        agent_group_name: str,
        instruction: str,
        display_name: str | None,
        spec: Any,
    ) -> None:
        backend = getattr(agent, "team_backend", None)
        if backend is None:
            raise ValueError(f"activate returned no team_backend for team: {team_id}")

        build_team = getattr(backend, "build_team", None)
        if not callable(build_team):
            raise ValueError(f"expert team backend has no build_team for team: {team_id}")

        team_display, team_desc, leader_display, leader_desc = _team_build_labels(
            team_id=team_id,
            agent_group_name=agent_group_name,
            instruction=instruction,
            display_name=display_name,
            spec=spec,
        )
        await build_team(
            display_name=team_display,
            desc=team_desc,
            leader_display_name=leader_display,
            leader_desc=leader_desc,
        )

    @staticmethod
    def _verify_shared_database(agent: Any, donor_backend: Any) -> None:
        backend = getattr(agent, "team_backend", None)
        if backend is None:
            raise ValueError("expert team has no team_backend")

        donor_db = getattr(donor_backend, "db", None)
        if donor_db is None:
            raise ValueError("donor team has no TeamDatabase")

        if backend.db is not donor_db:
            raise ValueError(
                "expert team must use the owner's shared TeamDatabase instance"
            )

        task_manager = getattr(backend, "task_manager", None)
        if task_manager is not None and getattr(task_manager, "db", None) is not donor_db:
            raise ValueError(
                "expert team task_manager must use the shared TeamDatabase instance"
            )

        message_manager = getattr(backend, "message_manager", None)
        if message_manager is not None and getattr(message_manager, "db", None) is not donor_db:
            raise ValueError(
                "expert team message_manager must use the shared TeamDatabase instance"
            )

    async def restore(
        self, *, team_id: str, session_id: str, organization: Any, db: Any,
        channel_id: str | None = None,
    ) -> Any:
        """Cold-recover an invited Team under its original ID, without an LLM turn."""
        from jiuwenswarm.server.runtime.team_organization_history import organization_enabled
        from jiuwenswarm.server.runtime.team_organization_identity_store import load_organization_team_identity
        from openjiuwen.agent_teams.experts import load_agent_group_package_bundle

        if not organization_enabled():
            raise ValueError("Team Organization is disabled")
        if team_id == organization.owner_team_id or not any(
            leader.team_id == team_id for leader in organization.leaders
        ):
            raise ValueError("target is not an invited expert in this organization")
        lock = _recovery_locks.setdefault(team_id, asyncio.Lock())
        async with lock:
            if not organization_enabled():
                raise ValueError("Team Organization is disabled")
            runtime = self._get_runtime()
            from jiuwenswarm.server.runtime.organization_packages import team_package_availability
            from jiuwenswarm.server.runtime.extension_package_manager import AgentGroupPackageError

            availability = team_package_availability(team_id)
            if availability.get("available") is False:
                raise AgentGroupPackageError(
                    "The expert AgentGroup is not installed or unavailable; reinstall it to resume this Team.",
                    availability["unavailable_reason"],
                )
            entry = await runtime.pool.get(team_id)
            if entry is not None:
                if entry.current_session_id != session_id:
                    raise ValueError("target expert team is bound to another session")
                metadata = getattr(getattr(entry.agent, "spec", None), "metadata", None) or {}
                status = team_package_availability(team_id, str(metadata.get("agent_group_name") or ""))
                if status.get("available") is False:
                    raise AgentGroupPackageError(
                        "Expert package is not installed; reinstall it first.",
                        status["unavailable_reason"],
                    )
                backend = getattr(entry.agent, "team_backend", None)
                if (
                    backend is None or backend.db is not db
                    or getattr(getattr(backend, "org_task_manager", None), "organization_id", None)
                    != organization.organization_id
                ):
                    raise ValueError("existing expert has an incompatible organization binding")
                return backend
            team = await db.team.get_team(team_id)
            if team is None:
                raise ValueError("persisted expert team is missing")
            identity = load_organization_team_identity(team_id)
            group_name = identity.get("agent_group_name", "")
            if not group_name:
                label = str(getattr(team, "display_name", "") or "").strip()
                group_name = await self._legacy_group_name(label)
            package_dir = await self._locate_group(group_name)
            package = await asyncio.to_thread(load_agent_group_package_bundle, package_dir)
            channel = _resolve_launch_channel_id(channel_id, session_id)
            spec = await self._build_enriched_spec(
                team_id=team_id, session_id=session_id, agent_group_name=group_name,
                agent_group_package=package, display_name=getattr(team, "display_name", None),
                channel_id=channel, shared_db=db,
            )
            self.ensure_turn_runner_installed()
            if not organization_enabled():
                raise ValueError("Team Organization is disabled")
            from jiuwenswarm.enterprise.team.member_limits import resolve_session_member_limit

            quota_limit, quota_owner = await resolve_session_member_limit(session_id)
            try:
                activation = await runtime.activate(spec, session_id)
                await self._locate_group(group_name)
                agent = getattr(activation, "agent", None)
                _attach_expert_member_guard(
                    agent, team_id=team_id, limit=quota_limit, owner=quota_owner,
                )
                backend = getattr(agent, "team_backend", None)
                if (
                    backend is None or backend.db is not db
                    or getattr(getattr(backend, "org_task_manager", None), "organization_id", None)
                    != organization.organization_id
                ):
                    raise ValueError("recovered expert has an incompatible organization binding")
                if not await runtime.pause(team_name=team_id, session_id=session_id):
                    raise ValueError("recovered expert could not enter the paused state")
                self._team_channels[(session_id, team_id)] = channel
                return backend
            except Exception:
                await self.stop(team_id=team_id, session_id=session_id)
                raise

    async def launch(
        self,
        *,
        organization_id: str,
        agent_group_name: str,
        session_id: str,
        display_name: str | None = None,
        channel_id: str | None = None,
        share_db_from_team_id: str | None = None,
        team_id: str | None = None,
        enable_organization: bool | None = None,
        leader_tools: list[Any] | None = None,
        leader_rails: list[Any] | None = None,
        leader_prompt_suffix: str = "",
        extra_capabilities: list[str] | None = None,
    ) -> LaunchedExpertTeam:
        group_name = str(agent_group_name or "").strip()
        if not group_name:
            raise ValueError("agent_group_name is required")
        if not str(organization_id or "").strip():
            raise ValueError("organization_id is required")
        if not str(session_id or "").strip():
            raise ValueError("session_id is required")
        from jiuwenswarm.enterprise.capabilities.experts.request_packages import require_allowed

        require_allowed("agent_group", group_name)
        self.ensure_turn_runner_installed()

        from openjiuwen.agent_teams.experts import (
            load_agent_group_package_bundle,
        )
        package_dir = await self._locate_group(group_name)
        agent_group_package = await asyncio.to_thread(load_agent_group_package_bundle, package_dir)
        team_id = str(team_id or "").strip() or await self._allocate_team_id()
        runtime = self._get_runtime()
        resolved_channel = _resolve_launch_channel_id(channel_id, session_id)
        logger.info(
            "[ExpertTeamLauncher] resolved output channel team=%s session=%s "
            "channel=%s explicit=%s",
            team_id,
            session_id,
            resolved_channel,
            bool(str(channel_id or "").strip()),
        )
        donor_backend = await self._resolve_donor_backend(
            session_id=session_id,
            team_id=team_id,
            share_db_from_team_id=share_db_from_team_id,
        )
        shared_db = getattr(donor_backend, "db", None) if donor_backend is not None else None

        activation_attempted = False
        try:
            spec = await self._build_enriched_spec(
                team_id=team_id,
                session_id=session_id,
                agent_group_name=group_name,
                agent_group_package=agent_group_package,
                display_name=display_name,
                channel_id=resolved_channel,
                shared_db=shared_db,
                enable_organization=enable_organization,
                leader_tools=leader_tools,
                leader_rails=leader_rails,
                leader_prompt_suffix=leader_prompt_suffix,
                extra_capabilities=extra_capabilities,
            )
            quota_limit, quota_owner = await _resolve_expert_member_quota(
                session_id=session_id, spec=spec,
            )
            activation_attempted = True
            activation = await runtime.activate(spec, session_id)
            await self._locate_group(group_name)
            agent = getattr(activation, "agent", None)
            if agent is None:
                raise ValueError(f"activate returned no agent for team: {team_id}")

            _attach_expert_member_guard(
                agent, team_id=team_id, limit=quota_limit, owner=quota_owner,
            )

            if donor_backend is not None:
                await self._materialize_expert_team_in_db(
                    agent,
                    team_id=team_id,
                    agent_group_name=group_name,
                    instruction=agent_group_package.instruction,
                    display_name=display_name,
                    spec=spec,
                )
                self._verify_shared_database(agent, donor_backend)

            try:
                save_organization_team_identity(
                    team_id, agent_group_name=group_name,
                    display_name=str(display_name or group_name).strip(),
                )
            except Exception:
                logger.warning(
                    "[ExpertTeamLauncher] identity persistence failed; keeping activated expert team=%s session=%s",
                    team_id, session_id, exc_info=True,
                )

            # Design: expert Team should sit PAUSED without an idle LLM warm-up.
            pause = getattr(runtime, "pause", None)
            if callable(pause):
                try:
                    await pause(team_name=team_id, session_id=session_id)
                except Exception as exc:  # pragma: no cover - best effort
                    logger.warning(
                        "[ExpertTeamLauncher] pause after activate failed team=%s: %s",
                        team_id,
                        exc,
                    )

            self._team_channels[(session_id, team_id)] = resolved_channel
            launched = LaunchedExpertTeam(
                team_id=team_id,
                leader_id=_leader_id_from_agent(agent, team_id),
                capabilities=_capabilities_from_agent(agent),
                agent_group_name=group_name,
            )
            logger.info(
                "[ExpertTeamLauncher] launched org=%s session=%s team_id=%s "
                "leader_id=%s agent_group=%s share_db_from=%s channel=%s",
                organization_id,
                session_id,
                launched.team_id,
                launched.leader_id,
                group_name,
                share_db_from_team_id,
                resolved_channel,
            )
            return launched
        except Exception:
            if activation_attempted:
                await self.stop(team_id=team_id, session_id=session_id)
            raise

    async def stop(self, *, team_id: str, session_id: str) -> None:
        name = str(team_id or "").strip()
        if not name:
            return
        runtime = self._get_runtime()
        self._team_channels.pop((session_id, name), None)
        stop_team = getattr(runtime, "stop_team", None)
        if not callable(stop_team):
            return
        try:
            await stop_team(team_name=name, session_id=session_id)
        except Exception as exc:
            logger.warning(
                "[ExpertTeamLauncher] stop_team failed team=%s session=%s: %s",
                name,
                session_id,
                exc,
            )


__all__ = [
    "JiuwenExpertTeamLauncher",
    "LaunchedExpertTeam",
]

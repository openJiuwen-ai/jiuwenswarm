# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Team implementation of the Runtime Session lifecycle port."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

from jiuwenswarm.common.host_services import send_runtime_push
from jiuwenswarm.runtime.session.model import (
    ExecutionLifecycleContext,
    SessionLifecycleContext,
)
from jiuwenswarm.server.runtime.session.history_io import run_history_io
from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata_async

if TYPE_CHECKING:
    from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse

logger = logging.getLogger(__name__)

TEAM_PAUSE_UNCONFIRMED = "pause_unconfirmed"


def team_pause_message(request: AgentRequest, outcome: str, *, resumable: bool) -> str:
    """Return the localized acknowledgement for a Team pause outcome."""
    from jiuwenswarm.common.i18n import t
    from jiuwenswarm.enterprise.config.preferred_language import resolve_preferred_language, resolve_turn_language

    if outcome == TEAM_PAUSE_UNCONFIRMED:
        key = "team.pause_unconfirmed"
    elif resumable:
        key = "team.paused"
    else:
        key = "team.pause_idle"
    return t(key, language=resolve_turn_language(request, resolve_preferred_language()))


def unconfirmed_team_pause_response(request: AgentRequest) -> AgentResponse:
    """Reject a Team pause without claiming that the active turn has ended."""
    from jiuwenswarm.common.schema.agent import AgentResponse

    return AgentResponse(
        request_id=request.request_id,
        channel_id=request.channel_id,
        ok=True,
        payload={
            "event_type": "chat.interrupt_result",
            "intent": "pause",
            "success": False,
            "message": team_pause_message(request, TEAM_PAUSE_UNCONFIRMED, resumable=False),
            "work_stopped": False,
            "resumable": False,
            "outcome": TEAM_PAUSE_UNCONFIRMED,
        },
        metadata=request.metadata,
    )


class _TeamLifecycleManager(Protocol):
    """Define the Team runtime operations required by the lifecycle adapter."""

    def set_round_state_reporter(
        self,
        reporter: Callable[[str, int, bool], None] | None,
    ) -> None:
        """Attach the Runtime observer for active versus parked Team rounds."""
        ...

    def remove_waiter(
        self,
        session_id: str,
        request_id: str,
        *,
        generation: int | None = None,
    ) -> None:
        """Remove one response waiter from the matching Session generation."""
        ...

    async def pause_session_runtime(
        self,
        session_id: str,
        reason: str = "",
        *,
        generation: int | None = None,
        expected_request_ids: frozenset[str] | None = None,
    ) -> Any:
        """Pause runtime resources owned by the matching Session generation.

        Returns ``PauseSessionResult`` (or a legacy bool from stubs).
        """
        ...

    def begin_request_stop(
        self,
        session_id: str,
    ) -> None:
        """Hold new team input until the caller's pause teardown finishes."""
        ...

    def end_request_stop(
        self,
        session_id: str,
    ) -> None:
        """Release one ``begin_request_stop`` hold for the session."""
        ...

    async def stop_session_runtime(
        self,
        session_id: str,
        reason: str = "",
        *,
        stop_runner: bool = True,
        generation: int | None = None,
    ) -> bool:
        """Stop runtime resources owned by the matching Session generation."""
        ...

    def has_waiters(self, session_id: str) -> bool:
        """Return whether any Session observers can receive an in-process event."""
        ...

    async def broadcast_event(
        self,
        session_id: str,
        event: dict[str, Any],
        *,
        channel_id: str | None = None,
    ) -> bool:
        """Deliver a Session event to registered consumers."""
        ...

    def is_generation_running(self, session_id: str, generation: int) -> bool:
        """Return whether the matching Session generation has active work."""
        ...

    async def reseed_member_registry(
        self,
        session_id: str,
    ) -> bool:
        """Re-baseline the parked leader's member statuses from the database."""
        ...


class _RoundStateCoordinator(Protocol):
    """Define Coordinator state transitions reported by Team rounds."""

    def resume_waiting_for_input(self, session_id: str, generation: int) -> None:
        """Mark parked persistent executions running for a new Team round."""
        ...

    def mark_session_waiting_for_input(
        self,
        session_id: str,
        generation: int,
    ) -> None:
        """Park persistent executions after a Team round becomes idle."""
        ...


class TeamSessionLifecycleAdapter:
    """Map Runtime lifecycle orchestration to generation-aware Team resources."""

    def __init__(
        self,
        coordinator: _RoundStateCoordinator,
        team_manager: _TeamLifecycleManager | None = None,
    ) -> None:
        if team_manager is None:
            from jiuwenswarm.agents.harness.team import get_team_manager

            team_manager = get_team_manager()
        self._team_manager = team_manager
        self._coordinator = coordinator
        self._team_manager.set_round_state_reporter(self._report_round_state)

    def _report_round_state(
        self,
        session_id: str,
        generation: int,
        running: bool,
    ) -> None:
        """Reflect Team round activity on persistent Runtime executions."""
        if running:
            self._coordinator.resume_waiting_for_input(session_id, generation)
        else:
            self._coordinator.mark_session_waiting_for_input(session_id, generation)

    async def remove_response_waiter(
        self,
        context: ExecutionLifecycleContext,
        *,
        reason: str,
    ) -> None:
        """Remove only the waiter owned by the supplied execution."""
        del reason
        self._team_manager.remove_waiter(
            context.session.session_id,
            context.request_id,
            generation=context.session.generation,
        )

    async def pause_session(
        self,
        context: SessionLifecycleContext,
        *,
        reason: str,
        channel_id: str | None = None,
        expected_request_ids: frozenset[str] | None = None,
    ) -> Any:
        """Return structured pause result for the matching Team generation."""
        del channel_id
        return await self._team_manager.pause_session_runtime(
            context.session_id,
            reason,
            generation=context.generation,
            expected_request_ids=expected_request_ids,
        )

    def begin_request_stop(self, session_id: str) -> None:
        """Hold new team input until the caller's pause teardown finishes."""
        self._team_manager.begin_request_stop(session_id)

    def end_request_stop(self, session_id: str) -> None:
        """Release one ``begin_request_stop`` hold for the session."""
        self._team_manager.end_request_stop(session_id)

    async def stop_session(
        self,
        context: SessionLifecycleContext,
        *,
        reason: str,
    ) -> bool:
        """Return whether the matching Team generation was stopped."""
        return await self._team_manager.stop_session_runtime(
            context.session_id,
            reason,
            generation=context.generation,
        )

    async def publish_pause_completed(
        self,
        session_id: str,
        *,
        generation: int | None,
        channel_id: str | None = None,
    ) -> None:
        """Park surviving observers and publish persisted member and session pause states."""
        if generation is not None:
            self._coordinator.mark_session_waiting_for_input(session_id, generation)
        try:
            # Core persists PAUSED member statuses on pause while the parked
            # leader keeps the previous cycle's in-memory roster, so the busy
            # judgment behind the runtime snapshot would keep reporting
            # execution until the next run cycle. Re-baseline from the
            # database now, through the agent's public contract; a failure
            # here must not block the paused-state publish below.
            await self._team_manager.reseed_member_registry(session_id)
        except Exception:
            logger.warning(
                "Failed to reseed Team member registry after pause: session_id=%s",
                session_id,
                exc_info=True,
            )
        try:
            await self._publish_paused_members(session_id, channel_id=channel_id)
        except Exception:
            logger.warning("Failed to synchronize paused Team members: session_id=%s", session_id, exc_info=True)

        logger.info(
            "[TeamProcessingStatus] generated: source=pause_completed channel_id=%s "
            "session_id=%s generation=%s is_processing=False is_complete=True",
            channel_id,
            session_id,
            generation,
        )
        terminal_event = {
            "event_type": "chat.processing_status",
            "session_id": session_id,
            "is_processing": False,
            "is_complete": True,
        }
        delivered = await self._push_pause_event(session_id, terminal_event, channel_id=channel_id)
        if not delivered and self._team_manager.has_waiters(session_id):
            # In-process consumers can outlive a Team execution without a connected Gateway.
            delivered = await self._team_manager.broadcast_event(session_id, terminal_event, channel_id=channel_id)
        if not delivered:
            logger.warning("Team pause completion push not delivered: session_id=%s", session_id)

    async def _publish_paused_members(self, session_id: str, *, channel_id: str | None) -> None:
        """Record paused member states for replay and push them to live clients."""
        from openjiuwen.agent_teams.schema.status import MemberStatus

        from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import TeamMonitorHandler
        from jiuwenswarm.server.runtime.agent_adapter.team_helpers import _persist_team_history_event

        metadata = await get_session_metadata_async(session_id, enable_writeback=False)
        team_name = str(metadata.get("team_name") or "").strip()
        if not team_name:
            return

        members = await TeamMonitorHandler.get_member_list_from_db(team_name, exclude_leader=True)
        for member in members or ():
            if member["status"] != MemberStatus.PAUSED.value:
                continue
            event = {
                "event_type": "team.member",
                "session_id": session_id,
                "event": {
                    "type": "team.member.status_changed",
                    "team_id": team_name,
                    "member_id": member["member_id"],
                    "new_status": member["status"],
                },
            }
            try:
                await run_history_io(_persist_team_history_event, channel_id, session_id, event)
            except Exception:
                logger.warning(
                    "Failed to record paused Team member: session_id=%s member_id=%s",
                    session_id,
                    member["member_id"],
                    exc_info=True,
                )
            await self._push_pause_event(session_id, event, channel_id=channel_id)

    @staticmethod
    async def _push_pause_event(
        session_id: str,
        event: dict[str, Any],
        *,
        channel_id: str | None,
    ) -> bool:
        """Send a pause event through the host and return whether it was delivered."""
        try:
            return await send_runtime_push(
                {
                    "request_id": "",
                    "channel_id": (channel_id or "").strip() or "web",
                    "session_id": session_id,
                    "payload": event,
                },
            )
        except Exception:
            logger.warning(
                "Failed to push Team pause event: session_id=%s event_type=%s",
                session_id,
                event.get("event_type"),
                exc_info=True,
            )
            return False

    def is_running(self, context: SessionLifecycleContext) -> bool:
        """Return whether the matching Team generation has active work."""
        return self._team_manager.is_generation_running(
            context.session_id,
            context.generation,
        )


__all__ = ["TeamSessionLifecycleAdapter"]

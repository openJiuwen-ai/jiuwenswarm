# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Team implementation of the Runtime Session lifecycle port."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any, Protocol

from jiuwenswarm.common.host_services import send_runtime_push
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.runtime.session.model import (
    ExecutionLifecycleContext,
    SessionLifecycleContext,
    RuntimeSessionSnapshot,
    RuntimeSessionState,
)
from jiuwenswarm.server.runtime.session.history_io import run_history_io
from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata_async

logger = logging.getLogger(__name__)

_RETIREMENT_RETRY_DELAYS = (0, 0.25, 1.0)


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

    def snapshot_session(self, session_id: str) -> RuntimeSessionSnapshot | None:
        """Read the current generation before publishing an owner-scoped event."""
        ...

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
        logger.info(
            "[Runtime] team_round_report session_id=%s generation=%s running=%s",
            session_id, generation, running,
        )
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

    async def publish_member_permission_retired(
        self, session_id: str, *, generation: int, delivery: AgentRequest, control_id: str,
    ) -> None:
        """Retry the exact retirement through the original caller's Host route."""
        if delivery.session_id != session_id or not delivery.channel_id.strip():
            return
        if not control_id.strip() or len(control_id) > 512:
            return
        event = {
            "event_type": "team.permission.retired",
            "session_id": session_id,
            "source": "permission_interrupt",
            "team_smart_permission_retired": True,
            "question_request_ids": [control_id],
        }
        for delay in _RETIREMENT_RETRY_DELAYS:
            await asyncio.sleep(delay)
            snapshot = self._coordinator.snapshot_session(session_id)
            if (snapshot is None or snapshot.generation != generation
                    or snapshot.state in {RuntimeSessionState.QUIESCING, RuntimeSessionState.CLOSED}):
                return
            try:
                async with asyncio.timeout(2):
                    if await send_runtime_push({
                        "request_id": "", "session_id": session_id, "channel_id": delivery.channel_id,
                        "agent_ref": delivery.agent_ref, "metadata": delivery.metadata, "payload": event,
                    }):
                        return
            except Exception:
                logger.debug("Team permission retirement notification failed", exc_info=True)
        logger.warning("Team permission retirement notification did not reach the host transport")

    async def _publish_paused_members(self, session_id: str, *, channel_id: str | None) -> None:
        """Record paused member states for replay and push them to live clients.

        Alongside each paused status frame, the member's persisted execution
        status is replayed the same way (issue #7297): the pause path can
        close a team where the round terminal was delivered before the
        execution convergence frames, and consumers tracking the migration
        sequence would otherwise stay on a stale running state. Teammates
        only — this close-up follows the paused-member push semantics
        (#6927); the leader's execution convergence is covered by the
        close-up paths in team_helpers (idle / completed, which query the
        full roster). Only the converged idle value is replayed: a stale
        failure value must never be mistaken for a fresh transition.
        """
        from openjiuwen.agent_teams.schema.status import MemberStatus

        from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import TeamMonitorHandler
        from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
            _EXECUTION_BACKSTOP_STATUSES,
            _persist_team_history_event,
        )

        metadata = await get_session_metadata_async(session_id, enable_writeback=False)
        team_name = str(metadata.get("team_name") or "").strip()
        if not team_name:
            return

        members = await TeamMonitorHandler.get_member_list_from_db(
            team_name, exclude_leader=True
        )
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

            execution = str(member.get("execution_status") or "").strip()
            if not execution or execution not in _EXECUTION_BACKSTOP_STATUSES:
                continue
            execution_event = {
                "event_type": "team.member",
                "session_id": session_id,
                "event": {
                    "type": "team.member.execution_changed",
                    "team_id": team_name,
                    "member_id": member["member_id"],
                    "new_status": execution,
                },
            }
            try:
                await run_history_io(
                    _persist_team_history_event, channel_id, session_id, execution_event,
                )
            except Exception:
                logger.warning(
                    "Failed to record paused Team member execution: session_id=%s member_id=%s",
                    session_id,
                    member["member_id"],
                    exc_info=True,
                )
            # Same delivery ladder as the terminal frame below: a pause close-up
            # can run with no host push handler (in-process consumers without a
            # connected Gateway), and the execution companion must not be lost
            # there — the terminal frame would then reach consumers alone and
            # leave the member on a stale running state (issue #7297).
            delivered = await self._push_pause_event(session_id, execution_event, channel_id=channel_id)
            if not delivered and self._team_manager.has_waiters(session_id):
                delivered = await self._team_manager.broadcast_event(
                    session_id, execution_event, channel_id=channel_id,
                )
            if not delivered:
                logger.warning(
                    "Team paused member execution push not delivered: session_id=%s member_id=%s",
                    session_id,
                    member["member_id"],
                )

        leader_id = (
            await TeamMonitorHandler.get_team_leader_member_name_from_db(team_name)
        ).strip()
        if not leader_id:
            return
        # Core quiesces its transport subscription before pausing the round, so
        # the leader's own cancellation transitions may never reach the monitor.
        # Replay the converged cancelled -> idle chain explicitly on the owner
        # close-out path so live clients still observe the interrupted leader.
        for execution in ("cancelled", "idle"):
            execution_event = {
                "event_type": "team.member",
                "session_id": session_id,
                "event": {
                    "type": "team.member.execution_changed",
                    "team_id": team_name,
                    "member_id": leader_id,
                    "new_status": execution,
                },
            }
            try:
                await run_history_io(
                    _persist_team_history_event, channel_id, session_id, execution_event,
                )
            except Exception:
                logger.warning(
                    "Failed to record leader pause execution: session_id=%s status=%s",
                    session_id,
                    execution,
                    exc_info=True,
                )
            delivered = await self._push_pause_event(
                session_id, execution_event, channel_id=channel_id,
            )
            if not delivered and self._team_manager.has_waiters(session_id):
                delivered = await self._team_manager.broadcast_event(
                    session_id, execution_event, channel_id=channel_id,
                )
            if not delivered:
                logger.warning(
                    "Team paused leader execution push not delivered: session_id=%s status=%s",
                    session_id,
                    execution,
                )

    @staticmethod
    async def _push_pause_event(
        session_id: str,
        event: dict[str, Any],
        *,
        channel_id: str | None,
    ) -> bool:
        """Send a pause event through the host and return whether it was delivered."""
        message: dict[str, Any] = {
            "request_id": "",
            "channel_id": (channel_id or "").strip() or "web",
            "session_id": session_id,
            "payload": event,
        }
        try:
            from jiuwenswarm.enterprise.edition import is_enterprise
            from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
                _build_team_event_chunk_meta,
            )

            # Pass a shallow copy so metadata extraction cannot pop fields
            # (such as the permission card) out of the outbound payload.
            agent_ref, _ = _build_team_event_chunk_meta(dict(event))
            if agent_ref is not None:
                message["agent_ref"] = agent_ref

            # Enterprise Web subscribes only to /sessions/{sid}/live and has
            # no session-level WebSocket. The pause close-out is an out-of-band
            # push explicitly scoped to session_live subscribers to avoid
            # duplicate delivery over the regular WS session broadcast; the
            # personal edition keeps the original WS push.
            if is_enterprise():
                message["metadata"] = {"delivery_scope": "session_live"}
            return await send_runtime_push(message)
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

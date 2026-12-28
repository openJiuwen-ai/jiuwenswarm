# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Execution facts in the existing durable Session lifecycle resource.

The lifecycle resource already provides a per-session cross-process lock and
atomic, fsynced replacement under the tenant's profile workspace. Execution
facts and their projection share one write inside that resource.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime.session.model import TEAM_ATTACH_ONLY_PARAM
from jiuwenswarm.server.runtime.session import lifecycle

logger = logging.getLogger(__name__)

_BUSY_STATES = frozenset({"accepted", "queued", "running", "waiting_for_control"})
_TERMINAL_STATES = frozenset({"claimed", "succeeded", "failed", "cancelled", "interrupted"})
_STATES = _BUSY_STATES | _TERMINAL_STATES | frozenset({"waiting_for_input", "paused"})


def _is_busy_execution(fact: dict) -> bool:
    state = fact.get("state")
    if state == "waiting_for_control" and fact.get("wait_kind") == "user_input":
        return False
    return state in _BUSY_STATES


def is_session_work_request(request: AgentRequest) -> bool:
    """Only execution-bearing requests enter the durable busy projection."""
    params = request.params if isinstance(request.params, dict) else {}
    if params.get(TEAM_ATTACH_ONLY_PARAM) is True or params.get("attach_goal") is True:
        return False
    if request.req_method == ReqMethod.COMMAND_GOAL:
        return str(params.get("action", "get")).strip().lower() in {"set", "resume"}
    return request.req_method in {
        ReqMethod.CHAT_SEND,
        ReqMethod.CHAT_RESUME,
        ReqMethod.CHAT_ANSWER,
        ReqMethod.CHAT_SWARMFLOW_REPLY,
        ReqMethod.SESSION_MESSAGE_CONTINUE_QUEUED,
    }


@dataclass(frozen=True)
class SessionStateProjection:
    session_id: str
    revision: int
    is_processing: bool
    has_unfinished: bool
    execution_id: str
    state: str
    reason: str


@dataclass(frozen=True)
class ReconciledSession:
    """One committed recovery transition and its original delivery channels."""

    projection: SessionStateProjection
    channel_ids: tuple[str, ...]
    tenant_key: str | None = None


class StaleExecutionOwnerError(RuntimeError):
    """An update does not match the execution's committed owner."""


class SessionExecutionStateStore:
    """Read and update execution facts within the existing Session resource."""

    @staticmethod
    def _iter_tenant_sessions() -> Iterator[tuple[str | None, str]]:
        """Yield (tenant_key, session_id) for every durable session resource."""
        from jiuwenswarm.common.paths import _ENTERPRISE_TENANT_DIR_PREFIX, get_profile_data_dir
        from jiuwenswarm.enterprise import is_enterprise

        profile = get_profile_data_dir()
        if is_enterprise():
            prefix = _ENTERPRISE_TENANT_DIR_PREFIX
            tenant_roots = (
                (path.name[len(prefix):], path / "agent")
                for path in profile.glob(f"{prefix}*")
                if path.is_dir() and path.name[len(prefix):]
            )
        else:
            tenant_roots = ((None, lifecycle.get_agent_root_dir()),)
        for tenant_key, agent_root in tenant_roots:
            resources = Path(agent_root) / "lifecycle" / "resources"
            if not resources.is_dir():
                continue
            for path in resources.glob("session_*.json"):
                session_id = path.stem[len("session_"):]
                if session_id:
                    yield tenant_key, session_id

    def reconcile_exited_owner(self, owner_instance: str) -> list[ReconciledSession]:
        """Interrupt only unfinished facts owned by a confirmed dead Worker."""
        if not owner_instance or owner_instance == "front":
            raise ValueError("a Worker instance is required for recovery")
        from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

        reconciled: list[ReconciledSession] = []
        for tenant_key, session_id in self._iter_tenant_sessions():
            try:
                if tenant_key is None:
                    result = self._retire_owner(session_id, owner_instance)
                else:
                    with TenantContext.scoped(tenant_key):
                        result = self._retire_owner(session_id, owner_instance, tenant_key)
            except Exception:  # noqa: BLE001
                logger.exception("execution recovery failed session_id=%s tenant_key=%s",
                                 session_id, tenant_key)
                continue
            if result is not None:
                reconciled.append(result)
        return reconciled

    @staticmethod
    def _owner_process_dead(pid: int, identity: float | str) -> bool:
        """Prove the recorded owner process exited; an unobservable peer is not proof."""
        import psutil

        from jiuwenswarm.common.process_identity import process_identity_matches

        try:
            return not process_identity_matches(pid, identity)
        except psutil.NoSuchProcess:
            return True
        except psutil.Error:
            return False

    def reconcile_front_restart(self, live_owner_instances: set[str]) -> list[ReconciledSession]:
        """Recover durable facts after a Front restart without mistaking silence for death.

        One locked pass per session collects foreign owner candidates and settles
        admissions a previous Front never dispatched. A foreign Worker owner is
        interrupted only when its recorded process identity proves exit; an alive
        or unobservable owner stays unresolved so reads keep reporting
        ``recovery_pending``.
        """
        from jiuwenswarm.enterprise import is_enterprise

        # The enterprise profile is shared across Pods. A PID from that
        # volume cannot be verified in this process's local namespace.
        if is_enterprise():
            return []

        front_boot: float | str | None
        try:
            from jiuwenswarm.common.process_identity import read_process_identity

            front_boot = read_process_identity(os.getpid())
        except Exception:  # noqa: BLE001
            logger.exception("front process identity unavailable for admission recovery")
            front_boot = None
        candidates: set[tuple[str, int, float | str]] = set()
        reconciled: list[ReconciledSession] = []
        for _, session_id in self._iter_tenant_sessions():
            try:
                result = self._reconcile_restart_session(
                    session_id, live_owner_instances, front_boot, candidates,
                )
            except Exception:  # noqa: BLE001
                logger.exception("front restart recovery failed session_id=%s", session_id)
                continue
            if result is not None:
                reconciled.append(result)
        for owner, pid, identity in sorted(candidates, key=lambda item: (item[0], item[1])):
            if self._owner_process_dead(pid, identity):
                reconciled.extend(self.reconcile_exited_owner(owner))
        return reconciled

    def _reconcile_restart_session(
        self, session_id: str, live_owner_instances: set[str],
        front_boot: float | str | None,
        candidates: set[tuple[str, int, float | str]],
    ) -> ReconciledSession | None:
        """Collect dead-owner candidates and settle unclaimed admissions in one lock."""
        with lifecycle.resource_lock("session", session_id):
            resource = lifecycle.state("session", session_id)
            stored = resource.get("execution_state")
            if not isinstance(stored, dict) or not isinstance(stored.get("executions"), dict):
                return None
            owners = stored.get("owner_processes")
            if isinstance(owners, dict):
                for owner, record in owners.items():
                    if owner in live_owner_instances or owner == "front" or not isinstance(record, dict):
                        continue
                    pid, identity = record.get("pid"), record.get("identity")
                    if type(pid) is not int or pid <= 0 or identity is None:
                        continue
                    candidates.add((str(owner), pid, identity))
            if front_boot is None:
                return None
            stale = []
            for item in stored["executions"].values():
                if not isinstance(item, dict) or item.get("owner_instance") != "front":
                    continue
                boot = item.get("boot")
                if item.get("state") != "accepted" or boot is None or boot == front_boot:
                    continue
                stale.append(item)
            if not stale:
                return None
            return self._commit_interruption_locked(
                session_id, resource, stored, stale, "execution_not_started")

    def _commit_interruption_locked(
        self, session_id: str, resource: dict, stored: dict, facts: list[dict],
        reason: str, *, tenant_key: str | None = None,
    ) -> ReconciledSession:
        """Retarget already-validated facts to interrupted and reproject in one write."""
        executions = stored["executions"]
        for item in facts:
            item["state"] = "interrupted"
            item["reason"] = reason
            item.pop("wait_kind", None)
        last_execution_id = next(execution_id for execution_id, item in reversed(list(executions.items()))
                                 if item in facts)
        old_projection = self._projection(session_id, resource)
        revision = (old_projection.revision if old_projection is not None else 0) + 1
        projection = SessionStateProjection(
            session_id=session_id, revision=revision,
            is_processing=any(_is_busy_execution(item) for item in executions.values()),
            has_unfinished=any(item.get("state") not in _TERMINAL_STATES for item in executions.values()),
            execution_id=last_execution_id, state="interrupted", reason=reason,
        )
        stored["projection"] = {
            "revision": revision, "is_processing": projection.is_processing,
            "has_unfinished": projection.has_unfinished,
            "execution_id": last_execution_id, "state": "interrupted", "reason": reason,
        }
        lifecycle.save_locked("session", session_id, resource)
        channels = tuple(sorted({str(item.get("channel_id") or "") for item in facts
                                 if item.get("channel_id")}))
        return ReconciledSession(projection, channels, tenant_key)

    def _retire_owner(self, session_id: str, owner_instance: str,
                      tenant_key: str | None = None) -> ReconciledSession | None:
        with lifecycle.resource_lock("session", session_id):
            resource = lifecycle.state("session", session_id)
            stored = resource.get("execution_state")
            if not isinstance(stored, dict) or not isinstance(stored.get("executions"), dict):
                return None
            executions = stored["executions"]
            owned = [item for item in executions.values()
                     if isinstance(item, dict) and item.get("owner_instance") == owner_instance]
            if not owned:
                return None
            retired = stored.setdefault("retired_owners", [])
            if not isinstance(retired, list):
                raise RuntimeError("invalid retired execution owners")
            changed = [item for item in owned if item.get("state") not in _TERMINAL_STATES]
            new_fence = owner_instance not in retired
            if new_fence:
                retired.append(owner_instance)
            if not changed:
                if new_fence:
                    lifecycle.save_locked("session", session_id, resource)
                return None
            return self._commit_interruption_locked(
                session_id, resource, stored, changed, "worker_exited", tenant_key=tenant_key)

    def commit_web_approval_claim_locked(
        self, session_id: str, resource: dict, card: dict, *, live: bool,
    ) -> None:
        """Fence duplicate answers and retire the old wait under the caller's session lock."""
        stored = resource["execution_state"]
        fact = stored["executions"][card["execution_id"]]
        stored["web_approval"] = {
            "claimed": True,
            "claimed_for": [card["execution_id"], card["request_id"], card["interrupt_id"]],
        }
        if not live and fact["state"] == "waiting_for_control":
            self._commit_interruption_locked(session_id, resource, stored, [fact], "worker_exited")
        else:
            lifecycle.save_locked("session", session_id, resource)

    def settle_unclaimed(self, session_id: str, request_id: str) -> SessionStateProjection | None:
        """Close an admission when dispatch returned before Runtime registered work."""
        with lifecycle.resource_lock("session", session_id):
            resource = lifecycle.state("session", session_id)
            stored = resource.get("execution_state") or {}
            admission = (stored.get("executions") or {}).get(f"admission:{request_id}")
            if not isinstance(admission, dict) or admission.get("state") != "accepted":
                logger.warning(
                    "[ExecutionState] settle_unclaimed skip session_id=%s request_id=%s admission=%s",
                    session_id, request_id,
                    admission.get("state") if isinstance(admission, dict) else "missing",
                )
                return None
            return self.apply(
                session_id=session_id, execution_id=f"admission:{request_id}",
                request_id=request_id, owner_instance="front", state="interrupted",
                reason="execution_not_started",
            )

    def accept_once(self, session_id: str, request_id: str,
                    channel_id: str = "", owner_boot: float | str | None = None) -> tuple[SessionStateProjection, bool]:
        """Persist a Front admission before acknowledging or dispatching it.

        ``owner_boot`` pins the admitting Front process so a restart scan can
        settle only admissions its own process cannot still be dispatching.
        """
        execution_id = f"admission:{request_id}"
        with lifecycle.resource_lock("session", session_id):
            resource = lifecycle.state("session", session_id)
            stored = resource.get("execution_state") or {}
            if execution_id in (stored.get("executions") or {}):
                projection = self._projection(session_id, resource)
                if projection is None:
                    raise RuntimeError("admission exists without session projection")
                return projection, False
            return self.apply(
                session_id=session_id, execution_id=execution_id,
                request_id=request_id, owner_instance="front", state="accepted",
                channel_id=channel_id, owner_boot=owner_boot,
            ), True

    @staticmethod
    def _projection(session_id: str, resource: dict) -> SessionStateProjection | None:
        stored = resource.get("execution_state")
        if not isinstance(stored, dict):
            return None
        projection = stored.get("projection")
        if not isinstance(projection, dict):
            return None
        return SessionStateProjection(
            session_id=session_id,
            revision=int(projection["revision"]),
            is_processing=projection["is_processing"] is True,
            has_unfinished=projection.get("has_unfinished") is True,
            execution_id=str(projection["execution_id"]),
            state=str(projection["state"]),
            reason=str(projection.get("reason") or ""),
        )

    def get(self, session_id: str) -> SessionStateProjection | None:
        return self._projection(session_id, lifecycle.state("session", session_id))

    @staticmethod
    def get_with_owner_check(
        session_id: str, worker_instance: str | None,
    ) -> tuple[SessionStateProjection | None, bool]:
        """Read the revision and owner evidence from one atomic resource image."""
        resource = lifecycle.state("session", session_id)
        stored = resource.get("execution_state") or {}
        executions = stored.get("executions") or {}
        if not isinstance(executions, dict):
            raise RuntimeError("invalid session execution state")
        foreign_unfinished = any(
            isinstance(item, dict)
            and item.get("state") not in _TERMINAL_STATES
            and item.get("owner_instance") not in {"front", worker_instance}
            for item in executions.values()
        )
        return SessionExecutionStateStore._projection(session_id, resource), foreign_unfinished

    @staticmethod
    def projection_owner_request_id(session_id: str) -> str | None:
        """Return the request_id of the execution behind the latest projection.

        The aggregate projection describes whichever execution committed last;
        its owning request tells callers whether the projection actually
        belongs to the turn they just admitted. Team interact turns return
        from dispatch before the worker commits the RUNNING fact, so the
        projection can still describe the previous round at that moment.
        """
        resource = lifecycle.state("session", session_id)
        stored = resource.get("execution_state") or {}
        projection = stored.get("projection")
        if not isinstance(projection, dict):
            return None
        executions = stored.get("executions") or {}
        record = executions.get(str(projection.get("execution_id") or ""))
        if not isinstance(record, dict):
            return None
        request_id = str(record.get("request_id") or "")
        return request_id or None

    def apply(
        self, *, session_id: str, execution_id: str, request_id: str,
        owner_instance: str, state: str, reason: str = "", channel_id: str = "",
        owner_pid: int | None = None, owner_identity: float | str | None = None,
        owner_boot: float | str | None = None,
        wait_kind: str | None = None,
    ) -> SessionStateProjection:
        """Commit an execution change and aggregate projection in one file write."""
        if not all((session_id, execution_id, request_id, owner_instance)):
            raise ValueError("session, execution, request, and owner identities are required")
        if state not in _STATES:
            raise ValueError(f"unsupported execution state: {state}")
        if state != "waiting_for_control" and wait_kind is not None:
            raise ValueError("wait_kind requires waiting_for_control")
        with lifecycle.resource_lock("session", session_id):
            resource = lifecycle.state("session", session_id)
            stored = resource.get("execution_state")
            if stored is None:
                stored = {"executions": {}}
            if not isinstance(stored, dict) or not isinstance(stored.get("executions"), dict):
                raise RuntimeError("invalid session execution state")
            retired = stored.get("retired_owners", [])
            if not isinstance(retired, list):
                raise RuntimeError("invalid retired execution owners")
            if owner_instance in retired:
                raise StaleExecutionOwnerError("execution owner was retired")
            if owner_instance != "front" and owner_pid is not None:
                owners = stored.setdefault("owner_processes", {})
                if not isinstance(owners, dict):
                    raise RuntimeError("invalid owner process registry")
                # One instance id belongs to one Worker process; keep the
                # first recorded identity so liveness checks stay comparable.
                owners.setdefault(owner_instance, {"pid": owner_pid, "identity": owner_identity})
            executions = stored["executions"]
            previous = executions.get(execution_id)
            if previous is not None:
                if not isinstance(previous, dict):
                    raise RuntimeError("invalid execution fact")
                if (previous.get("request_id"), previous.get("owner_instance")) != (
                    request_id, owner_instance,
                ):
                    raise StaleExecutionOwnerError("execution identity or owner changed")
                before = (previous.get("state"), previous.get("reason", ""))
                if previous.get("state") in _TERMINAL_STATES and before != (state, reason):
                    raise ValueError("terminal execution cannot change state")
                if before == (state, reason) and previous.get("wait_kind") == wait_kind:
                    projection = self._projection(session_id, resource)
                    if projection is None:
                        raise RuntimeError("execution exists without session projection")
                    return projection
            fact = {
                "request_id": request_id,
                "owner_instance": owner_instance,
                "state": state,
                "reason": reason,
                "channel_id": channel_id or (previous.get("channel_id", "") if previous else ""),
            }
            if wait_kind is not None:
                fact["wait_kind"] = wait_kind
            if owner_boot is not None:
                fact["boot"] = owner_boot
            executions[execution_id] = fact
            if state != "accepted":
                admission = executions.get(f"admission:{request_id}")
                if isinstance(admission, dict) and admission.get("state") == "accepted":
                    admission["state"] = "claimed"
            old_projection = self._projection(session_id, resource)
            revision = (old_projection.revision if old_projection is not None else 0) + 1
            projection = SessionStateProjection(
                session_id=session_id,
                revision=revision,
                is_processing=any(
                    _is_busy_execution(item) for item in executions.values()
                ),
                has_unfinished=any(
                    item.get("state") not in _TERMINAL_STATES for item in executions.values()
                ),
                execution_id=execution_id,
                state=state,
                reason=reason,
            )
            stored["projection"] = {
                "revision": projection.revision,
                "is_processing": projection.is_processing,
                "has_unfinished": projection.has_unfinished,
                "execution_id": projection.execution_id,
                "state": projection.state,
                "reason": projection.reason,
            }
            resource["execution_state"] = stored
            lifecycle.save_locked("session", session_id, resource)
            return projection

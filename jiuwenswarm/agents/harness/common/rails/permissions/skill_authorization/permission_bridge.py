# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Project an approved Skill into the existing request permission snapshot."""

from collections.abc import Callable
from contextvars import ContextVar
from contextlib import contextmanager
from typing import Any

from agent_shield.tool_permission import get_permission_manager
from openjiuwen.harness.security.permission_checks import check_tool_permission
from openjiuwen.harness.rails.skills.skill_authorization_rail import MAIN_AGENT_SCOPE_ID
from openjiuwen.harness.rails.skills.skill_lifecycle_events import (
    SKILL_AUTHORIZATION_GATE_HANDLED_KEY,
)
from openjiuwen.harness.security.skill_authorization import (
    get_skill_grant_store,
    is_skill_authorization_enabled,
)

from jiuwenswarm.agents.harness.common.rails.permissions.permission_interrupt_rail import (
    JiuwenSwarmPermissionInterruptRail,
)
from .composition import compose_tool_permissions
from .model_scope import rejected_step

_SCOPE: ContextVar[tuple[str, str] | None] = ContextVar("skill_permission_scope", default=None)


def gate_handled(ctx: Any) -> bool:
    inputs = ctx.inputs
    call_id = str(getattr(inputs.tool_call, "id", "") or "")
    if rejected_step(ctx) or (call_id and ctx.extra.get("_subagent_permission_handled") == call_id):
        return True
    if inputs.tool_name not in {"skill_tool", "skill_complete"}:
        return False
    marker = ctx.extra.get(SKILL_AUTHORIZATION_GATE_HANDLED_KEY)
    return marker is True or bool(call_id and marker == call_id)


_MemberLimit = Callable[[dict[str, Any]], dict[str, Any]]


def _compose_grant(snapshot: dict, active: Any, member_limit: _MemberLimit | None) -> dict:
    effective = compose_tool_permissions(snapshot, active.overlay_snapshot)
    # A skill may relax the base policy, but never an explicit teammate restriction.
    return member_limit(effective) if member_limit else effective


def compose_active_permissions(snapshot: Any, member_limit: _MemberLimit | None = None) -> Any:
    scope = _SCOPE.get()
    if not isinstance(snapshot, dict) or scope is None or not is_skill_authorization_enabled(snapshot):
        return snapshot
    active = get_skill_grant_store().get_active(*scope)
    return _compose_grant(snapshot, active, member_limit) if active else snapshot


class SkillAuthorizationPermissionRail(JiuwenSwarmPermissionInterruptRail):
    """Keep the current permission rail and its persistence/queue contracts."""

    member_permission_limit: _MemberLimit | None = None

    @property
    def permission_engine(self):
        return self._engine

    def get_permissions_snapshot(self):
        return self._host.get_permissions_snapshot()

    def set_skill_scope_resolver(self, resolver, *, preflight_scope: str = MAIN_AGENT_SCOPE_ID) -> None:
        self._preflight_scope = preflight_scope
        self._skill_scope_resolver = resolver

    def skill_check_context(self, ctx):
        resolver = getattr(self, "_skill_scope_resolver", None)
        return self._bind_skill_scope(resolver(ctx) if resolver else None)

    def preflight_context(self, session_id: str):
        # Only the interactive leader owns the A4P tool. Its before-tool scope has already ended.
        scope = (session_id, self._preflight_scope) if getattr(self, "_skill_scope_resolver", None) else None
        return self._bind_skill_scope(scope)

    @staticmethod
    @contextmanager
    def _bind_skill_scope(scope):
        token = _SCOPE.set(scope)
        try:
            yield
        finally:
            _SCOPE.reset(token)

    def skill_check_config(self) -> dict[str, Any] | None:
        """One-shot config for the Smart policy evaluator, after publishing its base."""
        if _SCOPE.get() is None:
            return None
        base = dict(get_permission_manager().get_config(self.permission_key))
        effective = compose_active_permissions(base, self.member_permission_limit)
        return effective if effective is not base else None

    def get_permission_snapshot(self, session_id: str | None = None) -> dict[str, Any]:
        return compose_active_permissions(super().get_permission_snapshot(session_id), self.member_permission_limit)

    async def _first_permission_check(self, tool_name, normalized_name, tool_args, session_id):
        # Only publish the host snapshot. Publishing a temporary allow here
        # would make the next skill load compare its manifest against itself.
        scope = _SCOPE.get()
        active = get_skill_grant_store().get_active(*scope) if scope else None
        checks_active = self._host.tool_permission_checks_active
        if active is None or (checks_active is not None and not checks_active()):
            return await super()._first_permission_check(tool_name, normalized_name, tool_args, session_id)

        self._publish_skill_read_roots()
        if self._host.get_permissions_snapshot is not None:
            self.update_config(super().get_permission_snapshot(session_id))
        # Retain the SDK builtins, workspace and skill read roots for this
        # decision. The one-shot config never replaces the shared manager key.
        base = dict(get_permission_manager().get_config(self.permission_key))
        effective = base
        if is_skill_authorization_enabled(base):
            effective = _compose_grant(base, active, self.member_permission_limit)
        with self._native_access_binding(normalized_name, tool_args):
            return await check_tool_permission(normalized_name, tool_args, config=effective)

    async def before_tool_call(self, ctx) -> None:
        if gate_handled(ctx):
            return
        with self.skill_check_context(ctx):
            await super().before_tool_call(ctx)

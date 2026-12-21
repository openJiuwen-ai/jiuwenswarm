# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Compatibility fixes for the OpenJiuWen persistent subagent runtime."""

from __future__ import annotations

from dataclasses import replace

from openjiuwen.harness.subagent_runtime.control import (  # type: ignore[import-untyped]
    SubagentControl,
)
from openjiuwen.harness.subagent_runtime.models import (  # type: ignore[import-untyped]
    ResumeResult,
    SubagentStatus,
    SubagentStatusKind,
)
from openjiuwen.harness.tools.subagent import _control_registry  # type: ignore[import-untyped]


class CompatibleSubagentControl(SubagentControl):
    """Report a restored subagent as idle until its next turn is submitted."""

    async def resume(self, subagent_id: str) -> ResumeResult:
        result = await super().resume(subagent_id)
        if (
            not result.restored
            or result.status.kind is not SubagentStatusKind.PENDING_INIT
        ):
            return result

        instance = self._manager.find(subagent_id)  # pylint: disable=protected-access
        if instance is None:
            return result

        current = instance.agent_status()
        if current.kind is not SubagentStatusKind.PENDING_INIT:
            return replace(result, status=current)

        # OpenJiuWen represents a live, input-ready instance with a terminal
        # turn status; COMPLETED is mapped to the public ``idle`` state.
        idle = SubagentStatus.completed()
        await instance.status.set(idle)
        return replace(result, status=idle)


def install_subagent_control_compat_patch() -> None:
    """Use the compatible control for newly created parent-session runtimes."""
    _control_registry.SubagentControl = CompatibleSubagentControl
    _install_subagent_session_affinity_patch()


def _install_subagent_session_affinity_patch() -> None:
    """Give each persistent subagent its own session-affinity scope.

    A subagent starts with fresh context, so it does not share the parent's
    conversation prefix. Sending the parent's header would pin it to the
    parent's deployment without a cache benefit; bind the subagent id instead.
    """
    from openjiuwen.harness.subagent_runtime.instance import SubagentInstance

    if getattr(SubagentInstance, "_workswarm_session_affinity_patched", False):
        return
    # The turn runner is protected and has no public equivalent: the worker task
    # is the only place that owns the whole turn. Patch through getattr/setattr
    # so the compatibility shim stays a dynamic override rather than a class
    # member access from outside the SDK class.
    original = getattr(SubagentInstance, "_run_one_turn")

    async def _run_one_turn(self, op):  # type: ignore[no-untyped-def]
        from jiuwenswarm.common.session_affinity import (
            bind_session_affinity_scope,
            resolve_session_scope,
        )

        with bind_session_affinity_scope(
            resolve_session_scope(getattr(self, "subagent_id", None))
        ):
            await original(self, op)

    setattr(SubagentInstance, "_run_one_turn", _run_one_turn)
    setattr(SubagentInstance, "_workswarm_session_affinity_patched", True)


__all__ = [
    "CompatibleSubagentControl",
    "install_subagent_control_compat_patch",
]

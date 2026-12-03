# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Queue/dispatch timeouts must not poison the rejected-call fingerprint."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from openjiuwen.harness.rails.interrupt.interrupt_base import RejectResult
from openjiuwen.harness.security.models import PermissionLevel, PermissionResult
from openjiuwen.harness.security.skill_authorization.subagent_approval_registry import (
    SubagentApprovalTimeout,
)

from jiuwenswarm.agents.harness.common.rails.subagent_permission_rail import (
    SubagentPermissionRail,
)


@pytest.fixture(autouse=True)
def _stub_authorization_generation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit test has no real session context; bind a stable generation value."""
    monkeypatch.setattr(
        "openjiuwen.harness.security.skill_authorization.get_skill_authorization_generation",
        lambda: 0,
    )


class _PhaseTimeout(SubagentApprovalTimeout):
    """Local stand-in for queue/dispatch timeout classes across agent-core pins."""

    def __init__(self, phase: str) -> None:
        super().__init__("timeout")
        self.phase = phase


class _RaisingRegistry:
    def __init__(self, error: Exception) -> None:
        self._error = error

    async def request(self, **_kwargs):
        raise self._error


async def _resolve_with(error: Exception):
    rail = SubagentPermissionRail(
        agent_scope_id="scope",
        approval_registry=_RaisingRegistry(error),
        approval_sender=lambda _request: None,
        session_id="session-1",
    )
    permission = PermissionResult(
        permission=PermissionLevel.ASK,
        matched_rule="tools.bash",
        reason="requires approval",
    )
    result = await rail._resolve_ask(
        session_id="session-1",
        agent_scope_id="scope",
        tool_call=SimpleNamespace(id="call-1", name="bash"),
        tool_name="bash",
        tool_args={},
        reason=permission.reason,
        result=permission,
        skill_name="skill",
        call_fingerprint="fp-1",
    )
    return rail, result


@pytest.mark.anyio
async def test_queue_timeout_rejects_without_fingerprint() -> None:
    rail, result = await _resolve_with(_PhaseTimeout("queue"))

    assert isinstance(result, RejectResult)
    assert "PERMISSION_DENIED" in str(result)
    assert "fp-1" not in rail._rejected_call_fingerprints


@pytest.mark.anyio
async def test_dispatch_timeout_rejects_without_fingerprint() -> None:
    rail, result = await _resolve_with(_PhaseTimeout("dispatch"))

    assert isinstance(result, RejectResult)
    assert "fp-1" not in rail._rejected_call_fingerprints


@pytest.mark.anyio
async def test_response_timeout_still_records_fingerprint() -> None:
    rail, result = await _resolve_with(SubagentApprovalTimeout("response timed out"))

    assert isinstance(result, RejectResult)
    assert "fp-1" in rail._rejected_call_fingerprints

"""Permission admission gate keeps in-flight internal dispatches alive.

When the installed permission version drifts (for example after a skill
install or an external config change), internal dispatches such as goal
attach, heartbeat or automation traffic must not consume the pending
Permission version. They previously failed with
``permission_update_requires_external_input``, killing unrelated agent
work. The gate now skips the reconcile for such requests and lets the
next external user input converge the drift, while external user input
still performs the permission group replacement.
"""

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)
from jiuwenswarm.server.runtime.agent_adapter.permission_runtime_state import (
    SessionPermissionState,
)

SESSION_ID = "sess_perm_admission_test"


def _make_adapter() -> JiuWenSwarmDeepAdapter:
    adapter = JiuWenSwarmDeepAdapter()
    adapter._is_session_scoped_adapter = True
    adapter._external_harness_binding = None
    adapter._parent_session_id = SESSION_ID
    adapter._channel_id = "web"
    adapter._permission_state = SessionPermissionState(permission_epoch="old-epoch")
    return adapter


def _patch_gate(adapter: JiuWenSwarmDeepAdapter, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Stub lifecycle collaborators and track permission group replacement."""

    calls = {"replace": 0, "active": 0}
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.get_config",
        lambda: {"permissions": {}},
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.lifecycle.raw_metadata",
        lambda session_id: {},
    )
    monkeypatch.setattr(adapter, "_session_adapter_key", lambda value: value or SESSION_ID)
    monkeypatch.setattr(adapter, "_resolve_interrupt_session_id", lambda value: value)
    monkeypatch.setattr(adapter, "_allows_session_permission_selection", lambda: True)
    monkeypatch.setattr(adapter, "_uses_smart_permission_lifecycle", lambda config: True)
    monkeypatch.setattr(adapter, "_enable_auto_permission", True)
    monkeypatch.setattr(
        adapter, "_capture_permission_version", lambda profile=None: ("new-epoch", {}, {})
    )
    monkeypatch.setattr(adapter, "_permission_work_pending", lambda session_id: False)
    monkeypatch.setattr(
        adapter, "_validate_auto_permission_workspace_request", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        adapter,
        "_mark_session_active",
        lambda session_id: calls.__setitem__("active", calls["active"] + 1),
    )

    async def fake_replace(scoped_config, *, snapshot=None, profile=None):
        calls["replace"] = calls["replace"] + 1

    monkeypatch.setattr(adapter, "_replace_permission_group", fake_replace)
    return calls


def _request(req_method: ReqMethod) -> AgentRequest:
    return AgentRequest(
        request_id="req_perm_admission",
        channel_id="web",
        session_id=SESSION_ID,
        req_method=req_method,
        params={},
        metadata={},
    )


async def test_internal_dispatch_skips_reconcile_instead_of_failing(monkeypatch) -> None:
    adapter = _make_adapter()
    calls = _patch_gate(adapter, monkeypatch)

    async with adapter._permission_request_admission(_request(ReqMethod.HISTORY_GET), {}):
        pass

    assert calls["replace"] == 0
    assert calls["active"] == 1


async def test_external_user_input_still_replaces_permission_group(monkeypatch) -> None:
    adapter = _make_adapter()
    calls = _patch_gate(adapter, monkeypatch)

    async with adapter._permission_request_admission(_request(ReqMethod.CHAT_SEND), {}):
        pass

    assert calls["replace"] == 1
    assert calls["active"] == 1

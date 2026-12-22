"""Tool revert web requests: error codes the page can tell apart, and core's reasons in the page's language."""
from __future__ import annotations

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime import tool_revert_runtime as runtime
from jiuwenswarm.server.runtime.gateway_adapter.tool_revert_adapter import ToolRevertAdapter


@pytest.fixture
def revert_on(tmp_path, monkeypatch):
    monkeypatch.setenv(runtime.ENV_FLAG, "1")
    monkeypatch.setattr(runtime, "_SESSIONS", {})
    return tmp_path


class _Manager:
    """Answers each request the way it is told to; the real manager is covered in agent-core."""

    def __init__(self, *, plan=None, error: Exception | None = None):
        self.plan, self.error = plan, error

    async def plan_revert(self, _session_id, _op_ids):
        if self.error is not None:
            raise self.error
        return self.plan

    async def list_rounds(self, _session_id):
        if self.error is not None:
            raise self.error
        return []

    def release_session(self, _session_id):
        return False


def _plan(op_ids: list[int]) -> AgentRequest:
    return AgentRequest(request_id="r1", channel_id="web", session_id="s1", req_method=ReqMethod.REVERT_PLAN,
                        params={"session_id": "s1", "op_ids": op_ids})


def _session(manager: _Manager) -> None:
    runtime._SESSIONS["s1"] = runtime.SessionRevert("s1", runtime.storage_dir(), manager=manager, record_session_id="s1")


@pytest.mark.asyncio
async def test_a_refusal_and_a_failure_get_different_codes(revert_on):
    from openjiuwen.core.common.exception.codes import StatusCode
    from openjiuwen.core.common.exception.errors import build_error

    refusal = build_error(StatusCode.DEEPAGENT_INPUT_PARAM_ERROR, error_msg="operation 9 is not in this session")
    _session(_Manager(error=refusal))
    refused = await ToolRevertAdapter().handle(_plan([9]))
    assert not refused.ok and refused.payload["code"] == "REVERT_REFUSED"
    assert "operation 9 is not in this session" in refused.payload["error"]

    _session(_Manager(error=OSError("disk I/O error")))
    failed = await ToolRevertAdapter().handle(_plan([1]))
    assert not failed.ok and failed.payload["code"] == "REVERT_FAILED" and "disk I/O error" in failed.payload["error"]

    malformed = await ToolRevertAdapter().handle(AgentRequest(
        request_id="r1", channel_id="web", session_id="s1", req_method=ReqMethod.REVERT_APPLY,
        params={"session_id": "s1", "plan_id": "p1", "cancelled_actions": "1:0"},
    ))
    assert not malformed.ok and malformed.payload["code"] == "BAD_REQUEST"


@pytest.mark.asyncio
async def test_reading_the_list_gets_the_same_codes(revert_on):
    from openjiuwen.core.common.exception.codes import StatusCode
    from openjiuwen.core.common.exception.errors import build_error

    rounds = AgentRequest(request_id="r1", channel_id="web", session_id="s1", req_method=ReqMethod.REVERT_ROUNDS,
                          params={"session_id": "s1"})
    _session(_Manager(error=OSError("disk I/O error")))
    failed = await ToolRevertAdapter().handle(rounds)
    assert not failed.ok and failed.payload["code"] == "REVERT_FAILED" and "disk I/O error" in failed.payload["error"]

    _session(_Manager(error=build_error(StatusCode.DEEPAGENT_INPUT_PARAM_ERROR, error_msg="the session was deleted")))
    refused = await ToolRevertAdapter().handle(rounds)
    assert not refused.ok and refused.payload["code"] == "REVERT_REFUSED"


@pytest.mark.asyncio
@pytest.mark.parametrize(("page", "reason", "blockers"), [
    ("cn", "撤销不能再撤；未备份 a.txt 的原内容", ["仍在执行", "an unknown reason"]),
    ("en", "it is a revert; a revert cannot be reverted; the earlier content of a.txt was not stored",
     ["it is still running", "an unknown reason"]),
])
async def test_reasons_reach_the_page_in_its_language(revert_on, monkeypatch, page, reason, blockers):
    """The list's reasons are read one by one: the first holds "; " itself (B_20261209_1031_revert-reason-list)."""
    from openjiuwen.harness.revert.models import OperationView, PlannedOperation, RevertPlan, RoundView

    monkeypatch.setattr(runtime, "interface_language", lambda: page)
    reasons = ["it is a revert; a revert cannot be reverted", "the earlier content of a.txt was not stored"]
    listed = OperationView(op_id=1, round=1, tool_name="bash", args_summary="make", status="succeeded",
                           revertible=False, reason="; ".join(reasons), reasons=reasons)
    round_view = RoundView(round=1, query="build it", started_at=0, operations=[listed])
    assert runtime.model_view(round_view)["operations"][0]["reason"] == reason
    older = listed.model_copy(update={"reasons": [], "reason": "it is still running; an unknown reason"})
    shown = runtime.model_view(RoundView(round=1, query="build it", started_at=0, operations=[older]))
    assert shown["operations"][0]["reason"] == ("仍在执行；an unknown reason" if page == "cn" else older.reason), (
        "a Core without the list: its reasons are split")

    plan = RevertPlan(plan_id="p1", session_id="s1", initiator="human", selected=[1], operations=[PlannedOperation(
        op_id=1, round=1, tool_name="bash", args_summary="make", blockers=["it is still running", "an unknown reason"],
    )])
    _session(_Manager(plan=plan))
    response = await ToolRevertAdapter().handle(_plan([1]))
    assert response.ok and response.payload["plan"]["operations"][0]["blockers"] == blockers


@pytest.mark.parametrize(("page", "detail", "message"), [
    ("cn", "模型给出；在 /w/inventory 执行", "`/w/.venv/bin/python -m pip install foo==1.0` 执行失败：ERROR: no foo==1.0"),
    ("en", "given by the model; runs in /w/inventory",
     "`/w/.venv/bin/python -m pip install foo==1.0` failed: ERROR: no foo==1.0"),
])
def test_action_details_and_messages_reach_the_page_in_its_language(monkeypatch, page, detail, message):
    from openjiuwen.harness.revert.models import (
        ActionKind, EffectOutcome, PlannedOperation, RevertAction, RevertResult, RevertStatus,
    )

    monkeypatch.setattr(runtime, "interface_language", lambda: page)
    actions = [
        RevertAction(action_id="1:1", op_id=1, kind=ActionKind.COMMAND, target="local-cache clear",
                     detail="given by the model; runs in /w/inventory", outcome=EffectOutcome.REVERTED),
        RevertAction(action_id="1:2", op_id=1, kind=ActionKind.RESTORE_ENV, target=".venv",
                     detail="foo 1.1 → 1.0, uninstall bar 2.0", outcome=EffectOutcome.FAILED,
                     message="`/w/.venv/bin/python -m pip install foo==1.0` failed: ERROR: no foo==1.0"),
        RevertAction(action_id="1:3", op_id=1, kind=ActionKind.COMMAND, target="cron_delete_job",
                     detail='{"job_id": "j-1"}', outcome=EffectOutcome.REVERTED, message="status = deleted"),
    ]
    result = RevertResult(plan_id="p1", session_id="s1", status=RevertStatus.PARTIAL, operations=[PlannedOperation(
        op_id=1, round=1, tool_name="bash", args_summary="make", actions=actions)])
    shown = runtime.model_view(result)["operations"][0]["actions"]
    assert shown[0]["detail"] == detail and shown[1]["message"] == message
    assert shown[1]["detail"] == ("foo 1.1 → 1.0，卸载 bar 2.0" if page == "cn" else "foo 1.1 → 1.0, uninstall bar 2.0")
    assert (shown[2]["detail"], shown[2]["message"]) == ('{"job_id": "j-1"}', "status = deleted"), "a tool's own words"

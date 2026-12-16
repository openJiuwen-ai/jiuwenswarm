# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""skill_acceleration_exec 工具层失败终态诚实性（S_07 不变量 19 / B_30）。

防护意图：
- executor 对节点失败 / 执行异常 / 超时只发 plan.finished(failed) + complete，不向上抛；
  该事件又被 SKIP 集合丢弃转发。工具层若只消费产物而不看它，会把引擎可见失败包装成
  success=true「任务已完成」，外层 LLM 与前端都误以为产物已交付。
- E5/E6（规划代码校验 / 加载失败）只发 chat.error + complete、无 plan.finished；
  同一失败面必须以 chat.error 等价收口。
- NEUTRAL 停止提示只禁止宣称已发送与重跑同一加速流水线，不得堵死 skill_tool 回退。
"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from jiuwenswarm.server.runtime.skill_turbo import task_slot_guard
from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
    _SKILL_TURBO_STOP_HINT_NEUTRAL,
    skill_turbo,
    take_pending_ppt_delivery_summary,
)

_QUERY = "做一份关于黄仁勋GTC讲话的PPT"


async def _empty_stream(*_args, **_kwargs):
    if False:
        yield None


def _fake_turbo():
    inst = MagicMock()
    inst.artifact_holder = {}
    inst.resume_stream = MagicMock(side_effect=_empty_stream)
    inst.run_stream = MagicMock(side_effect=_empty_stream)
    return inst


def _isolated_session_side_effect(main_session: MagicMock):
    """create_agent_session 的 side_effect：首次返回 main_session，其余返回隔离 mock。"""
    counter = {"n": 0}

    def _factory(*_args, **_kwargs):
        counter["n"] += 1
        if counter["n"] == 1:
            return main_session
        isolated = MagicMock()
        isolated.pre_run = AsyncMock()
        isolated.post_run = AsyncMock()
        isolated.close_stream = AsyncMock()
        return isolated

    return _factory


@contextmanager
def _invoke_env(adapter, turbo, turbo_session, parent_session=None):
    """skill_turbo.invoke 的公共 patch 集；parent_session 非空时走事件转发路径。"""
    with (
        patch(
            "jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools."
            "get_current_skill_turbo_adapter",
            return_value=adapter,
        ),
        patch(
            "jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools."
            "get_current_task_id",
            return_value=None,
        ),
        patch(
            "jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools."
            "get_skill_turbo_resume_answers",
            return_value=None,
        ),
        patch(
            "jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools."
            "get_current_request_metadata",
            return_value={},
        ),
        patch(
            "jiuwenswarm.agents.harness.common.tools.subagent_executor."
            "get_subagent_parent_session",
            return_value=parent_session,
        ),
        patch(
            "jiuwenswarm.agents.harness.common.tools.subagent_executor."
            "context_vars.get_effective_request_workspace_dir",
            return_value=None,
        ),
        patch(
            "jiuwenswarm.server.runtime.skill_turbo.agent.SkillTurbo",
            return_value=turbo,
        ),
        patch(
            "openjiuwen.core.session.agent.create_agent_session",
            side_effect=_isolated_session_side_effect(turbo_session),
        ),
        patch(
            "jiuwenswarm.server.runtime.skill_turbo.permission_bridge.set_skill_turbo_id",
        ),
        patch(
            "jiuwenswarm.server.runtime.skill_turbo.permission_bridge.load_resume_ctx",
            AsyncMock(return_value=None),
        ),
    ):
        yield


@pytest.fixture
def _skill_turbo_runtime():
    adapter = MagicMock()
    adapter.build_skill_turbo_config.return_value = MagicMock()
    adapter._instance = MagicMock(card=MagicMock())
    turbo_session = MagicMock()
    turbo_session.post_run = AsyncMock()
    return adapter, turbo_session


@pytest.fixture(autouse=True)
def _reset_task_slot_guard():
    task_slot_guard.reset_task_slot_registry()
    yield
    task_slot_guard.reset_task_slot_registry()


def _plan_finished_failed_stream(error: str):
    async def _gen(*_args, **_kwargs):
        yield SimpleNamespace(
            payload={
                "event_type": "plan.finished",
                "plan_name": "root",
                "final": True,
                "status": "failed",
                "error": error,
            }
        )
        yield SimpleNamespace(
            payload={"event_type": "complete", "plan_name": "root", "final": True}
        )

    return _gen


def _chat_error_early_exit_stream(error: str):
    async def _gen(*_args, **_kwargs):
        yield SimpleNamespace(payload={"event_type": "chat.error", "error": error})
        yield SimpleNamespace(
            payload={"event_type": "complete", "plan_name": "root", "final": True}
        )

    return _gen


@pytest.mark.asyncio
async def test_non_streaming_full_steps_only_include_current_execution():
    from jiuwenswarm.server.runtime.skill_turbo.executor import SkillTurboExecutor

    env = MagicMock(skill_code_import_prefixes=[], skill_root="", skill_name="", register_tools=AsyncMock())
    executor = SkillTurboExecutor(env)

    async def run(inputs):
        child = SimpleNamespace(depth=1, plan_name=inputs["node"])
        await executor._after_subplan_execute(child, inputs, {"status": "ok"})

    with patch.object(executor, "_prepare_root_node", return_value=SimpleNamespace(run=run)):
        for node in ("draft", "publish"):
            await executor.execute_plan("plan", {"node": node, "session_id": "same-session"})
            assert executor.full_steps == [{"node": node, "status": "ok"}]


@pytest.mark.asyncio
async def test_full_steps_only_include_direct_node_names_and_execution_status():
    from jiuwenswarm.server.runtime.skill_turbo.executor import SkillTurboExecutor

    executor = SkillTurboExecutor(MagicMock(skill_code_import_prefixes=[]))
    for depth, name, output in (
        (2, "nested", {"status": "ok"}),
        (1, "draft", {"status": "partial", "result": "private"}),
        (1, "publish", {"status": "error", "message": "private"}),
    ):
        await executor._after_subplan_execute(SimpleNamespace(depth=depth, plan_name=name), {}, output)

    assert executor.full_steps == [
        {"node": "draft", "status": "partial"},
        {"node": "publish", "status": "failed"},
    ]


@pytest.mark.asyncio
async def test_full_reports_nodes_and_keeps_contract_progress(_skill_turbo_runtime):
    adapter, turbo_session = _skill_turbo_runtime
    turbo = _fake_turbo()
    turbo.full_steps = [{"node": "create_document", "status": "ok"}]

    async def run_full(skill, inputs, request_id, channel_id):
        inputs["execution_contract"] = {"steps": [{"id": "prepare"}, {"id": "write"}]}
        yield SimpleNamespace(payload={"event_type": "plan.finished", "status": "ok"})

    recorded = []

    async def finish(result, policy):
        recorded.extend(result["results"])
        result["task_progress"] = {"task_complete": True}
        return result

    turbo.run_skill_stream = run_full
    with (
        _invoke_env(adapter, turbo, turbo_session),
        patch("jiuwenswarm.server.runtime.skill_turbo.execution_contract.finish_call", new=finish),
    ):
        result = await skill_turbo.invoke({"query": _QUERY, "skill": "demo", "accelerator": "__full__"})

    assert recorded == [{"accelerator": name, "status": "ok"} for name in ("prepare", "write")]
    assert result["task_progress"]["task_complete"] is True
    assert result["mode"] == "full" and result["accelerator"] == "__full__"
    assert result["steps"] == turbo.full_steps
    assert "results" not in result


@pytest.mark.asyncio
async def test_plan_finished_failed_forces_tool_failure(_skill_turbo_runtime) -> None:
    """plan.finished(failed) 不得被包装成 success=True「任务已完成」（S_07 不变量 19）。"""
    adapter, turbo_session = _skill_turbo_runtime
    turbo = _fake_turbo()
    turbo.run_stream = MagicMock(
        side_effect=_plan_finished_failed_stream("文档解析未完成：doc_raw.md 为空或不存在")
    )
    with _invoke_env(adapter, turbo, turbo_session):
        result = await skill_turbo.invoke({"query": _QUERY})

    assert result.get("success") is False
    assert "加速流水线执行失败" in str(result.get("error") or "")
    assert "doc_raw.md 为空或不存在" in str(result.get("error") or "")
    assert "任务已完成" not in str(result.get("result") or "")
    turbo.run_stream.assert_called_once()


@pytest.mark.asyncio
async def test_chat_error_early_exit_forces_tool_failure(_skill_turbo_runtime) -> None:
    """E5/E6 只发 chat.error + complete、无 plan.finished 时同样不得虚报成功。"""
    adapter, turbo_session = _skill_turbo_runtime
    parent_session = SimpleNamespace(
        write_stream=AsyncMock(),
        get_session_id=lambda: "sess-chat-error",
    )
    turbo = _fake_turbo()
    turbo.run_stream = MagicMock(
        side_effect=_chat_error_early_exit_stream("规划代码校验失败: root 变量缺失")
    )
    with _invoke_env(adapter, turbo, turbo_session, parent_session):
        result = await skill_turbo.invoke({"query": _QUERY})

    assert result.get("success") is False
    assert "加速流水线执行失败" in str(result.get("error") or "")
    assert "规划代码校验失败" in str(result.get("error") or "")
    assert "任务已完成" not in str(result.get("result") or "")
    turbo.run_stream.assert_called_once()


@pytest.mark.asyncio
async def test_blocked_handoff_preserved_over_failure_signal(_skill_turbo_runtime) -> None:
    """blocked standard_handoff 优先于通用失败收口，交付上下文不得丢失（B_25）。"""
    adapter, turbo_session = _skill_turbo_runtime
    turbo = _fake_turbo()
    handoff = {"status": "blocked", "reason": "缺少原始文稿"}
    turbo.artifact_holder = {"p9_delivery": {"info": {"standard_handoff": handoff}}}
    turbo.run_stream = MagicMock(
        side_effect=_plan_finished_failed_stream("节点执行异常")
    )
    with _invoke_env(adapter, turbo, turbo_session):
        result = await skill_turbo.invoke({"query": _QUERY})

    assert result.get("success") is False
    assert result.get("status") == "blocked"
    assert result.get("error") == "缺少原始文稿"
    assert result.get("standard_handoff") == handoff
    assert "standard_handoff" in str(result.get("display") or "")
    assert "加速流水线执行失败" not in str(result.get("error") or "")


@pytest.mark.asyncio
async def test_confirmed_delivery_wins_over_failure_signal(_skill_turbo_runtime) -> None:
    """中途事件化失败但流水线已真实交付时，不得反向宣称"未交付"（S_07 不变量 19）。"""
    adapter, turbo_session = _skill_turbo_runtime
    turbo = _fake_turbo()
    turbo.artifact_holder = {"p8_delivery": {"info": {"send_file_status": "sent"}}}
    turbo.run_stream = MagicMock(
        side_effect=_plan_finished_failed_stream("中间阶段异常但交付完成")
    )
    with _invoke_env(adapter, turbo, turbo_session):
        result = await skill_turbo.invoke({"query": _QUERY})

    assert result.get("success") is True
    assert "加速流水线执行失败" not in str(result.get("result") or "")
    assert "加速流水线执行失败" not in str(result.get("error") or "")


@pytest.mark.asyncio
async def test_p10_skeleton_delivery_wins_over_failure_signal(_skill_turbo_runtime) -> None:
    """P10 骨架已生成时，plan.finished(failed) 不得翻转成功（骨架分支守卫）。"""
    adapter, turbo_session = _skill_turbo_runtime
    summary = "## 交付总结\n已生成四家公司对比分析.pptx"
    turbo = _fake_turbo()
    turbo.artifact_holder = {
        "p10_delivery": {
            "delivery_summary": summary,
            "info": {"delivery_status": "ok", "send_file_status": "sent"},
        }
    }
    turbo.run_stream = MagicMock(
        side_effect=_plan_finished_failed_stream("中间阶段异常但产物已交付")
    )
    with _invoke_env(adapter, turbo, turbo_session):
        result = await skill_turbo.invoke({"query": _QUERY})

    assert result.get("success") is True
    assert "加速流水线执行失败" not in str(result.get("result") or "")
    assert take_pending_ppt_delivery_summary() == summary


@pytest.mark.asyncio
async def test_chat_error_with_sent_delivery_wins_over_failure(_skill_turbo_runtime) -> None:
    """chat.error 早退但已 send_file_status=sent 时不得报未交付（组合守卫）。"""
    adapter, turbo_session = _skill_turbo_runtime
    turbo = _fake_turbo()
    turbo.artifact_holder = {"p8_delivery": {"info": {"send_file_status": "sent"}}}
    turbo.run_stream = MagicMock(
        side_effect=_chat_error_early_exit_stream("节点异常但文件已发送")
    )
    with _invoke_env(adapter, turbo, turbo_session):
        result = await skill_turbo.invoke({"query": _QUERY})

    assert result.get("success") is True
    assert "加速流水线执行失败" not in str(result.get("result") or "")
    assert "加速流水线执行失败" not in str(result.get("error") or "")


@pytest.mark.asyncio
async def test_failure_closure_goes_through_finish_call(_skill_turbo_runtime) -> None:
    """失败收口必须走 finish_call 核对剩余工作，而不是直接返回（B_25 / S_14）。"""
    async def _passthrough(result, _policy):
        return result

    adapter, turbo_session = _skill_turbo_runtime
    turbo = _fake_turbo()
    turbo.run_stream = MagicMock(
        side_effect=_plan_finished_failed_stream("节点执行异常")
    )
    finish = AsyncMock(side_effect=_passthrough)
    with (
        _invoke_env(adapter, turbo, turbo_session),
        patch(
            "jiuwenswarm.server.runtime.skill_turbo.execution_contract.finish_call",
            new=finish,
        ),
    ):
        result = await skill_turbo.invoke({"query": _QUERY})

    assert result.get("success") is False
    assert finish.await_count == 1
    assert finish.await_args.args[0]["success"] is False


def test_neutral_stop_hint_permits_skill_tool_fallback() -> None:
    """NEUTRAL 提示不得禁止 skill_tool 回退或用户显式重试（S_07 不变量 16）。"""
    assert _SKILL_TURBO_STOP_HINT_NEUTRAL, "两语言提示必须存在"
    cn = _SKILL_TURBO_STOP_HINT_NEUTRAL["cn"]
    en = _SKILL_TURBO_STOP_HINT_NEUTRAL["en"]
    assert "不要再次调用 skill_acceleration_exec 或 skill_tool" not in cn
    assert "Do NOT call skill_acceleration_exec or skill_tool" not in en
    assert "回退 skill_tool" in cn
    assert "fall back to skill_tool" in en

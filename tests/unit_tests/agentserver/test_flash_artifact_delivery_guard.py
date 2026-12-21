# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Flash 交付守卫：漏发提醒、回执消费、未交付清单与正文 HOLD 协调。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from openjiuwen.core.foundation.llm import AssistantMessage
from openjiuwen.core.single_agent.rail.base import ModelCallInputs, ToolCallInputs
from openjiuwen.harness.schema.task import TodoStatus

from jiuwenswarm.agents.harness.common.rails import artifact_delivery
from jiuwenswarm.agents.harness.common.rails.todo_close_gate import RoundHoldCoordinator
from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import record_turn_artifacts
from jiuwenswarm.agents.harness.common.skip_tool_compat import was_skipped
from jiuwenswarm.agents.harness.common.rails import deep_artifact_delivery_rail as guard_rail
from jiuwenswarm.agents.harness.flash.rails.flash_artifact_delivery_rail import (
    FlashArtifactDeliveryRail,
)
from jiuwenswarm.agents.harness.flash.rails.flash_todo_rail import FlashTodoRail


class _FakeSession:
    def __init__(self) -> None:
        self.events: list[str] = []

    def get_session_id(self) -> str:
        return "sess-flash"

    async def write_stream(self, schema: object) -> None:
        self.events.append(str(getattr(schema, "type", "")))


@pytest.fixture
def sent(monkeypatch) -> set[str]:
    """用可观测的「已送达集合」替换会话级推送台账，隔离真实会话状态。"""
    delivered: set[str] = set()

    async def _resolve(paths, session=None):
        return [path for path in paths if path not in delivered]

    def _confirmed(paths, **_kwargs):
        return {path: artifact_delivery.file_version(path) for path in paths if path in delivered}

    monkeypatch.setattr(guard_rail, "confirmed_delivery_versions", _confirmed)
    monkeypatch.setattr(guard_rail, "resolve_delivery_candidates", _resolve)
    monkeypatch.setattr(guard_rail, "_is_contract_governed", lambda: False)
    return delivered


@pytest.fixture
def verdict(monkeypatch):
    """控制交付判定输出；reply 为 None 表示模型不可用。"""
    holder = {"reply": json.dumps({"deliver": [], "skip_reason": "none", "missing": []}), "calls": []}

    async def _call(ctx, system_prompt, user_prompt):
        holder["calls"].append(user_prompt)
        return holder["reply"]

    monkeypatch.setattr(guard_rail, "call_delivery_check_model", _call)
    return holder


def _rail() -> FlashArtifactDeliveryRail:
    return FlashArtifactDeliveryRail()


def _report(tmp_path, name: str = "报告.pptx") -> str:
    path = tmp_path / name
    path.write_bytes(b"final")
    return str(path)


def _tool_ctx(session, path: str, *, nudge: bool = False) -> SimpleNamespace:
    call_id = artifact_delivery.DELIVERY_NUDGE_ID_PREFIX + "abc" if nudge else "call-send"
    return SimpleNamespace(
        session=session,
        inputs=ToolCallInputs(
            tool_name="send_file_to_user",
            tool_args={"abs_file_path_list": [path]},
            tool_call=SimpleNamespace(id=call_id),
            tool_result="ok",
        ),
        extra={},
    )


def _model_ctx(session, content: str, *, tools=None) -> SimpleNamespace:
    response = AssistantMessage(content=content, tool_calls=[])
    if tools is None:
        tools = [SimpleNamespace(name="send_file_to_user")]
    return SimpleNamespace(
        session=session,
        inputs=ModelCallInputs(response=response, tools=tools, react_iteration=1),
        extra={},
        agent=SimpleNamespace(_react_agent=SimpleNamespace(_config=SimpleNamespace(max_iterations=5))),
    )


def _todo_events(session) -> list[str]:
    return [event for event in session.events if event.startswith("todo_close")]


async def _setup(
    tmp_path, name: str = "报告.pptx"
) -> tuple[FlashArtifactDeliveryRail, _FakeSession, str, SimpleNamespace]:
    rail = _rail()
    session = _FakeSession()
    ctx = SimpleNamespace(session=session, extra={})
    await rail.before_invoke(ctx)
    path = _report(tmp_path, name)
    record_turn_artifacts(ctx, "write_file", [path])
    return rail, session, path, ctx


async def _round(rail, turn_ctx, content: str) -> SimpleNamespace:
    """同一回合的模型调用轮：沿用回合级 extra（生产中由 turn_extra 贯通两层钩子）。"""
    ctx = _model_ctx(turn_ctx.session, content)
    ctx.extra = turn_ctx.extra
    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)
    return ctx


# -- 漏发提醒 ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_missing_artifact_holds_then_nudges(tmp_path, sent, verdict) -> None:
    rail, session, path, turn_ctx = await _setup(tmp_path)
    verdict["reply"] = json.dumps({"deliver": [path], "skip_reason": "none", "missing": [path]})

    model = await _round(rail, turn_ctx, "PPT 已生成，路径如下。")

    calls = model.inputs.response.tool_calls
    assert [call.name for call in calls] == ["send_file_to_user"]
    assert str(calls[0].id).startswith(artifact_delivery.DELIVERY_NUDGE_ID_PREFIX)
    assert model.inputs.response.content == ""
    assert _todo_events(session) == ["todo_close_hold", "todo_close_drop"]
    assert len(verdict["calls"]) == 1
    assert [item["path"] for item in json.loads(verdict["calls"][0])["candidates"]] == [path]


@pytest.mark.asyncio
async def test_nudge_is_intercepted_without_real_send(tmp_path, sent, verdict) -> None:
    rail, session, path, turn_ctx = await _setup(tmp_path)
    verdict["reply"] = json.dumps({"deliver": [path], "skip_reason": "none", "missing": [path]})
    await _round(rail, turn_ctx, "done")

    tool_ctx = _tool_ctx(session, path, nudge=True)
    await rail.before_tool_call(tool_ctx)

    assert was_skipped(tool_ctx)
    assert "ARTIFACT_DELIVERY_REQUIRED" in tool_ctx.inputs.tool_result
    assert path in tool_ctx.inputs.tool_result
    assert sent == set()  # 系统不代发


@pytest.mark.asyncio
async def test_model_with_tool_calls_is_released_without_judging(tmp_path, sent, verdict) -> None:
    rail, session, _path, turn_ctx = await _setup(tmp_path)
    ctx = _model_ctx(session, "")
    ctx.extra = turn_ctx.extra
    ctx.inputs.response.tool_calls = [SimpleNamespace(id="call-1", name="send_file_to_user")]

    await rail.before_model_call(ctx)
    await rail.after_model_call(ctx)

    assert _todo_events(session) == ["todo_close_hold", "todo_close_release"]
    assert verdict["calls"] == []


# -- 回执消费与版本指纹 ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_invoke_tool_wrapped_send_records_receipt(tmp_path, sent, verdict) -> None:
    """invoke_tool 包装的发送调用必须按内层 send_file_to_user 记账回执。"""
    rail, session, path, turn_ctx = await _setup(tmp_path)
    tool_ctx = SimpleNamespace(
        session=session,
        inputs=ToolCallInputs(
            tool_name="invoke_tool",
            tool_args={
                "tool_name": "send_file_to_user",
                "arguments": {"abs_file_path_list": [path]},
            },
            tool_call=SimpleNamespace(id="call-invoke-send"),
            tool_result="ok",
        ),
        extra=dict(turn_ctx.extra),
    )
    sent.add(path)
    await rail.after_tool_call(tool_ctx)
    state = turn_ctx.extra[artifact_delivery.DELIVERY_SUMMARY_EXTRA_KEY]
    assert artifact_delivery.path_key(path) in state.receipts
    assert artifact_delivery.path_key(path) in state.attempted


@pytest.mark.asyncio
async def test_receipt_consumes_candidates_and_stops_hold(tmp_path, sent, verdict) -> None:
    rail, session, path, turn_ctx = await _setup(tmp_path)
    tool_ctx = _tool_ctx(session, path)
    # 工具回调拿到的是回合级 extra 的浅拷贝，回执必须落到同一份状态对象上。
    tool_ctx.extra = dict(turn_ctx.extra)
    sent.add(path)  # 这次发送成功
    await rail.after_tool_call(tool_ctx)
    state = turn_ctx.extra[artifact_delivery.DELIVERY_SUMMARY_EXTRA_KEY]
    assert state.receipts == {artifact_delivery.path_key(path): artifact_delivery.file_version(path)}
    sent.add(path)
    session.events.clear()

    await _round(rail, turn_ctx, "已发送")

    assert _todo_events(session) == []
    assert verdict["calls"] == []


def test_partition_by_receipt_uses_version(tmp_path) -> None:
    path = _report(tmp_path)
    key = artifact_delivery.path_key(path)
    version = artifact_delivery.file_version(path)
    # 同路径重新导出（版本指纹变化）：不再触发补发，只进「已更新版本」清单。
    assert artifact_delivery.partition_by_receipt([path], {key: version}) == ([], [])
    assert artifact_delivery.partition_by_receipt([path], {key: (version[0] + 1, version[1])}) == (
        [],
        [path],
    )
    assert artifact_delivery.partition_by_receipt([path], {}) == ([path], [])
    assert artifact_delivery.file_version(str(tmp_path / "missing.pptx")) is None


@pytest.mark.asyncio
async def test_exempt_reply_releases_without_nudge_or_notice(tmp_path, sent, verdict) -> None:
    rail, session, path, turn_ctx = await _setup(tmp_path)
    verdict["reply"] = json.dumps({"deliver": [], "skip_reason": "asking_confirmation", "missing": []})

    model = await _round(rail, turn_ctx, "需要我把这份 PPT 发给你吗？")
    await rail.after_invoke(SimpleNamespace(session=session, extra=turn_ctx.extra))

    assert model.inputs.response.tool_calls == []
    assert model.inputs.response.content.startswith("需要我")
    assert _todo_events(session) == ["todo_close_hold", "todo_close_release"]
    state = turn_ctx.extra[artifact_delivery.DELIVERY_SUMMARY_EXTRA_KEY]
    assert state.exempt and state.notice == "" and state.undelivered == []


@pytest.mark.asyncio
async def test_judge_failure_lists_without_nudge(tmp_path, sent, verdict) -> None:
    rail, session, path, turn_ctx = await _setup(tmp_path)
    # 判定失败（模型不可用 / 超时）：不催办，放行正文，但按未交付追加清单。
    verdict["reply"] = None

    model = await _round(rail, turn_ctx, "PPT 已生成，路径如下。")

    assert model.inputs.response.tool_calls == []
    assert _todo_events(session) == ["todo_close_hold", "todo_close_release"]
    turn_ctx.exception = None
    await rail.after_invoke(turn_ctx)
    state = turn_ctx.extra[artifact_delivery.DELIVERY_SUMMARY_EXTRA_KEY]
    assert state.undelivered == [{"path": path, "reason": artifact_delivery.REASON_NOT_ATTEMPTED}]
    assert path in state.notice


@pytest.mark.asyncio
async def test_not_wanted_artifact_is_neither_nudged_nor_listed(tmp_path, sent, verdict) -> None:
    rail, session, path, turn_ctx = await _setup(tmp_path)
    # 模型判 deliver 为空是结论：不提醒，也不算未交付。
    verdict["reply"] = json.dumps({"deliver": [], "skip_reason": "none", "missing": []})

    model = await _round(rail, turn_ctx, "PPT 已生成，路径如下。")

    assert model.inputs.response.tool_calls == []
    assert _todo_events(session) == ["todo_close_hold", "todo_close_release"]
    turn_ctx.exception = None
    await rail.after_invoke(turn_ctx)
    state = turn_ctx.extra[artifact_delivery.DELIVERY_SUMMARY_EXTRA_KEY]
    assert state.undelivered == [] and state.notice == ""


# -- 提醒预算与统一提交 ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_second_nudge_only_after_failed_send(tmp_path, sent, verdict) -> None:
    rail, session, path, turn_ctx = await _setup(tmp_path)
    verdict["reply"] = json.dumps({"deliver": [path], "skip_reason": "none", "missing": [path]})

    first = await _round(rail, turn_ctx, "done")
    assert len(first.inputs.response.tool_calls) == 1
    session.events.clear()
    # 提醒后模型只回文字、没有尝试发送：不再给第二次提醒；没有提醒预算就不再挂 HOLD，
    # 正文直接放行，终态列入未交付清单。
    second = await _round(rail, turn_ctx, "仍然没有发送")
    assert second.inputs.response.tool_calls == []
    assert second.inputs.response.content == "仍然没有发送"
    assert _todo_events(session) == []
    await rail.after_invoke(SimpleNamespace(session=session, extra=turn_ctx.extra))
    state = turn_ctx.extra[artifact_delivery.DELIVERY_SUMMARY_EXTRA_KEY]
    assert state.nudges == 1
    assert state.undelivered == [{"path": path, "reason": artifact_delivery.REASON_NOT_ATTEMPTED}]


@pytest.mark.asyncio
async def test_failed_send_allows_one_retry_then_lists(tmp_path, sent, verdict) -> None:
    rail, session, path, turn_ctx = await _setup(tmp_path)
    verdict["reply"] = json.dumps({"deliver": [path], "skip_reason": "none", "missing": [path]})
    await _round(rail, turn_ctx, "done")
    session.events.clear()
    # 模型尝试发送但失败（台账里没有送达记录）。
    tool_ctx = _tool_ctx(session, path)
    tool_ctx.extra = dict(turn_ctx.extra)
    await rail.after_tool_call(tool_ctx)

    retry = await _round(rail, turn_ctx, "发送失败了")

    assert len(retry.inputs.response.tool_calls) == 1
    session.events.clear()
    third = await _round(rail, turn_ctx, "还是失败")
    assert third.inputs.response.tool_calls == []  # 两次提醒用完，不再挂 HOLD
    assert _todo_events(session) == []
    await rail.after_invoke(SimpleNamespace(session=session, extra=turn_ctx.extra))
    state = turn_ctx.extra[artifact_delivery.DELIVERY_SUMMARY_EXTRA_KEY]
    assert state.nudges == 2
    assert state.undelivered == [{"path": path, "reason": artifact_delivery.REASON_SEND_FAILED}]


class _FakeListEngine:
    def __init__(self, statuses: dict[str, TodoStatus]) -> None:
        self.statuses = statuses

    async def load_todos(self, session_id: str) -> list:
        return [
            SimpleNamespace(id=key, content=f"任务 {key}", status=status)
            for key, status in self.statuses.items()
        ]


def _todo_ctx(session) -> SimpleNamespace:
    return SimpleNamespace(
        session=session,
        inputs=ToolCallInputs(
            tool_name="todo",
            tool_args={"action": "modify"},
            tool_call=SimpleNamespace(id="call-todo"),
            tool_result={"message": "Successfully updated tasks"},
        ),
        extra={},
    )


def _todo_rail() -> FlashTodoRail:
    rail = FlashTodoRail()
    rail.engines = {"list": _FakeListEngine({"deliver": TodoStatus.IN_PROGRESS})}
    rail._agent = SimpleNamespace(_react_agent=SimpleNamespace(_config=SimpleNamespace(max_iterations=5)))
    return rail


@pytest.mark.asyncio
async def test_dual_hold_commits_once_with_drop(tmp_path, sent, verdict) -> None:
    todo = _todo_rail()
    guard, session, path, turn_ctx = await _setup(tmp_path)
    await todo.before_invoke(SimpleNamespace(session=session, extra={}))
    await todo.after_tool_call(_todo_ctx(session))
    verdict["reply"] = json.dumps({"deliver": [path], "skip_reason": "none", "missing": [path]})
    ctx = _model_ctx(session, "PPT 已生成")
    ctx.extra = turn_ctx.extra
    # 同一轮：待办与产物两个守卫都挂 HOLD，按优先级依次执行模型钩子。
    await todo.before_model_call(ctx)
    await guard.before_model_call(ctx)
    assert _todo_events(session) == ["todo_close_hold", "todo_close_hold"]
    await todo.after_model_call(ctx)
    assert _todo_events(session) == ["todo_close_hold", "todo_close_hold"]  # 待办方只登记意图
    await guard.after_model_call(ctx)

    # 任一方 DROP 即 DROP：没有提前的 RELEASE 把待丢的正文放出去。
    assert _todo_events(session) == ["todo_close_hold", "todo_close_hold", "todo_close_drop"]


@pytest.mark.asyncio
async def test_dual_hold_releases_when_both_release(tmp_path, sent, verdict) -> None:
    todo = _todo_rail()
    guard, session, path, turn_ctx = await _setup(tmp_path)
    await todo.before_invoke(SimpleNamespace(session=session, extra={}))
    await todo.after_tool_call(_todo_ctx(session))
    ctx = _model_ctx(session, "先读取一下文件")
    ctx.extra = turn_ctx.extra
    # 本轮模型还要调工具：两个守卫都只登记放行意图。
    ctx.inputs.response.tool_calls = [SimpleNamespace(id="call-x", name="read_file")]
    await todo.before_model_call(ctx)
    await guard.before_model_call(ctx)
    await todo.after_model_call(ctx)
    await guard.after_model_call(ctx)

    assert ctx.inputs.response.content.startswith("先读取")
    assert _todo_events(session) == ["todo_close_hold", "todo_close_hold", "todo_close_release"]


@pytest.mark.asyncio
async def test_after_invoke_force_commits_pending_hold(tmp_path, sent) -> None:
    coordinator = RoundHoldCoordinator()
    session = _FakeSession()
    marks: list[tuple[str, bool]] = []
    coordinator.hold("artifact_delivery", lambda kind, wrote: marks.append((kind, wrote)))
    assert coordinator.pending
    # 参与方异常退出、没有登记任何意图：必须无条件提交，按 RELEASE 放行正文。
    await coordinator.commit(session)
    assert session.events == ["todo_close_release"]
    assert marks == [("release", True)]
    assert not coordinator.pending

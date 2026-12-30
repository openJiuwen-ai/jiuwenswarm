# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Deep 交付守卫：装配范围、守卫行为复用、hook 去重与待办收口统一提交。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from openjiuwen.core.foundation.llm import AssistantMessage, ToolCall
from openjiuwen.core.single_agent.rail.base import ModelCallInputs, ToolCallInputs

from jiuwenswarm.agents.harness.common.rails import artifact_delivery
from jiuwenswarm.agents.harness.common.rails import artifact_post_process_rail as apr
from jiuwenswarm.agents.harness.common.rails import deep_artifact_delivery_rail as guard_rail
from jiuwenswarm.agents.harness.common.rails.artifact_post_process_rail import (
    ArtifactPostProcessRail,
)
from jiuwenswarm.agents.harness.common.rails.deep_artifact_delivery_rail import (
    ArtifactDeliveryGuardRail,
    DeepArtifactDeliveryRail,
)
from jiuwenswarm.agents.harness.common.rails.task_execution_rail import TaskExecutionRail
from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import (
    _EXTRA_ARTIFACTS,
    record_turn_artifacts,
)


class _FakeSession:
    def __init__(self) -> None:
        self.events: list[str] = []

    def get_session_id(self) -> str:
        return "sess-deep"

    async def write_stream(self, schema: object) -> None:
        self.events.append(str(getattr(schema, "type", "")))


@pytest.fixture
def sent(monkeypatch) -> set[str]:
    """用可观测的「已送达集合」替换会话级推送台账，隔离真实会话状态。"""
    delivered: set[str] = set()

    async def _resolve(paths, session=None):
        return [path for path in paths if path not in delivered]

    monkeypatch.setattr(guard_rail, "resolve_delivery_candidates", _resolve)
    monkeypatch.setattr(guard_rail, "_is_contract_governed", lambda: False)
    return delivered


@pytest.fixture
def verdict(monkeypatch):
    """控制交付判定输出；reply 为 None 表示模型不可用。"""
    holder = {"reply": json.dumps({"deliver": [], "skip_reason": "none", "missing": []})}

    async def _call(ctx, system_prompt, user_prompt):
        return holder["reply"]

    monkeypatch.setattr(guard_rail, "call_delivery_check_model", _call)
    return holder


def _report(tmp_path, name: str = "季度分析.xlsx") -> str:
    path = tmp_path / name
    path.write_bytes(b"final")
    return str(path)


def _model_ctx(session, content: str) -> SimpleNamespace:
    return SimpleNamespace(
        session=session,
        inputs=ModelCallInputs(
            response=AssistantMessage(content=content, tool_calls=[]),
            tools=[SimpleNamespace(name="send_file_to_user")],
            react_iteration=1,
        ),
        extra={},
        agent=SimpleNamespace(_react_agent=SimpleNamespace(_config=SimpleNamespace(max_iterations=5))),
    )


def _tool_ctx(session, path: str) -> SimpleNamespace:
    return SimpleNamespace(
        session=session,
        inputs=ToolCallInputs(
            tool_name="write_file",
            tool_args={"path": path},
            tool_call=SimpleNamespace(id="call-write"),
            tool_result="ok",
        ),
        extra={},
    )


def _todo_events(session) -> list[str]:
    return [event for event in session.events if event.startswith("todo_close")]


def _todo_rail_with_open_task() -> TaskExecutionRail:
    rail = TaskExecutionRail()
    rail._todo_map = {
        "env": {"id": "env", "content": "环境预检", "status": "in_progress"},
    }
    rail._todo_started.add("env")
    rail._active_tasks["todo:env"] = SimpleNamespace()
    return rail


# -- 组合与装配 -------------------------------------------------------------------


def test_deep_rail_composes_guard_and_detection() -> None:
    rail = DeepArtifactDeliveryRail()

    assert isinstance(rail, ArtifactDeliveryGuardRail)
    assert isinstance(rail, ArtifactPostProcessRail)
    assert DeepArtifactDeliveryRail.priority == 85
    assert DeepArtifactDeliveryRail.inherit_to_subagents is False
    assert rail.log_prefix == "[DeepArtifactDeliveryRail]"
    # Deep 默认没有其它产物 rail 登记，本类自带检测；启用 TaskExecutionRail 时跳过它已处理的文件。
    assert rail._skip_registered_artifacts is True
    assert rail._coauthor_header_enabled is False


def test_deep_adapter_wires_guard_for_agent_modes() -> None:
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    adapter = JiuWenSwarmDeepAdapter()

    for mode in ("agent", "agent.plan"):
        rails = adapter._build_agent_rails({}, {"models": {}}, mode=mode)
        assert any(isinstance(rail, DeepArtifactDeliveryRail) for rail in rails), mode


def test_deep_adapter_skips_guard_for_team_mode() -> None:
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    adapter = JiuWenSwarmDeepAdapter()

    rails = adapter._build_agent_rails({}, {"models": {}}, mode="team")
    assert not any(isinstance(rail, DeepArtifactDeliveryRail) for rail in rails)


# -- 守卫行为（Deep 实例复用同一份实现） -------------------------------------------


@pytest.mark.asyncio
async def test_deep_guard_holds_then_nudges(tmp_path, sent, verdict) -> None:
    rail = DeepArtifactDeliveryRail()
    session = _FakeSession()
    turn_ctx = SimpleNamespace(session=session, extra={})
    await rail.before_invoke(turn_ctx)
    path = _report(tmp_path)
    record_turn_artifacts(turn_ctx, "write_file", [path])
    verdict["reply"] = json.dumps({"deliver": [path], "skip_reason": "none", "missing": [path]})

    model = _model_ctx(session, "表格已生成，路径如下。")
    model.extra = turn_ctx.extra
    await rail.before_model_call(model)
    await rail.after_model_call(model)

    calls = model.inputs.response.tool_calls
    assert [call.name for call in calls] == ["send_file_to_user"]
    assert str(calls[0].id).startswith(artifact_delivery.DELIVERY_NUDGE_ID_PREFIX)
    assert model.inputs.response.content == ""
    assert _todo_events(session) == ["todo_close_hold", "todo_close_drop"]


# -- hook 去重 --------------------------------------------------------------------


def _stub_detection(monkeypatch, path: str) -> list[dict]:
    """桩掉产物检测与后处理 hook，只观察 hook 是否被触发。"""
    hooks: list[dict] = []

    async def _detect(ctx, session_id, tool_start_time, *, log_prefix, baseline=None):
        return SimpleNamespace(tool_name="write_file", paths=[path])

    async def _fire(**kwargs):
        hooks.append(kwargs)
        return True

    monkeypatch.setattr(apr, "detect_artifact_paths_safe", _detect)
    monkeypatch.setattr(apr, "fire_artifact_hook", _fire)
    return hooks


@pytest.mark.asyncio
async def test_deep_rail_skips_hook_for_already_registered_artifact(tmp_path, monkeypatch) -> None:
    rail = DeepArtifactDeliveryRail()
    session = _FakeSession()
    path = _report(tmp_path)
    turn_ctx = SimpleNamespace(session=session, extra={})
    await rail.before_invoke(turn_ctx)
    # TaskExecutionRail 已排在本类之前：该文件已经登记并处理过。
    record_turn_artifacts(turn_ctx, "write_file", [path])
    hooks = _stub_detection(monkeypatch, path)

    tool_ctx = _tool_ctx(session, path)
    tool_ctx.extra = turn_ctx.extra
    await rail.before_tool_call(tool_ctx)
    await rail.after_tool_call(tool_ctx)

    assert hooks == []
    assert len(turn_ctx.extra[_EXTRA_ARTIFACTS]) == 1


@pytest.mark.asyncio
async def test_deep_rail_runs_hook_for_new_artifact(tmp_path, monkeypatch) -> None:
    rail = DeepArtifactDeliveryRail()
    session = _FakeSession()
    path = _report(tmp_path)
    turn_ctx = SimpleNamespace(session=session, extra={})
    await rail.before_invoke(turn_ctx)
    hooks = _stub_detection(monkeypatch, path)

    tool_ctx = _tool_ctx(session, path)
    tool_ctx.extra = turn_ctx.extra
    await rail.before_tool_call(tool_ctx)
    await rail.after_tool_call(tool_ctx)

    assert len(hooks) == 1
    assert hooks[0]["artifact_paths"] == [path]
    assert hooks[0]["tool_name"] == "write_file"


# -- 与待办收口共用提交点 -----------------------------------------------------------


@pytest.mark.asyncio
async def test_deep_guard_and_task_execution_commit_once(tmp_path, sent, verdict) -> None:
    todo = _todo_rail_with_open_task()
    guard = DeepArtifactDeliveryRail()
    session = _FakeSession()
    turn_ctx = SimpleNamespace(session=session, extra={})
    await guard.before_invoke(turn_ctx)
    path = _report(tmp_path)
    record_turn_artifacts(turn_ctx, "write_file", [path])
    verdict["reply"] = json.dumps({"deliver": [path], "skip_reason": "none", "missing": [path]})

    model = _model_ctx(session, "表格已生成")
    model.extra = turn_ctx.extra
    # 装配顺序：TaskExecutionRail 在交付守卫之前，两者都挂 HOLD。
    await todo.before_model_call(model)
    await guard.before_model_call(model)
    assert _todo_events(session) == ["todo_close_hold", "todo_close_hold"]

    # 待办方只想登记意图，不单独写帧。
    await todo.after_model_call(model)
    assert _todo_events(session) == ["todo_close_hold", "todo_close_hold"]

    # 守卫最后登记：任一方 DROP 即 DROP，全程只提交一帧。
    await guard.after_model_call(model)
    assert _todo_events(session) == ["todo_close_hold", "todo_close_hold", "todo_close_drop"]


@pytest.mark.asyncio
async def test_deep_rail_hooks_own_artifact_again_after_edit(tmp_path, monkeypatch) -> None:
    """同回合二次改写同一文件：版本变化必须再次触发 hook。

    本 rail 自己登记的路径不能被登记表当成「其它 rail 已处理」，否则 Deep
    默认装配（不挂 TaskExecutionRail）下第二次 write/edit 会静默跳过后处理。
    """
    rail = DeepArtifactDeliveryRail()
    session = _FakeSession()
    path = _report(tmp_path)
    turn_ctx = SimpleNamespace(session=session, extra={})
    await rail.before_invoke(turn_ctx)
    hooks = _stub_detection(monkeypatch, path)

    first = _tool_ctx(session, path)
    first.extra = turn_ctx.extra
    await rail.before_tool_call(first)
    await rail.after_tool_call(first)

    # 模拟 edit_file 改写：内容变化导致版本三元组变化。
    (tmp_path / "季度分析.xlsx").write_bytes(b"final-v2-longer")
    second = _tool_ctx(session, path)
    second.extra = turn_ctx.extra
    await rail.before_tool_call(second)
    await rail.after_tool_call(second)

    assert len(hooks) == 2
    assert hooks[0]["artifact_paths"] == [path]
    assert hooks[1]["artifact_paths"] == [path]


@pytest.mark.asyncio
async def test_deep_rail_retries_failed_hook_for_own_artifact(tmp_path, monkeypatch) -> None:
    """首次 hook 未成功不 mark：同路径再次检出时必须重试。"""
    rail = DeepArtifactDeliveryRail()
    session = _FakeSession()
    path = _report(tmp_path)
    turn_ctx = SimpleNamespace(session=session, extra={})
    await rail.before_invoke(turn_ctx)
    fired: list[dict] = []

    async def _detect(ctx, session_id, tool_start_time, *, log_prefix, baseline=None):
        return SimpleNamespace(tool_name="write_file", paths=[path])

    async def _fire(**kwargs):
        fired.append(kwargs)
        # 首次失败不 mark_hooked，第二次检测应重试。
        return len(fired) > 1

    monkeypatch.setattr(apr, "detect_artifact_paths_safe", _detect)
    monkeypatch.setattr(apr, "fire_artifact_hook", _fire)

    for _ in range(2):
        tool_ctx = _tool_ctx(session, path)
        tool_ctx.extra = turn_ctx.extra
        await rail.before_tool_call(tool_ctx)
        await rail.after_tool_call(tool_ctx)

    assert len(fired) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "skip_reason",
    ["asking_confirmation", "draft", "local_only", "not_final"],
)
async def test_deep_guard_exempt_never_nudges(tmp_path, sent, verdict, skip_reason) -> None:
    """skip_reason 豁免优先：即使模型同时给出 deliver/missing 也不催办、不清正文。"""
    rail = DeepArtifactDeliveryRail()
    session = _FakeSession()
    turn_ctx = SimpleNamespace(session=session, extra={})
    await rail.before_invoke(turn_ctx)
    path = _report(tmp_path)
    record_turn_artifacts(turn_ctx, "write_file", [path])
    verdict["reply"] = json.dumps(
        {"deliver": [path], "skip_reason": skip_reason, "missing": [path]}
    )

    model = _model_ctx(session, "需要我把这份表格发给你吗？")
    model.extra = turn_ctx.extra
    await rail.before_model_call(model)
    await rail.after_model_call(model)
    await rail.after_invoke(model)

    state = rail._state(model)
    assert state is not None
    assert state.exempt is True
    assert state.wanted == []
    assert state.undelivered == []
    assert state.notice == ""
    assert model.inputs.response.tool_calls == []
    assert model.inputs.response.content == "需要我把这份表格发给你吗？"
    # 只挂 HOLD 后统一 RELEASE，不产生 DROP。
    assert _todo_events(session) == ["todo_close_hold", "todo_close_release"]


# -- 候选集：`_work` 暂存目录与交付物区分 -------------------------------------------


def _work_artifact(tmp_path, name: str = "sales-contract.json") -> str:
    path = tmp_path / "_work" / "runs" / "r1" / "generic" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}", encoding="utf-8")
    return str(path)


def test_registered_drops_work_scratch_when_deliverables_exist(tmp_path) -> None:
    """有正常目录产物时，`_work` 下的契约 / 回执 / 校验报告不进候选集。"""
    rail = DeepArtifactDeliveryRail()
    ctx = SimpleNamespace(session=_FakeSession(), extra={})
    report = _report(tmp_path)
    record_turn_artifacts(ctx, "write_file", [report, _work_artifact(tmp_path)])

    assert rail._registered(ctx) == [report]


def test_registered_keeps_work_artifacts_when_only_candidates(tmp_path) -> None:
    """整轮产物都在 `_work` 时保留：避免用户确实要求在该目录产出时静默漏交付。"""
    rail = DeepArtifactDeliveryRail()
    ctx = SimpleNamespace(session=_FakeSession(), extra={})
    work = _work_artifact(tmp_path)
    record_turn_artifacts(ctx, "write_file", [work])

    assert rail._registered(ctx) == [work]


# -- 判定调用预算与用户原文 ---------------------------------------------------------


@pytest.mark.asyncio
async def test_delivery_judge_uses_low_reasoning_and_larger_budget(monkeypatch) -> None:
    """始终思考族 reasoning 计入 max_tokens：预算须留足，并按白名单降到最低思考档。"""
    captured: dict = {}

    class _LLM:
        model_config = SimpleNamespace(model_name="glm-5.3")

        async def stream(self, messages, **kwargs):
            captured.update(kwargs)
            yield SimpleNamespace(
                content=json.dumps({"deliver": [], "skip_reason": "none", "missing": []})
            )

    ctx = SimpleNamespace(agent=SimpleNamespace(_get_llm=lambda: _LLM()))
    raw = await artifact_delivery.call_delivery_check_model(ctx, "sys", "user")

    assert raw is not None
    assert captured["max_tokens"] == artifact_delivery.DELIVERY_CHECK_MAX_TOKENS
    assert captured["max_tokens"] >= 2048
    assert captured["reasoning_effort"] == "low"


@pytest.mark.asyncio
async def test_delivery_judge_gives_up_after_total_budget(monkeypatch) -> None:
    """流一直吐分片（空闲超时不会触发）时，整次判定仍受总上限约束并降级返回 None。"""

    class _LLM:
        model_config = SimpleNamespace(model_name="gpt-4o")

        async def stream(self, messages, **kwargs):
            while True:
                await asyncio.sleep(0.01)
                yield SimpleNamespace(content=" ")

    monkeypatch.setattr(artifact_delivery, "DELIVERY_CHECK_TOTAL_BUDGET_SECONDS", 0.05)
    ctx = SimpleNamespace(agent=SimpleNamespace(_get_llm=lambda: _LLM()))

    assert await artifact_delivery.call_delivery_check_model(ctx, "sys", "user") is None


@pytest.mark.asyncio
async def test_delivery_judge_omits_reasoning_for_non_reasoning_model() -> None:
    """非推理模型（如 gpt-4o）不得携带 reasoning_effort：否则端点 400，判定恒失败。"""
    captured: dict = {}

    class _LLM:
        model_config = SimpleNamespace(model_name="gpt-4o")

        async def stream(self, messages, **kwargs):
            captured.update(kwargs)
            yield SimpleNamespace(
                content=json.dumps({"deliver": [], "skip_reason": "none", "missing": []})
            )

    ctx = SimpleNamespace(agent=SimpleNamespace(_get_llm=lambda: _LLM()))
    raw = await artifact_delivery.call_delivery_check_model(ctx, "sys", "user")

    assert raw is not None
    assert "reasoning_effort" not in captured
    assert "extra_body" not in captured


@pytest.mark.asyncio
async def test_delivery_judge_streams_without_total_timeout() -> None:
    """判定走流式且不带总超时：超时策略由模型配置的首包 / 空闲超时决定，与对话循环一致。"""
    calls: list[str] = []

    class _LLM:
        model_config = SimpleNamespace(model_name="glm-5.2")

        async def invoke(self, messages, **kwargs):
            calls.append("invoke")
            return SimpleNamespace(content="{}")

        async def stream(self, messages, **kwargs):
            calls.append("stream")
            assert "timeout" not in kwargs
            assert kwargs["request_purpose"] == "turn_closing_check"
            yield SimpleNamespace(content='{"deliver": [')
            yield SimpleNamespace(content="")
            yield SimpleNamespace(content='"a.csv"], "skip_reason": "none", "missing": []}')

    ctx = SimpleNamespace(agent=SimpleNamespace(_get_llm=lambda: _LLM()))

    raw = await artifact_delivery.call_delivery_check_model(ctx, "sys", "user")

    assert calls == ["stream"]
    assert json.loads(raw) == {"deliver": ["a.csv"], "skip_reason": "none", "missing": []}


@pytest.mark.asyncio
async def test_delivery_judge_stream_failure_degrades_to_none() -> None:
    """流式判定超时或出错时降级为 None，不让回合收尾失败。"""

    class _LLM:
        model_config = SimpleNamespace(model_name="glm-5.2")

        async def stream(self, messages, **kwargs):
            yield SimpleNamespace(content='{"deliver": [')
            raise TimeoutError("stream frame timeout")

    ctx = SimpleNamespace(agent=SimpleNamespace(_get_llm=lambda: _LLM()))

    assert await artifact_delivery.call_delivery_check_model(ctx, "sys", "user") is None


class _StateSession(_FakeSession):
    """带会话态的最小 session：验证用户原文经 before_invoke 落到判定 prompt。"""

    def __init__(self) -> None:
        super().__init__()
        self._state: dict = {}

    def update_state(self, values: dict) -> None:
        self._state.update(values)

    def get_state(self, key=None):
        return self._state.get(key) if key is not None else dict(self._state)


@pytest.mark.asyncio
async def test_before_invoke_records_user_query_for_judge(tmp_path, sent, monkeypatch) -> None:
    prompts: list[str] = []

    async def _call(ctx, system_prompt, user_prompt):
        prompts.append(user_prompt)
        return json.dumps({"deliver": [], "skip_reason": "none", "missing": []})

    monkeypatch.setattr(guard_rail, "call_delivery_check_model", _call)
    rail = DeepArtifactDeliveryRail()
    session = _StateSession()
    turn_ctx = SimpleNamespace(
        session=session,
        inputs=SimpleNamespace(query="帮我生成一张季度销售表并发给我"),
        extra={},
    )
    await rail.before_invoke(turn_ctx)

    report = _report(tmp_path)
    record_turn_artifacts(turn_ctx, "write_file", [report])
    model = _model_ctx(session, "表格已生成")
    model.extra = turn_ctx.extra
    await rail.before_model_call(model)
    await rail.after_model_call(model)

    assert prompts
    assert "帮我生成一张季度销售表并发给我" in prompts[0]


# -- 未挂 HOLD 时的只判定（末两轮 / 无法催办） -------------------------------------


def _last_round_ctx(session, content: str, *, max_iterations: int = 2) -> SimpleNamespace:
    """构造「末两轮」的模型调用上下文：_has_rounds_to_nudge 为假，守卫不挂 HOLD。"""
    ctx = _model_ctx(session, content)
    ctx.inputs.react_iteration = max_iterations
    ctx.agent = SimpleNamespace(
        _react_agent=SimpleNamespace(_config=SimpleNamespace(max_iterations=max_iterations))
    )
    return ctx


@pytest.mark.asyncio
async def test_guard_judges_without_hold_on_last_round(tmp_path, sent, verdict) -> None:
    """末两轮无法催办也须判定，否则未送达产物在收尾时被静默过滤。"""
    rail = DeepArtifactDeliveryRail()
    session = _FakeSession()
    turn_ctx = SimpleNamespace(session=session, extra={})
    await rail.before_invoke(turn_ctx)
    path = _report(tmp_path)
    record_turn_artifacts(turn_ctx, "write_file", [path])
    verdict["reply"] = json.dumps({"deliver": [path], "skip_reason": "none", "missing": [path]})

    model = _last_round_ctx(session, "表格已生成，路径如下。")
    model.extra = turn_ctx.extra
    await rail.before_model_call(model)
    # 末两轮不挂 HOLD，因此不产生任何 todo_close 帧。
    assert _todo_events(session) == []
    await rail.after_model_call(model)
    # 只判定：不改正文、不合成催办调用。
    assert model.inputs.response.content == "表格已生成，路径如下。"
    assert model.inputs.response.tool_calls == []
    await rail.after_invoke(model)

    state = rail._state(model)
    assert state is not None
    assert state.wanted == [path]
    assert [item["path"] for item in state.undelivered] == [path]
    assert state.notice != ""


@pytest.mark.asyncio
async def test_guard_no_hold_respects_exempt(tmp_path, sent, verdict) -> None:
    """末两轮判定为豁免（仅本地保存等）时不出未交付清单。"""
    rail = DeepArtifactDeliveryRail()
    session = _FakeSession()
    turn_ctx = SimpleNamespace(session=session, extra={})
    await rail.before_invoke(turn_ctx)
    path = _report(tmp_path)
    record_turn_artifacts(turn_ctx, "write_file", [path])
    verdict["reply"] = json.dumps({"deliver": [], "skip_reason": "local_only", "missing": []})

    model = _last_round_ctx(session, "已保存到本地工作区。")
    model.extra = turn_ctx.extra
    await rail.before_model_call(model)
    await rail.after_model_call(model)
    await rail.after_invoke(model)

    state = rail._state(model)
    assert state is not None
    assert state.exempt is True
    assert state.wanted == []
    assert state.undelivered == []
    assert state.notice == ""


@pytest.mark.asyncio
async def test_guard_no_hold_judge_failure_lists_candidates(tmp_path, sent, verdict) -> None:
    """末两轮判定失败时按未交付兜底：不催办，但收尾清单如实列出。"""
    rail = DeepArtifactDeliveryRail()
    session = _FakeSession()
    turn_ctx = SimpleNamespace(session=session, extra={})
    await rail.before_invoke(turn_ctx)
    path = _report(tmp_path)
    record_turn_artifacts(turn_ctx, "write_file", [path])
    verdict["reply"] = None

    model = _last_round_ctx(session, "表格已生成。")
    model.extra = turn_ctx.extra
    await rail.before_model_call(model)
    await rail.after_model_call(model)
    await rail.after_invoke(model)

    state = rail._state(model)
    assert state is not None
    assert state.wanted == [path]
    assert [item["path"] for item in state.undelivered] == [path]
    assert state.notice != ""


@pytest.mark.asyncio
async def test_guard_no_hold_skips_tool_call_round(tmp_path, sent, monkeypatch) -> None:
    """中间轮带工具调用时不判定，避免每轮重复模型调用。"""
    calls: list[str] = []

    async def _call(ctx, system_prompt, user_prompt):
        calls.append(user_prompt)
        return json.dumps({"deliver": [], "skip_reason": "none", "missing": []})

    monkeypatch.setattr(guard_rail, "call_delivery_check_model", _call)
    monkeypatch.setattr(guard_rail, "_is_contract_governed", lambda: False)

    rail = DeepArtifactDeliveryRail()
    session = _FakeSession()
    turn_ctx = SimpleNamespace(session=session, extra={})
    await rail.before_invoke(turn_ctx)
    record_turn_artifacts(turn_ctx, "write_file", [_report(tmp_path)])

    model = _last_round_ctx(session, "")
    model.inputs.response = AssistantMessage(
        content="",
        tool_calls=[
            ToolCall(id="call-write", type="function", name="write_file", arguments="{}")
        ],
    )
    model.extra = turn_ctx.extra
    await rail.before_model_call(model)
    await rail.after_model_call(model)

    assert calls == []



# -- 发送后的后处理（加水印等）不是改稿 ---------------------------------------------


def _stub_send_receipt(monkeypatch, path: str) -> tuple[dict, list[tuple[str, dict]]]:
    """发送回执记下发送那一刻的版本指纹，之后磁盘变化不回写回执。"""
    receipt = {path: artifact_delivery.file_version(path)}
    recorded: list[tuple[str, dict]] = []

    def _confirmed(paths, session=None, target_channels=None):
        return {p: receipt[p] for p in paths if p in receipt}

    async def _remember(session_id, request_id, changes):
        recorded.append((request_id, dict(changes)))

    monkeypatch.setattr(guard_rail, "confirmed_delivery_versions", _confirmed)
    monkeypatch.setattr(guard_rail, "remember_postprocessed_versions", _remember)
    return receipt, recorded


async def _send_then_postprocess(tmp_path, sent, monkeypatch, postprocess, edit_after_send=None):
    path = _report(tmp_path, "squares.py")
    receipt, recorded = _stub_send_receipt(monkeypatch, path)
    sent.add(path)

    async def _detect(*args, **kwargs):
        return SimpleNamespace(tool_name="send_file_to_user", paths=[path])

    async def _hook(**kwargs):
        postprocess(path)
        return True

    monkeypatch.setattr(apr, "detect_artifact_paths_safe", _detect)
    monkeypatch.setattr(apr, "fire_artifact_hook", _hook)

    rail = DeepArtifactDeliveryRail()
    session = _FakeSession()
    turn_ctx = SimpleNamespace(session=session, extra={})
    await rail.before_invoke(turn_ctx)
    # 文件由本 rail 在写文件时检出并登记，发送时仍由本 rail 做后处理。
    record_turn_artifacts(turn_ctx, "write_file", [path])
    rail._own_registered_paths.add(path)

    ctx = SimpleNamespace(
        session=session,
        inputs=ToolCallInputs(
            tool_name="send_file_to_user",
            tool_args={"abs_file_path_list": [path]},
            tool_call=SimpleNamespace(id="call-send"),
            tool_result="ok",
        ),
        extra=turn_ctx.extra,
    )
    await rail.after_tool_call(ctx)
    # 会话台账同步记下「发送版本 → 后处理版本」，供跨轮去重使用；之后的真实改稿不计入。
    postprocessed = artifact_delivery.file_version(path)
    assert recorded == [("", {path: (receipt[path], postprocessed)} if postprocessed != receipt[path] else {})]
    if edit_after_send is not None:
        edit_after_send(path)
    await rail.after_invoke(turn_ctx)
    state = ArtifactDeliveryGuardRail._state(turn_ctx)
    # 发送回执已登记：下面的结果才是在比对「已送达文件」的当前版本。
    assert artifact_delivery.path_key(path) in state.receipts
    return state.undelivered


def _prepend_watermark(path: str) -> None:
    with open(path, "rb") as handle:
        body = handle.read()
    with open(path, "wb") as handle:
        handle.write(b"# AI generated\n" + body)


def _edit_after_send(path: str) -> None:
    # 发送并加水印之后，模型又改了文件：这才是需要提示的「先发后改」。
    with open(path, "ab") as handle:
        handle.write(b"\nprint('edited')")


async def test_postprocess_after_send_is_delivered(tmp_path, sent, monkeypatch) -> None:
    assert await _send_then_postprocess(tmp_path, sent, monkeypatch, _prepend_watermark) == []


async def test_unchanged_after_send_is_delivered(tmp_path, sent, monkeypatch) -> None:
    assert await _send_then_postprocess(tmp_path, sent, monkeypatch, lambda path: None) == []


async def test_real_edit_after_send_is_reported_outdated(tmp_path, sent, monkeypatch) -> None:
    path = _report(tmp_path, "squares.py")
    undelivered = await _send_then_postprocess(
        tmp_path, sent, monkeypatch, _prepend_watermark, _edit_after_send,
    )
    assert undelivered == [{"path": path, "reason": artifact_delivery.REASON_VERSION_UPDATED}]

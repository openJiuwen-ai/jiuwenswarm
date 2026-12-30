# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""SensitiveTextRecoveryRail 行为测试。

主模型请求因输入文本内容安全审核被拒时,rail 分两级恢复:先把超长的
assistant/tool 文本裁剪并重发一次;没有可裁剪消息或裁剪后仍被拒时,每次从
上下文尾部回退一个单元,注入说明消息后重新请求模型,由模型向用户说明情况并结束
本轮。再次被拒就再回退一个单元,回退次数用尽后以固定提示结束本轮。
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any

import pytest
from openjiuwen.core.foundation.llm import (
    OPENJIUWEN_MESSAGE_ORIGIN_EXTERNAL_USER,
    OPENJIUWEN_MESSAGE_ORIGIN_HARNESS_INTERNAL,
    OPENJIUWEN_MESSAGE_ORIGIN_METADATA,
    OPENJIUWEN_MESSAGE_SOURCE_KIND_METADATA,
    AssistantMessage,
    ToolCall,
    ToolMessage,
    UserMessage,
)
from openjiuwen.core.single_agent.rail.base import (
    AgentCallbackContext,
    AgentCallbackEvent,
    ModelCallInputs,
    rail,
)

from jiuwenswarm.agents.harness.common.rails import (
    sensitive_text_recovery_rail as rail_module,
)
from jiuwenswarm.agents.harness.common.rails.sensitive_text_recovery_rail import (
    SensitiveTextRecoveryRail,
)
from jiuwenswarm.server.runtime.agent_adapter.deep import rail_factory
from jiuwenswarm.server.runtime.agent_adapter.deep.rail_factory import (
    _build_sensitive_text_recovery_rail,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

_TEXT_403 = (
    "PermissionDeniedError: Error code: 403 - Input text may contain sensitive "
    "information. Modify the request and try again."
)
_IMAGE_403 = (
    "PermissionDeniedError: Error code: 403 - Input image may contain sensitive "
    "information."
)
_COUNT_KEY = rail_module.ROLLBACK_COUNT_EXTRA_KEY
_HINT = rail_module._ROLLBACK_HINT
_NOTICE = rail_module._ROLLBACK_NOTICE
_NOTICE_RESULT = {"output": _NOTICE, "result_type": "answer"}
_NOTICE_CHUNK = ("content_chunk", {"content": _NOTICE})


class _FakeContext:
    """上下文替身。``pop_messages`` 不返回值,与仓内其它调用点的用法一致。"""

    def __init__(self, messages: list[Any]) -> None:
        self.messages = messages
        self.pop_calls: list[tuple[int, bool]] = []

    def get_messages(self) -> list[Any]:
        return list(self.messages)

    def pop_messages(self, size: int = 1, with_history: bool = True) -> None:
        self.pop_calls.append((size, with_history))
        del self.messages[-size:]

    async def add_messages(self, message: Any) -> None:
        self.messages.append(message)


class _FakeSession:
    def __init__(self) -> None:
        self.streamed: list[tuple[str, Any]] = []

    async def write_stream(self, chunk: Any) -> None:
        self.streamed.append((chunk.type, chunk.payload))

    async def commit(self) -> None:
        pass


class _FakeTaskExecutionRail:
    """任务执行 rail 的替身,只记录关闭任务段被调用的次数。"""

    def __init__(self) -> None:
        self.close_calls = 0

    async def close_started_tasks_as_skipped(self, session: Any) -> None:
        self.close_calls += 1


class _FakeCtx:
    def __init__(self, exception: Any, messages: list[Any], extra: dict[str, Any] | None = None) -> None:
        self.exception = exception
        self.extra: dict[str, Any] = extra if extra is not None else {}
        self.context = _FakeContext(messages)
        self.session = _FakeSession()
        # 模型调用事件期间,框架把本次模型回复放在 ModelCallInputs.response 里。
        self.inputs = ModelCallInputs(response=None)
        self.retry_calls: list[int] = []
        self.finish_results: list[dict[str, Any]] = []

    def request_retry(self, delay_seconds: int = 0) -> None:
        self.retry_calls.append(delay_seconds)

    def request_force_finish(self, result: dict[str, Any]) -> None:
        self.finish_results.append(result)


def _user_message(content: str) -> UserMessage:
    """真实用户输入:带外部用户来源标记。"""
    return UserMessage(
        content=content,
        metadata={OPENJIUWEN_MESSAGE_ORIGIN_METADATA: OPENJIUWEN_MESSAGE_ORIGIN_EXTERNAL_USER},
    )


def _turn(index: str) -> list[Any]:
    """一个完整的用户轮:user → assistant → tool。"""
    return [
        _user_message(f"request-{index}"),
        AssistantMessage(content=f"reply-{index}"),
        ToolMessage(content=f"result-{index}", tool_call_id=f"call-{index}"),
    ]


def _contents(messages: list[Any]) -> list[str]:
    return [message.content for message in messages]


async def _run(messages: list[Any], exception: Any = _TEXT_403, **kwargs: Any) -> _FakeCtx:
    ctx = _FakeCtx(exception, messages)
    await SensitiveTextRecoveryRail(**kwargs).on_model_exception(ctx)
    return ctx


# ── 第一级:裁剪超长消息并重试一次 ──


@pytest.mark.asyncio
async def test_text_403_trims_oversize_history_and_retries_once() -> None:
    messages: list[Any] = [
        AssistantMessage(content="A" * 8000),
        ToolMessage(content="short tool result", tool_call_id="call-1"),
    ]

    ctx = await _run(messages)

    assert ctx.retry_calls == [0]
    assert ctx.context.pop_calls == []
    trimmed = messages[0].content
    assert trimmed.startswith("A" * 800) and trimmed.endswith("A" * 200)
    assert "已按内容安全要求裁剪" in trimmed
    assert messages[1].content == "short tool result"
    assert ctx.extra[rail_module._GUARD_EXTRA_KEY] is True


@pytest.mark.asyncio
async def test_trim_respects_configured_window(monkeypatch: pytest.MonkeyPatch) -> None:
    old, recent = AssistantMessage(content="F" * 8000), AssistantMessage(content="G" * 8000)
    monkeypatch.setattr(rail_module, "_TRIM_SCAN_MESSAGES", 1)

    ctx = await _run([old, recent])

    assert ctx.retry_calls == [0]
    assert old.content == "F" * 8000 and recent.content != "G" * 8000


@pytest.mark.asyncio
async def test_user_messages_are_not_trimmed() -> None:
    """只裁 assistant/tool 载体;user 消息(用户原话)不裁剪。"""
    message = SimpleNamespace(role="user", content="U" * 8000)

    ctx = await _run([message])

    assert message.content == "U" * 8000
    assert rail_module._GUARD_EXTRA_KEY not in ctx.extra


@pytest.mark.asyncio
async def test_kill_switch_disables_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPRESEARCH_SENSITIVE_TEXT_RECOVERY", "0")

    ctx = await _run([_user_message("hi")])

    assert ctx.retry_calls == [] and ctx.context.pop_calls == [] and ctx.finish_results == []


# ── 第二级:逐个单元回退,注入说明后重新请求模型 ──


@pytest.mark.parametrize(
    ("tail", "popped"),
    [
        pytest.param(
            [
                _user_message("rejected request"),
                AssistantMessage(content="short reply"),
                ToolMessage(content="tool result", tool_call_id="call-x"),
            ],
            2,
            id="tool-result-with-its-assistant-message",
        ),
        pytest.param([_user_message("rejected request")], 1, id="user-message-only"),
        pytest.param(
            [UserMessage(content=[{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}])],
            1,
            id="harness-written-user-message",
        ),
    ],
)
@pytest.mark.asyncio
async def test_rollback_pops_tail_unit_and_requests_model_with_hint(
    tail: list[Any], popped: int
) -> None:
    """每次回退弹出尾部一个完整单元,回退点之前的内容不动;然后注入说明消息并重新请求模型。"""
    messages = _turn("0") + tail

    ctx = await _run(messages)

    assert ctx.context.pop_calls == [(popped, True)]
    assert ctx.retry_calls == [0]
    assert ctx.finish_results == []
    assert _contents(messages)[:3] == ["request-0", "reply-0", "result-0"]
    assert ctx.extra[_COUNT_KEY] == 1
    # 说明消息由框架写入,带框架内部来源标记,不作为一条新的用户输入对待。
    assert messages[-1].content == _HINT
    assert messages[-1].metadata[OPENJIUWEN_MESSAGE_ORIGIN_METADATA] == (
        OPENJIUWEN_MESSAGE_ORIGIN_HARNESS_INTERNAL
    )


@pytest.mark.asyncio
async def test_repeated_rejection_rolls_back_one_more_unit() -> None:
    """再次被拒时再回退一个单元。上一次注入的说明消息连同它前面的单元一起弹出,
    不占用回退次数,回退深度才会继续向更早的内容推进。

    进行中的任务段只在第一次回退时关闭:其后发出的说明正文不被归入任务卡。"""
    messages = _turn("0") + _turn("1")
    task_rail = _FakeTaskExecutionRail()
    rail = SensitiveTextRecoveryRail(rollback_rounds=2, task_execution_rail=lambda: task_rail)
    ctx = _FakeCtx(_TEXT_403, messages)

    await rail.on_model_exception(ctx)
    await rail.on_model_exception(ctx)

    assert task_rail.close_calls == 1
    assert ctx.context.pop_calls == [(2, True), (2, True)]
    assert _contents(messages) == ["request-0", "reply-0", "result-0", _HINT]
    assert ctx.retry_calls == [0, 0]
    assert ctx.finish_results == []
    assert ctx.extra[_COUNT_KEY] == 2


@pytest.mark.asyncio
async def test_tool_media_bridge_and_steering_do_not_consume_rollback_budget() -> None:
    """多模态工具结果 + 执行中追加指令 + 下一条正常请求的连续会话:
    追加指令是一个单元;工具图片桥接消息随所属工具结果一起弹出;上一次的说明消息
    不占回退次数。两次回退后触发拒绝的工具结果被移除,下一条正常请求不再被它拒绝。"""
    messages = _turn("0") + [
        _user_message("rejected request"),
        AssistantMessage(content="reply with tool"),
        ToolMessage(content="result with sensitive text", tool_call_id="call-1"),
        UserMessage(
            content=[{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}],
            metadata={OPENJIUWEN_MESSAGE_SOURCE_KIND_METADATA: "tool_media"},
        ),
        UserMessage(content="[STEERING] extra instruction"),
    ]
    rail = SensitiveTextRecoveryRail(rollback_rounds=2)
    ctx = _FakeCtx(_TEXT_403, messages)

    await rail.on_model_exception(ctx)
    await rail.on_model_exception(ctx)

    # 第一次回退只弹出追加指令;第二次回退弹出模型回复 + 工具结果 + 图片桥接 + 说明消息。
    assert ctx.context.pop_calls == [(1, True), (4, True)]
    assert _contents(messages) == ["request-0", "reply-0", "result-0", "rejected request", _HINT]

    # 回退后的模型说明结束本轮;下一条正常请求进来时触发内容已不在上下文中。
    ctx.inputs.response = AssistantMessage(content="刚才的请求被安全审核拦截。")
    await rail.after_model_call(ctx)
    messages.append(_user_message("next request"))
    assert "result with sensitive text" not in _contents(messages)


@pytest.mark.parametrize(
    ("rollback_rounds", "messages"),
    [
        pytest.param(
            1,
            _turn("0") + [_user_message("rejected request"), AssistantMessage(content="reply")],
            id="budget-exhausted",
        ),
        pytest.param(2, [_user_message("rejected request")], id="no-earlier-unit"),
    ],
)
@pytest.mark.asyncio
async def test_rollback_ends_with_notice_when_model_cannot_be_requested_again(
    rollback_rounds: int, messages: list[Any]
) -> None:
    """回退次数用尽,或已回退过但没有更早的单元可退:不再请求模型,留下固定提示并结束本轮。"""
    rail = SensitiveTextRecoveryRail(rollback_rounds)
    ctx = _FakeCtx(_TEXT_403, messages)

    await rail.on_model_exception(ctx)
    assert _contents(messages)[-1] == _HINT and ctx.finish_results == []

    await rail.on_model_exception(ctx)

    assert _contents(messages)[-2:] == [_HINT, _NOTICE]
    assert ctx.retry_calls == [0, 0]
    assert ctx.finish_results == [_NOTICE_RESULT]
    # 固定提示不是模型生成的,作为一段正文直接下发。
    assert ctx.session.streamed == [_NOTICE_CHUNK]


@pytest.mark.asyncio
async def test_second_text_403_after_trim_rolls_back() -> None:
    """裁剪重试后再次被拒:不再裁剪,执行回退。"""
    messages = _turn("0") + [_user_message("rejected request"), AssistantMessage(content="B" * 8000)]
    rail = SensitiveTextRecoveryRail(rollback_rounds=1)

    first = _FakeCtx(_TEXT_403, messages)
    await rail.on_model_exception(first)
    assert first.retry_calls == [0] and first.context.pop_calls == []

    second = _FakeCtx(_TEXT_403, messages, extra={rail_module._GUARD_EXTRA_KEY: True})
    await rail.on_model_exception(second)
    assert second.context.pop_calls == [(1, True)]
    assert _contents(messages)[-2:] == ["rejected request", _HINT]


@pytest.mark.asyncio
async def test_rollback_removes_truncated_reply_with_continuation_notice() -> None:
    messages = [
        _user_message("rejected request"),
        AssistantMessage(content="partial", finish_reason="length"),
        UserMessage(content="[TRUNCATION_NOTICE] continue the previous response"),
    ]
    ctx = _FakeCtx(_TEXT_403, messages, extra={rail_module._GUARD_EXTRA_KEY: True})

    await SensitiveTextRecoveryRail(rollback_rounds=1).on_model_exception(ctx)

    assert ctx.context.pop_calls == [(2, True)]
    assert _contents(messages) == ["rejected request", _HINT]


@pytest.mark.asyncio
async def test_first_turn_rejection_is_not_reloaded_by_next_request() -> None:
    """新会话首条输入即被拒:回退后的上下文(只含说明消息)必须写回检查点,
    被拒的输入不会被下一条请求重新加载。"""
    ctx = _FakeCtx(_TEXT_403, [_user_message("rejected request")])
    saved: list[list[str]] = []

    class _Engine:
        def get_context(self, session_id: str | None = None) -> Any:
            return ctx.context

        async def save_contexts(self, session: Any) -> None:
            saved.append(_contents(ctx.context.messages))

    adapter = JiuWenSwarmDeepAdapter(workspace_dir=os.getcwd())
    adapter._instance = SimpleNamespace(
        react_agent=SimpleNamespace(context_engine=_Engine()),
        _interaction_session=ctx.session,
    )
    await SensitiveTextRecoveryRail().on_model_exception(ctx)
    await adapter._persist_session_checkpoint("sid", "rid")

    assert saved == [[_HINT]]


@pytest.mark.asyncio
async def test_rollback_marker_is_written_to_outer_turn_extra() -> None:
    from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import (
        _begin_turn,
        _end_turn,
    )

    ctx = _FakeCtx(_TEXT_403, [_user_message("rejected request")])
    ctx.session.get_session_id = lambda: "rollback-shared"
    outer = SimpleNamespace(session=ctx.session, extra={})
    _begin_turn(outer)
    try:
        await SensitiveTextRecoveryRail().on_model_exception(ctx)
        assert outer.extra[_COUNT_KEY] == 1
    finally:
        _end_turn(outer)


# ── 回退后的模型回复直接结束本轮 ──


@pytest.mark.parametrize(
    ("extra", "response", "expected"),
    [
        pytest.param({_COUNT_KEY: 1}, AssistantMessage(content="  刚才的请求被拦截。  "), "刚才的请求被拦截。", id="reply"),
        pytest.param({_COUNT_KEY: 1}, AssistantMessage(content="   "), _NOTICE, id="empty-reply"),
        pytest.param({_COUNT_KEY: 1}, None, None, id="attempt-without-model-call"),
        pytest.param({}, AssistantMessage(content="normal reply"), None, id="not-in-rollback"),
    ],
)
@pytest.mark.asyncio
async def test_after_model_call_finishes_turn_only_for_rollback_reply(
    extra: dict[str, Any], response: Any, expected: str | None
) -> None:
    """回退后的模型回复作为本轮结果返回;工具调用不执行,回复正文留在上下文里。
    回复为空时回落到固定提示;未处于回退收尾状态、或本次尝试没有调用模型时不处理。"""
    messages = _turn("0")
    ctx = _FakeCtx(None, messages, extra=extra)
    ctx.inputs.response = response
    if isinstance(response, AssistantMessage):
        response.tool_calls = [ToolCall(id="call-1", type="function", name="read_file", arguments="{}")]

    await SensitiveTextRecoveryRail().after_model_call(ctx)

    if expected is None:
        assert ctx.finish_results == [] and len(messages) == 3
        return
    assert ctx.finish_results == [{"output": expected, "result_type": "answer"}]
    assert isinstance(messages[-1], AssistantMessage)
    assert messages[-1].content == expected and not messages[-1].tool_calls
    assert ctx.session.streamed == ([_NOTICE_CHUNK] if expected == _NOTICE else [])


# ── 不处理的情况:既不重试也不回退 ──


_REJECTED_TURN = _turn("0") + [_user_message("rejected request"), AssistantMessage(content="short reply")]


@pytest.mark.parametrize(
    ("exception", "kwargs", "messages"),
    [
        pytest.param(_IMAGE_403, {}, [_user_message("hi")], id="image-403"),
        pytest.param(RuntimeError("connection reset"), {}, [_user_message("hi")], id="unrelated"),
        pytest.param(_TEXT_403, {"rollback_rounds": 0}, _REJECTED_TURN, id="rollback-disabled"),
        pytest.param(_TEXT_403, {}, [], id="empty-context"),
    ],
)
@pytest.mark.asyncio
async def test_rail_takes_no_action_when_it_cannot_recover(
    exception: Any, kwargs: dict[str, Any], messages: list[Any]
) -> None:
    before = _contents(messages)

    ctx = await _run(messages, exception, **kwargs)

    assert ctx.retry_calls == [] and ctx.context.pop_calls == [] and ctx.finish_results == []
    assert ctx.session.streamed == []
    assert _contents(messages) == before


# ── 配置与装配 ──


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, 2), ("abc", 2), (3, 3), (-1, 0)],
)
def test_builder_resolves_rollback_rounds_from_config(
    monkeypatch: pytest.MonkeyPatch, value: Any, expected: int
) -> None:
    # 全局配置置空,缺键时的取值只能来自代码缺省,不会被配置文件里的同值掩盖。
    monkeypatch.setattr(rail_factory, "get_config", lambda: {})
    config = {"execution_guard": {"sensitive_text_rollback_rounds": value}}
    assert _build_sensitive_text_recovery_rail(config).rollback_rounds == expected


def test_deep_adapter_applies_instance_rollback_rounds_on_build_and_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """生产装配与热更新都按实例级配置决定 rail 的回退次数,而不是回落到全局配置。"""
    adapter = JiuWenSwarmDeepAdapter(workspace_dir=os.getcwd())
    instantiate = adapter._instantiate_rails
    monkeypatch.setattr(
        adapter,
        "_instantiate_rails",
        lambda rail_infos, config_base: instantiate(
            [info for info in rail_infos if info.attr_name == "_sensitive_text_recovery_rail"],
            config_base,
        ),
    )

    rails = adapter._build_agent_rails({}, {"execution_guard": {"sensitive_text_rollback_rounds": 3}})

    assert [r.rollback_rounds for r in rails if isinstance(r, SensitiveTextRecoveryRail)] == [3]

    for name in (
        "_skill_evolution_rail", "_ttse_rail",
        "_filesystem_rail", "_skill_credential_injection_rail", "_skill_active_state_rail",
    ):
        setattr(adapter, name, None)
    monkeypatch.setattr(
        adapter, "_skill_rail", SimpleNamespace(skill_mode=None, disabled_skills=set())
    )
    adapter._skill_manager = SimpleNamespace(list_execution_disabled_skills=lambda: [])
    monkeypatch.setattr(adapter, "_update_permission_rail", lambda config_base: None)

    for value in (0, 2):
        adapter._get_current_agent_rails(
            {}, {"execution_guard": {"sensitive_text_rollback_rounds": value}}
        )
        assert adapter._sensitive_text_recovery_rail.rollback_rounds == value


# ── 框架行为 ──


@pytest.mark.parametrize(
    ("rollback_rounds", "second_reply", "expected_text"),
    [
        pytest.param(2, AssistantMessage(content="刚才的请求被拦截。"), "刚才的请求被拦截。", id="model-reply"),
        pytest.param(1, RuntimeError(_TEXT_403), _NOTICE, id="notice"),
    ],
)
@pytest.mark.asyncio
async def test_railed_model_call_ends_turn_after_rollback(
    rollback_rounds: int, second_reply: Any, expected_text: str
) -> None:
    """用真实的 @rail 包装验证:回退后的模型回复触发强制结束请求;持续被拒时固定提示
    作为本轮结果返回,且跳过模型调用的尝试不重复追加固定提示。"""
    recovery = SensitiveTextRecoveryRail(rollback_rounds)
    finish_requests: list[dict[str, Any]] = []

    class _Agent:
        class agent_callback_manager:
            @staticmethod
            async def execute(event: AgentCallbackEvent, ctx: AgentCallbackContext) -> None:
                if event is AgentCallbackEvent.BEFORE_MODEL_CALL:
                    # 与框架一致:每次模型调用前新建输入对象,回复在调用成功后才写入。
                    ctx.inputs = ModelCallInputs(response=None)
                elif event is AgentCallbackEvent.ON_MODEL_EXCEPTION:
                    await recovery.on_model_exception(ctx)
                elif event is AgentCallbackEvent.AFTER_MODEL_CALL:
                    await recovery.after_model_call(ctx)

    class _Caller:
        def __init__(self) -> None:
            self.body_calls = 0

        @rail(
            before=AgentCallbackEvent.BEFORE_MODEL_CALL,
            after=AgentCallbackEvent.AFTER_MODEL_CALL,
            on_exception=AgentCallbackEvent.ON_MODEL_EXCEPTION,
        )
        async def model_call(self, ctx: AgentCallbackContext) -> Any:
            self.body_calls += 1
            if self.body_calls == 1:
                raise RuntimeError(_TEXT_403)
            if isinstance(second_reply, Exception):
                raise second_reply
            ctx.inputs.response = second_reply
            return second_reply

    messages = _turn("0") + [_user_message("rejected request")]
    ctx = AgentCallbackContext(agent=_Agent(), context=_FakeContext(messages), extra={})
    ctx.session = _FakeSession()
    request_force_finish = ctx.request_force_finish
    ctx.request_force_finish = lambda result: (finish_requests.append(result), request_force_finish(result))
    caller = _Caller()

    result = await caller.model_call(ctx)

    assert caller.body_calls == 2
    assert ctx.context.pop_calls == [(1, True)]
    assert _contents(messages)[-2:] == [_HINT, expected_text]
    if isinstance(second_reply, Exception):
        assert result == _NOTICE_RESULT
        assert ctx.session.streamed == [_NOTICE_CHUNK]
    else:
        assert result is second_reply
    assert finish_requests == [{"output": expected_text, "result_type": "answer"}]

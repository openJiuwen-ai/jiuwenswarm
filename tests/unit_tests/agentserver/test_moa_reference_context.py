# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Frozen reference views preserve evidence within each model's own budget."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from openjiuwen.core.context_engine.token.base import TokenMeasurement
from openjiuwen.core.foundation.llm import AssistantMessage, SystemMessage, ToolMessage, UserMessage
from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.harness.moa import MoAConfig, ReferenceContextError, ReferenceContextSnapshot

from jiuwenswarm.server.runtime import reference_context as context


def _snapshot(messages=(), *, user_input="Original task", question=None, input_message_id=None):
    return ReferenceContextSnapshot(
        snapshot_id="frozen-snapshot", messages=tuple(messages), user_input=user_input,
        question=question, epoch=2, origin=("run", 3), target=("run", 4),
        invoke_id="invoke", input_message_id=input_message_id,
    )


def _model(window=None, name="reference-only"):
    return SimpleNamespace(
        model_config=SimpleNamespace(context_window=window, model_name=name),
        model_client_config=SimpleNamespace(client_provider="test"),
    )


@pytest.fixture(autouse=True)
def _local_estimate(monkeypatch):
    monkeypatch.setattr(context.ConversationReferenceContextBuilder, "_counter_for", lambda *_: None)


@pytest.mark.asyncio
async def test_each_reference_uses_own_window_and_shared_output_reserve():
    builder = context.ConversationReferenceContextBuilder()
    small = await builder.build(_snapshot(), _model(128_000))
    large = await builder.build(_snapshot(), _model(256_000))
    assert small.metadata["input_budget"] == 51_200
    assert large.metadata["input_budget"] == 166_400
    assert small.metadata["output_reserve"] == large.metadata["output_reserve"] == 64_000
    assert small.metadata["window_source"] == "reference_model_config"
    assert small.messages[0] is not large.messages[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("window", [None])
async def test_unknown_reference_window_uses_explicit_256000_fallback(window):
    result = await context.ConversationReferenceContextBuilder().build(_snapshot(), _model(window))
    assert result.metadata["context_window"] == 256_000
    assert result.metadata["window_source"] == "configured_fallback"
    assert result.metadata["input_budget"] == 166_400


@pytest.mark.asyncio
async def test_original_question_and_long_prose_arguments_are_not_clipped():
    task = "原始任务" * 1600
    answer = "```python\nprint('code')\n```" * 300
    arguments = '{"source": "' + "a" * 1400 + '"}'
    snapshot = _snapshot([
        UserMessage(content=task, metadata={"context_message_id": "original"}), AssistantMessage(content=answer, tool_calls=[
            ToolCall(type="function", id="call", name="run", arguments=arguments),
        ]), ToolMessage(content="OK", tool_call_id="call"),
    ], user_input=task, question="检查这个明确问题", input_message_id="original")
    original = deepcopy(snapshot)
    result = await context.ConversationReferenceContextBuilder().build(snapshot, _model())
    text = result.messages[1].content
    assert text.count(task) == 1
    assert "检查这个明确问题" in text
    assert answer in text and arguments in text
    assert snapshot == original
    assert result.metadata["pinned_retained"] is True
    assert result.metadata["count_estimated"] is True


@pytest.mark.asyncio
async def test_authoritative_input_id_preserves_earlier_equal_text():
    snapshot = _snapshot([
        UserMessage(content="same task", metadata={"context_message_id": "earlier"}),
        UserMessage(content="same task", metadata={"context_message_id": "current"}),
    ], user_input="same task", input_message_id="current")
    result = await context.ConversationReferenceContextBuilder().build(snapshot, _model())
    assert result.messages[1].content.count("same task") == 2


@pytest.mark.asyncio
async def test_matching_input_id_with_identical_plain_text_deduplicates():
    snapshot = _snapshot([
        UserMessage(content="inspect screenshot", metadata={"context_message_id": "current"}),
    ], user_input="inspect screenshot", input_message_id="current")
    result = await context.ConversationReferenceContextBuilder().build(snapshot, _model())
    assert result.messages[1].content.count("inspect screenshot") == 1
    assert "[user]" not in result.messages[1].content


@pytest.mark.asyncio
async def test_matching_input_id_with_image_preserves_placeholder_without_media_data():
    snapshot = _snapshot([
        UserMessage(content=[{"type": "text", "text": "inspect screenshot"},
                             {"type": "image_url", "image_url": {"url": "private-image-data"}}],
                    metadata={"context_message_id": "current"}),
    ], user_input="inspect screenshot", input_message_id="current")
    result = await context.ConversationReferenceContextBuilder().build(snapshot, _model())
    text = result.messages[1].content
    assert text.count("inspect screenshot") == 2
    assert "[user]" in text and "[Non-text content omitted]" in text
    assert "private-image-data" not in text
    assert result.metadata["non_text_parts"] == 1


@pytest.mark.asyncio
async def test_matching_input_id_with_additional_text_preserves_evidence():
    snapshot = _snapshot([
        UserMessage(content="inspect screenshot\nAdditional attachment description",
                    metadata={"context_message_id": "current"}),
    ], user_input="inspect screenshot", input_message_id="current")
    result = await context.ConversationReferenceContextBuilder().build(snapshot, _model())
    text = result.messages[1].content
    assert text.count("inspect screenshot") == 2
    assert "[user]\ninspect screenshot\nAdditional attachment description" in text


@pytest.mark.asyncio
async def test_absent_input_id_keeps_repeated_user_text_in_order():
    snapshot = _snapshot([UserMessage(content="same"), AssistantMessage(content="between"),
                          UserMessage(content="same")], user_input="same")
    result = await context.ConversationReferenceContextBuilder().build(snapshot, _model())
    assert result.messages[1].content.count("same") == 3
    assert "[user]\nsame\n\n[assistant]\nbetween\n\n[user]\nsame" in result.messages[1].content


@pytest.mark.asyncio
@pytest.mark.parametrize("window", [0, -1, True, "128000", 128000.0])
async def test_explicit_invalid_window_never_silently_uses_fallback(window):
    with pytest.raises(ReferenceContextError, match="invalid_reference_context_window"):
        await context.ConversationReferenceContextBuilder().build(_snapshot(), _model(window))


@pytest.mark.asyncio
async def test_tool_preview_keeps_both_edges_and_media_becomes_placeholder():
    result_text = "BEGIN" + "a" * 5000 + "END"
    snapshot = _snapshot([
        ToolMessage(content=result_text, tool_call_id="missing"),
        UserMessage(content=[{"type": "text", "text": "visible"},
                             {"type": "image_url", "image_url": {"url": "secret-media"}}]),
    ])
    result = await context.ConversationReferenceContextBuilder().build(snapshot, _model())
    text = result.messages[1].content
    assert result_text[:2000] in text and result_text[-2000:] in text
    assert "1008 characters omitted" in text
    assert "secret-media" not in text and "[Non-text content omitted]" in text
    assert result.metadata["omitted_tool_chars"] == 1008
    assert result.metadata["previewed_tool_results"] == result.metadata["non_text_parts"] == 1


@pytest.mark.asyncio
async def test_orphan_failed_result_and_unfinished_call_remain_evidence():
    snapshot = _snapshot([
        ToolMessage(content="FAILED: assertion x == y", tool_call_id="lost"),
        AssistantMessage(content="pending", tool_calls=[ToolCall(type="function", id="pending", name="test", arguments="{}")]),
    ])
    result = await context.ConversationReferenceContextBuilder().build(snapshot, _model())
    text = result.messages[1].content
    assert "FAILED: assertion x == y" in text
    assert "Original tool call is not present in this snapshot" in text
    assert "Tool result is not present in this snapshot" in text
    assert result.metadata["orphan_calls"] == result.metadata["orphan_results"] == 1


def test_overlapping_tool_intervals_remain_one_ordered_atomic_group():
    snapshot = _snapshot([
        AssistantMessage(content="call-a", tool_calls=[ToolCall(type="function", id="a", name="a", arguments="{}")]),
        AssistantMessage(content="call-b", tool_calls=[ToolCall(type="function", id="b", name="b", arguments="{}")]),
        ToolMessage(content="result-a", tool_call_id="a"),
        UserMessage(content="interleaved evidence"),
        ToolMessage(content="result-b", tool_call_id="b"),
        AssistantMessage(content="latest"),
    ])
    groups, calls, results = context._groups(context._evidence(snapshot))
    assert [group[1] for group in groups] == [5, 1]
    assert calls == results == 0
    text = groups[0][0]
    assert text.index("call-a") < text.index("call-b") < text.index("result-a")
    assert text.index("result-a") < text.index("interleaved evidence") < text.index("result-b")


@pytest.mark.asyncio
async def test_budget_drops_old_whole_group_and_keeps_newest_evidence():
    snapshot = _snapshot([
        AssistantMessage(content="OLD" + "x" * 3000, tool_calls=[ToolCall(type="function", id="a", name="run", arguments="{}")]),
        ToolMessage(content="old-result", tool_call_id="a"),
        AssistantMessage(content="LATEST"),
    ])
    result = await context.ConversationReferenceContextBuilder(max_output_tokens=10).build(snapshot, _model(1100))
    text = result.messages[1].content
    assert "OLD" not in text and "old-result" not in text
    assert "LATEST" in text and "Original task" in text
    assert "Earlier conversation omitted: 1 evidence groups, 2 messages" in text
    assert result.metadata["dropped_groups"] == 1
    assert result.metadata["dropped_messages"] == 2
    assert result.metadata["input_count_after"] <= result.metadata["input_budget"]


@pytest.mark.asyncio
@pytest.mark.parametrize("window,task,reason", [
    (60_000, "task", "nonpositive_input_budget"),
    (72_000, "固定" * 2000, "pinned_exceeds_input_budget"),
])
async def test_fixed_information_cannot_fit_fails_explicitly(window, task, reason):
    with pytest.raises(ReferenceContextError) as caught:
        await context.ConversationReferenceContextBuilder().build(_snapshot(user_input=task), _model(window))
    assert caught.value.reason == reason
    assert caught.value.metadata["pinned_retained"] is False


@pytest.mark.asyncio
async def test_system_advice_and_consultation_receipts_are_excluded():
    snapshot = _snapshot([
        SystemMessage(content="acting system secret"),
        AssistantMessage(content="old advice", metadata={"_moa_reference_proposals": True}),
        AssistantMessage(content="", tool_calls=[ToolCall(type="function", id="consult", name="consult_reference_models", arguments="{}")]),
        ToolMessage(content="old receipt", tool_call_id="consult"),
        AssistantMessage(content="real evidence"),
    ])
    result = await context.ConversationReferenceContextBuilder().build(snapshot, _model())
    text = str(result.messages)
    assert "acting system secret" not in text and "old advice" not in text
    assert "old receipt" not in text and "consult_reference_models" not in result.messages[1].content
    assert "real evidence" in text


@pytest.mark.asyncio
async def test_counter_failure_restarts_entire_fit_with_consistent_estimate(monkeypatch):
    calls = []
    def measure(messages, *, model):
        calls.append(model)
        if len(calls) > 1:
            raise RuntimeError("local artifact unavailable")
        return TokenMeasurement(tokens=1, source="native_tokenizer", estimated=False)
    builder = context.ConversationReferenceContextBuilder()
    monkeypatch.setattr(builder, "_counter_for", lambda _: SimpleNamespace(measure_messages=measure))
    result = await builder.build(_snapshot([AssistantMessage(content="code" * 100)]), _model())
    estimate = await context.ConversationReferenceContextBuilder().build(
        _snapshot([AssistantMessage(content="code" * 100)]), _model(),
    )
    assert result.metadata == estimate.metadata
    assert calls == ["reference-only", "reference-only"]


@pytest.mark.asyncio
async def test_configured_counter_records_source_and_counts_system_and_markers(monkeypatch):
    seen = []
    def measure(messages, *, model):
        seen.append(deepcopy(messages))
        return TokenMeasurement(tokens=sum(len(item.content) for item in messages),
                                source="native_tokenizer", estimated=True)
    builder = context.ConversationReferenceContextBuilder()
    monkeypatch.setattr(builder, "_counter_for", lambda _: SimpleNamespace(measure_messages=measure))
    result = await builder.build(_snapshot(question="question"), _model())
    assert result.metadata["count_source"] == "native_tokenizer"
    assert result.metadata["pinned_count"] > len("Original taskquestion")
    assert all(messages[0].role == "system" for messages in seen)
    assert "<consultation_question>" in seen[0][1].content


def test_estimator_reports_defined_ascii_cjk_utf8_formula():
    assert context._estimated_text_count("abcd") == 1
    assert context._estimated_text_count("中文") == 3
    assert context._estimated_text_count("😀") == 2


@pytest.mark.asyncio
async def test_large_history_uses_bounded_counts_and_keeps_ordered_suffix(monkeypatch):
    counted = []
    def measure(messages, *, model):
        counted.append(len(messages[1].content))
        return TokenMeasurement(tokens=sum(len(item.content) for item in messages), source="test_counter")
    builder = context.ConversationReferenceContextBuilder(max_output_tokens=10)
    monkeypatch.setattr(builder, "_counter_for", lambda _: SimpleNamespace(measure_messages=measure))
    history = [AssistantMessage(content=f"evidence-{index:04d}:" + "x" * 100) for index in range(2048)]
    result = await builder.build(_snapshot(history), _model(10_000))
    assert len(counted) <= 16
    assert result.metadata["dropped_groups"] > 0
    kept = 2048 - result.metadata["dropped_groups"]
    text = result.messages[1].content
    assert text.count("[assistant]") == kept
    assert "evidence-2047:" + "x" * 100 in text
    assert result.metadata["input_count_after"] <= result.metadata["input_budget"]


def test_cache_key_is_stable_and_tracks_budget_policy_inputs():
    a = context.ConversationReferenceContextBuilder()
    assert a.cache_key == context.ConversationReferenceContextBuilder().cache_key
    assert a.cache_key != context.ConversationReferenceContextBuilder(max_output_tokens=63_000).cache_key
    assert a.cache_key != context.ConversationReferenceContextBuilder(fallback_window=128_000).cache_key
    assert a.cache_key != context.ConversationReferenceContextBuilder(budget_ratio=.8).cache_key


def test_same_policy_instances_do_not_create_false_moa_configuration_changes(monkeypatch):
    reference = _model()
    first = MoAConfig(reference_models=(reference,),
                      reference_context_builder=context.ConversationReferenceContextBuilder())
    repeated = MoAConfig(reference_models=(reference,),
                         reference_context_builder=context.ConversationReferenceContextBuilder())
    different_budget = MoAConfig(reference_models=(reference,),
                                reference_context_builder=context.ConversationReferenceContextBuilder(max_output_tokens=48000))
    legacy = MoAConfig(reference_models=(reference,))
    assert first.reference_context_builder is not repeated.reference_context_builder
    assert first == repeated
    assert first != different_budget and first != legacy
    monkeypatch.setattr(context, "REFERENCE_CONTEXT_POLICY_VERSION", "conversation-v2")
    different_version = MoAConfig(reference_models=(reference,),
                                 reference_context_builder=context.ConversationReferenceContextBuilder())
    assert first != different_version


def test_deep_agent_configure_accepts_equal_policy_and_rejects_changed_budget(monkeypatch):
    from dataclasses import replace
    from unittest.mock import AsyncMock

    from openjiuwen.core.foundation.llm import Model, ModelClientConfig, ModelRequestConfig
    from openjiuwen.core.single_agent import AgentCard
    from openjiuwen.harness import DeepAgent
    from openjiuwen.harness.schema.config import DeepAgentConfig

    monkeypatch.setattr(Model, "invoke", AsyncMock(side_effect=AssertionError("no model requests")))
    monkeypatch.setattr("openjiuwen.harness.deep_agent.schedule_image_support_probe", lambda *_args, **_kwargs: None)
    model = Model(
        model_client_config=ModelClientConfig(client_provider="OpenAI", api_key="test-key", api_base="https://example.test/v1"),
        model_config=ModelRequestConfig(model="offline"),
    )
    moa = MoAConfig(reference_models=(model,), mode="verifier_routed", scorer=lambda **_: 1.0,
                    reference_context_builder=context.ConversationReferenceContextBuilder())
    config = DeepAgentConfig(model=model, moa=moa, enable_task_loop=False)
    agent = DeepAgent(AgentCard(name="reference-context-equality")).configure(config)
    equivalent = replace(config, moa=replace(moa, reference_context_builder=context.ConversationReferenceContextBuilder()))
    assert agent.configure(equivalent) is agent
    changed = replace(config, moa=replace(moa, reference_context_builder=context.ConversationReferenceContextBuilder(max_output_tokens=48000)))
    assert changed.moa != equivalent.moa
    with pytest.raises(Exception, match="MoA configuration cannot change"):
        agent.configure(changed)


def test_counter_selection_is_offline_and_for_reference_model(monkeypatch, tmp_path):
    captured = {}
    class Manager:
        def __init__(self, **settings):
            captured.update(settings)
    class Selector:
        def __init__(self, **settings):
            captured.update(settings)
        def select(self):
            return SimpleNamespace(measurement_source="string_length_fallback")
    monkeypatch.setattr(context, "TokenizerArtifactManager", Manager)
    monkeypatch.setattr(context, "TokenizerSelector", Selector)
    builder = context.ConversationReferenceContextBuilder(tokenizer_config={"tokenizer_cache_dir": str(tmp_path)})
    # Access the actual implementation because the autouse fixture supplies estimates elsewhere.
    assert _ORIGINAL_COUNTER_FOR(builder, _model(name="reference-own-model")) is None
    assert captured["model"] == "reference-own-model"
    assert captured["offline"] is True and captured["enable_download"] is False
    assert captured["allow_tiktoken_fallback"] is False


def test_missing_remote_artifact_never_uses_network(monkeypatch, tmp_path):
    import socket
    import sys
    from types import ModuleType

    attempted_connections = []
    local_lookups = []
    def blocked_connect(*args):
        attempted_connections.append(True)
        raise AssertionError("network is forbidden")
    def cached_only(*args, **settings):
        local_lookups.append(settings)
        assert settings["local_files_only"] is True
        raise FileNotFoundError("artifact absent locally")
    fake_hub = ModuleType("huggingface_hub")
    fake_hub.snapshot_download = cached_only
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hub)
    monkeypatch.setattr(socket.socket, "connect", blocked_connect)
    builder = context.ConversationReferenceContextBuilder(tokenizer_config={
        "tokenizer_cache_dir": str(tmp_path), "tokenizer_registry": [{
            "provider": "test", "model": "reference-only", "source": "huggingface",
            "id": "unavailable/offline-tokenizer", "engine": "tokenizers",
        }],
    })
    assert _ORIGINAL_COUNTER_FOR(builder, _model()) is None
    assert len(local_lookups) == 1
    assert attempted_connections == []


@pytest.mark.asyncio
async def test_diagnostics_contain_counts_and_no_input_or_tool_body():
    result = await context.ConversationReferenceContextBuilder().build(_snapshot([
        ToolMessage(content="private-tool-body", tool_call_id="orphan"),
    ], user_input="private-original", question="private-question"), _model())
    serialized = str(result.metadata)
    assert "private" not in serialized and "orphan" not in serialized.replace("orphan_results", "").replace("orphan_calls", "")
    assert result.metadata["count_scope"] == "local_serialized_messages"
    assert result.metadata["pinned_retained"] is True


_ORIGINAL_COUNTER_FOR = context.ConversationReferenceContextBuilder._counter_for

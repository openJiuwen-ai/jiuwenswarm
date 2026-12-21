from types import SimpleNamespace

import pytest

from jiuwenswarm.common import reasoning_injector
from jiuwenswarm.common.llm_provider_compat_patch import (
    _coalesce_tool_call_fragments,
    _drop_orphan_tool_calls,
    _patch_anthropic_modelarts,
    _patch_openai_litellm_agent_id,
    _patch_openai_modelarts_tool_choice,
    _patch_openai_tool_call_fragments,
)


class _FakeAnthropicClient:
    def __init__(self, api_base, model="openpangu-2.0-pro", thinking=None):
        self.model_client_config = SimpleNamespace(api_base=api_base)
        self.model = model
        self.thinking = thinking

    def _build_anthropic_params(self, *args, **kwargs):
        del args, kwargs
        params = {
            "model": self.model,
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "hello"}]},
                {"role": "user", "content": [{"type": "image", "source": {}}]},
            ],
            "system": [{"type": "text", "text": "system"}],
        }
        if self.thinking is not None:
            params["thinking"] = self.thinking
        return params


class _FakeOpenAIClient:
    def __init__(self, api_base, model="qwen3-32b"):
        self.model_client_config = SimpleNamespace(api_base=api_base)
        self.model = model

    def _build_request_params(self, *args, **kwargs):
        del args, kwargs
        return {
            "model": self.model,
            "messages": [{"role": "user", "content": "hello"}],
            "tools": [{"type": "function", "function": {"name": "ping"}}],
            "tool_choice": "auto",
        }


def test_modelarts_anthropic_flattens_only_pure_text_blocks():
    _patch_anthropic_modelarts(_FakeAnthropicClient)
    params = _FakeAnthropicClient("https://api.modelarts-maas.com/anthropic/v1")._build_anthropic_params()

    assert params["messages"][0]["content"] == "hello"
    assert params["messages"][1]["content"][0]["type"] == "image"
    assert params["system"] == "system"
    assert params["thinking"] == {"type": "disabled"}


def test_non_modelarts_anthropic_preserves_standard_blocks():
    _patch_anthropic_modelarts(_FakeAnthropicClient)
    params = _FakeAnthropicClient("https://api.anthropic.com")._build_anthropic_params()

    assert params["messages"][0]["content"] == [{"type": "text", "text": "hello"}]
    assert "thinking" not in params


def test_modelarts_anthropic_preserves_explicit_thinking():
    _patch_anthropic_modelarts(_FakeAnthropicClient)
    params = _FakeAnthropicClient(
        "https://api.modelarts-maas.com/anthropic/v1",
        thinking={"type": "enabled", "budget_tokens": 2048},
    )._build_anthropic_params()

    assert params["thinking"] == {"type": "enabled", "budget_tokens": 2048}


def test_modelarts_non_pangu_keeps_provider_thinking_default():
    _patch_anthropic_modelarts(_FakeAnthropicClient)
    params = _FakeAnthropicClient(
        "https://api.modelarts-maas.com/anthropic/v1",
        model="glm-5.2",
    )._build_anthropic_params()

    assert "thinking" not in params


def test_modelarts_qwen_disables_unsupported_auto_tool_choice():
    _patch_openai_modelarts_tool_choice(_FakeOpenAIClient)
    params = _FakeOpenAIClient("https://api.modelarts-maas.com/openai/v1")._build_request_params()

    assert params["tool_choice"] == "none"


def test_modelarts_qwen30b_a3b_disables_unsupported_auto_tool_choice():
    _patch_openai_modelarts_tool_choice(_FakeOpenAIClient)
    params = _FakeOpenAIClient(
        "https://api.modelarts-maas.com/openai/v1",
        model="qwen3-30b-a3b",
    )._build_request_params()

    assert params["tool_choice"] == "none"


def test_other_models_and_hosts_keep_auto_tool_choice():
    _patch_openai_modelarts_tool_choice(_FakeOpenAIClient)

    other_model = _FakeOpenAIClient(
        "https://api.modelarts-maas.com/openai/v1", model="glm-5.2"
    )._build_request_params()
    other_host = _FakeOpenAIClient(
        "https://api.openai.com/v1", model="qwen3-32b"
    )._build_request_params()

    assert other_model["tool_choice"] == "auto"
    assert other_host["tool_choice"] == "auto"


def _build_fake_agent_id_client_class(*, affinity=False, metadata=None):
    """Return a fresh client class per test so install-time flags cannot leak."""

    class _FakeAgentIdClient:
        def __init__(self):
            self.model_client_config = SimpleNamespace(client_provider="OpenAI")
            self.extra_metadata = metadata

        def _uses_affinity_gateway(self):
            return affinity

        def _build_request_params(self, *args, **kwargs):
            del args, kwargs
            params = {"model": "glm-5.2", "messages": [{"role": "user", "content": "hi"}]}
            if self.extra_metadata is not None:
                params["metadata"] = dict(self.extra_metadata)
            return params

        def _build_responses_request_body(self, *args, **kwargs):
            del args, kwargs
            return {"model": "glm-5.2", "input": [{"role": "user", "content": "hi"}]}

    return _FakeAgentIdClient


@pytest.fixture
def agentos_runtime(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")


def test_agent_id_is_added_to_chat_request_metadata_on_appliance(agentos_runtime):
    client_class = _build_fake_agent_id_client_class()
    _patch_openai_litellm_agent_id(client_class)

    params = client_class()._build_request_params()

    assert params["metadata"] == {"agent_id": "jiuwenswarm"}


def test_agent_id_is_added_to_responses_litellm_metadata(agentos_runtime):
    client_class = _build_fake_agent_id_client_class()
    _patch_openai_litellm_agent_id(client_class)

    body = client_class()._build_responses_request_body()

    assert body["litellm_metadata"] == {"agent_id": "jiuwenswarm"}
    assert "metadata" not in body


def test_agent_id_merges_into_existing_metadata_without_overwriting(agentos_runtime):
    client_class = _build_fake_agent_id_client_class(
        metadata={"keep": "yes", "agent_id": "caller-choice"}
    )
    _patch_openai_litellm_agent_id(client_class)
    client = client_class()

    params = client._build_request_params()

    assert params["metadata"] == {"keep": "yes", "agent_id": "caller-choice"}
    assert client.extra_metadata == {"keep": "yes", "agent_id": "caller-choice"}


def test_agent_id_replaces_non_mapping_metadata_with_warning(agentos_runtime, caplog):
    class _Client(_build_fake_agent_id_client_class()):
        def _build_request_params(self, *args, **kwargs):
            del args, kwargs
            return {"model": "glm-5.2", "metadata": "unexpected"}

    _patch_openai_litellm_agent_id(_Client)

    with caplog.at_level("WARNING"):
        params = _Client()._build_request_params()

    assert params["metadata"] == {"agent_id": "jiuwenswarm"}
    assert any("non-mapping metadata" in record.message for record in caplog.records)


def test_agent_id_is_skipped_outside_appliance(monkeypatch):
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)
    client_class = _build_fake_agent_id_client_class()
    _patch_openai_litellm_agent_id(client_class)
    client = client_class()

    assert "metadata" not in client._build_request_params()
    assert "litellm_metadata" not in client._build_responses_request_body()


def test_agent_id_is_skipped_for_affinity_gateway_requests(agentos_runtime):
    client_class = _build_fake_agent_id_client_class(affinity=True)
    _patch_openai_litellm_agent_id(client_class)
    client = client_class()

    assert "metadata" not in client._build_request_params()
    assert "litellm_metadata" not in client._build_responses_request_body()


def test_agent_id_treats_missing_affinity_check_as_inactive(agentos_runtime):
    class _Client(_build_fake_agent_id_client_class()):
        _uses_affinity_gateway = None

    _patch_openai_litellm_agent_id(_Client)

    assert _Client()._build_request_params()["metadata"] == {"agent_id": "jiuwenswarm"}


def test_agent_id_is_left_unpatched_when_core_internals_are_missing(agentos_runtime, caplog):
    class _IncompleteClient:
        pass

    with caplog.at_level("WARNING"):
        _patch_openai_litellm_agent_id(_IncompleteClient)

    assert not hasattr(_IncompleteClient, "_build_request_params")
    assert any("agent_id patch NOT applied" in record.message for record in caplog.records)


def test_agent_id_patches_builders_split_across_core_classes(agentos_runtime):
    class _ChatClient:
        def _build_request_params(self, *args, **kwargs):
            del args, kwargs
            return {"model": "glm-5.2", "messages": [{"role": "user", "content": "hi"}]}

    class _ResponsesClient:
        def _build_responses_request_body(self, *args, **kwargs):
            del args, kwargs
            return {"model": "glm-5.2", "input": [{"role": "user", "content": "hi"}]}

    _patch_openai_litellm_agent_id(_ChatClient)
    _patch_openai_litellm_agent_id(_ResponsesClient)

    assert _ChatClient()._build_request_params()["metadata"] == {"agent_id": "jiuwenswarm"}
    assert _ResponsesClient()._build_responses_request_body()["litellm_metadata"] == {
        "agent_id": "jiuwenswarm"
    }


def test_apply_provider_patches_includes_split_responses_client(monkeypatch):
    import sys
    from types import ModuleType

    from jiuwenswarm.common import llm_provider_compat_patch as compat

    calls = []
    monkeypatch.setattr(compat, "_PROVIDER_PATCHES_APPLIED", False)
    for name in (
        "_patch_anthropic_modelarts",
        "_patch_openai_modelarts_tool_choice",
        "_patch_openai_tool_call_fragments",
        "_patch_openai_litellm_agent_id",
        "_install_stream_reuse",
    ):
        monkeypatch.setattr(
            compat,
            name,
            lambda client_class, *args, _n=name, **kwargs: calls.append((_n, client_class)),
        )

    responses_module = ModuleType("openjiuwen.core.foundation.llm.model_clients.responses_model_client")

    class _FakeResponsesModelClient:
        pass

    responses_module.ResponsesModelClient = _FakeResponsesModelClient
    monkeypatch.setitem(
        sys.modules,
        "openjiuwen.core.foundation.llm.model_clients.responses_model_client",
        responses_module,
    )

    compat.apply_provider_compat_patches()

    patched_classes = [
        cls for name, cls in calls if name == "_patch_openai_litellm_agent_id"
    ]
    assert _FakeResponsesModelClient in patched_classes
    assert len(patched_classes) == 2


def test_agent_id_patch_is_idempotent(agentos_runtime):
    client_class = _build_fake_agent_id_client_class()
    _patch_openai_litellm_agent_id(client_class)
    patched = client_class._build_request_params
    _patch_openai_litellm_agent_id(client_class)

    assert client_class._build_request_params is patched
    assert client_class()._build_request_params()["metadata"] == {"agent_id": "jiuwenswarm"}


def test_shared_model_builder_installs_provider_patches(monkeypatch):
    calls = []
    monkeypatch.setattr(
        reasoning_injector,
        "apply_provider_compat_patches",
        lambda: calls.append(True),
    )

    result = reasoning_injector.build_reasoning_model_request_kwargs(
        model_client_config={"client_provider": "OpenAI"},
        model_config_obj={},
        model_name="qwen3-32b",
    )

    assert calls == [True]
    assert result["model"] == "qwen3-32b"


def test_first_chunk_tool_call_fragments_merge_like_later_chunks():
    from openjiuwen.core.foundation.llm.schema.message_chunk import AssistantMessageChunk
    from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall

    def _call(call_id, name, arguments, index=0):
        return ToolCall(id=call_id, type="function", name=name, arguments=arguments, index=index)

    def _calls(*tool_calls):
        chunk = AssistantMessageChunk(content="", tool_calls=list(tool_calls))
        return [(tc.id, tc.name, tc.arguments) for tc in _coalesce_tool_call_fragments(chunk).tool_calls]

    assert _calls(_call("call_1", "view_task", ""), _call("", "", "{}")) == [("call_1", "view_task", "{}")]
    tail_then_new = _calls(_call("", "", "}"), _call("call_2", "ping", "", index=1))
    assert tail_then_new == [("", "", "}"), ("call_2", "ping", "")]
    parallel = _calls(_call("call_1", "a", "{}"), _call("call_2", "b", "{}", index=1))
    assert parallel == [("call_1", "a", "{}"), ("call_2", "b", "{}")]


def test_history_tool_calls_without_id_and_name_are_dropped_before_sending():
    good = {"id": "call_1", "type": "function", "function": {"name": "view_task", "arguments": ""}}
    orphan = {"id": "", "type": "function", "function": {"name": "", "arguments": "{}"}}
    history = [{"role": "assistant", "content": "", "tool_calls": [good, orphan]}]

    sent = _drop_orphan_tool_calls(history)

    assert sent[0]["tool_calls"] == [good]
    assert history[0]["tool_calls"] == [good, orphan]
    assert _drop_orphan_tool_calls(sent) is sent


def test_gateway_stream_line_patch_forwards_upstream_kwargs():
    received = {}

    class _Client:
        def _parse_stream_chunk(self, chunk):
            return chunk

        def _build_request_params(self, *args, **kwargs):
            del args, kwargs
            return {}

    def _parse_gateway_stream_line(line, *, model_name=""):
        received["line"] = line
        received["model_name"] = model_name
        return None

    client_module = SimpleNamespace(_parse_gateway_stream_line=_parse_gateway_stream_line)
    _patch_openai_tool_call_fragments(_Client, client_module)

    client_module._parse_gateway_stream_line("data: {}", model_name="deepseek-v4.1-flash-1017")

    assert received == {"line": "data: {}", "model_name": "deepseek-v4.1-flash-1017"}


async def test_openai_fixed_length_sse_finishes_framing_before_done():
    import httpx

    from jiuwenswarm.common.llm_provider_compat_patch import _install_stream_reuse

    frames = [b"data: first\n\n", b"data: [DONE]\n\n"]
    events = []

    class Source(httpx.AsyncByteStream):
        async def __aiter__(self):
            for part in frames:
                events.append("received")
                yield part
            events.append("end")

        async def aclose(self):
            events.append("closed")

    class Provider:
        def _build_async_openai_client(self, timeout=None):
            return SimpleNamespace(_client=transport)

    _install_stream_reuse(Provider)
    _install_stream_reuse(Provider)
    async with httpx.AsyncClient(trust_env=False) as transport:
        Provider()._build_async_openai_client()
        hook, = transport.event_hooks["response"]
        for framing in ("fixed", "chunked", "cancelled"):
            events.clear()
            headers = {"Content-Type": "text/event-stream; charset=utf-8"}
            if framing == "chunked":
                headers["Transfer-Encoding"] = "chunked"
            else:
                headers["Content-Length"] = str(sum(map(len, frames)))
            response = httpx.Response(
                200, headers=headers, stream=Source(),
                request=httpx.Request("POST", "https://local.test/v1/chat/completions"),
            )
            await hook(response)
            iterator = response.aiter_bytes()
            assert await anext(iterator) == frames[0]
            assert events == ["received"]
            if framing != "cancelled":
                assert await anext(iterator) == frames[1]
            await response.aclose()
            assert events[-1] == "closed"
            assert ("end" in events) == (framing == "fixed")

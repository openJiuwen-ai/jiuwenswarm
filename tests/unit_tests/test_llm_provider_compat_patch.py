from types import SimpleNamespace

from openjiuwen.core.foundation.llm.call_scope import LlmObservationSuppression

from jiuwenswarm.common import reasoning_injector
from jiuwenswarm.common.llm_provider_compat_patch import (
    _coalesce_tool_call_fragments,
    _drop_orphan_tool_calls,
    _patch_anthropic_modelarts,
    _patch_openai_modelarts_tool_choice,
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


class _FakeProbeOpenAIClient:
    """Records what core's probe would send through ``_build_request_params``.

    Module-level on purpose: the first ``_patch_openai_image_probe_thinking``
    call wraps the class method and sets the class flag, so every later call
    from the tests below is a documented no-op and the wrapper stays applied
    exactly once.
    """

    def __init__(self, model, api_base, provider="OpenAI", extra_body=None, max_tokens=64):
        self.model_config = SimpleNamespace(model_name=model)
        self.model_client_config = SimpleNamespace(
            api_base=api_base, client_provider=provider, endpoint_profile=None
        )
        self._extra_body = extra_body
        self._max_tokens = max_tokens

    def _build_request_params(self, **kwargs):
        params = {
            "model": self.model_config.model_name,
            "messages": kwargs["messages"],
            "max_tokens": self._max_tokens,
        }
        if self._extra_body is not None:
            params["extra_body"] = self._extra_body
        return params


def _probe_messages():
    return [
        {
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,xx"}},
                {"type": "text", "text": "What color is this image? Reply with one word."},
            ],
        }
    ]


def _ordinary_messages():
    return [{"role": "user", "content": "What color is this image? Reply with one word."}]


def _probe_request_params(client):
    with LlmObservationSuppression():
        return client._build_request_params(messages=_probe_messages())


def test_image_probe_drops_thinking_switches_for_always_thinking_model():
    from jiuwenswarm.common.llm_provider_compat_patch import (
        _patch_openai_image_probe_thinking,
    )

    _patch_openai_image_probe_thinking(_FakeProbeOpenAIClient)
    client = _FakeProbeOpenAIClient(
        "glm-5.3-flash",
        "https://open.bigmodel.cn/api/paas/v4",
        provider="zhipu",
        extra_body={"thinking": {"type": "disabled"}, "enable_thinking": False, "reasoning": {"enabled": False}},
    )

    params = _probe_request_params(client)

    assert "extra_body" not in params
    assert params["max_tokens"] == 256


def test_image_probe_keeps_switches_for_toggle_model():
    from jiuwenswarm.common.llm_provider_compat_patch import (
        _patch_openai_image_probe_thinking,
    )

    _patch_openai_image_probe_thinking(_FakeProbeOpenAIClient)
    switches = {"thinking": {"type": "disabled"}, "enable_thinking": False}
    client = _FakeProbeOpenAIClient(
        "glm-5.2", "https://gw.example/v1", extra_body=switches, max_tokens=64
    )

    params = _probe_request_params(client)

    assert params["extra_body"] == switches
    assert params["max_tokens"] == 256


def test_image_probe_widens_budget_for_switchless_retry():
    from jiuwenswarm.common.llm_provider_compat_patch import (
        _patch_openai_image_probe_thinking,
    )

    _patch_openai_image_probe_thinking(_FakeProbeOpenAIClient)
    # core's retry after a rejected switch carries no switches at all, and the
    # model behind the zhipu host is still always-thinking, so the strip branch
    # runs on a request that has no ``extra_body`` key to begin with.
    client = _FakeProbeOpenAIClient(
        "glm-5.3-flash",
        "https://open.bigmodel.cn/api/paas/v4",
        provider="zhipu",
        max_tokens=64,
    )

    params = _probe_request_params(client)

    assert "extra_body" not in params
    assert params["max_tokens"] == 256


def test_ordinary_requests_keep_their_params():
    from jiuwenswarm.common.llm_provider_compat_patch import (
        _patch_openai_image_probe_thinking,
    )

    _patch_openai_image_probe_thinking(_FakeProbeOpenAIClient)
    switches = {"thinking": {"type": "disabled"}}
    client = _FakeProbeOpenAIClient(
        "glm-5.3-flash",
        "https://open.bigmodel.cn/api/paas/v4",
        provider="zhipu",
        extra_body=switches,
        max_tokens=64,
    )

    params = client._build_request_params(messages=_ordinary_messages())

    assert params["extra_body"] == switches
    assert params["max_tokens"] == 64


def test_probe_shaped_user_request_outside_probe_scope_is_not_rewritten():
    """A user copying the probe prompt must not opt into probe rewriting.

    The probe is identified by core's internal observation-suppression scope,
    not by the message text alone: the same image and question sent as a
    normal user turn keeps the user's budget and thinking switches.
    """
    from jiuwenswarm.common.llm_provider_compat_patch import (
        _patch_openai_image_probe_thinking,
    )

    _patch_openai_image_probe_thinking(_FakeProbeOpenAIClient)
    switches = {"thinking": {"type": "disabled"}, "enable_thinking": False}
    client = _FakeProbeOpenAIClient(
        "glm-5.3-flash",
        "https://open.bigmodel.cn/api/paas/v4",
        provider="zhipu",
        extra_body=switches,
        max_tokens=64,
    )

    params = client._build_request_params(messages=_probe_messages())

    assert params["extra_body"] == switches
    assert params["max_tokens"] == 64


def test_image_probe_matches_real_core_probe_request():
    """Pin the patch to the real agent-core probe wire contract.

    The probe prompt and message layout are owned by agent-core. Building the
    request through core's own probe path (instead of repeating the literals
    locally) makes this test fail loudly when a core update changes either,
    rather than letting the runtime patch silently stop matching.
    """
    import asyncio

    from openjiuwen.core.foundation.llm.model_clients.openai_model_client import (
        OpenAIModelClient,
    )
    from openjiuwen.core.foundation.llm.schema.config import (
        ModelClientConfig,
        ModelRequestConfig,
    )
    from openjiuwen.harness import image_modality_probe

    from jiuwenswarm.common.llm_provider_compat_patch import (
        _IMAGE_PROBE_WIDE_MAX_TOKENS,
        apply_provider_compat_patches,
    )

    class _RecordingLLM:
        def __init__(self):
            self.calls = []

        async def invoke(self, messages, **kwargs):
            self.calls.append({"messages": messages, **kwargs})
            return SimpleNamespace(content="Red")

    recorder = _RecordingLLM()
    asyncio.run(
        image_modality_probe._invoke_probe(
            recorder, extra_body=image_modality_probe._THINKING_DISABLED_EXTRA_BODY
        )
    )

    assert len(recorder.calls) == 1
    probe_call = recorder.calls[0]

    apply_provider_compat_patches()
    client = OpenAIModelClient(
        model_config=ModelRequestConfig(model_name="glm-5.3-flash"),
        model_client_config=ModelClientConfig(
            client_provider="OpenAI",
            api_key="test-key",
            api_base="https://open.bigmodel.cn/api/paas/v4",
        ),
    )
    with LlmObservationSuppression():
        params = client._build_request_params(
            messages=probe_call["messages"],
            tools=None,
            temperature=probe_call["temperature"],
            top_p=None,
            model=None,
            stop=None,
            max_tokens=probe_call["max_tokens"],
            stream=False,
            extra_body=dict(image_modality_probe._THINKING_DISABLED_EXTRA_BODY),
        )

    # glm-5.3-flash behind the zhipu host has no reasoning-off option in the
    # capability table, so the probe request must leave without the switches
    # and on the widened budget.
    assert "extra_body" not in params
    assert params["max_tokens"] == _IMAGE_PROBE_WIDE_MAX_TOKENS


def test_image_probe_strips_top_level_switches_from_model_entry_extras():
    """A model entry's vendor extras must not survive into the probe request.

    A vLLM-style entry can carry ``enable_thinking: false`` in
    ``model_config_obj``; the base builder surfaces it as a top-level request
    param, and core's ``_move_openai_extra_body_extensions`` folds it back
    into ``extra_body`` after this patch runs -- on core's switchless retry
    too, which would keep the whole 400 failure chain alive. The strip must
    therefore cover the top level, not just ``extra_body``.
    """
    from jiuwenswarm.common.llm_provider_compat_patch import (
        _patch_openai_image_probe_thinking,
    )

    class _TopLevelSwitchClient:
        """Fresh class (no inherited patch flag) adding a top-level switch."""

        def __init__(self):
            self.model_config = SimpleNamespace(model_name="glm-5.3-flash")
            self.model_client_config = SimpleNamespace(
                api_base="https://open.bigmodel.cn/api/paas/v4",
                client_provider="zhipu",
                endpoint_profile=None,
            )

        def _build_request_params(self, **kwargs):
            params = {
                "model": self.model_config.model_name,
                "messages": kwargs["messages"],
                "max_tokens": 64,
                "enable_thinking": False,
            }
            return params

    _patch_openai_image_probe_thinking(_TopLevelSwitchClient)
    client = _TopLevelSwitchClient()

    params = _probe_request_params(client)

    assert "enable_thinking" not in params
    assert "extra_body" not in params
    assert params["max_tokens"] == 256


def test_image_probe_keeps_non_switch_extra_body_keys():
    from jiuwenswarm.common.llm_provider_compat_patch import (
        _patch_openai_image_probe_thinking,
    )

    _patch_openai_image_probe_thinking(_FakeProbeOpenAIClient)
    client = _FakeProbeOpenAIClient(
        "glm-5.3-flash",
        "https://open.bigmodel.cn/api/paas/v4",
        provider="zhipu",
        extra_body={
            "thinking": {"type": "disabled"},
            "enable_thinking": False,
            "reasoning": {"enabled": False},
            "user_field": "keep-me",
        },
    )

    params = _probe_request_params(client)

    assert params.get("extra_body") == {"user_field": "keep-me"}


def test_image_probe_never_narrows_a_larger_budget():
    from jiuwenswarm.common.llm_provider_compat_patch import (
        _IMAGE_PROBE_WIDE_MAX_TOKENS,
        _patch_openai_image_probe_thinking,
    )

    _patch_openai_image_probe_thinking(_FakeProbeOpenAIClient)
    client = _FakeProbeOpenAIClient(
        "glm-5.3-flash",
        "https://open.bigmodel.cn/api/paas/v4",
        provider="zhipu",
        max_tokens=1024,
    )

    params = _probe_request_params(client)

    assert params["max_tokens"] == 1024
    assert 1024 > _IMAGE_PROBE_WIDE_MAX_TOKENS


def test_image_probe_capability_lookup_failure_keeps_core_behavior(monkeypatch):
    import openjiuwen.core.foundation.llm as core_llm

    from jiuwenswarm.common.llm_provider_compat_patch import (
        _patch_openai_image_probe_thinking,
    )

    def _raise(*args, **kwargs):
        del args, kwargs
        raise RuntimeError("capability table unavailable")

    monkeypatch.setattr(core_llm, "get_reasoning_capability", _raise)
    _patch_openai_image_probe_thinking(_FakeProbeOpenAIClient)
    switches = {"thinking": {"type": "disabled"}, "enable_thinking": False, "reasoning": {"enabled": False}}
    client = _FakeProbeOpenAIClient(
        "glm-5.3-flash",
        "https://open.bigmodel.cn/api/paas/v4",
        provider="zhipu",
        extra_body=switches,
    )

    params = _probe_request_params(client)

    # A failed lookup falls back to core's own behavior: keep the switches
    # (the probe retries once without them on gateway rejection), still widen
    # the probe budget so the retry is not starved by forced reasoning.
    assert params["extra_body"] == switches
    assert params["max_tokens"] == 256

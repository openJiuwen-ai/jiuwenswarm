# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Configure model transport independently of the Agent event stream."""

from collections.abc import AsyncIterator
from typing import Any

from openjiuwen.core.foundation import llm
from openjiuwen.core.foundation.llm import (
    AssistantMessage,
    AssistantMessageChunk,
    BaseMessage,
    LLMApiMode,
    LLMAuthMode,
    Model,
    ModelClientConfig,
    ModelRequestConfig,
    ProviderType,
)
from openjiuwen.core.foundation.llm.utils.endpoint_profiles import normalize_model_client_config

from jiuwenswarm.common.session_affinity import (
    inject_session_affinity_into_headers,
    inject_session_affinity_into_request_kwargs,
)


def _install_session_affinity(model: Model) -> Model:
    """Make one model instance follow the conversation bound to each call.

    Model instances are shared across sessions, so the header cannot be
    derived from the construction-time configuration alone: the default model
    is built before a session is bound and is then reused by later turns.
    Request-level headers are merged on top of the configuration-level ones
    inside the model client, so re-stamping here also corrects a stale value.

    The concrete type stays ``Model`` on purpose. Callers that inspect the
    built-in transport (for example the permission reviewer's format
    negotiation) must keep recognizing it.
    """
    original_invoke = model.invoke
    original_stream = model.stream

    async def invoke(
        messages: str | list[BaseMessage] | list[dict],
        **kwargs: Any,
    ) -> AssistantMessage:
        return await original_invoke(
            messages,
            **inject_session_affinity_into_request_kwargs(kwargs),
        )

    async def stream(
        messages: str | list[BaseMessage] | list[dict],
        **kwargs: Any,
    ) -> AsyncIterator[AssistantMessageChunk]:
        async for chunk in original_stream(
            messages,
            **inject_session_affinity_into_request_kwargs(kwargs),
        ):
            yield chunk

    model.invoke = invoke
    model.stream = stream

    # The affinity-gateway transport builds its own raw HTTP headers instead
    # of going through the SDK's per-request header merge.
    client = getattr(model, "_client", None)
    affinity_headers = getattr(client, "_affinity_http_headers", None)
    if callable(affinity_headers):

        def _with_session_affinity(*header_args: Any, **header_kwargs: Any):
            # These headers come from the construction-time configuration and
            # never see request-level headers, so a value stamped when the
            # model was built has to be refreshed for the current request.
            return inject_session_affinity_into_headers(
                affinity_headers(*header_args, **header_kwargs),
                replace_auto=True,
            )

        # pylint: disable=protected-access
        client._affinity_http_headers = _with_session_affinity
    return model


class _NonStreamingTransportModel(Model):
    """Publish a completed model response through the ordinary chunk interface."""

    async def stream(
        self,
        messages: str | list[BaseMessage] | list[dict],
        **kwargs: Any,
    ) -> AsyncIterator[AssistantMessageChunk]:
        kwargs.pop("stream", None)
        kwargs.pop("stream_options", None)
        response = await self.invoke(messages, **kwargs)
        yield AssistantMessageChunk.model_validate(response, from_attributes=True)


def _supports_request_headers(model_client_config: ModelClientConfig) -> bool:
    """Whether the selected client accepts per-request ``custom_headers``.

    IntelliRouter forwards unknown keyword arguments to its provider pool,
    which rejects a request-level header mapping; every other client merges
    request headers explicitly.
    """
    provider = getattr(model_client_config, "client_provider", None)
    value = getattr(provider, "value", provider)
    return value != ProviderType.IntelliRouter.value


def build_runtime_model(
    model_config: ModelRequestConfig, model_client_config: ModelClientConfig,
) -> Model:
    """Apply the configured transport mode to a directly selected model."""
    provider_streaming = getattr(model_client_config, "provider_streaming", True)
    if provider_streaming is True:
        model = llm.Model(
            model_config=model_config,
            model_client_config=model_client_config,
        )
        if _supports_request_headers(model_client_config):
            return _install_session_affinity(model)
        return model
    if provider_streaming is not False:
        raise ValueError("model_client_config.provider_streaming must be a boolean")

    normalized = normalize_model_client_config(model_client_config)
    if (
        normalized.client_provider != ProviderType.OpenAI
        or normalized.api_mode not in (None, LLMApiMode.ChatCompletions)
        or normalized.auth_mode == LLMAuthMode.OpenAIAccountOAuth
    ):
        raise ValueError("provider_streaming: false requires an OpenAI-compatible Chat Completions endpoint")

    request_config = model_config.model_copy()
    if request_config.model_extra is not None:
        request_config.model_extra.pop("stream", None)
        request_config.model_extra.pop("stream_options", None)
    return _install_session_affinity(
        _NonStreamingTransportModel(
            model_config=request_config,
            model_client_config=model_client_config,
        )
    )

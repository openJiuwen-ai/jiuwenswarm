# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Configure model transport independently of the Agent event stream."""

from collections.abc import AsyncIterator
from typing import Any

from openjiuwen.core.foundation import llm
from openjiuwen.core.foundation.llm import (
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


def build_runtime_model(
    model_config: ModelRequestConfig, model_client_config: ModelClientConfig,
) -> Model:
    """Apply the configured transport mode to a directly selected model."""
    provider_streaming = getattr(model_client_config, "provider_streaming", True)
    if provider_streaming is True:
        return llm.Model(model_config=model_config, model_client_config=model_client_config)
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
    return _NonStreamingTransportModel(model_config=request_config, model_client_config=model_client_config)

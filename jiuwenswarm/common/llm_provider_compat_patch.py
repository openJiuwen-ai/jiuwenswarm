"""Runtime compatibility fixes for provider-specific OpenAI/Anthropic dialects."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Mapping
from functools import wraps
from typing import Any
from urllib.parse import urlparse
from weakref import WeakSet

from jiuwenswarm.common.agentos_runtime import is_agentos_runtime


logger = logging.getLogger("jiuwenswarm.llm_provider_compat_patch")

_MODELARTS_TOOLS_NONE_MODELS = frozenset({"qwen3-30b-a3b", "qwen3-32b"})
_MODELARTS_PANGU_MODELS = frozenset({"openpangu-2.0-pro", "openpangu-2.0-flash"})
_ANTHROPIC_PATCHED_CLASSES: WeakSet[type] = WeakSet()
_OPENAI_PATCHED_CLASSES: WeakSet[type] = WeakSet()
_PROVIDER_PATCHES_APPLIED = False


def _host_from_client(client: Any) -> str:
    config = getattr(client, "model_client_config", None)
    # Keep compatibility with the current core schema and older local builds.
    api_url = (
        getattr(config, "api_base", None)
        or getattr(config, "base_url", None)
        or ""
    )
    return (urlparse(str(api_url)).hostname or "").lower()


def _is_modelarts(client: Any) -> bool:
    return _host_from_client(client) == "api.modelarts-maas.com"


def _flatten_text_blocks(value: Any) -> Any:
    """Use the scalar text shape accepted by ModelArts' Anthropic façade."""
    if not isinstance(value, list) or not value:
        return value
    texts: list[str] = []
    for block in value:
        if not isinstance(block, Mapping) or block.get("type") != "text":
            return value
        texts.append(str(block.get("text") or ""))
    return "\n".join(texts)


def _patch_anthropic_modelarts(client_class: type) -> None:
    if client_class in _ANTHROPIC_PATCHED_CLASSES:
        return
    # AnthropicModelClient builds its final payload through
    # ``_build_anthropic_params``.  Patching the inherited OpenAI-shaped
    # ``_build_request_params`` does not affect real Anthropic calls because
    # the implementation deliberately invokes ``super()._build_request_params``.
    original = client_class._build_anthropic_params  # pylint: disable=protected-access

    def _build_anthropic_params(self, *args, **kwargs):
        params = original(self, *args, **kwargs)
        if not _is_modelarts(self):
            return params
        for message in params.get("messages") or []:
            if isinstance(message, dict):
                message["content"] = _flatten_text_blocks(message.get("content"))
        if "system" in params:
            params["system"] = _flatten_text_blocks(params.get("system"))

        model_name = str(params.get("model") or "").strip().lower()
        if model_name in _MODELARTS_PANGU_MODELS and "thinking" not in params:
            # ModelArts enables thinking by default for openPangu.  In that
            # mode every replayed assistant turn must contain the exact
            # provider-issued thinking block and signature.  JiuwenSwarm's
            # ordinary persisted chat history contains the visible answer,
            # not that provider-private block, so a later turn otherwise
            # fails with ModelArts.81001 (missing 'thinking' field).  Make the
            # ordinary/no-explicit-reasoning path deterministic.  An explicit
            # reasoning configuration already produces ``thinking`` and is
            # intentionally preserved.
            params["thinking"] = {"type": "disabled"}
        return params

    # pylint: disable=protected-access
    client_class._build_anthropic_params = (  # type: ignore[method-assign]
        _build_anthropic_params
    )
    _ANTHROPIC_PATCHED_CLASSES.add(client_class)


def _patch_openai_modelarts_tool_choice(client_class: type) -> None:
    if client_class in _OPENAI_PATCHED_CLASSES:
        return
    original = client_class._build_request_params  # pylint: disable=protected-access

    def _build_request_params(self, *args, **kwargs):
        params = original(self, *args, **kwargs)
        model_name = str(params.get("model") or "").strip().lower()
        is_affected_model = model_name in _MODELARTS_TOOLS_NONE_MODELS
        if not _is_modelarts(self) or not is_affected_model:
            return params
        if params.get("tools") and params.get("tool_choice", "auto") == "auto":
            # This hosted model accepts tool schemas but rejects auto selection
            # unless the serving deployment enables a tool-call parser.
            params["tool_choice"] = "none"
        return params

    # pylint: disable=protected-access
    client_class._build_request_params = (  # type: ignore[method-assign]
        _build_request_params
    )
    _OPENAI_PATCHED_CLASSES.add(client_class)


#: LiteLLM attributes spend logs to ``metadata.agent_id``; declare the product
#: line here instead of making every caller pass it per request. Only the
#: appliance (AgentOS) deployment routes model traffic through LiteLLM.
_LITELLM_AGENT_ID = "jiuwenswarm"
_AGENT_ID_PATCH_FLAG = "_litellm_agent_id_patch_applied"
_LITELLM_AGENT_ID_BUILDERS = (
    ("_build_request_params", "metadata"),
    ("_build_responses_request_body", "litellm_metadata"),
)

_PARSE_CHUNK_ATTR = "_parse_stream_chunk"
_PARSE_LINE_ATTR = "_parse_gateway_stream_line"
_BUILD_PARAMS_ATTR = "_build_request_params"
_TOOL_CALL_PATCH_FLAG = "_tool_call_fragment_patch_applied"


def _with_litellm_agent_id(params: dict[str, Any], field: str) -> dict[str, Any]:
    """Merge the product-line agent id into an existing request metadata dict."""
    previous = params.get(field)
    if isinstance(previous, Mapping):
        metadata = dict(previous)
    else:
        if previous is not None:
            logger.warning(
                "Replacing non-mapping %s payload while tagging the LiteLLM agent id",
                field,
            )
        metadata = {}
    metadata.setdefault("agent_id", _LITELLM_AGENT_ID)
    params[field] = metadata
    return params


def _patch_litellm_agent_id_builder(client_class: type, method_name: str, field: str) -> bool:
    """Wrap one request-body builder; return False when the class lacks it."""
    flag = f"{_AGENT_ID_PATCH_FLAG}_{method_name}"
    if getattr(client_class, flag, False):
        return True
    original = getattr(client_class, method_name, None)
    if original is None:
        return False

    def _tagged_request_builder(self, *args, **kwargs):
        payload = original(self, *args, **kwargs)
        if not isinstance(payload, dict) or not is_agentos_runtime():
            return payload
        return _with_litellm_agent_id(payload, field)

    setattr(client_class, method_name, _tagged_request_builder)
    setattr(client_class, flag, True)
    return True


def _patch_openai_litellm_agent_id(client_class: type) -> None:
    """Tag appliance model calls with the LiteLLM spend-log agent id.

    The proxy reads ``metadata.agent_id`` for ``/chat/completions`` but
    ``litellm_metadata.agent_id`` for ``/responses`` (see
    ``_get_metadata_variable_name``), so each transport gets its own field.
    Each builder is wrapped independently, so the same call works whether both
    live on ``OpenAIModelClient`` or core later moves the Responses builder to
    ``ResponsesModelClient``. Appliance model configs set
    ``extensions.kv_cache.mode: affinity``; core's affinity branch still posts
    to the same ``api_base`` (the LiteLLM proxy), so affinity requests are
    tagged too instead of being skipped by a client-level mode check.
    """
    patched = False
    for method_name, field in _LITELLM_AGENT_ID_BUILDERS:
        if _patch_litellm_agent_id_builder(client_class, method_name, field):
            patched = True
    if not patched:
        logger.warning(
            "OpenAI client %s has no LiteLLM request builder; agent_id patch NOT applied",
            client_class.__name__,
        )


def _is_continuation_of(prev: Any, fragment: Any) -> bool:
    same_index = prev.index is None or fragment.index is None or prev.index == fragment.index
    return bool(prev.id) and not fragment.id and not fragment.name and prev.type == fragment.type and same_index


def _coalesce_tool_call_fragments(chunk: Any) -> Any:
    tool_calls = getattr(chunk, "tool_calls", None)
    if not tool_calls or len(tool_calls) < 2:
        return chunk
    merged: list[Any] = []
    for tool_call in tool_calls:
        if merged and _is_continuation_of(merged[-1], tool_call):
            prev = merged[-1]
            merged[-1] = prev.model_copy(update={
                "arguments": (prev.arguments or "") + (tool_call.arguments or ""),
                "response_item_id": prev.response_item_id or tool_call.response_item_id,
            })
        else:
            merged.append(tool_call)
    if len(merged) == len(tool_calls):
        return chunk
    return chunk.model_copy(update={"tool_calls": merged})


def _is_orphan_tool_call(tool_call: Any) -> bool:
    if not isinstance(tool_call, Mapping):
        return False
    return not tool_call.get("id") and not (tool_call.get("function") or {}).get("name")


def _drop_orphan_tool_calls(messages: Any) -> Any:
    if not isinstance(messages, list):
        return messages
    repaired_messages = messages
    for position, message in enumerate(messages):
        tool_calls = message.get("tool_calls") if isinstance(message, dict) else None
        if not isinstance(tool_calls, list):
            continue
        kept = [tool_call for tool_call in tool_calls if not _is_orphan_tool_call(tool_call)]
        if len(kept) == len(tool_calls):
            continue
        if repaired_messages is messages:
            repaired_messages = list(messages)
        repaired = {**message, "tool_calls": kept}
        if not kept:
            repaired.pop("tool_calls")
        repaired_messages[position] = repaired
        logger.warning("Dropped %d tool call(s) without id and name from history message %d",
                       len(tool_calls) - len(kept), position)
    return repaired_messages


def _patch_openai_tool_call_fragments(client_class: type, client_module: Any) -> None:
    if getattr(client_class, _TOOL_CALL_PATCH_FLAG, False):
        return
    original_parse_chunk = getattr(client_class, _PARSE_CHUNK_ATTR, None)
    original_parse_line = getattr(client_module, _PARSE_LINE_ATTR, None)
    original_build = getattr(client_class, _BUILD_PARAMS_ATTR, None)
    if original_parse_chunk is None or original_parse_line is None or original_build is None:
        logger.warning("OpenAI client internals changed; tool-call fragment patch NOT applied")
        return

    def _parse_stream_chunk(self, chunk):
        return _coalesce_tool_call_fragments(original_parse_chunk(self, chunk))

    def _parse_gateway_stream_line(line, *args, **kwargs):
        # Keep this runtime wrapper compatible when openjiuwen extends the
        # parser signature (for example with the model_name keyword).
        return _coalesce_tool_call_fragments(original_parse_line(line, *args, **kwargs))

    def _build_request_params(self, *args, **kwargs):
        params = original_build(self, *args, **kwargs)
        if isinstance(params, dict) and "messages" in params:
            params["messages"] = _drop_orphan_tool_calls(params["messages"])
        return params

    setattr(client_class, _PARSE_CHUNK_ATTR, _parse_stream_chunk)
    setattr(client_module, _PARSE_LINE_ATTR, _parse_gateway_stream_line)
    setattr(client_class, _BUILD_PARAMS_ATTR, _build_request_params)
    setattr(client_class, _TOOL_CALL_PATCH_FLAG, True)


def _install_stream_reuse(client_class: type) -> None:
    """Finish fixed-length SSE framing before the SDK stops at [DONE]."""
    build = getattr(client_class, "_build_async_openai_client", None)
    if build is None or getattr(build, "_swarm_stream_reuse", False):
        return
    import httpx

    class FramedStream(httpx.AsyncByteStream):
        def __init__(self, source: httpx.AsyncByteStream, length: int) -> None:
            self.source = source
            self.length = length

        async def __aiter__(self) -> AsyncIterator[bytes]:
            remaining = self.length
            final = None
            async for chunk in self.source:
                if final is not None:
                    yield final
                    final = None
                remaining -= len(chunk)
                if remaining == 0:
                    # HTTP/1.1 EndOfMessage is already buffered. Let httpcore
                    # return the connection to the pool before exposing DONE.
                    final = chunk
                else:
                    yield chunk
            if final is not None:
                yield final

        async def aclose(self) -> None:
            await self.source.aclose()

    async def finish_sse(response: httpx.Response) -> None:
        headers = response.headers
        if (
            response.status_code == 200
            and response.http_version == "HTTP/1.1"
            and response.request.url.path.endswith("/chat/completions")
        ):
            is_sse_stream = (
                headers.get("content-type", "").split(";")[0].strip().lower() == "text/event-stream"
                and "transfer-encoding" not in headers
                and "close" not in headers.get("connection", "").lower()
            )
            if is_sse_stream and isinstance(response.stream, httpx.AsyncByteStream):
                length = headers.get("content-length", "")
                if length.isdecimal() and len(length) < 20 and int(length) > 0:
                    response.stream = FramedStream(response.stream, int(length))

    @wraps(build)
    def build_with_reuse(self, timeout=None):
        client = build(self, timeout=timeout)
        transport = getattr(client, "_client", None)
        if isinstance(transport, httpx.AsyncClient):
            transport.event_hooks["response"].append(finish_sse)
        return client

    build_with_reuse._swarm_stream_reuse = True  # pylint: disable=protected-access
    client_class._build_async_openai_client = build_with_reuse  # pylint: disable=protected-access


def apply_provider_compat_patches() -> None:
    """Install narrowly-scoped request-shape patches once per process."""
    global _PROVIDER_PATCHES_APPLIED  # pylint: disable=global-statement
    if _PROVIDER_PATCHES_APPLIED:
        return
    try:
        from openjiuwen.core.foundation.llm.model_clients import openai_model_client
        from openjiuwen.core.foundation.llm.model_clients.anthropic_model_client import (
            AnthropicModelClient,
        )
        from openjiuwen.core.foundation.llm.model_clients.openai_model_client import (
            OpenAIModelClient,
        )
    except ImportError as exc:
        logger.warning("Unable to import model clients; skipping provider patches: %s", exc)
        return
    try:
        from openjiuwen.core.foundation.llm.model_clients.responses_model_client import (
            ResponsesModelClient,
        )
    except ImportError:
        # Older core keeps the Responses builder on OpenAIModelClient itself.
        ResponsesModelClient = None

    _patch_anthropic_modelarts(AnthropicModelClient)
    _patch_openai_modelarts_tool_choice(OpenAIModelClient)
    _patch_openai_tool_call_fragments(OpenAIModelClient, openai_model_client)
    _patch_openai_litellm_agent_id(OpenAIModelClient)
    if ResponsesModelClient is not None:
        _patch_openai_litellm_agent_id(ResponsesModelClient)
    _install_stream_reuse(OpenAIModelClient)
    _PROVIDER_PATCHES_APPLIED = True
    logger.info("Provider compatibility patches applied")


__all__ = ["apply_provider_compat_patches"]

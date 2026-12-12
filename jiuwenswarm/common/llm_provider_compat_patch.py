"""Runtime compatibility fixes for provider-specific OpenAI/Anthropic dialects."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse
from weakref import WeakSet


logger = logging.getLogger("jiuwenswarm.llm_provider_compat_patch")

_MODELARTS_TOOLS_NONE_MODELS = frozenset({"qwen3-30b-a3b", "qwen3-32b"})
_MODELARTS_PANGU_MODELS = frozenset({"openpangu-2.0-pro", "openpangu-2.0-flash"})
_ANTHROPIC_PATCHED_CLASSES: WeakSet[type] = WeakSet()
_OPENAI_PATCHED_CLASSES: WeakSet[type] = WeakSet()
_PROVIDER_PATCHES_APPLIED = False

# The image modality probe asks exactly one question ("What color is this
# image?") over exactly one image block. Matching the prompt text keeps this
# patch from touching any ordinary user conversation.
_IMAGE_PROBE_PROMPT = "What color is this image? Reply with one word."
# The probe's default budget (64 tokens) exists to stop reasoning models from
# burning tokens. A model that cannot turn reasoning off needs part of the
# budget for thinking before it can name the color -- 64 tokens of forced
# reasoning truncated mid-sentence leave the answer empty and the verdict
# inconclusive. Probe requests therefore get a wider cap; the probe runs at
# most once per (endpoint, model), so the extra headroom is negligible. 256
# covers observed forced reasoning plus the one-word answer with room to spare
# (glm-5.3-flash reached the answer well inside 256); an already larger
# request budget is never narrowed.
_IMAGE_PROBE_WIDE_MAX_TOKENS = 256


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


_PARSE_CHUNK_ATTR = "_parse_stream_chunk"
_PARSE_LINE_ATTR = "_parse_gateway_stream_line"
_BUILD_PARAMS_ATTR = "_build_request_params"
_TOOL_CALL_PATCH_FLAG = "_tool_call_fragment_patch_applied"
_THINKING_PROBE_PATCH_FLAG = "_thinking_probe_patch_applied"


def _in_image_probe_scope() -> bool:
    """Return True while agent-core's internal image probe is invoking.

    Core wraps the probe call in ``LlmObservationSuppression``; an ordinary
    user request never runs under that scope. Requiring it keeps a user turn
    that happens to send the same image and question from being rewritten as
    a probe. A core without the scope API never matches, which keeps the
    patch off rather than guessing from user-controlled content.
    """
    try:
        from openjiuwen.core.foundation.llm.call_scope import (
            is_llm_observation_suppressed,
        )

        return bool(is_llm_observation_suppressed())
    except Exception:  # noqa: BLE001 - probe detection must not break requests
        return False


def _is_image_probe_messages(messages: Any) -> bool:
    """Return True when *messages* is the image modality probe request.

    The probe runs inside core's internal observation-suppression scope and
    is the only caller that sends one user message holding exactly one image
    block plus the fixed color question. Matching both the scope and the shape
    identifies the probe without letting an ordinary user turn opt in by
    copying the prompt text.
    """
    if not _in_image_probe_scope():
        return False
    if not isinstance(messages, list) or len(messages) != 1:
        return False
    message = messages[0]
    if not isinstance(message, Mapping) or message.get("role") != "user":
        return False
    content = message.get("content")
    if not isinstance(content, list) or len(content) != 2:
        return False
    first, second = content
    return (
        isinstance(first, Mapping)
        and first.get("type") == "image_url"
        and isinstance(second, Mapping)
        and second.get("type") == "text"
        and second.get("text") == _IMAGE_PROBE_PROMPT
    )


def _model_allows_reasoning_off(client: Any) -> bool:
    """Return True unless the capability table lists the model as always-thinking.

    The reasoning capability lookup (``get_reasoning_capability``) is the same
    static table the request resolver consults, so a model whose options lack
    ``off`` (e.g. glm-5.3-flash: low/high/max) is exactly one whose gateway
    rejects every thinking-disable switch. Any lookup failure keeps the
    unpatched behavior: the probe still retries once without the switches.
    """
    try:
        from openjiuwen.core.foundation.llm import get_reasoning_capability

        client_config = getattr(client, "model_client_config", None)
        provider = getattr(client_config, "client_provider", None)
        if hasattr(provider, "value"):
            provider = provider.value
        api_base = str(getattr(client_config, "api_base", "") or "")
        endpoint_profile = getattr(client_config, "endpoint_profile", None)
        if hasattr(endpoint_profile, "value"):
            endpoint_profile = endpoint_profile.value
        protocol = (
            "anthropic"
            if str(provider or "").strip().lower() == "anthropic"
            else "openai"
        )
        model_config = getattr(client, "model_config", None)
        model_name = str(getattr(model_config, "model_name", "") or "").strip()
        capability = get_reasoning_capability(
            provider=provider,
            model=model_name,
            protocol=protocol,
            api_base=api_base,
            endpoint_profile=endpoint_profile,
        )
        return "off" in (getattr(capability, "options", None) or ())
    except Exception:  # noqa: BLE001 - the probe must never fail on this check
        return True


def _strip_probe_thinking_switches(params: dict) -> dict:
    """Drop every thinking-disable control from a probe request's params.

    The switches do not only ride in ``extra_body``: a model entry configured
    with vendor extras (e.g. a vLLM-style ``enable_thinking: false`` in
    ``model_config_obj``) puts them at the top level of the params, and core's
    ``_move_openai_extra_body_extensions`` then folds them back into
    ``extra_body`` right after this patch runs -- on the first probe request
    and on core's switchless retry alike. Reuse core's own strip set
    (``RequestParameterFallback._without_disabled_thinking_params``) so the
    key list stays in sync with what core considers a disable control.
    """
    try:
        from openjiuwen.core.foundation.llm.utils.request_parameter_fallback import (
            RequestParameterFallback,
        )

        return RequestParameterFallback._without_disabled_thinking_params(params)  # pylint: disable=protected-access
    except Exception:  # noqa: BLE001 - a failed strip must never break the probe
        logger.debug("Image modality probe: falling back to manual switch strip", exc_info=True)
        cleaned = dict(params)
        for key in ("thinking", "enable_thinking", "reasoning"):
            cleaned.pop(key, None)
        extra_body = cleaned.get("extra_body")
        if isinstance(extra_body, Mapping):
            stripped = dict(extra_body)
            for key in ("thinking", "enable_thinking", "reasoning"):
                stripped.pop(key, None)
            if stripped:
                cleaned["extra_body"] = stripped
            else:
                cleaned.pop("extra_body", None)
        return cleaned


def _patch_openai_image_probe_thinking(client_class: type) -> None:
    """Keep the image modality probe off the thinking-disable failure chain.

    core's probe merges vendor thinking-disable switches into its first request
    (``_THINKING_DISABLED_EXTRA_BODY``) and retries once without them on error.
    For an always-thinking model that first request is guaranteed to fail (e.g.
    glm-5.3-flash: ``400 code 1210 该模型始终思考，不支持关闭思考``), and the retry
    shares the tiny 64-token budget: forced reasoning can spend it all
    (``finish_reason='length'``, empty content), leaving the verdict
    inconclusive and image input silently degraded to metadata-only.

    When the capability table says the model cannot turn reasoning off, the
    probe request drops the switches up front -- from ``extra_body`` and from
    the request's top level alike, so a model entry that carries vendor extras
    (e.g. a vLLM-style ``enable_thinking: false``) cannot reintroduce them
    after core's own switchless retry. Every probe request also gets the wider
    token budget: the switchless retry a strict gateway forces runs on a model
    that always thinks, so it needs room for reasoning plus the one-word
    answer; an already larger budget is never narrowed. Ordinary requests keep
    core's behavior untouched; models the table says do offer an off switch
    keep their switches, since those switches still work there.

    Scope: chat-completions requests through ``OpenAIModelClient`` only. The
    Responses transport (``api_mode=responses`` / OpenAI-account OAuth) and the
    IntelliRouter client build their request bodies elsewhere, and the
    Anthropic client does not inherit this class, so the probe keeps core's
    behavior on those paths.
    """
    if getattr(client_class, _THINKING_PROBE_PATCH_FLAG, False):
        return
    original = client_class._build_request_params  # pylint: disable=protected-access

    def _build_request_params(self, *args, **kwargs):
        params = original(self, *args, **kwargs)
        if not _is_image_probe_messages(params.get("messages")):
            return params
        if not _model_allows_reasoning_off(self):
            params = _strip_probe_thinking_switches(params)
            # The request resolver logs the switches it merged, so leave a
            # trace that the probe patch dropped them again for this model.
            logger.debug(
                "Image modality probe: model=%s has no reasoning-off option; "
                "dropped thinking-disable switches from the probe request",
                params.get("model"),
            )
        current_max_tokens = params.get("max_tokens")
        if current_max_tokens is not None:
            params["max_tokens"] = max(current_max_tokens, _IMAGE_PROBE_WIDE_MAX_TOKENS)
        return params

    # pylint: disable=protected-access
    client_class._build_request_params = (  # type: ignore[method-assign]
        _build_request_params
    )
    setattr(client_class, _THINKING_PROBE_PATCH_FLAG, True)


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

    def _parse_gateway_stream_line(line):
        return _coalesce_tool_call_fragments(original_parse_line(line))

    def _build_request_params(self, *args, **kwargs):
        params = original_build(self, *args, **kwargs)
        if isinstance(params, dict) and "messages" in params:
            params["messages"] = _drop_orphan_tool_calls(params["messages"])
        return params

    setattr(client_class, _PARSE_CHUNK_ATTR, _parse_stream_chunk)
    setattr(client_module, _PARSE_LINE_ATTR, _parse_gateway_stream_line)
    setattr(client_class, _BUILD_PARAMS_ATTR, _build_request_params)
    setattr(client_class, _TOOL_CALL_PATCH_FLAG, True)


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

    _patch_anthropic_modelarts(AnthropicModelClient)
    _patch_openai_modelarts_tool_choice(OpenAIModelClient)
    _patch_openai_image_probe_thinking(OpenAIModelClient)
    _patch_openai_tool_call_fragments(OpenAIModelClient, openai_model_client)
    _PROVIDER_PATCHES_APPLIED = True
    logger.info("Provider compatibility patches applied")


__all__ = ["apply_provider_compat_patches"]

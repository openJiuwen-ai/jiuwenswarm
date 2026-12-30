"""Model-selection compilation must translate Swarm's internal reasoning hint."""

from copy import deepcopy
from inspect import signature
from typing import Any

import httpx
import pytest
from openai.resources.chat.completions import AsyncCompletions
from openjiuwen.core.foundation.llm.model_clients.openai_model_client import OpenAIModelClient

from agent_gateway.common.model_selection import ResolvedModel, ResolvedModelGroup, ResolvedRoute
from openjiuwen.core.foundation.llm.reasoning_profiles import find_reasoning_profile

from jiuwenswarm.server.runtime.model_compiler_adapter import compile_model_selection


def _zhipu_glm53_can_disable_thinking() -> bool:
    """GLM-5.3 on Zhipu always thinks once its profile drops the off option."""
    profile = find_reasoning_profile("zhipu", "GLM-5.3")
    options = () if profile is None else profile.capability.options
    return "off" in options


def _model(request_defaults: dict[str, Any]) -> ResolvedModel:
    return ResolvedModel(
        model_id="mdl_glm",
        source="defaults",
        model_name="GLM-5.3",
        provider="OpenAI",
        api_base="https://example.com/v1",
        api_key="test-key",
        endpoint_profile="zhipu",
        request_defaults=request_defaults,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_evaluation_primes_shared_client_without_http(monkeypatch, enabled):
    from jiuwenswarm.common.model_routing_registry import ModelSelectionResolver
    from jiuwenswarm.server.runtime.model_compiler_adapter import (
        build_model_from_selection,
        prime_evaluation_model_client,
    )

    resolved = _model({})
    monkeypatch.setenv("JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY", "1" if enabled else "0")
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)
    monkeypatch.setattr(ModelSelectionResolver, "resolve", lambda *_args: resolved)
    await OpenAIModelClient.aclose()

    async def reject_http(*_args, **_kwargs):
        pytest.fail("Transport warmup must not send an HTTP request")

    monkeypatch.setattr(httpx.AsyncClient, "send", reject_http)
    try:
        prime_evaluation_model_client()
        cache = OpenAIModelClient._client_cache
        if hasattr(cache, "snapshot"):
            cache = cache.snapshot()
        assert len(cache) == int(enabled)
        if enabled:
            model = build_model_from_selection(resolved)
            assert model._client._create_async_openai_client() is next(iter(cache.values()))
    finally:
        await OpenAIModelClient.aclose()


@pytest.mark.parametrize(
    "level,expected",
    [("high", {"mode": "enabled", "effort": "high"}), ("off", {"mode": "disabled"}),
     (False, {"mode": "disabled"}), ("", None)],
)
@pytest.mark.parametrize("selection_type", ["model", "model_group"])
def test_compiled_reasoning_reaches_sdk_as_provider_controls(
    level: str | bool,
    expected: dict[str, str] | None,
    selection_type: str,
) -> None:
    resolved = _model({"reasoning_level": level, "temperature": 0.7, "context_window": 200000})
    if selection_type == "model_group":
        resolved = ResolvedModelGroup(
            model_group_id="mgp_glm",
            routes=[ResolvedRoute(route_id="primary", model=resolved)],
        )
    before = resolved.model_dump()

    compiled = compile_model_selection(resolved)
    request = compiled.model_request_config.model_dump(exclude_none=True)

    assert "reasoning_level" not in request
    assert request.get("reasoning") == expected
    assert request["temperature"] == 0.7
    assert request["context_window"] == 200000
    assert resolved.model_dump() == before

    client = OpenAIModelClient(compiled.model_request_config, compiled.model_client_config)
    params = client._build_request_params(
        messages=[{"role": "user", "content": "Hi"}],
        tools=None,
        temperature=None,
        top_p=None,
        model=None,
        stop=None,
        max_tokens=None,
        stream=True,
    )
    # Validate against the real SDK signature without sending a model request.
    signature(AsyncCompletions.create).bind(None, **params)
    assert "reasoning_level" not in params
    if expected is None:
        return
    extra_body = params.get("extra_body") or {}
    if expected["mode"] == "disabled" and not _zhipu_glm53_can_disable_thinking():
        assert "thinking" not in extra_body
    else:
        expected_type = "disabled" if expected["mode"] == "disabled" else "enabled"
        assert extra_body["thinking"]["type"] == expected_type


@pytest.mark.parametrize("routed", [False, True])
@pytest.mark.parametrize("override", [{}, {"reasoning_level": "off"}])
def test_group_reasoning_overrides_are_normalized_before_core_merges(
    routed: bool,
    override: dict[str, str],
) -> None:
    resolved = ResolvedModelGroup(
        model_group_id="mgp_glm",
        routes=[ResolvedRoute(
            route_id="primary",
            model=_model({"reasoning_level": "off", "temperature": 0.7}),
            request_overrides=override,
        )],
        request_config={"reasoning_level": "high", "temperature": 0.5},
        routing={"strategy": "ordered-failover"} if routed else {},
    )
    before = deepcopy(resolved.model_dump())

    compiled = compile_model_selection(resolved)

    if routed:
        deployments = compiled.model_client_config.intelli_router.deployments
        request = deployments[0].request_defaults
        if override and not _zhipu_glm53_can_disable_thinking():
            assert "thinking" not in request
        else:
            expected_type = "disabled" if override else "enabled"
            assert request["thinking"]["type"] == expected_type
        assert "reasoning" not in request
    else:
        request = compiled.model_request_config.model_dump(exclude_none=True)
        assert request["reasoning"]["mode"] == ("disabled" if override else "enabled")
    assert "reasoning_level" not in request
    assert request["temperature"] == 0.5
    assert resolved.model_dump() == before

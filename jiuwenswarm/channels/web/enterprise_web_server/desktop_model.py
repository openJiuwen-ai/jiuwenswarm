"""Use the signed-in user's authorized enterprise Agent model for desktop chat completions (E14)."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from urllib.parse import urljoin, urlsplit

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse


def desktop_model_id(entity: dict) -> str:
    name = str(entity.get("model_id") or "").strip()
    alias = str(entity.get("template_name") or "")
    return "mdl_desktop_" + hashlib.sha256((name + "\0" + alias).encode()).hexdigest()


async def resolve_model(context: dict, requested: str = "") -> dict:
    from jiuwenswarm.enterprise.config.effective import load_effective_enterprise_config
    from jiuwenswarm.enterprise.config.effective.apply_models import (
        apply_enterprise_models_to_config,
        model_entity_to_config_entry,
    )
    from jiuwenswarm.enterprise.config.effective.loader import invalidate_enterprise_config_caches

    routing = {key: context[key] for key in ("group_id", "bot_id", "user_id")}
    request = SimpleNamespace(metadata={"routing": routing})
    try:
        invalidate_enterprise_config_caches()
        policy = await load_effective_enterprise_config(request, ["default_model"])
        if requested and requested != "enterprise-default":
            choices = policy.models.get("default_model", []) if policy else []
            matches = [
                item
                for item in choices
                if item.get("enabled", True)
                and item.get("model_id")
                and desktop_model_id(item) == requested
            ]
            if len(matches) != 1:
                raise HTTPException(400, "Requested enterprise model is unavailable")
            entry = model_entity_to_config_entry(matches[0])
        else:
            config, _ = apply_enterprise_models_to_config({}, policy) if policy else ({}, False)
            entry = config.get("models", {}).get("default", {})
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "Enterprise model configuration unavailable") from exc

    client = entry.get("model_client_config", {})
    if not client.get("model_name") or not client.get("api_base"):
        raise HTTPException(503, "No authorized default model assigned to this assistant")
    if client.get("client_provider", "").lower() not in {
        "openai",
        "openai_compatible",
        "openai-compatible",
    }:
        raise HTTPException(503, "Enterprise desktop completions require an OpenAI-compatible model")
    return entry


async def complete(
    request: Request,
    context: dict,
    *,
    allow_selection: bool = False,
    client: httpx.AsyncClient | None = None,
) -> StreamingResponse:
    try:
        data = await request.json()
    except ValueError as exc:
        raise HTTPException(400, "Invalid model completion payload") from exc
    if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
        raise HTTPException(400, "Missing messages array")
    requested = data.get("model", "") if allow_selection else ""
    if not isinstance(requested, str):
        raise HTTPException(400, "Invalid model parameter")
    entry = await resolve_model(context, requested)
    model = entry["model_client_config"]
    base = model["api_base"].rstrip("/")
    if urlsplit(base).scheme not in {"http", "https"}:
        raise HTTPException(503, "Invalid enterprise model endpoint")

    fields = (
        "messages",
        "stream",
        "stream_options",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "response_format",
        "stop",
        "max_tokens",
        "max_completion_tokens",
        "temperature",
        "top_p",
        "frequency_penalty",
        "presence_penalty",
        "reasoning_effort",
    )
    payload = {name: data[name] for name in fields if name in data}
    params = entry.get("model_config_obj") or {}
    for name in ("temperature", "top_p", "max_tokens", "frequency_penalty", "presence_penalty"):
        if params.get(name) is not None:
            payload[name] = params[name]
    payload["model"] = model["model_name"]
    headers = httpx.Headers(model.get("custom_headers") or {})
    if model.get("api_key"):
        headers["Authorization"] = "Bearer " + model["api_key"]
    http_client = client if client is not None else request.app.state.upstream
    req = http_client.build_request(
        "POST",
        urljoin(f"{base}/", "chat/completions"),
        headers=headers,
        json=payload,
        timeout=httpx.Timeout(float(model.get("timeout") or 180), connect=10),
    )
    try:
        response = await http_client.send(req, stream=True)
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Enterprise model service connection failed") from exc
    if not response.is_success:
        await response.aclose()
        status = response.status_code if response.status_code in {400, 413, 429, 503} else 502
        raise HTTPException(status, f"Enterprise model request failed (HTTP {response.status_code})")

    async def chunks():
        try:
            async for chunk in response.aiter_bytes():
                yield chunk
        finally:
            await response.aclose()

    return StreamingResponse(
        chunks(),
        headers={
            "Content-Type": response.headers.get("content-type", "application/json"),
            "Cache-Control": "no-store",
        },
    )

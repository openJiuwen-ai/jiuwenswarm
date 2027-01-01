"""Relay's product depths are separate from the generic reasoning_level hint."""

from __future__ import annotations

import re
from copy import deepcopy
from urllib.parse import urlsplit

from jiuwenswarm.common.reasoning_config import normalize_reasoning_level

_DEEPSEEK = frozenset({
    "deepseek-v4-pro", "deepseek-v4-flash", "deepseek-v4-flash-0731",
    "deepseek-v4.1-flash", "deepseek-v4.1-flash-1017",
})
_EFFORT = {"default": "low", "off": "low", "low": "low", "medium": "high", "on": "high", "high": "max"}
_GLM53 = re.compile(r"(?:^|[^a-z0-9])glm[-_]?5\.3(?:$|[^0-9.])")
_KIMI = re.compile(r"(?:^|[^a-z0-9])kimi[-_]?k3(?:$|[^0-9])")
_TOGGLE = re.compile(r"(?:^|[^a-z0-9])(?:glm[-_]?5(?:\.[12])?(?:$|[^0-9.])|deepseek)")


def relay_fields(name, provider, endpoint, source, *, depth=None):
    """Return only the reasoning fields owned by relay_v1. None preserves develop."""
    name = name.strip().lower()
    if str(getattr(provider, "value", provider)).lower() not in {"openai", "deepseek", "dashscope"}:
        return None
    body = source.get("extra_body") or {}
    switch = body.get("thinking") if isinstance(body, dict) else None
    explicit = switch.get("type") if isinstance(switch, dict) else None
    effort = source.get("reasoning_effort")
    level = normalize_reasoning_level(source.get("reasoning_level"))
    if depth is None:
        depth = source.get("thinking", "default")
    if not isinstance(depth, str) or depth not in _EFFORT:
        return None
    if not isinstance(body, dict) or "enable_thinking" in body:
        return None
    if not (_GLM53.search(name) or _KIMI.search(name) or _TOGGLE.search(name)):
        return None
    if explicit == "disabled":
        return {"extra_body": {"thinking": {"type": "disabled"}}}
    if name in _DEEPSEEK and level in {"off", "on", "low", "medium", "high"} and not explicit:
        try:
            url = urlsplit(endpoint or "")
        except ValueError:
            return None
        enabled = level != "off"
        if url.hostname == "api.deepseek.com":
            extra = {"thinking": {"type": "enabled" if enabled else "disabled"}}
        elif (url.hostname == "dashscope.aliyuncs.com"
              and url.path.split("/")[1:2] == ["compatible-mode"]):
            extra = {"enable_thinking": enabled}
        else:
            return None
        return {"extra_body": extra, **({"reasoning_effort": effort or "high"} if enabled else {})}
    has_wire_controls = explicit or effort
    if level and not has_wire_controls and depth == "default":
        return None
    if _GLM53.search(name) or _KIMI.search(name):
        fields = {"reasoning_effort": effort or _EFFORT[depth]}
        if _GLM53.search(name):
            fields["extra_body"] = {"thinking": {"type": "enabled"}}
        return fields
    if not _TOGGLE.search(name) or (depth == "default" and not explicit):
        return None
    enabled = explicit == "enabled" or depth != "off"
    fields = {"extra_body": {"thinking": {"type": "enabled" if enabled else "disabled"}}}
    if enabled and (effort or depth in {"low", "high"}):
        fields["reasoning_effort"] = effort or depth
    return fields


def adapt_model(model, source, depth=None):
    """Rebuild the private request config, leaving the factory's cached client intact."""
    from jiuwenswarm.server.runtime.model_transport import build_runtime_model

    client = model.model_client_config
    original = model.model_config
    fields = relay_fields(original.model_name, client.client_provider, getattr(client, "api_base", None),
                          source, depth=depth)
    if fields is None:
        return model
    body = deepcopy(getattr(original, "extra_body", None) or {})
    for key in ("thinking", "enable_thinking", "reasoning_effort"):
        body.pop(key, None)
    body.update(fields.get("extra_body", {}))
    config = original.model_copy(update={"reasoning": None}, deep=True)
    for key in ("reasoning_effort", "extra_body", "thinking", "reasoning_level"):
        (config.model_extra or {}).pop(key, None)
    config.extra_body = body or None
    if "reasoning_effort" in fields:
        config.reasoning_effort = fields["reasoning_effort"]
    return build_runtime_model(config, client.model_copy(deep=True))

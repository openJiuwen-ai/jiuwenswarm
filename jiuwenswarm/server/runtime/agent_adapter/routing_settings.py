"""Relay passes a concrete baseline even for Auto. Never infer a gear from its name."""

import os

from jiuwenswarm.common.kv_cache_affinity_config import parse_bool


def routing_enabled(config):
    value = os.getenv("JIUWENSWARM_MODEL_ROUTING_ENABLED", "").strip()
    settings = config.get("model_routing")
    default = settings.get("enabled", False) if isinstance(settings, dict) else False
    return parse_bool(value or default)


def allow_routing(config, params):
    return isinstance(params, dict) and params.get("enable_routing") is True and routing_enabled(config)


def relay_thinking(config):
    settings = config.get("thinking")
    return isinstance(settings, dict) and settings.get("compat_profile") == "relay_v1"

# coding: utf-8
"""Omit sampling parameters for Kimi requests at the OpenAI client boundary."""

from __future__ import annotations

from typing import Any

from jiuwenswarm.common.reasoning_config import is_kimi_sampling_target

_PATCH_FLAG = "_kimi_sampling_omission_patch_applied"


def omit_kimi_sampling_params(params: dict[str, Any], api_base: str | None) -> None:
    """Drop temperature/top_p from a Kimi request payload in place."""
    if not isinstance(params, dict):
        return
    model_name = str(params.get("model") or "")
    if not is_kimi_sampling_target(api_base, model_name):
        return
    params.pop("temperature", None)
    params.pop("top_p", None)


def install_kimi_sampling_omission_patch() -> None:
    """Patch OpenAIModelClient once per process to omit Kimi sampling params."""
    try:
        from openjiuwen.core.foundation.llm.model_clients.openai_model_client import (
            OpenAIModelClient,
        )
    except Exception:
        return
    if getattr(OpenAIModelClient, _PATCH_FLAG, False):
        return
    original = OpenAIModelClient._build_request_params

    def _build_request_params(self, *args, **kwargs):
        params = original(self, *args, **kwargs)
        config = getattr(self, "model_client_config", None)
        api_base = getattr(config, "api_base", "") or getattr(
            config, "base_url", ""
        )
        omit_kimi_sampling_params(params, api_base)
        return params

    OpenAIModelClient._build_request_params = _build_request_params
    setattr(OpenAIModelClient, _PATCH_FLAG, True)


__all__ = ["install_kimi_sampling_omission_patch", "omit_kimi_sampling_params"]

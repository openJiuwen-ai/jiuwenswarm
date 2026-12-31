# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Cached MaaS model credential snapshot refresh (scheduled-task 401 root fix).

A model object caches the tip ``default_headers`` Authorization into
``custom_headers`` when it is built. Long-lived adapters (scheduled tasks) can
outlive cloud credential rotation, so the request path re-points that snapshot
at the live tenant tip before running.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from openjiuwen.core.foundation.llm import ModelRequestConfig
from openjiuwen.core.foundation.llm.model_clients import openai_model_client as oai
from openjiuwen.core.foundation.llm.schema.config import ModelClientConfig

from jiuwenswarm.llm_sse_patch import (
    _HUAWEI_MAAS_PLACEHOLDER_API_KEY,
    apply_openai_auth_header_patch,
)
from jiuwenswarm.server.runtime.agent_adapter.deep import model_factory as mf

_MAAS_BASE = (
    "https://modelgw-0009.officeace.cn-southwest-2."
    "huaweicloud-agentarts.com/v2"
)


def _maas_model(
    api_key: str,
    headers: dict[str, Any] | None,
    *,
    api_base: str = "https://example.invalid/v1",
    client: Any = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        model_client_config=SimpleNamespace(
            api_key=api_key,
            api_base=api_base,
            custom_headers=headers,
        ),
        model_config=SimpleNamespace(model_name="deepseek-v4.1-flash-1017"),
        _client=client,
    )


def test_refresh_model_credential_snapshot_updates_stale_maas_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A model built before credential rotation must use the live tip auth."""
    from jiuwenswarm.common import local_env_config as env_cfg

    monkeypatch.setattr(
        env_cfg,
        "read_default_headers",
        lambda: {
            "Authorization": "Basic live",
            "X-Request-Source": "scheduletask",
        },
    )
    model = _maas_model(
        _HUAWEI_MAAS_PLACEHOLDER_API_KEY,
        {"authorization": "Basic stale", "X-Request-Source": "scheduletask"},
    )

    updated = mf.refresh_model_credential_snapshot(
        [model], service_id="svc", agent_id="agent"
    )

    assert updated == 1
    headers = model.model_client_config.custom_headers
    # Case-insensitive replace: no duplicate stale Authorization remains.
    assert headers == {
        "authorization": "Basic live",
        "X-Request-Source": "scheduletask",
    }


def test_refresh_model_credential_snapshot_updates_base_and_reasoning_variant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.common import local_env_config as env_cfg

    monkeypatch.setattr(
        env_cfg, "read_default_headers", lambda: {"Authorization": "Basic live"}
    )
    base = _maas_model(
        _HUAWEI_MAAS_PLACEHOLDER_API_KEY, {"Authorization": "Basic stale"}
    )
    variant = _maas_model(
        _HUAWEI_MAAS_PLACEHOLDER_API_KEY, {"Authorization": "Basic stale"}
    )

    updated = mf.refresh_model_credential_snapshot(
        [base, variant], service_id="svc", agent_id="agent"
    )

    assert updated == 2
    assert base.model_client_config.custom_headers["Authorization"] == "Basic live"
    assert variant.model_client_config.custom_headers["Authorization"] == "Basic live"


def test_refresh_model_credential_snapshot_noop_when_same(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.common import local_env_config as env_cfg

    monkeypatch.setattr(
        env_cfg, "read_default_headers", lambda: {"Authorization": "Basic same"}
    )
    model = _maas_model(
        _HUAWEI_MAAS_PLACEHOLDER_API_KEY, {"Authorization": "Basic same"}
    )

    assert mf.refresh_model_credential_snapshot([model]) == 0


def test_refresh_model_credential_snapshot_skips_non_maas_third_party_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit third-party keys on non-MaaS endpoints must never be replaced."""
    from jiuwenswarm.common import local_env_config as env_cfg

    monkeypatch.setattr(
        env_cfg, "read_default_headers", lambda: {"Authorization": "Basic overlay"}
    )
    model = _maas_model(
        "sk-third-party",
        {"Authorization": "Bearer sk-third-party"},
        api_base="https://api.openai.com/v1",
    )

    assert mf.refresh_model_credential_snapshot([model]) == 0
    assert (
        model.model_client_config.custom_headers["Authorization"]
        == "Bearer sk-third-party"
    )


def test_refresh_model_credential_snapshot_updates_maas_with_real_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The build path merges tip auth for MaaS bases even with a real api_key."""
    from jiuwenswarm.common import local_env_config as env_cfg

    monkeypatch.setattr(
        env_cfg, "read_default_headers", lambda: {"Authorization": "Basic live"}
    )
    model = _maas_model(
        "real-backfilled-key",
        {"Authorization": "Basic stale"},
        api_base=_MAAS_BASE,
    )

    assert mf.refresh_model_credential_snapshot([model]) == 1
    assert (
        model.model_client_config.custom_headers["Authorization"] == "Basic live"
    )


def test_refresh_model_credential_snapshot_noop_without_live_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.common import local_env_config as env_cfg

    monkeypatch.setattr(env_cfg, "read_default_headers", dict)
    model = _maas_model(
        _HUAWEI_MAAS_PLACEHOLDER_API_KEY, {"Authorization": "Basic stale"}
    )

    assert mf.refresh_model_credential_snapshot([model]) == 0
    assert (
        model.model_client_config.custom_headers["Authorization"] == "Basic stale"
    )


def test_refresh_model_credential_snapshot_updates_cached_client_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The cached OpenAIModelClient must not keep sending its build-time auth.

    ``OpenAIModelClient.__init__`` snapshots ``custom_headers`` into
    ``_base_headers``; ``_build_request_headers`` turns that snapshot into
    request-level extra_headers, which override the per-call default_headers
    injected by llm_sse_patch. Refresh must update both layers.
    """
    from jiuwenswarm.common import local_env_config as env_cfg

    apply_openai_auth_header_patch()
    monkeypatch.setattr(
        env_cfg, "read_default_headers", lambda: {"Authorization": "Basic live"}
    )
    config = ModelClientConfig(
        api_key="huawei-maas-session",
        api_base="https://example.invalid/v1",
        client_provider="OpenAI",
        use_shared_llm_http_client=True,
        custom_headers={"Authorization": "Basic stale"},
    )
    client = oai.OpenAIModelClient(ModelRequestConfig(), config)
    # Populate the process-wide AsyncOpenAI cache before the refresh.
    before = client._create_async_openai_client()
    assert before._custom_headers.get("Authorization") == "Basic stale"
    model = _maas_model(
        _HUAWEI_MAAS_PLACEHOLDER_API_KEY,
        config.custom_headers,
        client=client,
    )

    assert mf.refresh_model_credential_snapshot([model]) == 1

    assert client._base_headers["Authorization"] == "Basic live"
    assert (
        client._build_request_headers(client._base_headers, None)["Authorization"]
        == "Basic live"
    )
    after = client._create_async_openai_client()
    try:
        assert after._custom_headers.get("Authorization") == "Basic live"
    finally:
        cache_key = oai.OpenAIModelClient.connection_key(config)
        cached = oai.OpenAIModelClient._client_cache.pop(cache_key, None)
        if cached is not None:
            asyncio.run(cached.close())


def test_refresh_model_credential_snapshot_logs_fingerprints_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.common import local_env_config as env_cfg

    monkeypatch.setattr(
        env_cfg, "read_default_headers", lambda: {"Authorization": "Basic LIVE-SECRET"}
    )
    recorded: list[str] = []

    class _RecordingLogger:
        def info(self, fmt: str, *args: Any, **kwargs: Any) -> None:
            recorded.append(fmt % args)

        def warning(self, fmt: str, *args: Any, **kwargs: Any) -> None:
            recorded.append(fmt % args)

        def debug(self, *args: Any, **kwargs: Any) -> None:
            return None

    monkeypatch.setattr(mf, "logger", _RecordingLogger())
    model = _maas_model(
        _HUAWEI_MAAS_PLACEHOLDER_API_KEY, {"Authorization": "Basic STALE-SECRET"}
    )

    assert mf.refresh_model_credential_snapshot([model]) == 1

    text = "\n".join(recorded)
    assert f"snapshot_fp={mf._credential_fingerprint('Basic STALE-SECRET')}" in text
    assert f"live_fp={mf._credential_fingerprint('Basic LIVE-SECRET')}" in text
    assert "STALE-SECRET" not in text
    assert "LIVE-SECRET" not in text

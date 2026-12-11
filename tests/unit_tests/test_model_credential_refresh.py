# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Cached MaaS model credential snapshot refresh (scheduled-task 401 root fix).

A model object caches the tip ``default_headers`` Authorization into
``custom_headers`` when it is built. Long-lived adapters (scheduled tasks) can
outlive cloud credential rotation, so the request path re-points that snapshot
at the live tenant tip before running.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from jiuwenswarm.llm_sse_patch import _HUAWEI_MAAS_PLACEHOLDER_API_KEY
from jiuwenswarm.server.runtime.agent_adapter.deep import model_factory as mf


def _maas_model(api_key: str, headers: dict[str, Any] | None) -> SimpleNamespace:
    return SimpleNamespace(
        model_client_config=SimpleNamespace(
            api_key=api_key,
            custom_headers=headers,
        ),
        model_config=SimpleNamespace(model_name="deepseek-v4.1-flash-1017"),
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


def test_refresh_model_credential_snapshot_skips_non_placeholder_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit third-party keys must never be replaced by the tenant tip."""
    from jiuwenswarm.common import local_env_config as env_cfg

    monkeypatch.setattr(
        env_cfg, "read_default_headers", lambda: {"Authorization": "Basic overlay"}
    )
    model = _maas_model("sk-third-party", {"Authorization": "Bearer sk-third-party"})

    assert mf.refresh_model_credential_snapshot([model]) == 0
    assert (
        model.model_client_config.custom_headers["Authorization"]
        == "Bearer sk-third-party"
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

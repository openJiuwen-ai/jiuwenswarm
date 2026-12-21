# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Work circuit breaker config source: session snapshot vs yaml vs code defaults."""

from __future__ import annotations

import copy

from jiuwenswarm.enterprise.config.effective.circuit_breaker_config import (
    resolve_circuit_breaker_cfg,
)
from jiuwenswarm.enterprise.config.config_provider import ConfigSource
from jiuwenswarm.enterprise.config.effective.execution_guard_body import (
    DEFAULT_EXECUTION_GUARD_BODY,
)


def _yaml_enabled_breaker() -> dict:
    return {
        "execution_guard": {
            "circuit_breaker": {
                "enabled": True,
                "warning_threshold": 3,
                "critical_threshold": 4,
                "global_breaker_threshold": 5,
                "unknown_tool_threshold": 6,
            }
        }
    }


def _snapshot_enabled_breaker(*, global_threshold: int = 2) -> dict:
    body = copy.deepcopy(DEFAULT_EXECUTION_GUARD_BODY)
    body["circuit_breaker"]["enabled"] = True
    body["circuit_breaker"]["global_breaker_threshold"] = global_threshold
    return {"execution_guard": body}


def test_enterprise_uses_session_snapshot_not_yaml() -> None:
    yaml_hits: list[str] = []

    def _forbid_yaml():
        yaml_hits.append("get_config")
        return _yaml_enabled_breaker()

    cfg = resolve_circuit_breaker_cfg(
        _snapshot_enabled_breaker(global_threshold=2),
        get_config_fn=_forbid_yaml,
        resolve_source_fn=lambda: ConfigSource.ENTERPRISE,
    )
    assert cfg["enabled"] is True
    assert cfg["global_breaker_threshold"] == 2
    assert yaml_hits == []


def test_enterprise_without_snapshot_uses_code_defaults_not_yaml() -> None:
    yaml_hits: list[str] = []

    def _yaml_would_enable():
        yaml_hits.append("get_config")
        return _yaml_enabled_breaker()

    cfg = resolve_circuit_breaker_cfg(
        get_config_fn=_yaml_would_enable,
        resolve_source_fn=lambda: ConfigSource.ENTERPRISE,
    )
    assert cfg == DEFAULT_EXECUTION_GUARD_BODY["circuit_breaker"]
    assert cfg["enabled"] is False
    assert yaml_hits == []


def test_enterprise_cache_beats_yaml() -> None:
    cfg = resolve_circuit_breaker_cfg(
        config_cache=_snapshot_enabled_breaker(global_threshold=7),
        get_config_fn=_yaml_enabled_breaker,
        resolve_source_fn=lambda: ConfigSource.ENTERPRISE,
    )
    assert cfg["enabled"] is True
    assert cfg["global_breaker_threshold"] == 7


def test_enterprise_snapshot_without_breaker_section_uses_code_defaults() -> None:
    yaml_hits: list[str] = []

    def _forbid_yaml():
        yaml_hits.append("get_config")
        return _yaml_enabled_breaker()

    cfg = resolve_circuit_breaker_cfg(
        {"execution_guard": {"model_anomaly_detection_rail": {"enabled": True}}},
        get_config_fn=_forbid_yaml,
        resolve_source_fn=lambda: ConfigSource.ENTERPRISE,
    )
    assert cfg == DEFAULT_EXECUTION_GUARD_BODY["circuit_breaker"]
    assert yaml_hits == []


def test_personal_falls_back_to_yaml_when_no_snapshot() -> None:
    cfg = resolve_circuit_breaker_cfg(
        get_config_fn=_yaml_enabled_breaker,
        resolve_source_fn=lambda: ConfigSource.YAML,
    )
    assert cfg["enabled"] is True
    assert cfg["global_breaker_threshold"] == 5
    assert cfg["warning_threshold"] == 3


def test_personal_session_snapshot_overrides_yaml() -> None:
    cfg = resolve_circuit_breaker_cfg(
        _snapshot_enabled_breaker(global_threshold=2),
        get_config_fn=_yaml_enabled_breaker,
        resolve_source_fn=lambda: ConfigSource.YAML,
    )
    assert cfg["enabled"] is True
    assert cfg["global_breaker_threshold"] == 2


def test_personal_snapshot_without_breaker_section_falls_back_to_yaml() -> None:
    cfg = resolve_circuit_breaker_cfg(
        {"execution_guard": {"model_anomaly_detection_rail": {"enabled": True}}},
        get_config_fn=_yaml_enabled_breaker,
        resolve_source_fn=lambda: ConfigSource.YAML,
    )
    assert cfg["enabled"] is True
    assert cfg["global_breaker_threshold"] == 5
    assert cfg["warning_threshold"] == 3

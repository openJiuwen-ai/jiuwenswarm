# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Telemetry logs config mapping on the host observability_runtime."""

from __future__ import annotations

import pytest

from jiuwenswarm.agents.harness.observability_runtime import (
    _build_telemetry_logs_config,
    _resolve_telemetry_logs_dir,
)


class _StubTelemetryLogsConfig:
    """Accept the SDK config shape without importing the SDK surface."""

    def __init__(self, *, enabled, exporter, endpoint, logs_dir, file_retention_days):
        self.enabled = enabled
        self.exporter = exporter
        self.endpoint = endpoint
        self.logs_dir = logs_dir
        self.file_retention_days = file_retention_days


@pytest.fixture(autouse=True)
def _stub_sdk_config(monkeypatch):
    """Redirect the SDK import to a stub so tests run on any openjiuwen pin."""
    import builtins

    original_import = builtins.__import__

    def _import(name, *args, **kwargs):
        if name == "openjiuwen.extensions.observability.config":
            class _Module:
                TelemetryLogsConfig = _StubTelemetryLogsConfig

            return _Module
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _import)


def test_section_maps_all_knobs() -> None:
    config = {
        "telemetry_logs": {
            "enabled": True,
            "exporter": "file",
            "endpoint": "http://collector:4317",
            "logs_dir": "relative-logs",
            "file_retention_days": 14,
        },
    }
    mapped = _build_telemetry_logs_config(config, fallback_endpoint="http://trace:4317")
    assert mapped.enabled is True
    assert mapped.exporter == "file"
    assert mapped.endpoint == "http://collector:4317"
    assert mapped.file_retention_days == 14


def test_empty_strings_fall_back_like_unset() -> None:
    """Host convention: an empty string means inherit, same as a missing key."""
    config = {
        "telemetry_logs": {
            "enabled": True,
            "exporter": "",
            "endpoint": "",
            "file_retention_days": "",
        },
    }
    mapped = _build_telemetry_logs_config(config, fallback_endpoint="http://trace:4317")
    assert mapped.exporter == "otlp_grpc"
    assert mapped.endpoint == "http://trace:4317"
    assert mapped.file_retention_days == 7


def test_explicit_zero_retention_is_preserved() -> None:
    """An explicit ``0`` means "pruning disabled" in the SDK and must
    survive the mapping - only missing/None/empty fall back to 7."""
    for value in (0, "0"):
        config = {"telemetry_logs": {"enabled": True, "file_retention_days": value}}
        mapped = _build_telemetry_logs_config(config, fallback_endpoint="http://trace:4317")
        assert mapped.file_retention_days == 0

    for absent in (None, ""):
        config = {"telemetry_logs": {"enabled": True, "file_retention_days": absent}}
        mapped = _build_telemetry_logs_config(config, fallback_endpoint="http://trace:4317")
        assert mapped.file_retention_days == 7

    config = {"telemetry_logs": {"enabled": True}}
    mapped = _build_telemetry_logs_config(config, fallback_endpoint="http://trace:4317")
    assert mapped.file_retention_days == 7


def test_endpoint_falls_back_to_trace_endpoint() -> None:
    config = {"telemetry_logs": {"enabled": True}}
    mapped = _build_telemetry_logs_config(config, fallback_endpoint="http://trace:4317")
    assert mapped.endpoint == "http://trace:4317"
    assert mapped.exporter == "otlp_grpc"
    assert mapped.enabled is True


def test_non_mapping_section_is_ignored() -> None:
    mapped = _build_telemetry_logs_config(
        {"telemetry_logs": "oops"},
        fallback_endpoint="http://trace:4317",
    )
    assert mapped is None


def test_missing_section_yields_disabled_defaults() -> None:
    """A missing or empty section maps to the SDK defaults with logs off."""
    for config in ({}, {"telemetry_logs": {}}):
        mapped = _build_telemetry_logs_config(config, fallback_endpoint="http://trace:4317")
        assert mapped is not None
        assert mapped.enabled is False
        assert mapped.exporter == "otlp_grpc"
        assert mapped.endpoint == "http://trace:4317"


def test_resolve_logs_dir_defaults_to_trace_nested(monkeypatch, tmp_path) -> None:
    """Default nests under the trace dir: telemetry records are
    observability data riding the trace store's storage."""
    from jiuwenswarm.common import paths as paths_module

    monkeypatch.setattr(paths_module, "get_user_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(paths_module, "get_trace_dir", lambda: tmp_path / ".trace")
    assert _resolve_telemetry_logs_dir(None) == str(tmp_path / ".trace" / ".telemetry-logs")
    assert _resolve_telemetry_logs_dir("") == str(tmp_path / ".trace" / ".telemetry-logs")


def test_resolve_logs_dir_relative_joins_workspace(monkeypatch, tmp_path) -> None:
    from jiuwenswarm.common import paths as paths_module

    monkeypatch.setattr(paths_module, "get_user_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(paths_module, "get_profile_data_dir", lambda: tmp_path / "profile")
    assert _resolve_telemetry_logs_dir("tl-sub") == str(tmp_path / "tl-sub")
    assert _resolve_telemetry_logs_dir("./tl-sub") == str(tmp_path / "tl-sub")


def test_resolve_logs_dir_absolute_passthrough(tmp_path) -> None:
    absolute = tmp_path / "anywhere" / "logs"
    assert _resolve_telemetry_logs_dir(str(absolute)) == str(absolute)

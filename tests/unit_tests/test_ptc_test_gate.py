# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for the opt-in PTC unit-test collection gate."""

from __future__ import annotations

from tests._support.ptc_test_gate import ptc_tests_enabled


def test_ptc_test_gate_requires_explicit_environment_switch(monkeypatch):
    monkeypatch.delenv("JIUWENSWARM_PTC_ENABLED", raising=False)
    assert ptc_tests_enabled() is False

    for value in ("", "0", "false", "no", "off"):
        monkeypatch.setenv("JIUWENSWARM_PTC_ENABLED", value)
        assert ptc_tests_enabled() is False

    for value in ("1", "true", "yes", "on"):
        monkeypatch.setenv("JIUWENSWARM_PTC_ENABLED", value)
        assert ptc_tests_enabled() is True


def test_ptc_package_import_survives_old_gateway_when_feature_is_off(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_PTC_ENABLED", "false")

    from jiuwenswarm.agents.harness.ptc.config import load_ptc_config

    assert load_ptc_config({}).enabled is False


def test_ptc_gate_fails_closed_when_gateway_capability_is_missing(monkeypatch):
    from jiuwenswarm.agents.harness.ptc import config

    monkeypatch.setattr(config, "PTC_GATEWAY_SUPPORTED", False)

    assert config.validate_ptc_request_gate(
        "ptc.work.normal",
        {"ptc": {"enabled": True}, "permissions": {"enabled": False}},
    ) == (
        config.PTC_GATEWAY_UNAVAILABLE,
        "PTC mode is unavailable until the gateway PTC capability is installed.",
    )

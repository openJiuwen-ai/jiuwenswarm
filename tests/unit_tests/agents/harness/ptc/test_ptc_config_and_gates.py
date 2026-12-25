# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for PTC config, entry gates, and AgentManager routing (I-02 / PTC-V-01, V-02, V-07)."""

from __future__ import annotations

import sys

import pytest

from tests._support.ptc_test_gate import ptc_tests_enabled

from jiuwenswarm.agents.harness.ptc.config import PTC_GATEWAY_SUPPORTED

if not ptc_tests_enabled() or not PTC_GATEWAY_SUPPORTED:
    pytest.skip(
        "PTC unit tests require JIUWENSWARM_PTC_ENABLED=true and gateway PTC support",
        allow_module_level=True,
    )

pytestmark = pytest.mark.ptc

from jiuwenswarm.agents.harness.ptc.config import (
    PTC_ENABLED_ENV_VAR,
    PTC_STORE_ENABLED_ENV_VAR,
    PTC_DEFAULT_ENABLED,
    PTC_MODE_DISABLED,
    PTC_REQUIRES_FULL_ACCESS,
    PTCConfig,
    is_ptc_enabled,
    is_ptc_permission_satisfied,
    load_ptc_config,
    validate_ptc_request_gate,
)
from jiuwenswarm.runtime.request import resolve_agent_request_mode
from jiuwenswarm.server.runtime.agent_manager import (
    _make_agent_cache_key,
    _matches_single_agent_owner,
    _resolve_request_owner_mode,
    collapse_plan_sub_mode,
)


def test_importing_ptc_config_never_imports_native_v8():
    assert "jiuwenswarm_ptc_v8" not in sys.modules


def test_is_ptc_enabled_env_overrides_config(monkeypatch):
    from jiuwenswarm.common import ptc_config

    monkeypatch.setattr(ptc_config, "PTC_DEFAULT_ENABLED", True)
    monkeypatch.delenv(PTC_ENABLED_ENV_VAR, raising=False)
    assert is_ptc_enabled({}) is True
    assert is_ptc_enabled({"ptc": {"enabled": True}}) is True

    monkeypatch.setenv(PTC_ENABLED_ENV_VAR, "false")
    assert is_ptc_enabled({"ptc": {"enabled": True}}) is False

    monkeypatch.setenv(PTC_ENABLED_ENV_VAR, "true")
    assert is_ptc_enabled({"ptc": {"enabled": False}}) is True


def test_ptc_default_switch_follows_available_runtime(monkeypatch, tmp_path):
    monkeypatch.delenv(PTC_ENABLED_ENV_VAR, raising=False)

    from jiuwenswarm.common import ptc_config

    manifest = tmp_path / "ptc-v8-manifest.json"
    source_manifest = tmp_path / "Cargo.toml"
    monkeypatch.setattr(ptc_config, "_PTC_MANIFEST", manifest)
    monkeypatch.setattr(ptc_config, "_PTC_SOURCE_MANIFEST", source_manifest)
    assert not ptc_config._default_ptc_enabled()
    source_manifest.write_text("", encoding="utf-8")
    assert ptc_config._default_ptc_enabled()
    source_manifest.unlink()
    manifest.write_text("{}", encoding="utf-8")
    assert ptc_config._default_ptc_enabled()
    assert load_ptc_config({}).enabled is PTC_DEFAULT_ENABLED


def test_unknown_ptc_environment_values_disable_features(monkeypatch):
    monkeypatch.setenv(PTC_ENABLED_ENV_VAR, "sometimes")
    monkeypatch.setenv(PTC_STORE_ENABLED_ENV_VAR, "sometimes")
    config = load_ptc_config({"ptc": {"enabled": True, "store_enabled": True}})
    assert not config.enabled
    assert not config.store_enabled


def test_store_ablation_environment_overrides_ptc_config(monkeypatch):
    monkeypatch.delenv(PTC_STORE_ENABLED_ENV_VAR, raising=False)
    assert load_ptc_config({"ptc": {"store_enabled": False}}).store_enabled is False
    assert load_ptc_config({"ptc": {"store_enabled": True}}).store_enabled is True

    monkeypatch.setenv(PTC_STORE_ENABLED_ENV_VAR, "false")
    assert load_ptc_config({"ptc": {"store_enabled": True}}).store_enabled is False

    monkeypatch.setenv(PTC_STORE_ENABLED_ENV_VAR, "true")
    assert load_ptc_config({"ptc": {"store_enabled": False}}).store_enabled is True


def test_load_ptc_config_clamps_bounds(monkeypatch):
    monkeypatch.delenv(PTC_ENABLED_ENV_VAR, raising=False)
    defaults = load_ptc_config({})
    assert defaults == PTCConfig()

    clamped = load_ptc_config(
        {
            "ptc": {
                "enabled": True,
                "v8_hard_memory_limit_mb": 4096,
                "v8_oom_headroom_mb": 1,
                "default_yield_time_ms": 500,
                "max_yield_time_ms": 999_999,
                "script_timeout_seconds": 10,
                "cancel_grace_period_ms": 99_999,
                "max_tool_result_bytes": 1024,
                "max_subcall_concurrency": 64,
                "approval_max_wait_seconds": 5,
                "max_output_bytes": 999_999,
                "store_reminder_desc_chars": 1,
                "store_reminder_max_entries": 999,
            }
        }
    )
    assert clamped.enabled is True
    assert clamped.v8_hard_memory_limit_mb == 1024
    assert clamped.v8_oom_headroom_mb == 4
    assert clamped.default_yield_time_ms == 1_000
    assert clamped.store_reminder_desc_chars == 32
    assert clamped.store_reminder_max_entries == 256
    assert clamped.max_yield_time_ms == 300_000
    assert clamped.script_timeout_seconds == 30
    assert clamped.cancel_grace_period_ms == 5_000
    assert clamped.max_tool_result_bytes == 262_144
    assert clamped.max_subcall_concurrency == 32
    assert clamped.approval_max_wait_seconds == 60
    assert clamped.max_output_bytes == 131_072


def test_p0_full_access_gate(monkeypatch):
    monkeypatch.delenv(PTC_ENABLED_ENV_VAR, raising=False)

    assert is_ptc_permission_satisfied({}) is True
    assert is_ptc_permission_satisfied({"permissions": {"enabled": False}}) is True
    assert is_ptc_permission_satisfied({"permissions": {"enabled": True, "mode": "manual"}}) is False
    assert is_ptc_permission_satisfied({"permissions": {"enabled": True, "mode": "auto"}}) is False

    # Disabled switch blocks all ptc.* modes
    disabled_res = validate_ptc_request_gate("ptc.work.normal", {"ptc": {"enabled": False}})
    assert disabled_res is not None
    assert disabled_res[0] == PTC_MODE_DISABLED

    # Enabled switch + non-full_access blocks with PTC_REQUIRES_FULL_ACCESS
    perm_res = validate_ptc_request_gate(
        "ptc.code.normal",
        {"ptc": {"enabled": True}, "permissions": {"enabled": True, "mode": "manual"}},
    )
    assert perm_res is not None
    assert perm_res[0] == PTC_REQUIRES_FULL_ACCESS

    # Enabled switch + full_access passes
    assert (
        validate_ptc_request_gate(
            "ptc.code.normal",
            {"ptc": {"enabled": True}, "permissions": {"enabled": False}},
        )
        is None
    )

    # Non-PTC modes are never blocked
    assert validate_ptc_request_gate("agent.work.normal", {"ptc": {"enabled": False}}) is None


def test_agent_manager_cache_keys_and_plan_collapse():
    assert collapse_plan_sub_mode("ptc", "work") == "work"
    assert collapse_plan_sub_mode("ptc", "work.plan") == "work"
    assert collapse_plan_sub_mode("ptc", "code") == "code"
    assert collapse_plan_sub_mode("ptc", "code.plan") == "code"
    assert collapse_plan_sub_mode("ptc", None) == "work"

    work_key = _make_agent_cache_key("ptc", "work", "/tmp/proj")
    work_plan_key = _make_agent_cache_key("ptc", "work.plan", "/tmp/proj")
    code_key = _make_agent_cache_key("ptc", "code", "/tmp/proj")
    code_plan_key = _make_agent_cache_key("ptc", "code.plan", "/tmp/proj")

    assert work_key == work_plan_key
    assert code_key == code_plan_key
    assert work_key != code_key
    assert work_key.startswith("ptc:work:")
    assert code_key.startswith("ptc:code:")

    assert _matches_single_agent_owner(work_key, "ptc") is True
    assert _matches_single_agent_owner(code_key, "ptc") is True
    assert _matches_single_agent_owner(work_key, "agent") is False

    assert _resolve_request_owner_mode({"mode": "ptc.code.normal"}, mode=None, sub_mode=None) == (
        "ptc",
        "code",
    )
    assert _resolve_request_owner_mode({"mode": "ptc.work.plan"}, mode=None, sub_mode=None) == (
        "ptc",
        "work.plan",
    )
    assert resolve_agent_request_mode("ptc.code.normal") == ("ptc", "code", "ptc.code.normal")
    assert resolve_agent_request_mode("ptc.work.plan") == ("ptc", "work.plan", "ptc.work.plan")


def test_control_config_panel_exposes_ptc_flags(monkeypatch, tmp_path):
    from jiuwenswarm.server.control import config_service

    monkeypatch.setattr(config_service, "_browser_credential_environment", lambda: {})
    monkeypatch.setattr(config_service, "get_env_file", lambda: tmp_path / ".env")
    monkeypatch.setattr(config_service, "_read_raw_config", lambda: {"ptc": {"enabled": False}})
    monkeypatch.delenv(PTC_ENABLED_ENV_VAR, raising=False)

    panel_off = config_service.get_panel()
    assert panel_off["ptc_enabled"] == "false"
    assert panel_off["ptc_requires_full_access"] == "true"

    monkeypatch.setenv(PTC_ENABLED_ENV_VAR, "true")
    panel_env_on = config_service.get_panel()
    assert panel_env_on["ptc_enabled"] == "true"

    monkeypatch.delenv(PTC_ENABLED_ENV_VAR, raising=False)
    monkeypatch.setattr(config_service, "_read_raw_config", lambda: {"ptc": {"enabled": True}})
    panel_yaml_on = config_service.get_panel()
    assert panel_yaml_on["ptc_enabled"] == "true"

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for generic registered External Harness Provider support in AgentGroups."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.server.runtime import extension_package_manager as epm


def _fake_package(*cli_names: str):
    return SimpleNamespace(
        templates={name: SimpleNamespace(cli_name=name) for name in cli_names},
    )


def test_registered_third_party_harness_template_is_enabled_even_when_switch_is_false(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    activated: list[bool] = []
    monkeypatch.setattr(
        "openjiuwen.agent_teams.external.external_cli_agent_spec_from_template",
        lambda tpl: SimpleNamespace(cli_agent=tpl.cli_name),
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.custom_agent_runtime.custom_agent_names",
        lambda: ("custom_engine",),
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.custom_agent_runtime.activate_custom_agent_paths",
        lambda: activated.append(True),
    )
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: {})
    monkeypatch.setattr(
        "openjiuwen.harness_providers.available_providers",
        lambda: ("native", "claudecode", "codex", "custom_engine"),
    )
    monkeypatch.setattr(epm, "_agent_group_catalog_bound", lambda: True)
    monkeypatch.setattr(
        epm,
        "_package_allowed",
        lambda kind, pid: kind == "agent_template" and pid == "custom_engine",
    )
    monkeypatch.setattr(epm, "is_agent_template_installed", lambda pid: pid == "custom_engine")
    monkeypatch.setattr(epm, "_resolve_agent_template_definition_dir", lambda pid: (tmp_path, "installed"))
    monkeypatch.setattr(
        epm,
        "read_package_manifest",
        lambda d: {"package_type": "agent_template", "runtime": {"provider_name": "custom_engine"}},
    )

    disabled = epm.disabled_agent_group_runtimes(_fake_package("claude", "custom_engine"))
    assert disabled == ["claude"]
    assert activated


def test_unregistered_or_disallowed_third_party_harness_remains_disabled(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        "openjiuwen.agent_teams.external.external_cli_agent_spec_from_template",
        lambda tpl: SimpleNamespace(cli_agent=tpl.cli_name),
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.custom_agent_runtime.custom_agent_names",
        lambda: ("disallowed_engine", "mismatch_engine"),
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.custom_agent_runtime.activate_custom_agent_paths",
        lambda: None,
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: {
            "modes": {
                "team": {
                    "jiuwen_team": {
                        "external_cli_agents": [{"cli_agent": "claude", "enabled": True}],
                    }
                }
            }
        },
    )
    monkeypatch.setattr(
        "openjiuwen.harness_providers.available_providers",
        lambda: ("native", "claudecode", "disallowed_engine", "mismatch_engine"),
    )
    monkeypatch.setattr(epm, "_agent_group_catalog_bound", lambda: True)
    monkeypatch.setattr(
        epm,
        "_package_allowed",
        lambda kind, pid: pid != "disallowed_engine",
    )
    monkeypatch.setattr(epm, "is_agent_template_installed", lambda pid: True)
    monkeypatch.setattr(epm, "_resolve_agent_template_definition_dir", lambda pid: (tmp_path, "installed"))
    monkeypatch.setattr(
        epm,
        "read_package_manifest",
        lambda d: {"package_type": "agent_template", "runtime": {"provider_name": "other_engine"}},
    )

    disabled = epm.disabled_agent_group_runtimes(
        _fake_package("claude", "unknown_engine", "disallowed_engine", "mismatch_engine")
    )
    assert disabled == ["unknown_engine", "disallowed_engine", "mismatch_engine"]


def test_agent_template_runtime_and_form_accept_registered_third_party_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.common.custom_agent_runtime.activate_custom_agent_paths",
        lambda: None,
    )
    monkeypatch.setattr(
        "openjiuwen.harness_providers.available_providers",
        lambda: ("native", "claudecode", "codex", "custom_engine"),
    )

    runtime = epm.agent_template_runtime({"runtime": {"provider_name": "custom_engine", "config": {}}})
    assert runtime is not None
    assert runtime.provider_name == "custom_engine"

    form_runtime = epm._require_form_runtime({"runtime": {"provider_name": "custom_engine", "config": {}}})
    assert form_runtime == {"provider_name": "custom_engine", "config": {}}

    with pytest.raises(ValueError, match="runtime.provider_name must be one of"):
        epm.agent_template_runtime({"runtime": {"provider_name": "unregistered_engine", "config": {}}})

    with pytest.raises(ValueError, match="runtime.provider_name must be one of"):
        epm.agent_template_runtime({"runtime": {"provider_name": "dsh", "config": {}}})

    with pytest.raises(ValueError, match="runtime.provider_name must be one of"):
        epm._require_form_runtime({"runtime": {"provider_name": "unregistered_engine", "config": {}}})

    assert epm._is_registered_external_harness_template_enabled("dsh") is False


def test_provider_discovery_failure_fails_closed_without_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom():
        raise RuntimeError("broken entry point")

    monkeypatch.setattr(
        "jiuwenswarm.common.custom_agent_runtime.activate_custom_agent_paths",
        _boom,
    )
    assert epm._is_registered_external_harness_template_enabled("custom_engine") is False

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


def test_registered_third_party_harness_template_is_enabled_in_agent_group(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        "openjiuwen.agent_teams.external.external_cli_agent_spec_from_template",
        lambda tpl: SimpleNamespace(cli_agent=tpl.cli_name),
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.config_panel.external_cli_read.flatten_external_cli_agents_for_config_panel",
        lambda cfg: {"external_cli_agent_claude_enabled": "false"},
    )
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: {})
    monkeypatch.setattr(
        "openjiuwen.harness_providers.available_providers",
        lambda: ("native", "claudecode", "codex", "custom_engine"),
    )
    monkeypatch.setattr(epm, "_agent_group_catalog_bound", lambda: True)
    monkeypatch.setattr(epm, "_package_allowed", lambda kind, pid: kind == "agent_template" and pid == "custom_engine")
    monkeypatch.setattr(epm, "is_agent_template_installed", lambda pid: pid == "custom_engine")
    monkeypatch.setattr(epm, "_resolve_agent_template_definition_dir", lambda pid: (tmp_path, "installed"))
    monkeypatch.setattr(
        epm,
        "read_package_manifest",
        lambda d: {"package_type": "agent_template", "runtime": {"provider_name": "custom_engine"}},
    )

    disabled = epm.disabled_agent_group_runtimes(_fake_package("claude", "custom_engine"))
    assert disabled == ["claude"]


def test_unregistered_or_disallowed_third_party_harness_remains_disabled(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        "openjiuwen.agent_teams.external.external_cli_agent_spec_from_template",
        lambda tpl: SimpleNamespace(cli_agent=tpl.cli_name),
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.config_panel.external_cli_read.flatten_external_cli_agents_for_config_panel",
        lambda cfg: {"external_cli_agent_claude_enabled": "true"},
    )
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: {})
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

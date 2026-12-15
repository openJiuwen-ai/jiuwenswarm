"""Enterprise-only process policy injection (!3819 + !6640)."""

from __future__ import annotations

import pytest

from jiuwenswarm.server.runtime.agent_adapter import sysop_builder


def test_build_process_policy_returns_current_identity_on_posix() -> None:
    policy = sysop_builder.build_process_policy()
    if not hasattr(sysop_builder.os, "geteuid"):
        assert policy == {}
        return
    assert policy["run_as_user"]
    assert policy["run_as_group"]


def test_create_sandbox_injects_process_only_for_enterprise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sysop_builder, "is_enterprise", lambda: True)
    monkeypatch.setattr(
        sysop_builder,
        "build_process_policy",
        lambda: {"run_as_user": "root", "run_as_group": "root"},
    )
    monkeypatch.setattr(sysop_builder, "get_sandbox_network_mode", lambda: "")
    card = sysop_builder.create_sandbox_sysop_card("http://sandbox.local", "jiuwenbox")
    assert card is not None
    policy = card.gateway_config.launcher_config.extra_params["policy"]
    assert policy["process"] == {"run_as_user": "root", "run_as_group": "root"}


def test_create_sandbox_skips_process_for_personal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sysop_builder, "is_enterprise", lambda: False)
    monkeypatch.setattr(
        sysop_builder,
        "build_process_policy",
        lambda: {"run_as_user": "root", "run_as_group": "root"},
    )
    monkeypatch.setattr(sysop_builder, "get_sandbox_network_mode", lambda: "")
    card = sysop_builder.create_sandbox_sysop_card("http://sandbox.local", "jiuwenbox")
    assert card is not None
    policy = card.gateway_config.launcher_config.extra_params["policy"]
    assert "process" not in policy

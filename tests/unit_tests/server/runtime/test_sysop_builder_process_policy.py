"""Enterprise-only process policy injection (!3819 + !6640)."""

from __future__ import annotations

import pytest

from jiuwenswarm.common.projectless_workspace import ProjectlessTaskWorkspace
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


def test_windows_sandbox_shares_explicit_project_without_defaulting_to_server_cwd(monkeypatch, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sysop_builder.sys, "platform", "win32")
    monkeypatch.delenv("JIUSWARM_SANDBOX_PROJECT_DIR", raising=False)

    assert sysop_builder._resolve_project_dir(None) is None
    assert sysop_builder._resolve_project_dir(project) == project


def test_windows_projectless_sandbox_mounts_only_the_session_work_and_outputs(monkeypatch, tmp_path):
    monkeypatch.setattr(sysop_builder.sys, "platform", "win32")
    monkeypatch.setattr(sysop_builder, "get_sandbox_network_mode", lambda: "")
    first = tmp_path / "chat-1"
    second = tmp_path / "chat-2"
    cards = []
    for root in (first, second):
        work = root / "work"
        outputs = root / "outputs"
        work.mkdir(parents=True)
        outputs.mkdir()
        workspace = ProjectlessTaskWorkspace(root_dir=root, work_dir=work, outputs_dir=outputs)
        card = sysop_builder.create_sandbox_sysop_card(
            "http://sandbox.local", "jiuwenbox", startup_mode="internal", session_workspace=workspace,
        )
        assert card is not None
        extra_params = card.gateway_config.launcher_config.extra_params
        assert extra_params["api_sandbox_runtime"] == "windows"
        mounts = extra_params["policy"]["filesystem_policy"]["bind_mounts"]
        local_mounts = {mount["sandbox_path"]: mount["mode"] for mount in mounts
                        if mount["sandbox_path"].startswith(str(root))}
        assert local_mounts == {str(work): "rw", str(outputs): "rw"}
        cards.append(card)

    assert cards[0].gateway_config.isolation.custom_id != cards[1].gateway_config.isolation.custom_id


def test_windows_external_jiuwenbox_keeps_server_runtime(monkeypatch):
    monkeypatch.setattr(sysop_builder.sys, "platform", "win32")
    monkeypatch.setattr(sysop_builder, "get_sandbox_network_mode", lambda: "")

    card = sysop_builder.create_sandbox_sysop_card(
        "http://sandbox.local", "jiuwenbox", startup_mode="external",
    )

    assert card is not None
    assert "api_sandbox_runtime" not in card.gateway_config.launcher_config.extra_params

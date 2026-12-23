# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版用户自建专家包禁止代码条目。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jiuwenswarm.enterprise.capabilities.experts.code_entries import (
    UserOwnedCodeEntryError,
    assert_enterprise_import_has_no_code_entries,
    assert_user_owned_group_members_loadable,
    assert_user_owned_template_loadable,
    package_declares_skills,
)


def _write_manifest(pkg: Path, **fields) -> None:
    pkg.mkdir(parents=True, exist_ok=True)
    payload = {"package_type": "agent_template", "name": pkg.name, **fields}
    (pkg / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")


def test_personal_import_allows_code_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    pkg = tmp_path / "expert"
    _write_manifest(pkg, tools=[{"name": "x"}])
    assert_enterprise_import_has_no_code_entries(
        kind="agent_templates", pkg_root=pkg, manifest={"tools": [{"name": "x"}]}
    )


def test_enterprise_import_rejects_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    pkg = tmp_path / "expert"
    _write_manifest(pkg, tools=[{"name": "x"}])
    with pytest.raises(UserOwnedCodeEntryError) as excinfo:
        assert_enterprise_import_has_no_code_entries(
            kind="agent_templates",
            pkg_root=pkg,
            manifest={"tools": [{"name": "x"}]},
        )
    assert excinfo.value.code == "ASSET_CODE_ENTRY_FORBIDDEN"
    assert excinfo.value.detail_key == "agentManagement.errors.codeEntryForbidden"


def test_enterprise_import_rejects_group_member_rails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    group = tmp_path / "team"
    _write_manifest(group, package_type="agent_group")
    member = group / "agents" / "member"
    _write_manifest(member, rails=[{"name": "r"}])
    with pytest.raises(UserOwnedCodeEntryError):
        assert_enterprise_import_has_no_code_entries(
            kind="agent_groups",
            pkg_root=group,
            manifest={"package_type": "agent_group"},
        )


def test_hot_load_skips_non_user_owned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    pkg = tmp_path / "hub-expert"
    _write_manifest(pkg, tools=[{"name": "x"}])
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.capabilities.experts.request_packages._is_user_owned",
        lambda kind, package_id: False,
    )
    assert_user_owned_template_loadable("hub-expert", pkg)


def test_hot_load_rejects_user_owned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    pkg = tmp_path / "local-expert"
    _write_manifest(pkg, subagents=[{"name": "s"}])
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.capabilities.experts.request_packages._is_user_owned",
        lambda kind, package_id: True,
    )
    with pytest.raises(UserOwnedCodeEntryError):
        assert_user_owned_template_loadable("local-expert", pkg)


def test_group_launch_rejects_user_owned_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    group = tmp_path / "team"
    _write_manifest(group, package_type="agent_group", agents=["local-expert"])
    member = tmp_path / "local-expert"
    _write_manifest(member, tools=[{"name": "x"}])
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.capabilities.experts.request_packages._is_user_owned",
        lambda kind, package_id: package_id in {"team", "local-expert"},
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.extension_package_manager.resolve_agent_template_dir",
        lambda member_id: member,
    )
    with pytest.raises(UserOwnedCodeEntryError):
        assert_user_owned_group_members_loadable("team", group)


def test_package_declares_skills_from_manifest_and_dir(tmp_path: Path) -> None:
    pkg = tmp_path / "expert"
    _write_manifest(pkg, skills=["demo"])
    assert package_declares_skills(pkg) is True
    empty = tmp_path / "plain"
    _write_manifest(empty)
    assert package_declares_skills(empty) is False
    (empty / "skills").mkdir()
    (empty / "skills" / "demo").mkdir()
    assert package_declares_skills(empty) is True


def _stub_group_member_source(monkeypatch: pytest.MonkeyPatch, pkg: Path, *, user_owned: bool) -> None:
    from jiuwenswarm.server.runtime import extension_package_manager as epm

    monkeypatch.setattr(epm, "_resolve_agent_template_definition_dir", lambda package_id: (pkg, None))
    monkeypatch.setattr("openjiuwen.harness.resources.load_agent_template_package", lambda path: None)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.capabilities.experts.request_packages._is_user_owned",
        lambda kind, package_id: user_owned,
    )


def test_group_creation_rejects_user_owned_leader_code_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jiuwenswarm.server.runtime import extension_package_manager as epm

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    pkg = tmp_path / "local-leader"
    _write_manifest(pkg, tools=[{"name": "x"}])
    _stub_group_member_source(monkeypatch, pkg, user_owned=True)
    with pytest.raises(UserOwnedCodeEntryError) as excinfo:
        epm._agent_template_source("local-leader", role="leader")
    assert excinfo.value.code == "ASSET_CODE_ENTRY_FORBIDDEN"


def test_group_creation_rejects_user_owned_member_code_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jiuwenswarm.server.runtime import extension_package_manager as epm

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    pkg = tmp_path / "local-member"
    _write_manifest(pkg, rails=[{"name": "r"}])
    _stub_group_member_source(monkeypatch, pkg, user_owned=True)
    with pytest.raises(UserOwnedCodeEntryError):
        epm._agent_template_source("local-member", role="member")


def test_group_creation_allows_code_entry_when_not_user_owned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jiuwenswarm.server.runtime import extension_package_manager as epm

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    pkg = tmp_path / "hub-expert"
    _write_manifest(pkg, tools=[{"name": "x"}])
    _stub_group_member_source(monkeypatch, pkg, user_owned=False)
    epm._agent_template_source("hub-expert", role="leader")


def test_group_creation_personal_edition_allows_code_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jiuwenswarm.server.runtime import extension_package_manager as epm

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    pkg = tmp_path / "local-expert"
    _write_manifest(pkg, tools=[{"name": "x"}])
    _stub_group_member_source(monkeypatch, pkg, user_owned=True)
    epm._agent_template_source("local-expert", role="member")

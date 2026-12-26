# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for update_agent_group and the swap/reconcile helpers (§3.2/§3.3)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import jiuwenswarm.server.runtime.extension_package_manager as package_manager
from jiuwenswarm.server.runtime.extension_package_manager import (
    AgentGroupPackageError,
    reconcile_interrupted_package_swaps,
    uninstall_agent_group,
    update_agent_group,
)


GROUP_ID = "group-a"
LEADER_ID = "expert-leader"
MEMBER_ID = "expert-m1"


def _write_json(path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _make_source(root, expert_id: str, *, marker: str = "v1"):
    """A minimal expert source dir standing in for _agent_template_source."""
    src = root / "sources" / expert_id
    _write_json(src / "manifest.json", {"name": expert_id, "package_type": "agent_template"})
    (src / "persona").mkdir(parents=True, exist_ok=True)
    (src / "persona" / f"{expert_id}.md").write_text(f"persona {marker}", encoding="utf-8")
    return src


def _make_group(local_root, *, manifest_extra=None, instruction="旧指令", snapshot_marker="v1"):
    """A minimal created-group package: manifest + member snapshots + README."""
    pkg = local_root / GROUP_ID
    manifest = {
        "name": GROUP_ID,
        "package_type": "agent_group",
        "description": "旧描述",
        "display_name": {"zh": "旧团名", "en": "旧团名"},
        "display_description": {"zh": "旧描述", "en": "旧描述"},
        "instruction": instruction,
        "agents": ["leader", MEMBER_ID],
        "member_templates": {"leader": LEADER_ID, MEMBER_ID: MEMBER_ID},
        "skills": [],
    }
    manifest.update(manifest_extra or {})
    _write_json(pkg / "manifest.json", manifest)
    for member_name, expert_id in (("leader", LEADER_ID), (MEMBER_ID, MEMBER_ID)):
        member_dir = pkg / "agents" / member_name
        member_dir.mkdir(parents=True, exist_ok=True)
        # The snapshot must match the _make_source dir byte for byte (create
        # copies whole dirs), otherwise drift detection always false-alarms.
        (member_dir / "manifest.json").write_text(
            json.dumps({"name": expert_id, "package_type": "agent_template"}),
            encoding="utf-8",
        )
        (member_dir / "persona").mkdir(exist_ok=True)
        (member_dir / "persona" / f"{expert_id}.md").write_text(
            f"persona {snapshot_marker}", encoding="utf-8"
        )
    (pkg / "README.md").write_text("# 旧团名\n\n旧描述\n", encoding="utf-8")
    return pkg


def _make_skill(root, name: str, content: str):
    skill = root / name
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        f"---\nname: {name}\n---\n{content}\n", encoding="utf-8"
    )
    return skill


def _base_params(**overrides) -> dict:
    params = {
        "id": GROUP_ID,
        "name": "新团名",
        "description": "新描述",
        "persona": "新指令",
        "leaderId": LEADER_ID,
        "memberIds": [MEMBER_ID],
        "skills": [],
        "forceMemberSync": True,
    }
    params.update(overrides)
    return params


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Hermetic package_manager env: tmp roots, stub sources, recording marketplace."""
    local_root = tmp_path / "agent_groups"
    local_root.mkdir()
    sources = {
        LEADER_ID: _make_source(tmp_path, LEADER_ID),
        MEMBER_ID: _make_source(tmp_path, MEMBER_ID),
    }

    monkeypatch.setattr(
        package_manager, "get_local_root", lambda kind, **kw: local_root
    )

    # Update validates skill names against BOTH the edited package's own
    # skills/ and this workspace root (CR-005).
    workspace_skills = tmp_path / "workspace_skills"
    workspace_skills.mkdir()
    monkeypatch.setattr(
        package_manager, "get_agent_skills_dir", lambda: workspace_skills
    )

    def _stub_source(package_id, *, role):
        source = sources.get(package_id)
        assert source is not None, f"unexpected package_id {package_id}"
        return source

    monkeypatch.setattr(
        package_manager,
        "_agent_template_source",
        _stub_source,
    )

    entries: list[dict] = [
        {"id": GROUP_ID, "source": "local", "installed": True}
    ]
    upserts: list[dict] = []
    monkeypatch.setattr(
        package_manager,
        "read_agent_group_marketplace_entries",
        lambda: [dict(entry) for entry in entries],
    )

    def _record_upsert(package_id, **kwargs):
        upserts.append({"id": package_id, **kwargs})
        for entry in entries:
            if entry["id"] == package_id:
                entry.update(kwargs)
                return
        entries.append({"id": package_id, **kwargs})

    monkeypatch.setattr(
        package_manager, "upsert_agent_group_marketplace_entry", _record_upsert
    )

    # The real loader validates the full Team contract; unit tests stand in a
    # structural check so fixtures stay minimal.
    import openjiuwen.agent_teams.experts as experts_mod

    def _fake_load(pkg_dir):
        manifest_path = pkg_dir / "manifest.json"
        if not manifest_path.is_file():
            raise ValueError(f"missing manifest: {pkg_dir}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("package_type") != "agent_group":
            raise ValueError("not an agent_group manifest")
        agents_dir = pkg_dir / "agents"
        for member_name in manifest.get("agents", []):
            if not (agents_dir / member_name).is_dir():
                raise ValueError(f"missing member dir: {member_name}")
        return manifest

    monkeypatch.setattr(experts_mod, "load_agent_group_package", _fake_load)

    pkg = _make_group(local_root)
    return {
        "tmp": tmp_path,
        "local_root": local_root,
        "pkg": pkg,
        "sources": sources,
        "entries": entries,
        "upserts": upserts,
        "workspace_skills": workspace_skills,
    }


def _read_manifest(pkg) -> dict:
    return json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# update_agent_group
# ---------------------------------------------------------------------------


def test_update_rewrites_form_fields_and_preserves_unknown_keys(env) -> None:
    pkg = _make_group(
        env["local_root"],
        manifest_extra={"version": "1.2.3", "tools": ["web_search"], "rails": {"x": 1}},
    )
    result = update_agent_group(_base_params(category="办公"))

    assert result == {"id": GROUP_ID}
    manifest = _read_manifest(pkg)
    assert manifest["display_name"] == {"zh": "新团名", "en": "新团名"}
    assert manifest["description"] == "新描述"
    assert manifest["instruction"] == "新指令"
    assert manifest["category"] == "办公"
    # Preserving merge: fields the form does not own survive; the version
    # bumps its last segment (decision-3).
    assert manifest["tools"] == ["web_search"]
    assert manifest["rails"] == {"x": 1}
    assert manifest["version"] == "1.2.4"
    # Same shape as create: empty tags/quick_inputs drop their keys.
    assert "tags" not in manifest
    assert "quick_inputs" not in manifest
    assert (pkg / "README.md").read_text(encoding="utf-8") == "# 新团名\n\n新描述\n"
    # Marketplace installed/source keep their values; only the record refreshes.
    assert env["upserts"] == [{"id": GROUP_ID, "installed": True, "source": "local"}]


def test_update_keeps_bilingual_instruction_other_face(env) -> None:
    _make_group(
        env["local_root"],
        instruction={"zh": "中文旧值", "en": "english old"},
    )
    update_agent_group(_base_params(language="en"))

    instruction = _read_manifest(env["pkg"])["instruction"]
    assert instruction == {"zh": "中文旧值", "en": "新指令"}


def test_update_clears_category_tags_quick_inputs(env) -> None:
    _make_group(
        env["local_root"],
        manifest_extra={
            "category": "旧分类",
            "tags": [{"zh": "旧", "en": "old"}],
            "quick_inputs": [{"zh": "旧问题", "en": "旧问题"}],
        },
    )
    update_agent_group(_base_params(category=""))

    manifest = _read_manifest(env["pkg"])
    assert "category" not in manifest
    assert "tags" not in manifest
    assert "quick_inputs" not in manifest


def test_update_rejects_non_local_group(env) -> None:
    env["entries"][0]["source"] = "hub"
    with pytest.raises(AgentGroupPackageError) as excinfo:
        update_agent_group(_base_params())
    assert excinfo.value.code == "AGENT_GROUP_NOT_EDITABLE"


def test_update_missing_group_raises_not_found(env) -> None:
    import shutil

    shutil.rmtree(env["pkg"])
    with pytest.raises(AgentGroupPackageError) as excinfo:
        update_agent_group(_base_params())
    assert excinfo.value.code == "AGENT_GROUP_NOT_FOUND"


def test_update_rename_allows_own_name_and_rejects_foreign(env) -> None:
    other = env["local_root"] / "group-b"
    _write_json(
        other / "manifest.json",
        {
            "name": "group-b",
            "package_type": "agent_group",
            "display_name": {"zh": "别的团", "en": "别的团"},
        },
    )
    # Renaming back to its own current name: no duplicate check, passes.
    update_agent_group(_base_params(name="旧团名"))
    # Colliding with another group's display name: rejected.
    with pytest.raises(AgentGroupPackageError) as excinfo:
        update_agent_group(_base_params(name="别的团"))
    assert excinfo.value.code == "AGENT_GROUP_DUPLICATE"


def test_detail_card_separates_group_skills_from_member_skills(env) -> None:
    """Detail-card skills are the display union incl. member-private ones;
    groupSkills carries only the group-level list.

    Edit prefill must use groupSkills: sending the union back to update
    includes member-private skill names that validation rejects, so saving
    would fail even when the user never touched skills.
    """
    pkg = _make_group(env["local_root"], manifest_extra={"skills": ["shared-skill"]})
    (pkg / "skills" / "shared-skill").mkdir(parents=True)
    (pkg / "skills" / "shared-skill" / "SKILL.md").write_text(
        "---\nname: 共享技能\n---\n", encoding="utf-8"
    )
    member_skill = pkg / "agents" / MEMBER_ID / "skills" / "member-only"
    member_skill.mkdir(parents=True)
    (member_skill / "SKILL.md").write_text("---\nname: 成员私有\n---\n", encoding="utf-8")

    def _fake_templates(pkg_dir):
        return {
            "leader": SimpleNamespace(
                agent_card=SimpleNamespace(name="leader 名", description=""),
                skills=[SimpleNamespace(dir=str(pkg_dir / "skills" / "shared-skill"))],
            ),
            MEMBER_ID: SimpleNamespace(
                agent_card=SimpleNamespace(name="成员名", description=""),
                skills=[SimpleNamespace(dir=str(member_skill))],
            ),
        }

    card = package_manager._build_agent_group_card(  # pylint: disable=protected-access
        pkg,
        source="local",
        marketplace={"installed": True},
        load_package=_fake_templates,
        include_details=True,
    )

    # The display union keeps baseline semantics (detail page/list unchanged).
    assert [skill["id"] for skill in card["skills"]] == ["member-only", "shared-skill"]
    assert [skill["id"] for skill in card["groupSkills"]] == ["shared-skill"]
    assert card["groupSkills"][0]["displayName"]["zh"] == "共享技能"


# ---------------------------------------------------------------------------
# Persona language round-trip (CR-004)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("instruction", "expected"),
    [
        ({"zh": "中文", "en": "english"}, ("中文", "zh")),
        ({"cn": "简中", "en": "english"}, ("简中", "cn")),
        ({"en": "english"}, ("english", "en")),
        ({"zh": "  ", "en": "english"}, ("english", "en")),
        ("纯文本", ("纯文本", "")),
        ({}, ("", "")),
        (None, ("", "")),
    ],
)
def test_persona_face_picks_displayed_face(instruction, expected) -> None:
    face = package_manager._persona_face(instruction)  # pylint: disable=protected-access
    assert face == expected


def test_detail_card_reports_persona_source_language(env) -> None:
    """CR-004: the editor sends the backfilled persona text back as update's
    language; the card must report which face the text was taken from, or an
    EN UI overwrites instruction.en with the zh text.
    """
    pkg = _make_group(
        env["local_root"], instruction={"zh": "中文人设", "en": "en persona"}
    )

    card = package_manager._build_agent_group_card(  # pylint: disable=protected-access
        pkg,
        source="local",
        marketplace={"installed": True},
        load_package=lambda pkg_dir: {},
        include_details=True,
    )

    assert card["persona"] == "中文人设"
    assert card["personaLanguage"] == "zh"


# ---------------------------------------------------------------------------
# Package-first skills on update (CR-005)
# ---------------------------------------------------------------------------


def test_update_reuses_packaged_skill_missing_from_workspace(env) -> None:
    """An imported group's skill may live only inside its own package; the
    edit must not fail just because the workspace has no copy.
    """
    pkg = _make_group(env["local_root"], manifest_extra={"skills": ["team-skill"]})
    _make_skill(pkg / "skills", "team-skill", "packaged")

    assert update_agent_group(_base_params(skills=["team-skill"])) == {"id": GROUP_ID}

    assert _read_manifest(env["pkg"])["skills"] == ["team-skill"]
    kept = env["pkg"] / "skills" / "team-skill" / "SKILL.md"
    assert kept.read_text(encoding="utf-8").endswith("packaged\n")


def test_update_prefers_packaged_skill_over_workspace_same_name(env) -> None:
    """A same-named workspace skill must not silently replace the packaged
    content of the edited group.
    """
    pkg = _make_group(env["local_root"], manifest_extra={"skills": ["dup"]})
    _make_skill(pkg / "skills", "dup", "packaged")
    _make_skill(env["workspace_skills"], "dup", "workspace")

    update_agent_group(_base_params(skills=["dup"]))

    text = (env["pkg"] / "skills" / "dup" / "SKILL.md").read_text(encoding="utf-8")
    assert "packaged" in text
    assert "workspace" not in text


def test_update_adds_new_skill_from_workspace(env) -> None:
    """Additions the package does not carry come from the workspace root."""
    _make_group(env["local_root"])
    _make_skill(env["workspace_skills"], "fresh", "workspace-new")

    update_agent_group(_base_params(skills=["fresh"]))

    assert _read_manifest(env["pkg"])["skills"] == ["fresh"]
    text = (env["pkg"] / "skills" / "fresh" / "SKILL.md").read_text(encoding="utf-8")
    assert "workspace-new" in text


def test_update_rejects_skill_missing_from_package_and_workspace(env) -> None:
    pkg = _make_group(env["local_root"], manifest_extra={"skills": ["kept"]})
    _make_skill(pkg / "skills", "kept", "packaged")

    with pytest.raises(ValueError, match="skill not found: ghost"):
        update_agent_group(_base_params(skills=["kept", "ghost"]))

    # Rejected before staging: the committed package stays untouched.
    manifest = _read_manifest(pkg)
    assert manifest["display_name"] == {"zh": "旧团名", "en": "旧团名"}
    assert manifest["skills"] == ["kept"]
    assert not list(env["local_root"].glob(".ag_*"))


def test_update_resolves_legacy_nonflat_skill_from_manifest(env) -> None:
    """Imported manifests may park skills outside the flat skills/ root
    (dict ``dir`` entries); the editor round-trips the basename, so the
    update must resolve it back to the packaged dir instead of failing or
    silently taking a same-named workspace skill.
    """
    pkg = _make_group(
        env["local_root"],
        manifest_extra={"skills": [{"dir": "./legacy/nested-skill", "mode": "all"}]},
    )
    _make_skill(pkg / "legacy", "nested-skill", "packaged-legacy")
    _make_skill(env["workspace_skills"], "nested-skill", "workspace")

    assert update_agent_group(_base_params(skills=["nested-skill"])) == {"id": GROUP_ID}

    assert _read_manifest(env["pkg"])["skills"] == ["nested-skill"]
    text = (env["pkg"] / "skills" / "nested-skill" / "SKILL.md").read_text(encoding="utf-8")
    assert "packaged-legacy" in text
    assert "workspace" not in text


# ---------------------------------------------------------------------------
# Two-phase member sync (decision-1 option A)
# ---------------------------------------------------------------------------


def test_drifted_member_returns_needs_sync_without_writing(env) -> None:
    pkg = env["pkg"]
    before = _read_manifest(pkg)
    # Source expert updated: snapshot(v1) != source(v2).
    (env["sources"][MEMBER_ID] / "persona" / f"{MEMBER_ID}.md").write_text(
        "persona v2", encoding="utf-8"
    )

    result = update_agent_group(_base_params(forceMemberSync=False))

    assert result == {"needsMemberSync": [MEMBER_ID]}
    assert _read_manifest(pkg) == before  # nothing written
    assert env["upserts"] == []


def test_drift_detection_skips_seeded_leader_rules(env) -> None:
    # The leader source has no AGENT*.md: create/update seed bilingual rule
    # files, so both sides must exclude them or leader drift always reports.
    leader_dir = env["pkg"] / "agents" / "leader"
    (leader_dir / "AGENT.zh.md").write_text("# 播种\n", encoding="utf-8")
    (leader_dir / "AGENT.en.md").write_text("# seeded\n", encoding="utf-8")

    result = update_agent_group(_base_params(forceMemberSync=False))

    assert result == {"id": GROUP_ID}


def test_drift_counts_deep_files_named_like_seeded_rules(env) -> None:
    # The exemption is for ROOT-level seeded rules only: a deep file sharing
    # that name (skills/AGENT.zh.md) is real content, so a source/snapshot
    # difference there must still report drift instead of being skipped.
    deep_src = env["sources"][LEADER_ID] / "skills"
    deep_src.mkdir()
    (deep_src / "AGENT.zh.md").write_text("source side", encoding="utf-8")
    deep_snap = env["pkg"] / "agents" / "leader" / "skills"
    deep_snap.mkdir()
    (deep_snap / "AGENT.zh.md").write_text("snapshot side", encoding="utf-8")

    result = update_agent_group(_base_params(forceMemberSync=False))

    assert result == {"needsMemberSync": ["leader"]}


def test_force_sync_refreshes_snapshot_then_drift_gone(env) -> None:
    source = env["sources"][MEMBER_ID]
    (source / "persona" / f"{MEMBER_ID}.md").write_text("persona v2", encoding="utf-8")

    result = update_agent_group(_base_params())  # forceMemberSync=True
    assert result == {"id": GROUP_ID}
    synced = (
        env["pkg"] / "agents" / MEMBER_ID / "persona" / f"{MEMBER_ID}.md"
    ).read_text(encoding="utf-8")
    assert synced == "persona v2"

    # Snapshot refreshed: another force-less update must not false-alarm.
    assert update_agent_group(_base_params(forceMemberSync=False)) == {"id": GROUP_ID}


def test_new_member_skips_drift_confirmation(env) -> None:
    new_id = "expert-m2"
    env["sources"][new_id] = _make_source(env["tmp"], new_id, marker="v9")
    # The old member drifted but the request also adds a new member: the new
    # one is a fresh snapshot needing no confirmation, while the old member's
    # drift must still be reported (never silently overwritten).
    (env["sources"][MEMBER_ID] / "persona" / f"{MEMBER_ID}.md").write_text(
        "persona v2", encoding="utf-8"
    )

    result = update_agent_group(
        _base_params(memberIds=[MEMBER_ID, new_id], forceMemberSync=False)
    )
    assert result == {"needsMemberSync": [MEMBER_ID]}


def test_validation_failure_leaves_package_untouched(env, monkeypatch) -> None:
    import openjiuwen.agent_teams.experts as experts_mod

    def _always_fail(pkg_dir):
        raise ValueError("bad package")

    monkeypatch.setattr(experts_mod, "load_agent_group_package", _always_fail)
    before = _read_manifest(env["pkg"])

    with pytest.raises(ValueError):
        update_agent_group(_base_params())

    assert _read_manifest(env["pkg"]) == before
    # The swap never started: no backup, no staging container left behind.
    assert list(env["local_root"].glob(".*")) == []


def test_staging_container_cleaned_after_success(env) -> None:
    update_agent_group(_base_params())
    assert list(env["local_root"].glob(".ag_*")) == []
    assert list(env["local_root"].glob(".*.swapbak")) == []


# ---------------------------------------------------------------------------
# Startup reconciliation (review item 3)
# ---------------------------------------------------------------------------


def test_reconcile_clears_backup_when_target_valid(env) -> None:
    backup = env["local_root"] / f".{GROUP_ID}.swapbak"
    _write_json(backup / "manifest.json", {"package_type": "agent_group", "agents": []})

    handled = reconcile_interrupted_package_swaps("agent_groups")

    assert handled == [GROUP_ID]
    assert not backup.exists()
    assert (env["pkg"] / "manifest.json").is_file()


def test_reconcile_rolls_back_invalid_target(env) -> None:
    backup = env["local_root"] / f".{GROUP_ID}.swapbak"
    _write_json(
        backup / "manifest.json",
        {"name": GROUP_ID, "package_type": "agent_group", "agents": []},
    )
    (backup / "agents").mkdir()
    # Target package corrupted: manifest missing.
    (env["pkg"] / "manifest.json").unlink()

    handled = reconcile_interrupted_package_swaps("agent_groups")

    assert handled == [GROUP_ID]
    assert not backup.exists()
    assert (env["pkg"] / "manifest.json").is_file()  # rolled back from backup


def test_reconcile_rolls_back_missing_target(env) -> None:
    import shutil

    backup = env["local_root"] / f".{GROUP_ID}.swapbak"
    _write_json(
        backup / "manifest.json",
        {"name": GROUP_ID, "package_type": "agent_group", "agents": []},
    )
    (backup / "agents").mkdir()
    shutil.rmtree(env["pkg"])

    handled = reconcile_interrupted_package_swaps("agent_groups")

    assert handled == [GROUP_ID]
    assert (env["pkg"] / "manifest.json").is_file()


def test_reconcile_sweeps_staging_leftovers(env) -> None:
    import os
    import time

    stale_ag = env["local_root"] / ".ag_20261210"
    stale_ag.mkdir()
    stale_import = env["local_root"] / f".{GROUP_ID}.staging-xyz"
    stale_import.mkdir()
    live_ag = env["local_root"] / ".ag_live"
    live_ag.mkdir()
    # Age the leftovers past the sweep threshold (1h); the live one stays fresh.
    old = time.time() - 7200
    os.utime(stale_ag, (old, old))
    os.utime(stale_import, (old, old))

    reconcile_interrupted_package_swaps("agent_groups")

    assert not stale_ag.exists()
    assert not stale_import.exists()
    # A concurrent writer's fresh staging container must survive the sweep.
    assert live_ag.is_dir()
    assert (env["pkg"] / "manifest.json").is_file()  # healthy package untouched


def test_uninstall_group_sweeps_leftover_swap_backup(env, monkeypatch) -> None:
    """Uninstall must also sweep the swap backup: a leftover one is rolled
    back into place by startup reconcile, resurrecting the deleted group.
    """
    backup = env["local_root"] / f".{GROUP_ID}.swapbak"
    backup.mkdir()
    (backup / "manifest.json").write_text("{}", encoding="utf-8")
    removed: list[str] = []
    monkeypatch.setattr(
        package_manager,
        "remove_agent_group_marketplace_entry",
        lambda package_id: removed.append(package_id),
    )
    monkeypatch.setattr(
        package_manager,
        "hub_install_state_store",
        lambda kind: SimpleNamespace(
            get=lambda key: None, get_by_package_id=lambda key: None, remove=lambda key: None
        ),
    )
    monkeypatch.setattr(
        package_manager,
        "_locate_user_package_dir",
        lambda package_id, kind, kind_label: env["local_root"] / package_id,
    )
    monkeypatch.setattr(
        package_manager, "_agent_group_display_identity_from_dir", lambda pkg_dir: None
    )

    uninstall_agent_group({"id": GROUP_ID})

    assert removed == [GROUP_ID]
    assert not env["pkg"].exists()
    assert not backup.exists()


# ---------------------------------------------------------------------------
# Atomic swap rollback and lock semantics (review round 2)
# ---------------------------------------------------------------------------


def test_swap_second_rename_failure_restores_old_package(env, monkeypatch) -> None:
    """Rollback leg of the two-step swap: dest ends as the OLD package."""
    from pathlib import Path

    stage = env["tmp"] / "stage"
    stage.mkdir()
    (stage / "manifest.json").write_text('{"new": true}', encoding="utf-8")
    destination = env["tmp"] / "dest"
    destination.mkdir()
    (destination / "manifest.json").write_text('{"old": true}', encoding="utf-8")
    backup = env["tmp"] / "dest.swapbak"

    real_replace = Path.replace

    def _fail_replace(self, target):
        if self == stage and target == destination:
            raise OSError("simulated second-rename failure")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", _fail_replace)

    with pytest.raises(OSError):
        package_manager._swap_package_dir(  # pylint: disable=protected-access
            stage, destination, backup
        )

    manifest = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
    assert manifest == {"old": True}  # rolled back to the old package
    assert not backup.exists()  # consumed by the rollback rename
    assert (stage / "manifest.json").is_file()  # staged copy survives


def test_package_lock_serializes_same_key_only() -> None:
    """(kind, id) keys lock independently; the same key serializes."""
    import threading

    in_lock = threading.Event()
    release = threading.Event()
    acquired: list[str] = []

    def _holder():
        with package_manager.package_lock("agent_groups", GROUP_ID):
            in_lock.set()
            release.wait(5)

    holder = threading.Thread(target=_holder, daemon=True)
    holder.start()
    assert in_lock.wait(5)

    # A different key is independent and must not block.
    with package_manager.package_lock("agent_templates", GROUP_ID):
        acquired.append("other-key")

    def _same_key():
        with package_manager.package_lock("agent_groups", GROUP_ID):
            acquired.append("same-key")

    blocked = threading.Thread(target=_same_key, daemon=True)
    blocked.start()
    blocked.join(0.2)
    assert blocked.is_alive() and acquired == ["other-key"]  # still waiting

    release.set()
    blocked.join(5)
    holder.join(5)
    assert acquired == ["other-key", "same-key"]


def test_concurrent_updates_rebuild_from_committed_manifest(env, monkeypatch) -> None:
    # Two updates racing on one group: the second must build from the FIRST's
    # committed manifest (version bumps twice), not from a stale pre-lock read
    # that would silently drop the first edit (last-writer-wins).
    import threading

    import openjiuwen.agent_teams.experts as experts_mod

    pkg = env["pkg"]
    _write_json(pkg / "manifest.json", {**_read_manifest(pkg), "version": "1.0"})

    first_holding = threading.Event()
    proceed = threading.Event()
    real_load = experts_mod.load_agent_group_package
    calls: list = []

    def _gated_load(pkg_dir):
        calls.append(pkg_dir)
        if len(calls) == 1:
            first_holding.set()  # first update is inside the lock, pre-commit
            assert proceed.wait(5)
        return real_load(pkg_dir)

    monkeypatch.setattr(experts_mod, "load_agent_group_package", _gated_load)

    results: list = []

    def _run(description):
        results.append(update_agent_group(_base_params(description=description)))

    t1 = threading.Thread(target=_run, args=("描述一",), daemon=True)
    t1.start()
    assert first_holding.wait(5)
    t2 = threading.Thread(target=_run, args=("描述二",), daemon=True)
    t2.start()
    t2.join(0.2)  # parked on the lock while t1 holds it
    proceed.set()
    t1.join(5)
    t2.join(5)

    assert results == [{"id": GROUP_ID}, {"id": GROUP_ID}]
    manifest = _read_manifest(pkg)
    assert manifest["version"] == "1.2"  # both bumps applied, no lost update
    assert manifest["display_description"] == {"zh": "描述二", "en": "描述二"}

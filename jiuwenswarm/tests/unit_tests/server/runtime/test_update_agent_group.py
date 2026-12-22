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
        # 快照必须与 _make_source 的源目录逐字节一致（create 是整目录拷贝），
        # 否则漂移对账必然误报。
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
    # 保留合并：表单不拥有的字段原样存活；版本 patch 位递增（待决策点3）。
    assert manifest["tools"] == ["web_search"]
    assert manifest["rails"] == {"x": 1}
    assert manifest["version"] == "1.2.4"
    # create 同款形状：空 tags/quick_inputs 不落键。
    assert "tags" not in manifest
    assert "quick_inputs" not in manifest
    assert (pkg / "README.md").read_text(encoding="utf-8") == "# 新团名\n\n新描述\n"
    # marketplace installed/source 原值保留，只刷记录。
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
    # 改回自己现名：不查重、直接通过。
    update_agent_group(_base_params(name="旧团名"))
    # 撞上别的团显示名：拒绝。
    with pytest.raises(AgentGroupPackageError) as excinfo:
        update_agent_group(_base_params(name="别的团"))
    assert excinfo.value.code == "AGENT_GROUP_DUPLICATE"


def test_detail_card_separates_group_skills_from_member_skills(env) -> None:
    """详情卡 skills 是含成员私有技能的展示合集；groupSkills 只含团级清单。

    编辑回填必须用 groupSkills：把合集回传给 update 会带上成员私有技能名，
    校验查不到直接报错（用户没动技能也保存失败）。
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

    # 展示合集维持基线语义（详情页/列表不改）。
    assert [skill["id"] for skill in card["skills"]] == ["member-only", "shared-skill"]
    assert [skill["id"] for skill in card["groupSkills"]] == ["shared-skill"]
    assert card["groupSkills"][0]["displayName"]["zh"] == "共享技能"


# ---------------------------------------------------------------------------
# 两阶段成员同步（待决策点1 方案A）
# ---------------------------------------------------------------------------


def test_drifted_member_returns_needs_sync_without_writing(env) -> None:
    pkg = env["pkg"]
    before = _read_manifest(pkg)
    # 源专家更新：快照(v1) ≠ 源(v2)。
    (env["sources"][MEMBER_ID] / "persona" / f"{MEMBER_ID}.md").write_text(
        "persona v2", encoding="utf-8"
    )

    result = update_agent_group(_base_params(forceMemberSync=False))

    assert result == {"needsMemberSync": [MEMBER_ID]}
    assert _read_manifest(pkg) == before  # 一字未写
    assert env["upserts"] == []


def test_drift_detection_skips_seeded_leader_rules(env) -> None:
    # leader 源无 AGENT*.md：create/update 播种了双语规则文件，
    # 对账时两侧都要排除，否则永远误报 leader 漂移。
    leader_dir = env["pkg"] / "agents" / "leader"
    (leader_dir / "AGENT.zh.md").write_text("# 播种\n", encoding="utf-8")
    (leader_dir / "AGENT.en.md").write_text("# seeded\n", encoding="utf-8")

    result = update_agent_group(_base_params(forceMemberSync=False))

    assert result == {"id": GROUP_ID}


def test_force_sync_refreshes_snapshot_then_drift_gone(env) -> None:
    source = env["sources"][MEMBER_ID]
    (source / "persona" / f"{MEMBER_ID}.md").write_text("persona v2", encoding="utf-8")

    result = update_agent_group(_base_params())  # forceMemberSync=True
    assert result == {"id": GROUP_ID}
    synced = (
        env["pkg"] / "agents" / MEMBER_ID / "persona" / f"{MEMBER_ID}.md"
    ).read_text(encoding="utf-8")
    assert synced == "persona v2"

    # 快照已刷新：再次不带 force 也不应误报。
    assert update_agent_group(_base_params(forceMemberSync=False)) == {"id": GROUP_ID}


def test_new_member_skips_drift_confirmation(env) -> None:
    new_id = "expert-m2"
    env["sources"][new_id] = _make_source(env["tmp"], new_id, marker="v9")
    # 老成员漂移了，但请求同时引入新成员——新成员是全新快照无需确认；
    # 老成员漂移仍然要报（不能因有新成员就静默覆盖）。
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
    # 交换从未开始：不留备份、不留 staging 容器。
    assert list(env["local_root"].glob(".*")) == []


def test_staging_container_cleaned_after_success(env) -> None:
    update_agent_group(_base_params())
    assert list(env["local_root"].glob(".ag_*")) == []
    assert list(env["local_root"].glob(".*.swapbak")) == []


# ---------------------------------------------------------------------------
# 启动对账（评审意见3）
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
    # 目标包损坏：manifest 丢失。
    (env["pkg"] / "manifest.json").unlink()

    handled = reconcile_interrupted_package_swaps("agent_groups")

    assert handled == [GROUP_ID]
    assert not backup.exists()
    assert (env["pkg"] / "manifest.json").is_file()  # 从备份回滚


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
    (env["local_root"] / ".ag_20261210").mkdir()
    (env["local_root"] / f".{GROUP_ID}.staging-xyz").mkdir()

    reconcile_interrupted_package_swaps("agent_groups")

    assert list(env["local_root"].glob(".ag_*")) == []
    assert list(env["local_root"].glob(".*.staging-*")) == []
    assert (env["pkg"] / "manifest.json").is_file()  # 正常包不动

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for update_agent_template hardening (§2.4 / §3.7 ①-⑦)."""

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

import jiuwenswarm.server.runtime.extension_package_manager as package_manager
from jiuwenswarm.server.runtime.extension_package_manager import (
    delete_agent_template,
    reconcile_interrupted_package_swaps,
    uninstall_agent_template,
    update_agent_template,
)


TEMPLATE_ID = "expert-a"


def _write_json(path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _make_pkg(local_root, *, manifest_extra=None, persona="旧人设"):
    """A minimal local expert package: manifest + flat persona file."""
    pkg = local_root / TEMPLATE_ID
    manifest = {
        "name": "旧专家名",
        "package_type": "agent_template",
        "description": "旧描述",
        "display_name": {"zh": "旧专家名", "en": "旧专家名"},
        "display_description": {"zh": "旧描述", "en": "旧描述"},
        "persona": {"dir": "./persona"},
        "skills": [],
    }
    manifest.update(manifest_extra or {})
    _write_json(pkg / "manifest.json", manifest)
    (pkg / "persona").mkdir(parents=True, exist_ok=True)
    (pkg / "persona" / f"{TEMPLATE_ID}.md").write_text(persona, encoding="utf-8")
    return pkg


def _base_params(**overrides) -> dict:
    params = {
        "id": TEMPLATE_ID,
        "name": "新专家名",
        "description": "新描述",
        "persona": "新人设",
        "skills": [],
        "mcps": [],
        "quickInputs": [],
        "tags": [],
    }
    params.update(overrides)
    return params


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Hermetic package_manager env: tmp roots, recording marketplace."""
    local_root = tmp_path / "agent_templates"
    local_root.mkdir()
    skills_root = tmp_path / "workspace_skills"
    skills_root.mkdir()

    monkeypatch.setattr(package_manager, "get_local_root", lambda kind, **kw: local_root)
    monkeypatch.setattr(package_manager, "get_agent_skills_dir", lambda: skills_root)
    monkeypatch.setattr(package_manager, "_connector_installed", lambda name: True)

    entries: list[dict] = [{"id": TEMPLATE_ID, "source": "local", "installed": True}]
    upserts: list[dict] = []
    monkeypatch.setattr(
        package_manager,
        "read_agent_template_marketplace_entries",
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
        package_manager, "upsert_agent_template_marketplace_entry", _record_upsert
    )

    # The real loader validates the full harness contract; unit tests stand in
    # a structural check so fixtures stay minimal (same approach as the
    # agent_group update tests).
    def _structural_load(manifest_path):
        manifest_path = package_manager.Path(manifest_path)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("package_type") != "agent_template" or not manifest.get("name"):
            raise ValueError("not an agent_template manifest")
        if not (manifest_path.parent / "persona").is_dir():
            raise ValueError("persona dir missing")
        return SimpleNamespace(manifest=manifest)

    import openjiuwen.harness.resources as resources_mod

    monkeypatch.setattr(resources_mod, "load_agent_template_package", _structural_load)

    return SimpleNamespace(
        local_root=local_root,
        skills_root=skills_root,
        entries=entries,
        upserts=upserts,
    )


def _read_manifest(local_root) -> dict:
    return json.loads((local_root / TEMPLATE_ID / "manifest.json").read_text(encoding="utf-8"))


def test_update_preserves_imported_manifest_fields_and_bumps_version(env):
    """① preserving merge: form fields overwrite, imported extras survive."""
    _make_pkg(
        env.local_root,
        manifest_extra={
            "version": "1.2.3",
            "category": "engineering",
            "icon": "./icon.png",
            "tools": [{"name": "search"}],
            "rails": {"guard": True},
            "unknown_vendor_key": {"keep": "me"},
        },
    )
    (env.local_root / TEMPLATE_ID / "icon.png").write_bytes(b"png")

    update_agent_template(_base_params())

    manifest = _read_manifest(env.local_root)
    # ``name`` is the package identity (directory id), never the form label
    assert manifest["name"] == TEMPLATE_ID
    assert manifest["display_name"] == {"zh": "新专家名", "en": "新专家名"}
    assert manifest["description"] == "新描述"
    assert manifest["version"] == "1.2.4"
    for key, value in (
        ("category", "engineering"),
        ("icon", "./icon.png"),
        ("tools", [{"name": "search"}]),
        ("rails", {"guard": True}),
        ("unknown_vendor_key", {"keep": "me"}),
    ):
        assert manifest[key] == value, key
    # carried-over non-manifest files survive the swap
    assert (env.local_root / TEMPLATE_ID / "icon.png").read_bytes() == b"png"
    assert (env.local_root / TEMPLATE_ID / "persona" / f"{TEMPLATE_ID}.md").read_text(
        encoding="utf-8"
    ) == "新人设"
    assert env.upserts[-1]["installed"] is True
    assert env.upserts[-1]["source"] == "local"


def test_update_keeps_package_skills_over_workspace_duplicates(env):
    """②⑤ in-package skill wins over a same-named workspace skill."""
    pkg = _make_pkg(env.local_root)
    (pkg / "skills" / "foo").mkdir(parents=True)
    (pkg / "skills" / "foo" / "SKILL.md").write_text("package foo", encoding="utf-8")
    (env.skills_root / "foo").mkdir(parents=True)
    (env.skills_root / "foo" / "SKILL.md").write_text("workspace foo", encoding="utf-8")
    (env.skills_root / "bar").mkdir(parents=True)
    (env.skills_root / "bar" / "SKILL.md").write_text("workspace bar", encoding="utf-8")

    update_agent_template(_base_params(skills=["foo", "bar"]))

    skills_dir = env.local_root / TEMPLATE_ID / "skills"
    assert (skills_dir / "foo" / "SKILL.md").read_text(encoding="utf-8") == "package foo"
    assert (skills_dir / "bar" / "SKILL.md").read_text(encoding="utf-8") == "workspace bar"
    manifest = _read_manifest(env.local_root)
    assert [entry["dir"] for entry in manifest["skills"]] == [
        "./skills/foo",
        "./skills/bar",
    ]


def test_update_missing_skill_fails_without_touching_package(env):
    """② a skill in neither package nor workspace fails; old package intact."""
    pkg = _make_pkg(env.local_root)
    before = (pkg / "manifest.json").read_text(encoding="utf-8")

    with pytest.raises(ValueError, match="skill not found"):
        update_agent_template(_base_params(skills=["nope"]))

    assert (pkg / "manifest.json").read_text(encoding="utf-8") == before
    assert not list(env.local_root.glob(".at_*"))
    assert not list(env.local_root.glob(".*.swapbak"))


def test_update_resolves_legacy_nonflat_skill_from_manifest(env):
    """② imported manifests may park skills outside the flat skills/ root
    (dict ``dir`` entries); the editor round-trips the basename, so the
    update must map it back to the packaged dir instead of failing or
    silently taking a same-named workspace skill.
    """
    pkg = _make_pkg(
        env.local_root,
        manifest_extra={"skills": [{"dir": "./legacy/nested-skill", "mode": "all"}]},
    )
    (pkg / "legacy" / "nested-skill").mkdir(parents=True)
    (pkg / "legacy" / "nested-skill" / "SKILL.md").write_text(
        "packaged-legacy", encoding="utf-8"
    )
    (env.skills_root / "nested-skill").mkdir(parents=True)
    (env.skills_root / "nested-skill" / "SKILL.md").write_text("workspace", encoding="utf-8")

    update_agent_template(_base_params(skills=["nested-skill"]))

    skills_dir = env.local_root / TEMPLATE_ID / "skills"
    assert (skills_dir / "nested-skill" / "SKILL.md").read_text(
        encoding="utf-8"
    ) == "packaged-legacy"
    manifest = _read_manifest(env.local_root)
    assert [entry["dir"] for entry in manifest["skills"]] == ["./skills/nested-skill"]


def test_update_writes_bilingual_persona_into_displayed_slot(env):
    """③ lang-dir layout: edit lands in the reader-preferred face, en intact."""
    pkg = _make_pkg(env.local_root)
    (pkg / "persona" / f"{TEMPLATE_ID}.md").unlink()
    (pkg / "persona" / "zh").mkdir()
    (pkg / "persona" / "en").mkdir()
    (pkg / "persona" / "zh" / f"{TEMPLATE_ID}.md").write_text("旧中文", encoding="utf-8")
    (pkg / "persona" / "en" / f"{TEMPLATE_ID}.md").write_text("old en", encoding="utf-8")

    update_agent_template(_base_params(persona="新中文"))

    persona_dir = env.local_root / TEMPLATE_ID / "persona"
    assert (persona_dir / "zh" / f"{TEMPLATE_ID}.md").read_text(encoding="utf-8") == "新中文"
    assert (persona_dir / "en" / f"{TEMPLATE_ID}.md").read_text(encoding="utf-8") == "old en"
    assert not (persona_dir / f"{TEMPLATE_ID}.md").exists()


def test_update_follows_suffixed_persona_layout(env):
    """③ suffix layout stays suffixed (no flat file shadowing it)."""
    pkg = _make_pkg(env.local_root)
    (pkg / "persona" / f"{TEMPLATE_ID}.md").unlink()
    (pkg / "persona" / f"{TEMPLATE_ID}.zh.md").write_text("旧中文", encoding="utf-8")

    update_agent_template(_base_params(persona="新中文"))

    persona_dir = env.local_root / TEMPLATE_ID / "persona"
    assert (persona_dir / f"{TEMPLATE_ID}.zh.md").read_text(encoding="utf-8") == "新中文"
    assert not (persona_dir / f"{TEMPLATE_ID}.md").exists()


def test_update_reuses_bare_persona_file_and_drops_duplicates(env):
    """③ flat layout: imports re-derive the id but keep the persona filename;
    the edit must land in the echoed file, not a second one the loader would join.
    """
    pkg = _make_pkg(env.local_root)
    (pkg / "persona" / f"{TEMPLATE_ID}.md").rename(pkg / "persona" / "agent-old.md")
    (pkg / "persona" / f"{TEMPLATE_ID}.md").write_text("重复副本", encoding="utf-8")

    update_agent_template(_base_params(persona="新人设"))

    persona_dir = env.local_root / TEMPLATE_ID / "persona"
    assert sorted(p.name for p in persona_dir.glob("*.md")) == ["agent-old.md"]
    assert (persona_dir / "agent-old.md").read_text(encoding="utf-8") == "新人设"


def test_update_reuses_lang_dir_persona_file_and_drops_duplicates(env):
    """③ lang-dir layout: imports keep the original filename while the id is
    re-derived; the edit lands in the echoed file and siblings the loader
    would join are dropped, so the reader echoes the saved text.
    """
    pkg = _make_pkg(env.local_root)
    (pkg / "persona" / f"{TEMPLATE_ID}.md").unlink()
    (pkg / "persona" / "zh").mkdir()
    (pkg / "persona" / "zh" / "agent-old.md").write_text("旧中文", encoding="utf-8")
    (pkg / "persona" / "zh" / "zz-duplicate.md").write_text("重复副本", encoding="utf-8")
    (pkg / "persona" / "en").mkdir()
    (pkg / "persona" / "en" / "agent-old.md").write_text("old en", encoding="utf-8")

    update_agent_template(_base_params(persona="新中文"))

    persona_dir = env.local_root / TEMPLATE_ID / "persona"
    assert sorted(p.name for p in (persona_dir / "zh").glob("*.md")) == ["agent-old.md"]
    assert (persona_dir / "zh" / "agent-old.md").read_text(encoding="utf-8") == "新中文"
    # the other language face is untouched
    assert (persona_dir / "en" / "agent-old.md").read_text(encoding="utf-8") == "old en"
    echoed = package_manager._read_agent_template_persona(  # pylint: disable=protected-access
        env.local_root / TEMPLATE_ID
    )
    assert echoed == "新中文"


def test_update_reuses_suffixed_persona_file_and_drops_duplicates(env):
    """③ suffixed layout: same reuse-and-prune contract for ``*.{lang}.md``."""
    pkg = _make_pkg(env.local_root)
    (pkg / "persona" / f"{TEMPLATE_ID}.md").unlink()
    (pkg / "persona" / "agent-old.zh.md").write_text("旧中文", encoding="utf-8")
    (pkg / "persona" / "zz-duplicate.zh.md").write_text("重复副本", encoding="utf-8")

    update_agent_template(_base_params(persona="新中文"))

    persona_dir = env.local_root / TEMPLATE_ID / "persona"
    assert sorted(p.name for p in persona_dir.glob("*.md")) == ["agent-old.zh.md"]
    assert (persona_dir / "agent-old.zh.md").read_text(encoding="utf-8") == "新中文"
    echoed = package_manager._read_agent_template_persona(  # pylint: disable=protected-access
        env.local_root / TEMPLATE_ID
    )
    assert echoed == "新中文"


def test_update_prunes_same_slot_cn_suffix_beside_zh_target(env):
    """③ the runtime loader maps zh and cn into one slot and joins every file
    in it, so a legacy ``*.cn.md`` sibling of the ``*.zh.md`` write target
    must be pruned or stale text leaks into the runtime persona while the
    editor echo looks correct.
    """
    pkg = _make_pkg(env.local_root)
    (pkg / "persona" / f"{TEMPLATE_ID}.md").unlink()
    (pkg / "persona" / "agent-old.zh.md").write_text("旧中文", encoding="utf-8")
    (pkg / "persona" / "legacy.cn.md").write_text("OLD-CN", encoding="utf-8")
    (pkg / "persona" / "agent-old.en.md").write_text("old en", encoding="utf-8")

    update_agent_template(_base_params(persona="新中文"))

    persona_dir = env.local_root / TEMPLATE_ID / "persona"
    assert (persona_dir / "agent-old.zh.md").read_text(encoding="utf-8") == "新中文"
    assert not (persona_dir / "legacy.cn.md").exists()
    # en is a different runtime slot and stays untouched
    assert (persona_dir / "agent-old.en.md").read_text(encoding="utf-8") == "old en"


def test_update_prunes_nested_markdown_in_lang_dir(env):
    """③ the loader joins a lang dir recursively, so a nested duplicate the
    top-level-only prune missed would be appended to the runtime persona.
    """
    pkg = _make_pkg(env.local_root)
    (pkg / "persona" / f"{TEMPLATE_ID}.md").unlink()
    (pkg / "persona" / "zh").mkdir()
    (pkg / "persona" / "zh" / "agent-old.md").write_text("旧中文", encoding="utf-8")
    (pkg / "persona" / "zh" / "sub").mkdir()
    (pkg / "persona" / "zh" / "sub" / "deep.md").write_text("OLD-DEEP", encoding="utf-8")

    update_agent_template(_base_params(persona="新中文"))

    persona_dir = env.local_root / TEMPLATE_ID / "persona"
    assert sorted(
        p.relative_to(persona_dir).as_posix() for p in persona_dir.rglob("*.md")
    ) == ["zh/agent-old.md"]
    assert (persona_dir / "zh" / "agent-old.md").read_text(encoding="utf-8") == "新中文"


def test_update_skips_empty_lang_dir_and_writes_echoed_face(env):
    """③ an empty lang dir is not a face: the reader echoes the next layout,
    so the writer must not seed a file into the empty dir and strand the
    echoed face with stale content.
    """
    pkg = _make_pkg(env.local_root)
    (pkg / "persona" / f"{TEMPLATE_ID}.md").unlink()
    (pkg / "persona" / "zh").mkdir()  # exists but holds no markdown
    (pkg / "persona" / "en").mkdir()
    (pkg / "persona" / "en" / "agent-old.md").write_text("old en", encoding="utf-8")

    echoed = package_manager._read_agent_template_persona(  # pylint: disable=protected-access
        pkg
    )
    assert echoed == "old en"

    update_agent_template(_base_params(persona="new en"))

    persona_dir = env.local_root / TEMPLATE_ID / "persona"
    assert sorted(
        p.relative_to(persona_dir).as_posix() for p in persona_dir.rglob("*.md")
    ) == ["en/agent-old.md"]
    assert (persona_dir / "en" / "agent-old.md").read_text(encoding="utf-8") == "new en"


def test_update_skips_undecodable_lang_dir_and_writes_readable_face(env):
    """③ a lang dir whose only markdown cannot be decoded is not a face:
    the reader echoes the next readable dir, so the writer must not target
    the broken file — that would put the new persona in the cn slot and
    leave the echoed en face stale at runtime.
    """
    pkg = _make_pkg(env.local_root)
    (pkg / "persona" / f"{TEMPLATE_ID}.md").unlink()
    broken = b"\xff\xfenot utf-8"
    (pkg / "persona" / "zh").mkdir()
    (pkg / "persona" / "zh" / "broken.md").write_bytes(broken)
    (pkg / "persona" / "en").mkdir()
    (pkg / "persona" / "en" / "agent-old.md").write_text("old en", encoding="utf-8")

    echoed = package_manager._read_agent_template_persona(  # pylint: disable=protected-access
        pkg
    )
    assert echoed == "old en"

    update_agent_template(_base_params(persona="new en"))

    persona_dir = env.local_root / TEMPLATE_ID / "persona"
    assert (persona_dir / "en" / "agent-old.md").read_text(encoding="utf-8") == "new en"
    assert (persona_dir / "zh" / "broken.md").read_bytes() == broken


def test_update_targets_readable_bare_file_not_undecodable_sibling(env):
    """③ the write target is the file the reader echoes, so an undecodable
    sibling sorting ahead must not steal the write.
    """
    pkg = _make_pkg(env.local_root)
    (pkg / "persona" / "a-broken.md").write_bytes(b"\xff\xfenot utf-8")

    echoed = package_manager._read_agent_template_persona(  # pylint: disable=protected-access
        pkg
    )
    assert echoed == "旧人设"

    update_agent_template(_base_params(persona="新人设"))

    persona_dir = env.local_root / TEMPLATE_ID / "persona"
    assert sorted(p.name for p in persona_dir.rglob("*.md")) == [f"{TEMPLATE_ID}.md"]
    assert (persona_dir / f"{TEMPLATE_ID}.md").read_text(encoding="utf-8") == "新人设"


def test_update_prunes_lang_dirs_shadowing_suffixed_target(env):
    """③ lang dirs outrank suffixed files in the loader even when the reader
    skips them (no direct markdown): nested dir content must be pruned or it
    shadows the written suffix face at runtime.
    """
    pkg = _make_pkg(env.local_root)
    (pkg / "persona" / f"{TEMPLATE_ID}.md").unlink()
    (pkg / "persona" / "agent-old.zh.md").write_text("旧中文", encoding="utf-8")
    (pkg / "persona" / "zh").mkdir()
    (pkg / "persona" / "zh" / "sub").mkdir()
    (pkg / "persona" / "zh" / "sub" / "nested.md").write_text("OLD-NESTED", encoding="utf-8")

    update_agent_template(_base_params(persona="新中文"))

    persona_dir = env.local_root / TEMPLATE_ID / "persona"
    assert (persona_dir / "agent-old.zh.md").read_text(encoding="utf-8") == "新中文"
    assert not (persona_dir / "zh" / "sub" / "nested.md").exists()
    assert not list(persona_dir.rglob("nested.md"))


def test_update_bare_face_prunes_nested_suffix_shadow(env):
    """③ with a bare write target any suffixed markdown anywhere outranks it
    in the loader (slotted files win over bare ones), so the whole tree
    converges to the single echoed file.
    """
    pkg = _make_pkg(env.local_root)
    (pkg / "persona" / f"{TEMPLATE_ID}.md").rename(pkg / "persona" / "agent-old.md")
    (pkg / "persona" / "legacy").mkdir()
    (pkg / "persona" / "legacy" / "y.en.md").write_text("OLD-EN", encoding="utf-8")

    update_agent_template(_base_params(persona="新人设"))

    persona_dir = env.local_root / TEMPLATE_ID / "persona"
    assert sorted(
        p.relative_to(persona_dir).as_posix() for p in persona_dir.rglob("*.md")
    ) == ["agent-old.md"]
    assert (persona_dir / "agent-old.md").read_text(encoding="utf-8") == "新人设"


def test_update_rejects_package_containing_symlink(env):
    """⑤ symlink anywhere in the package blocks the edit; old package intact."""
    pkg = _make_pkg(env.local_root)
    outside = env.local_root.parent / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (pkg / "skills" / "foo").mkdir(parents=True)
    (pkg / "skills" / "foo" / "link.md").symlink_to(outside)
    before = (pkg / "manifest.json").read_text(encoding="utf-8")

    with pytest.raises(ValueError, match="symbolic link"):
        update_agent_template(_base_params(skills=["foo"]))

    assert (pkg / "manifest.json").read_text(encoding="utf-8") == before


def test_update_runtime_preserve_clear_and_set(env):
    """⑥ absent runtime key preserves stored config; null clears; dict sets."""
    stored = {"provider_name": "codex", "config": {"base_url": "https://x"}}
    _make_pkg(env.local_root, manifest_extra={"runtime": dict(stored)})

    update_agent_template(_base_params())
    assert _read_manifest(env.local_root)["runtime"] == stored

    update_agent_template(_base_params(runtime=None))
    assert "runtime" not in _read_manifest(env.local_root)

    new_runtime = {"provider_name": "codex", "config": {"base_url": "https://y"}}
    update_agent_template(_base_params(runtime=new_runtime))
    manifest = _read_manifest(env.local_root)
    assert manifest["runtime"] == new_runtime
    # harness tag auto-attached once
    assert manifest["tags"].count({"zh": "三方Harness", "en": "External Harness"}) == 1


def test_update_survives_marketplace_upsert_failure(env, monkeypatch):
    """⑦ package already swapped: a failing record refresh must not fail the edit."""
    _make_pkg(env.local_root)

    def _boom(package_id, **kwargs):
        raise OSError("marketplace store locked")

    monkeypatch.setattr(package_manager, "upsert_agent_template_marketplace_entry", _boom)
    update_agent_template(_base_params())

    assert _read_manifest(env.local_root)["display_name"] == {
        "zh": "新专家名",
        "en": "新专家名",
    }


def test_reconcile_restores_template_backup_after_interrupted_swap(env):
    """④ interrupted swap: backup present + target missing rolls back at startup."""
    pkg = _make_pkg(env.local_root, persona="旧人设")
    backup = env.local_root / f".{TEMPLATE_ID}.swapbak"
    pkg.rename(backup)

    handled = reconcile_interrupted_package_swaps(
        package_manager._AGENT_TEMPLATE_KIND  # pylint: disable=protected-access
    )

    assert handled == [TEMPLATE_ID]
    restored = env.local_root / TEMPLATE_ID
    assert (restored / "persona" / f"{TEMPLATE_ID}.md").read_text(encoding="utf-8") == "旧人设"
    assert not backup.exists()


def test_reconcile_sweeps_leftover_template_staging_containers(env):
    """④ crashed staging containers (.at_*) are swept at startup."""
    import os

    _make_pkg(env.local_root)
    leftover = env.local_root / ".at_deadbeef"
    (leftover / TEMPLATE_ID).mkdir(parents=True)
    # Age the leftover past the sweep threshold (1h): fresh containers may
    # belong to a live writer (same guard as the group-side sweep test).
    old = time.time() - 7200
    os.utime(leftover, (old, old))

    reconcile_interrupted_package_swaps(
        package_manager._AGENT_TEMPLATE_KIND  # pylint: disable=protected-access
    )

    assert not leftover.exists()
    assert (env.local_root / TEMPLATE_ID / "manifest.json").is_file()


def test_delete_sweeps_leftover_swap_backup(env, monkeypatch):
    """④ delete must also sweep the swap backup: a leftover one is rolled
    back into place by startup reconcile, resurrecting the deleted expert.
    """
    _make_pkg(env.local_root)
    backup = env.local_root / f".{TEMPLATE_ID}.swapbak"
    backup.mkdir()
    (backup / "manifest.json").write_text("{}", encoding="utf-8")
    removed: list[str] = []
    monkeypatch.setattr(
        package_manager,
        "remove_agent_template_marketplace_entry",
        lambda package_id: removed.append(package_id),
    )

    delete_agent_template({"id": TEMPLATE_ID})

    assert removed == [TEMPLATE_ID]
    assert not (env.local_root / TEMPLATE_ID).exists()
    assert not backup.exists()


def _slow_lock_hook(monkeypatch, delay: float = 0.05):
    """Widen the in-lock window so a racing thread deterministically lands inside it."""
    original = package_manager.read_package_manifest

    def _slow(*args, **kwargs):
        time.sleep(delay)
        return original(*args, **kwargs)

    monkeypatch.setattr(package_manager, "read_package_manifest", _slow)


def _assert_no_swap_residue(local_root) -> None:
    assert not list(local_root.glob(".at_*"))
    assert not list(local_root.glob(".*.swapbak"))


def test_concurrent_updates_same_id_serialize(env, monkeypatch):
    """④ two racing edits of one id both apply, serialized by the package lock.

    The version bump is the serialization witness: each edit reads the
    previous result inside the lock, so 1.0.0 must end at 1.0.2 (a lost
    update or a torn merge would leave 1.0.1 or mismatched label/persona).
    """
    _make_pkg(env.local_root, manifest_extra={"version": "1.0.0"})
    _slow_lock_hook(monkeypatch)

    errors: list[BaseException] = []
    barrier = threading.Barrier(2)

    def _edit(tag: str) -> None:
        try:
            barrier.wait(timeout=5)
            update_agent_template(_base_params(name=f"{tag}名", persona=f"{tag}人设"))
        except BaseException as exc:  # noqa: BLE001 - surfaced by the asserts below
            errors.append(exc)

    threads = [threading.Thread(target=_edit, args=(t,)) for t in ("A", "B")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == []
    manifest = _read_manifest(env.local_root)
    assert manifest["version"] == "1.0.2"
    assert manifest["name"] == TEMPLATE_ID
    winner = manifest["display_name"]["zh"][:1]
    assert manifest["display_name"] == {"zh": f"{winner}名", "en": f"{winner}名"}
    assert (
        env.local_root / TEMPLATE_ID / "persona" / f"{TEMPLATE_ID}.md"
    ).read_text(encoding="utf-8") == f"{winner}人设"
    _assert_no_swap_residue(env.local_root)


def test_update_racing_uninstall_never_leaves_half_package(env, monkeypatch):
    """④ edit vs uninstall interleave: uninstall wins cleanly, no half package."""
    pkg = _make_pkg(env.local_root)
    _slow_lock_hook(monkeypatch)

    removed: list[str] = []
    monkeypatch.setattr(
        package_manager,
        "remove_agent_template_marketplace_entry",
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
        lambda package_id, kind, kind_label: env.local_root / package_id,
    )

    update_errors: list[BaseException] = []
    uninstall_errors: list[BaseException] = []
    started = threading.Event()

    def _update() -> None:
        try:
            started.set()
            update_agent_template(_base_params())
        except BaseException as exc:  # noqa: BLE001 - expected when the dir vanishes mid-swap
            update_errors.append(exc)

    def _uninstall() -> None:
        try:
            started.wait(timeout=5)
            time.sleep(0.02)  # lands while the update sleeps inside the lock
            uninstall_agent_template({"id": TEMPLATE_ID})
        except BaseException as exc:  # noqa: BLE001
            uninstall_errors.append(exc)

    threads = [threading.Thread(target=_update), threading.Thread(target=_uninstall)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert uninstall_errors == []
    assert removed == [TEMPLATE_ID]
    # The uninstall deleted the dir under the staged update; the swap's first
    # rename then fails and propagates — the package is gone, never half-written.
    assert not pkg.exists()
    assert len(update_errors) == 1 and isinstance(update_errors[0], OSError)
    _assert_no_swap_residue(env.local_root)


def test_concurrent_reader_always_sees_whole_package(env, monkeypatch):
    """④ the read side of install/uninstall: a package is never seen half-written.

    The two-step rename may leave the id briefly absent (microseconds between
    the renames); that is tolerated and healed by reconcile on crash. What
    must never happen is a present-but-invalid package.
    """
    pkg = _make_pkg(env.local_root, manifest_extra={"version": "1.0.0"})
    stop = threading.Event()
    violations: list[str] = []
    reads = []

    def _sample():
        """One whole-package read; None when the dir is mid-rename."""
        if not pkg.is_dir():
            return None
        try:
            manifest = json.loads(
                (pkg / "manifest.json").read_text(encoding="utf-8")
            )
            persona_files = list((pkg / "persona").glob("**/*.md"))
        except (OSError, ValueError):
            return None  # dir vanished mid-read: same transient window
        return manifest, persona_files

    def _reader() -> None:
        while not stop.is_set():
            time.sleep(0.001)
            sample = _sample()
            if sample is None:
                continue  # transient rename window
            manifest, persona_files = sample
            if not manifest.get("name") or not persona_files:
                # The swap's first rename can land between the manifest read
                # and the persona glob (glob on a vanished dir yields empty,
                # no OSError): re-sample before crying half package — a
                # genuine violation persists across both reads.
                recheck = _sample()
                if recheck is None or (
                    recheck[0].get("name") and recheck[1]
                ):
                    continue
                violations.append(f"half package: {manifest.get('name')!r}")
            else:
                reads.append(manifest["display_name"])

    reader = threading.Thread(target=_reader)
    reader.start()
    try:
        for round_no in range(5):
            update_agent_template(_base_params(name=f"名{round_no}"))
    finally:
        stop.set()
        reader.join(timeout=10)

    assert violations == []
    assert reads, "reader never saw the package; test would be vacuous"
    _assert_no_swap_residue(env.local_root)

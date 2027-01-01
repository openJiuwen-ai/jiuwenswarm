"""Exercise the packaged ppt-creation metadata through the real Skills APIs."""

from pathlib import Path
import json
import os
import shutil

import pytest

from jiuwenswarm.enterprise.config.preferred_language import bind_preferred_language_memo
from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
from tests.unit_tests.agentserver.test_skill_manager_skill_display import _init_manager


NAME = "ppt-creation"
LEAF = (
    Path(__file__).resolve().parents[3]
    / "jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities"
    / NAME
)


@pytest.mark.asyncio
@pytest.mark.parametrize("enterprise", [False, True])
async def test_ppt_creation_packaged_name_and_description_follow_language(monkeypatch, tmp_path, enterprise):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise" if enterprise else "personal")
    config = tmp_path / "config.yaml"
    config.write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr("jiuwenswarm.common.config.get_config_file", lambda: config)
    local = tmp_path / "skills" / NAME
    local.mkdir(parents=True)
    original_files = {}
    for filename in ("SKILL.md", "skill_display.md"):
        original_files[filename] = (LEAF / filename).read_bytes()
        shutil.copy2(LEAF / filename, local / filename)
    manager = _init_manager(monkeypatch, local.parent, tmp_path / "builtin")
    original = SkillManager._parse_skill_md(local / "SKILL.md")
    assert original is not None
    display = SkillManager._parse_skill_display_md(local)
    assert "预置模板" in display["description_zh"]
    assert "bundled template" in display["description_en"]

    for language, title in (("en", "PPT Creation"), ("zh", "PPT 演示文稿创作"), ("en", "PPT Creation")):
        next_stamp = config.stat().st_mtime_ns + 1_000_000_000
        config.write_text(f"preferred_language: {language}\n", encoding="utf-8")
        os.utime(config, ns=(next_stamp, next_stamp))
        with bind_preferred_language_memo(
            user_id="packaged-skill-test", language=language, preference_language=language,
        ):
            listed = await manager.handle_skills_list({})
            detail = await manager.handle_skills_get({"name": NAME})
        (card,) = [item for item in listed["skills"] if item["name"] == NAME]
        for item in (card, detail):
            assert item["name"] == NAME
            assert item["display_name"] == title
            assert item["display_name_zh"] == "PPT 演示文稿创作"
            assert item["display_name_en"] == "PPT Creation"
            assert item["description"] == display[f"description_{language}"]
            assert item["description_zh"] == display["description_zh"]
            assert item["description_en"] == display["description_en"]
        assert detail["content"] == original["body"]
    for filename, content in original_files.items():
        assert (local / filename).read_bytes() == content


def test_previous_shipped_catalog_version_is_registered():
    """Keep the unmodified pre-localization release eligible for safe refresh."""
    versions = json.loads((LEAF.parents[2] / "legacy_versions.json").read_text(encoding="utf-8"))
    assert {
        "digest": "bfa1469ec94e720bdbff61ff7af1b956242d6224344cba06617b831162a71e76",
        "revision": "c00546704a147e0364155407a446d2f5a50cdf01",
    } in versions.get(NAME, [])

"""Exercise the packaged cross-channel-history-retrieval metadata through the real Skills APIs."""

from pathlib import Path
import json
import os
import shutil

import pytest

from jiuwenswarm.enterprise.config.preferred_language import bind_preferred_language_memo
from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
from tests.unit_tests.agentserver.test_skill_manager_skill_display import _init_manager


NAME = "cross-channel-history-retrieval"
LEAF = (
    Path(__file__).resolve().parents[3]
    / "jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities"
    / NAME
)


@pytest.mark.asyncio
@pytest.mark.parametrize("enterprise", [False, True])
async def test_cross_channel_history_retrieval_packaged_name_and_description_follow_language(monkeypatch, tmp_path, enterprise):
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
    assert "当前上下文或记忆不足时" in display["description_zh"]
    assert "original chat messages" in display["description_en"]

    for language, title in (("en", "Cross-channel History Retrieval"), ("zh", "跨频道历史检索"), ("en", "Cross-channel History Retrieval")):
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
            assert item["display_name_zh"] == "跨频道历史检索"
            assert item["display_name_en"] == "Cross-channel History Retrieval"
            assert item["description"] == display[f"description_{language}"]
            assert item["description_zh"] == display["description_zh"]
            assert item["description_en"] == display["description_en"]
        assert detail["content"] == original["body"]
    for filename, content in original_files.items():
        assert (local / filename).read_bytes() == content


@pytest.mark.asyncio
async def test_history_retrieval_preserves_original_model_description(tmp_path):
    from openjiuwen.harness.prompts import SystemPromptBuilder
    from openjiuwen.harness.rails import SkillUseRail

    local = tmp_path / "skills" / NAME
    local.mkdir(parents=True)
    shutil.copy2(LEAF / "SKILL.md", local / "SKILL.md")
    metadata = SkillManager._parse_skill_md(local / "SKILL.md")
    assert metadata is not None
    original_description = (
        "跨会话检索聊天原文（记忆不足时再用）。在回答任何关于历史事件、日期、人物、过去对话的问题时，"
        "如果记忆中没有相关信息或不足以回答，则需要使用跨会话检索聊天原文。"
        "用 mcp_exec_command 执行 scripts/search_history.py，读 ~/.jiuwenswarm/profile/agent/sessions/*/history.json。"
        "支持 channel、session_id、关键词、时间窗。如果搜索结果不足，尝试用不同的关键词再次搜索。"
    )
    assert metadata["description"] == original_description
    assert "description_cn" not in metadata
    assert metadata["allowed_tools"] == ["mcp_exec_command"]
    assert metadata["body"].startswith("# Cross-channel History Retrieval")

    rail = SkillUseRail(skills_dir=str(local.parent))
    for language in ("en", "cn", "en"):
        rail.system_prompt_builder = SystemPromptBuilder(language=language)
        await rail.reload_skills()
        (skill,) = [item for item in rail.skills if item.name == NAME]
        assert skill.description == original_description


def test_previous_shipped_catalog_version_is_registered():
    """Keep the unmodified pre-localization release eligible for safe refresh."""
    versions = json.loads((LEAF.parents[2] / "legacy_versions.json").read_text(encoding="utf-8"))
    assert {
        "digest": "26efc5d73522e3996849780fa167bc738830120dcf9e380593ef60451169335a",
        "revision": "c00546704a147e0364155407a446d2f5a50cdf01",
    } in versions.get(NAME, [])

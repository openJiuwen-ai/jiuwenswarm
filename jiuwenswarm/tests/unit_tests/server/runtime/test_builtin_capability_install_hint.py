"""内置能力安装冲突的提示与错误码（技能广场误推荐内置能力的用户引导）。

背景：技能广场（hub）可能把平台内置能力（如 swarmskill-creator）当作可安装项
推荐；安装时的重名校验会拒绝。旧文案「请更换名称后安装」具有误导性——内置能力
已经可用且不应被改名副本遮蔽，正确动作是直接使用。
"""

from __future__ import annotations

from pathlib import Path

from jiuwenswarm.common.builtin_skills import (
    builtin_capability_install_hint,
    builtin_catalog_name_conflict,
)


def _make_skills_dir(tmp_path: Path) -> Path:
    skills_dir = tmp_path / "skills"
    catalog = skills_dir / "workswarm-builtin"
    capability = catalog / "references" / "capabilities" / "swarmskill-creator"
    capability.mkdir(parents=True)
    (catalog / "SKILL.md").write_text(
        "---\nname: workswarm-builtin\n---\n\nbuiltin catalog entry\n", encoding="utf-8"
    )
    (capability / "SKILL.md").write_text(
        "---\nname: swarmskill-creator\n---\n\ncapability body\n", encoding="utf-8"
    )
    return skills_dir


def test_builtin_capability_conflict_detected(tmp_path):
    skills_dir = _make_skills_dir(tmp_path)
    assert (
        builtin_catalog_name_conflict(skills_dir, "swarmskill-creator") is not None
    ), "与内置 capability 同名的技能必须被识别为冲突"


def test_non_builtin_name_has_no_conflict(tmp_path):
    skills_dir = _make_skills_dir(tmp_path)
    assert (
        builtin_catalog_name_conflict(skills_dir, "ordinary-skill") is None
    ), "普通名称不应触发内置目录冲突"


def test_install_hint_is_actionable():
    hint = builtin_capability_install_hint("swarmskill-creator")
    assert "内置" in hint, "提示必须说明该技能是内置能力"
    assert "无需安装" in hint, "提示必须给出正确动作（无需安装）"
    assert "可直接在对话中使用" in hint, "提示必须说明可直接使用"
    assert "更换名称" not in hint, "误导性的『更换名称』动作不得再出现"


def test_marketplace_install_uses_dedicated_error_code():
    from jiuwenswarm.server.runtime.skill.skill_manager import (
        ERROR_SKILL_IS_BUILTIN,
        ERROR_SKILL_NAME_CONFLICT,
    )

    assert ERROR_SKILL_IS_BUILTIN == "SKILL_IS_BUILTIN"
    assert ERROR_SKILL_IS_BUILTIN != ERROR_SKILL_NAME_CONFLICT, (
        "内置能力冲突与普通重名必须使用不同错误码，前端才能给出差异化引导"
    )

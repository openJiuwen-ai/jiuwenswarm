# -*- coding: utf-8 -*-
"""SKILL.md frontmatter 标量字段规整契约测试.

YAML 允许把 ``description`` 等标量字段写成 mapping/list；解析层必须统一规整为
字符串再下发，否则前端 React 渲染非字符串子节点会崩溃
（error #31 "Objects are not valid as a React child"）。
"""

from __future__ import annotations

from pathlib import Path

from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager


def _write_skill(tmp_path: Path, frontmatter_body: str) -> Path:
    skill_dir = tmp_path / "bad-skill"
    skill_dir.mkdir()
    md = skill_dir / "SKILL.md"
    md.write_text("---\n" + frontmatter_body + "---\n\n# body\n", encoding="utf-8")
    return md


def test_description_mapping_coerced_to_empty_string(tmp_path: Path) -> None:
    md = _write_skill(tmp_path, "name: bad-skill\ndescription:\n  TODO: fill me\n")
    meta = SkillManager._parse_skill_md_uncached(md)
    assert meta is not None
    assert isinstance(meta["description"], str)
    assert meta["description"] == ""


def test_description_list_coerced_to_empty_string(tmp_path: Path) -> None:
    md = _write_skill(tmp_path, "name: bad-skill\ndescription:\n  - line one\n  - line two\n")
    meta = SkillManager._parse_skill_md_uncached(md)
    assert meta is not None
    assert isinstance(meta["description"], str)
    assert meta["description"] == ""


def test_description_string_preserved(tmp_path: Path) -> None:
    md = _write_skill(tmp_path, "name: bad-skill\ndescription: does weather lookup\n")
    meta = SkillManager._parse_skill_md_uncached(md)
    assert meta is not None
    assert meta["description"] == "does weather lookup"


def test_description_scalar_types_stringified(tmp_path: Path) -> None:
    md = _write_skill(tmp_path, "name: bad-skill\ndescription: 123\n")
    meta = SkillManager._parse_skill_md_uncached(md)
    assert meta is not None
    assert meta["description"] == "123"


def test_name_mapping_falls_back_to_file_stem(tmp_path: Path) -> None:
    md = _write_skill(tmp_path, "name:\n  en: bad-skill\ndescription: ok\n")
    meta = SkillManager._parse_skill_md_uncached(md)
    assert meta is not None
    assert meta["name"] == "SKILL"


def test_version_author_always_strings(tmp_path: Path) -> None:
    md = _write_skill(
        tmp_path,
        "name: bad-skill\ndescription: ok\nversion:\n  major: 1\nauthor: true\n",
    )
    meta = SkillManager._parse_skill_md_uncached(md)
    assert meta is not None
    assert meta["version"] == ""
    assert isinstance(meta["version"], str)
    assert meta["author"] == "True"
    assert isinstance(meta["author"], str)

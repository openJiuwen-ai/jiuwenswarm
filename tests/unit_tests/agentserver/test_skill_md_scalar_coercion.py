# -*- coding: utf-8 -*-
"""SKILL.md frontmatter 标量字段规整契约测试.

YAML 允许把 ``description`` 等标量字段写成 mapping/list；解析层必须统一规整为
字符串再下发，否则前端 React 渲染非字符串子节点会崩溃
（error #31 "Objects are not valid as a React child"）。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from jiuwenswarm.server.runtime.skill import metadata_index
from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager


def _write_skill(tmp_path: Path, frontmatter_body: str) -> Path:
    skill_dir = tmp_path / "bad-skill"
    skill_dir.mkdir()
    md = skill_dir / "SKILL.md"
    md.write_text("---\n" + frontmatter_body + "---\n\n# body\n", encoding="utf-8")
    return md


def _seed_cache(workspace: Path, md: Path, schema: int, metadata: dict) -> Path:
    """按 read_metadata 的落盘格式预写一份缓存条目（模拟旧版本解析器产物）。"""
    absolute = os.path.normcase(os.path.abspath(md))
    index = (
        workspace / "cache/skill-metadata"
        / (hashlib.sha256(absolute.encode()).hexdigest() + ".json")
    )
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_text(
        json.dumps({"schema": schema, "path": absolute,
                    "stamp": metadata_index._stamp(md), "metadata": metadata}),
        encoding="utf-8",
    )
    return index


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


def test_stale_schema1_cache_invalidated(tmp_path: Path, monkeypatch) -> None:
    """旧解析器写下的 schema-1 缓存必须失效重解析。

    升级代码不会改变 SKILL.md 的 mtime/ctime/size/inode，仅靠 stamp 命中的
    持久缓存会把旧解析产物（mapping 型 description）原样下发，前端仍撞
    React error #31——缓存 schema 必须随解析行为升级失效。
    """
    md = _write_skill(tmp_path, "name: bad-skill\ndescription:\n  TODO: fill me\n")
    workspace = tmp_path / "ws"
    monkeypatch.setattr(
        "jiuwenswarm.common.utils.get_user_workspace_dir", lambda: workspace
    )
    index = _seed_cache(
        workspace, md, 1,
        {"name": "bad-skill", "description": {"TODO": "fill me"}},
    )

    meta = SkillManager._read_skill_metadata(md)
    assert meta is not None
    assert isinstance(meta["description"], str), (
        "stale schema-1 cache must not surface a mapping description"
    )
    assert meta["description"] == ""

    # 失效后由新解析路径重写缓存，schema 升级为 2
    rewritten = json.loads(index.read_text(encoding="utf-8"))
    assert rewritten.get("schema") == 2


def test_schema2_cache_hit_skips_reparse(tmp_path: Path, monkeypatch) -> None:
    """schema-2 且 stamp 匹配的缓存直接返回，不重解析（升级不牺牲缓存收益）。"""
    md = _write_skill(tmp_path, "name: bad-skill\ndescription: cached desc\n")
    workspace = tmp_path / "ws"
    monkeypatch.setattr(
        "jiuwenswarm.common.utils.get_user_workspace_dir", lambda: workspace
    )
    _seed_cache(
        workspace, md, 2,
        {"name": "bad-skill", "description": "cached desc"},
    )

    def _parse(path: Path, *, text: str | None = None) -> dict | None:
        raise AssertionError("schema-2 hit must not re-parse")

    meta = metadata_index.read_metadata(md, _parse)
    assert meta is not None
    assert meta["description"] == "cached desc"

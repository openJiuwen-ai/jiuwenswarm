# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""#8130：frontmatter 解析失败的结构化 reason 与独立本地化 detail_key."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.skill.skill_manager import (
    ERROR_SKILL_INVALID_METADATA,
    SkillFrontmatterError,
    SkillManager,
    SkillRpcError,
    parse_skill_frontmatter,
)

_FRONTMATTER_CASES = [
    ("# 没有 frontmatter\n", "missing_header", "skills.errors.frontmatterMissingHeader"),
    ("---\nname: x\ndescription: [未闭合\n---\n", "invalid_yaml", "skills.errors.frontmatterInvalidYaml"),
    ("---\n- just\n- a list\n---\n", "not_object", "skills.errors.frontmatterNotObject"),
]


@pytest.mark.parametrize(("text", "reason", "detail_key"), _FRONTMATTER_CASES)
def test_parse_skill_frontmatter_structured_reason(text: str, reason: str, detail_key: str) -> None:
    with pytest.raises(SkillFrontmatterError) as excinfo:
        parse_skill_frontmatter(text)
    assert excinfo.value.reason == reason
    # 仍是 ValueError，既有 except ValueError 调用方兼容
    assert isinstance(excinfo.value, ValueError)


@pytest.mark.parametrize(("text", "reason", "detail_key"), _FRONTMATTER_CASES)
def test_validate_skill_metadata_maps_frontmatter_detail_key(
    tmp_path: Path, text: str, reason: str, detail_key: str
) -> None:
    md = tmp_path / "SKILL.md"
    md.write_text(text, encoding="utf-8")
    with pytest.raises(SkillRpcError) as excinfo:
        SkillManager._validate_skill_metadata(md)
    assert excinfo.value.code == ERROR_SKILL_INVALID_METADATA
    assert excinfo.value.detail_key == detail_key
    # 独立 key 不再携带中文原文插值参数
    assert "error" not in excinfo.value.detail_params


@pytest.mark.asyncio
async def test_import_upload_invalid_yaml_returns_localized_key(
    manager: SkillManager, tmp_path: Path
) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "broken-yaml/SKILL.md",
            "---\nname: broken-yaml\ndescription: [未闭合\n---\n# Body\n",
        )
    zip_path = tmp_path / "broken-yaml.zip"
    zip_path.write_bytes(buf.getvalue())
    with pytest.raises(SkillRpcError) as excinfo:
        await manager.handle_skills_import_upload({"path": str(zip_path), "overwrite": False})
    assert excinfo.value.detail_key == "skills.errors.frontmatterInvalidYaml"

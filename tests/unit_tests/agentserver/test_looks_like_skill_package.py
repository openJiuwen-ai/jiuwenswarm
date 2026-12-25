# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Skill package detection and validation before file delivery."""

from __future__ import annotations

import zipfile
import zlib
from pathlib import Path
from unittest.mock import AsyncMock, Mock, mock_open

import pytest

from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sfu
from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
    looks_like_skill_package,
)


def _write_zip(path: Path, entries: dict[str, str]) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)


def test_skill_extension_is_skill_package(tmp_path: Path) -> None:
    skill = tmp_path / "demo.skill"
    skill.write_bytes(b"PK\x03\x04not-a-real-zip-but-extension-wins")
    assert looks_like_skill_package(skill) is True
    assert looks_like_skill_package(tmp_path / "demo.skill.zip") is True


def test_zip_with_root_skill_md(tmp_path: Path) -> None:
    path = tmp_path / "pack.zip"
    _write_zip(path, {"SKILL.md": "---\nname: demo\n---\n"})
    assert looks_like_skill_package(path) is True


def test_zip_with_nested_one_level_skill_md(tmp_path: Path) -> None:
    path = tmp_path / "nested.zip"
    _write_zip(path, {"demo-skill/SKILL.md": "---\nname: demo-skill\n---\n"})
    assert looks_like_skill_package(path) is True


def test_zip_without_skill_md_is_ordinary(tmp_path: Path) -> None:
    path = tmp_path / "artifact.zip"
    _write_zip(path, {"readme.txt": "hello", "data/out.csv": "a,b\n"})
    assert looks_like_skill_package(path) is False


def test_zip_deep_skill_md_not_treated_as_package(tmp_path: Path) -> None:
    path = tmp_path / "deep.zip"
    _write_zip(path, {"a/b/SKILL.md": "---\nname: deep\n---\n"})
    assert looks_like_skill_package(path) is False


def test_bad_zip_returns_false(tmp_path: Path) -> None:
    path = tmp_path / "broken.zip"
    path.write_bytes(b"not a zip")
    assert looks_like_skill_package(path) is False


def test_non_archive_extension_false(tmp_path: Path) -> None:
    path = tmp_path / "note.md"
    path.write_text("hello", encoding="utf-8")
    assert looks_like_skill_package(path) is False


def test_missing_path_false(tmp_path: Path) -> None:
    assert looks_like_skill_package(tmp_path / "missing.zip") is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "entry", "content", "language", "reason"),
    [
        ("demo.skill", "demo/SKILL.md", "# Demo", "en", "frontmatter"),
        ("demo.skill", "SKILL.md", "\ufeff---\nname: demo\ndescription: Test\n---\n", "zh", "文件头"),
        ("demo.skill.zip", "SKILL.md", "---\nname: demo\n---\n", "zh", "description"),
        ("demo.zip", "demo/SKILL.md", "---\nname: [\n---\n", "en", "YAML"),
        ("demo.skill", "README.md", "No manifest", "zh", "SKILL.md"),
    ],
)
async def test_invalid_skill_blocks_delivery_until_repacked(
    tmp_path, monkeypatch, filename, entry, content, language, reason,
):
    path = tmp_path / filename
    _write_zip(path, {entry: content})
    ordinary = tmp_path / "notes.zip"
    _write_zip(ordinary, {"notes.txt": "ordinary attachment"})
    upload = Mock(return_value={"download_url": "https://example.org/download"})
    push = AsyncMock(return_value=True)
    history = Mock()
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.obs_file_delivery.build_object_file_download_info",
        upload,
    )
    monkeypatch.setattr("jiuwenswarm.enterprise.team.session_live.publish_team_session_file", lambda msg: False)
    monkeypatch.setattr(sfu, "send_runtime_push", push)
    monkeypatch.setattr("jiuwenswarm.server.runtime.session.session_history.append_history_record", history)
    toolkit = sfu.SendFileToolkit("req", tmp_path.name, "web", project_dir=str(tmp_path), language=language)
    paths = [str(ordinary), str(path)]
    try:
        error = await toolkit.send_file(paths)
        assert filename in error and reason in error
        upload.assert_not_called()
        push.assert_not_awaited()
        history.assert_not_called()

        _write_zip(path, {"demo/SKILL.md": "\n---\nname: demo\ndescription: Example\n---\n# Demo"})
        await toolkit.send_file(paths)
        assert upload.call_count == 2
        push.assert_awaited_once()
        files = push.await_args.args[0]["payload"]["files"]
        assert [item["is_skill_package"] for item in files] == [False, True]
        assert history.call_args.kwargs["extra"]["files"] == files
    finally:
        sfu.clear_sent_files_for_session(tmp_path.name)


@pytest.mark.asyncio
async def test_broken_skill_archive_is_not_sent_as_a_plain_attachment(tmp_path, monkeypatch):
    path = tmp_path / "broken.skill"
    path.write_bytes(b"not a zip")
    push = AsyncMock(return_value=True)
    monkeypatch.setattr(sfu, "send_runtime_push", push)
    toolkit = sfu.SendFileToolkit("req", tmp_path.name, "web", project_dir=str(tmp_path), language="en")
    result = await toolkit.send_file(str(path))
    assert "broken.skill" in result and "ZIP" in result
    push.assert_not_awaited()


def test_preflight_prefers_root_manifest_and_enforces_import_limit(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.skill import skill_manager

    path = tmp_path / "demo.skill"
    _write_zip(path, {"example/SKILL.md": "# Sample", "SKILL.md": "---\nname: demo\ndescription: Test\n---\n"})
    skill_manager.SkillManager.validate_skill_archive_metadata(path)
    monkeypatch.setattr(skill_manager, "_SKILL_ZIP_MAX_SINGLE_FILE_BYTES", 8)
    with pytest.raises(ValueError, match="size limit"):
        skill_manager.SkillManager.validate_skill_archive_metadata(path)


def test_preflight_limits_manifest_read_before_parsing(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.skill import skill_manager

    path = tmp_path / "demo.skill"
    manifest = "---\r\nname: demo\r\ndescription: 示例\r\n---\r\n"
    _write_zip(path, {"SKILL.md": manifest})
    data = manifest.encode("utf-8")
    monkeypatch.setattr(skill_manager, "_SKILL_ZIP_MAX_SINGLE_FILE_BYTES", len(data))
    skill_manager.SkillManager.validate_skill_archive_metadata(path)

    # Model a stream returning one byte more than the size recorded in the directory.
    stream = mock_open(read_data=data + b"x")
    monkeypatch.setattr(zipfile.ZipFile, "open", stream)
    with pytest.raises(ValueError, match="size limit"):
        skill_manager.SkillManager.validate_skill_archive_metadata(path)
    stream.return_value.read.assert_called_once_with(len(data) + 1)


@pytest.mark.parametrize("error", [zlib.error("broken deflate stream"), EOFError()])
def test_preflight_reports_filename_for_unreadable_manifest(tmp_path, monkeypatch, error):
    path = tmp_path / "broken.skill"
    _write_zip(path, {"SKILL.md": "demo"})
    monkeypatch.setattr(zipfile.ZipFile, "open", Mock(side_effect=error))
    toolkit = sfu.SendFileToolkit("req", tmp_path.name, "web", project_dir=str(tmp_path), language="en")
    with pytest.raises(ValueError, match=r"broken\.skill") as exc:
        toolkit._validated_skill_packages([str(path)])
    assert "ZIP" in str(exc.value)

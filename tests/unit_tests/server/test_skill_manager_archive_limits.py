# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Archive extraction budgets for skill packages (zip bomb protection)."""

from __future__ import annotations

import io
import tarfile
import zipfile
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.skill import skill_manager
from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _tar_path(tmp_path: Path, entries: dict[str, bytes]) -> Path:
    tar_path = tmp_path / "artifact.tar"
    with tarfile.open(tar_path, "w") as tf:
        for name, data in entries.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return tar_path


def _tar_gz_path(tmp_path: Path, entries: dict[str, bytes]) -> Path:
    tar_path = tmp_path / "artifact.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        for name, data in entries.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return tar_path


def test_normal_zip_extracts(tmp_path: Path):
    dest = tmp_path / "out"
    data = _zip_bytes({"SKILL.md": b"# skill\n", "sub/a.txt": b"hello"})
    SkillManager._safe_extract_zip_bytes_to_dir(data, dest)
    assert (dest / "SKILL.md").read_bytes() == b"# skill\n"
    assert (dest / "sub" / "a.txt").read_bytes() == b"hello"


def test_zip_rejects_too_many_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(skill_manager, "_ARCHIVE_MAX_ENTRIES", 2)
    dest = tmp_path / "out"
    data = _zip_bytes({"a.txt": b"1", "b.txt": b"2", "c.txt": b"3"})
    with pytest.raises(RuntimeError, match="条目数超过上限"):
        SkillManager._safe_extract_zip_bytes_to_dir(data, dest)


def test_zip_rejects_total_size_over_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(skill_manager, "_ARCHIVE_MAX_TOTAL_BYTES", 10)
    dest = tmp_path / "out"
    data = _zip_bytes({"a.txt": b"0123456789ABC"})
    with pytest.raises(RuntimeError, match="解压后超过上限"):
        SkillManager._safe_extract_zip_bytes_to_dir(data, dest)


def test_zip_rejects_high_compression_ratio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(skill_manager, "_ARCHIVE_MAX_COMPRESSION_RATIO", 2)
    dest = tmp_path / "out"
    data = _zip_bytes({"bomb.txt": b"0" * 4096})
    with pytest.raises(RuntimeError, match="压缩比超过上限"):
        SkillManager._safe_extract_zip_bytes_to_dir(data, dest)


def test_normal_tar_extracts(tmp_path: Path):
    dest = tmp_path / "out"
    tar_path = _tar_path(tmp_path, {"SKILL.md": b"# skill\n", "a/b.txt": b"hi"})
    SkillManager._safe_extract_tar_to_dir(tar_path, dest)
    assert (dest / "SKILL.md").read_bytes() == b"# skill\n"
    assert (dest / "a" / "b.txt").read_bytes() == b"hi"


def test_tar_rejects_too_many_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(skill_manager, "_ARCHIVE_MAX_ENTRIES", 2)
    tar_path = _tar_path(tmp_path, {"a.txt": b"1", "b.txt": b"2", "c.txt": b"3"})
    with pytest.raises(RuntimeError, match="条目数超过上限"):
        SkillManager._safe_extract_tar_to_dir(tar_path, tmp_path / "out")


def test_tar_rejects_total_size_over_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(skill_manager, "_ARCHIVE_MAX_TOTAL_BYTES", 10)
    tar_path = _tar_path(tmp_path, {"a.txt": b"0123456789ABC"})
    with pytest.raises(RuntimeError, match="解压后超过上限"):
        SkillManager._safe_extract_tar_to_dir(tar_path, tmp_path / "out")


def test_tar_gz_rejects_oversized_member_before_extracting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(skill_manager, "_ARCHIVE_MAX_TOTAL_BYTES", 1024)
    tar_path = _tar_gz_path(tmp_path, {"bomb.bin": b"\0" * (2 * 1024 * 1024)})
    dest = tmp_path / "out"
    with pytest.raises(RuntimeError, match="解压后超过上限"):
        SkillManager._safe_extract_tar_to_dir(tar_path, dest)
    assert not (dest / "bomb.bin").exists()

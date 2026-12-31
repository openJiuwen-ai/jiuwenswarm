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


def _zip_bytes(entries: dict[str, bytes], comment: bytes = b"") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
        zf.comment = comment
    return buf.getvalue()


def _forge_zip_eocd_entry_totals(data: bytes, declared: int) -> bytes:
    idx = data.rfind(b"PK\x05\x06")
    assert idx >= 0
    forged = bytearray(data)
    forged[idx + 8 : idx + 10] = declared.to_bytes(2, "little")
    forged[idx + 10 : idx + 12] = declared.to_bytes(2, "little")
    return bytes(forged)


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


def test_zip_entry_count_is_checked_before_opening_zipfile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(skill_manager, "_ARCHIVE_MAX_ENTRIES", 2)
    data = _zip_bytes({"a.txt": b"1", "b.txt": b"2", "c.txt": b"3"})
    dest = tmp_path / "out"

    def _boom(*args, **kwargs):
        raise AssertionError("ZipFile must not be constructed past entry budget")

    monkeypatch.setattr(skill_manager.zipfile, "ZipFile", _boom)
    with pytest.raises(RuntimeError, match="条目数超过上限"):
        SkillManager._safe_extract_zip_bytes_to_dir(data, dest)


def test_zip_path_entry_count_is_checked_before_opening_zipfile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    zip_path = tmp_path / "artifact.zip"
    zip_path.write_bytes(_zip_bytes({"a.txt": b"1", "b.txt": b"2", "c.txt": b"3"}))
    monkeypatch.setattr(skill_manager, "_ARCHIVE_MAX_ENTRIES", 2)

    def _boom(*args, **kwargs):
        raise AssertionError("ZipFile must not be constructed past entry budget")

    monkeypatch.setattr(skill_manager.zipfile, "ZipFile", _boom)
    with pytest.raises(RuntimeError, match="条目数超过上限"):
        SkillManager._safe_extract_zip_to_dir(zip_path, tmp_path / "out")


def test_normal_zip_path_extracts(tmp_path: Path):
    zip_path = tmp_path / "artifact.zip"
    zip_path.write_bytes(_zip_bytes({"SKILL.md": b"# skill\n"}))
    dest = tmp_path / "out"
    SkillManager._safe_extract_zip_to_dir(zip_path, dest)
    assert (dest / "SKILL.md").read_bytes() == b"# skill\n"


def test_zip_with_archive_comment_extracts(tmp_path: Path):
    dest = tmp_path / "out"
    data = _zip_bytes(
        {"SKILL.md": b"# skill\n", "a.txt": b"hi"}, comment=b"skill package"
    )
    SkillManager._safe_extract_zip_bytes_to_dir(data, dest)
    assert (dest / "SKILL.md").read_bytes() == b"# skill\n"
    assert (dest / "a.txt").read_bytes() == b"hi"


def test_zip_forged_eocd_entry_total_does_not_bypass_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # The EOCD total_entries field is attacker-controlled: zipfile parses the
    # central directory by its declared size, so the pre-check must count the
    # actual records instead of trusting the declared total.
    data = _forge_zip_eocd_entry_totals(
        _zip_bytes({"a.txt": b"1", "b.txt": b"2", "c.txt": b"3"}), declared=1
    )
    monkeypatch.setattr(skill_manager, "_ARCHIVE_MAX_ENTRIES", 2)

    def _boom(*args, **kwargs):
        raise AssertionError("ZipFile must not be constructed past entry budget")

    monkeypatch.setattr(skill_manager.zipfile, "ZipFile", _boom)
    with pytest.raises(RuntimeError, match="条目数超过上限"):
        SkillManager._safe_extract_zip_bytes_to_dir(data, tmp_path / "out")


def test_zip_path_forged_eocd_entry_total_does_not_bypass_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    zip_path = tmp_path / "forged.zip"
    zip_path.write_bytes(
        _forge_zip_eocd_entry_totals(
            _zip_bytes({"a.txt": b"1", "b.txt": b"2", "c.txt": b"3"}), declared=1
        )
    )
    monkeypatch.setattr(skill_manager, "_ARCHIVE_MAX_ENTRIES", 2)

    def _boom(*args, **kwargs):
        raise AssertionError("ZipFile must not be constructed past entry budget")

    monkeypatch.setattr(skill_manager.zipfile, "ZipFile", _boom)
    with pytest.raises(RuntimeError, match="条目数超过上限"):
        SkillManager._safe_extract_zip_to_dir(zip_path, tmp_path / "out")


def test_zip_allows_exact_total_size_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(skill_manager, "_ARCHIVE_MAX_TOTAL_BYTES", 10)
    dest = tmp_path / "out"
    data = _zip_bytes({"a.txt": b"0123456789"})
    SkillManager._safe_extract_zip_bytes_to_dir(data, dest)
    assert (dest / "a.txt").read_bytes() == b"0123456789"


def test_zip_allows_exact_entry_count_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(skill_manager, "_ARCHIVE_MAX_ENTRIES", 2)
    dest = tmp_path / "out"
    data = _zip_bytes({"a.txt": b"1", "b.txt": b"2"})
    SkillManager._safe_extract_zip_bytes_to_dir(data, dest)
    assert (dest / "a.txt").read_bytes() == b"1"


def test_tar_pax_long_name_header_counts_toward_decompressed_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # A PAX extended header for a long name is read by tarfile before any member
    # is returned; the stream budget must reject it without extracting files.
    tar_path = tmp_path / "pax.tar.gz"
    with tarfile.open(tar_path, "w:gz", format=tarfile.PAX_FORMAT) as tf:
        payload = b"x"
        info = tarfile.TarInfo(name="a" * 400)
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    monkeypatch.setattr(skill_manager, "_ARCHIVE_MAX_TOTAL_BYTES", 950)
    dest = tmp_path / "out"
    with pytest.raises(RuntimeError, match="解压后超过上限"):
        SkillManager._safe_extract_tar_to_dir(tar_path, dest)
    assert not list(dest.rglob("*"))


def test_tar_gz_rejects_dot_member_over_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    tar_path = tmp_path / "dot-member.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        payload = b"\0" * (16 * 1024)
        info = tarfile.TarInfo(name=".")
        info.type = tarfile.REGTYPE
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    monkeypatch.setattr(skill_manager, "_ARCHIVE_MAX_TOTAL_BYTES", 8 * 1024)
    dest = tmp_path / "out"
    with pytest.raises(RuntimeError, match="解压后超过上限"):
        SkillManager._safe_extract_tar_to_dir(tar_path, dest)
    assert not (dest / "after.txt").exists()


def test_tar_allows_exact_entry_count_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(skill_manager, "_ARCHIVE_MAX_ENTRIES", 2)
    tar_path = _tar_path(tmp_path, {"a.txt": b"1", "b.txt": b"2"})
    dest = tmp_path / "out"
    SkillManager._safe_extract_tar_to_dir(tar_path, dest)
    assert (dest / "a.txt").read_bytes() == b"1"
    assert (dest / "b.txt").read_bytes() == b"2"

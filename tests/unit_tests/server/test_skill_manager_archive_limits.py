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


def _with_zip64_records(
    data: bytes,
    *,
    forge_entries: int | None = None,
    forge_size_cd: int | None = None,
    forge_offset_cd: int | None = None,
    gap: int = 0,
) -> bytes:
    """Insert ZIP64 EOCD + locator before EOCD (optionally forged / with padding)."""
    eocd_start = len(data) - 22
    eocd = bytearray(data[eocd_start:])
    size_cd = int.from_bytes(eocd[12:16], "little")
    offset_cd = int.from_bytes(eocd[16:20], "little")
    entries_total = int.from_bytes(eocd[10:12], "little")
    zip64_eocd = (
        b"PK\x06\x06"
        + (44).to_bytes(8, "little")
        + (45).to_bytes(2, "little") * 2
        + (0).to_bytes(4, "little") * 2
        + entries_total.to_bytes(8, "little") * 2
        + size_cd.to_bytes(8, "little")
        + offset_cd.to_bytes(8, "little")
    )
    assert len(zip64_eocd) == 56
    locator = (
        b"PK\x06\x07"
        + (0).to_bytes(4, "little")
        + eocd_start.to_bytes(8, "little")
        + (1).to_bytes(4, "little")
    )
    assert len(locator) == 20
    if forge_entries is not None:
        eocd[8:10] = forge_entries.to_bytes(2, "little")
        eocd[10:12] = forge_entries.to_bytes(2, "little")
    if forge_size_cd is not None:
        eocd[12:16] = forge_size_cd.to_bytes(4, "little")
    if forge_offset_cd is not None:
        eocd[16:20] = forge_offset_cd.to_bytes(4, "little")
    return data[:eocd_start] + zip64_eocd + b"\x00" * gap + locator + bytes(eocd)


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


def test_zip_zip64_declaration_overrides_non_sentinel_eocd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # zipfile._EndRecData64 uses a valid locator/ZIP64 EOCD even when the plain
    # EOCD fields are not sentinels: a forged small plain declaration must not
    # hide the real central directory from the pre-check.
    data = _with_zip64_records(
        _zip_bytes({"a.txt": b"1", "b.txt": b"2", "c.txt": b"3"}),
        forge_entries=1,
        forge_size_cd=46,
        forge_offset_cd=0,
    )
    monkeypatch.setattr(skill_manager, "_ARCHIVE_MAX_ENTRIES", 2)

    def _boom(*args, **kwargs):
        raise AssertionError("ZipFile must not be constructed past entry budget")

    monkeypatch.setattr(skill_manager.zipfile, "ZipFile", _boom)
    with pytest.raises(RuntimeError, match="条目数超过上限"):
        SkillManager._safe_extract_zip_bytes_to_dir(data, tmp_path / "out")


def test_zip_zip64_gap_before_locator_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # ZIP64 EOCD separated from its locator (reloff layout) has version-dependent
    # parsing: the pre-check must refuse instead of passing an unscanned archive.
    data = _with_zip64_records(
        _zip_bytes({"a.txt": b"1", "b.txt": b"2", "c.txt": b"3"}),
        forge_entries=0xFFFF,
        forge_size_cd=0xFFFFFFFF,
        forge_offset_cd=0xFFFFFFFF,
        gap=128,
    )
    monkeypatch.setattr(skill_manager, "_ARCHIVE_MAX_ENTRIES", 2)

    def _boom(*args, **kwargs):
        raise AssertionError("ZipFile must not be constructed past entry budget")

    monkeypatch.setattr(skill_manager.zipfile, "ZipFile", _boom)
    with pytest.raises(RuntimeError, match="ZIP64 结构非法"):
        SkillManager._safe_extract_zip_bytes_to_dir(data, tmp_path / "out")


def test_zip_path_zip64_gap_before_locator_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    zip_path = tmp_path / "zip64-gap.zip"
    zip_path.write_bytes(
        _with_zip64_records(
            _zip_bytes({"a.txt": b"1", "b.txt": b"2", "c.txt": b"3"}),
            forge_size_cd=0xFFFFFFFF,
            forge_offset_cd=0xFFFFFFFF,
            gap=64,
        )
    )
    monkeypatch.setattr(skill_manager, "_ARCHIVE_MAX_ENTRIES", 2)

    def _boom(*args, **kwargs):
        raise AssertionError("ZipFile must not be constructed past entry budget")

    monkeypatch.setattr(skill_manager.zipfile, "ZipFile", _boom)
    with pytest.raises(RuntimeError, match="ZIP64 结构非法"):
        SkillManager._safe_extract_zip_to_dir(zip_path, tmp_path / "out")


def test_zip_with_adjacent_zip64_record_extracts(tmp_path: Path):
    # A well-formed adjacent ZIP64 EOCD + locator must still extract normally.
    data = _with_zip64_records(_zip_bytes({"SKILL.md": b"# skill\n", "a.txt": b"hi"}))
    dest = tmp_path / "out"
    SkillManager._safe_extract_zip_bytes_to_dir(data, dest)
    assert (dest / "SKILL.md").read_bytes() == b"# skill\n"
    assert (dest / "a.txt").read_bytes() == b"hi"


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

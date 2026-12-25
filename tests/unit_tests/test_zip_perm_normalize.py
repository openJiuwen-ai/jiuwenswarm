# -*- coding: utf-8 -*-
"""zipfile 权限归一化（normalize_extracted_perms / safe_extractall）单测。

覆盖 env 开关解析、成员域作用域收敛（既有文件不被触碰）、越界成员防逃逸、
safe_extractall 集成。chmod 位语义断言仅 POSIX 有效（Windows 的 os.chmod
只支持只读位，S_IMODE 不回 0600/0700），作用域与防逃逸断言全平台执行。
"""

import os
import sys
import zipfile

import pytest

from jiuwenswarm.common.utils import (
    _normalize_zip_perms_enabled,
    normalize_extracted_perms,
    safe_extractall,
)

IS_POSIX = os.name == "posix"


@pytest.fixture(autouse=True)
def _enable_normalize(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_NORMALIZE_ZIP_PERMS", "1")
    yield


@pytest.fixture()
def _umask_077():
    """解压落盘权限可控：CPython zipfile 不恢复 zip 内权限位，落盘 = 0666/0777 & ~umask；
    显式 077 使文件落 0600、目录落 0700，归一化才有事可做（环境无关）。"""
    if not IS_POSIX:
        yield
        return
    old = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(old)


def _make_zip(path, members):
    """members: [(name, external_attr_or_None, data)]"""
    with zipfile.ZipFile(path, "w") as zf:
        for name, attr, data in members:
            if attr is None:
                zf.writestr(name, data)
            else:
                info = zipfile.ZipInfo(name)
                info.external_attr = attr << 16
                zf.writestr(info, data)


def test_env_switch_parsing(monkeypatch):
    for value in ("1", "true", "YES", "on"):
        monkeypatch.setenv("JIUWENSWARM_NORMALIZE_ZIP_PERMS", value)
        assert _normalize_zip_perms_enabled() is True
    for value in ("", "0", "false", "no", "off", "whatever"):
        monkeypatch.setenv("JIUWENSWARM_NORMALIZE_ZIP_PERMS", value)
        assert _normalize_zip_perms_enabled() is False
    monkeypatch.delenv("JIUWENSWARM_NORMALIZE_ZIP_PERMS", raising=False)
    assert _normalize_zip_perms_enabled() is False


def test_disabled_env_is_noop(tmp_path, monkeypatch):
    monkeypatch.delenv("JIUWENSWARM_NORMALIZE_ZIP_PERMS", raising=False)
    target = tmp_path / "out"
    target.mkdir()
    zp = tmp_path / "a.zip"
    _make_zip(str(zp), [("f.txt", 0o600, "x")])
    with zipfile.ZipFile(str(zp)) as zf:
        assert safe_extractall(zf, str(target)) == 0


def test_scope_limited_to_members(tmp_path):
    """解压根下既有私有文件不在本次成员内时，绝不被触碰。"""
    target = tmp_path / "out"
    target.mkdir()
    private = target / "pre_existing.env"
    private.write_text("secret")
    if IS_POSIX:
        os.chmod(str(private), 0o600)
    zp = tmp_path / "a.zip"
    _make_zip(str(zp), [("sub/data.txt", 0o600, "x")])
    with zipfile.ZipFile(str(zp)) as zf:
        normalize_extracted_perms(str(target), members=zf.namelist())
    assert private.exists()
    if IS_POSIX:
        stat_mode = os.stat(str(private)).st_mode & 0o777
        assert stat_mode == 0o600


@pytest.mark.skipif(not IS_POSIX, reason="chmod 位语义仅 POSIX 可断言")
def test_posix_member_modes_normalized(tmp_path, _umask_077):
    target = tmp_path / "out"
    target.mkdir(parents=True)
    zp = tmp_path / "a.zip"
    _make_zip(
        str(zp),
        [("f.txt", 0o600, "x"), ("d/", 0o40700, ""), ("g.txt", 0o644, "y")],
    )
    with zipfile.ZipFile(str(zp)) as zf:
        # 先真实解压（umask 077 下文件落 0600、目录落 0700——zipfile 不恢复
        # zip 内权限位），再对解压产物做归一化。
        zf.extractall(str(target))
        fixed = normalize_extracted_perms(str(target), members=zf.namelist())
    assert fixed == 3  # 两个 0600 文件 + 一个 0700 目录
    assert (os.stat(str(target / "f.txt")).st_mode & 0o777) == 0o644
    assert (os.stat(str(target / "d")).st_mode & 0o777) == 0o755
    assert (os.stat(str(target / "g.txt")).st_mode & 0o777) == 0o644


def test_escape_members_dropped(tmp_path):
    """含 .. 段/绝对路径成员按 zipfile 清洗规则归位，绝不越出 root。"""
    target = tmp_path / "out"
    target.mkdir()
    sentinel = tmp_path / "outside.txt"
    sentinel.write_text("do-not-touch")
    zp = tmp_path / "a.zip"
    _make_zip(
        str(zp),
        [("../outside.txt", 0o600, "x"), ("/abs.txt", 0o600, "y"), ("ok.txt", 0o600, "z")],
    )
    with zipfile.ZipFile(str(zp)) as zf:
        safe_extractall(zf, str(target))
    # zipfile 解压自身已清洗越界成员；归一化的候选集也只落在 root 内。
    assert sentinel.read_text() == "do-not-touch"
    assert (target / "ok.txt").exists()


def test_safe_extractall_integration_scope(tmp_path, _umask_077):
    """safe_extractall：解压 + 成员域归一化，既有文件保持原样。"""
    target = tmp_path / "out"
    target.mkdir()
    keep = target / "keep.txt"
    keep.write_text("keep")
    if IS_POSIX:
        os.chmod(str(keep), 0o600)
    zp = tmp_path / "a.zip"
    _make_zip(str(zp), [("m.txt", 0o600, "data")])
    with zipfile.ZipFile(str(zp)) as zf:
        fixed = safe_extractall(zf, str(target))
    assert (target / "m.txt").exists()
    assert keep.read_text() == "keep"
    if IS_POSIX:
        # umask 077 下 m.txt 落盘 0600，归一化修复为 0644；既有 keep.txt 不被触碰。
        assert fixed == 1
        assert (os.stat(str(target / "m.txt")).st_mode & 0o777) == 0o644
        assert (os.stat(str(keep)).st_mode & 0o777) == 0o600
    else:
        assert fixed == 0


@pytest.mark.skipif(not IS_POSIX, reason="POSIX 反斜杠文件名语义")
def test_posix_backslash_member_name_preserved(tmp_path, _umask_077):
    """POSIX 上 zipfile 不把 '\\' 当分隔符：成员 a\\b.txt 是单个文件名，
    候选重建必须与之对应，不得拆成 a/b.txt（检视意见回归）。"""
    target = tmp_path / "out"
    target.mkdir(parents=True)
    zp = tmp_path / "a.zip"
    _make_zip(str(zp), [("a\\b.txt", 0o600, "x"), ("sub/c.txt", 0o600, "y")])
    with zipfile.ZipFile(str(zp)) as zf:
        zf.extractall(str(target))
        members = zf.namelist()
    fixed = normalize_extracted_perms(str(target), members=members)
    # umask 077 下解压落盘：a\b.txt 0600、sub/ 0700（zipfile 不恢复 zip 内
    # 权限位，目录落 0777&~umask）、sub/c.txt 0600——成员路径重建逐段纳入
    # 父目录 sub/，三项全部归一化；不存在也不触碰 a/ 目录。
    assert fixed == 3
    assert (os.stat(str(target / "a\\b.txt")).st_mode & 0o777) == 0o644
    assert not os.path.exists(str(target / "a"))
    assert (os.stat(str(target / "sub")).st_mode & 0o777) == 0o755
    assert (os.stat(str(target / "sub" / "c.txt")).st_mode & 0o777) == 0o644

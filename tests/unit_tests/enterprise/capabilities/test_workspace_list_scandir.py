# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""workspace list_tree contract tests（iterdir → os.scandir 等价性）."""

from __future__ import annotations

import mimetypes
import os
import stat
from pathlib import Path

import pytest

from jiuwenswarm.enterprise.capabilities.workspace.service import (
    WorkspaceError,
    WorkspaceService,
)

_WS = "agent/workspace"


def _make_tree(tenant: Path) -> None:
    demo = tenant / _WS / "projects" / "demo"
    demo.mkdir(parents=True)
    (demo / "task.txt").write_text("payload", encoding="utf-8")
    upload = tenant / _WS / "uploads"
    upload.mkdir(parents=True)
    (upload / "upload.bin").write_bytes(b"\x00\x01")
    (tenant / "Beta").mkdir()
    (tenant / "alpha.txt").write_text("payload", encoding="utf-8")
    (tenant / "Zebra.md").write_text("z", encoding="utf-8")


def _entry(entries: list[dict], name: str) -> dict:
    return next(e for e in entries if e["name"] == name)


def test_list_tree_orders_and_fields(tmp_path: Path) -> None:
    # .md 的 mime 映射不在部分 Python 版本的内建表里（由系统 mime 文件补充），
    # 显式注册一次，让断言不依赖运行环境。
    mimetypes.add_type("text/markdown", ".md")
    tenant = tmp_path / "tenant"
    _make_tree(tenant)
    link = tenant / "link"
    try:
        link.symlink_to(tenant / "Beta", target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation requires privilege on this platform")

    svc = WorkspaceService(tenant_root=tenant)
    data = svc.list_tree("")

    names = [e["name"] for e in data["entries"]]
    # 目录（含指向目录的符号链接）在前、文件在后，组内按 name.lower() 排序。
    assert names == ["agent", "Beta", "link", "alpha.txt", "Zebra.md"]

    agent = _entry(data["entries"], "agent")
    assert agent["is_dir"] is True
    assert agent["size_bytes"] is None
    assert agent["zone"] == "other"
    assert agent["deletable"] is False

    alpha = _entry(data["entries"], "alpha.txt")
    assert alpha["is_dir"] is False
    assert alpha["size_bytes"] == 7
    assert alpha["mtime_ms"] > 0
    assert alpha["zone"] == "other"
    assert alpha["deletable"] is False
    assert alpha["mime_hint"] == "text/plain"

    zebra = _entry(data["entries"], "Zebra.md")
    assert zebra["is_dir"] is False
    assert zebra["mime_hint"] == "text/markdown"


def test_list_tree_subpath_zone_and_deletable(tmp_path: Path) -> None:
    tenant = tmp_path / "tenant"
    _make_tree(tenant)
    svc = WorkspaceService(tenant_root=tenant)

    projects = svc.list_tree(f"{_WS}/projects")
    assert [e["name"] for e in projects["entries"]] == ["demo"]
    demo = projects["entries"][0]
    assert demo["relative_path"] == f"{_WS}/projects/demo"
    assert demo["is_dir"] is True
    assert demo["zone"] == "session_workspace"
    assert demo["deletable"] is True

    task = svc.list_tree(f"{_WS}/projects/demo")["entries"][0]
    assert task["name"] == "task.txt"
    assert task["size_bytes"] == 7
    assert task["zone"] == "session_workspace"
    assert task["deletable"] is True

    upload = svc.list_tree(f"{_WS}/uploads")["entries"][0]
    assert upload["name"] == "upload.bin"
    assert upload["size_bytes"] == 2
    assert upload["zone"] == "artifact"
    assert upload["deletable"] is True


def test_list_tree_missing_paths(tmp_path: Path) -> None:
    missing = tmp_path / "missing" / "tenant"
    svc = WorkspaceService(tenant_root=missing)
    # 根目录未物化：空列表，避免前端整页失败。
    assert svc.list_tree("") == {"relative_path": "", "entries": []}

    tenant = tmp_path / "tenant"
    _make_tree(tenant)
    svc = WorkspaceService(tenant_root=tenant)
    # 未物化的子路径同样返回空列表（本线契约：缺失不报错）。
    assert svc.list_tree("nope") == {"relative_path": "nope", "entries": []}
    with pytest.raises(WorkspaceError) as ei:
        svc.list_tree("alpha.txt")
    assert ei.value.code == "BAD_REQUEST"


def test_list_tree_skips_broken_symlink(tmp_path: Path) -> None:
    tenant = tmp_path / "tenant"
    _make_tree(tenant)
    dead = tenant / "dead.link"
    try:
        dead.symlink_to(tenant / "missing-target")
    except OSError:
        pytest.skip("symlink creation requires privilege on this platform")

    data = WorkspaceService(tenant_root=tenant).list_tree("")
    names = [e["name"] for e in data["entries"]]
    # stat 失败的条目跳过（含失效符号链接），不影响其余条目。
    assert "dead.link" not in names
    assert "alpha.txt" in names


def test_list_tree_skips_unstattable_entry_and_keeps_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 排序键遇无法访问的条目（如成环符号链接 stat 抛 ELOOP）按文件参与排序，
    # 循环体 stat 失败跳过该条目，其余条目正常返回且每条目只 stat 一次——
    # 与改用 os.scandir 前的逐条目容错语义一致。
    tenant = tmp_path / "tenant"
    _make_tree(tenant)

    class _Good:
        def __init__(self, name: str, is_dir: bool) -> None:
            self.name = name
            self._is_dir = is_dir
            self.stat_calls = 0

        def is_dir(self) -> bool:
            return self._is_dir

        def stat(self):
            self.stat_calls += 1
            return os.stat_result(
                (stat.S_IFREG, 0, 0, 0, 0, 0, 7, 0.0, 1000.0, 1000.0)
            )

    class _Broken:
        name = "zz-broken"

        def is_dir(self) -> bool:
            raise OSError(40, "Too many levels of symbolic links")

        def stat(self):
            raise OSError(40, "Too many levels of symbolic links")

    class _Scan:
        def __init__(self, entries: list) -> None:
            self._entries = entries

        def __enter__(self):
            return iter(self._entries)

        def __exit__(self, *exc) -> bool:
            return False

    goods = [_Good("Beta", True), _Good("alpha.txt", False)]
    monkeypatch.setattr(os, "scandir", lambda path: _Scan([*goods, _Broken()]))

    data = WorkspaceService(tenant_root=tenant).list_tree("")

    assert [e["name"] for e in data["entries"]] == ["Beta", "alpha.txt"]
    assert all(g.stat_calls == 1 for g in goods)

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""按投递回执查找已被改名 / 移动的文件（契约见 harness S_30 不变量 7）。

``mv`` 不更新 mtime，flash / code 的产物检测看不到它。回执里已有每个投递文件的路径、
大小、mtime 与 sha256，原路径消失时据此在磁盘上找到同一份文件。
"""

from __future__ import annotations

import hashlib
import logging
import os
import stat
from collections import deque
from collections.abc import Iterator
from typing import Any

logger = logging.getLogger(__name__)

# 单次查找的文件数上限（与产物检测 MAX_SCAN_FILES 同量级）。
MAX_SCAN_FILES = 2000
_SKIPPED_DIRS = frozenset({"node_modules", "__pycache__", "site-packages"})


def find_moved_files(records: list[dict[str, Any]], workspace_dir: str = "") -> list[str]:
    """返回原路径已消失的投递文件的当前路径；``records`` 为投递文件最后已知的版本记录。

    大小、mtime、内容三者一致才算同一份文件。空文件内容都相同，无从辨认，不查找；
    同内容的投递文件仍在原处时用户已有可用卡片，也不查找。同步磁盘操作，须放到线程中执行。
    """
    available = {record["sha256"] for record in records if os.path.exists(record["path"])}
    missing = [
        record for record in records
        if record["size"] > 0 and record["sha256"] and record["sha256"] not in available
    ]
    found: list[str] = []
    for path, size, mtime_ns in _iter_files(_search_roots(missing, workspace_dir)):
        same_version = [
            record for record in missing
            if (record["size"], record["mtime_ns"]) == (size, mtime_ns)
        ]
        digest = _sha256(path) if same_version else ""
        match = next((record for record in same_version if record["sha256"] == digest), None)
        if match is None:
            continue
        logger.info("[MovedFileLookup] delivered file moved: %s -> %s", match["path"], path)
        found.append(path)
        missing.remove(match)
        if not missing:
            break
    return found


def refresh_record(record: dict[str, Any]) -> dict[str, Any]:
    """文件仍在原路径但已被改写时，返回当前版本的记录；未变化或已消失时原样返回。"""
    try:
        info = os.stat(record["path"])
    except OSError:
        return record
    if (record["size"], record["mtime_ns"]) == (info.st_size, info.st_mtime_ns):
        return record
    digest = _sha256(record["path"])
    if digest is None:  # 暂时读不了（如被占用），留待下次收尾再更新
        return record
    return {**record, "size": info.st_size, "mtime_ns": info.st_mtime_ns, "sha256": digest}


def _search_roots(missing: list[dict[str, Any]], workspace_dir: str) -> list[str]:
    """文件原所在目录（目录整体改名时取上一级），以及当前请求的工作区。"""
    roots: list[str] = []
    for record in missing:
        parent = os.path.dirname(record["path"])
        roots.append(parent if os.path.isdir(parent) else os.path.dirname(parent))
    if missing and workspace_dir:
        roots.append(os.path.realpath(workspace_dir))
    return list(dict.fromkeys(roots))


def _iter_files(roots: list[str]) -> Iterator[tuple[str, int, int]]:
    """广度优先列出 (路径, 大小, mtime_ns)，跳过隐藏目录与依赖 / 缓存目录，不跟随符号链接。"""
    count = 0
    visited: set[str] = set()
    queue = deque(roots)
    while queue:
        directory = queue.popleft()
        if os.path.normcase(directory) in visited:
            continue
        visited.add(os.path.normcase(directory))
        try:
            with os.scandir(directory) as entries:
                paths = [entry.path for entry in entries if not entry.is_symlink()]
        except OSError as exc:
            logger.debug("[MovedFileLookup] skip directory %s: %s", directory, exc)
            continue
        for path in paths:
            try:
                info = os.stat(path)
            except OSError:
                continue
            if stat.S_ISDIR(info.st_mode):
                name = os.path.basename(path)
                if not name.startswith(".") and name not in _SKIPPED_DIRS:
                    queue.append(path)
            elif stat.S_ISREG(info.st_mode):
                if count >= MAX_SCAN_FILES:
                    logger.warning(
                        "[MovedFileLookup] stopped at MAX_SCAN_FILES=%d, roots=%s",
                        MAX_SCAN_FILES, roots,
                    )
                    return
                count += 1
                yield path, info.st_size, info.st_mtime_ns


def _sha256(path: str) -> str | None:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as stream:
            for block in iter(lambda: stream.read(65536), b""):
                digest.update(block)
    except OSError:
        return None
    return digest.hexdigest()

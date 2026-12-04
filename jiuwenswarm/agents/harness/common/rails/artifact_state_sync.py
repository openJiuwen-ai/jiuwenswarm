# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""产物后处理改写文件后的工具读登记再观测。

仅由 write/edit 类工具的产物 hook 调用：这两类工具在 invoke 结束时刚刷新过
读登记，hook 前后的差异只可能来自后处理改写。完整覆盖的本地文本文件重读
内容并刷新登记；部分读与超过 8 MiB 的文件只同步 mtime/size，content 置
None，保留 read_ranges/total_lines/is_partial；Office、沙箱、二进制保持
原守卫。
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from openjiuwen.core.common.logging import logger


def _decode_text(raw: bytes) -> str | None:
    """按 stock Read/EditFileTool 的编码探测解码并做 LF 归一化；失败返回 None。"""
    try:
        if raw[:2] == b"\xff\xfe":
            return raw.decode("utf-16-le").replace("\r\n", "\n")
        return raw.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return None


def _is_complete_state(state: Any) -> bool:
    """read_ranges 并集是否覆盖 [1, total_lines]（与 stock WriteFileTool 同口径）。"""
    total_lines = int(getattr(state, "total_lines", 0) or 0)
    if total_lines == 0:
        return True
    covered_until = 0
    for start, end in sorted(getattr(state, "read_ranges", None) or []):
        if start > covered_until + 1:
            return False
        covered_until = max(covered_until, end)
        if covered_until >= total_lines:
            return True
    return False


def _read_if_changed(
    path: str, mtime_ns: int, size_bytes: int, read_content: bool
) -> tuple[bytes | None, int, int] | None:
    """stat 与登记快照不一致时返回当前 stat（可选原始字节），否则返回 None。"""
    try:
        stat = os.stat(path)
        if stat.st_mtime_ns == mtime_ns and stat.st_size == size_bytes:
            return None
        if not read_content:
            return None, stat.st_mtime_ns, stat.st_size
        # 读出内容时以句柄 stat 为准，避免 stat/open 之间的改动让内容与快照不同源。
        with open(path, "rb") as file:
            stat = os.fstat(file.fileno())
            if stat.st_mtime_ns == mtime_ns and stat.st_size == size_bytes:
                return None
            if stat.st_size > _MAX_RESYNC_READ_BYTES:
                return None, stat.st_mtime_ns, stat.st_size
            raw = file.read()
    except OSError:
        return None
    return raw, stat.st_mtime_ns, stat.st_size


def _get_tool_cwd() -> str:
    try:
        from openjiuwen.core.sys_operation.cwd import get_cwd

        return str(get_cwd() or "")
    except Exception:  # noqa: BLE001
        return ""


def _candidate_abs_paths(path: str) -> list[str]:
    expanded = os.path.expanduser(path)
    if expanded.startswith(("\\\\", "//", "/")) or os.path.isabs(expanded):
        return [expanded]
    candidates = [os.path.abspath(expanded)]
    work_dir = _get_tool_cwd()
    if work_dir:
        candidates.insert(
            0,
            str((Path(work_dir).expanduser().resolve() / expanded).resolve()),
        )
    return candidates


def _resolve_key(
    path: str,
    registry: dict[str, Any],
    norm_index: dict[str, str] | None,
) -> tuple[str | None, dict[str, str] | None]:
    key = path if path in registry else None
    if key is None:
        if norm_index is None:
            norm_index = {
                os.path.normcase(os.path.abspath(k)): k for k in list(registry)
            }
        for candidate in _candidate_abs_paths(path):
            key = norm_index.get(os.path.normcase(candidate))
            if key is not None:
                break
    return key, norm_index


def collect_synced_paths(paths: Iterable[str]) -> set[str]:
    """返回进入 hook 前登记快照与磁盘仍一致的原始路径。"""
    try:
        from openjiuwen.harness.tools.filesystem import (
            _FILE_READ_REGISTRY,
            _is_office_doc_path,
            _is_unc_path,
        )
    except ImportError:
        return set()

    synced: set[str] = set()
    norm_index: dict[str, str] | None = None
    for raw_path in paths:
        try:
            path = str(raw_path or "").strip()
            if not path:
                continue
            key, norm_index = _resolve_key(path, _FILE_READ_REGISTRY, norm_index)
            if key is None or _is_unc_path(key) or _is_office_doc_path(key):
                continue
            state = _FILE_READ_REGISTRY.get(key)
            if state is None or state.mtime_ns == 0:
                continue
            stat = os.stat(key)
            if stat.st_mtime_ns == state.mtime_ns and stat.st_size == state.size_bytes:
                synced.add(path)
        except OSError:
            continue
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "[artifact_state_sync] pre-hook stat failed path=%s error=%s",
                raw_path,
                exc,
            )
    return synced


_MAX_RESYNC_READ_BYTES = 8 * 1024 * 1024
_IMPORT_WARNED = False


async def resync_artifact_read_state(
    paths: Iterable[str], only_paths: Iterable[str] | None = None
) -> None:
    """把被产物后处理改写的文件重新登记到工具读状态。"""
    global _IMPORT_WARNED
    allowed = set(only_paths) if only_paths is not None else None
    try:
        from openjiuwen.harness.tools.filesystem import (
            _FILE_READ_REGISTRY,
            _FileReadState,
            _is_office_doc_path,
            _is_unc_path,
        )
    except ImportError as exc:
        if not _IMPORT_WARNED:
            logger.warning(
                "[artifact_state_sync] read registry import failed, "
                "artifact resync disabled: %s",
                exc,
            )
            _IMPORT_WARNED = True
        return

    norm_index: dict[str, str] | None = None

    for raw_path in paths:
        try:
            path = str(raw_path or "").strip()
            if not path:
                continue
            if allowed is not None and path not in allowed:
                continue
            key, norm_index = _resolve_key(path, _FILE_READ_REGISTRY, norm_index)
            if key is None:
                logger.debug("[artifact_state_sync] no registry entry path=%s", path)
                continue
            if _is_unc_path(key) or _is_office_doc_path(key):
                continue
            state = _FILE_READ_REGISTRY.get(key)
            if state is None:
                continue
            if state.mtime_ns == 0:
                continue
            complete = _is_complete_state(state)
            refreshed = await asyncio.to_thread(
                _read_if_changed,
                key,
                state.mtime_ns,
                state.size_bytes,
                complete,
            )
            if refreshed is None:
                continue
            raw, mtime_ns, size_bytes = refreshed
            if _FILE_READ_REGISTRY.get(key) is not state:
                continue
            if not complete or raw is None:
                _FILE_READ_REGISTRY[key] = _FileReadState(
                    mtime_ns=mtime_ns,
                    size_bytes=size_bytes,
                    is_partial=state.is_partial,
                    content=None,
                    total_lines=state.total_lines,
                    read_ranges=state.read_ranges,
                )
                continue
            content = _decode_text(raw)
            if content is None:
                continue
            line_count = len(content.splitlines()) if content else 0
            _FILE_READ_REGISTRY[key] = _FileReadState(
                mtime_ns=mtime_ns,
                size_bytes=size_bytes,
                is_partial=False,
                content=content,
                total_lines=line_count,
                read_ranges=[(1, line_count)] if line_count else [],
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[artifact_state_sync] refresh failed path=%s error=%s",
                raw_path,
                exc,
            )


__all__ = ["collect_synced_paths", "resync_artifact_read_state"]

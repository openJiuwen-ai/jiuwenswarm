# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""工作区磁盘操作：列目录、删除、预览、下载、全量 du。"""

from __future__ import annotations

import io
import logging
import mimetypes
import os
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jiuwenswarm.enterprise.capabilities.workspace.zones import (
    classify_zone,
    is_deletable,
    normalize_relative_path,
)

logger = logging.getLogger(__name__)

# 目录删除安全上限（设计：限深限量；未给精确数字时取保守值）。
_DEFAULT_MAX_DELETE_DEPTH = 32
_DEFAULT_MAX_DELETE_ENTRIES = 5000
# 与 Gateway / Agent 适配层契约一致：缺省 512KiB，硬顶 1MiB。
_DEFAULT_PREVIEW_MAX_BYTES = 512 * 1024
_PREVIEW_HARD_MAX_BYTES = 1024 * 1024
_DEFAULT_DOWNLOAD_MAX_BYTES = 100 * 1024 * 1024
_DEFAULT_DELETABLE_SESSION_LIMIT = 20
_MAX_DELETABLE_SESSION_LIMIT = 100
_MAX_DELETABLE_SESSION_OFFSET = 100_000
_SESSIONS_REL = "agent/sessions"
# 与前端「仅可删除」祖先导航一致：这些 zone 根及其内部条目可出现在筛选结果里。
_DELETABLE_ZONE_ROOTS = (
    "agent/workspace/projects",
    "agent/workspace/todo",
    "agent/workspace/prompt_attachment",
    "agent/workspace/received_files",
    "agent/workspace/uploads",
)


class WorkspaceError(Exception):
    """业务错误；``code`` 对齐 Web HTTP ``error.code``。"""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def _scandir_is_dir(entry: os.DirEntry) -> bool:
    """排序键用的目录判别；个别条目无法访问文件系统时按文件参与排序，
    循环体随后的 stat 失败会跳过该条目（与逐条目容错行为保持一致）。"""
    try:
        return entry.is_dir()
    except OSError:
        return False


def _dir_entry_inside_tenant(entry: os.DirEntry, root: Path) -> bool:
    """Return True when ``entry`` is a directory that stays under ``root``.

    Non-symlink children of an already-resolved tenant path do not need another
    realpath. Symlinks are resolved and rejected when they escape the tenant.
    """
    try:
        if not entry.is_dir():
            return False
        if not entry.is_symlink():
            return True
        resolved = Path(entry.path).resolve()
        return os.path.commonpath([str(root), str(resolved)]) == str(root)
    except (OSError, ValueError):
        return False


@dataclass(frozen=True)
class WorkspaceService:
    """对单一租户根目录提供 list / delete / preview / download / du。"""

    tenant_root: Path
    max_delete_depth: int = _DEFAULT_MAX_DELETE_DEPTH
    max_delete_entries: int = _DEFAULT_MAX_DELETE_ENTRIES
    max_download_bytes: int = _DEFAULT_DOWNLOAD_MAX_BYTES

    def resolve(self, relative_path: str | None) -> Path:
        """Resolve relative path under tenant root; raise on traversal / escape."""
        try:
            rel = normalize_relative_path(relative_path)
        except ValueError as exc:
            raise WorkspaceError("BAD_REQUEST", "invalid relative_path") from exc
        root = self.tenant_root.resolve()
        if not rel:
            return root
        candidate = (root / rel).resolve()
        try:
            if os.path.commonpath([str(root), str(candidate)]) != str(root):
                raise WorkspaceError("FORBIDDEN", "path escapes tenant root")
        except ValueError as exc:
            raise WorkspaceError("FORBIDDEN", "path escapes tenant root") from exc
        return candidate

    def list_tree(
        self,
        relative_path: str | None = None,
        *,
        deletable_only: Any = False,
        offset: Any = 0,
        limit: Any = _DEFAULT_DELETABLE_SESSION_LIMIT,
    ) -> dict[str, Any]:
        try:
            rel = normalize_relative_path(relative_path)
        except ValueError as exc:
            raise WorkspaceError("BAD_REQUEST", "invalid relative_path") from exc
        filter_deletable = _parse_flag(deletable_only)
        if filter_deletable and rel == _SESSIONS_REL:
            return self._list_deletable_session_page(offset, limit)
        target = self.resolve(rel)
        if not target.exists():
            # 目录尚未物化（如 todo / uploads zone 根）：返回空列表，避免
            # 「仅可删除」预拉可选路径时整页 404；预览/下载仍走各自 NOT_FOUND。
            return self._tree_payload(rel, [], deletable_only=filter_deletable)
        if not target.is_dir():
            raise WorkspaceError("BAD_REQUEST", "relative_path is not a directory")

        entries: list[dict[str, Any]] = []
        try:
            # 列目录用 os.scandir：条目自带类型信息（is_dir 不需要再访问
            # 文件系统），stat 结果也缓存在条目上，每个条目只访问文件系统
            # 一次。网络文件系统（如 NFS）上大目录列目录的耗时主要来自
            # 这些逐条目的访问次数。
            with os.scandir(target) as scan:
                children = sorted(
                    scan,
                    key=lambda e: (not _scandir_is_dir(e), e.name.lower()),
                )
        except OSError as exc:
            raise WorkspaceError("INTERNAL_ERROR", str(exc)) from exc

        for child in children:
            child_rel = f"{rel}/{child.name}" if rel else child.name
            child_rel = child_rel.replace("\\", "/")
            zone = classify_zone(child_rel)
            try:
                st = child.stat()
            except OSError:
                continue
            is_dir = child.is_dir()
            size: int | None
            if is_dir:
                size = None  # 可选懒加载；P0 目录占用为 null
            else:
                size = int(st.st_size)
            mime_hint: str | None = None
            if not is_dir:
                guessed, _ = mimetypes.guess_type(child.name)
                mime_hint = guessed
            entries.append(
                {
                    "name": child.name,
                    "relative_path": child_rel,
                    "is_dir": is_dir,
                    "size_bytes": size,
                    "mtime_ms": int(st.st_mtime * 1000),
                    "ctime_ms": int(getattr(st, "st_ctime", st.st_mtime) * 1000),
                    "zone": zone.value,
                    "deletable": is_deletable(child_rel),
                    "mime_hint": mime_hint,
                }
            )

        if filter_deletable:
            entries = [entry for entry in entries if self._keep_under_deletable_filter(entry)]
        return self._tree_payload(rel, entries, deletable_only=filter_deletable)

    @staticmethod
    def _tree_payload(
        rel: str,
        entries: list[dict[str, Any]],
        *,
        deletable_only: bool,
        offset: int | None = None,
        limit: int | None = None,
        has_more: bool = False,
        next_offset: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"relative_path": rel, "entries": entries}
        if deletable_only and rel == _SESSIONS_REL:
            payload.update(
                {
                    "offset": 0 if offset is None else offset,
                    "limit": _DEFAULT_DELETABLE_SESSION_LIMIT if limit is None else limit,
                    "has_more": has_more,
                    "next_offset": next_offset,
                }
            )
        return payload

    def _list_deletable_session_page(self, offset: Any, limit: Any) -> dict[str, Any]:
        """「仅可删除」下列 ``agent/sessions``：只返回 uploads 确有条目的会话，并分页。"""
        page_offset = _parse_page_int(
            offset,
            default=0,
            minimum=0,
            maximum=_MAX_DELETABLE_SESSION_OFFSET,
            name="offset",
        )
        page_limit = _parse_page_int(
            limit,
            default=_DEFAULT_DELETABLE_SESSION_LIMIT,
            minimum=1,
            maximum=_MAX_DELETABLE_SESSION_LIMIT,
            name="limit",
        )
        target = self.resolve(_SESSIONS_REL)
        if not target.exists() or not target.is_dir():
            return self._tree_payload(
                _SESSIONS_REL,
                [],
                deletable_only=True,
                offset=page_offset,
                limit=page_limit,
            )

        entries: list[dict[str, Any]] = []
        matched = 0
        has_more = False
        root = self.tenant_root.resolve()
        try:
            # DirEntry 在 scandir 关闭后行为未定义；分页探测期间保持打开。
            with os.scandir(target) as scan:
                children = sorted(
                    (entry for entry in scan if _scandir_is_dir(entry)),
                    key=lambda entry: entry.name.lower(),
                )
                for child in children:
                    session_rel = f"{_SESSIONS_REL}/{child.name}"
                    if not self._session_has_deletable_uploads(child, root=root):
                        continue
                    if matched < page_offset:
                        matched += 1
                        continue
                    if len(entries) >= page_limit:
                        has_more = True
                        break
                    item = self._session_dir_entry(child, session_rel)
                    if item is None:
                        continue
                    entries.append(item)
                    matched += 1
        except OSError as exc:
            raise WorkspaceError("INTERNAL_ERROR", str(exc)) from exc

        return self._tree_payload(
            _SESSIONS_REL,
            entries,
            deletable_only=True,
            offset=page_offset,
            limit=page_limit,
            has_more=has_more,
            next_offset=page_offset + len(entries) if has_more else None,
        )

    def _keep_under_deletable_filter(self, entry: dict[str, Any]) -> bool:
        if entry.get("deletable"):
            return True
        if not entry.get("is_dir"):
            return False
        path = str(entry.get("relative_path") or "").rstrip("/")
        if not path:
            return False
        if path == _SESSIONS_REL:
            return self._any_session_has_deletable_uploads()
        return any(
            zone_root == path or zone_root.startswith(f"{path}/")
            for zone_root in _DELETABLE_ZONE_ROOTS
        )

    def _any_session_has_deletable_uploads(self) -> bool:
        target = self.resolve(_SESSIONS_REL)
        if not target.exists() or not target.is_dir():
            return False
        root = self.tenant_root.resolve()
        try:
            with os.scandir(target) as scan:
                for child in scan:
                    if not _scandir_is_dir(child):
                        continue
                    if self._session_has_deletable_uploads(child, root=root):
                        return True
        except OSError:
            return False
        return False

    @staticmethod
    def _session_has_deletable_uploads(session: os.DirEntry, *, root: Path) -> bool:
        """Return True when the session ``uploads`` directory has at least one entry.

        Probe via DirEntry/scandir so each session does not pay two ``resolve()``
        realpath calls. Symlink sessions or uploads dirs that escape ``root``
        are treated as empty.
        """
        if not _dir_entry_inside_tenant(session, root):
            return False
        try:
            with os.scandir(session.path) as scan:
                uploads = next((item for item in scan if item.name == "uploads"), None)
        except OSError:
            return False
        if uploads is None or not _dir_entry_inside_tenant(uploads, root):
            return False
        try:
            with os.scandir(uploads.path) as scan:
                return next(scan, None) is not None
        except OSError:
            return False

    @staticmethod
    def _session_dir_entry(child: os.DirEntry, session_rel: str) -> dict[str, Any] | None:
        try:
            st = child.stat()
        except OSError:
            return None
        return {
            "name": child.name,
            "relative_path": session_rel,
            "is_dir": True,
            "size_bytes": None,
            "mtime_ms": int(st.st_mtime * 1000),
            "ctime_ms": int(getattr(st, "st_ctime", st.st_mtime) * 1000),
            "zone": classify_zone(session_rel).value,
            "deletable": is_deletable(session_rel),
            "mime_hint": None,
        }

    def delete_entries(self, relative_paths: list[str]) -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        for raw in relative_paths or []:
            results.append(self._delete_one(str(raw)))
        return {"results": results}

    def _delete_one(self, relative_path: str) -> dict[str, Any]:
        try:
            rel = normalize_relative_path(relative_path)
        except ValueError:
            return {"relative_path": relative_path, "ok": False, "error": "bad_path"}
        if not rel:
            return {"relative_path": relative_path, "ok": False, "error": "forbidden_zone"}
        if not is_deletable(rel):
            return {"relative_path": rel, "ok": False, "error": "forbidden_zone"}

        root = self.tenant_root.resolve()
        lexical = root.joinpath(*rel.split("/"))
        try:
            if os.path.commonpath([str(root), str(lexical.absolute())]) != str(root):
                return {"relative_path": rel, "ok": False, "error": "bad_path"}
        except ValueError:
            return {"relative_path": rel, "ok": False, "error": "bad_path"}

        try:
            is_link = lexical.is_symlink()
        except OSError as exc:
            logger.warning("[workspace] delete lstat failed path=%s err=%s", rel, exc)
            return {"relative_path": rel, "ok": False, "error": "io_error"}

        # Broken symlinks: exists() is False but is_symlink() is True — still removable.
        if not is_link and not lexical.exists():
            return {"relative_path": rel, "ok": False, "error": "not_found"}

        try:
            if is_link:
                # Only remove the link node. Never follow to delete the target
                # (zone bypass / cross-tenant wipe via symlink).
                lexical.unlink()
                return {
                    "relative_path": rel,
                    "ok": True,
                    "error": None,
                    "freed_bytes": 0,
                }

            # Real file/dir: resolve and re-check tenant + deletable zone on the
            # final path (defense in depth against odd mount/junction cases).
            resolved = lexical.resolve(strict=True)
            try:
                if os.path.commonpath([str(root), str(resolved)]) != str(root):
                    return {"relative_path": rel, "ok": False, "error": "bad_path"}
            except ValueError:
                return {"relative_path": rel, "ok": False, "error": "bad_path"}
            resolved_rel = resolved.relative_to(root).as_posix()
            if not is_deletable(resolved_rel):
                return {"relative_path": rel, "ok": False, "error": "forbidden_zone"}

            if resolved.is_dir():
                freed = self._assert_dir_delete_budget(resolved)
                self._rmtree_nofollow(resolved)
            else:
                try:
                    freed = max(0, int(resolved.stat().st_size))
                except OSError:
                    freed = 0
                resolved.unlink()
        except WorkspaceError as exc:
            return {"relative_path": rel, "ok": False, "error": exc.message}
        except FileNotFoundError:
            return {"relative_path": rel, "ok": False, "error": "not_found"}
        except OSError as exc:
            logger.warning("[workspace] delete failed path=%s err=%s", rel, exc)
            return {"relative_path": rel, "ok": False, "error": "io_error"}
        return {
            "relative_path": rel,
            "ok": True,
            "error": None,
            "freed_bytes": int(freed),
        }

    def _assert_dir_delete_budget(self, root: Path) -> int:
        """校验删除预算，并返回目录内文件占用字节估算（不跟随符号链接）。"""
        depth_cap = max(1, int(self.max_delete_depth))
        entry_cap = max(1, int(self.max_delete_entries))
        count = 0
        freed = 0
        # followlinks=False：预算统计不跟随符号链接，与删除实现一致。
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = [
                name for name in dirnames if not (Path(dirpath) / name).is_symlink()
            ]
            try:
                rel_depth = Path(dirpath).resolve().relative_to(root.resolve()).parts
            except ValueError as exc:
                raise WorkspaceError("FORBIDDEN", "path escapes tenant root") from exc
            if len(rel_depth) >= depth_cap:
                raise WorkspaceError("BAD_REQUEST", "delete_too_deep")
            count += len(dirnames) + len(filenames)
            if count > entry_cap:
                raise WorkspaceError("BAD_REQUEST", "delete_too_many")
            for name in filenames:
                path = Path(dirpath) / name
                if path.is_symlink():
                    continue
                try:
                    freed += max(0, int(path.stat().st_size))
                except OSError:
                    continue
        return freed

    @staticmethod
    def _rmtree_nofollow(root: Path) -> None:
        """Remove a directory tree without following file or directory symlinks."""
        for dirpath, dirnames, filenames in os.walk(root, topdown=False, followlinks=False):
            base = Path(dirpath)
            for name in filenames:
                path = base / name
                path.unlink()
            for name in dirnames:
                path = base / name
                if path.is_symlink():
                    path.unlink()
                else:
                    path.rmdir()
        if root.is_symlink():
            root.unlink()
        else:
            root.rmdir()

    def preview_file(
        self,
        relative_path: str | None,
        *,
        max_bytes: int | None = None,
    ) -> dict[str, Any]:
        """预览文件：文本返回截断正文；二进制 ``content=null``。目录 → 400。"""
        try:
            rel = normalize_relative_path(relative_path)
        except ValueError as exc:
            raise WorkspaceError("BAD_REQUEST", "invalid relative_path") from exc
        if not rel:
            raise WorkspaceError("BAD_REQUEST", "relative_path required")
        target = self.resolve(rel)
        if not target.exists():
            raise WorkspaceError("NOT_FOUND", "path not found")
        if target.is_dir():
            raise WorkspaceError("BAD_REQUEST", "path is a directory")
        if not target.is_file():
            raise WorkspaceError("BAD_REQUEST", "path is not a file")

        limit = int(max_bytes) if max_bytes is not None else _DEFAULT_PREVIEW_MAX_BYTES
        if limit <= 0:
            limit = _DEFAULT_PREVIEW_MAX_BYTES
        limit = min(limit, _PREVIEW_HARD_MAX_BYTES)
        try:
            # 只读前 limit(+1) 字节，避免超大文件整文件进内存导致 OOM。
            with open(target, "rb") as handle:
                sample = handle.read(limit + 1)
        except OSError as exc:
            raise WorkspaceError("INTERNAL_ERROR", str(exc)) from exc

        truncated = len(sample) > limit
        sample = sample[:limit]
        if _looks_binary(sample):
            return {
                "relative_path": rel,
                "truncated": truncated,
                "content": None,
            }
        try:
            text = sample.decode("utf-8")
        except UnicodeDecodeError:
            try:
                text = sample.decode("utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                return {
                    "relative_path": rel,
                    "truncated": truncated,
                    "content": None,
                }
        return {
            "relative_path": rel,
            "truncated": truncated,
            "content": text,
        }

    def download_payload(self, relative_path: str | None) -> dict[str, Any]:
        """准备下载：文件原样，目录打 zip；超限 ``download_too_large``。

        Returns:
            ``filename`` / ``content_type`` / ``content`` (bytes)
        """
        try:
            rel = normalize_relative_path(relative_path)
        except ValueError as exc:
            raise WorkspaceError("BAD_REQUEST", "invalid relative_path") from exc
        if not rel:
            raise WorkspaceError("BAD_REQUEST", "relative_path required")
        target = self.resolve(rel)
        if not target.exists():
            raise WorkspaceError("NOT_FOUND", "path not found")

        max_bytes = max(1, int(self.max_download_bytes))
        if target.is_file():
            try:
                size = target.stat().st_size
            except OSError as exc:
                raise WorkspaceError("INTERNAL_ERROR", str(exc)) from exc
            if size > max_bytes:
                raise WorkspaceError("BAD_REQUEST", "download_too_large")
            try:
                data = target.read_bytes()
            except OSError as exc:
                raise WorkspaceError("INTERNAL_ERROR", str(exc)) from exc
            mime, _ = mimetypes.guess_type(target.name)
            return {
                "filename": target.name,
                "content_type": mime or "application/octet-stream",
                "content": data,
            }

        if not target.is_dir():
            raise WorkspaceError("BAD_REQUEST", "path is not a file or directory")

        buf = io.BytesIO()
        total = 0
        try:
            with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                # followlinks=False：不进入符号链接目录；文件符号链接也必须跳过，
                # 否则 ZipFile.write 会跟随目标，可能把租户外敏感文件打进包。
                for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
                    dirnames[:] = [
                        name
                        for name in dirnames
                        if not (Path(dirpath) / name).is_symlink()
                    ]
                    for name in filenames:
                        full = Path(dirpath) / name
                        if full.is_symlink():
                            continue
                        try:
                            st = full.stat()
                        except OSError:
                            continue
                        total += int(st.st_size)
                        if total > max_bytes:
                            raise WorkspaceError("BAD_REQUEST", "download_too_large")
                        arcname = full.relative_to(target).as_posix()
                        zf.write(full, arcname)
        except OSError as exc:
            raise WorkspaceError("INTERNAL_ERROR", str(exc)) from exc

        data = buf.getvalue()
        if len(data) > max_bytes:
            raise WorkspaceError("BAD_REQUEST", "download_too_large")
        return {
            "filename": f"{target.name}.zip",
            "content_type": "application/zip",
            "content": data,
        }

    def measure_used_bytes(self) -> int:
        """Full ``du -s -B1`` on tenant root; fallback to walk on non-Unix."""
        root = self.tenant_root.resolve()
        if not root.exists():
            return 0
        return measure_used_bytes(root)


def _looks_binary(sample: bytes) -> bool:
    if not sample:
        return False
    if b"\x00" in sample:
        return True
    # 高比例不可打印控制字符（保留常见空白）
    textish = 0
    for b in sample:
        if b in (9, 10, 13) or 32 <= b <= 126 or b >= 0x80:
            textish += 1
    return (textish / len(sample)) < 0.85


def measure_used_bytes(tenant_root: Path) -> int:
    """Run ``du -s -B1`` when available; otherwise walk files."""
    root = Path(tenant_root).resolve()
    if not root.exists():
        return 0
    try:
        completed = subprocess.run(
            ["/usr/bin/du", "-s", "-B1", str(root)],
            check=False,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if completed.returncode == 0 and completed.stdout.strip():
            first = completed.stdout.strip().splitlines()[0]
            token = first.split()[0].strip()
            return max(0, int(token))
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        logger.debug("[workspace] du unavailable, walk fallback: %s", exc)

    total = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            try:
                total += (Path(dirpath) / name).stat().st_size
            except OSError:
                continue
    return total


def _parse_flag(raw: Any) -> bool:
    if raw is True or raw == 1:
        return True
    if isinstance(raw, str) and raw.strip().lower() in {"1", "true", "yes", "on"}:
        return True
    return False


def _parse_page_int(
    raw: Any,
    *,
    default: int,
    minimum: int,
    maximum: int,
    name: str,
) -> int:
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        raise WorkspaceError("BAD_REQUEST", f"{name} must be an integer")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise WorkspaceError("BAD_REQUEST", f"{name} must be an integer") from exc
    if value < minimum or value > maximum:
        raise WorkspaceError("BAD_REQUEST", f"{name} out of range")
    return value


def delete_entries(tenant_root: Path, relative_paths: list[str]) -> dict[str, Any]:
    return WorkspaceService(tenant_root=Path(tenant_root)).delete_entries(relative_paths)

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Safe workspace path resolution and single-level file enumeration."""

from __future__ import annotations

import base64
import errno
import os
import stat
from pathlib import Path
from typing import Any

from jiuwenswarm.common.native_picker.payload_budget import (
    PICKER_BUDGET_BYTES,
    base64_size,
    files_envelope_bytes,
    is_safe_display_text,
    wire_item_bytes,
)
from jiuwenswarm.common.native_picker.picker_dir_state import (
    IMAGE_EXTENSIONS,
    attachment_mime_type,
)

_HIDDEN_PREFIXES = (".", "_")
_SELECT_FILES_LIMIT = 200
_SELECT_IMAGE_MAX_BYTES = 4 * 1024 * 1024
_REPARSE_FLAG = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)

_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_LEAF_FLAGS = (
    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_BINARY", 0)
)


class WorkspaceRootError(RuntimeError):
    """The trusted workspace root itself cannot be resolved or opened."""


class WorkspacePathError(ValueError):
    """The requested workspace target cannot be safely confirmed."""


def _posix_descriptor_capable() -> bool:
    return (
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_DIRECTORY")
        and os.open in os.supports_dir_fd
    )


def resolve_workspace_root(base: Path) -> Path:
    try:
        return base.resolve(strict=False)
    except (OSError, RuntimeError, UnicodeError, ValueError) as exc:
        raise WorkspaceRootError("workspace root cannot be resolved") from exc


def _target_parts(root: Path, raw: str | None) -> tuple[tuple[str, ...], Path]:
    if not raw:
        return (), root
    if "\x00" in raw:
        raise WorkspacePathError("initial_dir is invalid")
    try:
        candidate = Path(raw).expanduser()
    except (OSError, RuntimeError, UnicodeError, ValueError) as exc:
        raise WorkspacePathError("initial_dir is invalid") from exc
    if candidate.is_absolute():
        try:
            candidate_abs = Path(os.path.abspath(str(candidate)))
            parts = candidate_abs.relative_to(root).parts
        except (OSError, RuntimeError, UnicodeError, ValueError) as exc:
            raise WorkspacePathError("initial_dir must be inside the agent workspace") from exc
        target = root.joinpath(*parts) if parts else root
    else:
        parts = tuple(part for part in candidate.parts if part not in ("", "."))
        if any(part == ".." for part in parts):
            raise WorkspacePathError("initial_dir must be inside the agent workspace")
        target = root.joinpath(*parts) if parts else root
    if any(not is_safe_display_text(part) for part in parts) or not is_safe_display_text(str(target)):
        raise WorkspacePathError("initial_dir is not valid UTF-8")
    return parts, target


def _open_dir_chain(root: Path, parts: tuple[str, ...]) -> int | None:
    flags = _DIR_FLAGS
    try:
        current = os.open(root, flags)
    except (OSError, ValueError) as exc:
        raise WorkspaceRootError("workspace root cannot be opened") from exc
    try:
        for index, part in enumerate(parts):
            try:
                child = os.open(part, flags, dir_fd=current)
            except FileNotFoundError:
                return None
            except ValueError as exc:
                raise WorkspacePathError("initial_dir is invalid") from exc
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise WorkspacePathError("initial_dir is not a safe directory") from exc
                if exc.errno == errno.ENOENT:
                    return None
                raise WorkspacePathError("initial_dir cannot be opened") from exc
            os.close(current)
            current = child
        result = current
        current = -1
        return result
    finally:
        if current >= 0:
            os.close(current)


def _is_reparse(entry_stat: os.stat_result) -> bool:
    return bool(getattr(entry_stat, "st_file_attributes", 0) & _REPARSE_FLAG)


def _inspect_directory_portable(root: Path, parts: tuple[str, ...]) -> Path | None:
    current = root
    for part in parts:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise WorkspacePathError("initial_dir cannot be inspected") from exc
        if stat.S_ISLNK(info.st_mode) or _is_reparse(info):
            raise WorkspacePathError("initial_dir must not traverse links")
        if not stat.S_ISDIR(info.st_mode):
            raise WorkspacePathError("initial_dir is not a directory")
    try:
        info = current.lstat()
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise WorkspacePathError("initial_dir cannot be inspected") from exc
    if stat.S_ISLNK(info.st_mode) or _is_reparse(info) or not stat.S_ISDIR(info.st_mode):
        raise WorkspacePathError("initial_dir is not a safe directory")
    return current


def resolve_workspace_directory(root: Path, raw: str | None) -> Path | None:
    """Return a confirmed directory path, None when safe-but-missing, or raise."""
    parts, target = _target_parts(root, raw)
    if _posix_descriptor_capable():
        try:
            fd = _open_dir_chain(root, parts)
        except WorkspaceRootError:
            raise
        if fd is None:
            return None
        os.close(fd)
        return target
    return _inspect_directory_portable(root, parts)


def _build_item(name: str, path_text: str, size: int) -> dict[str, Any]:
    suffix = Path(name).suffix.lower()
    kind = "image" if suffix in IMAGE_EXTENSIONS else "document"
    item: dict[str, Any] = {
        "path": path_text,
        "filename": name,
        "size": size,
        "mime_type": attachment_mime_type(name),
        "kind": kind,
    }
    return item


def _read_bounded(fd: int, limit: int) -> bytes | None:
    chunks: list[bytes] = []
    remaining = limit + 1
    while remaining > 0:
        chunk = os.read(fd, min(65536, remaining))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    data = b"".join(chunks)
    return data if len(data) == limit else None


def _read_portable_regular_file(
    path: Path, expected: os.stat_result, limit: int,
) -> bytes | None:
    try:
        fd = os.open(path, _LEAF_FLAGS)
    except (OSError, ValueError):
        return None
    try:
        try:
            opened = os.fstat(fd)
        except OSError:
            return None
        if (
            not stat.S_ISREG(opened.st_mode)
            or _is_reparse(opened)
            or (opened.st_dev, opened.st_ino) != (expected.st_dev, expected.st_ino)
            or opened.st_size != limit
        ):
            return None
        return _read_bounded(fd, limit)
    finally:
        os.close(fd)


def _append_item(
    item: dict[str, Any],
    *,
    results: list[dict[str, Any]],
    items_bytes: int,
    envelope_bytes: int,
    budget_bytes: int,
) -> tuple[int, bool]:
    item_bytes = wire_item_bytes(item, first=not results)
    if envelope_bytes + items_bytes + item_bytes > budget_bytes:
        return items_bytes, False
    results.append(item)
    return items_bytes + item_bytes, True


def _enumerate_posix(dir_fd: int, display_dir: Path, *, budget_bytes: int) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    envelope_bytes = files_envelope_bytes()
    items_bytes = 0
    try:
        names = sorted(os.listdir(dir_fd), key=lambda name: name.lower())
    except OSError:
        return []
    for name in names:
        if len(files) >= _SELECT_FILES_LIMIT:
            break
        if name.startswith(_HIDDEN_PREFIXES) or not is_safe_display_text(name):
            continue
        path_text = str(display_dir / name)
        if not is_safe_display_text(path_text):
            continue
        try:
            fd = os.open(name, _LEAF_FLAGS, dir_fd=dir_fd)
        except OSError:
            continue
        try:
            try:
                info = os.fstat(fd)
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            item = _build_item(name, path_text, info.st_size)
            if item["kind"] == "image" and 0 < info.st_size <= _SELECT_IMAGE_MAX_BYTES:
                estimate = wire_item_bytes(
                    {**item, "base64": ""}, first=not files
                ) + base64_size(info.st_size)
                if envelope_bytes + items_bytes + estimate <= budget_bytes:
                    data = _read_bounded(fd, info.st_size)
                    if data is not None:
                        item["base64"] = base64.b64encode(data).decode("ascii")
            items_bytes, keep = _append_item(
                item,
                results=files,
                items_bytes=items_bytes,
                envelope_bytes=envelope_bytes,
                budget_bytes=budget_bytes,
            )
            if not keep:
                break
        finally:
            os.close(fd)
    return files


def _enumerate_portable(root: Path, parts: tuple[str, ...], *, budget_bytes: int) -> list[dict[str, Any]]:
    display_dir = _inspect_directory_portable(root, parts)
    if display_dir is None:
        return []
    files: list[dict[str, Any]] = []
    envelope_bytes = files_envelope_bytes()
    items_bytes = 0
    try:
        entries = sorted(display_dir.iterdir(), key=lambda item: item.name.lower())
    except OSError:
        return []
    for entry in entries:
        if len(files) >= _SELECT_FILES_LIMIT:
            break
        name = entry.name
        if name.startswith(_HIDDEN_PREFIXES) or not is_safe_display_text(name):
            continue
        path_text = str(display_dir / name)
        if not is_safe_display_text(path_text):
            continue
        try:
            info = entry.lstat()
        except OSError:
            continue
        if stat.S_ISLNK(info.st_mode) or _is_reparse(info) or not stat.S_ISREG(info.st_mode):
            continue
        item = _build_item(name, path_text, info.st_size)
        if item["kind"] == "image" and 0 < info.st_size <= _SELECT_IMAGE_MAX_BYTES:
            estimate = wire_item_bytes(
                {**item, "base64": ""}, first=not files
            ) + base64_size(info.st_size)
            if envelope_bytes + items_bytes + estimate <= budget_bytes:
                data = _read_portable_regular_file(entry, info, info.st_size)
                if data is not None:
                    item["base64"] = base64.b64encode(data).decode("ascii")
        items_bytes, keep = _append_item(
            item,
            results=files,
            items_bytes=items_bytes,
            envelope_bytes=envelope_bytes,
            budget_bytes=budget_bytes,
        )
        if not keep:
            break
    return files


def enumerate_workspace_files(
    root: Path,
    raw_initial_dir: str | None,
    *,
    budget_bytes: int = PICKER_BUDGET_BYTES,
) -> list[dict[str, Any]]:
    parts, target = _target_parts(root, raw_initial_dir)
    if _posix_descriptor_capable():
        dir_fd = _open_dir_chain(root, parts)
        if dir_fd is None:
            return []
        try:
            return _enumerate_posix(dir_fd, target, budget_bytes=budget_bytes)
        finally:
            os.close(dir_fd)
    return _enumerate_portable(root, parts, budget_bytes=budget_bytes)

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""AgentServer 原生文件选择器（非 pywebview）及选中文件元数据组装。

- Windows：独立 Tk 子进程（经 ``-m`` 模块入口，兼容冻结 exe）
- macOS：osascript（独立进程）
- Linux：zenity → kdialog → yad → tkinter 子进程
- 均不可用时抛出 ``RuntimeError``

平台弹窗执行复用 ``agent_gateway.channel_manager.web.dialog_capture``，附件业务、
目录记忆与元数据预算由本模块负责。
"""

from __future__ import annotations

import base64
import logging
import os
import shutil
import sys
import threading
from collections.abc import Callable, MutableMapping, Sequence
from pathlib import Path
from typing import Any

from agent_gateway.channel_manager.web.dialog_capture import (
    NATIVE_PICKER_BUDGET_SECONDS,
    DialogDeadline,
    applescript_literal,
    decode_dialog_stdout,
    run_dialog_capture,
    run_linux_dialog_backends,
    run_osascript_dialog,
    run_tk_picker_subprocess,
)
from agent_gateway.common.attachment_safety import FORBIDDEN_DOCUMENT_EXTENSIONS

from jiuwenswarm.common.native_picker.payload_budget import (
    PICKER_BUDGET_BYTES,
    base64_size,
    files_envelope_bytes,
    is_safe_display_text,
    wire_item_bytes,
)
from jiuwenswarm.common.native_picker.picker_dir_state import (
    IMAGE_EXTENSIONS,
    _IMAGE_MIME_BY_EXTENSION,
    attachment_mime_type,
    remember_file_picker_dir,
    resolve_file_picker_initial_dir,
)

logger = logging.getLogger(__name__)

_DIALOG_TITLE = "选择文件"
MAX_IMAGE_BYTES = 10 * 1024 * 1024
# 上传黑名单与 ``common.attachment_safety`` 共用同一份，避免两处各自维护后漂移。
# Keep in sync with InputArea ATTACHMENT_ACCEPT / desktop ATTACHMENT_DIALOG_EXTENSIONS.
# Intentionally omits FORBIDDEN_DOCUMENT_EXTENSIONS (no *.* either).
ATTACHMENT_DIALOG_EXTENSIONS: tuple[str, ...] = (
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".bmp",
    ".svg",
    ".ico",
    ".jfif",
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".txt",
    ".md",
    ".markdown",
    ".csv",
    ".tsv",
    ".rtf",
    ".odt",
    ".ods",
    ".odp",
    ".json",
    ".xml",
    ".yaml",
    ".yml",
    ".html",
    ".htm",
    ".css",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".py",
    ".java",
    ".c",
    ".cpp",
    ".h",
    ".go",
    ".rs",
    ".rb",
    ".php",
    ".sql",
    ".ipynb",
    ".toml",
    ".ini",
    ".log",
    ".zip",
    ".rar",
    ".7z",
    ".tar",
    ".gz",
    ".mp3",
    ".wav",
    ".flac",
    ".aac",
    ".ogg",
    ".m4a",
    ".wma",
    ".mp4",
    ".avi",
    ".mov",
    ".mkv",
    ".webm",
    ".wmv",
    ".flv",
)

CommandResolver = Callable[[Sequence[str], MutableMapping[str, str]], list[str]]


def _normalize_selected_path(selected: str | None) -> str | None:
    if not selected:
        return None
    path = Path(str(selected).strip().strip('"')).expanduser()
    if not str(path):
        return None
    try:
        return str(path.resolve())
    except Exception:  # noqa: BLE001
        return str(path)


def _normalize_selected_paths(raw_paths: list[str] | tuple[str, ...] | str | None) -> list[str]:
    if raw_paths is None:
        return []
    if isinstance(raw_paths, str):
        candidates = [raw_paths]
    else:
        candidates = list(raw_paths)
    results: list[str] = []
    for item in candidates:
        normalized = _normalize_selected_path(item)
        if normalized:
            results.append(normalized)
    return results


def _nonempty_lines(stdout: str) -> list[str]:
    return [line for line in stdout.splitlines() if line.strip()]


def _selected_paths_from_stdout(stdout: str | None) -> list[str] | None:
    """对话框 stdout → 归一化后的绝对路径列表；取消（``None``）保持 ``None``。"""
    if stdout is None:
        return None
    paths = _normalize_selected_paths(_nonempty_lines(stdout))
    return paths or None


def _tk_filetypes() -> list[tuple[str, str]]:
    patterns = " ".join(f"*{ext}" for ext in ATTACHMENT_DIALOG_EXTENSIONS)
    return [("Allowed files", patterns)]


def _resolve_valid_path(raw_path: str | Path) -> tuple[Path, str, str] | None:
    try:
        path = Path(raw_path).expanduser()
        resolved = path.resolve()
    except (OSError, RuntimeError, UnicodeError):
        return None
    values = (str(raw_path), str(path), path.name, str(resolved), resolved.name)
    if not all(is_safe_display_text(value) for value in values):
        return None
    return resolved, str(resolved), resolved.name


def _describe_metadata(raw_path: str | Path) -> tuple[dict[str, Any], int] | None:
    """Build metadata without reading image bytes; return item and byte size."""
    valid = _resolve_valid_path(raw_path)
    if valid is None:
        return None
    path, path_text, filename = valid
    if not path.is_file():
        logger.warning("[file_picker] selected path is not a regular file")
        return None
    try:
        size = path.stat().st_size
    except OSError as exc:
        logger.warning("[file_picker] failed to stat selected file: %s", type(exc).__name__)
        return None

    ext = path.suffix.lower()
    item: dict[str, Any] = {
        "path": path_text,
        "filename": filename,
        "size": size,
        "mime_type": attachment_mime_type(filename),
        "kind": "image" if ext in IMAGE_EXTENSIONS else "document",
    }
    if item["kind"] == "image" and size > MAX_IMAGE_BYTES:
        item["error"] = "image_too_large"
    elif item["kind"] == "document" and ext in FORBIDDEN_DOCUMENT_EXTENSIONS:
        item["error"] = "forbidden"
    return item, size


def _read_image_base64(item: dict[str, Any]) -> None:
    try:
        item["base64"] = base64.b64encode(
            Path(str(item["path"])).read_bytes()
        ).decode("ascii")
    except OSError:
        item["error"] = "read_failed"


class PickerBudgetExceededError(RuntimeError):
    """Raised when selected-file metadata alone exceeds the wire budget."""


class PickerUnexpectedSelectionError(RuntimeError):
    """Raised when a single-selection dialog returns multiple paths."""


class PickerInvalidPathError(RuntimeError):
    """Raised when all selected paths cannot be represented losslessly as UTF-8."""


def describe_local_file(raw_path: str | Path) -> dict[str, Any] | None:
    """Describe one selected file with the original per-file error markers."""
    built = _describe_metadata(raw_path)
    if built is None:
        return None
    item, _size = built
    if item["kind"] == "image" and "error" not in item:
        _read_image_base64(item)
    return item


def describe_local_files(
    paths: list[str], *, budget_bytes: int = PICKER_BUDGET_BYTES,
) -> list[dict[str, Any]]:
    """Describe selected files while bounding aggregate inline image base64."""
    envelope_bytes = files_envelope_bytes()
    items_bytes = 0
    results: list[dict[str, Any]] = []
    for raw in paths:
        built = _describe_metadata(raw)
        if built is None:
            continue
        item, size = built
        if item["kind"] == "image" and "error" not in item:
            estimate = wire_item_bytes(
                {**item, "base64": ""}, first=not results
            ) + base64_size(size)
            if envelope_bytes + items_bytes + estimate <= budget_bytes:
                _read_image_base64(item)
            else:
                item["error"] = "image_too_large"
        item_bytes = wire_item_bytes(item, first=not results)
        if envelope_bytes + items_bytes + item_bytes > budget_bytes:
            raise PickerBudgetExceededError("picker metadata exceeds transfer budget")
        items_bytes += item_bytes
        results.append(item)
    return results


def _select_files_windows_tk(
    *,
    initial_dir: str,
    allow_multiple: bool,
    deadline: DialogDeadline | None = None,
    command_resolver: CommandResolver | None = None,
    picker_label: str = "file picker",
) -> list[str] | None:
    selected = run_tk_picker_subprocess(
        mode="attachments",
        initial_dir=initial_dir,
        title=_DIALOG_TITLE,
        picker_label=picker_label,
        allow_multiple=allow_multiple,
        filetypes=_tk_filetypes(),
        deadline=deadline,
        command_resolver=command_resolver,
    )
    if not selected:
        return None
    paths = _normalize_selected_paths(selected)
    return paths or None


def _select_files_macos(
    *, initial_dir: str, allow_multiple: bool, deadline: DialogDeadline | None = None,
) -> list[str] | None:
    multi = " with multiple selections allowed" if allow_multiple else ""
    # Handle both single alias and list return values from `choose file`.
    body = (
        "set posixList to {}\n"
        "if class of chosen is list then\n"
        "repeat with f in chosen\n"
        "set end of posixList to POSIX path of f\n"
        "end repeat\n"
        "else\n"
        "set end of posixList to POSIX path of chosen\n"
        "end if\n"
        "set AppleScript's text item delimiters to linefeed\n"
        "return posixList as text"
    )
    script_with_default = (
        f'set defaultFolder to POSIX file "{applescript_literal(initial_dir)}"\n'
        f'set chosen to choose file with prompt "{applescript_literal(_DIALOG_TITLE)}" '
        f"default location defaultFolder{multi}\n"
        f"{body}"
    )
    script_plain = (
        f'set chosen to choose file with prompt "{applescript_literal(_DIALOG_TITLE)}"{multi}\n'
        f"{body}"
    )

    stdout = run_osascript_dialog(
        (script_with_default, script_plain), picker_label="file picker", deadline=deadline,
    )
    return _selected_paths_from_stdout(stdout)


def _zenity_file_filter() -> str:
    patterns = " ".join(f"*{ext}" for ext in ATTACHMENT_DIALOG_EXTENSIONS)
    return f"Allowed files | {patterns}"


def _linux_files_command(
    program: str,
    select_flag: str,
    *,
    initial_dir: str,
    multiple_args: tuple[str, ...] = (),
) -> list[str]:
    """zenity / yad 共用的文件选择参数：标题、起始目录与过滤器形态一致。"""
    command = [
        program,
        select_flag,
        f"--title={_DIALOG_TITLE}",
        f"--filename={initial_dir.rstrip(os.sep) + os.sep}",
        f"--file-filter={_zenity_file_filter()}",
    ]
    command.extend(multiple_args)
    return command


def _try_zenity_files(
    *, initial_dir: str, allow_multiple: bool, deadline: DialogDeadline | None = None,
) -> list[str] | None:
    command = _linux_files_command(
        "zenity",
        "--file-selection",
        initial_dir=initial_dir,
        multiple_args=("--multiple", "--separator=\n") if allow_multiple else (),
    )
    completed = run_dialog_capture(command, deadline=deadline)
    return _selected_paths_from_stdout(
        decode_dialog_stdout(completed, failure_label="zenity failed")
    )


def _try_kdialog_files(
    *, initial_dir: str, allow_multiple: bool, deadline: DialogDeadline | None = None,
) -> list[str] | None:
    command = ["kdialog", "--getopenfilename", initial_dir, "--title", _DIALOG_TITLE]
    if allow_multiple:
        command.append("--multiple")
    # Filter string: '*.txt *.md|Allowed files'
    patterns = " ".join(f"*{ext}" for ext in ATTACHMENT_DIALOG_EXTENSIONS)
    command.append(f"{patterns}|Allowed files")
    completed = run_dialog_capture(command, deadline=deadline)
    stdout = decode_dialog_stdout(completed, failure_label="kdialog failed")
    if stdout is None:
        return None
    # kdialog --multiple separates with spaces that may break paths; prefer newline if present.
    raw = stdout.strip()
    if "\n" in raw:
        candidates = raw.splitlines()
    else:
        candidates = [raw] if raw else []
    paths = _normalize_selected_paths(candidates)
    return paths or None


def _try_yad_files(
    *, initial_dir: str, allow_multiple: bool, deadline: DialogDeadline | None = None,
) -> list[str] | None:
    command = _linux_files_command(
        "yad",
        "--file",
        initial_dir=initial_dir,
        multiple_args=("--multiple",) if allow_multiple else (),
    )
    completed = run_dialog_capture(command, deadline=deadline)
    stdout = decode_dialog_stdout(completed, failure_label="yad failed")
    if stdout is None:
        return None
    lines = _nonempty_lines(stdout)
    # yad may separate with |
    if len(lines) == 1 and "|" in lines[0]:
        lines = [part for part in lines[0].split("|") if part.strip()]
    paths = _normalize_selected_paths(lines)
    return paths or None


def _try_tkinter_subprocess_files(
    *,
    initial_dir: str,
    allow_multiple: bool,
    deadline: DialogDeadline | None = None,
    command_resolver: CommandResolver | None = None,
) -> list[str] | None:
    return _select_files_windows_tk(
        initial_dir=initial_dir,
        allow_multiple=allow_multiple,
        deadline=deadline,
        command_resolver=command_resolver,
        picker_label="tkinter subprocess",
    )


def _select_files_linux(
    *,
    initial_dir: str,
    allow_multiple: bool,
    deadline: DialogDeadline | None = None,
    command_resolver: CommandResolver | None = None,
) -> list[str] | None:
    return run_linux_dialog_backends(
        candidates=(
            ("zenity", "zenity", lambda: _try_zenity_files(initial_dir=initial_dir, allow_multiple=allow_multiple, deadline=deadline)),
            (
                "kdialog",
                "kdialog",
                lambda: _try_kdialog_files(initial_dir=initial_dir, allow_multiple=allow_multiple, deadline=deadline),
            ),
            ("yad", "yad", lambda: _try_yad_files(initial_dir=initial_dir, allow_multiple=allow_multiple, deadline=deadline)),
            (
                "tkinter",
                None,
                lambda: _try_tkinter_subprocess_files(
                    initial_dir=initial_dir,
                    allow_multiple=allow_multiple,
                    deadline=deadline,
                    command_resolver=command_resolver,
                ),
            ),
        ),
        picker_label="file picker",
        fallback_hint="fallback to HTML file input",
        log=logger,
        log_prefix="[file_picker] linux backend failed",
        which_fn=shutil.which,
        deadline=deadline,
    )


def select_files_native(
    *,
    allow_multiple: bool = True,
    initial_dir: str | None = None,
    timeout_seconds: float = NATIVE_PICKER_BUDGET_SECONDS,
    command_resolver: CommandResolver | None = None,
) -> list[str] | None:
    """打开本机系统文件对话框，返回选中文件的绝对路径列表。

    用户取消时返回 ``None``。
    """
    start_dir = resolve_file_picker_initial_dir(initial_dir)
    deadline = DialogDeadline(timeout_seconds)

    if sys.platform == "win32":
        return _select_files_windows_tk(
            initial_dir=start_dir,
            allow_multiple=allow_multiple,
            deadline=deadline,
            command_resolver=command_resolver,
        )
    if sys.platform == "darwin":
        return _select_files_macos(
            initial_dir=start_dir, allow_multiple=allow_multiple, deadline=deadline,
        )
    if sys.platform.startswith("linux"):
        return _select_files_linux(
            initial_dir=start_dir,
            allow_multiple=allow_multiple,
            deadline=deadline,
            command_resolver=command_resolver,
        )

    raise RuntimeError(
        f"file picker unavailable on platform {sys.platform!r}; "
        "fallback to HTML file input"
    )


def select_and_describe_files(
    *,
    allow_multiple: bool = True,
    initial_dir: str | None = None,
    timeout_seconds: float = NATIVE_PICKER_BUDGET_SECONDS,
    command_resolver: CommandResolver | None = None,
    budget_bytes: int = PICKER_BUDGET_BYTES,
    cancelled: threading.Event | None = None,
) -> list[dict[str, Any]] | None:
    """弹窗选文件并返回前端可用的元数据列表；取消返回 ``None``。"""
    def is_cancelled() -> bool:
        return cancelled is not None and cancelled.is_set()

    if is_cancelled():
        return None
    selected = select_files_native(
        allow_multiple=allow_multiple,
        initial_dir=initial_dir,
        timeout_seconds=timeout_seconds,
        command_resolver=command_resolver,
    )
    if selected is None or is_cancelled():
        return None
    if not allow_multiple and len(selected) > 1:
        raise PickerUnexpectedSelectionError("native picker returned multiple paths")
    if not selected:
        return describe_local_files([], budget_bytes=budget_bytes)
    valid = [raw for raw in selected if _resolve_valid_path(raw) is not None]
    if not valid:
        raise PickerInvalidPathError("selected paths cannot be represented as UTF-8")
    if is_cancelled():
        return None
    remember_file_picker_dir(valid[0])
    if is_cancelled():
        return None
    return describe_local_files(valid, budget_bytes=budget_bytes)

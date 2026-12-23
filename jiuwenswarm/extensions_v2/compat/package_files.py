"""包文件预览辅助函数（自包含实现，避免导入重量级宿主模块）。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from jiuwenswarm.common.utils import mask_sensitive

_CATALOG_PREVIEWABLE_EXTS = frozenset({".md", ".mdx", ".json", ".py", ".pdf"})
_MAX_PREVIEW_FILE_BYTES = 1 * 1024 * 1024
_PREVIEW_SENSITIVE_KEY_PATTERN = re.compile(
    r"(?i)(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|"
    r"authorization|auth[_-]?(?:code|token)|credential|private[_-]?key|"
    r"user[_-]?id|project[_-]?id|amap[_-]?key|map[_-]?ak)"
)
_PREVIEW_PRIVATE_KEY_PATTERN = re.compile(
    r"-----BEGIN [^-\r\n]*PRIVATE KEY-----.*?"
    r"-----END [^-\r\n]*PRIVATE KEY-----",
    re.DOTALL,
)


def _is_previewable_file(rel_posix: str) -> bool:
    if not rel_posix:
        return False
    if any(part.startswith(".") for part in rel_posix.split("/")):
        return False
    return Path(rel_posix).suffix.lower() in _CATALOG_PREVIEWABLE_EXTS


def _redact_preview_content(content: str, suffix: str) -> str:
    def redact_text(text: str) -> str:
        text = _PREVIEW_PRIVATE_KEY_PATTERN.sub("******", text)
        redacted: list[str] = []
        for line in text.splitlines(keepends=True):
            body = line.rstrip("\r\n")
            ending = line[len(body):]
            separators = [index for index in (body.find(":"), body.find("=")) if index >= 0]
            if separators:
                index = min(separators)
                if _PREVIEW_SENSITIVE_KEY_PATTERN.search(body[:index]):
                    redacted.append(f"{body[: index + 1]} ******{ending}")
                    continue
            redacted.append(mask_sensitive(line))
        return "".join(redacted)

    if suffix.lower() != ".json":
        return redact_text(content)
    try:
        value = json.loads(content)
    except ValueError:
        return redact_text(content)

    def redact(item: Any) -> Any:
        if isinstance(item, dict):
            return {
                key: ("******" if _PREVIEW_SENSITIVE_KEY_PATTERN.search(str(key)) else redact(child))
                for key, child in item.items()
            }
        if isinstance(item, list):
            return [redact(child) for child in item]
        if isinstance(item, str):
            return mask_sensitive(item)
        return item

    return json.dumps(redact(value), ensure_ascii=False, indent=2)


def _build_file_tree(directory: Path, root: Path) -> list[dict]:
    result: list[dict] = []
    try:
        entries = sorted(directory.iterdir(), key=lambda p: (not p.is_dir(), p.name))
    except OSError:
        return result
    for entry in entries:
        if entry.name.startswith(".") or entry.is_symlink():
            continue
        rel = entry.relative_to(root).as_posix()
        if entry.is_dir():
            children = _build_file_tree(entry, root)
            if children:
                result.append({"path": rel + "/", "type": "dir", "children": children})
        else:
            result.append({
                "path": rel, "type": "file", "size": entry.stat().st_size,
                "previewable": _is_previewable_file(rel),
            })
    return result


def preview_file_tree(entries: list[tuple[str, int]]) -> list[dict]:
    root: dict[str, Any] = {}
    for rel, size in entries:
        if any(part.startswith(".") for part in rel.split("/")):
            continue
        node = root
        parts = rel.split("/")
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        node[parts[-1]] = size

    def walk(node: dict[str, Any], prefix: str) -> list[dict]:
        dirs: list[dict] = []
        files: list[dict] = []
        for name in sorted(node):
            value = node[name]
            path = f"{prefix}{name}"
            if isinstance(value, dict):
                children = walk(value, path + "/")
                if children:
                    dirs.append({"path": path + "/", "type": "dir", "children": children})
            else:
                files.append({
                    "path": path, "type": "file", "size": value,
                    "previewable": _is_previewable_file(path),
                })
        return dirs + files

    return walk(root, "")


def list_package_files(pkg_dir: Path) -> list[dict]:
    return _build_file_tree(pkg_dir, pkg_dir)


def _reject_preview_path_symlink(pkg_dir: Path, rel: str) -> Path:
    pkg_resolved = pkg_dir.resolve()
    cursor = pkg_dir
    for part in Path(rel).parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError(f"symlink not allowed: {rel}")
    full_path = cursor.resolve()
    if not full_path.is_relative_to(pkg_resolved):
        raise ValueError(f"path escapes package: {rel}")
    if not full_path.is_file():
        raise ValueError(f"file not found: {rel}")
    return full_path


def read_package_file(pkg_dir: Path, rel_path: str) -> dict:
    rel = str(rel_path or "").strip().replace("\\", "/")
    if not _is_previewable_file(rel):
        raise ValueError(f"file not previewable: {rel}")
    full_path = _reject_preview_path_symlink(pkg_dir, rel)
    size = full_path.stat().st_size
    if full_path.suffix.lower() == ".pdf":
        from jiuwenswarm.agents.harness.common.tools.web_file_download import build_file_download_info
        download = build_file_download_info(str(full_path), full_path.name, expires_in=600)
        return {"path": rel, "content": None, "download_url": download["download_url"]}
    if size > _MAX_PREVIEW_FILE_BYTES:
        raise ValueError(f"file too large: {rel} ({size} bytes)")
    try:
        content = full_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        content = f"[二进制文件，大小 {size} bytes]"
    return {"path": rel, "content": _redact_preview_content(content, full_path.suffix)}

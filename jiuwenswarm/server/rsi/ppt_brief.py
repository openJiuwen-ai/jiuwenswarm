# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Uploaded material and template files for a PPT flow workspace."""

from __future__ import annotations

import hashlib
import re
import tempfile
from pathlib import Path
from uuid import uuid4


def _draft_workspace(conversation_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}", conversation_id) or conversation_id.endswith("."):
        conversation_id = hashlib.sha256(conversation_id.encode()).hexdigest()
    return Path(tempfile.gettempdir()).resolve() / "jiuwen-ppt-draft" / conversation_id


def _asset_folder(conversation_id: str, kind: str) -> Path:
    folder = _draft_workspace(conversation_id) / "input" / kind
    if folder.resolve() != folder:
        raise ValueError("invalid_asset_directory")
    return folder


def resolve_ppt_asset(conversation_id: str, path: str | None, kind: str) -> str | None:
    """校验素材由当前会话暂存，并且解析后的路径仍在该用途的上传目录。"""
    if not path:
        return None
    try:
        folder = _asset_folder(conversation_id, kind)
        source = Path(path)
        if not conversation_id or not source.is_absolute():
            raise ValueError
        resolved = source.resolve(strict=True)
        if resolved == folder or not resolved.is_relative_to(folder):
            raise ValueError
        if resolved.is_file():
            if kind == "material" or resolved.suffix.lower() in {".ppt", ".pptx", ".html", ".htm"}:
                return str(resolved)
        elif kind == "material" and resolved.is_dir():
            if all(
                not entry.is_symlink() and entry.resolve().is_relative_to(resolved)
                and (entry.is_dir() or entry.is_file())
                for entry in resolved.rglob("*")
            ):
                return str(resolved)
    except (OSError, RuntimeError, ValueError):
        pass
    raise ValueError("素材或模板必须是当前会话上传的有效文件")


def save_ppt_asset(conversation_id: str, filename: str, data: bytes, kind: str) -> Path:
    """Store an uploaded material or template and return its absolute path."""
    if kind not in {"material", "template"}:
        raise ValueError("invalid_kind")
    if not data:
        raise ValueError("empty_file")
    name = Path(str(filename or "")).name.strip()
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "upload.bin"
    if kind == "template" and not name.lower().endswith((".ppt", ".pptx", ".html", ".htm")):
        raise ValueError("template_must_be_ppt_or_html")
    folder = _asset_folder(conversation_id, kind)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{uuid4().hex}_{name}"
    path.write_bytes(data)
    return path


def save_ppt_material_directory(conversation_id: str, files: list[tuple[str, bytes]]) -> Path:
    """把浏览器选择的素材文件夹按相对路径完整暂存。"""
    if not files:
        raise ValueError("empty_file")
    entries: dict[str, tuple[list[str], bytes]] = {}
    for filename, data in files:
        parts = filename.split("/")
        if any(not part or part.endswith((" ", ".")) or re.search(r'[<>:"\\|?*\x00-\x1f]', part) for part in parts):
            raise ValueError("invalid_material_path")
        key = filename.casefold()
        if key in entries:
            raise ValueError("duplicate_material_path")
        entries[key] = (parts, data)
    for key in entries:
        parents = Path(key).parents
        if any(parent.as_posix() in entries for parent in parents):
            raise ValueError("invalid_material_path")
    folder = _asset_folder(conversation_id, "material")
    folder.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="materials_", dir=folder))
    for parts, data in entries.values():
        target = directory.joinpath(*parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return directory

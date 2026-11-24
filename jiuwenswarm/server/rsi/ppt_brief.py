# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Uploaded material and template files for a PPT flow workspace."""

from __future__ import annotations

import re
import tempfile
import time
from pathlib import Path


def _draft_workspace(conversation_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", conversation_id).strip("._") or "ppt-brief"
    return Path(tempfile.gettempdir()) / "jiuwen-ppt-draft" / safe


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
    folder = _draft_workspace(conversation_id) / "input" / kind
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{int(time.time())}_{name}"
    path.write_bytes(data)
    return path

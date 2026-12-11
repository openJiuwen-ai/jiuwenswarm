# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Copy Relay's staged uploads into the task's private input directory."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from tempfile import gettempdir
from uuid import UUID
from zipfile import BadZipFile, ZipFile

_INVALID = "参考 PPT 不可用，请重新上传有效的 .pptx 文件"
_REQUIRED_MEMBERS = {"[Content_Types].xml", "ppt/presentation.xml"}


def copy_references(scope: str, ids: list[str], run_dir: Path) -> list[dict[str, str]]:
    if not isinstance(scope, str) or not re.fullmatch(r"[0-9a-f]{64}", scope):
        raise ValueError(_INVALID)
    if not isinstance(ids, list) or not 1 <= len(ids) <= 10:
        raise ValueError(_INVALID)
    if any(not isinstance(asset_id, str) for asset_id in ids) or len(set(ids)) != len(ids):
        raise ValueError(_INVALID)
    assets = []
    scope_dir = Path(gettempdir()).resolve() / "jiuwen-ppt-rsi-references" / scope
    target = run_dir / "references"
    try:
        target.mkdir(mode=0o700, parents=True)
        for asset_id in ids:
            if str(UUID(asset_id)) != asset_id:
                raise ValueError(_INVALID)
            folder = scope_dir / asset_id
            source = folder / "deck.pptx"
            name_path = folder / "name.txt"
            if source.resolve(strict=True) != source or name_path.resolve(strict=True) != name_path:
                raise ValueError(_INVALID)
            name = name_path.read_text(encoding="utf-8").strip()
            with ZipFile(source) as archive:
                if not _REQUIRED_MEMBERS.issubset(archive.namelist()):
                    raise ValueError(_INVALID)
            path = target / f"{asset_id}.pptx"
            shutil.copyfile(source, path)
            assets.append({"asset_id": asset_id, "name": name, "path": str(path)})
    except (OSError, ValueError, RuntimeError, BadZipFile) as exc:
        raise ValueError(_INVALID) from exc
    return assets

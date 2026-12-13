# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Resolve the Designer catalog and skills package directories."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

# Local catalog package name (retained for existing installations).
_PACKAGE_DIRNAME = "designer_catalog_skills_reports_trajectory"
# Older checkouts may still use the previous folder name.
_LEGACY_PACKAGE_DIRNAMES = ("designer_catalog_and_skills",)
_CATALOG_JSON = "designer_node_catalog.json"


def _repo_roots() -> list[Path]:
    here = Path(__file__).resolve()
    # .../jiuwenswarm/server/runtime/designer/paths.py
    repo_root = here.parents[4]
    package_root = here.parents[3]
    return [repo_root, package_root.parent, Path.cwd()]


@lru_cache(maxsize=1)
def designer_package_dir() -> Path:
    """Directory holding the local catalog JSON/TXT."""
    names = (_PACKAGE_DIRNAME, *_LEGACY_PACKAGE_DIRNAMES)
    for root in _repo_roots():
        for name in names:
            candidate = root / name
            if (candidate / _CATALOG_JSON).is_file() or (candidate / "skills").is_dir():
                return candidate
    return _repo_roots()[0] / _PACKAGE_DIRNAME


def skills_dir() -> Path:
    """In-repo Designer skill markdown.

    Scenario, director, agent, subject, and style files live next to this
    package. The gitignored ``designer_catalog_skills_reports_trajectory``
    directory is for local catalogs only.
    """
    return Path(__file__).resolve().parent / "skills"

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Record the full collection observed by the xdist controller."""

import json
import os
from pathlib import Path

_COLLECTIONS: dict[str, list[str]] = {}
_SKIPPED: set[str] = set()
_IS_WORKER = False


def pytest_configure(config: object) -> None:
    """Only let the controller write shared evidence files."""
    global _IS_WORKER
    _IS_WORKER = hasattr(config, "workerinput")


def _write() -> None:
    """Persist collection skips alongside runnable worker node IDs."""
    output = Path(os.environ["UT_OUTPUT"]) / "collection.json"
    output.write_text(json.dumps({"workers": _COLLECTIONS, "skipped_modules": sorted(_SKIPPED)}, sort_keys=True), encoding="utf-8")


def pytest_collectreport(report: object) -> None:
    """Retain module-level skips which appear in JUnit but not worker node IDs."""
    if not _IS_WORKER and report.skipped:
        _SKIPPED.add(report.nodeid)
        _write()


def pytest_xdist_node_collection_finished(node: object, ids: list[str]) -> None:
    """Persist worker collections independently of the test result report."""
    _COLLECTIONS[node.gateway.id] = list(ids)
    _write()

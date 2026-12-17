# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Saving a graph rides out a transient Windows sharing violation on rename."""

import os
from pathlib import Path

import pytest

from jiuwenswarm.common.schema.designer_graph import normalize_execution_graph
from jiuwenswarm.server.runtime.designer import graph_store as graph_store_module
from jiuwenswarm.server.runtime.designer.graph_store import DesignerGraphStore


@pytest.fixture()
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # 落盘根经 _designer_root() → paths.get_designer_dir() → paths.get_agent_root_dir()
    # 派生（函数内局部 import），graph_store 模块内的 get_agent_root_dir 名并未被
    # 实际使用，patch 需落在 paths 层，否则 save_graph/get_graph 会写到真实数据目录。
    monkeypatch.setattr(
        "jiuwenswarm.common.paths.get_agent_root_dir",
        lambda tenant_key=None: tmp_path,
    )
    return tmp_path


def _graph(graph_id: str = "g_retry") -> dict:
    return normalize_execution_graph({
        "schema_version": "designer-execution-graph.v1",
        "graph_id": graph_id,
        "project_id": "p_retry",
        "title": "retry",
        "nodes": [],
        "edges": [],
    })


def test_save_graph_retries_a_transient_permission_error(workspace, monkeypatch):
    """A virus scanner or indexer can briefly hold the destination open and make
    `os.replace` raise [WinError 5] on an otherwise-healthy file; the save must
    ride that out instead of surfacing it as a save failure to the user."""
    real_replace = os.replace
    call_count = {"n": 0}

    def _flaky_replace(src, dst):
        call_count["n"] += 1
        if call_count["n"] < 3:
            raise PermissionError("simulated concurrent hold")
        return real_replace(src, dst)

    monkeypatch.setattr(graph_store_module.os, "replace", _flaky_replace)

    saved = DesignerGraphStore.save_graph(_graph())

    assert call_count["n"] == 3, f"expected a retry to succeed on the 3rd attempt, got {call_count['n']}"
    assert saved["graph_id"] == "g_retry"
    assert DesignerGraphStore.get_graph("g_retry") is not None


def test_save_graph_raises_when_the_permission_error_never_clears(workspace, monkeypatch):
    """Exhausting the retry budget still surfaces the failure -- it must not be
    silently swallowed into a false success."""
    def _always_fail(src, dst):
        raise PermissionError("simulated persistent hold")

    monkeypatch.setattr(graph_store_module.os, "replace", _always_fail)

    with pytest.raises(PermissionError):
        DesignerGraphStore.save_graph(_graph("g_retry_fail"))

# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""The flow page payload is a compact view of one K-round run."""

import asyncio
from pathlib import Path

import pytest

from jiuwenswarm.agents.harness.common.rsi.errors import RsiBadRequest
from jiuwenswarm.server.rsi.ppt_flow import run_ppt_flow


def test_run_ppt_flow_rejects_a_blank_requirement() -> None:
    with pytest.raises(RsiBadRequest):
        asyncio.run(run_ppt_flow({"model": "demo", "rounds": 1}))


def test_save_ppt_asset_returns_an_absolute_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from jiuwenswarm.server.rsi import ppt_brief

    monkeypatch.setattr(ppt_brief, "_draft_workspace", lambda conversation_id: tmp_path / conversation_id)
    path = ppt_brief.save_ppt_asset("flow-1", "notes.docx", b"hello", "material")
    assert path.is_file()
    assert path.read_bytes() == b"hello"
    assert "input" in path.parts and "material" in path.parts
    html_path = ppt_brief.save_ppt_asset("flow-1", "theme.html", b"<html></html>", "template")
    assert html_path.is_file()
    with pytest.raises(ValueError, match="template_must_be_ppt_or_html"):
        ppt_brief.save_ppt_asset("flow-1", "notes.docx", b"x", "template")

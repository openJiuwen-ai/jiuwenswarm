# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""The flow page payload is a compact view of one K-round run."""

import asyncio
import json
from pathlib import Path

import pytest

from jiuwenswarm.agents.harness.common.rsi.errors import RsiBadRequest
from jiuwenswarm.server.rsi.ppt_flow import run_ppt_flow


def test_run_ppt_flow_rejects_a_blank_requirement() -> None:
    with pytest.raises(RsiBadRequest):
        asyncio.run(run_ppt_flow({"model": "demo", "rounds": 1}))


def test_run_ppt_flow_returns_the_round_summary(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: dict[str, object] = {}

    class _Brief:
        @staticmethod
        def model_dump() -> dict[str, str]:
            return {"topic": "季度会"}

    class _Result:
        status = "STOPPED"
        stop_reason = "达到最大优化轮次"
        question = ""
        brief = _Brief()
        artifact = None
        task = {"status": "STOPPED", "current_iteration": 1}

    async def _run(requirement: str, **kwargs: object) -> _Result:
        workspace = Path(str(kwargs["workspace"]))
        seen["requirement"] = requirement
        seen["rounds"] = kwargs["rounds"]
        round_dir = workspace / "rounds" / "1"
        round_dir.mkdir(parents=True)
        (round_dir / "evaluation_report.json").write_text(
            json.dumps({"overall": {"total_score": 70, "ready_for_delivery": False}}, ensure_ascii=False),
            encoding="utf-8",
        )
        (round_dir / "edit_plan.json").write_text(
            json.dumps(
                {"plan_id": "plan-1", "edits": [{"instruction": "补一页数据"}]},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return _Result()

    monkeypatch.setattr("openjiuwen.rsi.artifact_rsi.ppt_opt.flow.run_rounds", _run)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rsi.model_resolver.RsiModelConfigResolver.build_model",
        lambda self, model_ref: object(),
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.rsi.ppt_flow._draft_workspace",
        lambda conversation_id: tmp_path / conversation_id,
    )

    payload = asyncio.run(
        run_ppt_flow(
            {
                "model": "demo",
                "conversation_id": "flow-1",
                "message": "做一份季度会",
                "rounds": 1,
            }
        )
    )

    assert seen == {"requirement": "做一份季度会", "rounds": 1}
    assert payload["status"] == "STOPPED"
    assert payload["brief"]["topic"] == "季度会"
    assert payload["rounds"][0]["total_score"] == 70
    assert payload["rounds"][0]["instructions"] == ["补一页数据"]


def test_run_ppt_flow_queues_a_clarification_reply(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: dict[str, object] = {}
    workspace = tmp_path / "flow-1"
    workspace.mkdir()
    (workspace / "task.json").write_text(
        json.dumps(
            {
                "status": "WAIT_USER",
                "wait_reason": "clarification",
                "brief_revision": 0,
                "requirement": "做一份3页ppt",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    def _revise(root: Path, revision: int, feedback: str) -> dict:
        seen["revision"] = revision
        seen["feedback"] = feedback
        return {}

    async def _run(requirement: str, **kwargs: object) -> object:
        seen["requirement"] = requirement

        class _Result:
            status = "WAIT_USER"
            stop_reason = ""
            question = "汇报目的"
            brief = None
            artifact = None
            task = {"status": "WAIT_USER"}

        return _Result()

    monkeypatch.setattr("openjiuwen.rsi.artifact_rsi.ppt_opt.flow.controller.revise_brief", _revise)
    monkeypatch.setattr("openjiuwen.rsi.artifact_rsi.ppt_opt.flow.state.load_task", lambda root: json.loads((root / "task.json").read_text(encoding="utf-8")))
    monkeypatch.setattr("openjiuwen.rsi.artifact_rsi.ppt_opt.flow.run_rounds", _run)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rsi.model_resolver.RsiModelConfigResolver.build_model",
        lambda self, model_ref: object(),
    )
    monkeypatch.setattr("jiuwenswarm.server.rsi.ppt_flow._draft_workspace", lambda conversation_id: workspace)

    asyncio.run(
        run_ppt_flow(
            {
                "model": "demo",
                "conversation_id": "flow-1",
                "message": "做一份3页ppt\n\n补充：班级",
                "rounds": 1,
            }
        )
    )

    assert seen["feedback"] == "班级"
    assert seen["revision"] == 0
    assert seen["requirement"] == "做一份3页ppt\n\n补充：班级"


def test_run_ppt_flow_confirms_the_displayed_brief(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: dict[str, object] = {}
    workspace = tmp_path / "flow-1"
    workspace.mkdir()
    (workspace / "task.json").write_text(
        json.dumps(
            {
                "status": "WAIT_USER",
                "wait_reason": "brief_confirmation",
                "brief_revision": 1,
                "requirement": "国庆ppt，给学生讲解用，3页",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    def _confirm(root: Path, revision: int) -> dict:
        seen["confirm_revision"] = revision
        return {}

    def _revise(root: Path, revision: int, feedback: str) -> dict:
        seen["feedback"] = feedback
        return {}

    async def _run(requirement: str, **kwargs: object) -> object:
        class _Result:
            status = "GENERATE"
            stop_reason = ""
            question = ""
            brief = None
            artifact = None
            task = {"status": "GENERATE"}

        return _Result()

    monkeypatch.setattr("openjiuwen.rsi.artifact_rsi.ppt_opt.flow.controller.confirm_brief", _confirm)
    monkeypatch.setattr("openjiuwen.rsi.artifact_rsi.ppt_opt.flow.controller.revise_brief", _revise)
    monkeypatch.setattr(
        "openjiuwen.rsi.artifact_rsi.ppt_opt.flow.state.load_task",
        lambda root: json.loads((root / "task.json").read_text(encoding="utf-8")),
    )
    monkeypatch.setattr("openjiuwen.rsi.artifact_rsi.ppt_opt.flow.run_rounds", _run)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rsi.model_resolver.RsiModelConfigResolver.build_model",
        lambda self, model_ref: object(),
    )
    monkeypatch.setattr("jiuwenswarm.server.rsi.ppt_flow._draft_workspace", lambda conversation_id: workspace)

    asyncio.run(
        run_ppt_flow(
            {
                "model": "demo",
                "conversation_id": "flow-1",
                "message": "国庆ppt，给学生讲解用，3页\n\n补充：确认",
                "rounds": 3,
            }
        )
    )

    assert seen == {"confirm_revision": 1}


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

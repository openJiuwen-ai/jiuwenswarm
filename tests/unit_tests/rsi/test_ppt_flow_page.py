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
            return {"input_kind": "topic", "topic": "季度会", "status": "confirmed"}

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

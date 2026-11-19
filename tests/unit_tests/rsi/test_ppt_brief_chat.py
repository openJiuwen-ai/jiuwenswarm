# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""PPT brief chat payload formatting."""

import asyncio
from pathlib import Path

import pytest

from jiuwenswarm.agents.harness.common.rsi.errors import RsiBadRequest
from jiuwenswarm.server.rsi.ppt_brief import format_ppt_brief_result, generate_ppt_draft


def test_format_answer_extracts_brief() -> None:
    payload = format_ppt_brief_result(
        {
            "result_type": "answer",
            "output": """```json
            {"input_kind":"topic","topic":"季度会","status":"confirmed"}
            ```""",
        }
    )

    assert payload["brief"]["topic"] == "季度会"
    assert payload["brief"]["input_kind"] == "topic"
    assert payload["questions"] == []


def test_format_interrupt_returns_questions() -> None:
    payload = format_ppt_brief_result(
        {
            "result_type": "interrupt",
            "state": [{"questions": [{"question": "主题是什么？", "options": []}]}],
        }
    )

    assert payload["brief"] is None
    assert payload["questions"][0]["question"] == "主题是什么？"


def test_generate_ppt_draft_rejects_a_missing_brief() -> None:
    with pytest.raises(RsiBadRequest):
        asyncio.run(generate_ppt_draft({"model": "demo"}))


def test_generate_ppt_draft_starts_from_confirmed_brief(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: dict[str, str] = {}

    class _Artifact:
        file_uri = "artifact://ppt-v0"

    class _Result:
        artifact = _Artifact()

        @staticmethod
        def model_dump() -> dict[str, object]:
            return {
                "status": "success",
                "artifact": {"file_uri": "artifact://ppt-v0"},
                "execution": {"summary": "已生成初稿"},
            }

    async def _generate(brief, **kwargs):
        del kwargs
        seen["topic"] = brief.topic
        return _Result()

    monkeypatch.setattr("openjiuwen.rsi.artifact_rsi.ppt_opt.skill_adapter.generate", _generate)
    monkeypatch.setattr(
        "openjiuwen.rsi.artifact_rsi.ppt_opt.skill_adapter.resolve_artifact",
        lambda workspace, file_uri: tmp_path / "ppt-v0.pptx",
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rsi.model_resolver.RsiModelConfigResolver.build_model",
        lambda self, model_ref: object(),
    )

    payload = asyncio.run(
        generate_ppt_draft(
            {
                "model": "demo",
                "conversation_id": "chat-1",
                "brief": {"input_kind": "topic", "topic": "新品发布", "status": "confirmed"},
            }
        )
    )

    assert seen["topic"] == "新品发布"
    assert payload["status"] == "success"
    assert str(payload["file_path"]).endswith("ppt-v0.pptx")


def test_edit_ppt_draft_starts_from_an_edit_brief(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: dict[str, str] = {}

    class _Artifact:
        file_uri = "artifact://ppt-v0"

    class _Result:
        artifact = _Artifact()

        @staticmethod
        def model_dump() -> dict[str, object]:
            return {
                "status": "success",
                "artifact": {"file_uri": "artifact://ppt-v0"},
                "execution": {"summary": "已按 Brief 编辑"},
            }

    async def _edit(brief, **kwargs):
        del kwargs
        seen["source"] = brief.source_pptx
        return _Result()

    monkeypatch.setattr("openjiuwen.rsi.artifact_rsi.ppt_opt.skill_adapter.edit", _edit)
    monkeypatch.setattr(
        "openjiuwen.rsi.artifact_rsi.ppt_opt.skill_adapter.resolve_artifact",
        lambda workspace, file_uri: tmp_path / "ppt-v0.pptx",
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rsi.model_resolver.RsiModelConfigResolver.build_model",
        lambda self, model_ref: object(),
    )

    from jiuwenswarm.server.rsi.ppt_brief import edit_ppt_draft

    payload = asyncio.run(
        edit_ppt_draft(
            {
                "model": "demo",
                "conversation_id": "chat-1",
                "brief": {
                    "input_kind": "edit",
                    "source_pptx": "D:/deck.pptx",
                    "hard_requirements": ["把第 3 页标题改成红色"],
                    "status": "confirmed",
                },
            }
        )
    )

    assert seen["source"] == "D:/deck.pptx"
    assert payload["status"] == "success"
    assert str(payload["file_path"]).endswith("ppt-v0.pptx")


def test_format_plain_answer_has_no_brief() -> None:
    payload = format_ppt_brief_result({"result_type": "answer", "output": "还缺主题"})

    assert payload["reply"] == "还缺主题"
    assert payload["brief"] is None

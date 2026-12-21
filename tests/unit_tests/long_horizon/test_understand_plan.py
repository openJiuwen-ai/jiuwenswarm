# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Understand / Plan building blocks: admission, localization, memory, pairing, language."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from jiuwenswarm.long_horizon.clarification.budget import SideCallBudgetExhausted
from jiuwenswarm.long_horizon.errors import RuntimeContractError
from jiuwenswarm.long_horizon.flow.preparation import original_task_pair, task_brief, validate_pair
from jiuwenswarm.long_horizon.host.admission import RunAdmission
from jiuwenswarm.long_horizon.localization import localize, localization_prompt, parse_reply
from jiuwenswarm.long_horizon.memory import CommandMemory, memory_from_config, recall


def test_admission_tickets_follow_the_phase_deadline():
    now = [1000.0]
    admission = RunAdmission(1060.0, clock=lambda: now[0])
    ticket = admission.admit("clarification-proposal-1")
    assert ticket.timeout_seconds == pytest.approx(60.0)
    assert admission.role_call_limit is None and admission.role_call_limit_known
    assert admission.optional_pair_stop("a", "b") is None
    shorter = admission.with_deadline(1010.0)
    shorter.admit("selector")
    assert admission.admitted == ["clarification-proposal-1", "selector"]
    now[0] = 1059.0
    with pytest.raises(SideCallBudgetExhausted):
        admission.admit("late")
    assert admission.refused == "window_budget_exhausted"
    with pytest.raises(SideCallBudgetExhausted) as optional:
        admission.try_admit_optional("supplement")
    assert getattr(optional.value, "hard_deadline", False)
    assert admission.optional_pair_stop("a", "b") == "window_budget_exhausted"


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "view"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "core.py").write_text(
        "def parse(text):\n    return text.split()\n\n\ndef run(text):\n    return parse(text)\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_core.py").write_text("from pkg.core import run\n", encoding="utf-8")
    return root


@pytest.mark.asyncio
async def test_localization_runs_model_directed_graph_queries(tmp_path):
    view = _repo(tmp_path)
    replies = iter([
        json.dumps({"queries": [{"name": "find_code_definition", "arguments": {"definition_name": "parse"}}]}),
        json.dumps({"locations": [{"file_path": "pkg/core.py", "symbol": "parse", "role": "primary",
                                   "reason": "tokenizer"}]}),
    ])
    prompts = []

    async def investigate(prompt, number):
        prompts.append(prompt)
        return next(replies)

    result = await localize(view, "make parse handle commas", investigate, output=tmp_path / "graph",
                            s0_identity="s0", language="cn")
    assert result["status"] == "available"
    assert result["query_count"] == 1
    assert [row["file_path"] for row in result["locations"]] == ["pkg/core.py"]
    assert prompts[0].startswith("[SUITE_LOCALIZATION]\n用实际的冻结代码库图")
    assert (tmp_path / "graph" / "code-localization.json").is_file()


@pytest.mark.asyncio
async def test_localization_degrades_to_the_deterministic_graph_result(tmp_path):
    view = _repo(tmp_path)

    async def investigate(prompt, number):
        raise RuntimeError("model unavailable")

    result = await localize(view, "parse", investigate, output=tmp_path / "graph", s0_identity="s0")
    assert result["status"] == "degraded" and result["mode"] == "deterministic-graph-fallback"
    with pytest.raises(ValueError):
        await localize(view, "parse", investigate, output=view / "inside", s0_identity="s0")


def test_parse_reply_accepts_one_fence_only():
    assert parse_reply('note\n```json\n{"queries": []}\n```') == {"queries": []}
    with pytest.raises(ValueError):
        parse_reply("```json\n{}\n```\n```json\n{}\n```")


@pytest.mark.asyncio
async def test_memory_command_and_degradation(tmp_path):
    assert memory_from_config({}) is None
    assert memory_from_config({"enabled": False, "command": "x", "receipt": "y"}) is None
    receipt = tmp_path / "receipt.json"
    receipt.write_text("{}", encoding="utf-8")
    script = tmp_path / "memory.py"
    script.write_text(
        "import json, sys\nrequest = json.load(sys.stdin)\n"
        "print(json.dumps({'text': 'remembered: ' + request['requirement']}))\n", encoding="utf-8")
    memory = memory_from_config({"command": [sys.executable, str(script)], "receipt": str(receipt)})
    assert isinstance(memory, CommandMemory)
    assert await recall(memory, str(tmp_path), "task") == {"status": "available", "text": "remembered: task"}
    receipt.write_text('{"changed": true}', encoding="utf-8")
    degraded = await recall(memory, str(tmp_path), "task")
    assert degraded["status"] == "degraded"
    assert await recall(None, str(tmp_path), "task") == {"status": "disabled", "text": ""}


def test_pair_validation_and_original_task_fallback():
    pair = original_task_pair("Add a --verbose flag")
    assert pair["goal_contract"]["acceptance_criteria"][0]["id"] == "original-task-complete"
    bad = {"goal_contract": pair["goal_contract"], "initial_plan": {**pair["initial_plan"], "missions": []}}
    with pytest.raises(RuntimeContractError):
        validate_pair(bad)
    with pytest.raises(RuntimeContractError):
        validate_pair({**pair, "public_verification": {"status": "ready", "checks": [
            {"id": "c1", "command": "true", "target_ac_ids": ["original-task-complete"]}]}})
    preparation = {**pair, "memory": {"text": ""}, "localization": {"text": "- pkg/core.py"}}
    assert "## 原始需求（权威）" in task_brief("任务", "", preparation, "cn")
    assert "## Original requirement (authority)" in task_brief("task", "", preparation)


def test_localization_prompt_keeps_the_protocol_in_both_languages(tmp_path):
    from jiuwenswarm.long_horizon.semantic_graph import RepositoryGraph

    graph = RepositoryGraph(_repo(tmp_path))
    for language in ("cn", "en"):
        prompt = localization_prompt("task", graph, [], language)
        assert '{"queries":[{"name":TOOL,"arguments":{...}}]}' in prompt
        assert '"role":"primary|propagation|validation"' in prompt


def test_run_language_follows_the_leader_build_context():
    from types import SimpleNamespace

    from jiuwenswarm.long_horizon.host.context import resolve_run_language

    assert resolve_run_language(SimpleNamespace(language="cn")) == "cn"
    assert resolve_run_language(SimpleNamespace(language="en")) == "en"
    assert resolve_run_language(None) == "en"
    _ = time

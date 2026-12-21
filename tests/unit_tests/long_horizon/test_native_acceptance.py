# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Contracts for the Team Code handoff and the public-check prompt."""

import pytest

from jiuwenswarm.long_horizon.clarification.prompts import (
    build_pact_goal_contract_prompt,
    pact_goal_contract_instructions,
)
from jiuwenswarm.long_horizon.flow.prompts import public_verification_context
from jiuwenswarm.long_horizon.host.trust import published_workflow_path


def test_skill_preserves_task_and_reports_actual_outcome_after_delivery():
    skill = published_workflow_path().parents[1] / "SKILL.md"
    guide = skill.read_text(encoding="utf-8")
    assert "original request verbatim" in guide
    assert "reporting instructions for your final reply" in guide
    assert "Report the returned status first" in guide
    assert "Do not silently substitute" in guide
    assert "report file" in guide and "required test commands" in guide


@pytest.mark.parametrize("task", [
    "用内置技能，预算 25 分钟。实现计时器，运行 make test，生成报告文件。最后在聊天里总结。",
    "Use the built-in skill for 25 minutes. Implement a timer, run make test, deliver report.md and summarize.",
])
def test_contract_preserves_deliverables_and_distinguishes_launch_and_reply(task):
    request = build_pact_goal_contract_prompt(task, "", "Keep the existing API.")
    assert task in request and "Keep the existing API." in request
    policy = pact_goal_contract_instructions()
    assert "before the Team Code Leader replies" in policy
    assert "selecting this built-in skill" in policy and "scheduling budget" in policy
    assert "Preserve all requested deliverables and constraints as acceptance criteria" in policy
    for obligation in ("report file", "timer or workflow", "performance limits", "specified test command"):
        assert obligation in policy


@pytest.mark.parametrize("host_evidence", [False, True])
@pytest.mark.parametrize("language", ["cn", "en"])
def test_public_checks_keep_test_execution_and_avoid_format_only_verdicts(host_evidence, language):
    requirement = "Run `make test`"
    contract = {"acceptance_criteria": [{"id": "test-command", "text": requirement}]}
    prompt = public_verification_context(requirement, "", contract, None, language, host_evidence=host_evidence)
    assert requirement in prompt and "test-command" in prompt
    if language == "cn":
        assert "退出状态" in prompt and "特定版本" in prompt
        assert "未执行、零用例、跳过、失败或缺少执行证据都不能算通过" in prompt
        assert "无法证明此前执行过" in prompt
    else:
        assert "exit status" in prompt and "version-specific" in prompt
        assert "unexecuted, empty, skipped or failed check, or missing execution evidence" in prompt
        assert "does not prove that a prior action happened" in prompt

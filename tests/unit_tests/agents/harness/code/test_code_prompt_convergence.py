# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The normal Code entry point owns the production text, without a second profile."""

import inspect
from jiuwenswarm.agents.harness.code.prompt.code_prompt_builder import build_code_system_prompt


def test_normal_code_entry_is_the_only_static_template():
    assert "brief" not in inspect.signature(build_code_system_prompt).parameters
    text = build_code_system_prompt()
    assert text.count("# Doing tasks") == 1
    assert text.count("# Using your tools") == 1
    assert "instructions to inspect and change the current project" in text


def test_code_keeps_repository_evidence_and_completion_requirements():
    text = build_code_system_prompt()
    assert "verify API signatures/behavior from repository evidence" in text
    assert "Stop exploring once" in text
    assert "Make the smallest complete fix" in text
    assert "Verify completion by running the relevant test/script" in text
    assert "Continue unfinished work after context summarization" in text


def test_code_keeps_permissions_git_safety_and_truthful_delivery():
    text = build_code_system_prompt()
    assert "A denied call is declined" in text
    assert "explicit request for that action" in text
    assert "Never put credentials in code, logs or Git" in text
    assert "Report unavailable/skipped/failed verification honestly" in text
    assert "concise, self-contained response" in text
    assert "file_path:line_number" in text


def test_intro_retains_security_scope_and_url_exception():
    text = build_code_system_prompt()
    assert "Assist with authorized security testing" in text
    assert "Refuse requests for destructive techniques" in text
    assert "C2 frameworks, credential testing, exploit development" in text
    assert "CTF competitions" in text
    assert "NEVER generate or guess URLs" in text
    assert "unless you are confident" in text
    assert "URLs provided by the user" in text

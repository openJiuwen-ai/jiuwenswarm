# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for PTC memory tool instructions."""

import pytest

from jiuwenswarm.agents.harness.ptc.prompts import render_ptc_prompt_section


@pytest.mark.parametrize("language", ["en", "zh"])
def test_ptc_prompt_omits_unavailable_coding_memory_tools(language):
    prompt = render_ptc_prompt_section([], language=language)

    for operation in ("write", "read", "edit"):
        assert f"agent_memory_coding_memory_{operation}" not in prompt
    assert "agent_memory_search" in prompt

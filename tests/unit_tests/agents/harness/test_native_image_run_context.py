# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Per-turn image resources survive SDK work-item isolation without leaking."""

from types import SimpleNamespace
from dataclasses import dataclass

import pytest

from openjiuwen.core.common.run_context import RunContext, normalize_run_context

from jiuwenswarm.agents.harness.common.prompt import user_prompt_builder as prompts


def _image(path="/uploads/current.png"):
    return {"type": "image", "path": path, "filename": "current.png", "mime_type": "image/png"}


@pytest.mark.parametrize("context", [
    {"session_id": "session-1", "goal_id": "goal-1", "extra": {"raw_query": "original"}},
    RunContext(session_id="session-1", extra={"raw_query": "original", "goal_id": "goal-1"}),
])
def test_native_image_run_context_preserves_metadata_and_copies_input(context):
    original = {"query": "describe", "run": {"kind": "normal", "context": context},
                "_multimodal_image_files": [_image()]}
    result = prompts.prepare_image_tool_inputs(
        {}, original, enable_read_image_multimodal=True, vision_tool_available=False,
    )
    run = normalize_run_context(result["run"]["context"])
    callback = SimpleNamespace(inputs=SimpleNamespace(run_context=run), extra={})
    assert prompts.multimodal_image_files_for_context(callback) == [_image()]
    assert run.session_id == "session-1"
    assert run.extra["goal_id"] == "goal-1"
    assert run.extra["raw_query"] == "original"
    assert result["run"]["kind"] == "normal"
    result["_multimodal_image_files"][0]["path"] = "/changed.png"
    assert prompts.multimodal_image_files_for_context(callback)[0]["path"] == "/uploads/current.png"
    before = normalize_run_context(context)
    assert before.extra == {"raw_query": "original", "goal_id": "goal-1"}


def test_model_call_context_reads_sdk_bridged_run_context():
    result = prompts.prepare_image_tool_inputs(
        {}, {"query": "describe", "_multimodal_image_files": [_image()]},
        enable_read_image_multimodal=True, vision_tool_available=False,
    )
    context = SimpleNamespace(inputs=SimpleNamespace(), extra={"run_context": normalize_run_context(result["run"]["context"])})
    assert prompts.multimodal_image_files_for_context(context) == [_image()]


@pytest.mark.parametrize("native", [False, True])
def test_empty_or_fallback_turn_masks_inherited_native_images(native):
    token = prompts.set_current_multimodal_image_files([_image("/old-turn.png")])
    try:
        inputs = {"query": "next turn"}
        if not native:
            inputs["_multimodal_image_files"] = [_image()]
        result = prompts.prepare_image_tool_inputs(
            {"media_items": [_image()] if not native else []}, inputs,
            enable_read_image_multimodal=native, vision_tool_available=True,
        )
        context = SimpleNamespace(inputs=SimpleNamespace(), extra={"run_context": normalize_run_context(result["run"]["context"])})
        assert prompts.multimodal_image_files_for_context(context) == []
        if not native:
            assert "jiuwenswarm_image_tool_context" in result["query"]
    finally:
        prompts.reset_current_multimodal_image_files(token)


def test_legacy_in_process_image_context_remains_available():
    token = prompts.set_current_multimodal_image_files([_image()])
    try:
        assert prompts.multimodal_image_files_for_context(SimpleNamespace(extra={})) == [_image()]
    finally:
        prompts.reset_current_multimodal_image_files(token)


def test_non_image_run_context_values_keep_their_types():
    @dataclass
    class ExistingMetadata:
        value: str

    metadata = ExistingMetadata("unchanged")
    result = prompts.prepare_image_tool_inputs(
        {}, {"query": "describe", "run": {"context": RunContext(extra={"existing": metadata})}},
        enable_read_image_multimodal=True, vision_tool_available=False,
    )
    context = normalize_run_context(result["run"]["context"])
    assert isinstance(context.extra["existing"], ExistingMetadata)
    assert context.extra["existing"].value == "unchanged"

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Per-turn image resources survive SDK work-item isolation without leaking."""

from collections import UserDict
from dataclasses import dataclass
import json
from types import MappingProxyType, SimpleNamespace

import pytest

from openjiuwen.core.common.run_context import RunContext, normalize_run_context
from openjiuwen.core.session import InteractiveInput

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


@pytest.mark.parametrize("pending", [None, 17, "not-a-list", {"path": "/ignored.png"}])
def test_non_list_native_image_inputs_produce_an_empty_snapshot(pending):
    original = {"query": "describe", "_multimodal_image_files": pending}
    result = prompts.prepare_image_tool_inputs(
        {}, original, enable_read_image_multimodal=True, vision_tool_available=False,
    )
    context = SimpleNamespace(inputs=SimpleNamespace(run_context=result["run"]["context"]))
    assert prompts.multimodal_image_files_for_context(context) == []
    assert result["query"] == "describe"
    assert original == {"query": "describe", "_multimodal_image_files": pending}


@pytest.mark.parametrize("run", [None, 17, "not-a-mapping", ["invalid"]])
def test_non_mapping_run_inputs_do_not_break_native_images(run):
    original = {"query": "describe", "run": run, "_multimodal_image_files": [_image()]}
    result = prompts.prepare_image_tool_inputs(
        {}, original, enable_read_image_multimodal=True, vision_tool_available=False,
    )
    context = SimpleNamespace(inputs=SimpleNamespace(run_context=result["run"]["context"]))
    assert prompts.multimodal_image_files_for_context(context) == [_image()]
    assert original["run"] is run


@pytest.mark.parametrize("mapping", [dict, UserDict, MappingProxyType])
@pytest.mark.parametrize("bridged", [False, True])
@pytest.mark.parametrize("has_image", [False, True])
def test_mapping_callback_context_uses_current_snapshot(mapping, bridged, has_image):
    images = [_image()] if has_image else []
    run_context = mapping({"extra": mapping({"jiuwenswarm_multimodal_image_files": images})})
    callback = SimpleNamespace(
        inputs=mapping({}) if bridged else mapping({"run_context": run_context}),
        extra=mapping({"run_context": run_context}) if bridged else mapping({}),
    )
    token = prompts.set_current_multimodal_image_files([_image("/old-turn.png")])
    try:
        assert prompts.multimodal_image_files_for_context(callback) == images
    finally:
        prompts.reset_current_multimodal_image_files(token)


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("accepted_resume", [False, True])
@pytest.mark.parametrize("replacement", [False, True])
def test_resume_inherits_only_its_accepted_native_image_context(native, accepted_resume, replacement):
    window = SimpleNamespace(_window_mutators=[])
    previous = [_image("/pending-task.png")]
    prompts.ensure_multimodal_image_window_mutator(window, previous)
    uploaded = [_image("/replacement.png")] if replacement else []
    result = prompts.prepare_image_tool_inputs(
        {}, {"query": InteractiveInput(), "_multimodal_image_files": uploaded},
        enable_read_image_multimodal=native, vision_tool_available=False,
    )
    extra = {"run_context": normalize_run_context(result["run"]["context"])}
    if accepted_resume:
        extra["_original_query"] = "Describe the pending task's image"
    callback = SimpleNamespace(inputs=SimpleNamespace(), extra=extra, context=window)
    token = prompts.set_current_multimodal_image_files([_image("/unrelated-task.png")])
    try:
        expected = uploaded if native and replacement else previous if native and accepted_resume else []
        assert prompts.multimodal_image_files_for_context(callback) == expected
        fresh = prompts.prepare_image_tool_inputs(
            {}, {"query": "New task without images"},
            enable_read_image_multimodal=True, vision_tool_available=False,
        )
        extra["run_context"] = normalize_run_context(fresh["run"]["context"])
        assert prompts.multimodal_image_files_for_context(callback) == []
    finally:
        prompts.reset_current_multimodal_image_files(token)


def test_resume_without_an_existing_image_context_stays_empty():
    result = prompts.prepare_image_tool_inputs(
        {}, {"query": InteractiveInput()},
        enable_read_image_multimodal=True, vision_tool_available=False,
    )
    callback = SimpleNamespace(inputs=SimpleNamespace(), context=None, extra={
        "_original_query": "An interrupted task without images",
        "run_context": normalize_run_context(result["run"]["context"]),
    })
    token = prompts.set_current_multimodal_image_files([_image("/unrelated-task.png")])
    try:
        assert prompts.multimodal_image_files_for_context(callback) == []
    finally:
        prompts.reset_current_multimodal_image_files(token)


@pytest.mark.parametrize("snapshot", [None, [], [_image("/outer.png")]])
def test_outer_snapshot_takes_precedence_over_bridged_snapshot(snapshot):
    window = SimpleNamespace(_window_mutators=[])
    pending = [_image("/pending.png")]
    prompts.ensure_multimodal_image_window_mutator(window, pending)
    key = "jiuwenswarm_multimodal_image_files"
    callback = SimpleNamespace(
        inputs=SimpleNamespace(run_context=RunContext(extra={key: snapshot})), context=window,
        extra={"run_context": RunContext(extra={key: [_image("/bridged.png")]}),
               "_original_query": "Resume the pending task"},
    )
    token = prompts.set_current_multimodal_image_files([_image("/unrelated.png")])
    try:
        assert prompts.multimodal_image_files_for_context(callback) == (pending if snapshot is None else snapshot)
    finally:
        prompts.reset_current_multimodal_image_files(token)


def test_outer_metadata_without_a_snapshot_keeps_the_bridged_snapshot():
    callback = SimpleNamespace(
        inputs=SimpleNamespace(run_context=RunContext(extra={"existing": "metadata"})),
        extra={"run_context": RunContext(extra={"jiuwenswarm_multimodal_image_files": [_image()]})},
    )
    token = prompts.set_current_multimodal_image_files([_image("/unrelated.png")])
    try:
        assert prompts.multimodal_image_files_for_context(callback) == [_image()]
    finally:
        prompts.reset_current_multimodal_image_files(token)


def test_restored_resume_metadata_does_not_read_another_contexts_images():
    old_window = SimpleNamespace(_window_mutators=[])
    prompts.ensure_multimodal_image_window_mutator(old_window, [_image("/old-context.png")])
    prepared = prompts.prepare_image_tool_inputs(
        {}, {"query": InteractiveInput()},
        enable_read_image_multimodal=True, vision_tool_available=False,
    )
    restored = normalize_run_context(json.loads(json.dumps(prepared["run"]["context"])))
    callback = SimpleNamespace(
        inputs=SimpleNamespace(run_context=restored), context=SimpleNamespace(_window_mutators=[]),
        extra={"_original_query": "A restored interrupted task"},
    )
    token = prompts.set_current_multimodal_image_files([_image("/unrelated-request.png")])
    try:
        assert prompts.multimodal_image_files_for_context(callback) == []
        assert old_window._window_mutators
    finally:
        prompts.reset_current_multimodal_image_files(token)

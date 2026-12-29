# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for API_BASE restoration in task memory init."""

import os

import pytest

from jiuwenswarm.agents.harness.common.tools import task_tools


@pytest.fixture(autouse=True)
def _reset_singleton(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(task_tools, "_service", None)
    monkeypatch.setattr(task_tools, "_apply_ce_defaults", lambda: None)
    yield
    monkeypatch.setattr(task_tools, "_service", None)


@pytest.fixture
def task_memory_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TASK_MEMORY_LLM_MODEL", "llm-model")
    monkeypatch.setenv("TASK_MEMORY_EMBED_MODEL", "embed-model")
    monkeypatch.setenv("TASK_MEMORY_API_KEY", "task-key")
    monkeypatch.setenv("TASK_MEMORY_API_BASE", "https://task-memory.invalid")
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: {})


def test_api_base_restored_when_init_raises(task_memory_env, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("API_BASE", "https://keep.invalid")

    def failing_init(*args, **kwargs):
        # The swap must be in place while the service reads its config.
        assert os.environ["API_BASE"] == "https://task-memory.invalid"
        raise RuntimeError("boom")

    monkeypatch.setattr(task_tools, "TaskMemoryService", failing_init)

    assert task_tools._get_service() is None
    # The pre-existing value survives even though the constructor raised.
    assert os.environ["API_BASE"] == "https://keep.invalid"


def test_api_base_removed_after_init_without_prior_value(task_memory_env, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("API_BASE", raising=False)

    captured: dict = {}

    def recording_init(*args, **kwargs):
        captured["base_during_init"] = os.environ.get("API_BASE")
        return object()

    monkeypatch.setattr(task_tools, "TaskMemoryService", recording_init)

    assert task_tools._get_service() is not None
    assert captured["base_during_init"] == "https://task-memory.invalid"
    assert "API_BASE" not in os.environ

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for the task memory api_base ce_config override."""

import pytest

from jiuwenswarm.agents.harness.common.tools import ce_config as ce_mod
from jiuwenswarm.agents.harness.common.tools import task_tools


@pytest.fixture(autouse=True)
def _reset_singleton(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(task_tools, "_service", None)
    monkeypatch.setattr(task_tools, "_apply_ce_defaults", lambda: None)
    yield
    monkeypatch.setattr(task_tools, "_service", None)


@pytest.fixture
def ce_store(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Isolated in-process ce_config store; get/set_value hit real code."""
    store: dict = {}
    monkeypatch.setattr(ce_mod, "_config", store)
    monkeypatch.setattr(ce_mod, "_config_loaded", True)
    return store


@pytest.fixture
def task_memory_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TASK_MEMORY_LLM_MODEL", "llm-model")
    monkeypatch.setenv("TASK_MEMORY_EMBED_MODEL", "embed-model")
    monkeypatch.setenv("TASK_MEMORY_API_KEY", "task-key")
    monkeypatch.setenv("TASK_MEMORY_API_BASE", "https://task-memory.invalid")
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: {})


def test_api_base_override_wins_over_seeded_main_endpoint(
    task_memory_env, ce_store: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # _apply_ce_defaults() seeds the main model endpoint into ce_config;
    # the task memory override must still win while the service reads it.
    ce_store["API_BASE"] = "https://main-model.invalid"

    captured: dict = {}

    def recording_init(*args, **kwargs):
        captured["base"] = ce_mod.get("API_BASE")
        return object()

    monkeypatch.setattr(task_tools, "TaskMemoryService", recording_init)

    assert task_tools._get_service() is not None
    assert captured["base"] == "https://task-memory.invalid"


def test_seeded_ce_config_value_restored_after_init(
    task_memory_env, ce_store: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ce_store["API_BASE"] = "https://main-model.invalid"
    monkeypatch.setattr(task_tools, "TaskMemoryService", lambda *a, **k: object())

    assert task_tools._get_service() is not None
    assert ce_store["API_BASE"] == "https://main-model.invalid"


def test_ce_config_entry_removed_when_not_seeded_before(
    task_memory_env, ce_store: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(task_tools, "TaskMemoryService", lambda *a, **k: object())

    assert task_tools._get_service() is not None
    assert "API_BASE" not in ce_store


def test_ce_config_restored_when_init_raises(
    task_memory_env, ce_store: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ce_store["API_BASE"] = "https://main-model.invalid"

    def failing_init(*args, **kwargs):
        assert ce_mod.get("API_BASE") == "https://task-memory.invalid"
        raise RuntimeError("boom")

    monkeypatch.setattr(task_tools, "TaskMemoryService", failing_init)

    assert task_tools._get_service() is None
    assert ce_store["API_BASE"] == "https://main-model.invalid"

# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Regression tests for the experience task-memory service bootstrap."""

import os

import jiuwenswarm.agents.harness.common.tools.task_tools as task_tools


class _FailingService:
    def __init__(self, **kwargs):
        raise RuntimeError("service unavailable")


def test_api_base_env_is_restored_when_service_construction_fails(monkeypatch):
    monkeypatch.setenv("API_BASE", "http://original")
    monkeypatch.setattr(task_tools, "_apply_ce_defaults", lambda: None)
    monkeypatch.setattr(task_tools, "TaskMemoryService", _FailingService)
    monkeypatch.setattr(task_tools, "_service", None)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.memory.config.get_task_memory_config",
        lambda: {
            "api_key": "key",
            "llm_model": "llm",
            "embedding_model": "embed",
            "api_base": "http://temporary",
        },
    )
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: {"embed": {}})

    assert task_tools._get_service() is None

    assert os.environ["API_BASE"] == "http://original"


def test_api_base_env_is_removed_when_it_was_unset(monkeypatch):
    monkeypatch.delenv("API_BASE", raising=False)
    monkeypatch.setattr(task_tools, "_apply_ce_defaults", lambda: None)
    monkeypatch.setattr(task_tools, "TaskMemoryService", _FailingService)
    monkeypatch.setattr(task_tools, "_service", None)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.memory.config.get_task_memory_config",
        lambda: {
            "api_key": "key",
            "llm_model": "llm",
            "embedding_model": "embed",
            "api_base": "http://temporary",
        },
    )
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: {"embed": {}})

    assert task_tools._get_service() is None

    assert "API_BASE" not in os.environ

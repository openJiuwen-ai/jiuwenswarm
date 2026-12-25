# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

# pylint: disable=protected-access

"""Regression tests for request context crossing the DeepAgent input boundary."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from openjiuwen.core.single_agent.rail.base import ModelCallInputs
from openjiuwen.harness.deep_agent import DeepAgent

from jiuwenswarm.agents.harness.common.prompt.prompt_builder import LocalSectionName
from jiuwenswarm.agents.harness.common.rails.response_prompt_rail import ResponsePromptRail
from jiuwenswarm.common.context_keys import (
    JIUWENSWARM_CHANNEL_CONTEXT_KEY,
    JIUWENSWARM_SKIP_A2UI_CONTEXT_KEY,
)
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.chat_params import CHAT_PARAMS_RUN_KEY, ChatParamsSnapshot, encode_chat_params
from jiuwenswarm.server.runtime.a2ui.config import A2UIConfig
from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module


class _FakePromptBuilder:
    def __init__(self) -> None:
        self.language = "en"
        self.sections = {}

    def add_section(self, section) -> None:
        self.sections[section.name] = section

    def remove_section(self, name: str) -> None:
        self.sections.pop(name, None)

    def has_section(self, name: str) -> bool:
        return name in self.sections


def _build_inputs(monkeypatch, request: AgentRequest) -> dict:
    monkeypatch.setattr(
        interface_module,
        "get_config",
        lambda: {"preferred_language": "zh"},
    )
    monkeypatch.setattr(
        interface_module,
        "get_memory_mode",
        lambda _config: "disabled",
    )
    inputs, _, _ = interface_module.JiuWenSwarm().build_inputs(request)
    return inputs


@pytest.mark.parametrize(
    "mode",
    ["agent", "code.normal", "code.plan", "code.team"],
)
def test_request_channel_survives_sdk_normalization_for_every_mode(
    monkeypatch,
    mode,
):
    """Channel propagation is an invocation invariant, not a mode concern."""
    inputs = _build_inputs(
        monkeypatch,
        AgentRequest(
            request_id=f"req-{mode}",
            channel_id="web",
            session_id="opaque-session-id",
            params={"query": "generate an A2UI form", "mode": mode},
        ),
    )

    normalized = DeepAgent._normalize_inputs(None, inputs)

    assert normalized.run_context is not None
    assert (
        normalized.run_context.extra[JIUWENSWARM_CHANNEL_CONTEXT_KEY]
        == "web"
    )


@pytest.mark.asyncio
async def test_code_single_agent_injects_a2ui_after_sdk_normalization(monkeypatch):
    """Exercise the complete request-builder to model-call Rail boundary."""
    inputs = _build_inputs(
        monkeypatch,
        AgentRequest(
            request_id="req-code-a2ui",
            channel_id="web",
            session_id="opaque-session-id",
            params={
                "query": "generate an A2UI form",
                "mode": "code.normal",
            },
        ),
    )
    normalized = DeepAgent._normalize_inputs(None, inputs)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=True),
    )
    rail = ResponsePromptRail()
    rail.system_prompt_builder = _FakePromptBuilder()

    await rail.before_model_call(
        SimpleNamespace(
            inputs=ModelCallInputs(),
            extra={"run_context": normalized.run_context},
        )
    )

    assert LocalSectionName.A2UI in rail.system_prompt_builder.sections


def test_request_context_preserves_existing_run_metadata(monkeypatch):
    """JiuwenSwarm metadata must merge without mutating caller-owned data."""
    original_run = {
        "kind": "heartbeat",
        "context": {
            "session_id": "heartbeat-session",
            "extra": {"existing": "kept", "__jiuwenswarm_chat_send_source__": "permission_interrupt"},
        },
    }
    inputs = _build_inputs(
        monkeypatch,
        AgentRequest(
            request_id="req-heartbeat",
            channel_id="web",
            session_id="opaque-session-id",
            params={
                "query": "heartbeat query",
                "mode": "code.normal",
                "run": original_run,
            },
            metadata={"skip_a2ui": True},
        ),
    )

    run = inputs["run"]
    assert run["kind"] == "heartbeat"
    assert run["context"]["session_id"] == "heartbeat-session"
    assert run["context"]["extra"] == {
        "existing": "kept",
        "skills": [],
        JIUWENSWARM_CHANNEL_CONTEXT_KEY: "web",
        JIUWENSWARM_SKIP_A2UI_CONTEXT_KEY: True,
        CHAT_PARAMS_RUN_KEY: {},
    }
    assert original_run["context"]["extra"] == {
        "existing": "kept",
        "__jiuwenswarm_chat_send_source__": "permission_interrupt",
    }


def test_cron_context_keeps_channel_and_cron_payload(monkeypatch):
    """Cron conversion and request channel propagation must compose."""
    cron = {"job_id": "job-1"}
    inputs = _build_inputs(
        monkeypatch,
        AgentRequest(
            request_id="req-cron",
            channel_id="feishu",
            session_id="opaque-session-id",
            params={
                "query": "scheduled query",
                "mode": "code.normal",
                "cron": cron,
            },
        ),
    )

    assert inputs["run"]["kind"] == "cron"
    assert inputs["run"]["context"]["extra"] == {
        "cron": cron,
        "skills": [],
        JIUWENSWARM_CHANNEL_CONTEXT_KEY: "feishu",
        CHAT_PARAMS_RUN_KEY: {},
    }


@pytest.mark.parametrize("trusted_params", [None, {"example.report": {"max_items": 3}}])
def test_chat_params_replace_untrusted_run_extra_without_mutating_caller(monkeypatch, trusted_params):
    original_run = {
        "context": {"extra": {CHAT_PARAMS_RUN_KEY: {"stale": {"value": "untrusted"}}}},
    }
    request = AgentRequest(
        request_id="params-reused-run", channel_id="web", session_id="session-a",
        params={"query": "report", "mode": "code.normal", "run": original_run},
    )
    if trusted_params is not None:
        request.trusted_chat_params = ChatParamsSnapshot(
            request.request_id, request.session_id, request.channel_id, encode_chat_params(trusted_params),
        )
    inputs = _build_inputs(monkeypatch, request)
    normalized = DeepAgent._normalize_inputs(None, inputs)
    expected = trusted_params or {}
    assert inputs["run"]["context"]["extra"][CHAT_PARAMS_RUN_KEY] == expected
    assert normalized.run_context.extra[CHAT_PARAMS_RUN_KEY] == expected
    assert original_run == {
        "context": {"extra": {CHAT_PARAMS_RUN_KEY: {"stale": {"value": "untrusted"}}}},
    }


def test_missing_request_channel_remains_fail_closed(monkeypatch):
    """A session id must not silently turn missing request context into Web."""
    inputs = _build_inputs(
        monkeypatch,
        AgentRequest(
            request_id="req-missing-channel",
            channel_id="",
            session_id="sess_looks_like_web",
            params={"query": "generate an A2UI form", "mode": "code.normal"},
        ),
    )

    assert (
        inputs["run"]["context"]["extra"][JIUWENSWARM_CHANNEL_CONTEXT_KEY]
        == ""
    )

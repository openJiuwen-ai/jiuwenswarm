# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

from types import SimpleNamespace

import pytest
from openjiuwen.core.single_agent.rail.base import (
    InvokeInputs,
    ModelCallInputs,
    RunContext,
)
from openjiuwen.harness.prompts.prompt_attachment_manager import PromptAttachmentManager

from jiuwenswarm.common.context_keys import (
    JIUWENSWARM_CHANNEL_CONTEXT_KEY,
    JIUWENSWARM_SKIP_A2UI_CONTEXT_KEY,
)
from jiuwenswarm.agents.harness.common.prompt.prompt_builder import LocalSectionName
from jiuwenswarm.agents.harness.common.rails.browser_task_prompt_rail import BrowserTaskPromptRail
from jiuwenswarm.agents.harness.common.rails.response_prompt_rail import ResponsePromptRail
from jiuwenswarm.server.runtime.a2ui.config import A2UIConfig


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


class _FakeSession:
    def __init__(self, session_id: str = "sess-a2ui") -> None:
        self._session_id = session_id

    def get_session_id(self) -> str:
        return self._session_id


def _attachment_agent(builder: _FakePromptBuilder):
    manager = PromptAttachmentManager()
    agent = SimpleNamespace(
        prompt_attachment_manager=manager,
        system_prompt_builder=builder,
    )
    return agent, manager


async def _render_session_attachments(manager: PromptAttachmentManager, session_id: str) -> str:
    return manager.render(await manager.collect_for_session(session_id))


@pytest.mark.asyncio
async def test_response_prompt_rail_does_not_inject_a2ui_for_non_web_channel(monkeypatch):
    """Non-Web model calls should not receive A2UI prompt instructions."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=True),
    )
    rail = ResponsePromptRail()
    rail.system_prompt_builder = _FakePromptBuilder()

    await rail.before_model_call(SimpleNamespace(inputs={"channel": "feishu"}))

    assert {"message_sources_and_authority", "response_delivery"} <= rail.system_prompt_builder.sections.keys()
    assert LocalSectionName.A2UI not in rail.system_prompt_builder.sections


@pytest.mark.asyncio
async def test_response_prompt_rail_keeps_a2ui_for_web_channel(monkeypatch):
    """Web model calls should keep existing A2UI prompt behavior."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=True),
    )
    rail = ResponsePromptRail()
    rail.system_prompt_builder = _FakePromptBuilder()

    await rail.before_model_call(SimpleNamespace(inputs={"channel": "web"}))

    assert {"message_sources_and_authority", "response_delivery"} <= rail.system_prompt_builder.sections.keys()
    assert LocalSectionName.A2UI in rail.system_prompt_builder.sections
    content = rail.system_prompt_builder.sections[LocalSectionName.A2UI].content
    assert "browser_preflight_submit" not in content["en"]


@pytest.mark.asyncio
async def test_response_prompt_rail_scopes_browser_rules_to_browser_request(monkeypatch):
    """Browser A2UI flows remain available without polluting ordinary A2UI requests."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=True),
    )
    rail = ResponsePromptRail()
    builder = _FakePromptBuilder()
    agent, manager = _attachment_agent(builder)
    rail.init(agent)
    extra = {}
    session = _FakeSession("sess_browser")

    await rail.before_invoke(
        SimpleNamespace(
            inputs=InvokeInputs(
                query="帮我搜索 Gmail 并起草需要回复的邮件",
                conversation_id="sess_browser",
                run_context=RunContext(
                    extra={JIUWENSWARM_CHANNEL_CONTEXT_KEY: "web"}
                ),
            ),
            extra=extra,
        )
    )
    await rail.before_model_call(
        SimpleNamespace(inputs=SimpleNamespace(), extra=extra, agent=agent, session=session)
    )

    content = builder.sections[LocalSectionName.A2UI].content
    assert "browser_preflight_submit" not in content["en"]
    rendered = await _render_session_attachments(manager, "sess_browser")
    assert "browser_preflight_submit" in rendered
    assert "gmail_email_select" in rendered
    assert "social_post_confirm" in rendered


@pytest.mark.asyncio
async def test_response_prompt_rail_keeps_museum_card_prompt_generic(monkeypatch):
    """The reported museum-card request must not receive browser workflow rules."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=True),
    )
    rail = ResponsePromptRail()
    rail.system_prompt_builder = _FakePromptBuilder()
    extra = {}

    await rail.before_invoke(
        SimpleNamespace(
            inputs=InvokeInputs(
                query="生成一个带有故宫图片的介绍故宫的A2UI卡片",
                conversation_id="sess_museum",
                run_context=RunContext(
                    extra={JIUWENSWARM_CHANNEL_CONTEXT_KEY: "web"}
                ),
            ),
            extra=extra,
        )
    )
    await rail.before_model_call(SimpleNamespace(inputs=SimpleNamespace(), extra=extra))

    content = rail.system_prompt_builder.sections[LocalSectionName.A2UI].content
    assert "browser_preflight_submit" not in content["cn"]
    assert "gmail_email_select" not in content["cn"]


@pytest.mark.asyncio
async def test_response_prompt_rail_logs_switch_and_injection_decision(
    monkeypatch,
):
    """Logs must expose the effective switch and injection state."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=False),
    )
    rail = ResponsePromptRail()
    rail.system_prompt_builder = _FakePromptBuilder()
    log_calls = []
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.response_prompt_rail.logger.info",
        lambda message, *args: log_calls.append((message, args)),
    )

    await rail.before_model_call(
        SimpleNamespace(
            inputs={
                "channel": "web",
                "request_id": "req-a2ui-log",
                "conversation_id": "sess-a2ui-log",
            }
        )
    )

    assert len(log_calls) == 1
    _, args = log_calls[0]
    assert args[:6] == (
        "req-a2ui-log",
        "sess-a2ui-log",
        "web",
        False,
        False,
        False,
    )


@pytest.mark.asyncio
async def test_response_prompt_rail_removes_a2ui_when_request_skips_it(monkeypatch):
    """Repair fallback retries need a request-scoped way to remove A2UI instructions."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=True),
    )
    rail = ResponsePromptRail()
    builder = _FakePromptBuilder()
    agent, manager = _attachment_agent(builder)
    rail.init(agent)
    session = _FakeSession("sess_skip")

    await rail.before_model_call(
        SimpleNamespace(inputs={"channel": "web"}, extra={}, agent=agent, session=session)
    )
    assert LocalSectionName.A2UI in builder.sections
    original_content = builder.sections[LocalSectionName.A2UI].content

    await rail.before_model_call(
        SimpleNamespace(
            inputs={"channel": "web", "skip_a2ui": True},
            extra={},
            agent=agent,
            session=session,
        )
    )

    assert {"message_sources_and_authority", "response_delivery"} <= builder.sections.keys()
    assert LocalSectionName.A2UI in builder.sections
    assert builder.sections[LocalSectionName.A2UI].content == original_content
    rendered = await _render_session_attachments(manager, "sess_skip")
    assert "A2UI output is disabled for this request" in rendered


@pytest.mark.asyncio
async def test_response_prompt_rail_keeps_web_channel_from_invoke_context(monkeypatch):
    """Model-call inputs drop channel, so Web channel must survive via invoke context."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=True),
    )
    rail = ResponsePromptRail()
    rail.system_prompt_builder = _FakePromptBuilder()
    extra = {}

    await rail.before_invoke(
        SimpleNamespace(
            inputs=InvokeInputs(
                query="generate an A2UI form",
                conversation_id="opaque-session-id",
                run_context=RunContext(
                    extra={JIUWENSWARM_CHANNEL_CONTEXT_KEY: "web"}
                ),
            ),
            extra=extra,
        )
    )
    await rail.before_model_call(SimpleNamespace(inputs=SimpleNamespace(), extra=extra))

    assert LocalSectionName.A2UI in rail.system_prompt_builder.sections


@pytest.mark.asyncio
async def test_response_prompt_rail_does_not_infer_web_from_session_prefix(
    monkeypatch,
):
    """Session naming must not substitute for explicit request context."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=True),
    )
    rail = ResponsePromptRail()
    rail.system_prompt_builder = _FakePromptBuilder()

    await rail.before_model_call(
        SimpleNamespace(
            inputs=InvokeInputs(
                query="generate an A2UI form",
                conversation_id="sess_123",
            )
        )
    )

    assert {"message_sources_and_authority", "response_delivery"} <= rail.system_prompt_builder.sections.keys()
    assert LocalSectionName.A2UI not in rail.system_prompt_builder.sections


@pytest.mark.asyncio
async def test_response_prompt_rail_reads_channel_after_sdk_normalization(monkeypatch):
    """ReAct model calls retain channel in RunContext after loose fields are dropped."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=True),
    )
    rail = ResponsePromptRail()
    rail.system_prompt_builder = _FakePromptBuilder()
    callback_extra = {
        "run_context": RunContext(
            extra={JIUWENSWARM_CHANNEL_CONTEXT_KEY: "web"}
        )
    }

    await rail.before_model_call(
        SimpleNamespace(inputs=ModelCallInputs(), extra=callback_extra)
    )

    assert LocalSectionName.A2UI in rail.system_prompt_builder.sections


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("runtime_channel", "request_channel", "should_inject"),
    [
        ("web", "feishu", False),
        ("feishu", "web", True),
    ],
)
async def test_request_channel_overrides_reused_rail_channel(
    monkeypatch,
    runtime_channel,
    request_channel,
    should_inject,
):
    """Request metadata must win over mutable state left on a reused Rail."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=True),
    )
    rail = ResponsePromptRail()
    rail.set_channel(runtime_channel)
    rail.system_prompt_builder = _FakePromptBuilder()

    await rail.before_model_call(
        SimpleNamespace(
            inputs=ModelCallInputs(),
            extra={
                "run_context": RunContext(
                    extra={JIUWENSWARM_CHANNEL_CONTEXT_KEY: request_channel}
                )
            },
        )
    )

    sections = rail.system_prompt_builder.sections
    assert (LocalSectionName.A2UI in sections) is should_inject


@pytest.mark.asyncio
async def test_response_prompt_rail_uses_runtime_channel_for_model_call_inputs(monkeypatch):
    """Real ReAct model-call inputs need the adapter-synced runtime channel."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=True),
    )
    rail = ResponsePromptRail()
    rail.system_prompt_builder = _FakePromptBuilder()
    rail.set_channel("web")

    await rail.before_model_call(SimpleNamespace(inputs=ModelCallInputs()))

    assert {"message_sources_and_authority", "response_delivery"} <= rail.system_prompt_builder.sections.keys()
    assert LocalSectionName.A2UI in rail.system_prompt_builder.sections


@pytest.mark.asyncio
async def test_response_prompt_rail_keeps_tui_runtime_channel_disabled(monkeypatch):
    """Runtime channel sync must not make non-Web ReAct model calls A2UI-aware."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=True),
    )
    rail = ResponsePromptRail()
    rail.system_prompt_builder = _FakePromptBuilder()
    rail.set_channel("tui")

    await rail.before_model_call(SimpleNamespace(inputs=ModelCallInputs()))

    assert {"message_sources_and_authority", "response_delivery"} <= rail.system_prompt_builder.sections.keys()
    assert LocalSectionName.A2UI not in rail.system_prompt_builder.sections


@pytest.mark.parametrize("enable_subagent_runtime", [False, True])
def test_browser_task_prompt_rail_accepts_runtime_channel_updates(enable_subagent_runtime):
    """The browser task rail must accept the same runtime channel sync used by other prompt rails."""
    rail = BrowserTaskPromptRail(
        enable_subagent_runtime=enable_subagent_runtime,
        cua_agent_enabled=True,
    )
    assert rail._channel is None
    assert rail._deep_agent is None
    assert rail._cua_agent_enabled is True
    assert {"browser_agent", "cua_agent"} <= rail.synchronous_subagent_types

    rail.set_channel("web")
    assert rail._channel == "web"

    rail.set_channel(None)
    assert rail._channel is None


@pytest.mark.asyncio
async def test_response_prompt_rail_keeps_non_web_bypass_from_invoke_context(monkeypatch):
    """An explicit non-Web channel should bypass A2UI regardless of session name."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=True),
    )
    rail = ResponsePromptRail()
    rail.system_prompt_builder = _FakePromptBuilder()
    extra = {}

    await rail.before_invoke(
        SimpleNamespace(
            inputs=InvokeInputs(
                query="generate an A2UI form",
                conversation_id="sess_looks_like_web",
                run_context=RunContext(
                    extra={JIUWENSWARM_CHANNEL_CONTEXT_KEY: "feishu"}
                ),
            ),
            extra=extra,
        )
    )
    await rail.before_model_call(SimpleNamespace(inputs=SimpleNamespace(), extra=extra))

    assert LocalSectionName.A2UI not in rail.system_prompt_builder.sections


@pytest.mark.asyncio
async def test_response_prompt_rail_does_not_default_missing_channel_to_web(monkeypatch):
    """Missing channel context should not silently enable Web-only A2UI."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=True),
    )
    rail = ResponsePromptRail()
    rail.system_prompt_builder = _FakePromptBuilder()

    await rail.before_model_call(
        SimpleNamespace(inputs=InvokeInputs(query="generate a report", conversation_id="session1"))
    )

    assert {"message_sources_and_authority", "response_delivery"} <= rail.system_prompt_builder.sections.keys()
    assert LocalSectionName.A2UI not in rail.system_prompt_builder.sections


@pytest.mark.asyncio
async def test_response_prompt_rail_does_not_infer_channel_from_tui_session_prefix(
    monkeypatch,
):
    """A non-Web-looking session id is not a request channel authority."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=True),
    )
    rail = ResponsePromptRail()
    rail.system_prompt_builder = _FakePromptBuilder()

    await rail.before_model_call(
        SimpleNamespace(
            inputs=InvokeInputs(
                query="generate a report",
                conversation_id="tui_session_1",
            )
        )
    )

    assert {"message_sources_and_authority", "response_delivery"} <= rail.system_prompt_builder.sections.keys()
    assert LocalSectionName.A2UI not in rail.system_prompt_builder.sections


@pytest.mark.asyncio
async def test_response_prompt_rail_reads_skip_flag_from_run_context(monkeypatch):
    """A repair retry keeps its request-scoped A2UI opt-out after normalization."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=True),
    )
    rail = ResponsePromptRail()
    builder = _FakePromptBuilder()
    agent, manager = _attachment_agent(builder)
    rail.init(agent)
    session = _FakeSession("sess_retry")
    callback_extra = {
        "run_context": RunContext(
            extra={
                JIUWENSWARM_CHANNEL_CONTEXT_KEY: "web",
                JIUWENSWARM_SKIP_A2UI_CONTEXT_KEY: True,
            }
        )
    }

    await rail.before_model_call(
        SimpleNamespace(inputs=ModelCallInputs(), extra=callback_extra, agent=agent, session=session)
    )

    assert LocalSectionName.A2UI in builder.sections
    rendered = await _render_session_attachments(manager, "sess_retry")
    assert "A2UI output is disabled for this request" in rendered


@pytest.mark.asyncio
async def test_a2ui_system_prompt_stays_stable_across_request_scoped_rules(monkeypatch):
    """Browser rules and skip notices belong to attachments, not the system prefix."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=True),
    )
    rail = ResponsePromptRail()
    builder = _FakePromptBuilder()
    agent, manager = _attachment_agent(builder)
    rail.init(agent)
    session = _FakeSession("sess_stable")

    browser_extra = {}
    await rail.before_invoke(
        SimpleNamespace(
            inputs=InvokeInputs(
                query="帮我预订北京的酒店",
                conversation_id="sess_stable",
                run_context=RunContext(
                    extra={JIUWENSWARM_CHANNEL_CONTEXT_KEY: "web"}
                ),
            ),
            extra=browser_extra,
        )
    )
    await rail.before_model_call(
        SimpleNamespace(
            inputs=ModelCallInputs(),
            extra=browser_extra,
            agent=agent,
            session=session,
        )
    )
    system_content = builder.sections[LocalSectionName.A2UI].content
    rendered = await _render_session_attachments(manager, "sess_stable")
    assert "browser_preflight_submit" in rendered
    assert "browser_preflight_submit" not in system_content["en"]

    card_extra = {}
    await rail.before_invoke(
        SimpleNamespace(
            inputs=InvokeInputs(
                query="生成一个酒店介绍 A2UI 卡片",
                conversation_id="sess_stable",
                run_context=RunContext(
                    extra={JIUWENSWARM_CHANNEL_CONTEXT_KEY: "web"}
                ),
            ),
            extra=card_extra,
        )
    )
    await rail.before_model_call(
        SimpleNamespace(
            inputs=ModelCallInputs(),
            extra=card_extra,
            agent=agent,
            session=session,
        )
    )
    assert builder.sections[LocalSectionName.A2UI].content == system_content
    rendered = await _render_session_attachments(manager, "sess_stable")
    assert "browser_preflight_submit" not in rendered

    await rail.before_model_call(
        SimpleNamespace(
            inputs={"channel": "web", "skip_a2ui": True},
            extra={},
            agent=agent,
            session=session,
        )
    )
    assert builder.sections[LocalSectionName.A2UI].content == system_content
    rendered = await _render_session_attachments(manager, "sess_stable")
    assert "A2UI output is disabled for this request" in rendered
    assert "browser_preflight_submit" not in rendered


@pytest.mark.asyncio
async def test_a2ui_attachments_are_cleared_when_a2ui_no_longer_applies(monkeypatch):
    """Disabling A2UI or switching off Web clears request-scoped A2UI attachments."""
    enabled = {"value": True}
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.a2ui.config.get_current_a2ui_config",
        lambda: A2UIConfig(enabled=enabled["value"]),
    )
    rail = ResponsePromptRail()
    builder = _FakePromptBuilder()
    agent, manager = _attachment_agent(builder)
    rail.init(agent)
    session = _FakeSession("sess_cleanup")

    await rail.before_model_call(
        SimpleNamespace(
            inputs={"channel": "web", "query": "帮我预订北京的酒店"},
            extra={},
            agent=agent,
            session=session,
        )
    )
    assert {
        item.section for item in await manager.collect_for_session("sess_cleanup")
    } == {"a2ui.browser_workflow"}

    await rail.before_model_call(
        SimpleNamespace(
            inputs={"channel": "web", "skip_a2ui": True},
            extra={},
            agent=agent,
            session=session,
        )
    )
    assert {
        item.section for item in await manager.collect_for_session("sess_cleanup")
    } == {"a2ui.disabled"}

    await rail.before_model_call(
        SimpleNamespace(
            inputs={"channel": "web", "query": "生成一个酒店介绍 A2UI 卡片"},
            extra={},
            agent=agent,
            session=session,
        )
    )
    assert await manager.collect_for_session("sess_cleanup") == []

    await rail.before_model_call(
        SimpleNamespace(
            inputs={"channel": "web", "query": "帮我预订北京的酒店"},
            extra={},
            agent=agent,
            session=session,
        )
    )
    enabled["value"] = False
    await rail.before_model_call(
        SimpleNamespace(
            inputs={"channel": "web", "query": "帮我预订北京的酒店"},
            extra={},
            agent=agent,
            session=session,
        )
    )
    assert LocalSectionName.A2UI not in builder.sections
    assert await manager.collect_for_session("sess_cleanup") == []

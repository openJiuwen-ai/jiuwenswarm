# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for switching the model of a live team when a request selects another one."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.agent_teams.schema.blueprint import TeamAgentSpec
from openjiuwen.harness.schema.deep_agent_spec import TeamModelConfig

from jiuwenswarm.server.runtime.agent_adapter import team_helpers

pytestmark = pytest.mark.unit


def _model(name: str) -> TeamModelConfig:
    return TeamModelConfig.model_validate(
        {
            "model_client_config": {
                "client_provider": "OpenAI",
                "api_key": "test-key",
                "api_base": "http://models.invalid/v1",
                "model_name": name,
            },
            "model_request_config": {"model": name},
        }
    )


def _request(model: TeamModelConfig | None) -> TeamAgentSpec:
    agents = {} if model is None else {"leader": {"model": model.model_dump(mode="json")}}
    return TeamAgentSpec.model_validate({"team_name": "switch-team", "agents": agents})


def _team_manager(live_model: TeamModelConfig | None, *, running: bool = True):
    """A team manager whose runtime is running unless ``running`` is false."""
    leader = SimpleNamespace(runtime_context=SimpleNamespace(member_model=live_model))
    return (
        SimpleNamespace(
            is_runtime_active=lambda session_id: running,
            is_runtime_pending=lambda session_id: False,
            has_stream_task=lambda session_id: None,
            get_team_agent=lambda session_id: leader,
            get_workflow_handler=lambda session_id: None,
            _stop_runner_team_runtime=AsyncMock(return_value=True),
        ),
        leader,
    )


@pytest.fixture
def switch_model(monkeypatch):
    """Replace the runtime call and report what the application asked for."""
    stub = AsyncMock(return_value=SimpleNamespace(kind="switched", detail=""))
    monkeypatch.setattr("openjiuwen.core.runner.Runner.switch_agent_team_model", stub)
    return stub


async def test_no_live_team_leaves_the_message_alone(switch_model):
    team_manager, _ = _team_manager(_model("model-a"))
    team_manager.get_team_agent = lambda session_id: None

    assert await team_helpers._switch_live_team_model(team_manager, "sess-1", _request(_model("model-b"))) is None
    switch_model.assert_not_awaited()


async def test_team_without_a_running_runtime_is_left_to_the_request(switch_model):
    """A paused or stopped team is rebuilt on the requested model by the request itself."""
    team_manager, leader = _team_manager(_model("model-a"), running=False)

    assert await team_helpers._switch_live_team_model(team_manager, "sess-1", _request(_model("model-b"))) is None
    switch_model.assert_not_awaited()
    team_manager._stop_runner_team_runtime.assert_not_awaited()


async def test_same_model_switches_nothing(switch_model):
    team_manager, _ = _team_manager(_model("model-a"))

    assert await team_helpers._switch_live_team_model(team_manager, "sess-1", _request(_model("model-a"))) is None
    switch_model.assert_not_awaited()


@pytest.mark.parametrize(
    ("live", "requested"),
    [
        (None, _model("model-b")),
        (_model("model-a"), None),
    ],
    ids=["team-without-single-model", "request-without-single-model"],
)
async def test_no_single_model_on_either_side_switches_nothing(switch_model, live, requested):
    team_manager, _ = _team_manager(live)

    assert await team_helpers._switch_live_team_model(team_manager, "sess-1", _request(requested)) is None
    switch_model.assert_not_awaited()


async def test_another_model_switches_the_live_team(switch_model):
    team_manager, _ = _team_manager(_model("model-a"))
    request = _request(_model("model-b"))

    assert await team_helpers._switch_live_team_model(team_manager, "sess-1", request) is None
    switch_model.assert_awaited_once()
    assert switch_model.await_args.kwargs["team_name"] == "switch-team"
    assert switch_model.await_args.kwargs["session_id"] == "sess-1"
    assert switch_model.await_args.kwargs["agent_team"] is request
    team_manager._stop_runner_team_runtime.assert_not_awaited()


async def test_leader_without_an_allocated_model_is_switched_by_its_role_model(switch_model):
    """A leader can run on its role's model instead of an allocated one."""
    team_manager, leader = _team_manager(None)
    leader.harness = SimpleNamespace(agent_spec=SimpleNamespace(model=_model("model-a")))

    assert await team_helpers._switch_live_team_model(team_manager, "sess-1", _request(_model("model-b"))) is None
    switch_model.assert_awaited_once()
    team_manager._stop_runner_team_runtime.assert_not_awaited()


@pytest.mark.parametrize(
    "detail",
    [
        "agent 'cli-member' runs on a third-party runtime",
        "member 'remote' runs in another process",
    ],
    ids=["third-party-runtime", "member-in-another-process"],
)
async def test_team_that_cannot_be_switched_in_place_is_refused_and_left_alone(switch_model, detail):
    """Nothing is switched and nothing is stopped: the user pauses the team first."""
    team_manager, leader = _team_manager(_model("model-a"))
    switch_model.return_value = SimpleNamespace(kind="failed", detail=detail)

    assert await team_helpers._switch_live_team_model(team_manager, "sess-1", _request(_model("model-b"))) == "model_switch_failed"
    assert leader.runtime_context.member_model.model_client_config.model_name == "model-a"
    team_manager._stop_runner_team_runtime.assert_not_awaited()


async def test_message_goes_on_when_the_team_stopped_while_the_switch_waited(switch_model):
    """The team's run can end while the switch waits for a round; the message then builds the team anew."""
    team_manager, _ = _team_manager(_model("model-a"))
    switch_model.return_value = SimpleNamespace(kind="failed", detail="the team is not running in this process")
    team_manager.is_runtime_active = lambda session_id: False

    assert await team_helpers._switch_live_team_model(team_manager, "sess-1", _request(_model("model-b"))) is None


async def test_switch_that_fails_is_reported_and_the_team_is_left_alone(switch_model):
    team_manager, leader = _team_manager(_model("model-a"))
    switch_model.side_effect = RuntimeError("client could not be built")

    assert await team_helpers._switch_live_team_model(team_manager, "sess-1", _request(_model("model-b"))) == "model_switch_failed"
    # The user is told about the error; the team is neither stopped nor restarted.
    assert leader.runtime_context.member_model.model_client_config.model_name == "model-a"
    team_manager._stop_runner_team_runtime.assert_not_awaited()


async def test_executing_team_refuses_the_switch_and_is_left_alone(switch_model):
    team_manager, leader = _team_manager(_model("model-a"))
    switch_model.return_value = SimpleNamespace(kind="busy", detail="")

    assert await team_helpers._switch_live_team_model(team_manager, "sess-1", _request(_model("model-b"))) == "model_switch_busy"
    # The leader still runs on its model and the team is not stopped.
    assert leader.runtime_context.member_model.model_client_config.model_name == "model-a"
    team_manager._stop_runner_team_runtime.assert_not_awaited()


async def test_running_workflow_refuses_the_switch_before_the_runtime_is_called(switch_model):
    team_manager, _ = _team_manager(_model("model-a"))
    running = SimpleNamespace(status="running", active_targets=["a"], paused_targets=[])
    team_manager.get_workflow_handler = lambda session_id: SimpleNamespace(get_run_states=lambda: {"run-1": running})
    monkey = pytest.MonkeyPatch()
    monkey.setattr(team_helpers, "_run_lamp_active", lambda run: True)
    try:
        assert await team_helpers._switch_live_team_model(team_manager, "sess-1", _request(_model("model-b"))) == "model_switch_busy"
    finally:
        monkey.undo()
    switch_model.assert_not_awaited()


@pytest.mark.parametrize(
    ("reason", "text_key"),
    [
        ("model_switch_busy", "modelSwitchBusy"),
        ("model_switch_failed", "modelSwitchFailed"),
    ],
)
def test_refused_switch_is_reported_with_a_text_key_in_both_languages(reason, text_key):
    from pathlib import Path

    import json

    fields = team_helpers._interact_chat_error_fields(reason)
    assert fields["detail_key"] == f"teams.errors.interact.{text_key}"
    assert fields["reason"] == reason
    frontend = Path(__file__).resolve().parents[3] / "jiuwenswarm" / "channels" / "web" / "frontend" / "src" / "i18n" / "locales"
    for language in ("zh", "en"):
        catalog = json.loads((frontend / f"{language}.json").read_text(encoding="utf-8"))
        text = catalog["teams"]["errors"]["interact"][text_key]
        assert text.strip(), language

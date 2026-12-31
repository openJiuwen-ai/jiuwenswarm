# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for process-level trajectory runtime wiring.

Provider demand coordination itself lives in the SDK
(``openjiuwen.extensions.observability.demand``) and is covered there. What is
tested here is this platform's half: the config gate that decides when each
runtime asks for the provider, and that the shared trajectory processor still
reaches the exporter pipeline through that path.
"""

import pytest
from openjiuwen.agent_teams.observability import setup as team_observability_setup
from openjiuwen.extensions.observability import demand as observability_demand
from openjiuwen.extensions.observability import setup as shared_observability_setup
from openjiuwen.harness.observability import setup as agent_observability_setup
from openjiuwen.harness.observability import span_context as agent_span_context

from jiuwenswarm.agents.harness import agent_observability, observability_runtime
from jiuwenswarm.agents.harness.team import team_manager
from jiuwenswarm.observability import runtime as trajectory_runtime


@pytest.fixture(autouse=True)
def reset_observability_demands():
    """Isolate the process-wide observability state around each test."""
    def _reset():
        trajectory_runtime.shutdown_trajectory_runtime()
        observability_demand.reset_observability_demands()
        agent_span_context.reset_run_root_spans()
        agent_observability._agent_observability_active = False
        agent_observability._force_ever_enabled = False
        team_manager._observability_active = False
        # The provider-exporter tracker is process-wide state: without this
        # reset a file test that ran earlier would leave the soft-disable
        # stuck to a provider this suite's tests never built.
        observability_runtime._provider_exporter = None
        observability_runtime._file_soft_disable_warned = False
        with observability_runtime.observability_state_lock:
            observability_runtime.forget_observability_demand("agent")
            observability_runtime.forget_observability_demand("team")

    _reset()
    yield
    _reset()


def test_agent_evolution_enables_observability_without_manual_switch(monkeypatch):
    acquired = []
    monkeypatch.setattr(
        agent_observability,
        "get_config",
        lambda: {
            "react": {"evolution": {"skill_evolution": True}},
            "observability": {"enabled": False},
        },
    )
    monkeypatch.setattr(
        agent_observability,
        "acquire_observability",
        lambda config, export=True: acquired.append((config, export)) or False,
    )

    agent_observability.sync_agent_observability()

    assert len(acquired) == 1
    # Evolution is capture-only: it reads TrajectorySpanProcessor, not the exporter.
    assert acquired[0][1] is False
    assert agent_observability._agent_observability_active is True


def test_agent_symphony_capture_enables_observability_without_manual_switch(
    monkeypatch,
):
    acquired = []
    monkeypatch.setattr(
        agent_observability,
        "get_config",
        lambda: {
            "react": {"evolution": {"skill_evolution": False}},
            "observability": {"enabled": False},
            "symphony": {"orchestration": {"enabled": True, "experience": {"enabled": True}}},
        },
    )
    monkeypatch.setattr(
        agent_observability,
        "acquire_observability",
        lambda config, export=True: acquired.append((config, export)) or False,
    )

    agent_observability.sync_agent_observability()

    assert len(acquired) == 1
    # Evolution is capture-only: it reads TrajectorySpanProcessor, not the exporter.
    assert acquired[0][1] is False
    assert agent_observability._agent_observability_active is True


def test_agent_ttse_enables_observability_without_manual_switch(monkeypatch):
    """TTSERail needs LLM/tool spans; react.ttse.enabled must pull OTel up."""
    acquired = []
    monkeypatch.setattr(
        agent_observability,
        "get_config",
        lambda: {
            "react": {
                "evolution": {"skill_evolution": False},
                "ttse": {"enabled": True},
            },
            "observability": {"enabled": False},
        },
    )
    monkeypatch.setattr(
        agent_observability,
        "acquire_observability",
        lambda config, export=True: acquired.append((config, export)) or False,
    )

    agent_observability.sync_agent_observability()

    assert len(acquired) == 1
    # Evolution is capture-only: it reads TrajectorySpanProcessor, not the exporter.
    assert acquired[0][1] is False
    assert agent_observability._agent_observability_active is True


def test_agent_provider_comes_up_capture_only_for_the_always_on_store(monkeypatch):
    """No export or evolution demand: the unconditional store still acquires.

    The trajectory data plane records every session, so the provider is up
    even with every explicit switch off — capture-only, export gate closed.
    """
    acquired = []
    runtime_settings = []
    monkeypatch.setattr(
        agent_observability,
        "get_config",
        lambda: {
            "react": {
                "evolution": {"skill_evolution": False},
                "ttse": {"enabled": False},
            },
            "observability": {"enabled": False},
        },
    )
    monkeypatch.setattr(
        agent_observability,
        "acquire_observability",
        lambda config, export=True: acquired.append((config, export)) or False,
    )
    monkeypatch.setattr(
        agent_observability,
        "sync_trajectory_runtime",
        lambda settings, **kwargs: runtime_settings.append((settings, kwargs)),
    )

    agent_observability.sync_agent_observability()

    assert len(acquired) == 1
    assert acquired[0][1] is False
    assert runtime_settings[0][0].enabled is True
    assert runtime_settings[0][1] == {"demand": "agent"}
    assert agent_observability._agent_observability_active is True


def test_team_symphony_capture_enables_observability_without_manual_switch(
    monkeypatch,
):
    acquired = []
    monkeypatch.setattr(
        team_manager,
        "get_config",
        lambda: {
            "react": {"evolution": {"skill_evolution": False}},
            "observability": {"enabled": False},
            "symphony": {"orchestration": {"enabled": True, "experience": {"enabled": True}}},
        },
    )
    monkeypatch.setattr(
        team_manager.team_observability,
        "acquire_observability",
        lambda config, export=True: acquired.append((config, export)) or False,
    )

    team_manager.sync_team_observability()

    assert len(acquired) == 1
    # Evolution is capture-only: it reads TrajectorySpanProcessor, not the exporter.
    assert acquired[0][1] is False
    assert team_manager._observability_active is True


def test_team_evolution_enables_observability_without_manual_switch(monkeypatch):
    acquired = []
    monkeypatch.setattr(
        team_manager,
        "get_config",
        lambda: {
            "react": {"evolution": {"skill_evolution": True}},
            "observability": {"enabled": False},
        },
    )
    monkeypatch.setattr(
        team_manager.team_observability,
        "acquire_observability",
        lambda config, export=True: acquired.append((config, export)) or False,
    )

    team_manager.sync_team_observability()

    assert len(acquired) == 1
    # Evolution is capture-only: it reads TrajectorySpanProcessor, not the exporter.
    assert acquired[0][1] is False
    assert team_manager._observability_active is True


def test_team_provider_comes_up_capture_only_for_the_always_on_store(monkeypatch):
    """Team acquires capture-only for the unconditional store, export gated."""
    acquired = []
    runtime_settings = []
    monkeypatch.setattr(
        team_manager,
        "get_config",
        lambda: {
            "react": {"evolution": {"skill_evolution": False}},
            "observability": {"enabled": False},
        },
    )
    monkeypatch.setattr(
        team_manager.team_observability,
        "acquire_observability",
        lambda config, export=True: acquired.append((config, export)) or False,
    )
    monkeypatch.setattr(
        team_manager,
        "sync_trajectory_runtime",
        lambda settings, **kwargs: runtime_settings.append((settings, kwargs)),
    )

    team_manager.sync_team_observability()

    assert len(acquired) == 1
    assert acquired[0][1] is False
    assert runtime_settings[0][0].enabled is True
    assert runtime_settings[0][1] == {"demand": "team"}
    assert team_manager._observability_active is True


def test_agent_explicit_switch_still_exports_alongside_evolution(monkeypatch):
    acquired = []
    monkeypatch.setattr(
        agent_observability,
        "get_config",
        lambda: {
            "react": {"evolution": {"skill_evolution": True}},
            "observability": {"enabled": True},
        },
    )
    monkeypatch.setattr(
        agent_observability,
        "acquire_observability",
        lambda config, export=True: acquired.append((config, export)) or False,
    )

    agent_observability.sync_agent_observability()

    # Evolution does not close the gate an explicit switch opened.
    assert [export for _config, export in acquired] == [True]


def test_team_explicit_switch_still_exports_alongside_evolution(monkeypatch):
    acquired = []
    monkeypatch.setattr(
        team_manager,
        "get_config",
        lambda: {
            "react": {"evolution": {"skill_evolution": True}},
            "observability": {"enabled": True},
        },
    )
    monkeypatch.setattr(
        team_manager.team_observability,
        "acquire_observability",
        lambda config, export=True: acquired.append((config, export)) or False,
    )

    team_manager.sync_team_observability()

    assert [export for _config, export in acquired] == [True]


def test_trajectory_ui_is_an_additive_agent_provider_demand(monkeypatch, tmp_path):
    acquired = []
    runtime_settings = []
    monkeypatch.setattr(
        agent_observability,
        "get_config",
        lambda: {
            "observability": {"enabled": False, "exporter": "file"},
            "trajectory_ui": {
                "enabled": True,
                "db_path": str(tmp_path / "trajectory.sqlite3"),
            },
        },
    )
    monkeypatch.setattr(
        agent_observability,
        "acquire_observability",
        lambda config, export=True: acquired.append((config, export)) or False,
    )
    monkeypatch.setattr(
        agent_observability,
        "sync_trajectory_runtime",
        lambda settings, **kwargs: runtime_settings.append((settings, kwargs)),
    )

    agent_observability.sync_agent_observability()

    assert len(acquired) == 1
    # The trajectory store requests capture only: the provider must come up
    # for the SQLite sink, but the export gate must stay closed.
    assert acquired[0][1] is False
    assert len(runtime_settings) == 1
    assert runtime_settings[0][0].enabled is True
    assert runtime_settings[0][0].database_path == tmp_path / "trajectory.sqlite3"
    assert runtime_settings[0][1] == {"demand": "agent"}
    assert agent_observability._agent_observability_active is True


def test_legacy_trajectory_switch_no_longer_stops_the_sink(monkeypatch):
    """A disabled trajectory_ui switch keeps the sink on; export still follows
    the explicit observability switch."""
    runtime_settings = []
    monkeypatch.setattr(
        agent_observability,
        "get_config",
        lambda: {
            "observability": {"enabled": True},
            "trajectory_ui": {"enabled": False},
        },
    )
    acquired_export = []
    monkeypatch.setattr(
        agent_observability,
        "acquire_observability",
        lambda _config, export=True: acquired_export.append(export) or False,
    )
    monkeypatch.setattr(
        agent_observability,
        "sync_trajectory_runtime",
        lambda settings, **kwargs: runtime_settings.append((settings, kwargs)),
    )

    agent_observability.sync_agent_observability()

    assert acquired_export == [True]  # the explicit switch still exports

    assert len(runtime_settings) == 1
    assert runtime_settings[0][0].enabled is True
    assert runtime_settings[0][1] == {"demand": "agent"}
    assert agent_observability._agent_observability_active is True


def test_agent_shutdown_unregisters_trajectory_before_releasing_provider(monkeypatch):
    events = []
    agent_observability._agent_observability_active = True
    monkeypatch.setattr(
        agent_observability,
        "shutdown_trajectory_runtime",
        lambda **kwargs: events.append("trajectory.shutdown") or True,
    )
    monkeypatch.setattr(
        agent_observability,
        "release_observability",
        lambda: events.append("provider.release"),
    )

    agent_observability.shutdown_agent_observability()

    assert events == ["trajectory.shutdown", "provider.release"]
    assert agent_observability._agent_observability_active is False


def test_agent_observability_init_receives_process_processor(monkeypatch, tmp_path):
    """Evolution captures trajectories off the spans this processor sees."""
    processor = object()
    span_record_processor = object()
    calls = []
    state = {"initialized": False}
    monkeypatch.setattr(
        observability_demand, "get_trajectory_span_processor", lambda: processor
    )
    monkeypatch.setattr(
        observability_demand,
        "get_span_record_processor",
        lambda: span_record_processor,
    )
    monkeypatch.setattr(
        shared_observability_setup, "is_initialized", lambda: state["initialized"]
    )
    monkeypatch.setattr(
        agent_observability_setup,
        "init_shared_observability",
        lambda config, additional_span_processors=(): (
            calls.append(additional_span_processors),
            state.__setitem__("initialized", True),
        ),
    )
    monkeypatch.setattr(agent_observability, "get_trace_dir", lambda: tmp_path / ".trace")
    monkeypatch.setattr(
        agent_observability,
        "get_config",
        lambda: {
            "react": {"evolution": {"skill_evolution": False}},
            "observability": {"enabled": True},
        },
    )

    agent_observability.sync_agent_observability()

    assert calls == [(processor, span_record_processor)]


def test_team_observability_init_receives_process_processor(monkeypatch, tmp_path):
    processor = object()
    span_record_processor = object()
    calls = []
    state = {"initialized": False}
    monkeypatch.setattr(
        observability_demand, "get_trajectory_span_processor", lambda: processor
    )
    monkeypatch.setattr(
        observability_demand,
        "get_span_record_processor",
        lambda: span_record_processor,
    )
    monkeypatch.setattr(
        shared_observability_setup, "is_initialized", lambda: state["initialized"]
    )
    monkeypatch.setattr(
        team_observability_setup,
        "init_observability",
        lambda config, additional_span_processors=(): (
            calls.append(additional_span_processors),
            state.__setitem__("initialized", True),
        ),
    )
    monkeypatch.setattr(team_manager, "get_trace_dir", lambda: tmp_path / ".trace")
    monkeypatch.setattr(
        team_manager,
        "get_config",
        lambda: {
            "react": {"evolution": {"skill_evolution": False}},
            "observability": {"enabled": True},
        },
    )

    team_manager.sync_team_observability()

    assert calls == [(processor, span_record_processor)]


def test_team_trajectory_ui_starts_sink_and_acquires_provider(monkeypatch, tmp_path):
    """trajectory_ui.enabled pulls the Team provider up and starts the sink."""
    acquired = []
    runtime_settings = []
    monkeypatch.setattr(
        team_manager,
        "get_config",
        lambda: {
            "observability": {"enabled": False, "exporter": "file"},
            "trajectory_ui": {
                "enabled": True,
                "db_path": str(tmp_path / "trajectory.sqlite3"),
            },
        },
    )
    monkeypatch.setattr(
        team_manager.team_observability,
        "acquire_observability",
        lambda config, export=True: acquired.append((config, export)) or False,
    )
    monkeypatch.setattr(
        team_manager,
        "sync_trajectory_runtime",
        lambda settings, **kwargs: runtime_settings.append((settings, kwargs)),
    )

    team_manager.sync_team_observability()

    assert len(acquired) == 1
    # The trajectory store requests capture only: the provider must come up
    # for the SQLite sink, but the export gate must stay closed.
    assert acquired[0][1] is False
    assert len(runtime_settings) == 1
    assert runtime_settings[0][0].enabled is True
    assert runtime_settings[0][0].database_path == tmp_path / "trajectory.sqlite3"
    assert runtime_settings[0][1] == {"demand": "team"}
    assert team_manager._observability_active is True


def test_team_legacy_trajectory_switch_no_longer_stops_the_sink(monkeypatch, tmp_path):
    """Team keeps the sink on with the legacy switch off, provider demand kept."""
    runtime_settings = []
    team_manager._observability_active = True
    monkeypatch.setattr(
        team_manager,
        "get_config",
        lambda: {
            "react": {"evolution": {"skill_evolution": False}},
            "observability": {"enabled": True, "exporter": "file"},
            "trajectory_ui": {"enabled": False},
        },
    )
    monkeypatch.setattr(
        team_manager,
        "sync_trajectory_runtime",
        lambda settings, **kwargs: runtime_settings.append((settings, kwargs)),
    )
    monkeypatch.setattr(
        team_manager.team_observability,
        "acquire_observability",
        lambda config, export=True: False,
    )

    team_manager.sync_team_observability()

    assert len(runtime_settings) == 1
    assert runtime_settings[0][0].enabled is True
    assert runtime_settings[0][1] == {"demand": "team"}
    assert team_manager._observability_active is True


def test_agent_sync_reads_legacy_section_when_config_not_migrated(monkeypatch):
    """A config the template migration skipped still drives the Agent switch."""
    acquired = []
    monkeypatch.setattr(
        agent_observability,
        "get_config",
        lambda: {"agent_observability": {"enabled": True, "exporter": "otlp_grpc"}},
    )
    monkeypatch.setattr(
        agent_observability,
        "acquire_observability",
        lambda config, export=True: acquired.append((config, export)) or False,
    )

    agent_observability.sync_agent_observability()

    assert len(acquired) == 1
    assert acquired[0][0].exporter == "otlp_grpc"
    assert acquired[0][1] is True  # the legacy switch enables export


def test_team_and_agent_share_one_exporter_block(monkeypatch, tmp_path):
    """Both runtimes build the same exporter config from ``observability``."""
    config = {
        "observability": {
            "enabled": True,
            "exporter": "otlp_grpc",
            "endpoint": "http://jaeger:4317",
        },
    }
    team_acquired = []
    agent_acquired = []
    monkeypatch.setattr(team_manager, "get_config", lambda: config)
    monkeypatch.setattr(agent_observability, "get_config", lambda: config)
    monkeypatch.setattr(team_manager, "sync_trajectory_runtime", lambda settings, **kwargs: None)
    monkeypatch.setattr(
        team_manager.team_observability,
        "acquire_observability",
        lambda obs, export=True: team_acquired.append((obs, export)) or False,
    )
    monkeypatch.setattr(
        agent_observability,
        "acquire_observability",
        lambda obs, export=True: agent_acquired.append((obs, export)) or True,
    )

    team_manager.sync_team_observability()
    agent_observability.sync_agent_observability()

    assert len(team_acquired) == 1
    assert len(agent_acquired) == 1
    for acquired_item in (team_acquired[0], agent_acquired[0]):
        assert acquired_item[1] is True  # the explicit switch enables export
        obs = acquired_item[0]
        assert obs.exporter == "otlp_grpc"
        assert obs.endpoint == "http://jaeger:4317"
        assert obs.service_name == "jiuwenswarm"

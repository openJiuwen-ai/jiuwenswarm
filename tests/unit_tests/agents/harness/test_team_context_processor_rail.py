"""Tests for team-side ContextProcessorRail construction (auto_compression merge).

``team_runtime_inheritance._build_context_processor_rail`` must merge
``react.context_engine_config.auto_compression`` into all three passive
compressor configs, mirroring ``interface_deep._build_context_processor_rail``.

It must also pass ``history_flush=flush_history_writes_async``. Omitting it is a
silent assembly drift: ``ContextProcessorRail.init`` then never calls
``context_engine.set_history_flush``, both passive-compression durability hooks
no-op, and the compressed window survives only in memory until the round-end
commit — so a cancel / stream_error / restart makes rewind fall back to the
pre-compression baseline.
"""

from __future__ import annotations

import inspect
from typing import Any

import jiuwenswarm.agents.harness.team.team_runtime_inheritance as team_runtime_module
from jiuwenswarm.agents.harness.team.team_runtime_inheritance import (
    _build_context_processor_rail,
)
from jiuwenswarm.server.runtime.session.session_history import flush_history_writes_async

_AUTO = {"model_name": "LLM_CompressModel", "fallback_model_name": "compact-backup"}


class FakeContextProcessorRail:
    def __init__(
        self,
        *,
        processors=None,
        preset=None,
        session_memory=None,
        history_flush=None,
    ):
        self.processors = processors
        self.preset = preset
        self.session_memory = session_memory
        self.history_flush = history_flush


def _build(config: dict[str, Any] | None):
    return _build_context_processor_rail(config)


def _processor_map(rail) -> dict:
    return {key: cfg for key, cfg in rail.processors}


def test_auto_compression_merged_into_all_three_compressors(monkeypatch):
    monkeypatch.setattr(
        team_runtime_module, "ContextProcessorRail", FakeContextProcessorRail
    )

    rail = _build(
        {
            "context_engine_config": {
                "auto_compression": _AUTO,
                "dialogue_compressor_config": {"trigger_context_ratio": 0.8},
                "current_round_compressor_config": {"keep_recent_messages": 4},
                "round_level_compressor_config": {"keep_recent_messages": 4},
            }
        }
    )

    assert rail.preset is True
    processors = _processor_map(rail)
    for key in (
        "DialogueCompressor",
        "CurrentRoundCompressor",
        "RoundLevelCompressor",
    ):
        assert key in processors
        assert processors[key]["auto_compression"] == _AUTO
    # Thresholds survive the merge.
    assert processors["DialogueCompressor"]["trigger_context_ratio"] == 0.8
    assert processors["CurrentRoundCompressor"]["keep_recent_messages"] == 4


def test_auto_compression_only_still_registers_compressors(monkeypatch):
    """auto_compression alone (empty compressor configs) must register all three."""
    monkeypatch.setattr(
        team_runtime_module, "ContextProcessorRail", FakeContextProcessorRail
    )

    rail = _build(
        {"context_engine_config": {"auto_compression": _AUTO}}
    )

    assert [key for key, _ in rail.processors] == [
        "DialogueCompressor",
        "CurrentRoundCompressor",
        "RoundLevelCompressor",
    ]
    for _, cfg in rail.processors:
        assert cfg == {"auto_compression": _AUTO}


def test_invalid_auto_compression_value_is_ignored(monkeypatch):
    """A non-dict auto_compression must not leak into compressor configs."""
    monkeypatch.setattr(
        team_runtime_module, "ContextProcessorRail", FakeContextProcessorRail
    )

    rail = _build(
        {
            "context_engine_config": {
                "auto_compression": "LLM_CompressModel",
                "dialogue_compressor_config": {"trigger_context_ratio": 0.8},
            }
        }
    )

    assert _processor_map(rail)["DialogueCompressor"] == {
        "trigger_context_ratio": 0.8
    }


def test_no_auto_compression_keeps_legacy_behavior(monkeypatch):
    """Without auto_compression the configs pass through untouched."""
    monkeypatch.setattr(
        team_runtime_module, "ContextProcessorRail", FakeContextProcessorRail
    )

    rail = _build(
        {
            "context_engine_config": {
                "dialogue_compressor_config": {"trigger_context_ratio": 0.8},
                "message_summary_offloader_config": {"ttl_seconds": 300},
            }
        }
    )

    assert _processor_map(rail) == {
        "MessageSummaryOffloader": {"ttl_seconds": 300},
        "DialogueCompressor": {"trigger_context_ratio": 0.8},
    }


def test_empty_auto_compression_dict_follows_main_model(monkeypatch):
    """``auto_compression: {}`` is a valid explicit follow-main-model choice."""
    monkeypatch.setattr(
        team_runtime_module, "ContextProcessorRail", FakeContextProcessorRail
    )

    rail = _build(
        {
            "context_engine_config": {
                "auto_compression": {},
                "dialogue_compressor_config": {"trigger_context_ratio": 0.8},
            }
        }
    )

    assert _processor_map(rail)["DialogueCompressor"] == {
        "trigger_context_ratio": 0.8,
        "auto_compression": {},
    }


def test_empty_context_engine_config_registers_no_processors(monkeypatch):
    """Empty context_engine_config → rail with no user processors (preset only)."""
    monkeypatch.setattr(
        team_runtime_module, "ContextProcessorRail", FakeContextProcessorRail
    )

    rail = _build({"context_engine_config": {}})

    assert rail.processors is None


# ───────────────────────── history_flush durability ─────────────────────────
# The team builder mirrors interface_deep._build_context_processor_rail; dropping
# ``history_flush`` there used to be invisible, so these tests lock it.


def test_history_flush_is_wired_to_flush_history_writes_async(monkeypatch):
    """The team rail must carry the same durability callback as the main agent."""
    monkeypatch.setattr(
        team_runtime_module, "ContextProcessorRail", FakeContextProcessorRail
    )

    rail = _build({"context_engine_config": {"auto_compression": _AUTO}})

    assert rail.history_flush is flush_history_writes_async


def test_history_flush_wired_even_with_empty_config(monkeypatch):
    """preset-only rails still need the callback — preset ships the compressors."""
    monkeypatch.setattr(
        team_runtime_module, "ContextProcessorRail", FakeContextProcessorRail
    )

    rail = _build({"context_engine_config": {}})

    assert rail.history_flush is flush_history_writes_async


def test_history_flush_wired_when_config_is_none(monkeypatch):
    """A None config must not be an escape hatch that loses the callback."""
    monkeypatch.setattr(
        team_runtime_module, "ContextProcessorRail", FakeContextProcessorRail
    )

    rail = _build(None)

    assert rail.history_flush is flush_history_writes_async


def test_team_builder_mirrors_main_agent_builder_history_flush(monkeypatch):
    """Regression guard against assembly drift between the two builders.

    ``interface_deep._build_context_processor_rail`` is the reference: it passes
    ``history_flush=flush_history_writes_async``. The team builder's docstring
    claims to mirror it, so assert both really pass the same callback.
    """
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    captured: dict[str, Any] = {}

    class RecordingRail(FakeContextProcessorRail):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            captured.update(kwargs)

    monkeypatch.setattr(team_runtime_module, "ContextProcessorRail", RecordingRail)
    monkeypatch.setattr(interface_deep, "ContextProcessorRail", RecordingRail)

    team_rail = _build_context_processor_rail({"context_engine_config": {}})
    agent_rail = interface_deep._build_context_processor_rail({"context_engine_config": {}})

    assert team_rail is not None and agent_rail is not None
    assert team_rail.history_flush is agent_rail.history_flush
    assert team_rail.history_flush is flush_history_writes_async


def test_history_flush_callback_is_awaitable_bool():
    """The rail contract is ``Callable[[], Awaitable[bool]]`` — verify the shape.

    A wrong-shaped callback would only fail deep inside the compression hook, on
    the path that is already silent, so pin it here instead.
    """
    assert inspect.iscoroutinefunction(flush_history_writes_async)
    sig = inspect.signature(flush_history_writes_async)
    # Callable with no required args: the rail invokes it as ``history_flush()``.
    assert all(
        param.default is not inspect.Parameter.empty
        for param in sig.parameters.values()
    )

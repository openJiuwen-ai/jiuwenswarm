# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Session-level team leader harness: resolution, persistence and spec wiring."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from jiuwenswarm.agents.harness.team.team_manager import TeamManager
from jiuwenswarm.common import team_leader_harness
from jiuwenswarm.common.config_panel.config_set_handlers import flatten_team_dispatch_for_config_panel
from jiuwenswarm.server.runtime.agent_adapter import team_helpers
from jiuwenswarm.server.runtime.session import session_metadata

_MISSING_SDK = "openjiuwen.agent_teams.external.cli_agent.backends.missing_sdk_requirement"


def _patch_metadata(
    monkeypatch: pytest.MonkeyPatch,
    metadata: dict[str, Any],
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    written: list[tuple[dict[str, Any], dict[str, Any]]] = []
    monkeypatch.setattr(session_metadata, "_read_metadata", lambda _sid, cache_bust=True: dict(metadata))
    monkeypatch.setattr(
        session_metadata,
        "_enqueue_write",
        lambda _sid, data, **kwargs: written.append((dict(data), dict(kwargs))),
    )
    return written


def _spec(*, declared: tuple[str, ...] = ("claude", "codex"), goal: Any = None, cli_agent: str | None = None):
    return SimpleNamespace(
        team_name="team",
        leader=SimpleNamespace(goal=goal, cli_agent=cli_agent),
        external_cli_agents=[SimpleNamespace(cli_agent=name) for name in declared],
        dispatch_mode="autonomous",
        bootstrap_mode="leader",
        enable_task_verification=False,
        enable_member_messaging=False,
        max_subtask_depth=0,
        enable_hitt=True,
    )


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("claude", "claude"), (" Codex ", "codex"), ("jiuwen", "jiuwen"), ("gemini", None), ("", None), (None, None)],
)
def test_normalize_leader_harness(raw: Any, expected: str | None) -> None:
    assert team_leader_harness.normalize_leader_harness(raw) == expected


def test_configured_leader_harness_reads_leader_cli_agent() -> None:
    raw = {"modes": {"team": {"jiuwen_team": {"leader": {"cli_agent": "codex"}}}}}

    assert team_leader_harness.configured_leader_harness(raw) == "codex"


@pytest.mark.parametrize("raw", [{}, {"modes": {"team": {"jiuwen_team": {"leader": {"cli_agent": "  "}}}}}])
def test_configured_leader_harness_defaults_to_native(raw: dict[str, Any]) -> None:
    assert team_leader_harness.configured_leader_harness(raw) == "jiuwen"


def test_apply_native_harness_clears_configured_cli_agent() -> None:
    spec = _spec(cli_agent="claude")

    team_leader_harness.apply_leader_harness(spec, "jiuwen")

    assert spec.leader.cli_agent is None


def test_apply_third_party_harness_sets_cli_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_MISSING_SDK, lambda _name: None)
    spec = _spec()

    team_leader_harness.apply_leader_harness(spec, "codex")

    assert spec.leader.cli_agent == "codex"


def test_apply_rejects_harness_not_declared_by_the_team(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_MISSING_SDK, lambda _name: None)
    spec = _spec(declared=("codex",))

    with pytest.raises(ValueError, match="not enabled"):
        team_leader_harness.apply_leader_harness(spec, "claude")
    assert spec.leader.cli_agent is None


def test_apply_rejects_harness_without_its_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_MISSING_SDK, lambda _name: SimpleNamespace(module="claude_agent_sdk"))

    with pytest.raises(ValueError, match="claude_agent_sdk"):
        team_leader_harness.apply_leader_harness(_spec(), "claude")


def test_apply_rejects_third_party_harness_with_a_leader_goal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_MISSING_SDK, lambda _name: None)

    with pytest.raises(ValueError, match="leader.goal"):
        team_leader_harness.apply_leader_harness(_spec(goal={"max_attempts": 10}), "claude")


def test_apply_rejects_unknown_harness() -> None:
    with pytest.raises(ValueError, match="unknown leader harness"):
        team_leader_harness.apply_leader_harness(_spec(), "gemini")


# ---------------------------------------------------------------------------
# Session resolution and persistence
# ---------------------------------------------------------------------------


def test_resolve_prefers_request_before_the_team_is_built(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_metadata(monkeypatch, {"session_id": "s1", "session_team_leader_harness": "jiuwen"})

    resolved = team_helpers._resolve_session_team_leader_harness(
        {"team_leader_harness": "claude"},
        session_id="s1",
    )

    assert resolved == "claude"


def test_resolve_falls_back_to_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_metadata(monkeypatch, {"session_id": "s1", "session_team_leader_harness": "codex"})

    assert team_helpers._resolve_session_team_leader_harness({}, session_id="s1") == "codex"


def test_resolve_keeps_the_built_leader_harness(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_metadata(
        monkeypatch,
        {"session_id": "s1", "team_name": "team-s1", "session_team_leader_harness": "codex"},
    )

    resolved = team_helpers._resolve_session_team_leader_harness(
        {"team_leader_harness": "claude"},
        session_id="s1",
    )

    assert resolved == "codex"


def test_resolve_accepts_request_for_a_built_team_without_a_stored_choice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Sessions built before this switch existed have no stored harness; the
    # first explicit choice is taken and then persisted by the caller.
    _patch_metadata(monkeypatch, {"session_id": "s1", "team_name": "team-s1"})

    resolved = team_helpers._resolve_session_team_leader_harness(
        {"team_leader_harness": "jiuwen"},
        session_id="s1",
    )

    assert resolved == "jiuwen"


def test_resolve_ignores_unknown_values(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_metadata(monkeypatch, {"session_id": "s1"})

    resolved = team_helpers._resolve_session_team_leader_harness(
        {"team_leader_harness": "gemini"},
        session_id="s1",
    )

    assert resolved is None


def test_persist_leader_harness_writes_only_its_field(monkeypatch: pytest.MonkeyPatch) -> None:
    written = _patch_metadata(monkeypatch, {"session_id": "s1", "title": "t"})

    team_helpers.persist_session_team_leader_harness("s1", "claude")

    assert written == [
        (
            {"session_id": "s1", "title": "t", "session_team_leader_harness": "claude"},
            {"sync_write": True, "merge_fields": frozenset({"session_team_leader_harness"})},
        )
    ]


def test_persist_leader_harness_skips_unreadable_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    written = _patch_metadata(monkeypatch, {})

    team_helpers.persist_session_team_leader_harness("s1", "claude")

    assert written == []


# ---------------------------------------------------------------------------
# Spec wiring
# ---------------------------------------------------------------------------


async def _build_spec(
    monkeypatch: pytest.MonkeyPatch,
    spec: SimpleNamespace,
    *,
    leader_harness: str | None,
    dispatch_mode: str | None = None,
) -> SimpleNamespace:
    async def fake_ensure_postgresql(self, config_base: dict) -> None:
        _ = self, config_base

    monkeypatch.setattr("jiuwenswarm.agents.harness.team.team_manager.get_config", lambda: {})
    monkeypatch.setattr(TeamManager, "_ensure_postgresql_for_leader", fake_ensure_postgresql)
    monkeypatch.setattr(TeamManager, "_load_session_team_spec", lambda self, _sid, **_kw: (spec, True))
    monkeypatch.setattr("jiuwenswarm.agents.swarm.enrich_team_spec_for_swarm", lambda _spec, **_kw: None)
    monkeypatch.setattr(_MISSING_SDK, lambda _name: None)

    return await TeamManager().get_swarm_enriched_team_spec(
        "s1",
        mode="team",
        request_metadata={"mode": "team"},
        dispatch_mode=dispatch_mode,
        leader_harness=leader_harness,
    )


@pytest.mark.asyncio
async def test_session_leader_harness_overrides_team_config(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = await _build_spec(monkeypatch, _spec(cli_agent="codex"), leader_harness="claude")

    assert spec.leader.cli_agent == "claude"


@pytest.mark.asyncio
async def test_unspecified_leader_harness_keeps_team_config(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = await _build_spec(monkeypatch, _spec(cli_agent="codex"), leader_harness=None)

    assert spec.leader.cli_agent == "codex"


@pytest.mark.asyncio
async def test_leader_harness_is_checked_after_the_dispatch_override(monkeypatch: pytest.MonkeyPatch) -> None:
    # An autonomous session drops the template leader goal first, so a
    # third-party leader is allowed even though the config carries a goal.
    spec = _spec(goal={"max_attempts": 10})
    spec.dispatch_mode = "scheduled"

    built = await _build_spec(monkeypatch, spec, leader_harness="claude", dispatch_mode="autonomous")

    assert built.leader.goal is None
    assert built.leader.cli_agent == "claude"


@pytest.mark.asyncio
async def test_unusable_leader_harness_fails_the_build(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="not enabled"):
        await _build_spec(monkeypatch, _spec(declared=()), leader_harness="codex")


# ---------------------------------------------------------------------------
# Config panel default
# ---------------------------------------------------------------------------


def test_config_panel_exposes_configured_leader_harness() -> None:
    raw = {"modes": {"team": {"jiuwen_team": {"leader": {"cli_agent": "claude"}}}}}

    assert flatten_team_dispatch_for_config_panel(raw)["team_leader_harness"] == "claude"
    assert flatten_team_dispatch_for_config_panel({})["team_leader_harness"] == "jiuwen"

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Disabled external CLI agents keep their builtin-mode intent.

Disabled agents have no ``external_cli_agents`` entry, so their
``use_builtin`` choice is recorded in ``external_cli_disabled_modes`` when a
save disables one and dropped when it comes back; the config-panel projection
derives the flag from that node. Without it, re-enabling after a reload falls
back to the path history's local CLI instead of the built-in CLI (#6753).
"""

from __future__ import annotations

from jiuwenswarm.common.config_panel.config_set_handlers import (
    external_cli_disabled_modes_from_switches,
)
from jiuwenswarm.common.config_panel.external_cli_read import (
    flatten_external_cli_agents_for_config_panel,
)


def _raw_with_record(record: dict[str, bool]) -> dict:
    return {
        "modes": {
            "team": {
                "jiuwen_team": {
                    "external_cli_disabled_modes": record,
                },
            },
        },
    }


def test_flatten_derives_builtin_intent_of_disabled_agents() -> None:
    raw = _raw_with_record({"codex": True})

    flat = flatten_external_cli_agents_for_config_panel(raw)

    assert flat["external_cli_agent_codex_enabled"] == "false"
    assert flat["external_cli_agent_codex_use_builtin"] == "true"
    assert flat["external_cli_agent_codex_cli_path"] == ""


def test_flatten_keeps_disabled_agent_local_without_record() -> None:
    flat = flatten_external_cli_agents_for_config_panel({})

    assert flat["external_cli_agent_codex_enabled"] == "false"
    assert flat["external_cli_agent_codex_use_builtin"] == "false"


def test_flatten_prefers_enabled_entry_over_disabled_record() -> None:
    raw = _raw_with_record({"codex": True})
    raw["modes"]["team"]["jiuwen_team"]["external_cli_agents"] = [
        {"cli_agent": "codex", "cli_path": r"D:\codex\codex.EXE"},
    ]

    flat = flatten_external_cli_agents_for_config_panel(raw)

    assert flat["external_cli_agent_codex_enabled"] == "true"
    assert flat["external_cli_agent_codex_use_builtin"] == "false"
    assert flat["external_cli_agent_codex_cli_path"] == r"D:\codex\codex.EXE"


def _flat_current(raw: dict) -> dict[str, str]:
    return flatten_external_cli_agents_for_config_panel(raw)


def test_disable_builtin_agent_records_intent_and_keeps_other_records() -> None:
    raw = _raw_with_record({"claude": True})
    params = {
        "external_cli_agent_codex_enabled": "false",
        "external_cli_agent_codex_use_builtin": "true",
        "external_cli_agent_codex_cli_path": "",
    }

    merged = external_cli_disabled_modes_from_switches(
        raw, _flat_current(raw), params, [],
    )

    assert merged == {"claude": True, "codex": True}


def test_enable_agent_drops_its_record() -> None:
    raw = _raw_with_record({"codex": True})
    params = {
        "external_cli_agent_codex_enabled": "true",
        "external_cli_agent_codex_use_builtin": "false",
        "external_cli_agent_codex_cli_path": r"D:\codex\codex.EXE",
    }
    agents = [{"cli_agent": "codex", "cli_path": r"D:\codex\codex.EXE"}]

    merged = external_cli_disabled_modes_from_switches(
        raw, _flat_current(raw), params, agents,
    )

    assert merged == {}


def test_disable_custom_agent_records_nothing() -> None:
    raw: dict = {}
    params = {
        "external_cli_agent_codex_enabled": "false",
        "external_cli_agent_codex_use_builtin": "false",
        "external_cli_agent_codex_cli_path": r"D:\codex\codex.EXE",
    }

    merged = external_cli_disabled_modes_from_switches(
        raw, _flat_current(raw), params, [],
    )

    assert merged == {}


def test_untouched_disabled_agent_keeps_record_verbatim() -> None:
    raw = _raw_with_record({"codex": True})
    params = {
        "external_cli_agent_claude_enabled": "true",
        "external_cli_agent_claude_use_builtin": "true",
        "external_cli_agent_claude_cli_path": "",
    }
    agents = [{"cli_agent": "claude"}]

    merged = external_cli_disabled_modes_from_switches(
        raw, _flat_current(raw), params, agents,
    )

    assert merged == {"codex": True}


def test_disabled_modes_rejects_string_false_and_filters_dead_keys() -> None:
    """persisted 继承时 flag 归一（手编 yaml 的字符串 "false" 不得按 truthy
    当作内置意图继承），且不再支持的 agent 的死键顺手剔除（#6753 检视）。"""
    raw = {"modes": {"team": {"jiuwen_team": {
        "external_cli_disabled_modes": {"codex": "false", "legacy_agent": "true"},
    }}}}

    merged = external_cli_disabled_modes_from_switches(raw, {}, {}, [])

    assert merged == {}

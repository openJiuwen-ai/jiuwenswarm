# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""External CLI path-history merges keep the tail = most recent invariant.

The frontend restore (resolveEnabledChoice) probes the history tail first,
so every merge must move a re-replaced path to the tail instead of leaving
it at its first-recorded position (#6753 关闭重启后恢复旧地址).
"""

from __future__ import annotations

import json

from jiuwenswarm.common.config_panel.config_set_handlers import (
    external_cli_path_histories_from_switches,
)

CODEX_A = r"D:\每日构建\20261202\venv\Lib\site-packages\codex_cli_bin\bin\a\codex.exe"
CODEX_B = r"D:\codex\codex.EXE"


def _raw(cli_path: str, histories: list[str]) -> dict:
    return {
        "modes": {
            "team": {
                "jiuwen_team": {
                    "external_cli_agents": [{"cli_agent": "codex", "cli_path": cli_path}],
                    "external_cli_path_histories": {"codex": histories},
                },
            },
        },
    }


def _switch_to_builtin_params() -> dict[str, str]:
    return {
        "external_cli_agent_codex_enabled": "true",
        "external_cli_agent_codex_use_builtin": "true",
        "external_cli_agent_codex_cli_path": "",
    }


def _switch_path_params(new_path: str) -> dict[str, str]:
    return {
        "external_cli_agent_codex_enabled": "true",
        "external_cli_agent_codex_use_builtin": "false",
        "external_cli_agent_codex_cli_path": new_path,
    }


def test_switch_to_builtin_moves_recorded_path_to_history_tail() -> None:
    # The replaced address was recorded long ago at the head; switching to the
    # built-in CLI must refresh its position, not leave the stale one behind.
    raw = _raw(CODEX_A, [CODEX_A, CODEX_B])

    merged = external_cli_path_histories_from_switches(raw, _switch_to_builtin_params())

    assert merged["codex"] == [CODEX_B, CODEX_A]


def test_path_switch_moves_replaced_path_to_history_tail() -> None:
    raw = _raw(CODEX_A, [CODEX_A, CODEX_B])

    merged = external_cli_path_histories_from_switches(raw, _switch_path_params(CODEX_B))

    assert merged["codex"] == [CODEX_B, CODEX_A]


def test_new_replaced_path_is_appended_at_the_tail() -> None:
    raw = _raw(CODEX_A, [CODEX_B])

    merged = external_cli_path_histories_from_switches(raw, _switch_path_params(CODEX_B))

    assert merged["codex"] == [CODEX_B, CODEX_A]


def test_disable_with_frontend_history_is_persisted_verbatim() -> None:
    # The disable flow reports the preserved path as cli_path (old == new), so
    # the backend append must not fire; the frontend already sent the
    # move-to-end history and it is kept as-is.
    raw = _raw(CODEX_A, [CODEX_A, CODEX_B])
    params = {
        "external_cli_agent_codex_enabled": "false",
        "external_cli_agent_codex_use_builtin": "false",
        "external_cli_agent_codex_cli_path": CODEX_A,
        "external_cli_agent_codex_path_histories": json.dumps([CODEX_B, CODEX_A]),
    }

    merged = external_cli_path_histories_from_switches(raw, params)

    assert merged["codex"] == [CODEX_B, CODEX_A]


def test_untouched_kind_history_is_preserved() -> None:
    raw = _raw(CODEX_A, [CODEX_A, CODEX_B])
    params = {
        "external_cli_agent_claude_enabled": "true",
        "external_cli_agent_claude_use_builtin": "true",
        "external_cli_agent_claude_cli_path": "",
    }

    merged = external_cli_path_histories_from_switches(raw, params)

    assert merged.get("codex") == [CODEX_A, CODEX_B]
    assert merged.get("claude") is None


def test_same_path_save_never_touches_history() -> None:
    histories = [CODEX_B, CODEX_A]
    raw = _raw(CODEX_A, histories)

    merged = external_cli_path_histories_from_switches(raw, _switch_path_params(CODEX_A))

    assert merged["codex"] == histories


def test_claude_disable_keeps_history_and_codex_intact() -> None:
    # Regression: the merged write sat outside the per-agent loop, so only the
    # last kind (codex) ever got its history persisted — claude's entries were
    # silently dropped on every disable/save (#6753 内置 cli 历史消失).
    claude_a = r"D:\每日构建\1204\venv\Lib\site-packages\claude_agent_sdk\_bundled\a\claude.exe"
    raw = {
        "modes": {"team": {"jiuwen_team": {
            "external_cli_agents": [{"cli_agent": "claude", "cli_path": claude_a}],
            "external_cli_path_histories": {"codex": [CODEX_B]},
        }}},
    }
    params = {
        "external_cli_agent_claude_enabled": "false",
        "external_cli_agent_claude_use_builtin": "false",
        "external_cli_agent_claude_cli_path": claude_a,
        "external_cli_agent_claude_path_histories": json.dumps([claude_a]),
    }

    merged = external_cli_path_histories_from_switches(raw, params)

    assert merged["claude"] == [claude_a]
    assert merged["codex"] == [CODEX_B]


def test_claude_only_history_stays_under_claude() -> None:
    # When only the first kind has history, the merged write must not
    # misattribute it to the last iterated kind (codex).
    claude_a = r"D:\每日构建\1204\venv\Lib\site-packages\claude_agent_sdk\_bundled\a\claude.exe"
    raw = {
        "modes": {"team": {"jiuwen_team": {
            "external_cli_agents": [{"cli_agent": "claude", "cli_path": claude_a}],
            "external_cli_path_histories": {},
        }}},
    }
    params = {
        "external_cli_agent_claude_enabled": "false",
        "external_cli_agent_claude_use_builtin": "false",
        "external_cli_agent_claude_cli_path": claude_a,
        "external_cli_agent_claude_path_histories": json.dumps([claude_a]),
    }

    merged = external_cli_path_histories_from_switches(raw, params)

    assert merged["claude"] == [claude_a]
    assert "codex" not in merged

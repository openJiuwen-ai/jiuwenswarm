# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for the config.yaml single-writer boundary (#7731).

Locks in the semantics fixed on the set_config/update_config write boundary:
- persist_to_owner_scope participates in ONE config_write_lock transaction
  (its read happens after recover_multimodal_transaction), so concurrent
  update_config writes are never clobbered by a stale full-map snapshot;
- owner_scopes entries are initialised when the template leaves the key as
  None and extended in-place on repeat persistence;
- concurrent persist + update_config traffic loses no update.
"""

import threading
from pathlib import Path

import pytest
import yaml

import jiuwenswarm.common.config as cfg
from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import (
    persist_to_owner_scope,
)


@pytest.fixture()
def config_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the module-level CONFIG_YAML_PATH at an isolated file."""
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"preferred_language": "en"}), encoding="utf-8")
    monkeypatch.setattr(cfg, "CONFIG_YAML_PATH", path)
    # Keep the write boundary self-contained: no sidecar refresh in tests.
    monkeypatch.setattr(cfg, "refresh_external_cli_state_sidecar", lambda *a, **k: None)
    return path


def _owner_tools(path: Path, channel: str = "ch-1", user: str = "user-1") -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    scopes = ((data or {}).get("permissions") or {}).get("owner_scopes") or {}
    return (((scopes.get(channel) or {}).get(user) or {}).get("tools") or {})


def test_persist_coexists_with_unrelated_update_config_write(config_file: Path) -> None:
    """An update_config write to another key is not clobbered by the persist
    transaction (both go through the same config_write_lock boundary)."""
    persist_to_owner_scope("Bash", "Bash(git *)", "ch-1", "user-1", {})

    def _mutate(raw):
        raw.setdefault("unrelated", {})["keep"] = True
        return raw

    cfg.update_config(_mutate)
    # Re-read: both writes must survive.
    data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert data["unrelated"] == {"keep": True}
    assert _owner_tools(config_file) == {"Bash": "Bash(git *)"}


def test_persist_initialises_owner_scopes_from_none(config_file: Path) -> None:
    """Template leaves permissions.owner_scopes as None; persist must replace
    it with a dict (setdefault does not overwrite an existing None)."""

    def _seed_none(raw):
        raw.setdefault("permissions", {})["owner_scopes"] = None
        return raw

    cfg.update_config(_seed_none)
    persist_to_owner_scope("Bash", "Bash(git status)", "ch-1", "user-1", {})
    assert _owner_tools(config_file) == {"Bash": "Bash(git status)"}


def test_persist_extends_existing_dict_in_place(config_file: Path) -> None:
    """A dict-shaped existing rule (legacy form) is extended in-place via
    existing['*']; a plain-string rule is overwritten by the new pattern."""
    persist_to_owner_scope("Bash", "Bash(git *)", "ch-1", "user-1", {})
    persist_to_owner_scope("Bash", "Bash(git push *)", "ch-1", "user-1", {})
    tools = _owner_tools(config_file)
    assert tools["Bash"] == "Bash(git push *)"

    def _seed_dict_rule(raw):
        raw["permissions"]["owner_scopes"]["ch-1"]["user-1"]["tools"]["WebFetch"] = {"*": "WebFetch(old)"}
        return raw

    cfg.update_config(_seed_dict_rule)
    persist_to_owner_scope("WebFetch", "WebFetch(*)", "ch-1", "user-1", {})
    assert _owner_tools(config_file)["WebFetch"] == {"*": "WebFetch(*)"}


def test_persist_extends_other_tool_without_clobbering(config_file: Path) -> None:
    """Persisting a second tool keeps the first tool's rule intact."""
    persist_to_owner_scope("Bash", "Bash(git *)", "ch-1", "user-1", {})
    persist_to_owner_scope("WebFetch", "WebFetch(*)", "ch-1", "user-1", {})
    tools = _owner_tools(config_file)
    assert tools["Bash"] == "Bash(git *)"
    assert tools["WebFetch"] == "WebFetch(*)"


def test_concurrent_persist_and_update_config_no_lost_update(config_file: Path) -> None:
    """Mixed concurrent traffic: N persists + M update_config writes must all
    survive (read-modify-write inside the same lock transaction)."""
    n, m = 4, 8
    barrier = threading.Barrier(n + m)

    def do_persist(i: int) -> None:
        barrier.wait(timeout=30)
        persist_to_owner_scope(f"tool{i}", f"tool{i}(*)", f"ch-{i}", "user-1", {})

    def do_update(i: int) -> None:
        barrier.wait(timeout=30)

        def _mutate(raw):
            raw.setdefault("counters", {})[f"k{i}"] = i
            return raw

        cfg.update_config(_mutate)

    threads = [threading.Thread(target=do_persist, args=(i,)) for i in range(n)]
    threads += [threading.Thread(target=do_update, args=(i,)) for i in range(m)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    counters = data.get("counters") or {}
    assert counters == {f"k{i}": i for i in range(m)}, counters
    scopes = ((data.get("permissions") or {}).get("owner_scopes") or {})
    persisted = {k: (v or {}).get("user-1", {}).get("tools", {}) for k, v in scopes.items()}
    assert persisted == {f"ch-{i}": {f"tool{i}": f"tool{i}(*)"} for i in range(n)}, persisted


def test_set_config_atomic_full_overwrite(config_file: Path) -> None:
    """set_config persists a complete mapping atomically (round-trip dump)."""
    persist_to_owner_scope("Bash", "Bash(git *)", "ch-1", "user-1", {})
    raw = cfg.get_config_raw()
    raw["runtime_marker"] = {"v": 1}
    cfg.set_config(raw)
    data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert data["runtime_marker"] == {"v": 1}
    assert _owner_tools(config_file) == {"Bash": "Bash(git *)"}
    assert not list(config_file.parent.glob("*.tmp")), "temp file leaked"

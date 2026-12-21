# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for caching the git facts that cannot change between turns."""

from __future__ import annotations

import pytest

from jiuwenswarm.server.runtime.agent_adapter import interface_deep
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import _resolve_stable_git_facts


@pytest.fixture(autouse=True)
def _clear_cache():
    interface_deep._STABLE_GIT_FACTS.clear()
    yield
    interface_deep._STABLE_GIT_FACTS.clear()


def _make_runner(calls: list[list[str]], *, is_repo: bool = True) -> callable:
    """Return a git runner double recording every command it is asked to run."""

    def _run(args: list[str]) -> str:
        calls.append(args)
        if args[:2] == ["rev-parse", "--is-inside-work-tree"]:
            return "true\n/repo/.git" if is_repo else "false"
        if args[:2] == ["config", "user.name"]:
            return "alan"
        if args[0] == "for-each-ref":
            return "refs/heads/main\nrefs/remotes/origin/master"
        if args[:2] == ["rev-parse", "--absolute-git-dir"]:
            return "/repo/.git"
        return ""

    return _run


def test_stable_facts_are_resolved_once_per_project() -> None:
    """Repeat turns must not re-spawn the git subprocesses behind these answers."""
    calls: list[list[str]] = []
    runner = _make_runner(calls)

    first = _resolve_stable_git_facts("/usr/bin/git", "/repo", runner)
    for _ in range(4):
        _resolve_stable_git_facts("/usr/bin/git", "/repo", runner)

    assert first.is_repo is True
    assert first.user_name == "alan"
    # Preserve remote priority even when the local ref sorts first.
    assert first.main_branch == "origin/master"
    # Resolved via git, so it is right for a subdirectory, worktree or submodule.
    assert first.head_file.endswith("HEAD")
    # One combined checkout probe, user.name and one filtered ref query.
    assert len(calls) == 3


def test_non_repo_skips_the_remaining_probes() -> None:
    """Outside a work tree there is nothing further worth asking git."""
    calls: list[list[str]] = []

    facts = _resolve_stable_git_facts("/usr/bin/git", "/plain/dir", _make_runner(calls, is_repo=False))

    assert facts.is_repo is False
    assert facts.user_name == ""
    assert facts.main_branch == ""
    assert calls == [["rev-parse", "--is-inside-work-tree", "--absolute-git-dir"]]


def test_distinct_projects_are_cached_separately() -> None:
    """Two project dirs must not serve each other's facts."""
    calls: list[list[str]] = []
    runner = _make_runner(calls)

    _resolve_stable_git_facts("/usr/bin/git", "/repo/a", runner)
    calls.clear()
    _resolve_stable_git_facts("/usr/bin/git", "/repo/b", runner)

    assert calls, "a second project must resolve its own facts"


def test_git_binary_change_is_not_served_from_cache() -> None:
    """A different toolchain may answer differently, so it re-resolves."""
    calls: list[list[str]] = []
    runner = _make_runner(calls)

    _resolve_stable_git_facts("/usr/bin/git", "/repo", runner)
    calls.clear()
    _resolve_stable_git_facts("/opt/homebrew/bin/git", "/repo", runner)

    assert calls, "a different git binary must resolve its own facts"


def test_cached_facts_are_immutable() -> None:
    """Shared cache entries must not be editable by one caller."""
    facts = _resolve_stable_git_facts("/usr/bin/git", "/repo", _make_runner([]))

    with pytest.raises(Exception):
        facts.user_name = "someone-else"


def test_concurrent_subdirectories_share_one_checkout_probe():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    calls = []
    runner = _make_runner(calls)
    start = Barrier(8)

    def resolve(index):
        start.wait(timeout=5)
        return _resolve_stable_git_facts("git", f"/repo/{index % 2}", runner)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(resolve, range(8)))
    assert all(result.main_branch == "origin/master" for result in results)
    assert [args[0] for args in calls].count("rev-parse") == 2
    assert [args[0] for args in calls].count("config") == 1
    assert [args[0] for args in calls].count("for-each-ref") == 1


def test_git_probe_failure_can_retry():
    def fail(args):
        raise OSError("unavailable")

    with pytest.raises(OSError):
        _resolve_stable_git_facts("git", "/repo", fail)
    assert not interface_deep._GIT_PROBES
    assert _resolve_stable_git_facts("git", "/repo", _make_runner([])).is_repo


def test_runtime_yaml_round_trip_and_serialization_failure(tmp_path, monkeypatch):
    import yaml

    adapter = object.__new__(interface_deep.JiuWenSwarmDeepAdapter)
    adapter._agent_name = "项目助手"
    adapter._moa_enabled = False
    monkeypatch.setattr(adapter, "_resolve_runtime_state_model", lambda lang: "yes")
    monkeypatch.setattr(interface_deep, "get_model_names", lambda: ["demo: one", "第二个模型"])
    path = tmp_path / "state.yaml"
    monkeypatch.setattr(interface_deep, "get_runtime_state_path", lambda sid: path)
    adapter._write_runtime_state("code", "en", "web")
    original = path.read_bytes()
    data = yaml.safe_load(original)
    assert data["agent"] == "项目助手"
    assert data["model"] == "yes"
    assert data["available_models"] == ["demo: one", "第二个模型"]
    monkeypatch.setattr(interface_deep, "get_model_names", lambda: [object()])
    adapter._write_runtime_state("code", "en", "web")
    assert path.read_bytes() == original

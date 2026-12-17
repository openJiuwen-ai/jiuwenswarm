import asyncio
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from jiuwenswarm.enterprise.config.preferred_language import bind_preferred_language_memo
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
from jiuwenswarm.server.utils.diff_service import DiffService


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


def _schedule_runtime_state(adapter, *, language: str) -> None:
    adapter._schedule_runtime_state_write(
        mode="agent",
        language=language,
        channel="web",
        session_id="web_runtime_state",
        project_dir=None,
    )


@pytest.mark.asyncio
async def test_runtime_state_git_probe_is_non_blocking_and_coalesced(monkeypatch):
    """A second schedule while in flight is parked and chained after the
    in-flight write completes (merge-write semantics, latest params win)."""
    adapter = JiuWenSwarmDeepAdapter()
    started = threading.Event()
    release = threading.Event()
    languages: list[str] = []

    def _write(**kwargs) -> None:
        languages.append(kwargs["language"])
        started.set()
        assert release.wait(timeout=5)

    monkeypatch.setattr(adapter, "_write_runtime_state", _write)
    _schedule_runtime_state(adapter, language="cn")
    await asyncio.wait_for(asyncio.to_thread(started.wait), timeout=1)
    first_task = adapter._runtime_state_write_task
    assert first_task is not None and not first_task.done()
    _schedule_runtime_state(adapter, language="en")
    assert adapter._runtime_state_write_task is first_task
    release.set()
    await asyncio.wait_for(first_task, timeout=1)
    # _clear done 回调里链式创建补写任务；让出事件循环使其先执行。
    await asyncio.sleep(0)
    chained_task = adapter._runtime_state_write_task
    assert chained_task is not None and chained_task is not first_task
    await asyncio.wait_for(chained_task, timeout=1)
    # 合并写契约：在飞期间到达的最新参数（en）在首写（cn）完成后补写。
    assert languages == ["cn", "en"]
    assert adapter._runtime_state_write_task is None
    assert adapter._runtime_state_pending is None


def _stub_runtime_config_adapter(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    default_workspace = tmp_path / "workspace"
    default_workspace.mkdir()
    internal = tmp_path / "internal"
    internal.mkdir()
    monkeypatch.setenv("JIUWENSWARM_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("JIUWENSWARM_TASK_REGISTRY_DIR", str(tmp_path / "registry"))
    monkeypatch.setattr(
        interface_deep,
        "get_default_project_session_workspace_dir",
        lambda sid: default_workspace,
    )
    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = SimpleNamespace(ability_manager=SimpleNamespace(add=lambda *_a, **_k: None))
    adapter._workspace_dir = str(internal)
    adapter._project_dir = None
    adapter._config_base_cache = {"preferred_language": "zh"}
    adapter._runtime_prompt_rail = MagicMock()
    monkeypatch.setattr(
        adapter,
        "_sync_a4p_tools_for_runtime",
        lambda config, channel_id, session_id, *, request_id: None,
    )
    monkeypatch.setattr(adapter, "_update_rails_for_mode", AsyncMock())
    monkeypatch.setattr(adapter, "_set_user_interaction_enabled", AsyncMock())
    monkeypatch.setattr(adapter, "_update_tools_for_mode", AsyncMock())
    monkeypatch.setattr(adapter, "_update_session_tools", AsyncMock())
    monkeypatch.setattr(adapter, "_refresh_acp_runtime_tools", lambda *args: None)
    prompt_calls: list[tuple[str, str]] = []

    def _record_prompt(mode, language):
        prompt_calls.append((mode, language))

    scheduled: list[dict] = []

    def _record_schedule(**kwargs):
        scheduled.append(kwargs)

    monkeypatch.setattr(adapter, "_update_prompt_for_mode", _record_prompt)
    monkeypatch.setattr(adapter, "_schedule_runtime_state_write", _record_schedule)
    return adapter, prompt_calls, scheduled


@pytest.mark.asyncio
async def test_prepare_runtime_config_skips_runtime_state_write(monkeypatch, tmp_path):
    adapter, prompt_calls, scheduled = _stub_runtime_config_adapter(monkeypatch, tmp_path)
    await adapter._apply_runtime_config(
        adapter._RuntimeConfig(session_id="s1", mode="agent.work.normal"),
        bind_request=False,
    )
    assert scheduled == []
    adapter._runtime_prompt_rail.set_language.assert_called_once()
    assert prompt_calls
    assert prompt_calls[0][0] == "agent.work.normal"


@pytest.mark.asyncio
async def test_bound_runtime_config_writes_session_language(monkeypatch, tmp_path):
    adapter, prompt_calls, scheduled = _stub_runtime_config_adapter(monkeypatch, tmp_path)
    with bind_preferred_language_memo(
        user_id="user1",
        language="zh",
        session_language="en",
        preference_language="zh",
    ):
        await adapter._apply_runtime_config(
            adapter._RuntimeConfig(session_id="s1", mode="agent.work.normal"),
            bind_request=True,
        )
    assert len(scheduled) == 1
    assert scheduled[0]["language"] == "en"
    adapter._runtime_prompt_rail.set_language.assert_called_once_with("en")
    assert prompt_calls[-1] == ("agent.work.normal", "en")


@pytest.mark.asyncio
async def test_memory_reindex_is_singleflight_per_workspace_and_config(
    monkeypatch, tmp_path
):
    first = JiuWenSwarmDeepAdapter()
    second = JiuWenSwarmDeepAdapter()
    for adapter in (first, second):
        adapter._workspace_dir = str(tmp_path)
        adapter._memory_embedding_fingerprint = "embed-v2"
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def _slow_reindex(self, key):
        nonlocal calls
        calls += 1
        started.set()
        try:
            await release.wait()
        finally:
            with self._MEMORY_REINDEX_KEYS_LOCK:
                self._MEMORY_REINDEX_KEYS.discard(key)

    JiuWenSwarmDeepAdapter._MEMORY_REINDEX_KEYS.clear()
    monkeypatch.setattr(JiuWenSwarmDeepAdapter, "_do_memory_reindex", _slow_reindex)
    first._schedule_memory_reindex()
    second._schedule_memory_reindex()
    await asyncio.wait_for(started.wait(), timeout=1)

    assert calls == 1
    assert first._memory_reindex_task is not None
    assert second._memory_reindex_task is None

    release.set()
    await asyncio.wait_for(first._memory_reindex_task, timeout=1)


def test_git_diff_excludes_unignored_agent_history(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")

    tracked = repo / "tracked.txt"
    tracked.write_text("before\n", encoding="utf-8")
    _git(repo, "add", "tracked.txt")
    _git(repo, "commit", "-m", "initial")

    tracked.write_text("after\n", encoding="utf-8")
    history_dir = repo / ".agent_history"
    history_dir.mkdir()
    (history_dir / "file_ops_jiuwenswarm_sess.json").write_text(
        "{\n  \"file.txt\": []\n}\n",
        encoding="utf-8",
    )

    diff = DiffService().get_git_diff(str(repo))

    assert diff is not None
    assert diff["stats"] == {"filesChanged": 1, "linesAdded": 1, "linesRemoved": 1}
    assert str(history_dir / "file_ops_jiuwenswarm_sess.json") not in diff["files"]

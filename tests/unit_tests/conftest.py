# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Test-wide hooks for the unit_tests tree.

`agentserver/memory/test_external_memory_*.py` must patch
`jiuwenswarm.utils.get_config_file` and `get_agent_workspace_dir` before
importing the modules under test (so `jiuwenswarm.agentserver.memory.config` sees
a stable path at import). Those two files are collected early (under
`agentserver/...`), and their import-time patch would otherwise leak: other
modules then hit ``Path / "memory"`` with a ``str`` path or, after switching to
``Path`` stubs, return values that do not match ``test_utils`` expectations.

We restore the real callables before every test that is *not* in those two
files, and re-apply the same ``Path`` stubs for tests that *are* (in case
a previous test left the real callables in place). Path stubs are safe for
``get_agent_memory_dir()``-style operations even if they briefly leak to other
tests, but the assertions in ``TestPathResolution`` require the real
functions, hence this hook.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sys
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import pytest_asyncio

import jiuwenswarm.common.paths as _paths

if TYPE_CHECKING:
    from openjiuwen.core.foundation.store.kv.db_based_kv_store import DbBasedKVStore

test_logger = logging.getLogger(__name__)


@pytest_asyncio.fixture
async def revert_kv_store_factory() -> AsyncIterator[Callable[[Path], DbBasedKVStore]]:
    """Dispose test-owned revert databases before their event loop closes."""
    from openjiuwen.core.foundation.store.kv.db_based_kv_store import DbBasedKVStore
    from sqlalchemy import URL
    from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

    engines: list[AsyncEngine] = []

    def create(database: Path) -> DbBasedKVStore:
        database.parent.mkdir(parents=True, exist_ok=True)
        engine = create_async_engine(URL.create("sqlite+aiosqlite", database=str(database)))
        engines.append(engine)
        return DbBasedKVStore(engine)

    try:
        yield create
    finally:
        for engine in reversed(engines):
            await engine.dispose()
        test_logger.info("Disposed %s test-owned revert database engines", len(engines))


@pytest.fixture
def isolated_tenant_plane(monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate lazy tenant assembly when a test switches AgentServer editions."""
    from jiuwenswarm.enterprise import plane
    from jiuwenswarm.enterprise.tenant.tenant_agent_pool import TenantAgentPool

    monkeypatch.setattr(plane, "_PLANE", None)
    monkeypatch.setattr(plane, "_BUILD_ATTEMPTED", False)
    monkeypatch.setattr(TenantAgentPool, "_instance", None)


def _reset_workspace_quota_process_cache() -> None:
    """Drop process-wide quota policy, grant, and usage caches."""
    from jiuwenswarm.enterprise.capabilities.workspace import quota as quota_mod

    quota_mod.clear_used_bytes_cache()
    quota_mod._DB_POLICIES = []
    quota_mod._DB_GRANTS = []
    quota_mod._DB_LOADED = False
    quota_mod._DB_LOADED_AT = 0.0


@pytest.fixture(autouse=True)
def isolate_workspace_quota_process_cache() -> Iterator[None]:
    """Prevent quota cache leftovers from blocking later enterprise file writes.

    Policy reload keeps a 60s TTL. A previous test that called
    ``set_db_policy_cache`` with a zero-limit row would otherwise make
    later uploads fail with ``WORKSPACE_QUOTA_EXCEEDED``.
    """
    _reset_workspace_quota_process_cache()
    yield
    _reset_workspace_quota_process_cache()


@pytest.fixture
def ttse_plugin_source(tmp_path: Path) -> Path:
    """Copy the versioned contract fixture without requiring local plugin assets."""
    source = Path(__file__).resolve().parents[1] / "fixtures/ttse_plugin"
    return Path(shutil.copytree(source, tmp_path / "ttse-source"))


_REAL_GET_CONFIG_FILE = _paths.get_config_file
_REAL_GET_AGENT_WORKSPACE_DIR = _paths.get_agent_workspace_dir

# Must match the stubs used in test_external_memory_{builder,config}.py
_STUB_CONFIG = Path("/tmp/test_config.yaml")
_STUB_WORKSPACE = Path("/tmp/test_workspace")

_EXTERNAL_MEMORY_BASENAMES = frozenset(
    {
        "test_external_memory_builder.py",
        "test_external_memory_config.py",
    }
)


@pytest.fixture(autouse=True)
def _isolate_user_workspace(tmp_path_factory):
    """Keep data written by unit tests (sessions, etc.) out of the real ~/.jiuwenswarm."""
    from jiuwenswarm.server.runtime.session import session_metadata

    # Own MonkeyPatch: this teardown then runs after the test's monkeypatch is undone,
    # so the drain below uses the real queue/clock instead of a test's stubs.
    flush_pending_writes = session_metadata.flush_pending_writes
    with pytest.MonkeyPatch.context() as mp:
        data = tmp_path_factory.mktemp("unit_workspace") / ".jiuwenswarm"
        config_dir = data / "config"
        config_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(
            Path(__file__).resolve().parents[2] / "jiuwenswarm/resources/config.yaml",
            config_dir / "config.yaml",
        )
        # 路径解析真身在 paths（utils 为门面再导出）：隔离其缓存全局
        mp.setattr(_paths, "_workspace_base_dir", data)
        mp.setattr(_paths, "_initialized", False)
        for name in ("_config_dir", "_workspace_dir", "_root_dir"):
            mp.setattr(_paths, name, None)
        mp.setenv("JIUWENSWARM_CONFIG_DIR", str(config_dir))
        # A Gateway operation can resolve either package's cached config path.
        for name in ("agent_gateway.common.config", "jiuwenswarm.common.config"):
            module = sys.modules.get(name)
            if module:
                for attr in ("CONFIG_YAML_PATH", "_CONFIG_YAML_PATH"):
                    if hasattr(module, attr):
                        mp.setattr(module, attr, config_dir / "config.yaml")
        # Subprocesses spawned by tests resolve the workspace from the environment.
        mp.setenv("JIUWENSWARM_DATA_DIR", str(data))
        yield
        # Metadata is written by a background thread; drain it before the patch is undone.
        flush_pending_writes()


@pytest.fixture
def allow_macos_pytest_temp_sources(monkeypatch):
    """让使用 /private/var 临时目录的测试显式绕过内置 /var 黑名单。"""
    if sys.platform != "darwin":
        return

    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

    get_roots = SkillManager._get_import_local_forbidden_roots

    def _get_test_forbidden_roots() -> list[Path]:
        return [root for root in get_roots() if root != Path("/var")]

    monkeypatch.setattr(
        SkillManager,
        "_get_import_local_forbidden_roots",
        staticmethod(_get_test_forbidden_roots),
    )


@pytest.fixture(autouse=True)
def _offline_hot_lists(request, monkeypatch):
    """Topic Starter generations in unit tests never reach Weibo or Baidu: both lists read as down."""
    if not os.path.basename(str(request.node.path)).startswith("test_topic_"):
        return
    from jiuwenswarm.agents.harness.common.recommendation import topic_news as topic_hot_list

    async def unreachable(_url, _timeout, _headers):
        raise ConnectionError("hot lists are not reachable from unit tests")

    monkeypatch.setattr(topic_hot_list, "fetch_feed_text", unreachable)


def _stub_get_config_file() -> Path:
    return _STUB_CONFIG


def _stub_get_agent_workspace_dir() -> Path:
    return _STUB_WORKSPACE


def _is_external_memory_patched_module(node_path) -> bool:
    base = os.path.basename(str(node_path or ""))
    return base in _EXTERNAL_MEMORY_BASENAMES


def _ensure_agent_checkpointer() -> None:
    """Put back a checkpointer that implements the agent and team hooks.

    ``CheckpointerFactory`` is process-wide. A test can leave its default as a
    bare ``object()``. The next session then dies in ``pre_run`` with
    ``'object' object has no attribute 'pre_agent_execute'`` or
    ``'pre_agent_team_execute'``, and ``Runner.release`` fails the same way on
    ``release``.
    """
    from openjiuwen.core.session.checkpointer import CheckpointerFactory
    from openjiuwen.core.session.checkpointer.inmemory import InMemoryCheckpointer

    try:
        current = CheckpointerFactory.get_checkpointer()
    except Exception:
        current = None
    if current is not None and all(
        hasattr(current, name)
        for name in ("pre_agent_execute", "pre_agent_team_execute", "release")
    ):
        return
    CheckpointerFactory.set_default_checkpointer(InMemoryCheckpointer())


def _close_leftover_persistent_checkpointer(_checkpointer) -> None:
    """Dispose a process-owned persistent checkpointer a test left initialized.

    Its SQLite pool keeps aiosqlite worker threads bound to the test's event
    loop. After that loop closes, a pending worker future raises
    ``RuntimeError: Event loop is closed`` in the worker thread, which a later
    test surfaces as ``PytestUnhandledThreadExceptionWarning``.
    """
    if not _checkpointer._PERSISTENT_CHECKPOINTER_READY and _checkpointer._shared_engine is None:
        return
    from openjiuwen.core.session.checkpointer import CheckpointerFactory

    if _checkpointer._shared_checkpointer is not None:
        CheckpointerFactory.set_default_checkpointer(_checkpointer._shared_checkpointer)
    try:
        asyncio.run(_checkpointer.close_persistent_checkpointer())
    except Exception:  # noqa: BLE001 - best-effort cleanup must not fail the test teardown
        pass


@pytest.fixture(autouse=True)
def _restore_inmemory_checkpointer():
    from jiuwenswarm.runtime import checkpointer as _checkpointer

    _ensure_agent_checkpointer()
    yield
    _close_leftover_persistent_checkpointer(_checkpointer)
    _ensure_agent_checkpointer()


@pytest.fixture(autouse=True)
def _ensure_open_process_kernel():
    """xdist 同 worker 上若有用例关掉全局 process_kernel，后续 session_paths/canonical_path 会连环 Kernel is closed。

    与 checkpointer 隔离同理：每个用例开始前若发现已关闭则换一个新的 ResourceKernel。
    """
    from jiuwenswarm.runtime import kernel as kernel_module

    if getattr(kernel_module._PROCESS_KERNEL, "_closed", False):
        kernel_module._PROCESS_KERNEL = kernel_module.ResourceKernel()
    yield


def pytest_runtest_setup(item) -> None:
    path = getattr(item, "path", None) or getattr(item, "fspath", None)
    p = str(path) if path is not None else ""
    if _is_external_memory_patched_module(p):
        _paths.get_config_file = _stub_get_config_file
        _paths.get_agent_workspace_dir = _stub_get_agent_workspace_dir
    else:
        _paths.get_config_file = _REAL_GET_CONFIG_FILE
        _paths.get_agent_workspace_dir = _REAL_GET_AGENT_WORKSPACE_DIR


# pytest-html 4.x only counts outcomes for rows that stay in the report.
# We omit passed detail rows (keeps the HTML small) but restore the Passed
# total in pytest_html_results_summary so the summary checkboxes stay accurate.
_OMITTED_HTML_OUTCOMES = {"passed": 0, "xpassed": 0}


@pytest.hookimpl(optionalhook=True)
def pytest_html_results_table_row(report, cells) -> None:
    """Omit passed rows from pytest-html so large CI reports stay openable."""
    if not report.passed:
        return
    if report.when == "call":
        key = "xpassed" if hasattr(report, "wasxfail") else "passed"
        _OMITTED_HTML_OUTCOMES[key] += 1
    del cells[:]


@pytest.hookimpl(optionalhook=True)
def pytest_html_results_table_html(report, data) -> None:
    """Drop captured log bodies for passed tests (main contributor to HTML size)."""
    if report.passed:
        del data[:]


@pytest.hookimpl(optionalhook=True)
def pytest_html_results_summary(prefix, summary, postfix, session) -> None:
    """Put omitted Passed/XPassed counts back into the summary filter totals."""
    report_data = None
    for plugin in session.config.pluginmanager.get_plugins():
        candidate = getattr(plugin, "_report", None)
        if candidate is not None and hasattr(candidate, "outcomes"):
            report_data = candidate
            break
    if report_data is None:
        return
    for key, count in _OMITTED_HTML_OUTCOMES.items():
        if count:
            report_data.outcomes[key]["value"] += count


@pytest.fixture(scope="session")
def event_loop_policy(
    event_loop_policy: asyncio.AbstractEventLoopPolicy,
) -> Iterator[asyncio.AbstractEventLoopPolicy]:
    """Prevent implicit loop creation before pytest-asyncio enters its runner."""
    if sys.version_info >= (3, 14):
        yield event_loop_policy
        return

    # pytest-asyncio looks up the current loop before installing its runner.
    # On older Python versions, a fresh policy may create an unowned loop on
    # that lookup. Explicitly start with no current loop in an isolated policy.
    policy = asyncio.DefaultEventLoopPolicy()
    policy.set_event_loop(None)
    asyncio.set_event_loop_policy(policy)
    try:
        yield policy
    finally:
        asyncio.set_event_loop_policy(event_loop_policy)

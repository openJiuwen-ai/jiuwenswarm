# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for the AGENT_EXTRA_RAILS non-invasive rail extension.

Covers: env opt-in semantics (unset = no-op, no enterprise gate), list and
single-object factory forms, per-module failure isolation, missing
register_rails() handling, and the no-cache reload semantics (rails are
per-session instances, so every invocation re-runs the factories).
"""

from __future__ import annotations

import importlib.util
import logging
import pathlib
import sys

import pytest

from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter


class _FakeRail:
    def __init__(self, name: str) -> None:
        self.name = name


def _write_module(
    root: pathlib.Path,
    name: str,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
) -> str:
    """Materialize a module file under root (sys.path prepended) and return
    its import path. The import itself is left to the loader — tests
    exercise the production import path, including import-time failures."""
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{name}.py").write_text(body, encoding="utf-8")
    monkeypatch.syspath_prepend(str(root))
    return name


@pytest.fixture
def module_root(tmp_path: pathlib.Path) -> pathlib.Path:
    return tmp_path / "extra_rail_modules"


def test_unset_env_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_EXTRA_RAILS", raising=False)
    assert JiuWenSwarmDeepAdapter._load_extra_rails_from_env() == []


def test_blank_env_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_EXTRA_RAILS", "   ")
    assert JiuWenSwarmDeepAdapter._load_extra_rails_from_env() == []


def test_loads_rails_from_registered_module(
    monkeypatch: pytest.MonkeyPatch, module_root: pathlib.Path
) -> None:
    name = _write_module(
        module_root,
        "extra_rails_ok",
        monkeypatch,
        '''
class _Rail:
    def __init__(self, name):
        self.name = name


def register_rails():
    return [_Rail("rail_a"), _Rail("rail_b")]
''',
    )
    monkeypatch.setenv("AGENT_EXTRA_RAILS", name)
    rails = JiuWenSwarmDeepAdapter._load_extra_rails_from_env()
    assert [rail.name for rail in rails] == ["rail_a", "rail_b"]


def test_single_object_factory_form_is_accepted(
    monkeypatch: pytest.MonkeyPatch, module_root: pathlib.Path
) -> None:
    name = _write_module(
        module_root,
        "extra_rails_single",
        monkeypatch,
        '''
class _Rail:
    def __init__(self, name: str) -> None:
        self.name = name


def register_rails():
    return _Rail("solo_rail")
''',
    )
    monkeypatch.setenv("AGENT_EXTRA_RAILS", name)
    rails = JiuWenSwarmDeepAdapter._load_extra_rails_from_env()
    # 回归锁：单对象形态曾被日志行 len(rails or []) 误抛 TypeError 整体跳过。
    assert len(rails) == 1 and rails[0].name == "solo_rail"


def test_failing_module_is_skipped_and_rest_loaded(
    monkeypatch: pytest.MonkeyPatch, module_root: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    bad = _write_module(
        module_root,
        "extra_rails_raises",
        monkeypatch,
        '''
raise RuntimeError("boom at import")
''',
    )
    good = _write_module(
        module_root,
        "extra_rails_good",
        monkeypatch,
        '''
class _Rail:
    def __init__(self, name: str) -> None:
        self.name = name


def register_rails():
    return _Rail("good_rail")
''',
    )
    monkeypatch.setenv("AGENT_EXTRA_RAILS", f"{bad};{good}")
    with caplog.at_level(logging.WARNING):
        rails = JiuWenSwarmDeepAdapter._load_extra_rails_from_env()
    # 逐模块失败隔离：坏模块跳过，好模块照常装载。
    assert [rail.name for rail in rails] == ["good_rail"]
    assert any("extra_rails_raises" in record.message for record in caplog.records)


def test_missing_register_rails_is_skipped(
    monkeypatch: pytest.MonkeyPatch, module_root: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    name = _write_module(
        module_root,
        "extra_rails_no_register",
        monkeypatch,
        '''
VALUE = 1
''',
    )
    monkeypatch.setenv("AGENT_EXTRA_RAILS", name)
    with caplog.at_level(logging.WARNING):
        rails = JiuWenSwarmDeepAdapter._load_extra_rails_from_env()
    assert rails == []
    assert any("register_rails" in record.message for record in caplog.records)


def test_rails_reload_per_call_no_cache(
    monkeypatch: pytest.MonkeyPatch, module_root: pathlib.Path
) -> None:
    body = '''
CALLS = 0


class _Rail:
    pass


def register_rails():
    global CALLS
    CALLS += 1
    return _Rail()
'''
    name = _write_module(module_root, "extra_rails_counted", monkeypatch, body)
    monkeypatch.setenv("AGENT_EXTRA_RAILS", name)
    for _ in range(2):
        JiuWenSwarmDeepAdapter._load_extra_rails_from_env()
    module = sys.modules[name]
    # rails 挂进会话级适配器、不进进程共享注册表：每次调用重跑工厂（无缓存语义）。
    assert module.CALLS == 2


def test_whitespace_entries_are_ignored(
    monkeypatch: pytest.MonkeyPatch, module_root: pathlib.Path
) -> None:
    name = _write_module(
        module_root,
        "extra_rails_ws",
        monkeypatch,
        '''
class _Rail:
    pass


def register_rails():
    return _Rail()
''',
    )
    monkeypatch.setenv("AGENT_EXTRA_RAILS", f"  ; {name} ;  ;")
    rails = JiuWenSwarmDeepAdapter._load_extra_rails_from_env()
    assert len(rails) == 1

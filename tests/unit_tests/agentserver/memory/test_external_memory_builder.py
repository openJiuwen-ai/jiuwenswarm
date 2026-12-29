# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for external_memory_builder.

Covers the dispatch table in build_external_memory_rail() by stubbing the
agent-core provider / rail classes via sys.modules before import.
"""

import logging
import sys
from pathlib import Path
from types import ModuleType

import pytest

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Stub agent-core modules so builder's deferred imports succeed
# ---------------------------------------------------------------------------

class _FakeRail:
    last_args = None

    def __init__(self, provider, *, user_id="__default__", scope_id="__default__",
                 session_id="__default__"):
        _FakeRail.last_args = {
            "provider": provider,
            "user_id": user_id,
            "scope_id": scope_id,
            "session_id": session_id,
        }
        self.provider = provider


class _FakeOpenjiuwenProvider:
    last_init_kwargs = None

    def __init__(self, config=None, **kwargs):
        _FakeOpenjiuwenProvider.last_init_kwargs = {"config": config, **kwargs}
        self._config = config

    @staticmethod
    def is_available() -> bool:
        return True


class _FakeMem0Provider:
    last_init_kwargs = None
    available = True

    def __init__(self, *, api_key="", user_id="", agent_id="", rerank=False):
        _FakeMem0Provider.last_init_kwargs = {
            "api_key": api_key, "user_id": user_id,
            "agent_id": agent_id, "rerank": rerank,
        }
        self._api_key = api_key

    @staticmethod
    def is_available() -> bool:
        return _FakeMem0Provider.available


class _FakeVikingProvider:
    last_init_kwargs = None
    available = True

    def __init__(self, *, endpoint="", api_key="", account="", user=""):
        _FakeVikingProvider.last_init_kwargs = {
            "endpoint": endpoint, "api_key": api_key,
            "account": account, "user": user,
        }
        self._endpoint = endpoint

    @staticmethod
    def is_available() -> bool:
        return _FakeVikingProvider.available


class _FakeLakeBaseProvider:
    last_init_kwargs = None
    available = True

    def __init__(self, *, api_key="", base_url="", base_id="", database_id="", timeout=60.0):
        _FakeLakeBaseProvider.last_init_kwargs = {
            "api_key": api_key, "base_url": base_url,
            "base_id": base_id, "database_id": database_id,
            "timeout": timeout,
        }
        self._api_key = api_key

    @staticmethod
    def is_available() -> bool:
        return _FakeLakeBaseProvider.available


def _ensure_module(name: str) -> ModuleType:
    mod = sys.modules.get(name)
    if mod is None:
        mod = ModuleType(name)
        sys.modules[name] = mod
    return mod


def _install_agent_core_stubs():
    for pkg in [
        "openjiuwen",
        "openjiuwen.core",
        "openjiuwen.core.memory",
        "openjiuwen.core.memory.external",
        "openjiuwen.harness",
        "openjiuwen.harness.rails",
    ]:
        _ensure_module(pkg)

    rails_mod = _ensure_module("openjiuwen.harness.rails")
    rails_mod.ExternalMemoryRail = _FakeRail

    rail_mod = _ensure_module("openjiuwen.harness.rails.external_memory_rail")
    rail_mod.ExternalMemoryRail = _FakeRail

    oj_mod = _ensure_module("openjiuwen.core.memory.external.openjiuwen_memory_provider")
    oj_mod.OpenJiuwenMemoryProvider = _FakeOpenjiuwenProvider

    mem0_mod = _ensure_module("openjiuwen.core.memory.external.mem0_provider")
    mem0_mod.Mem0MemoryProvider = _FakeMem0Provider

    vk_mod = _ensure_module("openjiuwen.core.memory.external.openviking_memory_provider")
    vk_mod.OpenVikingMemoryProvider = _FakeVikingProvider

    lb_mod = _ensure_module("openjiuwen.core.memory.external.lakebase_memory_provider")
    lb_mod.LakeBaseMemoryProvider = _FakeLakeBaseProvider


def _install_jiuwenswarm_stubs():
    ruamel = _ensure_module("ruamel")
    ruamel_yaml = _ensure_module("ruamel.yaml")
    ruamel.yaml = ruamel_yaml
    if not hasattr(ruamel_yaml, "YAML"):
        class _YAML:
            def __init__(self, *a, **k):
                pass

            @staticmethod
            def load(*a, **k):
                return {}

            @staticmethod
            def dump(*a, **k):
                pass
        ruamel_yaml.YAML = _YAML

    def _get_config_file():
        return Path("/tmp/test_config.yaml")

    def _get_agent_workspace_dir():
        return Path("/tmp/test_workspace")

    # Load the real jiuwenswarm.utils (do NOT replace it in sys.modules —
    # that leaks str-returning stubs into every later test in the session).
    # Patch only the two attrs we need; the module-scoped autouse fixture
    # in this package's conftest.py restores them after this module's tests
    # finish.
    import jiuwenswarm.common.paths as paths_stub
    paths_stub.get_config_file = _get_config_file
    paths_stub.get_agent_workspace_dir = _get_agent_workspace_dir


# ---------------------------------------------------------------------------
# Save real openjiuwen modules before stubbing, restore after import so
# other test modules can still import openjiuwen subpackages.
# ---------------------------------------------------------------------------
_AGENT_CORE_STUB_MODULES = [
    "openjiuwen",
    "openjiuwen.core",
    "openjiuwen.core.memory",
    "openjiuwen.core.memory.external",
    "openjiuwen.harness",
    "openjiuwen.harness.rails",
    "openjiuwen.harness.rails.external_memory_rail",
    "openjiuwen.core.memory.external.openjiuwen_memory_provider",
    "openjiuwen.core.memory.external.mem0_provider",
    "openjiuwen.core.memory.external.openviking_memory_provider",
    "openjiuwen.core.memory.external.lakebase_memory_provider",
]

_STUB_ATTR_OVERRIDES = [
    ("openjiuwen.harness.rails", "ExternalMemoryRail"),
    ("openjiuwen.harness.rails.external_memory_rail", "ExternalMemoryRail"),
    ("openjiuwen.core.memory.external.openjiuwen_memory_provider", "OpenJiuwenMemoryProvider"),
    ("openjiuwen.core.memory.external.mem0_provider", "Mem0MemoryProvider"),
    ("openjiuwen.core.memory.external.openviking_memory_provider", "OpenVikingMemoryProvider"),
    ("openjiuwen.core.memory.external.lakebase_memory_provider", "LakeBaseMemoryProvider"),
]

_saved_sys_modules: dict = {
    name: sys.modules[name] for name in _AGENT_CORE_STUB_MODULES if name in sys.modules
}

# Save real jiuwenswarm.common.utils callables before patching
import jiuwenswarm.common.paths as _paths_mod
_saved_utils_get_config_file = _paths_mod.get_config_file
_saved_utils_get_agent_workspace_dir = _paths_mod.get_agent_workspace_dir

_install_jiuwenswarm_stubs()
_install_agent_core_stubs()

from jiuwenswarm.agents.harness.common.memory import external_memory_builder as emb  # noqa: E402
from jiuwenswarm.agents.harness.common.memory import external_memory_config as emc  # noqa: E402


# Immediately restore real modules/utils so other test modules can collect.
def _restore_agent_core_modules():
    # Restore saved originals, and remove stubs we created for modules that
    # were not in sys.modules before we started.
    for name in _AGENT_CORE_STUB_MODULES:
        if name in _saved_sys_modules:
            sys.modules[name] = _saved_sys_modules[name]
        elif name in sys.modules and not hasattr(sys.modules[name], "__path__"):
            # Only pop bare ModuleType stubs we created (no __path__ means
            # not a real package).  Leave real modules alone.
            sys.modules.pop(name, None)
    _paths_mod.get_config_file = _saved_utils_get_config_file
    _paths_mod.get_agent_workspace_dir = _saved_utils_get_agent_workspace_dir

_restore_agent_core_modules()

_SENTINEL = object()


@pytest.fixture(autouse=True)
def _isolate_agent_core_stubs():
    """Re-install stubs for this module's tests, restore after."""
    saved_attrs = {}
    for mod_name, attr_name in _STUB_ATTR_OVERRIDES:
        mod = sys.modules.get(mod_name)
        if mod is not None:
            saved_attrs[(mod_name, attr_name)] = getattr(mod, attr_name, _SENTINEL)

    saved_utils_cfg = _paths_mod.get_config_file
    saved_utils_wd = _paths_mod.get_agent_workspace_dir

    _install_agent_core_stubs()
    _install_jiuwenswarm_stubs()
    yield

    for (mod_name, attr_name), val in saved_attrs.items():
        mod = sys.modules.get(mod_name)
        if mod is not None:
            if val is _SENTINEL:
                try:
                    delattr(mod, attr_name)
                except AttributeError:
                    logger.debug("Attribute %s not found on module %s, skipping deletion", attr_name, mod_name)
            else:
                setattr(mod, attr_name, val)
    _paths_mod.get_config_file = saved_utils_cfg
    _paths_mod.get_agent_workspace_dir = saved_utils_wd
    _restore_agent_core_modules()


@pytest.fixture(autouse=True)
def reset_spy_state():
    _FakeRail.last_args = None
    _FakeOpenjiuwenProvider.last_init_kwargs = None
    _FakeMem0Provider.last_init_kwargs = None
    _FakeMem0Provider.available = True
    _FakeVikingProvider.last_init_kwargs = None
    _FakeVikingProvider.available = True
    _FakeLakeBaseProvider.last_init_kwargs = None
    _FakeLakeBaseProvider.available = True
    yield


# ---------------------------------------------------------------------------
# Disabled / empty cases
# ---------------------------------------------------------------------------

def test_empty_provider_returns_none():
    cfg = {"memory": {"engine": "external", "external": {"provider": ""}}}
    assert emb.build_external_memory_rail(cfg) is None


def test_engine_builtin_still_builds_caller_must_gate():
    # Builder looks only at provider name; engine gating is the caller's
    # responsibility via is_external_memory_enabled(). Confirm no short-circuit.
    cfg = {"memory": {"engine": "builtin",
                      "external": {"provider": "mem0", "mem0": {"api_key": "k"}}}}
    assert emb.build_external_memory_rail(cfg) is not None


# ---------------------------------------------------------------------------
# OpenJiuwen branch
# ---------------------------------------------------------------------------

def test_openjiuwen_happy_path(monkeypatch):
    monkeypatch.setattr(
        emc, "get_embed_config",
        lambda: {"api_key": "ek", "base_url": "eb", "model": "em"},
    )
    cfg = {"memory": {"engine": "external", "external": {
        "provider": "openjiuwen",
        "user_id": "alice",
        "scope_id": "proj-a",
        "openjiuwen": {"kv_type": "in_memory"},
    }}}
    assert emb.build_external_memory_rail(cfg) is not None

    init = _FakeOpenjiuwenProvider.last_init_kwargs
    assert isinstance(init["config"], dict)
    assert init["config"]["kv"]["backend"] == "in_memory"
    assert init["config"]["embedding"]["model_name"] == "em"

    rail_args = _FakeRail.last_args
    assert rail_args["user_id"] == "alice"
    assert rail_args["scope_id"] == "proj-a"


def test_session_id_is_forwarded_to_external_memory_rail(monkeypatch):
    monkeypatch.setenv("OPENVIKING_ENDPOINT", "http://viking:1933")
    cfg = {"memory": {"external": {"provider": "openviking", "openviking": {}}}}

    assert emb.build_external_memory_rail(cfg, session_id="session-2472") is not None
    assert _FakeRail.last_args["session_id"] == "session-2472"


# ---------------------------------------------------------------------------
# Mem0 branch
# ---------------------------------------------------------------------------

def test_mem0_yaml_takes_precedence(monkeypatch):
    for var in ("MEM0_API_KEY", "MEM0_USER_ID", "MEM0_AGENT_ID"):
        monkeypatch.delenv(var, raising=False)
    cfg = {"memory": {"engine": "external", "external": {
        "provider": "mem0",
        "mem0": {
            "api_key": "yaml-key",
            "user_id": "yaml-user",
            "agent_id": "yaml-agent",
            "rerank": False,
        },
    }}}
    assert emb.build_external_memory_rail(cfg) is not None
    assert _FakeMem0Provider.last_init_kwargs == {
        "api_key": "yaml-key",
        "user_id": "yaml-user",
        "agent_id": "yaml-agent",
        "rerank": False,
    }


def test_mem0_string_false_rerank_disables_it(monkeypatch):
    for var in ("MEM0_API_KEY", "MEM0_USER_ID", "MEM0_AGENT_ID"):
        monkeypatch.delenv(var, raising=False)
    cfg = {"memory": {"engine": "external", "external": {
        "provider": "mem0",
        "mem0": {"api_key": "k", "rerank": "false"},
    }}}
    assert emb.build_external_memory_rail(cfg) is not None
    assert _FakeMem0Provider.last_init_kwargs["rerank"] is False


def test_mem0_missing_rerank_defaults_true(monkeypatch):
    for var in ("MEM0_API_KEY", "MEM0_USER_ID", "MEM0_AGENT_ID"):
        monkeypatch.delenv(var, raising=False)
    cfg = {"memory": {"engine": "external", "external": {
        "provider": "mem0",
        "mem0": {"api_key": "k"},
    }}}
    assert emb.build_external_memory_rail(cfg) is not None
    assert _FakeMem0Provider.last_init_kwargs["rerank"] is True


def test_mem0_explicit_null_rerank_stays_disabled(monkeypatch):
    for var in ("MEM0_API_KEY", "MEM0_USER_ID", "MEM0_AGENT_ID"):
        monkeypatch.delenv(var, raising=False)
    cfg = {"memory": {"engine": "external", "external": {
        "provider": "mem0",
        "mem0": {"api_key": "k", "rerank": None},
    }}}
    assert emb.build_external_memory_rail(cfg) is not None
    assert _FakeMem0Provider.last_init_kwargs["rerank"] is False


def _fake_jiuwen_provider(monkeypatch):
    from types import ModuleType

    class _FakeJiuwenProvider:
        last_init_kwargs = None

        def __init__(self, **kwargs):
            _FakeJiuwenProvider.last_init_kwargs = kwargs

        def is_available(self):
            return True

    mod = ModuleType("openjiuwen.core.memory.external.jiuwen_memory_provider")
    mod.JiuwenMemoryProvider = _FakeJiuwenProvider
    monkeypatch.setitem(
        sys.modules,
        "openjiuwen.core.memory.external.jiuwen_memory_provider",
        mod,
    )
    return _FakeJiuwenProvider


@pytest.mark.parametrize(("value", "expected"), [(None, False), ("false", False), (True, True)])
def test_jiuwen_infer_turns_parses_legacy_values(monkeypatch, value, expected):
    provider_cls = _fake_jiuwen_provider(monkeypatch)
    cfg = {"memory": {"engine": "external", "external": {
        "provider": "jiuwenmemory",
        "jiuwen": {"infer_turns": value},
    }}}
    assert emb.build_external_memory_rail(cfg) is not None
    assert provider_cls.last_init_kwargs["infer_turns"] is expected


def test_jiuwen_missing_infer_turns_defaults_true(monkeypatch):
    provider_cls = _fake_jiuwen_provider(monkeypatch)
    cfg = {"memory": {"engine": "external", "external": {
        "provider": "jiuwenmemory",
        "jiuwen": {},
    }}}
    assert emb.build_external_memory_rail(cfg) is not None
    assert provider_cls.last_init_kwargs["infer_turns"] is True


def test_mem0_env_fallback_when_yaml_empty(monkeypatch):
    monkeypatch.setenv("MEM0_API_KEY", "env-key")
    monkeypatch.setenv("MEM0_USER_ID", "env-user")
    monkeypatch.setenv("MEM0_AGENT_ID", "env-agent")
    cfg = {"memory": {"external": {"provider": "mem0", "mem0": {}}}}
    assert emb.build_external_memory_rail(cfg) is not None
    init = _FakeMem0Provider.last_init_kwargs
    assert init["api_key"] == "env-key"
    assert init["user_id"] == "env-user"
    assert init["agent_id"] == "env-agent"


def test_mem0_unavailable_returns_none(monkeypatch):
    monkeypatch.delenv("MEM0_API_KEY", raising=False)
    _FakeMem0Provider.available = False
    cfg = {"memory": {"external": {"provider": "mem0", "mem0": {"api_key": "k"}}}}
    assert emb.build_external_memory_rail(cfg) is None


# ---------------------------------------------------------------------------
# OpenViking branch
# ---------------------------------------------------------------------------

def test_openviking_yaml_config(monkeypatch):
    monkeypatch.delenv("OPENVIKING_ENDPOINT", raising=False)
    monkeypatch.delenv("OPENVIKING_API_KEY", raising=False)
    cfg = {"memory": {"external": {
        "provider": "openviking",
        "openviking": {
            "endpoint": "http://viking:1933",
            "api_key": "vk-key",
            "account": "acct",
            "user": "u1",
        },
    }}}
    assert emb.build_external_memory_rail(cfg) is not None
    assert _FakeVikingProvider.last_init_kwargs == {
        "endpoint": "http://viking:1933",
        "api_key": "vk-key",
        "account": "acct",
        "user": "u1",
    }


def test_openviking_env_fallback(monkeypatch):
    monkeypatch.setenv("OPENVIKING_ENDPOINT", "http://env:9000")
    cfg = {"memory": {"external": {"provider": "openviking", "openviking": {}}}}
    assert emb.build_external_memory_rail(cfg) is not None
    assert _FakeVikingProvider.last_init_kwargs["endpoint"] == "http://env:9000"


def test_openviking_unavailable_returns_none(monkeypatch):
    _FakeVikingProvider.available = False
    monkeypatch.delenv("OPENVIKING_ENDPOINT", raising=False)
    cfg = {"memory": {"external": {"provider": "openviking", "openviking": {}}}}
    assert emb.build_external_memory_rail(cfg) is None


# ---------------------------------------------------------------------------
# LakeBase branch
# ---------------------------------------------------------------------------

def test_lakebase_yaml_config(monkeypatch):
    monkeypatch.delenv("LAKEBASE_API_KEY", raising=False)
    monkeypatch.delenv("LAKEBASE_API_URL", raising=False)
    monkeypatch.delenv("LAKEBASE_MEM_BASE_ID", raising=False)
    monkeypatch.delenv("LAKEBASE_DATABASE_ID", raising=False)
    cfg = {"memory": {"external": {
        "provider": "lakebase",
        "lakebase": {
            "api_key": "lb-key",
            "base_url": "http://lakebase:9090/api/v1",
            "base_id": "mem_custom",
            "database_id": "db_test",
            "timeout": 30.0,
        },
    }}}
    assert emb.build_external_memory_rail(cfg) is not None
    assert _FakeLakeBaseProvider.last_init_kwargs == {
        "api_key": "lb-key",
        "base_url": "http://lakebase:9090/api/v1",
        "base_id": "mem_custom",
        "database_id": "db_test",
        "timeout": 30.0,
    }


def test_lakebase_env_fallback_when_yaml_empty(monkeypatch):
    monkeypatch.setenv("LAKEBASE_API_KEY", "env-lb-key")
    monkeypatch.setenv("LAKEBASE_API_URL", "http://env-lb:7070/api/v1")
    monkeypatch.setenv("LAKEBASE_MEM_BASE_ID", "env_base")
    monkeypatch.setenv("LAKEBASE_DATABASE_ID", "env_db")
    cfg = {"memory": {"external": {"provider": "lakebase", "lakebase": {}}}}
    assert emb.build_external_memory_rail(cfg) is not None
    init = _FakeLakeBaseProvider.last_init_kwargs
    assert init["api_key"] == "env-lb-key"
    assert init["base_url"] == "http://env-lb:7070/api/v1"
    assert init["base_id"] == "env_base"
    assert init["database_id"] == "env_db"


def test_lakebase_defaults_when_no_config(monkeypatch):
    monkeypatch.setenv("LAKEBASE_API_KEY", "lb-key")
    monkeypatch.delenv("LAKEBASE_API_URL", raising=False)
    monkeypatch.delenv("LAKEBASE_MEM_BASE_ID", raising=False)
    monkeypatch.delenv("LAKEBASE_DATABASE_ID", raising=False)
    cfg = {"memory": {"external": {"provider": "lakebase", "lakebase": {}}}}
    assert emb.build_external_memory_rail(cfg) is not None
    init = _FakeLakeBaseProvider.last_init_kwargs
    assert init["api_key"] == "lb-key"
    assert init["base_url"] == "http://localhost:8080/api/v1"
    assert init["base_id"] == "mem_default"
    assert init["database_id"] == "db_agent_memory"


def test_lakebase_no_api_key_returns_none(monkeypatch):
    monkeypatch.delenv("LAKEBASE_API_KEY", raising=False)
    monkeypatch.delenv("LAKEBASE_API_URL", raising=False)
    monkeypatch.delenv("LAKEBASE_MEM_BASE_ID", raising=False)
    monkeypatch.delenv("LAKEBASE_DATABASE_ID", raising=False)
    cfg = {"memory": {"external": {"provider": "lakebase", "lakebase": {}}}}
    assert emb.build_external_memory_rail(cfg) is None


def test_lakebase_unavailable_returns_none(monkeypatch):
    _FakeLakeBaseProvider.available = False
    monkeypatch.delenv("LAKEBASE_API_KEY", raising=False)
    cfg = {"memory": {"external": {
        "provider": "lakebase",
        "lakebase": {"api_key": "lb-key"},
    }}}
    assert emb.build_external_memory_rail(cfg) is None


def test_lakebase_partial_yaml_env_blend(monkeypatch):
    """YAML values take precedence; env vars fill only the missing ones."""
    monkeypatch.setenv("LAKEBASE_API_URL", "http://env-lb:7070/api/v1")
    monkeypatch.setenv("LAKEBASE_MEM_BASE_ID", "env_base")
    cfg = {"memory": {"external": {
        "provider": "lakebase",
        "lakebase": {
            "api_key": "yaml-key",
            "base_url": "http://yaml-lb:9090/api/v1",
        },
    }}}
    assert emb.build_external_memory_rail(cfg) is not None
    init = _FakeLakeBaseProvider.last_init_kwargs
    assert init["api_key"] == "yaml-key"
    assert init["base_url"] == "http://yaml-lb:9090/api/v1"  # YAML wins
    assert init["base_id"] == "env_base"                     # env fills
    assert init["database_id"] == "db_agent_memory"                 # default fills


# ---------------------------------------------------------------------------
# Plugin branch (discovery not yet implemented)
# ---------------------------------------------------------------------------

def test_plugin_unavailable_returns_none():
    cfg = {"memory": {"external": {"provider": "honcho"}}}
    assert emb.build_external_memory_rail(cfg) is None


# ---------------------------------------------------------------------------
# Failure handling — graceful degradation
# ---------------------------------------------------------------------------

def test_provider_raises_returns_none(monkeypatch):
    def _boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(_FakeMem0Provider, "__init__", _boom)
    cfg = {"memory": {"external": {"provider": "mem0", "mem0": {"api_key": "k"}}}}
    assert emb.build_external_memory_rail(cfg) is None


def test_rail_construction_failure_returns_none(monkeypatch):
    def _boom(*a, **k):
        raise RuntimeError("rail boom")
    rails_mod = sys.modules["openjiuwen.harness.rails"]
    monkeypatch.setattr(rails_mod.ExternalMemoryRail, "__init__", _boom)
    cfg = {"memory": {"external": {"provider": "mem0", "mem0": {"api_key": "k"}}}}
    assert emb.build_external_memory_rail(cfg) is None


def test_rail_import_failure_returns_none():
    orig_rails = sys.modules.get("openjiuwen.harness.rails")
    orig_rail_mod = sys.modules.get("openjiuwen.harness.rails.external_memory_rail")
    try:
        broken_rails = ModuleType("openjiuwen.harness.rails")
        sys.modules["openjiuwen.harness.rails"] = broken_rails
        broken_rail_mod = ModuleType("openjiuwen.harness.rails.external_memory_rail")
        sys.modules["openjiuwen.harness.rails.external_memory_rail"] = broken_rail_mod
        cfg = {"memory": {"external": {"provider": "mem0", "mem0": {"api_key": "k"}}}}
        assert emb.build_external_memory_rail(cfg) is None
    finally:
        if orig_rails is not None:
            sys.modules["openjiuwen.harness.rails"] = orig_rails
        else:
            sys.modules.pop("openjiuwen.harness.rails", None)
        if orig_rail_mod is not None:
            sys.modules["openjiuwen.harness.rails.external_memory_rail"] = orig_rail_mod
        else:
            sys.modules.pop("openjiuwen.harness.rails.external_memory_rail", None)


# ---------------------------------------------------------------------------
# Plugin config passthrough (atomgit 2026-11-18 P2 continuation)
# ---------------------------------------------------------------------------

def test_external_config_carries_plugins_section():
    from jiuwenswarm.agents.harness.common.memory.external_memory_config import (
        get_external_memory_config,
    )
    cfg = {"memory": {"external": {"provider": "honcho",
                                   "plugins": {"honcho": {"threshold": 0.7}}}}}
    ext = get_external_memory_config(cfg)
    assert ext["plugins"]["honcho"]["threshold"] == 0.7
    assert get_external_memory_config({})["plugins"] == {}


def test_plugin_provider_config_passthrough(monkeypatch):
    """P2 回归：插件工厂必须收到「身份打底＋plugins.<name> 覆盖」的 config，
    而非生产路径旧行为的恒 {}。修复前：merged 缺字段/恒空=红。"""
    from jiuwenswarm.agents.harness.common.memory import plugin_discovery as pd

    seen = {}

    def _fake(name, config=None, allowed_plugins=None):
        seen.update(name=name, config=config, allowed=allowed_plugins)
        return "provider-sentinel"

    monkeypatch.setattr(pd, "load_memory_plugin", _fake)
    got = emb._load_plugin_provider(
        "honcho", ["honcho"],
        {"threshold": 0.7}, {"user_id": "u-1", "scope_id": "s-1"})
    assert got == "provider-sentinel"
    assert seen["config"] == {"user_id": "u-1", "scope_id": "s-1", "threshold": 0.7}
    assert seen["allowed"] == ["honcho"]


def test_external_http_keeps_text_tools_and_delegates_only_media(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    from jiuwen_memory_adapter.jiuwenswarm import agent_memory_provider as adapter

    text_provider = _fake_jiuwen_provider(monkeypatch)
    text_initialize = AsyncMock()
    text_tool = AsyncMock(return_value="text-result")
    text_shutdown = AsyncMock()
    monkeypatch.setattr(text_provider, "initialize", text_initialize, raising=False)
    monkeypatch.setattr(text_provider, "handle_tool_call", text_tool, raising=False)
    monkeypatch.setattr(text_provider, "shutdown", text_shutdown, raising=False)
    monkeypatch.setattr(text_provider, "get_tool_schemas", lambda self: [
        {"name": "mem2_search"}, {"name": "mem2_add"},
    ], raising=False)

    class Media:
        def __init__(self, **kwargs):
            self.options = kwargs
            self.initialize = AsyncMock()
            self.handle_tool_call = AsyncMock(return_value="media-result")
            self.shutdown = AsyncMock()

        def get_tool_schemas(self):
            return [{"name": "agent_memory_image_submit"},
                    {"name": "agent_memory_search"},
                    {"name": "agent_memory_audio_submit"},
                    {"name": "agent_memory_video_submit"}]

    monkeypatch.setattr(adapter, "AgentMemoryMemoryProvider", Media)
    provider = emb._build_jiuwen_http_provider(
        base_url="http://memory.test", api_key="test-key", tenant_id="tenant", user_id="initial",
        identity_org="org", identity_user="user", read_timeout=45, write_timeout=240,
        infer_turns=False, save_assistant_turns=True,
    )
    assert text_provider.last_init_kwargs["infer_turns"] is False
    assert text_provider.last_init_kwargs["save_assistant_turns"] is True
    assert text_provider.last_init_kwargs["read_timeout"] == 45
    assert text_provider.last_init_kwargs["write_timeout"] == 240
    assert {s["name"] for s in provider.get_tool_schemas()} == {
        "mem2_search", "mem2_add", "agent_memory_image_submit",
        "agent_memory_audio_submit", "agent_memory_video_submit",
    }

    async def run():
        await provider.initialize(user_id="conversation", scope_id="ignored")
        assert await provider.handle_tool_call("mem2_add", {"content": "fact"}) == "text-result"
        assert await provider.handle_tool_call(
            "agent_memory_image_submit", {"uri": "file:///a.png"},
        ) == "media-result"
        await provider.shutdown()

    asyncio.run(run())
    text_initialize.assert_awaited_once_with(user_id="conversation", scope_id="ignored")
    provider._media.initialize.assert_awaited_once_with(
        agent_id="tenant", user_id="conversation", session_id="conversation",
        register_experience_jobs=False,
    )
    text_tool.assert_awaited_once_with("mem2_add", {"content": "fact"})
    provider._media.handle_tool_call.assert_awaited_once_with(
        "agent_memory_image_submit", {"uri": "file:///a.png"},
    )
    provider._media.shutdown.assert_awaited_once()
    text_shutdown.assert_awaited_once()

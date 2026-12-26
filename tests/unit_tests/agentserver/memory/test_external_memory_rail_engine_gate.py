# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""ExternalMemoryRail mounts whenever the memory engine policy allows it.

Regression guard for #8163 / #8173: the rail used to be gated on
``not supported_memory_session({"mode": mode})``, which is always false for
agent sessions — exactly the mode where ``memory.engine=external`` is expected
to take over. The rail was therefore built and logged at startup but never
mounted on the session agent, so the external provider never saw a request.

The code adapter keeps its own explicit no-op override (external Work memory
is outside the Coding memory route); it is deliberately not exercised here.
"""

from __future__ import annotations

import asyncio

import pytest

from jiuwenswarm.server.runtime.agent_adapter import interface_deep as interface_deep_module


def _config(engine: str, provider: str = "hindsight") -> dict:
    return {"memory": {"engine": engine, "external": {"provider": provider}}}


class _FakeInstance:
    def __init__(self):
        self.registered = []
        self.unregistered = []

    async def register_rail(self, rail):
        self.registered.append(rail)

    async def unregister_rail(self, rail):
        self.unregistered.append(rail)


def _make_adapter(instance=None):
    adapter = object.__new__(interface_deep_module.JiuWenSwarmDeepAdapter)
    adapter._external_memory_rail = None
    adapter._external_memory_rail_registered = False
    adapter._external_memory_session_finalized = True
    adapter._instance = instance if instance is not None else _FakeInstance()
    adapter._eternal_conversation_enabled = False
    return adapter


def _install(adapter, monkeypatch, config, rail):
    monkeypatch.setattr(interface_deep_module, "get_config", lambda: config)
    monkeypatch.setattr(adapter, "_build_external_memory_rail", lambda: rail)

    async def _noop_finalize(*_args, **_kwargs):
        return None

    monkeypatch.setattr(adapter, "_finalize_external_memory_session", _noop_finalize)


@pytest.mark.parametrize("mode", ["agent", "team"])
def test_external_rail_mounts_regardless_of_request_mode(mode, monkeypatch):
    rail = object()
    adapter = _make_adapter()
    _install(adapter, monkeypatch, _config("external"), rail)

    asyncio.run(adapter._handle_external_memory_rail_by_config(mode))

    assert adapter._instance.registered == [rail]
    assert adapter._external_memory_rail is rail
    assert adapter._external_memory_rail_registered is True


def test_external_rail_not_mounted_for_default_builtin_engine(monkeypatch):
    adapter = _make_adapter()
    built = []

    def _build():
        built.append(True)
        return object()

    monkeypatch.setattr(interface_deep_module, "get_config", lambda: _config("builtin"))
    monkeypatch.setattr(adapter, "_build_external_memory_rail", _build)

    asyncio.run(adapter._handle_external_memory_rail_by_config("agent"))

    assert built == []
    assert adapter._instance.registered == []
    assert adapter._external_memory_rail is None


def test_external_rail_not_mounted_without_provider(monkeypatch):
    adapter = _make_adapter()
    _install(adapter, monkeypatch, _config("external", provider=""), object())

    asyncio.run(adapter._handle_external_memory_rail_by_config("agent"))

    assert adapter._instance.registered == []
    assert adapter._external_memory_rail is None


def test_external_rail_unmounts_after_engine_switch_back_to_builtin(monkeypatch):
    rail = object()
    adapter = _make_adapter()
    config = _config("external")
    _install(adapter, monkeypatch, config, rail)

    asyncio.run(adapter._handle_external_memory_rail_by_config("agent"))
    assert adapter._external_memory_rail_registered is True

    config["memory"]["engine"] = "builtin"
    asyncio.run(adapter._handle_external_memory_rail_by_config("agent"))

    assert adapter._instance.unregistered == [rail]
    assert adapter._external_memory_rail is None
    assert adapter._external_memory_rail_registered is False


def test_external_rail_skipped_for_eternal_conversation(monkeypatch):
    adapter = _make_adapter()
    adapter._eternal_conversation_enabled = True
    _install(adapter, monkeypatch, _config("external"), object())

    asyncio.run(adapter._handle_external_memory_rail_by_config("agent"))

    assert adapter._instance.registered == []
    assert adapter._external_memory_rail is None

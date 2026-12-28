# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Minimal installed-package checks for method calls and session binding."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest
from openjiuwen.core.events import Event, SessionContext

from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types.server_run_command import CommandOrigin
from jiuwenswarm.server.runtime.commands.run_command_events import dispatch_server_run_command
from .management.support import write_package

CALLER = '''class Caller:
    def register(self, registrar):
        registrar.register_event_handler("test.request", self.invoke, {}, "user")
    async def invoke(self, event, ops, next_handler):
        value = await ops.request.method(event.event_input["method"], event.event_input.get("args"))
        return {"value": value}
def create_extension():
    return Caller()
'''


@pytest.fixture
async def host(tmp_path, monkeypatch):
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    monkeypatch.setattr(assembly, "resolve_install_dir", lambda: tmp_path / "installed")
    monkeypatch.setattr(assembly, "resolve_store_dir", lambda: tmp_path / "store")
    monkeypatch.setattr(assembly, "resolve_state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(assembly, "resolve_install_report_path", lambda: tmp_path / "report.json")
    instance = await assembly.install_extensions()
    assert instance is not None

    async def core(event, ops, next_handler):
        return None

    instance.bus.register_event_type("test.request", lambda value, pattern: True, core)
    try:
        yield SimpleNamespace(instance=instance, tmp=tmp_path)
    finally:
        await assembly.shutdown_extensions()


async def _example(host):
    source = Path(__file__).resolve().parents[3] / "examples/extensions_v2/request_method"
    archive = host.tmp / "request-method-example.zip"
    with ZipFile(archive, "w") as package:
        for name in ("manifest.json", "extension.py", "README.md", "README_EN.md"):
            package.write(source / name, name)
    report = await host.instance.manager.install([archive])
    assert report[0].status == "SUCCESS"
    return archive


async def _caller(host):
    source = write_package(host.tmp / "callers", package_id="test.request-caller", module_source=CALLER)
    assert (await host.instance.manager.install([source]))[0].status == "SUCCESS"


@pytest.mark.parametrize(("command", "expected"), [
    ('example.sum {"values":[2,3,4]}', {"value": {"total": 9}}),
    ('example.echo {"text":"你好","items":[false,null,0]}', {"value": {"text": "你好", "items": [False, None, 0]}}),
])
async def test_actual_zip_command_calls_the_ops_and_custom_event(host, command, expected):
    await _example(host)
    native = AsyncMock()
    result = await dispatch_server_run_command(
        host.instance.bus, SessionContext("session-a"), command="request_method_demo", args=command,
        origin=CommandOrigin("composer"), execute=native, record_context=AsyncMock(),
    )
    assert json.loads(result.output.text) == expected
    native.assert_not_awaited()


async def test_separate_caller_uses_the_current_session(host):
    await _example(host)
    await _caller(host)
    for session_id in ("session-a", "session-b"):
        result = await host.instance.bus.trigger(
            Event("test.request", {"method": "example.session", "args": {"session_id": "other"}}),
            SessionContext(session_id),
        )
        assert result == {"value": {"session_id": session_id, "args": {"session_id": "other"}}}

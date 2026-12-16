# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Installed ZIP callers/providers through production Registry, Ops and EventBus."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest
from openjiuwen.core.events import Event, HandlerLevel, SessionContext

from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types.request_method import RequestMethodError
from jiuwenswarm.extensions_v2.event_types.server_run_command import CommandOrigin
from jiuwenswarm.server.runtime.commands.run_command_events import dispatch_server_run_command
from .management.support import write_package

CALLER = '''import asyncio
from jiuwenswarm.extensions_v2.event_types.request_method import RequestMethodError
class Caller:
    def register(self, registrar):
        registrar.register_event_handler("test.request", self.invoke, {}, "user")
    async def invoke(self, event, ops, next_handler):
        await ops.probe.capture()
        try:
            operation = ops.request.method(event.event_input["method"], event.event_input.get("args"))
            value = await asyncio.create_task(operation) if event.event_input.get("child") else await operation
            return {"value": value}
        except RequestMethodError as failure:
            return {"error": failure.code, "message": failure.message}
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
    captured = []
    original = assembly.bootstrap.register_handlers

    async def capture(ops):
        assert instance.manager.is_active_invocation(ops)
        captured.append(ops)

    async def build(event, ops, next_handler):
        builder = await next_handler(event)
        builder.add_namespace("probe")
        builder.add_method("probe", "capture", capture)
        return builder

    def register(bus, webui, *, file_service=None, compact_service=None, authorization_service=None,
                 request_invocation_guard, tag_service=None):
        original(bus, webui, file_service=file_service, compact_service=compact_service,
                 authorization_service=authorization_service, request_invocation_guard=request_invocation_guard,
                 tag_service=tag_service)
        bus.register_event_handler("ops.build", build, {}, HandlerLevel.BUILTIN)

    monkeypatch.setattr(assembly.bootstrap, "register_handlers", register)
    instance = await assembly.install_extensions()
    assert instance is not None

    async def core(event, ops, next_handler):
        return {"error": "NO_CALLER"}

    instance.bus.register_event_type("test.request", lambda value, pattern: True, core)
    try:
        yield SimpleNamespace(instance=instance, captured=captured, tmp=tmp_path)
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


async def _invoke(host, method, args=None, *, context=None, child=False):
    return await host.instance.bus.trigger(
        Event("test.request", {"method": method, "args": args, "child": child}), context,
    )


@pytest.mark.parametrize(("command", "expected"), [
    ('example.sum {"values":[2,3,4]}', {"value": {"total": 9}}),
    ('example.echo {"text":"你好","items":[false,null,0]}', {"value": {"text": "你好", "items": [False, None, 0]}}),
    ('example.echo', {"value": None}),
    ('example.sum {"values":[]}', {"value": {"total": 0}}),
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


@pytest.mark.parametrize(("command", "code"), [
    ("example.missing", "METHOD_NOT_FOUND"),
    ("example.sum", "INVALID_VALUES"),
    ('example.sum {"values":[true]}', "INVALID_VALUES"),
    ('example.sum {"values":[1e308,1e308]}', "INVALID_VALUES"),
    ('example.sum ' + json.dumps({"values": [10 ** 400, 1.0]}), "INVALID_VALUES"),
    ('example.sum {broken', "INVALID_JSON"),
    ('example.echo NaN', "INVALID_METHOD_ARGS"),
])
async def test_example_returns_explicit_missing_and_business_errors(host, command, code):
    await _example(host)
    result = await dispatch_server_run_command(
        host.instance.bus, SessionContext("session-a"), command="request_method_demo", args=command,
        origin=CommandOrigin("composer"), execute=AsyncMock(), record_context=AsyncMock(),
    )
    assert json.loads(result.output.text)["error"]["code"] == code


async def test_separate_managed_caller_inherits_each_session_and_cannot_rebind_with_args(host):
    await _example(host)
    await _caller(host)
    receipts = []
    for name, other in [("session-a", "session-b"), ("session-b", "session-a"), ("session-a", "session-b")]:
        context = SessionContext(name, cwd=f"D:/{name}", metadata={"user_id": "alice"})
        result = await _invoke(host, "example.session", {"session_id": other}, context=context)
        assert result == {"value": {"session_id": name, "args": {"session_id": other}}}
        caller = host.captured[-1]
        assert caller.package_metadata.package_id == "test.request-caller"
        assert caller.session_context == context
        receipts.append({"outer_session": name, "result": result})
    (host.tmp/"session-bindings.json").write_text(json.dumps(receipts), encoding="utf-8")


async def test_sessionless_method_uses_no_invented_session(host):
    await _example(host)
    await _caller(host)
    assert await _invoke(host, "example.session") == {"value": {"session_id": None, "args": None}}
    assert host.captured[-1].session_context is None


async def test_escaped_and_child_task_ops_are_rejected_in_production(host):
    await _example(host)
    await _caller(host)
    assert await _invoke(host, "example.echo", {"n": 1}) == {"value": {"n": 1}}
    saved = host.captured[-1]
    assert not host.instance.manager.is_active_invocation(saved)
    with pytest.raises(RequestMethodError, match="UNBOUND_INVOCATION"):
        await saved.request.method("example.echo", {"n": 2})
    assert (await _invoke(host, "example.echo", child=True))["error"] == "UNBOUND_INVOCATION"
    assert await _invoke(host, "example.echo", 3) == {"value": 3}
    await assembly.shutdown_extensions()
    assert not host.instance.manager.is_active_invocation(saved)
    with pytest.raises(RequestMethodError, match="UNBOUND_INVOCATION"):
        await saved.request.method("example.echo", 4)


async def test_provider_uninstall_and_reinstall_are_visible_without_rebuilding_ops(host):
    archive = await _example(host)
    await _caller(host)
    assert await _invoke(host, "example.sum", {"values": [2]}) == {"value": {"total": 2}}
    assert (await host.instance.manager.uninstall("example.request-method")).status == "SUCCESS"
    assert (await _invoke(host, "example.sum", {"values": [2]}))["error"] == "METHOD_NOT_FOUND"
    assert (await host.instance.manager.install([archive]))[0].status == "SUCCESS"
    assert await _invoke(host, "example.sum", {"values": [3]}) == {"value": {"total": 3}}


async def test_provider_upgrade_uses_the_new_implementation(host):
    await _caller(host)
    for version in ("1.0.0", "1.1.0"):
        source = '''class Provider:
    def register(self, registrar):
        registrar.register_event_handler("request.method", self.value, {"method":"provider.version"}, "user")
    async def value(self, event, ops, next_handler):
        return {"value": ops.package_metadata.package_version}
def create_extension():
    return Provider()
'''
        package = write_package(host.tmp / "providers", package_id="test.request-provider",
                                version=version, module_source=source)
        assert (await host.instance.manager.install([package]))[0].status == "SUCCESS"
        assert await _invoke(host, "provider.version") == {"value": version}

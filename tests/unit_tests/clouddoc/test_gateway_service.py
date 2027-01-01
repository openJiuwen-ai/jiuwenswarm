"""The Gateway side of co-scribe: watchers built from the configuration alone, and
the plugin that starts them beside the web channel and stops them on the way down.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from types import SimpleNamespace
from typing import ClassVar

import pytest

from jiuwenswarm.clouddoc import settings
from jiuwenswarm.clouddoc.host import gateway
from jiuwenswarm.clouddoc.host.gateway import CloudDocService, issue_by_policy
from jiuwenswarm.extensions.co_scribe import extension


@pytest.fixture(autouse=True)
def _workspace(tmp_path, monkeypatch):
    """Every ledger the service opens lands in the test's own directory."""
    monkeypatch.setattr(settings, "workspace_dir", lambda: tmp_path)
    return tmp_path


class _Provider:
    kind = "google"

    def __init__(self, credentials_file: str, address: str) -> None:
        self.credentials_file = credentials_file
        self.address = address
        self.receipt_sink = None

    async def self_identity(self):
        return SimpleNamespace(address=self.address, display_name=self.address)

    @staticmethod
    def parse_doc_ref(ref: str) -> str:
        if ref == "bad":
            raise ValueError("not a document")
        return ref.rsplit("/", 1)[-1]


def _factory(addresses: dict[str, str]):
    built = []

    def build(credentials_file, **kwargs):
        if credentials_file == "/k/broken.json":
            raise ValueError("corrupt key")
        built.append((credentials_file, kwargs.get("agent_roster")))
        return _Provider(credentials_file, addresses[credentials_file])

    build.built = built
    return build


def _service(factory) -> CloudDocService:
    return CloudDocService(SimpleNamespace(send_request=None), provider_factory=factory, now_fn=lambda: 1000.0)


def _conn(credentials_file: str, *documents: str) -> dict:
    return {"credentials_file": credentials_file, "documents": list(documents)}


@pytest.mark.asyncio
async def test_each_connection_gets_a_watcher_over_its_documents():
    factory = _factory({"/k/a.json": "a@x.iam", "/k/b.json": "ou_bot"})
    cfg = {"connections": [
        _conn("/k/a.json", "https://docs.google.com/document/d/docA", "docB"),
        _conn("/k/b.json", "doxcnC"),
    ], "agent_roster": ["ou_other"]}
    conns = await _service(factory).build(cfg)

    assert [c.address for c in conns] == ["a@x.iam", "ou_bot"]
    assert conns[0].watcher.docs == ["docA", "docB"]
    assert conns[1].watcher.docs == ["doxcnC"]
    # The roster reaches every provider: it is how an agent's comment is told apart.
    assert {roster for _, roster in factory.built} == {("ou_other",)}
    # Every write the watcher's turns make is recorded.
    assert all(c.watcher._provider.receipt_sink is not None for c in conns)
    # The mention address is the account's own.
    assert conns[1].watcher._tcfg.sa_address == "ou_bot"


@pytest.mark.asyncio
async def test_a_broken_connection_skips_only_itself(caplog):
    factory = _factory({"/k/a.json": "a@x.iam", "/k/c.json": "c@x.iam"})
    cfg = {"connections": [
        _conn("/k/broken.json", "docZ"),
        _conn("/k/a.json", "docA"),
        _conn("/k/c.json", "bad", "docC"),
        _conn("", "docE"),
    ]}
    conns = await _service(factory).build(cfg)

    # An unparseable id drops only itself; an empty key path is a connection left off.
    assert [(c.address, c.watcher.docs) for c in conns] == [("a@x.iam", ["docA"]), ("c@x.iam", ["docC"])]
    assert "/k/broken.json" in caplog.text and "'bad' skipped" in caplog.text
    assert "connection  skipped" not in caplog.text


@pytest.mark.asyncio
async def test_the_address_comes_from_the_key_and_a_connection_without_one_is_skipped(tmp_path, caplog):
    key = tmp_path / "feishu.json"
    key.write_text('{"app_id": "cli_x", "bot_open_id": "ou_key"}', encoding="utf-8")

    class _Offline(_Provider):
        async def self_identity(self):
            raise OSError("lark-cli whoami: network down")

    def factory(credentials_file, **kwargs):
        return (_Offline if credentials_file == str(key) else _Provider)(credentials_file, "")

    conns = await _service(factory).build({"connections": [_conn(str(key), "docA"), _conn("/k/b.json", "docB")]})
    # The key's address is used without asking the platform; no address, no watcher.
    assert [(c.address, c.watcher.docs) for c in conns] == [("ou_key", ["docA"])]
    assert "/k/b.json names no account address" in caplog.text


@pytest.mark.asyncio
async def test_a_document_belongs_to_one_connection_and_an_account_to_one_watcher():
    factory = _factory({"/k/a.json": "a@x.iam", "/k/b.json": "b@x.iam", "/k/a2.json": "a@x.iam"})
    cfg = {"connections": [
        _conn("/k/a.json", "docA"),
        _conn("/k/b.json", "docA", "docB"),
        _conn("/k/a2.json", "docC"),
    ]}
    conns = await _service(factory).build(cfg)

    assert [(c.address, c.watcher.docs) for c in conns] == [("a@x.iam", ["docA"]), ("b@x.iam", ["docB"])]


@pytest.mark.asyncio
async def test_a_format_no_longer_served_is_not_watched(monkeypatch):
    from jiuwenswarm.clouddoc.providers import kinds

    monkeypatch.setattr(kinds, "persisted_kinds", lambda docs: {"docM": "markdown", "docA": "document"})
    conns = await _service(_factory({"/k/a.json": "a@x.iam"})).build(
        {"connections": [_conn("/k/a.json", "docA", "docM", "docN")]}
    )
    # An unknown format is not an unsupported one: the first read teaches it.
    assert conns[0].watcher.docs == ["docA", "docN"]


@pytest.mark.asyncio
async def test_the_numbers_come_from_the_configuration_and_a_bad_one_falls_back():
    cfg = {"connections": [_conn("/k/a.json", "docA")], "poll_interval_seconds": 12,
           "turn_timeout_seconds": "soon", "session_max_turns": float("nan"), "workmode_file": "/w.md",
           "dispatch_rate_max": 3, "dispatch_rate_window_seconds": float("inf")}
    conns = await _service(_factory({"/k/a.json": "a@x.iam"})).build(cfg)
    watcher = conns[0].watcher
    assert watcher._cfg.poll_interval_seconds == 12.0
    assert watcher._cfg.turn_timeout_seconds == 540.0
    assert watcher._cfg.workmode_file == "/w.md"
    assert watcher._dispatch._session_max_turns == 50
    assert watcher._registry._rate_max == 3
    assert watcher._registry._rate_window == 120.0


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _registry(clock=None):
    from jiuwenswarm.clouddoc.authority.watch_registry import WatchRegistry

    return WatchRegistry(now_fn=clock or _Clock())


@pytest.mark.parametrize("policy", ["off", "", "reply_only", "apply"])
def test_listing_a_document_grants_nothing_unless_the_policy_says_so(policy):
    registry = _registry()
    assert issue_by_policy(registry, ["docA"], policy) == []
    assert registry.get("docA") is None


def test_the_policy_fills_blanks_and_never_revives_a_revoked_watch():
    registry = _registry()
    registry.issue("docHand", "apply_scoped", expires_at=None)
    registry.issue("docRevoked", "apply_scoped")
    registry.revoke("docRevoked")
    assert issue_by_policy(registry, ["docHand", "docRevoked", "docNew"], " apply_scoped ") == ["docNew"]
    assert registry.get("docHand")["issued_by"] == "manual"
    assert registry.get("docRevoked")["revoked"]


def test_a_policy_watch_lasts_as_long_as_the_policy():
    clock = _Clock()
    registry = _registry(clock)
    issue_by_policy(registry, ["docA"], "apply_scoped")
    clock.now += 31 * 24 * 3600
    assert registry.check("docA").dispatchable
    # A grant the policy made under a term that ran out is issued again at start,
    # flagged or not: here nothing has asked the gate since the term ended.
    registry.withdraw_policy_grant("docA")
    registry.issue("docA", "apply_scoped", issued_by="policy", expires_at=clock.now + 1)
    clock.now += 2
    assert not registry.get("docA").get("expired")
    assert issue_by_policy(registry, ["docA"], "apply_scoped") == ["docA"]
    assert registry.check("docA").dispatchable


def test_turning_the_policy_off_withdraws_only_its_own_watches():
    registry = _registry()
    issue_by_policy(registry, ["docA", "docB"], "apply_scoped")
    registry.issue("docHand", "apply_scoped", expires_at=None)
    assert issue_by_policy(registry, ["docA"], "off") == []
    assert registry.get("docA") is None and registry.get("docB") is None
    assert registry.check("docHand").dispatchable
    # Withdrawn is not revoked: turning the policy on again grants again.
    assert issue_by_policy(registry, ["docA"], "apply_scoped") == ["docA"]


def test_a_document_no_longer_listed_loses_its_policy_watch():
    registry = _registry()
    issue_by_policy(registry, ["docA", "docB"], "apply_scoped")
    registry.issue("docHand", "apply_scoped", expires_at=None)
    assert issue_by_policy(registry, ["docA"], "apply_scoped") == []
    assert registry.check("docA").dispatchable
    assert registry.get("docB") is None
    assert registry.check("docHand").dispatchable


@pytest.mark.asyncio
async def test_built_watchers_get_their_policy_watches_in_the_real_registry(_workspace):
    from jiuwenswarm.clouddoc.authority.watch_registry import WatchRegistry

    cfg = {"connections": [_conn("/k/a.json", "docA")], "auto_watch_on_adopt": "apply_scoped"}
    await _service(_factory({"/k/a.json": "a@x.iam"})).build(cfg)
    assert WatchRegistry().get("docA")["mode"] == "apply_scoped"
    assert (_workspace / "config" / "clouddoc-watches.json").exists()


@pytest.mark.asyncio
async def test_start_and_stop_reach_every_watcher():
    service = _service(_factory({"/k/a.json": "a@x.iam", "/k/b.json": "b@x.iam"}))
    await service.build({"connections": [_conn("/k/a.json", "docA"), _conn("/k/b.json", "docB")]})
    watchers = [c.watcher for c in service.connections]
    calls = []
    for w in watchers:
        def start(w=w):
            calls.append(("start", w))

        async def stop(w=w):
            calls.append(("stop", w))

        w.start = start
        w.stop = stop
    async def stuck():
        calls.append(("stop", watchers[0]))
        raise RuntimeError("stop failed")

    watchers[0].stop = stuck
    service.start()
    await service.stop()
    # One watcher failing to stop leaves none of the others running.
    assert calls == [("start", watchers[0]), ("start", watchers[1]), ("stop", watchers[0]), ("stop", watchers[1])]
    assert service.connections == []


@pytest.mark.asyncio
async def test_a_failed_policy_step_still_starts_the_watchers(monkeypatch, caplog):
    def broken(*args):
        raise OSError("watch registry locked")

    monkeypatch.setattr(gateway, "issue_by_policy", broken)
    conns = await _service(_factory({"/k/a.json": "a@x.iam"})).build({"connections": [_conn("/k/a.json", "docA")]})
    assert [c.address for c in conns] == ["a@x.iam"]
    assert "adoption policy was not applied" in caplog.text


def test_an_unreadable_configuration_is_off(monkeypatch):
    def broken():
        raise OSError("config.yaml unreadable")

    monkeypatch.setattr(gateway, "deployment_config", broken)
    assert gateway.watchers_enabled() is False


@pytest.mark.parametrize("permissions,expected", [
    ({"enabled": True}, True),
    # The shipped default: the system off, host_guard always on -- the rail is built.
    ({"enabled": False, "always_on_components": ["host_guard"]}, True),
    ({"enabled": False, "always_on_components": []}, False),
    (None, False),
])
def test_the_watchers_start_only_where_the_permission_rail_will_exist(monkeypatch, permissions, expected):
    cfg = {"clouddoc": {"enabled": True}, "permissions": permissions}
    monkeypatch.setattr(gateway, "deployment_config", lambda: cfg)
    assert gateway.watchers_enabled() is expected


@pytest.mark.parametrize("section", [{"enabled": False}, "off", ["x"], None])
def test_the_watchers_stay_off_while_the_feature_is(monkeypatch, section):
    cfg = {"clouddoc": section, "permissions": {"enabled": True}}
    monkeypatch.setattr(gateway, "deployment_config", lambda: cfg)
    assert gateway.watchers_enabled() is False


@pytest.mark.parametrize("text,expected", [
    (None, False),
    ("clouddoc:\n  enabled: true\n", True),
    ("clouddoc:\n  enabled: false\n", False),
    ("clouddoc: off\n", False),
    ("clouddoc: [x]\n", False),
    ("- a list\n", False),
    ("clouddoc: !custom {enabled: true}\n", True),
])
def test_the_switch_reads_the_file_as_plain_yaml(tmp_path, monkeypatch, text, expected):
    from jiuwenswarm.common import paths

    path = tmp_path / "config.yaml"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(paths, "get_config_file", lambda: path)
    # A file plain YAML cannot read goes on to the full reader rather than reading as off.
    assert gateway.switched_on() is expected


def test_the_shipped_configuration_is_off(monkeypatch):
    import pathlib

    from jiuwenswarm.common import paths

    shipped = pathlib.Path(gateway.__file__).parents[2] / "resources" / "config.yaml"
    monkeypatch.setattr(paths, "get_config_file", lambda: shipped)
    assert gateway.switched_on() is False


@pytest.mark.asyncio
async def test_comment_turns_reach_the_adapter_that_closes_the_set():
    """The dispatcher names no work mode, so the AgentServer resolves the turn to the
    deep adapter -- the one that strips the session to its closed set. A work mode
    that resolved to the minimal or code adapter would run the turn without it.
    """
    from jiuwenswarm.server.runtime.agent_adapter.agent_adapters import create_adapter
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )
    from jiuwenswarm.server.runtime.agent_manager import _resolve_request_owner_mode

    conns = await _service(_factory({"/k/a.json": "a@x.iam"})).build({"connections": [_conn("/k/a.json", "docA")]})
    assert conns[0].watcher._dispatch._work_mode == ""
    mode, sub_mode = _resolve_request_owner_mode({"content": "x"}, mode=None, sub_mode=None)
    assert type(create_adapter("harness", mode=mode, sub_mode=sub_mode)) is JiuWenSwarmDeepAdapter


# ---------------------------------------------------------------- the plugin


class _FakeService:
    instances: ClassVar[list] = []

    def __init__(self, agent_client):
        self.agent_client = agent_client
        self.events = []
        self.release = asyncio.Event()
        _FakeService.instances.append(self)

    async def build(self):
        self.events.append("build")
        await self.release.wait()

    def start(self):
        self.events.append("start")

    async def stop(self):
        self.events.append("stop")


@pytest.fixture
def fake_service(monkeypatch):
    _FakeService.instances = []
    monkeypatch.setattr(extension, "CloudDocService", _FakeService)
    return _FakeService


_CLIENT = object()


def _services(client=_CLIENT):
    return SimpleNamespace(agent_client=client)


def _switch(monkeypatch, on: bool):
    monkeypatch.setattr(extension, "switched_on", lambda: on)
    monkeypatch.setattr(extension, "watchers_enabled", lambda: on)


async def _until(predicate):
    for _ in range(200):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


@pytest.mark.asyncio
async def test_the_plugin_starts_nothing_while_the_feature_is_off(fake_service, monkeypatch):
    reads = []

    def switched_on():
        reads.append(threading.current_thread() is threading.main_thread())
        return False

    full_reads = []

    def full_read():
        full_reads.append(True)
        return True

    monkeypatch.setattr(extension, "switched_on", switched_on)
    monkeypatch.setattr(extension, "watchers_enabled", full_read)
    plugin = extension.CoScribeApplicationPlugin()
    plugin.bind_web_channel(object(), _services())
    # Binding reads nothing; the one read runs later, off the event loop.
    assert reads == []
    await _until(lambda: plugin._starting.done())
    assert reads == [False]
    assert full_reads == []
    assert plugin.is_enabled() is False
    await plugin.shutdown()
    assert fake_service.instances == []


@pytest.mark.asyncio
async def test_the_plugin_starts_the_watchers_with_the_agent_client_and_stops_them(fake_service, monkeypatch):
    _switch(monkeypatch, True)
    client = object()
    plugin = extension.CoScribeApplicationPlugin()
    plugin.bind_web_channel(object(), _services(client))
    plugin.bind_web_channel(object(), _services(client))
    await _until(lambda: fake_service.instances)
    (service,) = fake_service.instances
    assert service.agent_client is client
    service.release.set()
    await _until(lambda: plugin.is_enabled())
    assert service.events == ["build", "start"]
    await plugin.shutdown()
    assert service.events == ["build", "start", "stop"]
    assert plugin.is_enabled() is False


@pytest.mark.asyncio
async def test_no_agent_client_starts_nothing_and_raises_nothing(fake_service, monkeypatch, caplog):
    _switch(monkeypatch, True)
    plugin = extension.CoScribeApplicationPlugin()
    plugin.bind_web_channel(object(), _services(None))
    await _until(lambda: plugin._starting.done())
    assert "no AgentServer client" in caplog.text
    assert fake_service.instances == []


@pytest.mark.asyncio
async def test_a_shutdown_during_start_stops_without_starting(fake_service, monkeypatch):
    _switch(monkeypatch, True)
    plugin = extension.CoScribeApplicationPlugin()
    plugin.bind_web_channel(object(), _services())
    await _until(lambda: fake_service.instances)
    # A start left running would hold shutdown until the build finished; wait()
    # does not cancel on timeout, so it cannot rescue a shutdown that forgot to.
    done, _ = await asyncio.wait({asyncio.ensure_future(plugin.shutdown())}, timeout=2)
    assert done, "shutdown waited on a start it should have cancelled"
    (service,) = fake_service.instances
    assert service.events == ["build", "stop"]


@pytest.mark.asyncio
async def test_a_shutdown_waits_for_the_start_and_can_itself_be_cancelled(fake_service, monkeypatch):
    _switch(monkeypatch, True)

    async def slow_to_cancel(self):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await self.release.wait()
            raise

    monkeypatch.setattr(_FakeService, "build", slow_to_cancel)
    plugin = extension.CoScribeApplicationPlugin()
    plugin.bind_web_channel(object(), _services())
    await _until(lambda: fake_service.instances)
    stopping = asyncio.ensure_future(plugin.shutdown())
    await asyncio.sleep(0.05)
    # The watchers are not stopped while the start is still unwinding.
    assert not stopping.done()
    stopping.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stopping
    fake_service.instances[0].release.set()


@pytest.mark.asyncio
async def test_a_failed_start_leaves_the_gateway_running(fake_service, monkeypatch, caplog):
    _switch(monkeypatch, True)

    async def boom(self):
        raise RuntimeError("store unreadable")

    monkeypatch.setattr(_FakeService, "build", boom)
    plugin = extension.CoScribeApplicationPlugin()
    plugin.bind_web_channel(object(), _services())
    await _until(lambda: plugin._starting.done())
    await plugin.shutdown()
    assert "co-scribe did not start" in caplog.text
    assert fake_service.instances[0].events == ["stop"]


@pytest.mark.asyncio
async def test_the_gateway_loader_registers_the_plugin():
    """Loaded the way the Gateway loads a bundled plugin, from its directory."""
    import pathlib
    from unittest.mock import MagicMock

    from agent_gateway.extensions.loader import ExtensionLoader
    from agent_gateway.extensions.registry import ExtensionRegistry

    registry = ExtensionRegistry(MagicMock(), {}, MagicMock())
    root = pathlib.Path(extension.__file__).parent
    await ExtensionLoader(registry).load_extension(root)
    plugin = registry.get_application_plugin("co-scribe")
    # The loader imports the entry module under its own name, so the class is a twin.
    assert type(plugin).__name__ == "CoScribeApplicationPlugin"
    assert plugin.plugin_id == "co-scribe"
    # Transport-only: the AgentServer and its workers do not load it.
    import yaml

    manifest = yaml.safe_load((root / "extension.yaml").read_text(encoding="utf-8"))
    assert manifest["requires_transport"] is True
    # 0.2.10 is the last release without host/gateway.py, which the entry module imports.
    from packaging.version import Version

    assert Version(manifest["min_jiuwenswarm_version"]) > Version("0.2.10")


class _Step:
    """Any Gateway dependency: every call is logged by name and can be awaited."""

    def __init__(self, name: str, log: list) -> None:
        self._name = name
        self._log = log

    def __getattr__(self, attr: str) -> "_Step":
        return _Step(f"{self._name}.{attr}", self._log)

    def __call__(self, *args, **kwargs) -> "_Step":
        self._log.append(self._name)
        return self

    def __await__(self):
        yield from asyncio.sleep(0).__await__()


@pytest.mark.asyncio
async def test_the_gateway_stops_plugins_before_it_disconnects_the_agent_client():
    """The watcher cancels a turn in flight through the agent client on shutdown;
    a Gateway that disconnected first would leave that turn running on the
    AgentServer with the write tools still in hand. Run the Gateway's own stop over
    stand-in dependencies and read the order of the calls it made.
    """
    import dataclasses

    from agent_gateway.application.services import GatewayServices

    log: list[str] = []
    services = object.__new__(GatewayServices)
    for field in dataclasses.fields(GatewayServices):
        object.__setattr__(services, field.name, _Step(field.name, log))
    quiet = {"revocation": None, "storage_ctx": None, "_stop_redis": None, "_callback_task": None,
             "deployment_profile": SimpleNamespace(user_plane_enabled=False)}
    for name, value in quiet.items():
        object.__setattr__(services, name, value)
    with contextlib.suppress(Exception):
        await services.stop()
    assert "extension_manager.shutdown_all_extensions" in log
    assert "client.disconnect" in log
    assert log.index("extension_manager.shutdown_all_extensions") < log.index("client.disconnect")

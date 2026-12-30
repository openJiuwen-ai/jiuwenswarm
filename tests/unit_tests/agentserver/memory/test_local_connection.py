# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Local bootstrap uses managed ownership, live credentials and an empty home."""

from copy import deepcopy
from threading import Event, get_ident
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import yaml

pytest.importorskip("jiuwen_memory_entry.local", reason="Local is retained but inactive with HTTP 0.2.2")

from jiuwen_memory_entry.local import home as memory_home, install
from jiuwen_memory_entry.local.discovery import ServiceUnavailable

from jiuwenswarm.agents.harness.common.memory import local_connection as local, plugin
from jiuwenswarm.common import config as config_module
from jiuwenswarm.server.runtime import managed_memory_http as managed

_validate_credentials = install.swarm_installation_credentials_valid


@pytest.fixture
def connection_env(tmp_path, monkeypatch):
    root = tmp_path / "memory-home"
    monkeypatch.setenv("JIUWEN_MEMORY_HOME", str(root))
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "# Keep user settings\nother: preserved\nmemory:\n  plugin:\n    default_enabled: false\n"
        "  builtin:\n    jiuwen:\n      mode: local\n      user_id: custom-user\n"
        "      portal:\n        enabled: true\n", encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", config_path)
    host = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    settings = host["memory"]["builtin"]["jiuwen"]
    validate = Mock(return_value=True)
    connect = Mock(return_value=SimpleNamespace(state="complete", install_id="swarm-test"))
    selection = Mock(return_value=SimpleNamespace(project="registered-project"))
    initialize = Mock(wraps=memory_home.init_home)
    monkeypatch.setattr(install, "swarm_installation_credentials_valid", validate)
    monkeypatch.setattr(install, "connect", connect)
    monkeypatch.setattr(install, "select_install", selection)
    monkeypatch.setattr(memory_home, "init_home", initialize)
    return SimpleNamespace(
        root=root, path=config_path, host=host, settings=settings,
        validate=validate, connect=connect, selection=selection, initialize=initialize,
    )


@pytest.mark.parametrize("managed", [None, False, "true", "false", 1])
@pytest.mark.parametrize("has_install_id", [False, True])
def test_automatic_connection_requires_managed_mode(connection_env, managed, has_install_id):
    env = connection_env
    env.settings["managed"] = managed
    if has_install_id:
        env.settings["install_id"] = "missing-credentials"
    before = env.path.read_bytes()
    with pytest.raises(ValueError, match="managed: true"):
        local.ensure_local_memory_connection(env.host, env.settings)
    assert not env.root.exists()
    assert env.path.read_bytes() == before
    env.connect.assert_not_called()
    env.initialize.assert_not_called()


def test_missing_managed_setting_cannot_create_installation(connection_env, monkeypatch):
    env = connection_env
    monkeypatch.setattr(plugin, "is_enterprise", lambda: False)
    monkeypatch.setattr(plugin, "supports_local_memory", lambda: True)
    with pytest.raises(ValueError, match="managed: true"):
        plugin.resolve_memory_plugin_options(env.host)
    env.connect.assert_not_called()


@pytest.mark.parametrize("existing_empty_home", [False, True])
@pytest.mark.parametrize("explicit_home", [False, True])
def test_first_connection_initializes_empty_home_and_merges_config(connection_env, existing_empty_home, explicit_home):
    env = connection_env
    env.settings["managed"] = True
    if explicit_home:
        env.settings["home"] = str(env.root)
    if existing_empty_home:
        env.root.mkdir()
    result = local.ensure_local_memory_connection(env.host, env.settings)
    assert result == {
        "connection": "local", "install_id": "swarm-test", "project": "registered-project",
        "home": str(env.root),
    }
    assert (env.root / "service.yaml").is_file()
    assert env.initialize.call_args.kwargs["model"].use_hashing_embedder
    assert env.initialize.call_args.kwargs["swarm_managed"] is True
    options = env.connect.call_args.kwargs
    assert options["repair_token"] is True
    assert options["write_host_config"] is False
    assert options["confirm"]("user prompt and final answer will be saved") is True
    saved = yaml.safe_load(env.path.read_text(encoding="utf-8"))
    assert saved["other"] == "preserved"
    assert saved["memory"]["plugin"] == {"default_enabled": False}
    expected = {
        "mode": "local", "user_id": "custom-user", "portal": {"enabled": True},
        "connection": "local", "install_id": "swarm-test", "project": "registered-project",
    }
    if explicit_home:
        expected["home"] = str(env.root)
    assert saved["memory"]["builtin"]["jiuwen"] == expected
    assert "# Keep user settings" in env.path.read_text(encoding="utf-8")


def test_fresh_local_service_uses_lexical_index_and_keeps_later_vector_settings(connection_env):
    env = connection_env
    env.settings["managed"] = True
    connection = local.ensure_local_memory_connection(env.host, env.settings)
    path = env.root / "service.yaml"
    settings = yaml.safe_load(path.read_text(encoding="utf-8"))
    memory_api = settings["memory_api"]
    assert memory_api["globals"]["vector_enabled"] is False
    assert "embedder" not in memory_api["shadow_index"]["default"]["params"]
    assert memory_api["embedder"]["default"]["target"] == "hashing"

    memory_api["globals"]["vector_enabled"] = True
    memory_api["shadow_index"]["default"]["params"]["embedder"] = "custom-embedder"
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    before = path.read_bytes()
    local.ensure_local_memory_connection(env.host, connection)
    assert path.read_bytes() == before
    env.initialize.assert_called_once()


@pytest.mark.parametrize("entry", ["data.db", "empty-directory", ".hidden", "service.yaml", "data", "installs", "run"])
def test_missing_service_config_preserves_all_existing_data(connection_env, entry):
    env = connection_env
    env.settings["managed"] = True
    env.root.mkdir()
    child = env.root / entry
    if entry in {"empty-directory", "service.yaml", "data", "installs", "run"}:
        child.mkdir()
    else:
        child.write_bytes(b"existing-memory")
    before = env.path.read_bytes()
    with pytest.raises(ValueError, match="not empty.*service.yaml is missing"):
        local.ensure_local_memory_connection(env.host, env.settings)
    assert list(env.root.iterdir()) == [child]
    assert child.is_dir() or child.read_bytes() == b"existing-memory"
    assert env.path.read_bytes() == before
    env.connect.assert_not_called()
    env.initialize.assert_not_called()


def test_resolved_home_follows_environment_after_reconnect(connection_env, monkeypatch):
    env = connection_env
    env.settings["install_id"] = "swarm-existing"
    monkeypatch.delenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", raising=False)
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.setattr(plugin, "supports_local_memory", lambda: True)
    host = env.host
    for root in (env.root, env.root.parent / "second-home"):
        root.mkdir()
        (root / "service.yaml").touch()
        monkeypatch.setenv("JIUWEN_MEMORY_HOME", str(root))
        assert plugin.resolve_memory_plugin_options(host)["home"] == str(root)
        host = yaml.safe_load(env.path.read_text(encoding="utf-8"))
        assert "home" not in host["memory"]["builtin"]["jiuwen"]


@pytest.mark.parametrize("configured_project", [None, "user-project"])
def test_valid_credentials_repair_only_connection_fields_without_managed_mode(connection_env, configured_project):
    env = connection_env
    env.root.mkdir()
    (env.root / "service.yaml").write_text("unchanged", encoding="utf-8")
    env.settings["install_id"] = "  swarm-existing  "
    if configured_project is not None:
        env.settings["project"] = configured_project
    host_before = deepcopy(env.host)
    result = local.ensure_local_memory_connection(env.host, env.settings)
    assert result == {
        "connection": "local", "install_id": "swarm-existing",
        "project": configured_project or "registered-project", "home": str(env.root),
    }
    env.validate.assert_called_once_with(memory_home.resolve_home(), "swarm-existing")
    env.connect.assert_not_called()
    env.initialize.assert_not_called()
    assert env.host == host_before
    assert (env.root / "service.yaml").read_text(encoding="utf-8") == "unchanged"
    saved = env.path.read_bytes()
    local.ensure_local_memory_connection(env.host, result)
    assert env.path.read_bytes() == saved


@pytest.mark.parametrize("consent", [False, True])
def test_invalid_credentials_are_repaired_only_with_consent(connection_env, consent):
    env = connection_env
    env.root.mkdir()
    (env.root / "service.yaml").write_text("unchanged", encoding="utf-8")
    env.settings.update(install_id="swarm-existing", managed=consent)
    env.validate.side_effect = [False, True]
    if consent:
        assert local.ensure_local_memory_connection(env.host, env.settings)["install_id"] == "swarm-test"
        env.connect.assert_called_once()
    else:
        with pytest.raises(ValueError, match="managed: true"):
            local.ensure_local_memory_connection(env.host, env.settings)
        env.connect.assert_not_called()
    env.initialize.assert_not_called()


@pytest.mark.parametrize("failure", [ServiceUnavailable("offline"), PermissionError("denied")])
def test_service_or_filesystem_failure_is_not_invalid_credentials(connection_env, failure):
    env = connection_env
    env.root.mkdir()
    (env.root / "service.yaml").touch()
    env.settings.update(install_id="swarm-existing", managed=True)
    env.validate.side_effect = failure
    before = env.path.read_bytes()
    with pytest.raises(type(failure)):
        local.ensure_local_memory_connection(env.host, env.settings)
    env.connect.assert_not_called()
    assert env.path.read_bytes() == before


@pytest.mark.parametrize("invalid_id", ["../other", "..\\other", ".", "..", "/absolute"])
def test_invalid_install_id_is_rejected_before_service_access(connection_env, invalid_id):
    env = connection_env
    env.settings.update(install_id=invalid_id, managed=True)
    with pytest.raises(ValueError, match="Invalid Local memory installation ID"):
        local.ensure_local_memory_connection(env.host, env.settings)
    env.validate.assert_not_called()
    env.connect.assert_not_called()


@pytest.mark.parametrize("state,valid", [("incomplete", True), ("aborted", True), ("complete", False)])
def test_failed_connection_never_persists_config(connection_env, state, valid):
    env = connection_env
    env.settings["managed"] = True
    env.connect.return_value.state = state
    env.validate.return_value = valid
    before = env.path.read_bytes()
    with pytest.raises(ValueError, match="jiuwen-memory connect jiuwenswarm"):
        local.ensure_local_memory_connection(env.host, env.settings)
    assert env.path.read_bytes() == before


def test_legacy_listener_defers_local_startup_to_worker_owner(connection_env, monkeypatch):
    env = connection_env
    env.settings["managed"] = True
    monkeypatch.setattr(managed, "is_enterprise", lambda: False)
    monkeypatch.setattr(managed, "get_config", lambda: env.host)
    monkeypatch.setattr(plugin, "supports_local_memory", lambda: True)
    sync = Mock()
    legacy_start = Mock()
    monkeypatch.setattr(local, "sync_local_memory_default_model", sync)
    monkeypatch.setattr(managed.managed_memory_http, "start", legacy_start)
    managed.start_bundled_memory_http()
    sync.assert_not_called()
    legacy_start.assert_not_called()
    assert "install_id" not in yaml.safe_load(env.path.read_text(encoding="utf-8"))["memory"]["builtin"]["jiuwen"]


@pytest.mark.parametrize("valid", [True, False])
def test_live_model_sync_checks_swarm_connector(connection_env, monkeypatch, valid):
    from jiuwen_memory_entry.local import client, discovery

    env = connection_env
    home = memory_home.resolve_home()
    token = home.installs_dir / "swarm-test" / "token"
    token.parent.mkdir(parents=True)
    token.write_text("synthetic-token", encoding="utf-8")
    env.selection.return_value = SimpleNamespace(state="connected", connector_id="expected")
    instance = object()
    monkeypatch.setattr(discovery, "live_discovery", lambda _: instance)
    monkeypatch.setattr(discovery, "ensure_service", Mock(side_effect=AssertionError("Unexpected start")))
    changes = {"llm.default.params.llm_model": "swarm-model"}
    monkeypatch.setattr(managed, "_default_model_settings", lambda _: changes)
    service = Mock()
    service.authenticates_installation.return_value = valid
    monkeypatch.setattr(client, "ServiceClient", Mock(return_value=service))
    local.sync_local_memory_default_model(env.host, "swarm-test", home=home, live_only=True)
    env.selection.assert_called_once_with(home, "jiuwenswarm", install_id="swarm-test")
    service.authenticates_installation.assert_called_once_with("expected")
    if valid:
        service.update_model_defaults.assert_called_once_with(changes)
    else:
        service.update_model_defaults.assert_not_called()


def test_model_defaults_use_installation_token_and_authenticated_api(connection_env, monkeypatch):
    env = connection_env
    token = env.root / "installs" / "swarm-test" / "token"
    token.parent.mkdir(parents=True)
    token.write_text("synthetic-install-token\n", encoding="utf-8")
    from jiuwen_memory_entry.local import discovery

    marker = object()
    monkeypatch.setattr(discovery, "ensure_service", lambda _: marker)
    changes = {"llm.default.params.llm_model": "swarm-model"}
    monkeypatch.setattr(managed, "_default_model_settings", lambda _: changes)
    client = Mock()
    factory = Mock(return_value=client)
    monkeypatch.setattr("jiuwen_memory_entry.local.client.ServiceClient", factory)
    local.sync_local_memory_default_model(env.host, "swarm-test")
    factory.assert_called_once_with(marker, "synthetic-install-token")
    client.update_model_defaults.assert_called_once_with(changes)


@pytest.mark.parametrize("case", ["valid", "rejected", "missing-token", "empty-token", "wrong-host", "disconnected"])
def test_connection_uses_registered_identity_and_live_authentication(connection_env, monkeypatch, case):
    from jiuwen_memory.api import Scope
    from jiuwen_memory_entry.local import client, discovery

    env = connection_env
    home = memory_home.resolve_home()
    env.root.mkdir()
    home.service_config.touch()
    record = install.Installation(
        install_id="swarm-existing", connector_id="registered-connector",
        host="codex" if case == "wrong-host" else "jiuwenswarm",
        actor=Scope(org="local", user="registered-user"), project="registered-project",
        state="disconnected" if case == "disconnected" else "connected",
    )
    install._write_record(home, record)
    token = home.installs_dir / record.install_id / "token"
    if case != "missing-token":
        token.write_text("" if case == "empty-token" else "synthetic-token\n", encoding="utf-8")
    env.settings["install_id"] = record.install_id
    monkeypatch.setattr(install, "swarm_installation_credentials_valid", _validate_credentials)
    monkeypatch.setattr(discovery, "ensure_service", lambda _: SimpleNamespace(port=12345))
    authenticate = Mock(return_value=case == "valid")
    monkeypatch.setattr(client.ServiceClient, "authenticates_installation", authenticate)
    if case == "valid":
        assert local.ensure_local_memory_connection(env.host, env.settings)["install_id"] == record.install_id
    else:
        with pytest.raises(ValueError, match="managed: true"):
            local.ensure_local_memory_connection(env.host, env.settings)
    if case in {"valid", "rejected"}:
        authenticate.assert_called_once_with("registered-connector")
    else:
        authenticate.assert_not_called()
    env.connect.assert_not_called()


def test_local_model_failure_preserves_connection_and_redacts_logs(connection_env, monkeypatch, caplog):
    env = connection_env
    monkeypatch.setattr(local, "sync_local_memory_default_model", Mock(side_effect=RuntimeError("synthetic-secret")))
    before = env.path.read_bytes()
    managed._sync_bundled_local_model(env.host, "swarm-existing")
    assert env.path.read_bytes() == before
    assert "RuntimeError" in caplog.text
    assert "synthetic-secret" not in caplog.text


def test_disabled_plugin_model_update_does_not_resolve_or_start_local_service(connection_env, monkeypatch):
    monkeypatch.setattr(plugin, "memory_plugin_default_enabled", lambda: False)
    resolve = Mock(side_effect=AssertionError("Disabled memory must not resolve a Local connection"))
    sync = Mock(side_effect=AssertionError("Disabled memory must not start a Local service"))
    monkeypatch.setattr(managed, "bundled_memory_plugin_options", resolve)
    monkeypatch.setattr(local, "sync_local_memory_default_model", sync)
    managed._sync_bundled_local_model(connection_env.host)
    resolve.assert_not_called()
    sync.assert_not_called()


def test_local_model_updates_coalesce_on_worker_thread(monkeypatch):
    entered, release = Event(), Event()
    service = managed.ManagedMemoryHttp()
    monkeypatch.setattr(managed, "is_enterprise", lambda: False)
    monkeypatch.setattr(managed, "_default_model_settings", lambda _: {"model": "configured"})
    calls = []
    main_thread = get_ident()

    def uses_local(_host):
        assert get_ident() != main_thread
        return True

    monkeypatch.setattr(managed, "bundled_memory_uses_local", uses_local)

    def sync(host):
        assert get_ident() != main_thread
        calls.append(host["model"])
        if len(calls) == 1:
            entered.set()
            assert release.wait(5)

    monkeypatch.setattr(managed, "_sync_bundled_local_model", sync)
    service.schedule_default_model({"model": "first"})
    worker = service._model_worker
    try:
        assert entered.wait(5)
        service.schedule_default_model({"model": "second"})
        latest = {"model": "latest"}
        service.schedule_default_model(latest)
        latest["model"] = "mutated-after-enqueue"
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive()
    assert calls == ["first", "latest"]


@pytest.mark.asyncio
async def test_warmup_resolves_connection_and_builds_provider_off_event_loop(monkeypatch):
    from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder as builder

    main_thread = get_ident()
    monkeypatch.setattr(managed, "is_enterprise", lambda: False)
    monkeypatch.setattr(plugin, "memory_plugin_default_enabled", lambda: True)
    monkeypatch.setattr(managed, "get_config", lambda: {})
    calls = []

    def options(_host):
        assert get_ident() != main_thread
        calls.append("options")
        return {"connection": "local", "install_id": "swarm-test"}

    provider = SimpleNamespace(initialize=AsyncMock(), prefetch=AsyncMock(), shutdown=AsyncMock())

    def build(_config):
        assert get_ident() != main_thread
        calls.append("build")
        return provider

    monkeypatch.setattr(managed, "bundled_memory_plugin_options", options)
    monkeypatch.setattr(builder, "build_jiuwen_memory_provider", build)
    await managed.warm_bundled_memory_http()
    assert calls == ["options", "build"]
    provider.shutdown.assert_awaited_once()

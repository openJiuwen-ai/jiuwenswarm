# pylint: disable=protected-access
"""Host-network sandboxes must protect the management API or fail closed."""

from __future__ import annotations

import logging
from unittest.mock import Mock

import pytest

from jiuwenbox.models.policy import NetworkMode, SecurityPolicy
from jiuwenbox.server.runtime import process as process_mod
from jiuwenbox.server.runtime.errors import SandboxCreateError
from jiuwenbox.server.runtime.process import (
    ENV_ALLOW_UNPROTECTED_HOST_NETWORK,
    ProcessRuntime,
)
from jiuwenbox.supervisor import network as network_mod


def _host_policy() -> SecurityPolicy:
    policy = SecurityPolicy()
    policy.network.mode = NetworkMode.HOST
    return policy


def _configured_runtime(monkeypatch, run_iptables) -> ProcessRuntime:
    runtime = ProcessRuntime()
    monkeypatch.setattr(network_mod, "run_iptables", run_iptables)
    monkeypatch.setenv(process_mod.LISTEN_URI_ENV, "http://127.0.0.1:8321")
    monkeypatch.delenv(process_mod.SERVER_PROTECT_PORTS_ENV, raising=False)
    monkeypatch.delenv("JIUWENBOX_API_TOKEN", raising=False)
    monkeypatch.delenv(ENV_ALLOW_UNPROTECTED_HOST_NETWORK, raising=False)
    return runtime


def test_host_mode_without_firewall_or_token_fails_closed(monkeypatch) -> None:
    calls: list[list[str]] = []

    def failing(args, **_kwargs):
        calls.append(args)
        raise network_mod.NetworkSetupError("No working IPv4 iptables backend")

    runtime = _configured_runtime(monkeypatch, failing)
    policy = _host_policy()
    assert not network_mod.policy_has_network_rules(policy.network)

    with pytest.raises(SandboxCreateError) as excinfo:
        runtime._install_sandbox_host_firewall_rules("sb-host", policy)

    message = excinfo.value.public_message
    assert "Host network mode" in message
    assert "JIUWENBOX_API_TOKEN" in message
    assert ENV_ALLOW_UNPROTECTED_HOST_NETWORK in message
    assert calls
    assert runtime._sandbox_host_firewall_rules == {}


def test_host_mode_installs_and_removes_uid_firewall_rule(monkeypatch) -> None:
    calls: list[list[str]] = []

    def recording(args, **_kwargs):
        calls.append(args)

    runtime = _configured_runtime(monkeypatch, recording)
    runtime._install_sandbox_host_firewall_rules("sb-ok", _host_policy())

    installed = runtime._sandbox_host_firewall_rules["sb-ok"]
    assert installed
    assert any(args[:2] == ["-I", "OUTPUT"] for args in calls)
    assert all("--dport" in args and "8321" in args for args in calls)

    runtime._remove_sandbox_host_firewall_rules("sb-ok")
    assert "sb-ok" not in runtime._sandbox_host_firewall_rules
    assert any(args[:2] == ["-D", "OUTPUT"] for args in calls)


def test_host_mode_firewall_failure_allowed_with_api_token(monkeypatch, caplog) -> None:
    def failing(_args, **_kwargs):
        raise network_mod.NetworkSetupError("Permission denied")

    runtime = _configured_runtime(monkeypatch, failing)
    monkeypatch.setenv("JIUWENBOX_API_TOKEN", "secret-token")

    with caplog.at_level(logging.WARNING):
        runtime._install_sandbox_host_firewall_rules("sb-token", _host_policy())

    assert runtime._sandbox_host_firewall_rules == {}
    assert "JIUWENBOX_API_TOKEN" in caplog.text
    assert "Permission denied" in caplog.text


@pytest.mark.parametrize("value", ["0", "false", "off", "no", ""])
def test_host_mode_weak_opt_out_values_do_not_allow_unprotected(
    monkeypatch, value,
) -> None:
    def failing(_args, **_kwargs):
        raise network_mod.NetworkSetupError("Permission denied")

    runtime = _configured_runtime(monkeypatch, failing)
    monkeypatch.setenv(ENV_ALLOW_UNPROTECTED_HOST_NETWORK, value)

    with pytest.raises(SandboxCreateError):
        runtime._install_sandbox_host_firewall_rules("sb-host", _host_policy())


def test_host_mode_explicit_unsafe_opt_out_allows_and_warns(monkeypatch, caplog) -> None:
    def failing(_args, **_kwargs):
        raise network_mod.NetworkSetupError("Permission denied")

    runtime = _configured_runtime(monkeypatch, failing)
    monkeypatch.setenv(ENV_ALLOW_UNPROTECTED_HOST_NETWORK, "1")

    with caplog.at_level(logging.WARNING):
        runtime._install_sandbox_host_firewall_rules("sb-unsafe", _host_policy())

    assert runtime._sandbox_host_firewall_rules == {}
    assert ENV_ALLOW_UNPROTECTED_HOST_NETWORK in caplog.text
    assert "remain reachable" in caplog.text


def test_empty_protect_ports_still_fails_closed_for_tcp_listener(monkeypatch) -> None:
    def failing(_args, **_kwargs):
        raise AssertionError("iptables must not be called when ports are empty")

    runtime = _configured_runtime(monkeypatch, failing)
    monkeypatch.setenv(process_mod.SERVER_PROTECT_PORTS_ENV, "")

    with pytest.raises(SandboxCreateError) as excinfo:
        runtime._install_sandbox_host_firewall_rules("sb-noports", _host_policy())

    assert process_mod.SERVER_PROTECT_PORTS_ENV in excinfo.value.public_message


def test_unix_socket_listener_skips_tcp_firewall(monkeypatch) -> None:
    calls: list[list[str]] = []

    def recording(args, **_kwargs):
        calls.append(args)

    runtime = _configured_runtime(monkeypatch, recording)
    monkeypatch.setenv(process_mod.LISTEN_URI_ENV, "unix:///tmp/jiuwenbox.sock")

    runtime._install_sandbox_host_firewall_rules("sb-uds", _host_policy())

    assert calls == []
    assert runtime._sandbox_host_firewall_rules == {}


def test_non_host_mode_does_not_program_host_firewall(monkeypatch) -> None:
    calls: list[list[str]] = []

    def recording(args, **_kwargs):
        calls.append(args)

    runtime = _configured_runtime(monkeypatch, recording)
    policy = SecurityPolicy()
    policy.network.mode = NetworkMode.ISOLATED

    runtime._install_sandbox_host_firewall_rules("sb-isolated", policy)

    assert calls == []


def test_create_blocking_cleans_artifacts_when_host_firewall_fails(monkeypatch) -> None:
    runtime = ProcessRuntime()
    policy = _host_policy()
    monkeypatch.setattr(runtime, "_ensure_named_netns", lambda *_args: None)
    monkeypatch.setattr(
        process_mod.network_module, "resolve_host_egress_ipv4", lambda: "127.0.0.1",
    )
    monkeypatch.setattr(runtime, "_policy_binds_for_sandbox", lambda *_args: None)
    failure = SandboxCreateError("host firewall blocked create", diagnostic="detail")
    monkeypatch.setattr(
        runtime,
        "_install_sandbox_host_firewall_rules",
        lambda *_args: (_ for _ in ()).throw(failure),
    )
    cleanup = Mock()
    monkeypatch.setattr(runtime, "_cleanup_sandbox_artifacts", cleanup)

    with pytest.raises(SandboxCreateError):
        runtime.create_blocking("sb-fail", None, policy=policy)

    cleanup.assert_called_once_with("sb-fail", None)


def test_warm_pool_skips_host_network_template(monkeypatch) -> None:
    runtime = ProcessRuntime()
    monkeypatch.setenv("JIUWENBOX_WARM_POOL", "4")

    runtime.start_warm_pool(_host_policy())

    assert runtime._warm_pool is None
    assert runtime._warm_pool_skip_reason == "disabled (host network mode)"


def test_replace_warm_pool_template_stops_pool_for_host_policy(caplog) -> None:
    runtime = ProcessRuntime()
    pool = Mock()
    runtime.attach_warm_pool(pool)

    with caplog.at_level(logging.INFO):
        runtime.replace_warm_pool_template(_host_policy())

    pool.stop.assert_called_once_with()
    pool.replace_template.assert_not_called()
    assert runtime._warm_pool is None
    assert runtime._warm_pool_skip_reason == "disabled (host network mode)"
    assert "host-network creates stay on the cold path" in caplog.text


def test_host_policy_after_warm_pool_hot_update_skips_pool() -> None:
    runtime = ProcessRuntime()
    pool = Mock()
    runtime.attach_warm_pool(pool)

    runtime.replace_warm_pool_template(_host_policy())
    adopted = runtime._try_warm_adopt_blocking(
        "sb-host", _host_policy(), None, None,
    )

    assert adopted is None
    pool.acquire.assert_not_called()


def test_replace_warm_pool_template_restarts_pool_after_host_to_isolated(monkeypatch) -> None:
    from jiuwenbox.server.runtime import warm_pool as warm_pool_mod

    class _FakePool:
        def __init__(self, runtime, template, size):
            self.runtime = runtime
            self.template = template
            self.size = size
            self.started = False

        def start(self) -> None:
            self.started = True

        def stop(self) -> None:
            pass

    runtime = ProcessRuntime()
    monkeypatch.setenv("JIUWENBOX_WARM_POOL", "1")
    monkeypatch.setattr(warm_pool_mod, "WarmPool", _FakePool)
    monkeypatch.setattr(
        process_mod.network_module, "install_shared_host_firewall", lambda *_args, **_kwargs: None,
    )
    runtime.start_warm_pool(_host_policy())
    assert runtime._warm_pool is None
    assert runtime._warm_pool_skip_reason == "disabled (host network mode)"

    isolated = SecurityPolicy()
    runtime.replace_warm_pool_template(isolated)

    assert runtime._warm_pool is not None
    assert runtime._warm_pool.started is True
    assert runtime._warm_pool.template is isolated
    assert runtime._warm_pool_skip_reason == ""

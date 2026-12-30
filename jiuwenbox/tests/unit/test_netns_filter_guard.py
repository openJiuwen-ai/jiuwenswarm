"""Sandbox filter rules must not be programmed in the startup netns."""
# pylint: disable=protected-access

from __future__ import annotations

import pytest

from jiuwenbox.supervisor import network as network_mod
from jiuwenbox.supervisor.network import NetworkSetupError, ResolvedNetworkRules


def _allow() -> ResolvedNetworkRules:
    return ResolvedNetworkRules(default_deny=False)


def test_apply_refuses_startup_netns(monkeypatch) -> None:
    monkeypatch.setattr(network_mod, "_STARTUP_NETNS_ID", "net:[100]")
    monkeypatch.setattr(network_mod, "_read_thread_netns_id", lambda: "net:[100]")

    with pytest.raises(NetworkSetupError, match="host network namespace"):
        network_mod.apply_iptables_rules(
            _allow(),
            _allow(),
            namespace=None,
            bring_up_loopback=False,
        )


def test_flush_refuses_startup_netns(monkeypatch) -> None:
    monkeypatch.setattr(network_mod, "_STARTUP_NETNS_ID", "net:[100]")
    monkeypatch.setattr(network_mod, "_read_thread_netns_id", lambda: "net:[100]")

    with pytest.raises(NetworkSetupError, match="host network namespace"):
        network_mod.flush_filter_rules(namespace=None)


def test_apply_allows_other_thread_netns(monkeypatch) -> None:
    restored: list[str | None] = []

    monkeypatch.setattr(network_mod, "_STARTUP_NETNS_ID", "net:[100]")
    monkeypatch.setattr(network_mod, "_read_thread_netns_id", lambda: "net:[200]")
    monkeypatch.setattr(network_mod, "_can_iptables_restore", lambda _version: True)
    monkeypatch.setattr(network_mod, "_ip6tables_available", lambda _namespace: False)
    monkeypatch.setattr(
        network_mod,
        "_run_iptables_restore",
        lambda *_args, namespace, **_kwargs: restored.append(namespace),
    )

    network_mod.apply_iptables_rules(
        _allow(),
        _allow(),
        namespace=None,
        bring_up_loopback=False,
    )

    assert restored == [None]


def test_named_namespace_skips_host_guard(monkeypatch) -> None:
    restored: list[str | None] = []

    monkeypatch.setattr(network_mod, "_STARTUP_NETNS_ID", "net:[100]")
    monkeypatch.setattr(network_mod, "_read_thread_netns_id", lambda: "net:[100]")
    monkeypatch.setattr(network_mod, "_can_iptables_restore", lambda _version: True)
    monkeypatch.setattr(network_mod, "_ip6tables_available", lambda _namespace: False)
    monkeypatch.setattr(
        network_mod,
        "_run_iptables_restore",
        lambda *_args, namespace, **_kwargs: restored.append(namespace),
    )

    network_mod.apply_iptables_rules(
        _allow(),
        _allow(),
        namespace="jbx-sb",
        bring_up_loopback=False,
    )

    assert restored == ["jbx-sb"]


def test_restore_log_includes_thread_netns(monkeypatch, caplog) -> None:
    monkeypatch.setattr(network_mod, "_STARTUP_NETNS_ID", "net:[100]")
    monkeypatch.setattr(network_mod, "_read_thread_netns_id", lambda: "net:[200]")
    monkeypatch.setattr(network_mod, "_can_iptables_restore", lambda _version: True)
    monkeypatch.setattr(network_mod, "_ip6tables_available", lambda _namespace: False)
    monkeypatch.setattr(network_mod, "_run_iptables_restore", lambda *_args, **_kwargs: None)

    with caplog.at_level("INFO"):
        network_mod.apply_iptables_rules(
            _allow(),
            _allow(),
            namespace=None,
            bring_up_loopback=False,
        )

    assert "Network filter rules restored in ns=net:[200]" in caplog.text
    assert "restored in current" not in caplog.text

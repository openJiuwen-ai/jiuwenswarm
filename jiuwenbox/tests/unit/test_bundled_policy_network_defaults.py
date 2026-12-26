# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Bundled policies must default to deny egress/ingress and block cloud metadata."""

from __future__ import annotations

import ipaddress

import yaml

from jiuwenbox.bundled_configs import configs_dir
from jiuwenbox.models.policy import NetworkRulePolicy, SecurityPolicy
from jiuwenbox.supervisor import network as network_module


def _metadata_ipv4() -> str:
    return f"{ipaddress.IPv4Address(bytes((169, 254, 169, 254)))}/32"


METADATA_IPV4 = _metadata_ipv4()


def _load(name: str) -> SecurityPolicy:
    data = yaml.safe_load((configs_dir() / name).read_text(encoding="utf-8"))
    return SecurityPolicy.model_validate(data)


def test_default_policy_is_default_deny_and_blocks_metadata():
    policy = _load("default-policy.yaml")
    assert policy.network.mode.value == "isolated"
    assert policy.network.egress.default == "deny"
    assert policy.network.ingress.default == "deny"
    assert METADATA_IPV4 in policy.network.egress.blocked_ips


def test_enterprise_policy_is_default_deny_and_blocks_metadata():
    policy = _load("enterprise-policy.yaml")
    assert policy.network.mode.value == "isolated"
    assert policy.network.egress.default == "deny"
    assert policy.network.ingress.default == "deny"
    assert policy.network.egress.allowed_domains == []
    assert policy.network.egress.allowed_ips == []
    assert policy.network.egress.allowed_ports == []
    assert policy.network.egress.blocked_ips == [METADATA_IPV4]


def test_lite_policy_keeps_shared_egress_deny_and_metadata_block():
    policy = _load("lite-policy.yaml")
    assert policy.runtime == "lite"
    assert policy.network.mode.value == "isolated"
    assert policy.network.egress.default == "deny"
    assert policy.network.egress.blocked_ips == [METADATA_IPV4]


def test_default_deny_renders_loopback_ingress_and_conditional_dns(monkeypatch):
    # Explicit allow/deny rendering rules for the ingress loopback path.
    v4: list[str] = []
    v6: list[str] = []
    egress = network_module.ResolvedNetworkRules(default_deny=True, allow_dns=False)
    ingress = network_module.ResolvedNetworkRules(default_deny=True)
    render = getattr(network_module, "_render_direction_rules")
    render(v4, v6, egress, ingress)
    assert any(line == "-A INPUT -i lo -j ACCEPT" for line in v4)
    assert any(line == "-A INPUT -i lo -j ACCEPT" for line in v6)
    assert not any("--dport 53 -j ACCEPT" in line for line in v4)

    # _apply_ingress_rules path (non-restore) also accepts loopback first.
    calls: list[list[str]] = []
    monkeypatch.setattr(
        network_module, "_run_iptables_both",
        lambda args, namespace=None: calls.append(list(args)),
    )
    monkeypatch.setattr(network_module, "_run_iptables_for_ip", lambda *a, **k: None)
    getattr(network_module, "_apply_ingress_rules")(ingress, namespace="ns")
    assert calls[0] == ["-A", "INPUT", "-i", "lo", "-j", "ACCEPT"]


def test_only_policies_with_allowed_domains_enable_dns_exception(monkeypatch):
    ip_only = network_module.build_network_rules(NetworkRulePolicy(default="deny"))
    assert ip_only.allow_dns is False

    monkeypatch.setattr(network_module, "resolve_domains", lambda *_a, **_k: [])
    domain_policy = NetworkRulePolicy(default="deny", allowed_domains=["example.com"])
    assert network_module.build_network_rules(domain_policy).allow_dns is True


def test_lite_default_policy_denies_tcp53(monkeypatch):
    from jiuwenbox.enclio._proxy import _egress_allows
    from jiuwenbox.server.runtime.lite import _egress_rules_from_policy

    policy = _load("lite-policy.yaml")
    rules = _egress_rules_from_policy(policy)
    assert rules.default_deny is True
    assert rules.allow_dns is False
    public_ip = str(ipaddress.IPv4Address(bytes((203, 0, 113, 10))))
    assert _egress_allows(public_ip, 53, rules) is False

    monkeypatch.setattr(network_module, "resolve_domains", lambda *_a, **_k: [])
    domain_policy = _load("lite-policy.yaml")
    domain_policy = domain_policy.model_copy(deep=True)
    domain_policy.network.egress.allowed_domains = ["example.com"]
    domain_rules = _egress_rules_from_policy(domain_policy)
    assert domain_rules.allow_dns is True
    assert _egress_allows(public_ip, 53, domain_rules) is True

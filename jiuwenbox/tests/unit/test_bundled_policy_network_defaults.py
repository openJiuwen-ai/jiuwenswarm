# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Bundled policies must default to deny egress/ingress and block cloud metadata."""

from __future__ import annotations

import yaml

from jiuwenbox.bundled_configs import configs_dir
from jiuwenbox.models.policy import SecurityPolicy

METADATA_IPV4 = "169.254.169.254/32"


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

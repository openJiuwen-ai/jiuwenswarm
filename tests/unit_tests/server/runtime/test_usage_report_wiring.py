# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""usage_report_wiring：AgentServer 侧用量上报仓储装配。"""

from __future__ import annotations

import pytest

import jiuwenswarm.server.runtime.workspace.usage_report_wiring as wiring
from jiuwenswarm.gateway.config.enterprise.access import (
    clear_enterprise_record_repositories,
    get_enterprise_record_repository,
)


@pytest.fixture(autouse=True)
def _clean_registry():
    clear_enterprise_record_repositories()
    yield
    clear_enterprise_record_repositories()


def test_wire_non_enterprise_returns_false(monkeypatch):
    monkeypatch.setattr(wiring, "is_enterprise", lambda: False)
    assert wiring.wire_workspace_usage_repository() is False
    assert get_enterprise_record_repository("workspace_quota_usage") is None


def test_wire_enterprise_injects_repository(monkeypatch):
    monkeypatch.setattr(wiring, "is_enterprise", lambda: True)
    assert wiring.wire_workspace_usage_repository() is True
    repo = get_enterprise_record_repository("workspace_quota_usage")
    assert repo is not None


def test_wire_is_idempotent(monkeypatch):
    monkeypatch.setattr(wiring, "is_enterprise", lambda: True)
    assert wiring.wire_workspace_usage_repository() is True
    first = get_enterprise_record_repository("workspace_quota_usage")
    assert wiring.wire_workspace_usage_repository() is True
    assert get_enterprise_record_repository("workspace_quota_usage") is first


def test_unwire_clears_repository(monkeypatch):
    monkeypatch.setattr(wiring, "is_enterprise", lambda: True)
    wiring.wire_workspace_usage_repository()
    wiring.unwire_workspace_usage_repository()
    assert get_enterprise_record_repository("workspace_quota_usage") is None
    # 幂等：未注入时再清一次不报错
    wiring.unwire_workspace_usage_repository()

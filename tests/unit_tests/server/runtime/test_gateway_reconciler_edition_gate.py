# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""register_workspace_web_methods 的用量统计启动按部署形态分流。"""

from __future__ import annotations

from typing import Any

import jiuwenswarm.gateway.channel_manager.web.web_method_register.workspace as wsreg
import jiuwenswarm.server.runtime.workspace.usage_reconciler as reconciler


class _Channel:
    def __init__(self) -> None:
        self.registered: list[str] = []

    def register_method(self, name: str, fn: Any) -> None:
        self.registered.append(name)


def test_enterprise_gateway_does_not_start_reconciler(monkeypatch):
    started: list[bool] = []
    monkeypatch.setattr(wsreg, "is_enterprise", lambda: True)
    monkeypatch.setattr(reconciler, "start_usage_reconciler", lambda: started.append(True))
    channel = _Channel()
    wsreg.register_workspace_web_methods(channel, agent_client=None)
    assert started == []
    assert channel.registered == [
        "workspace.tree",
        "workspace.usage",
        "workspace.entries.delete",
        "workspace.preview",
        "workspace.download",
    ]


def test_personal_gateway_starts_reconciler(monkeypatch):
    started: list[bool] = []
    monkeypatch.setattr(wsreg, "is_enterprise", lambda: False)
    monkeypatch.setattr(reconciler, "start_usage_reconciler", lambda: started.append(True))
    wsreg.register_workspace_web_methods(_Channel(), agent_client=None)
    assert started == [True]

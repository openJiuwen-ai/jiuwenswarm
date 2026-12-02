# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""TUI ``/model add`` 与 ``models.list`` 的采样参数契约回归。

不变量：
1. 缺省**不写** ``temperature``——采样参数一律不预置，由端点默认值兜底；
2. ``model_name`` 的回退（``target`` -> ``model_name``）必须先于任何下游读取；
3. ``models.list`` 回显如实反映配置：未设置时为 ``None``，不兜底成具体数值。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.gateway.channel_manager.tui.tui_connect import (
    CliHandlersBindParams,
    register_cli_handlers,
)

MAAS_BASE = "https://officeace.cn-southwest-2.huaweicloud-agentarts.com/v2"
MOONSHOT_BASE = "https://api.moonshot.cn/v1"


class _TuiChannel:
    def __init__(self) -> None:
        self.local_handlers: dict[str, dict[str, object]] = {}
        self.responses: list[dict] = []

    def register_local_handler(self, path, method, handler) -> None:
        self.local_handlers.setdefault(path, {})[method] = handler

    async def send_response(self, _ws, req_id, *, ok, payload=None, error=None, code=None):
        self.responses.append(
            {"id": req_id, "ok": ok, "payload": payload or {}, "error": error, "code": code}
        )


class _AgentClient:
    """``agent_client`` 可以是一个带 ``value`` 的包装，与真实装配一致。"""

    def __init__(self) -> None:
        self.requests: list[object] = []
        self.value = SimpleNamespace(send_request=self._send_request)

    async def _send_request(self, request):
        self.requests.append(request)
        return SimpleNamespace(ok=True, payload={})


def _install_config_harness(monkeypatch: pytest.MonkeyPatch) -> dict:
    """把 config 读写替换成内存实现，捕获真正落盘的 defaults 列表。"""
    store: dict = {"models": {"defaults": []}}

    monkeypatch.setattr(
        "jiuwenswarm.gateway.channel_manager.tui.tui_connect.update_config",
        lambda mutate: mutate(store),
    )
    monkeypatch.setattr(
        "jiuwenswarm.gateway.channel_manager.tui.tui_connect.get_config",
        lambda: store,
    )
    monkeypatch.setattr(
        "jiuwenswarm.gateway.channel_manager.tui.tui_connect.resolve_env_vars",
        lambda value: value,
    )
    return store


async def _run_add(channel, params) -> None:
    await channel.local_handlers["/tui"]["command.model"](
        object(), "req-model-add", {"action": "add_model", **params}, "session-1"
    )


@pytest.fixture()
def channel(monkeypatch: pytest.MonkeyPatch):
    store = _install_config_harness(monkeypatch)
    ch = _TuiChannel()
    register_cli_handlers(
        CliHandlersBindParams(channel=ch, agent_client=_AgentClient(), path="/tui")
    )
    return ch, store


@pytest.mark.asyncio
async def test_model_add_omits_temperature_by_default(channel):
    """/model add 只带 target 时默认不写 temperature（由端点默认值兜底）。"""
    ch, store = channel
    await _run_add(
        ch,
        {
            "target": "kimi-k2.6",
            "config": {
                "api_base": MAAS_BASE,
                "api_key": "k",
                "model_provider": "openai",
            },
        },
    )

    assert ch.responses[-1]["ok"] is True, ch.responses[-1]
    entry = store["models"]["defaults"][-1]
    assert entry["model_client_config"]["model_name"] == "kimi-k2.6"
    assert "temperature" not in entry["model_config_obj"]


@pytest.mark.asyncio
async def test_official_endpoint_omits_temperature(channel):
    """非固定温度端点不写 temperature —— 与服务端默认值一致，避免被端点拒收。"""
    ch, store = channel
    await _run_add(
        ch,
        {
            "target": "kimi-k2.6",
            "config": {
                "api_base": MOONSHOT_BASE,
                "api_key": "k",
                "model_provider": "openai",
            },
        },
    )

    entry = store["models"]["defaults"][-1]
    assert "temperature" not in entry["model_config_obj"]


@pytest.mark.asyncio
async def test_other_models_omit_temperature(channel):
    ch, store = channel
    await _run_add(
        ch,
        {
            "target": "glm-5.3",
            "config": {
                "api_base": MAAS_BASE,
                "api_key": "k",
                "model_provider": "openai",
            },
        },
    )

    entry = store["models"]["defaults"][-1]
    assert "temperature" not in entry["model_config_obj"]


@pytest.mark.asyncio
async def test_explicit_temperature_is_not_overridden(channel):
    """显式配置的温度优先——收敛只作用于「缺省值」这一条路径。"""
    ch, store = channel
    await _run_add(
        ch,
        {
            "target": "kimi-k2.6",
            "config": {
                "api_base": MAAS_BASE,
                "api_key": "k",
                "model_provider": "openai",
                "model_config_obj": {"temperature": 0.3},
            },
        },
    )

    entry = store["models"]["defaults"][-1]
    assert entry["model_config_obj"]["temperature"] == 0.3


@pytest.mark.asyncio
async def test_models_list_echoes_unset_temperature_as_none(channel):
    """回显不得残留假默认值：未配置 temperature 时必须是 None。

    写盘条目不含该键，回显若兜底成 0.95，用户会看到与真实配置不符的值，
    且与 web 通道同名回显（缺省 None）语义冲突。
    """
    ch, store = channel
    await _run_add(
        ch,
        {
            "target": "kimi-k2.6",
            "config": {"api_base": MAAS_BASE, "api_key": "k", "model_provider": "openai"},
        },
    )
    assert "temperature" not in store["models"]["defaults"][-1]["model_config_obj"]

    await ch.local_handlers["/tui"]["models.list"](object(), "req-list", {}, "session-1")
    payload = ch.responses[-1]
    assert payload["ok"] is True, payload
    rows = payload["payload"]["models"]
    assert rows, payload
    assert rows[0]["temperature"] is None, f"回显残留假默认: {rows[0]['temperature']!r}"

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``models.list`` 实例键契约：同名多实例可区分、旧配置字段不变。

覆盖 R1（列表返回同名实例 + ``model_key``/``display_name``）、
R2（旧单模型配置输出与旧一致）、R3（后端按实例键解析到目标实例）、
R4（``model_key`` 与 adapter 缓存注册键同源，含 tip ``default_headers`` 场景）。
"""

from __future__ import annotations

import copy

import pytest

from jiuwenswarm.common.config import compute_model_keys
from jiuwenswarm.gateway.channel_manager.web.app_web_handlers import (
    WebHandlersBindParams,
    _register_web_handlers,
)

_API_BASE = "http://model-gateway.example/v1"
_MAAS_API_BASE = "https://modelarts-maas.cn/v1"
_LEGACY_FIELDS = {
    "model_name",
    "api_base",
    "api_key",
    "model_provider",
    "temperature",
    "reasoning_level",
    "is_default",
    "alias",
    "origin_index",
    "context_window_tokens",
}


class _FakeWebChannel:
    def __init__(self) -> None:
        self.methods: dict[str, object] = {}
        self.responses: list[dict] = []

    def register_method(self, name, handler):
        self.methods[name] = handler

    def on_connect(self, handler):
        self.connect_handler = handler

    async def send_response(self, ws, req_id, *, ok, payload=None, error=None, code=None):
        self.responses.append(
            {"id": req_id, "ok": ok, "payload": payload, "error": error, "code": code}
        )


def _mcc(
    model_name: str,
    tenant: str | None = None,
    api_key: str = "dummy",
    api_base: str = _API_BASE,
    headers: dict | None = None,
) -> dict:
    mcc: dict = {
        "api_base": api_base,
        "api_key": api_key,
        "model_name": model_name,
        "client_provider": "OpenAI",
        "timeout": 360,
        "verify_ssl": False,
    }
    if headers is not None:
        mcc["custom_headers"] = dict(headers)
    elif tenant is not None:
        mcc["custom_headers"] = {"X-Tenant": tenant}
    return mcc


def _entry(
    model_name: str,
    *,
    alias: str | None = None,
    is_default: bool | None = None,
    tenant: str | None = None,
    temperature: float = 0.6,
    api_key: str = "dummy",
    api_base: str = _API_BASE,
    headers: dict | None = None,
) -> dict:
    entry: dict = {
        "model_client_config": _mcc(
            model_name,
            tenant,
            api_key=api_key,
            api_base=api_base,
            headers=headers,
        ),
        "model_config_obj": {"temperature": temperature, "max_tokens": 32768},
        "modalities": "text",
    }
    if alias is not None:
        entry["alias"] = alias
    if is_default is not None:
        entry["is_default"] = is_default
    return entry


def _same_name_instances() -> list[dict]:
    return [
        _entry(
            "deepseek",
            alias="deepseek-v4-flash(384超节点-512k)",
            is_default=True,
            tenant="a",
        ),
        _entry(
            "deepseek",
            alias="deepseek-v4-flash(标准-128k)",
            is_default=False,
            tenant="b",
        ),
        _entry("MiniMax-M4", alias="MiniMax-M4", is_default=True),
    ]


async def _models_list_payload(monkeypatch, entries: list[dict]) -> dict:
    """用真实 ``get_default_models`` + 真实 handler 产出 models.list payload。"""
    channel = _FakeWebChannel()
    monkeypatch.setattr(
        "jiuwenswarm.gateway.channel_manager.web.app_web_handlers.get_config",
        lambda: {"models": {"defaults": entries}},
    )
    monkeypatch.setattr(
        "jiuwenswarm.gateway.channel_manager.web.app_web_handlers.is_enterprise",
        lambda: False,
    )
    _register_web_handlers(WebHandlersBindParams(channel=channel))

    await channel.methods["models.list"](object(), "req-models", {}, "sess-1")

    response = channel.responses[-1]
    assert response["ok"] is True, response
    return response["payload"]


@pytest.mark.asyncio
async def test_same_name_instances_listed_with_model_key(monkeypatch):
    payload = await _models_list_payload(monkeypatch, _same_name_instances())

    models = payload["models"]
    assert len(models) == 3
    assert [m["model_key"] for m in models] == [
        "deepseek#0",
        "deepseek#1",
        "MiniMax-M4#0",
    ]
    assert [m["display_name"] for m in models] == [
        "deepseek-v4-flash(384超节点-512k)",
        "deepseek-v4-flash(标准-128k)",
        "MiniMax-M4",
    ]
    assert [m["alias"] for m in models] == [m["display_name"] for m in models]
    assert [m["origin_index"] for m in models] == [0, 1, 2]
    assert [m["is_default"] for m in models] == [True, False, True]
    assert payload["active_model"] == "deepseek"


@pytest.mark.asyncio
async def test_missing_alias_falls_back_to_display_name_with_ordinal(monkeypatch):
    entries = [
        _entry("deepseek", is_default=True, tenant="a"),
        _entry("deepseek", is_default=False, tenant="b"),
    ]

    payload = await _models_list_payload(monkeypatch, entries)

    models = payload["models"]
    assert [m["model_key"] for m in models] == ["deepseek#0", "deepseek#1"]
    assert [m["display_name"] for m in models] == ["deepseek #0", "deepseek #1"]


@pytest.mark.asyncio
async def test_payload_does_not_leak_custom_headers_or_instance_id(monkeypatch):
    payload = await _models_list_payload(monkeypatch, _same_name_instances())

    for row in payload["models"]:
        assert "custom_headers" not in row
        assert "serv_id" not in row
        assert "X-Tenant" not in repr(row)


@pytest.mark.asyncio
async def test_legacy_single_model_payload_keeps_old_fields(monkeypatch):
    entries = [_entry("deepseek", alias="deepseek-v4-flash", is_default=True, tenant="a")]

    payload = await _models_list_payload(monkeypatch, entries)

    assert len(payload["models"]) == 1
    row = payload["models"][0]
    # 旧字段一个不少（新增字段只追加）
    assert _LEGACY_FIELDS <= set(row)
    assert row["model_name"] == "deepseek"
    assert row["alias"] == "deepseek-v4-flash"
    assert row["is_default"] is True
    assert row["origin_index"] == 0
    assert row["model_key"] == "deepseek#0"
    assert row["display_name"] == "deepseek-v4-flash"
    assert payload["active_model"] == "deepseek"


@pytest.mark.asyncio
async def test_equivalent_credentials_do_not_expose_phantom_index(monkeypatch):
    entries = [
        _entry("deepseek", alias="deepseek-v4-flash", is_default=True, tenant="a"),
        _entry("deepseek", alias="deepseek-v4-flash", is_default=False, tenant="a"),
        _entry("MiniMax-M4", alias="MiniMax-M4", is_default=True),
    ]

    payload = await _models_list_payload(monkeypatch, entries)

    keys = [m["model_key"] for m in payload["models"]]
    assert keys == ["deepseek#0", "deepseek#0", "MiniMax-M4#0"]
    assert "deepseek#1" not in keys


def _bare_adapter():
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
    adapter._model = None
    adapter._model_cache = {}
    adapter._model_name_to_keys = {}
    adapter._model_identity_to_keys = {}
    adapter._model_identity_owners = {}
    adapter._model_entry_by_ref = {}
    adapter._tier_model_cache = {}
    return adapter


def _registered_keys(entries: list[dict]) -> list[str]:
    adapter = _bare_adapter()
    counter: dict[str, int] = {}
    for entry in copy.deepcopy(entries):
        adapter._register_model_cache_entry(entry, counter)
    return [key for key in adapter._model_cache if "#" in key]


@pytest.fixture
def no_tip_headers(monkeypatch):
    """隔离进程 tip default_headers，避免环境差异影响凭证指纹。"""
    import jiuwenswarm.common.local_env_config as local_env_config

    monkeypatch.setattr(local_env_config, "read_default_headers", lambda: {})
    return None


@pytest.fixture
def tip_headers(monkeypatch):
    """注入非空 tip default_headers（MaaS 条目会合并进 custom_headers）。"""
    import jiuwenswarm.common.local_env_config as local_env_config

    headers = {"Authorization": "Basic tip-token", "X-Trace": "tip"}
    monkeypatch.setattr(local_env_config, "read_default_headers", lambda: headers)
    return headers


class TestInstanceKeyMatchesBackendCache:
    """R3/R4：列表 ``model_key`` 与 adapter 缓存注册键同源、可精确解析。"""

    def test_registered_cache_keys_equal_list_model_keys(self, no_tip_headers):
        entries = _same_name_instances()

        assert _registered_keys(entries) == compute_model_keys(entries)

    def test_equivalent_credentials_register_once(self, no_tip_headers):
        entries = [
            _entry("deepseek", alias="deepseek-v4-flash", is_default=True, tenant="a"),
            _entry("deepseek", alias="deepseek-v4-flash", is_default=False, tenant="a"),
        ]

        assert _registered_keys(entries) == ["deepseek#0"]

    def test_resolve_model_by_instance_key_routes_to_target_tenant(self, no_tip_headers):
        entries = _same_name_instances()
        adapter = _bare_adapter()
        counter: dict[str, int] = {}
        for entry in copy.deepcopy(entries):
            adapter._register_model_cache_entry(entry, counter)

        def _tenant(name: str) -> str | None:
            model = adapter._resolve_model_by_name(name)
            assert model is not None
            headers = model.model_client_config.custom_headers or {}
            return headers.get("X-Tenant")

        assert _tenant("deepseek#0") == "a"
        assert _tenant("deepseek#1") == "b"
        assert _tenant("deepseek-v4-flash(标准-128k)") == "b"
        # 纯 model_name 仍是组默认（首条）语义，与旧行为一致
        assert _tenant("deepseek") == "a"

    def test_invalid_entry_between_valid_entries_keeps_indexes_aligned(self, no_tip_headers):
        entries = [
            _entry("deepseek", alias="d-valid-a", is_default=True, tenant="a"),
            _entry("deepseek", alias="d-invalid", is_default=False, tenant="b", api_key=""),
            _entry("deepseek", alias="d-valid-c", is_default=False, tenant="c"),
        ]
        adapter = _bare_adapter()
        counter: dict[str, int] = {}
        for entry in copy.deepcopy(entries):
            adapter._register_model_cache_entry(entry, counter)

        listed_keys = compute_model_keys(entries)
        # 无效条目（空 api_key）构建失败不登记缓存，但仍占用同名序号，
        # 使其后有效条目的 model_key 与列表侧一致（#2 而非 #1）。
        assert listed_keys == ["deepseek#0", "deepseek#1", "deepseek#2"]
        registered = [key for key in adapter._model_cache if "#" in key]
        assert registered == ["deepseek#0", "deepseek#2"]
        assert adapter._model_cache["deepseek#2"] is adapter._resolve_model_by_name("deepseek#2")
        model_c = adapter._resolve_model_by_name(listed_keys[2])
        assert model_c is not None
        assert (model_c.model_client_config.custom_headers or {}).get("X-Tenant") == "c"

    def test_two_explicit_defaults_plain_name_routes_to_first_default(self, no_tip_headers):
        entries = [
            _entry("deepseek", alias="d-default-a", is_default=True, tenant="a"),
            _entry("deepseek", alias="d-default-b", is_default=True, tenant="b"),
        ]
        adapter = _bare_adapter()
        counter: dict[str, int] = {}
        for entry in copy.deepcopy(entries):
            adapter._register_model_cache_entry(entry, counter)

        assert [key for key in adapter._model_cache if "#" in key] == ["deepseek#0", "deepseek#1"]
        plain = adapter._resolve_model_by_name("deepseek")
        assert plain is not None
        assert (plain.model_client_config.custom_headers or {}).get("X-Tenant") == "a"
        assert adapter._model_cache["deepseek"] is adapter._model_cache["deepseek#0"]


class TestInstanceKeyMatchesBackendCacheWithTipHeaders:
    """tip ``default_headers`` 合并后列表侧与 adapter 侧指纹同源（不漂移）。"""

    def test_tip_authorization_override_collapses_equivalent_instances(self, tip_headers):
        # 两条仅自有 Authorization 不同：合并 tip 后实际凭证等价，应复用同一序号。
        entries = [
            _entry(
                "deepseek",
                alias="deepseek-v4-flash",
                is_default=True,
                api_key="dummy",
                api_base=_MAAS_API_BASE,
                headers={"Authorization": "Basic one", "X-Tenant": "a"},
            ),
            _entry(
                "deepseek",
                alias="deepseek-v4-flash-std",
                is_default=False,
                api_key="dummy",
                api_base=_MAAS_API_BASE,
                headers={"Authorization": "Basic two", "X-Tenant": "a"},
            ),
        ]

        registered = _registered_keys(entries)

        assert registered == ["deepseek#0"]
        assert compute_model_keys(entries) == ["deepseek#0", "deepseek#0"]

    def test_distinct_non_auth_headers_keep_separate_keys(self, tip_headers):
        entries = [
            _entry(
                "deepseek",
                alias="deepseek-v4-flash(384超节点-512k)",
                is_default=True,
                api_key="dummy",
                api_base=_MAAS_API_BASE,
                headers={"X-Tenant": "a"},
            ),
            _entry(
                "deepseek",
                alias="deepseek-v4-flash(标准-128k)",
                is_default=False,
                api_key="dummy",
                api_base=_MAAS_API_BASE,
                headers={"X-Tenant": "b"},
            ),
            _entry(
                "MiniMax-M4",
                alias="MiniMax-M4",
                is_default=True,
                api_key="dummy",
                api_base=_MAAS_API_BASE,
            ),
        ]

        assert _registered_keys(entries) == compute_model_keys(entries)
        assert compute_model_keys(entries) == ["deepseek#0", "deepseek#1", "MiniMax-M4#0"]

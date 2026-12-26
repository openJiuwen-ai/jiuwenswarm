# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for ``type="agentarts-memory"`` checkpointer wiring (PR11881 配置/工厂入口复用).

覆盖：类型白名单与解析优先级、conf 构建（env 覆盖 / 白名单 / 无本地键）、
日志脱敏、进程内 endpoint 去重、以及指向模拟 AgentArts 远端的真实读写路径
（真实 ``AgentSession`` step 保存与销毁重建）。默认行为（persistence）不变。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
import pytest_asyncio
from aiohttp import web

from openjiuwen.core.foundation.llm.schema.message import AssistantMessage, UserMessage
from openjiuwen.core.session.checkpointer import CheckpointerFactory
from openjiuwen.core.session.checkpointer.checkpointer import CheckpointerConfig
from openjiuwen.core.session.config.base import Config
from openjiuwen.core.session.internal.agent import AgentSession

from jiuwenswarm.server.runtime.agent_adapter.deep import checkpoint_db


@pytest.fixture(autouse=True)
def _clean_checkpoint_env_and_singleton(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Isolate env vars, process singletons, and jiuwenswarm home across tests."""
    prev_default = CheckpointerFactory._default_checkpointer
    for env_name in (
        "CHECKPOINT_TYPE",
        "CHECKPOINT_DB_TYPE",
        "AGENTARTS_MEMORY_DATA_ENDPOINT",
        "AGENTARTS_MEMORY_BASE_URL",
        "AGENTARTS_MEMORY_SPACE_ID",
        "HUAWEICLOUD_SDK_MEMORY_API_KEY",
        "AGENTARTS_MEMORY_API_KEY",
        "AGENTARTS_CHECKPOINTER_EXTRACT_ENABLED",
        "JIUWENSWARM_EDITION",
    ):
        monkeypatch.delenv(env_name, raising=False)
    # 把 jiuwenswarm home / 数据目录指到临时目录，避免写用户家目录
    monkeypatch.setenv("JIUWENSWARM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "data"))
    checkpoint_db.reset_shared_checkpoint_for_tests()
    yield
    checkpoint_db.reset_shared_checkpoint_for_tests()
    CheckpointerFactory.set_default_checkpointer(prev_default)


# --------------------------------------------------------------------- mock remote


class _StoredSession:
    def __init__(self, meta: dict) -> None:
        self.meta = meta
        self.deleted = False
        self.rows: list[dict] = []
        self.receipts: dict[str, dict] = {}


class MockAgentArtsServer:
    """按 api-memory-access.yml 契约子集实现的进程内 AgentArts 数据面。"""

    def __init__(self) -> None:
        self.sessions: dict[str, _StoredSession] = {}
        self._runner: web.AppRunner | None = None
        self.base_url = ""

    async def start(self) -> str:
        app = web.Application()
        app.router.add_post("/v1/core/spaces/{space_id}/sessions", self._create)
        app.router.add_get("/v1/core/spaces/{space_id}/sessions/{sid}", self._get)
        app.router.add_delete("/v1/core/spaces/{space_id}/sessions/{sid}", self._delete)
        app.router.add_post("/v1/core/spaces/{space_id}/sessions/{sid}/messages", self._add)
        app.router.add_get("/v1/core/spaces/{space_id}/sessions/{sid}/messages", self._list)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        host, port = self._runner.addresses[0][:2]
        self.base_url = f"http://127.0.0.1:{port}"
        return self.base_url

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    @staticmethod
    def _error(status: int, code: str, message: str) -> web.Response:
        return web.json_response({"error_code": code, "error_msg": message}, status=status)

    async def _create(self, request: web.Request) -> web.Response:
        body = await request.json()
        sid = body.get("id") or ""
        if sid in self.sessions:
            return self._error(409, "AgentArts.01020006", "session already exists")
        self.sessions[sid] = _StoredSession(meta=body.get("meta") or {})
        return web.json_response({"id": sid, "meta": body.get("meta") or {}}, status=201)

    async def _get(self, request: web.Request) -> web.Response:
        stored = self.sessions.get(request.match_info["sid"])
        if stored is None or stored.deleted:
            return self._error(404, "AgentArts.01020005", "session does not exist")
        return web.json_response({"id": request.match_info["sid"], "meta": stored.meta})

    async def _delete(self, request: web.Request) -> web.Response:
        stored = self.sessions.get(request.match_info["sid"])
        if stored is None or stored.deleted:
            return self._error(404, "AgentArts.01020005", "session does not exist")
        stored.deleted = True
        return web.Response(status=204)

    async def _add(self, request: web.Request) -> web.Response:
        raw = await request.read()
        body = json.loads(raw)
        stored = self.sessions.get(request.match_info["sid"])
        if stored is None or stored.deleted:
            return self._error(404, "AgentArts.01020005", "session does not exist")
        key = body.get("idempotency_key")
        if key and key in stored.receipts:
            receipt = stored.receipts[key]
            if receipt["digest"] != hashlib.sha256(raw).hexdigest():
                return self._error(409, "AgentArts.01020006", "idempotency_key reused with different content")
            first, count = receipt["first"], receipt["count"]
            return web.json_response(
                {"messages": [self._row(stored, r) for r in stored.rows[first:first + count]], "count": count},
                status=201,
            )
        last_seq = len(stored.rows)
        if body.get("prev_seq") != last_seq:
            return self._error(
                409, "AgentArts.01020006",
                f"prev_seq={body['prev_seq']} does not match current seq={last_seq}",
            )
        first = last_seq
        for message in body["messages"]:
            stored.rows.append(json.loads(json.dumps(message)))
        if key:
            stored.receipts[key] = {
                "digest": hashlib.sha256(raw).hexdigest(),
                "first": first,
                "count": len(body["messages"]),
            }
        return web.json_response(
            {"messages": [self._row(stored, r) for r in stored.rows[first:]], "count": len(body["messages"])},
            status=201,
        )

    async def _list(self, request: web.Request) -> web.Response:
        stored = self.sessions.get(request.match_info["sid"])
        if stored is None or stored.deleted:
            return self._error(404, "AgentArts.01020005", "session does not exist")
        limit = int(request.query.get("limit", 20))
        offset = int(request.query.get("offset", 0))
        rows = [self._row(stored, r, index=i) for i, r in enumerate(stored.rows)]
        page = rows[offset:offset + limit]
        return web.json_response(
            {"items": page, "total": len(rows), "limit": limit, "offset": offset,
             "has_more": offset + len(page) < len(rows)}
        )

    def _row(self, stored: _StoredSession, row: dict, index: int | None = None) -> dict:
        seq = (index if index is not None else stored.rows.index(row)) + 1
        response = {"id": row["id"], "session_id": "", "seq": seq, "role": row["role"],
                    "parts": row["parts"], "skip_extract": row.get("skip_extract", False)}
        meta = row.get("meta")
        if isinstance(meta, str):
            response["meta"] = json.loads(meta)
        return response


@pytest_asyncio.fixture
async def mock_server():
    server = MockAgentArtsServer()
    await server.start()
    yield server
    await server.stop()


# --------------------------------------------------------------------- config wiring


def test_agentarts_is_supported_and_default_unchanged():
    assert "agentarts-memory" in checkpoint_db.SUPPORTED_CHECKPOINT_TYPES
    # 默认行为不变
    assert checkpoint_db.get_configured_checkpoint_type(config={}) == "persistence"
    assert checkpoint_db.get_configured_checkpoint_type(config={"checkpointer": {"type": "jsonl"}}) == "jsonl"
    assert checkpoint_db.get_configured_checkpoint_type(
        config={"checkpointer": {"type": "agentarts-memory"}}
    ) == "agentarts-memory"


def test_env_checkpoint_type_selects_agentarts(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CHECKPOINT_TYPE", "AGENTARTS-MEMORY")
    assert checkpoint_db.get_configured_checkpoint_type(
        config={"checkpointer": {"type": "persistence"}}
    ) == "agentarts-memory"


def test_build_conf_agentarts_env_overrides_and_no_local_keys(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("AGENTARTS_MEMORY_DATA_ENDPOINT", "https://agentarts.example.com")
    monkeypatch.setenv("AGENTARTS_MEMORY_SPACE_ID", "space-42")
    monkeypatch.setenv("HUAWEICLOUD_SDK_MEMORY_API_KEY", "secret-token")
    conf = checkpoint_db.build_checkpointer_conf(
        "agentarts-memory", tmp_path / "checkpoint", tenant_scope=("svc-1", "agent-1")
    )
    assert conf == {
        "base_url": "https://agentarts.example.com",
        "space_id": "space-42",
        "api_key": "secret-token",
    }
    # 无本地目录副作用（agentarts 不 mkdir checkpoint 目录）
    assert not (tmp_path / "checkpoint").exists()


def test_build_conf_agentarts_extract_env_switch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    # DSH_AGENTARTS_MEMORY_EXTRACT_ENABLED：true/1 → True，false/0 → False，
    # 未设置 → 不注入键（沿用 yaml conf 或默认），非法值快速失败。
    monkeypatch.setenv("AGENTARTS_CHECKPOINTER_EXTRACT_ENABLED", "true")
    conf = checkpoint_db.build_checkpointer_conf("agentarts-memory", tmp_path)
    assert conf["extract_enabled"] is True
    monkeypatch.setenv("AGENTARTS_CHECKPOINTER_EXTRACT_ENABLED", "0")
    conf = checkpoint_db.build_checkpointer_conf(
        "agentarts-memory", tmp_path, config={"checkpointer": {"conf": {"extract_enabled": True}}}
    )
    assert conf["extract_enabled"] is False  # env 优先于 yaml
    monkeypatch.setenv("AGENTARTS_CHECKPOINTER_EXTRACT_ENABLED", "yes")
    with pytest.raises(ValueError, match="EXTRACT_ENABLED"):
        checkpoint_db.build_checkpointer_conf("agentarts-memory", tmp_path)


def test_build_conf_api_key_legacy_fallback_matrix(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """agentarts-memory 凭据回退矩阵：SDK 名非空优先 / 仅旧名 / 空值 / 无 env 显式配置。"""
    for var in ("HUAWEICLOUD_SDK_MEMORY_API_KEY", "AGENTARTS_MEMORY_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    # 1) 仅旧名：回退生效
    monkeypatch.setenv("AGENTARTS_MEMORY_API_KEY", "legacy-key")
    conf = checkpoint_db.build_checkpointer_conf("agentarts-memory", tmp_path)
    assert conf["api_key"] == "legacy-key"

    # 2) 新旧同时：SDK 名非空优先
    monkeypatch.setenv("HUAWEICLOUD_SDK_MEMORY_API_KEY", "sdk-key")
    conf = checkpoint_db.build_checkpointer_conf("agentarts-memory", tmp_path)
    assert conf["api_key"] == "sdk-key"

    # 3) SDK 名为空串 + 旧名非空：仍回退旧名
    monkeypatch.setenv("HUAWEICLOUD_SDK_MEMORY_API_KEY", "  ")
    conf = checkpoint_db.build_checkpointer_conf("agentarts-memory", tmp_path)
    assert conf["api_key"] == "legacy-key"

    # 4) 两者皆无 env + yaml 显式配置：conf 原样保留（env 覆盖规则不倒置）
    monkeypatch.delenv("HUAWEICLOUD_SDK_MEMORY_API_KEY", raising=False)
    monkeypatch.delenv("AGENTARTS_MEMORY_API_KEY", raising=False)
    conf = checkpoint_db.build_checkpointer_conf(
        "agentarts-memory", tmp_path, config={"checkpointer": {"conf": {"api_key": "yaml-key"}}}
    )
    assert conf["api_key"] == "yaml-key"


def test_build_conf_agentarts_yaml_passthrough_and_env_wins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.delenv("HUAWEICLOUD_SDK_MEMORY_API_KEY", raising=False)
    conf = checkpoint_db.build_checkpointer_conf(
        "agentarts-memory",
        tmp_path,
        config={"checkpointer": {"conf": {
            "base_url": "https://from-yaml.example.com",
            "space_id": "sp",
            "api_key": "yaml-token",
            "timeout_seconds": 5.0,
        }}},
    )
    assert conf["base_url"] == "https://from-yaml.example.com"
    assert conf["api_key"] == "yaml-token"
    assert conf["timeout_seconds"] == 5.0
    monkeypatch.setenv("HUAWEICLOUD_SDK_MEMORY_API_KEY", "env-wins")
    conf2 = checkpoint_db.build_checkpointer_conf(
        "agentarts-memory", tmp_path, config={"checkpointer": {"conf": {"api_key": "yaml-token"}}}
    )
    assert conf2["api_key"] == "env-wins"


def test_log_target_never_leaks_token():
    target = checkpoint_db.format_checkpointer_log_target(
        "agentarts-memory", {"base_url": "https://x", "space_id": "sp", "api_key": "secret"}
    )
    assert "secret" not in target
    assert "space=sp" in target and "base_url=https://x" in target


# --------------------------------------------------------------------- factory / reuse


@pytest.mark.asyncio
async def test_create_or_reuse_single_flight_concurrent(mock_server):
    """同键并发 create 走 single-flight：只有一个真实 create，全部拿到同一实例。"""
    import asyncio

    conf = {
        "base_url": mock_server.base_url,
        "space_id": "space-1",
        "api_key": "t0",
        "allow_insecure_http": True,
        "timeout_seconds": 5.0,
    }
    create_calls = []
    real_create = checkpoint_db._create_agentarts_checkpointer

    async def _slow_create(conf_, key_):
        create_calls.append(conf_)
        await asyncio.sleep(0.05)  # 拉长 create 窗口，放大并发竞态
        return await real_create(conf_, key_)

    monkey = pytest.MonkeyPatch()
    monkey.setattr(checkpoint_db, "_create_agentarts_checkpointer", _slow_create)

    monkey = pytest.MonkeyPatch()
    monkey.setattr(checkpoint_db, "_create_agentarts_checkpointer", _slow_create)
    try:
        results = await asyncio.gather(
            *[checkpoint_db.create_or_reuse_checkpointer("agentarts-memory", dict(conf)) for _ in range(5)]
        )
    finally:
        monkey.undo()
    assert len(create_calls) == 1, "concurrent same-key create must be single-flight"
    assert all(r is results[0] for r in results)
    await results[0].close()


@pytest.mark.asyncio
async def test_closed_cached_instance_is_rebuilt(mock_server):
    """缓存实例 close 后（HTTP 会话已关），同键再取必须重建新实例。"""
    conf = {
        "base_url": mock_server.base_url,
        "space_id": "space-1",
        "api_key": "t0",
        "allow_insecure_http": True,
        "timeout_seconds": 5.0,
    }
    first = await checkpoint_db.create_or_reuse_checkpointer("agentarts-memory", conf)
    await first._client._http()  # 触发 HTTP 会话建立（惰性）
    await first.close()
    second = await checkpoint_db.create_or_reuse_checkpointer("agentarts-memory", dict(conf))
    assert second is not first
    await second.close()


@pytest.mark.asyncio
async def test_create_or_reuse_dedupes_per_endpoint(mock_server, monkeypatch: pytest.MonkeyPatch):
    conf = {
        "base_url": mock_server.base_url,
        "space_id": "space-1",
        "api_key": "t0",
        "allow_insecure_http": True,
        "timeout_seconds": 5.0,
    }
    first = await checkpoint_db.create_or_reuse_checkpointer("agentarts-memory", conf)
    second = await checkpoint_db.create_or_reuse_checkpointer("agentarts-memory", dict(conf))
    assert first is second
    third = await checkpoint_db.create_or_reuse_checkpointer(
        "agentarts-memory", {**conf, "space_id": "space-2"}
    )
    assert third is not first
    rotated = await checkpoint_db.create_or_reuse_checkpointer("agentarts-memory", {**conf, "api_key": "t1"})
    assert rotated is not first
    await rotated.close()
    await first.close()
    await third.close()


@pytest.mark.asyncio
async def test_factory_creates_agentarts_checkpointer(mock_server):
    import openjiuwen.extensions.checkpointer.agentarts  # noqa: F401 - provider registration

    cp = await CheckpointerFactory.create(
        CheckpointerConfig(type="agentarts-memory", conf={
            "base_url": mock_server.base_url,
            "space_id": "space-1",
            "api_key": "t",
            "allow_insecure_http": True,
        })
    )
    from openjiuwen.extensions.checkpointer.agentarts import AgentArtsCheckpointer

    assert isinstance(cp, AgentArtsCheckpointer)
    await cp.close()


@pytest.mark.asyncio
async def test_missing_required_conf_fails_fast():
    import openjiuwen.extensions.checkpointer.agentarts  # noqa: F401 - provider registration

    with pytest.raises(ValueError, match="base_url"):
        await CheckpointerFactory.create(CheckpointerConfig(type="agentarts-memory", conf={}))


@pytest.mark.asyncio
async def test_http_endpoint_rejected_without_opt_in(mock_server):
    import openjiuwen.extensions.checkpointer.agentarts  # noqa: F401 - provider registration

    with pytest.raises(ValueError, match="https"):
        await CheckpointerFactory.create(CheckpointerConfig(type="agentarts-memory", conf={
            "base_url": mock_server.base_url,
            "space_id": "space-1",
            "api_key": "t",
        }))


# --------------------------------------------------------------------- real flow via wiring


def _agent_session(sid: str = "s1", aid: str | None = "agent-1") -> AgentSession:
    session = AgentSession(session_id=sid, config=Config())
    session.agent_id = Mock(return_value=aid)
    return session


def _set_messages(session: AgentSession, messages) -> None:
    session.state().update_global({"context": {"cid": {"messages": list(messages), "offload_messages": {}}}})


def _contents(session: AgentSession) -> list:
    state = session.state().get_global("context") or {}
    return list((state.get("cid") or {}).get("messages", []))


@pytest.mark.asyncio
async def test_full_wiring_lifecycle_survives_rebuild(mock_server):
    """经 PR11881 入口创建的 checkpointer：真实 step 保存 → 销毁重建恢复。"""
    conf = {
        "base_url": mock_server.base_url,
        "space_id": "space-1",
        "api_key": "t",
        "allow_insecure_http": True,
        "timeout_seconds": 5.0,
    }
    cp = await checkpoint_db.create_or_reuse_checkpointer("agentarts-memory", conf)
    writer = _agent_session()
    await cp.pre_agent_execute(writer, None)
    assert cp.begin_agent_steps(writer) is None
    _set_messages(writer, [UserMessage(content="问题"), AssistantMessage(content="回答一")])
    await cp.save_agent_step(writer, 0, query="问题")
    _set_messages(writer, [UserMessage(content="问题"), AssistantMessage(content="回答一"), AssistantMessage(content="回答二")])
    await cp.save_agent_step(writer, 1, query="问题")
    await cp.end_agent_steps(writer, interrupted=False)
    await cp.close()

    # “新进程”：清掉进程内缓存，重新经入口创建
    checkpoint_db.reset_shared_checkpoint_for_tests()
    rebuilt_conf = dict(conf)
    rebuilt = await checkpoint_db.create_or_reuse_checkpointer("agentarts-memory", rebuilt_conf)
    reader = _agent_session()
    await rebuilt.pre_agent_execute(reader, None)
    assert [m.content for m in _contents(reader)] == ["问题", "回答一", "回答二"]
    assert rebuilt.peek_agent_step_resume(reader) is None
    assert await rebuilt.session_exists("s1") is True
    await rebuilt.close()


class TestAuthoritativeBackendPropagation:
    """Spec 2：agentarts-memory 权威后端初始化异常必须向上传播，禁止静默回退。"""

    # 显式 asyncio mark：本仓 pytest.ini 为 --asyncio-mode=auto，但检视环境
    # 剥离 addopts 后是 strict 模式——不显式标记会导致收集即失败。
    pytestmark = pytest.mark.asyncio

    async def test_agentarts_memory_failure_propagates_not_falls_back(self, monkeypatch, tmp_path):
        from unittest.mock import AsyncMock

        from jiuwenswarm.server.runtime.agent_adapter import interface_deep

        monkeypatch.setenv("CHECKPOINT_TYPE", "AGENTARTS-MEMORY")
        monkeypatch.setenv("AGENTARTS_MEMORY_DATA_ENDPOINT", "https://x")
        monkeypatch.setenv("AGENTARTS_MEMORY_SPACE_ID", "s")
        monkeypatch.setenv("HUAWEICLOUD_SDK_MEMORY_API_KEY", "k")

        # 非 ValueError 的初始化故障（例如网络 / 内部错误）也必须传播
        create_mock = AsyncMock(side_effect=RuntimeError("agentarts control plane unreachable"))
        # interface_deep 以 from-import 绑定这两个名字：patch 目标是它的命名空间
        monkeypatch.setattr(interface_deep, "create_or_reuse_checkpointer", create_mock)
        # shared 回退必须被旁路：断言它从未被 await（避免二次 create 同样抛错误判）
        shared_mock = AsyncMock(return_value=object())
        monkeypatch.setattr(interface_deep, "ensure_persistent_checkpointer", shared_mock)

        import asyncio

        adapter = object.__new__(interface_deep.JiuWenSwarmDeepAdapter)
        adapter._checkpointer = None
        adapter._checkpoint_init_lock = asyncio.Lock()
        with pytest.raises(RuntimeError, match="control plane unreachable"):
            await interface_deep.JiuWenSwarmDeepAdapter.set_checkpoint(adapter)
        assert adapter._checkpointer is None  # 未静默绑定 shared checkpointer
        shared_mock.assert_not_awaited()

    async def test_agentarts_memory_uses_shared_constant(self):
        from jiuwenswarm.server.runtime.agent_adapter.deep.checkpoint_db import (
            CHECKPOINT_TYPE_AGENTARTS_MEMORY,
            SUPPORTED_CHECKPOINT_TYPES,
        )

        assert CHECKPOINT_TYPE_AGENTARTS_MEMORY == "agentarts-memory"
        assert CHECKPOINT_TYPE_AGENTARTS_MEMORY in SUPPORTED_CHECKPOINT_TYPES

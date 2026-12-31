# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""AgentArts checkpointer 端到端集成测试（真实云端，无 mock）。

覆盖 jiuwenswarm 的真实装配链路与 agent-core AgentArtsCheckpointer 的跨进程
恢复（"沙箱销毁后仅凭 session_id + 凭据完整重建"目标）：

    env（CHECKPOINT_TYPE / AGENTARTS_MEMORY_DATA_ENDPOINT / SPACE_ID /
    HUAWEICLOUD_SDK_MEMORY_API_KEY / AGENTARTS_CHECKPOINTER_EXTRACT_ENABLED）
        → get_configured_checkpoint_type → build_checkpointer_conf
        → create_or_reuse_checkpointer → AgentArtsCheckpointer
        → 真实 AgentArts Session/Messages 写读

两阶段跨进程：同一测试文件按 ``AGENTARTS_E2E_PHASE=write|read`` 分两次
进程调用运行（e2e runner 负责拉起两个独立进程），中间共享一个状态文件。

凭据来源：``AGENTARTS_E2E_KEY_FILE``（JSON：api_key + space_id），默认
``~/.config/agentarts-e2e-key.json``；缺失时整文件 skip（CI 不依赖网络）。
"""

import asyncio
import json
import os
import secrets
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_KEY_FILE = Path(os.environ.get("AGENTARTS_E2E_KEY_FILE", str(Path.home() / ".config/agentarts-e2e-key.json")))
_STATE_FILE = Path(os.environ.get("AGENTARTS_E2E_STATE_FILE", "/tmp/agentarts-e2e-state.json"))
_DATA_ENDPOINT = os.environ.get(
    "AGENTARTS_MEMORY_DATA_ENDPOINT", "https://memory.cn-southwest-2.huaweicloud-agentarts.com"
)


def _load_credentials() -> dict:
    if not _KEY_FILE.is_file():
        pytest.skip(f"credentials not found: {_KEY_FILE} (set AGENTARTS_E2E_KEY_FILE)")
    data = json.loads(_KEY_FILE.read_text())
    if not data.get("api_key") or not data.get("space_id"):
        pytest.skip(f"credentials incomplete in {_KEY_FILE}")
    return data


def _apply_checkpoint_env(monkeypatch: pytest.MonkeyPatch, creds: dict) -> None:
    """设置 jiuwenswarm 产品装配读到的全部环境变量（SDK 原生名 + 提取开关）。"""
    monkeypatch.setenv("CHECKPOINT_TYPE", "agentarts-memory")
    monkeypatch.setenv("AGENTARTS_MEMORY_DATA_ENDPOINT", _DATA_ENDPOINT)
    monkeypatch.setenv("AGENTARTS_MEMORY_SPACE_ID", creds["space_id"])
    monkeypatch.setenv("HUAWEICLOUD_SDK_MEMORY_API_KEY", creds["api_key"])
    monkeypatch.setenv("AGENTARTS_CHECKPOINTER_EXTRACT_ENABLED", "true")
    # 隔离 jiuwenswarm home，避免污染用户目录
    monkeypatch.setenv("JIUWENSWARM_HOME", str(_STATE_FILE.parent / "jws-home"))


async def _build_checkpointer_via_jiuwenswarm(tmp_path: Path):
    """走 jiuwenswarm 真实装配入口（env → type → conf → checkpointer）。"""
    from jiuwenswarm.server.runtime.agent_adapter.deep import checkpoint_db

    config = {"checkpointer": {"type": "persistence", "conf": {}}}  # env 必须压过 yaml 默认
    assert checkpoint_db.get_configured_checkpoint_type(config) == "agentarts-memory"
    conf = checkpoint_db.build_checkpointer_conf("agentarts-memory", tmp_path / "cp", config=config)
    assert conf["base_url"] == _DATA_ENDPOINT
    assert conf["extract_enabled"] is True
    cp = await checkpoint_db.create_or_reuse_checkpointer("agentarts-memory", conf)
    # 同进程同配置复用（WeakValueDictionary 去重）
    cp2 = await checkpoint_db.create_or_reuse_checkpointer("agentarts-memory", dict(conf))
    assert cp2 is cp
    return cp


def _session_kit():
    from openjiuwen.core.foundation.llm.schema.message import AssistantMessage, ToolMessage, UserMessage
    from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
    from openjiuwen.core.session.config.base import Config
    from openjiuwen.core.session.internal.agent import AgentSession
    from unittest.mock import Mock

    class _Kit:
        @staticmethod
        def agent_session(sid: str) -> AgentSession:
            session = AgentSession(session_id=sid, config=Config())
            session.agent_id = Mock(return_value="agent-e2e")
            return session

        @staticmethod
        def set_messages(session: AgentSession, messages) -> None:
            session.state().update_global(
                {"context": {"cid": {"messages": list(messages), "offload_messages": {}}}}
            )

        @staticmethod
        def contents(session: AgentSession) -> list:
            state = session.state().get_global("context") or {}
            return list((state.get("cid") or {}).get("messages", []))

    return _Kit(), UserMessage, AssistantMessage, ToolMessage, ToolCall


class TestWritePhase:
    async def test_write_conversation_and_nonce(self, monkeypatch, tmp_path):
        """进程 A：真实装配 → 写两轮对话（含工具调用）+ 随机校验码 → 退出。"""
        creds = _load_credentials()
        _apply_checkpoint_env(monkeypatch, creds)
        nonce = secrets.token_hex(16)
        sid = f"jws-e2e-{secrets.token_hex(6)}"

        cp = await _build_checkpointer_via_jiuwenswarm(tmp_path)
        kit, UserMessage, AssistantMessage, ToolMessage, ToolCall = _session_kit()
        session = kit.agent_session(sid)

        await cp.pre_agent_execute(session, None)
        assert cp.begin_agent_steps(session) is None
        call = ToolCall(id="call-e2e", type="function", name="search", arguments=f'{{"nonce": "{nonce}"}}')
        kit.set_messages(session, [
            UserMessage(content=f"e2e nonce: {nonce}"),
            AssistantMessage(content="calling tool", tool_calls=[call]),
        ])
        await cp.save_agent_step(session, 0, query=f"e2e nonce: {nonce}")
        kit.set_messages(session, [
            UserMessage(content=f"e2e nonce: {nonce}"),
            AssistantMessage(content="calling tool", tool_calls=[call]),
            ToolMessage(content=f"tool result for {nonce}", tool_call_id="call-e2e"),
        ])
        await cp.save_agent_step(session, 1, query=f"e2e nonce: {nonce}")
        # 末轮的单消息 append 增量包含投影，skip_extract=false。
        kit.set_messages(session, [
            UserMessage(content=f"e2e nonce: {nonce}"),
            AssistantMessage(content="calling tool", tool_calls=[call]),
            ToolMessage(content=f"tool result for {nonce}", tool_call_id="call-e2e"),
            AssistantMessage(content=f"acknowledged {nonce}"),
        ])
        await cp.save_agent_step(session, 2, query=f"e2e nonce: {nonce}")
        await cp.end_agent_steps(session, interrupted=False)  # 落 final
        await cp.close()

        _STATE_FILE.write_text(json.dumps({"session_id": sid, "nonce": nonce}))
        print(f"[e2e-write] session={sid} nonce={nonce[:8]}...")


class TestReadPhase:
    async def test_recover_in_new_process_and_append(self, monkeypatch, tmp_path):
        """进程 B：同 env 同 session_id → 状态逐字段恢复 → 续写一轮。"""
        if not _STATE_FILE.is_file():
            pytest.skip(f"run write phase first (state file {_STATE_FILE} missing)")
        state = json.loads(_STATE_FILE.read_text())
        sid, nonce = state["session_id"], state["nonce"]
        creds = _load_credentials()
        _apply_checkpoint_env(monkeypatch, creds)

        cp = await _build_checkpointer_via_jiuwenswarm(tmp_path)
        kit, UserMessage, AssistantMessage, _, _ = _session_kit()
        reader = kit.agent_session(sid)
        await cp.pre_agent_execute(reader, None)

        restored = kit.contents(reader)
        contents = [m.content for m in restored]
        assert contents == [
            f"e2e nonce: {nonce}",
            "calling tool",
            f"tool result for {nonce}",
            f"acknowledged {nonce}",
        ], contents
        tool_calls = restored[1].tool_calls
        assert tool_calls[0].id == "call-e2e"
        assert tool_calls[0].arguments == f'{{"nonce": "{nonce}"}}'
        assert restored[2].tool_call_id == "call-e2e"
        assert cp.peek_agent_step_resume(reader) is None  # final 已落盘
        await cp.close()

        # 续写一轮（新进程继续追加）
        cp2 = await _build_checkpointer_via_jiuwenswarm(tmp_path)
        writer = kit.agent_session(sid)
        await cp2.pre_agent_execute(writer, None)
        kit.set_messages(
            writer, restored + [UserMessage(content="continue"), AssistantMessage(content=f"continued {nonce}")]
        )
        await cp2.save_agent_step(writer, 2, query="continue")
        await cp2.end_agent_steps(writer, interrupted=False)
        await cp2.close()
        print(f"[e2e-read] recovered+appended session={sid}")

    async def test_remote_rows_and_extraction_flags(self, monkeypatch):
        """数据面直查：行身份（hmsg-N）与 extract 标志（projected 行 false）。"""
        if not _STATE_FILE.is_file():
            pytest.skip("run write phase first")
        state = json.loads(_STATE_FILE.read_text())
        creds = _load_credentials()
        import aiohttp

        from openjiuwen.extensions.checkpointer.agentarts.message_codec import remote_session_id

        rid = remote_session_id(state["session_id"])
        async with aiohttp.ClientSession(
            headers={"Authorization": f"Bearer {creds['api_key']}"}
        ) as http:
            rows: list[dict] = []
            offset = 0
            while True:
                url = f"{_DATA_ENDPOINT}/v1/core/spaces/{creds['space_id']}/sessions/{rid}/messages"
                async with http.get(
                    url, params={"sort_by": "seq", "order": "asc", "limit": 100, "offset": offset}
                ) as r:
                    assert r.status == 200, await r.text()
                    page = await r.json()
                items = page.get("items") or []
                rows.extend(items)
                offset += len(items)
                if not page.get("has_more"):
                    break

        assert rows, "remote session has no rows"
        assert all(row["id"] == f"hmsg-{i}" for i, row in enumerate(rows)), [r["id"] for r in rows]
        seqs = [row["seq"] for row in rows]
        assert seqs == list(range(1, len(rows) + 1))

        def harness_of(row: dict) -> dict:
            meta = row.get("meta")
            return json.loads(meta)["harness"] if isinstance(meta, str) else (meta or {}).get("harness", {})

        # standard 布局：全部行 encoding=standard；投影行（首 part 非 data）承载
        # reset/append/多 delta 的确定新消息，多消息帧不再丢失上下文。
        projected = []
        roles_preserved = 0
        for row in rows:
            harness = harness_of(row)
            assert harness.get("encoding") == "standard", (row["id"], harness.get("encoding"))
            parts = row.get("parts") or []
            is_projected = bool(parts) and parts[0].get("type") != "data"
            if is_projected:
                projected.append(row)
                assert parts[0]["type"] in ("text", "tool_call", "tool_result"), row["id"]
                assert row["skip_extract"] is False, row["id"]
                # 云端保留 part.role 时断言外层角色；剥离属已知边界（计数记录）
                part_roles = [p.get("role") for p in parts if p.get("type") != "data"]
                if all(isinstance(r, str) for r in part_roles):
                    roles_preserved += 1
                    expected = part_roles[0] if len(set(part_roles)) == 1 else "system"
                    assert row["role"] == expected, (row["id"], row["role"], part_roles)
            else:
                # 纯 data 行（空 final / snapshot）永不参与提取
                assert row["skip_extract"] is True, row["id"]
                assert harness.get("visibility") == "runtime", row["id"]
        # reset 帧的用户输入 + 工具结果帧 + 总结帧都必须进入提取面
        assert len(projected) >= 3, [r["id"] for r in projected]
        # 云端可能剥离 part.role（已知边界）：user 陈述按内容 + 角色（保留时）判定
        assert any(
            p.get("role") in (None, "user") and "nonce" in str(p.get("text", ""))
            for r in projected for p in r["parts"]
        ), "user statement (reset frame) must be projected"
        if roles_preserved:
            print(f"[e2e-remote] cloud preserves part.role on {roles_preserved}/{len(projected)} rows")
        else:
            print("[e2e-remote] cloud strips part.role (known boundary); outer roles only")
        print(f"[e2e-remote] rows={len(rows)} projected={len(projected)} session={rid}")


class TestMemoryExtractionAndRecall:
    """记忆提取与召回（Space 需开启 memory_extract_enabled + semantic 内置策略）。

    提取链路：会话日志流的 projected 行（skip_extract=false）→ 平台异步
    extraction → consolidation（semantic 策略）→ 长期记忆。本组测试写入带
    明确可提取事实的对话，等待提取完成，然后验证：
      1. Space 长期记忆中出现该事实（list_memories）；
      2. 语义召回（search_memories）能按相关查询命中它。
    异步提取默认最多等待 420 秒，可通过 AGENTARTS_E2E_EXTRACT_TIMEOUT 调整。
    """

    _EXTRACT_TIMEOUT = int(os.environ.get("AGENTARTS_E2E_EXTRACT_TIMEOUT", "420"))
    _POLL_SECONDS = 10

    @staticmethod
    def _unwrap(item: dict) -> dict:
        """列表接口返回裸记忆对象；搜索接口返回 {record, score} 包装。"""
        return item.get("record") if isinstance(item.get("record"), dict) else item

    @classmethod
    def _record_text(cls, item: dict) -> str:
        record = cls._unwrap(item)
        content = record.get("content") or ""
        if isinstance(content, str) and content.startswith("{"):
            try:
                parsed = json.loads(content)
                content = parsed.get("fact", content)
            except ValueError:
                pass
        return str(content)

    async def _session_memories(self, creds: dict, session_id: str) -> list[dict]:
        """只取本轮 session_id 的记忆（记忆顶层 session_id 即原始会话 id）。"""
        import aiohttp

        url = f"{_DATA_ENDPOINT}/v1/core/spaces/{creds['space_id']}/memories"
        async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {creds['api_key']}"}) as http:
            async with http.get(url, params={"limit": 20, "session_id": session_id}) as r:
                assert r.status == 200, await r.text()
                body = await r.json()
        return body.get("items") or []

    async def _wait_for_memory(self, creds: dict, session_id: str, keywords: tuple) -> list[dict] | None:
        """轮询直到本轮 session 的提取产物覆盖全部关键词（无全局回退）。"""
        import time as _time

        deadline = _time.monotonic() + self._EXTRACT_TIMEOUT
        while _time.monotonic() < deadline:
            items = await self._session_memories(creds, session_id)
            texts = [self._record_text(i) for i in items]
            if all(any(kw in t for t in texts) for kw in keywords):
                return items
            await asyncio.sleep(self._POLL_SECONDS)
        return None

    async def test_conversation_log_yields_long_term_memory_and_recall(self, monkeypatch, tmp_path):
        creds = _load_credentials()
        _apply_checkpoint_env(monkeypatch, creds)
        secret = secrets.token_hex(8)
        # 用户陈述一个明确、可提取的个人事实（semantic 策略目标形态）
        statement = (
            f"我在做端到端测试，我的测试代号是 {secret}，我住在杭州，"
            "平时用 openjiuwen 框架写智能体。"
        )
        sid = f"jws-e2e-mem-{secrets.token_hex(6)}"

        # 1) 两段式写入（用户陈述与助手回复分帧）：
        #    首帧 reset 只含 user 陈述 → 单角色行（外层 role=user、text 投影），
        #    用户陈述的可提取性无歧义；次帧 append 助手非回声回复（外层
        #    role=assistant）。混合 system 行的云端归因不在本用例证明范围
        #    （part.role 被云侧剥离，见 phase 2 边界输出）。
        cp = await _build_checkpointer_via_jiuwenswarm(tmp_path)
        kit, UserMessage, AssistantMessage, _, _ = _session_kit()
        session = kit.agent_session(sid)
        await cp.pre_agent_execute(session, None)
        cp.begin_agent_steps(session)
        kit.set_messages(session, [UserMessage(content=statement)])
        await cp.save_agent_step(session, 0, query=statement)
        kit.set_messages(session, [
            UserMessage(content=statement),
            # 非回声回复：不含城市 / 框架 / 陈述内容，提取只能来自 user 帧
            AssistantMessage(content="好的，已记录。"),
        ])
        await cp.save_agent_step(session, 1, query=statement)
        await cp.end_agent_steps(session, interrupted=False)
        await cp.close()
        print(f"[e2e-mem] wrote conversation session={sid} secret={secret[:6]}...")

        # 2) 等待异步提取产出长期记忆（含 secret 的事实）
        items = await self._wait_for_memory(creds, sid, (secret, "杭州", "openjiuwen"))
        assert items is not None, (
            f"session {sid} memories missing keywords after {self._EXTRACT_TIMEOUT}s; "
            "check space memory_extract_enabled / semantic strategy / skip_extract rows"
        )
        # 本轮提取产物 record 精确校验：代号 / 城市 / 框架全部来自用户陈述帧
        texts = [self._record_text(i) for i in items]
        assert any(secret in t for t in texts), texts
        assert any("杭州" in t for t in texts), texts
        assert any("openjiuwen" in t for t in texts), texts
        assert not any("好的，已记录" in t for t in texts), texts  # 助手回声不得成为事实
        assert all(i.get("session_id") == sid for i in items), [i.get("session_id") for i in items]
        assert all(i.get("id") for i in items), [i.get("id") for i in items]  # 空 id 会让 None in {...} 假阳性
        this_run_ids = {i.get("id") for i in items}
        assert None not in this_run_ids
        print(f"[e2e-mem] extraction produced {len(items)} memories (session={sid}, ids={len(this_run_ids)})")

        # 3) 语义召回（严格归属）：每项命中必须来自本轮 session_id 提取的
        #    record 集合（按结果项的 id / session_id 判定）；旧轮同文本记忆
        #    （如更早的"杭州"）命中不算数——负例断言防全局关键词假阳性。
        import aiohttp

        url = f"{_DATA_ENDPOINT}/v1/core/spaces/{creds['space_id']}/memories/search"
        expectations = [
            ("用户住在哪个城市", ("杭州",)),
            ("用户用什么框架写智能体", ("openjiuwen",)),
            ("用户的测试代号是什么", (secret,)),
        ]
        failures = []
        foreign_seen_total = 0
        for query, keywords in expectations:
            async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {creds['api_key']}"}) as http:
                # 服务端 search 支持 session_id 过滤：直接限定本轮会话，
                # 杜绝旧轮同文本记忆挤占 top 席位；top_k=5 评估真实排序质量
                async with http.post(url, json={"query": query, "top_k": 5, "session_id": sid}) as r:
                    assert r.status == 200, await r.text()
                    body = await r.json()
            results = body.get("results") or []
            this_run_hits = []
            foreign_same_text = []
            for item in results:
                text = self._record_text(item)
                if not any(kw in text for kw in keywords):
                    continue
                record = self._unwrap(item)
                if record.get("id") in this_run_ids or record.get("session_id") == sid:
                    this_run_hits.append(record.get("id"))
                else:
                    foreign_same_text.append((record.get("id"), record.get("session_id")))
            foreign_seen_total += len(foreign_same_text)
            # 负例核心判据：当旧轮同文本记忆混进 top5 时，本轮命中仍必须存在
            #（两者并存证明归属判定真实区分了来源，而非全局关键词碰巧命中）
            if foreign_same_text:
                assert this_run_hits, (
                    f"query {query!r}: only foreign same-text records hit; "
                    f"this-session records missing from top5"
                )
            print(
                f"[e2e-recall] query={query!r} top{len(results)} "
                f"this_run={len(this_run_hits)} foreign_same_text={len(foreign_same_text)}"
            )
            if not this_run_hits:
                failures.append((query, [self._record_text(i) for i in results]))
        assert not failures, f"semantic recall missed this-session records: {failures}"
        if foreign_seen_total:
            print(f"[e2e-recall] {foreign_seen_total} foreign same-text records correctly excluded")

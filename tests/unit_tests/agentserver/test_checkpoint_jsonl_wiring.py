# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for M3 checkpointer backend switching, tenant isolation, and jsonl product flows."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from openjiuwen.core.foundation.llm import AssistantMessage, ToolMessage, UserMessage
from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.core.session.checkpointer import CheckpointerFactory
from openjiuwen.core.session.checkpointer.checkpointer import CheckpointerConfig
from openjiuwen.core.session.checkpointer.jsonl import JsonlCheckpointer
from openjiuwen.core.session.checkpointer.jsonl.lock import SessionFileLock
from openjiuwen.core.session.checkpointer.persistence import PersistenceCheckpointer
from openjiuwen.core.session.config.base import Config
from openjiuwen.core.session.internal.agent import AgentSession
from openjiuwen.core.single_agent import create_agent_session
from openjiuwen.core.single_agent.interrupt.response import InterruptRequest
from openjiuwen.core.single_agent.interrupt.state import (
    INTERRUPTION_KEY,
    ToolInterruptEntry,
    ToolInterruptionState,
)
from openjiuwen.core.single_agent.schema.agent_card import AgentCard
from openjiuwen.harness.rails.interrupt.confirm_rail import ConfirmPayload
from openjiuwen.harness.schema.state import _SESSION_STATE_KEY

from jiuwenswarm.agents.harness.common.rails.stream_event_rail import (
    _EARLY_CHECKPOINT_EXTRA_KEY,
    JiuSwarmStreamEventRail,
)
from jiuwenswarm.agents.harness.common.session_ops_service import (
    copy_session_state,
    fork_session,
    rewind_session_context,
)
from jiuwenswarm.common.config import cleanup_override_against_template
from jiuwenswarm.common.utils import _deep_merge, load_yaml_dict
from jiuwenswarm.server.runtime.agent_adapter import interface_deep as iface
from jiuwenswarm.server.runtime.agent_adapter.deep import checkpoint_db
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)
from jiuwenswarm.server.runtime.session.permission_interrupt_cancel import (
    settle_persisted_cancelled_confirm_interrupt,
)
from jiuwenswarm.server.runtime.skill_turbo.resume_context import (
    ResumeContextManager,
    set_skill_turbo_id,
)


@pytest.fixture(autouse=True)
def _clean_checkpoint_env_and_singleton(monkeypatch: pytest.MonkeyPatch):
    """Isolate env vars, process singleton, and default checkpointer across tests."""
    prev_default = CheckpointerFactory._default_checkpointer
    for env_name in (
        "CHECKPOINT_TYPE",
        "CHECKPOINT_DB_TYPE",
        "CHECKPOINT_JSONL_ROOT",
        "CHECKPOINT_JSONL_MAX_SEGMENT_BYTES",
        "CHECKPOINT_JSONL_MAX_SEGMENT_EVENTS",
        "JIUWENSWARM_EDITION",
    ):
        monkeypatch.delenv(env_name, raising=False)
    checkpoint_db.reset_shared_checkpoint_for_tests()
    yield
    checkpoint_db.reset_shared_checkpoint_for_tests()
    CheckpointerFactory.set_default_checkpointer(prev_default)


def _make_adapter(
    *,
    user_workspace_dir: Path | None = None,
    service_id: str | None = "svc_default",
    agent_id: str | None = "agent_default",
) -> JiuWenSwarmDeepAdapter:
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._checkpointer = None
    adapter._checkpoint_init_lock = asyncio.Lock()
    adapter._stream_event_rail = None
    adapter._env_service_id = service_id
    adapter._env_agent_id = agent_id
    adapter._service_id = service_id
    adapter._agent_id = agent_id
    if user_workspace_dir is not None:
        adapter._user_workspace_dir = user_workspace_dir
    return adapter


async def _close_checkpointer_if_possible(cp: object) -> None:
    if cp is None:
        return
    close = getattr(cp, "close", None)
    if callable(close):
        await close()
        return
    kv_store = getattr(cp, "_kv_store", None)
    engine = getattr(kv_store, "engine", None)
    dispose = getattr(engine, "dispose", None)
    if callable(dispose):
        await dispose()


# ---------------------------------------------------------------------------
# 1. Configuration resolution, priority, orthogonality & config.yaml template
# ---------------------------------------------------------------------------


def test_get_configured_checkpoint_type_priority(monkeypatch: pytest.MonkeyPatch):
    # Default when neither env nor config is set
    assert checkpoint_db.get_configured_checkpoint_type(config={}) == "persistence"

    # YAML takes effect when env is unset
    assert (
        checkpoint_db.get_configured_checkpoint_type(
            config={"checkpointer": {"type": "jsonl"}}
        )
        == "jsonl"
    )

    # Env CHECKPOINT_TYPE overrides YAML
    monkeypatch.setenv("CHECKPOINT_TYPE", "JSONL")
    assert (
        checkpoint_db.get_configured_checkpoint_type(
            config={"checkpointer": {"type": "persistence"}}
        )
        == "jsonl"
    )


def test_get_configured_checkpoint_type_rejects_unsupported_backends(
    monkeypatch: pytest.MonkeyPatch,
):
    with pytest.raises(ValueError, match=r"Unsupported checkpointer type 'redis'.*jsonl"):
        checkpoint_db.get_configured_checkpoint_type(
            config={"checkpointer": {"type": "redis"}}
        )

    monkeypatch.setenv("CHECKPOINT_TYPE", "redis")
    with pytest.raises(ValueError, match=r"Unsupported checkpointer type 'redis'"):
        checkpoint_db.get_configured_checkpoint_type(config={})

    monkeypatch.setenv("CHECKPOINT_TYPE", "unknown_backend")
    with pytest.raises(
        ValueError, match=r"Unsupported checkpointer type 'unknown_backend'"
    ):
        checkpoint_db.get_configured_checkpoint_type(config={})


@pytest.mark.asyncio
async def test_set_checkpoint_propagates_value_error_without_shared_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    shared_called = False

    async def _fail_if_fallback_called():
        nonlocal shared_called
        shared_called = True
        raise AssertionError("ensure_persistent_checkpointer must not be called on ValueError")

    monkeypatch.setattr(iface, "ensure_persistent_checkpointer", _fail_if_fallback_called)

    # 1. Invalid env var (CHECKPOINT_JSONL_MAX_SEGMENT_BYTES) must fail fast, not fall back.
    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    monkeypatch.setenv("CHECKPOINT_JSONL_MAX_SEGMENT_BYTES", "not-an-int")
    adapter_bad_env = _make_adapter(
        user_workspace_dir=tmp_path / "ws1",
        service_id="svc_a",
        agent_id="agent_a",
    )
    with pytest.raises(ValueError, match="CHECKPOINT_JSONL_MAX_SEGMENT_BYTES"):
        await adapter_bad_env.set_checkpoint()
    assert shared_called is False
    assert adapter_bad_env._checkpointer is None

    # 2. Invalid tenant_scope must fail fast rather than silently writing to shared root.
    monkeypatch.delenv("CHECKPOINT_JSONL_MAX_SEGMENT_BYTES")
    monkeypatch.setenv("CHECKPOINT_JSONL_ROOT", str(tmp_path / "override_root"))
    adapter_bad_tenant = _make_adapter(
        user_workspace_dir=tmp_path / "ws2",
        service_id="../escape",
        agent_id="agent_a",
    )
    with pytest.raises(ValueError, match="path syntax"):
        await adapter_bad_tenant.set_checkpoint()
    assert shared_called is False
    assert adapter_bad_tenant._checkpointer is None


def test_build_checkpointer_conf_jsonl_whitelist_and_env_overrides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    default_dir = tmp_path / ".checkpoint"
    yaml_cfg = {
        "checkpointer": {
            "type": "jsonl",
            "conf": {
                "max_segment_bytes": 2048,
                "max_segment_events": 50,
                "fsync": False,
                "max_open_handles": 16,
                "idle_timeout_seconds": None,
            },
        }
    }

    conf = checkpoint_db.build_checkpointer_conf(
        "jsonl",
        default_dir,
        config=yaml_cfg,
    )
    assert Path(conf["root"]) == default_dir
    assert not (default_dir / ".checkpoint").exists()
    assert conf["max_segment_bytes"] == 2048
    assert conf["max_segment_events"] == 50
    assert conf["fsync"] is False
    assert conf["max_open_handles"] == 16
    assert conf["idle_timeout_seconds"] is None
    for forbidden in ("db_type", "db_path", "db_client"):
        assert forbidden not in conf

    # Env vars override YAML thresholds and root
    override_root = tmp_path / "global_jsonl"
    monkeypatch.setenv("CHECKPOINT_JSONL_ROOT", str(override_root))
    monkeypatch.setenv("CHECKPOINT_JSONL_MAX_SEGMENT_BYTES", "4096")
    monkeypatch.setenv("CHECKPOINT_JSONL_MAX_SEGMENT_EVENTS", "120")

    conf_shared = checkpoint_db.build_checkpointer_conf(
        "jsonl",
        default_dir,
        tenant_scope=None,
        config=yaml_cfg,
    )
    assert Path(conf_shared["root"]) == override_root
    assert conf_shared["max_segment_bytes"] == 4096
    assert conf_shared["max_segment_events"] == 120

    conf_tenant = checkpoint_db.build_checkpointer_conf(
        "jsonl",
        default_dir,
        tenant_scope=("svc_alpha", "agent_01"),
        config=yaml_cfg,
    )
    assert Path(conf_tenant["root"]) == override_root / "svc_alpha" / "agent_01"

    # Invalid positive-int env values must fail fast
    monkeypatch.setenv("CHECKPOINT_JSONL_MAX_SEGMENT_BYTES", "0")
    with pytest.raises(ValueError, match="CHECKPOINT_JSONL_MAX_SEGMENT_BYTES"):
        checkpoint_db.build_checkpointer_conf("jsonl", default_dir, config=yaml_cfg)

    monkeypatch.setenv("CHECKPOINT_JSONL_MAX_SEGMENT_BYTES", "4096")
    monkeypatch.setenv("CHECKPOINT_JSONL_MAX_SEGMENT_EVENTS", "abc")
    with pytest.raises(ValueError, match="CHECKPOINT_JSONL_MAX_SEGMENT_EVENTS"):
        checkpoint_db.build_checkpointer_conf("jsonl", default_dir, config=yaml_cfg)


def test_config_yaml_template_preserves_user_checkpointer_override(tmp_path: Path):
    """config.yaml template must keep default persistence AND preserve user jsonl overrides."""
    template_path = Path("jiuwenswarm/resources/config.yaml")
    template_data = load_yaml_dict(template_path)
    # type 走 ${CHECKPOINT_TYPE:-persistence} 插值（未设 env 时默认 persistence）；
    # 其余键结构固定，用户 override 深合并后必须原样保留。
    assert template_data["checkpointer"] == {
        "type": "${CHECKPOINT_TYPE:-persistence}",
        "conf": {},
        "migration": {},
    }

    override_data = {
        "version": 1.0,
        "checkpointer": {
            "type": "jsonl",
            "migration": {"mode": "verify"},
            "conf": {
                "root": "/data/jsonl_cp",
                "max_segment_bytes": 2097152,
                "max_segment_events": 500,
                "fsync": True,
                "max_open_handles": 64,
                "idle_timeout_seconds": 120.0,
            },
        },
    }
    merged = _deep_merge(template_data, override_data)
    assert merged["checkpointer"] == override_data["checkpointer"]

    user_cfg_file = tmp_path / "config.yaml"
    user_cfg_file.write_text(
        "version: 1.0\n"
        "checkpointer:\n"
        "  type: jsonl\n"
        "  migration:\n"
        "    mode: verify\n"
        "  conf:\n"
        "    max_segment_bytes: 2097152\n"
        "    max_segment_events: 500\n",
        encoding="utf-8",
    )
    changed = cleanup_override_against_template(template_path, user_cfg_file)
    assert changed is False
    reloaded = load_yaml_dict(user_cfg_file)
    assert reloaded["checkpointer"]["type"] == "jsonl"
    assert reloaded["checkpointer"]["migration"] == {"mode": "verify"}
    assert reloaded["checkpointer"]["conf"]["max_segment_bytes"] == 2097152
    assert reloaded["checkpointer"]["conf"]["max_segment_events"] == 500


# ---------------------------------------------------------------------------
# 2. Dual entrypoints: default zero-breakage, env/yaml switching, DB_TYPE orthogonality
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_default_unconfigured_both_entries_use_persistence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    shared_dir = tmp_path / "shared_cp"
    ws_dir = tmp_path / "tenant_ws"
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: shared_dir)
    monkeypatch.setattr(checkpoint_db, "get_config", dict)
    monkeypatch.setattr(iface, "get_checkpoint_dir", lambda: shared_dir)
    monkeypatch.setattr(iface, "is_enterprise", lambda: False)

    shared_cp = await checkpoint_db.ensure_persistent_checkpointer()
    adapter = _make_adapter(user_workspace_dir=ws_dir)
    await adapter.set_checkpoint()
    try:
        assert isinstance(shared_cp, PersistenceCheckpointer)
        assert isinstance(adapter._checkpointer, PersistenceCheckpointer)
    finally:
        await _close_checkpointer_if_possible(shared_cp)
        await _close_checkpointer_if_possible(adapter._checkpointer)


@pytest.mark.asyncio
async def test_jsonl_switching_via_env_and_yaml_with_perf_wrap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    shared_dir = tmp_path / "shared" / ".checkpoint"
    ws_dir = tmp_path / "user_ws"

    # Case A: YAML-only config (CHECKPOINT_TYPE unset)
    yaml_cfg = {
        "checkpointer": {
            "type": "jsonl",
            "conf": {
                "max_segment_bytes": 4096,
                "max_segment_events": 25,
                "fsync": False,
            },
        }
    }
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: shared_dir)
    monkeypatch.setattr(checkpoint_db, "get_config", lambda: yaml_cfg)
    monkeypatch.setattr(iface, "get_checkpoint_dir", lambda: shared_dir)
    monkeypatch.setattr(logging.getLogger("jiuwenswarm"), "propagate", True)

    with caplog.at_level(logging.INFO):
        shared_cp = await checkpoint_db.ensure_persistent_checkpointer()
        adapter = _make_adapter(user_workspace_dir=ws_dir)
        await adapter.set_checkpoint()
        try:
            assert isinstance(shared_cp, JsonlCheckpointer)
            assert isinstance(adapter._checkpointer, JsonlCheckpointer)
            # No double .checkpoint/.checkpoint nesting
            assert shared_cp.options.root == shared_dir
            assert not (shared_dir / ".checkpoint").exists()
            assert adapter._checkpointer.options.root == ws_dir / ".checkpoint"
            assert not (ws_dir / ".checkpoint" / ".checkpoint").exists()
            assert shared_cp.options.max_segment_bytes == 4096
            assert shared_cp.options.max_segment_events == 25
            assert shared_cp.options.fsync is False

            # [PERF] wrapper works cleanly on JsonlCheckpointer
            sess = AgentSession(session_id="perf-sess", config=Config())
            sess.agent_id = MagicMock(return_value="agent-perf")
            sess.state().update({"k": "v"})
            await shared_cp.post_agent_execute(sess)
            assert (shared_dir / "perf-sess.jsonl").is_file()
            assert any("[PERF] checkpoint.post_agent_execute" in r.message for r in caplog.records)
        finally:
            await _close_checkpointer_if_possible(shared_cp)
            await _close_checkpointer_if_possible(adapter._checkpointer)

    # Case B: YAML says persistence, env CHECKPOINT_TYPE=jsonl overrides both entries
    checkpoint_db.reset_shared_checkpoint_for_tests()
    monkeypatch.setattr(
        checkpoint_db,
        "get_config",
        lambda: {"checkpointer": {"type": "persistence"}},
    )
    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")

    shared_cp_env = await checkpoint_db.ensure_persistent_checkpointer()
    adapter_env = _make_adapter(user_workspace_dir=ws_dir)
    await adapter_env.set_checkpoint()
    try:
        assert isinstance(shared_cp_env, JsonlCheckpointer)
        assert isinstance(adapter_env._checkpointer, JsonlCheckpointer)
    finally:
        await _close_checkpointer_if_possible(shared_cp_env)
        await _close_checkpointer_if_possible(adapter_env._checkpointer)


@pytest.mark.asyncio
async def test_checkpoint_db_type_orthogonality(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """CHECKPOINT_DB_TYPE applies only to type=persistence and is ignored for type=jsonl."""
    shared_dir = tmp_path / "cp"
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("CHECKPOINT_DB_TYPE", "mysql")
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: shared_dir)
    monkeypatch.setattr(checkpoint_db, "get_config", dict)
    monkeypatch.setattr(iface, "get_checkpoint_dir", lambda: shared_dir)

    # 1. type=jsonl + CHECKPOINT_DB_TYPE=mysql -> ignores DB_TYPE, never builds MySQL engine
    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    with patch.object(
        checkpoint_db, "_build_mysql_async_engine", new=AsyncMock()
    ) as db_mysql_mock, patch.object(
        iface, "_build_mysql_async_engine", new=AsyncMock()
    ) as iface_mysql_mock:
        shared_cp = await checkpoint_db.ensure_persistent_checkpointer()
        adapter = _make_adapter(user_workspace_dir=tmp_path / "ws_a")
        await adapter.set_checkpoint()
        try:
            assert isinstance(shared_cp, JsonlCheckpointer)
            assert isinstance(adapter._checkpointer, JsonlCheckpointer)
            db_mysql_mock.assert_not_awaited()
            iface_mysql_mock.assert_not_awaited()
        finally:
            await _close_checkpointer_if_possible(shared_cp)
            await _close_checkpointer_if_possible(adapter._checkpointer)

    # 2. type=persistence + CHECKPOINT_DB_TYPE=mysql -> still uses MySQL db_client
    checkpoint_db.reset_shared_checkpoint_for_tests()
    monkeypatch.setenv("CHECKPOINT_TYPE", "persistence")
    fake_engine = MagicMock(name="mysql_engine")
    fake_cp = MagicMock(name="persistence_cp")
    with patch.object(
        checkpoint_db,
        "_build_mysql_async_engine",
        new=AsyncMock(return_value=fake_engine),
    ) as db_mysql_mock, patch.object(
        checkpoint_db.CheckpointerFactory,
        "create",
        new=AsyncMock(return_value=fake_cp),
    ) as create_mock:
        res = await checkpoint_db.ensure_persistent_checkpointer()

    assert res is fake_cp
    db_mysql_mock.assert_awaited_once()
    created_cfg = create_mock.await_args.args[0]
    assert created_cfg.type == "persistence"
    assert created_cfg.conf["db_client"] is fake_engine


@pytest.mark.asyncio
async def test_global_jsonl_root_tenant_isolation_same_session_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """Under global CHECKPOINT_JSONL_ROOT, shared and per-tenant entries isolate identical session_ids."""
    global_root = tmp_path / "global_jsonl_root"
    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    monkeypatch.setenv("CHECKPOINT_JSONL_ROOT", str(global_root))
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: tmp_path / "unused")
    monkeypatch.setattr(checkpoint_db, "get_config", dict)
    monkeypatch.setattr(iface, "get_checkpoint_dir", lambda: tmp_path / "unused")

    shared_cp = await checkpoint_db.ensure_persistent_checkpointer()
    adapter_a = _make_adapter(
        user_workspace_dir=tmp_path / "ws_a",
        service_id="svc_a",
        agent_id="agent_1",
    )
    adapter_b = _make_adapter(
        user_workspace_dir=tmp_path / "ws_b",
        service_id="svc_b",
        agent_id="agent_1",
    )
    await adapter_a.set_checkpoint()
    await adapter_b.set_checkpoint()

    try:
        assert shared_cp.options.root == global_root
        assert adapter_a._checkpointer.options.root == global_root / "svc_a" / "agent_1"
        assert adapter_b._checkpointer.options.root == global_root / "svc_b" / "agent_1"

        # Same session_id simultaneously open & written across shared, tenant A, and tenant B
        for cp, marker in (
            (shared_cp, "shared-val"),
            (adapter_a._checkpointer, "tenant-a-val"),
            (adapter_b._checkpointer, "tenant-b-val"),
        ):
            sess = AgentSession(session_id="same-sid", config=Config())
            sess.agent_id = MagicMock(return_value="main")
            sess.state().update({"owner": marker})
            await cp.post_agent_execute(sess)

        assert (global_root / "same-sid.jsonl").is_file()
        assert (global_root / "svc_a" / "agent_1" / "same-sid.jsonl").is_file()
        assert (global_root / "svc_b" / "agent_1" / "same-sid.jsonl").is_file()

        for cp, expected in (
            (shared_cp, "shared-val"),
            (adapter_a._checkpointer, "tenant-a-val"),
            (adapter_b._checkpointer, "tenant-b-val"),
        ):
            reader = AgentSession(session_id="same-sid", config=Config())
            reader.agent_id = MagicMock(return_value="main")
            await cp.pre_agent_execute(reader, None)
            assert reader.state().get("owner") == expected
    finally:
        await _close_checkpointer_if_possible(shared_cp)
        await _close_checkpointer_if_possible(adapter_a._checkpointer)
        await _close_checkpointer_if_possible(adapter_b._checkpointer)


# ---------------------------------------------------------------------------
# 3. Product-level full-chain compatibility with real JsonlCheckpointer
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_product_early_checkpoint_with_jsonl(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """StreamEventRail._maybe_early_checkpoint persists once to JsonlCheckpointer and survives reopen."""
    cp_root = tmp_path / ".checkpoint"
    cp = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(cp_root), "fsync": False})
    )
    CheckpointerFactory.set_default_checkpointer(cp)
    monkeypatch.delenv("JIUWENCLAW_EARLY_CHECKPOINT", raising=False)

    rail = JiuSwarmStreamEventRail()
    rail.set_checkpointer(cp)

    card = AgentCard(id="main_agent", name="main_agent")
    session = create_agent_session(session_id="early-sid", card=card)

    async def fake_save_contexts(actual_session):
        actual_session.update_state({"early_saved": "user-msg-1"})

    context_engine = SimpleNamespace(save_contexts=AsyncMock(side_effect=fake_save_contexts))
    ctx = SimpleNamespace(
        session=session,
        agent=SimpleNamespace(context_engine=context_engine),
        extra={},
        inputs=SimpleNamespace(conversation_id="conv-1"),
    )

    try:
        await rail._maybe_early_checkpoint(ctx)
        assert ctx.extra.get(_EARLY_CHECKPOINT_EXTRA_KEY) is True
        assert context_engine.save_contexts.await_count == 1
        assert (cp_root / "early-sid.jsonl").is_file()

        # Second call within the same invoke must be skipped
        await rail._maybe_early_checkpoint(ctx)
        assert context_engine.save_contexts.await_count == 1
    finally:
        await cp.close()

    # Reopen a fresh JsonlCheckpointer and confirm persisted state survived
    cp2 = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(cp_root), "fsync": False})
    )
    CheckpointerFactory.set_default_checkpointer(cp2)
    try:
        reloaded = create_agent_session(session_id="early-sid", card=card)
        await reloaded.pre_run(inputs=None)
        assert reloaded.get_state("early_saved") == "user-msg-1"
    finally:
        await cp2.close()


@pytest.mark.asyncio
async def test_product_session_ops_fork_copy_and_rewind_with_jsonl(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """fork_session + copy_session_state + rewind_session_context work cleanly on JsonlCheckpointer."""
    cp_root = tmp_path / ".checkpoint"
    sessions_dir = tmp_path / "sessions"
    workspace_dir = tmp_path / "workspace"
    sessions_dir.mkdir(parents=True)
    workspace_dir.mkdir(parents=True)

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.session_ops_service.get_agent_sessions_dir",
        lambda: sessions_dir,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.session_ops_service.get_agent_workspace_dir",
        lambda: workspace_dir,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_agent_sessions_dir",
        lambda: sessions_dir,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_history.get_agent_sessions_dir",
        lambda: sessions_dir,
    )
    from jiuwenswarm.server.runtime.session.session_metadata import _write_metadata_sync

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata._enqueue_write",
        lambda sid, meta, **_kwargs: _write_metadata_sync(sid, meta),
    )

    cp = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(cp_root), "fsync": False})
    )
    CheckpointerFactory.set_default_checkpointer(cp)
    card = AgentCard(id="deep_agent", name="deep_agent")

    try:
        # 1. Seed source session in JsonlCheckpointer
        src_sid = "sess_src_jsonl"
        dst_sid = "sess_dst_jsonl"
        src_session = create_agent_session(session_id=src_sid, card=card)
        await src_session.pre_run(inputs=None)
        src_session.update_state(
            {
                _SESSION_STATE_KEY: {
                    "iteration": 5,
                    "task_plan": {"goal": "Build JSONL", "tasks": [], "current_task_id": None},
                    "stop_condition_state": {"should_continue": True},
                    "pending_follow_ups": ["follow-1"],
                    "plan_mode": {"mode": "normal", "pre_plan_mode": "normal", "plan_slug": None},
                }
            }
        )
        await src_session.post_run()

        # Prepare source metadata & history for fork_session
        src_dir = sessions_dir / src_sid
        src_dir.mkdir(parents=True, exist_ok=True)
        (src_dir / "metadata.json").write_text(
            json.dumps({"session_id": src_sid, "channel_id": "web", "title": "src"}),
            encoding="utf-8",
        )
        (src_dir / "history.jsonl").write_text(
            json.dumps({"role": "user", "content": "turn 1"}) + "\n"
            + json.dumps({"role": "assistant", "event_type": "chat.final", "content": "reply 1"}) + "\n",
            encoding="utf-8",
        )

        # 2. fork_session + copy_session_state
        with patch(
            "jiuwenswarm.server.runtime.session.session_metadata.get_all_sessions_metadata",
            return_value=[],
        ):
            forked = fork_session(
                source_session_id=src_sid,
                target_session_id=dst_sid,
                title="forked",
                channel_id="web",
            )
        assert forked["session_id"] == dst_sid

        copied = await copy_session_state(
            source_session_id=src_sid,
            target_session_id=dst_sid,
            card=card,
        )
        assert copied is True
        assert (cp_root / f"{dst_sid}.jsonl").is_file()

        # Read back target session from JsonlCheckpointer
        dst_reader = create_agent_session(session_id=dst_sid, card=card)
        await dst_reader.pre_run(inputs=None)
        dst_state = dst_reader.get_state(_SESSION_STATE_KEY)
        assert dst_state["iteration"] == 0
        assert dst_state["stop_condition_state"] is None
        assert dst_state["pending_follow_ups"] == []
        assert dst_state["task_plan"]["goal"] == "Build JSONL"

        # 3. rewind_session_context persists rebuilt messages into JsonlCheckpointer
        class _FakeContext:
            def __init__(self) -> None:
                self.msgs: list = []

            def get_messages(self):
                return list(self.msgs)

        class _FakeContextEngine:
            def __init__(self) -> None:
                self.ctx = _FakeContext()

            def get_context(self, session_id: str):
                return self.ctx

            async def clear_context(self, session_id: str):
                self.ctx.msgs.clear()

            async def create_context(self, session=None, history_messages=None, **_kwargs):
                self.ctx.msgs = list(history_messages or [])
                return self.ctx

            async def save_contexts(self, session):
                session.update_state(
                    {"rewound_contents": [m.content for m in self.ctx.msgs]}
                )

        fake_engine = _FakeContextEngine()
        live_session = create_agent_session(session_id=dst_sid, card=card)
        await live_session.pre_run(inputs=None)
        fake_deep_agent = SimpleNamespace(
            card=card,
            _interaction_session=live_session,
            react_agent=SimpleNamespace(context_engine=fake_engine, _config=SimpleNamespace(context_processors=[])),
        )
        rewound_ok = await rewind_session_context(
            deep_agent=fake_deep_agent,
            session_id=dst_sid,
            turn_index=1,
        )
        assert rewound_ok is True
    finally:
        await cp.close()

    # Reopen JsonlCheckpointer and verify rewound state persisted
    cp2 = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(cp_root), "fsync": False})
    )
    CheckpointerFactory.set_default_checkpointer(cp2)
    try:
        verify_session = create_agent_session(session_id="sess_dst_jsonl", card=card)
        await verify_session.pre_run(inputs=None)
        rewound_contents = verify_session.get_state("rewound_contents")
        assert rewound_contents is not None
        assert rewound_contents[0] == "turn 1"
        assert rewound_contents[1] == "reply 1"
    finally:
        await cp2.close()


@pytest.mark.asyncio
async def test_product_skill_turbo_hitl_dual_agent_id_isolation_with_jsonl(
    tmp_path: Path,
):
    """Main agent and {card.id}__skill_turbo share one session JSONL without cross-contamination."""
    cp_root = tmp_path / ".checkpoint"
    cp = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(cp_root), "fsync": False})
    )
    CheckpointerFactory.set_default_checkpointer(cp)
    card = AgentCard(id="main_agent", name="main_agent")
    sid = "skill-turbo-hitl-sid"

    try:
        # 1. Main agent writes state
        main_sess = create_agent_session(session_id=sid, card=card)
        await main_sess.pre_run(inputs=None)
        main_sess.update_state({"main_marker": "alive"})
        await main_sess.post_run()

        # 2. SkillTurbo writes HITL resume_ctx under isolated {card.id}__skill_turbo
        turbo_sess = create_agent_session(session_id=sid, card=card)
        set_skill_turbo_id(turbo_sess, card)
        mgr = ResumeContextManager(turbo_sess, card=card)
        await mgr.save(
            plan_code="step_a(); ask_user(); step_b()",
            inputs={"topic": "jsonl"},
            pending_tool_call_id="tc-hitl-1",
            task_states=[{"id": "t1", "status": "completed"}],
        )
        assert (cp_root / f"{sid}.jsonl").is_file()
    finally:
        await cp.close()

    # 3. Simulate restart: fresh JsonlCheckpointer restores both entities independently
    cp2 = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(cp_root), "fsync": False})
    )
    CheckpointerFactory.set_default_checkpointer(cp2)
    try:
        turbo_reader = create_agent_session(session_id=sid, card=card)
        set_skill_turbo_id(turbo_reader, card)
        loaded = await ResumeContextManager(turbo_reader, card=card).load()
        assert loaded is not None
        assert loaded["pending_tool_call_id"] == "tc-hitl-1"
        assert loaded["inputs"] == {"topic": "jsonl"}

        main_reader = create_agent_session(session_id=sid, card=card)
        await main_reader.pre_run(inputs=None)
        assert main_reader.get_state("main_marker") == "alive"

        # 4. Clear SkillTurbo HITL resume_ctx via isolated channel; main agent stays intact
        await ResumeContextManager.for_isolated_clear(sid, card).clear()

        turbo_after = create_agent_session(session_id=sid, card=card)
        set_skill_turbo_id(turbo_after, card)
        assert await ResumeContextManager(turbo_after, card=card).load() is None

        main_after = create_agent_session(session_id=sid, card=card)
        await main_after.pre_run(inputs=None)
        assert main_after.get_state("main_marker") == "alive"
    finally:
        await cp2.close()


@pytest.mark.asyncio
async def test_product_persisted_permission_interrupt_cancel_with_jsonl(
    tmp_path: Path,
):
    """Offline permission cancel settlement reads ToolInterruptionState from JSONL and persists ToolMessage."""
    cp_root = tmp_path / ".checkpoint"
    cp = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(cp_root), "fsync": False})
    )
    CheckpointerFactory.set_default_checkpointer(cp)
    card = AgentCard(id="jiuwenswarm", name="jiuwenswarm")
    sid = "offline-cancel-sid"

    tool_call = ToolCall(
        id="call-perm-1",
        type="function",
        name="bash",
        arguments='{"command":"ls"}',
    )
    ai_msg = AssistantMessage(content="", tool_calls=[tool_call])
    confirm_state = ToolInterruptionState(
        ai_message=ai_msg,
        iteration=1,
        interrupted_tools={
            "call-perm-1": ToolInterruptEntry(
                tool_call=tool_call,
                interrupt_requests={
                    "call-perm-1": InterruptRequest(
                        message="approve bash?",
                        payload_schema=ConfirmPayload.to_schema(),
                    )
                },
            )
        },
    )

    try:
        # Missing session is skipped via read-only session_exists check
        assert (
            await settle_persisted_cancelled_confirm_interrupt("missing-sid", card=card)
            is False
        )
        assert not (cp_root / "missing-sid.jsonl").exists()

        # Persist confirm interrupt + dangling tool_call message to JsonlCheckpointer
        sess = create_agent_session(session_id=sid, card=card)
        await sess.pre_run(inputs=None)
        sess.update_state(
            {
                INTERRUPTION_KEY: confirm_state,
                "context": {
                    "default_context_id": {
                        "messages": [UserMessage(content="run ls"), ai_msg],
                        "offload_messages": {},
                    }
                },
            }
        )
        await sess.post_run()

        # Run offline persisted settlement
        settled = await settle_persisted_cancelled_confirm_interrupt(
            sid, card=card, language="en"
        )
        assert settled is True
    finally:
        await cp.close()

    # Reopen JsonlCheckpointer and verify interruption cleared & ToolMessage persisted
    cp2 = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(cp_root), "fsync": False})
    )
    CheckpointerFactory.set_default_checkpointer(cp2)
    try:
        verify = create_agent_session(session_id=sid, card=card)
        await verify.pre_run(inputs=None)
        assert verify.get_state(INTERRUPTION_KEY) is None
        msgs = verify.get_state("context")["default_context_id"]["messages"]
        assert isinstance(msgs[-1], ToolMessage)
        assert msgs[-1].tool_call_id == "call-perm-1"
    finally:
        await cp2.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("same_dir_mode", ["cloud_no_user_ws", "personal_default_ws"])
async def test_jsonl_same_root_reuses_instance_and_early_checkpoint_never_conflicts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    same_dir_mode: str,
):
    """Shared and adapter entries targeting the same jsonl root reuse one instance (no lock conflict)."""
    if same_dir_mode == "cloud_no_user_ws":
        shared_dir = tmp_path / "data" / "chats" / "chat1" / "state" / "checkpoint"
        adapter_user_ws: Path | None = None
    else:
        default_ws = tmp_path / "service_default" / "agent_default"
        shared_dir = default_ws / ".checkpoint"
        adapter_user_ws = default_ws

    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: shared_dir)
    monkeypatch.setattr(checkpoint_db, "get_config", dict)
    monkeypatch.setattr(iface, "get_checkpoint_dir", lambda: shared_dir)
    monkeypatch.setattr(logging.getLogger("jiuwenswarm"), "propagate", True)

    shared_cp = await checkpoint_db.ensure_persistent_checkpointer()
    adapter = _make_adapter(user_workspace_dir=adapter_user_ws)
    rail = JiuSwarmStreamEventRail()
    adapter._stream_event_rail = rail
    await adapter.set_checkpoint()
    try:
        assert isinstance(shared_cp, JsonlCheckpointer)
        assert adapter._checkpointer is shared_cp
        assert rail._checkpointer is shared_cp

        inner = AgentSession(session_id="session_default", config=Config())
        inner.agent_id = MagicMock(return_value="agent-cloud")
        inner.state().update({"turn": 1})

        # Simulate pre_run via process default checkpointer, then early checkpoint via rail.
        await CheckpointerFactory.get_checkpointer().pre_agent_execute(inner, None)
        fake_session = SimpleNamespace(
            _inner=inner,
            get_session_id=lambda: "session_default",
        )
        fake_ctx_engine = SimpleNamespace(save_contexts=AsyncMock())
        fake_agent = SimpleNamespace(context_engine=fake_ctx_engine)
        fake_ctx = SimpleNamespace(
            session=fake_session,
            agent=fake_agent,
            extra={},
        )

        with caplog.at_level(logging.WARNING):
            await rail._maybe_early_checkpoint(fake_ctx)

        assert fake_ctx.extra.get(_EARLY_CHECKPOINT_EXTRA_KEY) is True
        assert not any("early checkpoint failed" in r.message for r in caplog.records)
        assert (shared_dir / "session_default.jsonl").is_file()
    finally:
        await _close_checkpointer_if_possible(shared_cp)


@pytest.mark.asyncio
async def test_jsonl_single_flight_deduplicates_concurrent_creation_and_warns_drift(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
):
    """Concurrent creation for one root runs once, propagates failures, and warns on option drift."""
    root_dir = tmp_path / "concurrent_cp"
    orig_create = CheckpointerFactory.create
    create_calls = 0
    gate = asyncio.Event()

    async def _slow_create(cfg: CheckpointerConfig):
        nonlocal create_calls
        create_calls += 1
        await gate.wait()
        return await orig_create(cfg)

    monkeypatch.setattr(CheckpointerFactory, "create", _slow_create)
    monkeypatch.setattr(logging.getLogger("jiuwenswarm"), "propagate", True)

    conf = {"root": str(root_dir), "fsync": False, "max_segment_bytes": 4096}
    t1 = asyncio.create_task(checkpoint_db.create_or_reuse_checkpointer("jsonl", conf))
    t2 = asyncio.create_task(checkpoint_db.create_or_reuse_checkpointer("jsonl", conf))
    await asyncio.sleep(0)
    gate.set()
    cp1, cp2 = await asyncio.gather(t1, t2)
    try:
        assert create_calls == 1
        assert cp1 is cp2
        assert isinstance(cp1, JsonlCheckpointer)

        # Reusing same root with different non-root options returns cached instance with warning.
        drifted_conf = {"root": str(root_dir), "fsync": False, "max_segment_bytes": 8192}
        with caplog.at_level(logging.WARNING):
            cp3 = await checkpoint_db.create_or_reuse_checkpointer("jsonl", drifted_conf)
        assert cp3 is cp1
        assert any("different options" in r.message for r in caplog.records)
    finally:
        await _close_checkpointer_if_possible(cp1)

    # Failure path: concurrent waiters receive the same error and inflight entry is cleaned up.
    checkpoint_db.reset_shared_checkpoint_for_tests()
    fail_gate = asyncio.Event()
    fail_root = tmp_path / "fail_cp"

    async def _failing_create(_cfg: CheckpointerConfig):
        await fail_gate.wait()
        raise RuntimeError("boom during jsonl create")

    monkeypatch.setattr(CheckpointerFactory, "create", _failing_create)
    f1 = asyncio.create_task(
        checkpoint_db.create_or_reuse_checkpointer("jsonl", {"root": str(fail_root)})
    )
    f2 = asyncio.create_task(
        checkpoint_db.create_or_reuse_checkpointer("jsonl", {"root": str(fail_root)})
    )
    await asyncio.sleep(0)
    fail_gate.set()
    results = await asyncio.gather(f1, f2, return_exceptions=True)
    assert len(results) == 2
    assert all(isinstance(item, RuntimeError) and "boom" in str(item) for item in results)
    assert not checkpoint_db._JSONL_CHECKPOINTER_INFLIGHT

    # Creator cancellation path: waiting caller retries and succeeds instead of being cancelled.
    checkpoint_db.reset_shared_checkpoint_for_tests()
    cancel_root = tmp_path / "cancel_cp"
    cancel_gate = asyncio.Event()
    cancel_calls = 0

    async def _cancel_then_succeed(cfg: CheckpointerConfig):
        nonlocal cancel_calls
        cancel_calls += 1
        if cancel_calls == 1:
            await cancel_gate.wait()
        return await orig_create(cfg)

    monkeypatch.setattr(CheckpointerFactory, "create", _cancel_then_succeed)
    cancel_conf = {"root": str(cancel_root), "fsync": False}
    creator = asyncio.create_task(
        checkpoint_db.create_or_reuse_checkpointer("jsonl", cancel_conf)
    )
    waiter = asyncio.create_task(
        checkpoint_db.create_or_reuse_checkpointer("jsonl", cancel_conf)
    )
    await asyncio.sleep(0)
    creator.cancel()
    with pytest.raises(asyncio.CancelledError):
        await creator
    cp_recovered = await waiter
    try:
        assert isinstance(cp_recovered, JsonlCheckpointer)
        assert cancel_calls == 2
        assert not checkpoint_db._JSONL_CHECKPOINTER_INFLIGHT
    finally:
        await _close_checkpointer_if_possible(cp_recovered)

    # Group cancellation path: cancelling both creator and waiter must not swallow waiter cancellation.
    checkpoint_db.reset_shared_checkpoint_for_tests()
    group_root = tmp_path / "group_cancel_cp"
    group_gate = asyncio.Event()
    group_calls = 0

    async def _group_cancel_create(cfg: CheckpointerConfig):
        nonlocal group_calls
        group_calls += 1
        await group_gate.wait()
        return await orig_create(cfg)

    monkeypatch.setattr(CheckpointerFactory, "create", _group_cancel_create)
    group_conf = {"root": str(group_root), "fsync": False}
    group_creator = asyncio.create_task(
        checkpoint_db.create_or_reuse_checkpointer("jsonl", group_conf)
    )
    group_waiter = asyncio.create_task(
        checkpoint_db.create_or_reuse_checkpointer("jsonl", group_conf)
    )
    await asyncio.sleep(0)
    group_creator.cancel()
    group_waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await group_creator
    with pytest.raises(asyncio.CancelledError):
        await group_waiter
    assert group_calls == 1
    assert not checkpoint_db._JSONL_CHECKPOINTER_INFLIGHT


def test_jsonl_rebuilds_cache_and_clears_stale_inflight_across_event_loops(
    tmp_path: Path,
):
    """Entries cached or left inflight on a closed transient loop are rebuilt on the running loop."""
    root_dir = tmp_path / "cross_loop_cp"
    conf = {"root": str(root_dir), "fsync": False}

    async def _run_in_transient_loop():
        cp = await checkpoint_db.create_or_reuse_checkpointer("jsonl", conf)
        await _close_checkpointer_if_possible(cp)
        return cp

    stale_cp = asyncio.run(_run_in_transient_loop())

    async def _run_in_main_loop():
        fresh_cp = await checkpoint_db.create_or_reuse_checkpointer("jsonl", conf)
        try:
            assert isinstance(fresh_cp, JsonlCheckpointer)
            assert fresh_cp is not stale_cp
            sess = AgentSession(session_id="cross-loop-sid", config=Config())
            sess.agent_id = MagicMock(return_value="agent-loop")
            sess.state().update({"ok": True})
            await fresh_cp.post_agent_execute(sess)
            assert (root_dir / "cross-loop-sid.jsonl").is_file()
        finally:
            await _close_checkpointer_if_possible(fresh_cp)

        # Stale inflight future from a closed transient loop is discarded without cross-loop error.
        checkpoint_db.reset_shared_checkpoint_for_tests()
        inflight_root = tmp_path / "cross_loop_inflight_cp"
        inflight_conf = {"root": str(inflight_root), "fsync": False}
        closed_loop = asyncio.new_event_loop()
        stale_future = closed_loop.create_future()
        closed_loop.close()
        root_key = str(inflight_root.expanduser().resolve())
        checkpoint_db._JSONL_CHECKPOINTER_INFLIGHT[root_key] = (closed_loop, stale_future)

        recovered_cp = await checkpoint_db.create_or_reuse_checkpointer("jsonl", inflight_conf)
        try:
            assert isinstance(recovered_cp, JsonlCheckpointer)
            assert not checkpoint_db._JSONL_CHECKPOINTER_INFLIGHT
        finally:
            await _close_checkpointer_if_possible(recovered_cp)

    asyncio.run(_run_in_main_loop())


@pytest.mark.asyncio
async def test_jsonl_distinct_roots_keep_isolated_instances(tmp_path: Path):
    """Distinct tenant directories still receive independent JsonlCheckpointer instances."""
    root_a = tmp_path / "tenant_a" / ".checkpoint"
    root_b = tmp_path / "tenant_b" / ".checkpoint"
    cp_a = await checkpoint_db.create_or_reuse_checkpointer(
        "jsonl", {"root": str(root_a), "fsync": False}
    )
    cp_b = await checkpoint_db.create_or_reuse_checkpointer(
        "jsonl", {"root": str(root_b), "fsync": False}
    )
    try:
        assert isinstance(cp_a, JsonlCheckpointer)
        assert isinstance(cp_b, JsonlCheckpointer)
        assert cp_a is not cp_b
        assert cp_a.options.root == root_a
        assert cp_b.options.root == root_b
    finally:
        await _close_checkpointer_if_possible(cp_a)
        await _close_checkpointer_if_possible(cp_b)


@pytest.mark.asyncio
async def test_jsonl_reload_cron_interrupt_converges_candidates_without_lock_conflict(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    """_reload_cron_interrupt converges shared/adapter candidates to one instance without lock conflict."""
    shared_dir = tmp_path / "cron_cp"
    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: shared_dir)
    monkeypatch.setattr(checkpoint_db, "get_config", dict)
    monkeypatch.setattr(iface, "get_checkpoint_dir", lambda: shared_dir)

    shared_cp = await checkpoint_db.ensure_persistent_checkpointer()
    adapter = _make_adapter(user_workspace_dir=None)
    await adapter.set_checkpoint()
    try:
        assert adapter._checkpointer is shared_cp
        cron_inner = AgentSession(session_id="session_default", config=Config())
        cron_inner.agent_id = MagicMock(return_value="agent-cron")
        await shared_cp.post_agent_execute(cron_inner)

        call_count = 0
        orig_pre = shared_cp.pre_agent_execute

        async def _counting_pre(session, inputs):
            nonlocal call_count
            call_count += 1
            return await orig_pre(session, inputs)

        monkeypatch.setattr(shared_cp, "pre_agent_execute", _counting_pre)
        monkeypatch.setattr(adapter, "_read_session_interrupt_state", lambda: None)

        await adapter._reload_cron_interrupt(cron_inner, "session_default", "req-cron-1")
        assert call_count == 1
    finally:
        await _close_checkpointer_if_possible(shared_cp)


@pytest.mark.asyncio
async def test_jsonl_shared_instance_release_frees_lock_for_reopen(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    """Releasing a session via default checkpointer frees the handle for subsequent adapter reopen."""
    shared_dir = tmp_path / "release_cp"
    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: shared_dir)
    monkeypatch.setattr(checkpoint_db, "get_config", dict)
    monkeypatch.setattr(iface, "get_checkpoint_dir", lambda: shared_dir)

    shared_cp = await checkpoint_db.ensure_persistent_checkpointer()
    adapter = _make_adapter(user_workspace_dir=None)
    await adapter.set_checkpoint()
    try:
        assert adapter._checkpointer is shared_cp
        sess = AgentSession(session_id="session_default", config=Config())
        sess.agent_id = MagicMock(return_value="agent-rel")
        sess.state().update({"step": 1})
        await adapter._checkpointer.post_agent_execute(sess)

        await CheckpointerFactory.get_checkpointer().release("session_default")

        # Verify OS file lock is actually released before reopening via adapter.
        probe_lock = SessionFileLock(shared_dir / "session_default.lock", "session_default")
        with probe_lock:
            assert probe_lock.held

        reopen_sess = AgentSession(session_id="session_default", config=Config())
        reopen_sess.agent_id = MagicMock(return_value="agent-rel")
        await adapter._checkpointer.pre_agent_execute(reopen_sess, None)
        reopen_sess.state().update({"step": 2})
        await adapter._checkpointer.post_agent_execute(reopen_sess)
        assert (shared_dir / "session_default.jsonl").is_file()
    finally:
        await _close_checkpointer_if_possible(shared_cp)


@pytest.mark.asyncio
async def test_jsonl_default_segment_bytes_delegates_to_sdk_without_injecting_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    """Without YAML/env override, conf omits max_segment_bytes and inherits the 8 MiB SDK default."""
    from openjiuwen.core.session.checkpointer.jsonl import DEFAULT_MAX_SEGMENT_BYTES

    default_dir = tmp_path / "default_seg_cp"
    conf = checkpoint_db.build_checkpointer_conf(
        "jsonl",
        default_dir,
        config={"checkpointer": {"type": "jsonl", "conf": {}}},
    )
    assert "max_segment_bytes" not in conf

    cp = await checkpoint_db.create_or_reuse_checkpointer("jsonl", conf)
    try:
        assert cp.options.max_segment_bytes == DEFAULT_MAX_SEGMENT_BYTES
        assert cp.options.max_segment_bytes == 8 * 1024 * 1024
    finally:
        await _close_checkpointer_if_possible(cp)

    override_dir = tmp_path / "override_seg_cp"
    monkeypatch.setenv("CHECKPOINT_JSONL_MAX_SEGMENT_BYTES", "4096")
    conf_override = checkpoint_db.build_checkpointer_conf(
        "jsonl",
        override_dir,
        config={"checkpointer": {"type": "jsonl", "conf": {}}},
    )
    assert conf_override["max_segment_bytes"] == 4096
    cp_override = await checkpoint_db.create_or_reuse_checkpointer("jsonl", conf_override)
    try:
        assert cp_override.options.max_segment_bytes == 4096
    finally:
        await _close_checkpointer_if_possible(cp_override)

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Real V8 vertical-slice tests for cross-run PTC store/load."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from tests._support.ptc_test_gate import ptc_tests_enabled

from jiuwenswarm.agents.harness.ptc.config import PTC_GATEWAY_SUPPORTED, PTCConfig

if not ptc_tests_enabled() or not PTC_GATEWAY_SUPPORTED:
    pytest.skip(
        "PTC unit tests require JIUWENSWARM_PTC_ENABLED=true and gateway PTC support",
        allow_module_level=True,
    )

pytestmark = pytest.mark.ptc

from jiuwenswarm.agents.harness.ptc.manager import PTCExecutionContext, PTCScriptRunManager
from jiuwenswarm.agents.harness.ptc.runtime.inprocess_v8_runtime import InProcessV8Runtime


def _ctx(session_id: str, config: PTCConfig, session: Any = None) -> PTCExecutionContext:
    async def execute(_name: str, _args: dict[str, Any]) -> Any:
        return {"ok": True}

    return PTCExecutionContext(
        session_id=session_id,
        tool_names=(),
        all_tools=(),
        executor=execute,
        config=config,
        session=session,
    )


@pytest.mark.asyncio
async def test_store_load_cross_run_uses_native_json_and_cold_session_index(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    manager = PTCScriptRunManager(runtime=InProcessV8Runtime())
    config = PTCConfig(enabled=True, store_enabled=True)

    first = await manager.start_run(
        "store-v1",
        code="""
        await store("scan", {items: [1, 2, 3]}, "scan hits");
        globalThis.JSON.stringify = () => "tampered";
        globalThis.JSON.parse = () => ({tampered: true});
        const value = await load("scan");
        return {value, storeType: typeof store, loadType: typeof load};
        """,
        description="write and read in one run",
        ctx=_ctx("store-v1", config),
    )
    assert first.ok is True
    assert '"items": [1, 2, 3]' in first.rendered_text

    second = await manager.start_run(
        "store-v1",
        code="""
        const value = await load("scan");
        const missing = await load("missing");
        const descriptor = Object.getOwnPropertyDescriptor(globalThis, "store");
        return {value, missing, writable: descriptor.writable, configurable: descriptor.configurable};
        """,
        description="read from a later run",
        ctx=_ctx("store-v1", config),
    )
    assert second.ok is True
    assert '"items": [1, 2, 3]' in second.rendered_text
    assert '"missing":' not in second.rendered_text
    assert '"writable": false' in second.rendered_text
    assert '"configurable": false' in second.rendered_text

    path = tmp_path / "sessions" / "store-v1" / "ptc_store" / "store.jsonl"
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len(records) == 1
    assert records[0]["desc"] == "scan hits"

    cold_manager = PTCScriptRunManager(runtime=InProcessV8Runtime())
    cold = await cold_manager.start_run(
        "store-v1",
        code='return await load("scan");',
        description="cold load",
        ctx=_ctx("store-v1", config),
    )
    assert cold.ok is True
    assert '"items": [1, 2, 3]' in cold.rendered_text


@pytest.mark.asyncio
async def test_unawaited_store_is_failed_and_discarded(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    manager = PTCScriptRunManager(runtime=InProcessV8Runtime())
    result = await manager.start_run(
        "store-v2",
        code='store("lost", {value: 1}); return "done";',
        description="reject unawaited store",
        ctx=_ctx("store-v2", PTCConfig(enabled=True, store_enabled=True)),
    )
    assert result.ok is False
    assert "PTC_STORE_INVALID_INPUT" in result.rendered_text
    assert not (tmp_path / "sessions" / "store-v2" / "ptc_store" / "store.jsonl").exists()


@pytest.mark.asyncio
async def test_guest_script_error_commits_completed_store_operations(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    manager = PTCScriptRunManager(runtime=InProcessV8Runtime())
    config = PTCConfig(enabled=True, store_enabled=True)
    failed = await manager.start_run(
        "store-v4",
        code='await store("checkpoint", {step: 1}); throw new Error("guest failure");',
        description="preserve completed guest writes",
        ctx=_ctx("store-v4", config),
    )
    assert failed.ok is False
    assert failed.status.value == "failed"

    resumed = await manager.start_run(
        "store-v4",
        code='return await load("checkpoint");',
        description="load guest checkpoint",
        ctx=_ctx("store-v4", config),
    )
    assert resumed.ok is True
    assert '"step": 1' in resumed.rendered_text


@pytest.mark.asyncio
async def test_yielded_store_is_visible_until_resume_but_discarded_on_terminate(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    manager = PTCScriptRunManager(runtime=InProcessV8Runtime())
    result = await manager.start_run(
        "store-v6",
        code='await store("pending", {step: 1}); await yield_control(); await new Promise(() => {});',
        description="discard yielded store",
        ctx=_ctx("store-v6", PTCConfig(enabled=True, store_enabled=True)),
    )
    assert result.status.value == "yielded"
    stopped = await manager.wait_run("store-v6", run_id=result.run_id, terminate=True)
    assert stopped.status.value == "cancelled"
    assert not (tmp_path / "sessions" / "store-v6" / "ptc_store" / "store.jsonl").exists()


@pytest.mark.asyncio
async def test_store_disabled_does_not_create_store_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    manager = PTCScriptRunManager(runtime=InProcessV8Runtime())
    result = await manager.start_run(
        "store-v3",
        code='return {store: typeof store, load: typeof load};',
        description="store disabled",
        ctx=_ctx("store-v3", PTCConfig(enabled=True, store_enabled=False)),
    )
    assert result.ok is True
    assert '"store": "undefined"' in result.rendered_text
    assert '"load": "undefined"' in result.rendered_text
    assert not (tmp_path / "sessions" / "store-v3").exists()


@pytest.mark.asyncio
async def test_frozen_helpers_cover_common_ptc_control_flow():
    manager = PTCScriptRunManager(runtime=InProcessV8Runtime())
    result = await manager.start_run(
        "helpers-v1",
        code="""
        const mapped = await helpers.mapConcurrent([1, 2, 3], async (item) => {
            if (item === 2) throw Object.assign(new Error("bad item"), {code: "ITEM_BAD"});
            return item * 2;
        }, 2);
        const first = await helpers.firstSuccess([
            async () => { throw new Error("first failed"); },
            async () => 42,
        ]);
        const allFailed = await helpers.firstSuccess([
            async () => { throw Object.assign(new Error("fallback one"), {code: "ONE"}); },
            async () => { throw new Error("fallback two"); },
        ]);
        const parsed = helpers.parseResult({result: '{"ok":true}'});
        const pages = await helpers.paginate(async (_cursor, pageIndex) =>
            pageIndex === 0 ? {items: [1, 2], next: "next"} : {items: [3], done: true}
        );
        const urls = helpers.extractUrls({text: "See https://example.com/a and https://example.com/b."}, 1);
        const preview = helpers.preview({items: [1, 2, 3, 4, 5]}, 80);
        const descriptor = Object.getOwnPropertyDescriptor(globalThis, "helpers");
        return {
            mapped,
            first,
            allFailed,
            parsed,
            pages,
            urls,
            preview,
            frozen: Object.isFrozen(helpers),
            writable: descriptor.writable,
            configurable: descriptor.configurable,
        };
        """,
        description="exercise frozen PTC helpers",
        ctx=_ctx("helpers-v1", PTCConfig(enabled=True, store_enabled=False)),
    )
    assert result.ok is True
    assert '"ok": [{"index": 0, "item": 1, "value": 2}, {"index": 2, "item": 3, "value": 6}]' in result.rendered_text
    assert '"error": "ITEM_BAD: bad item"' in result.rendered_text
    assert '"first": {"ok": true, "index": 1, "value": 42}' in result.rendered_text
    assert '"allFailed": {"ok": false, "errors": [{"index": 0, "error": "ONE: fallback one"}, {"index": 1, "error": "fallback two"}]}' in result.rendered_text
    assert '"parsed": {"ok": true}' in result.rendered_text
    assert '"pages": {"items": [1, 2, 3], "pages": 2, "truncated": false}' in result.rendered_text
    assert '"urls": ["https://example.com/a"]' in result.rendered_text
    assert '"frozen": true' in result.rendered_text
    assert '"writable": false' in result.rendered_text
    assert '"configurable": false' in result.rendered_text


@pytest.mark.asyncio
async def test_frozen_helpers_map_concurrent_stream_yields_completion_order():
    manager = PTCScriptRunManager(runtime=InProcessV8Runtime())

    async def work(_name: str, args: dict[str, Any]) -> Any:
        delays = {0: 0.08, 1: 0.01, 2: 0.01}
        await asyncio.sleep(delays[args["item"]])
        if args["item"] == 1:
            raise RuntimeError("item failed")
        return args["item"] * 2

    context = PTCExecutionContext(
        session_id="helpers-stream-v1",
        tool_names=("work",),
        all_tools=({"name": "work", "category": "test", "description": "work"},),
        executor=work,
        config=PTCConfig(enabled=True, store_enabled=False),
    )
    result = await manager.start_run(
        "helpers-stream-v1",
        code="""
        const observed = [];
        for await (const item of helpers.mapConcurrentStream(
            [0, 1, 2],
            value => tools.work({item: value}),
            2
        )) {
            observed.push({index: item.index, ok: item.ok, value: item.value, error: item.error});
        }
        return observed;
        """,
        description="stream concurrent helper results",
        ctx=context,
    )

    assert result.ok is True
    assert (
        '"index": 1, "ok": false, "error": "TOOL_EXECUTION_ERROR: item failed"'
        in result.rendered_text
    )
    assert '"index": 2, "ok": true, "value": 4' in result.rendered_text
    assert '"index": 0, "ok": true, "value": 0' in result.rendered_text
    assert result.rendered_text.index('"index": 1') < result.rendered_text.index('"index": 2')
    assert result.rendered_text.index('"index": 2') < result.rendered_text.index('"index": 0')


@pytest.mark.asyncio
async def test_store_error_code_is_read_only(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    manager = PTCScriptRunManager(runtime=InProcessV8Runtime())
    result = await manager.start_run(
        "store-v5",
        code="""
        try {
            await store("invalid", undefined);
        } catch (error) {
            error.code = "tampered";
            const descriptor = Object.getOwnPropertyDescriptor(error, "code");
            return {code: error.code, writable: descriptor.writable, configurable: descriptor.configurable};
        }
        """,
        description="freeze store error code",
        ctx=_ctx("store-v5", PTCConfig(enabled=True, store_enabled=True)),
    )
    assert result.ok is True
    assert '"code": "PTC_STORE_INVALID_INPUT"' in result.rendered_text
    assert '"writable": false' in result.rendered_text
    assert '"configurable": false' in result.rendered_text


@pytest.mark.asyncio
async def test_store_stats_are_emitted_only_in_terminal_activity(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )

    class _Session:
        def __init__(self) -> None:
            self.events: list[dict[str, Any]] = []

        def get_session_id(self) -> str:
            return "store-v7"

        async def write_stream(self, chunk: Any) -> None:
            self.events.append(getattr(chunk, "payload", chunk))

    session = _Session()
    manager = PTCScriptRunManager(runtime=InProcessV8Runtime())
    result = await manager.start_run(
        "store-v7",
        code='await store("stats", {value: 1}); await load("missing"); return "ok";',
        description="emit store stats",
        ctx=_ctx("store-v7", PTCConfig(enabled=True, store_enabled=True), session),
    )
    assert result.ok is True
    terminal = [
        event["ptc_activity"]
        for event in session.events
        if event.get("ptc_activity", {}).get("kind") == "run_status"
        and "store_stats" in event.get("ptc_activity", {})
    ]
    assert len(terminal) == 1
    assert terminal[0]["store_stats"]["writes"] == 1
    assert terminal[0]["store_stats"]["loads"] == 1


@pytest.mark.asyncio
async def test_large_store_value_round_trips_without_prompt_truncation(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    manager = PTCScriptRunManager(runtime=InProcessV8Runtime())
    config = PTCConfig(enabled=True, store_enabled=True)
    saved = await manager.start_run(
        "store-v8",
        code='const payload = "x".repeat(64 * 1024); await store("large", {payload}); return payload.length;',
        description="store a large value",
        ctx=_ctx("store-v8", config),
    )
    assert saved.ok is True
    assert "65536" in saved.rendered_text

    loaded = await manager.start_run(
        "store-v8",
        code='const value = await load("large"); return value.payload.length;',
        description="load the large value",
        ctx=_ctx("store-v8", config),
    )
    assert loaded.ok is True
    assert "65536" in loaded.rendered_text

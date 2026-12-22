# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Behavior tests for the PTC program/session store seams."""

from __future__ import annotations

import json

import pytest

from jiuwenswarm.agents.harness.ptc.runtime.base import PTCStoreError, PTCStoreErrorCode
from jiuwenswarm.agents.harness.ptc.store.file_backend import append_bytes
from jiuwenswarm.agents.harness.ptc.store.manager import PTCSessionStoreManager
from jiuwenswarm.agents.harness.ptc.store.program_store import ProgramStore
from jiuwenswarm.agents.harness.ptc.store.records import encode_set_record
from jiuwenswarm.agents.harness.ptc.store.session_store import PTCSessionStore


@pytest.mark.asyncio
async def test_program_store_stages_read_your_writes_and_cold_loads_latest_value(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )

    session_store = PTCSessionStore("session-1")
    program_store = ProgramStore(session_store=session_store, run_id="run-1")
    await program_store.prepare()

    await program_store.stage("scan", '{"items":[1]}', "initial scan")
    found, value = await program_store.read("scan")
    assert (found, value) == (True, '{"items":[1]}')

    await program_store.stage("scan", '{"items":[1,2,3]}', None)
    telemetry = await program_store.commit()
    assert telemetry.writes == 1
    assert telemetry.write_keys == ("scan",)

    store_path = tmp_path / "sessions" / "session-1" / "ptc_store" / "store.jsonl"
    records = [json.loads(line) for line in store_path.read_text(encoding="utf-8").splitlines()]
    assert len(records) == 1
    assert records[0]["value"] == {"items": [1, 2, 3]}
    assert records[0]["desc"] == "initial scan"

    cold_store = PTCSessionStore("session-1")
    await cold_store.prepare()
    found, value = await cold_store.read_live("scan")
    assert (found, value) == (True, '{"items":[1,2,3]}')
    assert cold_store.index()[0].desc == "initial scan"


@pytest.mark.asyncio
async def test_empty_description_inherits_and_desc_is_truncated(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    session_store = PTCSessionStore("session-desc")
    first = ProgramStore(session_store=session_store, run_id="run-desc-1", max_desc_chars=4)
    await first.prepare()
    await first.stage("key", "1", "long description")
    await first.commit()

    second = ProgramStore(session_store=session_store, run_id="run-desc-2", max_desc_chars=4)
    await second.prepare()
    await second.stage("key", "2", "")
    await second.commit()

    assert session_store.index()[0].desc == "long"


@pytest.mark.asyncio
async def test_program_store_missing_key_and_discard_leave_no_file(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )

    session_store = PTCSessionStore("session-2")
    program_store = ProgramStore(session_store=session_store, run_id="run-2")
    await program_store.prepare()

    assert await program_store.read("missing") == (False, None)
    await program_store.stage("discarded", "null")
    program_store.discard()

    assert not (tmp_path / "sessions" / "session-2" / "ptc_store" / "store.jsonl").exists()


@pytest.mark.asyncio
async def test_session_store_rejects_non_standard_json_and_preserves_append_only_shape(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )

    session_store = PTCSessionStore("session-3")
    program_store = ProgramStore(session_store=session_store, run_id="run-3")
    await program_store.prepare()

    with pytest.raises(Exception, match="JSON"):
        await program_store.stage("bad", "NaN")

    await program_store.stage("ok", "true")
    await program_store.commit()
    path = tmp_path / "sessions" / "session-3" / "ptc_store" / "store.jsonl"
    assert path.read_bytes().endswith(b"\n")


@pytest.mark.asyncio
async def test_commit_is_idempotent_and_discarded_commit_is_noop(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    session_store = PTCSessionStore("session-idempotent")
    program_store = ProgramStore(session_store=session_store, run_id="run-idempotent")
    await program_store.prepare()
    await program_store.stage("key", "1")

    first = await program_store.commit()
    path = tmp_path / "sessions" / "session-idempotent" / "ptc_store" / "store.jsonl"
    size_after_first = path.stat().st_size
    second = await program_store.commit()
    assert second == first
    assert path.stat().st_size == size_after_first

    discarded = ProgramStore(session_store=session_store, run_id="run-discarded")
    await discarded.prepare()
    await discarded.stage("discarded", "2")
    discarded.discard()
    assert await discarded.commit() == discarded.telemetry()
    assert path.stat().st_size == size_after_first


@pytest.mark.asyncio
async def test_session_store_incrementally_syncs_external_append_and_rebuilds_inode(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    session_store = PTCSessionStore("session-sync")
    first = ProgramStore(session_store=session_store, run_id="run-first")
    await first.prepare()
    await first.stage("first", "1")
    await first.commit()
    path = tmp_path / "sessions" / "session-sync" / "ptc_store" / "store.jsonl"

    appended, _, _ = encode_set_record(
        seq=2,
        run_id="run-external",
        key="external",
        value_json='{"ok":true}',
        desc="external",
        timestamp=2.0,
    )
    append_bytes(path, appended)
    assert await session_store.read_live("external") == (True, '{"ok":true}')

    replacement = tmp_path / "replacement.jsonl"
    replacement_line, _, _ = encode_set_record(
        seq=1,
        run_id="run-replaced",
        key="replaced",
        value_json='"new"',
        desc="",
        timestamp=3.0,
    )
    replacement.write_bytes(replacement_line)
    replacement.replace(path)
    assert await session_store.read_live("replaced") == (True, '"new"')
    assert await session_store.read_live("first") == (False, None)


@pytest.mark.asyncio
async def test_session_quota_is_rejected_while_staging(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    session_store = PTCSessionStore("session-quota", max_session_bytes=128)
    program_store = ProgramStore(session_store=session_store, run_id="run-quota")
    await program_store.prepare()

    with pytest.raises(PTCStoreError) as raised:
        await program_store.stage("large", '"' + ("x" * 128) + '"')
    assert raised.value.code is PTCStoreErrorCode.QUOTA_EXCEEDED
    assert not (tmp_path / "sessions" / "session-quota" / "ptc_store").exists()


@pytest.mark.asyncio
async def test_incomplete_tail_is_truncated_before_next_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    path = tmp_path / "sessions" / "session-tail" / "ptc_store" / "store.jsonl"
    first, _, _ = encode_set_record(
        seq=1,
        run_id="run-tail-1",
        key="first",
        value_json="1",
        desc="",
        timestamp=1.0,
    )
    path.parent.mkdir(parents=True)
    path.write_bytes(first + b'{"op":"set","key":"incomplete"')

    session_store = PTCSessionStore("session-tail")
    await session_store.prepare()
    assert await session_store.read_live("first") == (True, "1")

    program_store = ProgramStore(session_store=session_store, run_id="run-tail-2")
    await program_store.prepare()
    await program_store.stage("second", "2")
    await program_store.commit()
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [record["key"] for record in records] == ["first", "second"]


@pytest.mark.asyncio
async def test_middle_corruption_poison_sessions_store(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    path = tmp_path / "sessions" / "session-poison" / "ptc_store" / "store.jsonl"
    first, _, _ = encode_set_record(
        seq=1,
        run_id="run-poison-1",
        key="first",
        value_json="1",
        desc="",
        timestamp=1.0,
    )
    second, _, _ = encode_set_record(
        seq=2,
        run_id="run-poison-2",
        key="second",
        value_json="2",
        desc="",
        timestamp=2.0,
    )
    path.parent.mkdir(parents=True)
    path.write_bytes(first + b"not-json\n" + second)

    session_store = PTCSessionStore("session-poison")
    with pytest.raises(PTCStoreError) as raised:
        await session_store.prepare()
    assert raised.value.code is PTCStoreErrorCode.SESSION_POISONED
    with pytest.raises(PTCStoreError) as follow_up:
        await session_store.read_live("first")
    assert follow_up.value.code is PTCStoreErrorCode.SESSION_POISONED


@pytest.mark.asyncio
async def test_failed_append_rolls_back_without_poisoning_the_store(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    import jiuwenswarm.agents.harness.ptc.store.session_store as session_store_module

    store = PTCSessionStore("session-rollback")
    first = ProgramStore(session_store=store, run_id="run-1")
    await first.prepare()
    await first.stage("stable", "1")
    await first.commit()
    path = tmp_path / "sessions" / "session-rollback" / "ptc_store" / "store.jsonl"
    original = path.read_bytes()
    real_append = session_store_module.append_bytes

    def append_then_fail(path_arg, payload, *, truncate_to=None):
        real_append(path_arg, payload, truncate_to=truncate_to)
        raise OSError("simulated fsync failure")

    monkeypatch.setattr(session_store_module, "append_bytes", append_then_fail)
    second = ProgramStore(session_store=store, run_id="run-2")
    await second.prepare()
    await second.stage("unstable", "2")
    with pytest.raises(PTCStoreError) as exc_info:
        await second.commit()

    assert exc_info.value.code is PTCStoreErrorCode.STORAGE_FAILED
    assert path.read_bytes() == original
    assert await store.read_live("stable") == (True, "1")
    assert await store.read_live("unstable") == (False, None)


def test_store_manager_evicts_only_the_process_local_cache():
    manager = PTCSessionStoreManager()
    first = manager.get_session_store("session-evict")
    manager.evict("session-evict")
    second = manager.get_session_store("session-evict")

    assert second is not first


@pytest.mark.asyncio
async def test_configured_key_length_is_used_for_host_commit_validation(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    manager = PTCSessionStoreManager()
    key = "k" * 300
    program_store = manager.create_program_store(
        session_id="session-long-key",
        run_id="run-long-key",
        max_key_length=512,
    )
    await program_store.prepare()
    await program_store.stage(key, "1")
    await program_store.commit()

    assert await manager.get_session_store("session-long-key").read_live(key) == (True, "1")

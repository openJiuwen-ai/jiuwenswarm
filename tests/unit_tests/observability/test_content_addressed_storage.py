# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Storage of content-addressed sequences behind the trajectory records."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import zlib
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from jiuwenswarm.observability.models import (
    AddressedSequenceData,
    SequenceNodeData,
    TraceRecordData,
)
from jiuwenswarm.observability.store import _WINDOW_RECORD_V1, AsyncTrajectoryReader, TrajectoryStore

test_logger = logging.getLogger("tests.content_addressed_storage")

_TRACE_ID = "a" * 32


def _sequence(key: str, elements: list[str]) -> AddressedSequenceData:
    """Build a chain the way Agent Core does: seq(i) = H(seq(i-1) || H(e))."""
    import hashlib

    nodes: list[SequenceNodeData] = []
    blobs: dict[str, bytes] = {}
    previous: str | None = None
    for depth, element in enumerate(elements, start=1):
        content = element.encode()
        blob_hash = hashlib.sha256(content).hexdigest()
        blobs[blob_hash] = content
        digest = hashlib.sha256()
        digest.update((previous or "").encode())
        digest.update(b"\x00")
        digest.update(blob_hash.encode())
        seq_hash = digest.hexdigest()
        nodes.append(SequenceNodeData(seq_hash, previous, blob_hash, depth))
        previous = seq_hash
    return AddressedSequenceData(
        key=key,
        seq_hash=nodes[-1].seq_hash,
        depth=len(nodes),
        nodes=tuple(nodes),
        blobs=blobs,
    )


def _record(
    span_id: str,
    sequence: AddressedSequenceData | None = None,
    *,
    created_at: int = 1_700_000,
) -> TraceRecordData:
    return TraceRecordData(
        raw_json=b'{"resourceSpans":[]}',
        raw_sha256="0" * 64,
        trace_id=_TRACE_ID,
        span_id=span_id,
        parent_span_id=None,
        start_time_unix_nano=1,
        end_time_unix_nano=2,
        session_id="session-1",
        request_id="request-1",
        run_id="run-1",
        agent_mode="agent.work.normal",
        schema_version="2",
        source="processor",
        created_at=created_at,
        execution_subject_id="main",
        lifecycle="running",
        record_revision=1,
        observed_time_unix_nano=1,
        update_kind="attributes",
        logical_size_bytes=4096,
        sequences=() if sequence is None else (sequence,),
    )


def _window_commit(span_id: str, payload: dict[str, Any]) -> TraceRecordData:
    attributes = [
        {"key": "openjiuwen.trajectory.event_kind", "value": {"stringValue": "context.window.commit"}},
        {"key": "openjiuwen.trajectory.payload", "value": {"stringValue": json.dumps(payload, ensure_ascii=False)}},
    ]
    span = {"name": "context.window.commit", "traceId": _TRACE_ID, "spanId": span_id, "attributes": attributes}
    otlp = {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}
    raw_json = json.dumps(otlp, ensure_ascii=False, separators=(",", ":")).encode()
    return replace(
        _record(span_id),
        raw_json=raw_json,
        raw_sha256=hashlib.sha256(raw_json).hexdigest(),
        lifecycle="final",
        logical_size_bytes=len(raw_json),
    )


@pytest.mark.asyncio
async def test_window_records_share_messages_across_reopen_and_restore_original_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_path = tmp_path / "trajectory.sqlite3"
    message = {"role": "user", "message_id": "m1", "content": "你好" * 80, "metadata": {"z": 1, "a": 2}}
    reordered = {**dict(reversed(list(message.items()))), "metadata": {"a": 2, "z": 1}}
    changed = {**message, "metadata": {"z": 3, "a": 2}}
    legacy = _window_commit("1" * 16, {"messages": [message], "delta": []})
    delta = _window_commit("2" * 16, {"delta": [{"op": "insert", "index": 0, "message_id": "m1", "message": message}]})
    baseline = _window_commit("3" * 16, {"messages": [reordered, message, changed], "delta": []})
    conflict = _window_commit(baseline.span_id, {"messages": [{**message, "content": "conflict"}]})
    store = TrajectoryStore(database_path)
    store.initialize()
    try:
        with monkeypatch.context() as legacy_writer:
            legacy_writer.setattr("jiuwenswarm.observability.store._address_window_record", lambda raw: (raw, ()))
            store.write_records([legacy])
        assert _counts(database_path) == (0, 0)
        store.write_records([delta])
        assert _counts(database_path) == (1, 1)
    finally:
        store.close()

    store = TrajectoryStore(database_path)
    store.initialize()
    try:
        store.write_records([baseline])
        assert store.write_records([baseline, conflict]).conflicts == 1
        assert _counts(database_path) == (2, 3)
        assert store.fetch_raw_sha256(_TRACE_ID, baseline.span_id) == baseline.raw_sha256
        for record in (legacy, delta, baseline):
            assert store.fetch_raw(_TRACE_ID, record.span_id) == record.raw_json
    finally:
        store.close()

    with sqlite3.connect(database_path) as connection:
        rows = connection.execute("SELECT raw_json FROM otlp_span_records ORDER BY span_id").fetchall()
    assert zlib.decompress(rows[0][0]) == legacy.raw_json
    assert b"message_ref" in zlib.decompress(rows[1][0])
    assert b"messages_ref" in zlib.decompress(rows[2][0])
    assert message["content"].encode() not in zlib.decompress(rows[2][0])

    reader = AsyncTrajectoryReader(database_path)
    detail = await reader.get_subject_records("session-1", "main", since_revision=0, limit=10)
    archive = [line async for line in reader.iter_session_archive_lines("session-1") if line["type"] == "record"]
    assert detail is not None
    assert [record["otlp"] for record in detail["records"]] == [
        json.loads(record.raw_json) for record in (legacy, delta, baseline)
    ]
    assert {line["span_id"]: line["raw_json"].encode() for line in archive} == {
        record.span_id: record.raw_json for record in (legacy, delta, baseline)
    }
    for record in (legacy, delta, baseline):
        assert await reader.get_raw_record("session-1", _TRACE_ID, record.span_id) == record.raw_json


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("damage", "error"),
    [
        ("missing_blob", "Missing or damaged trajectory window message sequence"),
        ("invalid_blob", "Missing or damaged trajectory window message sequence"),
        ("invalid_layout", "Invalid stored trajectory window JSON layout"),
    ],
)
async def test_damaged_window_is_isolated_from_other_records(tmp_path: Path, damage: str, error: str) -> None:
    database_path = tmp_path / "trajectory.sqlite3"
    damaged = _window_commit("1" * 16, {"messages": [{"message_id": "m1"}]})
    healthy = _window_commit("2" * 16, {"messages": [{"message_id": "m2"}]})
    store = TrajectoryStore(database_path)
    store.initialize()
    try:
        store.write_records([damaged])
        with closing(sqlite3.connect(database_path)) as connection:
            (blob_hash,) = connection.execute("SELECT blob_hash FROM trajectory_blobs").fetchone()
        store.write_records([healthy])
    finally:
        store.close()
    with closing(sqlite3.connect(database_path)) as connection, connection:
        if damage == "missing_blob":
            connection.execute("DELETE FROM trajectory_blobs WHERE blob_hash = ?", (blob_hash,))
        elif damage == "invalid_blob":
            connection.execute(
                "UPDATE trajectory_blobs SET content = ? WHERE blob_hash = ?",
                (b"invalid compression", blob_hash),
            )
        else:
            connection.execute(
                "UPDATE otlp_span_records SET raw_json = ? WHERE trace_id = ? AND span_id = ?",
                (zlib.compress(_WINDOW_RECORD_V1), _TRACE_ID, damaged.span_id),
            )

    reader = AsyncTrajectoryReader(database_path)
    detail = await reader.get_subject_records("session-1", "main", since_revision=0, limit=10)
    assert detail is not None
    assert [(record["span_id"], record["raw_valid"], record["otlp"]) for record in detail["records"]] == [
        (damaged.span_id, False, None),
        (healthy.span_id, True, json.loads(healthy.raw_json)),
    ]
    assert detail["next_since_revision"] == detail["records"][-1]["ingest_seq"]

    archive = [line async for line in reader.iter_session_archive_lines("session-1")]
    assert [(line["span_id"], line["raw_json"].encode()) for line in archive if line["type"] == "record"] == [
        (healthy.span_id, healthy.raw_json),
    ]
    assert archive[-1] == {"type": "end", "records": 1, "lines": len(archive) - 1}
    assert await reader.get_raw_record("session-1", _TRACE_ID, healthy.span_id) == healthy.raw_json
    with pytest.raises(ValueError, match=error):
        await reader.get_raw_record("session-1", _TRACE_ID, damaged.span_id)


def _counts(database_path: Path) -> tuple[int, int]:
    connection = sqlite3.connect(database_path)
    try:
        blobs = connection.execute("SELECT COUNT(*) FROM trajectory_blobs").fetchone()[0]
        nodes = connection.execute("SELECT COUNT(*) FROM trajectory_sequences").fetchone()[0]
        return int(blobs), int(nodes)
    finally:
        connection.close()


def test_a_growing_conversation_stores_only_what_it_added(tmp_path: Path) -> None:
    """Restating a conversation costs its increment, not its length."""
    database_path = tmp_path / "trajectory.sqlite3"
    store = TrajectoryStore(database_path)
    store.initialize()
    try:
        first = _sequence("gen_ai.input.messages", [f"m{i}" for i in range(5)])
        store.write_records([_record("b" * 16, first)], ())
        after_first = _counts(database_path)

        grown = _sequence("gen_ai.input.messages", [f"m{i}" for i in range(7)])
        store.write_records([_record("c" * 16, grown)], ())
        after_second = _counts(database_path)
    finally:
        store.close()

    assert after_first == (5, 5)
    # Two more messages, two more blobs, two more nodes -- the shared prefix
    # of five is stored once.
    assert after_second == (7, 7)
    test_logger.info("growth cost %s new rows", tuple(b - a for a, b in zip(after_first, after_second)))


def test_restating_the_same_content_writes_nothing_new(tmp_path: Path) -> None:
    """A tool definition restated on every call is stored once."""
    database_path = tmp_path / "trajectory.sqlite3"
    store = TrajectoryStore(database_path)
    store.initialize()
    tools = _sequence("gen_ai.tool.definitions", ["tool-a", "tool-b", "tool-c"])
    try:
        for index in range(6):
            store.write_records([_record(f"{index:016x}", tools)], ())
        counts = _counts(database_path)
    finally:
        store.close()

    assert counts == (3, 3)


def test_a_reference_is_stored_instead_of_the_rebuilt_size(tmp_path: Path) -> None:
    """The budget column states what a reader receives, not what is stored."""
    database_path = tmp_path / "trajectory.sqlite3"
    store = TrajectoryStore(database_path)
    store.initialize()
    try:
        store.write_records(
            [_record("d" * 16, _sequence("gen_ai.input.messages", ["one", "two"]))],
            (),
        )
    finally:
        store.close()

    connection = sqlite3.connect(database_path)
    try:
        row = connection.execute(
            "SELECT raw_size_bytes, LENGTH(raw_json) AS stored FROM trajectory_current_records"
        ).fetchone()
    finally:
        connection.close()

    assert int(row[0]) == 4096
    assert int(row[1]) < int(row[0])


def test_retention_keeps_content_that_is_still_being_restated(tmp_path: Path) -> None:
    """Content ages by when it was last referenced, not when it first appeared.

    A tool definition stated at the start of a long session is referenced
    again on every call; expiring it by first appearance would break records
    written minutes ago.
    """
    database_path = tmp_path / "trajectory.sqlite3"
    store = TrajectoryStore(database_path, retention_days=1)
    store.initialize()
    tools = _sequence("gen_ai.tool.definitions", ["tool-a"])
    day = 86_400
    try:
        store.write_records([_record("e" * 16, tools, created_at=day)], ())
        # The same content restated much later refreshes when it was needed.
        store.write_records([_record("f" * 16, tools, created_at=day * 10)], ())
        store.delete_expired(now=day * 10 + 60)
        counts = _counts(database_path)
    finally:
        store.close()

    assert counts == (1, 1)


async def _resolve(database_path: Path, heads: list[str], *, since: int = 0):
    from jiuwenswarm.observability.store import AsyncTrajectoryReader

    reader = AsyncTrajectoryReader(database_path, session_scoped=False)
    return await reader.resolve_sequences("session-1", heads, since_revision=since)


def test_a_chain_resolves_into_its_elements_in_order(tmp_path: Path) -> None:
    import asyncio

    database_path = tmp_path / "trajectory.sqlite3"
    store = TrajectoryStore(database_path)
    store.initialize()
    sequence = _sequence("gen_ai.input.messages", ["one", "two", "three"])
    try:
        store.write_records([_record("a" * 16, sequence)], ())
    finally:
        store.close()

    resolved = asyncio.run(_resolve(database_path, [sequence.seq_hash]))

    elements = resolved["sequences"][sequence.seq_hash]
    assert [resolved["blobs"][element] for element in elements] == ["one", "two", "three"]


def test_a_resumed_reader_is_not_sent_what_it_already_holds(tmp_path: Path) -> None:
    """The reader's revision decides what crosses the wire, not the page size."""
    import asyncio

    database_path = tmp_path / "trajectory.sqlite3"
    store = TrajectoryStore(database_path)
    store.initialize()
    try:
        early = _sequence("gen_ai.input.messages", ["one", "two"])
        store.write_records([_record("a" * 16, early)], ())
        grown = _sequence("gen_ai.input.messages", ["one", "two", "three"])
        store.write_records([_record("b" * 16, grown)], ())
    finally:
        store.close()

    connection = sqlite3.connect(database_path)
    try:
        first_batch = int(
            connection.execute(
                "SELECT MIN(first_change_seq) FROM trajectory_blobs"
            ).fetchone()[0]
        )
    finally:
        connection.close()

    cold = asyncio.run(_resolve(database_path, [grown.seq_hash]))
    resumed = asyncio.run(_resolve(database_path, [grown.seq_hash], since=first_batch))

    # The chain is stated in full either way; only its content is withheld.
    assert cold["sequences"][grown.seq_hash] == resumed["sequences"][grown.seq_hash]
    assert len(cold["blobs"]) == 3
    assert set(resumed["blobs"]) == {grown.nodes[-1].blob_hash}
    test_logger.info("resumed read carried %d of %d elements", len(resumed["blobs"]), 3)


def test_sequences_shared_by_several_records_are_walked_once(tmp_path: Path) -> None:
    """Spans sharing a prefix resolve together without repeating it."""
    import asyncio

    database_path = tmp_path / "trajectory.sqlite3"
    store = TrajectoryStore(database_path)
    store.initialize()
    short = _sequence("gen_ai.input.messages", ["one", "two"])
    long = _sequence("gen_ai.input.messages", ["one", "two", "three", "four"])
    try:
        store.write_records([_record("a" * 16, short), _record("b" * 16, long)], ())
    finally:
        store.close()

    resolved = asyncio.run(_resolve(database_path, [short.seq_hash, long.seq_hash]))

    assert resolved["sequences"][short.seq_hash] == resolved["sequences"][long.seq_hash][:2]
    # Four distinct elements back two chains of two and four.
    assert len(resolved["blobs"]) == 4


def _referencing_record(span_id: str, sequence: AddressedSequenceData) -> TraceRecordData:
    """A final record whose payload names *sequence* the way Agent Core stores it."""
    record = _record(span_id, sequence)
    return TraceRecordData(
        **{
            **{
                field: getattr(record, field)
                for field in record.__dataclass_fields__
                if field not in {"raw_json", "lifecycle"}
            },
            "raw_json": (
                b'{"resourceSpans":[{"scopeSpans":[{"spans":[{'
                b'"traceId":"' + _TRACE_ID.encode() + b'","spanId":"'
                + span_id.encode() + b'","name":"chat","attributes":[{'
                b'"key":"gen_ai.input.messages","value":{"stringValue":"@oj-seq:1:'
                + sequence.seq_hash.encode() + b":" + str(sequence.depth).encode() + b'"}}]}]}]}]}'
            ),
            "lifecycle": "final",
        }
    )


async def _archive_lines(database_path: Path) -> list[dict]:
    from jiuwenswarm.observability.store import AsyncTrajectoryReader

    reader = AsyncTrajectoryReader(database_path, session_scoped=False)
    return [line async for line in reader.iter_session_archive_lines("session-1")]


@pytest.mark.parametrize("batch_size", [1, 500])
def test_archive_lines_define_content_once_before_its_first_use(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    batch_size: int,
) -> None:
    """A replay reads the archive top to bottom and never looks ahead.

    Every element and chain node is therefore stated once, just before the
    first record that needs it, and a later record sharing a prefix brings
    only its increment -- whether or not both records fall in one read batch.
    """
    import asyncio

    from jiuwenswarm.observability import store as store_module

    monkeypatch.setattr(store_module, "_ARCHIVE_RECORD_BATCH", batch_size)
    database_path = tmp_path / "trajectory.sqlite3"
    store = TrajectoryStore(database_path)
    store.initialize()
    short = _sequence("gen_ai.input.messages", ["one", "two"])
    long = _sequence("gen_ai.input.messages", ["one", "two", "three", "four"])
    try:
        store.write_records([_referencing_record("a" * 16, short)], ())
        store.write_records([_referencing_record("b" * 16, long)], ())
    finally:
        store.close()

    lines = asyncio.run(_archive_lines(database_path))
    resolved = asyncio.run(_resolve(database_path, [short.seq_hash, long.seq_hash]))

    types = [line["type"] for line in lines]
    assert types == [
        "header",
        "blob", "sequence", "blob", "sequence", "record",
        "blob", "sequence", "blob", "sequence", "record",
        "end",
    ]
    assert lines[-1] == {"type": "end", "records": 2, "lines": 11}
    blobs: dict[str, str] = {}
    nodes: dict[str, tuple[str | None, str]] = {}
    for line in lines:
        if line["type"] == "blob":
            blobs[line["hash"]] = line["text"]
        elif line["type"] == "sequence":
            assert line["blob"] in blobs
            assert line["prev"] is None or line["prev"] in nodes
            nodes[line["hash"]] = (line["prev"], line["blob"])
        elif line["type"] == "record":
            assert "otlp" not in line
            for reference in line["sequences"].values():
                assert reference["hash"] in nodes
    # Walking the archive's own lines rebuilds exactly what a live read resolves.
    for head in (short.seq_hash, long.seq_hash):
        elements: list[str] = []
        cursor: str | None = head
        while cursor is not None:
            previous, blob_hash = nodes[cursor]
            elements.append(blob_hash)
            cursor = previous
        elements.reverse()
        assert elements == resolved["sequences"][head]
        assert [blobs[element] for element in elements] == [
            resolved["blobs"][element] for element in elements
        ]
    test_logger.info("archive stated %d elements for two overlapping chains", len(blobs))


def test_archive_lines_skip_content_the_store_no_longer_holds(tmp_path: Path) -> None:
    """A lost element leaves its reference unresolved rather than failing the export."""
    import asyncio

    database_path = tmp_path / "trajectory.sqlite3"
    store = TrajectoryStore(database_path)
    store.initialize()
    sequence = _sequence("gen_ai.input.messages", ["one", "two", "three"])
    try:
        store.write_records([_referencing_record("b" * 16, sequence)], ())
    finally:
        store.close()
    connection = sqlite3.connect(database_path)
    try:
        connection.execute(
            "DELETE FROM trajectory_blobs WHERE blob_hash = ?",
            (sequence.nodes[1].blob_hash,),
        )
        connection.commit()
    finally:
        connection.close()

    lines = asyncio.run(_archive_lines(database_path))

    assert [line["type"] for line in lines] == [
        "header", "blob", "sequence", "sequence", "blob", "sequence", "record", "end",
    ]
    assert sequence.nodes[1].blob_hash not in {
        line["hash"] for line in lines if line["type"] == "blob"
    }
    test_logger.info("archive exported a record whose chain lost one element")

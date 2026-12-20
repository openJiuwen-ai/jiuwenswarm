# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise structural evidence across history, trace storage and offline replay."""

import hashlib
import json
import sqlite3
import time
import zlib
from pathlib import Path

from tests.unit_tests.test_jw_diagnose import PRIVATE, data, invoke, put_session


def _trace(data: Path) -> sqlite3.Connection:
    digest = hashlib.sha256(b"s").hexdigest()
    folder = data / ".trace/sessions" / digest[:2]
    folder.mkdir(parents=True)
    db = sqlite3.connect(folder / f"{digest}.sqlite3")
    db.execute("CREATE TABLE otlp_span_records(session_id, trace_id, span_id, parent_span_id, request_id, "
               "run_id, start_time_unix_nano, end_time_unix_nano, has_error, execution_subject_id, raw_json)")
    db.execute("CREATE TABLE trajectory_sequences(seq_hash PRIMARY KEY,prev_hash,blob_hash,depth)")
    db.execute("CREATE TABLE trajectory_blobs(blob_hash PRIMARY KEY, content)")
    return db


def _sequence(db: sqlite3.Connection, messages: list[dict]) -> str:
    previous = None
    for depth, message in enumerate(messages, 1):
        element = json.dumps(message).encode()
        digest = hashlib.sha256(element).hexdigest()
        head = hashlib.sha256(((previous or "") + "\x00" + digest).encode()).hexdigest()
        db.execute("INSERT INTO trajectory_blobs VALUES(?,?)", (digest, zlib.compress(element)))
        db.execute("INSERT INTO trajectory_sequences VALUES(?,?,?,?)", (head, previous, digest, depth))
        previous = head
    return f"@oj-seq:1:{previous}:{len(messages)}"


def _span(db: sqlite3.Connection, key: str, start: float, messages: str, rid: str = "r", subject: str = "main"):
    values = {"gen_ai.input.messages": messages, "gen_ai.usage.input_tokens": "500",
              "gen_ai.tool.definitions": json.dumps([{"description": PRIVATE}]),
              "gen_ai.system_instructions": json.dumps([{"type": "text", "content": PRIVATE}]),
              "openjiuwen.request.id": rid, "gen_ai.conversation.id": "s"}
    span = {"traceId": "a", "spanId": key, "name": "llm.call",
            "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in values.items()]}
    blob = zlib.compress(json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}).encode())
    db.execute("INSERT INTO otlp_span_records VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               ("s", "a", key, None, rid, "run", int(start * 1e9), int(start * 1e9) + 1000000, 0, subject, blob))


def _tool_message(response: str) -> dict:
    return {"role": "tool", "parts": [{"type": "tool_call_response", "id": "call1", "response": response}]}


def test_recorded_input_verifies_rendered_text_and_scope(data: Path):
    now = time.time() - 15
    history = put_session(data, "s", [{"event_type": "chat.tool_result", "timestamp": now, "request_id": "r",
                                       "tool_call_id": "call1", "rendered_result": PRIVATE}])
    db = _trace(data)
    inline = json.dumps([_tool_message(PRIVATE)])
    _span(db, "before", now - 1, inline)
    _span(db, "exact", now + 1, _sequence(db, [{"role": "user", "content": PRIVATE}, _tool_message(PRIVATE)]))
    _span(db, "changed", now + 2, json.dumps([_tool_message("changed")]))
    _span(db, "sibling", now + 3, inline, subject="subagent:a")
    _span(db, "other", now + 4, inline, rid="other")
    db.commit()
    db.close()
    result = invoke(data, "snapshot", "--session-id", "s")
    before, exact, changed, sibling, other = result["execution"]["model_calls"]
    assert not before["matches"] and not sibling["matches"] and not other["matches"]
    assert exact["roles"] == {"tool": 1, "user": 1} and exact["input_tokens"] == 500
    assert exact["tools"] == exact["system_blocks"] == exact["tool_responses"] == 1
    assert exact["matches"] == [{"tool_call_id": "call1", "ref": "history.jsonl#1", "same_text": True}]
    assert changed["matches"][0]["same_text"] is False
    history.unlink()
    args = ["report", "--diagnosis-id", result["diagnosis_id"], "--request-id", "r"]
    assert "记录文本一致" in invoke(data, *args, "--lang", "zh", text=True)
    assert "Recorded texts differ" in invoke(data, *args, "--lang", "en", text=True)
    assert len(invoke(data, "analyze", *args[1:])["execution"]["model_calls"]) == 4
    run = data / "diagnostics/jw-diagnose" / result["diagnosis_id"]
    assert (run / "samples.jsonl").is_file()
    for file in run.iterdir():
        payload = file.read_bytes()
        assert PRIVATE.encode() not in payload and hashlib.sha256(PRIVATE.encode()).hexdigest().encode() not in payload


def test_model_trace_corruption_isolated_and_duplicate_results_unattributed(data: Path):
    event = {"event_type": "chat.tool_result", "timestamp": 1, "request_id": "r",
             "tool_call_id": "call1", "rendered_result": PRIVATE}
    put_session(data, "s", [event, event])
    db = _trace(data)
    _span(db, "corrupt", 2, _sequence(db, [_tool_message(PRIVATE)]))
    db.execute("UPDATE trajectory_blobs SET content=?", (zlib.compress(b"{}"),))
    _span(db, "valid", 3, json.dumps([_tool_message(PRIVATE)]))
    _span(db, "swap", 4, "[]")
    db.execute("UPDATE otlp_span_records SET span_id='wrong' WHERE span_id='swap'")
    _span(db, "oversize", 5, "[]")
    db.execute("UPDATE otlp_span_records SET raw_json=? WHERE span_id='oversize'", (zlib.compress(b"x" * 1100000),))
    db.commit()
    db.close()
    result = invoke(data, "session", "--session-id", "s")
    corrupt, valid = result["execution"]["model_calls"]
    assert "messages" not in corrupt and valid["messages"] == 1 and not valid["matches"]
    assert result["gaps"]["model_input_unavailable"] == 2 and result["gaps"]["model_input_limit"] == 1
    assert sum(e["type"] == "session.span" for e in result["events"]) == 4

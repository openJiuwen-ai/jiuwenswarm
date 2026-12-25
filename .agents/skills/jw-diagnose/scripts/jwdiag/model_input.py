# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Read bounded GenAI input structures. Never export an input or a content fingerprint."""

import hashlib
import json
import re
import sqlite3
import zlib
from collections import Counter, defaultdict

from jwdiag.evidence import label
from jwdiag.host import mapping

LIMIT = 1024 * 1024
SEQUENCE = re.compile(r"@oj-seq:1:([a-f0-9]{64}):([1-9][0-9]{0,5})")
ROLES = ("system", "developer", "user", "assistant", "tool")


class InputReader:
    """Share a decompression and lookup budget across the newest spans of one session."""

    def __init__(self, db: sqlite3.Connection, history: list[dict], gaps: Counter):
        self.db = db
        self.gaps = gaps
        self.remaining = 16 * LIMIT
        self.nodes = 4096
        self.results = defaultdict(list)
        for row in history:
            if row["type"] == "chat.tool_result" and row.get("tool_call_id") and row.get("request_id"):
                self.results[row["request_id"], row["tool_call_id"]].append(row)

    def _inflate(self, blob: bytes) -> bytes:
        if not isinstance(blob, bytes) or not blob:
            raise ValueError("payload")
        if len(blob) > LIMIT or self.remaining <= 0:
            raise OverflowError
        decoder = zlib.decompressobj()
        raw = decoder.decompress(blob, min(LIMIT, self.remaining) + 1)
        self.remaining -= len(raw)
        if len(raw) > LIMIT or self.remaining < 0 or decoder.unconsumed_tail:
            raise OverflowError
        if not decoder.eof or decoder.unused_data:
            raise ValueError("compression")
        return raw

    def _array(self, value: str) -> list[dict]:
        link = SEQUENCE.fullmatch(value)
        if not link:
            items = json.loads(value)
            if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
                raise ValueError("array")
            if len(items) > 1024:
                raise OverflowError
            return items
        head, depth = link.groups()
        if int(depth) > min(1024, self.nodes):
            raise OverflowError
        elements = []
        for position in range(int(depth), 0, -1):
            self.nodes -= 1
            node = self.db.execute(
                "SELECT s.prev_hash, s.blob_hash, b.content FROM trajectory_sequences s "
                "JOIN trajectory_blobs b ON b.blob_hash=s.blob_hash "
                "WHERE s.seq_hash=? AND s.depth=? AND length(b.content)<=?", (head, position, LIMIT),
            ).fetchone()
            if node is None:
                raise ValueError("missing node")
            previous, digest, blob = node
            content = self._inflate(blob)
            if hashlib.sha256(content).hexdigest() != digest:
                raise ValueError("element")
            if hashlib.sha256(((previous or "") + "\x00" + digest).encode()).hexdigest() != head:
                raise ValueError("chain")
            item = json.loads(content)
            if not isinstance(item, dict):
                raise ValueError("item")
            elements.append(item)
            head = previous
        if head is not None:
            raise ValueError("depth")
        return elements[::-1]

    def _match(self, event: dict, subject: str | None, part: dict) -> dict | None:
        candidates = self.results.get((event.get("request_id"), label(part.get("id"))), [])
        if len(candidates) != 1:
            return None
        row = candidates[0]
        if row.get("timestamp") is None or row["timestamp"] >= event["timestamp"]:
            return None
        if row.get("member_name") and row.get("subagent_id"):
            return None
        expected = "main"
        if row.get("member_name"):
            expected = "member:" + row["member_name"]
        elif row.get("subagent_id"):
            expected = "subagent:" + row["subagent_id"]
        if subject != expected or row.get("context_owner_id", expected) != expected:
            return None
        if row.get("execution_session_id", event["session_id"]) != event["session_id"]:
            return None
        match = {"ref": row["ref"], "tool_call_id": row["tool_call_id"]}
        response = part.get("response")
        if isinstance(response, str) and row.get("_rendered"):
            match["same_text"] = hashlib.sha256(response.encode()).digest() == row["_rendered"]
        return match

    def _project(self, event: dict, record: sqlite3.Row, span: dict) -> None:
        if span.get("traceId") != record["trace_id"] or span.get("spanId") != record["span_id"]:
            raise ValueError("identity")
        attrs = {}
        for attr in span.get("attributes", []):
            key = mapping(attr).get("key")
            value = mapping(mapping(attr).get("value"))
            if key in attrs:
                raise ValueError("duplicate")
            attrs[key] = value.get("stringValue", value.get("intValue"))
        if (span.get("name") != "llm.call" and attrs.get("openjiuwen.trajectory.record.kind") != "inference"
                and attrs.get("gen_ai.operation.name") not in ("chat", "generate_content", "text_completion")):
            return
        for key, column in (("gen_ai.conversation.id", "session_id"), ("openjiuwen.request.id", "request_id"),
                            ("openjiuwen.execution.subject.id", "subject")):
            if key in attrs and record[column] is not None and attrs[key] != record[column]:
                raise ValueError("routing")
        subject = label(record["subject"] or attrs.get("openjiuwen.execution.subject.id"))
        result = {"subject": subject, "matches": []}
        event["model_input"] = result
        for name in ("input_tokens", "output_tokens"):
            count = str(attrs.get("gen_ai.usage." + name))
            if re.fullmatch(r"[0-9]{1,18}", count):
                result[name] = int(count)
        messages = self._array(attrs.get("gen_ai.input.messages"))
        roles = Counter()
        matches = []
        responses = 0
        for message in messages:
            role = message.get("role")
            roles[role if role in ROLES else "other"] += 1
            if role != "tool":
                continue
            for part in message.get("parts", []):
                if mapping(part).get("type") == "tool_call_response":
                    responses += 1
                    match = self._match(event, subject, part)
                    if match:
                        matches.append(match)
        result.update(messages=len(messages), roles=dict(roles), tool_responses=responses, matches=matches[:32])
        if len(matches) > 32:
            self.gaps["model_input_limit"] += 1
        for key, name in (("gen_ai.system_instructions", "system_blocks"), ("gen_ai.tool.definitions", "tools")):
            if key in attrs:
                result[name] = len(self._array(attrs[key]))

    def attach(self, event: dict, record: sqlite3.Row) -> None:
        """Keep numeric span evidence even when an input cannot be reconstructed."""
        try:
            if record["oversized"]:
                raise OverflowError
            span = json.loads(self._inflate(record["payload"]))
            for key in ("resourceSpans", "scopeSpans", "spans"):
                children = mapping(span).get(key)
                if not isinstance(children, list) or len(children) != 1:
                    raise ValueError("envelope")
                span = children[0]
            self._project(event, record, mapping(span))
        except OverflowError:
            self.gaps["model_input_limit"] += 1
        except (ValueError, TypeError, RecursionError, zlib.error, sqlite3.Error):
            self.gaps["model_input_unavailable"] += 1

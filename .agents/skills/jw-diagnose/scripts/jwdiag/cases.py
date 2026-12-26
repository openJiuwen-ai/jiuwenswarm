# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Correlate failed test cases by explicit identifiers without exposing assertions."""

import json
import xml.etree.ElementTree as xml
from collections import defaultdict
from pathlib import Path

from jwdiag.evidence import label
from jwdiag.host import mapping

MAX_CASES = 5000


def _junit(text: str) -> list[dict]:
    if "<!DOCTYPE" in text or "<!ENTITY" in text or "\x00" in text:
        raise ValueError("xml")
    try:
        root = xml.fromstring(text)
    except xml.ParseError as exc:
        raise ValueError("xml") from exc
    if root.tag not in ("testsuite", "testsuites"):
        raise ValueError("junit")
    rows = []
    for case in root.iter("testcase"):
        row = {"status": "pass"}
        for prop in case.findall("./properties/property"):
            key = prop.get("name")
            if key in {"session_id", "request_id"}:
                value = prop.get("value")
                if key in row and row[key] != value:
                    raise ValueError("conflicting_property")
                row[key] = value
        if case.find("failure") is not None:
            row["status"] = "fail"
        if case.find("error") is not None:
            row["status"] = "error"
        rows.append(row)
    return rows


def test_evidence(path: Path, events: list[dict]) -> dict:
    """Read the supplied report only. Never follow paths or commands from a case."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4 * 1024**2:
        raise ValueError("test_report")
    raw = path.read_text(encoding="utf-8-sig")
    context = {}
    if path.suffix.lower() == ".xml":
        rows = _junit(raw)
        source = "junit"
    elif path.suffix.lower() == ".json":
        report = mapping(json.loads(raw))
        rows = report.get("cases")
        context = mapping(report.get("context"))
        source = "e2e"
    else:
        raise ValueError("test_report")
    if not isinstance(rows, list) or len(rows) > MAX_CASES or not all(isinstance(r, dict) for r in rows):
        raise ValueError("cases")

    by_request = defaultdict(list)
    by_session = defaultdict(list)
    for row in events:
        if row.get("request_id"):
            by_request[row["request_id"]].append(row)
        if row.get("session_id"):
            by_session[row["session_id"]].append(row)
    failures = []
    count = 0
    for index, case in enumerate(rows, 1):
        state = str(case.get("status", "")).lower()
        if state not in {"failed", "fail", "error"}:
            continue
        count += 1
        if len(failures) >= 50:
            continue
        sid = case.get("session_id", context.get("session_id"))
        rid = case.get("request_id", context.get("request_id"))
        item = {"case": index, "status": state, "match": "unlinked", "refs": []}
        failures.append(item)
        if (sid is not None and not label(sid)) or (rid is not None and not label(rid)):
            continue
        if rid is not None:
            records = by_request.get(str(rid), [])
            sessions = {row["session_id"] for row in records if row.get("session_id")}
            if sid is not None:
                records = [row for row in records if row.get("session_id") == str(sid)]
            elif len(sessions) > 1:
                item["match"] = "ambiguous"
                continue
            match = "request"
        elif sid is not None:
            records = by_session.get(str(sid), [])
            match = "session"
        else:
            continue
        if not records:
            continue
        item.update(match=match, events=len(records), refs=[records[0]["ref"], records[-1]["ref"]])
        if match == "request":
            signals = [row for row in records if row["type"] == "chat.error" or row.get("ok") is False
                       or row.get("delivered_to_gateway") is False]
            item["errors"] = [row["ref"] for row in signals[:4]]
            item["final_seen"] = any(row["type"] == "chat.final" for row in records)
    return {"source": source, "cases": len(rows), "failed": count, "failures": failures}

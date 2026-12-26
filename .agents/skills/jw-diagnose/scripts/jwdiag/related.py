# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Find repository precedents from observed diagnostic signals, without indexing session content."""

import re
from pathlib import Path

DOCS = Path(__file__).resolve().parents[4] / "agent-docs"
ENTRY = re.compile(r"^\| \[([BS]_[\w.-]+)\]\(([\w./-]+\.md)\) \| ([BS]) \| ([^|]+)\|")
# Require a match in every concept group. Use only document IDs and titles for ranking.
CONCEPTS = {
    "worker_stack": (("worker", "事件循环", "event-loop"), ("阻塞", "卡顿", "block", "stall")),
    "ipc_alive": (("ipc", "ack"), ("积压", "心跳", "阻塞", "背压")),
    "ack_missing": (("ipc", "ack", "确认"), ("积压", "心跳", "流完成", "背压")),
    "delivery": (("gateway", "投递", "流完成"), ("失败", "确认", "恢复", "丢失")),
    "worker_change": (("worker",), ("换代", "重启", "退出", "恢复")),
    "gateway_lock": (("gateway", "websocket"), ("锁", "阻塞", "等待")),
    "rss_growth": (("内存", "memory", "rss"), ("增长", "泄漏", "泄露", "leak")),
    "skill_stale": (("skill", "技能"), ("索引", "刷新", "index")),
    "unmatched_tool": (("工具", "tool"), ("结果", "result", "中断")),
}
ALIASES = {"repeated_stack": "worker_stack", "loop": "worker_stack", "front_lag": "worker_stack",
           "backlog": "ipc_alive", "credits": "ipc_alive", "gateway_send": "gateway_lock"}


def related(observations: list[dict]) -> dict:
    """Return existing local paths with matching signals and their original evidence references."""
    signals = {}
    for item in observations:
        code = item["code"]
        pattern = ALIASES.get(code, code)
        if pattern in CONCEPTS:
            signals[code] = (CONCEPTS[pattern], item["refs"][:2])
    result = {"matches": [], "unavailable": []}
    if not signals:
        return result
    for area, kind in (("bugfix", "B"), ("specs", "S")):
        root = DOCS / area
        index = root / "INDEX.md"
        try:
            if index.is_symlink() or not index.is_file() or index.stat().st_size > 4 * 1024**2:
                raise ValueError("index")
            lines = index.read_text(encoding="utf-8").splitlines()
        except (OSError, ValueError):
            result["unavailable"].append(area)
            continue
        matches = {}
        for line in lines:
            entry = ENTRY.match(line)
            if not entry or entry[3] != kind or entry[2] in matches:
                continue
            path = root / entry[2]
            if path.stem != entry[1] or ".." in path.parts or "enterprise" in path.parts or "企业版" in entry[4]:
                continue
            terms = (entry[1] + " " + entry[4]).lower()
            evidence = {code: refs for code, (groups, refs) in signals.items()
                        if all(any(word in terms for word in group) for group in groups)}
            if not evidence:
                continue
            try:
                if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
                    continue
            except (OSError, RuntimeError):
                continue
            matches[entry[2]] = {"id": entry[1], "path": f".agents/agent-docs/{area}/{entry[2]}", "signals": evidence}
        ranked = sorted(matches.values(), key=lambda row: (-len(row["signals"]), row["path"]))
        result["matches"].extend(ranked[:5])
    return result

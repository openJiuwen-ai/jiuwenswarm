"""R-141 取证：强杀 worker 后，失败事实/失败历史/元数据三环逐一核对。

取证点：
  1. 执行事实：metadata.runtime（interrupted/failed？）
  2. 失败历史记录：history.jsonl 里有无 supervisor_failure_record（chat.error）
  3. 元数据：metadata.json 的 last_turn_error 是否写入
  4. user 记录：该请求的 user 记录是否已入保留历史（栅栏放行条件）
"""
import importlib
import logging
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger(__name__)

import asyncio
import glob
import json
import os
import re
import subprocess
import sys
import time
import uuid

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__))]

from recheck_issues import Client, WS_URL, note, collect_state  # noqa: E402


def latest_worker_pid():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    logs = sorted(glob.glob(os.path.join(root, "logs", "swarm-*.log")))
    pids = []
    log_text = Path(logs[-1]).read_text(encoding="utf-8", errors="replace")
    for line in log_text.splitlines():
        m = re.search(r"agent_ready pid=(\d+)", line)
        if m:
            pids.append(int(m.group(1)))
    return pids[-1] if pids else None


def session_files(sid):
    base = os.path.expanduser(f"~/.jiuwenswarm/profile/agent/sessions/{sid}")
    return {
        "history": os.path.join(base, "history.jsonl"),
        "metadata": os.path.join(base, "metadata.json"),
    }


async def main():
    ws = await importlib.import_module("websockets").connect(WS_URL)
    client = Client(ws)
    try:
        create = await client.ok_request("session.create", {
            "create_token": str(uuid.uuid4()), "mode": "agent", "is_swarm": False,
            "title": "evidence-r141", "persist_session": True,
        }, timeout=60)
        sid = create.get("session_id") or create.get("id")
        note(f"session: {sid}")
        await client.ok_request("chat.send", {
            "session_id": sid, "content": "数到15，一个一个数，不要省略。", "mode": "agent",
        }, timeout=60, is_stream=True)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not collect_state(client.events, sid)[0]:
            await asyncio.sleep(0.3)
        note(f"busy observed: {collect_state(client.events, sid)[0]}")
        pid = latest_worker_pid()
        note(f"killing worker pid={pid}")
        subprocess.run(["C:/Windows/System32/taskkill.exe", "/F", "/PID", str(pid)], capture_output=True)
        await asyncio.sleep(15)

        meta = await client.ok_request("session.get_metadata", {"session_id": sid}, timeout=30)
        runtime = meta.get("runtime") or {}
        note(f"metadata: is_processing={meta.get('is_processing')} "
             f"state={runtime.get('execution_state')} rev={runtime.get('revision')}")
        files = session_files(sid)
        history = files["history"]
        records = []
        if os.path.exists(history):
            history_text = Path(history).read_text(encoding="utf-8", errors="replace")
            for line in history_text.splitlines():
                try:
                    records.append(json.loads(line))
                except Exception:
                    logger.debug("suppressed", exc_info=True)
        note(f"history records: {len(records)}")
        for r in records[-8:]:
            note(f"  role={r.get('role')!r} et={r.get('event_type')!r} "
                 f"rid={str(r.get('request_id'))[:24]!r} id={str(r.get('id'))[:34]!r} "
                 f"err={bool(r.get('error'))} sup={r.get('supervisor_failure_record')}")
        fail_records = [r for r in records if r.get("supervisor_failure_record")]
        note(f"supervisor_failure_record 数量: {len(fail_records)}")
        md = {}
        if os.path.exists(files["metadata"]):
            with open(files["metadata"], encoding="utf-8") as metadata_fh:
                md = json.load(metadata_fh)
        note(f"metadata last_turn_error: {json.dumps(md.get('last_turn_error'), ensure_ascii=False)[:200]}")
        user_records = [r for r in records if r.get("role") == "user"]
        note(f"user 记录数: {len(user_records)}; 最后一条 user rid: "
             f"{str(user_records[-1].get('request_id'))[:30] if user_records else '无'}")
        logger.info("EVIDENCE-DONE")
    finally:
        try:
            await ws.close()
        except Exception:
            logger.debug("suppressed", exc_info=True)


if __name__ == "__main__":
    asyncio.run(main())

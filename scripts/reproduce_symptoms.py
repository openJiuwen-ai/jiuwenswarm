"""四个已复现症状的复现驱动（配合诊断桩读取日志）。

用法：uv run python reproduce_symptoms.py <symptom>
  symptom ∈ {s2_pause, w6_rapid, r092_switch, r185_load}
"""
import asyncio
import importlib
import json
import logging
import sys
import os
import uuid

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__))]

from recheck_issues import Client, WS_URL, note, collect_state  # noqa: E402

logger = logging.getLogger(__name__)


async def make_session(client, title, mode="agent", swarm=False):
    create = await client.ok_request("session.create", {
        "create_token": str(uuid.uuid4()), "mode": mode, "is_swarm": swarm,
        "title": title, "persist_session": True,
    }, timeout=60)
    return create.get("session_id") or create.get("id")


async def s2_pause(client):
    sid = await make_session(client, "diag-s2-pause")
    await client.ok_request("chat.send", {
        "session_id": sid, "content": "数到15，一个一个数，不要省略。", "mode": "agent"}, timeout=60, is_stream=True)
    deadline = asyncio.get_running_loop().time() + 30
    while asyncio.get_running_loop().time() < deadline and not collect_state(client.events, sid)[0]:
        await asyncio.sleep(0.3)
    note(f"[S2] busy={collect_state(client.events, sid)[0]}")
    res = await client.request("chat.interrupt", {"session_id": sid, "intent": "pause"}, timeout=30)
    note(f"[S2] pause res={json.dumps(res.get('payload') or {}, ensure_ascii=False)[:200]}")
    # 观察 35s：收敛帧是否出现
    deadline = asyncio.get_running_loop().time() + 35
    while asyncio.get_running_loop().time() < deadline:
        _, idle = collect_state(client.events, sid)
        if idle is not None:
            note(f"[S2] pause 后 idle rev{idle} 出现")
            break
        await asyncio.sleep(1)
    else:
        note("[S2] pause 后 35s 无 is_processing=false 帧（与挂起语义一致？读服务端 pause state probe 日志定案）")
    meta = await client.ok_request("session.get_metadata", {"session_id": sid}, timeout=30)
    note(f"[S2] pause 后 metadata: is_processing={meta.get('is_processing')} "
         f"state={(meta.get('runtime') or {}).get('execution_state')} "
         f"rev={(meta.get('runtime') or {}).get('revision')}")
    note("EVIDENCE-DONE s2")


async def w6_rapid(client):
    sid = await make_session(client, "diag-w6-rapid")
    await client.ok_request("chat.send", {
        "session_id": sid, "content": "用一句话回答：3+3等于几？", "mode": "agent"}, timeout=120, is_stream=True)
    await asyncio.sleep(0.3)
    await client.ok_request("chat.send", {
        "session_id": sid, "content": "用一句话回答：4+4等于几？", "mode": "agent"}, timeout=120, is_stream=True)
    # 保持连接直到两轮终态+答案接收完毕（不得因首个 idle 提前退出——
    # 首个 idle 是首轮被 cancel-then-start 顶掉的 interrupted 终态，
    # 提前退出会关闭 WS 使第二轮帧被 Gateway 正确丢弃 = W6 假阳性根因）。

    def frames():
        payloads = []
        for e in client.events:
            if e.get("event") != "chat.processing_status":
                continue
            payload = e.get("payload")
            if not isinstance(payload, dict) or payload.get("session_id") != sid:
                continue
            if not isinstance(payload.get("runtime_state_revision"), int):
                continue
            payloads.append(payload)
        return payloads

    deadline = asyncio.get_running_loop().time() + 120
    while asyncio.get_running_loop().time() < deadline:
        busy_revs = [p["runtime_state_revision"] for p in frames() if p.get("is_processing")]
        idle_revs = [p["runtime_state_revision"] for p in frames() if not p.get("is_processing")]
        finals = [(e["payload"].get("content") or "") for e in client.events
                  if e.get("event") == "chat.final" and e["payload"].get("session_id") == sid]
        if idle_revs and any(i > idle_revs[0] for i in idle_revs[1:]) and any(c.strip() for c in finals):
            break
        await asyncio.sleep(0.5)
    busy_revs = [p["runtime_state_revision"] for p in frames() if p.get("is_processing")]
    idle_revs = [p["runtime_state_revision"] for p in frames() if not p.get("is_processing")]
    finals = [(e["payload"].get("content") or "") for e in client.events
              if e.get("event") == "chat.final" and e["payload"].get("session_id") == sid]
    sample = next((c for c in finals if c.strip()), "")
    note(f"[W6] busy_revs={busy_revs} idle_revs={idle_revs} finals={len(finals)} "
         f"答案样例={sample[:60]!r}")
    if client.pump_exit:
        note(f"[W6] 连接泵退出: {client.pump_exit}")
    note("EVIDENCE-DONE w6")


async def r092_switch(client):
    # Playwright 场景在 recheck_phase2_ui.py；此处用 WS 驱动同场景的服务端面：
    sid = await make_session(client, "diag-r092")
    await client.ok_request("chat.send", {
        "session_id": sid, "content": "数到40，一个一个数，不要省略。", "mode": "agent"}, timeout=60, is_stream=True)
    busy = await wait_busy(client, sid)
    note(f"[R-092-WS] busy={busy}")
    # 模拟切回：第二个连接对同会话发 history.get + metadata（新订阅者的帧接收面）
    ws2 = await importlib.import_module("websockets").connect(
        WS_URL + "&switch=1", max_size=50 * 1024 * 1024)
    client2 = Client(ws2)
    try:
        meta = await client2.ok_request("session.get_metadata", {"session_id": sid}, timeout=30)
        note(f"[R-092-WS] 新连接 metadata: is_processing={meta.get('is_processing')} "
             f"rev={(meta.get('runtime') or {}).get('revision')}")
        mark = len(client2.events)
        await asyncio.sleep(10)
        frames = []
        for e in client2.events[mark:]:
            if (e.get("event") == "chat.processing_status"
                    and isinstance(e.get("payload"), dict)
                    and e["payload"].get("session_id") == sid):
                frames.append(e)
        note(f"[R-092-WS] 切回后 10s 新连接收到 processing_status 帧: {len(frames)}")
        for e in frames[:4]:
            p = e.get("payload") or {}
            try:
                note(f"  rev={p.get('runtime_state_revision')} is_processing={p.get('is_processing')}")
            except Exception:
                note(f"  raw_payload={str(p)[:120]}")
        note("EVIDENCE-DONE r092")
    finally:
        await ws2.close()


async def wait_busy(client, sid, deadline_s=30):
    deadline = asyncio.get_running_loop().time() + deadline_s
    while asyncio.get_running_loop().time() < deadline:
        if collect_state(client.events, sid)[0]:
            return True
        await asyncio.sleep(0.3)
    return False


async def r185_load(client):
    sids = []
    for i in range(3):
        sid = await make_session(client, f"diag-r185-{i}")
        sids.append(sid)
        await client.ok_request("chat.send", {
            "session_id": sid, "content": f"数到{i * 10 + 20}，一个一个数，不要省略。",
            "mode": "agent"}, timeout=60, is_stream=True)
    await asyncio.sleep(2)
    import glob
    import re
    import subprocess
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    logs = sorted(glob.glob(os.path.join(root, "logs", "swarm-*.log")))
    pid = None
    for line in open(logs[-1], encoding="utf-8", errors="replace"):
        m = re.search(r"agent_ready pid=(\d+)", line)
        if m:
            pid = int(m.group(1))
    note(f"[R-185] killing pid={pid}")
    subprocess.run(["C:/Windows/System32/taskkill.exe", "/F", "/PID", str(pid)], capture_output=True)
    t0 = asyncio.get_running_loop().time()
    deadline = t0 + 150
    restarted_at = None
    log_path = logs[-1]
    while asyncio.get_running_loop().time() < deadline:
        lines = open(log_path, encoding="utf-8", errors="replace").readlines()
        now = sum(1 for line in lines if "agent_ready pid" in line)
        if now > 1 and restarted_at is None:
            restarted_at = asyncio.get_running_loop().time() - t0
            note(f"[R-185] worker restarted at +{restarted_at:.1f}s")
            break
        await asyncio.sleep(1)
    if restarted_at is None:
        note("[R-185] 150s 内无重启（重启延迟实锤——读 fail_pending/persistence 计时日志定案）")
    else:
        note(f"[R-185] 重启延迟 {restarted_at:.1f}s（backlog 假设验证：对比 fail_pending 计时）")
    note("EVIDENCE-DONE r185")


SCENARIOS = {
    "s2_pause": s2_pause,
    "w6_rapid": w6_rapid,
    "r092_switch": r092_switch,
    "r185_load": r185_load,
}


async def main():
    symptom = sys.argv[1] if len(sys.argv) > 1 else "s2_pause"
    ws = await importlib.import_module("websockets").connect(WS_URL, max_size=50 * 1024 * 1024)
    client = Client(ws)
    try:
        await SCENARIOS[symptom](client)
    finally:
        try:
            await ws.close()
        except Exception:
            logger.debug("suppressed", exc_info=True)


if __name__ == "__main__":
    asyncio.run(main())

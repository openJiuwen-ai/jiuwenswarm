"""W 场景采集：并发/快速连发/pause 循环/执行中 archive/双 cancel/不存在会话。

对应台账条目：R-016/R-195（W6）、R-143（W10）、R-039（W14）、R-082/R-033 语义
（W10 复验）、archive 边界（W13）、auto-create 边界（W15）、多会话并发（W5）。
"""
import asyncio
import importlib
import json
import logging
import sys
import os
import time
import uuid

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__))]

from recheck_issues import Client, WS_URL, note, collect_state  # noqa: E402

logger = logging.getLogger(__name__)


async def make_session(client, title="w-scenario"):
    create = await client.ok_request("session.create", {
        "create_token": str(uuid.uuid4()), "mode": "agent", "is_swarm": False,
        "title": title, "persist_session": True,
    }, timeout=60)
    return create.get("session_id") or create.get("id")


async def w5_concurrent_sessions(client):
    """R-xxx 多会话并发：两个会话各跑一轮，互不串扰、各自收敛。"""
    s1 = await make_session(client, "w5-a")
    s2 = await make_session(client, "w5-b")
    t1 = asyncio.create_task(client.ok_request("chat.send", {
        "session_id": s1, "content": "用一句话回答：1+1等于几？", "mode": "agent"}, timeout=120, is_stream=True))
    t2 = asyncio.create_task(client.ok_request("chat.send", {
        "session_id": s2, "content": "用一句话回答：2+2等于几？", "mode": "agent"}, timeout=120, is_stream=True))
    ok1 = ok2 = False
    deadline = asyncio.get_running_loop().time() + 120
    while asyncio.get_running_loop().time() < deadline:
        b1, i1 = collect_state(client.events, s1)
        b2, i2 = collect_state(client.events, s2)
        ok1 = bool(b1 and i1 and i1 > b1)
        ok2 = bool(b2 and i2 and i2 > b2)
        both_done = t1.done() and t2.done()
        if ok1 and ok2 and both_done:
            break
        await asyncio.sleep(1)
    clean = t1.exception() is None and t2.exception() is None
    if ok1 and ok2 and clean:
        return "FIXED", "双会话并发各自收敛（busy→版本化 idle）"
    return "REPRO", f"并发未收敛: s1_ok={ok1} s2_ok={ok2} t1_done={t1.done()} t2_done={t2.done()}"


async def w6_rapid_double_send(client):
    """R-016/R-195：快速连发两条消息（0.3s 间隔）。

    产品契约（agent_gateway message_handler `_should_cancel_stream_on_channel`）：
    同会话普通 chat.send 是 cancel-then-start——第二轮到达时第一轮被顶掉
    （interrupted 终态，无 final），第二轮正常收敛。因此判定要求：
      1) 连接保持到观察结束（不得因首个 idle 提前退出——W6 假阳性的根因）；
      2) 第一轮有版本化终态（被顶掉的 interrupted idle）；
      3) 第二轮 busy→final(答案)→版本化 idle 全部到达客户端。
    """
    sid = await make_session(client, "w6-rapid")
    await client.ok_request("chat.send", {
        "session_id": sid, "content": "用一句话回答：3+3等于几？", "mode": "agent"}, timeout=120, is_stream=True)
    await asyncio.sleep(0.3)
    await client.ok_request("chat.send", {
        "session_id": sid, "content": "用一句话回答：4+4等于几？", "mode": "agent"}, timeout=120, is_stream=True)

    def two_round_state():
        frames = []
        for e in client.events:
            if e.get("event") != "chat.processing_status":
                continue
            payload = e.get("payload")
            if not isinstance(payload, dict) or payload.get("session_id") != sid:
                continue
            if not isinstance(payload.get("runtime_state_revision"), int):
                continue
            frames.append(payload)
        busy_revs = [p["runtime_state_revision"] for p in frames if p.get("is_processing")]
        idle_revs = [p["runtime_state_revision"] for p in frames if not p.get("is_processing")]
        round1_idle = idle_revs[0] if idle_revs else None
        round2_busy = next((b for b in busy_revs if round1_idle is not None and b > round1_idle), None)
        round2_idle = next((i for i in idle_revs if round2_busy is not None and i > round2_busy), None)
        return round1_idle, round2_busy, round2_idle, busy_revs, idle_revs

    # 保持连接直到两轮终态 + 答案接收完毕才退出。
    deadline = time.monotonic() + 120
    finals = []
    while time.monotonic() < deadline:
        round1_idle, round2_busy, round2_idle, busy_revs, idle_revs = two_round_state()
        finals = [
            (e["payload"].get("content") or "")
            for e in client.events
            if e.get("event") == "chat.final" and e["payload"].get("session_id") == sid
        ]
        answered = sum(1 for c in finals if c.strip())
        if round1_idle is not None and round2_idle is not None and answered >= 1:
            break
        await asyncio.sleep(0.5)

    round1_idle, round2_busy, round2_idle, busy_revs, idle_revs = two_round_state()
    finals = [
        (e["payload"].get("content") or "")
        for e in client.events
        if e.get("event") == "chat.final" and e["payload"].get("session_id") == sid
    ]
    answered = sum(1 for c in finals if c.strip())
    if client.pump_exit:
        note(f"[W6] 连接泵退出: {client.pump_exit}")
    if round1_idle is not None and round2_idle is not None and answered >= 1:
        sample = next((c for c in finals if c.strip()), "")
        return ("FIXED",
                f"cancel-then-start 契约成立: 首轮被顶掉有版本化终态 idle rev{round1_idle}，"
                f"第二轮 busy rev{round2_busy}→final×{answered}→idle rev{round2_idle} "
                f"（答案样例: {sample[:40]!r}，连接全程保持 pump_exit={client.pump_exit}）")
    return ("REPRO",
            f"两轮未在 120s 内全部终态: r1_idle={round1_idle} r2_busy={round2_busy} "
            f"r2_idle={round2_idle} busy_revs={busy_revs} idle_revs={idle_revs} "
            f"finals={len(finals)} pump_exit={client.pump_exit}")


async def w10_pause_resume_loop(client):
    """R-143：pause/resume 循环——挂起恢复后同轮收敛。"""
    sid = await make_session(client, "w10-loop")
    await client.ok_request("chat.send", {
        "session_id": sid, "content": "数到15，一个一个数，不要省略。", "mode": "agent"}, timeout=60, is_stream=True)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not collect_state(client.events, sid)[0]:
        await asyncio.sleep(0.3)
    if not collect_state(client.events, sid)[0]:
        return "SKIP", "20s 内未见 busy，无法驱动 pause/resume"
    p1 = await client.request("chat.interrupt", {"session_id": sid, "intent": "pause"}, timeout=30)
    r1 = await client.request("chat.interrupt", {"session_id": sid, "intent": "resume"}, timeout=30)
    if not (p1.get("ok") and r1.get("ok")):
        return "REPRO", f"pause/resume 被拒: p={p1.get('ok')} r={r1.get('ok')}"
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        _, idle = collect_state(client.events, sid)
        if idle is not None:
            break
        await asyncio.sleep(1)
    _, idle = collect_state(client.events, sid)
    if idle is not None:
        return "FIXED", f"pause→resume 循环后收敛 idle rev{idle}"
    return "REPRO", "resume 后 90s 未收敛"


async def w13_archive_during_round(client):
    """边界观察：执行中 archive——观察行为（不判 PASS/REPRO）。"""
    sid = await make_session(client, "w13-archive")
    await client.ok_request("chat.send", {
        "session_id": sid, "content": "数到20，一个一个数，不要省略。", "mode": "agent"}, timeout=60, is_stream=True)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not collect_state(client.events, sid)[0]:
        await asyncio.sleep(0.3)
    res = await client.request("session.archive", {"session_id": sid}, timeout=30)
    await asyncio.sleep(8)
    meta = await client.ok_request("session.get_metadata", {"session_id": sid}, timeout=30)
    payload_text = json.dumps(res.get('payload') or res.get('error'), ensure_ascii=False)[:120]
    note(f"[W13] archive res ok={res.get('ok')} payload={payload_text}")
    note(f"[W13] 执行中 archive 后 metadata.is_processing={meta.get('is_processing')} "
         f"runtime={json.dumps((meta.get('runtime') or {}), ensure_ascii=False)[:160]}")
    return "OBSERVE", "执行中 archive 行为已采集（边界观察项，不判定）"


async def w14_parallel_interrupts(client):
    """R-039：双 cancel 并发——收敛 idle。"""
    sid = await make_session(client, "w14-cancel")
    await client.ok_request("chat.send", {
        "session_id": sid, "content": "数到20，一个一个数，不要省略。", "mode": "agent"}, timeout=60, is_stream=True)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not collect_state(client.events, sid)[0]:
        await asyncio.sleep(0.3)
    t1 = asyncio.create_task(client.request("chat.interrupt", {"session_id": sid, "intent": "cancel"}, timeout=30))
    t2 = asyncio.create_task(client.request("chat.interrupt", {"session_id": sid, "intent": "cancel"}, timeout=30))
    r1 = r2 = None
    try:
        r1 = await asyncio.wait_for(t1, timeout=35)
        r2 = await asyncio.wait_for(t2, timeout=35)
    except asyncio.TimeoutError:
        logger.debug("suppressed", exc_info=True)
    deadline = time.monotonic() + 60
    idle = None
    while time.monotonic() < deadline:
        _, idle = collect_state(client.events, sid)
        if idle is not None:
            break
        await asyncio.sleep(1)
    if idle is not None:
        return "FIXED", f"双 cancel 并发收敛 idle rev{idle}"
    return "REPRO", f"双 cancel 后 60s 未收敛: r1={bool(r1 and r1.get('ok'))} r2={bool(r2 and r2.get('ok'))}"


async def w15_nonexistent_session(client):
    """边界观察：不存在的 session_id 发送——auto-create 设计行为采集。"""
    fake_sid = f"web_nonexistent_{uuid.uuid4().hex[:8]}"
    res = await client.request(
        "chat.send",
        {
            "session_id": fake_sid,
            "content": "用一句话回答：天空为什么是蓝色的？",
            "mode": "agent",
        },
        timeout=90,
        is_stream=True,
    )
    if res.get("ok"):
        return "OBSERVE", "不存在会话被自动创建并执行（auto-create 设计行为）"
    return "OBSERVE", f"不存在会话被拒绝: {json.dumps(res.get('payload') or res.get('error'), ensure_ascii=False)[:120]}"


SCENARIOS = [
    ("W5_concurrent_sessions", w5_concurrent_sessions),
    ("W6_rapid_double_send", w6_rapid_double_send),
    ("W10_pause_resume_loop", w10_pause_resume_loop),
    ("W13_archive_during_round", w13_archive_during_round),
    ("W14_parallel_interrupts", w14_parallel_interrupts),
    ("W15_nonexistent_session", w15_nonexistent_session),
]


async def main():
    # 与 recheck_issues.client_factory 对齐：websockets 默认 max_size=1MiB，
    # 大帧（会话列表/回放）会以 PayloadTooBig 杀死连接。
    ws = await importlib.import_module("websockets").connect(WS_URL, max_size=50 * 1024 * 1024)
    client = Client(ws)
    results = {}
    try:
        for name, fn in SCENARIOS:
            note(f"\n=== {name} ===")
            try:
                verdict, detail = await fn(client)
            except Exception as exc:
                verdict, detail = "ERROR", f"{type(exc).__name__}: {str(exc)[:160]}"
            results[name] = {"verdict": verdict, "detail": detail}
            note(f"[W] {name}: {verdict} — {detail}")
        note("\n=== W 汇总 ===")
        for name, r in results.items():
            note(f"{r['verdict']:8s} {name}: {r['detail'][:100]}")
        out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "recheck-w-results.json")
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(results, fh, ensure_ascii=False, indent=2)
    finally:
        try:
            await ws.close()
        except Exception:
            logger.debug("suppressed", exc_info=True)


if __name__ == "__main__":
    asyncio.run(main())

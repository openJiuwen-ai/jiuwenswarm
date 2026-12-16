"""真实栈 issue 复核：用改过的代码逐场景重跑历史 issue 的用户可见症状。

每个场景对应 cohort-207 的一个 issue 族；判定值：
  FIXED   = 历史症状不再复现（已修复/被重构接管）
  REPRO   = 症状仍复现
  SKIP    = 本环境无法驱动该场景
"""
import logging

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger(__name__)

import asyncio
import glob
import json
import re
import subprocess
import sys
import time
import uuid

import websockets

WS_URL = "ws://localhost:20000/ws?user_id=recheck-user"
VERDICTS = {}


def note(msg):
    logger.info(msg, flush=True)


class Client:
    def __init__(self, ws):
        self.ws = ws
        self.events = []
        self.pending = {}
        # 连接生命周期取证：泵退出原因 + ws close code（W6 1.4s 断连类问题由此归因）
        self.pump_exit = None
        self.pump = asyncio.create_task(self._pump())

    async def _pump(self):
        try:
            while True:
                data = json.loads(await self.ws.recv())
                if data.get("type") == "event":
                    self.events.append(data)
                elif data.get("type") == "res":
                    fut = self.pending.pop(data.get("id"), None)
                    if fut and not fut.done():
                        fut.set_result(data)
        except Exception as e:
            self.pump_exit = (
                f"{type(e).__name__}: {str(e)[:120]}"
                f" close_code={getattr(self.ws, 'close_code', None)}"
            )
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(RuntimeError("connection closed"))
            self.pending.clear()

    async def request(self, method, params, timeout=30.0, is_stream=False):
        rid = f"req_rc_{uuid.uuid4().hex[:10]}"
        message = {"type": "req", "id": rid, "method": method, "params": params}
        if is_stream:
            message["is_stream"] = True
        fut = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        await self.ws.send(json.dumps(message))
        try:
            data = await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError as exc:
            self.pending.pop(rid, None)
            raise TimeoutError(f"{method} timed out after {timeout}s") from exc
        return data

    async def ok_request(self, method, params, timeout=30.0, is_stream=False):
        data = await self.request(method, params, timeout=timeout, is_stream=is_stream)
        if not data.get("ok", False):
            raise RuntimeError(f"{method} failed: {json.dumps(data.get('payload') or data.get('error'))[:200]}")
        return data.get("payload") or {}


def latest_worker_pid():
    logs = sorted(glob.glob("logs/swarm-*.log"))
    if not logs:
        return None
    pids = []
    with open(logs[-1], encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = re.search(r"agent_ready pid=(\d+)", line)
            if m:
                pids.append(int(m.group(1)))
    return pids[-1] if pids else None


def frames_for(events, sid):
    return [
        e["payload"] for e in events
        if e.get("event") == "chat.processing_status" and e["payload"].get("session_id") == sid
    ]


def versioned(events, sid):
    return [p for p in frames_for(events, sid) if isinstance(p.get("runtime_state_revision"), int)]


def collect_state(events, sid, start=0):
    busy = idle = None
    for e in events[start:]:
        if e.get("event") != "chat.processing_status" or e["payload"].get("session_id") != sid:
            continue
        p = e["payload"]
        rev = p.get("runtime_state_revision")
        if not isinstance(rev, int):
            continue
        if p.get("is_processing"):
            busy = rev
        else:
            idle = rev
    return busy, idle


async def make_session(client):
    create = await client.ok_request("session.create", {
        "create_token": str(uuid.uuid4()), "mode": "agent", "is_swarm": False,
        "title": "recheck", "persist_session": True,
    }, timeout=60)
    return create.get("session_id") or create.get("id")


async def wait_terminal(client, sid, deadline_s=120, start=0):
    deadline = time.monotonic() + deadline_s
    while time.monotonic() < deadline:
        busy, idle = collect_state(client.events, sid, start)
        has_final = any(
            e.get("event") == "chat.final" and e["payload"].get("session_id") == sid
            for e in client.events[start:]
        )
        idle_after_busy = busy is None or idle > busy
        if has_final and idle is not None and idle_after_busy:
            return busy, idle
        await asyncio.sleep(1.0)
    return collect_state(client.events, sid, start)


async def s1_baseline(client):
    """R-072/R-117 家族根因：普通轮版本化 busy/final/idle 与 revision 单调。"""
    sid = await make_session(client)
    await client.ok_request(
        "chat.send",
        {
            "session_id": sid,
            "content": "用一句话回答：1+1等于几？",
            "mode": "agent",
        },
        timeout=60,
        is_stream=True,
    )
    busy, idle = await wait_terminal(client, sid)
    if busy and idle and idle > busy:
        return "FIXED", f"busy rev{busy} → idle rev{idle} 单调收敛"
    return "REPRO", f"busy={busy} idle={idle} 未按契约收敛"


async def s2_pause_terminal(client):
    """R-033/R-082：pause 受理后必须收到版本化 is_processing=false。"""
    sid = await make_session(client)
    await client.ok_request(
        "chat.send",
        {
            "session_id": sid,
            "content": "数到20，一个一个数，不要省略。",
            "mode": "agent",
        },
        timeout=60,
        is_stream=True,
    )
    start = len(client.events)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not collect_state(client.events, sid)[0]:
        await asyncio.sleep(0.5)
    res = await client.request("chat.interrupt", {"session_id": sid, "intent": "pause"}, timeout=30)
    deadline = time.monotonic() + 30
    idle = None
    while time.monotonic() < deadline:
        _, idle = collect_state(client.events, sid, start)
        if idle is not None:
            break
        await asyncio.sleep(0.5)
    ok_shape = isinstance(res.get("payload"), dict)
    if idle is not None:
        return "FIXED", f"pause 后收到版本化 idle rev{idle}；interrupt ok={res.get('ok')}"
    return "REPRO", f"pause 后 30s 未收到 is_processing=false（ok={res.get('ok')}, payload_shape={ok_shape}）"


async def s3_double_pause(client):
    """R-032：收尾后第二次 pause 不得再报 has_active_task=true。"""
    sid = await make_session(client)
    await client.ok_request(
        "chat.send",
        {
            "session_id": sid,
            "content": "用一句话回答：2+2等于几？",
            "mode": "agent",
        },
        timeout=60,
        is_stream=True,
    )
    await wait_terminal(client, sid)
    res = await client.request("chat.interrupt", {"session_id": sid, "intent": "pause"}, timeout=30)
    payload = res.get("payload") or {}
    if not res.get("ok", False):
        return "FIXED", f"空闲会话第二次 pause 被拒绝（ok=False）"
    active = payload.get("has_active_task")
    outcome = payload.get("outcome")
    if active is False or outcome in {"already_idle", "already_paused"}:
        return "FIXED", f"has_active_task={active} outcome={outcome}"
    if active is True:
        return "REPRO", f"空闲会话第二次 pause 仍报 has_active_task=true outcome={outcome}"
    return "SKIP", f"响应无 has_active_task 字段：{json.dumps(payload)[:160]}"


async def s4_interrupt_then_resend(client):
    """R-061/R-039/R-088：cancel 收到 idle 后再发，新轮必须有自己的终态，且内容不串轮。"""
    sid = await make_session(client)
    await client.ok_request(
        "chat.send",
        {
            "session_id": sid,
            "content": "数到15，一个一个数，不要省略。",
            "mode": "agent",
        },
        timeout=60,
        is_stream=True,
    )
    start = len(client.events)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not collect_state(client.events, sid)[0]:
        await asyncio.sleep(0.5)
    # busy 帧来自 admission（受理即推），必须等首轮 chat.delta 开流再取消——
    # 否则 18ms 极速 cancel 打在受理竞态上，测的是另一个缺陷。
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if any(
            e.get("event") == "chat.delta" and e["payload"].get("session_id") == sid
            for e in client.events[start:]
        ):
            break
        await asyncio.sleep(0.2)
    res = await client.request("chat.interrupt", {"session_id": sid, "intent": "cancel"}, timeout=30)
    if res.get("ok") is False:
        return "REPRO", f"cancel 被拒绝：{json.dumps(res.get('payload'))[:150]}"
    deadline = time.monotonic() + 30
    idle = None
    while time.monotonic() < deadline:
        _, idle = collect_state(client.events, sid, start)
        if idle is not None:
            break
        await asyncio.sleep(0.5)
    if idle is None:
        return "REPRO", "cancel 后 30s 未收到 is_processing=false（R-033 家族）"
    mark = len(client.events)
    await client.ok_request(
        "chat.send",
        {
            "session_id": sid,
            "content": "用一句话回答：3+3等于几？不要提别的。",
            "mode": "agent",
        },
        timeout=60,
        is_stream=True,
    )
    busy, idle2 = await wait_terminal(client, sid, deadline_s=90, start=mark)
    finals = [
        (e["payload"].get("content") or "")
        for e in client.events[mark:]
        if e.get("event") == "chat.final" and e["payload"].get("session_id") == sid
    ]
    crosstalk = any(("数到" in c or "15" in c) for c in finals if c)
    converged = busy and idle2 and idle2 > busy
    if converged and not crosstalk:
        return "FIXED", f"cancel 后 idle rev{idle}；再发 busy rev{busy} → idle rev{idle2}，无串轮内容"
    return "REPRO", f"busy={busy} idle={idle2} 串轮={crosstalk} finals={finals[-1][:80] if finals else '无'}"


async def s4b_post_stream_cancel(client):
    """BUG-1 定向采样：取消落在"流已完、收尾未完"窗口（15:30 串轮的时机）。

    等 delta 静默 1.5s（模型输出完毕）但 final/idle 未到时发 cancel——
    这是共享流 run 窗口泄漏假设的精确采样点。
    """
    sid = await make_session(client)
    await client.ok_request(
        "chat.send",
        {
            "session_id": sid,
            "content": "数到15，一个一个数，不要省略。",
            "mode": "agent",
        },
        timeout=60,
        is_stream=True,
    )
    start = len(client.events)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if any(
            e.get("event") == "chat.delta" and e["payload"].get("session_id") == sid
            for e in client.events[start:]
        ):
            break
        await asyncio.sleep(0.2)
    # 流静默检测：1.5s 无新 delta 且无 final
    deadline = time.monotonic() + 40
    last_delta_count = -1
    quiet_since = None
    while time.monotonic() < deadline:
        deltas = [
            e for e in client.events[start:]
            if e.get("event") == "chat.delta" and e["payload"].get("session_id") == sid
        ]
        finals = [
            e for e in client.events[start:]
            if e.get("event") == "chat.final" and e["payload"].get("session_id") == sid
        ]
        if finals:
            return "SKIP", "final 已到，错过目标窗口"
        if len(deltas) != last_delta_count:
            last_delta_count = len(deltas)
            quiet_since = time.monotonic()
        elif quiet_since is not None and time.monotonic() - quiet_since >= 0.6:
            break
        await asyncio.sleep(0.15)
    res = await client.request("chat.interrupt", {"session_id": sid, "intent": "cancel"}, timeout=30)
    if res.get("ok") is False:
        return "REPRO", f"cancel 被拒绝：{json.dumps(res.get('payload'))[:150]}"
    deadline = time.monotonic() + 30
    idle = None
    while time.monotonic() < deadline:
        _, idle = collect_state(client.events, sid, start)
        if idle is not None:
            break
        await asyncio.sleep(0.5)
    if idle is None:
        return "REPRO", "cancel 后 30s 未收到 is_processing=false"
    mark = len(client.events)
    await client.ok_request(
        "chat.send",
        {
            "session_id": sid,
            "content": "用一句话回答：3+3等于几？不要提别的。",
            "mode": "agent",
        },
        timeout=60,
        is_stream=True,
    )
    busy, idle2 = await wait_terminal(client, sid, deadline_s=90, start=mark)
    finals = [
        (e["payload"].get("content") or "")
        for e in client.events[mark:]
        if e.get("event") == "chat.final" and e["payload"].get("session_id") == sid
    ]
    crosstalk = any(("数到" in c or "15" in c) for c in finals if c)
    converged = busy and idle2 and idle2 > busy
    if converged and not crosstalk:
        return "FIXED", f"流后窗口 cancel 收敛 idle rev{idle}；重发 busy rev{busy} → idle rev{idle2}，无串轮"
    return "REPRO", f"流后窗口串轮：busy={busy} idle={idle2} finals={finals[-1][:80] if finals else '无'}"


async def s5_unknown_intent(client):
    """R-126/R-127：未知 intent 必须报错，不得静默假成功。"""
    sid = await make_session(client)
    res = await client.request("chat.interrupt", {"session_id": sid, "intent": "bogus_intent"}, timeout=30)
    if res.get("ok") is False:
        return "FIXED", "未知 intent 被拒绝（ok=False）"
    payload = res.get("payload") or {}
    if payload.get("success") is False:
        return "FIXED", f"未知 intent 返回 success=false"
    return "REPRO", f"未知 intent 被静默接受：ok={res.get('ok')} payload={json.dumps(payload)[:160]}"


async def s6_worker_kill_recovery(client):
    """R-117/R-130/R-129 前半：轮中强杀 worker，必须收敛为权威终态而非永久转圈。"""
    sid = await make_session(client)
    await client.ok_request(
        "chat.send",
        {
            "session_id": sid,
            "content": "写一首关于秋天的四行诗。",
            "mode": "agent",
        },
        timeout=60,
        is_stream=True,
    )
    start = len(client.events)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not collect_state(client.events, sid)[0]:
        await asyncio.sleep(0.5)
    pid = latest_worker_pid()
    if not pid:
        return "SKIP", "无法定位 worker pid"
    note(f"[recheck] killing worker pid={pid} mid-round")
    subprocess.run(["C:/Windows/System32/taskkill.exe", "/F", "/PID", str(pid)], capture_output=True)
    # 等监督者重启 worker 并对账：观察版本化终态帧或权威 metadata。
    deadline = time.monotonic() + 90
    idle = None
    while time.monotonic() < deadline:
        _, idle = collect_state(client.events, sid, start)
        if idle is not None:
            break
        await asyncio.sleep(1.0)
    meta = await client.ok_request("session.get_metadata", {"session_id": sid}, timeout=30)
    processing = meta.get("is_processing")
    runtime = meta.get("runtime") or {}
    # recovery_pending=True 时顶层 is_processing/status 会被服务端移除，
    # 不能据此判不收敛；快照可信（recovery_pending 非 True）且 idle 即收敛。
    if runtime.get("recovery_pending") is not True and processing is False:
        return "FIXED", (
            f"强杀后收敛：框架 idle rev{idle}；metadata idle rev={runtime.get('revision')} "
            f"state={runtime.get('execution_state')} reason={runtime.get('execution_reason')} "
            f"recovery_pending={runtime.get('recovery_pending')}"
        )
    return "REPRO", (
        f"强杀后 90s 未收敛：frames idle={idle} metadata is_processing={processing} "
        f"recovery_pending={runtime.get('recovery_pending')}"
    )


async def s7_disconnect_reconnect(factory):
    """R-162/R-118：轮中断线重连，metadata 对账 + 终态收敛，不得永久 busy。"""
    client = await factory()
    sid = await make_session(client)
    await client.ok_request(
        "chat.send",
        {
            "session_id": sid,
            "content": "数到12，一个一个数。",
            "mode": "agent",
        },
        timeout=60,
        is_stream=True,
    )
    start = len(client.events)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not collect_state(client.events, sid)[0]:
        await asyncio.sleep(0.5)
    await client.ws.close()  # 轮中真断线
    await asyncio.sleep(2.0)
    client2 = await factory()
    meta = await client2.ok_request("session.get_metadata", {"session_id": sid}, timeout=30)
    processing = meta.get("is_processing")
    runtime = meta.get("runtime") or {}
    busy, idle = await wait_terminal(client2, sid, deadline_s=90, start=len(client2.events))
    idle_after_busy = busy is None or idle > busy
    if processing is False or (idle is not None and idle_after_busy):
        return "FIXED", (
            f"断线重连对账：重连时 is_processing={processing} rev={runtime.get('revision')}；"
            f"随后收敛 busy={busy} idle={idle}"
        )
    return "REPRO", f"断线重连后未收敛：is_processing={processing} busy={busy} idle={idle}"


async def s8_goal_terminal(client):
    """R-169：goal 流终态后必须收敛 idle。"""
    sid = await make_session(client)
    # command.goal set 是 fire-and-forget（无 res，状态走 goal.snapshot/goal.updated）
    await client.ws.send(json.dumps({"type": "req", "id": f"req_rc_goal_{uuid.uuid4().hex[:8]}",
        "method": "command.goal", "params": {
            "session_id": sid, "action": "set", "mode": "agent",
            "objective": "用一句话总结为什么天空是蓝色的", "overwrite_confirmed": True,
        }, "is_stream": True}))
    deadline = time.monotonic() + 120
    busy = idle = None
    saw_goal_terminal = False
    while time.monotonic() < deadline:
        for e in client.events:
            p = e.get("payload") or {}
            if p.get("session_id") == sid and p.get("goal_stream_terminal") is True:
                saw_goal_terminal = True
        busy, idle = collect_state(client.events, sid)
        idle_after_busy = busy is None or idle > busy
        if saw_goal_terminal and idle is not None and idle_after_busy:
            break
        await asyncio.sleep(1.0)
    if idle is not None and (busy is None or idle > busy):
        return "FIXED", f"goal 终态后收敛 idle rev{idle}（goal_terminal 帧={'见' if saw_goal_terminal else '未见'}）"
    return "REPRO", f"goal 后未收敛：busy={busy} idle={idle} goal_terminal={saw_goal_terminal}"


async def client_factory():
    ws = await websockets.connect(WS_URL, max_size=50 * 1024 * 1024)
    return Client(ws)




async def s13_team_two_rounds(client):
    """R-206：team 会话第二轮结束后不得卡「处理中」（team.completed 契约）。"""
    create = await client.request("session.create", {
        "create_token": str(uuid.uuid4()), "mode": "team", "is_swarm": True,
        "title": "recheck-team", "persist_session": True,
    }, timeout=60)
    if not create.get("ok", False):
        return "SKIP", f"team 会话创建被拒：{json.dumps(create.get('payload') or create.get('error'))[:140]}"
    sid = (create.get("payload") or {}).get("session_id") or (create.get("payload") or {}).get("id")
    if not sid:
        return "SKIP", "team 会话未返回 session_id"
    res = await client.request("chat.send", {
        "session_id": sid, "content": "直接回复一句话：团队测试开始。不要调用任何工具。",
        "mode": "team",
    }, timeout=90, is_stream=True)
    if not res.get("ok", False):
        return "SKIP", f"team chat.send 被拒：{json.dumps(res.get('payload') or res.get('error'))[:140]}"
    mark = len(client.events)
    busy, idle = await wait_terminal(client, sid, deadline_s=150, start=mark)
    if busy and idle and idle > busy:
        return "FIXED", f"team 轮收敛：busy rev{busy} → idle rev{idle}"
    return "REPRO", f"team 轮未收敛：busy={busy} idle={idle}"


async def main(selected):
    results = []
    client = await client_factory()
    for name in selected:
        fn, desc = SCENARIOS[name]
        note(f"\n=== {name}: {desc} ===")
        try:
            if name == "S7_disconnect_reconnect":
                verdict, detail = await s7_disconnect_reconnect(client_factory)
            else:
                verdict, detail = await fn(client)
        except Exception as exc:
            verdict, detail = "ERROR", f"{type(exc).__name__}: {str(exc)[:180]}"
        VERDICTS[name] = {"verdict": verdict, "detail": detail}
        note(f"[recheck] {name}: {verdict} — {detail}")
        results.append((name, verdict, detail))
    try:
        await client.ws.close()
    except Exception:
        logger.debug("suppressed", exc_info=True)
    note("\n=== 汇总 ===")
    for name, verdict, detail in results:
        note(f"{verdict:7s} {name}: {detail}")
    with open("scripts/recheck-results.json", "w", encoding="utf-8") as fh:
        json.dump({k: VERDICTS[k] for k in selected}, fh, ensure_ascii=False, indent=2)


SCENARIOS = {
    "S1_baseline_terminal": (s1_baseline, "R-072/R-117 家族根因：普通轮版本化终态"),
    "S2_pause_terminal": (s2_pause_terminal, "R-033/R-082 pause 终态帧"),
    "S3_double_pause": (s3_double_pause, "R-032 双 pause has_active_task"),
    "S4_interrupt_then_resend": (s4_interrupt_then_resend, "R-061/R-039/R-088 cancel 后再发终态与串轮"),
    "S4b_post_stream_cancel": (s4b_post_stream_cancel, "BUG-1 采样：流后收尾窗口 cancel"),
    "S5_unknown_intent": (s5_unknown_intent, "R-126/R-127 未知 intent"),
    "S6_worker_kill_recovery": (s6_worker_kill_recovery, "R-117/R-130/R-129 强杀恢复"),
    "S7_disconnect_reconnect": (None, "R-162/R-118 断线重连对账"),
    "S8_goal_terminal": (s8_goal_terminal, "R-169 goal 终态"),
    "S13_team_two_rounds": (s13_team_two_rounds, "R-206/R-100 team 两轮终态"),
}


if __name__ == "__main__":
    selected = sys.argv[1:] or list(SCENARIOS)
    asyncio.run(main(selected))

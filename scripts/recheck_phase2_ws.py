"""第二阶段采集（WS 流条目）：R-070/R-005/R-084/R-139/R-148/R-185/R-203。

只采集与判定，不做修复。每项独立会话，失败隔离。
"""
import asyncio
import importlib
import json
import logging
import os
import sys
import uuid

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__))]

from recheck_issues import Client, WS_URL, note, collect_state  # noqa: E402

logger = logging.getLogger(__name__)

RESULTS = {}


def latest_worker_pid():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    import glob
    import re
    logs = sorted(glob.glob(os.path.join(root, "logs", "swarm-*.log")))
    pids = []
    for line in open(logs[-1], encoding="utf-8", errors="replace"):
        m = re.search(r"agent_ready pid=(\d+)", line)
        if m:
            pids.append(int(m.group(1)))
    return pids[-1] if pids else None


def kill_worker():
    import subprocess
    pid = latest_worker_pid()
    if pid:
        subprocess.run(["C:/Windows/System32/taskkill.exe", "/F", "/PID", str(pid)], capture_output=True)
    return pid


async def make_team_session(client, title):
    create = await client.ok_request("session.create", {
        "create_token": str(uuid.uuid4()), "mode": "team", "is_swarm": True,
        "title": title, "persist_session": True,
    }, timeout=60)
    return create.get("session_id") or create.get("id")


async def make_agent_session(client, title):
    create = await client.ok_request("session.create", {
        "create_token": str(uuid.uuid4()), "mode": "agent", "is_swarm": False,
        "title": title, "persist_session": True,
    }, timeout=60)
    return create.get("session_id") or create.get("id")


async def wait_busy(client, sid, deadline_s=30):
    deadline = asyncio.get_running_loop().time() + deadline_s
    while asyncio.get_running_loop().time() < deadline:
        if collect_state(client.events, sid)[0]:
            return True
        await asyncio.sleep(0.3)
    return False


async def wait_idle(client, sid, deadline_s):
    deadline = asyncio.get_running_loop().time() + deadline_s
    while asyncio.get_running_loop().time() < deadline:
        _, idle = collect_state(client.events, sid)
        if idle is not None:
            return idle
        await asyncio.sleep(1)
    return None


async def r070_stuck_stoppable(client):
    """R-070：单 agent 新建会话卡住不结束——观察 + 尝试停止。"""
    sid = await make_agent_session(client, "p2-r070")
    await client.ok_request("chat.send", {
        "session_id": sid, "content": "数到60，一个一个数，不要省略。", "mode": "agent"}, timeout=60, is_stream=True)
    busy = await wait_busy(client, sid)
    stuck_observed = False
    await asyncio.sleep(10)
    if collect_state(client.events, sid)[0] and collect_state(client.events, sid)[1] is None:
        stuck_observed = True  # busy 持续无 idle（运行中，非卡死判定——数到60 需要时间）
    r = await client.request("chat.interrupt", {"session_id": sid, "intent": "cancel"}, timeout=30)
    idle = await wait_idle(client, sid, 45)
    if idle is not None:
        return "FIXED", f"长轮运行中可停止（cancel ok={r.get('ok')}，idle rev{idle}）；运行期观察 {busy}/{stuck_observed}"
    return "REPRO", f"长轮无法停止: cancel ok={r.get('ok')} idle=None"


async def r005_team_keepalive(client):
    """R-005：team idle 后生产者生成器不终止、keepalive 无限续命——采样观察。"""
    sid = await make_team_session(client, "p2-r005")
    await client.ok_request("chat.send", {
        "session_id": sid, "content": "直接回复一句话：keepalive 观察开始。", "mode": "team"}, timeout=90, is_stream=True)
    idle = await wait_idle(client, sid, 150)
    if idle is None:
        return "REPRO", "team idle 帧 150s 未到（R-005 主题症状）"
    # 收敛后观察 60s：轮后流是否继续推帧（keepalive 无限续命的观察面）
    mark = len(client.events)
    await asyncio.sleep(60)
    post = [
        e for e in client.events[mark:]
        if e.get("event") == "chat.processing_status" and e["payload"].get("session_id") == sid
    ]
    return "OBSERVE", (f"team 轮收敛 idle rev{idle}；收敛后 60s 追加 processing_status 帧 {len(post)} 条"
                       f"（{'存在持续帧，需关注 keepalive 续命面' if post else '无追加帧，R-005 症状未现'}）")


async def r139_team_kill_recover(client):
    """R-139：Team 运行中 worker 心跳超时被替换，原团队未恢复执行——强杀采样。"""
    sid = await make_team_session(client, "p2-r139")
    await client.ok_request("chat.send", {
        "session_id": sid, "content": "数到40，一个一个数，不要省略。", "mode": "team"}, timeout=90, is_stream=True)
    busy = await wait_busy(client, sid)
    if not busy:
        return "SKIP", "team busy 未观察到"
    pid = kill_worker()
    note(f"[R-139] killed pid={pid}")
    idle = await wait_idle(client, sid, 120)
    meta = await client.ok_request("session.get_metadata", {"session_id": sid}, timeout=30)
    state = (meta.get("runtime") or {}).get("execution_state")
    if idle is not None:
        return "FIXED", f"team 运行中强杀后收敛 idle rev{idle} state={state}（重启恢复对账生效）"
    return "REPRO", f"team 运行中强杀 120s 未收敛 state={state}"


async def r148_team_plan_kill(client):
    """R-148：team.work.plan 流尾部 chat.error WORKER_CLOSED 偶发——强杀采样。"""
    sid = await make_team_session(client, "p2-r148")
    await client.ok_request("chat.send", {
        "session_id": sid,
        "content": "制定一个两步计划：第一步回答 1+1，第二步回答 2+2。不要执行，只输出计划。",
        "mode": "team"}, timeout=90, is_stream=True)
    busy = await wait_busy(client, sid)
    if not busy:
        return "SKIP", "plan busy 未观察到"
    pid = kill_worker()
    note(f"[R-148] killed pid={pid}")
    errors = []
    idle = None
    deadline = asyncio.get_running_loop().time() + 120
    while asyncio.get_running_loop().time() < deadline:
        for e in client.events:
            p = e.get("payload") or {}
            if e.get("event") == "chat.error" and p.get("session_id") == sid:
                errors.append(str(p.get("error"))[:80])
        _, idle = collect_state(client.events, sid)
        if idle is not None:
            break
        await asyncio.sleep(1)
    if errors and idle is None:
        return "REPRO", f"plan 流尾部 chat.error WORKER_CLOSED 且无收敛: {errors[-1]}"
    if idle is not None:
        return "FIXED", f"plan+强杀收敛 idle rev{idle}" + (f"（附错误 {errors[-1]!r}）" if errors else "")
    return "REPRO", "plan+强杀 120s 未收敛"


async def r185_load_kill_restart(client):
    """R-185：高负荷下进程异常退出没有拉起——三并发 + 强杀，观察自动重启。"""
    sessions = []
    for i in range(3):
        sid = await make_agent_session(client, f"p2-r185-{i}")
        sessions.append(sid)
        await client.ok_request("chat.send", {
            "session_id": sid, "content": f"数到{i * 10 + 20}，一个一个数，不要省略。",
            "mode": "agent"}, timeout=60, is_stream=True)
    await asyncio.sleep(2)
    pid = kill_worker()
    note(f"[R-185] killed pid={pid} under 3 concurrent rounds")
    # 观察自动重启：新 agent_ready 出现
    import glob
    import re
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    logs = sorted(glob.glob(os.path.join(root, "logs", "swarm-*.log")))
    restarted = False
    deadline = asyncio.get_running_loop().time() + 90
    baseline = sum(1 for line in open(logs[-1], encoding="utf-8", errors="replace")
                   if "agent_ready pid" in line)
    while asyncio.get_running_loop().time() < deadline:
        lines = open(logs[-1], encoding="utf-8", errors="replace").readlines()
        now = sum(1 for line in lines if "agent_ready pid" in line)
        if now > baseline:
            restarted = True
            break
        await asyncio.sleep(2)
    converged = 0
    deadline = asyncio.get_running_loop().time() + 120
    while asyncio.get_running_loop().time() < deadline:
        converged = sum(
            1 for sid in sessions if collect_state(client.events, sid)[1] is not None)
        if converged >= 2:
            break
        await asyncio.sleep(2)
    if restarted and converged >= 2:
        return "FIXED", f"高负荷强杀后自动拉起（agent_ready 计数 {baseline}→{now}），{converged}/3 会话收敛"
    return "REPRO", f"重启={restarted} 收敛={converged}/3（R-185 症状面）"


async def r203_queue_backlog_ipc(client):
    """R-203：待处理队列积压导致 IPC 断开——积压采样观察。"""
    sid = await make_agent_session(client, "p2-r203")
    # 快速连发 4 条制造队列积压
    for i in range(4):
        await client.ok_request("chat.send", {
            "session_id": sid, "content": f"用一句话回答：{i}+1等于几？", "mode": "agent"},
            timeout=60, is_stream=True)
    # 观察队列逐轮排空 + IPC 是否断开（连接存活）
    deadline = asyncio.get_running_loop().time() + 180
    last_idle = None
    while asyncio.get_running_loop().time() < deadline:
        _, idle = collect_state(client.events, sid)
        if idle is not None:
            last_idle = idle
            break
        await asyncio.sleep(2)
    alive = True
    try:
        await client.ws.ping() if hasattr(client.ws, "ping") else await client.ws.send(json.dumps({
            "type": "req", "id": f"req_ping_{uuid.uuid4().hex[:6]}", "method": "session.list",
            "params": {}}))
    except Exception:
        alive = False
    if alive and last_idle is not None:
        return "FIXED", f"4 连发积压排空后 IPC 存活（idle rev{last_idle}，连接未断）"
    if alive:
        return "OBSERVE", f"180s 内未全部收敛但 IPC 存活（idle={last_idle}）"
    return "REPRO", "IPC 断开（R-203 症状面）"


SCENARIOS = [
    ("R-070_stuck_stoppable", r070_stuck_stoppable),
    ("R-005_team_keepalive", r005_team_keepalive),
    ("R-139_team_kill_recover", r139_team_kill_recover),
    ("R-148_team_plan_kill", r148_team_plan_kill),
    ("R-185_load_kill_restart", r185_load_kill_restart),
    ("R-203_queue_backlog_ipc", r203_queue_backlog_ipc),
]


async def main():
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
            note(f"[P2] {name}: {verdict} — {detail}")
        note("\n=== P2 汇总 ===")
        for name, r in results.items():
            note(f"{r['verdict']:8s} {name}: {r['detail'][:110]}")
        out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "recheck-p2-results.json")
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(results, fh, ensure_ascii=False, indent=2)
    finally:
        try:
            await ws.close()
        except Exception:
            logger.debug("suppressed", exc_info=True)


if __name__ == "__main__":
    asyncio.run(main())

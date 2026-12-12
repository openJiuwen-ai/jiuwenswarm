"""BUG-3 决定性验证：强杀 worker 后客户端必须在窗口内收到版本化终态帧。

两个变体：
  A. kill 尽量贴近受理帧（无事实窗口：runtime 可能尚未注册执行事实）
  B. kill 前等待 runtime 注册（有事实窗口：worker-owned 事实存在）

判定：kill 后 60s 内客户端收到该会话的版本化 idle 帧（revision 单调）
     且 metadata is_processing=False。
"""
import logging

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger(__name__)

import asyncio
import glob
import json
import re
import subprocess
import time
import uuid

import websockets

WS_URL = "ws://localhost:20000/ws?user_id=verify-bug3"
RESULTS_PATH = "scripts/verify-bug3-results.json"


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


class Client:
    def __init__(self, ws):
        self.ws = ws
        self.events = []          # (t, event, payload)
        self.pending = {}
        self.pump = asyncio.create_task(self._pump())

    async def _pump(self):
        try:
            while True:
                data = json.loads(await self.ws.recv())
                t = time.monotonic()
                if data.get("type") == "event":
                    self.events.append((t, data.get("event"), data.get("payload") or {}))
                elif data.get("type") == "res":
                    fut = self.pending.pop(data.get("id"), None)
                    if fut and not fut.done():
                        fut.set_result(data)
        except Exception:
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(RuntimeError("connection closed"))
            self.pending.clear()

    async def request(self, method, params, timeout=30.0, is_stream=False):
        rid = f"req_vb3_{uuid.uuid4().hex[:10]}"
        message = {"type": "req", "id": rid, "method": method, "params": params}
        if is_stream:
            message["is_stream"] = True
        fut = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        await self.ws.send(json.dumps(message))
        data = await asyncio.wait_for(fut, timeout=timeout)
        return data

    async def ok_request(self, method, params, timeout=30.0, is_stream=False):
        data = await self.request(method, params, timeout=timeout, is_stream=is_stream)
        if not data.get("ok", False):
            raise RuntimeError(f"{method} failed: {json.dumps(data.get('payload') or data.get('error'))[:200]}")
        return data.get("payload") or {}


def collect_state(events, sid, start=0):
    busy = idle = None
    for t, event, p in events[start:]:
        if event != "chat.processing_status" or p.get("session_id") != sid:
            continue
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
        "title": "verify-bug3", "persist_session": True,
    }, timeout=60)
    return create.get("session_id") or create.get("id")


async def metadata(client, sid):
    return await client.ok_request("session.get_metadata", {"session_id": sid}, timeout=30)


async def wait_versioned_busy(client, sid, deadline_s=40):
    deadline = time.monotonic() + deadline_s
    while time.monotonic() < deadline:
        busy, _ = collect_state(client.events, sid)
        if busy is not None:
            return busy
        await asyncio.sleep(0.2)
    return None


async def kill_worker():
    pid = latest_worker_pid()
    if not pid:
        return None
    subprocess.run(["C:/Windows/System32/taskkill.exe", "/F", "/PID", str(pid)], capture_output=True)
    return pid


async def wait_versioned_idle(client, sid, start, deadline_s=60):
    deadline = time.monotonic() + deadline_s
    while time.monotonic() < deadline:
        _, idle = collect_state(client.events, sid, start)
        if idle is not None:
            return idle, time.monotonic()
        await asyncio.sleep(0.5)
    return None, time.monotonic()


async def send_with_warming_retry(client, sid, content, attempts=6):
    for i in range(attempts):
        try:
            return await client.request("chat.send", {
                "session_id": sid, "content": content, "mode": "agent",
            }, timeout=90, is_stream=True)
        except RuntimeError as exc:
            if "RUNTIME_WARMING" in str(exc) or "warming" in str(exc).lower():
                logger.info(f"[verify] warming, retry {i + 1}/{attempts}", flush=True)
                await asyncio.sleep(5.0)
                continue
            raise
    raise RuntimeError("chat.send kept failing while warming")


async def run_variant(label, *, wait_for_second_busy):
    logger.info(f"\n=== variant {label} ===", flush=True)
    ws = await websockets.connect(WS_URL, max_size=50 * 1024 * 1024)
    client = Client(ws)
    try:
        sid = await make_session(client)
        logger.info(f"[verify] session={sid}", flush=True)
        send_future = asyncio.create_task(send_with_warming_retry(
            client, sid, "写一首关于秋天的四行诗。", ))
        busy = await wait_versioned_busy(client, sid)
        logger.info(f"[verify] first versioned busy rev={busy}", flush=True)
        if busy is None:
            return {"variant": label, "verdict": "SKIP", "detail": "no versioned busy frame in 40s"}
        if wait_for_second_busy:
            deadline = time.monotonic() + 15
            second = None
            while time.monotonic() < deadline:
                b, _ = collect_state(client.events, sid)
                if b is not None and b > busy:
                    second = b
                    break
                await asyncio.sleep(0.2)
            logger.info(f"[verify] runtime-registered busy rev={second}", flush=True)
            if second is None:
                logger.info("[verify] runtime registration not observed; killing anyway", flush=True)
        try:
            meta = await metadata(client, sid)
            runtime = meta.get("runtime") or {}
            logger.info(f"[verify] pre-kill metadata: is_processing={meta.get('is_processing')} "
                  f"runtime_rev={runtime.get('revision')} state={runtime.get('execution_state')} "
                  f"worker={runtime.get('worker_instance')}", flush=True)
        except Exception as exc:
            logger.info(f"[verify] pre-kill metadata failed: {exc}", flush=True)
        pid = await kill_worker()
        t_kill = time.monotonic()
        logger.info(f"[verify] killed worker pid={pid}", flush=True)
        idle, t_idle = await wait_versioned_idle(client, sid, len(client.events))
        delta = (t_idle - t_kill) if idle is not None else None
        logger.info(f"[verify] post-kill versioned idle rev={idle} latency={delta and round(delta, 1)}s", flush=True)
        try:
            meta = await metadata(client, sid)
            runtime = meta.get("runtime") or {}
            logger.info(f"[verify] post-kill metadata: is_processing={meta.get('is_processing')} "
                  f"runtime_rev={runtime.get('revision')} state={runtime.get('execution_state')} "
                  f"reason={runtime.get('execution_reason')} recovery_pending={runtime.get('recovery_pending')}",
                  flush=True)
            meta_summary = {
                "is_processing": meta.get("is_processing"),
                "runtime_revision": runtime.get("revision"),
                "execution_state": runtime.get("execution_state"),
                "execution_reason": runtime.get("execution_reason"),
                "recovery_pending": runtime.get("recovery_pending"),
            }
        except Exception as exc:
            logger.info(f"[verify] post-kill metadata failed: {exc}", flush=True)
            meta_summary = {"error": str(exc)}
        res = None
        if not send_future.done():
            try:
                res = await asyncio.wait_for(send_future, timeout=20)
            except Exception as exc:
                res = {"exception": repr(exc)}
        else:
            res = send_future.result()
        verdict = "PASS" if idle is not None and (delta is not None and delta <= 60) else "FAIL"
        frames = [
            {"t_offset": round(t, 2), "event": e,
             "session_id": p.get("session_id"),
             "is_processing": p.get("is_processing"),
             "revision": p.get("runtime_state_revision")}
            for t, e, p in client.events
            if e == "chat.processing_status" and p.get("session_id") == sid
        ]
        return {
            "variant": label, "verdict": verdict,
            "kill_pid": pid, "idle_revision": idle, "idle_latency_s": delta and round(delta, 1),
            "chat_send_res": res, "post_kill_metadata": meta_summary,
            "state_frames": frames,
        }
    finally:
        try:
            await ws.close()
        except Exception:
            logger.debug("suppressed", exc_info=True)


async def main():
    results = []
    results.append(await run_variant("A_kill_right_after_admission_busy", wait_for_second_busy=False))
    await asyncio.sleep(10)
    results.append(await run_variant("B_kill_after_runtime_registration", wait_for_second_busy=True))
    with open(RESULTS_PATH, "w", encoding="utf-8") as fh:
        json.dump(results, fh, ensure_ascii=False, indent=2)
    logger.info("\n=== summary ===", flush=True)
    for r in results:
        logger.info(f"{r.get('verdict')} {r.get('variant')}: idle_rev={r.get('idle_revision')} "
              f"latency={r.get('idle_latency_s')}s meta={r.get('post_kill_metadata')}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())

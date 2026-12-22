"""BUG-4 决定性验证：双连接同会话，状态帧必须到达全部活跃订阅连接。

c1 建会话并发送；c2 随后连入并对同一 session 发 metadata 查询（按 Gateway
契约该查询会把 c2 re-register 进 session 桶）。判定：c1 与 c2 都应收到
版本化 busy 与版本化终帧。零帧的一侧即为路由缺陷实证。
"""
import logging

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger(__name__)

import asyncio
import json
import time
import uuid

import websockets

WS_URL = "ws://localhost:20000/ws?user_id=verify-bug4"
RESULTS_PATH = "scripts/verify-bug4-results.json"


class Client:
    def __init__(self, ws, tag):
        self.ws = ws
        self.tag = tag
        self.events = []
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
        rid = f"req_vb4_{self.tag}_{uuid.uuid4().hex[:8]}"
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


def versioned_status(events, sid):
    out = []
    for t, event, p in events:
        if event != "chat.processing_status" or p.get("session_id") != sid:
            continue
        rev = p.get("runtime_state_revision")
        if isinstance(rev, int):
            out.append((round(t, 2), rev, p.get("is_processing")))
    return out


async def main():
    c1_ws = await websockets.connect(WS_URL, max_size=50 * 1024 * 1024)
    c1 = Client(c1_ws, "c1")
    sid = (await c1.ok_request("session.create", {
        "create_token": str(uuid.uuid4()), "mode": "agent", "is_swarm": False,
        "title": "verify-bug4", "persist_session": True,
    }, timeout=60)).get("session_id")
    logger.info(f"[verify] session={sid}", flush=True)

    send_future = asyncio.create_task(c1.ok_request("chat.send", {
        "session_id": sid, "content": "写一首关于冬天的四行诗。", "mode": "agent",
    }, timeout=90, is_stream=True))

    # 等 c1 收到第一个版本化 busy，再让 c2 连入并查询（复现原 issue 时序）
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        if versioned_status(c1.events, sid):
            break
        await asyncio.sleep(0.2)
    c2_ws = await websockets.connect(WS_URL, max_size=50 * 1024 * 1024)
    c2 = Client(c2_ws, "c2")
    meta = await c2.ok_request("session.get_metadata", {"session_id": sid}, timeout=30)
    runtime = meta.get("runtime") or {}
    logger.info(f"[verify] c2 metadata: is_processing={meta.get('is_processing')} "
          f"recovery_pending={runtime.get('recovery_pending')} rev={runtime.get('revision')}", flush=True)

    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        c1_frames = versioned_status(c1.events, sid)
        c2_frames = versioned_status(c2.events, sid)
        c1_idle = [f for f in c1_frames if f[2] is False]
        c2_idle = [f for f in c2_frames if f[2] is False]
        if c1_idle and c2_idle:
            break
        await asyncio.sleep(0.5)

    c1_frames = versioned_status(c1.events, sid)
    c2_frames = versioned_status(c2.events, sid)
    logger.info(f"[verify] c1 versioned status frames: {c1_frames}", flush=True)
    logger.info(f"[verify] c2 versioned status frames: {c2_frames}", flush=True)
    res = None
    try:
        res = await asyncio.wait_for(send_future, timeout=10)
    except Exception as exc:
        res = {"exception": repr(exc)}

    verdict = "PASS" if (c1_frames and c2_frames) else "FAIL"
    if c1_frames and not c2_frames:
        verdict = "FAIL(c2-zero-frames)"
    if c2_frames and not c1_frames:
        verdict = "FAIL(c1-zero-frames)"
    result = {
        "verdict": verdict,
        "session_id": sid,
        "c2_metadata": {
            "is_processing": meta.get("is_processing"),
            "recovery_pending": runtime.get("recovery_pending"),
            "revision": runtime.get("revision"),
        },
        "c1_frames": c1_frames,
        "c2_frames": c2_frames,
        "chat_send_res": res,
    }
    with open(RESULTS_PATH, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
    logger.info(f"[verify] verdict={verdict}", flush=True)
    await c1_ws.close()
    await c2_ws.close()


if __name__ == "__main__":
    asyncio.run(main())

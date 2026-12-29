"""真两轮 team 收敛验证：B_20261209 team 卡死修复的端到端复核。

覆盖点（原 bug 的完整用户可见症状族）：
  1. 第 1 轮：chat.send → 版本化 busy → 版本化 idle（idle rev > busy rev）
  2. 第 1 轮收敛后 metadata.is_processing 必须 False（服务端事实已落，不只客户端帧）
  3. 第 2 轮：同会话再发一轮 → 再次收敛（park 后 resume→park 循环不卡）
  4. 第 2 轮收敛后 metadata 再次 False
"""
import asyncio
import importlib
import json
import logging
import uuid

from recheck_issues import Client, WS_URL, note, collect_state

logger = logging.getLogger(__name__)


async def run_round(client: Client, sid: str, content: str, label: str):
    mark = len(client.events)
    res = await client.request(
        "chat.send",
        {"session_id": sid, "content": content, "mode": "team"},
        timeout=90,
        is_stream=True,
    )
    if not res.get("ok", False):
        return f"{label}: chat.send 被拒 {json.dumps(res.get('payload') or res.get('error'))[:120]}"
    busy = idle = None
    deadline = asyncio.get_running_loop().time() + 150
    while asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(1)
        busy, idle = collect_state(client.events, sid, start=mark)
        if busy and idle and idle > busy:
            break
    if not (busy and idle and idle > busy):
        return f"{label}: 未收敛 busy={busy} idle={idle}"
    meta = await client.ok_request("session.get_metadata", {"session_id": sid}, timeout=30)
    processing = meta.get("is_processing")
    if processing is not False:
        return f"{label}: 帧已收敛 busy rev{busy}→idle rev{idle} 但 metadata.is_processing={processing}"
    return f"OK {label}: busy rev{busy} → idle rev{idle}，metadata.is_processing=False"


async def main():
    ws = await importlib.import_module("websockets").connect(WS_URL)
    client = Client(ws)
    try:
        create = await client.request(
            "session.create",
            {
                "create_token": str(uuid.uuid4()),
                "mode": "team",
                "is_swarm": True,
                "title": "verify-two-rounds",
                "persist_session": True,
            },
            timeout=60,
        )
        if not create.get("ok", False):
            note(f"SKIP session.create 被拒: {json.dumps(create.get('payload') or create.get('error'))[:160]}")
            return
        sid = (create.get("payload") or {}).get("session_id") or (create.get("payload") or {}).get("id")
        note(f"session: {sid}")

        results = []
        results.append(await run_round(client, sid, "直接回复一句话：团队测试开始。不要调用任何工具。", "第 1 轮"))
        results.append(await run_round(client, sid, "直接回复一句话：团队测试第二轮。不要调用任何工具。", "第 2 轮"))
        note("")
        for r in results:
            note(r)
        verdict = "ALL-FIXED" if all(r.startswith("OK") for r in results) else "FAILED"
        note(f"\n=== {verdict} ===")
    finally:
        try:
            await ws.close()
        except Exception:
            logger.debug("suppressed", exc_info=True)


if __name__ == "__main__":
    asyncio.run(main())

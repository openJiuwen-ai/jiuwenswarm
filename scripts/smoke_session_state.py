"""Real-stack smoke test for the session execution-state contract.

Connects to the running WebChannel, creates a session, sends one chat round,
and verifies: versioned processing frames, projection metadata, and the
durable session file's execution_state.
"""
import logging

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger(__name__)

import asyncio
import json
import sys
import time
import uuid

import websockets

WS_URL = "ws://localhost:20000/ws?user_id=smoke-user"


def note(msg):
    # ``logging.Logger.info()`` has no ``flush`` keyword (that is ``print``'s);
    # passing it raises TypeError on the very first call. StreamHandler already
    # flushes after every emitted record.
    logger.info(msg)


class Client:
    def __init__(self, ws):
        self.ws = ws
        self.events = []
        self.pending = {}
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
        except Exception:
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(RuntimeError("connection closed"))
            self.pending.clear()

    async def request(self, method, params, timeout=30.0, is_stream=False):
        rid = f"req_smoke_{uuid.uuid4().hex[:10]}"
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
        if not data.get("ok", False):
            raise RuntimeError(f"{method} failed: {json.dumps(data.get('payload') or data.get('error'))[:300]}")
        return data.get("payload") or {}

    def close(self):
        self.pump.cancel()


async def main():
    async with websockets.connect(WS_URL, max_size=50 * 1024 * 1024) as ws:
        client = Client(ws)
        await asyncio.sleep(1.0)

        create = await client.request("session.create", {
            "create_token": str(uuid.uuid4()),
            "mode": "agent",
            "is_swarm": False,
            "title": "smoke-session-state",
            "persist_session": True,
        }, timeout=60)
        sid = create.get("session_id") or create.get("id")
        note(f"[smoke] session created: {sid}")
        if not sid:
            note(f"[smoke] create payload: {json.dumps(create)[:400]}")
            return 1

        send = await client.request("chat.send", {
            "session_id": sid,
            "content": "用一句话回答：1+1等于几？",
            "mode": "agent",
        }, timeout=120, is_stream=True)
        note(f"[smoke] chat.send accepted: {json.dumps(send)[:200]}")

        deadline = time.monotonic() + 120
        saw_busy = saw_idle = saw_final = False
        idle_revision = busy_revision = None
        while time.monotonic() < deadline:
            for e in client.events:
                if e["event"] != "chat.processing_status":
                    continue
                p = e["payload"]
                if p.get("session_id") != sid:
                    continue
                if p.get("is_processing") and p.get("runtime_state_revision") is not None:
                    saw_busy = True
                    busy_revision = p["runtime_state_revision"]
                if p.get("is_processing") is False and p.get("runtime_state_revision") is not None:
                    saw_idle = True
                    idle_revision = p["runtime_state_revision"]
                if p.get("goal_stream_terminal") is True:
                    note(f"[smoke]   goal terminal frame: rev={p.get('runtime_state_revision')}")
            if any(e["event"] == "chat.final" and e["payload"].get("session_id") == sid
                   for e in client.events):
                saw_final = True
            if saw_final and saw_idle:
                break
            await asyncio.sleep(1.0)
        idle_revision_round1 = idle_revision

        for e in client.events:
            if e["event"] == "chat.processing_status" and e["payload"].get("session_id") == sid:
                p = e["payload"]
                slim = {
                    "is_processing": p.get("is_processing"),
                    "is_complete": p.get("is_complete"),
                    "runtime_state_revision": p.get("runtime_state_revision"),
                    "request_id": p.get("request_id"),
                    "event_type": p.get("event_type"),
                    "source": p.get("source"),
                    "worker_instance": p.get("worker_instance"),
                }
                marker = p.get("runtime_event") or {}
                slim["seq"] = marker.get("sequence")
                slim["replayed"] = marker.get("replayed")
                note(f"[smoke]   frame: {json.dumps(slim)}")
        revision_values = set()
        for e in client.events:
            if e["event"] != "chat.processing_status" or e["payload"].get("session_id") != sid:
                continue
            revision_values.add(e["payload"].get("runtime_state_revision"))
        revisions = sorted(revision_values, key=lambda v: (v is None, v))
        unversioned = 0
        for e in client.events:
            if (e["event"] == "chat.processing_status"
                    and e["payload"].get("session_id") == sid
                    and e["payload"].get("runtime_state_revision") is None):
                unversioned += 1
        note(f"[smoke] busy frame seen={saw_busy} (revision={busy_revision}); "
             f"idle frame seen={saw_idle} (revision={idle_revision}); chat.final seen={saw_final}")
        note(f"[smoke] processing_status revisions: {revisions}; unversioned frames: {unversioned}")

        # Collected across both rounds; round-2 failures below must land here,
        # so the list has to exist before the round-2 assertions run.
        failures: list[str] = []

        # Round 2 (steering): new busy must carry a revision above round 1's idle.
        send2 = await client.request("chat.send", {
            "session_id": sid,
            "content": "再用一句话回答：2+2等于几？",
            "mode": "agent",
        }, timeout=60, is_stream=True)
        note(f"[smoke] round2 accepted: {json.dumps(send2)[:120]}")
        deadline2 = time.monotonic() + 120
        round2_busy_revision = round2_idle_revision = None
        round2_start = len(client.events)
        while time.monotonic() < deadline2:
            for e in client.events[round2_start:]:
                if e["event"] != "chat.processing_status" or e["payload"].get("session_id") != sid:
                    continue
                p = e["payload"]
                rev = p.get("runtime_state_revision")
                if rev is None:
                    continue
                if p.get("is_processing"):
                    round2_busy_revision = rev
                else:
                    round2_idle_revision = rev
            if round2_idle_revision and round2_busy_revision and round2_idle_revision > round2_busy_revision:
                break
            await asyncio.sleep(1.0)
        note(f"[smoke] round2 busy revision={round2_busy_revision} idle revision={round2_idle_revision} "
             f"(round1 idle was {idle_revision_round1})")
        if not round2_idle_revision or not round2_busy_revision:
            failures.append("round2 missing versioned frames")
        elif round2_busy_revision <= idle_revision:
            failures.append("round2 busy revision not above round1 idle")
        elif round2_idle_revision <= round2_busy_revision:
            failures.append("round2 idle revision not above round2 busy")

        meta = await client.request("session.get_metadata", {"session_id": sid}, timeout=30)
        runtime = meta.get("runtime") or {}
        note(f"[smoke] metadata is_processing={meta.get('is_processing')} "
             f"status={meta.get('status')} runtime.revision={runtime.get('revision')} "
             f"runtime.is_processing={runtime.get('is_processing')} "
             f"recovery_pending={runtime.get('recovery_pending')}")

        if not saw_busy:
            failures.append("no versioned busy frame")
        if not saw_idle:
            failures.append("no versioned idle frame")
        both_seen = saw_busy and saw_idle
        revisions_committed = idle_revision is not None and busy_revision is not None
        if both_seen and revisions_committed and idle_revision <= busy_revision:
            failures.append("idle revision not above busy revision")
        if not saw_final:
            failures.append("no chat.final")
        if meta.get("is_processing") is not False:
            failures.append("metadata still processing after round")
        if runtime.get("revision") is None:
            failures.append("metadata runtime missing revision")

        if failures:
            note("[smoke] FAIL: " + "; ".join(failures))
            return 1
        note("[smoke] PASS: versioned busy/final/idle all present, metadata settled")
        client.close()
        return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

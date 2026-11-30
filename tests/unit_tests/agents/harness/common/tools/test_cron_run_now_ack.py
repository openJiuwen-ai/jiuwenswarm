"""cron run_now 的 request_id ack 归属回归用例。"""

from __future__ import annotations

import asyncio

from jiuwenswarm.agents.harness.common.tools.cron import cron_tools as ct


async def test_concurrent_run_now_same_request_id_keeps_own_run_id(monkeypatch):
    """同一轮并行的两个 run_now 不能互相覆盖 ack Future。"""
    monkeypatch.setattr(ct, "_RUN_NOW_ACK_TIMEOUT_SEC", 0.5)
    tools = ct.CronTools()
    sent: list[str] = []

    async def fake_send(action: str, params: dict) -> dict:
        assert action == "run_now"
        sent.append(params["job_id"])
        await asyncio.sleep(0.02)
        ct.resolve_gateway_run_ack("rid-parallel", f"run-{params['job_id']}")
        return {"ok": True}

    monkeypatch.setattr(tools, "_send", fake_send)
    token = ct.CronTools.push_cron_route(
        ct.CronToolRoute(request_id="rid-parallel", session_id="sess", channel_id="web")
    )
    try:
        result_a, result_b = await asyncio.gather(
            tools.run_now("job-A"),
            tools.run_now("job-B"),
        )
    finally:
        ct.CronTools.reset_cron_route(token)
        ct._gateway_run_acks.clear()
        ct._RUN_NOW_LOCKS.clear()

    assert sent == ["job-A", "job-B"]
    assert result_a == {
        "action": "run_now",
        "status": "ok",
        "data": {"run_id": "run-job-A"},
    }
    assert result_b == {
        "action": "run_now",
        "status": "ok",
        "data": {"run_id": "run-job-B"},
    }


async def test_register_refuses_to_overwrite_pending_ack():
    """同一 request_id 已有未完成 Future 时，新注册不得覆盖它。"""
    first = ct.register_gateway_run_ack("rid-pending")
    try:
        assert first is not None
        assert ct.register_gateway_run_ack("rid-pending") is None
        ct.resolve_gateway_run_ack("rid-pending", "run-first")
        assert first.done()
        assert first.result() == "run-first"
    finally:
        ct._gateway_run_acks.clear()
        ct._RUN_NOW_LOCKS.clear()

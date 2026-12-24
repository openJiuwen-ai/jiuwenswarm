"""cron run_now 的 request_id + job_id ack 归属回归用例。"""

from __future__ import annotations

import asyncio

from jiuwenswarm.agents.harness.common.tools.cron import cron_tools as ct


async def test_concurrent_run_now_same_request_id_keeps_own_run_id(monkeypatch):
    """同一轮并行的两个 run_now 不能互相认领 ack。"""
    monkeypatch.setattr(ct, "_RUN_NOW_ACK_TIMEOUT_SEC", 0.5)
    tools = ct.CronTools()
    sent: list[str] = []

    async def fake_send(action: str, params: dict) -> dict:
        assert action == "run_now"
        sent.append(params["job_id"])
        await asyncio.sleep(0.02)
        # Gateway run_id 形如 "<job_id>:<timestamp>"；这里不额外传 job_id，
        # 顺带覆盖旧版 ack 从前缀反推 job 的兼容路径。
        ct.resolve_gateway_run_ack("rid-parallel", f"{params['job_id']}:123")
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
        assert not ct._gateway_run_acks
    finally:
        ct.CronTools.reset_cron_route(token)
        ct._gateway_run_acks.clear()

    assert sent == ["job-A", "job-B"]
    assert result_a == {
        "action": "run_now",
        "status": "ok",
        "data": {"run_id": "job-A:123"},
    }
    assert result_b == {
        "action": "run_now",
        "status": "ok",
        "data": {"run_id": "job-B:123"},
    }


async def test_late_ack_for_timed_out_call_is_not_claimed_by_next_run():
    """超时后的迟到 ack 只能丢弃，不能唤醒同一 request_id 的下一次调用。"""
    first = ct.register_gateway_run_ack("rid-late", "job-A")
    try:
        assert first is not None
        # 调用 A 超时：其 Future 已被清理。
        ct._clear_gateway_run_ack("rid-late", "job-A", first)
        assert not ct._gateway_run_acks

        second = ct.register_gateway_run_ack("rid-late", "job-B")
        assert second is not None
        # A 的迟到 ack 到达：job_id 不匹配，必须丢弃。
        ct.resolve_gateway_run_ack("rid-late", "job-A:100", job_id="job-A")
        assert not second.done()
        # B 自己的 ack 正常唤醒。
        ct.resolve_gateway_run_ack("rid-late", "job-B:200", job_id="job-B")
        assert second.done()
        assert second.result() == "job-B:200"
        assert not ct._gateway_run_acks
    finally:
        ct._gateway_run_acks.clear()


async def test_empty_job_id_returns_error_without_send(monkeypatch):
    """空 job_id 是无效参数，不能落入「已有 pending ack」的假成功分支。"""
    tools = ct.CronTools()
    sent: list[dict] = []

    async def fake_send(action: str, params: dict) -> dict:
        sent.append(params)
        return {"ok": True}

    monkeypatch.setattr(tools, "_send", fake_send)
    token = ct.CronTools.push_cron_route(
        ct.CronToolRoute(request_id="rid-empty", session_id="sess", channel_id="web")
    )
    try:
        result = await tools.run_now("  ")
        assert result["status"] == "error"
        assert "job_id is required" in result["message"]
        assert sent == []
        assert not ct._gateway_run_acks
    finally:
        ct.CronTools.reset_cron_route(token)
        ct._gateway_run_acks.clear()


async def test_clear_keeps_newer_ack_for_same_key():
    """身份校验清理只删除本次 Future，不能删掉后来替换的新 Future。"""
    first = ct.register_gateway_run_ack("rid-identity", "job-A")
    try:
        assert first is not None
        newer = asyncio.get_running_loop().create_future()
        ct._gateway_run_acks["rid-identity"]["job-A"] = newer
        ct._clear_gateway_run_ack("rid-identity", "job-A", first)
        assert ct._gateway_run_acks["rid-identity"]["job-A"] is newer
    finally:
        ct._gateway_run_acks.clear()


async def test_register_refuses_to_overwrite_pending_ack():
    """同一 (request_id, job_id) 已有未完成 Future 时，新注册不得覆盖。"""
    first = ct.register_gateway_run_ack("rid-pending", "job-A")
    try:
        assert first is not None
        assert ct.register_gateway_run_ack("rid-pending", "job-A") is None
        ct.resolve_gateway_run_ack("rid-pending", "job-A:1", job_id="job-A")
        assert first.done()
        assert first.result() == "job-A:1"
        assert not ct._gateway_run_acks
    finally:
        ct._gateway_run_acks.clear()

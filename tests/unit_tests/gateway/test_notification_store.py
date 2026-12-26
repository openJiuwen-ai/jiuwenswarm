# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""用户通知存储：覆盖式写入、未读计数窗口、已读与删除的归属校验。"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone as dt_timezone
from typing import Any

import pytest

from jiuwenswarm.gateway.notifications import store as notification_store
from jiuwenswarm.gateway.storage.backends.memory_persistent import (
    InMemoryPersistentBackend,
)

_TABLE = "user_notification"


@pytest.fixture
def memory_store(monkeypatch):
    backend = InMemoryPersistentBackend()

    async def _fake_get_store():
        return backend

    monkeypatch.setattr(notification_store, "_get_store", _fake_get_store)
    # 抑制写入触发的后台清理任务（与本文件断言无关）。
    monkeypatch.setattr(notification_store, "_last_cleanup_ts", time.time())
    return backend


def _seed(
    backend: InMemoryPersistentBackend,
    *,
    user_id: str,
    count: int,
    unread_ids: set[int],
    source: str = "session_turn",
) -> list[dict[str, Any]]:
    """直接落 count 条通知；序号 i（1 起）为最新的第 count-i+1 条。

    ``unread_ids`` 按序号指定未读行（其余已读），返回按新→旧排列的行。
    """
    now = datetime.now(dt_timezone.utc)
    for i in range(1, count + 1):
        backend._tables.setdefault(_TABLE, []).append(
            {
                "id": i,
                "nid": f"nid-{i:03d}",
                "user_id": user_id,
                "source": source,
                "result": "completed",
                "title": f"title-{i}",
                "session_id": f"sess-{i:03d}",
                "request_id": f"req-{i:03d}",
                "run_id": None,
                "job_id": None,
                "job_name": None,
                "artifact_count": 0,
                "read_at": None if i in unread_ids else now,
                "created_at": now + timedelta(seconds=i),
                "updated_at": now + timedelta(seconds=i),
            }
        )
    rows = list(backend._tables.get(_TABLE, []))
    rows.sort(key=lambda row: str(row["nid"]), reverse=True)
    return rows


async def _record(**kwargs: Any) -> None:
    await notification_store.record_notification(**kwargs)


@pytest.mark.asyncio
async def test_record_replaces_same_source_session(memory_store) -> None:
    """同 (source, session_id) 后写覆盖前写：只留最新一条。"""
    for title in ("第一轮", "第二轮"):
        await _record(
            user_id="u1",
            source="session_turn",
            result="completed",
            title=title,
            session_id="sess-1",
            request_id="req-a" if title == "第一轮" else "req-b",
        )
    out = await notification_store.list_notifications(user_id="u1", limit=20)
    assert len(out["items"]) == 1
    assert out["items"][0]["title"] == "第二轮"
    assert out["unread_count"] == 1


@pytest.mark.asyncio
async def test_record_cron_runs_of_different_jobs_do_not_merge(memory_store) -> None:
    """不同任务各自成条：按 job 合并不跨任务。"""
    for job in ("job-1", "job-2"):
        await _record(
            user_id="u1",
            source="cron_run",
            result="completed",
            title=f"定时任务「{job}」已完成",
            session_id=f"cron-sess-{job}",
            request_id=f"run-{job}",
            run_id=f"run-{job}",
            job_id=job,
            job_name=job,
        )
    out = await notification_store.list_notifications(user_id="u1", limit=20)
    assert len(out["items"]) == 2


@pytest.mark.asyncio
async def test_record_ignores_missing_identity(memory_store) -> None:
    """缺 user_id / session_id / title 的写入静默跳过，不落行。"""
    await _record(user_id="", source="session_turn", result="completed", title="t", session_id="s")
    await _record(user_id="u1", source="session_turn", result="completed", title="t", session_id="")
    await _record(user_id="u1", source="session_turn", result="completed", title="  ", session_id="s")
    out = await notification_store.list_notifications(user_id="u1", limit=20)
    assert out["items"] == []
    assert out["unread_count"] == 0


@pytest.mark.asyncio
async def test_unread_count_covers_rows_beyond_list_limit(memory_store) -> None:
    """未读数独立于展示窗口：列表外的未读也计入角标。"""
    _seed(memory_store, user_id="u1", count=25, unread_ids={1, 2, 3, 4, 5})
    out = await notification_store.list_notifications(user_id="u1", limit=20)
    # 最新 20 条（序号 6~25）全已读；未读 5 条在更早位置，不在展示列表里。
    assert len(out["items"]) == 20
    assert out["unread_count"] == 5


@pytest.mark.asyncio
async def test_unread_only_returns_unread_items(memory_store) -> None:
    _seed(memory_store, user_id="u1", count=6, unread_ids={2, 4})
    out = await notification_store.list_notifications(user_id="u1", unread_only=True, limit=10)
    assert [item["nid"] for item in out["items"]] == ["nid-004", "nid-002"]
    assert out["unread_count"] == 2


@pytest.mark.asyncio
async def test_list_filters_by_user(memory_store) -> None:
    _seed(memory_store, user_id="u1", count=3, unread_ids={1})
    _seed(memory_store, user_id="u2", count=2, unread_ids={1})
    out = await notification_store.list_notifications(user_id="u1", limit=20)
    assert {item["user_id"] for item in out["items"]} == {"u1"}
    assert out["unread_count"] == 1


@pytest.mark.asyncio
async def test_list_since_filters_older_items(memory_store) -> None:
    now = datetime.now(dt_timezone.utc)
    backend = memory_store
    for i in (1, 2):
        backend._tables.setdefault(_TABLE, []).append(
            {
                "id": i,
                "nid": f"nid-{i}",
                "user_id": "u1",
                "source": "session_turn",
                "result": "completed",
                "title": f"t{i}",
                "session_id": f"s{i}",
                "request_id": None,
                "run_id": None,
                "job_id": None,
                "job_name": None,
                "artifact_count": 0,
                "read_at": None,
                "created_at": now + timedelta(seconds=i),
                "updated_at": now + timedelta(seconds=i),
            }
        )
    since = (now + timedelta(seconds=1)).isoformat()
    out = await notification_store.list_notifications(user_id="u1", since=since, limit=10)
    assert [item["nid"] for item in out["items"]] == ["nid-2"]
    assert out["unread_count"] == 2


@pytest.mark.asyncio
async def test_mark_read_by_ids_ownership(memory_store) -> None:
    """按 nid 标已读只作用于本人行：他人 nid 不受影响。"""
    _seed(memory_store, user_id="u1", count=2, unread_ids={1, 2})
    _seed(memory_store, user_id="u2", count=1, unread_ids={1})
    marked = await notification_store.mark_read(user_id="u1", ids=["nid-001", "nid-002"])
    assert marked == 2
    out_u1 = await notification_store.list_notifications(user_id="u1", limit=20)
    assert out_u1["unread_count"] == 0
    out_u2 = await notification_store.list_notifications(user_id="u2", limit=20)
    assert out_u2["unread_count"] == 1


@pytest.mark.asyncio
async def test_mark_all_marks_only_unread_once(memory_store) -> None:
    _seed(memory_store, user_id="u1", count=5, unread_ids={1, 3})
    first = await notification_store.mark_read(user_id="u1", mark_all=True)
    second = await notification_store.mark_read(user_id="u1", mark_all=True)
    assert first == 2
    assert second == 0
    out = await notification_store.list_notifications(user_id="u1", limit=20)
    assert out["unread_count"] == 0


@pytest.mark.asyncio
async def test_delete_by_ids_ownership(memory_store) -> None:
    """按 nid 删除前校验归属：删他人 nid 删不到。"""
    _seed(memory_store, user_id="u1", count=2, unread_ids={1, 2})
    _seed(memory_store, user_id="u2", count=1, unread_ids={1})
    removed = await notification_store.delete_notifications(user_id="u1", ids=["nid-001", "nid-001-u2"])
    assert removed == 1
    out_u1 = await notification_store.list_notifications(user_id="u1", limit=20)
    out_u2 = await notification_store.list_notifications(user_id="u2", limit=20)
    assert [item["nid"] for item in out_u1["items"]] == ["nid-002"]
    assert len(out_u2["items"]) == 1


@pytest.mark.asyncio
async def test_delete_all_scoped_to_user(memory_store) -> None:
    _seed(memory_store, user_id="u1", count=3, unread_ids={1})
    _seed(memory_store, user_id="u2", count=1, unread_ids={1})
    removed = await notification_store.delete_notifications(user_id="u1", delete_all=True)
    assert removed == 3
    out_u2 = await notification_store.list_notifications(user_id="u2", limit=20)
    assert len(out_u2["items"]) == 1


@pytest.mark.asyncio
async def test_record_stores_artifact_count_only(memory_store) -> None:
    """通知只落产物条数（明细走运行历史），不落明细列表。"""
    await _record(
        user_id="u1",
        source="cron_run",
        result="completed",
        title="定时任务「报表」已完成",
        session_id="cron-sess-1",
        request_id="run-1",
        artifacts=[{"name": f"a{i}", "path": f"/p/{i}"} for i in range(3)],
    )
    out = await notification_store.list_notifications(user_id="u1", limit=20)
    assert out["items"][0]["artifact_count"] == 3
    assert "artifacts" not in out["items"][0]


@pytest.mark.asyncio
async def test_delete_notifications_for_job(memory_store) -> None:
    """任务删除联动：清光该任务通知，其他任务/会话轮通知不动。"""
    for run in (1, 2, 3):
        await _record(
            user_id="u1",
            source="cron_run",
            result="completed",
            title=f"定时任务「甲」已完成 {run}",
            session_id=f"cron-sess-a{run}",
            request_id=f"run-a{run}",
            run_id=f"run-a{run}",
            job_id="job-a",
            job_name="甲",
        )
    await _record(
        user_id="u1",
        source="cron_run",
        result="completed",
        title="定时任务「乙」已完成",
        session_id="cron-sess-b1",
        request_id="run-b1",
        run_id="run-b1",
        job_id="job-b",
        job_name="乙",
    )
    await _record(
        user_id="u1",
        source="session_turn",
        result="completed",
        title="会话任务已完成",
        session_id="sess-1",
        request_id="req-1",
    )
    # 同任务三趟已按 job 合并为一条最新通知。
    removed = await notification_store.delete_notifications_for_job(job_id="job-a")
    assert removed == 1
    out = await notification_store.list_notifications(user_id="u1", limit=20)
    titles = {item["title"] for item in out["items"]}
    assert titles == {"定时任务「乙」已完成", "会话任务已完成"}
    # 重复清理幂等。
    again = await notification_store.delete_notifications_for_job(job_id="job-a")
    assert again == 0
    # 空 job_id 直接返回。
    assert await notification_store.delete_notifications_for_job(job_id="") == 0


@pytest.mark.asyncio
async def test_delete_notifications_for_session(memory_store) -> None:
    """会话删除联动：按 session_id 清光该会话通知，其他会话不动。"""
    await _record(
        user_id="u1", source="session_turn", result="completed",
        title="会话任务已完成", session_id="s1", request_id="r1",
    )
    await _record(
        user_id="u1", source="cron_run", result="completed",
        title="定时任务「甲」已完成", session_id="cron-s2", request_id="r2",
        run_id="r2", job_id="job-a", job_name="甲",
    )
    await _record(
        user_id="u1", source="cron_run", result="completed",
        title="定时任务「乙」已完成", session_id="cron-s3", request_id="r3",
        run_id="r3", job_id="job-b", job_name="乙",
    )
    removed = await notification_store.delete_notifications_for_session(session_id="cron-s2")
    assert removed == 1
    out = await notification_store.list_notifications(user_id="u1", limit=20)
    assert {item["session_id"] for item in out["items"]} == {"s1", "cron-s3"}
    # 幂等 + 空 session_id 直接返回。
    assert await notification_store.delete_notifications_for_session(session_id="cron-s2") == 0
    assert await notification_store.delete_notifications_for_session(session_id="") == 0


@pytest.mark.asyncio
async def test_cron_run_merges_by_job_latest_wins(memory_store) -> None:
    """cron_run 按任务合并：多趟执行只留最新一条。"""
    for run in ("run-1", "run-2"):
        await _record(
            user_id="u1", source="cron_run", result="completed",
            title="定时任务「甲」已完成", session_id=f"cron-sess-{run}",
            request_id=run, run_id=run, job_id="job-a", job_name="甲",
        )
    out = await notification_store.list_notifications(user_id="u1", limit=20)
    assert len(out["items"]) == 1
    assert out["items"][0]["run_id"] == "run-2"


@pytest.mark.asyncio
async def test_cron_unread_failure_pins_against_success(memory_store) -> None:
    """未读失败钉住：后续成功不覆盖（两行并存）；看过后自然归位。"""
    await _record(
        user_id="u1", source="cron_run", result="failed",
        title="定时任务「甲」执行失败", session_id="cron-sess-f1",
        request_id="run-f1", run_id="run-f1", job_id="job-a", job_name="甲",
    )
    await _record(
        user_id="u1", source="cron_run", result="completed",
        title="定时任务「甲」已完成", session_id="cron-sess-ok1",
        request_id="run-ok1", run_id="run-ok1", job_id="job-a", job_name="甲",
    )
    out = await notification_store.list_notifications(user_id="u1", limit=20)
    assert sorted(item["result"] for item in out["items"]) == ["completed", "failed"]
    assert out["unread_count"] == 2
    # 看过失败（标已读）后，再一趟成功把两行归并成最新一条。
    failed = next(item for item in out["items"] if item["result"] == "failed")
    await notification_store.mark_read(user_id="u1", ids=[failed["nid"]])
    await _record(
        user_id="u1", source="cron_run", result="completed",
        title="定时任务「甲」已完成", session_id="cron-sess-ok2",
        request_id="run-ok2", run_id="run-ok2", job_id="job-a", job_name="甲",
    )
    out = await notification_store.list_notifications(user_id="u1", limit=20)
    assert [item["result"] for item in out["items"]] == ["completed"]
    assert out["items"][0]["run_id"] == "run-ok2"


@pytest.mark.asyncio
async def test_cron_consecutive_failures_merge(memory_store) -> None:
    """连续失败合并：新失败顶旧失败（同信号不堆积），仍是一条。"""
    for run in ("run-f1", "run-f2"):
        await _record(
            user_id="u1", source="cron_run", result="failed",
            title="定时任务「甲」执行失败", session_id=f"cron-sess-{run}",
            request_id=run, run_id=run, job_id="job-a", job_name="甲",
        )
    out = await notification_store.list_notifications(user_id="u1", limit=20)
    assert len(out["items"]) == 1
    assert out["items"][0]["run_id"] == "run-f2"
    assert out["unread_count"] == 1


@pytest.mark.asyncio
async def test_cron_waiting_replaced_by_own_final(memory_store) -> None:
    """同趟生命周期：等待确认被该趟终态覆盖。"""
    await _record(
        user_id="u1", source="cron_run", result="awaiting_approval",
        title="定时任务「甲」等待确认", session_id="cron-sess-w1",
        request_id="run-w1:waiting", run_id="run-w1", job_id="job-a", job_name="甲",
    )
    await _record(
        user_id="u1", source="cron_run", result="completed",
        title="定时任务「甲」已完成", session_id="cron-sess-w1",
        request_id="run-w1", run_id="run-w1", job_id="job-a", job_name="甲",
    )
    out = await notification_store.list_notifications(user_id="u1", limit=20)
    assert [item["result"] for item in out["items"]] == ["completed"]


@pytest.mark.asyncio
async def test_session_turn_merge_unchanged(memory_store) -> None:
    """session_turn 仍按会话覆盖，不受 cron 按任务合并影响。"""
    for req in ("r1", "r2"):
        await _record(
            user_id="u1", source="session_turn", result="completed",
            title=f"会话「x」已完成 {req}", session_id="sess-1", request_id=req,
        )
    out = await notification_store.list_notifications(user_id="u1", limit=20)
    assert len(out["items"]) == 1


@pytest.mark.asyncio
async def test_identity_scopes_isolate_same_named_users(memory_store) -> None:
    """跨租户同名用户互不可见：行身份非空严格隔离，行身份空通配。"""
    # 租户 A 的 admin：带身份写入。
    await _record(
        user_id="admin", source="cron_run", result="completed",
        title="定时任务「甲」已完成", session_id="cron-a", request_id="ra",
        run_id="ra", job_id="job-a", job_name="甲",
        group_id="group-a", bot_id="bot-1",
    )
    # 租户 B（无 group 上下文，即任务路由 __none__）的同名 admin。
    await _record(
        user_id="admin", source="cron_run", result="completed",
        title="定时任务「乙」已完成", session_id="cron-b", request_id="rb",
        run_id="rb", job_id="job-b", job_name="乙",
        group_id="__none__", bot_id="bot-1",
    )
    # 身份缺失行（通配）。
    await _record(
        user_id="admin", source="session_turn", result="completed",
        title="会话任务已完成", session_id="sess-w", request_id="rw",
    )
    # 租户 A 视角：只见甲 + 通配行。
    out_a = await notification_store.list_notifications(
        user_id="admin", limit=20, group_id="group-a", bot_id="bot-1",
    )
    assert {item["title"] for item in out_a["items"]} == {"定时任务「甲」已完成", "会话任务已完成"}
    assert out_a["unread_count"] == 2
    # 租户 B（__none__）视角：只见乙 + 通配行。
    out_b = await notification_store.list_notifications(
        user_id="admin", limit=20, group_id="__none__", bot_id="bot-1",
    )
    assert {item["title"] for item in out_b["items"]} == {"定时任务「乙」已完成", "会话任务已完成"}
    # 查询不带身份：只看通配行（身份行属于具体租户，跨租户不可见）。
    out_plain = await notification_store.list_notifications(user_id="admin", limit=20)
    assert {item["title"] for item in out_plain["items"]} == {"会话任务已完成"}
    assert out_plain["unread_count"] == 1


@pytest.mark.asyncio
async def test_identity_scoped_mark_and_delete(memory_store) -> None:
    """标已读/删除按身份口径校验归属：跨租户同名的 nid 不动。"""
    await _record(
        user_id="admin", source="cron_run", result="completed",
        title="定时任务「甲」已完成", session_id="cron-a", request_id="ra",
        run_id="ra", job_id="job-a", job_name="甲",
        group_id="group-a", bot_id="bot-1",
    )
    await _record(
        user_id="admin", source="cron_run", result="completed",
        title="定时任务「乙」已完成", session_id="cron-b", request_id="rb",
        run_id="rb", job_id="job-b", job_name="乙",
        group_id="__none__", bot_id="bot-1",
    )
    scoped_b = await notification_store.list_notifications(
        user_id="admin", limit=20, group_id="__none__", bot_id="bot-1",
    )
    nid_b = next(i["nid"] for i in scoped_b["items"] if i["title"].startswith("定时任务「乙」"))
    # 租户 A 拿租户 B 的 nid：标记不到、删不掉。
    marked = await notification_store.mark_read(
        user_id="admin", ids=[nid_b], group_id="group-a", bot_id="bot-1",
    )
    assert marked == 0
    removed = await notification_store.delete_notifications(
        user_id="admin", ids=[nid_b], group_id="group-a", bot_id="bot-1",
    )
    assert removed == 0
    out_b = await notification_store.list_notifications(
        user_id="admin", limit=20, group_id="__none__", bot_id="bot-1",
    )
    assert len(out_b["items"]) == 1
    assert out_b["unread_count"] == 1
    # 租户 B 自己标已读：正常。
    marked_b = await notification_store.mark_read(
        user_id="admin", ids=[nid_b], group_id="__none__", bot_id="bot-1",
    )
    assert marked_b == 1


@pytest.mark.asyncio
async def test_cleanup_removes_expired_rows(memory_store) -> None:
    backend = memory_store
    old = datetime.now(dt_timezone.utc) - timedelta(days=30)
    fresh = datetime.now(dt_timezone.utc)
    for idx, (nid, created) in enumerate((("old-1", old), ("new-1", fresh)), start=1):
        backend._tables.setdefault(_TABLE, []).append(
            {
                "id": idx,
                "nid": nid,
                "user_id": "u1",
                "source": "session_turn",
                "result": "completed",
                "title": "t",
                "session_id": "s",
                "request_id": None,
                "run_id": None,
                "job_id": None,
                "job_name": None,
                "artifact_count": 0,
                "read_at": None,
                "created_at": created,
                "updated_at": created,
            }
        )
    removed = await notification_store.cleanup_expired()
    assert removed == 1
    out = await notification_store.list_notifications(user_id="u1", limit=20)
    assert [item["nid"] for item in out["items"]] == ["new-1"]

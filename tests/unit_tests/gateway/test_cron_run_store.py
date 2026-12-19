# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""run_store 数据层单测：产物整理/时区归一/公共目录/状态映射等纯函数，
以及 list_runs 分页下沉与租户过滤、写入幂等（内存假存储）。"""

from __future__ import annotations

from datetime import datetime, timezone as dt_timezone
from typing import Any

import pytest

from jiuwenswarm.gateway.cron import run_store


# ---------------------------------------------------------------------------
# 纯函数
# ---------------------------------------------------------------------------

def test_normalize_artifacts_keeps_mixed_frame_items():
    """同帧混合形态：纯 path 项与 OBS url 项、已带 token 项各自保留。"""
    raw: list[dict[str, Any]] = [
        {"name": "local.md", "path": "ws/a/local.md"},
        {"name": "obs.md", "url": "http://minio/x.md", "size": 3},
        {"name": "token.md", "download_token": "t1", "path": "ws/b/token.md"},
        {"name": "", "path": "ws/x"},  # 无名丢弃
        {"name": "nores.md"},  # 无任何资源定位丢弃
    ]
    items, total = run_store.normalize_artifacts(raw)
    assert [i["name"] for i in items] == ["local.md", "obs.md", "token.md"]
    assert total == 3
    assert items[1]["download_url"] == "http://minio/x.md"


def test_normalize_artifacts_dedup_latest_wins_keeps_first_order():
    first = {"name": "a.md", "path": "w/a.md", "size": 1}
    dup = {"name": "a.md", "path": "w/a.md", "size": 9}
    other = {"name": "b.md", "path": "w/b.md"}
    items, total = run_store.normalize_artifacts([first, other, dup])
    assert total == 2
    assert items[0]["name"] == "a.md"
    assert items[0]["size"] == 9  # 同键取最新帧内容
    assert items[1]["name"] == "b.md"


def test_normalize_artifacts_caps_at_50():
    raw = [{"name": f"f{i}.txt", "path": f"w/f{i}.txt"} for i in range(60)]
    items, total = run_store.normalize_artifacts(raw)
    assert len(items) == 50
    assert total == 60


def test_normalize_artifacts_empty():
    assert run_store.normalize_artifacts(None) == ([], 0)
    assert run_store.normalize_artifacts([]) == ([], 0)


def test_iso_to_db_normalizes_source_offset_to_utc():
    dt = run_store.iso_to_db("2026-12-01T08:00:00+08:00")
    assert dt is not None
    assert dt.utcoffset().total_seconds() == 0
    assert (dt.hour, dt.minute) == (0, 0)


def test_iso_to_db_naive_treated_as_utc():
    dt = run_store.iso_to_db("2026-12-01T08:00:00")
    assert dt is not None
    assert dt.utcoffset().total_seconds() == 0


def test_iso_to_db_invalid_returns_none():
    assert run_store.iso_to_db("not-a-date") is None
    assert run_store.iso_to_db("") is None
    assert run_store.iso_to_db(None) is None


def test_common_workspace_dir_segment_boundary():
    """a/b 与 a/bc 是兄弟目录不是父子：路径段比较的回归用例。"""
    artifacts = [
        {"path": "ws/a/b/x.txt"},
        {"path": "ws/a/bc/y.txt"},
    ]
    assert run_store._common_workspace_dir(artifacts) == "ws/a"


def test_common_workspace_dir_shared_root():
    artifacts = [{"path": "w/p/f1.md"}, {"path": "w/p/sub/f2.md"}]
    assert run_store._common_workspace_dir(artifacts) == "w/p"


def test_common_workspace_dir_without_paths():
    artifacts = [{"url": "http://minio/x"}, {"name": "n"}]
    assert run_store._common_workspace_dir(artifacts) is None
    assert run_store._common_workspace_dir([]) is None


@pytest.mark.parametrize(
    "status,error,expected",
    [
        ("succeeded", None, "completed"),
        ("failed", "boom", "failed"),
        ("succeeded", "cancelled", "aborted"),
        ("failed", "timeout", "timeout"),
        ("awaiting_approval", None, "awaiting_approval"),
        ("running", None, "running"),
        ("weird-status", None, "failed"),
    ],
)
def test_resolve_status_mapping(status, error, expected):
    assert run_store.resolve_status(status, error) == expected


# ---------------------------------------------------------------------------
# 假存储：list/get/create/update 记录调用参数
# ---------------------------------------------------------------------------

class _FakeStore:
    def __init__(self, rows: list[dict[str, Any]] | None = None):
        self.rows: list[dict[str, Any]] = list(rows or [])
        self.list_calls: list[dict[str, Any]] = []

    async def get(self, name: str, key: dict[str, Any]) -> dict[str, Any] | None:
        for row in self.rows:
            if all(row.get(k) == v for k, v in key.items()):
                return dict(row)
        return None

    async def create(self, name: str, record: dict[str, Any]) -> dict[str, Any]:
        rec = dict(record)
        rec.setdefault("id", len(self.rows) + 1)
        self.rows.append(rec)
        return dict(rec)

    async def update(
        self, name: str, key: dict[str, Any], updates: dict[str, Any]
    ) -> dict[str, Any] | None:
        for row in self.rows:
            if all(row.get(k) == v for k, v in key.items()):
                row.update(updates)
                return dict(row)
        return None

    async def delete(self, name: str, key: dict[str, Any]) -> bool:
        before = len(self.rows)
        self.rows = [r for r in self.rows if not all(r.get(k) == v for k, v in key.items())]
        return len(self.rows) < before

    async def list(
        self,
        name: str,
        *,
        filters: dict[str, Any] | None = None,
        order_by: str = "",
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        self.list_calls.append(
            {"filters": dict(filters or {}), "limit": limit, "offset": offset}
        )
        matched = [
            r for r in self.rows if all(r.get(k) == v for k, v in (filters or {}).items())
        ]
        matched.sort(key=lambda r: int(r.get("id") or 0), reverse=True)
        end = len(matched) if limit is None else offset + limit
        return [dict(r) for r in matched[offset:end]]


@pytest.fixture()
def fake_store(monkeypatch: pytest.MonkeyPatch) -> _FakeStore:
    store = _FakeStore()
    run_store._total_cache.clear()

    async def _fake_require() -> _FakeStore:
        return store

    monkeypatch.setattr(run_store, "_require_store", _fake_require)
    return store


def _run_row(i: int, job_id: str = "job-1", user: str = "u1") -> dict[str, Any]:
    return {
        "id": i,
        "nid": f"n{i}",
        "run_id": f"run-{i}",
        "job_id": job_id,
        "job_name": "j",
        "user_id": user,
        "service_id": "default",
        "agent_id": "default",
        "status": "completed",
        "session_id": f"s{i}",
        "created_at": "2026-12-01 00:00:00",
    }


# ---------------------------------------------------------------------------
# list_runs：分页下沉 / 租户过滤 / 钳制 / 截断标记
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_list_runs_pushes_pagination_down_to_store(fake_store: _FakeStore):
    for i in range(1, 26):
        fake_store.rows.append(_run_row(i))
    result = await run_store.list_runs(
        job_id="job-1", service_id="default", agent_id="default", page=2, page_size=10
    )
    page_call = [c for c in fake_store.list_calls if c["limit"] == 10]
    assert page_call, "本页行应经 limit/offset 下沉读取"
    assert page_call[0]["offset"] == 10
    assert len(result["runs"]) == 10
    assert result["total"] == 25
    assert result["truncated"] is False
    # 计数走独立调用（上限读取），与本页读取分离
    assert any(c["limit"] == run_store._MAX_LIST_ROWS for c in fake_store.list_calls)


@pytest.mark.asyncio
async def test_list_runs_tenant_filters_only_non_empty(fake_store: _FakeStore):
    fake_store.rows.append(_run_row(1, user="u1"))
    await run_store.list_runs(
        job_id="job-1",
        service_id="default",
        agent_id="default",
        group_id="g1",
        bot_id="  ",
        user_id=None,
    )
    merged = fake_store.list_calls[-1]["filters"]
    assert merged["group_id"] == "g1"
    assert "bot_id" not in merged  # 空白不进过滤
    assert "user_id" not in merged  # None 不进过滤


@pytest.mark.asyncio
async def test_list_runs_clamps_page_and_page_size(fake_store: _FakeStore):
    result = await run_store.list_runs(
        job_id="job-1", page=-3, page_size=999
    )
    assert result["page"] == 1
    assert result["page_size"] == 100


@pytest.mark.asyncio
async def test_list_runs_marks_truncated_over_cap(fake_store: _FakeStore):
    for i in range(run_store._MAX_LIST_ROWS + 5):
        fake_store.rows.append(_run_row(i + 1))
    result = await run_store.list_runs(job_id="job-1", page=1, page_size=20)
    assert result["total"] == run_store._MAX_LIST_ROWS
    assert result["truncated"] is True


@pytest.mark.asyncio
@pytest.mark.asyncio
async def test_list_runs_total_uses_short_cache(fake_store: _FakeStore, monkeypatch: pytest.MonkeyPatch):
    # 放大 TTL 消除慢机上的理论抖动。
    monkeypatch.setattr(run_store, "_TOTAL_CACHE_TTL_SECONDS", 3600.0)
    fake_store.rows.append(_run_row(1))
    await run_store.list_runs(job_id="job-1", page=1, page_size=20)
    calls_after_first = len(fake_store.list_calls)
    await run_store.list_runs(job_id="job-1", page=1, page_size=20)
    # 第二次请求复用计数缓存：只多一次本页读取，不再重复计数整读
    assert len(fake_store.list_calls) == calls_after_first + 1


# ---------------------------------------------------------------------------
# 写入幂等与口径
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_upsert_running_run_converts_epoch_started_at(fake_store: _FakeStore):
    fake_store.rows.append({**_run_row(1), "status": "completed", "run_id": "run-1"})
    await run_store.upsert_running_run(
        run_id="run-1", job_id="job-1", job_name="j", started_at=1796057855.0
    )
    row = fake_store.rows[0]
    assert row["status"] == "running"
    assert isinstance(row["started_at"], datetime)
    assert row["started_at"].tzinfo is not None


@pytest.mark.asyncio
async def test_finish_run_creates_missing_row_with_terminal_state(fake_store: _FakeStore):
    await run_store.finish_run(
        run_id="run-9",
        job_id="job-1",
        job_name="j",
        status="completed",
        result_summary="done",
        file_items=[{"name": "a.md", "path": "w/a.md"}],
    )
    assert len(fake_store.rows) == 1
    row = fake_store.rows[0]
    assert row["status"] == "completed"
    assert row["workspace_dir"] == "w"
    assert row["artifacts"][0]["name"] == "a.md"


@pytest.mark.asyncio
async def test_update_run_session_backfills(fake_store: _FakeStore):
    fake_store.rows.append({**_run_row(1), "run_id": "run-1", "exec_session_id": None})
    await run_store.update_run_session("run-1", "s-99")
    assert fake_store.rows[0]["exec_session_id"] == "s-99"

@pytest.mark.asyncio
async def test_update_run_session_ignores_empty(fake_store: _FakeStore):
    await run_store.update_run_session("", "s")
    await run_store.update_run_session("r", " ")
    assert fake_store.list_calls == []


@pytest.mark.asyncio
async def test_delete_run_removes_row(fake_store: _FakeStore):
    fake_store.rows.append(_run_row(1))
    assert await run_store.delete_run("run-1") is True
    assert fake_store.rows == []

@pytest.mark.asyncio
async def test_delete_run_missing_returns_false(fake_store: _FakeStore):
    assert await run_store.delete_run("nope") is False
    assert await run_store.delete_run("") is False


# ---------------------------------------------------------------------------
# settle 收口：状态之外补齐耗时/摘要/产物
# ---------------------------------------------------------------------------

def _awaiting_row(i: int, sid: str, started_iso: str = "2026-12-01T00:00:00+00:00") -> dict:
    return {
        "id": i,
        "run_id": f"run-{i}",
        "job_id": "job-1",
        "status": "awaiting_approval",
        "exec_session_id": sid,
        "started_at": started_iso,
        "result_summary": "",
    }


@pytest.mark.asyncio
async def test_settle_awaiting_refreshes_summary_duration_artifacts(fake_store: _FakeStore):
    fake_store.rows.append(_awaiting_row(1, "cron_s1"))
    settled = await run_store.settle_awaiting_runs_for_session(
        "cron_s1",
        result_summary="续跑后的最终答复",
        file_items=[{"name": "a.txt", "path": "/tmp/a.txt"}],
    )
    assert settled == 1
    row = fake_store.rows[0]
    assert row["status"] == "completed"
    assert row["result_summary"] == "续跑后的最终答复"
    assert isinstance(row["duration_ms"], int) and row["duration_ms"] >= 0
    assert row["artifact_count"] == 1
    assert row["finished_at"] is not None


@pytest.mark.asyncio
async def test_settle_awaiting_without_payload_keeps_existing_summary(fake_store: _FakeStore):
    fake_store.rows.append(_awaiting_row(1, "cron_s1"))
    await run_store.settle_awaiting_runs_for_session("cron_s1")
    row = fake_store.rows[0]
    assert row["status"] == "completed"
    assert row["result_summary"] == ""  # 无终稿不覆盖旧摘要
    assert isinstance(row["duration_ms"], int)  # 耗时按 started_at 照常补齐


@pytest.mark.asyncio
async def test_settle_awaiting_only_touches_matching_session(fake_store: _FakeStore):
    fake_store.rows.append(_awaiting_row(1, "cron_s1"))
    fake_store.rows.append(_awaiting_row(2, "cron_s2"))
    await run_store.settle_awaiting_runs_for_session(
        "cron_s1", result_summary="仅 s1 的摘要"
    )
    assert fake_store.rows[0]["result_summary"] == "仅 s1 的摘要"
    assert fake_store.rows[1]["status"] == "awaiting_approval"
    assert fake_store.rows[1]["result_summary"] == ""


@pytest.mark.asyncio
async def test_settle_timedout_refreshes_summary(fake_store: _FakeStore):
    row = _awaiting_row(1, "cron_s1")
    row["status"] = "timeout"
    fake_store.rows.append(row)
    settled = await run_store.settle_timedout_runs_for_session(
        "cron_s1", result_summary="迟到终稿正文"
    )
    assert settled == 1
    assert fake_store.rows[0]["status"] == "completed"
    assert fake_store.rows[0]["result_summary"] == "迟到终稿正文"

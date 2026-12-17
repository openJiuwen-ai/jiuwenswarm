# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Legacy impossible dates stay visible and repairable after an upgrade."""

import json
from pathlib import Path

import pytest

from jiuwenswarm.runtime.cron.store import FileCronJobStore
from jiuwenswarm.agents.harness.code.rails.heartbeat.models import HeartbeatJob
from jiuwenswarm.agents.harness.code.rails.heartbeat.store import HeartbeatJobStore


@pytest.mark.asyncio
async def test_legacy_cron_read_repair_and_failed_write_preserve_original(tmp_path: Path) -> None:
    path = tmp_path / "cron_jobs.json"
    legacy = {"id": "legacy", "name": "legacy", "description": "reminder",
              "cron_expr": "0 0 9 31 2 ? *", "timezone": "Asia/Shanghai", "targets": "web",
              "work_mode": "work"}
    path.write_text(json.dumps({"version": 1, "jobs": [legacy]}), encoding="utf-8")
    original = path.read_bytes()
    store = FileCronJobStore(path=path)
    assert (await store.list_jobs(strict=True))[0].id == "legacy"
    assert (await store.get_job("legacy")).cron_expr == legacy["cron_expr"]
    assert path.read_bytes() == original
    with pytest.raises(ValueError, match="calendar"):
        await store.update_job("legacy", {"cron_expr": "0 0 9 30 2 ? *"})
    assert path.read_bytes() == original
    await store.update_job("legacy", {"name": "still visible"})
    await store.update_job("legacy", {"cron_expr": "0 0 9 28 2 ? *"})
    assert (await FileCronJobStore(path=path).get_job("legacy")).cron_expr == "0 0 9 28 2 ? *"
    with pytest.raises(ValueError, match="calendar"):
        await store.create_job(name="new", cron_expr=legacy["cron_expr"], timezone="Asia/Shanghai",
                               description="reminder", targets="web")


@pytest.mark.asyncio
async def test_legacy_heartbeat_read_and_schedule_repair(tmp_path: Path) -> None:
    path = tmp_path / "heartbeat_jobs.json"
    legacy = {"id": "legacy", "name": "legacy", "channel_id": "web", "session_id": "s",
              "prompt": "remind", "enabled": False, "status": "disabled",
              "schedule": {"type": "cron", "cron_expr": "0 0 9 31 2 ? *", "timezone": "Asia/Shanghai"}}
    path.write_text(json.dumps({"version": 1, "jobs": [legacy]}), encoding="utf-8")
    original = path.read_bytes()
    assert HeartbeatJob.from_dict(legacy).id == "legacy"
    store = HeartbeatJobStore(path=path)
    assert (await store.list_jobs())[0].id == "legacy"
    assert path.read_bytes() == original
    with pytest.raises(ValueError, match="calendar"):
        await store.update_job("legacy", {"schedule": {**legacy["schedule"], "cron_expr": "0 0 9 30 2 ? *"}})
    assert path.read_bytes() == original
    await store.update_job("legacy", {"schedule": {**legacy["schedule"], "cron_expr": "0 0 9 28 2 ? *"}})
    assert (await store.get_job("legacy")).schedule.cron_expr == "0 0 9 28 2 ? *"

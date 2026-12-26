from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from jiuwenswarm.gateway.cron.controller import CronController
from jiuwenswarm.gateway.cron.store import FileCronJobStore


@pytest.fixture
def cron_controller(tmp_path: Path):
    CronController.reset_instance()
    store = FileCronJobStore(path=tmp_path / "cron_jobs.json")
    scheduler = MagicMock()
    scheduler.reload = AsyncMock(return_value=None)
    with patch(
        "jiuwenswarm.gateway.cron.controller.enterprise_cron_enabled",
        return_value=False,
    ), patch(
        "jiuwenswarm.gateway.cron.controller.is_enterprise",
        return_value=False,
    ):
        yield CronController.get_instance(store=store, scheduler=scheduler)


@pytest.mark.asyncio
async def test_update_description_preserves_web_session_id(cron_controller: CronController) -> None:
    created = await cron_controller.create_job(
        {
            "name": "daily",
            "cron_expr": "*/5 * * * *",
            "timezone": "Asia/Shanghai",
            "description": "before",
            "targets": "web",
            "session_id": "sess_abc",
        }
    )
    job_id = created["id"]

    updated = await cron_controller.update_job(job_id, {"description": "after"})

    assert updated["session_id"] == "sess_abc"


@pytest.mark.asyncio
async def test_update_with_web_session_id_in_patch_keeps_session(cron_controller: CronController) -> None:
    created = await cron_controller.create_job(
        {
            "name": "daily",
            "cron_expr": "*/5 * * * *",
            "timezone": "Asia/Shanghai",
            "description": "before",
            "targets": "web",
            "session_id": "sess_abc",
        }
    )
    job_id = created["id"]

    updated = await cron_controller.update_job(
        job_id,
        {"description": "after", "session_id": "sess_abc"},
    )

    assert updated["session_id"] == "sess_abc"


@pytest.mark.asyncio
async def test_reenable_advances_stale_next_run_at(cron_controller: CronController) -> None:
    """暂停后重新启用：库调度模式下先重算 next_run_at 再 reload。"""
    created = await cron_controller.create_job(
        {
            "name": "five",
            "cron_expr": "*/5 * * * *",
            "timezone": "Asia/Shanghai",
            "description": "five",
            "targets": "web",
        }
    )
    job_id = created["id"]
    await cron_controller.update_job(job_id, {"enabled": False})

    with patch(
        "jiuwenswarm.gateway.cron.db_schedule.should_use_db_schedule",
        return_value=True,
    ) as use_db, patch(
        "jiuwenswarm.gateway.cron.db_schedule.refresh_job_next_run_at",
        new_callable=AsyncMock,
    ) as refresh:
        updated = await cron_controller.update_job(job_id, {"enabled": True})

    use_db.assert_called_once()
    refresh.assert_awaited_once()
    assert refresh.await_args.args[0].id == job_id
    assert updated["enabled"] is True


@pytest.mark.asyncio
async def test_enable_without_transition_skips_refresh(cron_controller: CronController) -> None:
    """未发生 暂停→启用 切换时不重算（重复启用、停用均不触发）。"""
    created = await cron_controller.create_job(
        {
            "name": "five",
            "cron_expr": "*/5 * * * *",
            "timezone": "Asia/Shanghai",
            "description": "five",
            "targets": "web",
        }
    )
    job_id = created["id"]

    with patch(
        "jiuwenswarm.gateway.cron.db_schedule.should_use_db_schedule",
        return_value=True,
    ), patch(
        "jiuwenswarm.gateway.cron.db_schedule.refresh_job_next_run_at",
        new_callable=AsyncMock,
    ) as refresh:
        # 已启用的任务再次置 enabled：无切换，不重算
        await cron_controller.update_job(job_id, {"enabled": True})
        refresh.assert_not_awaited()
        # 停用：不重算
        await cron_controller.update_job(job_id, {"enabled": False})
        refresh.assert_not_awaited()

"""Cron 任务更新与持久化的回归测试。"""

import asyncio
import json

import pytest
from agent_gateway.common.model_selection import ModelSelection
from agent_gateway.runtime.cron.store import CronJobStore

from jiuwenswarm.common.model_catalog import ModelCatalog
from jiuwenswarm.runtime.cron.store import CronStoreDataError, FileCronJobStore
from jiuwenswarm.server.runtime.model_routing_registry import ModelSelectionResolver


async def test_schedule_change_resets_delete_after_run(tmp_path):
    store = CronJobStore(path=tmp_path / "cron_jobs.json")
    job = await store.create_job(
        name="提醒回微信",
        cron_expr="0 16 15 11 9 ? 2026",
        timezone="Asia/Shanghai",
        description="回复微信消息",
        targets="web",
        delete_after_run=True,
    )

    await store.update_job(job.id, {"cron_expr": "0 */5 * * * * *"})

    saved = await CronJobStore(path=store.path).get_job(job.id)
    assert saved is not None
    assert saved.cron_expr == "0 */5 * * * * *"
    assert saved.delete_after_run is False
    assert saved.expired is False


@pytest.mark.parametrize("model_name", ["GLM-5.2", "other-config-model", None])
async def test_model_name_update_clears_migrated_selection(tmp_path, model_name):
    store = CronJobStore(path=tmp_path / "cron_jobs.json")
    job = await store.create_job(
        name="job",
        cron_expr="0 0 9 * * ? *",
        timezone="Asia/Shanghai",
        description="reminder",
        targets="web",
        model_name="old-config-model",
        model_selection={"type": "model", "id": "old-config-model-id"},
    )

    await store.update_job(job.id, {"model_name": model_name})

    saved = await CronJobStore(path=store.path).get_job(job.id)
    assert saved.model_name == model_name
    assert saved.model_selection is None


@pytest.mark.parametrize("explicit_selection", [False, True])
async def test_model_selection_preserved_when_not_overridden_by_name(
    tmp_path, monkeypatch, explicit_selection
):
    store = CronJobStore(path=tmp_path / "cron_jobs.json")
    selection = {"type": "model", "id": "config-model-id"}
    job = await store.create_job(
        name="job",
        cron_expr="0 0 9 * * ? *",
        timezone="Asia/Shanghai",
        description="reminder",
        targets="web",
        model_name="config-model",
        model_selection=selection,
    )
    patch = {"name": "renamed"}
    if explicit_selection:
        selection = {"type": "model", "id": "new-config-model-id"}
        catalog = ModelCatalog({
            "models": {
                "defaults": [{
                    "model_id": selection["id"],
                    "model_client_config": {"model_name": "new-config-model"},
                }],
            },
        })
        resolver = ModelSelectionResolver(catalog)
        monkeypatch.setattr(
            "agent_gateway.common.model_routing_registry.ModelSelectionResolver",
            lambda: resolver,
        )
        patch.update(model_name="new-config-model", model_selection=selection)

    await store.update_job(job.id, patch)

    saved = await CronJobStore(path=store.path).get_job(job.id)
    assert saved.name == "renamed"
    assert saved.model_selection == ModelSelection.model_validate(selection).model_dump()


async def test_concurrent_update_job_fields_both_survive(tmp_path):
    """回归 #4964：触发点标记 expired 与执行回写 last_session_id 并发时不得互覆。

    同刻两个写入者各改一个字段：旧实现里两个 update_job 都基于同一份
    过期快照整条写回，后写者必然抹掉先写者的字段。
    """
    store = CronJobStore(path=tmp_path / "cron_jobs.json")
    jobs = []
    for name in ("job-a", "job-b"):
        jobs.append(
            await store.create_job(
                name=name,
                cron_expr="0 */5 * * * * *",
                timezone="Asia/Shanghai",
                description="并发回写回归",
                targets="web",
            )
        )

    # 两种调度顺序都覆盖：先标记后回写 / 先回写后标记。
    await asyncio.gather(
        store.update_job(jobs[0].id, {"expired": True}),
        store.update_job(jobs[0].id, {"last_session_id": "sess-a"}),
    )
    await asyncio.gather(
        store.update_job(jobs[1].id, {"last_session_id": "sess-b"}),
        store.update_job(jobs[1].id, {"expired": True}),
    )

    reader = CronJobStore(path=store.path)
    for job, sid in zip(jobs, ("sess-a", "sess-b")):
        saved = await reader.get_job(job.id)
        assert saved is not None
        assert saved.expired is True
        assert saved.last_session_id == sid


async def test_update_job_error_contract(tmp_path):
    store = CronJobStore(path=tmp_path / "cron_jobs.json")
    with pytest.raises(ValueError):
        await store.update_job("", {"name": "x"})
    with pytest.raises(KeyError):
        await store.update_job("no-such-job", {"name": "x"})


async def test_create_job_writes_group_and_bot(tmp_path):
    store = CronJobStore(path=tmp_path / "cron_jobs.json")
    job = await store.create_job(
        name="群任务",
        cron_expr="0 0 9 * * ? *",
        timezone="Asia/Shanghai",
        description="提醒",
        targets="web",
        group_id="g1",
        bot_id="b1",
        user_id="u1",
    )

    saved = await CronJobStore(path=store.path).get_job(job.id)
    assert saved is not None
    assert saved.group_id == "g1"
    assert saved.bot_id == "b1"
    assert saved.user_id == "u1"


async def test_create_job_blank_identity_stays_empty(tmp_path):
    store = CronJobStore(path=tmp_path / "cron_jobs.json")
    job = await store.create_job(
        name="个人任务",
        cron_expr="0 0 9 * * ? *",
        timezone="Asia/Shanghai",
        description="提醒",
        targets="web",
    )

    assert job.group_id == ""
    assert job.bot_id == ""
    assert job.user_id == ""
    saved = await CronJobStore(path=store.path).get_job(job.id)
    assert saved is not None
    assert (saved.group_id, saved.bot_id, saved.user_id) == ("", "", "")


async def test_update_job_keeps_sticky_identity(tmp_path):
    store = CronJobStore(path=tmp_path / "cron_jobs.json")
    job = await store.create_job(
        name="身份锁定",
        cron_expr="0 0 9 * * ? *",
        timezone="Asia/Shanghai",
        description="提醒",
        targets="web",
        group_id="g1",
        bot_id="b1",
        user_id="u1",
    )
    created_at = job.created_at

    saved = await store.update_job(
        job.id,
        {
            "name": "改过名字",
            "group_id": "g2",
            "bot_id": "b2",
            "user_id": "u2",
            "job_id": "other-id",
            "created_at": 1,
        },
    )

    assert saved.id == job.id
    assert saved.name == "改过名字"
    assert saved.group_id == "g1"
    assert saved.bot_id == "b1"
    assert saved.user_id == "u1"
    assert saved.created_at == created_at


def _write_corrupt_store(path) -> str:
    broken = '{"version": 1, "jobs": ['
    path.write_text(broken, encoding="utf-8")
    return broken


async def test_create_job_refuses_to_overwrite_corrupt_store(tmp_path):
    """存储读取失败时 create 必须报错，不能把原文件覆盖成只剩新任务。"""
    path = tmp_path / "cron_jobs.json"
    broken = _write_corrupt_store(path)
    store = FileCronJobStore(path)

    with pytest.raises(CronStoreDataError):
        await store.create_job(
            name="新任务",
            cron_expr="0 0 9 * * ? *",
            timezone="Asia/Shanghai",
            description="提醒",
            targets="web",
        )

    assert path.read_text(encoding="utf-8") == broken


async def test_update_and_delete_refuse_to_wipe_corrupt_store(tmp_path):
    path = tmp_path / "cron_jobs.json"
    broken = _write_corrupt_store(path)
    store = FileCronJobStore(path)

    with pytest.raises(CronStoreDataError):
        await store.update_job("job-1", {"name": "改名"})
    with pytest.raises(CronStoreDataError):
        await store.delete_job("job-1")

    assert path.read_text(encoding="utf-8") == broken


async def test_empty_store_file_is_rejected_on_mutation(tmp_path):
    """空文件同样视为不可安全读取，变更操作不得把它当作空库继续写。"""
    path = tmp_path / "cron_jobs.json"
    path.write_text("", encoding="utf-8")
    store = FileCronJobStore(path)

    with pytest.raises(CronStoreDataError):
        await store.create_job(
            name="新任务",
            cron_expr="0 0 9 * * ? *",
            timezone="Asia/Shanghai",
            description="提醒",
            targets="web",
        )

    assert path.read_text(encoding="utf-8") == ""


async def test_create_job_keeps_existing_jobs_with_valid_store(tmp_path):
    path = tmp_path / "cron_jobs.json"
    path.write_text(json.dumps({"version": 1, "jobs": []}), encoding="utf-8")
    store = FileCronJobStore(path)

    job = await store.create_job(
        name="新任务",
        cron_expr="0 0 9 * * ? *",
        timezone="Asia/Shanghai",
        description="提醒",
        targets="web",
    )

    saved = await FileCronJobStore(path).get_job(job.id)
    assert saved is not None

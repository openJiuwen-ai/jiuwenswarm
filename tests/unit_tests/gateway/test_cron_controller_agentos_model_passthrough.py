# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AgentOS 下 Gateway 无本地模型目录时的 cron 模型名校验。

AgentOS 把对话模型放在各用户沙箱的 ``models.agentos``，Gateway 自己的
``models.defaults`` 只剩 ``${MODEL_NAME}`` 占位符且 ``.env`` 为空。网关侧仍按
自身配置校验模型名会误报 ``Unknown model ... (no models configured)``，把沙箱
已校验通过的任务挡在创建/修改环节。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from jiuwenswarm.common import config as config_mod
from jiuwenswarm.common.e2a import e2a_to_agent_request
from jiuwenswarm.common.model_errors import ModelSelectionError
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.gateway.cron.controller import CronController
from jiuwenswarm.gateway.cron.scheduler import CronSchedulerService
from jiuwenswarm.gateway.cron.store import CronJobStore


def _entry(model_name: str) -> dict:
    return {
        "model_client_config": {
            "model_name": model_name,
            "api_base": "https://example.com/v1",
            "api_key": "sk-test",
            "client_provider": "OpenAI",
        },
        "model_config_obj": {},
    }


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "MODEL_NAME",
        "MODEL_ALIAS",
        "API_BASE",
        "API_KEY",
        "MODEL_PROVIDER",
        "JIUWENSWARM_RUNTIME_PROFILE",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(
        "jiuwenswarm.common.auth.model_catalog.get_models",
        lambda *args, **kwargs: [],
    )
    # 项目绑定解析桩：create/update 不依赖 Gateway 本地项目表。
    monkeypatch.setattr(
        "jiuwenswarm.gateway.embedded.runtime.session.project_store.resolve_cron_project_binding",
        lambda raw_pid, project_dir, work_mode: SimpleNamespace(
            project_id="p1", work_mode="work", error=None
        ),
    )
    monkeypatch.setattr(
        "jiuwenswarm.gateway.embedded.runtime.session.project_store.resolve_cron_job_patch",
        lambda patch, **kwargs: None,
    )


def _patch_config(monkeypatch: pytest.MonkeyPatch, models: dict) -> None:
    raw = {"models": models}
    monkeypatch.setattr(config_mod, "get_config_raw", lambda: raw)
    monkeypatch.setattr(config_mod, "get_config", lambda *args, **kwargs: raw)


def _make_controller(tmp_path) -> tuple[CronController, CronJobStore]:
    store = CronJobStore(path=tmp_path / "cron_jobs.json")
    scheduler = SimpleNamespace(
        reload=AsyncMock(),
        project_execution_allowed=AsyncMock(return_value=True),
    )
    return CronController(store=store, scheduler=scheduler), store


def _job_params(**overrides) -> dict:
    params: dict = {
        "name": "job",
        "cron_expr": "0 0 9 * * ? *",
        "timezone": "Asia/Shanghai",
        "description": "reminder",
        "targets": "web",
    }
    params.update(overrides)
    return params


@pytest.mark.asyncio
async def test_create_accepts_name_when_gateway_has_no_models(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AgentOS：模型配置在用户侧，透传沙箱已校验的模型名。"""
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    _patch_config(monkeypatch, {"defaults": [_entry("${MODEL_NAME}")]})
    controller, store = _make_controller(tmp_path)

    job = await controller.create_job(_job_params(model_name="GLM-5.2"))

    assert job["model_name"] == "GLM-5.2"
    assert not job.get("credential_ref")
    stored = await store.get_job(job["id"])
    assert stored is not None
    assert stored.model_name == "GLM-5.2"


@pytest.mark.asyncio
async def test_update_accepts_name_when_gateway_has_no_models(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """修改任务里的模型名同样透传，不因 Gateway 无模型配置而失败。"""
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    _patch_config(monkeypatch, {"defaults": [_entry("${MODEL_NAME}")]})
    controller, store = _make_controller(tmp_path)
    job = await controller.create_job(_job_params())

    updated = await controller.update_job(job["id"], {"model_name": "GLM-5.2"})

    assert updated["model_name"] == "GLM-5.2"
    stored = await store.get_job(job["id"])
    assert stored is not None
    assert stored.model_name == "GLM-5.2"


@pytest.mark.asyncio
async def test_unknown_name_still_rejected_outside_agentos(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """非 AgentOS 部署行为不变：模型名必须能在本地配置中解析。"""
    _patch_config(monkeypatch, {"defaults": [_entry("${MODEL_NAME}")]})
    controller, _ = _make_controller(tmp_path)

    with pytest.raises(ValueError, match="Unknown model"):
        await controller.create_job(_job_params(model_name="GLM-5.2"))


@pytest.mark.asyncio
async def test_agentos_cron_pins_user_catalog_model_through_session_allocation(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.gateway_adapter.config_adapter import ConfigAdapter

    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    _patch_config(monkeypatch, {"defaults": [_entry("${MODEL_NAME}")]})
    controller, store = _make_controller(tmp_path)
    model_a = {**_entry("same-name"), "model_id": "mdl_a", "alias": "first"}
    model_b = {**_entry("same-name"), "model_id": "mdl_b", "alias": "second"}
    sandboxes = {
        "alice": {"models": {"defaults": [model_a], "agentos": [model_b]}},
        "bob": {"models": {"agentos": [{**_entry("same-name"), "model_id": "mdl_bob"}]}},
    }
    routed_requests = []

    async def send_request(env):
        request = e2a_to_agent_request(env)
        routed_requests.append(request)
        if request.req_method == ReqMethod.SESSION_CREATE:
            assert request.user_id == "alice"
            assert request.params["model_selection"]["id"] == "mdl_b"
            return SimpleNamespace(ok=True, payload={"session_id": "cron-session"})

        assert request.req_method == ReqMethod.MODELS_GET
        assert request.params["include_api_key"] is False
        with patch("jiuwenswarm.common.model_catalog.get_config", return_value=sandboxes[request.user_id]):
            response = await ConfigAdapter().handle(request)
        if response.ok:
            assert "api_key" not in response.payload["model"]["model_client_config"]
        return response

    client_type = type("AgentOSRouterClient", (), {})
    client_type.__module__ = "jiuwenswarm.extensions.agentos.routing"
    client = client_type()
    client.send_request = send_request
    controller.bind_agent_client(client)
    params = _job_params(
        user_id="alice", model_name="old-display-name",
        model_selection={"type": "model", "id": "mdl_a"},
        _agentos_project_binding_verified=True, project_id="p1",
    )

    created = await controller.create_job(params)
    assert created["model_name"] == "same-name"
    assert created["model_selection"]["id"] == "mdl_a"
    with pytest.raises(ModelSelectionError, match="unknown model_id"):
        await controller.create_job({**params, "user_id": "bob"})
    with pytest.raises(ModelSelectionError, match="unknown model_id"):
        await controller.update_job(created["id"], {"model_selection": {"type": "model", "id": "mdl_bob"}})
    assert (await store.get_job(created["id"])).model_selection["id"] == "mdl_a"

    updated = await controller.update_job(created["id"], {
        "model_name": "same-name", "model_selection": {"type": "model", "id": "mdl_b"},
    })
    assert updated["model_selection"]["id"] == "mdl_b"
    job = await store.get_job(created["id"])
    assert job.model_selection["id"] == "mdl_b"
    scheduler = object.__new__(CronSchedulerService)
    scheduler._agent_client = client
    scheduler._now_fn = lambda: 0.0
    assert await scheduler._allocate_execution_session(job, mode="agent", run_id="run") == "cron-session"
    assert [request.user_id for request in routed_requests] == ["alice", "bob", "alice", "alice", "alice"]


@pytest.mark.asyncio
async def test_cron_update_rejects_model_group_before_persisting(tmp_path):
    controller, store = _make_controller(tmp_path)
    job = await controller.create_job(_job_params())
    patch = {"model_selection": {"type": "model_group", "id": "mgp_test"}}
    with pytest.raises(ValueError, match="Scheduled tasks only support a single model"):
        await controller.update_job(job["id"], patch)
    with pytest.raises(ValueError, match="Scheduled tasks only support a single model"):
        await store.update_job(job["id"], patch, model_selection_verified=True)
    assert (await store.get_job(job["id"])).model_selection is None

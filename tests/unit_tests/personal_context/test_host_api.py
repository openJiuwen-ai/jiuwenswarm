from __future__ import annotations

import ast
import asyncio
import contextlib
import inspect
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import BinaryIO, cast
from unittest.mock import Mock

import pytest
import yaml

from openjiuwen.harness.personal_context import PersonalContext
from openjiuwen.harness.personal_context.config import PersonalContextConfig

from jiuwenswarm.common.config import get_default_models
from jiuwenswarm.server.personal_context import host_api as host_module
from jiuwenswarm.server.personal_context.host_api import PersonalContextHostAPI


HOST_API_PATH = (
    Path(__file__).parents[3]
    / "jiuwenswarm"
    / "server"
    / "personal_context"
    / "host_api.py"
)

# 未配置投影的默认策略/模型取决于「本机有没有可用默认模型」，而 get_default_models()
# 底层是 get_config()，每次都重新读盘，且在 settings 初始化前后可能解析到不同的 config.yaml。
# 所以不能用 import 期快照当期望值——那会让断言随运行环境（甚至随同一进程的不同阶段）漂移。
# 需要默认值的用例一律用下面两个 helper 把模型列表钉死。
UNCONFIGURED_PROJECTION = {
    "configured": False,
    "host_platform": sys.platform,
    "master_enabled": True,
    "collection_enabled": True,
    "agent_use_enabled": False,
    "strategy_profile": "rules",
    "max_context_size_mb": 50,
    "max_pages_per_directory": 20,
    "max_subdirectories_per_directory": 20,
    "model_index": None,
    "model_id": None,
    "fetch_services": [],
}


def _model_entry(model_name: str, *, provider: str = "OpenAI") -> dict[str, object]:
    return {
        "model_client_config": {
            "client_provider": provider,
            "api_key": "key",
            "api_base": "https://example.invalid/v1",
            "model_name": model_name,
        },
        "model_config_obj": {"temperature": 0.2},
    }


def _pin_models(
    monkeypatch: pytest.MonkeyPatch, entries: list[dict[str, object]]
) -> None:
    monkeypatch.setattr(host_module, "get_default_models", lambda _config=None: entries)


def _config(
    *,
    enabled: bool = True,
    fetching_enabled: bool = True,
    root_dir: Path | None = None,
    interval: float = 60.0,
) -> dict[str, object]:
    root = root_dir or Path.cwd()
    return {
        "collection_enabled": enabled,
        "agent_use_enabled": fetching_enabled,
        "strategy_profile": "rules",
        "fetch_services": [
            {
                "service_id": "local-notes",
                "provider": "local_files",
                "enabled": True,
                "interval_seconds": interval,
                "time_range": {"mode": "all"},
                "source": {"root_dir": str(root)},
                "credentials": {},
            }
        ],
    }


def _local_service(service_id: str, root_dir: Path) -> dict[str, object]:
    return {
        "service_id": service_id,
        "provider": "local_files",
        "enabled": True,
        "interval_seconds": 60.0,
        "max_items_per_run": None,
        "time_range": {"mode": "all"},
        "source": {"root_dir": str(root_dir)},
        "credentials": {},
    }


def _bookmark_service(service_id: str) -> dict[str, object]:
    return {
        "service_id": service_id,
        "provider": "browser_bookmarks",
        "enabled": True,
        "interval_seconds": 60.0,
        "max_items_per_run": None,
        "time_range": {"mode": "all"},
        "source": {},
        "credentials": {},
    }


def _repository_service(service_id: str, provider: str) -> dict[str, object]:
    return {
        "service_id": service_id,
        "provider": provider,
        "enabled": True,
        "interval_seconds": 60.0,
        "max_items_per_run": None,
        "time_range": {"mode": "all"},
        "source": {
            "owner": "acme",
            "repo": "demo",
            "resources": ["readme", "issues", "pull_requests", "commits", "code"],
        },
    }


def _repository_config(
    *,
    github_token: str = "github-current",
    gitcode_pat: str = "gitcode-current",
    services: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    return {
        "collection_enabled": False,
        "agent_use_enabled": False,
        "strategy_profile": "rules",
        "model_index": None,
        "provider_credentials": {
            "github": {"token": github_token},
            "gitcode": {"pat": gitcode_pat},
        },
        "fetch_services": services or [],
    }


def _config_with_services(
    services: list[dict[str, object]],
) -> dict[str, object]:
    return {
        "collection_enabled": False,
        "agent_use_enabled": False,
        "strategy_profile": "rules",
        "fetch_services": services,
    }


class _FakeStatus:
    state = "RUNNING"

    def model_dump(self, *, mode: str) -> dict[str, object]:
        assert mode == "json"
        return {"state": self.state, "configured": True}


class FakeCore:
    Config = None

    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []
        self.embedding_configurations: list[
            tuple[str | None, str | None, str | None]
        ] = []
        self.snapshot_result: object = object()
        self.snapshot_error: BaseException | None = None
        self.configured: object | None = None
        self.active = False
        self.deactivate_error: BaseException | None = None
        self.deactivate_changes_active_before_error = False
        self.set_error: BaseException | None = None
        self.append_service_error: BaseException | None = None
        self.replace_credentials_error: BaseException | None = None
        self.update_service_error: BaseException | None = None
        self.remove_service_error: BaseException | None = None
        self.activate_error: BaseException | None = None
        self.activate_started: asyncio.Event | None = None
        self.activate_release: asyncio.Event | None = None
        self.deactivate_started: asyncio.Event | None = None
        self.deactivate_release: asyncio.Event | None = None
        self.cursor_payloads: dict[str, bytes] = {}
        self.remove_cursor_error: BaseException | None = None
        self.restore_cursor_error: BaseException | None = None
        self.authorization_status_result: dict[str, object] = {
            "provider": "feishu",
            "state": "authorized",
            "verification_url": None,
            "expires_at": None,
            "error": None,
        }
        self.authorization_status_error: BaseException | None = None
        self.authorization_status_started: asyncio.Event | None = None
        self.authorization_status_release: asyncio.Event | None = None

    def _set_embedding_configuration(
        self,
        *,
        model_name: str | None,
        base_url: str | None,
        api_key: str | None,
    ) -> None:
        self.embedding_configurations.append((model_name, base_url, api_key))

    async def set_configuration(self, config: object) -> None:
        self.calls.append(("set_configuration", config))
        if self.set_error is not None:
            error = self.set_error
            self.set_error = None
            raise error
        self.configured = config

    async def activate_runtime(self) -> None:
        self.calls.append(("activate_runtime", None))
        if self.activate_started is not None:
            self.activate_started.set()
        if self.activate_release is not None:
            await self.activate_release.wait()
        if self.activate_error is not None:
            error = self.activate_error
            self.activate_error = None
            raise error
        self.active = True

    async def deactivate_runtime(self, *, timeout_seconds: float = 30.0) -> None:
        self.calls.append(("deactivate_runtime", timeout_seconds))
        if self.deactivate_started is not None:
            self.deactivate_started.set()
        if self.deactivate_release is not None:
            await self.deactivate_release.wait()
        if self.deactivate_error is not None:
            error = self.deactivate_error
            self.deactivate_error = None
            if self.deactivate_changes_active_before_error:
                self.active = False
            raise error
        self.active = False

    async def start_collection(self) -> None:
        self.calls.append(("start_collection", None))
        if self.activate_started is not None:
            self.activate_started.set()
        if self.activate_release is not None:
            await self.activate_release.wait()
        if self.activate_error is not None:
            error = self.activate_error
            self.activate_error = None
            raise error
        self.active = True

    async def stop_collection(self, *, timeout_seconds: float = 30.0) -> None:
        self.calls.append(("stop_collection", timeout_seconds))
        if self.deactivate_started is not None:
            self.deactivate_started.set()
        if self.deactivate_release is not None:
            await self.deactivate_release.wait()
        if self.deactivate_error is not None:
            error = self.deactivate_error
            self.deactivate_error = None
            if self.deactivate_changes_active_before_error:
                self.active = False
            raise error
        self.active = False

    async def start_agent_use(self) -> None:
        self.calls.append(("start_agent_use", None))

    async def stop_agent_use(self) -> None:
        self.calls.append(("stop_agent_use", None))

    async def set_fetch_service_enabled(
        self,
        service_id: str,
        enabled: bool,
    ) -> None:
        self.calls.append(("set_fetch_service_enabled", (service_id, enabled)))

    async def _append_fetch_service_config(self, service: object) -> None:
        self.calls.append(("append_fetch_service_config", service))
        assert self.configured is not None
        services = (*self.configured.fetch_services, service)
        self.configured = self.configured.model_copy(
            update={"fetch_services": services}
        )
        if self.append_service_error is not None:
            error = self.append_service_error
            self.append_service_error = None
            raise error

    async def _replace_fetch_service_credentials(
        self,
        replacements: tuple[object, ...],
    ) -> None:
        self.calls.append(("replace_fetch_service_credentials", replacements))
        assert self.configured is not None
        replacement_by_id = {item.service_id: item for item in replacements}
        self.configured = self.configured.model_copy(
            update={
                "fetch_services": tuple(
                    replacement_by_id.get(item.service_id, item)
                    for item in self.configured.fetch_services
                )
            }
        )
        if self.replace_credentials_error is not None:
            error = self.replace_credentials_error
            self.replace_credentials_error = None
            raise error

    async def _remove_fetch_service_config(self, service_id: str) -> None:
        self.calls.append(("remove_fetch_service_config", service_id))
        assert self.configured is not None
        services = tuple(
            service
            for service in self.configured.fetch_services
            if service.service_id != service_id
        )
        self.configured = self.configured.model_copy(
            update={"fetch_services": services}
        )
        if self.remove_service_error is not None:
            error = self.remove_service_error
            self.remove_service_error = None
            raise error

    async def _update_fetch_service_config(self, service: object) -> None:
        self.calls.append(("update_fetch_service_config", service))
        assert self.configured is not None
        services = tuple(
            item if item.service_id != service.service_id else service
            for item in self.configured.fetch_services
        )
        self.configured = self.configured.model_copy(
            update={"fetch_services": services}
        )
        if self.update_service_error is not None:
            error = self.update_service_error
            self.update_service_error = None
            raise error

    async def snapshot(self) -> object:
        self.calls.append(("snapshot", None))
        if self.snapshot_error is not None:
            error = self.snapshot_error
            self.snapshot_error = None
            raise error
        return self.snapshot_result

    async def authorize_provider(
        self,
        provider: str,
        *,
        reauthorize: bool = False,
    ) -> dict[str, object]:
        self.calls.append(("authorize_provider", (provider, reauthorize)))
        return {
            "provider": provider,
            "state": "authorized",
            "verification_url": None,
            "expires_at": None,
            "error": None,
        }

    async def get_authorization_status(self, provider: str) -> dict[str, object]:
        self.calls.append(("get_authorization_status", provider))
        if self.authorization_status_started is not None:
            self.authorization_status_started.set()
        if self.authorization_status_release is not None:
            await asyncio.wait_for(
                self.authorization_status_release.wait(), timeout=5.0
            )
        if self.authorization_status_error is not None:
            raise self.authorization_status_error
        return dict(self.authorization_status_result)

    async def run_fetch(
        self,
        *,
        service_id: str | None = None,
    ) -> dict[str, object]:
        self.calls.append(("run_fetch", service_id))
        return {
            "state": "accepted",
            "service_ids": [service_id or "local-notes"],
        }

    async def stop_fetch_run(self, service_id: str) -> None:
        self.calls.append(("stop_fetch_run", service_id))

    def remove_fetch_run_history(self, service_id):
        self.calls.append(("remove_fetch_run_history", service_id))
        return [{"run_id": "retained"}]

    def restore_fetch_run_history(self, service_id, records):
        self.calls.append(("restore_fetch_run_history", (service_id, records)))

    def remove_fetch_cursor(self, service_id: str) -> bytes | None:
        self.calls.append(("remove_fetch_cursor", service_id))
        if self.remove_cursor_error is not None:
            error = self.remove_cursor_error
            self.remove_cursor_error = None
            raise error
        return self.cursor_payloads.pop(service_id, None)

    def restore_fetch_cursor(
        self,
        service_id: str,
        payload: bytes | None,
    ) -> None:
        self.calls.append(("restore_fetch_cursor", (service_id, payload)))
        if self.restore_cursor_error is not None:
            error = self.restore_cursor_error
            self.restore_cursor_error = None
            raise error
        if payload is None:
            self.cursor_payloads.pop(service_id, None)
        else:
            self.cursor_payloads[service_id] = payload

    async def get_graph(
        self,
        *,
        root_id: str | None = None,
        depth: int = 3,
    ) -> dict[str, object]:
        self.calls.append(("get_graph", (root_id, depth)))
        return {"context_ready": True, "nodes": [], "edges": []}

    async def get_tree(
        self,
        *,
        root_id: str | None = None,
        depth: int = 3,
    ) -> dict[str, object]:
        self.calls.append(("get_tree", (root_id, depth)))
        return {"context_ready": True, "nodes": [], "edges": []}

    async def search_graph(self, query: str) -> dict[str, object]:
        self.calls.append(("search_graph", query))
        return {
            "results": [
                {
                    "node_id": "page:topics/personal_context.md",
                    "title": "主动上下文",
                    "path": "topics/personal_context.md",
                    "snippet": "主动上下文",
                }
            ]
        }

    async def get_graph_page(self, node_id: str) -> dict[str, object]:
        self.calls.append(("get_graph_page", node_id))
        return {
            "node_id": node_id,
            "title": "主动上下文",
            "path": "topics/personal_context.md",
            "markdown": "# 主动上下文\n",
        }

    async def get_source(self, source_id: str) -> dict[str, object]:
        self.calls.append(("get_source", source_id))
        return {"source_id": source_id, "title": "来源"}


@pytest.fixture
def fake_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[PersonalContextHostAPI, FakeCore]:
    host = PersonalContextHostAPI(home=tmp_path / "personal_context")
    fake = FakeCore()
    monkeypatch.setattr(host, "_personal_context", fake)
    return host, fake


@pytest.fixture(autouse=True)
def _isolate_host_models(monkeypatch: pytest.MonkeyPatch) -> None:
    # Model-specific tests override this fixture with their own explicit entries.
    # Host unit tests must not read a developer's credentials or provider registry.
    _pin_models(monkeypatch, [])


def test_host_module_imports_only_personal_context_from_core() -> None:
    tree = ast.parse(HOST_API_PATH.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module == "openjiuwen.harness.personal_context"
        ):
            imported.extend(alias.name for alias in node.names)
    assert imported == ["PersonalContext"]


def test_locked_core_supports_live_fetch_service_updates() -> None:
    assert inspect.iscoroutinefunction(PersonalContext._append_fetch_service_config)
    assert inspect.iscoroutinefunction(PersonalContext._remove_fetch_service_config)


def test_boolean_switches_use_isinstance_guards() -> None:
    source = HOST_API_PATH.read_text(encoding="utf-8")

    assert source.count("if not isinstance(enabled, bool):") == 4
    assert "type(enabled) is not bool" not in source


def test_authorization_cancellation_is_rethrown_after_exception_handler() -> None:
    tree = ast.parse(HOST_API_PATH.read_text(encoding="utf-8"))
    function = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "get_authorization_status"
    )

    handlers = [
        node
        for node in ast.walk(function)
        if isinstance(node, ast.ExceptHandler)
        and ast.unparse(node.type) == "asyncio.CancelledError"
    ]
    assert len(handlers) == 1
    assert not any(
        isinstance(statement, ast.Raise) and statement.exc is None
        for statement in handlers[0].body
    )


def test_constructor_does_not_read_or_write_yaml(tmp_path: Path) -> None:
    home = tmp_path / "personal_context"
    host = PersonalContextHostAPI(home=home)
    assert not home.exists()
    assert not (home / "personal_context.yaml").exists()
    assert host._config is None


@pytest.mark.asyncio
async def test_personal_context_receives_shared_retry_policy_and_current_settings(monkeypatch, tmp_path):
    from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
    from jiuwenswarm.common import model_retry

    class CompatibleCore(FakeCore):
        def __init__(self, *, home, model_factory, model_retry_factory):
            super().__init__()
            assert home == tmp_path
            assert model_factory is host_module.llm.Model
            self.retry_factory = model_retry_factory

    monkeypatch.setattr(host_module, "PersonalContext", CompatibleCore)
    retry_settings = {"enabled": True, "max_retries": 1, "transient_max_retries": 0}
    monkeypatch.setattr(model_retry, "get_config", lambda: {
        "execution_guard": {"model_anomaly_detection_rail": retry_settings},
    })
    host = PersonalContextHostAPI(home=tmp_path)
    core = host._personal_context
    assert core.retry_factory is model_retry.build_model_anomaly_detection_rail
    first = core.retry_factory()
    assert first.max_retries == 1
    assert first.transient_max_retries == 0
    retry_settings["transient_max_retries"] = 1
    second = core.retry_factory()
    assert second.transient_max_retries == 1
    assert first.transient_max_retries == 0

    context = AgentCallbackContext(agent=None, exception=RuntimeError("request timed out"))
    await second.on_model_exception(context)
    assert context.consume_retry_request() is not None
    await second.on_model_exception(context)
    assert context.consume_retry_request() is None
    await host._restore_previous(None, None, False)
    assert host._personal_context is not core
    assert host._personal_context.retry_factory is core.retry_factory
    retry_settings["enabled"] = False
    assert host._personal_context.retry_factory() is None


@pytest.mark.parametrize("settings,expected", [
    ({"enabled": True}, (2, 3)),
    ({"enabled": True, "max_retries": 4, "transient_max_retries": 5}, (4, 5)),
    ({"enabled": False}, None),
    ({"enabled": True, "max_retries": -1}, None),
])
def test_main_agent_keeps_shared_retry_configuration(settings, expected):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    rail = JiuWenSwarmDeepAdapter._build_model_anomaly_detection_rail({
        "execution_guard": {"model_anomaly_detection_rail": settings},
    })
    if expected is None:
        assert rail is None
    else:
        assert (rail.max_retries, rail.transient_max_retries) == expected


@pytest.mark.asyncio
async def test_capacity_patch_is_persistent_hot_update_during_fetch(fake_host, tmp_path):
    host, core = fake_host
    await host.configure(_config(enabled=True, root_dir=tmp_path))
    core.snapshot_result = SimpleNamespace(
        state="RUNNING", fetch_service_states={"local-notes": "RUNNING"},
        fetch_run_progress={"local-notes": {"run_state": "running"}},
    )
    root = host._home / "workspace/context"
    root.mkdir(parents=True)
    page = root / "keep.md"
    page.write_text("Keep until the next completed collection", encoding="utf-8")
    core.calls.clear()
    result = await host.patch_runtime_config({"max_context_size_mb": 10})
    assert result["max_context_size_mb"] == 10
    assert [call[0] for call in core.calls] == ["snapshot", "set_configuration"]
    assert core.configured.max_context_size_mb == 10
    stored = yaml.safe_load(host._config_path.read_text(encoding="utf-8"))
    assert stored["max_context_size_mb"] == 10
    assert host_module._prepare_stored_config(stored)[1].max_context_size_mb == 10
    assert page.read_text(encoding="utf-8") == "Keep until the next completed collection"


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [9, 10001, 10.5, "50", True, None])
async def test_invalid_capacity_patch_preserves_yaml_and_runtime(fake_host, tmp_path, value):
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    original = host._config_path.read_bytes()
    core.calls.clear()
    with pytest.raises(PersonalContext.Error):
        await host.patch_runtime_config({"max_context_size_mb": value})
    assert core.calls == []
    assert host._config_path.read_bytes() == original


@pytest.mark.asyncio
async def test_capacity_hot_update_rolls_back_on_yaml_failure(fake_host, tmp_path, monkeypatch):
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    original = host._config_path.read_bytes()
    def fail_replace(*_args):
        raise OSError("simulated replace failure")
    monkeypatch.setattr(host_module, "_replace_yaml", fail_replace)
    with pytest.raises(PersonalContext.Error):
        await host.patch_runtime_config({"max_context_size_mb": 10})
    assert core.configured.max_context_size_mb == 50
    assert host._config.max_context_size_mb == 50
    assert host._config_path.read_bytes() == original


@pytest.mark.parametrize(
    ("global_config", "expected"),
    [
        ({}, (None, None, None)),
        ({"embed": {"embed_model": "model"}}, (None, None, None)),
        (
            {
                "embed": {
                    "embed_model": " embedding-model ",
                    "embed_base_url": " https://embedding.invalid/v1/embeddings ",
                    "embed_api_key": " top-secret ",
                }
            },
            (
                "embedding-model",
                "https://embedding.invalid/v1/embeddings",
                "top-secret",
            ),
        ),
        (
            {
                "embed": {
                    "embed_model": "legacy-model",
                    "embed_api_base": "https://legacy.invalid/embeddings",
                    "embed_api_key": "legacy-secret",
                }
            },
            ("legacy-model", "https://legacy.invalid/embeddings", "legacy-secret"),
        ),
    ],
)
def test_global_embedding_values_require_one_complete_existing_configuration(
    monkeypatch: pytest.MonkeyPatch,
    global_config: dict[str, object],
    expected: tuple[str | None, str | None, str | None],
) -> None:
    monkeypatch.setattr(host_module, "get_config", lambda: deepcopy(global_config))
    assert host_module._global_embedding_values() == expected


@pytest.mark.asyncio
async def test_host_refreshes_global_embedding_before_activation_without_persisting_it(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host
    values = {
        "embed_model": "embedding-model",
        "embed_base_url": "https://embedding.invalid/v1/embeddings",
        "embed_api_key": "top-secret",
    }
    monkeypatch.setattr(host_module, "get_config", lambda: {"embed": deepcopy(values)})

    await host.configure(_config(enabled=True))

    assert core.embedding_configurations == [
        ("embedding-model", "https://embedding.invalid/v1/embeddings", "top-secret")
    ]
    serialized = host._config_path.read_text(encoding="utf-8")
    core.snapshot_result = _FakeStatus()
    overview = await host.get_overview()
    assert "top-secret" not in serialized
    assert "embedding.invalid" not in serialized
    assert "top-secret" not in str(overview)
    assert "embedding.invalid" not in str(overview)

    await host.stop(timeout_seconds=1)
    values.update(
        {
            "embed_model": "new-model",
            "embed_base_url": "https://new.invalid/embeddings",
            "embed_api_key": "new-secret",
        }
    )
    await host.start()
    assert core.embedding_configurations[-1] == (
        "new-model",
        "https://new.invalid/embeddings",
        "new-secret",
    )


@pytest.mark.asyncio
async def test_start_without_yaml_persists_collection_without_agent_use(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host
    await host.start()
    saved = yaml.safe_load(host._config_path.read_text(encoding="utf-8"))
    assert saved["master_enabled"] is True
    assert saved["collection_enabled"] is True
    assert saved["agent_use_enabled"] is False
    assert core.active is True
    assert await host.is_runtime_enabled() is False
    assert [name for name, _value in core.calls] == ["set_configuration", "activate_runtime"]

    restarted = PersonalContextHostAPI(home=host._home)
    restored_core = FakeCore()
    monkeypatch.setattr(restarted, "_personal_context", restored_core)
    await restarted.start()
    assert await restarted.get_runtime_config() == await host.get_runtime_config()
    assert restored_core.active is True
    assert await restarted.is_runtime_enabled() is False


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_field", ["enabled", "fetching_enabled"])
async def test_start_rejects_yaml_with_legacy_global_switch(
    tmp_path: Path,
    legacy_field: str,
) -> None:
    home = tmp_path / "personal_context"
    home.mkdir()
    raw = _config(enabled=False, root_dir=tmp_path)
    raw[legacy_field] = False
    (home / "personal_context.yaml").write_text(
        yaml.safe_dump(raw, sort_keys=False),
        encoding="utf-8",
    )
    host = PersonalContextHostAPI(home=home)

    with pytest.raises(PersonalContext.Error):
        await host.start()

    assert host._config is None
    assert host._stored_config is None


@pytest.mark.asyncio
@pytest.mark.parametrize("collection_enabled", [False, True])
@pytest.mark.parametrize("agent_use_enabled", [False, True])
async def test_agent_use_projection_reads_loaded_configuration(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    collection_enabled: bool,
    agent_use_enabled: bool,
) -> None:
    host, _core = fake_host

    assert await host.is_runtime_enabled() is False

    await host.configure(_config(
        enabled=collection_enabled, fetching_enabled=agent_use_enabled, root_dir=tmp_path
    ))

    assert await host.is_runtime_enabled() is agent_use_enabled
    saved = host._config_path.read_bytes()
    restarted = PersonalContextHostAPI(home=host._home)
    restored_core = FakeCore()
    monkeypatch.setattr(restarted, "_personal_context", restored_core)
    await restarted.start()
    assert await restarted.get_runtime_config() == await host.get_runtime_config()
    assert await restarted.is_runtime_enabled() is agent_use_enabled
    assert restored_core.active is collection_enabled
    assert host._config_path.read_bytes() == saved


@pytest.mark.asyncio
@pytest.mark.parametrize("host_platform", ["win32", "linux", "darwin"])
async def test_host_platform_is_read_only_metadata_in_configuration_responses(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    host_platform: str,
) -> None:
    host, _core = fake_host
    monkeypatch.setattr(host_module, "sys", SimpleNamespace(platform=host_platform), raising=False)
    _pin_models(monkeypatch, [_model_entry("model-a")])
    _core.snapshot_result = _FakeStatus()

    assert (await host.get_runtime_config())["host_platform"] == host_platform
    assert not host._home.exists()
    assert (await host.set_collection_enabled(False))["host_platform"] == host_platform
    assert host._config_path.is_file()

    await host.configure(_config(enabled=False, fetching_enabled=False, root_dir=tmp_path))
    responses = [
        await host.get_runtime_config(),
        (await host.get_overview())["config"],
        await host.patch_runtime_config({"strategy_profile": "rules"}),
        await host.select_model(0),
        await host.set_master_enabled(True),
        await host.set_agent_use_enabled(False),
        await host.set_collection_enabled(False),
    ]
    assert all(response["host_platform"] == host_platform for response in responses)
    assert "host_platform" not in host._stored_config
    saved = host._config_path.read_bytes()
    assert "host_platform" not in yaml.safe_load(saved)
    with pytest.raises(PersonalContext.Error):
        await host.patch_runtime_config({"host_platform": "win32"})
    assert host._config_path.read_bytes() == saved


@pytest.mark.asyncio
async def test_unconfigured_projection_is_read_only_and_explicit_stop_is_persisted(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 钉死「一个可用模型都没有」，断言才是确定的：此时策略必须回落 rules、模型置空。
    _pin_models(monkeypatch, [])
    host, core = fake_host

    assert await host.get_runtime_config() == UNCONFIGURED_PROJECTION
    assert not host._home.exists()
    assert core.calls == []

    stopped = await host.set_collection_enabled(False)
    assert stopped["master_enabled"] is True
    assert stopped["collection_enabled"] is False
    assert stopped["agent_use_enabled"] is False
    assert yaml.safe_load(host._config_path.read_text(encoding="utf-8"))["collection_enabled"] is False
    await host.start()
    assert core.active is False
    saved = host._config_path.read_bytes()
    restarted = PersonalContextHostAPI(home=host._home)
    restored_core = FakeCore()
    monkeypatch.setattr(restarted, "_personal_context", restored_core)
    await restarted.start()
    assert await restarted.get_runtime_config() == stopped
    assert restored_core.active is False
    assert await restarted.is_runtime_enabled() is False
    assert host._config_path.read_bytes() == saved
    core.calls.clear()

    started = await host.set_collection_enabled(True)

    assert started["collection_enabled"] is True
    assert started["agent_use_enabled"] is False
    assert started["strategy_profile"] == "rules"
    assert started["max_pages_per_directory"] == 20
    assert started["max_subdirectories_per_directory"] == 20
    assert started["model_index"] is None
    assert started["model_id"] is None
    assert started["fetch_services"] == []
    assert host._config_path.is_file()
    assert [name for name, _value in core.calls] == ["start_collection"]
    assert core.active is True

    for enabled in (False, True):
        fresh = PersonalContextHostAPI(home=host._home / str(enabled))
        fresh_core = FakeCore()
        monkeypatch.setattr(fresh, "_personal_context", fresh_core)
        first = await fresh.set_master_enabled(enabled)
        assert first["master_enabled"] is enabled
        assert first["collection_enabled"] is enabled
        assert first["agent_use_enabled"] is False
        await fresh.start()
        assert await fresh.is_runtime_enabled() is False
        assert fresh_core.active is enabled
        saved = fresh._config_path.read_bytes()
        reloaded = PersonalContextHostAPI(home=fresh._home)
        reloaded_core = FakeCore()
        monkeypatch.setattr(reloaded, "_personal_context", reloaded_core)
        await reloaded.start()
        assert await reloaded.get_runtime_config() == first
        assert reloaded_core.active is enabled
        assert await reloaded.is_runtime_enabled() is False
        assert fresh._config_path.read_bytes() == saved
        subsequent = await reloaded.set_master_enabled(True)
        assert subsequent["agent_use_enabled"] is True


@pytest.mark.asyncio
async def test_unconfigured_projection_defaults_to_first_usable_model(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """有可用模型时，未配置投影默认走智能体并指向首个可用模型。"""

    _pin_models(
        monkeypatch,
        [_model_entry("model-a"), _model_entry("model-b")],
    )
    host, _core = fake_host

    projection = await host.get_runtime_config()

    assert projection["strategy_profile"] == "agent"
    assert projection["model_index"] == 0
    assert projection["model_id"] == "openai:model-a"

    # 不可用条目（model_name 为空）必须被跳过，不能当默认值落到坏条目上。
    _pin_models(
        monkeypatch,
        [_model_entry(""), _model_entry("model-b")],
    )

    fallback = await host.get_runtime_config()

    assert fallback["strategy_profile"] == "agent"
    assert fallback["model_index"] == 1
    assert fallback["model_id"] == "openai:model-b"


@pytest.mark.asyncio
async def test_directory_capacity_is_persisted_and_projected_but_not_runtime_patchable(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, _core = fake_host
    config = _config(root_dir=tmp_path)
    config.update(
        max_pages_per_directory=7,
        max_subdirectories_per_directory=9,
    )

    await host.configure(config)

    projected = await host.get_runtime_config()
    assert projected["max_pages_per_directory"] == 7
    assert projected["max_subdirectories_per_directory"] == 9
    persisted = yaml.safe_load(host._config_path.read_text(encoding="utf-8"))
    assert persisted["max_pages_per_directory"] == 7
    assert persisted["max_subdirectories_per_directory"] == 9

    with pytest.raises(PersonalContext.Error):
        await host.patch_runtime_config({"max_pages_per_directory": 8})

    assert await host.get_runtime_config() == projected


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_attribute", ["set_error", "activate_error"])
async def test_first_start_core_failure_rolls_back_to_unconfigured(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    failure_attribute: str,
) -> None:
    host, core = fake_host
    setattr(core, failure_attribute, RuntimeError("first start failed"))

    with pytest.raises(PersonalContext.Error):
        await host.start()

    expected_calls = ["set_configuration", "deactivate_runtime"]
    if failure_attribute == "activate_error":
        expected_calls = [
            "set_configuration",
            "activate_runtime",
            "deactivate_runtime",
        ]
    assert [name for name, _value in core.calls] == expected_calls
    assert host._config is None
    assert host._stored_config is None
    assert not host._config_path.exists()
    assert not core.active
    assert list(host._home.glob(".*.tmp")) == []


@pytest.mark.asyncio
async def test_first_start_cancellation_rolls_back_to_unconfigured(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
) -> None:
    host, core = fake_host
    core.activate_started = asyncio.Event()
    core.activate_release = asyncio.Event()

    task = asyncio.create_task(host.start())
    await asyncio.sleep(0)
    if task.done():
        await task
        pytest.fail("first start completed before Core activation was observed")
    await asyncio.wait_for(core.activate_started.wait(), timeout=1.0)
    task.cancel()
    core.activate_release.set()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert task.cancelled()
    assert host._config is None
    assert host._stored_config is None
    assert not host._config_path.exists()
    assert not core.active
    assert list(host._home.glob(".*.tmp")) == []


@pytest.mark.asyncio
async def test_first_start_replace_failure_stops_core_and_removes_temporary_file(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host

    def fail_replace(_temporary: Path, _path: Path) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(host_module, "_replace_yaml", fail_replace)

    with pytest.raises(PersonalContext.Error):
        await host.start()

    assert [name for name, _value in core.calls] == [
        "set_configuration",
        "activate_runtime",
        "deactivate_runtime",
    ]
    assert not core.active
    assert host._config is None
    assert host._stored_config is None
    assert not host._config_path.exists()
    assert list(host._home.glob(".*.tmp")) == []


@pytest.mark.asyncio
async def test_first_start_replace_and_rollback_stop_failure_keeps_core_reference(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host
    core.deactivate_error = RuntimeError("sensitive rollback stop failure")

    def fail_replace(_temporary: Path, _path: Path) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(host_module, "_replace_yaml", fail_replace)

    with pytest.raises(PersonalContext.Error) as caught:
        await host.set_collection_enabled(True)

    assert caught.value.status.name == "CONTEXT_PROACTIVE_STATE_INVALID"
    assert "previous configuration could not be restored" in str(caught.value)
    assert "sensitive rollback stop failure" not in str(caught.value)
    assert [name for name, _value in core.calls] == [
        "set_configuration",
        "activate_runtime",
        "deactivate_runtime",
    ]
    assert host._personal_context is core
    assert core.active is True
    assert host._config is None
    assert host._stored_config is None
    assert not host._config_path.exists()
    assert list(host._home.glob(".*.tmp")) == []


@pytest.mark.asyncio
async def test_configure_writes_yaml_and_starts_enabled_core(
    fake_host: tuple[PersonalContextHostAPI, FakeCore], tmp_path: Path
) -> None:
    host, core = fake_host
    await host.configure(_config(root_dir=tmp_path))
    assert (host._home / "personal_context.yaml").is_file()
    saved = yaml.safe_load(
        (host._home / "personal_context.yaml").read_text(encoding="utf-8")
    )
    assert saved["collection_enabled"] is True
    assert [name for name, _ in core.calls] == ["set_configuration", "activate_runtime"]


@pytest.mark.asyncio
async def test_authorize_provider_delegates_to_configured_core(
    fake_host: tuple[PersonalContextHostAPI, FakeCore], tmp_path: Path
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    core.calls.clear()

    result = await host.authorize_provider("feishu", reauthorize=True)

    assert result["state"] == "authorized"
    assert core.calls == [("authorize_provider", ("feishu", True))]


@pytest.mark.asyncio
async def test_authorize_provider_rejects_non_boolean_reauthorize_before_core_call(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
) -> None:
    host, core = fake_host

    with pytest.raises(PersonalContext.Error, match="reauthorize must be a boolean"):
        await host.authorize_provider(  # type: ignore[arg-type]
            "feishu",
            reauthorize=1,
        )

    assert core.calls == []


@pytest.mark.asyncio
async def test_get_authorization_status_delegates_full_result_to_configured_core(
    fake_host: tuple[PersonalContextHostAPI, FakeCore], tmp_path: Path
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    core.calls.clear()

    result = await host.get_authorization_status("feishu")

    assert result == {
        "provider": "feishu",
        "state": "authorized",
        "verification_url": None,
        "expires_at": None,
        "error": None,
    }
    assert core.calls == [("get_authorization_status", "feishu")]


@pytest.mark.asyncio
async def test_get_authorization_status_rejects_unconfigured_host_without_core_call(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
) -> None:
    host, core = fake_host

    with pytest.raises(PersonalContext.Error) as caught:
        await host.get_authorization_status("feishu")

    assert caught.value.status.name == "CONTEXT_PROACTIVE_CONFIG_INVALID"
    assert core.calls == []


@pytest.mark.asyncio
async def test_get_authorization_status_safely_converts_core_failure(
    fake_host: tuple[PersonalContextHostAPI, FakeCore], tmp_path: Path
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    core.calls.clear()
    core.authorization_status_error = RuntimeError(
        "token=top-secret https://example.invalid/auth?device_code=device-secret C:/private/user"
    )

    with pytest.raises(PersonalContext.Error) as caught:
        await host.get_authorization_status("feishu")

    assert caught.value.status.name == "CONTEXT_PROACTIVE_STATE_INVALID"
    serialized = str(caught.value)
    for secret in ("top-secret", "device-secret", "example.invalid", "C:/private/user"):
        assert secret not in serialized
    assert core.calls == [("get_authorization_status", "feishu")]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["feishu", "github", "gitcode"])
async def test_slow_authorization_status_does_not_block_switches_or_source_creation(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    host, core = fake_host
    await host.configure(_repository_config())
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_validate(_provider: str, _secret: str) -> dict[str, str]:
        started.set()
        await release.wait()
        return {"login": "account", "display_name": "Account"}

    monkeypatch.setattr(host_module, "_validate_repository_pat", slow_validate)
    core.authorization_status_started = started
    core.authorization_status_release = release
    query = asyncio.create_task(host.get_authorization_status(provider))
    try:
        await asyncio.wait_for(started.wait(), timeout=1.0)
        await asyncio.wait_for(host.get_runtime_config(), timeout=0.1)
        await asyncio.wait_for(host.set_master_enabled(True), timeout=0.1)
        await asyncio.wait_for(host.create_fetch_service(_local_service("new-source", tmp_path)), timeout=0.1)
        await asyncio.wait_for(host.set_master_enabled(False), timeout=0.1)
        await asyncio.wait_for(host.set_master_enabled(True), timeout=0.1)
        assert not query.done()
        release.set()
        assert (await asyncio.wait_for(query, timeout=1.0))["state"] == "authorized"
    finally:
        release.set()
        await asyncio.gather(query, return_exceptions=True)


@pytest.mark.asyncio
async def test_get_authorization_status_uses_operation_lock_and_propagates_cancellation(
    fake_host: tuple[PersonalContextHostAPI, FakeCore], tmp_path: Path
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    core.calls.clear()

    await host._operation_lock.acquire()
    blocked = asyncio.create_task(host.get_authorization_status("feishu"))
    try:
        await asyncio.sleep(0)
        assert core.calls == []
    finally:
        host._operation_lock.release()
    assert (await asyncio.wait_for(blocked, timeout=1.0))["state"] == "authorized"

    core.calls.clear()
    core.authorization_status_started = asyncio.Event()
    core.authorization_status_release = asyncio.Event()
    cancelled = asyncio.create_task(host.get_authorization_status("feishu"))
    try:
        await asyncio.wait_for(core.authorization_status_started.wait(), timeout=1.0)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(cancelled, timeout=1.0)
    finally:
        core.authorization_status_release.set()
        if not cancelled.done():
            cancelled.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(cancelled, timeout=1.0)
    assert cancelled.cancelled()
    await asyncio.wait_for(host._operation_lock.acquire(), timeout=1.0)
    host._operation_lock.release()


@pytest.mark.asyncio
async def test_get_graph_delegates_to_core(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
) -> None:
    host, core = fake_host

    result = await host.get_graph(root_id="page:topics/description.md", depth=1)

    assert result == {"context_ready": True, "nodes": [], "edges": []}
    assert core.calls == [("get_graph", ("page:topics/description.md", 1))]


@pytest.mark.asyncio
async def test_get_tree_delegates_to_core(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
) -> None:
    host, core = fake_host

    result = await host.get_tree(root_id=None, depth=3)

    assert result == {"context_ready": True, "nodes": [], "edges": []}
    assert core.calls == [("get_tree", (None, 3))]


@pytest.mark.asyncio
async def test_search_graph_delegates_to_core(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
) -> None:
    host, core = fake_host

    result = await host.search_graph("主动上下文")

    assert result["results"][0]["node_id"] == "page:topics/personal_context.md"
    assert core.calls == [("search_graph", "主动上下文")]


@pytest.mark.asyncio
async def test_get_graph_page_delegates_to_core(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
) -> None:
    host, core = fake_host

    result = await host.get_graph_page("page:topics/personal_context.md")

    assert result["markdown"] == "# 主动上下文\n"
    assert core.calls == [("get_graph_page", "page:topics/personal_context.md")]


@pytest.mark.asyncio
async def test_get_source_delegates_to_core(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
) -> None:
    host, core = fake_host

    result = await host.get_source("src_abc")

    assert result["source_id"] == "src_abc"
    assert core.calls == [("get_source", "src_abc")]


@pytest.mark.asyncio
async def test_configure_same_semantics_only_replaces_yaml(
    fake_host: tuple[PersonalContextHostAPI, FakeCore], tmp_path: Path
) -> None:
    host, core = fake_host
    config = _config(root_dir=tmp_path)
    await host.configure(config)
    core.snapshot_result = _FakeStatus()
    core.calls.clear()
    await host.configure(config)
    assert [name for name, _ in core.calls] == ["snapshot"]


@pytest.mark.asyncio
async def test_configure_changed_semantics_stops_sets_and_restarts(
    fake_host: tuple[PersonalContextHostAPI, FakeCore], tmp_path: Path
) -> None:
    host, core = fake_host
    await host.configure(_config(root_dir=tmp_path, interval=60.0))
    core.calls.clear()
    await host.configure(_config(root_dir=tmp_path, interval=120.0))
    assert [name for name, _ in core.calls] == [
        "snapshot",
        "deactivate_runtime",
        "set_configuration",
        "activate_runtime",
    ]


@pytest.mark.asyncio
async def test_disabled_configuration_does_not_activate_or_delete_context(
    fake_host: tuple[PersonalContextHostAPI, FakeCore], tmp_path: Path
) -> None:
    host, core = fake_host
    context = host._home / "workspace" / "context"
    context.mkdir(parents=True)
    description = context / "description.md"
    description.write_text("keep", encoding="utf-8")
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    assert description.read_text(encoding="utf-8") == "keep"
    assert [name for name, _ in core.calls] == ["set_configuration"]


@pytest.mark.asyncio
async def test_start_loads_existing_yaml_only_once(tmp_path: Path) -> None:
    home = tmp_path / "personal_context"
    home.mkdir()
    config = _config(enabled=False, root_dir=tmp_path)
    (home / "personal_context.yaml").write_text(
        yaml.safe_dump(config, sort_keys=False), encoding="utf-8"
    )
    host = PersonalContextHostAPI(home=home)
    await host.start()
    assert host._config is not None
    (home / "personal_context.yaml").write_text(
        "not: a PersonalContext config", encoding="utf-8"
    )
    await host.start()
    assert host._config is not None


@pytest.mark.asyncio
async def test_get_status_does_not_wait_for_operation_lock(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
) -> None:
    host, core = fake_host
    core.snapshot_result = "status"
    await host._operation_lock.acquire()
    try:
        assert await asyncio.wait_for(host.get_status(), timeout=0.1) == "status"
    finally:
        host._operation_lock.release()


@pytest.mark.asyncio
async def test_get_overview_omits_provider_and_service_credentials(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    config = _config(enabled=False, root_dir=tmp_path)
    service = cast(list[dict[str, object]], config["fetch_services"])[0]
    service["provider"] = "github"
    service["source"] = {
        "owner": "openjiuwen",
        "repo": "agent-core",
        "resources": ["readme", "issues", "pull_requests", "commits", "code"],
    }
    service["credentials"] = {"token": "plain-token"}
    config["provider_credentials"] = {
        "github": {"token": "current-token"},
        "gitcode": {"pat": "current-pat"},
    }
    core.snapshot_result = _FakeStatus()

    await host.configure(config)
    overview = await host.get_overview()

    assert overview["configured"] is True
    assert "provider_credentials" not in overview["config"]
    assert "credentials" not in overview["config"]["fetch_services"][0]
    assert overview["status"] == {"state": "RUNNING", "configured": True}
    saved = yaml.safe_load(host._config_path.read_text(encoding="utf-8"))
    assert saved["provider_credentials"]["github"]["token"] == "current-token"
    assert saved["fetch_services"][0]["credentials"]["token"] == "plain-token"
    assert core.configured.fetch_services[0].credentials == {"token": "plain-token"}
    assert not hasattr(core.configured, "provider_credentials")


@pytest.mark.parametrize(
    "provider_credentials",
    [
        {"github": {"token": ""}},
        {"gitcode": {"pat": ""}},
        {"github": {"pat": "wrong-field"}},
        {"gitcode": {"token": "wrong-field"}},
        {"github": {"token": "ok", "extra": "no"}},
        {"unknown": {"token": "no"}},
        {"github": "not-an-object"},
    ],
)
def test_provider_credentials_reject_invalid_closed_shapes(
    provider_credentials: object,
) -> None:
    config = _repository_config()
    config["provider_credentials"] = provider_credentials

    with pytest.raises(PersonalContext.Error):
        host_module._prepare_stored_config(config)


@pytest.mark.asyncio
async def test_all_public_configuration_projections_are_deep_and_credential_free(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, _core = fake_host
    github = _repository_service("github-old", "github")
    github["credentials"] = {"token": "github-snapshot"}
    await host.configure(_repository_config(services=[github]))

    runtime = await host.get_runtime_config()
    listed = await host.list_fetch_services()
    patched_runtime = await host.patch_runtime_config({"strategy_profile": "rules"})
    created = await host.create_fetch_service(_bookmark_service("bookmarks"))
    patched_service = await host.patch_fetch_service(
        "bookmarks", {"interval_seconds": 120.0}
    )

    for projection in (runtime, patched_runtime):
        assert "provider_credentials" not in projection
        assert all(
            "credentials" not in service for service in projection["fetch_services"]
        )
    assert all("credentials" not in service for service in listed)
    assert "credentials" not in created
    assert "credentials" not in patched_service
    runtime["fetch_services"][0]["source"]["owner"] = "mutated"
    reread = await host.get_runtime_config()
    reread_github = next(
        service
        for service in reread["fetch_services"]
        if service["service_id"] == "github-old"
    )
    assert reread_github["source"]["owner"] == "acme"
    assert (
        host._stored_config["provider_credentials"]["github"]["token"]
        == "github-current"
    )
    stored_github = next(
        service
        for service in host._stored_config["fetch_services"]
        if service["service_id"] == "github-old"
    )
    assert stored_github["credentials"]["token"] == "github-snapshot"


@pytest.mark.asyncio
@pytest.mark.parametrize("include_current", [False, True])
async def test_start_loads_existing_repository_snapshots_without_network_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    include_current: bool,
) -> None:
    home = tmp_path / "personal_context"
    home.mkdir()
    service = _repository_service("github-old", "github")
    service["credentials"] = {"token": "old-service-token"}
    config = _repository_config(services=[service])
    if not include_current:
        config["provider_credentials"] = {}
    (home / "personal_context.yaml").write_text(
        yaml.safe_dump(config, sort_keys=False),
        encoding="utf-8",
    )
    host = PersonalContextHostAPI(home=home)
    core = FakeCore()
    monkeypatch.setattr(host, "_personal_context", core)

    async def unexpected_validation(_provider: str, _secret: str) -> dict[str, str]:
        raise AssertionError("startup must not validate repository PATs")

    monkeypatch.setattr(
        host_module, "_validate_repository_pat", unexpected_validation, raising=False
    )

    await host.start()

    assert core.configured.fetch_services[0].credentials == {
        "token": "old-service-token"
    }
    assert host._stored_config["fetch_services"][0]["credentials"] == {
        "token": "old-service-token"
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "secret", "url", "payload"),
    [
        (
            "github",
            "github-canary",
            "https://api.github.com/user",
            {"login": "octocat", "name": "Octo Cat", "ignored": "secret"},
        ),
        (
            "gitcode",
            "gitcode-canary",
            "https://api.gitcode.com/api/v5/user",
            {"login": "gitcoder", "name": "Git Coder", "ignored": "secret"},
        ),
    ],
)
async def test_repository_pat_validation_uses_fixed_endpoint_and_bearer(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    secret: str,
    url: str,
    payload: dict[str, object],
) -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    class Response:
        status_code = 200
        headers = {"Content-Length": "128", "Content-Type": "application/json"}
        content = b"{}"

        def json(self) -> dict[str, object]:
            return dict(payload)

    class Client:
        def __init__(self, *, timeout: object, follow_redirects: bool) -> None:
            assert timeout is not None
            assert follow_redirects is False

        async def __aenter__(self) -> "Client":
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def get(self, request_url: str, *, headers: dict[str, str]) -> Response:
            calls.append((request_url, dict(headers)))
            return Response()

    monkeypatch.setattr(host_module.httpx, "AsyncClient", Client)

    account = await host_module._validate_repository_pat(provider, secret)

    assert account == {"login": payload["login"], "display_name": payload["name"]}
    assert calls == [
        (url, {"Accept": "application/json", "Authorization": f"Bearer {secret}"})
    ]


@pytest.mark.asyncio
async def test_repository_pat_first_authorization_creates_minimal_stopped_configuration(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host
    validations: list[tuple[str, str]] = []

    async def validate(provider: str, secret: str) -> dict[str, str]:
        validations.append((provider, secret))
        return {"login": "account", "display_name": "Account"}

    monkeypatch.setattr(
        host_module, "_validate_repository_pat", validate, raising=False
    )
    # 首次授权会落一份最小未启用配置，其默认策略/模型同样取决于模型列表——钉死才确定。
    _pin_models(monkeypatch, [])

    result = await host.authorize_provider(
        "github", credentials={"token": "first-token"}
    )

    assert result == {
        "provider": "github",
        "state": "authorized",
        "account": {"login": "account", "display_name": "Account"},
        "verification_url": None,
        "expires_at": None,
        "error": None,
    }
    assert validations == [("github", "first-token")]
    assert [name for name, _value in core.calls] == ["set_configuration"]
    saved = yaml.safe_load(host._config_path.read_text(encoding="utf-8"))
    expected = {
        "master_enabled": False,
        "collection_enabled": False,
        "agent_use_enabled": False,
        "strategy_profile": "rules",
        "max_pages_per_directory": 20,
        "max_subdirectories_per_directory": 20,
        "fetch_services": [],
        "model_index": None,
        "model_id": None,
        "provider_credentials": {"github": {"token": "first-token"}},
    }
    # The host serializes the defaults declared by the installed SDK.
    if "max_context_size_mb" in PersonalContextConfig.model_fields:
        expected["max_context_size_mb"] = 50
    if "vision_mode" in PersonalContextConfig.model_fields:
        expected.update({
            "vision_mode": "auto",
            "native_image_support": False,
            "vision_model_config": None,
            "vision_model_client": None,
            "vision_model_request": None,
        })
    assert saved == expected
    assert "provider_credentials" not in await host.get_runtime_config()


@pytest.mark.asyncio
async def test_repository_pat_replacement_without_reauthorize_only_changes_future_snapshots(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host

    async def validate(provider: str, secret: str) -> dict[str, str]:
        return {"login": f"{provider}-{secret}", "display_name": "Account"}

    monkeypatch.setattr(
        host_module, "_validate_repository_pat", validate, raising=False
    )
    await host.authorize_provider("github", credentials={"token": "old-token"})
    old_public = await host.create_fetch_service(
        _repository_service("github-old", "github")
    )
    old_snapshot = host._stored_config["fetch_services"][0]["credentials"]["token"]
    core.calls.clear()

    await host.authorize_provider("github", credentials={"token": "new-token"})

    assert core.calls == []
    assert old_public.get("credentials") is None
    assert (
        host._stored_config["fetch_services"][0]["credentials"]["token"]
        == old_snapshot
        == "old-token"
    )
    new_public = await host.create_fetch_service(
        _repository_service("github-new", "github")
    )
    snapshots = {
        service["service_id"]: service["credentials"]["token"]
        for service in host._stored_config["fetch_services"]
    }
    assert snapshots == {"github-new": "new-token", "github-old": "old-token"}
    assert "credentials" not in new_public


@pytest.mark.asyncio
async def test_repository_reauthorization_updates_all_matching_services_only(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host

    async def validate(_provider: str, _secret: str) -> dict[str, str]:
        return {"login": "account", "display_name": "Account"}

    monkeypatch.setattr(
        host_module,
        "_validate_repository_pat",
        validate,
        raising=False,
    )
    await host.authorize_provider("github", credentials={"token": "old-github"})
    await host.authorize_provider("gitcode", credentials={"pat": "old-gitcode"})
    await host.create_fetch_service(_repository_service("github-one", "github"))
    await host.create_fetch_service(_repository_service("github-two", "github"))
    await host.create_fetch_service(_repository_service("gitcode-one", "gitcode"))
    core.calls.clear()

    result = await host.authorize_provider(
        "github",
        credentials={"token": "new-github"},
        reauthorize=True,
    )

    snapshots = {
        item["service_id"]: item["credentials"]
        for item in host._stored_config["fetch_services"]
    }
    assert snapshots == {
        "github-one": {"token": "new-github"},
        "github-two": {"token": "new-github"},
        "gitcode-one": {"pat": "old-gitcode"},
    }
    assert host._stored_config["provider_credentials"] == {
        "github": {"token": "new-github"},
        "gitcode": {"pat": "old-gitcode"},
    }
    assert [name for name, _value in core.calls] == [
        "replace_fetch_service_credentials"
    ]
    assert result["state"] == "authorized"
    assert "new-github" not in repr(result)


@pytest.mark.asyncio
async def test_repository_reauthorization_without_matching_service_skips_core_update(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host

    async def validate(_provider: str, _secret: str) -> dict[str, str]:
        return {"login": "account", "display_name": "Account"}

    monkeypatch.setattr(
        host_module,
        "_validate_repository_pat",
        validate,
        raising=False,
    )

    await host.authorize_provider(
        "github",
        credentials={"token": "old-token"},
    )
    core.calls.clear()

    result = await host.authorize_provider(
        "github",
        credentials={"token": "new-token"},
        reauthorize=True,
    )

    assert result["state"] == "authorized"
    assert core.calls == []
    assert host._stored_config["fetch_services"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("injected", "expected_error"),
    [
        (RuntimeError("candidate replace failed"), PersonalContext.Error),
        (asyncio.CancelledError(), asyncio.CancelledError),
    ],
)
async def test_repository_reauthorization_core_failure_restores_every_layer(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
    injected: BaseException,
    expected_error: type[BaseException],
) -> None:
    host, core = fake_host

    async def validate(_provider: str, _secret: str) -> dict[str, str]:
        return {"login": "account", "display_name": "Account"}

    monkeypatch.setattr(
        host_module,
        "_validate_repository_pat",
        validate,
        raising=False,
    )
    await host.authorize_provider("github", credentials={"token": "old-token"})
    await host.create_fetch_service(_repository_service("github-one", "github"))
    old_yaml = host._config_path.read_bytes()
    old_stored = deepcopy(host._stored_config)
    old_config = host._config
    old_core_config = core.configured
    core.replace_credentials_error = injected

    with pytest.raises(expected_error):
        await host.authorize_provider(
            "github",
            credentials={"token": "new-token"},
            reauthorize=True,
        )

    assert host._config is old_config
    assert host._stored_config == old_stored
    assert host._config_path.read_bytes() == old_yaml
    assert core.configured == old_core_config
    assert list(host._home.glob(".*.tmp")) == []


@pytest.mark.asyncio
async def test_repository_reauthorization_yaml_failure_restores_core_and_memory(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host

    async def validate(_provider: str, _secret: str) -> dict[str, str]:
        return {"login": "account", "display_name": "Account"}

    monkeypatch.setattr(
        host_module,
        "_validate_repository_pat",
        validate,
        raising=False,
    )
    await host.authorize_provider("github", credentials={"token": "old-token"})
    await host.create_fetch_service(_repository_service("github-one", "github"))
    old_yaml = host._config_path.read_bytes()
    old_stored = deepcopy(host._stored_config)
    old_config = host._config
    old_core_config = core.configured

    def fail_replace(_temporary: Path, _path: Path) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(host_module, "_replace_yaml", fail_replace)
    with pytest.raises(PersonalContext.Error):
        await host.authorize_provider(
            "github",
            credentials={"token": "new-token"},
            reauthorize=True,
        )

    assert host._config is old_config
    assert host._stored_config == old_stored
    assert host._config_path.read_bytes() == old_yaml
    assert core.configured == old_core_config
    assert list(host._home.glob(".*.tmp")) == []


@pytest.mark.asyncio
async def test_repository_authorization_and_creation_reject_unsafe_credentials(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    host, core = fake_host

    async def validate(_provider: str, _secret: str) -> dict[str, str]:
        raise RuntimeError("validation failed")

    monkeypatch.setattr(
        host_module, "_validate_repository_pat", validate, raising=False
    )
    for provider, credentials in (
        ("github", None),
        ("github", {"pat": "wrong"}),
        ("gitcode", {"token": "wrong"}),
        ("feishu", {"token": "not-allowed"}),
    ):
        with pytest.raises((PersonalContext.Error, TypeError)):
            await host.authorize_provider(provider, credentials=credentials)
    assert core.calls == []

    await host.configure(_config(enabled=False, root_dir=tmp_path))
    service = _repository_service("github-explicit", "github")
    service["credentials"] = {"token": "request-secret"}
    before = host._config_path.read_bytes()
    with pytest.raises(PersonalContext.Error):
        await host.create_fetch_service(service)
    with pytest.raises(PersonalContext.Error):
        await host.create_fetch_service(
            _repository_service("github-no-current", "github")
        )
    assert host._config_path.read_bytes() == before


@pytest.mark.asyncio
async def test_repository_authorization_status_is_live_bounded_and_credential_free(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, _core = fake_host
    assert await host.get_authorization_status("github") == {
        "provider": "github",
        "state": "not_authorized",
        "account": None,
        "verification_url": None,
        "expires_at": None,
        "error": None,
    }

    should_fail = False

    async def validate(_provider: str, _secret: str) -> dict[str, str]:
        if should_fail:
            raise RuntimeError("sensitive credential/network detail")
        return {"login": "account", "display_name": "Account"}

    monkeypatch.setattr(
        host_module, "_validate_repository_pat", validate, raising=False
    )
    await host.authorize_provider("gitcode", credentials={"pat": "current-pat"})
    authorized = await host.get_authorization_status("gitcode")
    assert authorized["state"] == "authorized"
    assert authorized["account"] == {"login": "account", "display_name": "Account"}
    assert set(authorized) == {
        "provider",
        "state",
        "account",
        "verification_url",
        "expires_at",
        "error",
    }

    should_fail = True
    failed = await host.get_authorization_status("gitcode")
    assert failed["state"] == "authorization_failed"
    assert failed["account"] is None
    assert failed["error"] == host_module.localize_error(
        None, host.error_language, reason="authorization_failed"
    )
    assert "sensitive" not in repr(failed)


@pytest.mark.asyncio
async def test_invalid_or_unpublishable_pat_replacement_preserves_old_state(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host

    async def validate(_provider: str, secret: str) -> dict[str, str]:
        if secret == "invalid-token":
            raise RuntimeError("invalid secret detail")
        return {"login": "account", "display_name": "Account"}

    monkeypatch.setattr(
        host_module, "_validate_repository_pat", validate, raising=False
    )
    await host.authorize_provider("github", credentials={"token": "old-token"})
    old_yaml = host._config_path.read_bytes()
    old_stored = deepcopy(host._stored_config)
    core.calls.clear()

    with pytest.raises((PersonalContext.Error, RuntimeError)):
        await host.authorize_provider("github", credentials={"token": "invalid-token"})
    assert host._config_path.read_bytes() == old_yaml
    assert host._stored_config == old_stored
    assert core.calls == []

    def fail_replace(_temporary: Path, _path: Path) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(host_module, "_replace_yaml", fail_replace)
    with pytest.raises(PersonalContext.Error):
        await host.authorize_provider("github", credentials={"token": "new-token"})
    assert host._config_path.read_bytes() == old_yaml
    assert host._stored_config == old_stored
    assert core.calls == []
    assert list(host._home.glob(".*.tmp")) == []


@pytest.mark.asyncio
async def test_repository_service_revalidation_failure_changes_nothing(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host
    should_fail = False

    async def validate(_provider: str, _secret: str) -> dict[str, str]:
        if should_fail:
            raise RuntimeError("current PAT is no longer valid")
        return {"login": "account", "display_name": "Account"}

    monkeypatch.setattr(
        host_module, "_validate_repository_pat", validate, raising=False
    )
    await host.authorize_provider("github", credentials={"token": "current-token"})
    old_yaml = host._config_path.read_bytes()
    old_stored = deepcopy(host._stored_config)
    core.calls.clear()
    should_fail = True

    with pytest.raises((PersonalContext.Error, RuntimeError)):
        await host.create_fetch_service(_repository_service("github-failed", "github"))

    assert host._config_path.read_bytes() == old_yaml
    assert host._stored_config == old_stored
    assert core.calls == []


@pytest.mark.asyncio
async def test_manual_service_pat_edit_requires_new_host_start_and_does_not_validate(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, _core = fake_host

    async def validate(_provider: str, _secret: str) -> dict[str, str]:
        return {"login": "account", "display_name": "Account"}

    monkeypatch.setattr(
        host_module, "_validate_repository_pat", validate, raising=False
    )
    await host.authorize_provider("github", credentials={"token": "current-token"})
    await host.create_fetch_service(_repository_service("github-manual", "github"))
    assert (
        host._stored_config["fetch_services"][0]["credentials"]["token"]
        == "current-token"
    )

    edited = yaml.safe_load(host._config_path.read_text(encoding="utf-8"))
    edited["fetch_services"][0]["credentials"]["token"] = "manual-token"
    host._config_path.write_text(
        yaml.safe_dump(edited, sort_keys=False), encoding="utf-8"
    )
    assert (
        host._stored_config["fetch_services"][0]["credentials"]["token"]
        == "current-token"
    )

    restarted = PersonalContextHostAPI(home=host._home)
    restarted_core = FakeCore()
    monkeypatch.setattr(restarted, "_personal_context", restarted_core)

    async def unexpected_validation(_provider: str, _secret: str) -> dict[str, str]:
        raise AssertionError(
            "startup must not validate manually edited service snapshots"
        )

    monkeypatch.setattr(host_module, "_validate_repository_pat", unexpected_validation)
    await restarted.start()
    assert (
        restarted._stored_config["fetch_services"][0]["credentials"]["token"]
        == "manual-token"
    )
    assert restarted_core.configured.fetch_services[0].credentials == {
        "token": "manual-token"
    }


@pytest.mark.asyncio
async def test_pat_http_failure_does_not_expose_response_or_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Response:
        status_code = 401
        headers = {"Content-Length": "64"}
        content = b'{"token":"response-secret","message":"bad"}'

        def json(self) -> dict[str, object]:
            return {"token": "response-secret", "message": "bad"}

    class Client:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "Client":
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def get(self, _url: str, *, headers: dict[str, str]) -> Response:
            assert headers["Authorization"] == "Bearer request-secret"
            return Response()

    monkeypatch.setattr(host_module.httpx, "AsyncClient", Client)

    with pytest.raises(PersonalContext.Error) as caught:
        await host_module._validate_repository_pat("github", "request-secret")

    serialized = str(caught.value)
    assert "request-secret" not in serialized
    assert "response-secret" not in serialized


@pytest.mark.asyncio
async def test_patch_runtime_configuration_changes_only_strategy_profile(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        host_module,
        "get_default_models",
        lambda _config=None: [
            {
                "model_client_config": {
                    "client_provider": "OpenAI",
                    "api_key": "key",
                    "api_base": "https://example.invalid/v1",
                    "model_name": "model-a",
                },
                "model_config_obj": {"temperature": 0.2},
            }
        ],
    )
    host, _core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    await host.select_model(model_index=0)
    before = await host.get_runtime_config()

    after = await host.patch_runtime_config({"strategy_profile": "balanced"})

    assert after["strategy_profile"] == "balanced"
    assert after["fetch_services"] == before["fetch_services"]
    assert after["model_index"] == 0


@pytest.mark.asyncio
async def test_patch_runtime_configuration_persists_both_global_switches(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, _core = fake_host
    await host.configure(
        _config(enabled=False, fetching_enabled=False, root_dir=tmp_path)
    )

    after = await host.patch_runtime_config(
        {"collection_enabled": True, "agent_use_enabled": True}
    )

    saved = yaml.safe_load(host._config_path.read_text(encoding="utf-8"))
    assert after["collection_enabled"] is True
    assert after["agent_use_enabled"] is True
    assert saved["collection_enabled"] is True
    assert saved["agent_use_enabled"] is True
    assert "fetching_enabled" not in saved
    assert set(saved).isdisjoint({"enabled", "fetching_enabled"})


@pytest.mark.asyncio
async def test_patch_runtime_configuration_rejects_unknown_field_without_writing(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, _core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    before = host._config_path.read_bytes()

    with pytest.raises(PersonalContext.Error):
        await host.patch_runtime_config({"enabled": True})

    assert host._config_path.read_bytes() == before


def test_selected_model_preserves_shared_request_options_without_sdk_retry_override() -> None:
    model_entry = {
        "model_client_config": {
            "client_provider": "OpenAI",
            "api_key": "key",
            "api_base": "https://example.invalid/v1",
            "model_name": "model-a",
            "max_retries": 0,
        },
        "model_config_obj": {"temperature": 0.2, "reasoning_level": ""},
    }

    client, request = host_module._model_configs_for_entry(model_entry, {"models": {"default": model_entry}})

    assert client.max_retries == 0
    assert request.model_name == "model-a"
    assert request.temperature == 0.2
    assert "reasoning_level" not in request.model_dump()
    assert model_entry["model_client_config"]["max_retries"] == 0
    assert model_entry["model_client_config"]["model_name"] == "model-a"


@pytest.mark.asyncio
async def test_select_model_persists_index_and_stable_model_id(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    selected_base = "https://second.invalid/v1"
    monkeypatch.setattr(host_module, "get_default_models", get_default_models)
    monkeypatch.setattr(
        host_module,
        "get_config",
        lambda: {"models": {"defaults": [
            {
                "model_client_config": {
                    "client_provider": "OpenAI",
                    "api_key": "key",
                    "api_base": "https://example.invalid/v1",
                    "model_name": "model-b",
                },
                "model_id": "mdl_a",
                "model_config_obj": {"temperature": 0.2},
            },
            {
                "model_client_config": {
                    "client_provider": "OpenAI",
                    "api_key": "key",
                    "api_base": selected_base,
                    "model_name": "model-b",
                },
                "model_id": " mdl_b ",
                "endpoint_profile": "vllm",
                "model_config_obj": {"temperature": 0.3},
            },
        ]}},
    )
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    # 配置期已把「首个可用模型」写进 model_index，因此这里必须切到另一个下标，
    # 否则 select_model 是幂等空操作、不会触发 set_configuration。
    assert host._stored_config["model_index"] == 0
    core.calls.clear()

    result = await host.select_model(model_index=1)

    saved = yaml.safe_load(host._config_path.read_text(encoding="utf-8"))
    applied = next(
        value for name, value in reversed(core.calls) if name == "set_configuration"
    )
    assert result["model_index"] == 1
    assert saved["model_index"] == 1
    assert saved["model_id"] == "mdl_b"
    assert "model_origin_index" not in saved
    assert "model_client" not in saved
    assert "model_request" not in saved
    assert applied.model_request.model_name == "model-b"
    assert applied.model_client.max_retries == 0
    assert applied.model_client.endpoint_profile == "vllm"
    assert "max_retries" not in saved
    selected_base = "https://updated.invalid/v1"
    await host.set_agent_use_enabled(False)
    core.calls.clear()
    await host.select_model(1)
    reapplied = next(value for name, value in core.calls if name == "set_configuration")
    assert reapplied.model_client.api_base == selected_base


@pytest.mark.asyncio
async def test_configure_rejects_old_model_origin_index(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        host_module,
        "get_default_models",
        lambda _config=None: [
            {
                "model_client_config": {
                    "client_provider": "OpenAI",
                    "api_key": "key",
                    "api_base": "https://example.invalid/v1",
                    "model_name": "model-a",
                },
                "model_config_obj": {"temperature": 0.2},
            }
        ],
    )
    host, _core = fake_host
    stored = _config(enabled=False, root_dir=tmp_path)
    stored["model_origin_index"] = 0

    with pytest.raises(PersonalContext.Error):
        await host.configure(stored)

    assert not host._config_path.exists()


@pytest.mark.asyncio
async def test_select_model_rejects_missing_model_without_writing(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pin_models(monkeypatch, [])
    host, _core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    before = host._config_path.read_bytes()

    with pytest.raises(PersonalContext.Error):
        await host.select_model(model_index=0)

    assert host._config_path.read_bytes() == before


@pytest.mark.asyncio
async def test_runtime_model_strategy_without_usable_model_falls_back_to_rules(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """没有任何可用模型时，策略不能停在 balanced/agent。

    Core 要求 model_client 与 model_request 同时提供，所以写配置时降级为 rules，
    而不是把整份配置判为非法——一个失效的模型不该卡死整个个人上下文。
    """

    _pin_models(monkeypatch, [])
    host, _core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))

    patched = await host.patch_runtime_config({"strategy_profile": "agent"})

    assert patched["strategy_profile"] == "rules"
    assert patched["model_index"] is None
    assert patched["model_id"] is None
    saved = yaml.safe_load(host._config_path.read_text(encoding="utf-8"))
    assert saved["strategy_profile"] == "rules"
    assert saved["model_index"] is None
    assert saved["model_id"] is None


@pytest.mark.asyncio
async def test_start_self_heals_saved_model_that_was_removed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """磁盘上存的模型已被删除时，启动不报错：清空下标并把策略降回 rules。

    否则一个失效的 model_index 会让整份配置校验失败，用户再也起不来。
    """

    home = tmp_path / "personal_context"
    home.mkdir()
    stored = _config(enabled=True, root_dir=tmp_path)
    stored["strategy_profile"] = "balanced"
    stored["model_index"] = 0
    (home / "personal_context.yaml").write_text(
        yaml.safe_dump(stored, sort_keys=False),
        encoding="utf-8",
    )
    _pin_models(monkeypatch, [])
    host = PersonalContextHostAPI(home=home)

    await host.start()

    assert host._stored_config is not None
    assert host._stored_config["strategy_profile"] == "rules"
    assert host._stored_config["model_index"] is None
    assert host._stored_config["model_id"] is None
    assert host._config is not None
    assert host._config.collection_enabled is True


@pytest.mark.asyncio
async def test_start_uses_stable_model_id_after_model_list_reorder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """models.list 顺序变化后，稳定 ID 必须优先于过期的 model_index。"""

    def _entry(model_name: str) -> dict[str, object]:
        return {
            "model_id": f"mdl_{model_name}",
            "model_client_config": {
                "client_provider": "OpenAI",
                "api_key": "key",
                "api_base": "https://example.invalid/v1",
                "model_name": model_name,
            },
            "model_config_obj": {"temperature": 0.2},
        }

    home = tmp_path / "personal_context"
    home.mkdir()
    stored = _config(enabled=True, root_dir=tmp_path)
    stored["strategy_profile"] = "balanced"
    stored["model_index"] = 0
    stored["model_id"] = "openai:model-a"
    (home / "personal_context.yaml").write_text(
        yaml.safe_dump(stored, sort_keys=False),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        host_module,
        "get_default_models",
        lambda _config=None: [_entry("model-b"), _entry("model-a")],
    )
    host = PersonalContextHostAPI(home=home)

    await host.start()

    assert host._stored_config is not None
    assert host._stored_config["model_index"] == 1
    assert host._stored_config["model_id"] == "mdl_model-a"
    assert host._config is not None
    assert host._config.model_request.model_name == "model-a"


@pytest.mark.asyncio
async def test_start_recovers_when_stable_model_id_is_removed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """model_id 已删除时不能信任过期下标，必须回退首个可用模型。"""

    def _entry(model_name: str) -> dict[str, object]:
        return {
            "model_client_config": {
                "client_provider": "OpenAI",
                "api_key": "key",
                "api_base": "https://example.invalid/v1",
                "model_name": model_name,
            },
            "model_config_obj": {"temperature": 0.2},
        }

    home = tmp_path / "personal_context"
    home.mkdir()
    stored = _config(enabled=True, root_dir=tmp_path)
    stored["strategy_profile"] = "balanced"
    stored["model_index"] = 1
    stored["model_id"] = "openai:model-removed"
    (home / "personal_context.yaml").write_text(
        yaml.safe_dump(stored, sort_keys=False),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        host_module,
        "get_default_models",
        lambda _config=None: [_entry("model-a"), _entry("model-b")],
    )
    host = PersonalContextHostAPI(home=home)

    await host.start()

    assert host._stored_config is not None
    assert host._stored_config["model_index"] == 0
    assert host._stored_config["model_id"] == "openai:model-a"
    assert host._config is not None
    assert host._config.model_request.model_name == "model-a"


@pytest.mark.asyncio
async def test_set_collection_enabled_persists_and_applies_switch(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    core.snapshot_result = _FakeStatus()
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    core.calls.clear()

    started = await host.set_collection_enabled(True)
    stopped = await host.set_collection_enabled(False)

    assert started["collection_enabled"] is True
    assert stopped["collection_enabled"] is False
    saved = yaml.safe_load(host._config_path.read_text(encoding="utf-8"))
    assert saved["collection_enabled"] is False
    assert core.calls == [
        ("start_collection", None),
        ("stop_collection", 60.0),
    ]


@pytest.mark.asyncio
async def test_same_enabled_candidate_restarts_stopped_runtime_before_yaml_publish(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=True, root_dir=tmp_path))
    await host.stop()
    core.snapshot_result = SimpleNamespace(state="STOPPED")
    core.calls.clear()
    active_at_replace: list[bool] = []
    original_replace = host_module._replace_yaml

    def record_replace(temporary: Path, path: Path) -> None:
        active_at_replace.append(core.active)
        original_replace(temporary, path)

    monkeypatch.setattr(host_module, "_replace_yaml", record_replace)

    result = await host.set_collection_enabled(True)

    assert result["collection_enabled"] is True
    assert core.active is True
    assert active_at_replace == [True]
    assert core.calls == [("start_collection", None)]


@pytest.mark.asyncio
async def test_same_disabled_candidate_stops_unexpected_active_runtime_before_publish(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    core.active = True
    core.snapshot_result = SimpleNamespace(state="RUNNING")
    core.calls.clear()
    active_at_replace: list[bool] = []
    original_replace = host_module._replace_yaml

    def record_replace(temporary: Path, path: Path) -> None:
        active_at_replace.append(core.active)
        original_replace(temporary, path)

    monkeypatch.setattr(host_module, "_replace_yaml", record_replace)

    result = await host.set_collection_enabled(False)

    assert result["collection_enabled"] is False
    assert core.active is False
    assert active_at_replace == [True]
    assert core.calls == [("stop_collection", 60.0)]


@pytest.mark.asyncio
async def test_collection_hot_switch_does_not_depend_on_snapshot(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=True, root_dir=tmp_path))
    core.calls.clear()
    core.snapshot_error = RuntimeError("sensitive snapshot detail")
    stage_calls: list[tuple[Path, bytes]] = []
    original_stage = host_module._stage_yaml

    def record_stage(path: Path, payload: bytes) -> Path:
        stage_calls.append((path, payload))
        return original_stage(path, payload)

    monkeypatch.setattr(host_module, "_stage_yaml", record_stage)

    result = await host.set_collection_enabled(False)

    assert result["collection_enabled"] is False
    assert core.calls == [("stop_collection", 60.0)]
    assert core.active is False
    assert len(stage_calls) == 1
    assert host._config is not None
    assert host._config.collection_enabled is False
    assert list(host._home.glob(".*.tmp")) == []


@pytest.mark.asyncio
async def test_disable_publishes_false_before_waiting_for_core_stop(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=True, root_dir=tmp_path))
    core.snapshot_result = _FakeStatus()
    core.deactivate_started = asyncio.Event()
    core.deactivate_release = asyncio.Event()

    task = asyncio.create_task(host.set_collection_enabled(False))
    try:
        await asyncio.wait_for(core.deactivate_started.wait(), timeout=1.0)
        saved_while_waiting = yaml.safe_load(
            host._config_path.read_text(encoding="utf-8")
        )
        assert saved_while_waiting["collection_enabled"] is False
        assert host._stored_config is not None
        assert host._stored_config["collection_enabled"] is False

        core.deactivate_release.set()
        stopped = await task
    finally:
        core.deactivate_release.set()
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    assert stopped["collection_enabled"] is False
    assert core.active is False


@pytest.mark.asyncio
async def test_disable_failure_preserves_disabled_yaml_memory_without_restart(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=True, root_dir=tmp_path))
    core.snapshot_result = _FakeStatus()
    core.calls.clear()
    core.deactivate_changes_active_before_error = True
    core.deactivate_error = RuntimeError("collection stop failed")

    with pytest.raises(PersonalContext.Error):
        await host.set_collection_enabled(False)

    assert host._config.collection_enabled is False
    assert host._stored_config["collection_enabled"] is False
    assert yaml.safe_load(host._config_path.read_bytes())["collection_enabled"] is False
    assert core.calls == [("stop_collection", 60.0)]
    assert core.active is False
    assert list(host._home.glob(".*.tmp")) == []


@pytest.mark.asyncio
async def test_disable_cancellation_preserves_disabled_intent_without_restart(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=True, root_dir=tmp_path))
    core.snapshot_result = _FakeStatus()
    core.calls.clear()
    core.deactivate_started = asyncio.Event()
    core.deactivate_release = asyncio.Event()

    task = asyncio.create_task(host.set_collection_enabled(False))
    try:
        await asyncio.wait_for(core.deactivate_started.wait(), timeout=1.0)
        assert (
            yaml.safe_load(host._config_path.read_text(encoding="utf-8"))[
                "collection_enabled"
            ]
            is False
        )
        task.cancel()
        core.deactivate_release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        core.deactivate_release.set()
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert task.cancelled()
    assert host._config.collection_enabled is False
    assert host._stored_config["collection_enabled"] is False
    assert yaml.safe_load(host._config_path.read_bytes())["collection_enabled"] is False
    assert core.calls == [("stop_collection", 60.0)]
    assert list(host._home.glob(".*.tmp")) == []


@pytest.mark.asyncio
async def test_runtime_start_failure_rolls_back_file_and_memory(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    core.snapshot_result = _FakeStatus()
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    old_yaml = host._config_path.read_bytes()
    old_config = host._config
    old_stored = host._stored_config
    core.activate_error = RuntimeError("start failed")

    with pytest.raises(PersonalContext.Error):
        await host.set_collection_enabled(True)

    assert host._config == old_config
    assert host._stored_config == old_stored
    assert host._config_path.read_bytes() == old_yaml


@pytest.mark.asyncio
async def test_runtime_operations_reject_unconfigured_host(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
) -> None:
    host, _core = fake_host

    with pytest.raises(PersonalContext.Error):
        await host.patch_runtime_config({"strategy_profile": "rules"})
    with pytest.raises(PersonalContext.Error):
        await host.select_model(0)


@pytest.mark.asyncio
async def test_list_fetch_services_returns_configuration_without_runtime_state(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    core.snapshot_result = SimpleNamespace(
        fetch_service_states={"local-notes": "RUNNING"},
        fetch_service_errors={"local-notes": "last failure"},
    )

    services = await host.list_fetch_services()

    assert services == [
        {
            "service_id": "local-notes",
            "provider": "local_files",
            "enabled": True,
            "interval_seconds": 60.0,
            "max_items_per_run": None,
            "time_range": {"mode": "all"},
            "source": {"root_dir": str(tmp_path)},
        }
    ]
    assert core.calls[-1] != ("snapshot", None)


@pytest.mark.asyncio
async def test_create_fetch_service_normalizes_and_publishes_yaml_immediately(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, _core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))

    created = await host.create_fetch_service(
        {
            **_local_service(" local-created ", tmp_path),
            "provider": " LOCAL_FILES ",
        }
    )

    assert created["service_id"] == "local-created"
    assert created["provider"] == "local_files"
    assert created["time_range"] == {"mode": "all"}
    saved = yaml.safe_load(host._config_path.read_text(encoding="utf-8"))
    assert [service["service_id"] for service in saved["fetch_services"]] == [
        "local-created",
        "local-notes",
    ]


@pytest.mark.asyncio
async def test_create_fetch_service_hot_appends_without_restarting_runtime(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=True, root_dir=tmp_path))
    core.calls.clear()

    created = await host.create_fetch_service(_bookmark_service("bookmarks-created"))

    assert created["service_id"] == "bookmarks-created"
    assert [name for name, _value in core.calls] == ["append_fetch_service_config"]
    assert all(
        name not in {"deactivate_runtime", "set_configuration", "activate_runtime"}
        for name, _value in core.calls
    )


@pytest.mark.asyncio
async def test_create_and_patch_fetch_service_persist_normalized_time_range(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, _core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    service = _bookmark_service("recent-bookmarks")
    service["time_range"] = {"mode": "recent", "recent_days": 3}

    created = await host.create_fetch_service(service)
    patched = await host.patch_fetch_service(
        "recent-bookmarks",
        {
            "time_range": {
                "mode": "fixed",
                "start_at": "2026-08-01T00:00:00+08:00",
                "end_at": "2026-08-11T00:00:00+08:00",
            }
        },
    )

    assert created["time_range"] == {"mode": "recent", "recent_days": 3}
    assert patched["time_range"] == {
        "mode": "fixed",
        "start_at": "2026-07-31T16:00:00Z",
        "end_at": "2026-08-10T16:00:00Z",
    }
    saved = yaml.safe_load(host._config_path.read_text(encoding="utf-8"))
    saved_service = next(
        item
        for item in saved["fetch_services"]
        if item["service_id"] == "recent-bookmarks"
    )
    assert saved_service["time_range"] == patched["time_range"]


@pytest.mark.asyncio
async def test_create_fetch_service_rejects_duplicate_and_unknown_provider(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, _core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    before = host._config_path.read_bytes()

    with pytest.raises(PersonalContext.Error, match="already exists"):
        await host.create_fetch_service(_local_service("local-notes", tmp_path))
    unknown = _local_service("unknown-provider", tmp_path)
    unknown["provider"] = "unknown"
    with pytest.raises(PersonalContext.Error):
        await host.create_fetch_service(unknown)

    assert host._config_path.read_bytes() == before


@pytest.mark.asyncio
async def test_create_fetch_service_enforces_provider_limit_independently(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, _core = fake_host
    services = [_local_service(f"local-{index:02d}", tmp_path) for index in range(20)]
    await host.configure(_config_with_services(services))
    before = host._config_path.read_bytes()

    with pytest.raises(
        PersonalContext.Error,
        match="local_files fetch service limit of 20 has been reached",
    ):
        await host.create_fetch_service(_local_service("local-20", tmp_path))

    assert host._config_path.read_bytes() == before
    created = await host.create_fetch_service(_bookmark_service("bookmarks-00"))
    assert created["provider"] == "browser_bookmarks"


@pytest.mark.asyncio
async def test_host_configure_cannot_bypass_per_provider_limit(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    services = [_local_service(f"local-{index:02d}", tmp_path) for index in range(21)]

    with pytest.raises(PersonalContext.Error):
        await host.configure(_config_with_services(services))

    assert core.calls == []
    assert host._config is None
    assert host._stored_config is None
    assert not host._config_path.exists()


@pytest.mark.asyncio
async def test_create_fetch_service_apply_failure_restores_yaml_memory_and_core(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    old_yaml = host._config_path.read_bytes()
    old_config = host._config
    old_stored = deepcopy(host._stored_config)
    core.append_service_error = RuntimeError("candidate append failed")

    with pytest.raises(PersonalContext.Error):
        await host.create_fetch_service(_bookmark_service("bookmarks-00"))

    assert host._config is old_config
    assert host._stored_config == old_stored
    assert core.configured == old_config
    assert host._config_path.read_bytes() == old_yaml


@pytest.mark.asyncio
async def test_create_fetch_service_cancellation_restores_yaml_memory_and_core(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    old_yaml = host._config_path.read_bytes()
    old_config = host._config
    old_stored = deepcopy(host._stored_config)
    core.append_service_error = asyncio.CancelledError()

    task = asyncio.create_task(
        host.create_fetch_service(_bookmark_service("bookmarks-00"))
    )
    with pytest.raises(asyncio.CancelledError):
        await task

    assert task.cancelled()
    assert host._config is old_config
    assert host._stored_config == old_stored
    assert core.configured == old_config
    assert host._config_path.read_bytes() == old_yaml


@pytest.mark.asyncio
async def test_delete_fetch_service_rejects_missing_service_without_changes(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    before = host._config_path.read_bytes()
    core.calls.clear()

    with pytest.raises(
        PersonalContext.Error, match="unknown PersonalContext fetch service"
    ):
        await host.delete_fetch_service("missing")

    assert host._config_path.read_bytes() == before
    assert core.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("run_state", ["running", "stopping"])
async def test_delete_fetch_service_rejects_while_fetch_round_running(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    run_state: str,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    before = host._config_path.read_bytes()
    old_config = host._config
    old_stored = deepcopy(host._stored_config)
    old_core_config = core.configured
    core.cursor_payloads["local-notes"] = b"old-cursor"
    # 自动采集已开启（scheduler 处于 RUNNING），且本轮抓取确实在跑。
    core.snapshot_result = SimpleNamespace(
        state="RUNNING",
        fetch_service_states={"local-notes": "RUNNING"},
        fetch_run_progress={"local-notes": {"run_state": run_state}},
    )
    core.calls.clear()

    with pytest.raises(PersonalContext.Error, match="正在执行") as caught:
        await host.delete_fetch_service("local-notes")

    assert caught.value.status.name == "CONTEXT_PROACTIVE_STATE_INVALID"
    assert host._config_path.read_bytes() == before
    assert host._config is old_config
    assert host._stored_config == old_stored
    assert core.configured is old_core_config
    assert core.cursor_payloads["local-notes"] == b"old-cursor"
    assert core.calls == [("snapshot", None)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "progress",
    [
        {},
        {"local-notes": {"run_state": "idle"}},
        {"local-notes": {"run_state": "succeeded"}},
        {"local-notes": {"run_state": "failed"}},
        {"local-notes": {"run_state": "cancelled"}},
        {"other-service": {"run_state": "running"}},
    ],
)
async def test_delete_fetch_service_allows_when_not_collecting(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    progress: dict[str, object],
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    core.cursor_payloads["local-notes"] = b"old-cursor"
    # 自动采集已开启（scheduler 处于 RUNNING），但本轮没有在跑：
    # 仅开启自动采集不再被视为「有任务运行中」。
    core.snapshot_result = SimpleNamespace(
        state="RUNNING",
        fetch_service_states={"local-notes": "RUNNING"},
        fetch_run_progress=progress,
    )
    core.calls.clear()

    await host.delete_fetch_service("local-notes")

    saved = yaml.safe_load(host._config_path.read_text(encoding="utf-8"))
    assert saved["fetch_services"] == []
    assert "local-notes" not in core.cursor_payloads


@pytest.mark.asyncio
async def test_patch_runtime_config_rejects_while_fetch_round_running(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host
    # balanced must change the configuration instead of falling back to rules.
    _pin_models(monkeypatch, [_model_entry("guard-model")])
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    before = host._config_path.read_bytes()
    core.snapshot_result = SimpleNamespace(
        state="RUNNING",
        fetch_service_states={"local-notes": "RUNNING"},
        fetch_run_progress={"local-notes": {"run_state": "running"}},
    )
    core.calls.clear()

    with pytest.raises(PersonalContext.Error) as caught:
        await host.patch_runtime_config({"strategy_profile": "balanced"})

    assert caught.value.status.name == "CONTEXT_PROACTIVE_STATE_INVALID"
    assert host._config_path.read_bytes() == before


@pytest.mark.asyncio
async def test_patch_runtime_config_allows_when_auto_collection_enabled_but_idle(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    # 仅开启自动采集（scheduler RUNNING）不再被视为「有任务运行中」。
    core.snapshot_result = SimpleNamespace(
        state="RUNNING",
        fetch_service_states={"local-notes": "RUNNING"},
        fetch_run_progress={"local-notes": {"run_state": "idle"}},
    )
    core.calls.clear()

    # 用不依赖模型的字段断言「允许修改」本身，避免在无可用模型环境下
    # balanced/agent 被 _reconcile_model_selection 降级为 rules 导致断言抖动。
    after = await host.patch_runtime_config({"agent_use_enabled": False})

    assert after["agent_use_enabled"] is False


@pytest.mark.asyncio
async def test_patch_fetch_service_rejects_while_this_service_collecting(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    before = host._config_path.read_bytes()
    core.snapshot_result = SimpleNamespace(
        state="RUNNING",
        fetch_service_states={"local-notes": "RUNNING"},
        fetch_run_progress={"local-notes": {"run_state": "running"}},
    )
    core.calls.clear()

    with pytest.raises(PersonalContext.Error) as caught:
        await host.patch_fetch_service(
            "local-notes", {"interval_seconds": 10_800.0}
        )

    assert caught.value.status.name == "CONTEXT_PROACTIVE_STATE_INVALID"
    assert host._config_path.read_bytes() == before


@pytest.mark.asyncio
async def test_patch_fetch_service_allows_when_other_service_collecting(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    # 只有其它服务在采时，patch 当前服务不受影响（按 service_id 限定）。
    core.snapshot_result = SimpleNamespace(
        state="RUNNING",
        fetch_service_states={"local-notes": "RUNNING"},
        fetch_run_progress={"other-service": {"run_state": "running"}},
    )
    core.calls.clear()

    result = await host.patch_fetch_service(
        "local-notes", {"interval_seconds": 10_800.0}
    )

    assert result["interval_seconds"] == 10_800.0


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup_fails", [False, True])
async def test_delete_fetch_service_removes_config_cursor_and_preserves_context(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cleanup_fails: bool,
) -> None:
    host, core = fake_host
    discard = Mock(side_effect=OSError("optional cleanup failed") if cleanup_fails else None)
    monkeypatch.setattr(core, "_discard_run_token_usage", discard, raising=False)
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    context_page = host._home / "workspace" / "context" / "description.md"
    source_meta = host._home / "workspace" / "source-meta" / "source.md"
    context_page.parent.mkdir(parents=True)
    source_meta.parent.mkdir(parents=True)
    context_page.write_text("# retained context\n", encoding="utf-8")
    source_meta.write_text("# retained source\n", encoding="utf-8")
    core.cursor_payloads["local-notes"] = b"old-cursor"
    core.snapshot_result = SimpleNamespace(
        state="CONFIGURED",
        fetch_service_states={"local-notes": "STOPPED"},
    )
    core.calls.clear()

    await host.delete_fetch_service(" local-notes ")

    saved = yaml.safe_load(host._config_path.read_text(encoding="utf-8"))
    assert saved["fetch_services"] == []
    assert host._stored_config is not None
    assert host._stored_config["fetch_services"] == []
    assert "local-notes" not in core.cursor_payloads
    assert context_page.read_text(encoding="utf-8") == "# retained context\n"
    assert source_meta.read_text(encoding="utf-8") == "# retained source\n"
    assert [name for name, _value in core.calls].count("snapshot") == 1
    assert [name for name, _value in core.calls].count("remove_fetch_run_history") == 1
    assert [name for name, _value in core.calls].count("remove_fetch_cursor") == 1
    assert [name for name, _value in core.calls].count("restore_fetch_cursor") == 0
    discard.assert_called_once_with("local-notes")


@pytest.mark.asyncio
async def test_delete_fetch_service_releases_provider_slot_and_recreation_has_no_cursor(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    services = [_local_service(f"local-{index:02d}", tmp_path) for index in range(20)]
    await host.configure(_config_with_services(services))
    core.cursor_payloads["local-00"] = b"old-cursor"
    core.snapshot_result = SimpleNamespace(
        state="CONFIGURED",
        fetch_service_states={service["service_id"]: "STOPPED" for service in services},
    )

    await host.delete_fetch_service("local-00")
    recreated = await host.create_fetch_service(_local_service("local-00", tmp_path))

    assert recreated["service_id"] == "local-00"
    assert "local-00" not in core.cursor_payloads
    assert not any(name == "restore_fetch_cursor" for name, _value in core.calls)


@pytest.mark.asyncio
async def test_delete_fetch_service_cursor_remove_failure_keeps_configuration(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    old_config = host._config
    old_stored = deepcopy(host._stored_config)
    old_yaml = host._config_path.read_bytes()
    core.snapshot_result = SimpleNamespace(
        state="CONFIGURED",
        fetch_service_states={"local-notes": "STOPPED"},
    )
    core.remove_cursor_error = RuntimeError("sensitive cursor remove failure")

    with pytest.raises(PersonalContext.Error) as caught:
        await host.delete_fetch_service("local-notes")

    assert "sensitive cursor remove failure" not in str(caught.value)
    assert host._config is old_config
    assert host._stored_config == old_stored
    assert host._config_path.read_bytes() == old_yaml


@pytest.mark.asyncio
async def test_delete_fetch_service_apply_failure_restores_cursor_and_config(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host
    discard = Mock()
    monkeypatch.setattr(core, "_discard_run_token_usage", discard, raising=False)
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    old_config = host._config
    old_stored = deepcopy(host._stored_config)
    old_yaml = host._config_path.read_bytes()
    core.cursor_payloads["local-notes"] = b"old-cursor"
    core.snapshot_result = SimpleNamespace(
        state="CONFIGURED",
        fetch_service_states={"local-notes": "STOPPED"},
    )
    core.remove_service_error = RuntimeError("candidate remove failure")

    with pytest.raises(PersonalContext.Error):
        await host.delete_fetch_service("local-notes")

    assert (
        "restore_fetch_run_history",
        ("local-notes", [{"run_id": "retained"}]),
    ) in core.calls
    assert core.cursor_payloads["local-notes"] == b"old-cursor"
    assert host._config is old_config
    assert host._stored_config == old_stored
    assert host._config_path.read_bytes() == old_yaml
    discard.assert_not_called()


@pytest.mark.asyncio
async def test_delete_fetch_service_cancellation_restores_cursor_and_propagates(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    old_config = host._config
    old_stored = deepcopy(host._stored_config)
    old_yaml = host._config_path.read_bytes()
    core.cursor_payloads["local-notes"] = b"old-cursor"
    core.snapshot_result = SimpleNamespace(
        state="CONFIGURED",
        fetch_service_states={"local-notes": "STOPPED"},
    )
    core.remove_service_error = asyncio.CancelledError()

    task = asyncio.create_task(host.delete_fetch_service("local-notes"))
    with pytest.raises(asyncio.CancelledError):
        await task

    assert task.cancelled()
    assert core.cursor_payloads["local-notes"] == b"old-cursor"
    assert host._config is old_config
    assert host._stored_config == old_stored
    assert host._config_path.read_bytes() == old_yaml


@pytest.mark.asyncio
async def test_delete_fetch_service_cancellation_wins_when_cursor_restore_fails(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=True, root_dir=tmp_path))
    old_config = host._config
    old_stored = deepcopy(host._stored_config)
    old_yaml = host._config_path.read_bytes()
    core.cursor_payloads["local-notes"] = b"old-cursor"
    core.snapshot_result = SimpleNamespace(
        state="RUNNING",
        fetch_service_states={"local-notes": "STOPPED"},
    )
    core.remove_service_error = asyncio.CancelledError()
    core.restore_cursor_error = RuntimeError("sensitive cursor restore failure")

    task = asyncio.create_task(host.delete_fetch_service("local-notes"))
    with pytest.raises(asyncio.CancelledError):
        await task

    assert task.cancelled()
    assert "local-notes" not in core.cursor_payloads
    assert host._config is old_config
    assert host._stored_config == old_stored
    assert host._config_path.read_bytes() == old_yaml


@pytest.mark.asyncio
async def test_delete_fetch_service_restore_failure_is_reported_explicitly(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    old_yaml = host._config_path.read_bytes()
    core.cursor_payloads["local-notes"] = b"old-cursor"
    core.snapshot_result = SimpleNamespace(
        state="CONFIGURED",
        fetch_service_states={"local-notes": "STOPPED"},
    )
    core.remove_service_error = RuntimeError("candidate remove failure")
    core.restore_cursor_error = RuntimeError("sensitive cursor restore failure")

    with pytest.raises(
        PersonalContext.Error,
        match="fetch cursor could not be restored",
    ) as caught:
        await host.delete_fetch_service("local-notes")

    assert "sensitive cursor restore failure" not in str(caught.value)
    assert "local-notes" not in core.cursor_payloads
    assert host._config_path.read_bytes() == old_yaml


@pytest.mark.asyncio
async def test_patch_existing_fetch_service_without_changing_identity(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, _core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))

    result = await host.patch_fetch_service(
        "local-notes",
        {"interval_seconds": 10_800.0, "max_items_per_run": 50},
    )

    assert result["service_id"] == "local-notes"
    assert result["provider"] == "local_files"
    assert result["enabled"] is True
    assert result["interval_seconds"] == 10_800.0
    assert result["max_items_per_run"] == 50


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["service_id", "provider", "enabled", "credentials"])
async def test_patch_fetch_service_rejects_identity_and_switch_fields(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    field: str,
) -> None:
    host, _core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    before = host._config_path.read_bytes()

    with pytest.raises(PersonalContext.Error):
        await host.patch_fetch_service("local-notes", {field: "changed"})

    assert host._config_path.read_bytes() == before


@pytest.mark.asyncio
async def test_patch_fetch_service_never_creates_missing_service(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, _core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    before = host._config_path.read_bytes()

    with pytest.raises(
        PersonalContext.Error, match="unknown PersonalContext fetch service"
    ):
        await host.patch_fetch_service(
            "new-service",
            {"interval_seconds": 10_800.0},
        )

    assert host._config_path.read_bytes() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("usage", [
    None,
    {"total_tokens": 0, "has_estimate": False, "incomplete": False},
    {"total_tokens": None, "has_estimate": False, "incomplete": True},
])
async def test_get_fetch_run_status_returns_all_or_one_service(
    fake_host, tmp_path, monkeypatch, usage
):
    from unittest.mock import AsyncMock

    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    source_run = {"run_id": "a" * 32, "run_state": "succeeded"}
    if usage is not None:
        source_run["token_usage"] = usage
    expected = {"service_id": "local-notes", "runs": [deepcopy(source_run)]}
    query = AsyncMock(return_value=expected)
    monkeypatch.setattr(core, "get_fetch_run_status", query, raising=False)
    result = await host.get_fetch_run_status("local-notes")
    # #7008: run records gain the stable failure code/stage, Core's payload stays untouched.
    assert result["service_id"] == "local-notes"
    assert result["runs"] == [
        {
            **source_run,
            "last_error_code": "",
            "last_error_stage": "",
        }
    ]
    assert expected["runs"] == [source_run]
    query.assert_awaited_with("local-notes", run_id=None)
    await host.get_fetch_run_status("local-notes", run_id="a" * 32)
    query.assert_awaited_with("local-notes", run_id="a" * 32)
    await host.get_fetch_run_status()
    query.assert_awaited_with(None, run_id=None)


@pytest.mark.asyncio
async def test_get_fetch_run_status_does_not_wait_for_configuration_lock(
    fake_host, tmp_path, monkeypatch
):
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    expected = {"service_id": "local-notes", "runs": []}
    started = asyncio.Event()

    async def query(service_id, *, run_id=None):
        assert service_id == "local-notes"
        assert run_id is None
        started.set()
        return expected

    monkeypatch.setattr(core, "get_fetch_run_status", query, raising=False)
    await host._operation_lock.acquire()
    try:
        task = asyncio.create_task(host.get_fetch_run_status("local-notes"))
        await asyncio.wait_for(started.wait(), timeout=0.5)
        assert await task == expected
    finally:
        if host._operation_lock.locked():
            host._operation_lock.release()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params",
    [
        {"run_id": "a"},
        {"service_id": "local-notes", "run_id": ""},
        {"service_id": "local-notes", "run_id": 12},
    ],
)
async def test_get_fetch_run_status_rejects_invalid_identity(
    fake_host, tmp_path, params
):
    host, _core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    with pytest.raises(Exception):
        await host.get_fetch_run_status(**params)


@pytest.mark.asyncio
async def test_set_agent_use_enabled_updates_only_agent_use_switch(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    core.snapshot_result = _FakeStatus()
    await host.configure(_config(root_dir=tmp_path))
    core.calls.clear()

    await host.set_agent_use_enabled(False)

    assert host._config.agent_use_enabled is False
    saved = yaml.safe_load(
        (host._home / "personal_context.yaml").read_text(encoding="utf-8")
    )
    assert saved["agent_use_enabled"] is False
    assert core.calls == [("stop_agent_use", None)]


@pytest.mark.asyncio
async def test_set_fetch_service_enabled_updates_only_named_service(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    core.snapshot_result = _FakeStatus()
    await host.configure(_config(root_dir=tmp_path))

    await host.set_fetch_service_enabled("local-notes", False)

    assert host._config.collection_enabled is True
    assert host._config.agent_use_enabled is True
    assert host._config.fetch_services[0].enabled is False
    assert core.calls[-1] == (
        "set_fetch_service_enabled",
        ("local-notes", False),
    )


@pytest.mark.asyncio
async def test_set_fetch_service_enabled_rejects_unconfigured_or_unknown_service(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
) -> None:
    host, _core = fake_host
    with pytest.raises(PersonalContext.Error):
        await host.set_fetch_service_enabled("local-notes", False)
    with pytest.raises(PersonalContext.Error):
        await host.set_fetch_service_enabled("missing", False)


@pytest.mark.asyncio
async def test_run_fetch_delegates_without_modifying_yaml(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    config_path = host._home / "personal_context.yaml"
    saved = config_path.read_bytes()
    configured = host._config
    core.calls.clear()

    result = await host.run_fetch(service_id="local-notes")

    assert result == {
        "state": "accepted",
        "service_ids": ["local-notes"],
    }
    assert core.calls == [("run_fetch", "local-notes")]
    assert host._config is configured
    assert config_path.read_bytes() == saved


@pytest.mark.asyncio
async def test_run_fetch_is_serialized_with_configuration_operations(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    core.calls.clear()
    await host._operation_lock.acquire()

    task = asyncio.create_task(host.run_fetch())
    await asyncio.sleep(0)
    assert core.calls == []

    host._operation_lock.release()
    result = await task
    assert result == {
        "state": "accepted",
        "service_ids": ["local-notes"],
    }
    assert core.calls == [("run_fetch", None)]


@pytest.mark.asyncio
async def test_stop_fetch_run_delegates_without_modifying_yaml(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    config_path = host._home / "personal_context.yaml"
    saved = config_path.read_bytes()
    configured = host._config
    core.calls.clear()

    result = await host.stop_fetch_run(" local-notes ")

    assert result == {"ok": True}
    assert core.calls == [("stop_fetch_run", "local-notes")]
    assert host._config is configured
    assert config_path.read_bytes() == saved


@pytest.mark.asyncio
async def test_stop_fetch_run_does_not_hold_or_wait_for_configuration_lock(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    started = asyncio.Event()
    release = asyncio.Event()

    async def stop(service_id: str) -> None:
        assert service_id == "local-notes"
        started.set()
        await release.wait()

    monkeypatch.setattr(core, "stop_fetch_run", stop)
    await host._operation_lock.acquire()
    task = asyncio.create_task(host.stop_fetch_run("local-notes"))
    try:
        await asyncio.wait_for(started.wait(), timeout=0.5)
        release.set()
        assert await task == {"ok": True}
    finally:
        release.set()
        if host._operation_lock.locked():
            host._operation_lock.release()
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


@pytest.mark.asyncio
@pytest.mark.parametrize("service_id", ["", "   ", 1, None])
async def test_stop_fetch_run_rejects_invalid_service_id(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    service_id: object,
) -> None:
    host, core = fake_host

    with pytest.raises(PersonalContext.Error):
        await host.stop_fetch_run(service_id)  # type: ignore[arg-type]

    assert core.calls == []


@pytest.mark.asyncio
async def test_stop_calls_core_and_preserves_configuration(
    fake_host: tuple[PersonalContextHostAPI, FakeCore], tmp_path: Path
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=True, root_dir=tmp_path))
    saved = host._config_path.read_bytes()
    core.calls.clear()
    await host.stop(timeout_seconds=1.5)
    assert core.calls == [("deactivate_runtime", 1.5)]
    assert host._config is not None
    assert host._config_path.read_bytes() == saved
    assert yaml.safe_load(saved)["collection_enabled"] is True


@pytest.mark.asyncio
async def test_start_rejects_oversized_yaml_before_parsing_or_changing_core(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host
    host._home.mkdir(parents=True)
    oversized = b"#" + b"x" * (4 * 1024 * 1024)
    host._config_path.write_bytes(oversized)
    parse_calls = 0

    def record_parse(_text: str) -> object:
        nonlocal parse_calls
        parse_calls += 1
        return {}

    monkeypatch.setattr(host_module.yaml, "safe_load", record_parse)

    with pytest.raises(PersonalContext.Error):
        await host.start()

    assert core.calls == []
    assert host._config is None
    assert host._stored_config is None
    assert host._config_path.read_bytes() == oversized
    assert parse_calls == 0


@pytest.mark.asyncio
async def test_start_bounds_read_when_opened_yaml_grows_after_path_checks(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host
    host._home.mkdir(parents=True)
    host._config_path.write_text("enabled: false\n", encoding="utf-8")
    read_sizes: list[int] = []
    parse_calls = 0
    original_open = Path.open

    class GrowingHandle:
        def __init__(self, raw: BinaryIO) -> None:
            self._raw = raw

        def __enter__(self) -> GrowingHandle:
            self._raw.__enter__()
            return self

        def __exit__(
            self,
            exc_type: object,
            exc_value: object,
            traceback: object,
        ) -> object:
            return self._raw.__exit__(exc_type, exc_value, traceback)

        def fileno(self) -> int:
            return self._raw.fileno()

        def read(self, size: int = -1) -> bytes:
            read_sizes.append(size)
            return b"x" * (host_module._MAX_CONFIG_BYTES + 1)

    def growing_open(target: Path, *args: object, **kwargs: object) -> object:
        raw = original_open(target, *args, **kwargs)
        mode = kwargs.get("mode", args[0] if args else "r")
        if target == host._config_path and mode == "rb":
            return GrowingHandle(cast(BinaryIO, raw))
        return raw

    def record_parse(_text: str) -> object:
        nonlocal parse_calls
        parse_calls += 1
        return {}

    monkeypatch.setattr(Path, "open", growing_open)
    monkeypatch.setattr(host_module.yaml, "safe_load", record_parse)

    with pytest.raises(PersonalContext.Error):
        await host.start()

    assert read_sizes == [host_module._MAX_CONFIG_BYTES + 1]
    assert parse_calls == 0
    assert core.calls == []


@pytest.mark.asyncio
async def test_oversized_serialized_candidate_is_rejected_before_file_or_runtime(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host
    oversized_text = "x" * (4 * 1024 * 1024 + 1)
    monkeypatch.setattr(
        host_module.yaml,
        "safe_dump",
        lambda *_args, **_kwargs: oversized_text,
    )

    with pytest.raises(PersonalContext.Error):
        await host.configure(_config(enabled=False, root_dir=tmp_path))

    assert core.calls == []
    assert not host._home.exists()
    assert host._config is None
    assert host._stored_config is None


@pytest.mark.asyncio
async def test_missing_staged_yaml_is_reported_as_host_error(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host
    monkeypatch.setattr(host_module, "_stage_yaml", lambda *_args: None)

    with pytest.raises(PersonalContext.Error) as caught:
        await host.set_collection_enabled(True)

    assert "staging" in str(caught.value).lower()
    assert core.active is False
    assert host._config is None
    assert not (host._home / "personal_context.yaml").exists()


@pytest.mark.asyncio
async def test_temporary_yaml_write_failure_does_not_call_core(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host

    def fail_temporary(*_args: object, **_kwargs: object) -> None:
        raise OSError("temporary write failed")

    monkeypatch.setattr(
        "jiuwenswarm.server.personal_context.host_api.tempfile.NamedTemporaryFile",
        fail_temporary,
    )
    with pytest.raises(Exception) as caught:
        await host.configure(_config(enabled=False, root_dir=tmp_path))
    assert core.calls == []
    assert caught.value.status.name == "CONTEXT_PROACTIVE_FILE_EXECUTION_ERROR"
    assert not (host._home / "personal_context.yaml").exists()


@pytest.mark.asyncio
async def test_previous_stop_failure_preserves_old_configuration(
    fake_host: tuple[PersonalContextHostAPI, FakeCore], tmp_path: Path
) -> None:
    host, core = fake_host
    old_config = _config(enabled=True, root_dir=tmp_path)
    await host.configure(old_config)
    old_core_config = host._config
    old_stored_config = host._stored_config
    old_yaml = (host._home / "personal_context.yaml").read_bytes()
    core.calls.clear()
    core.snapshot_result = SimpleNamespace(state="RUNNING")
    core.deactivate_error = RuntimeError("stop failed")
    with pytest.raises(Exception) as caught:
        await host.configure(_config(enabled=True, root_dir=tmp_path, interval=120.0))
    assert [name for name, _ in core.calls] == [
        "snapshot",
        "deactivate_runtime",
        "deactivate_runtime",
        "set_configuration",
        "activate_runtime",
    ]
    assert core.active is True
    assert host._config == old_core_config
    assert host._stored_config == old_stored_config
    assert (host._home / "personal_context.yaml").read_bytes() == old_yaml
    assert caught.value.status.name == "CONTEXT_PROACTIVE_STATE_INVALID"


@pytest.mark.asyncio
async def test_partial_previous_stop_failure_restores_active_runtime(
    fake_host: tuple[PersonalContextHostAPI, FakeCore], tmp_path: Path
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=True, root_dir=tmp_path))
    old_config = host._config
    old_stored = host._stored_config
    old_yaml = host._config_path.read_bytes()
    core.calls.clear()
    core.snapshot_result = SimpleNamespace(state="RUNNING")
    core.deactivate_changes_active_before_error = True
    core.deactivate_error = RuntimeError("stop failed after state change")

    with pytest.raises(PersonalContext.Error):
        await host.configure(_config(enabled=True, root_dir=tmp_path, interval=120.0))

    assert [name for name, _ in core.calls] == [
        "snapshot",
        "deactivate_runtime",
        "deactivate_runtime",
        "set_configuration",
        "activate_runtime",
    ]
    assert core.active is True
    assert host._config is old_config
    assert host._stored_config == old_stored
    assert host._config_path.read_bytes() == old_yaml


@pytest.mark.asyncio
async def test_partial_previous_stop_cancellation_restores_before_propagating(
    fake_host: tuple[PersonalContextHostAPI, FakeCore], tmp_path: Path
) -> None:
    host, core = fake_host
    await host.configure(_config(enabled=True, root_dir=tmp_path))
    old_config = host._config
    old_stored = host._stored_config
    old_yaml = host._config_path.read_bytes()
    core.calls.clear()
    core.snapshot_result = SimpleNamespace(state="RUNNING")
    core.deactivate_changes_active_before_error = True
    core.deactivate_error = asyncio.CancelledError()

    task = asyncio.create_task(
        host.configure(_config(enabled=True, root_dir=tmp_path, interval=120.0))
    )
    with pytest.raises(asyncio.CancelledError):
        await task

    assert task.cancelled()
    assert [name for name, _ in core.calls] == [
        "snapshot",
        "deactivate_runtime",
        "deactivate_runtime",
        "set_configuration",
        "activate_runtime",
    ]
    assert core.active is True
    assert host._config is old_config
    assert host._stored_config == old_stored
    assert host._config_path.read_bytes() == old_yaml


@pytest.mark.asyncio
async def test_set_failure_restores_old_configuration_and_active_runtime(
    fake_host: tuple[PersonalContextHostAPI, FakeCore], tmp_path: Path
) -> None:
    host, core = fake_host
    old_config = _config(enabled=True, root_dir=tmp_path)
    await host.configure(old_config)
    old_core_config = host._config
    old_stored_config = host._stored_config
    old_yaml = (host._home / "personal_context.yaml").read_bytes()
    core.calls.clear()
    core.snapshot_result = SimpleNamespace(state="RUNNING")
    core.set_error = RuntimeError("set failed")
    with pytest.raises(Exception) as caught:
        await host.configure(_config(enabled=True, root_dir=tmp_path, interval=120.0))
    assert [name for name, _ in core.calls] == [
        "snapshot",
        "deactivate_runtime",
        "set_configuration",
        "deactivate_runtime",
        "set_configuration",
        "activate_runtime",
    ]
    assert host._config == old_core_config
    assert host._stored_config == old_stored_config
    assert (host._home / "personal_context.yaml").read_bytes() == old_yaml
    assert caught.value.status.name == "CONTEXT_PROACTIVE_CONFIG_INVALID"


@pytest.mark.asyncio
async def test_replace_failure_restores_old_configuration_and_active_runtime(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, core = fake_host
    old_config = _config(enabled=True, root_dir=tmp_path)
    await host.configure(old_config)
    old_core_config = host._config
    old_stored_config = host._stored_config
    old_yaml = (host._home / "personal_context.yaml").read_bytes()
    core.calls.clear()
    core.snapshot_result = SimpleNamespace(state="RUNNING")

    def fail_replace(_source: object, _target: object) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(
        "jiuwenswarm.server.personal_context.host_api.os.replace", fail_replace
    )
    with pytest.raises(Exception) as caught:
        await host.configure(_config(enabled=True, root_dir=tmp_path, interval=120.0))
    assert [name for name, _ in core.calls] == [
        "snapshot",
        "deactivate_runtime",
        "set_configuration",
        "activate_runtime",
        "deactivate_runtime",
        "set_configuration",
        "activate_runtime",
    ]
    assert host._config == old_core_config
    assert host._stored_config == old_stored_config
    assert (host._home / "personal_context.yaml").read_bytes() == old_yaml
    assert caught.value.status.name == "CONTEXT_PROACTIVE_FILE_EXECUTION_ERROR"


@pytest.mark.asyncio
async def test_new_start_failure_keeps_host_unconfigured(
    fake_host: tuple[PersonalContextHostAPI, FakeCore], tmp_path: Path
) -> None:
    host, core = fake_host
    core.activate_error = RuntimeError("start failed")
    with pytest.raises(Exception) as caught:
        await host.configure(_config(root_dir=tmp_path))
    assert host._config is None
    assert host._stored_config is None
    assert not (host._home / "personal_context.yaml").exists()
    assert caught.value.status.name == "CONTEXT_PROACTIVE_STATE_INVALID"


@pytest.mark.asyncio
async def test_stop_rejects_non_positive_timeout_without_calling_core(
    fake_host: tuple[PersonalContextHostAPI, FakeCore],
) -> None:
    host, core = fake_host
    with pytest.raises(Exception) as caught:
        await host.stop(timeout_seconds=0)
    assert core.calls == []
    assert caught.value.status.name == "CONTEXT_PROACTIVE_RUNTIME_TIMEOUT"


@pytest.mark.asyncio
async def test_concurrent_operations_are_serialized(
    fake_host: tuple[PersonalContextHostAPI, FakeCore], tmp_path: Path
) -> None:
    host, core = fake_host
    started = asyncio.Event()
    release = asyncio.Event()
    core.deactivate_started = started
    core.deactivate_release = release
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    task = asyncio.create_task(host.stop())
    configure_task: asyncio.Task[None] | None = None
    try:
        await asyncio.wait_for(started.wait(), timeout=1.0)
        configure_task = asyncio.create_task(
            host.configure(_config(enabled=False, root_dir=tmp_path, interval=120.0))
        )
        await asyncio.sleep(0)
        assert not configure_task.done()
        release.set()
        await task
        await configure_task
    finally:
        release.set()
        pending = [task]
        if configure_task is not None:
            pending.append(configure_task)
        for pending_task in pending:
            if not pending_task.done():
                pending_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pending_task
    assert [name for name, _ in core.calls].count("deactivate_runtime") == 2


@pytest.mark.asyncio
async def test_master_stop_timeout_preserves_off_switches_and_real_state(
    fake_host, tmp_path
):
    host, core = fake_host
    await host.configure(_config(enabled=True, root_dir=tmp_path))
    core.calls.clear()
    core.snapshot_result = SimpleNamespace(state="STOPPING")
    core.deactivate_error = host_module._host_error(
        "stop deadline exceeded", status_name="CONTEXT_PROACTIVE_RUNTIME_TIMEOUT"
    )
    with pytest.raises(PersonalContext.Error):
        await host.set_master_enabled(False)
    assert core.calls == [("stop_agent_use", None), ("stop_collection", 60.0)]
    saved = yaml.safe_load(host._config_path.read_bytes())
    assert all(
        saved[key] is False
        for key in ("master_enabled", "collection_enabled", "agent_use_enabled")
    )
    assert (await host.get_runtime_config())["master_enabled"] is False
    assert await host.is_runtime_enabled() is False
    assert (await host.get_status()).state == "STOPPING"


@pytest.mark.asyncio
async def test_host_shutdown_uses_sixty_second_budget(fake_host):
    host, core = fake_host
    await host.stop()
    assert core.calls == [("deactivate_runtime", 60.0)]


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["interval_seconds", "max_items_per_run"])
@pytest.mark.parametrize("operation", ["create", "patch"])
async def test_user_service_rejects_fractional_values(
    fake_host, tmp_path, field, operation
):
    host, core = fake_host
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    service = _local_service("another", tmp_path)
    service[field] = 1.5
    with pytest.raises(PersonalContext.Error):
        if operation == "create":
            await host.create_fetch_service(service)
        else:
            await host.patch_fetch_service("local-notes", {field: 1.5})


@pytest.mark.asyncio
async def test_error_language_cached_until_master_reenabled(fake_host, monkeypatch):
    host, core = fake_host
    language = {"preferred_language": "en"}
    monkeypatch.setattr(host_module, "get_config", lambda: dict(language))
    await host.set_master_enabled(True)
    assert host.error_language == "en"
    language["preferred_language"] = "zh"
    await host.get_status()
    assert host.error_language == "en"
    await host.set_master_enabled(True)
    assert host.error_language == "en"
    await host.set_master_enabled(False)
    await host.set_master_enabled(True)
    assert host.error_language == "zh"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "language,expected", [("zh", "名称已存在"), ("en", "already exists")]
)
async def test_duplicate_service_error_has_localized_reason(
    fake_host, tmp_path, language, expected
):
    host, core = fake_host
    host._error_language = language
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    with pytest.raises(PersonalContext.Error) as caught:
        await host.create_fetch_service(_local_service("local-notes", tmp_path))
    assert expected in host.localize_error(caught.value)


@pytest.mark.asyncio
async def test_run_history_errors_are_localized_without_changing_contract(fake_host):
    host, core = fake_host
    host._error_language = "zh"
    record = {
        "run_id": "r1",
        "last_error": "credential=hidden",
        "item_errors": [
            {"item_ref": "doc", "code": 154002, "message": "raw IO", "failed_at": "now"}
        ],
    }

    async def run_status(*args, **kwargs):
        return {"services": {"s1": {"runs": [record]}}}

    core.get_fetch_run_status = run_status
    result = await host.get_fetch_run_status()
    translated = result["services"]["s1"]["runs"][0]
    assert "重试" in translated["last_error"]
    assert "文件" in translated["item_errors"][0]["message"]
    assert set(translated) == set(record)
    assert record["last_error"] == "credential=hidden"


@pytest.mark.asyncio
async def test_authorization_result_error_is_localized(fake_host, tmp_path):
    host, core = fake_host
    host._error_language = "zh"
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    core.authorization_status_result["error"] = "[154003] network token=private"
    result = await host.get_authorization_status("feishu")
    assert "数据来源" in result["error"]
    assert "private" not in result["error"]


@pytest.mark.asyncio
async def test_snapshot_errors_localized_without_mutating_core(fake_host):
    host, core = fake_host
    host._error_language = "zh"
    core.snapshot_result = PersonalContext.Status(
        configured=True,
        collection_enabled=False,
        agent_use_enabled=False,
        state="FAILED",
        pipeline_running=False,
        pipeline_queue_size=0,
        fetch_service_states={"source": "FAILED"},
        fetch_service_errors={"source": "[154003] raw provider error"},
        context_root="context",
        context_ready=False,
        last_error={
            "code": 154006,
            "status": "CONTEXT_PROACTIVE_RUNTIME_TIMEOUT",
            "message": "raw stop error",
            "operation": "stop",
        },
    )
    status = await host.get_status()
    assert status.state == "FAILED"
    assert status.collection_enabled is False
    assert "超时" in status.last_error["message"]
    assert "数据来源" in status.fetch_service_errors["source"]
    assert core.snapshot_result.last_error["message"] == "raw stop error"


@pytest.mark.parametrize(
    "config,expected",
    [
        ({}, "zh"),
        ({"preferred_language": "en"}, "en"),
        ({"preferred_language": "de"}, "zh"),
    ],
)
def test_host_initial_language_uses_host_default(
    tmp_path, monkeypatch, config, expected
):
    monkeypatch.setattr(host_module, "get_config", lambda: dict(config))
    assert PersonalContextHostAPI(home=tmp_path).error_language == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("run_state", ["idle", "running", "stopping"])
async def test_runtime_patch_stop_failure_preserves_disabled_intent(
    fake_host, tmp_path, run_state
):
    host, core = fake_host
    await host.configure(_config(enabled=True, root_dir=tmp_path))
    core.snapshot_result = SimpleNamespace(
        state="RUNNING", fetch_run_progress={"local-notes": {"run_state": run_state}}
    )
    core.calls.clear()
    core.deactivate_error = host_module._host_error(
        "timeout", status_name="CONTEXT_PROACTIVE_RUNTIME_TIMEOUT"
    )
    with pytest.raises(PersonalContext.Error):
        await host.patch_runtime_config({"collection_enabled": False})
    assert host._stored_config["collection_enabled"] is False
    assert host._config.collection_enabled is False
    assert yaml.safe_load(host._config_path.read_bytes())["collection_enabled"] is False
    assert "activate_runtime" not in [name for name, _ in core.calls]
    assert "start_collection" not in [name for name, _ in core.calls]


@pytest.mark.asyncio
async def test_runtime_patch_stop_failure_does_not_claim_other_fields_applied(fake_host, tmp_path, monkeypatch):
    host, core = fake_host
    _pin_models(monkeypatch, [_model_entry("test-model")])
    await host.configure(_config(enabled=True, root_dir=tmp_path))
    core.snapshot_result = SimpleNamespace(state="RUNNING")
    core.deactivate_error = host_module._host_error(
        "timeout", status_name="CONTEXT_PROACTIVE_RUNTIME_TIMEOUT"
    )
    with pytest.raises(PersonalContext.Error):
        await host.patch_runtime_config({"collection_enabled": False, "strategy_profile": "balanced"})
    assert host._stored_config["strategy_profile"] == "rules"
    assert host._config.strategy_profile == core.configured.strategy_profile == "rules"
    assert yaml.safe_load(host._config_path.read_bytes())["strategy_profile"] == "rules"
    assert host._stored_config["collection_enabled"] is False


@pytest.mark.asyncio
async def test_repeated_disabled_patch_retries_unfinished_stop(fake_host, tmp_path):
    host, core = fake_host
    await host.configure(_config(enabled=True, root_dir=tmp_path))
    core.snapshot_result = SimpleNamespace(state="RUNNING")
    core.deactivate_error = host_module._host_error(
        "timeout", status_name="CONTEXT_PROACTIVE_RUNTIME_TIMEOUT"
    )
    with pytest.raises(PersonalContext.Error):
        await host.patch_runtime_config({"collection_enabled": False})
    core.snapshot_result = SimpleNamespace(state="FAILED", pipeline_running=True)
    core.calls.clear()
    await host.patch_runtime_config({"collection_enabled": False})
    assert ("stop_collection", 60.0) in core.calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "language,expected", [("zh", "采集已关闭"), ("en", "collection is disabled")]
)
async def test_disabled_collection_error_uses_explicit_reason(
    fake_host, tmp_path, language, expected
):
    host, core = fake_host
    host._error_language = language
    await host.configure(_config(enabled=False, root_dir=tmp_path))
    error = host_module._host_error(
        "deliberately unrelated text", status_name="CONTEXT_PROACTIVE_STATE_INVALID"
    )

    async def reject_run(**kwargs):
        raise error

    core.run_fetch = reject_run
    with pytest.raises(PersonalContext.Error) as caught:
        await host.run_fetch()
    assert expected in host.localize_error(caught.value)
    assert caught.value.code == 154001

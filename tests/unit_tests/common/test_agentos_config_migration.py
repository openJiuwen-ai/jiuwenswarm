# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Runtime preparation must preserve deployment-owned AgentOS configuration."""

import os
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest
import portalocker
from ruamel.yaml import YAML

from jiuwenswarm.agentos_migration import migrate, refresh_deploy_owned
from tests.unit_tests.test_agentos_migration import _legacy_config, _read, _rendered_template, _write

from jiuwenswarm.common import config as config_module
from jiuwenswarm.common import utils as common_utils
from jiuwenswarm.common import paths


PACKAGE_ROOT = Path(common_utils.__file__).resolve().parent.parent


@pytest.fixture
def runtime_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("jiuwenswarm.common.version.get_runtime_version", lambda: "0.2.8b1")
    monkeypatch.setattr("jiuwenswarm.common.version.get_runtime_build_date", lambda: "2026-10-26")
    package_root = tmp_path / "package"
    resources = package_root / "resources"
    template_workspace = resources / "agent" / "workspace"
    template_workspace.mkdir(parents=True)
    (resources / "config.yaml").write_bytes(
        (PACKAGE_ROOT / "resources" / "config.yaml").read_bytes()
    )
    (resources / ".env.template").write_text("", encoding="utf-8")
    with zipfile.ZipFile(template_workspace / "mcp_builtins_v0.2.zip", "w") as seed:
        seed.writestr("mcp_builtins/.mcp_builtins_version", "v0.2")

    workspace = tmp_path / "runtime"
    (workspace / "config").mkdir(parents=True)
    monkeypatch.setattr(paths, "find_package_root", lambda: package_root)
    monkeypatch.setattr(paths, "get_user_workspace_dir", lambda: workspace)
    # profile 契约：paths 侧解析（get_agent_root_dir 链）同步重定向
    monkeypatch.setattr("jiuwenswarm.common.paths._workspace_base_dir", workspace)
    monkeypatch.setattr(common_utils, "_install_default_builtin_skills", lambda **_kwargs: None)
    monkeypatch.setattr(common_utils, "ensure_default_builtin_skills", lambda: None)
    return workspace


@pytest.mark.parametrize(
    ("mcp_state", "config_version"),
    [("ready", None), ("missing", "old-version"), ("outdated", "old-version")],
)
def test_agentos_runtime_preserves_yuanrong_config(
    runtime_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    mcp_state: str,
    config_version: str | None,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    deployment_template = (
        PACKAGE_ROOT.parent / "deploy" / "adx" / "conf"
        / "gateway-config.template.yaml"
    )
    deployed = YAML().load(deployment_template.read_text(encoding="utf-8"))
    deployed["gateway"]["cron"]["store_backend"] = "etcd"
    deployed["gateway"]["cron"]["etcd_endpoints"] = "http://192.0.2.10:2379"
    deployed["gateway"]["cron"]["etcd_prefix"] = "/agentos/custom/cron/"
    if config_version is not None:
        deployed["config_version"] = config_version
    config_path = runtime_workspace / "config" / "config.yaml"
    config_module.dump_yaml_round_trip(config_path, deployed)
    original_config = config_path.read_bytes()

    installed = runtime_workspace / "profile" / "agent" / "workspace" / "mcp" / "mcp_builtins"
    if mcp_state != "missing":
        installed.mkdir(parents=True)
        installed_version = "v0.2" if mcp_state == "ready" else "v0.1"
        (installed / ".mcp_builtins_version").write_text(installed_version, encoding="utf-8")

    common_utils.prepare_runtime_workspace(cleanup_stale_descs=False)

    assert config_path.read_bytes() == original_config
    assert (installed / ".mcp_builtins_version").read_text(encoding="utf-8") == "v0.2"


def test_personal_runtime_still_migrates_config(
    runtime_workspace: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)
    config_path = runtime_workspace / "config" / "config.yaml"
    config_path.write_text(
        "# operator configuration\n"
        "preferred_language: en  # keep this choice\n"
        "operator_extra:\n"
        "  nested: keep\n"
        "react:\n"
        "  answer_chunk_size: 300\n"
        "gateway:\n"
        "  cron:\n"
        "    store_backend: file\n"
        "  agent_client:\n"
        "    type: websocket\n",
        encoding="utf-8",
    )

    common_utils.prepare_runtime_workspace(cleanup_stale_descs=False)

    migrated = config_module.load_yaml_round_trip(config_path)
    assert migrated["config_version"] == "0.2.8b1 · 2026-10-26"
    assert migrated["preferred_language"] == "en"
    assert migrated["react"]["answer_chunk_size"] == 300
    assert "context_engine_config" in migrated["react"]
    assert migrated["gateway"]["agent_client"]["type"] == "websocket"
    assert migrated["gateway"]["cron"]["store_backend"] == "file"
    assert migrated["operator_extra"]["nested"] == "keep"
    assert migrated["sandbox"]["enabled"] is False
    assert migrated["sandbox"]["startup_mode"] == "internal"
    written = config_path.read_text(encoding="utf-8")
    assert "# operator configuration" in written
    assert "# keep this choice" in written


@pytest.mark.parametrize(("sandbox", "added"), [
    ({"type": "jiuwenbox", "control_token_path": "existing-token"}, {}),
    ({"startup_mode": "external", "enabled": True}, {}),
    ({"startup_mode": "internal", "enabled": False}, {"use_random_token": True}),
    ({"startup_mode": "internal", "token": "configured-token"}, {}),
    ({"startup_mode": "internal", "use_random_token": False}, {}),
])
def test_personal_template_preserves_existing_sandbox_routing_and_auth(tmp_path, monkeypatch, sandbox, added):
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "")
    monkeypatch.setattr(config_module.sys, "platform", "win32")
    path = tmp_path / "existing.yaml"
    config_module.dump_yaml_round_trip(path, {"sandbox": sandbox})

    config_module.migrate_config_from_template(PACKAGE_ROOT / "resources" / "config.yaml", path)

    assert config_module.load_yaml_round_trip(path)["sandbox"] == sandbox | added


def test_personal_workspace_seeds_a_disabled_sandbox_that_can_be_enabled(tmp_path: Path) -> None:
    script = """
from jiuwenswarm.common.paths import get_config_file, get_user_workspace_dir

template = get_config_file()
assert template.parent.name == "resources"
original = template.read_bytes()

import jiuwenswarm.app
from jiuwenswarm.common import config

config_path = get_user_workspace_dir() / "config" / "config.yaml"
assert config.CONFIG_YAML_PATH == get_config_file() == config_path
assert config.load_yaml_round_trip(config_path)["sandbox"]["enabled"] is False
config.update_sandbox_runtime({"enabled": True})
config.update_sandbox_endpoint("http://sandbox.invalid:8431", "jiuwenbox")
assert config.get_sandbox_runtime()["enabled"] is True
assert config.get_sandbox_endpoint()["url"] == "http://sandbox.invalid:8431"
assert config.resolve_sandbox_api_token()
assert template.read_bytes() == original
"""
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "LOCALAPPDATA": str(tmp_path / "local"),
        "JIUWENSWARM_DATA_DIR": str(tmp_path / "runtime"),
        "JIUWENSWARM_RUNTIME_PROFILE": "",
    }
    env.pop("JIUWENSWARM_CONFIG_DIR", None)
    env.pop("JIUWENSWARM_RUNTIME_WORKSPACE_READY", None)
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=PACKAGE_ROOT.parent, env=env,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "lock_error",
    [TimeoutError("config write lock timed out"), portalocker.exceptions.LockException("lock busy")],
)
def test_runtime_workspace_retries_migration_after_mcp_repair_lock_error(
    runtime_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    lock_error: Exception,
) -> None:
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)
    config_path = runtime_workspace / "config" / "config.yaml"
    config_path.write_text("operator_extra: keep\n", encoding="utf-8")
    warnings: list[str] = []
    monkeypatch.setattr(
        paths.logger,
        "warning",
        lambda message, error: warnings.append(message % error),
    )

    def raise_lock_error(*_args: Path) -> bool:
        raise lock_error

    config_module_migrate = config_module.migrate_config_from_template
    monkeypatch.setattr(config_module, "migrate_config_from_template", raise_lock_error)
    common_utils.prepare_runtime_workspace(cleanup_stale_descs=False)

    assert (runtime_workspace / "profile" / "agent" / "workspace" / "mcp" / "mcp_builtins").is_dir()
    assert len(warnings) == 1
    assert "获取配置写锁失败" in warnings[0]
    assert "config_version" not in config_module.load_yaml_round_trip(config_path)

    monkeypatch.setattr(config_module, "migrate_config_from_template", config_module_migrate)
    common_utils.prepare_runtime_workspace(cleanup_stale_descs=False)
    migrated = config_module.load_yaml_round_trip(config_path)
    assert migrated["operator_extra"] == "keep"
    assert migrated["config_version"] == "0.2.8b1 · 2026-10-26"


def test_model_custom_header_named_image_env_is_preserved(tmp_path, monkeypatch):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "models:\n"
        "  example:\n"
        "    model_client_config:\n"
        "      custom_headers:\n"
        "        image_env: ${TEST_MODEL_HEADER}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "get_config_file", lambda: config_path)
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "")
    monkeypatch.setenv("TEST_MODEL_HEADER", "preview")

    headers = config_module.get_config()["models"]["example"]["model_client_config"]["custom_headers"]

    assert headers == {"image_env": "preview"}


@pytest.mark.parametrize('mode', [0o600, 0o640])
def test_agentos_config_updates_keep_the_prepared_mode(tmp_path, monkeypatch, mode):
    from jiuwenswarm.common.config import dump_yaml_round_trip

    monkeypatch.setenv('JIUWENSWARM_RUNTIME_PROFILE', 'agentos')
    path = tmp_path / 'config.yaml'
    path.write_text('models: {}\n')
    path.chmod(mode)
    dump_yaml_round_trip(path, {'models': {'defaults': []}})
    assert path.stat().st_mode & 0o777 == mode


def test_refresh_deploy_owned_updates_adx_connection(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    gateway_dir = workspace / "config"
    config = _legacy_config()
    config["gateway"]["adx"] = {"ingress_url": "https://old.example", "http_timeout": 7}
    target = _write(gateway_dir / "config-gateway.yaml", config)
    template = _rendered_template()
    template["gateway"]["adx"] = {
        "ingress_url": "https://new.example",
        "tenant": "agentos",
        "token_env": "ADX_TOKEN",
        "builtin_image": "agentos-supervisor:v1",
        "runtime_class": "supervisor",
        "http_timeout": 60,
    }
    rendered = _write(tmp_path / "rendered.yaml", template)

    report = refresh_deploy_owned(workspace=workspace, rendered_template=rendered)

    assert report["status"] == "refreshed"
    assert _read(target)["gateway"]["adx"] == {**template["gateway"]["adx"], "http_timeout": 7}


def test_migrate_preserves_previous_gateway_config(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    shared_config = _write(workspace / "config" / "config.yaml", _legacy_config())
    previous = _legacy_config()
    previous["channels"]["feishu"]["apps"][0]["app_id"] = "cli_gateway"
    previous_config = _write(workspace / "infra" / "config" / "config.yaml", previous)
    rendered = _write(tmp_path / "rendered.yaml", _rendered_template())

    user_env = shared_config.with_name('.env')
    user_env.write_text('MODEL_NAME=prepared\n')
    shared_config.chmod(0o600)
    report = migrate(workspace=workspace, rendered_template=rendered)

    assert report["status"] == "migrated"
    assert report["legacy"] == str(previous_config)
    migrated = _read(workspace / "config" / "config-gateway.yaml")
    assert migrated["channels"]["feishu"]["apps"][0]["app_id"] == "cli_gateway"
    assert migrated["gateway"]["agentos"]["registry"]["endpoint"] == "http://new-vip:4003"
    assert _read(shared_config) == _legacy_config()
    assert _read(previous_config) == previous
    assert shared_config.stat().st_mode & 0o777 == 0o600
    assert user_env.read_text() == 'MODEL_NAME=prepared\n'

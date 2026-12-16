# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from pathlib import Path

import pytest
import yaml

from jiuwenswarm.common import utils
from jiuwenswarm.common.utils import CopyDiffResult
from jiuwenswarm.common import paths


def _write_yaml(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(value, sort_keys=False), encoding="utf-8")


def test_install_gateway_config_projects_legacy_values(
    tmp_path: Path, monkeypatch,
) -> None:
    template = tmp_path / "gateway-template.yaml"
    legacy = tmp_path / "legacy.yaml"
    _write_yaml(template, {
        "gateway": {"agent_client": {"type": "websocket"}, "cron": {"store_backend": "file"}},
        "hooks": {"disable_all_hooks": False},
    })
    _write_yaml(legacy, {
        "gateway": {"agent_client": {"type": "http"}, "cron": {"store_backend": "etcd"}},
        "hooks": {"disable_all_hooks": True},
        "models": {"defaults": [{"api_key": "secret"}]},
    })
    monkeypatch.setattr(paths, "get_gateway_config_template", lambda: template)

    workspace = tmp_path / "workspace"
    utils._install_gateway_config(
        workspace,
        legacy,
        overwrite=False,
        cumulative_diff=CopyDiffResult([], [], []),
    )

    generated = yaml.safe_load(
        (workspace / "config" / "config-gateway.yaml").read_text(encoding="utf-8")
    )
    assert generated["gateway"]["agent_client"]["type"] == "http"
    assert generated["gateway"]["cron"]["store_backend"] == "etcd"
    assert generated["hooks"]["disable_all_hooks"] is True
    assert "models" not in generated


def test_install_gateway_config_migrates_only_gateway_hooks(
    tmp_path: Path, monkeypatch,
) -> None:
    template = tmp_path / "gateway-template.yaml"
    legacy = tmp_path / "legacy.yaml"
    _write_yaml(template, {"hooks": {"disable_all_hooks": False}})
    _write_yaml(legacy, {
        "hooks": {
            "disable_all_hooks": True,
            "SessionStart": [{"matcher": "*", "hooks": [{"type": "command"}]}],
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "prompt"}]}],
        },
    })
    monkeypatch.setattr(paths, "get_gateway_config_template", lambda: template)

    workspace = tmp_path / "workspace"
    utils._install_gateway_config(
        workspace,
        legacy,
        overwrite=False,
        cumulative_diff=CopyDiffResult([], [], []),
    )

    generated = yaml.safe_load(
        (workspace / "config" / "config-gateway.yaml").read_text(encoding="utf-8")
    )
    assert generated["hooks"]["disable_all_hooks"] is True
    assert generated["hooks"]["SessionStart"] == [
        {"matcher": "*", "hooks": [{"type": "command"}]}
    ]
    assert "PreToolUse" not in generated["hooks"]


def test_install_gateway_config_preserves_gateway_owned_keys(
    tmp_path: Path, monkeypatch,
) -> None:
    template = tmp_path / "gateway-template.yaml"
    legacy = tmp_path / "legacy.yaml"
    _write_yaml(template, {
        "extensions": {"extension_dirs": ""},
        "hooks": {"disable_all_hooks": False},
        "modes": {"team": {"jiuwen_team": {"enable_swarmflow": False}}},
    })
    _write_yaml(legacy, {
        "extensions": {
            "install_dir": "/old/extensions",
            "data_dir": "/old/data",
            "store_dir": "/old/store",
            "state_dir": "/old/state",
            "install_report": {"poll_interval_ms": 1000},
        },
        "models": {"login_model_settings": {"m": {"context_window": 8192}}},
        "modes": {"team": {"jiuwen_team": {
            "swarmflow_budget": 500000,
            "external_cli_path_histories": ["/old/bin"],
        }}},
    })
    monkeypatch.setattr(paths, "get_gateway_config_template", lambda: template)

    workspace = tmp_path / "workspace"
    utils._install_gateway_config(
        workspace,
        legacy,
        overwrite=False,
        cumulative_diff=CopyDiffResult([], [], []),
    )

    generated = yaml.safe_load(
        (workspace / "config" / "config-gateway.yaml").read_text(encoding="utf-8")
    )
    assert generated["extensions"]["install_dir"] == "/old/extensions"
    assert generated["extensions"]["data_dir"] == "/old/data"
    assert generated["extensions"]["install_report"] == {"poll_interval_ms": 1000}
    assert generated["models"]["login_model_settings"] == {
        "m": {"context_window": 8192}
    }
    assert generated["modes"]["team"]["jiuwen_team"]["swarmflow_budget"] == 500000
    assert generated["modes"]["team"]["jiuwen_team"]["external_cli_path_histories"] == [
        "/old/bin"
    ]


def test_install_gateway_config_keeps_existing_gateway_file(
    tmp_path: Path, monkeypatch,
) -> None:
    template = tmp_path / "gateway-template.yaml"
    _write_yaml(template, {"gateway": {"agent_client": {"type": "websocket"}}})
    monkeypatch.setattr(paths, "get_gateway_config_template", lambda: template)

    workspace = tmp_path / "workspace"
    existing = workspace / "config" / "config-gateway.yaml"
    _write_yaml(existing, {"gateway": {"agent_client": {"type": "http"}}})

    utils._install_gateway_config(
        workspace,
        None,
        overwrite=False,
        cumulative_diff=CopyDiffResult([], [], []),
    )

    generated = yaml.safe_load(existing.read_text(encoding="utf-8"))
    assert generated["gateway"]["agent_client"]["type"] == "http"


def test_install_gateway_config_merges_template_keys(
    tmp_path: Path, monkeypatch,
) -> None:
    template = tmp_path / "gateway-template.yaml"
    _write_yaml(template, {
        "gateway": {"agent_client": {"type": "websocket"}},
        "proactive_recommendation": {"enabled": False},
    })
    monkeypatch.setattr(paths, "get_gateway_config_template", lambda: template)

    workspace = tmp_path / "workspace"
    existing = workspace / "config" / "config-gateway.yaml"
    _write_yaml(existing, {
        "gateway": {"agent_client": {"type": "http"}},
        "custom_operator_key": "keep",
    })

    utils._install_gateway_config(
        workspace,
        None,
        overwrite=False,
        cumulative_diff=CopyDiffResult([], [], []),
    )

    generated = yaml.safe_load(existing.read_text(encoding="utf-8"))
    assert generated["gateway"]["agent_client"]["type"] == "http"
    assert generated["proactive_recommendation"]["enabled"] is False
    assert generated["custom_operator_key"] == "keep"


def test_ensure_gateway_config_creates_missing_file(
    tmp_path: Path, monkeypatch,
) -> None:
    template = tmp_path / "gateway-template.yaml"
    stock_dirs = "${EXTENSION_DIRS:-agent_gateway/extensions}"
    _write_yaml(template, {
        "gateway": {"agent_client": {"type": "websocket"}},
        "extensions": {"extension_dirs": stock_dirs},
    })
    workspace = tmp_path / "workspace"
    _write_yaml(workspace / "config" / "config.yaml", {"models": {}})
    monkeypatch.setattr(paths, "get_gateway_config_template", lambda: template)

    assert utils.ensure_gateway_config(workspace) is True
    generated = yaml.safe_load(
        (workspace / "config" / "config-gateway.yaml").read_text(encoding="utf-8")
    )
    assert generated["gateway"]["agent_client"]["type"] == "websocket"
    assert generated["extensions"]["extension_dirs"] == f"{stock_dirs};jiuwenswarm/extensions"


@pytest.mark.parametrize("legacy_dirs", [
    "${EXTENSION_DIRS:-}",
    "${EXTENSION_DIRS:-jiuwenswarm/extensions}",
])
def test_ensure_gateway_config_migrates_legacy_extension_dirs(
    tmp_path: Path, monkeypatch, legacy_dirs,
) -> None:
    template = tmp_path / "gateway-template.yaml"
    _write_yaml(template, {"extensions": {"extension_dirs": "${EXTENSION_DIRS:-agent_gateway/extensions}"}})
    workspace = tmp_path / "workspace"
    _write_yaml(workspace / "config" / "config.yaml", {"extensions": {"extension_dirs": legacy_dirs}})
    monkeypatch.setattr(paths, "get_gateway_config_template", lambda: template)

    assert utils.ensure_gateway_config(workspace) is True
    generated = yaml.safe_load(
        (workspace / "config" / "config-gateway.yaml").read_text(encoding="utf-8")
    )
    assert generated["extensions"]["extension_dirs"] == "${EXTENSION_DIRS:-};jiuwenswarm/extensions"


def test_ensure_gateway_config_merges_existing_file(
    tmp_path: Path, monkeypatch,
) -> None:
    template = tmp_path / "gateway-template.yaml"
    _write_yaml(template, {
        "gateway": {"agent_client": {"type": "websocket"}},
        "proactive_recommendation": {"enabled": False},
    })
    workspace = tmp_path / "workspace"
    existing = workspace / "config" / "config-gateway.yaml"
    _write_yaml(existing, {"gateway": {"agent_client": {"type": "http"}}})
    monkeypatch.setattr(paths, "get_gateway_config_template", lambda: template)

    assert utils.ensure_gateway_config(workspace) is True
    generated = yaml.safe_load(existing.read_text(encoding="utf-8"))
    assert generated["gateway"]["agent_client"]["type"] == "http"
    assert generated["proactive_recommendation"]["enabled"] is False


def test_ensure_gateway_config_skips_agentos(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "workspace"
    monkeypatch.setattr(utils, "is_agentos_runtime", lambda: True)

    assert utils.ensure_gateway_config(workspace) is False
    assert not (workspace / "config" / "config-gateway.yaml").exists()


def test_gateway_config_file_uses_shared_config_dir(tmp_path: Path, monkeypatch) -> None:
    from jiuwenswarm.common import paths

    monkeypatch.setattr(paths, "get_user_workspace_dir", lambda: tmp_path)
    assert paths.get_gateway_config_file() == tmp_path / "config" / "config-gateway.yaml"


def test_gateway_config_dir_honors_environment_override(
    tmp_path: Path, monkeypatch,
) -> None:
    custom = tmp_path / "custom-gateway"
    monkeypatch.setenv("JIUWENSWARM_GATEWAY_CONFIG_DIR", str(custom))

    assert paths.get_gateway_config_file() == custom / "config-gateway.yaml"


_UPDATER_DEFAULTS = {
    "desktop_release_api_type": "gitcode",
    "repo_owner": "openJiuwen",
    "repo_name": "jiuwenswarm",
    "release_api_url": "",
    "timeout_seconds": 20,
}


def _updater_workspace(tmp_path, monkeypatch, gateway_overrides):
    workspace = tmp_path / "workspace"
    legacy = workspace / "config" / "config.yaml"
    gateway = workspace / "config" / "config-gateway.yaml"
    template = tmp_path / "gateway-template.yaml"
    _write_yaml(template, {"updater": _UPDATER_DEFAULTS})
    _write_yaml(legacy, {
        "preferred_language": "zh",
        "updater": {
            **_UPDATER_DEFAULTS,
            "repo_owner": "legacy",
            "release_api_url": "https://legacy.example",
            "timeout_seconds": 45,
        },
    })
    if gateway_overrides is not None:
        _write_yaml(gateway, {"updater": {**_UPDATER_DEFAULTS, **gateway_overrides}})
    monkeypatch.setattr(paths, "get_gateway_config_template", lambda: template)
    return workspace, legacy, gateway, template


@pytest.mark.parametrize(
    ("gateway_overrides", "expected_timeout"),
    [
        pytest.param(None, 45, id="new-gateway-config"),
        pytest.param({}, 45, id="gateway-defaults"),
        pytest.param({"timeout_seconds": 60}, 60, id="gateway-timeout-override"),
        pytest.param(
            {"repo_owner": None, "release_api_url": None, "timeout_seconds": None},
            45,
            id="null-gateway-fields",
        ),
        pytest.param({"repo_owner": "", "desktop_release_api_type": ""}, 45, id="empty-gateway-source"),
    ],
)
def test_startup_migrates_legacy_release_source(tmp_path, monkeypatch, gateway_overrides, expected_timeout):
    workspace, legacy, gateway, _ = _updater_workspace(tmp_path, monkeypatch, gateway_overrides)

    assert utils.ensure_gateway_config(workspace)
    assert yaml.safe_load(legacy.read_text()) == {"preferred_language": "zh"}
    updater = yaml.safe_load(gateway.read_text())["updater"]
    assert updater["repo_owner"] == "legacy"
    assert updater["release_api_url"] == "https://legacy.example"
    assert updater["timeout_seconds"] == expected_timeout


def test_startup_keeps_custom_gateway_release_source(tmp_path, monkeypatch):
    workspace, legacy, gateway, _ = _updater_workspace(tmp_path, monkeypatch, {"repo_owner": "gateway"})

    assert utils.ensure_gateway_config(workspace)
    assert "updater" not in yaml.safe_load(legacy.read_text())
    updater = yaml.safe_load(gateway.read_text())["updater"]
    assert updater["repo_owner"] == "gateway"
    assert updater["release_api_url"] == ""
    assert updater["timeout_seconds"] == 45


@pytest.mark.parametrize("gateway_overrides", [None, {}])
def test_restart_keeps_reset_source_after_legacy_cleanup_failure(tmp_path, monkeypatch, gateway_overrides):
    from agent_gateway.common import config as gateway_config
    from agent_gateway.common.updater import DEFAULT_SOURCE_CONFIG
    from jiuwenswarm.common import config as swarm_config

    workspace, legacy, gateway, _ = _updater_workspace(tmp_path, monkeypatch, gateway_overrides)

    def fail_cleanup(*_):
        raise OSError("test cleanup failure")

    with monkeypatch.context() as context:
        context.setattr(swarm_config, "dump_yaml_round_trip", fail_cleanup)
        assert utils.ensure_gateway_config(workspace)

    assert "updater" in yaml.safe_load(legacy.read_text())
    assert yaml.safe_load(gateway.read_text())["updater"]["repo_owner"] == "legacy"
    monkeypatch.setattr(gateway_config, "CONFIG_YAML_PATH", gateway)
    gateway_config.update_updater_in_config(dict(DEFAULT_SOURCE_CONFIG))

    assert utils.ensure_gateway_config(workspace)
    assert "updater" not in yaml.safe_load(legacy.read_text())
    updater = yaml.safe_load(gateway.read_text())["updater"]
    assert updater["repo_owner"] == "openJiuwen"
    assert updater["release_api_url"] == ""


@pytest.mark.parametrize("malformed", ["- one\n- two\n", "'invalid'\n", "null\n"])
def test_updater_migration_preserves_invalid_gateway_config(tmp_path, monkeypatch, malformed):
    _, legacy, gateway, template = _updater_workspace(tmp_path, monkeypatch, {})
    gateway.write_text(malformed)
    original = legacy.read_bytes()

    utils._migrate_legacy_updater_config(legacy, gateway, template)

    assert gateway.read_text() == malformed
    assert legacy.read_bytes() == original


def test_updater_migration_keeps_legacy_source_if_gateway_write_fails(tmp_path, monkeypatch):
    from agent_gateway.common import config as gateway_config

    _, legacy, gateway, template = _updater_workspace(tmp_path, monkeypatch, {})
    original_legacy = legacy.read_bytes()
    original_gateway = gateway.read_bytes()

    def fail_write(*_):
        raise OSError("test Gateway write failure")

    monkeypatch.setattr(gateway_config, "dump_yaml_round_trip", fail_write)
    utils._migrate_legacy_updater_config(legacy, gateway, template)

    assert legacy.read_bytes() == original_legacy
    assert gateway.read_bytes() == original_gateway

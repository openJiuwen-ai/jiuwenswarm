# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from pathlib import Path

import pytest
import yaml

from jiuwenswarm.common import utils
from jiuwenswarm.common.utils import CopyDiffResult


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
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)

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
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)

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
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)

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
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)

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
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)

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
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)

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
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)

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
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)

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
    assert utils.get_gateway_config_file() == tmp_path / "config" / "config-gateway.yaml"


def test_gateway_config_dir_honors_environment_override(
    tmp_path: Path, monkeypatch,
) -> None:
    custom = tmp_path / "custom-gateway"
    monkeypatch.setenv("JIUWENSWARM_GATEWAY_CONFIG_DIR", str(custom))

    assert utils.get_gateway_config_file() == custom / "config-gateway.yaml"


def test_ensure_gateway_config_migrates_legacy_updater_overrides_into_existing_gateway(
    tmp_path: Path, monkeypatch,
) -> None:
    template = tmp_path / "gateway-template.yaml"
    _write_yaml(template, {
        "updater": {
            "enabled": True,
            "desktop_release_api_type": "gitcode",
            "repo_owner": "openJiuwen",
            "repo_name": "jiuwenswarm",
            "release_api_url": "",
        },
    })
    workspace = tmp_path / "workspace"
    legacy_path = workspace / "config" / "config.yaml"
    gateway_path = workspace / "config" / "config-gateway.yaml"
    _write_yaml(legacy_path, {
        "models": {"defaults": []},
        "updater": {
            "enabled": True,
            "desktop_release_api_type": "gitcode",
            "repo_owner": "yushi-Icy",
            "repo_name": "release-test",
            "release_api_url": "",
        },
    })
    _write_yaml(gateway_path, {
        "updater": {
            "enabled": True,
            "desktop_release_api_type": "gitcode",
            "repo_owner": "openJiuwen",
            "repo_name": "jiuwenswarm",
            "release_api_url": "",
        },
    })
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)

    assert utils.ensure_gateway_config(workspace) is True

    gateway_cfg = yaml.safe_load(gateway_path.read_text(encoding="utf-8"))
    legacy_cfg = yaml.safe_load(legacy_path.read_text(encoding="utf-8"))
    assert gateway_cfg["updater"]["repo_owner"] == "yushi-Icy"
    assert gateway_cfg["updater"]["repo_name"] == "release-test"
    assert "updater" not in legacy_cfg
    assert legacy_cfg["models"] == {"defaults": []}

    # Simulate UI "Restore Default Source" writing defaults to config-gateway.yaml:
    # restarting must keep the restored defaults rather than re-applying legacy config.
    gateway_cfg["updater"]["repo_owner"] = "openJiuwen"
    gateway_cfg["updater"]["repo_name"] = "jiuwenswarm"
    _write_yaml(gateway_path, gateway_cfg)

    assert utils.ensure_gateway_config(workspace) is True
    after_restart = yaml.safe_load(gateway_path.read_text(encoding="utf-8"))
    assert after_restart["updater"]["repo_owner"] == "openJiuwen"
    assert after_restart["updater"]["repo_name"] == "jiuwenswarm"


def test_ensure_gateway_config_preserves_custom_gateway_updater_and_prunes_legacy(
    tmp_path: Path, monkeypatch,
) -> None:
    template = tmp_path / "gateway-template.yaml"
    _write_yaml(template, {
        "updater": {
            "enabled": True,
            "desktop_release_api_type": "gitcode",
            "repo_owner": "openJiuwen",
            "repo_name": "jiuwenswarm",
            "release_api_url": "",
        },
    })
    workspace = tmp_path / "workspace"
    legacy_path = workspace / "config" / "config.yaml"
    gateway_path = workspace / "config" / "config-gateway.yaml"
    _write_yaml(legacy_path, {
        "updater": {
            "repo_owner": "stale-owner",
            "repo_name": "stale-repo",
        },
    })
    _write_yaml(gateway_path, {
        "updater": {
            "enabled": True,
            "desktop_release_api_type": "github",
            "repo_owner": "custom-owner",
            "repo_name": "custom-repo",
            "release_api_url": "",
        },
    })
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)

    assert utils.ensure_gateway_config(workspace) is True

    gateway_cfg = yaml.safe_load(gateway_path.read_text(encoding="utf-8"))
    legacy_cfg = yaml.safe_load(legacy_path.read_text(encoding="utf-8"))
    assert gateway_cfg["updater"]["desktop_release_api_type"] == "github"
    assert gateway_cfg["updater"]["repo_owner"] == "custom-owner"
    assert gateway_cfg["updater"]["repo_name"] == "custom-repo"
    assert "updater" not in (legacy_cfg or {})


def test_ensure_gateway_config_initial_creation_moves_updater_out_of_legacy_config(
    tmp_path: Path, monkeypatch,
) -> None:
    template = tmp_path / "gateway-template.yaml"
    _write_yaml(template, {
        "updater": {
            "enabled": True,
            "desktop_release_api_type": "gitcode",
            "repo_owner": "openJiuwen",
            "repo_name": "jiuwenswarm",
            "release_api_url": "",
        },
    })
    workspace = tmp_path / "workspace"
    legacy_path = workspace / "config" / "config.yaml"
    _write_yaml(legacy_path, {
        "models": {"defaults": []},
        "updater": {
            "repo_owner": "yushi-Icy",
            "repo_name": "release-test",
        },
    })
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)

    assert utils.ensure_gateway_config(workspace) is True

    gateway_cfg = yaml.safe_load(
        (workspace / "config" / "config-gateway.yaml").read_text(encoding="utf-8")
    )
    legacy_cfg = yaml.safe_load(legacy_path.read_text(encoding="utf-8"))
    assert gateway_cfg["updater"]["repo_owner"] == "yushi-Icy"
    assert gateway_cfg["updater"]["repo_name"] == "release-test"
    assert "updater" not in legacy_cfg


def test_ensure_gateway_config_prunes_default_only_legacy_updater_without_rewriting_gateway(
    tmp_path: Path, monkeypatch,
) -> None:
    template = tmp_path / "gateway-template.yaml"
    defaults = {
        "enabled": True,
        "desktop_release_api_type": "gitcode",
        "repo_owner": "openJiuwen",
        "repo_name": "jiuwenswarm",
        "release_api_url": "",
    }
    _write_yaml(template, {"updater": defaults})
    workspace = tmp_path / "workspace"
    legacy_path = workspace / "config" / "config.yaml"
    gateway_path = workspace / "config" / "config-gateway.yaml"
    _write_yaml(gateway_path, {"updater": dict(defaults)})
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)
    # Stamp gateway template metadata once so the second call tests legacy pruning alone.
    assert utils.ensure_gateway_config(workspace) is True
    before_text = gateway_path.read_text(encoding="utf-8")

    _write_yaml(legacy_path, {"models": {"defaults": []}, "updater": dict(defaults)})
    assert utils.ensure_gateway_config(workspace) is True

    assert gateway_path.read_text(encoding="utf-8") == before_text
    legacy_cfg = yaml.safe_load(legacy_path.read_text(encoding="utf-8"))
    assert "updater" not in legacy_cfg
    assert legacy_cfg["models"] == {"defaults": []}


def test_ensure_gateway_config_handles_unwritable_legacy_config_gracefully(
    tmp_path: Path, monkeypatch,
) -> None:
    from jiuwenswarm.common import config as swarm_config

    template = tmp_path / "gateway-template.yaml"
    _write_yaml(template, {
        "updater": {
            "enabled": True,
            "desktop_release_api_type": "gitcode",
            "repo_owner": "openJiuwen",
            "repo_name": "jiuwenswarm",
            "release_api_url": "",
        },
    })
    workspace = tmp_path / "workspace"
    legacy_path = workspace / "config" / "config.yaml"
    gateway_path = workspace / "config" / "config-gateway.yaml"
    _write_yaml(legacy_path, {"updater": {"repo_owner": "yushi-Icy", "repo_name": "release-test"}})
    _write_yaml(gateway_path, {
        "updater": {
            "enabled": True,
            "desktop_release_api_type": "gitcode",
            "repo_owner": "openJiuwen",
            "repo_name": "jiuwenswarm",
            "release_api_url": "",
        },
    })
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)

    def _fail_dump(*args, **kwargs):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(swarm_config, "dump_yaml_round_trip", _fail_dump)

    # Migration to config-gateway.yaml succeeds and read-only legacy cleanup does not abort startup.
    assert utils.ensure_gateway_config(workspace) is True
    gateway_cfg = yaml.safe_load(gateway_path.read_text(encoding="utf-8"))
    assert gateway_cfg["updater"]["repo_owner"] == "yushi-Icy"
    assert gateway_cfg["updater"]["repo_name"] == "release-test"


def test_install_gateway_config_handles_malformed_legacy_yaml_gracefully(
    tmp_path: Path, monkeypatch,
) -> None:
    template = tmp_path / "gateway-template.yaml"
    _write_yaml(template, {
        "updater": {
            "enabled": True,
            "desktop_release_api_type": "gitcode",
            "repo_owner": "openJiuwen",
            "repo_name": "jiuwenswarm",
            "release_api_url": "",
        },
    })
    workspace = tmp_path / "workspace"
    legacy_path = workspace / "config" / "config.yaml"
    gateway_path = workspace / "config" / "config-gateway.yaml"
    legacy_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_path.write_text("updater: [unclosed\n", encoding="utf-8")
    _write_yaml(gateway_path, {
        "updater": {
            "enabled": True,
            "desktop_release_api_type": "gitcode",
            "repo_owner": "openJiuwen",
            "repo_name": "jiuwenswarm",
            "release_api_url": "",
        },
    })
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)

    utils._install_gateway_config(
        workspace,
        legacy_path,
        overwrite=False,
        cumulative_diff=CopyDiffResult([], [], []),
    )

    gateway_cfg = yaml.safe_load(gateway_path.read_text(encoding="utf-8"))
    assert gateway_cfg["updater"]["repo_owner"] == "openJiuwen"
    assert gateway_cfg["updater"]["repo_name"] == "jiuwenswarm"


def test_template_migration_followed_by_ensure_gateway_config_preserves_legacy_updater(
    tmp_path: Path, monkeypatch,
) -> None:
    from jiuwenswarm.common.config import migrate_config_from_template

    repo_root = Path(__file__).resolve().parents[2]
    as_template = repo_root / "jiuwenswarm" / "resources" / "config.yaml"
    gw_template = tmp_path / "gateway-template.yaml"
    _write_yaml(gw_template, {
        "updater": {
            "enabled": True,
            "desktop_release_api_type": "gitcode",
            "repo_owner": "openJiuwen",
            "repo_name": "jiuwenswarm",
            "release_api_url": "",
        },
    })
    workspace = tmp_path / "workspace"
    legacy_path = workspace / "config" / "config.yaml"
    gateway_path = workspace / "config" / "config-gateway.yaml"
    _write_yaml(legacy_path, {
        "preferred_language": "zh",
        "updater": {
            "enabled": True,
            "desktop_release_api_type": "gitcode",
            "repo_owner": "yushi-Icy",
            "repo_name": "release-test",
            "release_api_url": "",
        },
    })
    _write_yaml(gateway_path, {
        "updater": {
            "enabled": True,
            "desktop_release_api_type": "gitcode",
            "repo_owner": "openJiuwen",
            "repo_name": "jiuwenswarm",
            "release_api_url": "",
        },
    })
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: gw_template)

    # Mirror startup order: AS template migration runs first, then ensure_gateway_config().
    migrate_config_from_template(as_template, legacy_path)
    assert utils.ensure_gateway_config(workspace) is True

    gateway_cfg = yaml.safe_load(gateway_path.read_text(encoding="utf-8"))
    legacy_cfg = yaml.safe_load(legacy_path.read_text(encoding="utf-8"))
    assert gateway_cfg["updater"]["repo_owner"] == "yushi-Icy"
    assert gateway_cfg["updater"]["repo_name"] == "release-test"
    assert "updater" not in legacy_cfg


def test_ensure_gateway_config_merges_non_conflicting_legacy_source_when_gateway_overrides_timeout(
    tmp_path: Path, monkeypatch,
) -> None:
    from jiuwenswarm.common import config as swarm_config

    template = tmp_path / "gateway-template.yaml"
    defaults = {
        "enabled": True,
        "desktop_release_api_type": "gitcode",
        "repo_owner": "openJiuwen",
        "repo_name": "jiuwenswarm",
        "release_api_url": "",
        "timeout_seconds": 20,
        "pypi_mirror": "https://mirrors.aliyun.com/pypi/simple/",
    }
    _write_yaml(template, {"updater": defaults})
    workspace = tmp_path / "workspace"
    legacy_path = workspace / "config" / "config.yaml"
    gateway_path = workspace / "config" / "config-gateway.yaml"
    _write_yaml(legacy_path, {
        "models": {"defaults": []},
        "updater": {
            **defaults,
            "release_api_url": "https://mirror.example.test/releases/latest",
        },
    })
    _write_yaml(gateway_path, {
        "updater": {
            **defaults,
            "timeout_seconds": 60,
        },
    })
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)

    assert utils.ensure_gateway_config(workspace) is True

    gateway_cfg = yaml.safe_load(gateway_path.read_text(encoding="utf-8"))
    legacy_cfg = yaml.safe_load(legacy_path.read_text(encoding="utf-8"))
    assert gateway_cfg["updater"]["timeout_seconds"] == 60
    assert gateway_cfg["updater"]["release_api_url"] == "https://mirror.example.test/releases/latest"
    assert gateway_cfg["updater"]["_legacy_migrated"] is True
    assert "updater" not in legacy_cfg

    monkeypatch.setenv("JIUWENSWARM_GATEWAY_CONFIG_DIR", str(gateway_path.parent))
    monkeypatch.setattr(swarm_config, "CONFIG_YAML_PATH", legacy_path)
    raw = swarm_config.get_updater_config_raw()
    assert raw["updater"]["release_api_url"] == "https://mirror.example.test/releases/latest"
    assert raw["updater"]["timeout_seconds"] == 60


def test_ensure_gateway_config_keeps_gateway_release_source_group_while_merging_independent_legacy_keys(
    tmp_path: Path, monkeypatch,
) -> None:
    template = tmp_path / "gateway-template.yaml"
    defaults = {
        "enabled": True,
        "desktop_release_api_type": "gitcode",
        "repo_owner": "openJiuwen",
        "repo_name": "jiuwenswarm",
        "release_api_url": "",
        "timeout_seconds": 20,
        "pypi_mirror": "https://mirrors.aliyun.com/pypi/simple/",
    }
    _write_yaml(template, {"updater": defaults})
    workspace = tmp_path / "workspace"
    legacy_path = workspace / "config" / "config.yaml"
    gateway_path = workspace / "config" / "config-gateway.yaml"
    _write_yaml(legacy_path, {
        "updater": {
            **defaults,
            "repo_owner": "stale-owner",
            "release_api_url": "https://stale.example.test/releases/latest",
            "timeout_seconds": 45,
        },
    })
    _write_yaml(gateway_path, {
        "updater": {
            **defaults,
            "desktop_release_api_type": "github",
            "repo_owner": "custom-owner",
            "repo_name": "custom-repo",
        },
    })
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)

    assert utils.ensure_gateway_config(workspace) is True

    gateway_cfg = yaml.safe_load(gateway_path.read_text(encoding="utf-8"))
    legacy_cfg = yaml.safe_load(legacy_path.read_text(encoding="utf-8"))
    assert gateway_cfg["updater"]["desktop_release_api_type"] == "github"
    assert gateway_cfg["updater"]["repo_owner"] == "custom-owner"
    assert gateway_cfg["updater"]["repo_name"] == "custom-repo"
    assert gateway_cfg["updater"]["release_api_url"] == ""
    assert gateway_cfg["updater"]["timeout_seconds"] == 45
    assert gateway_cfg["updater"]["_legacy_migrated"] is True
    assert "updater" not in (legacy_cfg or {})


def test_ensure_gateway_config_does_not_undo_reset_source_after_legacy_cleanup_failure(
    tmp_path: Path, monkeypatch,
) -> None:
    from agent_gateway.common import config as gw_config
    from agent_gateway.common.updater import DEFAULT_SOURCE_CONFIG
    from jiuwenswarm.common import config as swarm_config

    template = tmp_path / "gateway-template.yaml"
    defaults = {
        "enabled": True,
        "desktop_release_api_type": "gitcode",
        "repo_owner": "openJiuwen",
        "repo_name": "jiuwenswarm",
        "release_api_url": "",
        "timeout_seconds": 20,
        "pypi_mirror": "https://mirrors.aliyun.com/pypi/simple/",
        "asset_name_pattern": "",
        "asset_name_pattern_windows": "",
        "asset_name_pattern_macos": "",
        "asset_name_pattern_linux": "JiuwenSwarm-{version}.tar.gz",
    }
    _write_yaml(template, {"updater": defaults})
    workspace = tmp_path / "workspace"
    legacy_path = workspace / "config" / "config.yaml"
    gateway_path = workspace / "config" / "config-gateway.yaml"
    _write_yaml(legacy_path, {
        "models": {"defaults": []},
        "updater": {
            **defaults,
            "release_api_url": "https://old.example.test/releases/latest",
        },
    })
    _write_yaml(gateway_path, {"updater": dict(defaults)})
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)

    original_dump = swarm_config.dump_yaml_round_trip

    def _fail_dump(*args, **kwargs):
        raise OSError("temporary read-only legacy config")

    monkeypatch.setattr(swarm_config, "dump_yaml_round_trip", _fail_dump)
    assert utils.ensure_gateway_config(workspace) is True

    after_first_start = yaml.safe_load(gateway_path.read_text(encoding="utf-8"))
    assert after_first_start["updater"]["release_api_url"] == "https://old.example.test/releases/latest"
    assert after_first_start["updater"]["_legacy_migrated"] is True
    assert "updater" in yaml.safe_load(legacy_path.read_text(encoding="utf-8"))

    # Simulate UI updater.reset_source via pinned agent_gateway writer.
    monkeypatch.setattr(gw_config, "CONFIG_YAML_PATH", gateway_path)
    gw_config.update_updater_in_config(dict(DEFAULT_SOURCE_CONFIG))
    after_reset = yaml.safe_load(gateway_path.read_text(encoding="utf-8"))
    assert after_reset["updater"]["release_api_url"] == ""
    assert after_reset["updater"]["_legacy_migrated"] is True

    # Restart after legacy config becomes writable again: reset defaults must stick.
    monkeypatch.setattr(swarm_config, "dump_yaml_round_trip", original_dump)
    assert utils.ensure_gateway_config(workspace) is True

    after_restart = yaml.safe_load(gateway_path.read_text(encoding="utf-8"))
    legacy_after_restart = yaml.safe_load(legacy_path.read_text(encoding="utf-8"))
    assert after_restart["updater"]["release_api_url"] == ""
    assert after_restart["updater"]["repo_owner"] == "openJiuwen"
    assert after_restart["updater"]["repo_name"] == "jiuwenswarm"
    assert "updater" not in legacy_after_restart


def test_ensure_gateway_config_initial_creation_cleanup_failure_then_reset_and_restart(
    tmp_path: Path, monkeypatch,
) -> None:
    from agent_gateway.common import config as gw_config
    from agent_gateway.common.updater import DEFAULT_SOURCE_CONFIG
    from jiuwenswarm.common import config as swarm_config

    template = tmp_path / "gateway-template.yaml"
    defaults = {
        "enabled": True,
        "desktop_release_api_type": "gitcode",
        "repo_owner": "openJiuwen",
        "repo_name": "jiuwenswarm",
        "release_api_url": "",
        "timeout_seconds": 20,
        "pypi_mirror": "https://mirrors.aliyun.com/pypi/simple/",
        "asset_name_pattern": "",
        "asset_name_pattern_windows": "",
        "asset_name_pattern_macos": "",
        "asset_name_pattern_linux": "JiuwenSwarm-{version}.tar.gz",
    }
    _write_yaml(template, {"updater": defaults})
    workspace = tmp_path / "workspace"
    legacy_path = workspace / "config" / "config.yaml"
    gateway_path = workspace / "config" / "config-gateway.yaml"
    _write_yaml(legacy_path, {
        "models": {"defaults": []},
        "updater": {
            **defaults,
            "release_api_url": "https://initial-old.example.test/latest",
        },
    })
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)

    original_dump = swarm_config.dump_yaml_round_trip
    monkeypatch.setattr(
        swarm_config,
        "dump_yaml_round_trip",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("cleanup failed")),
    )
    assert utils.ensure_gateway_config(workspace) is True
    first_gw = yaml.safe_load(gateway_path.read_text(encoding="utf-8"))
    assert first_gw["updater"]["release_api_url"] == "https://initial-old.example.test/latest"
    assert first_gw["updater"]["_legacy_migrated"] is True
    assert "updater" in yaml.safe_load(legacy_path.read_text(encoding="utf-8"))

    monkeypatch.setattr(gw_config, "CONFIG_YAML_PATH", gateway_path)
    gw_config.update_updater_in_config(dict(DEFAULT_SOURCE_CONFIG))

    monkeypatch.setattr(swarm_config, "dump_yaml_round_trip", original_dump)
    assert utils.ensure_gateway_config(workspace) is True
    after_restart = yaml.safe_load(gateway_path.read_text(encoding="utf-8"))
    assert after_restart["updater"]["release_api_url"] == ""
    assert "updater" not in yaml.safe_load(legacy_path.read_text(encoding="utf-8"))


def test_ensure_gateway_config_reconciles_concurrent_legacy_write_before_cleanup(
    tmp_path: Path, monkeypatch,
) -> None:
    from agent_gateway.common import config as gw_config
    from jiuwenswarm.common import config as swarm_config

    template = tmp_path / "gateway-template.yaml"
    defaults = {
        "enabled": True,
        "desktop_release_api_type": "gitcode",
        "repo_owner": "openJiuwen",
        "repo_name": "jiuwenswarm",
        "release_api_url": "",
        "timeout_seconds": 20,
    }
    _write_yaml(template, {"updater": defaults})
    workspace = tmp_path / "workspace"
    legacy_path = workspace / "config" / "config.yaml"
    gateway_path = workspace / "config" / "config-gateway.yaml"
    _write_yaml(legacy_path, {
        "models": {"defaults": []},
        "updater": {
            **defaults,
            "release_api_url": "https://old.example.test/releases/latest",
        },
    })
    _write_yaml(gateway_path, {"updater": dict(defaults)})
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)

    original_gw_dump = gw_config.dump_yaml_round_trip
    injected = {"done": False}

    def _dump_and_inject_concurrent_legacy_write(path: Path, data: dict) -> None:
        original_gw_dump(path, data)
        if (
            not injected["done"]
            and path == gateway_path
            and data.get("updater", {}).get("release_api_url") == "https://old.example.test/releases/latest"
        ):
            injected["done"] = True
            with swarm_config.config_write_lock(config_path=legacy_path):
                rt = swarm_config.load_yaml_round_trip(legacy_path)
                rt["updater"]["release_api_url"] = "https://newer.example.test/releases/latest"
                swarm_config.dump_yaml_round_trip(legacy_path, rt)

    monkeypatch.setattr(gw_config, "dump_yaml_round_trip", _dump_and_inject_concurrent_legacy_write)

    assert utils.ensure_gateway_config(workspace) is True
    assert injected["done"] is True

    gateway_cfg = yaml.safe_load(gateway_path.read_text(encoding="utf-8"))
    legacy_cfg = yaml.safe_load(legacy_path.read_text(encoding="utf-8"))
    assert gateway_cfg["updater"]["release_api_url"] == "https://newer.example.test/releases/latest"
    assert gateway_cfg["updater"]["_legacy_migrated"] is True
    assert "updater" not in legacy_cfg


def test_ensure_gateway_config_keeps_legacy_section_when_gateway_verification_fails(
    tmp_path: Path, monkeypatch,
) -> None:
    template = tmp_path / "gateway-template.yaml"
    defaults = {
        "enabled": True,
        "desktop_release_api_type": "gitcode",
        "repo_owner": "openJiuwen",
        "repo_name": "jiuwenswarm",
        "release_api_url": "",
        "timeout_seconds": 20,
    }
    _write_yaml(template, {"updater": defaults})
    workspace = tmp_path / "workspace"
    legacy_path = workspace / "config" / "config.yaml"
    gateway_path = workspace / "config" / "config-gateway.yaml"
    _write_yaml(legacy_path, {
        "models": {"defaults": []},
        "updater": {
            **defaults,
            "release_api_url": "https://must-not-lose.example.test/latest",
        },
    })
    _write_yaml(gateway_path, {"updater": dict(defaults)})
    monkeypatch.setattr(utils, "get_gateway_config_template", lambda: template)
    monkeypatch.setattr(utils, "_verify_gateway_updater_recoverable", lambda *args, **kwargs: False)

    assert utils.ensure_gateway_config(workspace) is True

    legacy_cfg = yaml.safe_load(legacy_path.read_text(encoding="utf-8"))
    assert legacy_cfg["updater"]["release_api_url"] == "https://must-not-lose.example.test/latest"

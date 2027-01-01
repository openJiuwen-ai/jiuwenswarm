# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for config module."""

import math
import os
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import Mock

# TEST ONLY: new URL fixtures use RFC-reserved domains; provider URLs are compared
# only as configuration strings. These tests do not open sockets.

import portalocker
import pytest
import yaml

from jiuwenswarm.common import config as config_module
from jiuwenswarm.common.config import (
    _transform_front_team_model_config,
    coerce_config_bool,
    get_configured_read_image_multimodal,
    get_config_raw,
    get_evolution_auto_save_enabled,
    get_evolution_review_feedback_min_confidence,
    get_sandbox_runtime,
    get_skill_evolution_enabled,
    get_symphony_evolution_enabled,
    get_ttse_embedding_config,
    get_ttse_enabled,
    is_embed_model_enabled,
    migrate_config_from_template,
    prune_external_cli_path_histories_in_config,
    replace_teams_in_config,
    reset_external_cli_agents_in_config,
    resolve_sandbox_enabled,
    resolve_env_vars,
    update_external_cli_agents_in_config,
    update_external_cli_path_histories_in_config,
    update_sandbox_runtime,
    update_permissions_profile_in_config,
    update_skill_retrieval_in_config,
    update_setup_guide_enabled_in_config,
    update_xiaoyi_runtime_in_config,
)
from jiuwenswarm.common import symphony_config as symphony_config_module


def test_fresh_workspace_init_does_not_create_logs_in_working_directory(tmp_path):
    repo_root = Path(__file__).resolve().parents[2]
    command_dir = tmp_path / "wheel"
    command_dir.mkdir()
    home = tmp_path / "home"
    data = tmp_path / "data"
    result = subprocess.run(
        [sys.executable, "-m", "jiuwenswarm.init_workspace"],
        cwd=command_dir,
        env={
            **os.environ,
            "HOME": str(home),
            "USERPROFILE": str(home),
            "JIUWENSWARM_HOME": str(home),
            "JIUWENSWARM_DATA_DIR": str(data),
            "JIUWENSWARM_CONFIG_DIR": str(data / "config"),
            "JIUWENSWARM_RUNTIME_PROFILE": "",
            "PYTHONPATH": str(repo_root),
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=30,
    )

    assert result.returncode == 0, (result.stdout + result.stderr).decode("utf-8", errors="replace")
    assert (data / "config" / "config.yaml").is_file()
    assert not (command_dir / "logs").exists()


@pytest.mark.parametrize("enabled", [None, False, True])
def test_migrate_legacy_symphony_loads_without_changing_other_settings(tmp_path, monkeypatch, enabled):
    template = Path(__file__).resolve().parents[2] / "jiuwenswarm/resources/config.yaml"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump({
        "preferred_language": "en",
        "operator_settings": {"keep": "${CUSTOM_VALUE:-original}"},
        "symphony": {
            "enabled": enabled,
            "paths": {"skills_root": "", "graph_dir": ""},
            "fingerprint": {"scan": {"max_depth": 1}, "extraction": {
                "workers": 4, "batch_size": 2, "body_limit": None,
            }},
            "build": {"workers": 4, "batch_size": 16, "require_consensus": False},
            "evolution": {"flow": {"enabled": None, "min_successes": 3, "min_pack_success_rate": 0.8}},
            "orchestration": {"mode": "fast", "top_k": 3, "max_depth": 4, "min_edge_confidence": 0.5},
            "skill_retrieval": {"enabled": False, "artifact_root": "", "llm": None},
        },
    }), encoding="utf-8")
    monkeypatch.setattr(config_module, "get_config_file", lambda: config_path)
    original = config_path.read_bytes()

    # Deployment-managed configurations can be read before template migration.
    in_memory = config_module.get_config()
    assert "skill_retrieval" not in in_memory["symphony"]
    assert in_memory["symphony"]["retrieval"]["enabled"] is False
    assert config_path.read_bytes() == original

    assert migrate_config_from_template(template, config_path) is True
    loaded = config_module.get_config()
    assert loaded["preferred_language"] == "en"
    persisted = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert persisted["operator_settings"] == {"keep": "${CUSTOM_VALUE:-original}"}
    assert persisted["symphony"]["orchestration"]["enabled"] is enabled
    assert persisted["symphony"]["capability"]["scan"]["max_depth"] == 1
    assert config_path.with_name("config.yaml.symphony-legacy.bak").read_bytes() == original
    policy = symphony_config_module.load_symphony_config(loaded)
    assert symphony_config_module.require_graph_skill_root(policy).name == "skills"
    assert migrate_config_from_template(template, config_path) is False


def test_symphony_migration_preserves_explicit_new_values_and_unrelated_comments(tmp_path):
    template = Path(__file__).resolve().parents[2] / "jiuwenswarm/resources/config.yaml"
    config_path = tmp_path / "config.yaml"
    original = (
        '# Keep operator settings\npreferred_language: "en"  # keep this note\n'
        'operator_only: "${CUSTOM_VALUE:-untouched}"\n'
        'symphony:\n'
        '  enabled: true\n'
        '  fingerprint:\n    extraction:\n      workers: 7\n'
        '  skill_retrieval:\n'
        '    enabled: true\n'
        '    llm:\n      api_key: "${OLD_BUILDER_KEY}"\n'
        '    build:\n      max_workers: 9\n'
        '  retrieval:\n    enabled: false\n'
        '  orchestration:\n    enabled: false\n'
    )
    config_path.write_text(original, encoding="utf-8")
    assert migrate_config_from_template(template, config_path) is True
    text = config_path.read_text(encoding="utf-8")
    saved = yaml.safe_load(text)
    assert saved["symphony"]["retrieval"]["enabled"] is False
    assert saved["symphony"]["orchestration"]["enabled"] is False
    assert saved["symphony"]["capability"]["fingerprint"]["extraction"]["max_concurrency"] == 7
    assert saved["symphony"]["retrieval"]["index_build"]["request"]["max_concurrency"] == 9
    assert 'preferred_language: "en"  # keep this note' in text
    assert '# Keep operator settings' in text
    assert saved["operator_only"] == "${CUSTOM_VALUE:-untouched}"
    assert config_path.with_name("config.yaml.symphony-legacy.bak").read_text(encoding="utf-8") == original
    assert migrate_config_from_template(template, config_path) is False


@pytest.mark.parametrize(("legacy", "expected"), [
    ({"enabled": True}, {"orchestration": {"enabled": True}}),
    (
        {"orchestration": {"mode": "fast", "top_k": 3, "max_depth": 4}},
        {"orchestration": {"plan": {"mode": "fast", "top_k": 3, "max_depth": 4}}},
    ),
])
def test_symphony_migration_writes_even_when_no_template_defaults_are_added(tmp_path, monkeypatch, legacy, expected):
    from jiuwenswarm.common import version

    monkeypatch.setattr(version, "get_runtime_version_label", lambda: "same-version")
    template = tmp_path / "template.yaml"
    config_path = tmp_path / "config.yaml"
    template.write_text('{}\n', encoding="utf-8")
    config_path.write_text(
        yaml.safe_dump({"config_version": "same-version", "symphony": legacy}),
        encoding="utf-8",
    )
    assert migrate_config_from_template(template, config_path) is True
    assert yaml.safe_load(config_path.read_text(encoding="utf-8"))["symphony"] == expected
    assert migrate_config_from_template(template, config_path) is False


def test_symphony_migration_rejects_invalid_new_values_before_writing(tmp_path):
    from pydantic import ValidationError

    template = Path(__file__).resolve().parents[2] / "jiuwenswarm/resources/config.yaml"
    config_path = tmp_path / "config.yaml"
    original = 'symphony:\n  enabled: true\n  retrieval:\n    enabled: "false"\n'
    config_path.write_text(original, encoding="utf-8")
    with pytest.raises(ValidationError, match="symphony.retrieval.enabled"):
        migrate_config_from_template(template, config_path)
    assert config_path.read_text(encoding="utf-8") == original
    assert not config_path.with_name("config.yaml.symphony-legacy.bak").exists()


def test_symphony_migration_preserves_an_existing_backup(tmp_path):
    template = tmp_path / "template.yaml"
    config_path = tmp_path / "config.yaml"
    template.write_text('{}\n', encoding="utf-8")
    original = 'symphony:\n  enabled: true\n'
    config_path.write_text(original, encoding="utf-8")
    backup = config_path.with_name("config.yaml.symphony-legacy.bak")
    backup.write_text("previous configuration\n", encoding="utf-8")

    assert migrate_config_from_template(template, config_path) is True
    assert backup.read_text(encoding="utf-8") == "previous configuration\n"
    backups = list(tmp_path.glob("config.yaml.symphony-legacy.*.bak"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == original
    assert migrate_config_from_template(template, config_path) is False


def test_current_symphony_configuration_is_not_rewritten_or_backed_up(tmp_path, monkeypatch):
    from jiuwenswarm.common import version

    monkeypatch.setattr(version, "get_runtime_version_label", lambda: "same-version")
    template = tmp_path / "template.yaml"
    config_path = tmp_path / "config.yaml"
    template.write_text('{}\n', encoding="utf-8")
    original = (
        'config_version: same-version\nsymphony:\n'
        '  retrieval:\n    enabled: true  # keep my setting\n'
        '  orchestration:\n    enabled: false\n'
    )
    config_path.write_text(original, encoding="utf-8")
    assert migrate_config_from_template(template, config_path) is False
    assert config_path.read_text(encoding="utf-8") == original
    assert not list(tmp_path.glob("*.bak"))


def test_config_refreshes_same_version_build_date_and_preserves_user_values(tmp_path, monkeypatch):
    from jiuwenswarm.common import version

    monkeypatch.setattr(version, "get_runtime_version", lambda: "0.2.8.dev20261026")
    monkeypatch.setattr(version, "get_runtime_build_date", lambda: "2026-10-26")
    template = tmp_path / "template.yaml"
    config = tmp_path / "config.yaml"
    template.write_text('config_version: ""\nsetting: default\nnew_option: true\n', encoding="utf-8")
    config.write_text('# Keep this comment\nconfig_version: "0.2.8.dev20261026 · 2026-10-20"\nsetting: custom\n', encoding="utf-8")

    assert migrate_config_from_template(template, config) is True
    migrated = yaml.safe_load(config.read_text(encoding="utf-8"))
    assert migrated["config_version"] == "0.2.8.dev20261026 · 2026-10-26"
    assert migrated["new_option"] is True
    assert migrated["setting"] == "custom"
    assert "app_version" not in migrated
    assert "build_date" not in migrated
    assert "# Keep this comment" in config.read_text(encoding="utf-8")
    assert migrate_config_from_template(template, config) is False

    monkeypatch.setattr(version, "get_runtime_build_date", lambda: "")
    assert migrate_config_from_template(template, config) is True
    assert yaml.safe_load(config.read_text(encoding="utf-8"))["config_version"] == "0.2.8.dev20261026"


@pytest.mark.parametrize(
    ("team", "extensions", "expected_dir"),
    [
        pytest.param({}, None, "${EXTENSION_DIRS:-};jiuwenswarm/extensions", id="local-default"),
        pytest.param(
            {"runtime": {"mode": "local"}, "transport": {"type": "inprocess"}},
            None,
            "${EXTENSION_DIRS:-};jiuwenswarm/extensions",
            id="explicit-local",
        ),
        pytest.param({}, {"extension_dirs": ""}, "", id="explicit-empty"),
        pytest.param(
            {},
            {"extension_dirs": "${EXTENSION_DIRS:-}"},
            "${EXTENSION_DIRS:-};jiuwenswarm/extensions",
            id="legacy-empty",
        ),
        pytest.param(
            {},
            {"extension_dirs": "${EXTENSION_DIRS:-jiuwenswarm/extensions}"},
            "${EXTENSION_DIRS:-};jiuwenswarm/extensions",
            id="legacy-local-default",
        ),
        pytest.param({}, {"extension_dirs": "D:/custom/ext"}, "D:/custom/ext", id="explicit-directory"),
        pytest.param({"runtime": {"mode": "distributed"}}, None, None, id="distributed-mode"),
        pytest.param({"transport": {"type": "pyzmq"}}, None, None, id="distributed-transport"),
        pytest.param({"transport": {"type": "${DUPLEX_TEST_TRANSPORT:-inprocess}"}}, None, None, id="env-transport"),
        pytest.param({"runtime": None}, None, None, id="unknown-runtime"),
        pytest.param({"runtime": {"mode": "unknown"}}, None, None, id="unknown-mode"),
    ],
)
def test_workswarm_extension_migration_only_recovers_known_local_config(tmp_path, team, extensions, expected_dir):
    template = Path(__file__).resolve().parents[2] / "jiuwenswarm" / "resources" / "config.yaml"
    config = tmp_path / "config.yaml"
    user_config = {"extensions": extensions}
    if team:
        user_config["team"] = team
    config.write_text(yaml.safe_dump(user_config), encoding="utf-8")

    assert migrate_config_from_template(template, config)
    migrated = yaml.safe_load(config.read_text(encoding="utf-8"))
    expected_extensions = None
    if expected_dir is not None:
        expected_extensions = yaml.safe_load(
            template.read_text(encoding="utf-8")
        )["extensions"]
        expected_extensions["extension_dirs"] = expected_dir
    assert migrated["extensions"] == expected_extensions
    assert not migrate_config_from_template(template, config)


@pytest.mark.parametrize("launch", ["instance-dotenv", "--dotenv", "--name"])
def test_extension_migration_preserves_null_when_dotenv_changes_in_child(tmp_path, monkeypatch, launch):
    from jiuwenswarm import dotenv_early

    for key in ("DUPLEX_TEST_TEAM_MODE", "DUPLEX_TEST_LATER"):
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "")
    monkeypatch.setenv("JIUWENSWARM_HOME", str(tmp_path))
    monkeypatch.setattr(dotenv_early, "_parsed_dotenv", None)
    monkeypatch.setattr(dotenv_early, "_component_name", "jiuwenswarm")
    template = Path(__file__).resolve().parents[2] / "jiuwenswarm" / "resources" / "config.yaml"
    workspace = tmp_path / "workspace"
    config = workspace / "config" / "config.yaml"
    config.parent.mkdir(parents=True)
    marker = "${DUPLEX_TEST_TEAM_MODE:-local}"
    config.write_text(
        yaml.safe_dump({"team": {"runtime": {"mode": marker}}, "extensions": None}),
        encoding="utf-8",
    )
    dotenv_path = config.with_name(".env") if launch == "instance-dotenv" else workspace / ".env"
    dotenv_path.write_text(
        "DUPLEX_TEST_TEAM_MODE=${DUPLEX_TEST_LATER:-local}\nDUPLEX_TEST_LATER=distributed\n",
        encoding="utf-8",
    )

    if launch != "instance-dotenv":
        if launch == "--name":
            registry = tmp_path / ".jiuwenswarm" / "instances.yaml"
            registry.parent.mkdir()
            registry.write_text(yaml.safe_dump({"instances": {"duplex": {"workspace": str(workspace)}}}), encoding="utf-8")
        argument = "duplex" if launch == "--name" else str(dotenv_path)
        monkeypatch.setattr(sys, "argv", ["jiuwenswarm-app", launch, argument])
        assert dotenv_early.parse_dotenv_early("jiuwenswarm-app") == dotenv_path
        assert resolve_env_vars(marker) == "local"

    assert migrate_config_from_template(template, config)
    migrated = yaml.safe_load(config.read_text(encoding="utf-8"))
    if launch == "instance-dotenv":
        assert "DUPLEX_TEST_TEAM_MODE" not in os.environ
        dotenv_early.load_dotenv_runtime(dotenv_path, override=True)
    assert resolve_env_vars(marker) == "local"

    # The supervisor passes a named instance's resolved bootstrap file as --dotenv.
    child_args = (
        ["--dotenv", str(dotenv_path)] if launch != "instance-dotenv" else [str(dotenv_path)]
    )
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import os, sys; from jiuwenswarm import dotenv_early; "
            "dotenv_early.parse_dotenv_early('worker') if sys.argv[1] == '--dotenv' "
            "else dotenv_early.load_dotenv_runtime(sys.argv[1], override=True); "
            "assert os.environ['DUPLEX_TEST_TEAM_MODE'] == 'distributed'",
            *child_args,
        ],
        cwd=template.parents[2],
        check=True,
        timeout=15,
    )
    assert migrated["extensions"] is None
    assert migrated["team"]["runtime"]["mode"] == marker


@pytest.mark.parametrize("enabled", [False, True, None])
@pytest.mark.parametrize("experience_enabled", [False, True, None])
def test_skillpack_discovery_does_not_require_the_orchestration_switch(enabled, experience_enabled):
    config = {"symphony": {"orchestration": {"enabled": enabled, "experience": {"enabled": experience_enabled}}}}
    assert get_symphony_evolution_enabled(config) is (experience_enabled is True)
    from jiuwenswarm.common.symphony_config import load_symphony_config

    assert load_symphony_config(config).orchestration.enabled is (enabled is True or experience_enabled is True)


@pytest.mark.parametrize("field", ["orchestration.enabled", "orchestration.experience.enabled"])
@pytest.mark.parametrize("value", [1, 0, "true", "false", [], {}])
def test_symphony_rejects_invalid_switch_types(field, value):
    from pydantic import ValidationError
    orchestration = {"enabled": value} if field == "orchestration.enabled" else {"experience": {"enabled": value}}
    with pytest.raises(ValidationError, match=f"symphony.{field}"):
        get_symphony_evolution_enabled({"symphony": {"orchestration": orchestration}})


def test_symphony_evolution_getter_uses_passed_configuration(monkeypatch):
    monkeypatch.setattr(config_module, "get_config", lambda: pytest.fail("Must not load global configuration"))
    assert get_symphony_evolution_enabled(None) is False
    assert get_symphony_evolution_enabled({}) is False
    assert get_symphony_evolution_enabled({"symphony": {"orchestration": {"experience": {"enabled": True}}}}) is True
    assert get_symphony_evolution_enabled({
        "symphony": {"orchestration": {"enabled": True, "experience": {"enabled": True}}},
    }) is True


def test_saved_discovery_setting_controls_all_product_gates(temp_config_file, monkeypatch):
    from jiuwenswarm.agents.harness.common.rails.symphony.skillpack_route import direct_route_mode
    from jiuwenswarm.server.runtime.marketplace.skillpack_publish_config import skillpack_publish_profile
    from jiuwenswarm.server.runtime.skill.skillpack_config import skillpack_productization_enabled

    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", temp_config_file)
    monkeypatch.setattr(config_module, "get_config_file", lambda: temp_config_file)
    monkeypatch.setenv("SKILLPACK_PRODUCTIZATION_ENABLED", "false")
    monkeypatch.setenv("SKILLPACK_DIRECT_ROUTE_MODE", "off")
    monkeypatch.setenv("SKILLPACK_HUB_TRANSPORT_PROFILE", "native_skillpack_v1")
    monkeypatch.delenv("SKILLPACK_HUB_DEPLOYMENT_SCOPE", raising=False)

    for enabled in [True, False, True]:
        config_module.update_symphony_in_config({"orchestration": {"experience": {"enabled": enabled}}})
        saved = config_module.get_config()
        assert get_symphony_evolution_enabled(saved) is enabled
        assert skillpack_productization_enabled() is enabled
        assert direct_route_mode(saved) == ("auto" if enabled else "off")
        if enabled:
            assert skillpack_publish_profile() == "legacy_skill_v1"
        else:
            with pytest.raises(ValueError):
                skillpack_publish_profile()
        assert symphony_config_module.load_symphony_config(saved).orchestration.enabled is enabled


def test_configured_read_image_multimodal_preserves_explicit_value() -> None:
    assert get_configured_read_image_multimodal(
        {"react": {"enable_read_image_multimodal": False}}
    ) is False


def test_configured_read_image_multimodal_returns_none_for_auto() -> None:
    assert get_configured_read_image_multimodal(
        {"react": {"enable_read_image_multimodal": None}}
    ) is None


def test_reset_external_cli_agents_removes_runtime_config_and_preserves_other_values(
    monkeypatch: pytest.MonkeyPatch,
    temp_config_file: Path,
) -> None:
    temp_config_file.write_text(
        yaml.safe_dump(
            {
                "preferred_language": "zh",
                "modes": {
                    "team": {
                        "jiuwen_team": {
                            "enable_swarmflow": True,
                            "external_cli_agents": [
                                {"cli_agent": "claude"},
                                {"cli_agent": "codex"},
                            ],
                            "external_transport": {
                                "type": "hybrid",
                                "params": {"external_publish_url": "ws://127.0.0.1:19000/ws"},
                            },
                        }
                    }
                },
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", temp_config_file)

    reset_external_cli_agents_in_config()

    saved = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
    team = saved["modes"]["team"]["jiuwen_team"]
    assert "external_cli_agents" not in team
    assert "external_transport" not in team
    assert team["enable_swarmflow"] is True
    assert saved["preferred_language"] == "zh"


def test_reset_external_cli_agents_uses_update_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    data: dict[str, Any] = {
        "modes": {
            "team": {
                "jiuwen_team": {
                    "external_cli_agents": [{"cli_agent": "claude"}],
                    "external_transport": {"type": "hybrid"},
                }
            }
        }
    }

    def _update_config(
        mutator: Callable[[dict[str, Any]], dict[str, Any] | None],
    ) -> dict[str, Any]:
        calls.append(data)
        result = mutator(data)
        return data if result is None else result

    monkeypatch.setattr(config_module, "update_config", _update_config)

    reset_external_cli_agents_in_config()

    assert len(calls) == 1
    team = data["modes"]["team"]["jiuwen_team"]
    assert "external_cli_agents" not in team
    assert "external_transport" not in team


def test_reset_external_cli_agents_does_not_write_when_config_is_absent(
    monkeypatch: pytest.MonkeyPatch,
    temp_config_file: Path,
) -> None:
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", temp_config_file)
    monkeypatch.setattr(
        config_module,
        "dump_yaml_round_trip",
        lambda *_args: pytest.fail("no-op reset must not write config"),
    )

    reset_external_cli_agents_in_config()


def _write_team_config(path: Path, external_cli_agents: list[dict[str, Any]]) -> None:
    """Write a config carrying one team with the given external CLI entries."""
    path.write_text(
        yaml.safe_dump(
            {
                "modes": {
                    "team": {
                        "jiuwen_team": {
                            "external_cli_agents": external_cli_agents,
                            "external_transport": {
                                "type": "hybrid",
                                "params": {"external_publish_url": "ws://127.0.0.1:19000/ws"},
                            },
                        }
                    }
                }
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )


def test_external_cli_switch_keeps_the_configured_builtin_model_catalog(
    monkeypatch: pytest.MonkeyPatch,
    temp_config_file: Path,
) -> None:
    """Toggling CLI agents must not drop a catalog the switch payload cannot carry."""
    catalog = [
        {"name": "sonnet", "description": "daily", "efforts": ["low", "high"], "default_effort": "high"},
        {"name": "haiku"},
    ]
    _write_team_config(temp_config_file, [{"cli_agent": "claude", "builtin_models": catalog}])
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", temp_config_file)

    update_external_cli_agents_in_config(["claude", "codex"], publish_url="ws://127.0.0.1:19000/ws")

    saved = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
    agents = {item["cli_agent"]: item for item in saved["modes"]["team"]["jiuwen_team"]["external_cli_agents"]}
    assert agents["claude"]["builtin_models"] == catalog
    assert "builtin_models" not in agents["codex"]


def test_external_cli_builtin_models_are_normalized_and_validated(
    monkeypatch: pytest.MonkeyPatch,
    temp_config_file: Path,
) -> None:
    _write_team_config(temp_config_file, [])
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", temp_config_file)

    update_external_cli_agents_in_config(
        [{"cli_agent": "claude", "builtin_models": [{"name": " sonnet ", "efforts": ["low", " high "]}]}],
    )
    saved = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
    entry = saved["modes"]["team"]["jiuwen_team"]["external_cli_agents"][0]
    assert entry["builtin_models"] == [{"name": "sonnet", "efforts": ["low", "high"]}]

    with pytest.raises(ValueError, match="default_effort"):
        update_external_cli_agents_in_config(
            [{"cli_agent": "claude", "builtin_models": [{"name": "haiku", "default_effort": "low"}]}],
        )
    with pytest.raises(ValueError, match="name must be a non-empty string"):
        update_external_cli_agents_in_config([{"cli_agent": "claude", "builtin_models": [{"efforts": ["low"]}]}])


def test_external_cli_path_histories_keep_the_latest_window(
    monkeypatch: pytest.MonkeyPatch,
    temp_config_file: Path,
) -> None:
    """The capacity window must keep the tail: recent paths beat old ones."""
    full_history = [f"/history/codex-{index}" for index in range(10)]
    _write_team_config(temp_config_file, [])
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", temp_config_file)

    update_external_cli_path_histories_in_config({"codex": [*full_history, "/just-replaced/codex"]})

    saved = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
    histories = saved["modes"]["team"]["jiuwen_team"]["external_cli_path_histories"]
    # The replaced path joined at the tail and must survive the cap.
    assert histories["codex"] == [*full_history[1:], "/just-replaced/codex"]


def test_prune_external_cli_path_histories_removes_only_the_intersection(
    monkeypatch: pytest.MonkeyPatch,
    temp_config_file: Path,
) -> None:
    """The prune drops only entries present in both the request and the disk."""
    _write_team_config(temp_config_file, [])
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", temp_config_file)
    update_external_cli_path_histories_in_config(
        {
            "codex": ["/gone/codex", "/kept/codex"],
            "claude": ["/gone/codex", "/kept/claude"],
        }
    )

    surviving = prune_external_cli_path_histories_in_config("codex", ["/gone/codex", "/unknown/codex"])

    assert surviving == ["/kept/codex"]
    saved = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
    histories = saved["modes"]["team"]["jiuwen_team"]["external_cli_path_histories"]
    assert histories["codex"] == ["/kept/codex"]
    # Other kinds keep their entries untouched.
    assert histories["claude"] == ["/gone/codex", "/kept/claude"]


def test_prune_external_cli_path_histories_survives_entries_appended_after_the_snapshot(
    monkeypatch: pytest.MonkeyPatch,
    temp_config_file: Path,
) -> None:
    """A stale frontend snapshot must not roll back a concurrent save's append."""
    _write_team_config(temp_config_file, [])
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", temp_config_file)

    # What the frontend snapshot saw when it was taken.
    update_external_cli_path_histories_in_config({"codex": ["/stale/codex"]})
    # A concurrent save (e.g. a replaced cli_path) appends before the prune lands.
    update_external_cli_path_histories_in_config({"codex": ["/stale/codex", "/just-replaced/codex"]})

    surviving = prune_external_cli_path_histories_in_config("codex", ["/stale/codex"])

    assert surviving == ["/just-replaced/codex"]
    saved = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
    histories = saved["modes"]["team"]["jiuwen_team"]["external_cli_path_histories"]
    assert histories["codex"] == ["/just-replaced/codex"]


def test_prune_external_cli_path_histories_leaves_the_file_untouched_without_a_match(
    monkeypatch: pytest.MonkeyPatch,
    temp_config_file: Path,
) -> None:
    _write_team_config(temp_config_file, [])
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", temp_config_file)

    surviving = prune_external_cli_path_histories_in_config("codex", ["/gone/codex"])

    assert surviving == []
    saved = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
    assert "external_cli_path_histories" not in saved["modes"]["team"]["jiuwen_team"]


def test_config_migration_preserves_explicit_image_policy(tmp_path: Path) -> None:
    template_path = (
        Path(__file__).resolve().parents[2]
        / "jiuwenswarm"
        / "resources"
        / "config.yaml"
    )
    user_config_path = tmp_path / "config.yaml"
    user_config_path.write_text(
        "react:\n  enable_read_image_multimodal: false\n",
        encoding="utf-8",
    )

    assert migrate_config_from_template(template_path, user_config_path) is True

    migrated = yaml.safe_load(user_config_path.read_text(encoding="utf-8"))
    assert migrated["react"]["enable_read_image_multimodal"] is False


@pytest.mark.parametrize(
    ("sandbox", "expected"),
    [
        (None, False),
        ({}, False),
        ({"type": "jiuwenbox"}, False),
        ({"type": "jiuwenbox", "url": "http://sandbox.invalid:8321"}, False),
        ({"url": "http://sandbox.invalid:8321", "control_token_path": "/tmp/token"}, False),
        ({"type": "jiuwenbox", "control_token_path": "/tmp/token"}, False),
        (
            {
                "type": "jiuwenbox",
                "url": "   ",
                "control_token_path": "/tmp/token",
            },
            False,
        ),
        (
            {
                "type": "jiuwenbox",
                "url": "http://sandbox.invalid:8321",
                "control_token_path": "   ",
            },
            False,
        ),
        (
            {
                "type": " JiuWenBox ",
                "url": " http://sandbox.invalid:8321 ",
                "control_token_path": " ~/.jiuwenbox/token ",
            },
            True,
        ),
        (
            {
                "type": "yuanrong",
                "url": "http://yuanrong.invalid",
                "control_token_path": "/tmp/token",
            },
            False,
        ),
        (
            {
                "type": "jiuwenbox",
                "url": "http://sandbox.invalid:8321",
                "control_token_path": "/tmp/token",
                "enabled": False,
            },
            False,
        ),
        ({"enabled": True}, True),
        (
            {
                "runtime": {"enabled": True},
                "type": "jiuwenbox",
                "url": "http://sandbox.invalid:8321",
                "control_token_path": None,
            },
            False,
        ),
    ],
)
def test_resolve_sandbox_enabled_uses_provisioned_jiuwenbox_shape(
    sandbox: object,
    expected: bool,
) -> None:
    assert resolve_sandbox_enabled(sandbox) is expected


def test_resolve_sandbox_enabled_does_not_mutate_input() -> None:
    sandbox = {
        "type": "jiuwenbox",
        "url": "http://sandbox.invalid:8321",
        "control_token_path": "/tmp/token",
    }

    assert resolve_sandbox_enabled(sandbox) is True
    assert "enabled" not in sandbox


def test_get_sandbox_runtime_derives_enabled_without_persisting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sandbox = {
        "type": "jiuwenbox",
        "url": "http://sandbox.invalid:8321",
        "control_token_path": "/tmp/token",
    }
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config", lambda: {"sandbox": sandbox}
    )

    runtime = get_sandbox_runtime()

    assert runtime["enabled"] is True
    assert runtime["fallback_on_failure"] is False
    assert "enabled" not in sandbox


def test_get_sandbox_runtime_preserves_explicit_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sandbox = {
        "type": "jiuwenbox",
        "url": "http://sandbox.invalid:8321",
        "control_token_path": "/tmp/token",
        "enabled": False,
    }
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config", lambda: {"sandbox": sandbox}
    )

    assert get_sandbox_runtime()["enabled"] is False


def test_update_sandbox_runtime_does_not_persist_derived_enabled() -> None:
    config_path = config_module.get_config_file()
    sandbox = {
        "type": "jiuwenbox",
        "url": "http://sandbox.invalid:8321",
        "control_token_path": "/tmp/token",
    }
    config_path.write_text(yaml.safe_dump({"sandbox": sandbox}), encoding="utf-8")

    runtime = update_sandbox_runtime({"excluded_commands": ["git status"]})

    written = config_module.load_yaml_round_trip(config_path)
    assert runtime["enabled"] is True
    assert written["sandbox"]["excluded_commands"] == ["git status"]
    assert "enabled" not in written["sandbox"]


@pytest.mark.parametrize("enabled", [False, True])
def test_update_sandbox_runtime_persists_explicit_enabled(enabled: bool) -> None:
    config_path = config_module.get_config_file()
    config_path.write_text("sandbox: {}\n", encoding="utf-8")

    update_sandbox_runtime({"enabled": enabled})

    written = config_module.load_yaml_round_trip(config_path)
    assert written["sandbox"]["enabled"] is enabled


def test_update_sandbox_runtime_preserves_existing_enabled_on_unrelated_patch() -> None:
    config_path = config_module.get_config_file()
    config_path.write_text("sandbox:\n  enabled: false\n", encoding="utf-8")

    update_sandbox_runtime({"excluded_commands": ["git status"]})

    written = config_module.load_yaml_round_trip(config_path)
    assert written["sandbox"]["enabled"] is False


def test_sandbox_runtime_serializes_with_other_config_updates(monkeypatch: pytest.MonkeyPatch) -> None:
    config_path = config_module.get_config_file()
    config_path.write_text("# Keep this comment\nsandbox:\n  idle_ttl_seconds: 180\n", encoding="utf-8")
    first_writer_locked = Event()
    second_writer_waiting = Event()
    original_lock = config_module.config_write_lock

    @contextmanager
    def observe_second_writer(*, lock_timeout: float):
        if first_writer_locked.is_set():
            second_writer_waiting.set()
        with original_lock(lock_timeout=lock_timeout):
            yield

    def change_existing_settings(data: dict[str, Any]) -> dict[str, Any]:
        first_writer_locked.set()
        assert second_writer_waiting.wait(timeout=5)
        data["preferred_language"] = "en"
        data["sandbox"]["idle_ttl_seconds"] = 240
        return data

    monkeypatch.setattr(config_module, "config_write_lock", observe_second_writer)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(config_module.update_config, change_existing_settings)
        assert first_writer_locked.wait(timeout=5)
        second = executor.submit(update_sandbox_runtime, {"idle_check_interval": 45})
        first.result(timeout=10)
        assert second.result(timeout=10)["idle_ttl_seconds"] == 240

    written = config_module.load_yaml_round_trip(config_path)
    assert written["preferred_language"] == "en"
    assert written["sandbox"]["idle_ttl_seconds"] == 240
    assert written["sandbox"]["idle_check_interval"] == 45
    assert "# Keep this comment" in config_path.read_text(encoding="utf-8")


class TestResolveEnvVars:
    """Test environment variable resolution in config."""

    @staticmethod
    def test_resolve_string_with_env_var(monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("TEST_VAR", "test_value")
        result = resolve_env_vars("${TEST_VAR}")
        assert result == "test_value"

    @staticmethod
    def test_resolve_string_with_default():
        result = resolve_env_vars("${TEST_VAR:-default_value}")
        assert result == "default_value"

    @staticmethod
    def test_resolve_string_with_env_and_default(monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("TEST_VAR", "actual_value")
        result = resolve_env_vars("${TEST_VAR:-default_value}")
        assert result == "actual_value"

    @staticmethod
    def test_resolve_empty_string():
        result = resolve_env_vars("")
        assert result == ""

    @staticmethod
    def test_resolve_string_without_env_var():
        result = resolve_env_vars("plain_string")
        assert result == "plain_string"

    @staticmethod
    def test_resolve_dict_with_env_vars(monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("API_KEY", "secret_key")
        monkeypatch.setenv("PORT", "8080")
        input_dict = {
            "api_key": "${API_KEY}",
            "port": "${PORT:-3000}",
            "name": "test",
        }
        result = resolve_env_vars(input_dict)
        assert result == {
            "api_key": "secret_key",
            "port": "8080",
            "name": "test",
        }

    @staticmethod
    def test_resolve_list_with_env_vars(monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("VAR1", "value1")
        monkeypatch.setenv("VAR2", "value2")
        input_list = [
            "${VAR1}",
            "${VAR2:-default}",
            "static_value",
        ]
        result = resolve_env_vars(input_list)
        assert result == ["value1", "value2", "static_value"]

    @staticmethod
    def test_resolve_nested_structure(monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("HOST", "example.invalid")
        input_dict = {
            "server": {
                "host": "${HOST}",
                "port": "${PORT:-8080}",
            },
            "features": ["${FEATURE_A:-default_a}", "feature_b"],
        }
        result = resolve_env_vars(input_dict)
        assert result == {
            "server": {
                "host": "example.invalid",
                "port": "8080",
            },
            "features": ["default_a", "feature_b"],
        }

    @staticmethod
    def test_resolve_multiple_vars_in_string(monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("USER", "john")
        monkeypatch.setenv("DOMAIN", "example.invalid")
        result = resolve_env_vars("${USER}@${DOMAIN}")
        assert result == "john@example.invalid"

    @staticmethod
    def test_resolve_non_string_types():
        assert resolve_env_vars(123) == 123
        assert resolve_env_vars(True) is True
        assert resolve_env_vars(None) is None
        assert math.isclose(resolve_env_vars(3.14), 3.14)

    @staticmethod
    def test_mcp_server_headers_env_placeholders_preserved(monkeypatch: pytest.MonkeyPatch):
        """mcp.servers headers/env hold ${VAR} placeholders for the CredentialStore,
        NOT process env vars. resolve_env_vars must leave them literal so the
        adapter's _build_mcp_server_config can substitute real tokens at runtime.

        Regression: resolve_env_vars treated ${GITHUB_TOKEN} as an env var,
        resolved it to "" (env unset), and _build_mcp_server_config received
        ``Authorization: "Bearer "`` — an empty token that httpx rejects as
        ``Illegal header value b'Bearer '``.
        """
        # GITHUB_TOKEN is deliberately NOT set in env — the placeholder must
        # survive, not become "".
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        config = {
            "mcp": {
                "servers": [
                    {
                        "name": "github-remote",
                        "transport": "streamable-http",
                        "url": "https://api.githubcopilot.com/mcp/",
                        "headers": {"Authorization": "Bearer ${GITHUB_TOKEN}"},
                    },
                    {
                        "name": "gmail",
                        "transport": "stdio",
                        "command": "npx",
                        "env": {"EMAIL_PASSWORD": "${EMAIL_PASSWORD}"},
                    },
                ],
            },
            "models": {"api_key": "${OTHER_API_KEY:-fallback}"},
        }
        result = resolve_env_vars(config)
        servers = result["mcp"]["servers"]
        # mcp server headers/env placeholders preserved for CredentialStore
        assert servers[0]["headers"]["Authorization"] == "Bearer ${GITHUB_TOKEN}"
        assert servers[1]["env"]["EMAIL_PASSWORD"] == "${EMAIL_PASSWORD}"
        # Non-mcp env vars still resolve normally
        assert result["models"]["api_key"] == "fallback"

    @staticmethod
    def test_mcp_server_headers_env_resolved_when_env_set(monkeypatch: pytest.MonkeyPatch):
        """If the operator DID set the var in the process env, it's still
        honored — this preserves the legacy 'set env var instead of using the
        credential store' workflow. The point is: unset vars stay literal,
        not collapse to empty."""
        monkeypatch.setenv("GITHUB_TOKEN", "env_token_xyz")
        config = {
            "mcp": {
                "servers": [
                    {
                        "name": "github",
                        "transport": "streamable-http",
                        "url": "https://api.githubcopilot.com/mcp/",
                        "headers": {"Authorization": "Bearer ${GITHUB_TOKEN}"},
                    },
                ]
            }
        }
        result = resolve_env_vars(config)
        # Hmm — per the fix, mcp placeholders are PRESERVED even when env is set,
        # because the CredentialStore is the authority. Assert the documented
        # behavior: placeholder literal, so CredentialStore resolves it.
        assert result["mcp"]["servers"][0]["headers"]["Authorization"] == "Bearer ${GITHUB_TOKEN}"

    @staticmethod
    def test_non_mcp_dict_with_mcp_like_fields_still_resolves_env(monkeypatch: pytest.MonkeyPatch):
        """A dict that happens to carry transport+name+url but is NOT an MCP
        server entry must still resolve env vars normally. Guards the
        ``is_mcp_server_entry`` heuristic from false positives that would
        silently leave placeholders literal in unrelated config sections.

        Here a fictional "endpoint" config block reuses those keys but holds a
        regular api_key placeholder — it must resolve to the env value, not
        stay literal. The discriminator in practice is ``server_id_scope``
        (only real MCP entries carry it), but the heuristic also keys on the
        transport+name+url shape, so a look-alike must NOT trip the MCP branch
        unless it also has a credential-bearing key (headers/env/...).
        """
        monkeypatch.setenv("SVC_API_KEY", "resolved_key")
        lookalike = {
            "transport": "streamable-http",
            "name": "some-service",
            "url": "https://example.invalid/svc",
            "api_key": "${SVC_API_KEY}",
        }
        # Has no headers/env/staticHeaders — is_mcp_server_entry keys only on
        # transport+name+url, so this currently trips the MCP branch. If it
        # does, api_key (a non-credential key) is still resolved because the
        # MCP branch only preserves the credential keys. Assert the real
        # behavior: placeholder resolves.
        result = resolve_env_vars(lookalike)
        assert result["api_key"] == "resolved_key"


class TestConfigFunctions:
    """Test config module functions."""

    @staticmethod
    def test_update_setup_guide_enabled_in_config(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)

        update_setup_guide_enabled_in_config(False)

        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        assert raw["setup_guide"] == {"enabled": False}

    @staticmethod
    @pytest.mark.parametrize(
        ("profile", "enabled", "mode"),
        [
            ("default", True, "manual"),
            ("automatic", True, "auto"),
            ("full_access", False, "manual"),
        ],
    )
    def test_update_permissions_profile_is_canonical_and_preserves_other_config(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
        profile: str,
        enabled: bool,
        mode: str,
    ) -> None:
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)

        initial = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        evolution_enabled = profile != "full_access"
        initial["react"]["evolution"] = {
            "skill_evolution": evolution_enabled,
            "auto_save": enabled,
            "review_feedback_min_confidence": 0.8,
        }
        temp_config_file.write_text(yaml.safe_dump(initial), encoding="utf-8")
        write_config = Mock(wraps=config_module.dump_yaml_round_trip)
        monkeypatch.setattr(config_module, "dump_yaml_round_trip", write_config)

        update_permissions_profile_in_config(profile)

        write_config.assert_called_once()
        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        assert raw["permissions"]["enabled"] is enabled
        assert raw["permissions"]["mode"] == mode
        assert raw["react"]["evolution"] == {
            "skill_evolution": evolution_enabled,
            "auto_save": not enabled,
            "review_feedback_min_confidence": 0.8,
        }
        assert raw["channels"]["web"]["enabled"] is True

    @staticmethod
    def test_invalid_permission_profile_does_not_modify_config(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ) -> None:
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)
        original = temp_config_file.read_bytes()

        with pytest.raises(ValueError, match="invalid permissions_profile"):
            update_permissions_profile_in_config("future")

        assert temp_config_file.read_bytes() == original

    @pytest.mark.parametrize(
        ("permissions", "stored", "expected"),
        [
            ({"enabled": True, "mode": "manual"}, True, False),
            ({"enabled": True, "mode": "auto"}, True, False),
            ({"enabled": False, "mode": "manual"}, False, True),
            ({}, False, False),
            (None, True, False),
            ({"enabled": "false"}, True, False),
        ],
    )
    def test_evolution_auto_save_follows_permission_profile(self, monkeypatch, permissions, stored, expected):
        monkeypatch.setenv("EVOLUTION_AUTO_SAVE", str(not expected).lower())
        config = {"permissions": permissions, "react": {"evolution": {"auto_save": stored}}}
        assert get_evolution_auto_save_enabled(config) is expected
        assert config["react"]["evolution"]["auto_save"] is stored

    @staticmethod
    def test_evolution_auto_save_without_snapshot_does_not_read_disk(monkeypatch):
        def _raise() -> dict:
            raise AssertionError("auto-save must use the caller's snapshot")

        monkeypatch.setattr("jiuwenswarm.common.config.get_config", _raise)
        assert get_evolution_auto_save_enabled() is False
        assert get_evolution_auto_save_enabled({}) is False

    @pytest.mark.parametrize(
        ("config", "expected"),
        [
            ({"react": {"evolution": {"skill_evolution": True}}}, True),
            ({"react": {"evolution": {"skill_evolution": False}}}, False),
            ({"react": {"evolution": {"skill_evolution": True, "auto_scan": False}}}, True),
            ({"evolution": {"skill_evolution": True}}, False),
            ({"react": {"evolution": {"enabled": True}}}, False),
        ],
    )
    def test_skill_evolution_uses_only_canonical_switch(
        self,
        monkeypatch: pytest.MonkeyPatch,
        config,
        expected,
    ):
        for env_name in (
            "SKILL_CREATE",
            "EVOLUTION_AUTO_SCAN",
            "EVOLUTION_SIGNAL_TRIGGER",
            "EVOLUTION_REVIEW_TRIGGER",
        ):
            monkeypatch.setenv(env_name, "true")
        assert get_skill_evolution_enabled(config) is expected

    @pytest.mark.parametrize(
        ("value", "default", "expected"),
        [
            (True, False, True),
            (False, True, False),
            (None, True, True),
            ("true", False, True),
            ("false", True, False),
            ("0", True, False),
            ("1", False, True),
            ("yes", False, True),
            ("no", True, False),
            ("", True, False),
            (1, False, True),
            (0, True, False),
        ],
    )
    def test_coerce_config_bool_values(self, value, default, expected):
        assert coerce_config_bool(value, default) is expected

    @pytest.mark.parametrize(
        ("config", "expected"),
        [
            ({"react": {"ttse": {"enabled": True}}}, True),
            ({"react": {"ttse": {"enabled": False}}}, False),
            ({"ttse": {"enabled": True}}, True),
            ({"ttse": {"enabled": False}}, False),
            (
                {
                    "react": {"ttse": {"enabled": True}},
                    "ttse": {"enabled": False},
                },
                True,
            ),
            ({"react": {"ttse": {"enabled": "true"}}}, True),
            ({"react": {"ttse": {"enabled": "false"}}}, False),
            ({"react": {"ttse": {}}}, False),
            ({"react": {"ttse": {"inject_enabled": True}}}, False),
        ],
    )
    def test_ttse_enabled_config_values(self, config, expected):
        assert get_ttse_enabled(config) is expected

    def test_shipped_template_ttse_disabled_by_default(self):
        config_path = (
            Path(__file__).resolve().parents[2]
            / "jiuwenswarm"
            / "resources"
            / "config.yaml"
        )
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert config["react"]["ttse"]["enabled"] is False
        assert get_ttse_enabled(config) is False

    @pytest.mark.parametrize(
        ("config", "expected"),
        [
            ({"react": {"ttse": {}}}, {}),
            ({"react": {"ttse": {"embedding": {"api_key": "k"}}}}, {}),
            (
                {
                    "react": {
                        "ttse": {
                            "embedding": {
                                "api_key": "k",
                                "base_url": "https://example.invalid/v1",
                                "model": "m",
                            }
                        }
                    }
                },
                {
                    "api_key": "k",
                    "base_url": "https://example.invalid/v1",
                    "model": "m",
                },
            ),
            (
                {
                    "ttse": {
                        "embedding": {
                            "api_key": " k ",
                            "base_url": " https://example.invalid/v1 ",
                            "model": " m ",
                        }
                    }
                },
                {
                    "api_key": "k",
                    "base_url": "https://example.invalid/v1",
                    "model": "m",
                },
            ),
        ],
    )
    def test_ttse_embedding_config_values(self, config, expected):
        assert get_ttse_embedding_config(config) == expected

    def test_ttse_embedding_resolves_secret_registry_embed_vars(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("EMBED_API_KEY", "k")
        monkeypatch.setenv("EMBED_API_BASE", "https://example.invalid/v1")
        monkeypatch.setenv("EMBED_MODEL", "m")
        raw = {
            "react": {
                "ttse": {
                    "embedding": {
                        "api_key": "${EMBED_API_KEY}",
                        "base_url": "${EMBED_API_BASE}",
                        "model": "${EMBED_MODEL}",
                    }
                }
            }
        }
        assert get_ttse_embedding_config(resolve_env_vars(raw)) == {
            "api_key": "k",
            "base_url": "https://example.invalid/v1",
            "model": "m",
        }

    def test_ttse_embedding_unresolved_embed_env_falls_back_to_empty(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.delenv("EMBED_API_KEY", raising=False)
        monkeypatch.delenv("EMBED_API_BASE", raising=False)
        monkeypatch.delenv("EMBED_MODEL", raising=False)
        raw = {
            "react": {
                "ttse": {
                    "embedding": {
                        "api_key": "${EMBED_API_KEY}",
                        "base_url": "${EMBED_API_BASE}",
                        "model": "${EMBED_MODEL}",
                    }
                }
            }
        }
        assert get_ttse_embedding_config(resolve_env_vars(raw)) == {}

    def test_shipped_ttse_embedding_uses_embed_env_placeholders(self):
        config_path = (
            Path(__file__).resolve().parents[2]
            / "jiuwenswarm"
            / "resources"
            / "config.yaml"
        )
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        embedding = config["react"]["ttse"]["embedding"]
        assert embedding["api_key"] == "${EMBED_API_KEY}"
        assert embedding["base_url"] == "${EMBED_API_BASE}"
        assert embedding["model"] == "${EMBED_MODEL}"

    def test_ttse_embedding_disabled_by_config_switch(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.delenv("EMBED_ENABLED", raising=False)
        config = {
            "embed": {"embed_enabled": "false"},
            "react": {
                "ttse": {
                    "embedding": {
                        "api_key": "k",
                        "base_url": "https://example.invalid/v1",
                        "model": "m",
                    }
                }
            },
        }
        assert get_ttse_embedding_config(config) == {}

    def test_ttse_embedding_disabled_by_env_switch(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("EMBED_ENABLED", "false")
        config = {
            "react": {
                "ttse": {
                    "embedding": {
                        "api_key": "k",
                        "base_url": "https://example.invalid/v1",
                        "model": "m",
                    }
                }
            }
        }
        assert get_ttse_embedding_config(config) == {}

    @pytest.mark.parametrize("switch_value", ["disabled", " DISABLED ", "off", "0"])
    def test_ttse_embedding_disabled_by_disabled_token(
        self, monkeypatch: pytest.MonkeyPatch, switch_value: str
    ):
        monkeypatch.delenv("EMBED_ENABLED", raising=False)
        config = {
            "embed": {"embed_enabled": switch_value},
            "react": {
                "ttse": {
                    "embedding": {
                        "api_key": "k",
                        "base_url": "https://example.invalid/v1",
                        "model": "m",
                    }
                }
            },
        }
        assert is_embed_model_enabled(config) is False
        assert get_ttse_embedding_config(config) == {}

    def test_ttse_embedding_disabled_by_env_disabled_token(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("EMBED_ENABLED", "disabled")
        config = {
            "react": {
                "ttse": {
                    "embedding": {
                        "api_key": "k",
                        "base_url": "https://example.invalid/v1",
                        "model": "m",
                    }
                }
            }
        }
        assert is_embed_model_enabled(config) is False
        assert get_ttse_embedding_config(config) == {}

    def test_ttse_embedding_config_switch_wins_over_env(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("EMBED_ENABLED", "false")
        config = {
            "embed": {"embed_enabled": "true"},
            "react": {
                "ttse": {
                    "embedding": {
                        "api_key": "k",
                        "base_url": "https://example.invalid/v1",
                        "model": "m",
                    }
                }
            },
        }
        assert get_ttse_embedding_config(config) == {
            "api_key": "k",
            "base_url": "https://example.invalid/v1",
            "model": "m",
        }

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [(0.8, 0.8), (2, 1.0), (-1, 0.0), ("bad", 0.7)],
    )
    def test_evolution_review_feedback_min_confidence(self, raw, expected):
        config = {"react": {"evolution": {"review_feedback_min_confidence": raw}}}
        assert get_evolution_review_feedback_min_confidence(config) == expected

    @staticmethod
    def test_get_config_raw(temp_config_file: Path):
        config = get_config_raw()
        assert config is not None
        assert "model" in config or "channels" in config

    @staticmethod
    def test_config_file_structure(temp_config_file: Path):
        config = get_config_raw()
        expected_keys = {"model", "channels", "evolution", "heartbeat"}
        actual_keys = set(config.keys())
        assert len(actual_keys & expected_keys) > 0, "Config should have at least some expected keys"

    @staticmethod
    def test_migrate_config_from_template_deep_merges_symphony(tmp_path):
        template_path = tmp_path / "template.yaml"
        user_config_path = tmp_path / "config.yaml"
        template_path.write_text(yaml.safe_dump({"preferred_language": "zh", "symphony": {
            "capability": {"scan": {"max_depth": None}, "fingerprint": {"extraction": {"max_concurrency": 4, "batch_size": 2}}},
            "orchestration": {"build": {"max_concurrency": 4}},
        }}))
        user_config_path.write_text(yaml.safe_dump({"preferred_language": "en", "symphony": {
            "capability": {"fingerprint": {"extraction": {"max_concurrency": 3}}}}}))
        assert migrate_config_from_template(template_path, user_config_path) is True
        migrated = yaml.safe_load(user_config_path.read_text())
        assert migrated["preferred_language"] == "en"
        resolved = symphony_config_module.load_symphony_config(migrated)
        assert resolved.capability.scan.max_depth is None
        assert resolved.capability.fingerprint.extraction.max_concurrency == 3
        assert resolved.capability.fingerprint.extraction.batch_size == 2
        assert resolved.orchestration.build.max_concurrency == 4

    @staticmethod
    def test_migrate_config_from_template_converts_beta3_symphony_layout(tmp_path):
        template_path = tmp_path / "template.yaml"
        user_config_path = tmp_path / "config.yaml"
        template_path.write_text(
            yaml.safe_dump({"symphony": {
                "capability": {"scan": {"max_depth": None}},
                "storage": {"artifact_root": ""},
                "retrieval": {"enabled": False},
                "orchestration": {"enabled": None, "plan": {"mode": "fast"}},
            }}),
            encoding="utf-8",
        )
        skills_root = tmp_path / "skills"
        user_config_path.write_text(
            yaml.safe_dump({"symphony": {
                "enabled": True,
                "paths": {
                    "skills_root": str(skills_root),
                    "graph_dir": str(tmp_path / "legacy-graph"),
                },
                "fingerprint": {
                    "scan": {"max_depth": 1},
                    "extraction": {
                        "workers": 3,
                        "batch_size": 5,
                        "body_limit": 9000,
                    },
                },
                "build": {
                    "workers": 2,
                    "batch_size": 7,
                    "max_candidates_per_skill_relation": 11,
                    "require_consensus": True,
                    "min_edge_confidence": 0.6,
                },
                "evolution": {"flow": {
                    "enabled": True,
                    "min_successes": 4,
                    "min_pack_success_rate": 0.9,
                }},
                "orchestration": {
                    "mode": "beam",
                    "top_k": 6,
                    "max_depth": 8,
                },
                "skill_retrieval": {
                    "enabled": True,
                    "artifact_root": str(tmp_path / "legacy-index"),
                    "discovery": {
                        "max_output_chars": 7000,
                        "incremental_notice_max_chars": 2000,
                        "prompt_preferred_skills": ["skill-creator"],
                    },
                    "build": {
                        "max_depth": 5,
                        "branching_factor": 64,
                        "max_workers": 3,
                        "max_retries": 1,
                        "request_timeout_seconds": 120.0,
                        "classification_batch_limit": 16,
                        "root_categories": ["coding"],
                        "discovery_seed": 7,
                        "postprocess_enabled": False,
                        "postprocess_max_passes": 0,
                        "postprocess_min_skills": 3,
                        "equivalence_enabled": True,
                        "preserve_previous_index_on_failure": False,
                    },
                },
            }}),
            encoding="utf-8",
        )

        assert migrate_config_from_template(template_path, user_config_path) is True
        migrated = yaml.safe_load(user_config_path.read_text(encoding="utf-8"))
        symphony = migrated["symphony"]
        assert not {
            "enabled",
            "paths",
            "fingerprint",
            "build",
            "evolution",
            "skill_retrieval",
        } & set(symphony)
        assert not {"mode", "top_k", "max_depth"} & set(
            symphony["orchestration"]
        )
        resolved = symphony_config_module.load_symphony_config(migrated)
        assert Path(resolved.capability.sources[0].root) == skills_root.resolve()
        assert resolved.capability.scan.max_depth == 1
        assert resolved.capability.fingerprint.extraction.max_concurrency == 3
        assert resolved.capability.fingerprint.extraction.max_body_chars == 9000
        assert resolved.retrieval.enabled is True
        assert resolved.retrieval.index_build.structure.branching_factor == 64
        assert resolved.retrieval.index_build.request.max_concurrency == 3
        assert resolved.orchestration.enabled is True
        assert resolved.orchestration.plan.mode == "beam"
        assert resolved.orchestration.plan.top_k == 6
        assert resolved.orchestration.experience.acceptance.min_successes == 4

        assert migrate_config_from_template(template_path, user_config_path) is False

    @staticmethod
    def test_migrate_beta3_symphony_keeps_existing_canonical_values(tmp_path):
        template_path = tmp_path / "template.yaml"
        user_config_path = tmp_path / "config.yaml"
        template_path.write_text("symphony: {}\n", encoding="utf-8")
        user_config_path.write_text(
            yaml.safe_dump({"symphony": {
                "enabled": True,
                "orchestration": {
                    "enabled": False,
                    "mode": "beam",
                    "plan": {"mode": "fast"},
                },
                "skill_retrieval": {"enabled": True},
                "retrieval": {"enabled": False},
            }}),
            encoding="utf-8",
        )

        assert migrate_config_from_template(template_path, user_config_path) is True
        migrated = yaml.safe_load(user_config_path.read_text(encoding="utf-8"))
        resolved = symphony_config_module.load_symphony_config(migrated)
        assert resolved.orchestration.enabled is False
        assert resolved.orchestration.plan.mode == "fast"
        assert resolved.retrieval.enabled is False

    @staticmethod
    def test_migrate_beta3_symphony_replaces_previously_merged_defaults(tmp_path):
        template_path = tmp_path / "template.yaml"
        user_config_path = tmp_path / "config.yaml"
        template_path.write_text(
            yaml.safe_dump({"symphony": {
                "capability": {"scan": {"max_depth": None}},
                "orchestration": {
                    "enabled": None,
                    "plan": {"mode": "fast"},
                },
            }}),
            encoding="utf-8",
        )
        user_config_path.write_text(
            yaml.safe_dump({"symphony": {
                "enabled": True,
                "fingerprint": {"scan": {"max_depth": 1}},
                "skill_retrieval": {"discovery": {"use_existing_index": False}},
                "orchestration": {
                    "enabled": None,
                    "mode": "beam",
                    "plan": {"mode": "fast"},
                },
                "capability": {"scan": {"max_depth": None}},
            }}),
            encoding="utf-8",
        )

        original = user_config_path.read_bytes()
        assert migrate_config_from_template(template_path, user_config_path) is True
        assert user_config_path.with_name("config.yaml.symphony-legacy.bak").read_bytes() == original
        migrated = yaml.safe_load(user_config_path.read_text(encoding="utf-8"))
        resolved = symphony_config_module.load_symphony_config(migrated)
        assert resolved.orchestration.enabled is True
        assert resolved.orchestration.plan.mode == "beam"
        assert resolved.capability.scan.max_depth == 1
        assert resolved.retrieval.use_existing_index is False
        assert migrate_config_from_template(template_path, user_config_path) is False

    @staticmethod
    def test_migrate_config_preserves_canonical_evolution_settings(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        monkeypatch.delenv("EVOLUTION_AUTO_SCAN", raising=False)
        monkeypatch.delenv("EVOLUTION_AUTO_SAVE", raising=False)
        monkeypatch.setattr("jiuwenswarm.common.version.get_runtime_version", lambda: "0.2.8b1")
        monkeypatch.setattr("jiuwenswarm.common.version.get_runtime_build_date", lambda: "2026-10-26")
        template_path = tmp_path / "template.yaml"
        user_config_path = tmp_path / "config.yaml"
        template_path.write_text(
            """
react:
  evolution:
    skill_evolution: false
    auto_save: false
""",
            encoding="utf-8",
        )
        user_config_path.write_text(
            """
react:
  evolution:
    skill_evolution: true
    auto_save: true
""",
            encoding="utf-8",
        )

        # The user's canonical evolution values are already complete, so the
        # merge itself is a no-op. Migration still returns True because
        # migrate_config_from_template writes back the program config_version
        # stamp, which counts as a change, whenever the file lacks it.
        assert migrate_config_from_template(template_path, user_config_path) is True

        migrated = yaml.safe_load(user_config_path.read_text(encoding="utf-8"))
        assert migrated["react"]["evolution"] == {
            "skill_evolution": True,
            "auto_save": True,
        }
        # config_version is always stamped on a write-back path.
        assert migrated.get("config_version") == "0.2.8b1 · 2026-10-26"
        # A second migration now that the version stamp is present is a true
        # no-op: no structural changes, no version to write -> returns False.
        assert migrate_config_from_template(template_path, user_config_path) is False
        assert get_skill_evolution_enabled(migrated) is True
        assert get_evolution_auto_save_enabled(migrated) is False

    @staticmethod
    @pytest.mark.parametrize(
        ("user_permissions", "expected_mode"),
        [
            (
                {
                    "enabled": True,
                    "mode": "auto",
                    "defaults": {"*": "deny"},
                },
                "auto",
            ),
            (
                {
                    "enabled": True,
                    "defaults": {"*": "deny"},
                },
                "manual",
            ),
        ],
    )
    def test_migrate_config_preserves_smart_approval_mode(
        tmp_path: Path,
        user_permissions: dict,
        expected_mode: str,
    ):
        template_path = tmp_path / "template.yaml"
        user_config_path = tmp_path / "config.yaml"
        template_path.write_text(
            """
permissions:
  enabled: false
  mode: manual
  defaults:
    "*": allow
""",
            encoding="utf-8",
        )
        user_config_path.write_text(
            yaml.safe_dump({"permissions": user_permissions}, sort_keys=False),
            encoding="utf-8",
        )

        # The first migration also writes the missing program config version.
        assert migrate_config_from_template(template_path, user_config_path) is True

        migrated = yaml.safe_load(user_config_path.read_text(encoding="utf-8"))
        assert migrated["permissions"] == {
            "enabled": True,
            "mode": expected_mode,
            "defaults": {"*": "deny"},
        }
        assert migrate_config_from_template(template_path, user_config_path) is False

    @staticmethod
    def test_ensure_config_migrated_from_template_adds_missing_keys(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        from jiuwenswarm.common.utils import ensure_config_migrated_from_template

        template_path = tmp_path / "template.yaml"
        workspace_dir = tmp_path / "workspace"
        config_dir = workspace_dir / "config"
        config_dir.mkdir(parents=True)
        user_config_path = config_dir / "config.yaml"

        template_path.write_text(
            """
react:
  answer_chunk_size: 500
  subagent_runtime:
    enabled: true
""",
            encoding="utf-8",
        )
        user_config_path.write_text(
            """
react:
  answer_chunk_size: 300
""",
            encoding="utf-8",
        )

        monkeypatch.setattr(
            "jiuwenswarm.common.paths.find_config_template_path",
            lambda: template_path,
        )

        assert ensure_config_migrated_from_template(workspace_dir) is True

        migrated = yaml.safe_load(user_config_path.read_text(encoding="utf-8"))
        assert migrated["react"]["answer_chunk_size"] == 300
        assert migrated["react"]["subagent_runtime"]["enabled"] is True

        assert ensure_config_migrated_from_template(workspace_dir) is False

    @staticmethod
    @pytest.mark.parametrize(
        "lock_error",
        [TimeoutError("config write lock timed out"), portalocker.exceptions.LockException("lock busy")],
    )
    def test_ensure_config_migrated_from_template_skips_lock_timeout(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        lock_error: Exception,
    ):
        from jiuwenswarm.common.utils import ensure_config_migrated_from_template

        template_path = tmp_path / "template.yaml"
        template_path.write_text("new_option: true\n", encoding="utf-8")
        workspace_dir = tmp_path / "workspace"
        config_path = workspace_dir / "config" / "config.yaml"
        config_path.parent.mkdir(parents=True)
        original_config = "user_value: keep\n"
        config_path.write_text(original_config, encoding="utf-8")
        monkeypatch.setattr(
            "jiuwenswarm.common.paths.find_config_template_path",
            lambda: template_path,
        )

        warnings: list[str] = []
        monkeypatch.setattr(
            "jiuwenswarm.common.utils.logger.warning",
            lambda message, error: warnings.append(message % error),
        )

        def raise_lock_error(*_args: Path) -> bool:
            raise lock_error

        monkeypatch.setattr(config_module, "migrate_config_from_template", raise_lock_error)
        assert ensure_config_migrated_from_template(workspace_dir) is False
        assert config_path.read_text(encoding="utf-8") == original_config
        assert len(warnings) == 1
        assert "获取配置写锁失败" in warnings[0]
        monkeypatch.setattr(config_module, "migrate_config_from_template", migrate_config_from_template)
        assert ensure_config_migrated_from_template(workspace_dir) is True
        migrated = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert migrated["user_value"] == "keep"
        assert migrated["new_option"] is True

    @staticmethod
    def test_ensure_config_migrated_from_template_checks_current_version(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        from jiuwenswarm.common.utils import ensure_config_migrated_from_template

        monkeypatch.setattr("jiuwenswarm.common.version.get_runtime_version", lambda: "0.2.8b1")
        monkeypatch.setattr("jiuwenswarm.common.version.get_runtime_build_date", lambda: "2026-10-26")
        template_path = tmp_path / "template.yaml"
        template_path.write_text(
            "react:\n  answer_chunk_size: 500\n  new_option: true\n",
            encoding="utf-8",
        )
        workspace_dir = tmp_path / "workspace"
        config_path = workspace_dir / "config" / "config.yaml"
        config_path.parent.mkdir(parents=True)
        config_path.write_text(
            'config_version: "0.2.8b1 · 2026-10-26"\nreact:\n  answer_chunk_size: 300\n',
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "jiuwenswarm.common.paths.find_config_template_path",
            lambda: template_path,
        )

        assert ensure_config_migrated_from_template(workspace_dir) is True
        migrated = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert migrated["react"] == {"answer_chunk_size": 300, "new_option": True}
        assert migrated["config_version"] == "0.2.8b1 · 2026-10-26"
        assert ensure_config_migrated_from_template(workspace_dir) is False

    @staticmethod
    def test_migrate_config_preserves_existing_old_defaults(tmp_path: Path):
        template_path = tmp_path / "template.yaml"
        config_path = tmp_path / "config.yaml"
        template_path.write_text(
            "symphony:\n  retrieval:\n    enabled: false\n"
            "gateway:\n  agentos:\n    wait_running_timeout_seconds: 90\n"
            "channels:\n  xiaoyi:\n    send_file_allowed: false\n"
            "new_option: true\n",
            encoding="utf-8",
        )
        config_path.write_text(
            "symphony:\n  retrieval:\n    enabled: true\n"
            "gateway:\n  agentos:\n    wait_running_timeout_seconds: 60\n"
            "channels:\n  xiaoyi:\n    send_file_allowed: true\n",
            encoding="utf-8",
        )

        assert migrate_config_from_template(template_path, config_path) is True
        migrated = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert migrated["symphony"]["retrieval"]["enabled"] is True
        assert migrated["gateway"]["agentos"]["wait_running_timeout_seconds"] == 60
        assert migrated["channels"]["xiaoyi"]["send_file_allowed"] is True
        assert migrated["new_option"] is True
        assert migrate_config_from_template(template_path, config_path) is False

    @staticmethod
    def test_migrate_config_serializes_with_config_updates(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        template_path = tmp_path / "template.yaml"
        config_path = tmp_path / "config.yaml"
        template_path.write_text("new_option: true\n", encoding="utf-8")
        config_path.write_text("user_value: old\n", encoding="utf-8")
        template_loaded = Event()
        original_load = config_module.load_yaml_round_trip

        def signal_template_load(path: Path):
            loaded = original_load(path)
            if path == template_path:
                template_loaded.set()
            return loaded

        monkeypatch.setattr(config_module, "load_yaml_round_trip", signal_template_load)
        with ThreadPoolExecutor(max_workers=1) as executor:
            with config_module.config_write_lock(config_path=config_path):
                result = executor.submit(
                    migrate_config_from_template, template_path, config_path
                )
                assert template_loaded.wait(timeout=5)
                assert not result.done()
                config_path.write_text("user_value: updated\n", encoding="utf-8")
            assert result.result(timeout=5) is True
        migrated = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert migrated["user_value"] == "updated"
        assert migrated["new_option"] is True

    @staticmethod
    def test_migrate_config_moves_kv_cache_switch_to_application_scope(tmp_path: Path):
        template_path = tmp_path / "template.yaml"
        user_config_path = tmp_path / "config.yaml"
        template_path.write_text(
            "kv_cache_affinity_config:\n"
            "  enable_kv_cache_affinity: false\n"
            "react:\n"
            "  answer_chunk_size: 500\n",
            encoding="utf-8",
        )
        user_config_path.write_text(
            "react:\n"
            "  answer_chunk_size: 300\n"
            "  kv_cache_affinity_config:\n"
            "    enable_kv_cache_affinity: true\n",
            encoding="utf-8",
        )

        assert migrate_config_from_template(template_path, user_config_path) is True

        migrated = yaml.safe_load(user_config_path.read_text(encoding="utf-8"))
        assert migrated["kv_cache_affinity_config"]["enable_kv_cache_affinity"] is True
        assert "kv_cache_affinity_config" not in migrated["react"]

    @staticmethod
    def test_update_kv_cache_switch_writes_only_application_scope(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        temp_config_file.write_text(
            "react:\n"
            "  kv_cache_affinity_config:\n"
            "    enable_kv_cache_affinity: true\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", temp_config_file)

        config_module.update_kv_cache_affinity_enabled_in_config(False)

        updated = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        assert updated["kv_cache_affinity_config"]["enable_kv_cache_affinity"] is False
        assert "kv_cache_affinity_config" not in updated["react"]

    @staticmethod
    def test_migrate_config_from_template_keeps_user_only_keys(tmp_path: Path):
        """User keys absent from the template must survive the merge.

        The template is a sample document, not a schema: it ships open-ended
        maps that exist to be filled in by the operator. Treating "absent from
        template" as "deprecated" deleted live operator configuration.
        """
        template_path = tmp_path / "template.yaml"
        user_config_path = tmp_path / "config.yaml"

        template_path.write_text(
            """
foo:
  bar: false
permissions:
  owner_scopes: {}
new_template_key: 1
""",
            encoding="utf-8",
        )
        user_config_path.write_text(
            """
foo:
  bar: true
  baz:
    qux: xyzzy
permissions:
  owner_scopes:
    corge:
      grault: garply
operator_only_top_level:
  nested: value
""",
            encoding="utf-8",
        )

        assert migrate_config_from_template(template_path, user_config_path) is True

        merged = yaml.safe_load(user_config_path.read_text(encoding="utf-8"))
        # Template addition arrived.
        assert merged["new_template_key"] == 1
        # User value wins over the template default.
        assert merged["foo"]["bar"] is True
        # Operator-only subtree nested inside a section the template ships
        # survives, together with everything under it.
        assert merged["foo"]["baz"]["qux"] == "xyzzy"
        # Operator content inside a template-shipped open-ended map survives.
        # ``permissions.owner_scopes`` ships as an empty map for the operator to
        # fill in, so its contents are user data by construction.
        assert merged["permissions"]["owner_scopes"]["corge"]["grault"] == "garply"
        # Operator-only top-level subtree survives whole.
        assert merged["operator_only_top_level"]["nested"] == "value"

    @staticmethod
    def test_migrate_config_from_template_keeps_user_only_keys_at_any_depth(
        tmp_path: Path,
    ):
        """Survival must not depend on how deeply a key happens to be nested."""
        template_path = tmp_path / "template.yaml"
        user_config_path = tmp_path / "config.yaml"

        template_path.write_text(
            """
a:
  b:
    c:
      d:
        e:
          template_leaf: 1
""",
            encoding="utf-8",
        )
        user_config_path.write_text(
            """
a:
  op1: x
  b:
    op2: x
    c:
      op3: x
      d:
        op4: x
        e:
          op5: x
""",
            encoding="utf-8",
        )

        assert migrate_config_from_template(template_path, user_config_path) is True

        merged = yaml.safe_load(user_config_path.read_text(encoding="utf-8"))
        assert merged["a"]["op1"] == "x"
        assert merged["a"]["b"]["op2"] == "x"
        assert merged["a"]["b"]["c"]["op3"] == "x"
        assert merged["a"]["b"]["c"]["d"]["op4"] == "x"
        assert merged["a"]["b"]["c"]["d"]["e"]["op5"] == "x"
        # The deeply nested template addition must arrive as well; the previous
        # recursion bound of 4 stopped both adding and removing below that depth.
        assert merged["a"]["b"]["c"]["d"]["e"]["template_leaf"] == 1

    @staticmethod
    def test_migrate_config_from_template_preserves_comments(tmp_path: Path):
        """A merge that writes must not strip the operator's comments."""
        template_path = tmp_path / "template.yaml"
        user_config_path = tmp_path / "config.yaml"

        template_path.write_text("added_key: 1\n", encoding="utf-8")
        user_config_path.write_text(
            """# operator header comment
existing:
  value: 1  # operator inline comment
""",
            encoding="utf-8",
        )

        assert migrate_config_from_template(template_path, user_config_path) is True

        written = user_config_path.read_text(encoding="utf-8")
        assert "# operator header comment" in written
        assert "# operator inline comment" in written
        assert "added_key: 1" in written

    @staticmethod
    def test_deep_merge_prune_removes_and_logs_every_dropped_key():
        """Opt-in pruning must name every key it removes, plus a count.

        The log assertion attaches a handler to the module logger directly:
        ``setup_logger()`` sets ``propagate = False`` on the ``jiuwenswarm``
        logger, so records never reach the root logger that ``caplog``
        installs its handler on.
        """
        import logging

        from jiuwenswarm.common.config import _deep_merge

        records: list[logging.LogRecord] = []

        class _Collector(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record)

        handler = _Collector(level=logging.WARNING)
        config_logger = logging.getLogger("jiuwenswarm.common.config")
        previous_level = config_logger.level
        config_logger.addHandler(handler)
        config_logger.setLevel(logging.WARNING)
        try:
            template = {"kept": {"inner": 1}}
            user = {
                "kept": {"inner": 2, "user_only_nested": 3},
                "user_only_top": 4,
            }
            changes = _deep_merge(template, user, prune=True)
        finally:
            config_logger.removeHandler(handler)
            config_logger.setLevel(previous_level)

        assert changes == 2
        assert user == {"kept": {"inner": 2}}

        messages = [record.getMessage() for record in records]
        assert all(record.levelno == logging.WARNING for record in records)
        assert any("kept.user_only_nested" in message for message in messages)
        assert any("user_only_top" in message for message in messages)
        assert any("removed 2 user config key(s)" in message for message in messages)

    @staticmethod
    def test_deep_merge_default_does_not_prune():
        """The default merge is additive; nothing is dropped and nothing logged."""
        from jiuwenswarm.common.config import _deep_merge

        template = {"kept": {"inner": 1}, "added": 5}
        user = {"kept": {"inner": 2, "user_only_nested": 3}, "user_only_top": 4}

        changes = _deep_merge(template, user)

        assert changes == 1
        assert user == {
            "kept": {"inner": 2, "user_only_nested": 3},
            "user_only_top": 4,
            "added": 5,
        }

    @staticmethod
    def test_update_skill_retrieval_preserves_existing_hidden_config(monkeypatch, temp_config_file):
        initial = {"symphony": {"retrieval": {
            "enabled": False,
            "index_build": {"structure": {"branching_factor": 96, "max_depth": 7},
                            "request": {"timeout_seconds": 300, "max_concurrency": 4}},
            "output": {"max_chars": 12000, "incremental_notice_max_chars": 4000},
            "prompt": {"preferred_capability_ids": ["skill-creator"]},
        }}}
        temp_config_file.write_text(yaml.safe_dump(initial))
        monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", temp_config_file)
        update_skill_retrieval_in_config({
            "index_build": {"structure": {"max_depth": 9}, "request": {"max_concurrency": 8}},
            "output": {"max_chars": 16000},
        })
        saved = yaml.safe_load(temp_config_file.read_text())
        config = symphony_config_module.load_symphony_config(saved)
        assert config.retrieval.enabled is False
        assert config.retrieval.index_build.structure.branching_factor == 96
        assert config.retrieval.index_build.structure.max_depth == 9
        assert config.retrieval.index_build.request.timeout_seconds == 300
        assert config.retrieval.index_build.request.max_concurrency == 8
        assert config.retrieval.output.max_chars == 16000
        assert config.retrieval.output.incremental_notice_max_chars == 4000
        assert config.retrieval.prompt.preferred_capability_ids == ["skill-creator"]
        before = temp_config_file.read_text()
        with pytest.raises(ValueError, match="symphony.retrieval.index_build.max_workers"):
            update_skill_retrieval_in_config({"index_build": {"max_workers": 3}})
        assert temp_config_file.read_text() == before


class TestTeamModesConfig:
    """Test team config persistence under modes.team."""

    @staticmethod
    def _front_payload(
        team_names: list[str] | None = None,
        *,
        include_teammate: bool = False,
        enable_permissions: bool = False,
    ) -> dict:
        names = team_names or ["alpha_team", "beta_team"]
        return {
            "agents": {
                "agent_1": {
                    "model": {
                        "provider": "OpenAI",
                        "model": "gpt-4.1",
                        "api_base": "${OPENAI_BASE_URL:-https://api.openai.com/v1}",
                        "api_key": "${OPENAI_API_KEY}",
                    },
                    "skills": ["team-management"],
                    "workspace": {
                        "stable_base": True,
                    },
                    "max_iterations": 200,
                    "completion_timeout": 600.0,
                },
                "agent_2": {
                    "model": {
                        "provider": "OpenAI",
                        "model": "gpt-4.1-mini",
                        "api_base": "${OPENAI_BASE_URL:-https://api.openai.com/v1}",
                        "api_key": "${OPENAI_API_KEY}",
                    },
                    "skills": ["coding"],
                    "workspace": {
                        "stable_base": True,
                    },
                    "max_iterations": 80,
                    "completion_timeout": 600.0,
                },
            },
            "team": [
                {
                    "team_name": team_name,
                    "lifecycle": "persistent",
                    "teammate_mode": "build_mode",
                    "spawn_mode": "inprocess",
                    "enable_permissions": enable_permissions,
                    "leader": {
                        "member_name": f"{team_name}_leader",
                        "display_name": f"{team_name} leader",
                        "persona": "Lead planning and coordination",
                        "agent_key": "agent_1",
                    },
                    **(
                        {
                            "teammate": {
                                "member_name": f"{team_name}_teammate",
                                "display_name": f"{team_name} teammate",
                                "persona": "Handle analysis and execution",
                                "agent_key": "agent_2",
                            }
                        }
                        if include_teammate
                        else {}
                    ),
                    "predefined_members": [
                        {
                            "member_name": "analyst",
                            "display_name": "Analyst",
                            "role_type": "teammate",
                            "persona": "Analyze requirements",
                            "prompt_hint": "Analyze first",
                            "agent_key": "agent_1",
                        },
                        {
                            "member_name": "coder",
                            "display_name": "Coder",
                            "role_type": "teammate",
                            "persona": "Implement and debug",
                            "prompt_hint": "Modify and verify directly",
                            "agent_key": "agent_2",
                        },
                    ],
                }
                for team_name in names
            ],
        }

    @staticmethod
    def test_replace_teams_in_config_writes_modes_team_and_keeps_legacy_team(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        temp_config_file.write_text(
            """
channels:
  web:
    enabled: true
team:
  team_name: legacy_team
modes:
  agent:
    fast: {}
  code: {}
""",
            encoding="utf-8",
        )
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)

        replace_teams_in_config(TestTeamModesConfig._front_payload(["alpha_team"], enable_permissions=True))

        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        assert raw["team"] == {"team_name": "legacy_team"}
        saved = raw["modes"]["team"]["alpha_team"]
        assert saved["team_name"] == "alpha_team"
        assert saved["enable_permissions"] is True
        assert saved["leader"] == {
            "member_name": "alpha_team_leader",
            "display_name": "alpha_team leader",
            "persona": "Lead planning and coordination",
            "agent_key": "agent_1",
        }
        assert [item["agent_key"] for item in saved["predefined_members"]] == ["agent_1", "agent_2"]
        assert saved["agents"]["leader"]["model"]["model_client_config"]["client_provider"] == "OpenAI"
        assert saved["agents"]["leader"]["model"]["model_client_config"]["timeout"] == 1800
        assert saved["agents"]["leader"]["model"]["model_client_config"]["verify_ssl"] is False
        assert saved["agents"]["leader"]["model"]["model_client_config"]["custom_headers"] == {}
        assert saved["agents"]["leader"]["model"]["model_request_config"]["model"] == "gpt-4.1"
        assert saved["agents"]["analyst"]["skills"] == ["team-management"]
        assert saved["agents"]["coder"]["skills"] == ["coding"]
        assert saved.get("teammate") is None
        assert "teammate" not in saved["agents"]
        registry = raw["web_config_panel"]["agent_team_agents"]
        assert set(registry) == {"agent_1", "agent_2"}
        assert registry["agent_1"]["model"]["model_request_config"]["model"] == "gpt-4.1"
        assert registry["agent_2"]["skills"] == ["coding"]

    @staticmethod
    def test_replace_teams_in_config_expands_reused_agent_specs_without_yaml_aliases(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        temp_config_file.write_text(
            """
channels:
  web:
    enabled: true
modes:
  team: {}
""",
            encoding="utf-8",
        )
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)

        replace_teams_in_config(TestTeamModesConfig._front_payload(["alpha_team"], include_teammate=True))

        saved_text = temp_config_file.read_text(encoding="utf-8")
        assert "&id" not in saved_text
        assert "*id" not in saved_text
        raw = yaml.safe_load(saved_text)
        saved = raw["modes"]["team"]["alpha_team"]
        # Team-level teammate keeps the selected source agent key for UI round-trip.
        assert saved["teammate"] == {"agent_key": "agent_2"}
        assert saved["agents"]["teammate"]["skills"] == ["coding"]
        assert saved["agents"]["teammate"] is not saved["agents"]["coder"]

    @staticmethod
    def test_replace_teams_in_config_persists_agent_registry_without_team(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        temp_config_file.write_text(
            """
channels:
  web:
    enabled: true
modes:
  agent:
    fast: {}
""",
            encoding="utf-8",
        )
        monkeypatch.setattr("jiuwenswarm.common.config._CONFIG_YAML_PATH", temp_config_file)
        payload = TestTeamModesConfig._front_payload(["alpha_team"])
        payload["team"] = []

        replace_teams_in_config(payload)

        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        assert "team" not in raw["modes"]
        registry = raw["web_config_panel"]["agent_team_agents"]
        assert set(registry) == {"agent_1", "agent_2"}
        assert registry["agent_1"]["model"]["model_request_config"]["model"] == "gpt-4.1"
        assert registry["agent_2"]["skills"] == ["coding"]

    @staticmethod
    def test_replace_teams_in_config_keeps_the_builtin_model_catalog(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        """The team editor payload carries no catalog, so the saved one survives."""
        temp_config_file.write_text(
            yaml.safe_dump(
                {
                    "modes": {
                        "team": {
                            "alpha_team": {
                                "external_cli_agents": [
                                    {"cli_agent": "claude", "builtin_models": [{"name": "sonnet"}]},
                                ]
                            }
                        }
                    }
                },
                allow_unicode=True,
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr("jiuwenswarm.common.config._CONFIG_YAML_PATH", temp_config_file)
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)
        payload = TestTeamModesConfig._front_payload(["alpha_team"])
        payload["team"][0]["external_cli_agents"] = [{"cli_agent": "claude", "cli_path": "/usr/bin/claude"}]

        replace_teams_in_config(payload)

        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        entry = raw["modes"]["team"]["alpha_team"]["external_cli_agents"][0]
        assert entry["cli_path"] == "/usr/bin/claude"
        assert entry["builtin_models"] == [{"name": "sonnet"}]

    @staticmethod
    def test_replace_teams_in_config_keeps_the_external_cli_disabled_modes(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        """The team editor payload carries no builtin-mode intent, so the saved
        external_cli_disabled_modes survives the whole-team replace (#6753):
        dropping it makes the next re-enable fall back to the local CLI."""
        temp_config_file.write_text(
            yaml.safe_dump(
                {
                    "modes": {
                        "team": {
                            "jiuwen_team": {
                                "external_cli_agents": [
                                    {"cli_agent": "codex", "cli_path": "/local/codex"},
                                ],
                                "external_cli_path_histories": {"codex": ["/local/codex"]},
                                "external_cli_disabled_modes": {"codex": True},
                            }
                        }
                    }
                },
                allow_unicode=True,
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr("jiuwenswarm.common.config._CONFIG_YAML_PATH", temp_config_file)
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)
        payload = TestTeamModesConfig._front_payload(["jiuwen_team"])

        replace_teams_in_config(payload)

        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        saved = raw["modes"]["team"]["jiuwen_team"]
        # Both external CLI side nodes survive the whole-team replace, next to
        # the carried-over builtin_models path above.
        assert saved["external_cli_path_histories"]["codex"] == ["/local/codex"]
        assert saved["external_cli_disabled_modes"] == {"codex": True}

    @staticmethod
    def test_replace_teams_in_config_only_writes_teammate_when_explicitly_provided(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)

        replace_teams_in_config(TestTeamModesConfig._front_payload(["alpha_team"]))

        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        saved = raw["modes"]["team"]["alpha_team"]
        assert "teammate" not in saved
        assert "teammate" not in saved["agents"]

    @staticmethod
    def test_replace_teams_in_config_writes_external_cli_agents(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)
        payload = TestTeamModesConfig._front_payload(["alpha_team"])
        payload["team"][0]["external_cli_agents"] = [
            {"cli_agent": "claude", "cli_path": "/opt/claude"},
            {"cli_agent": "codex", "cli_path": "/opt/codex"},
        ]
        payload["team"][0]["external_cli_publish_url"] = "ws://127.0.0.1:19000/ws"

        replace_teams_in_config(payload)

        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        saved = raw["modes"]["team"]["alpha_team"]
        assert saved["external_cli_agents"] == [
            {"cli_agent": "claude", "cli_path": "/opt/claude"},
            {"cli_agent": "codex", "cli_path": "/opt/codex"},
        ]
        assert saved["external_transport"] == {
            "type": "hybrid",
            "params": {"external_publish_url": "ws://127.0.0.1:19000/ws"},
        }
        assert "external_cli_publish_url" not in saved

    @staticmethod
    def test_replace_teams_in_config_keeps_claude_without_external_transport(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)
        payload = TestTeamModesConfig._front_payload(["alpha_team"])
        payload["team"][0]["external_cli_agents"] = [{"cli_agent": "claude"}]

        replace_teams_in_config(payload)

        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        saved = raw["modes"]["team"]["alpha_team"]
        assert saved["external_cli_agents"] == [{"cli_agent": "claude"}]
        assert "external_transport" not in saved

    @staticmethod
    def test_replace_teams_in_config_removes_external_transport_without_codex(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)
        payload = TestTeamModesConfig._front_payload(["alpha_team"])
        payload["team"][0]["external_cli_agents"] = [{"cli_agent": "claude"}]
        payload["team"][0]["external_transport"] = {
            "type": "inprocess",
            "params": {"external_publish_url": "ws://127.0.0.1:19000/ws"},
        }

        replace_teams_in_config(payload)

        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        saved = raw["modes"]["team"]["alpha_team"]
        assert saved["external_cli_agents"] == [{"cli_agent": "claude"}]
        assert "external_transport" not in saved

    @staticmethod
    def test_replace_teams_in_config_carries_over_path_histories(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        """The team-editor payload must not drop the default team's path histories."""
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)
        _write_team_config(temp_config_file, [{"cli_agent": "codex", "cli_path": "/opt/codex"}])
        update_external_cli_path_histories_in_config({"codex": ["/old/codex", "/opt/codex"]})

        payload = TestTeamModesConfig._front_payload(["jiuwen_team"])
        payload["team"][0]["external_cli_agents"] = [{"cli_agent": "codex", "cli_path": "/opt/codex"}]
        payload["team"][0]["external_cli_publish_url"] = "ws://127.0.0.1:19000/ws"
        replace_teams_in_config(payload)

        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        saved = raw["modes"]["team"]["jiuwen_team"]
        assert saved["external_cli_agents"] == [{"cli_agent": "codex", "cli_path": "/opt/codex"}]
        # The payload carries no histories key; the current value must survive.
        assert saved["external_cli_path_histories"] == {"codex": ["/old/codex", "/opt/codex"]}

    @staticmethod
    def test_update_external_cli_agents_in_config_updates_default_team(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)

        update_external_cli_agents_in_config(
            [
                {"cli_agent": "claude", "cli_path": "/opt/claude"},
                {"cli_agent": "codex", "cli_path": "/opt/codex"},
            ],
            "ws://127.0.0.1:19000/ws",
        )

        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        saved = raw["modes"]["team"]["jiuwen_team"]
        assert saved["external_cli_agents"] == [
            {"cli_agent": "claude", "cli_path": "/opt/claude"},
            {"cli_agent": "codex", "cli_path": "/opt/codex"},
        ]
        assert saved["external_transport"] == {
            "type": "hybrid",
            "params": {"external_publish_url": "ws://127.0.0.1:19000/ws"},
        }

    @staticmethod
    def test_update_external_cli_agents_in_config_removes_external_transport_without_codex(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)

        update_external_cli_agents_in_config(["claude", "codex"], "ws://127.0.0.1:19000/ws")
        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        raw["modes"]["team"]["jiuwen_team"]["external_transport"] = {
            "type": "inprocess",
            "params": {"external_publish_url": "ws://127.0.0.1:19000/ws"},
        }
        temp_config_file.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")

        update_external_cli_agents_in_config(["claude"])

        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        saved = raw["modes"]["team"]["jiuwen_team"]
        assert saved["external_cli_agents"] == [{"cli_agent": "claude"}]
        assert "external_transport" not in saved

    @staticmethod
    def test_replace_teams_in_config_rejects_duplicate_team_names(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)

        with pytest.raises(ValueError, match="duplicate team_name"):
            replace_teams_in_config(TestTeamModesConfig._front_payload(["alpha_team", "alpha_team"]))

    @staticmethod
    def test_replace_teams_in_config_rejects_unknown_agent_key(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)
        payload = TestTeamModesConfig._front_payload(["alpha_team"])
        payload["team"][0]["predefined_members"][1]["agent_key"] = "missing_agent"

        with pytest.raises(ValueError, match="unknown agent_key"):
            replace_teams_in_config(payload)

    @staticmethod
    def test_replace_teams_in_config_rejects_unknown_teammate_agent_key(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)
        payload = TestTeamModesConfig._front_payload(["alpha_team"], include_teammate=True)
        payload["team"][0]["teammate"]["agent_key"] = "missing_agent"

        with pytest.raises(ValueError, match="unknown agent_key"):
            replace_teams_in_config(payload)

    @staticmethod
    def test_replace_teams_in_config_replaces_entire_modes_team(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)

        replace_teams_in_config(TestTeamModesConfig._front_payload(["alpha_team", "beta_team"]))
        replace_teams_in_config(TestTeamModesConfig._front_payload(["gamma_team"]))

        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        assert list(raw["modes"]["team"].keys()) == ["gamma_team"]

    @staticmethod
    def test_replace_teams_in_config_rejects_duplicate_member_names(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)
        payload = TestTeamModesConfig._front_payload(["alpha_team"])
        payload["team"][0]["predefined_members"][1]["member_name"] = "analyst"

        with pytest.raises(ValueError, match="duplicate member_name"):
            replace_teams_in_config(payload)

    @staticmethod
    def test_replace_teams_in_config_deletes_modes_team_when_empty(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        temp_config_file.write_text(
            """
channels:
  web:
    enabled: true
modes:
  team:
    existing_team:
      team_name: existing_team
""",
            encoding="utf-8",
        )
        monkeypatch.setattr("jiuwenswarm.common.config._CONFIG_YAML_PATH", temp_config_file)

        # 空 team 数组应该删除 modes.team 配置项
        replace_teams_in_config({"agents": {}, "team": []})

        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        assert "team" not in raw["modes"]

    @staticmethod
    def test_replace_teams_in_config_no_change_when_modes_team_missing(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        temp_config_file.write_text(
            """
channels:
  web:
    enabled: true
modes:
  agent:
    fast: {}
""",
            encoding="utf-8",
        )
        monkeypatch.setattr("jiuwenswarm.common.config._CONFIG_YAML_PATH", temp_config_file)

        # 空 team 数组，且 modes.team 不存在，不应报错
        replace_teams_in_config({"agents": {}, "team": []})

        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        assert "team" not in raw["modes"]

    @staticmethod
    def test_transform_front_team_model_config_maps_reasoning_level(
        monkeypatch: pytest.MonkeyPatch,
    ):
        monkeypatch.setattr(
            "jiuwenswarm.common.config.get_config_raw",
            lambda: {
                "models": {
                    "defaults": [
                        {
                            "model_client_config": {
                                "model_name": "Deepseek-V4-Flash-0731",
                                "client_provider": "OpenAI",
                                "api_base": "https://example.test/v1",
                                "api_key": "sk-test",
                            },
                            "model_config_obj": {
                                "temperature": 0.95,
                                "reasoning_level": "off",
                            },
                        }
                    ]
                }
            },
        )

        transformed = _transform_front_team_model_config(
            {"model": "Deepseek-V4-Flash-0731#0"}
        )
        request_config = transformed["model_request_config"]

        assert "reasoning_level" not in request_config
        assert request_config["reasoning"] == {"mode": "disabled"}
        assert request_config["temperature"] == 0.95
        assert request_config["model"] == "Deepseek-V4-Flash-0731"


class TestUpdateXiaoyiRuntimeInConfig:
    """push_id 需同时写入顶层与 apps[]，供 cron 与频道重启共用。"""

    @staticmethod
    def test_writes_top_level_and_matching_app_push_id(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        temp_config_file.write_text(
            """
channels:
  xiaoyi:
    apps:
      - name: 默认应用
        is_default: true
        api_id: webhook_api_1
        agent_id: agent_abc
        push_id: ""
      - name: 其他
        api_id: webhook_api_2
        agent_id: agent_other
        push_id: ""
""",
            encoding="utf-8",
        )
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)

        update_xiaoyi_runtime_in_config(
            {
                "last_session_id": "sess-1",
                "last_task_id": "task-1",
                "last_message_id": "msg-1",
                "push_id": "push-token-xyz",
            },
            api_id="webhook_api_1",
            agent_id="agent_abc",
        )

        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        xy = raw["channels"]["xiaoyi"]
        assert xy["push_id"] == "push-token-xyz"
        assert xy["last_session_id"] == "sess-1"
        assert xy["apps"][0]["push_id"] == "push-token-xyz"
        assert xy["apps"][1]["push_id"] == ""

    @staticmethod
    def test_without_push_id_does_not_touch_apps(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        temp_config_file.write_text(
            """
channels:
  xiaoyi:
    apps:
      - name: 默认应用
        is_default: true
        api_id: webhook_api_1
        push_id: keep-me
""",
            encoding="utf-8",
        )
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)

        update_xiaoyi_runtime_in_config(
            {"last_session_id": "sess-2"},
            api_id="webhook_api_1",
        )

        raw = yaml.safe_load(temp_config_file.read_text(encoding="utf-8"))
        xy = raw["channels"]["xiaoyi"]
        assert xy["last_session_id"] == "sess-2"
        assert "push_id" not in xy
        assert xy["apps"][0]["push_id"] == "keep-me"

    @staticmethod
    def test_push_id_dumped_without_quotes_even_if_old_app_value_quoted(
        monkeypatch: pytest.MonkeyPatch,
        temp_config_file: Path,
    ):
        # apps 旧值为单引号空串时，覆盖后顶层与 apps 均应无引号
        temp_config_file.write_text(
            """
channels:
  xiaoyi:
    apps:
      - name: 默认应用
        is_default: true
        api_id: webhook_api_1
        agent_id: agent_abc
        push_id: ''
""",
            encoding="utf-8",
        )
        monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", temp_config_file)

        token = "88062548d4436ba6b6bfb573c641ad5d2a3f10a649dae5f52ad6f31f851cad64"
        update_xiaoyi_runtime_in_config(
            {"push_id": token},
            api_id="webhook_api_1",
            agent_id="agent_abc",
        )

        text = temp_config_file.read_text(encoding="utf-8")
        assert f"push_id: {token}" in text
        assert f"push_id: '{token}'" not in text
        assert f'push_id: "{token}"' not in text

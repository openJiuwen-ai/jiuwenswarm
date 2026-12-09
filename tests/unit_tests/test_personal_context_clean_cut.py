from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import yaml

from jiuwenswarm.common.schema.message import ReqMethod


def test_personal_context_api_inventory_and_legacy_removal() -> None:
    methods = {
        item.value for item in ReqMethod if item.value.startswith("personal_context.")
    }
    legacy_prefix = "p" + "cs."
    removed_methods = {
        "personal_context.runtime." + "start",
        "personal_context.runtime." + "stop",
        "personal_context.fetch.start_" + "scheduler",
        "personal_context.fetch.stop_" + "scheduler",
    }

    assert len(methods) == 26
    assert methods.isdisjoint(removed_methods)
    assert not any(item.value.startswith(legacy_prefix) for item in ReqMethod)


def test_personal_context_host_contract() -> None:
    from jiuwenswarm.server.personal_context import PersonalContextHostAPI

    legacy_module = ".".join(("jiuwenswarm", "server", "proactive" + "_" + "context"))

    assert PersonalContextHostAPI.__name__ == "PersonalContextHostAPI"
    assert importlib.util.find_spec(legacy_module) is None


@pytest.mark.asyncio
async def test_legacy_config_file_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.personal_context import PersonalContextHostAPI
    from jiuwenswarm.server.personal_context import host_api as host_module

    monkeypatch.setattr(host_module, "get_config", lambda: {})
    monkeypatch.setattr(host_module, "get_default_models", lambda _config=None: [])

    home = tmp_path / "home"
    home.mkdir()
    legacy_config = home / ("p" + "cs.yaml")
    legacy_bytes = b"enabled: false\n"
    legacy_config.write_bytes(legacy_bytes)
    read_yaml = host_module._read_yaml
    read_paths: list[Path] = []

    def read_current_config(path: Path) -> dict[str, object] | None:
        assert path != legacy_config
        read_paths.append(path)
        return read_yaml(path)

    monkeypatch.setattr(host_module, "_read_yaml", read_current_config)
    host = PersonalContextHostAPI(home=home)

    try:
        await host.start()
        status = await host.get_status()

        # Ignore the disabled legacy configuration and persist the new defaults.
        assert status.configured is True
        assert status.state == "RUNNING"
        assert status.collection_enabled is True
        assert status.agent_use_enabled is False
        config_path = home / "personal_context.yaml"
        assert host._config_path == config_path
        assert read_paths == [config_path]
        saved_bytes = config_path.read_bytes()
        saved = yaml.safe_load(saved_bytes)
        assert saved["master_enabled"] is True
        assert saved["collection_enabled"] is True
        assert saved["agent_use_enabled"] is False
        assert saved["strategy_profile"] == "rules"
        assert saved["model_index"] is None
        assert saved["model_id"] is None
        assert saved["fetch_services"] == []
        assert legacy_config.read_bytes() == legacy_bytes
    finally:
        await host.stop()
    assert config_path.read_bytes() == saved_bytes

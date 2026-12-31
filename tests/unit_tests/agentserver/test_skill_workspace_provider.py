from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.skill.workspace_provider import (
    SkillWorkspaceProvider,
    SkillWorkspaceUnavailable,
)


def test_managers_are_reused_only_within_initialized_user_workspace(
    tmp_path: Path,
) -> None:
    provider = SkillWorkspaceProvider()
    created: list[Path] = []

    def factory(ready):
        created.append(ready.workspace_dir)
        return _Manager()

    first, first_created = provider.get_or_create_manager(
        tmp_path / "user-a" / "agent",
        require_valid_state=True,
        factory=factory,
    )
    repeated, repeated_created = provider.get_or_create_manager(
        tmp_path / "user-a" / "agent",
        require_valid_state=True,
        factory=factory,
    )
    other, other_created = provider.get_or_create_manager(
        tmp_path / "user-b" / "agent",
        require_valid_state=True,
        factory=factory,
    )

    state_file = tmp_path / "user-a" / "agent" / "skills" / "skills_state.json"
    assert json.loads(state_file.read_text(encoding="utf-8")) == {
        "marketplaces": [],
        "installed_plugins": [],
        "local_skills": [],
        "skill_configs": {},
    }
    assert first is repeated
    assert other is not first
    assert (first_created, repeated_created, other_created) == (True, False, True)
    assert created == [
        (tmp_path / "user-a" / "agent").resolve(),
        (tmp_path / "user-b" / "agent").resolve(),
    ]


def test_enterprise_validation_rejects_invalid_state(tmp_path: Path) -> None:
    workspace = tmp_path / "user-a" / "agent"
    state_file = workspace / "skills" / "skills_state.json"
    state_file.parent.mkdir(parents=True)
    state_file.write_text("[]", encoding="utf-8")

    with pytest.raises(SkillWorkspaceUnavailable, match="must contain an object"):
        SkillWorkspaceProvider().ensure(workspace, require_valid_state=True)


def test_relative_path_without_data_dir_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JIUWENSWARM_DATA_DIR", raising=False)
    monkeypatch.delenv("JIUWENCLAW_DATA_DIR", raising=False)

    with pytest.raises(SkillWorkspaceUnavailable, match="must be absolute"):
        SkillWorkspaceProvider().ensure(
            "workspace-relative-probe",
            require_valid_state=False,
        )

    assert not (Path.cwd() / "workspace-relative-probe").exists()


def test_relative_path_is_anchored_on_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    anchor = tmp_path / "data-dir"
    monkeypatch.delenv("JIUWENCLAW_DATA_DIR", raising=False)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(anchor))
    probe = f"workspace-relative-probe-{tmp_path.name}"

    ready = SkillWorkspaceProvider().ensure(probe, require_valid_state=False)

    assert ready.workspace_dir == (anchor / probe).resolve()
    assert ready.state_file.is_file()
    assert not (Path.cwd() / probe).exists()


def test_relative_path_is_anchored_on_relay_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    anchor = tmp_path / "relay-data-dir"
    monkeypatch.delenv("JIUWENSWARM_DATA_DIR", raising=False)
    monkeypatch.setenv("JIUWENCLAW_DATA_DIR", str(anchor))
    probe = f"workspace-relative-relay-{tmp_path.name}"

    ready = SkillWorkspaceProvider().ensure(probe, require_valid_state=False)

    assert ready.workspace_dir == (anchor / probe).resolve()
    assert ready.state_file.is_file()
    assert not (Path.cwd() / probe).exists()


def test_primary_data_dir_takes_priority_over_relay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    primary = tmp_path / "primary-data-dir"
    relay = tmp_path / "relay-data-dir"
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(primary))
    monkeypatch.setenv("JIUWENCLAW_DATA_DIR", str(relay))

    ready = SkillWorkspaceProvider().ensure(
        "workspace-priority-probe", require_valid_state=False
    )

    assert ready.workspace_dir == (primary / "workspace-priority-probe").resolve()


def test_blank_primary_data_dir_falls_back_to_relay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = tmp_path / "relay-fallback-data-dir"
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", "   ")
    monkeypatch.setenv("JIUWENCLAW_DATA_DIR", str(relay))

    ready = SkillWorkspaceProvider().ensure(
        "workspace-blank-fallback-probe", require_valid_state=False
    )

    assert ready.workspace_dir == (
        relay / "workspace-blank-fallback-probe"
    ).resolve()


@pytest.mark.skipif(os.name != "nt", reason="drive-relative paths are Windows-specific")
def test_drive_relative_workspace_path_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "data-dir"))

    with pytest.raises(SkillWorkspaceUnavailable, match="drive-relative"):
        SkillWorkspaceProvider().ensure(
            r"C:workspace-drive-relative-probe", require_valid_state=False
        )

    assert not (Path.cwd() / "workspace-drive-relative-probe").exists()


def test_relative_data_dir_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("JIUWENCLAW_DATA_DIR", raising=False)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", "relative-data-dir")

    with pytest.raises(SkillWorkspaceUnavailable, match="must be absolute"):
        SkillWorkspaceProvider().ensure("workspace", require_valid_state=False)

    assert not (Path.cwd() / "relative-data-dir").exists()
    assert not (Path.cwd() / "workspace").exists()


class _Manager:
    pass

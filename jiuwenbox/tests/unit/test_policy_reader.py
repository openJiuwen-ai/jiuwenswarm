"""PolicyReader refuses to start when the policy file is missing."""

from __future__ import annotations

from pathlib import Path

import pytest

from jiuwenbox.server.policy_reader import PolicyReader


def test_load_policy_reads_existing_file(tmp_path: Path) -> None:
    policy_path = tmp_path / "policy.yaml"
    policy_path.write_text("version: 1\nname: unit\n", encoding="utf-8")

    policy = PolicyReader(policy_path=policy_path).load_policy()

    assert policy.name == "unit"


def test_load_policy_missing_file_raises(tmp_path: Path) -> None:
    missing = tmp_path / "missing-policy.yaml"
    reader = PolicyReader(policy_path=missing)

    with pytest.raises(FileNotFoundError, match="refusing to start with empty defaults"):
        reader.load_policy()


def test_load_policy_missing_env_path_raises(tmp_path: Path, monkeypatch) -> None:
    missing = tmp_path / "gone.yaml"
    monkeypatch.setenv("JIUWENBOX_POLICY_PATH", str(missing))
    reader = PolicyReader()

    with pytest.raises(FileNotFoundError, match="JIUWENBOX_POLICY_PATH"):
        reader.load_policy()

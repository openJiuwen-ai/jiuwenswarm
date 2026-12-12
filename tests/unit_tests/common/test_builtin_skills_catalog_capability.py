"""Unit tests for builtin catalog capability lookup and team visibility resolution."""

from __future__ import annotations

import json
from pathlib import Path

from jiuwenswarm.common.builtin_skills import (
    BUILTIN_CATALOG_NAME,
    is_builtin_catalog_capability,
    with_builtin_catalog,
)


def _create_catalog(skills_dir: Path, capability_names: tuple[str, ...] = ("skill-creator",)) -> None:
    catalog = skills_dir / BUILTIN_CATALOG_NAME
    catalog.mkdir(parents=True, exist_ok=True)
    (catalog / "SKILL.md").write_text(
        "---\nname: workswarm-builtin\ndescription: Builtin catalog\n---\n",
        encoding="utf-8",
    )
    for name in capability_names:
        leaf = catalog / "references" / "capabilities" / name
        leaf.mkdir(parents=True, exist_ok=True)
        (leaf / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Builtin capability\n---\n",
            encoding="utf-8",
        )


def test_is_builtin_catalog_capability_recognizes_installed_leaf(tmp_path: Path) -> None:
    skills_dir = tmp_path / "skills"
    _create_catalog(skills_dir, ("skill-creator", "xlsx"))

    assert is_builtin_catalog_capability(skills_dir, "skill-creator") is True
    assert is_builtin_catalog_capability(skills_dir, "xlsx") is True
    assert is_builtin_catalog_capability(skills_dir, "missing-skill") is False


def test_is_builtin_catalog_capability_rejects_invalid_names_and_missing_catalog(
    tmp_path: Path,
) -> None:
    skills_dir = tmp_path / "skills"
    _create_catalog(skills_dir, ("skill-creator",))

    for bad_name in ("", ".", "..", "../skill-creator", "a/b", "a\\b", "c:d"):
        assert is_builtin_catalog_capability(skills_dir, bad_name) is False

    (skills_dir / BUILTIN_CATALOG_NAME / "SKILL.md").unlink()
    assert is_builtin_catalog_capability(skills_dir, "skill-creator") is False


def test_with_builtin_catalog_handles_fresh_install_without_state_file(tmp_path: Path) -> None:
    skills_dir = tmp_path / "skills"
    _create_catalog(skills_dir, ("skill-creator",))

    assert with_builtin_catalog(["skill-creator"], skills_dir) == [
        BUILTIN_CATALOG_NAME,
        "skill-creator",
    ]
    assert with_builtin_catalog([BUILTIN_CATALOG_NAME, "skill-creator"], skills_dir) == [
        BUILTIN_CATALOG_NAME,
        "skill-creator",
    ]
    assert with_builtin_catalog(["unknown-skill"], skills_dir) == ["unknown-skill"]
    assert with_builtin_catalog([], skills_dir) == []


def test_with_builtin_catalog_preserves_standalone_override_and_migrated_state(
    tmp_path: Path,
) -> None:
    skills_dir = tmp_path / "skills"
    _create_catalog(skills_dir, ("skill-creator",))

    # A standalone user-customized directory takes precedence over the catalog.
    standalone = skills_dir / "skill-creator"
    standalone.mkdir(parents=True)
    (standalone / "SKILL.md").write_text("custom", encoding="utf-8")
    assert with_builtin_catalog(["skill-creator"], skills_dir) == ["skill-creator"]

    # Legacy migrated entries in skills_state.json continue to prepend the catalog.
    (skills_dir / "skills_state.json").write_text(
        json.dumps({"builtin_catalog_migrated": ["legacy-only"]}),
        encoding="utf-8",
    )
    assert with_builtin_catalog(["legacy-only"], skills_dir) == [
        BUILTIN_CATALOG_NAME,
        "legacy-only",
    ]

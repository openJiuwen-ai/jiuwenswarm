# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Regression coverage for staged design migration."""
import importlib
from pathlib import Path

import pytest


@pytest.fixture
def library(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("lib_frontmatter")


def test_preserve_original_day_when_stable_id_uses_registration_time(library, tmp_path):
    metadata = {"id": "D-20261107-1635-recovery", "slug": "recovery", "path_topic": "session-recovery",
                "path_date": "2026-08-17", "path_date_note": "Original creation date in the source design.",
                "id_time_basis": "normalization"}
    root = tmp_path / "designs"
    day = root / "archive/D_20260817_session-recovery/design.md"
    assert library.design_path_matches(day, metadata, root)
    wrong = root / "archive/D_20261107_1635_session-recovery/design.md"
    assert not library.design_path_matches(wrong, metadata, root)


def test_peer_uses_preserved_identity_before_and_after_migration(library, tmp_path):
    root = tmp_path / "local/.agents/agent-docs/designs"
    root.mkdir(parents=True)
    peer = tmp_path / "peer/.agents/agent-docs"
    old = peer / "designs/proposals/SDD-0001-recovery/design.md"
    old.parent.mkdir(parents=True)
    original = "---\nid: SDD-0001\ntype: D\n---\n# Recovery\n"
    old.write_text(original, encoding="utf-8")
    assert library.design_reference_exists("peer/SDD-0001", set(), root) is True
    assert library.design_reference_exists("peer/unknown", set(), root) is False
    old.unlink()
    old.parent.rmdir()
    target = peer / "designs/proposals/D_20260817_recovery/design.md"
    target.parent.mkdir(parents=True)
    target.write_text(original, encoding="utf-8")
    assert library.design_reference_exists("peer/SDD-0001", set(), root) is True
    assert library.design_reference_exists("peer/unknown", set(), root) is False


def test_unknown_historical_status_stays_in_index(library, tmp_path):
    generator = importlib.import_module("generate_index")
    root = tmp_path / "designs"
    doc = root / "proposals/SDD-0030-equipment/design.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("---\nid: SDD-0030\nstatus: null\n---\n# Original\n", encoding="utf-8")
    result = generator.build_index(library.iter_docs(root))
    assert "生命周期状态待核实" in result
    assert "[SDD-0030](proposals/SDD-0030-equipment/design.md)" in result


def test_historical_sdd_identity_survives_canonical_path(library, tmp_path):
    metadata = {"id": "SDD-0001", "slug": "recovery", "path_topic": "recovery",
                "path_date": "2026-08-17", "path_date_note": "Original creation date."}
    root = tmp_path / "designs"
    assert library.design_path_matches(root / "proposals/D_20260817_recovery/design.md", metadata, root)


def test_missing_historical_reference_requires_matching_original(library, tmp_path, monkeypatch):
    from types import SimpleNamespace
    import yaml

    validator = importlib.import_module("validate_feature_designs")
    monkeypatch.setattr(validator, "module_registry", lambda: SimpleNamespace(resolve=lambda value: value))
    repo = tmp_path / "local"
    root = repo / ".agents/agent-docs/designs"
    original = repo / ".agents/agent-docs/designs/proposals/SDD-0001-recovery/design.md"
    original.parent.mkdir(parents=True)
    fields = {"id": "SDD-0001", "type": "D", "slug": "recovery",
              "stage": "proposals", "status": "draft", "modules": ["session"], "related": ["missing"]}
    original.write_text("---\n" + yaml.safe_dump(fields) + "---\n# Recovery\n", encoding="utf-8")
    import subprocess
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()
    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "source")
    revision = git("rev-parse", "HEAD")
    blob = git("rev-parse", "HEAD:" + original.relative_to(repo).as_posix())
    target = root / "proposals/D_20260817_recovery/design.md"
    target.parent.mkdir(parents=True)
    current = {**fields, "legacy_path": original.relative_to(repo).as_posix(),
               "path_topic": "recovery", "path_date": "2026-08-17", "path_date_note": "Original date."}
    current["legacy_revision"] = revision
    current["legacy_blob"] = blob
    original.unlink()
    original.parent.rmdir()
    (root / "REGISTRY.md").write_text("| SDD-0001 | recovery |\n", encoding="utf-8")
    def findings(reference):
        current["related"] = [reference]
        target.write_text("---\n" + yaml.safe_dump(current) + "---\n# Recovery\n", encoding="utf-8")
        return [item.level for item in validator.run(root, None)[1] if item.code == "ref-missing"]
    assert findings("missing") == ["WARN"]
    assert findings("new-missing") == ["ERROR"]
    assert findings("missing") == ["WARN"]
    assert findings("new-missing") == ["ERROR"]
    current.pop("legacy_revision")
    assert findings("missing") == ["ERROR"]


def test_fixed_git_source_replaces_retired_migration_ledger(library, tmp_path):
    import subprocess
    repo = tmp_path / "repo"
    repo.mkdir()
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()
    git("init", "-q")
    original = ".agents/agent-docs/designs/proposals/SDD-0001-recovery/design.md"
    source = repo / original
    source.parent.mkdir(parents=True)
    source.write_text("---\nid: SDD-0001\n---\n# Recovery\n", encoding="utf-8")
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "source")
    revision, blob = git("rev-parse", "HEAD"), git("rev-parse", "HEAD:" + original)
    source.unlink()
    root = repo / ".agents/agent-docs/designs"
    target = root / "proposals/D_20260817_recovery/design.md"
    fields = {"id": "SDD-0001", "slug": "recovery", "path_topic": "recovery",
              "path_date": "2026-08-17", "path_date_note": "Original date.",
              "legacy_path": original, "legacy_revision": revision, "legacy_blob": blob}
    assert library.historical_design_migration(target, fields, root)
    assert not library.historical_design_migration(target, {**fields, "id": "SDD-0002"}, root)
    assert not library.historical_design_migration(target, {**fields, "legacy_blob": "0" * 40}, root)
    assert not (root.parent / "migration-map.json").exists()


@pytest.fixture
def design_validator(library, monkeypatch):
    from types import SimpleNamespace
    validator = importlib.import_module("validate_feature_designs")
    def resolve(value):
        if value != "session":
            raise validator.UnknownModuleError(f"unregistered module {value!r}")
        return value
    monkeypatch.setattr(validator, "module_registry", lambda: SimpleNamespace(resolve=resolve))
    return validator


@pytest.fixture
def historical_design(design_validator, tmp_path):
    import subprocess
    import yaml
    repo = tmp_path / "repository"
    root = repo / ".agents/agent-docs/designs"
    source = root / "proposals/SDD-0001-recovery/design.md"
    source.parent.mkdir(parents=True)
    fields = {"id": "SDD-0001", "type": "D", "title": "Recovery", "slug": "recovery",
              "stage": "proposals", "status": "implemented", "modules": ["legacy/module"],
              "related": ["missing"]}
    def write(path, metadata):
        path.write_text("---\n" + yaml.safe_dump(metadata) + "---\n# Recovery\n", encoding="utf-8")
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()
    write(source, fields)
    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "original")
    current = {**fields, "path_topic": "recovery", "path_date": "2026-08-17", "path_date_note": "Original date.",
               "legacy_path": source.relative_to(repo).as_posix(), "legacy_revision": git("rev-parse", "HEAD"),
               "legacy_blob": git("rev-parse", "HEAD:" + source.relative_to(repo).as_posix())}
    target = root / "proposals/D_20260817_recovery/design.md"
    target.parent.mkdir(parents=True)
    source.unlink()
    source.parent.rmdir()
    (root / "REGISTRY.md").write_text("| SDD-0001 | recovery |\n", encoding="utf-8")
    def findings(changes=None):
        write(target, {**current, **(changes or {})})
        return design_validator.run(root, None)[1]
    return root, current, findings


def new_design(root, metadata=None, folder="D_20261215_1030_recovery"):
    import yaml
    fields = {"id": "D-20261215-1030-recovery", "type": "D", "title": "Recovery", "slug": "recovery",
              "stage": "proposals", "status": "draft", "author": "Tester", "author_email": "test@example.com",
              "created": "2026-12-15", "updated": "2026-12-15", "domain": "core", "modules": ["session"]}
    fields.update(metadata or {})
    if fields.get("modules") == "absent":
        del fields["modules"]
    path = root / "proposals" / folder / "design.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\n" + yaml.safe_dump(fields) + "---\n# Recovery\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("modules", ["absent", None, []])
@pytest.mark.parametrize("strict", [False, True])
def test_optional_modules_warn_including_new_designs(design_validator, tmp_path, modules, strict):
    root = tmp_path / "designs"
    path = new_design(root, {"modules": modules})
    findings = design_validator.run(root, None, path if strict else None)[1]
    assert not [item for item in findings if item.level == "ERROR"]
    assert [(item.level, item.code) for item in findings if item.code == "modules-missing"] == [("WARN", "modules-missing")]


@pytest.mark.parametrize("modules", [["wrong"], ["session", "wrong"], [""], [42], "session", {}])
def test_wrong_module_is_an_error_for_new_designs(design_validator, tmp_path, modules):
    root = tmp_path / "designs"
    path = new_design(root, {"modules": modules})
    findings = design_validator.run(root, None, path)[1]
    assert [item.level for item in findings if item.code == "modules-registry"] == ["ERROR"]


def test_historical_exceptions_match_fixed_fields(historical_design):
    _, _, findings = historical_design
    preserved = findings()
    assert not [item for item in preserved if item.level == "ERROR"]
    for code in ["modules-registry", "status-value", "ref-missing"]:
        assert [item.level for item in preserved if item.code == code] == ["WARN"]
    changed = findings({"modules": ["legacy/module", "wrong"], "status": "new-invalid", "related": ["new-missing"]})
    assert [item.level for item in changed if item.code == "modules-registry"] == ["WARN", "ERROR"]
    assert [item.level for item in changed if item.code == "status-value"] == ["ERROR"]
    assert [item.level for item in changed if item.code == "ref-missing"] == ["ERROR"]
    assert [item.level for item in findings() if item.code == "status-value"] == ["WARN"]


def test_historical_status_stage_exception_is_not_transferable(historical_design):
    _, _, findings = historical_design
    result = findings({"status": "in-development"})
    assert [item.level for item in result if item.code == "status-stage"] == ["ERROR"]


def test_corrupt_registry_is_not_a_historical_exception(design_validator, historical_design, monkeypatch):
    from types import SimpleNamespace
    def resolve(value):
        raise ValueError("MODULES.yaml: imported repository identity is incorrect")
    monkeypatch.setattr(design_validator, "module_registry", lambda: SimpleNamespace(resolve=resolve))
    _, _, findings = historical_design
    assert [item.level for item in findings() if item.code == "modules-registry"] == ["ERROR"]


def test_current_history_claim_cannot_hide_a_new_reference(historical_design):
    _, _, findings = historical_design
    result = findings({"related": ["new-missing"], "legacy_unresolved_related": ["new-missing"]})
    assert [item.level for item in result if item.code == "ref-missing"] == ["ERROR"]


@pytest.mark.parametrize("evidence", ["blob", "revision", "checkout"])
def test_unverifiable_history_does_not_grant_exceptions(library, historical_design, evidence):
    import shutil
    root, metadata, findings = historical_design
    findings()
    target = root / "proposals/D_20260817_recovery/design.md"
    changes = {"legacy_blob": "0" * 40} if evidence == "blob" else {"legacy_revision": "0" * 40}
    if evidence == "checkout":
        exported = root.parents[2].parent / "exported/.agents/agent-docs/designs"
        (exported / target.relative_to(root)).parent.mkdir(parents=True)
        shutil.copyfile(target, exported / target.relative_to(root))
        assert library.historical_design_source(exported / target.relative_to(root), metadata, exported) is None
    else:
        result = findings(changes)
        assert [item.level for item in result if item.code == "modules-registry"] == ["ERROR"]
        assert [item.level for item in result if item.code == "status-value"] == ["ERROR"]
        assert [item.level for item in result if item.code == "ref-missing"] == ["ERROR"]


@pytest.mark.parametrize("metadata,folder", [
    ({"path_date": "2000-01-01", "path_date_note": "Claimed source."}, "D_20000101_recovery"),
    ({"path_date": None, "path_date_note": "Unknown source."}, "D_recovery"),
    ({"path_date": "2026-12-15", "path_date_note": "Claimed source.", "path_time": "10:29", "path_time_note": "Claimed clock."}, "D_20261215_1029_recovery"),
    ({"path_date": "2026-12-15", "path_date_note": "Claimed source.", "path_time": "10:30", "path_time_note": "Claimed clock."}, "D_20261215_1030_recovery"),
])
def test_new_design_cannot_use_historical_time_overrides(design_validator, tmp_path, metadata, folder):
    root = tmp_path / "designs"
    path = new_design(root, metadata, folder)
    findings = design_validator.run(root, None, path)[1]
    assert "folder-name" in [item.code for item in findings if item.level == "ERROR"]


def test_new_design_uses_its_creation_minute(design_validator, tmp_path):
    root = tmp_path / "designs"
    path = new_design(root)
    findings = design_validator.run(root, None, path)[1]
    assert not [item for item in findings if item.level == "ERROR"]


@pytest.fixture
def alias_designs(design_validator, tmp_path):
    root = tmp_path / "repository/.agents/agent-docs/designs"
    a = {"id": "D-20261215-1030-alpha", "slug": "alpha", "title": "Alpha",
         "legacy_id": "SDD-0001", "legacy_directory_id": "SDD-0001-alpha"}
    b = {"id": "D-20261215-1031-beta", "slug": "beta", "title": "Beta",
         "legacy_id": "SDD-0002", "legacy_directory_id": "SDD-0002-beta"}
    def findings(first=None, second=None):
        new_design(root, {**a, **(first or {})}, "D_20261215_1030_alpha")
        new_design(root, {**b, **(second or {})}, "D_20261215_1031_beta")
        return design_validator.run(root, None)[1]
    return root, a, b, findings


@pytest.mark.parametrize("target", ["SDD-0002", "SDD-0002-beta", "repository/SDD-0002-beta", "repository/D-20261215-1031-beta"])
def test_alias_replacement_requires_a_backlink(alias_designs, target):
    _, _, _, findings = alias_designs
    result = findings({"supersedes": target})
    assert [item.level for item in result if item.code == "replacement-link"] == ["ERROR"]
    assert not [item for item in result if item.code == "ref-missing"]


@pytest.mark.parametrize("target", ["D-20261215-1030-alpha", "SDD-0001", "SDD-0001-alpha",
                                   "repository/SDD-0001", "repository/SDD-0001-alpha", "repository/D-20261215-1030-alpha"])
def test_self_replacement_is_rejected_through_any_identity(alias_designs, target):
    _, _, _, findings = alias_designs
    result = findings({"supersedes": target})
    errors = [item for item in result if item.code == "replacement-link"]
    assert len(errors) == 1 and errors[0].level == "ERROR" and "same design" in errors[0].message


@pytest.mark.parametrize("forward,backward", [
    ("D-20261215-1031-beta", "SDD-0001-alpha"),
    ("SDD-0002-beta", "D-20261215-1030-alpha"),
    ("SDD-0002", "SDD-0001"),
    ("repository/SDD-0002-beta", "repository/SDD-0001-alpha"),
    (["SDD-0002-beta"], "repository/D-20261215-1030-alpha"),
    ("repository/D-20261215-1031-beta", ["SDD-0001-alpha"]),
])
def test_reciprocal_replacements_accept_mixed_identity_forms(alias_designs, forward, backward):
    _, _, _, findings = alias_designs
    result = findings({"supersedes": forward}, {"superseded-by": backward})
    assert not [item for item in result if item.level == "ERROR"]


@pytest.mark.parametrize("targets", [
    ["D-20261215-1031-beta", "SDD-0002-beta"],
    ["SDD-0002", "repository/SDD-0002-beta"],
    ["repository/D-20261215-1031-beta", "SDD-0002-beta"],
])
def test_multiple_aliases_cannot_duplicate_one_replacement_target(alias_designs, targets):
    _, _, _, findings = alias_designs
    result = findings({"supersedes": targets}, {"superseded-by": "SDD-0001-alpha"})
    errors = [item for item in result if item.code == "replacement-link"]
    assert len(errors) == 1 and errors[0].level == "ERROR" and "duplicate design target" in errors[0].message


@pytest.mark.parametrize("collision", [
    {"legacy_id": "D-20261215-1030-alpha"},
    {"legacy_id": "SDD-0001"},
    {"legacy_directory_id": "SDD-0001-alpha"},
    {"legacy_directory_id": "D-20261215-1030-alpha"},
])
def test_ambiguous_alias_is_reported_even_without_replacement_edges(alias_designs, collision):
    _, _, _, findings = alias_designs
    result = findings(second=collision)
    errors = [item for item in result if item.code == "design-alias"]
    assert len(errors) == 1 and errors[0].level == "ERROR" and "ambiguous design identity" in errors[0].message


def test_alias_resolution_returns_the_canonical_owner(library, alias_designs):
    root, a, b, _ = alias_designs
    designs = {a['id']: a, b['id']: b}
    for reference in [a['id'], a['legacy_id'], a['legacy_directory_id'], 'repository/'+a['legacy_directory_id']]:
        target, catalog = library.design_reference_catalog(reference, designs, root)
        assert target == a['id'] and catalog is designs


def test_alias_validation_cache_is_limited_to_one_run(alias_designs):
    _, _, _, findings = alias_designs
    assert not [item for item in findings() if item.level == "ERROR"]
    assert [item for item in findings(second={"legacy_id": "SDD-0001"}) if item.code == "design-alias"]
    assert not [item for item in findings() if item.level == "ERROR"]


def test_peer_directory_alias_keeps_its_owner_across_migration(library, tmp_path):
    import yaml
    root = tmp_path / "repository/.agents/agent-docs/designs"
    root.mkdir(parents=True)
    peer = tmp_path / "peer/.agents/agent-docs/designs"
    original = peer / "proposals/SDD-0002-beta/design.md"
    original.parent.mkdir(parents=True)
    fields = {"id": "SDD-0002", "type": "D", "slug": "beta"}
    original.write_text("---\n"+yaml.safe_dump(fields)+"---\n# Beta\n", encoding="utf-8")
    target, catalog = library.design_reference_catalog("peer/SDD-0002-beta", {}, root)
    assert target == "SDD-0002" and catalog[target]['id'] == target
    migrated = peer / "proposals/D_20260817_beta/design.md"
    migrated.parent.mkdir(parents=True)
    fields['legacy_directory_id'] = original.parent.name
    original.unlink()
    original.parent.rmdir()
    migrated.write_text("---\n"+yaml.safe_dump(fields)+"---\n# Beta\n", encoding="utf-8")
    target, catalog = library.design_reference_catalog("peer/SDD-0002-beta", {}, root)
    assert target == "SDD-0002" and catalog[target]['id'] == target

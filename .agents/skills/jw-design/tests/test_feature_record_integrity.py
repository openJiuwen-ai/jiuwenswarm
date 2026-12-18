"""Check F migration boundaries through the real synchronization entrypoints."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

from test_feature_records import historical_record, new_pair, sync_module, write


@pytest.mark.skipif(sys.platform != "win32", reason="Requires Windows case-insensitive directory aliases")
@pytest.mark.parametrize("alias_path", [".agents/Agent-Docs", ".AGENTS/AGENT-DOCS"])
def test_windows_root_alias_keeps_direct_historical_mapping(sync_module, tmp_path, alias_path):
    repository = tmp_path / "repo"
    root = repository / ".agents/agent-docs"
    record, _ = historical_record(root)
    before = record.read_bytes()
    alias = repository / alias_path
    assert alias.samefile(root)
    docs = [sync_module.read_document(path, alias) for path in sync_module.source_document_paths(alias)]
    assert sync_module.reference_findings(alias, docs)[2] == []
    sync_module.synchronize(alias, None)
    assert record.read_bytes() == before


@pytest.mark.parametrize("module", ["invented-business-module", ".agents"])
def test_new_f_rejects_unregistered_business_modules(sync_module, new_pair, module):
    root, _, record = new_pair
    registry = root / "architecture/MODULES.yaml"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(yaml.safe_dump(dict(version=1, repository="local", modules={
        "harness": dict(name="harness", parent=None)})), encoding="utf-8")
    fields = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    fields["modules"] = [module]
    write(root, record.relative_to(root), fields,
          "# Checkpoint\n[D](../designs/proposals/SDD-0001-recovery/design.md)\n")
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="unregistered module"):
        sync_module.synchronize(root, None, record)
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_f_evidence_is_not_a_source_or_formal_index_entry(sync_module, new_pair):
    root, _, _ = new_pair
    attachment = write(root, "feature-impl/assets/original/F_01_checkpoint.md",
                       dict(type="F", id="F_01_checkpoint", author="Historical", modules=[], designs=None),
                       "# Original evidence\n")
    before = attachment.read_bytes()
    assert attachment not in sync_module.source_document_paths(root)
    sync_module.synchronize(root, None, paths=["feature-impl"])
    assert attachment.read_bytes() == before
    assert "F_01_checkpoint" not in (root / "INDEX.md").read_text(encoding="utf-8")


def test_unrelated_scope_keeps_existing_f_diagnostic_visible_without_blocking(sync_module, new_pair):
    root, _, record = new_pair
    fields = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    fields["designs"] = ["SDD-9999"]
    write(root, record.relative_to(root), fields, "# Checkpoint\n")
    current = write(root, "specs/S_01_unrelated.md", dict(id="S_01_unrelated", type="S", author="Original",
                    modules=["runtime"], files=[]), "# Unrelated contract\n")
    original = record.read_bytes()
    sync_module.synchronize(root, None, current)
    assert record.read_bytes() == original
    assert any("no current owning D" in issue for issue in sync_module.check_documents(root, None)[3])


def test_planned_header_cannot_hide_an_ownership_error(sync_module, new_pair, monkeypatch):
    root, _, record = new_pair
    actual = sync_module.updated_text

    def corrupt(doc, metadata):
        text = actual(doc, metadata)
        if doc.path != record:
            return text
        header = sync_module._FRONTMATTER.match(text)
        return text[:header.start(1)] + header[1].replace("SDD-0001", "SDD-9999") + text[header.end(1):]

    monkeypatch.setattr(sync_module, "updated_text", corrupt)
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="no current owning D"):
        sync_module.synchronize(root, None, record)
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_f_validation_does_not_take_over_an_unrelated_type_map(sync_module, tmp_path):
    current = write(tmp_path, "specs/S_01_current.md", dict(id="S_01_current", type="S", author="Original",
                    modules=["runtime"], files=[]), "# Current contract\n")
    mapping = tmp_path / "specs/assets/migration-map.json"
    mapping.parent.mkdir(parents=True)
    mapping.write_text(json.dumps({"specs/old.md": "specs/still-pending.md"}), encoding="utf-8")
    sync_module.synchronize(tmp_path, None, current)


def test_scoped_legacy_template_cannot_create_a_new_f_after_migration(sync_module, new_pair):
    root, _, record = new_pair
    fields = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    fields.update(author_pending=True, author_email="original@example.invalid", designs=[], design_note="Not a valid new F")
    legacy = write(root, "features/F_20261217_1200_checkpoint.md", fields, "# New template\n")
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="legacy features layout"):
        sync_module.synchronize(root, None, paths=[legacy.relative_to(root)])
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_new_d_change_cannot_hide_a_new_error_in_an_unselected_f(sync_module, new_pair, monkeypatch):
    root, design, _ = new_pair
    actual = sync_module.updated_text
    def corrupt(doc, metadata):
        text = actual(doc, metadata)
        if doc.path != design:
            return text
        header = sync_module._FRONTMATTER.match(text)
        return text[:header.start(1)] + header[1].replace("SDD-0001", "SDD-0002") + text[header.end(1):]
    monkeypatch.setattr(sync_module, "updated_text", corrupt)
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="no current owning D"):
        sync_module.synchronize(root, None, design)
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_selected_history_still_blocks_a_broken_mapping(sync_module, tmp_path):
    root = tmp_path / "repo/.agents/agent-docs"
    record, mapping = historical_record(root)
    mapping.write_text("{}", encoding="utf-8")
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="original source key"):
        sync_module.synchronize(root, None, paths=[record.relative_to(root)])
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_scoped_pending_flag_does_not_turn_history_into_a_new_ownerless_f(sync_module, tmp_path):
    root = tmp_path / "repo/.agents/agent-docs"
    record, _ = historical_record(root)
    fields = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    fields["author_pending"] = True
    write(root, record.relative_to(root), fields, "# New pending template\n")
    with pytest.raises(ValueError):
        sync_module.synchronize(root, None, paths=[record.relative_to(root)])


def test_relative_document_option_cannot_claim_a_historical_creation_exception(sync_module, tmp_path, monkeypatch):
    root = tmp_path / "repo/.agents/agent-docs"
    record, _ = historical_record(root, designs=[])
    monkeypatch.chdir(root)
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="historical path_date/path_time|exactly one"):
        sync_module.synchronize(root, None, record.relative_to(root))
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_new_f_requires_one_declaration_not_repeated_aliases(sync_module, new_pair):
    root, _, record = new_pair
    fields = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    fields["designs"] = ["SDD-0001", "SDD-0001"]
    write(root, record.relative_to(root), fields,
          "# Checkpoint\n[D](../designs/proposals/SDD-0001-recovery/design.md)\n")
    with pytest.raises(ValueError, match="exactly one"):
        sync_module.synchronize(root, None, record)


@pytest.mark.parametrize("source_name", ["F_20260928_1234_checkpoint.md", "checkpoint.md"])
@pytest.mark.parametrize("keep_minute", [False, True])
def test_history_does_not_drop_an_evidenced_original_minute(sync_module, tmp_path, source_name, keep_minute):
    repository = tmp_path / "repo"
    root = repository / ".agents/agent-docs"
    source = ".agents/agent-docs/features/" + source_name
    original = write(repository, source, dict(id="F_20260928_1234_checkpoint", type="F", author="Original",
                     modules=["harness"], designs=None, design_note="Unknown history"),
                     "# Checkpoint\nOriginal creation time is in the stable ID.\n")
    subprocess.run(["git", "init", "--quiet", str(repository)], check=True)
    subprocess.run(["git", "-C", str(repository), "add", ".agents"], check=True)
    subprocess.run(["git", "-C", str(repository), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "commit", "--quiet", "-m", "Original fixture"], check=True)
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repository), *args])
    revision = git("rev-parse", "HEAD").decode().strip()
    blob = git("rev-parse", revision + ":" + source).decode().strip()
    raw = git("show", blob)
    fields = yaml.safe_load(original.read_text(encoding="utf-8").split("---", 2)[1])
    fields.update(migration_source=source, migration_revision=revision, migration_blob=blob,
                  migration_sha256=hashlib.sha256(raw).hexdigest(), path_date="2026-09-28",
                  path_date_note="Original filename date", path_topic="checkpoint")
    if keep_minute:
        fields.update(path_time="12:34", path_time_note="Original stable ID minute")
    record = write(root, "feature-impl/F_20260928" + ("_1234" if keep_minute else "") + "_checkpoint.md",
                   fields, "# Checkpoint\n")
    original.unlink()
    mapping = root / "feature-impl/assets/migration-map.json"
    mapping.parent.mkdir(parents=True)
    mapping.write_text(json.dumps({source: record.relative_to(repository).as_posix()}), encoding="utf-8")
    if keep_minute:
        sync_module.synchronize(root, None)
    else:
        with pytest.raises(ValueError, match="original.*minute|original.*precision"):
            sync_module.synchronize(root, None)

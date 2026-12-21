"""Exercise F migration, ownership, navigation and atomic write boundaries."""
import hashlib
import importlib
import json
from pathlib import Path
import subprocess

import pytest
import yaml


@pytest.fixture
def sync_module(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("sync_documents")


def write(root, relative, metadata, body):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\n" + yaml.safe_dump(metadata, sort_keys=False) + "---\n\n" + body, encoding="utf-8")
    return path


@pytest.fixture
def new_pair(sync_module, tmp_path):
    design = write(tmp_path, "designs/proposals/SDD-0001-recovery/design.md",
                   dict(id="SDD-0001", type="D", slug="recovery", author="Original", modules=[]),
                   "# Recovery\n\n[F](../../../feature-impl/F_20261217_1200_recovery_checkpoint.md)\n")
    record = write(tmp_path, "feature-impl/F_20261217_1200_recovery_checkpoint.md",
                   dict(id="F_20261217_1200_checkpoint", type="F", author="Original", modules=["harness"],
                        files=[], designs=["SDD-0001"]),
                   "# Checkpoint\n\n[D](../designs/proposals/SDD-0001-recovery/design.md)\n")
    return tmp_path, design, record


def test_new_f_uses_owning_design_theme_and_both_body_links(sync_module, new_pair):
    root, _, record = new_pair
    docs = [sync_module.read_document(p, root) for p in sync_module.source_document_paths(root)]
    assert sync_module.reference_findings(root, docs)[2] == []
    assert sync_module.synchronize(root, None, record) == 1
    assert "F_20261217_1200_checkpoint" in (root / "feature-impl/INDEX.md").read_text(encoding="utf-8")
    assert not (root / "features/INDEX.md").exists()


@pytest.mark.parametrize("declaration", [None, [], ["SDD-0001", "SDD-0002"], ["peer/SDD-0001"]])
def test_new_f_invalid_ownership_leaves_every_file_unchanged(sync_module, new_pair, declaration):
    root, _, record = new_pair
    data = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    data.update(designs=declaration, design_note="No invented owner")
    write(root, record.relative_to(root), data, "# Checkpoint\n")
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(ValueError):
        sync_module.synchronize(root, None, record)
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_one_direction_or_comment_does_not_satisfy_body_navigation(sync_module, new_pair):
    root, design, _ = new_pair
    design.write_text(design.read_text(encoding="utf-8").replace("[F](", "<!-- [F](") + " -->\n", encoding="utf-8")
    docs = [sync_module.read_document(p, root) for p in sync_module.source_document_paths(root)]
    assert any("missing D/F body link" in item for item in sync_module.reference_findings(root, docs)[2])


def historical_record(root, *, designs=None):
    repository = root.parents[1]
    subprocess.run(["git", "init", "--quiet", str(repository)], check=True)
    original = write(root, "features/harness/F_01_checkpoint.md",
                     dict(id="F_01_checkpoint", type="F", author="Original", author_email="original@example.invalid",
                          modules=["harness"], files=[], designs=designs,
                          design_note="Unknown historical design" if designs is None else "No independent original design"),
                     "# Checkpoint\n\nDate: 2026-09-28\n")
    subprocess.run(["git", "-C", str(repository), "add", ".agents"], check=True)
    subprocess.run(["git", "-C", str(repository), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "commit", "--quiet", "-m", "Original fixture"], check=True)
    source = original.relative_to(repository).as_posix()
    revision = subprocess.check_output(["git", "-C", str(repository), "rev-parse", "HEAD"], text=True).strip()
    blob = subprocess.check_output(["git", "-C", str(repository), "rev-parse", revision + ":" + source], text=True).strip()
    raw = subprocess.check_output(["git", "-C", str(repository), "show", blob])
    fields = yaml.safe_load(raw.decode().split("---", 2)[1])
    fields.update(migration_source=source, migration_revision=revision, migration_blob=blob,
                  migration_sha256=hashlib.sha256(raw).hexdigest(), path_date="2026-09-28",
                  path_date_note="Original body date", path_topic="checkpoint")
    record = write(root, "feature-impl/F_20260928_checkpoint.md", fields, "# Checkpoint\n\nDate: 2026-09-28\n")
    original.unlink()
    mapping = root / "feature-impl/assets/migration-map.json"
    mapping.parent.mkdir(parents=True)
    mapping.write_text(json.dumps({source: record.relative_to(repository).as_posix()}), encoding="utf-8")
    return record, mapping


def test_verified_history_retains_unknown_owner_date_identity_and_email(sync_module, tmp_path):
    root = tmp_path / "repo/.agents/agent-docs"
    record, _ = historical_record(root)
    before = record.read_bytes()
    docs = [sync_module.read_document(p, root) for p in sync_module.source_document_paths(root)]
    assert sync_module.reference_findings(root, docs)[2] == []
    sync_module.synchronize(root, None)
    assert record.read_bytes() == before


@pytest.mark.parametrize("corruption", ["missing-source-key", "missing-target", "changed-author", "changed-design", "bad-sha"])
def test_history_exception_requires_unchanged_source_and_direct_mapping(sync_module, tmp_path, corruption):
    root = tmp_path / "repo/.agents/agent-docs"
    record, mapping = historical_record(root)
    if corruption == "missing-source-key":
        mapping.write_text("{}", encoding="utf-8")
    elif corruption == "missing-target":
        data = json.loads(mapping.read_text());data[next(iter(data))] = ".agents/agent-docs/missing.md"
        mapping.write_text(json.dumps(data), encoding="utf-8")
    else:
        fields = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
        fields[{"changed-author": "author", "changed-design": "designs", "bad-sha": "migration_sha256"}[corruption]] = (
            ["SDD-0001"] if corruption == "changed-design" else "Changed")
        write(root, record.relative_to(root), fields, "# Checkpoint\n")
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(ValueError):
        sync_module.synchronize(root, None)
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("missing", ["id", "modules"])
def test_new_f_requires_explicit_identity_and_business_module(sync_module, new_pair, missing):
    root, _, record = new_pair
    fields = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    fields.pop(missing)
    write(root, record.relative_to(root), fields, "# Checkpoint\n")
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(ValueError):
        sync_module.synchronize(root, None, record)
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_new_f_does_not_accept_historical_time_override(sync_module, new_pair):
    root, _, record = new_pair
    fields = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    fields.update(path_date="2026-09-28", path_date_note="Not an original source")
    write(root, record.relative_to(root), fields, "# Checkpoint\n")
    with pytest.raises(ValueError, match="historical path_date/path_time"):
        sync_module.synchronize(root, None, record)



def test_new_f_cannot_use_legacy_directory_after_migration(sync_module, new_pair):
    root, _, record = new_pair
    fields = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    legacy = write(root, "features/F_20261217_1200_checkpoint.md", fields, "# Checkpoint\n")
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="legacy features layout"):
        sync_module.synchronize(root, None, legacy)
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_f_filename_cannot_bypass_validation_with_reference_type(sync_module, new_pair):
    root, _, record = new_pair
    fields = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    fields["type"] = "reference"
    write(root, record.relative_to(root), fields, "# Checkpoint\n")
    with pytest.raises(ValueError, match="type: F"):
        sync_module.synchronize(root, None, record)

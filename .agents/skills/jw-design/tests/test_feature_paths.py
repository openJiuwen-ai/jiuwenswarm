# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise progressive F paths with explicit local ownership."""

import hashlib
import importlib
import json
import os
from pathlib import Path
import subprocess

import pytest
import yaml


@pytest.fixture
def sync_module(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("sync_documents")


def write(root, relative, metadata, body="# Record\n"):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n" + yaml.safe_dump(metadata, sort_keys=False) + "---\n\n" + body,
        encoding="utf-8",
    )
    return path


def fields(identifier="F_20261221_1200_checkpoint", **extra):
    return dict(
        id=identifier,
        type="F",
        author="Original",
        author_email="original@example.invalid",
        modules=[],
        files=[],
        designs=[],
        design_note="No independent design",
        **extra,
    )


def paired_record(root, **overrides):
    """A valid new F in a tree that can still contain legacy F files."""
    data = fields()
    data.update(designs=["SDD-0001"], modules=["harness"])
    data.update(overrides)
    write(
        root,
        "designs/proposals/SDD-0001-checkpoint/design.md",
        {
            "id": "SDD-0001",
            "type": "D",
            "slug": "checkpoint",
            "author": "Original",
            "modules": [],
        },
        "# Checkpoint\n\n[F](../../../feature-impl/F_20261221_1200_checkpoint.md)\n",
    )
    return write(
        root,
        "feature-impl/F_20261221_1200_checkpoint.md",
        data,
        "# Record\n\n[D](../designs/proposals/SDD-0001-checkpoint/design.md)\n",
    )


def snapshot(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("layout", ["legacy", "mixed", "final"])
def test_layout_indexes_keep_each_live_record_and_original_bytes(
    sync_module, tmp_path, layout
):
    root = tmp_path
    originals = []
    if layout != "final":
        originals.append(
            write(root, "features/harness/F_01_legacy.md", fields("F_01_legacy"))
        )
    if layout != "legacy":
        originals.append(paired_record(root))
    before = {p: p.read_bytes() for p in originals}
    sync_module.synchronize(root, None)
    for path in originals:
        assert path.read_bytes() == before[path]
        text = (
            path.parent.parent / "INDEX.md"
            if path.parent.name == "harness"
            else path.parent / "INDEX.md"
        ).read_text(encoding="utf-8")
        assert path.name in text
        assert (root / "INDEX.md").read_text(encoding="utf-8").count(path.name) == 1
    assert (root / "features/INDEX.md").exists() == (layout != "final")
    assert (root / "feature-impl/INDEX.md").exists() == (layout != "legacy")
    state = snapshot(root)
    sync_module.synchronize(root, None)
    assert snapshot(root) == state


def test_selected_legacy_maintenance_is_allowed_in_mixed_layout(sync_module, tmp_path):
    legacy = write(tmp_path, "features/F_01_existing.md", fields("F_01_existing"))
    current = paired_record(tmp_path)
    before = current.read_bytes()
    sync_module.synchronize(tmp_path, None, legacy)
    assert current.read_bytes() == before
    assert "Original" in legacy.read_text(encoding="utf-8")
    assert "F_01_existing" in (tmp_path / "features/INDEX.md").read_text(
        encoding="utf-8"
    )


def test_pending_legacy_template_is_rejected_atomically_in_mixed_layout(
    sync_module, tmp_path
):
    (tmp_path / "feature-impl").mkdir()
    record = write(
        tmp_path, "features/F_20261221_1200_checkpoint.md", fields(author_pending=True)
    )
    before = snapshot(tmp_path)
    with pytest.raises(ValueError, match="legacy features layout"):
        sync_module.synchronize(tmp_path, None, record)
    assert snapshot(tmp_path) == before


def test_new_template_uses_creator_and_owning_design(sync_module, tmp_path):
    record = paired_record(
        tmp_path, author_pending=True, author=None, author_email=None
    )
    sync_module.synchronize(
        tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"), record
    )
    data = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    assert (
        data["author"] == "Creator"
        and data["author_email"] == "creator@example.invalid"
    )
    assert "author_pending" not in data
    assert data["designs"] == ["SDD-0001"] and data["modules"] == ["harness"]
    assert not (tmp_path / "features/INDEX.md").exists()


@pytest.mark.parametrize(
    "declaration", [None, [], ["SDD-0001", "SDD-0002"], ["peer/SDD-0001"]]
)
def test_verified_history_preserves_existing_relation_semantics(
    sync_module, tmp_path, declaration
):
    root = tmp_path / "repo/.agents/agent-docs"
    record, _ = historical_record(root, designs=declaration)
    before = record.read_bytes()
    sync_module.synchronize(root, None)
    assert record.read_bytes() == before
    docs = [
        sync_module.read_document(p, root)
        for p in sync_module.source_document_paths(root)
    ]
    assert sync_module.reference_findings(root, docs)[2] == []


@pytest.mark.parametrize(
    "change", ["nested", "bad-name", "missing-id", "wrong-type", "historic-override"]
)
def test_invalid_new_path_fails_without_partial_writes(sync_module, tmp_path, change):
    data = fields()
    relative = "feature-impl/F_20261221_1200_checkpoint.md"
    if change == "nested":
        relative = "feature-impl/harness/F_20261221_1200_checkpoint.md"
    elif change == "bad-name":
        relative = "feature-impl/F_20261221_1200_other.md"
    elif change == "missing-id":
        del data["id"]
    elif change == "wrong-type":
        data["type"] = "reference"
    else:
        data.update(path_date="2026-09-28", path_date_note="Not verified")
    record = write(tmp_path, relative, data)
    before = snapshot(tmp_path)
    with pytest.raises(ValueError):
        sync_module.synchronize(tmp_path, None, record)
    assert snapshot(tmp_path) == before


def test_assets_are_opaque_and_reference_navigation_is_not_f(sync_module, tmp_path):
    record = paired_record(tmp_path)
    evidence = tmp_path / "feature-impl/assets/F_original.md"
    evidence.parent.mkdir()
    evidence.write_text("not YAML and [old](missing.md)\n", encoding="utf-8")
    navigation = write(
        tmp_path, "feature-impl/README.md", {"type": "reference", "author": "Original"}
    )
    before = evidence.read_bytes()
    assert evidence not in sync_module.source_document_paths(tmp_path)
    assert sync_module.read_document(navigation, tmp_path).section == "reference"
    sync_module.synchronize(tmp_path, None)
    assert evidence.read_bytes() == before
    assert record.name in (tmp_path / "feature-impl/INDEX.md").read_text(
        encoding="utf-8"
    )
    assert "F_original" not in (tmp_path / "INDEX.md").read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        sync_module.synchronize(tmp_path, None, evidence)


def historical_record(root, *, designs=None):
    repository = root.parents[1]
    subprocess.run(["git", "init", "--quiet", str(repository)], check=True)
    original = write(
        root,
        "features/harness/F_01_checkpoint.md",
        {
            "id": "F_01_checkpoint",
            "type": "F",
            "author": "Original",
            "author_email": "original@example.invalid",
            "modules": ["harness"],
            "files": [],
            "designs": designs,
            "design_note": "Unknown historical design"
            if designs is None
            else "No independent original design",
        },
        "# Checkpoint\n\nDate: 2026-09-28\n",
    )
    subprocess.run(["git", "-C", str(repository), "add", ".agents"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repository),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "--quiet",
            "-m",
            "Original fixture",
        ],
        check=True,
    )
    source = original.relative_to(repository).as_posix()
    revision = subprocess.check_output(
        ["git", "-C", str(repository), "rev-parse", "HEAD"], text=True
    ).strip()
    blob = subprocess.check_output(
        ["git", "-C", str(repository), "rev-parse", revision + ":" + source], text=True
    ).strip()
    raw = subprocess.check_output(["git", "-C", str(repository), "show", blob])
    fields = yaml.safe_load(raw.decode().split("---", 2)[1])
    fields.update(
        migration_source=source,
        migration_revision=revision,
        migration_blob=blob,
        migration_sha256=hashlib.sha256(raw).hexdigest(),
        path_date="2026-09-28",
        path_date_note="Original body date",
        path_topic="checkpoint",
    )
    record = write(
        root,
        "feature-impl/F_20260928_checkpoint.md",
        fields,
        "# Checkpoint\n\nDate: 2026-09-28\n",
    )
    original.unlink()
    mapping = root / "feature-impl/assets/migration-map.json"
    mapping.parent.mkdir(parents=True)
    mapping.write_text(
        json.dumps({source: record.relative_to(repository).as_posix()}),
        encoding="utf-8",
    )
    return record, mapping


@pytest.mark.parametrize(
    "alias", [".agents/agent-docs", ".agents/Agent-Docs", ".AGENTS/AGENT-DOCS"]
)
def test_fixed_sources_and_mapping_follow_platform_root_semantics(
    sync_module, tmp_path, alias
):
    root = tmp_path / "repo/.agents/agent-docs"
    record, mapping = historical_record(root)
    selected_root = tmp_path / "repo" / alias if os.name == "nt" else root
    docs = [
        sync_module.read_document(p, selected_root)
        for p in sync_module.source_document_paths(selected_root)
    ]
    assert sync_module.feature_records.findings(selected_root, docs) == []
    before = record.read_bytes()
    sync_module.synchronize(selected_root, None)
    assert record.read_bytes() == before


@pytest.mark.parametrize(
    "corruption",
    [
        "missing-source-key",
        "missing-target",
        "changed-author",
        "changed-design",
        "bad-sha",
        "duplicate-source",
        "outside-target",
        "live-source",
        "changed-id",
        "invented-minute",
    ],
)
def test_history_requires_original_identity_precision_and_direct_mapping(
    sync_module, tmp_path, corruption
):
    root = tmp_path / "repo/.agents/agent-docs"
    record, mapping = historical_record(root)
    data = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    if corruption == "missing-source-key":
        mapping.write_text("{}", encoding="utf-8")
    elif corruption == "missing-target":
        mapping.write_text(
            json.dumps({data["migration_source"]: ".agents/agent-docs/missing.md"}),
            encoding="utf-8",
        )
    elif corruption == "outside-target":
        mapping.write_text(
            json.dumps({data["migration_source"]: "../outside.md"}), encoding="utf-8"
        )
    elif corruption == "duplicate-source":
        pair = mapping.read_text(encoding="utf-8")[1:-1]
        mapping.write_text("{" + pair + "," + pair + "}", encoding="utf-8")
    elif corruption == "live-source":
        write(root, "features/harness/F_01_checkpoint.md", fields("F_01_checkpoint"))
    else:
        if corruption == "invented-minute":
            data.update(path_time="12:00", path_time_note="No original minute")
        else:
            key = {
                "changed-author": "author",
                "changed-design": "designs",
                "bad-sha": "migration_sha256",
                "changed-id": "id",
            }[corruption]
            data[key] = ["SDD-0001"] if key == "designs" else "Changed"
        write(root, record.relative_to(root), data)
    before = snapshot(root)
    with pytest.raises(ValueError):
        sync_module.synchronize(root, None)
    assert snapshot(root) == before


def test_cli_reads_mixed_layout_without_rewriting_sources(sync_module, tmp_path):
    write(tmp_path, "features/F_01_legacy.md", fields("F_01_legacy"))
    paired_record(tmp_path)
    before = snapshot(tmp_path)
    run = subprocess.run(
        [
            os.sys.executable,
            "-B",
            str(Path(sync_module.__file__)),
            "--root",
            str(tmp_path),
            "--check",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert (
        run.returncode == 1
    )  # Missing generated indexes, rather than missing/invalid F.
    assert "F records must" not in run.stdout + run.stderr
    assert "exactly one" not in run.stdout + run.stderr
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "scope", ["feature-impl/F_20261221_1200_checkpoint.md", "feature-impl", "."]
)
def test_scoped_f_requires_source_declared_id_atomically(sync_module, tmp_path, scope):
    data = fields()
    del data["id"]
    write(tmp_path, "feature-impl/F_20261221_1200_checkpoint.md", data)
    before = snapshot(tmp_path)
    with pytest.raises(ValueError, match="explicit stable id"):
        sync_module.synchronize(tmp_path, None, paths=[scope])
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize("layout", ["mixed", "final"])
@pytest.mark.parametrize("selected", [False, True])
def test_same_live_f_id_cannot_be_published_at_two_paths(
    sync_module, tmp_path, layout, selected
):
    if layout == "mixed":
        write(tmp_path, "features/F_20261221_1200_checkpoint.md", fields())
    else:
        write(
            tmp_path,
            "feature-impl/F_20261221_1200_other.md",
            fields(path_topic="other"),
        )
    record = paired_record(tmp_path)
    before = snapshot(tmp_path)
    with pytest.raises(ValueError, match="duplicate F identity"):
        sync_module.synchronize(tmp_path, None, record if selected else None)
    assert snapshot(tmp_path) == before


def test_legacy_only_duplicate_declarations_remain_baseline_behavior(
    sync_module, tmp_path
):
    write(tmp_path, "features/one/F_01_old.md", fields("F_01_old"))
    write(tmp_path, "features/two/F_01_old.md", fields("F_01_old"))
    sync_module.synchronize(tmp_path, None)
    assert "F_01_old.md" in (tmp_path / "features/INDEX.md").read_text(encoding="utf-8")


def test_cli_mixed_layout_check_succeeds_after_scoped_sync(sync_module, tmp_path):
    write(tmp_path, "features/F_01_legacy.md", fields("F_01_legacy"))
    paired_record(tmp_path)
    sync_module.synchronize(tmp_path, None, paths=["."])
    before = snapshot(tmp_path)
    run = subprocess.run(
        [
            os.sys.executable,
            "-B",
            str(Path(sync_module.__file__)),
            "--root",
            str(tmp_path),
            "--check",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "0 findings" in run.stdout
    assert snapshot(tmp_path) == before


@pytest.fixture
def new_pair(tmp_path):
    design = write(
        tmp_path,
        "designs/proposals/SDD-0001-recovery/design.md",
        {
            "id": "SDD-0001",
            "type": "D",
            "slug": "recovery",
            "author": "Original",
            "modules": [],
        },
        "# Recovery\n\n[F](../../../feature-impl/F_20261217_1200_recovery_checkpoint.md)\n",
    )
    record = write(
        tmp_path,
        "feature-impl/F_20261217_1200_recovery_checkpoint.md",
        {
            "id": "F_20261217_1200_checkpoint",
            "type": "F",
            "author": "Original",
            "modules": ["harness"],
            "files": [],
            "designs": ["SDD-0001"],
        },
        "# Checkpoint\n\n[D](../designs/proposals/SDD-0001-recovery/design.md)\n",
    )
    return tmp_path, design, record


def test_new_f_uses_owning_design_theme_and_both_body_links(sync_module, new_pair):
    root, _, record = new_pair
    docs = [
        sync_module.read_document(p, root)
        for p in sync_module.source_document_paths(root)
    ]
    assert sync_module.reference_findings(root, docs)[2] == []
    assert sync_module.synchronize(root, None, record) == 1
    assert "F_20261217_1200_checkpoint" in (root / "feature-impl/INDEX.md").read_text(
        encoding="utf-8"
    )
    assert not (root / "features/INDEX.md").exists()


@pytest.mark.parametrize(
    "declaration", [None, [], ["SDD-0001", "SDD-0002"], ["peer/SDD-0001"]]
)
def test_new_f_invalid_ownership_leaves_every_file_unchanged(
    sync_module, new_pair, declaration
):
    root, _, record = new_pair
    data = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    data.update(designs=declaration, design_note="No invented owner")
    write(root, record.relative_to(root), data, "# Checkpoint\n")
    before = snapshot(root)
    with pytest.raises(ValueError):
        sync_module.synchronize(root, None, record)
    assert snapshot(root) == before


def test_one_direction_or_comment_does_not_satisfy_body_navigation(
    sync_module, new_pair
):
    root, design, _ = new_pair
    design.write_text(
        design.read_text(encoding="utf-8").replace("[F](", "<!-- [F](") + " -->\n",
        encoding="utf-8",
    )
    docs = [
        sync_module.read_document(p, root)
        for p in sync_module.source_document_paths(root)
    ]
    assert any(
        "missing D/F body link" in item
        for item in sync_module.reference_findings(root, docs)[2]
    )


@pytest.mark.parametrize("missing", ["id", "modules"])
def test_new_f_requires_explicit_identity_and_business_module(
    sync_module, new_pair, missing
):
    root, _, record = new_pair
    fields = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    fields.pop(missing)
    write(root, record.relative_to(root), fields, "# Checkpoint\n")
    before = snapshot(root)
    with pytest.raises(ValueError):
        sync_module.synchronize(root, None, record)
    assert snapshot(root) == before


def test_new_f_does_not_accept_historical_time_override(sync_module, new_pair):
    root, _, record = new_pair
    fields = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    fields.update(path_date="2026-09-28", path_date_note="Not an original source")
    write(root, record.relative_to(root), fields, "# Checkpoint\n")
    with pytest.raises(ValueError, match="historical path_date/path_time"):
        sync_module.synchronize(root, None, record)


def test_f_filename_cannot_bypass_validation_with_reference_type(sync_module, new_pair):
    root, _, record = new_pair
    fields = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    fields["type"] = "reference"
    write(root, record.relative_to(root), fields, "# Checkpoint\n")
    with pytest.raises(ValueError, match="type: F"):
        sync_module.synchronize(root, None, record)


@pytest.mark.parametrize("module", ["invented-business-module", ".agents"])
def test_new_f_rejects_unregistered_business_modules(sync_module, new_pair, module):
    root, _, record = new_pair
    registry = root / "architecture/MODULES.yaml"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "repository": "local",
                "modules": {"harness": {"name": "harness", "parent": None}},
            }
        ),
        encoding="utf-8",
    )
    fields = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    fields["modules"] = [module]
    write(
        root,
        record.relative_to(root),
        fields,
        "# Checkpoint\n[D](../designs/proposals/SDD-0001-recovery/design.md)\n",
    )
    before = snapshot(root)
    with pytest.raises(ValueError, match="unregistered module"):
        sync_module.synchronize(root, None, record)
    assert snapshot(root) == before


def test_f_evidence_is_not_a_source_or_formal_index_entry(sync_module, new_pair):
    root, _, _ = new_pair
    attachment = write(
        root,
        "feature-impl/assets/original/F_01_checkpoint.md",
        {
            "type": "F",
            "id": "F_01_checkpoint",
            "author": "Historical",
            "modules": [],
            "designs": None,
        },
        "# Original evidence\n",
    )
    before = attachment.read_bytes()
    assert attachment not in sync_module.source_document_paths(root)
    sync_module.synchronize(root, None, paths=["feature-impl"])
    assert attachment.read_bytes() == before
    assert "F_01_checkpoint" not in (root / "INDEX.md").read_text(encoding="utf-8")


def test_unrelated_scope_keeps_existing_f_diagnostic_visible_without_blocking(
    sync_module, new_pair
):
    root, _, record = new_pair
    fields = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    fields["designs"] = ["SDD-9999"]
    write(root, record.relative_to(root), fields, "# Checkpoint\n")
    current = write(
        root,
        "specs/S_01_unrelated.md",
        {
            "id": "S_01_unrelated",
            "type": "S",
            "author": "Original",
            "modules": ["runtime"],
            "files": [],
        },
        "# Unrelated contract\n",
    )
    original = record.read_bytes()
    sync_module.synchronize(root, None, current)
    assert record.read_bytes() == original
    assert any(
        "no current owning D" in issue
        for issue in sync_module.check_documents(root, None)[3]
    )


def test_planned_header_cannot_hide_an_ownership_error(
    sync_module, new_pair, monkeypatch
):
    root, _, record = new_pair
    actual = sync_module.updated_text

    def corrupt(doc, metadata):
        text = actual(doc, metadata)
        if doc.path != record:
            return text
        header = sync_module._FRONTMATTER.match(text)
        return (
            text[: header.start(1)]
            + header[1].replace("SDD-0001", "SDD-9999")
            + text[header.end(1) :]
        )

    monkeypatch.setattr(sync_module, "updated_text", corrupt)
    before = snapshot(root)
    with pytest.raises(ValueError, match="no current owning D"):
        sync_module.synchronize(root, None, record)
    assert snapshot(root) == before


def test_f_validation_does_not_take_over_an_unrelated_type_map(sync_module, tmp_path):
    current = write(
        tmp_path,
        "specs/S_01_current.md",
        {
            "id": "S_01_current",
            "type": "S",
            "author": "Original",
            "modules": ["runtime"],
            "files": [],
        },
        "# Current contract\n",
    )
    mapping = tmp_path / "specs/assets/migration-map.json"
    mapping.parent.mkdir(parents=True)
    mapping.write_text(
        json.dumps({"specs/old.md": "specs/still-pending.md"}), encoding="utf-8"
    )
    sync_module.synchronize(tmp_path, None, current)


def test_scoped_legacy_template_cannot_create_a_new_f_after_migration(
    sync_module, new_pair
):
    root, _, record = new_pair
    fields = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    fields.update(
        author_pending=True,
        author_email="original@example.invalid",
        designs=[],
        design_note="Not a valid new F",
    )
    legacy = write(
        root, "features/F_20261217_1200_checkpoint.md", fields, "# New template\n"
    )
    before = snapshot(root)
    with pytest.raises(ValueError, match="legacy features layout"):
        sync_module.synchronize(root, None, paths=[legacy.relative_to(root)])
    assert snapshot(root) == before


def test_new_d_change_cannot_hide_a_new_error_in_an_unselected_f(
    sync_module, new_pair, monkeypatch
):
    root, design, _ = new_pair
    actual = sync_module.updated_text

    def corrupt(doc, metadata):
        text = actual(doc, metadata)
        if doc.path != design:
            return text
        header = sync_module._FRONTMATTER.match(text)
        return (
            text[: header.start(1)]
            + header[1].replace("SDD-0001", "SDD-0002")
            + text[header.end(1) :]
        )

    monkeypatch.setattr(sync_module, "updated_text", corrupt)
    before = snapshot(root)
    with pytest.raises(ValueError, match="no current owning D"):
        sync_module.synchronize(root, None, design)
    assert snapshot(root) == before


def test_selected_history_still_blocks_a_broken_mapping(sync_module, tmp_path):
    root = tmp_path / "repo/.agents/agent-docs"
    record, mapping = historical_record(root)
    mapping.write_text("{}", encoding="utf-8")
    before = snapshot(root)
    with pytest.raises(ValueError, match="original source key"):
        sync_module.synchronize(root, None, paths=[record.relative_to(root)])
    assert snapshot(root) == before


def test_scoped_pending_flag_does_not_turn_history_into_a_new_ownerless_f(
    sync_module, tmp_path
):
    root = tmp_path / "repo/.agents/agent-docs"
    record, _ = historical_record(root)
    fields = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    fields["author_pending"] = True
    write(root, record.relative_to(root), fields, "# New pending template\n")
    with pytest.raises(ValueError):
        sync_module.synchronize(root, None, paths=[record.relative_to(root)])


def test_relative_document_option_cannot_claim_a_historical_creation_exception(
    sync_module, tmp_path, monkeypatch
):
    root = tmp_path / "repo/.agents/agent-docs"
    record, _ = historical_record(root, designs=[])
    monkeypatch.chdir(root)
    before = snapshot(root)
    with pytest.raises(ValueError, match="historical path_date/path_time|exactly one"):
        sync_module.synchronize(root, None, record.relative_to(root))
    assert snapshot(root) == before


def test_new_f_requires_one_declaration_not_repeated_aliases(sync_module, new_pair):
    root, _, record = new_pair
    fields = yaml.safe_load(record.read_text(encoding="utf-8").split("---", 2)[1])
    fields["designs"] = ["SDD-0001", "SDD-0001"]
    write(
        root,
        record.relative_to(root),
        fields,
        "# Checkpoint\n[D](../designs/proposals/SDD-0001-recovery/design.md)\n",
    )
    with pytest.raises(ValueError, match="exactly one"):
        sync_module.synchronize(root, None, record)


@pytest.mark.parametrize("selected", ["record", "design"])
def test_either_selected_end_requires_the_reverse_link(sync_module, new_pair, selected):
    root, design, record = new_pair
    missing, current = (design, record) if selected == "record" else (record, design)
    text = missing.read_text(encoding="utf-8")
    missing.write_text(text.replace("](", "] ("), encoding="utf-8")
    before = snapshot(root)
    with pytest.raises(ValueError, match="missing D/F body link"):
        sync_module.synchronize(root, None, current)
    assert snapshot(root) == before


def test_ambiguous_design_is_not_selected_by_directory_order(sync_module, new_pair):
    root, design, record = new_pair
    other = root / "designs/active/SDD-0002-other/design.md"
    other.parent.mkdir(parents=True)
    other.write_bytes(design.read_bytes())
    docs = [
        sync_module.read_document(p, root)
        for p in sync_module.source_document_paths(root)
    ]
    assert any(
        "Ambiguous design identity" in x
        for x in sync_module.feature_records.findings(root, docs)
    )


def test_native_history_requires_matching_path_blob_and_fields(
    sync_module, tmp_path, monkeypatch
):
    rules = sync_module.feature_records
    relative = "feature-impl/F_20261217_1200_recovery.md"
    fields = {
        "id": "F_20261217_1200_recovery",
        "type": "F",
        "author": "Original",
        "modules": ["harness"],
        "files": [],
        "designs": [],
        "design_note": "No independent design",
    }
    path = write(tmp_path, relative, fields, "# Recovery")
    doc = sync_module.read_document(path, tmp_path)
    key = rules._PRE_RULE_REVISION + ":" + relative
    monkeypatch.setattr(rules, "_PRE_RULE_BLOBS", {path.name: "a" * 40})
    sources = {key: ("a" * 40, path.read_bytes())}
    assert rules.pre_rule_source(tmp_path, doc, sources)
    assert not rules.pre_rule_source(tmp_path, doc, {})
    assert not rules.pre_rule_source(
        tmp_path, doc, {key: ("b" * 40, path.read_bytes())}
    )
    fields["designs"] = ["SDD-0001"]
    write(tmp_path, relative, fields, "# Recovery")
    assert not rules.pre_rule_source(
        tmp_path, sync_module.read_document(path, tmp_path), sources
    )


@pytest.mark.parametrize(
    "relative",
    ["features/F_01_old.md", "features/module/F_01_old.md", "features/INDEX.md"],
)
def test_retired_managed_features_block_checks_and_writes(
    sync_module, tmp_path, relative
):
    root = tmp_path / "repo/.agents/agent-docs"
    legacy = write(root, relative, fields("F_01_old"))
    current = write(root, "specs/S_01_example.md", {"type": "S", "modules": []})
    before = snapshot(root)
    for options in (
        {},
        {"paths": ["specs"]},
        {"current_document": current},
        {"paths": ["."]},
    ):
        with pytest.raises(ValueError, match="retired features layout"):
            sync_module.synchronize(root, None, **options)
    if legacy.name != "INDEX.md":
        with pytest.raises(ValueError, match="retired features layout"):
            sync_module.synchronize(root, None, legacy)
    with pytest.raises(ValueError, match="retired features layout"):
        sync_module.check_documents(root, None)
    assert snapshot(root) == before


def test_managed_sync_does_not_recreate_old_index_or_change_module_records(
    sync_module, tmp_path
):
    root = tmp_path / "repo/.agents/agent-docs"
    root.mkdir(parents=True)
    record = write(
        tmp_path / "repo/module/docs", "features/F_01_old.md", fields("F_01_old")
    )
    original = record.read_bytes()
    sync_module.synchronize(root, None)
    assert not (root / "features").exists()
    assert record.read_bytes() == original


def test_repository_has_no_retired_managed_feature_documents():
    legacy = Path(__file__).resolve().parents[4] / ".agents/agent-docs/features"
    assert not [
        p for p in legacy.rglob("*") if p.is_file() and p.suffix.lower() == ".md"
    ]

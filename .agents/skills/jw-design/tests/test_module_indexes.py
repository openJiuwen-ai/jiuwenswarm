# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Cover module hierarchy, staged cross-repository delivery and generated pages."""
import importlib
from pathlib import Path

import pytest
import yaml


@pytest.fixture
def sync_module(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("sync_documents")


def registry(root, *, imports=None, modules=None):
    path = root / "architecture/MODULES.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({
        "version": 1, "repository": "local", "imports": imports or {},
        "modules": modules or {
            "runtime": {"name": "runtime", "parent": None},
            "session": {"name": "session", "parent": "runtime"},
        },
    }), encoding="utf-8")
    return path


def document(root, relative, fields):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\n" + yaml.safe_dump({"author": "Original", "author_email": "original@example.invalid", "title": "Original evidence", "id": path.stem, "files": [], **fields}) + "---\n# Original evidence\n", encoding="utf-8")
    return path


def test_architecture_navigation_does_not_duplicate_the_full_catalog(sync_module, tmp_path):
    registry(tmp_path, imports={"peer": "missing-peer.yaml"})
    overview = document(tmp_path, "architecture/runtime/session/overview.md", {"modules": ["session"], "type": "overview"})
    spec = document(tmp_path, "specs/nested/S_01_old.md", {"modules": ["src/session", "runtime"], "type": "S"})
    before = {p: p.read_bytes() for p in (overview, spec)}
    identity = sync_module.GitIdentity("Creator", "creator@example.invalid")
    sync_module.synchronize(tmp_path, identity)
    page = tmp_path / "architecture/INDEX.md"
    text = page.read_text(encoding="utf-8")
    assert "overview.md" in text and "S_01_old.md" not in text
    assert "runtime/session" in text and "../INDEX.md" in text
    assert list((tmp_path / "architecture").rglob("INDEX.md")) == [page]
    catalog = (tmp_path / "INDEX.md").read_text(encoding="utf-8")
    assert "overview.md" in catalog and "S_01_old.md" in catalog
    assert "src/session" in catalog
    assert before == {p: p.read_bytes() for p in before}
    pages = {p: p.read_bytes() for p in tmp_path.rglob("INDEX.md")}
    sync_module.synchronize(tmp_path, sync_module.GitIdentity("Editor", "editor@example.invalid"))
    assert pages == {p: p.read_bytes() for p in pages}
    assert not sync_module.check_documents(tmp_path, None)[3]


@pytest.mark.parametrize("relative,modules", [
    ("architecture/session/overview.md", ["session"]),
    ("architecture/runtime/session/overview.md", []),
    ("architecture/runtime/session/overview.md", ["unknown"]),
])
def test_invalid_m_owner_or_parent_chain_prevents_writes(sync_module, tmp_path, relative, modules):
    registry(tmp_path)
    source = document(tmp_path, relative, {"modules": modules, "type": "overview"})
    original = source.read_bytes()
    with pytest.raises(ValueError):
        sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    assert source.read_bytes() == original and not list(tmp_path.rglob("INDEX.md"))


def test_registry_reads_peer_only_for_an_actual_peer_reference(sync_module, tmp_path):
    module_registry = importlib.import_module("module_registry")
    path = registry(tmp_path, imports={"peer": "missing-peer.yaml"})
    catalog = module_registry.module_registry(path)
    assert catalog.label("session") == "runtime/session"
    with pytest.raises(ValueError, match="cannot read MODULES"):
        catalog.resolve("peer/runtime")


@pytest.mark.parametrize("modules", [
    {"one": {"name": "one", "parent": "missing", "paths": []}},
    {"one": {"name": "one", "parent": "two", "paths": []}, "two": {"name": "two", "parent": "one", "paths": []}},
])
def test_invalid_registry_parent_is_rejected(sync_module, tmp_path, modules):
    module_registry = importlib.import_module("module_registry")
    path = registry(tmp_path, modules=modules)
    with pytest.raises(ValueError):
        module_registry.module_registry(path)


def test_explicit_plan_and_future_type_layouts_are_listed_without_migration(sync_module, tmp_path):
    registry(tmp_path)
    sources = [
        document(tmp_path, "development-plans/old-plan.md", {"modules": ["runtime"], "type": "development-plan"}),
        document(tmp_path, "feature-designs/proposals/old/design.md", {"modules": ["runtime"], "type": "D"}),
        document(tmp_path, "implementation-records/old.md", {"modules": ["runtime"], "type": "F"}),
    ]
    before = {p: p.read_bytes() for p in sources}
    sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    page = (tmp_path / "INDEX.md").read_text(encoding="utf-8")
    assert all(p.name in page for p in sources)
    architecture = (tmp_path / "architecture/INDEX.md").read_text(encoding="utf-8")
    assert not any(p.name in architecture for p in sources)
    assert not (tmp_path / "architecture/runtime/INDEX.md").exists()
    assert before == {p: p.read_bytes() for p in sources}


@pytest.mark.parametrize("filename", ["Overview.md", "architecture.MD", "wrong.md"])
def test_m_filename_cannot_bypass_validation(sync_module, tmp_path, filename):
    registry(tmp_path)
    source = document(tmp_path, "architecture/runtime/" + filename, {"modules": ["runtime"], "type": "overview"})
    before = source.read_bytes()
    with pytest.raises(ValueError, match="architecture|M type"):
        sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    assert source.read_bytes() == before and not list(tmp_path.rglob("INDEX.md"))


def test_indexes_are_stable_when_peer_registry_becomes_available(sync_module, tmp_path):
    registry(tmp_path, imports={"peer": "peer.yaml"})
    source = document(tmp_path, "specs/S_01_old.md", {"modules": ["peer/session"], "type": "S"})
    identity = sync_module.GitIdentity("Creator", "creator@example.invalid")
    sync_module.synchronize(tmp_path, identity)
    before = {p: p.read_bytes() for p in tmp_path.rglob("INDEX.md")}
    peer = {"version": 1, "repository": "peer", "modules": {
        "runtime": {"name": "runtime", "parent": None, "paths": []},
        "session": {"name": "session", "parent": "runtime", "paths": []},
    }}
    (tmp_path / "architecture/peer.yaml").write_text(yaml.safe_dump(peer), encoding="utf-8")
    sync_module.synchronize(tmp_path, identity)
    assert {p: p.read_bytes() for p in tmp_path.rglob("INDEX.md")} == before
    assert "peer/session" in (tmp_path / "INDEX.md").read_text(encoding="utf-8")
    peer["repository"] = "wrong"
    (tmp_path / "architecture/peer.yaml").write_text(yaml.safe_dump(peer), encoding="utf-8")
    with pytest.raises(ValueError, match="points to repository"):
        sync_module.synchronize(tmp_path, identity)
    assert {p: p.read_bytes() for p in tmp_path.rglob("INDEX.md")} == before


def test_new_m_does_not_allocate_an_id_or_infer_a_module(sync_module, tmp_path):
    registry(tmp_path)
    source = document(tmp_path, "architecture/runtime/overview.md", {"modules": ["runtime"], "type": "overview"})
    doc = sync_module.read_document(source, tmp_path)
    del doc.metadata["id"]
    prepared = sync_module.prepare_metadata(doc, None, None, False)
    assert "id" not in prepared


def test_m_owner_is_not_inferred_from_a_harness_directory(sync_module, tmp_path):
    registry(tmp_path, modules={"harness": {"name": "harness", "parent": None, "paths": ["openjiuwen/harness"]}})
    source = document(tmp_path, "architecture/harness/overview.md", {"type": "overview"})
    before = source.read_bytes()
    with pytest.raises(ValueError, match=r"owner in modules\[0\]"):
        sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"), source)
    assert source.read_bytes() == before and not list(tmp_path.rglob("INDEX.md"))


def test_root_mapping_keeps_each_document_once_and_separates_scope_sources(sync_module, tmp_path):
    registry(tmp_path)
    source = document(tmp_path, "specs/S_01_mapping.md", {
        "modules": ["runtime", "session", "src/old-session"],
        "legacy_module_refs": ["old/runtime"],
        "files": ["src/session/state.py", "src/session/state.py", "src/shared.py"],
        "type": "S",
    })
    before = source.read_bytes()
    sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    text = (tmp_path / "INDEX.md").read_text(encoding="utf-8")
    rows = [line for line in text.splitlines() if "S_01_mapping.md)" in line]
    assert len(rows) == 1
    row = rows[0]
    assert "`runtime`" in row and "`runtime/session`" in row
    assert "待映射（原声明：`src/old-session`）" in row
    assert row.count("`src/session/state.py`（files）") == 1
    assert "`src/shared.py`（files）" in row
    assert "`old/runtime`（历史模块声明）" in row
    assert "`src/old-session`（历史模块声明）" in row
    assert before == source.read_bytes()


def test_mapping_preserves_existing_module_anchors_without_rewriting_sources(sync_module, tmp_path):
    source = document(tmp_path, "specs/S_01_old.md", {"modules": ["src/session"], "type": "S"})
    consumer = document(tmp_path, "manual.md", {"modules": []})
    consumer.write_text(consumer.read_text(encoding="utf-8") + "[Old module](INDEX.md#module-src-session)\n", encoding="utf-8")
    identity = sync_module.GitIdentity("Creator", "creator@example.invalid")
    sync_module.synchronize(tmp_path, identity)
    before = source.read_bytes(), consumer.read_bytes()
    registry(tmp_path)
    sync_module.synchronize(tmp_path, identity)
    assert not sync_module.check_documents(tmp_path, None)[3]
    assert before == (source.read_bytes(), consumer.read_bytes())
    assert 'id="module-src-session"' in (tmp_path / "INDEX.md").read_text(encoding="utf-8")


def test_mapping_does_not_infer_module_from_files_or_legacy_declarations(sync_module, tmp_path):
    registry(tmp_path)
    source = document(tmp_path, "specs/S_01_unmapped.md", {"modules": [], "files": ["src/session"], "type": "S"})
    sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    row = next(line for line in (tmp_path / "INDEX.md").read_text(encoding="utf-8").splitlines() if "S_01_unmapped.md)" in line)
    assert "待映射（未声明）" in row
    assert "`src/session`（files）" in row
    assert "`runtime/session`" not in row
    assert sync_module.read_document(source, tmp_path).metadata["modules"] == []


def test_previous_registry_shape_remains_readable_for_a_staged_peer(sync_module, tmp_path):
    module_registry = importlib.import_module("module_registry")
    path = registry(tmp_path, modules={"runtime": {"name": "runtime", "parent": None, "paths": ["src/runtime"], "legacy_ids": ["old/runtime"]}})
    catalog = module_registry.module_registry(path)
    assert catalog.resolve("src/runtime") == catalog.resolve("old/runtime") == "runtime"


def test_root_keeps_historical_anchors_even_when_the_original_sources_are_absent(sync_module, tmp_path):
    registry(tmp_path)
    index = document(tmp_path, "INDEX.md", {"generated": True, "legacy_module_anchors": ["module-removed-scope"]})
    identity = sync_module.GitIdentity("Creator", "creator@example.invalid")
    sync_module.synchronize(tmp_path, identity)
    text = index.read_text(encoding="utf-8")
    assert 'id="module-removed-scope"' in text and "历史模块入口" in text
    sync_module.synchronize(tmp_path, identity)
    assert index.read_text(encoding="utf-8") == text
    assert not sync_module.check_documents(tmp_path, None)[3]


def legacy_map(root, mappings, *, peer=False):
    owners = ("local", "peer") if peer else ("local",)
    path = root / "architecture/LEGACY_MODULE_MAP.yaml"
    path.write_text(yaml.safe_dump({
        "version": 1, "repository": "local",
        "sources": {owner: {"revision": "a" * 40, "path": ".agents/agent-docs/architecture/MODULES.yaml", "sha256": "b" * 64} for owner in owners},
        "mappings": mappings,
    }), encoding="utf-8")
    return path


def legacy_entry(targets, *, source="local", basis="src/session"):
    return {"targets": targets, "source": source, "basis": basis, "match": "exact"}


@pytest.mark.parametrize("declared", ["old-sdk", "local/old-sdk", "src/sdk"])
def test_confirmed_module_rename_keeps_sources_and_frozen_mapping(sync_module, tmp_path, declared):
    registry(tmp_path, modules={"app-sdk": {"name": "app-sdk", "parent": None}})
    path = legacy_map(tmp_path, {"src/sdk": legacy_entry(["old-sdk"])})
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["module_renames"] = {"old-sdk": {"target": "app-sdk", "reason": "Confirmed SDK naming boundary."}}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    source = document(tmp_path, "specs/S_01_sdk.md", {"modules": [declared], "files": ["src/sdk/api.py"], "type": "S"})
    before = source.read_bytes(), path.read_bytes()
    identity = sync_module.GitIdentity("Creator", "creator@example.invalid")
    sync_module.synchronize(tmp_path, identity)
    row = next(row for row in (tmp_path / "INDEX.md").read_text(encoding="utf-8").splitlines() if "S_01_sdk.md)" in row)
    assert "`app-sdk`" in row and "待映射" not in row
    assert f"`{declared}`（历史模块声明）" in row and "`src/sdk/api.py`（files）" in row
    assert before == (source.read_bytes(), path.read_bytes())
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["mappings"]["src/sdk"]["targets"] == ["old-sdk"]
    sync_module.synchronize(tmp_path, identity)
    assert not sync_module.check_documents(tmp_path, None)[3]


def test_document_boundary_overrides_a_broad_renamed_sdk(sync_module, tmp_path):
    registry(tmp_path, modules={
        "app-sdk": {"name": "app-sdk", "parent": None},
        "agent-plugin": {"name": "agent-plugin", "parent": None},
    })
    path = legacy_map(tmp_path, {"src/sdk": legacy_entry(["old-sdk"])})
    source = document(tmp_path, "specs/S_01_agent.md", {"modules": ["src/sdk"], "type": "S"})
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["module_renames"] = {"old-sdk": {"target": "app-sdk", "reason": "Confirmed application SDK rename."}}
    data["documents"] = {"specs/S_01_agent.md": {
        "source_sha256": importlib.import_module("module_registry").document_fingerprint(source.read_text(encoding="utf-8")),
        "references": {"src/sdk": {"disposition": "mapped", "targets": ["agent-plugin"], "reason": "Only the Agent runtime contract is in scope."}},
        "associations": [{"targets": ["old-sdk"], "reason": "Explicit reviewed compatibility consumer."}],
    }}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    before = source.read_bytes()
    sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    row = next(row for row in (tmp_path / "INDEX.md").read_text(encoding="utf-8").splitlines() if "S_01_agent.md)" in row)
    assert "`agent-plugin`（文档级关联）" in row and "`app-sdk`（文档级补充关联）" in row
    assert "历史登记映射）" not in row and source.read_bytes() == before
    source.write_text(source.read_text(encoding="utf-8") + "Changed scope.\n", encoding="utf-8")
    sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    row = next(row for row in (tmp_path / "INDEX.md").read_text(encoding="utf-8").splitlines() if "S_01_agent.md)" in row)
    assert "文档已变更" in row and "`agent-plugin`" not in row and "`app-sdk`" not in row


@pytest.mark.parametrize("invalid", ["unverified", "path", "current", "missing", "foreign", "reason", "chain", "extra", "shape"])
def test_invalid_module_rename_stops_before_writes(sync_module, tmp_path, invalid):
    registry(tmp_path)
    path = legacy_map(tmp_path, {"src/sdk": legacy_entry(["old-sdk"])})
    source = document(tmp_path, "specs/S_01_old.md", {"modules": ["src/sdk"], "type": "S"})
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    old = {"unverified": "unknown-sdk", "path": "src/sdk", "current": "session"}.get(invalid, "old-sdk")
    entry = {"target": "session", "reason": "Confirmed rename."}
    if invalid in ("missing", "foreign", "chain"):
        entry["target"] = {"missing": "unknown", "foreign": "peer/session", "chain": "another-old"}[invalid]
    elif invalid == "reason":
        entry["reason"] = " "
    elif invalid == "extra":
        entry["paths"] = ["src/sdk"]
    data["module_renames"] = [] if invalid == "shape" else {old: entry}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    before = source.read_bytes(), path.read_bytes()
    with pytest.raises(ValueError, match="module.rename|module renames"):
        sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    assert before == (source.read_bytes(), path.read_bytes()) and not list(tmp_path.rglob("INDEX.md"))


def test_root_reuses_legacy_mapping_without_rewriting_original_declarations(sync_module, tmp_path):
    registry(tmp_path)
    legacy_map(tmp_path, {"src/session": legacy_entry(["session"])})
    source = document(tmp_path, "specs/S_01_old.md", {"modules": ["src/session"], "files": ["src/session/state.py"], "type": "S"})
    before = source.read_bytes()
    identity = sync_module.GitIdentity("Creator", "creator@example.invalid")
    sync_module.synchronize(tmp_path, identity)
    text = (tmp_path / "INDEX.md").read_text(encoding="utf-8")
    row = next(line for line in text.splitlines() if "S_01_old.md)" in line)
    assert "`runtime/session`（历史登记映射）" in row and "待映射" not in row
    assert "`src/session`（历史模块声明）" in row and "`src/session/state.py`（files）" in row
    assert "architecture/LEGACY_MODULE_MAP.yaml" in text
    assert source.read_bytes() == before
    sync_module.synchronize(tmp_path, identity)
    assert (tmp_path / "INDEX.md").read_text(encoding="utf-8") == text
    assert not sync_module.check_documents(tmp_path, None)[3]


def test_ambiguous_legacy_mapping_lists_candidates_without_selecting_one(sync_module, tmp_path):
    registry(tmp_path)
    legacy_map(tmp_path, {"src/session": legacy_entry(["runtime", "session"])})
    document(tmp_path, "specs/S_01_old.md", {"modules": ["src/session"], "type": "S"})
    sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    text = (tmp_path / "INDEX.md").read_text(encoding="utf-8")
    assert "待映射（有歧义" in text and "候选：`runtime`、`runtime/session`" in text


def test_explicit_id_takes_priority_over_a_legacy_alias(sync_module, tmp_path):
    registry(tmp_path)
    legacy_map(tmp_path, {"session": legacy_entry(["runtime"])})
    document(tmp_path, "specs/S_01_current.md", {"modules": ["session"], "type": "S"})
    sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    row = next(line for line in (tmp_path / "INDEX.md").read_text(encoding="utf-8").splitlines() if "S_01_current.md)" in line)
    assert "`runtime/session`" in row and "历史登记映射" not in row


def test_legacy_map_does_not_guess_unrecorded_descendants(sync_module, tmp_path):
    registry(tmp_path)
    legacy_map(tmp_path, {"src/session": legacy_entry(["session"])})
    document(tmp_path, "specs/S_01_unknown.md", {"modules": ["src/session/unknown"], "type": "S"})
    sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    row = next(line for line in (tmp_path / "INDEX.md").read_text(encoding="utf-8").splitlines() if "S_01_unknown.md)" in line)
    assert "待映射" in row and "历史登记映射" not in row


@pytest.mark.parametrize("change", ["missing-source", "invalid-target", "missing-tree"])
def test_invalid_legacy_map_prevents_all_writes(sync_module, tmp_path, change):
    registry(tmp_path)
    entry = legacy_entry(["unknown"] if change == "invalid-target" else ["session"])
    if change == "missing-source":
        entry["source"] = "unrecorded"
    if change == "missing-tree":
        entry["match"] = "directory"
    legacy_map(tmp_path, {"src/session": entry})
    source = document(tmp_path, "specs/S_01_old.md", {"modules": ["src/session"], "type": "S"})
    before = source.read_bytes()
    with pytest.raises(ValueError, match="legacy|directory"):
        sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    assert source.read_bytes() == before and not list(tmp_path.rglob("INDEX.md"))


def test_frozen_peer_mapping_is_stable_across_staged_delivery(sync_module, tmp_path):
    registry(tmp_path, imports={"peer": "peer.yaml"})
    legacy_map(tmp_path, {"peer/src/session": legacy_entry(["peer/session"], source="peer")}, peer=True)
    document(tmp_path, "specs/S_01_peer.md", {"modules": ["peer/src/session"], "type": "S"})
    identity = sync_module.GitIdentity("Creator", "creator@example.invalid")
    sync_module.synchronize(tmp_path, identity)
    before = {path: path.read_bytes() for path in tmp_path.rglob("INDEX.md")}
    peer = {"version": 1, "repository": "peer", "modules": {"session": {"name": "session", "parent": None}}}
    (tmp_path / "architecture/peer.yaml").write_text(yaml.safe_dump(peer), encoding="utf-8")
    sync_module.synchronize(tmp_path, identity)
    assert {path: path.read_bytes() for path in before} == before
    assert "`peer/session`（历史登记映射）" in (tmp_path / "INDEX.md").read_text(encoding="utf-8")


def document_decisions(sync_module, root, source, references, *, peer=False):
    path = legacy_map(root, {}, peer=peer)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    module_registry = importlib.import_module("module_registry")
    data["documents"] = {source.relative_to(root).as_posix(): {
        "source_sha256": module_registry.document_fingerprint(source.read_text(encoding="utf-8")),
        "references": references,
    }}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def decision(targets=None):
    return {"disposition": "mapped" if targets else "not-applicable", "targets": targets or [], "reason": "Reviewed scope from the original document"}


def test_document_decision_does_not_leak_to_another_document(sync_module, tmp_path):
    registry(tmp_path)
    selected = document(tmp_path, "specs/S_01_selected.md", {"modules": ["src/session"], "type": "S"})
    deferred = document(tmp_path, "specs/S_02_deferred.md", {"modules": ["src/session"], "type": "S"})
    before = {path: path.read_bytes() for path in (selected, deferred)}
    document_decisions(sync_module, tmp_path, selected, {"src/session": decision(["session"])})
    sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    rows = (tmp_path / "INDEX.md").read_text(encoding="utf-8").splitlines()
    assert "`runtime/session`（文档级关联）" in next(row for row in rows if "S_01_selected.md)" in row)
    assert "待映射" in next(row for row in rows if "S_02_deferred.md)" in row)
    assert before == {path: path.read_bytes() for path in before}


def test_auxiliary_decision_preserves_paths_and_existing_business_associations(sync_module, tmp_path):
    registry(tmp_path)
    source = document(tmp_path, "specs/S_01_aux.md", {"modules": ["runtime", "tests/runtime"], "files": ["tests/runtime/test_state.py"], "type": "S"})
    before = source.read_bytes()
    document_decisions(sync_module, tmp_path, source, {"tests/runtime": decision()})
    sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    row = next(row for row in (tmp_path / "INDEX.md").read_text(encoding="utf-8").splitlines() if "S_01_aux.md)" in row)
    assert "不适用（辅助/治理范围）" in row and "`runtime`" in row
    assert "`tests/runtime`（历史模块声明）" in row and "`tests/runtime/test_state.py`（files）" in row
    assert "待映射" not in row and source.read_bytes() == before


def test_governance_without_modules_is_not_applicable_without_invented_paths(sync_module, tmp_path):
    registry(tmp_path)
    source = document(tmp_path, "designs/README.md", {"modules": []})
    before = source.read_bytes()
    document_decisions(sync_module, tmp_path, source, {"<未声明>": decision()})
    sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    row = next(row for row in (tmp_path / "INDEX.md").read_text(encoding="utf-8").splitlines() if "designs/README.md)" in row)
    assert "不适用（辅助/治理范围）" in row and "—（未声明）" in row
    assert "历史模块声明" not in row and source.read_bytes() == before


def test_document_changes_require_review_of_the_document_decision(sync_module, tmp_path):
    registry(tmp_path)
    source = document(tmp_path, "specs/S_01_changed.md", {"modules": ["src/session"], "type": "S"})
    document_decisions(sync_module, tmp_path, source, {"src/session": decision(["session"])})
    source.write_text(source.read_text(encoding="utf-8") + "Changed scope.\n", encoding="utf-8")
    sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    row = next(row for row in (tmp_path / "INDEX.md").read_text(encoding="utf-8").splitlines() if "S_01_changed.md)" in row)
    assert "文档已变更，需复核" in row and "文档级关联" not in row
    catalog = importlib.import_module("module_registry")
    assert catalog.document_fingerprint("a\r\nb\r\n") == catalog.document_fingerprint("a\nb\n")


@pytest.mark.parametrize("invalid", ["target", "path", "hash", "reason", "disposition"])
def test_invalid_document_decision_stops_before_any_write(sync_module, tmp_path, invalid):
    registry(tmp_path)
    source = document(tmp_path, "specs/S_01_old.md", {"modules": ["src/session"], "type": "S"})
    before = source.read_bytes()
    path = document_decisions(sync_module, tmp_path, source, {"src/session": decision(["session"])})
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    entry = data["documents"]["specs/S_01_old.md"]
    if invalid == "target":
        entry["references"]["src/session"]["targets"] = ["unknown"]
    elif invalid == "path":
        data["documents"] = {"../outside.md": entry}
    elif invalid == "hash":
        entry["source_sha256"] = "unverified"
    elif invalid == "reason":
        entry["references"]["src/session"]["reason"] = ""
    else:
        entry["references"]["src/session"]["disposition"] = "pending"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ValueError, match="document"):
        sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    assert source.read_bytes() == before and not list(tmp_path.rglob("INDEX.md"))


def test_explicit_logical_module_is_not_overridden_by_a_document_decision(sync_module, tmp_path):
    registry(tmp_path)
    source = document(tmp_path, "specs/S_01_current.md", {"modules": ["session"], "type": "S"})
    document_decisions(sync_module, tmp_path, source, {"session": decision(["runtime"])})
    sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    row = next(row for row in (tmp_path / "INDEX.md").read_text(encoding="utf-8").splitlines() if "S_01_current.md)" in row)
    assert "`runtime/session`" in row and "文档级关联" not in row


def test_document_peer_decision_is_stable_before_and_after_peer_delivery(sync_module, tmp_path):
    registry(tmp_path, imports={"peer": "peer.yaml"})
    source = document(tmp_path, "specs/S_01_peer.md", {"modules": ["peer/src/session"], "type": "S"})
    document_decisions(sync_module, tmp_path, source, {"peer/src/session": decision(["peer/session"])}, peer=True)
    identity = sync_module.GitIdentity("Creator", "creator@example.invalid")
    sync_module.synchronize(tmp_path, identity)
    before = {path: path.read_bytes() for path in tmp_path.rglob("INDEX.md")}
    (tmp_path / "architecture/peer.yaml").write_text(yaml.safe_dump({"version": 1, "repository": "peer", "modules": {"session": {"name": "session", "parent": None}}}), encoding="utf-8")
    sync_module.synchronize(tmp_path, identity)
    assert {path: path.read_bytes() for path in before} == before


@pytest.mark.parametrize("invalid", ["malformed", "identity", "target"])
def test_document_decision_rejects_an_invalid_available_peer(sync_module, tmp_path, invalid):
    registry(tmp_path, imports={"peer": "peer.yaml"})
    source = document(tmp_path, "specs/S_01_peer.md", {"modules": ["old-peer"], "type": "S"})
    before = source.read_bytes()
    document_decisions(sync_module, tmp_path, source, {"old-peer": decision(["peer/session"])}, peer=True)
    peer = {"version": 1, "repository": "wrong" if invalid == "identity" else "peer", "modules": {"other" if invalid == "target" else "session": {"name": "session", "parent": None}}}
    content = "version: [broken" if invalid == "malformed" else yaml.safe_dump(peer)
    (tmp_path / "architecture/peer.yaml").write_text(content, encoding="utf-8")
    with pytest.raises((ValueError, yaml.YAMLError)):
        sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    assert source.read_bytes() == before and not list(tmp_path.rglob("INDEX.md"))


def test_supplemental_enterprise_association_keeps_public_and_auxiliary_scopes(sync_module, tmp_path):
    registry(tmp_path)
    source = document(tmp_path, "specs/S_01_mixed.md", {"modules": ["runtime", "deploy"], "files": ["src/public.py", "docker/service"], "type": "S"})
    other = document(tmp_path, "specs/S_02_public.md", {"modules": ["runtime"], "type": "S"})
    original = {p: p.read_bytes() for p in (source, other)}
    path = document_decisions(sync_module, tmp_path, source, {"deploy": decision()})
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    entry = data["documents"]["specs/S_01_mixed.md"]
    entry["associations"] = [{"targets": ["session"], "reason": "Reviewed enterprise portion only"}]
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    identity = sync_module.GitIdentity("Creator", "creator@example.invalid")
    sync_module.synchronize(tmp_path, identity)
    rows = (tmp_path / "INDEX.md").read_text(encoding="utf-8").splitlines()
    row = next(row for row in rows if "S_01_mixed.md)" in row)
    assert "`runtime`" in row and "不适用（辅助/治理范围）" in row
    assert "`runtime/session`（文档级补充关联）" in row
    assert "`src/public.py`（files）" in row and "`docker/service`（files）" in row
    assert "文档级补充关联" not in next(row for row in rows if "S_02_public.md)" in row)
    assert original == {p: p.read_bytes() for p in original}
    source.write_text(source.read_text(encoding="utf-8") + "Changed enterprise scope.\n", encoding="utf-8")
    sync_module.synchronize(tmp_path, identity)
    row = next(row for row in (tmp_path / "INDEX.md").read_text(encoding="utf-8").splitlines() if "S_01_mixed.md)" in row)
    assert "补充关联需复核" in row and "（文档级补充关联）" not in row


def test_association_only_review_does_not_require_a_fake_source_declaration(sync_module, tmp_path):
    registry(tmp_path)
    source = document(tmp_path, "specs/S_01_local.md", {"modules": ["runtime"], "type": "S"})
    path = document_decisions(sync_module, tmp_path, source, {})
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["documents"]["specs/S_01_local.md"]["associations"] = [{"targets": ["session"], "reason": "Reviewed enterprise responsibility"}]
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    assert "文档级补充关联" in (tmp_path / "INDEX.md").read_text(encoding="utf-8")


def test_external_business_reference_preserves_source_without_fake_module_or_import(sync_module, tmp_path):
    registry(tmp_path)
    source = document(tmp_path, "specs/S_01_foreign.md", {"modules": ["runtime", "third/src/identity"], "files": ["third/src/identity/login.py"], "type": "S"})
    original = source.read_bytes()
    external = {"disposition": "external", "targets": [], "reason": "Foreign implementation; local consumer stays local", "external_repository": "third", "external_scope": "src/identity"}
    document_decisions(sync_module, tmp_path, source, {"third/src/identity": external})
    sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    row = next(row for row in (tmp_path / "INDEX.md").read_text(encoding="utf-8").splitlines() if "S_01_foreign.md)" in row)
    assert "外仓引用（`third`；范围：`src/identity`）" in row and "`runtime`" in row
    assert "`third/src/identity/login.py`（files）" in row and "`third/src/identity`（历史模块声明）" in row
    assert "待映射" not in row and "不适用" not in row and source.read_bytes() == original


def test_reviewed_self_qualified_old_path_is_not_reinterpreted_as_a_new_logical_id(sync_module, tmp_path):
    registry(tmp_path)
    source = document(tmp_path, "specs/S_01_old_scope.md", {"modules": ["local/session"], "files": ["local/session/config.py"], "type": "S"})
    original = source.read_bytes()
    document_decisions(sync_module, tmp_path, source, {"local/session": decision(["runtime"])})
    sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    row = next(row for row in (tmp_path / "INDEX.md").read_text(encoding="utf-8").splitlines() if "S_01_old_scope.md)" in row)
    assert "`runtime`（文档级关联）" in row and "`runtime/session`" not in row
    assert "`local/session`（历史模块声明）" in row and "`local/session/config.py`（files）" in row
    assert source.read_bytes() == original


@pytest.mark.parametrize("invalid", ["local-owner", "missing-owner", "scope", "targets", "association", "foreign-association"])
def test_invalid_external_or_supplemental_scope_is_rejected_before_writes(sync_module, tmp_path, invalid):
    registry(tmp_path, imports={"peer": "peer.yaml"})
    source = document(tmp_path, "specs/S_01_external.md", {"modules": ["third/src"], "type": "S"})
    external = {"disposition": "external", "targets": [], "reason": "Reviewed foreign scope", "external_repository": "third", "external_scope": "src"}
    path = document_decisions(sync_module, tmp_path, source, {"third/src": external})
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    entry = data["documents"]["specs/S_01_external.md"]
    reference = entry["references"]["third/src"]
    if invalid == "local-owner":
        reference["external_repository"] = "local"
    elif invalid == "missing-owner":
        del reference["external_repository"]
    elif invalid == "scope":
        reference["external_scope"] = "src\nforged"
    elif invalid == "targets":
        reference["targets"] = ["runtime"]
    else:
        entry["associations"] = [{"targets": ["peer/session" if invalid == "foreign-association" else "unknown"], "reason": "Cannot claim foreign implementation"}]
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ValueError, match="document"):
        sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    assert not list(tmp_path.rglob("INDEX.md"))


def staged_document_decision(sync_module, root):
    registry(root, imports={"peer": "peer.yaml"})
    source = document(root, "specs/S_01_staged.md", {"modules": ["peer/src/new"], "type": "S"})
    old_peer = {"version": 1, "repository": "peer", "modules": {"runtime": {"name": "runtime", "parent": None}}}
    old_text = yaml.safe_dump(old_peer)
    peer_path = root / "architecture/peer.yaml"
    peer_path.write_text(old_text, encoding="utf-8")
    node = {"name": "session", "parent": "runtime", "description": "New source-owned capability"}
    catalog = importlib.import_module("module_registry")
    mapped = decision(["peer/session"])
    mapped["source_contracts"] = {"peer/session": {
        "definition_sha256": catalog.definition_fingerprint(node),
        "prior_registry_sha256": [catalog.document_fingerprint(old_text)],
    }}
    path = document_decisions(sync_module, root, source, {"peer/src/new": mapped}, peer=True)
    return source, path, peer_path, old_peer, node


def test_reviewed_new_peer_module_is_stable_with_old_missing_and_new_source(sync_module, tmp_path):
    source, path, peer_path, old_peer, node = staged_document_decision(sync_module, tmp_path)
    original = source.read_bytes()
    identity = sync_module.GitIdentity("Creator", "creator@example.invalid")
    sync_module.synchronize(tmp_path, identity)
    pages = {p: p.read_bytes() for p in tmp_path.rglob("INDEX.md")}
    peer_path.unlink()
    sync_module.synchronize(tmp_path, identity)
    assert pages == {p: p.read_bytes() for p in pages}
    old_peer["modules"]["session"] = node
    peer_path.write_text(yaml.safe_dump(old_peer), encoding="utf-8")
    sync_module.synchronize(tmp_path, identity)
    assert pages == {p: p.read_bytes() for p in pages} and source.read_bytes() == original
    assert "`peer/session`（文档级关联）" in (tmp_path / "INDEX.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("invalid", ["unknown-prior", "wrong-definition", "malformed", "identity", "contract-hash", "contract-prior"])
def test_staged_contract_does_not_hide_unreviewed_or_broken_sources(sync_module, tmp_path, invalid):
    source, path, peer_path, old_peer, node = staged_document_decision(sync_module, tmp_path)
    if invalid == "unknown-prior":
        old_peer["modules"]["runtime"]["description"] = "Unreviewed prior registry"
        peer_path.write_text(yaml.safe_dump(old_peer), encoding="utf-8")
    elif invalid == "wrong-definition":
        old_peer["modules"]["session"] = {**node, "parent": None}
        peer_path.write_text(yaml.safe_dump(old_peer), encoding="utf-8")
    elif invalid == "malformed":
        peer_path.write_text("version: [broken", encoding="utf-8")
    elif invalid == "identity":
        old_peer["repository"] = "wrong"
        peer_path.write_text(yaml.safe_dump(old_peer), encoding="utf-8")
    else:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        contract = data["documents"]["specs/S_01_staged.md"]["references"]["peer/src/new"]["source_contracts"]["peer/session"]
        contract["definition_sha256" if invalid == "contract-hash" else "prior_registry_sha256"] = "invalid" if invalid == "contract-hash" else [{}]
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises((ValueError, yaml.YAMLError)):
        sync_module.synchronize(tmp_path, sync_module.GitIdentity("Creator", "creator@example.invalid"))
    assert not list(tmp_path.rglob("INDEX.md"))


@pytest.mark.parametrize("decision, expected", [
    ({"disposition": "mapped", "targets": ["session"], "reason": "The original describes sessions."}, "（文档级关联）"),
    ({"disposition": "not-applicable", "targets": [], "reason": "A resource directory."}, "不适用（辅助/治理范围）"),
    ({"disposition": "external", "targets": [], "reason": "Owned by the gateway.",
      "external_repository": "gateway", "external_scope": "Delivery"}, "外仓引用"),
])
def test_migrated_design_reads_decisions_from_source(sync_module, tmp_path, decision, expected):
    registry(tmp_path)
    path = document(tmp_path, "feature-designs/proposals/D_20261211_1200_sessions/design.md", {
        "id": "D-20261211-1200-sessions", "type": "D", "modules": ["session"],
        "legacy_module_refs": ["old/session"],
        "legacy_module_decisions": {"old/session": decision},
    })
    _, writes = sync_module.planned_outputs(tmp_path, None, metadata_paths=set())
    assert expected in writes[tmp_path / "INDEX.md"]
    assert not (tmp_path / "architecture/LEGACY_MODULE_MAP.yaml").exists()
    assert "待映射（" not in writes[tmp_path / "INDEX.md"]


def test_migrated_design_rejects_unknown_decision_target(sync_module, tmp_path):
    registry(tmp_path)
    document(tmp_path, "feature-designs/proposals/D_20261211_1200_sessions/design.md", {
        "type": "D", "modules": ["session"], "legacy_module_refs": ["old/session"],
        "legacy_module_decisions": {"old/session": {
            "disposition": "mapped", "targets": ["unknown"], "reason": "Unconfirmed",
        }},
    })
    with pytest.raises(ValueError):
        sync_module.planned_outputs(tmp_path, None, metadata_paths=set())

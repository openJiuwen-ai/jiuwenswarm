# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise document authorship, relationships and generated navigation."""

import importlib
from pathlib import Path
from types import ModuleType

import pytest
import yaml


@pytest.fixture
def sync_module(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Load the actual document-maintenance entrypoint."""
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    return importlib.import_module("sync_documents")


def document_identity(sync_module: ModuleType, name: str):
    """Use a synthetic creator email in isolated document fixtures."""
    return sync_module.GitIdentity(name, "writer@example.invalid")


def write_doc(root: Path, relative: str, content: str) -> Path:
    """Write a document inside an isolated asset root."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def metadata(path: Path) -> dict:
    """Read emitted frontmatter as a document consumer would."""
    return yaml.safe_load(path.read_text(encoding="utf-8").split("---", 2)[1])


def test_explicit_git_author_is_preserved_on_later_sync(sync_module: ModuleType, tmp_path: Path) -> None:
    """Capture the creator once without reassigning later editors."""
    doc = write_doc(tmp_path, "specs/S_01_contract.md", "---\nauthor: null\n---\n\n# Contract\n\nOriginal body.\n")
    identity = document_identity(sync_module, "first-writer")
    sync_module.synchronize(tmp_path, identity, doc)
    assert metadata(doc)["author"] == "first-writer"
    second = document_identity(sync_module, "later-editor")
    sync_module.synchronize(tmp_path, second, doc)
    assert metadata(doc)["author"] == "first-writer"
    assert "Original body." in doc.read_text(encoding="utf-8")


def test_historical_owner_is_preserved_as_author(sync_module: ModuleType, tmp_path: Path) -> None:
    """Rename historical owner to author while retaining its exact value."""
    doc = write_doc(tmp_path, "specs/S_01_legacy.md", "---\nowner: '@old-dri'\n---\n\n# Legacy\n")
    sync_module.synchronize(tmp_path, document_identity(sync_module, "importer"), paths=["."])
    data = metadata(doc)
    assert "owner" not in data
    assert data["author"] == "@old-dri"
    assert "author_email" not in data
    assert data["author_note"] == "由历史 owner 字段原值迁移"


def test_indexes_link_features_and_bugs_to_designs(sync_module: ModuleType, tmp_path: Path) -> None:
    """Expose module, file and design relationships through generated indexes."""
    write_doc(tmp_path, "designs/proposals/D-20261026-1200-topic/design.md", "---\nid: D-20261026-1200-topic\ntitle: Topic\nstage: proposals\nstatus: draft\nmodules: [runtime]\n---\n\n# Topic\n")
    for folder, prefix in (("features", "F"), ("bugfix", "B")):
        write_doc(tmp_path, f"{folder}/{prefix}_20261026_1200_topic.md", "---\nmodules: [runtime]\nfiles: [src/runtime.py]\ndesigns: [D-20261026-1200-topic]\n---\n\n# Change\n")
    identity = document_identity(sync_module, "writer")
    sync_module.synchronize(tmp_path, identity, paths=["."])
    for section in ("features", "bugfix"):
        index = tmp_path / section / "INDEX.md"
        text = index.read_text(encoding="utf-8")
        assert "../designs/proposals/D-20261026-1200-topic/design.md" in text
        assert "src/runtime.py" not in text and "runtime" in text
        assert metadata(index)["author"] == identity.name
        assert metadata(index)["author_email"] == identity.email
    before = {path.relative_to(tmp_path): path.read_bytes() for path in tmp_path.rglob("*.md")}
    sync_module.synchronize(tmp_path, identity, paths=["."])
    after = {path.relative_to(tmp_path): path.read_bytes() for path in tmp_path.rglob("*.md")}
    assert before == after


def test_explicit_no_design_and_unknown_history_are_distinct(sync_module: ModuleType, tmp_path: Path) -> None:
    """An unknown relationship cannot silently become an assertion of no design."""
    unknown = write_doc(tmp_path, "features/F_01_old.md", "# Old\n")
    current = write_doc(tmp_path, "features/F_02_fix.md", "---\ndesigns: []\ndesign_note: Small correction to existing contract\n---\n\n# Fix\n")
    sync_module.synchronize(tmp_path, document_identity(sync_module, "writer"), current, paths=["features/F_01_old.md"])
    assert metadata(unknown)["designs"] is None
    assert metadata(current)["designs"] == []
    text = (tmp_path / "features/INDEX.md").read_text(encoding="utf-8")
    assert "待核实" in text and "Small correction to existing contract" in text


def test_invalid_design_declaration_does_not_write_partial_metadata(sync_module: ModuleType, tmp_path: Path) -> None:
    """Validate the whole input set before mutating any source document."""
    first = write_doc(tmp_path, "features/F_01_valid.md", "# Valid\n")
    invalid = write_doc(tmp_path, "features/F_02_invalid.md", "---\ndesigns: []\n---\n\n# Invalid\n")
    original = first.read_bytes()
    with pytest.raises(ValueError, match="design_note"):
        sync_module.synchronize(tmp_path, document_identity(sync_module, "writer"), invalid)
    assert first.read_bytes() == original
    assert not (tmp_path / "INDEX.md").exists()


def test_legacy_nested_features_remain_discoverable(sync_module: ModuleType, tmp_path: Path) -> None:
    """Keep historical paths while new feature records use the flat root."""
    legacy = write_doc(tmp_path, "features/harness/F_01_old.md", "# Legacy\n")
    current = write_doc(tmp_path, "features/F_20261026_1200_new.md", "---\nmodules: [openjiuwen/harness]\ndesigns: []\ndesign_note: Direct implementation of existing contract\n---\n\n# New\n")
    sync_module.synchronize(tmp_path, document_identity(sync_module, "writer"), current)
    text = (tmp_path / "features/INDEX.md").read_text(encoding="utf-8")
    assert "harness/F_01_old.md" in text
    assert "F_20261026_1200_new.md" in text
    assert legacy.is_file()
    assert metadata(current)["author"] == "writer"


def test_explicit_root_is_independent_of_current_directory(sync_module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve documents and links from the asset root rather than caller cwd."""
    assets = tmp_path / "assets"
    doc = write_doc(assets, "specs/S_01_contract.md", "# Contract\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    sync_module.synchronize(assets, document_identity(sync_module, "writer"), doc)
    assert (assets / "INDEX.md").is_file()
    assert not (elsewhere / "INDEX.md").exists()


def test_testing_document_gets_author_but_stays_out_of_formal_indexes(sync_module: ModuleType, tmp_path: Path) -> None:
    """Apply authorship to local handoff documents without exposing them in indexes."""
    doc = write_doc(tmp_path, "designs/testing/topic/testing.md", "---\nauthor: null\n---\n\n# Local handoff\n")
    sync_module.synchronize(tmp_path, document_identity(sync_module, "writer"), doc)
    assert metadata(doc)["author"] == "writer"
    assert "Local handoff" not in (tmp_path / "INDEX.md").read_text(encoding="utf-8")
    assert "Local handoff" not in (tmp_path / "designs/INDEX.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("relative", [False, True])
def test_cli_reads_git_identity_for_the_target_document_root(
    sync_module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: bool,
) -> None:
    """An explicit asset root uses its own repository-effective identity."""
    doc = write_doc(tmp_path, "specs/S_01_contract.md", "# Contract\n")
    observed: list[Path] = []

    def target_identity(path: Path) -> object:
        """Record the identity lookup context without changing Git configuration."""
        observed.append(path)
        return document_identity(sync_module, "target-writer")

    monkeypatch.setattr(sync_module, "git_identity", target_identity)
    monkeypatch.chdir(tmp_path.parent)
    document = doc.relative_to(tmp_path.parent) if relative else doc
    assert sync_module.main(["--root", str(tmp_path), "--document", str(document), "--scope", "specs"]) == 0
    assert observed == [tmp_path.resolve()]
    assert metadata(doc)["author"] == "target-writer"
    assert metadata(doc)["author_email"] == "writer@example.invalid"


def test_history_without_owner_or_author_remains_unconfirmed(sync_module: ModuleType, tmp_path: Path) -> None:
    """Leave genuinely unattributed history explicit instead of assigning an importer."""
    doc = write_doc(tmp_path, "specs/S_01_unknown.md", "# Unknown\n")
    sync_module.synchronize(tmp_path, document_identity(sync_module, "importer"), paths=["."])
    assert metadata(doc)["author"] is None
    assert metadata(doc)["author_note"]


def test_conflicting_author_and_legacy_owner_do_not_lose_either_identity(sync_module: ModuleType, tmp_path: Path) -> None:
    """Require resolution before removing a conflicting historical identity."""
    doc = write_doc(tmp_path, "specs/S_01_conflict.md", "---\nowner: '@original'\nauthor: explicit-author\n---\n\n# Conflict\n")
    before = doc.read_bytes()
    with pytest.raises(ValueError, match="conflicts"):
        sync_module.synchronize(tmp_path, document_identity(sync_module, "importer"), paths=["."])
    assert doc.read_bytes() == before


def test_module_groups_list_shared_documents_without_global_totals(sync_module: ModuleType, tmp_path: Path) -> None:
    """Retain module navigation and shared entries without document counts."""
    write_doc(tmp_path, "features/F_01_shared.md", "---\nmodules: [runtime, gateway, runtime]\nfiles: [src/shared.py]\ndesigns: []\ndesign_note: Existing contract\n---\n\n# Shared\n")
    write_doc(tmp_path, "features/F_02_runtime.md", "---\nmodules: [runtime]\n---\n\n# Runtime\n")
    sync_module.synchronize(tmp_path, document_identity(sync_module, "writer"), paths=["."])
    text = (tmp_path / "features/INDEX.md").read_text(encoding="utf-8")
    assert "共 2 篇文档" not in text
    assert "总数" not in text
    assert "| [gateway](#module-gateway) |" in text
    assert "文档数" not in text
    assert "| [runtime](#module-runtime) |" in text
    assert text.count("[F_01_shared]") == 2
    assert text.count("[F_02_runtime]") == 1
    assert text.count("[F_01_shared]") == 2
    assert "src/shared.py" not in text


def test_missing_module_is_visible_in_last_group(sync_module: ModuleType, tmp_path: Path) -> None:
    """Keep unclassified documents discoverable without guessing a module."""
    write_doc(tmp_path, "specs/S_01_runtime.md", "---\nmodules: [runtime]\n---\n\n# Runtime\n")
    write_doc(tmp_path, "specs/S_02_unknown.md", "# Unknown\n")
    sync_module.synchronize(tmp_path, document_identity(sync_module, "writer"), paths=["."])
    text = (tmp_path / "specs/INDEX.md").read_text(encoding="utf-8")
    assert text.index("## runtime") < text.index("## 未分类")
    assert "[S_02_unknown]" in text.split("## 未分类", 1)[1]


def test_grouping_keeps_author_and_design_links(sync_module: ModuleType, tmp_path: Path) -> None:
    """Changing navigation must retain attribution and exact design targets."""
    write_doc(tmp_path, "designs/proposals/D-20261026-1200-topic/design.md", "---\nid: D-20261026-1200-topic\nstatus: draft\nstage: proposals\nmodules: [runtime]\n---\n\n# Topic\n")
    doc = write_doc(tmp_path, "features/F_01_change.md", "---\nauthor: '@original'\nmodules: [runtime]\ndesigns: [D-20261026-1200-topic]\n---\n\n# Change\n")
    sync_module.synchronize(tmp_path, document_identity(sync_module, "writer"), paths=["."])
    text = (tmp_path / "features/INDEX.md").read_text(encoding="utf-8")
    assert "## runtime" in text
    assert "@original" in text
    assert "../designs/proposals/D-20261026-1200-topic/design.md" in text
    assert metadata(doc)["author"] == "@original"
    design_index = (tmp_path / "designs/INDEX.md").read_text(encoding="utf-8")
    assert "> 开发前" not in design_index
    assert "全局统计" not in design_index
    assert "设计数" not in design_index
    assert "| [runtime](#module-runtime) |" in design_index
    assert "[D-20261026-1200-topic]" in design_index


def test_adding_a_module_only_inserts_lines(sync_module: ModuleType, tmp_path: Path) -> None:
    """A new module must not renumber anchors or rewrite unrelated index lines."""
    write_doc(tmp_path, "designs/proposals/D-20261026-1200-zeta/design.md", "---\nid: D-20261026-1200-zeta\nstatus: draft\nstage: proposals\nmodules: [zeta/sub]\n---\n\n# Zeta\n")
    write_doc(tmp_path, "features/F_01_zeta.md", "---\nmodules: [zeta/sub]\ndesigns: []\ndesign_note: Existing contract\n---\n\n# Zeta\n")
    write_doc(tmp_path, "specs/S_01_unknown.md", "# Unknown\n")
    identity = document_identity(sync_module, "writer")
    sync_module.synchronize(tmp_path, identity, paths=["."])
    indexes = ("INDEX.md", "designs/INDEX.md", "features/INDEX.md")
    before = {name: (tmp_path / name).read_text(encoding="utf-8").splitlines() for name in indexes}
    assert '<a id="module-zeta-sub"></a>' in before["features/INDEX.md"]
    assert '<a id="module-unclassified"></a>' in before["INDEX.md"]
    write_doc(tmp_path, "designs/proposals/D-20261026-1300-alpha/design.md", "---\nid: D-20261026-1300-alpha\nstatus: draft\nstage: proposals\nmodules: [alpha]\n---\n\n# Alpha\n")
    write_doc(tmp_path, "features/F_02_alpha.md", "---\nmodules: [alpha]\ndesigns: []\ndesign_note: Existing contract\n---\n\n# Alpha\n")
    sync_module.synchronize(tmp_path, identity, paths=["."])
    for name in indexes:
        after = (tmp_path / name).read_text(encoding="utf-8").splitlines()
        remaining = iter(after)
        assert all(line in remaining for line in before[name]), name


def test_indexes_do_not_depend_on_who_regenerates_them(sync_module: ModuleType, tmp_path: Path) -> None:
    """Regenerating under another Git identity or later time leaves indexes untouched."""
    write_doc(tmp_path, "designs/proposals/D-20261026-1200-topic/design.md", "---\nid: D-20261026-1200-topic\nstatus: draft\nstage: proposals\nmodules: [runtime]\n---\n\n# Topic\n")
    write_doc(tmp_path, "features/F_01_change.md", "---\nauthor: original\nmodules: [runtime]\ndesigns: []\ndesign_note: Existing contract\n---\n\n# Change\n")
    sync_module.synchronize(tmp_path, document_identity(sync_module, "first"), paths=["."])
    before = {path: path.read_bytes() for path in tmp_path.rglob("INDEX.md")}
    sync_module.synchronize(tmp_path, document_identity(sync_module, "second"), paths=["."])
    after = {path: path.read_bytes() for path in tmp_path.rglob("INDEX.md")}
    assert before == after
    for content in after.values():
        text = content.decode("utf-8")
        assert "generated-at" not in text
        assert "author_email: writer@example.invalid" in text


def test_indexes_do_not_list_code_files(sync_module: ModuleType, tmp_path: Path) -> None:
    """Keep rows short; code files and modules are not repeated per group."""
    write_doc(tmp_path, "features/F_01_shared.md", "---\nmodules: [runtime, gateway]\nfiles: [src/shared.py]\ndesigns: []\ndesign_note: Existing contract\n---\n\n# Shared\n")
    sync_module.synchronize(tmp_path, document_identity(sync_module, "writer"), paths=["."])
    root_text = (tmp_path / "INDEX.md").read_text(encoding="utf-8")
    section_text = (tmp_path / "features/INDEX.md").read_text(encoding="utf-8")
    assert "src/shared.py" not in root_text
    assert "src/shared.py" not in section_text
    assert root_text.count("[F_01_shared]") == 2
    assert "| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |" in root_text
    assert "| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |" in section_text
    assert "runtime, gateway" not in section_text


@pytest.mark.parametrize("relative", ["INDEX.md", "designs/INDEX.md", "features/INDEX.md", "bugfix/INDEX.md", "specs/INDEX.md"])
def test_check_detects_missing_and_stale_indexes_without_writes(sync_module: ModuleType, tmp_path: Path, relative: str) -> None:
    """Every generated view participates in the same read-only freshness check."""
    write_doc(tmp_path, "designs/proposals/D-20261105-1200-topic/design.md", "---\nid: D-20261105-1200-topic\nstatus: draft\n---\n\n# Topic\n")
    identity = document_identity(sync_module, "writer")
    sync_module.synchronize(tmp_path, identity, paths=["."])
    assert sync_module.check_documents(tmp_path, identity)[3] == []
    index = tmp_path / relative
    original = index.read_bytes()
    for stale in (False, True):
        if stale:
            index.write_bytes(original + b"\nStale content\n")
        else:
            index.unlink()
        before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
        result = sync_module.check_documents(tmp_path, identity)
        assert result[0] == 5 and any(str(index) in issue for issue in result[3])
        assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before
        index.write_bytes(original)


def test_check_reports_pending_metadata_without_assigning_authorship(sync_module: ModuleType, tmp_path: Path) -> None:
    """Checking unprepared history cannot fill metadata or create indexes."""
    source = write_doc(tmp_path, "specs/S_01_contract.md", "---\nmodules: [runtime]\n---\n\n# Contract\n")
    result = sync_module.check_documents(tmp_path, document_identity(sync_module, "writer"))
    assert any(str(source) in issue for issue in result[3])
    assert source.read_text(encoding="utf-8") == "---\nmodules: [runtime]\n---\n\n# Contract\n"
    assert sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*") if path.is_file()) == ["specs/S_01_contract.md"]


@pytest.mark.parametrize("broken", ["[file](missing.md)", "![image](missing.png)", "[manual]: missing.md", "[anchor](#absent)"])
def test_check_validates_real_links_and_anchors_but_ignores_examples(sync_module: ModuleType, tmp_path: Path, broken: str) -> None:
    """Resolve portable local links and heading IDs without treating code as evidence."""
    source = write_doc(tmp_path, "specs/S_01_contract.md", "---\nmodules: [runtime]\n---\n\n# Contract\n\n## Repeat\n## Repeat\n\n[second](#repeat-1)\n[manual](<../manual page.md#api-run>)\n[reference][manual]\n[manual]: ../manual%20page.md#explicit\n<a href=\"../manual%20page.md#中文标题\">HTML</a>\n![image](../image.png)\n[escaped](../image\\(copy\\).png)\n[remote](https://example.invalid/missing#anchor)\n[template](path/{module}/doc.md)\n`[inline example](missing.md)`\n````markdown\n[fenced example](missing.md)\n```markdown\n[nested example](missing.md)\n```\n````\n")
    write_doc(tmp_path, "manual page.md", '# API `run()`\n\n## 中文标题\n\n<a id="explicit"></a>\n')
    (tmp_path / "image.png").write_bytes(b"image")
    (tmp_path / "image(copy).png").write_bytes(b"image")
    identity = document_identity(sync_module, "writer")
    sync_module.synchronize(tmp_path, identity, paths=["."])
    assert not sync_module.check_documents(tmp_path, identity)[3]
    with source.open("a", encoding="utf-8") as stream:
        stream.write("\n" + broken + "\n")
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    result = sync_module.check_documents(tmp_path, identity)
    assert len(result[3]) == 1 and str(source) in result[3][0]
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before


def test_check_includes_skills_and_root_agents_with_normal_asset_layout(sync_module: ModuleType, tmp_path: Path) -> None:
    """The default asset layout checks live skill links and cross-repository targets."""
    root = tmp_path / "repo/.agents/agent-docs"
    write_doc(root, "specs/S_01_contract.md", "---\nmodules: [runtime]\n---\n\n# Contract\n")
    source = write_doc(root.parent, "skills/example/SKILL.md", "# Skill\n\n[external](../../../../other/contract.md#current)\n")
    write_doc(tmp_path, "other/contract.md", "# Current\n")
    entrypoint = write_doc(root.parent.parent, "AGENTS.md", "# AGENTS\n\n[missing](missing.md)\n")
    identity = document_identity(sync_module, "writer")
    target = write_doc(root.parent.parent, "missing.md", "# Existing\n")
    sync_module.synchronize(root, identity, paths=["."])
    target.unlink()
    issues = sync_module.check_documents(root, identity)[3]
    assert len(issues) == 1 and str(entrypoint) in issues[0]
    assert all(str(source) not in issue for issue in issues)


def test_check_cli_exit_codes_and_no_repair(sync_module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """Clean, stale and invalid roots have distinct exit codes and never call writers."""
    identity = document_identity(sync_module, "writer")
    write_doc(tmp_path, "specs/S_01_contract.md", "---\nmodules: [runtime]\n---\n\n# Contract\n")
    sync_module.synchronize(tmp_path, identity, paths=["."])
    monkeypatch.setattr(sync_module, "git_identity", lambda root: identity)
    def unexpected_write(*args, **kwargs):
        raise AssertionError("read-only check invoked the writer")
    monkeypatch.setattr(sync_module, "synchronize", unexpected_write)
    args = ["--root", str(tmp_path), "--check"]
    assert sync_module.main(args) == 0
    (tmp_path / "INDEX.md").unlink()
    assert sync_module.main(args) == 1
    assert not (tmp_path / "INDEX.md").exists()
    assert sync_module.main(["--root", str(tmp_path / "missing"), "--check"]) == 2
    assert "Checked" in capsys.readouterr().out
    for option in (["--adopt-legacy-author"], ["--document", "unused.md"]):
        with pytest.raises(SystemExit) as error:
            sync_module.main(args + option)
        assert error.value.code == 2


@pytest.mark.parametrize("link", [
    "[balanced](../report(v2).md#setext-title)",
    "[title](../report(v2).md 'Link title')",
    "[reference heading](../report(v2).md#reference-title)",
    "[code heading](../report(v2).md#api-t)",
    "[duplicate](../report(v2).md#setext-title-1)",
])
def test_check_handles_balanced_paths_and_markdown_heading_forms(sync_module: ModuleType, tmp_path: Path, link: str) -> None:
    """Common Markdown syntax must not make existing files or headings look missing."""
    source = write_doc(tmp_path, "specs/S_01_contract.md", "---\nmodules: [runtime]\n---\n\n# Contract\n\n" + link + "\n")
    target = write_doc(tmp_path, "report(v2).md", "Setext title\n============\n\n# [Reference title][ref]\n\n[ref]: specs/S_01_contract.md\n\n## API `<T>`\n\nSetext title\n------------\n")
    identity = document_identity(sync_module, "writer")
    sync_module.synchronize(tmp_path, identity, paths=["."])
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    assert not sync_module.check_documents(tmp_path, identity)[3]
    target.unlink()
    issues = sync_module.check_documents(tmp_path, identity)[3]
    assert any(str(source) in issue and "missing target" in issue for issue in issues)
    assert source.read_bytes() == before[source]


def test_check_distinguishes_indented_examples_from_nested_list_links(sync_module: ModuleType, tmp_path: Path) -> None:
    """Ignore indented code while retaining links inside real nested lists."""
    source = write_doc(tmp_path, "specs/S_01_contract.md", "---\nmodules: [runtime]\n---\n\n# Contract\n\n    [code example](missing-example.md)\n\n- Parent\n\n    - [nested list](missing-real.md)\n")
    identity = document_identity(sync_module, "writer")
    source.write_text(source.read_text(encoding="utf-8").replace("(missing-real.md)", "(#contract)"), encoding="utf-8")
    sync_module.synchronize(tmp_path, identity, paths=["."])
    source.write_text(source.read_text(encoding="utf-8").replace("(#contract)", "(missing-real.md)"), encoding="utf-8")
    before = source.read_bytes()
    issues = sync_module.check_documents(tmp_path, identity)[3]
    assert len(issues) == 1 and "missing-real.md" in issues[0]
    assert source.read_bytes() == before


@pytest.mark.parametrize("field", ["id", "author", "designs"])
def test_duplicate_frontmatter_keys_are_rejected_by_all_readers(
    sync_module: ModuleType, tmp_path: Path, field: str,
) -> None:
    lib = importlib.import_module("lib_frontmatter")
    raw = f"---\n{field}: first\n{field}: second\n---\n\n# Duplicate\n"
    doc = write_doc(tmp_path, "specs/S_01_original.md", raw)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert "duplicate" in (lib.parse_frontmatter(raw)[2] or "").lower()
    for action in (sync_module.check_documents, sync_module.synchronize):
        with pytest.raises((ValueError, yaml.YAMLError), match="duplicate"):
            action(tmp_path, document_identity(sync_module, "editor"))
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


def test_shared_yaml_loader_keeps_aliases_merges_and_detects_nested_duplicate_keys(
    sync_module: ModuleType,
) -> None:
    lib = importlib.import_module("lib_frontmatter")
    raw = "---\ndefaults: &defaults {author: original, modules: &modules [runtime]}\nfirst: {<<: *defaults, author: override}\nsecond: {<<: *defaults}\nmodules: *modules\n---\nbody\n"
    data, _, error = lib.parse_frontmatter(raw)
    assert error is None
    assert data["first"]["author"] == "override"
    assert data["second"]["author"] == "original"
    assert data["modules"] == ["runtime"]
    assert data["modules"] is data["defaults"]["modules"]
    nested = "---\ndefaults: &defaults {author: first, author: second}\nvalue: {<<: *defaults}\n---\nbody\n"
    assert "duplicate" in (lib.parse_frontmatter(nested)[2] or "").lower()


@pytest.mark.parametrize("value", ["2026-02-30", "!!timestamp invalid"])
@pytest.mark.parametrize("field", ["created", "approved-date"])
def test_invalid_yaml_calendar_dates_are_reported_without_raw_exceptions(
    sync_module: ModuleType, tmp_path: Path, field: str, value: str,
) -> None:
    lib = importlib.import_module("lib_frontmatter")
    raw = f"---\nid: original_design\ntype: D\ntitle: Original\n{field}: {value}\n---\n\n# Original\n"
    data, _, error = lib.parse_frontmatter(raw)
    assert data == {} and error and value.split()[-1] in error and "line" in error
    doc = write_doc(tmp_path, "archive/D-20261108-1234-original/design.md", raw)
    before = doc.read_bytes()
    validator = importlib.import_module("validate_frontmatter")
    assert any(f.code == "frontmatter" and f.level == "ERROR" for f in validator.run(tmp_path, None)[1])
    assert before == doc.read_bytes()


def test_new_document_fills_inherited_null_author_without_rewriting_merge(
    sync_module: ModuleType, tmp_path: Path,
) -> None:
    raw = "---\nmodules: [runtime]\ndefaults: &defaults {author: null}\n<<: *defaults\n---\n\n# Original\n"
    doc = write_doc(tmp_path, "specs/S_20261108_1234_original.md", raw)
    identity = document_identity(sync_module, "editor")
    sync_module.synchronize(tmp_path, identity, doc)
    data = metadata(doc)
    assert data["author"] == identity.name and data["author_email"] == identity.email
    assert "defaults: &defaults {author: null}" in doc.read_text(encoding="utf-8")
    assert "<<: *defaults" in doc.read_text(encoding="utf-8")
    assert not sync_module.check_documents(tmp_path, identity)[3]


def test_unsafe_legacy_owner_merge_migration_stops_all_writes(
    sync_module: ModuleType, tmp_path: Path,
) -> None:
    write_doc(tmp_path, "specs/S_01_original.md", "---\nmodules: [runtime]\ndefaults: &defaults {owner: original}\n<<: *defaults\n---\n\n# Original\n")
    write_doc(tmp_path, "specs/S_02_pending.md", "---\nmodules: [runtime]\n---\n\n# Pending\n")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    identity = document_identity(sync_module, "editor")
    with pytest.raises(ValueError, match="safely"):
        sync_module.synchronize(tmp_path, identity, paths=["."])
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


@pytest.mark.parametrize("existing_indexes", [False, True])
@pytest.mark.parametrize("failure", ["missing target", "missing anchor"])
def test_reference_preflight_rejects_new_metadata_without_any_writes(
    sync_module: ModuleType, tmp_path: Path, existing_indexes: bool, failure: str,
) -> None:
    """Bad live references cannot publish authorship or any fresh/stale index."""
    source = write_doc(
        tmp_path, "specs/S_20261108_1234_contract.md",
        "---\nmodules: [runtime]\nauthor: null\n---\n\n# Contract\n",
    )
    target = write_doc(tmp_path, "manual.md", "# Manual\n\n## Available\n")
    identity = document_identity(sync_module, "writer")
    if existing_indexes:
        sync_module.synchronize(tmp_path, identity, source)
        index = tmp_path / "specs/INDEX.md"
        index.write_text(index.read_text(encoding="utf-8") + "\nStale index\n", encoding="utf-8")
    url = "../missing.md" if failure == "missing target" else "../manual.md#absent"
    with source.open("a", encoding="utf-8") as stream:
        stream.write(f"\n[Contract detail]({url})\n")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match=failure):
        sync_module.synchronize(tmp_path, identity, source)
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert any(failure in issue for issue in sync_module.check_documents(tmp_path, identity)[3])
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert target.read_text(encoding="utf-8").endswith("## Available\n")


def test_reference_preflight_accepts_links_to_unwritten_candidate_indexes(
    sync_module: ModuleType, tmp_path: Path,
) -> None:
    """Generated files and headings are resolvable before the first physical write."""
    source = write_doc(
        tmp_path, "specs/S_20261108_1234_contract.md",
        "---\nmodules: [runtime]\n---\n\n# Contract\n\n"
        "[All modules](../INDEX.md#module-runtime)\n[Specs](INDEX.md#module-runtime)\n",
    )
    identity = document_identity(sync_module, "writer")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    findings = sync_module.check_documents(tmp_path, identity)[3]
    assert any("Needs synchronization" in issue for issue in findings)
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    sync_module.synchronize(tmp_path, identity, source)
    assert len(list(tmp_path.rglob("INDEX.md"))) == 4
    assert not sync_module.check_documents(tmp_path, identity)[3]


@pytest.mark.parametrize("failure", ["missing target", "missing anchor"])
def test_candidate_reference_failure_blocks_writer_and_is_visible_to_readonly_check(
    sync_module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    """A valid disk tree cannot conceal a broken link or heading in planned output."""
    source = write_doc(
        tmp_path, "specs/S_01_contract.md",
        "---\nmodules: [runtime]\n---\n\n# Contract\n\n[Modules](../INDEX.md#module-runtime)\n",
    )
    identity = document_identity(sync_module, "writer")
    sync_module.synchronize(tmp_path, identity, paths=["."])
    original = sync_module.render_index

    def broken_index(path, *args, **kwargs):
        content = original(path, *args, **kwargs)
        if path == tmp_path / "INDEX.md":
            if failure == "missing target":
                return content + "\n[Unpublished](missing-generated.md)\n"
            return content.replace("module-runtime", "module-renamed")
        return content

    monkeypatch.setattr(sync_module, "render_index", broken_index)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match=failure):
        sync_module.synchronize(tmp_path, identity, paths=["."])
    issues = sync_module.check_documents(tmp_path, identity)[3]
    assert any(failure in issue for issue in issues)
    assert any("Needs synchronization" in issue for issue in issues)
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert source.read_bytes() == before[source]


@pytest.mark.parametrize("kind", ["S", "F"])
@pytest.mark.parametrize("failure", ["missing target", "missing anchor"])
def test_shifted_reference_diagnostics_merge_views_and_keep_all_line_numbers(
    sync_module: ModuleType, tmp_path: Path, kind: str, failure: str,
) -> None:
    """Metadata preparation shifts lines but cannot duplicate or lose a reference finding."""
    folder = "specs" if kind == "S" else "implementation-records"
    ownership = "designs: null\n" if kind == "F" else ""
    target = "../missing.md" if failure == "missing target" else "../manual.md#absent"
    source = write_doc(
        tmp_path, f"{folder}/{kind}_01_contract.md",
        f"---\nmodules: [runtime]\n{ownership}---\n\n# Contract\n\n"
        f"[First]({target})\n\n[Second]({target})\n",
    )
    write_doc(tmp_path, "manual.md", "# Available\n")
    identity = document_identity(sync_module, "writer")
    _, proposed = sync_module.planned_outputs(tmp_path, identity)
    disk_lines = [i for i, line in enumerate(source.read_text(encoding="utf-8").splitlines(), 1) if target in line]
    candidate_lines = [i for i, line in enumerate(proposed[source].splitlines(), 1) if target in line]
    assert disk_lines != candidate_lines
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    issues = sync_module.check_documents(tmp_path, identity)[3]
    matches = [issue for issue in issues if f": {failure} {target}" in issue]
    assert len(matches) == 1
    assert "disk lines " + ",".join(map(str, disk_lines)) in matches[0]
    assert "candidate lines " + ",".join(map(str, candidate_lines)) in matches[0]
    assert matches[0].startswith(f"{source}:{disk_lines[0]}:")
    with pytest.raises(ValueError) as error:
        sync_module.synchronize(tmp_path, identity, paths=["."])
    assert "candidate lines " + ",".join(map(str, candidate_lines)) in str(error.value)
    assert "disk lines" not in str(error.value)
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


def test_protection_preserves_opaque_history_and_never_writes(
    sync_module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unknown YAML, legacy IDs, raw dates and binary attachments remain byte-exact."""
    history = b"---\r\nid: F_01_old\r\ndesigns: null\r\nowner: old-author\r\ncreated: null\r\n---\r\n# History\r\n"
    record = tmp_path / "F_01_old.md"
    record.write_bytes(history)
    attachment = tmp_path / "attachment.bin"
    attachment.write_bytes(b"\x00\xff\xfe")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    original_open = Path.open

    def only_read(path: Path, mode: str = "r", *args, **kwargs):
        assert not any(flag in mode for flag in "wax+"), mode
        return original_open(path, mode, *args, **kwargs)

    with monkeypatch.context() as guard:
        guard.setattr(Path, "open", only_read)
        baseline = sync_module.capture_protection(tmp_path)
        assert sync_module.check_protection(baseline) == []
        assert baseline.files["F_01_old.md"] == history
        with pytest.raises(TypeError):
            baseline.files["F_01_old.md"] = b"tampered"
    assert before == {p.name: p.read_bytes() for p in tmp_path.iterdir()}


def test_protection_reports_additions_deletions_and_any_byte_change(
    sync_module: ModuleType, tmp_path: Path,
) -> None:
    write_doc(tmp_path, "keep.md", "unchanged")
    removed = write_doc(tmp_path, "removed.md", "old")
    changed = write_doc(tmp_path, "changed.md", "author: original\r\n")
    baseline = sync_module.capture_protection(tmp_path)
    removed.unlink()
    changed.write_bytes(b"author: replaced\n")
    write_doc(tmp_path, "new.md", "new")
    state = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert sync_module.check_protection(baseline) == [
        "Missing protected file: removed.md",
        "Unexpected file: new.md",
        "Unexpected content change: changed.md",
    ]
    assert state == {p.name: p.read_bytes() for p in tmp_path.iterdir()}


def test_protection_rename_and_two_links_preserve_all_other_history(
    sync_module: ModuleType, tmp_path: Path,
) -> None:
    old = write_doc(tmp_path, "old/F_01_record.md",
                    "---\nid: F_01_record\nauthor: original\ndesigns: [old_design]\n---\n"
                    "[A](old-a.md)\n[B](old-b.md)\n## Historical validation\nOriginal result.\n")
    baseline = sync_module.capture_protection(tmp_path, paths=["old"])
    original = old.read_bytes()
    target = tmp_path / "new/F_module_design_record.md"
    target.parent.mkdir()
    old.rename(target)
    target.write_bytes(original.replace(b"[A](old-a.md)", b"[A](new-a.md)")
                      .replace(b"[B](old-b.md)", b"[B](new-b.md)"))
    renames = {"old/F_01_record.md": "new/F_module_design_record.md"}
    edits = {"old/F_01_record.md": [
        (b"[A](old-a.md)", b"[A](new-a.md)"), (b"[B](old-b.md)", b"[B](new-b.md)"),
    ]}
    assert sync_module.check_protection(baseline, renames=renames, replacements=edits) == []
    target.write_bytes(target.read_bytes().replace(b"id: F_01_record", b"id: invented"))
    assert sync_module.check_protection(baseline, renames=renames, replacements=edits) == [
        "Unexpected content change: new/F_module_design_record.md",
    ]


def test_protection_selects_files_and_subtrees_without_claiming_other_paths(
    sync_module: ModuleType, tmp_path: Path,
) -> None:
    record = write_doc(tmp_path, "records/F_01_old.md", "original")
    ignored = write_doc(tmp_path, "INDEX.md", "old index")
    baseline = sync_module.capture_protection(tmp_path, paths=[Path("records")])
    ignored.write_text("new index", encoding="utf-8")
    assert sync_module.check_protection(baseline) == []
    write_doc(tmp_path, "records/extra.md", "unexpected")
    assert sync_module.check_protection(baseline) == ["Unexpected file: records/extra.md"]
    selected = sync_module.capture_protection(tmp_path, paths=["records/F_01_old.md"])
    write_doc(tmp_path, "records/extra.md", "changed outside selected file")
    assert sync_module.check_protection(selected) == []
    record.unlink()
    assert sync_module.check_protection(selected) == ["Missing protected file: records/F_01_old.md"]


def test_protection_case_only_rename_uses_actual_spelling(
    sync_module: ModuleType, tmp_path: Path,
) -> None:
    old = write_doc(tmp_path, "Original.md", "history")
    baseline = sync_module.capture_protection(tmp_path, paths=["Original.md"])
    old.rename(tmp_path / "original.md")
    assert sync_module.check_protection(baseline, renames={"Original.md": "original.md"}) == []


@pytest.mark.parametrize("paths", [[], [""], ["missing.md"], [".."], ["../outside"], ["/absolute"], [r"C:\outside"], "record.md"])
def test_protection_rejects_invalid_or_missing_scopes_without_writes(
    sync_module: ModuleType, tmp_path: Path, paths,
) -> None:
    record = write_doc(tmp_path, "record.md", "unchanged")
    with pytest.raises(ValueError):
        sync_module.capture_protection(tmp_path, paths=paths)
    assert record.read_text(encoding="utf-8") == "unchanged"


@pytest.mark.parametrize("renames", [
    {"a.md": "../outside.md"}, {"a.md": "/absolute.md"}, {"a.md": r"C:\outside.md"},
    {"missing.md": "new.md"}, {"a.md": "b.md"},
    {"a.md": "same.md", "b.md": "same.md"},
    {"a.md": "one.md", "./a.md": "two.md"}, [("a.md", "new.md")],
])
def test_protection_rejects_unsafe_unknown_or_colliding_renames(
    sync_module: ModuleType, tmp_path: Path, renames,
) -> None:
    write_doc(tmp_path, "a.md", "A")
    write_doc(tmp_path, "b.md", "B")
    baseline = sync_module.capture_protection(tmp_path)
    with pytest.raises(ValueError):
        sync_module.check_protection(baseline, renames=renames)
    assert sync_module.check_protection(baseline) == []


@pytest.mark.parametrize("pairs", [
    [(b"", b"x")], [(b"missing", b"x")], [(b"a", b"x")],
    [(b"ab", b"x"), (b"ba", b"y")], [("aba", b"x")], [(b"aba", "x")], ["aba"], None,
])
def test_protection_replacements_require_unique_nonoverlapping_original_bytes(
    sync_module: ModuleType, tmp_path: Path, pairs,
) -> None:
    record = write_doc(tmp_path, "record.md", "aba")
    baseline = sync_module.capture_protection(tmp_path)
    with pytest.raises(ValueError):
        sync_module.check_protection(baseline, replacements={"record.md": pairs})
    assert record.read_bytes() == b"aba"


def test_protection_edits_do_not_rescan_inserted_bytes(
    sync_module: ModuleType, tmp_path: Path,
) -> None:
    record = write_doc(tmp_path, "record.md", "A B")
    baseline = sync_module.capture_protection(tmp_path)
    record.write_bytes(b"B C")
    assert sync_module.check_protection(
        baseline, replacements={"record.md": [(b"A", b"B"), (b"B", b"C")]},
    ) == []


def test_protection_refuses_unknown_edit_sources_and_duplicate_aliases(
    sync_module: ModuleType, tmp_path: Path,
) -> None:
    write_doc(tmp_path, "record.md", "A")
    baseline = sync_module.capture_protection(tmp_path)
    for changes in ({"missing.md": []}, {"record.md": [], "./record.md": []}):
        with pytest.raises(ValueError):
            sync_module.check_protection(baseline, replacements=changes)
    assert sync_module.check_protection(baseline) == []


@pytest.mark.parametrize("directory", [False, True])
def test_protection_rejects_links_before_reading_external_content(
    sync_module: ModuleType, tmp_path: Path, directory: bool,
) -> None:
    write_doc(tmp_path, "record.md", "unchanged")
    baseline = sync_module.capture_protection(tmp_path)
    outside = tmp_path.with_name(tmp_path.name + "-outside")
    if directory:
        outside.mkdir()
        write_doc(outside, "external.md", "external")
    else:
        outside.write_bytes(b"external")
    link = tmp_path / "external-link"
    try:
        link.symlink_to(outside, target_is_directory=directory)
    except OSError as exc:
        pytest.skip(f"Symlinks unavailable: {exc}")
    with pytest.raises(ValueError, match="links"):
        sync_module.capture_protection(tmp_path)
    with pytest.raises(ValueError, match="links"):
        sync_module.check_protection(baseline)
    link.unlink()
    assert sync_module.check_protection(baseline) == []


def test_protection_does_not_silently_skip_unreadable_subtrees(
    sync_module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def denied(root, *, followlinks, onerror):
        onerror(PermissionError("unreadable protected tree"))
        yield  # Keep the os.walk iterator contract.

    with monkeypatch.context() as guard:
        guard.setattr(sync_module.os, "walk", denied)
        with pytest.raises(PermissionError, match="unreadable"):
            sync_module.capture_protection(tmp_path)
        with pytest.raises(PermissionError, match="unreadable"):
            sync_module._protection_inventory(tmp_path)


def test_protection_rejects_windows_junctions_without_following_them(
    sync_module: ModuleType, tmp_path: Path,
) -> None:
    if sync_module.os.name != "nt":
        pytest.skip("Windows junction behavior")
    import _winapi

    write_doc(tmp_path, "record.md", "history")
    baseline = sync_module.capture_protection(tmp_path)
    outside = tmp_path.with_name(tmp_path.name + "-junction-target")
    outside.mkdir()
    external = write_doc(outside, "external.md", "outside content")
    link = tmp_path / "junction"
    _winapi.CreateJunction(str(outside), str(link))
    try:
        with pytest.raises(ValueError, match="links"):
            sync_module.capture_protection(tmp_path)
        with pytest.raises(ValueError, match="link"):
            sync_module.capture_protection(link)
        with pytest.raises(ValueError, match="links"):
            sync_module.check_protection(baseline)
        selected = sync_module.capture_protection(tmp_path, paths=["record.md"])
        assert sync_module.check_protection(selected) == []
        with pytest.raises(ValueError, match="escapes"):
            sync_module.check_protection(selected, renames={"record.md": "junction/external.md"})
        assert external.read_text(encoding="utf-8") == "outside content"
    finally:
        link.rmdir()
    assert sync_module.check_protection(baseline) == []


@pytest.mark.parametrize("target_kind", ["file", "directory"])
def test_protection_rejects_preexisting_destinations_outside_selected_scope(
    sync_module: ModuleType, tmp_path: Path, target_kind: str,
) -> None:
    source = write_doc(tmp_path, "selected/a.md", "original A")
    target = tmp_path / "other/b.md"
    target.parent.mkdir()
    if target_kind == "file":
        target.write_bytes(b"original B")
    else:
        target.mkdir()
    baseline = sync_module.capture_protection(tmp_path, paths=["selected"])
    moves = {"selected/a.md": "other/b.md"}
    with pytest.raises(ValueError, match="target collision"):
        sync_module.check_protection(baseline, renames=moves)
    assert source.read_bytes() == b"original A"
    if target_kind == "directory":
        target.rmdir()
    target.write_bytes(source.read_bytes())
    source.unlink()
    # Detect the loss even after an incorrect external operation has overwritten B.
    state = {p.relative_to(tmp_path).as_posix(): p.read_bytes()
             for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="target collision"):
        sync_module.check_protection(baseline, renames=moves)
    assert state == {p.relative_to(tmp_path).as_posix(): p.read_bytes()
                     for p in tmp_path.rglob("*") if p.is_file()}


def test_protection_inventory_does_not_read_unselected_file_content(
    sync_module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = write_doc(tmp_path, "a.md", "A")
    outside = write_doc(tmp_path, "other/b.md", "B")
    original = Path.read_bytes

    def selected_only(path: Path):
        assert path != outside, "unselected bytes must not be read"
        return original(path)

    with monkeypatch.context() as guard:
        guard.setattr(Path, "read_bytes", selected_only)
        baseline = sync_module.capture_protection(tmp_path, paths=["a.md"])
        with pytest.raises(ValueError, match="target collision"):
            sync_module.check_protection(baseline, renames={"a.md": "other/b.md"})
        assert sync_module.check_protection(baseline) == []
    assert source.read_bytes() == b"A" and outside.read_bytes() == b"B"


def test_protection_rejects_replacing_an_unselected_file_with_a_parent_directory(
    sync_module: ModuleType, tmp_path: Path,
) -> None:
    source = write_doc(tmp_path, "a.md", "A")
    parent = write_doc(tmp_path, "parent", "original parent data")
    baseline = sync_module.capture_protection(tmp_path, paths=["a.md"])
    parent.unlink()
    parent.mkdir()
    source.rename(parent / "new.md")
    with pytest.raises(ValueError, match="parent collision"):
        sync_module.check_protection(baseline, renames={"a.md": "parent/new.md"})


def test_protection_accepts_fresh_destinations_under_existing_unselected_directories(
    sync_module: ModuleType, tmp_path: Path,
) -> None:
    source = write_doc(tmp_path, "a.md", "history")
    target = tmp_path / "other/new.md"
    target.parent.mkdir()
    baseline = sync_module.capture_protection(tmp_path, paths=["a.md"])
    source.rename(target)
    assert sync_module.check_protection(baseline, renames={"a.md": "other/new.md"}) == []


def test_protection_accepts_destinations_explicitly_vacated_by_the_same_plan(
    sync_module: ModuleType, tmp_path: Path,
) -> None:
    first = write_doc(tmp_path, "a.md", "first history")
    second = write_doc(tmp_path, "b.md", "second history")
    baseline = sync_module.capture_protection(tmp_path, paths=["a.md", "b.md"])
    second.rename(tmp_path / "c.md")
    first.rename(second)
    assert sync_module.check_protection(baseline, renames={"a.md": "b.md", "b.md": "c.md"}) == []
    assert second.read_bytes() == b"first history"
    assert (tmp_path / "c.md").read_bytes() == b"second history"


def test_protection_destination_collisions_follow_platform_case_rules(
    sync_module: ModuleType, tmp_path: Path,
) -> None:
    first = write_doc(tmp_path, "a.md", "A")
    second = write_doc(tmp_path, "b.md", "B")
    baseline = sync_module.capture_protection(tmp_path)
    moves = {"a.md": "target.md", "b.md": "TARGET.md"}
    if sync_module.os.name == "nt":
        with pytest.raises(ValueError, match="target collision"):
            sync_module.check_protection(baseline, renames=moves)
    else:
        first.rename(tmp_path / "target.md")
        second.rename(tmp_path / "TARGET.md")
        assert sync_module.check_protection(baseline, renames=moves) == []


def test_protection_older_snapshots_remain_readable_but_unknown_destinations_fail_closed(
    sync_module: ModuleType, tmp_path: Path,
) -> None:
    write_doc(tmp_path, "a.md", "old history")
    captured = sync_module.capture_protection(tmp_path)
    old = sync_module.ProtectionSnapshot(captured.root, captured.files, captured.paths)
    assert sync_module.check_protection(old) == []
    assert sync_module.check_protection(old, renames={"a.md": "a.md"}) == []
    with pytest.raises(ValueError, match="destination inventory"):
        sync_module.check_protection(old, renames={"a.md": "new.md"})


@pytest.mark.parametrize("content,old", [
    (b"aaa", b"aa"), (b"aaaaa", b"aaa"), (b"ababa", b"aba"), (b"\x00\x00\x00", b"\x00\x00"),
])
def test_protection_rejects_overlapping_occurrences_of_a_single_literal(
    sync_module: ModuleType, tmp_path: Path, content: bytes, old: bytes,
) -> None:
    record = tmp_path / "record.md"
    record.write_bytes(content)
    baseline = sync_module.capture_protection(tmp_path)
    edited = content.replace(old, b"X", 1)
    record.write_bytes(edited)
    with pytest.raises(ValueError, match="exactly once"):
        sync_module.check_protection(baseline, replacements={"record.md": [(old, b"X")]})
    assert record.read_bytes() == edited
    assert baseline.files["record.md"] == content


@pytest.mark.parametrize("fail_first", [False, True])
def test_validation_cache_reuses_reads_but_expires_after_each_operation(
    sync_module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_first: bool,
) -> None:
    """Nested preflights share reads; subsequent checks see edits even after an error."""
    lib = sync_module.lib_frontmatter
    source = write_doc(tmp_path, "source.md", "before")
    target = tmp_path / "later.md"
    calls = dict.fromkeys(("read_text", "resolve", "exists", "is_file"), 0)
    for name in calls:
        original = getattr(Path, name)

        def counted(path, *args, _name=name, _original=original, **kwargs):
            if str(path) == str(source if _name in ("read_text", "resolve") else target):
                calls[_name] += 1
            return _original(path, *args, **kwargs)

        monkeypatch.setattr(Path, name, counted)

    @lib.validation_operation
    def nested():
        return (lib.read_text(source), lib.resolve_path(source), lib.file_exists(target), lib.is_file(target))

    @lib.validation_operation
    def operation(fail=False):
        first = nested()
        assert nested() == first
        if fail:
            raise ValueError("preflight stopped")
        return first

    if fail_first:
        with pytest.raises(ValueError, match="preflight stopped"):
            operation(True)
    else:
        assert operation() == ("before", source, False, False)
    assert calls == dict.fromkeys(calls, 1)
    source.write_text("after!", encoding="utf-8")
    target.write_text("created", encoding="utf-8")
    assert operation() == ("after!", source, True, True)
    assert calls == dict.fromkeys(calls, 2)
    assert lib._VALIDATION_CACHE.get() is None


def test_validation_cache_yaml_keeps_aliases_without_sharing_mutable_metadata(
    sync_module: ModuleType, monkeypatch: pytest.MonkeyPatch,
) -> None:
    lib = sync_module.lib_frontmatter
    original = lib.yaml.load
    calls = []

    def counted(text, **kwargs):
        calls.append(text)
        return original(text, **kwargs)

    monkeypatch.setattr(lib.yaml, "load", counted)
    raw = "left: &same [original]\nright: *same\n"

    @lib.validation_operation
    def operation():
        first = lib.load_yaml(raw)
        first["left"].append("candidate-only")
        second = lib.load_yaml(raw)
        assert second == {"left": ["original"], "right": ["original"]}
        assert second["left"] is second["right"]
        assert lib.load_yaml(raw.replace("original", "changed"))["left"] == ["changed"]

    operation()
    assert len(calls) == 2
    operation()
    assert len(calls) == 4


def test_markdown_cache_shares_bodies_but_retains_candidate_lines_and_anchors(
    sync_module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A longer candidate header changes locations, while a changed body is reparsed."""
    lib = sync_module.lib_frontmatter
    body = "# Same\n\n[Link](target.md#same)\n"
    source = tmp_path / "record.md"
    parser = sync_module._markdown_parser()
    original = parser.parse
    calls = []

    def counted(text, env=None):
        calls.append(text)
        return original(text, env)

    monkeypatch.setattr(parser, "parse", counted)

    @lib.validation_operation
    def operation():
        disk = sync_module.Document(source, "---\nid: F_01\n---\n" + body, {}, body, "implementation-records")
        candidate = sync_module.Document(source, "---\nid: F_01\nauthor: writer\n---\n" + body, {}, body, disk.section)
        assert sync_module.markdown_body_references(disk, parser) == [(6, "target.md#same", True)]
        assert sync_module.markdown_body_references(candidate, parser) == [(7, "target.md#same", True)]
        assert sync_module.markdown_body_anchors(disk.text, parser) == {"same"}
        assert len(calls) == 1
        changed = candidate.text.replace("# Same", "# Changed")
        assert sync_module.markdown_body_anchors(changed, parser) == {"changed"}
        assert len(calls) == 2
        assert sync_module.markdown_body_anchors(disk.text, parser) == {"same"}

    operation()
    assert {p.name for p in tmp_path.iterdir()} == set()


@pytest.mark.parametrize("author", ["Public Writer", "@gitcode-writer", "GitHub: known-writer"])
def test_new_documents_and_indexes_record_creator_name_and_email(sync_module, tmp_path, author):
    doc = write_doc(tmp_path, "specs/S_20261108_1234_contract.md", "---\nmodules: [runtime]\nauthor: null\n---\n\n# Contract\n")
    sync_module.synchronize(tmp_path, document_identity(sync_module, author), doc)
    assert metadata(doc)["author"] == author
    for path in tmp_path.rglob("*.md"):
        assert metadata(path)["author_email"] == "writer@example.invalid"
    assert not sync_module.check_documents(tmp_path, document_identity(sync_module, author))[3]


@pytest.mark.parametrize("header", [
    "author: Original Writer\nauthor_email: original@example.invalid\n",
    "defaults: &defaults {author: Original Writer, author_email: original@example.invalid}\n<<: *defaults\n",
])
def test_existing_email_survives_check_and_sync(sync_module, tmp_path, header):
    doc = write_doc(tmp_path, "specs/S_01_contract.md", "---\nmodules: [runtime]\n" + header + "---\n\n# Contract\n\nOriginal technical evidence.\n")
    before = doc.read_bytes()
    assert sync_module.check_documents(tmp_path, document_identity(sync_module, "Editor"))[3]
    assert doc.read_bytes() == before
    sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"), paths=["."])
    assert metadata(doc)["author"] == "Original Writer"
    assert metadata(doc)["author_email"] == "original@example.invalid"
    assert "Original technical evidence." in doc.read_text(encoding="utf-8")
    if "&defaults" in header:
        assert "&defaults" in doc.read_text(encoding="utf-8")
        assert "<<: *defaults" in doc.read_text(encoding="utf-8")


def test_single_document_sync_keeps_unrelated_legacy_sources_and_indexes(sync_module, tmp_path):
    """A new contract does not clean a broken legacy bug or another type's index."""
    legacy = write_doc(tmp_path, "bugfix/B_01_old.md", "---\nauthor: Original\nauthor_email: old@example.invalid\ndesigns: null\n---\n\n# Legacy\n[old](missing.md)\n")
    bug_index = write_doc(tmp_path, "bugfix/INDEX.md", "# Existing bug index\n\nKeep pending drift.\n")
    design_index = write_doc(tmp_path, "designs/INDEX.md", "# Existing design index\n")
    history = write_doc(tmp_path, "history/original.md", "Opaque original evidence.\n")
    current = write_doc(tmp_path, "specs/S_01_current.md", "---\nauthor: null\nmodules: [runtime]\n---\n\n# Current\n")
    protected = {path: path.read_bytes() for path in (legacy, bug_index, design_index, history)}
    assert sync_module.synchronize(tmp_path, document_identity(sync_module, "Current"), current) == 1
    assert metadata(current)["author"] == "Current"
    assert metadata(current)["author_email"] == "writer@example.invalid"
    assert all(path.read_bytes() == original for path, original in protected.items())
    findings = sync_module.check_documents(tmp_path, document_identity(sync_module, "Current"))[3]
    assert any("missing target missing.md" in issue for issue in findings)
    assert any("Needs synchronization" in issue and str(legacy) in issue for issue in findings)
    assert any("Needs synchronization" in issue and str(bug_index) in issue for issue in findings)


def test_index_only_sync_never_migrates_legacy_authors(sync_module, tmp_path):
    legacy = write_doc(tmp_path, "specs/S_01_old.md", "---\nowner: '@original'\nowner_email: old@example.invalid\n---\n\n# Original\n[old](missing.md)\n")
    before = legacy.read_bytes()
    assert sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor")) == 0
    assert legacy.read_bytes() == before
    assert "@original" in (tmp_path / "specs/INDEX.md").read_text(encoding="utf-8")
    assert any("missing target" in issue for issue in sync_module.check_documents(tmp_path, document_identity(sync_module, "Editor"))[3])


def test_repeated_metadata_scopes_clean_only_selected_files(sync_module, tmp_path, monkeypatch):
    documents = [write_doc(tmp_path, f"specs/S_0{i}_old.md", "---\nauthor: Original\nauthor_email: old@example.invalid\n---\n\n# Original\n") for i in range(1, 4)]
    untouched = documents[2].read_bytes()
    monkeypatch.setattr(sync_module, "git_identity", lambda root: document_identity(sync_module, "Editor"))
    assert sync_module.main(["--root", str(tmp_path), "--scope", "specs/S_01_old.md", "--scope", "specs/S_02_old.md"]) == 0
    assert all(metadata(path)["author_email"] == "old@example.invalid" for path in documents[:2])
    assert documents[2].read_bytes() == untouched


def test_subtree_scope_does_not_adopt_or_clean_other_types(sync_module, tmp_path):
    selected = write_doc(tmp_path, "features/module/F_01_old.md", "---\nowner: '@feature-author'\nowner_email: old@example.invalid\ndesigns: null\n---\n\n# Feature\n")
    other = write_doc(tmp_path, "bugfix/B_01_old.md", "---\nauthor: Bug Author\nauthor_email: old@example.invalid\ndesigns: null\n---\n\n# Bug\n")
    before = other.read_bytes()
    assert sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"), paths=["features"]) == 1
    assert metadata(selected)["author"] == "@feature-author"
    assert "owner_email" not in metadata(selected)
    assert other.read_bytes() == before


@pytest.mark.parametrize("link", ["[bad](missing.md)", "[bad](#absent)"])
def test_selected_existing_reference_error_still_blocks_all_writes(sync_module, tmp_path, link):
    write_doc(tmp_path, "specs/S_01_old.md", "---\nauthor: Original\nauthor_email: old@example.invalid\n---\n\n# Contract\n" + link + "\n")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="missing target|missing anchor"):
        sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"), paths=["specs"])
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


def test_scoped_sync_rejects_new_breakage_in_an_unselected_consumer(sync_module, tmp_path):
    selected = write_doc(tmp_path, "specs/S_01_current.md", "---\nmodules: [runtime]\n---\n\n# Current\n")
    write_doc(tmp_path, "manual.md", "---\nmodules: [other]\n---\n\n# Manual\n[Runtime](INDEX.md#module-runtime)\n")
    identity = document_identity(sync_module, "Writer")
    sync_module.synchronize(tmp_path, identity, paths=["."])
    selected.write_text(selected.read_text(encoding="utf-8").replace("modules: [runtime]", "modules: [renamed]"), encoding="utf-8")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="missing anchor"):
        sync_module.synchronize(tmp_path, identity, paths=[selected.relative_to(tmp_path)])
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


def test_index_creation_cannot_disguise_a_changed_failure_as_a_baseline_issue(sync_module, tmp_path):
    current = write_doc(tmp_path, "specs/S_01_current.md", "---\nauthor: null\n---\n\n# Current\n")
    write_doc(tmp_path, "manual.md", "# Manual\n[Unresolved](INDEX.md#absent)\n")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="missing anchor"):
        sync_module.synchronize(tmp_path, document_identity(sync_module, "Writer"), current)
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


@pytest.mark.parametrize("scope", ["../outside", "/outside", "missing.md", "history/original.md", "INDEX.md", "empty"])
def test_metadata_scopes_fail_closed_without_writes(sync_module, tmp_path, scope):
    write_doc(tmp_path, "specs/S_01_current.md", "# Contract\n")
    write_doc(tmp_path, "history/original.md", "Original evidence\n")
    write_doc(tmp_path, "INDEX.md", "Existing index\n")
    (tmp_path / "empty").mkdir()
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(ValueError):
        sync_module.synchronize(tmp_path, document_identity(sync_module, "Writer"), paths=[scope])
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


def test_author_adoption_requires_explicit_scope_and_check_rejects_write_options(sync_module, tmp_path, monkeypatch):
    write_doc(tmp_path, "specs/S_01_current.md", "# Contract\n")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    monkeypatch.setattr(sync_module, "git_identity", lambda root: document_identity(sync_module, "Writer"))
    assert sync_module.main(["--root", str(tmp_path), "--adopt-legacy-author"]) == 2
    with pytest.raises(SystemExit) as exc:
        sync_module.main(["--root", str(tmp_path), "--check", "--scope", "specs"])
    assert exc.value.code == 2
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


def test_standalone_design_index_tolerates_only_unrelated_baseline_errors(sync_module, tmp_path, monkeypatch):
    design = write_doc(tmp_path, "designs/proposals/D-20261108-1234-current/design.md", "---\nid: D-20261108-1234-current\ntitle: Current\nstatus: draft\nmodules: [runtime]\n---\n\n# Current\n")
    legacy = write_doc(tmp_path, "bugfix/B_01_old.md", "---\nauthor_email: old@example.invalid\n---\n\n# Old\n[bad](missing.md)\n")
    originals = {p: p.read_bytes() for p in (design, legacy)}
    generator = importlib.import_module("generate_index")
    monkeypatch.setattr(generator, "git_identity", lambda _: document_identity(sync_module, "Index creator"))
    assert generator.main(["--root", str(tmp_path / "designs")]) == 0
    assert all(p.read_bytes() == value for p, value in originals.items())
    assert not (tmp_path / "INDEX.md").exists()
    index = tmp_path / "designs/INDEX.md"
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    render = generator.render_design_index
    monkeypatch.setattr(generator, "render_design_index", lambda *args: render(*args) + "\n[bad](missing-generated.md)\n")
    assert generator.main(["--root", str(tmp_path / "designs")]) == 2
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert metadata(index)["author_email"] == "writer@example.invalid"


def test_scoped_and_index_only_operations_preserve_unselected_sources(sync_module, tmp_path, monkeypatch):
    """Exercise real sync operations without making unrelated repository content a UT prerequisite."""
    root = tmp_path / "repo/.agents/agent-docs"
    write_doc(
        root, "designs/proposals/SDD-0001-checkpoint/design.md",
        "---\nid: SDD-0001\ntitle: Checkpoint\nslug: checkpoint\nstatus: draft\nstage: proposals\n"
        "modules: [runtime]\n---\n\n# Checkpoint\n\n[Record](../../../feature-impl/F_20261221_1200_checkpoint.md)\n",
    )
    write_doc(
        root, "feature-impl/F_20261221_1200_checkpoint.md",
        "---\nid: F_20261221_1200_checkpoint\ntype: F\nauthor: Original\nmodules: [runtime]\n"
        "designs: [SDD-0001]\n---\n\n# Record\n\n[Design](../designs/proposals/SDD-0001-checkpoint/design.md)\n",
    )
    write_doc(root, "bugfix/B_01_previous.md", "---\nauthor: Previous\nmodules: [runtime]\n---\n\n# Previous\n")
    pending = write_doc(root, "specs/S_01_pending-regression.md", "# Pending regression\n[Old](missing-regression.md)\n")
    current = write_doc(
        root, "specs/S_01_scope-regression.md",
        "---\nauthor: null\nmodules: [regression-fixture]\n---\n\n# Scoped regression\n",
    )
    identity = document_identity(sync_module, "Regression fixture")
    monkeypatch.setattr(sync_module, "git_identity", lambda _: identity)
    before = {p: p.read_bytes() for p in root.rglob("*.md")}
    assert sync_module.main(["--root", str(root), "--document", str(current)]) == 0
    assert metadata(current)["author"] == identity.name
    assert metadata(current)["author_email"] == identity.email
    assert all(p.read_bytes() == content for p, content in before.items() if p != current)
    assert current.name in (root / "specs/INDEX.md").read_text(encoding="utf-8")
    assert not (root / "designs/INDEX.md").exists()

    sources = {p: p.read_bytes() for p in before}
    assert sync_module.main(["--root", str(root)]) == 0
    assert all(p.read_bytes() == content for p, content in sources.items())
    assert (root / "feature-impl/INDEX.md").is_file()
    generator = importlib.import_module("generate_index")
    assert generator.main(["--root", str(root / "designs")]) == 0
    assert all(p.read_bytes() == content for p, content in sources.items())
    findings = sync_module.check_documents(root, identity)[3]
    assert any("Needs synchronization" in item and pending.name in item for item in findings)
    assert any("missing target" in item and "missing-regression.md" in item for item in findings)


def test_unlocated_preflight_errors_cannot_be_ignored_as_unrelated_history(sync_module, tmp_path, monkeypatch):
    source = write_doc(tmp_path, "specs/S_01_current.md", "---\nauthor: null\n---\n\n# Current\n")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    monkeypatch.setattr(sync_module, "reference_findings", lambda *args, **kwargs: (0, 0, ["Unlocated preflight failure"]))
    with pytest.raises(ValueError, match="Unlocated preflight failure"):
        sync_module.synchronize(tmp_path, document_identity(sync_module, "Writer"), source)
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


@pytest.mark.parametrize("attribution", [
    '"author_email": "original, # address@example.invalid" # retained comment\n',
    "'owner-email': 'original@example.invalid' # retained comment\n",
    'Author-Email: >-\n  original@example.invalid\n  second@example.invalid\n# retained comment\n',
    'details:\n  author_email: original@example.invalid\n  keep: [one, two] # retained comment\n',
    'details: {author_email: "original, # address@example.invalid", keep: [one, two]} # retained comment\n',
    'details: {keep: [one, two], owner_email: original@example.invalid} # retained comment\n',
    'details: {author_email: original@example.invalid, owner_email: other@example.invalid,} # retained comment\n',
    'details:\n  - author: Contributor\n    author_email: original@example.invalid\n    keep: unchanged # retained comment\n',
    'defaults: &defaults {author: Original, author_email: original@example.invalid}\n<<: *defaults\ncopy: *defaults # retained comment\n',
    'author_email: original@example.invalid\nliteral: "{author_email: literal evidence, keep: evidence}" # retained comment\n',
    'defaults: &defaults {keep: one, second: two}\ndetails: {copy: *defaults, author_email: original@example.invalid} # retained comment\n',
])
def test_yaml_attribution_update_preserves_unrelated_values_comments_and_body(sync_module, tmp_path, attribution):
    doc = write_doc(tmp_path, "specs/S_01_original.md", "---\nauthor: Original\nmodules: [runtime]\n" + attribution + 'audit: |\n  author_email: literal evidence\n  owner_email: literal evidence\n---\n\n# Contract\n\nOriginal body.\n')
    identity = document_identity(sync_module, "Editor")
    original = doc.read_text(encoding="utf-8")
    original_consumer = metadata(doc)
    before = sync_module.read_document(doc, tmp_path)
    expected = sync_module.prepare_metadata(before, identity, None, False)
    expected_body = before.body
    sync_module.synchronize(tmp_path, identity, paths=["specs"])
    result = doc.read_text(encoding="utf-8")
    assert sync_module.read_document(doc, tmp_path).metadata == expected
    assert attribution in result
    assert metadata(doc)["audit"] == original_consumer["audit"]
    assert sync_module.read_document(doc, tmp_path).body == expected_body
    assert '# retained comment' in result
    assert 'audit: |\n  author_email: literal evidence\n  owner_email: literal evidence\n' in result
    if "copy: *defaults" in original:
        data = metadata(doc)
        if "\ncopy: *defaults" in original:
            assert data["copy"] is data["defaults"]
            assert "<<: *defaults" in result
        else:
            assert data["details"]["copy"] is data["defaults"]
        assert "&defaults" in result
    stable = doc.read_bytes()
    sync_module.synchronize(tmp_path, identity, paths=["specs"])
    assert doc.read_bytes() == stable


def test_yaml_quoted_owner_and_commented_null_author_keep_source_spelling(sync_module, tmp_path):
    owner = write_doc(tmp_path, "specs/S_01_owner.md", '---\n"owner": "@original" # owner comment\nmodules: [runtime]\n---\n\n# Owner\n')
    current = write_doc(tmp_path, "specs/S_02_current.md", '---\n"author": null # author comment\nmodules: [runtime]\n---\n\n# Current\n')
    sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"), current, paths=["specs"])
    assert metadata(owner)["author"] == "@original"
    assert '# owner comment' in owner.read_text(encoding="utf-8")
    assert '"author": Editor # author comment' in current.read_text(encoding="utf-8")


@pytest.mark.parametrize("header", [
    'author: Original\nowner_email: [original@example.invalid]\n',
    'author: Original\nowner_email: {address: original@example.invalid}\n',
    'author: Original\naddress: &address original@example.invalid\nowner_email: *address\n',
    'author: Original\nowner_email: &address original@example.invalid\ncontact: *address\n',
    'author: Original\n? owner_email\n: original@example.invalid\n',
    '{author: Original, modules: [runtime], owner_email: original@example.invalid}\n',
    'author: Original\ncycle: &cycle {self: *cycle}\nowner_email: original@example.invalid\n',
])
def test_ambiguous_yaml_attribution_stops_before_any_file_write(sync_module, tmp_path, header):
    source = write_doc(tmp_path, "specs/S_01_ambiguous.md", "---\n" + header + "---\n\n# Ambiguous\n")
    write_doc(tmp_path, "specs/S_02_pending.md", "---\nauthor: null\n---\n\n# Pending\n")
    write_doc(tmp_path, "INDEX.md", "# Stale index\n")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="cannot safely|legacy owner_email"):
        sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"), paths=["specs"])
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert source.is_file()


@pytest.mark.parametrize("operation", ["document", "scope", "indexes", "design-index"])
def test_agents_scan_does_not_promote_unselected_skill_errors(sync_module, tmp_path, monkeypatch, operation):
    repo = tmp_path / "repo"
    root = repo / ".agents/agent-docs"
    source = write_doc(root, "specs/S_01_current.md", "---\nmodules: [runtime]\nauthor: Original\nauthor_email: original@example.invalid\n---\n\n# Current\n")
    skill = write_doc(repo, ".agents/skills/example/SKILL.md", "# Skill\n[Old](missing.md)\n[Anchor](#missing)\n")
    entry = write_doc(repo, "AGENTS.md", "# Guide\n[Old](missing-guide.md)\n")
    unrelated = write_doc(root, "bugfix/B_01_old.md", "---\nauthor: Original\nauthor_email: original@example.invalid\ndesigns: null\n---\n\n# Old\n[Old](missing-bug.md)\n")
    bug_index = write_doc(root, "bugfix/INDEX.md", "# Pending bug index\n")
    if operation == "design-index":
        write_doc(root, "designs/proposals/D-20261108-1234-current/design.md", "---\nid: D-20261108-1234-current\nstatus: draft\ntitle: Current\nmodules: [runtime]\n---\n\n# Design\n")
    protected = {p: p.read_bytes() for p in (skill, entry, unrelated, bug_index)}
    monkeypatch.setattr(sync_module, "git_identity", lambda _: document_identity(sync_module, "Editor"))
    if operation == "design-index":
        monkeypatch.setattr(sync_module.generate_index, "git_identity", sync_module.git_identity)
        assert importlib.import_module("generate_index").main(["--root", str(root / "designs")]) == 0
    else:
        args = ["--root", str(root)]
        args += ["--document", str(source)] if operation == "document" else ["--scope", "specs"] if operation == "scope" else []
        assert sync_module.main(args) == 0
    for p, raw in protected.items():
        if operation != "indexes" or p != bug_index:
            assert p.read_bytes() == raw
    issues = sync_module.check_documents(root, document_identity(sync_module, "Editor"))[3]
    assert any("missing.md" in issue and str(skill) in issue for issue in issues)
    assert any("missing anchor #missing" in issue for issue in issues)
    assert any("missing-guide.md" in issue for issue in issues)


@pytest.mark.parametrize("selected", [False, True])
def test_changed_generated_output_errors_are_not_treated_as_unrelated_history(sync_module, tmp_path, monkeypatch, selected):
    source = write_doc(tmp_path, "specs/S_01_current.md", "---\nmodules: [runtime]\n---\n\n# Current\n")
    index = write_doc(tmp_path, "specs/INDEX.md", "# Old\n[Bad](missing-index-target.md)\n")
    write_doc(tmp_path, "manual.md", "# Manual\n[Old](missing-manual-target.md)\n")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    render = sync_module.render_index
    monkeypatch.setattr(sync_module, "render_index", lambda path, *args: render(path, *args) + ("\n[Bad](missing-index-target.md)\n" if path == index else ""))
    with pytest.raises(ValueError, match="missing-index-target"):
        sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"), source if selected else None)
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


@pytest.mark.parametrize("index_only", [False, True])
def test_unselected_complex_attribution_does_not_block_an_unrelated_operation(sync_module, tmp_path, index_only):
    old = write_doc(tmp_path, "bugfix/B_01_old.md", "---\nauthor: Original\nauthor_email: {address: original@example.invalid}\ndesigns: null\n---\n\n# Old\n[Old](missing.md)\n")
    current = write_doc(tmp_path, "specs/S_01_current.md", "---\nauthor: null\n---\n\n# Current\n")
    original = old.read_bytes()
    assert sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"), None if index_only else current) == (0 if index_only else 1)
    assert old.read_bytes() == original
    assert metadata(old)["author_email"] == {"address": "original@example.invalid"}


@pytest.mark.parametrize("consumer_path, target", [
    (".agents/skills/example/SKILL.md", "../../agent-docs/INDEX.md#module-runtime"),
    ("AGENTS.md", ".agents/agent-docs/INDEX.md#module-runtime"),
])
def test_new_generated_anchor_breakage_in_a_skill_or_entrypoint_blocks_all_writes(sync_module, tmp_path, consumer_path, target):
    repo = tmp_path / "repo"
    root = repo / ".agents/agent-docs"
    source = write_doc(root, "specs/S_01_current.md", "---\nauthor: Original\nauthor_email: original@example.invalid\nmodules: [runtime]\n---\n\n# Current\n")
    consumer = write_doc(repo, consumer_path, "# Consumer\n[Current](" + target + ")\n[Old](missing-consumer.md)\n")
    identity = document_identity(sync_module, "Editor")
    sync_module.synchronize(root, identity, source)
    source.write_text(source.read_text(encoding="utf-8").replace("modules: [runtime]", "modules: [renamed]"), encoding="utf-8")
    before = {p: p.read_bytes() for p in repo.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="missing anchor.*module-runtime") as error:
        sync_module.synchronize(root, identity, source)
    assert str(consumer) in str(error.value)
    assert before == {p: p.read_bytes() for p in repo.rglob("*") if p.is_file()}


@pytest.mark.parametrize("header", ["\n", "# Original comment\n"])
def test_empty_or_comment_only_yaml_header_retains_body_and_comment(sync_module, tmp_path, header):
    current = write_doc(tmp_path, "specs/S_01_current.md", "---\n" + header + "---\n\n# Current\n")
    body = sync_module.read_document(current, tmp_path).body
    sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"), current)
    assert metadata(current)["author"] == "Editor"
    assert sync_module.read_document(current, tmp_path).body == body
    if "# Original comment" in header:
        assert "# Original comment" in current.read_text(encoding="utf-8")


def test_attribution_update_preserves_inline_historical_comments(sync_module, tmp_path):
    current = write_doc(tmp_path, "specs/S_01_current.md", "---\nauthor: null # original creator unconfirmed\nauthor_email: writer@example.invalid # attribution source unconfirmed\nmodules: [runtime]\n---\n\n# Current\n")
    sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"), current)
    assert metadata(current)["author"] == "Editor"
    assert metadata(current)["author_email"] == "writer@example.invalid"
    text = current.read_text(encoding="utf-8")
    assert "author: Editor # original creator unconfirmed" in text
    assert "# attribution source unconfirmed" in text


def test_document_identity_reads_effective_name_and_email(sync_module, tmp_path, monkeypatch):
    from types import SimpleNamespace
    identity_module = importlib.import_module("document_identity")
    calls = []
    values = {"user.name": "@document-writer", "user.email": "writer@example.invalid"}
    def configured_identity(command, **kwargs):
        calls.append(command[-1])
        return SimpleNamespace(returncode=0, stdout=values[command[-1]] + "\n")
    monkeypatch.setattr(identity_module.subprocess, "run", configured_identity)
    identity = identity_module.git_identity(tmp_path)
    assert identity.name == "@document-writer"
    assert identity.email == "writer@example.invalid"
    assert calls == ["user.name", "user.email"]


@pytest.mark.parametrize("missing", ["user.name", "user.email"])
def test_missing_creator_git_identity_fails_without_writing_config(sync_module, tmp_path, monkeypatch, missing):
    from types import SimpleNamespace
    module = importlib.import_module("document_identity")
    def configured_identity(command, **kwargs):
        assert command[:4] == ["git", "-C", str(tmp_path), "config"]
        assert command[4] == "--get"
        value = "" if command[-1] == missing else "writer@example.invalid" if command[-1] == "user.email" else "Writer"
        return SimpleNamespace(returncode=0 if value else 1, stdout=value)
    monkeypatch.setattr(module.subprocess, "run", configured_identity)
    with pytest.raises(ValueError, match=missing):
        module.git_identity(tmp_path)
    assert not list(tmp_path.iterdir())


def test_historical_missing_email_is_not_filled_from_the_editor(sync_module, tmp_path):
    doc = write_doc(tmp_path, "specs/S_01_original.md", "---\nauthor: Original\nmodules: [runtime]\n---\n\n# Original\n")
    sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"), paths=["."])
    assert metadata(doc)["author"] == "Original"
    assert metadata(doc).get("author_email") is None


def test_legacy_owner_email_moves_with_its_original_author_and_comment(sync_module, tmp_path):
    doc = write_doc(tmp_path, "specs/S_01_original.md", "---\nowner: '@original' # original owner\nowner_email: original@example.invalid # original mailbox\nmodules: [runtime]\n---\n\n# Original\n")
    sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"), paths=["."])
    fields = metadata(doc)
    assert fields["author"] == "@original" and fields["author_email"] == "original@example.invalid"
    assert "owner" not in fields and "owner_email" not in fields
    assert "# original mailbox" in doc.read_text(encoding="utf-8")


def test_email_conflict_prevents_partial_writes(sync_module, tmp_path):
    write_doc(tmp_path, "specs/S_01_conflict.md", "---\nowner: Original\nowner_email: original@example.invalid\nauthor_email: other@example.invalid\nmodules: [runtime]\n---\n\n# Conflict\n")
    write_doc(tmp_path, "specs/S_02_pending.md", "---\nmodules: [runtime]\n---\n\n# Pending\n")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="conflicts"):
        sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"), paths=["."])
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


@pytest.mark.parametrize("email", [None, "", "invalid", 42, "writer@example.invalid"])
def test_strict_email_check_targets_only_the_selected_design(sync_module, tmp_path, email):
    validator = importlib.import_module("validate_frontmatter")
    header = yaml.safe_dump({"author": "Writer", "author_email": email})
    path = write_doc(tmp_path, "proposals/D-20261026-1200-topic/design.md", f"---\n{header}---\n\n# Topic\n")
    write_doc(tmp_path, "proposals/D-20261026-1201-old/design.md", "---\nauthor: Original\n---\n\n# Old\n")
    _, findings = validator.run(tmp_path, None, document=path)
    errors = [item for item in findings if item.code in ("missing-author-email", "author-email-format")]
    assert len(errors) == (0 if email == "writer@example.invalid" else 1)


def test_declared_mailbox_conflict_stops_creation(sync_module, tmp_path):
    doc = write_doc(tmp_path, "specs/S_01_current.md", "---\nauthor: null\nauthor_email: old@example.invalid\n---\n# Current\n")
    before = doc.read_bytes()
    with pytest.raises(ValueError, match="conflicts"):
        sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"), doc)
    assert doc.read_bytes() == before
    assert not list(tmp_path.rglob("INDEX.md"))


def test_existing_index_keeps_unknown_email_and_comments(sync_module, tmp_path):
    index = write_doc(tmp_path, "specs/INDEX.md", "---\ntitle: Old title\nauthor: Original # historical\ngenerated: true\n---\n")
    sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"))
    assert metadata(index)["author"] == "Original"
    assert "author_email" not in metadata(index)
    assert "# historical" in index.read_text(encoding="utf-8")


@pytest.mark.parametrize("email", ["", "missing-domain@", "two@@hosts", "two words@example.invalid", "a..b@example.invalid", "x@-bad.example"])
def test_invalid_creator_email_prevents_all_writes(sync_module, tmp_path, email):
    doc = write_doc(tmp_path, "specs/S_01_current.md", "# Current\n")
    before = doc.read_bytes()
    with pytest.raises(ValueError, match="user.email"):
        sync_module.synchronize(tmp_path, sync_module.GitIdentity("Writer", email), doc)
    assert doc.read_bytes() == before
    assert not list(tmp_path.rglob("INDEX.md"))


def test_scoped_sync_skips_conflicting_unselected_index(sync_module, tmp_path):
    index = write_doc(tmp_path, "bugfix/INDEX.md",
                      "---\nowner_email: old@example.invalid\nauthor_email: other@example.invalid\n---\n# Old\n")
    original = index.read_bytes()
    doc = write_doc(tmp_path, "specs/S_01_current.md", "# Current\n")
    identity = document_identity(sync_module, "Writer")
    sync_module.synchronize(tmp_path, identity, doc)
    assert index.read_bytes() == original
    with pytest.raises(ValueError, match="conflicts"):
        sync_module.synchronize(tmp_path, identity)


def test_refresh_existing_indexes_without_creator_config(sync_module, tmp_path, monkeypatch):
    sync_module.synchronize(tmp_path, document_identity(sync_module, "Writer"))
    before = {path: path.read_bytes() for path in tmp_path.rglob("INDEX.md")}
    monkeypatch.setattr(sync_module, "git_identity", lambda _: pytest.fail("unexpected Git identity lookup"))
    assert sync_module.main(["--root", str(tmp_path)]) == 0
    assert before == {path: path.read_bytes() for path in tmp_path.rglob("INDEX.md")}


@pytest.mark.parametrize("section", ["designs", "features", "bugfix", "specs"])
def test_unresolved_template_blocks_scoped_write_and_is_reported_by_check(sync_module, tmp_path, section):
    path = "designs/proposals/D-20261026-1200-topic/design.md" if section == "designs" else f"{section}/new.md"
    doc = write_doc(tmp_path, path, "---\nauthor: null\nauthor_email: null\ndesigns: []\ndesign_note: Independent\n---\n# New\n")
    other = write_doc(tmp_path, "guide.md", "# Pending\n")
    before = {p: p.read_bytes() for p in (doc, other)}
    identity = document_identity(sync_module, "Writer")
    with pytest.raises(ValueError, match="unresolved author.*--document"):
        sync_module.synchronize(tmp_path, identity, paths=["."])
    findings = sync_module.check_documents(tmp_path, None)[3]
    assert any(str(doc) in issue and "unresolved author" in issue for issue in findings)
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*.md")}
    sync_module.synchronize(tmp_path, identity, doc)
    assert metadata(doc)["author_email"] == identity.email


@pytest.mark.parametrize("header", ["author: Original", "author: null\nauthor_note: Imported history"])
def test_selected_history_keeps_unknown_mailbox(sync_module, tmp_path, header):
    doc = write_doc(tmp_path, "specs/old.md", f"---\n{header}\n---\n# Old\n")
    sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"), doc)
    assert metadata(doc).get("author_email") is None
    assert header in doc.read_text(encoding="utf-8")


@pytest.mark.parametrize("empty", ['""', '"  "', "null"])
def test_owner_migration_preserves_note_and_removes_empty_lines(sync_module, tmp_path, empty):
    doc = write_doc(tmp_path, "guide.md",
                    f"---\ntitle: Guide\nowner: Original\nowner_email: {empty}\nauthor_note: Verified source\n---\n# Guide\n")
    identity = document_identity(sync_module, "Editor")
    sync_module.synchronize(tmp_path, identity, paths=["guide.md"])
    assert metadata(doc) == {"title": "Guide", "author": "Original", "author_note": "Verified source"}
    assert "title: Guide\nauthor_note: Verified source" in doc.read_text(encoding="utf-8")
    before = doc.read_bytes()
    sync_module.synchronize(tmp_path, identity, paths=["guide.md"])
    assert doc.read_bytes() == before


def test_flow_index_rebuild_preserves_attribution_and_extra_fields(sync_module, tmp_path):
    index = write_doc(tmp_path, "INDEX.md",
                      "---\n{title: Old, owner: Original, owner_email: first@example.invalid, version: 3}\n---\n# Old\n")
    identity = document_identity(sync_module, "Editor")
    sync_module.synchronize(tmp_path, identity)
    assert metadata(index)["author"] == "Original"
    assert metadata(index)["author_email"] == "first@example.invalid"
    assert metadata(index)["version"] == 3
    before = index.read_bytes()
    sync_module.synchronize(tmp_path, identity)
    assert index.read_bytes() == before


@pytest.mark.parametrize("header", ["---\n- invalid\n---", "---\nauthor: A\nauthor: B\n---",
                                     "---\nauthor: Original", "---\n{title: Old} # evidence\n---"])
def test_unsafe_index_reports_repair_path_before_writing(sync_module, tmp_path, header):
    index = write_doc(tmp_path, "INDEX.md", header + "\n# Old\n")
    before = index.read_bytes()
    with pytest.raises(ValueError, match=r"(?s)INDEX.md: cannot refresh index safely.*repair the header") as error:
        sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"))
    assert str(index) in str(error.value)
    assert before == index.read_bytes()
    assert list(tmp_path.rglob("*.md")) == [index]


@pytest.mark.parametrize("email", ["writer@localhost", "作者@example.invalid"])
def test_creator_requires_ascii_local_part_and_dotted_domain(sync_module, email):
    with pytest.raises(ValueError, match="user.email"):
        sync_module.author_fields(sync_module.GitIdentity("Writer", email))


def test_scoped_template_creation_and_check_preserve_history(sync_module, tmp_path, monkeypatch):
    header = "---\nauthor: null\nauthor_email: null\nauthor_pending: true\ndesigns: []\ndesign_note: Independent\n---\n# New\n"
    new = [write_doc(tmp_path, f"{section}/new.md", header) for section in ("features", "bugfix", "specs")]
    old = write_doc(tmp_path, "specs/old.md", "---\nauthor: Original\n---\n# Old\n")
    before = {path: path.read_bytes() for path in tmp_path.rglob("*.md")}
    monkeypatch.setattr(sync_module, "git_identity", lambda _: pytest.fail("read-only Git lookup"))
    assert sync_module.main(["--root", str(tmp_path), "--check"]) == 1
    assert before == {path: path.read_bytes() for path in tmp_path.rglob("*.md")}
    identity = document_identity(sync_module, "Creator")
    sync_module.synchronize(tmp_path, identity, paths=["."])
    for doc in new:
        fields = metadata(doc)
        assert fields["author"] == identity.name and fields["author_email"] == identity.email
        assert "author_pending" not in fields
    assert metadata(old)["author"] == "Original" and "author_email" not in metadata(old)
    assert not sync_module.check_documents(tmp_path, None)[3]


@pytest.mark.parametrize("email", ["null", "invalid", "other@localhost"])
def test_pending_named_creator_requires_own_mailbox(sync_module, tmp_path, email):
    doc = write_doc(tmp_path, "specs/new.md",
                    f"---\nauthor: Original\nauthor_email: {email}\nauthor_pending: true\n---\n# New\n")
    before = doc.read_bytes()
    with pytest.raises(ValueError, match="author_email"):
        sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"), paths=["."])
    assert doc.read_bytes() == before and not list(tmp_path.rglob("INDEX.md"))


def test_named_template_preserves_declared_creator_without_git_lookup(sync_module, tmp_path):
    doc = write_doc(tmp_path, "specs/new.md",
                    "---\nauthor: Original\nauthor_email: first@example.invalid\nauthor_pending: true\nmodules: []\n---\n# New\n")
    sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"))
    sync_module.synchronize(tmp_path, lambda: pytest.fail("unexpected Git lookup"), paths=["specs"])
    assert metadata(doc)["author"] == "Original"
    assert metadata(doc)["author_email"] == "first@example.invalid"
    assert "author_pending" not in metadata(doc)


def test_design_validation_reports_pending_creator(sync_module, tmp_path):
    validator = importlib.import_module("validate_frontmatter")
    doc = write_doc(tmp_path, "proposals/D-20261026-1200-topic/design.md",
                    "---\nauthor: Original\nauthor_email: first@example.invalid\nauthor_pending: true\n---\n# New\n")
    _, findings = validator.run(tmp_path, None, document=doc)
    assert any(item.code == "pending-author" for item in findings)


def test_terminal_legacy_fields_leave_no_blank_line(sync_module, tmp_path):
    doc = write_doc(tmp_path, "guide.md", "---\ntitle: Guide\nowner: Original\nowner_email: old@example.invalid\n---\n# Guide\n")
    sync_module.synchronize(tmp_path, document_identity(sync_module, "Editor"), paths=["guide.md"])
    assert "title: Guide\n---\n# Guide" in doc.read_text(encoding="utf-8")


@pytest.mark.parametrize("name", [
    "P_20261223_1030_local-record",
    "module/P_20261223_1030_local-record",
    "P_20261223_2185_invalid-time",
    "P_20261223_missing-minute",
    "P_20261223_1030_wrong-id",
])
def test_new_development_plans_template_path(sync_module, tmp_path, name):
    """Check the new layout without imposing new precision on existing records."""
    identifier = Path(name).name if not name.endswith("wrong-id") else "other"
    fields = {"id": identifier, "type": "P", "author_pending": True, "modules": []}
    content = "---\n" + yaml.safe_dump(fields) + "---\n# Record\n"
    path = write_doc(tmp_path, "development-plans/" + name + ".md", content)
    doc = sync_module.read_document(path, tmp_path)
    if name == "P_20261223_1030_local-record":
        assert sync_module.prepare_metadata(doc, None, None, False, preview=True)["id"] == identifier
    else:
        with pytest.raises(ValueError):
            sync_module.prepare_metadata(doc, None, None, False, preview=True)


def test_development_plans_historic_precision(sync_module, tmp_path):
    path = write_doc(tmp_path, "development-plans/P_historical.md", "---\nid: old\ntype: P\n---\n# History\n")
    doc = sync_module.read_document(path, tmp_path)
    assert sync_module.prepare_metadata(doc, None, None, False, preview=True)["id"] == "old"


@pytest.mark.parametrize("folder, kind", [
    ("development-plans", None),
    ("development-plans", "D"),
    ("development-plans/development-plans", "P"),
])
def test_new_plan_template_layout_and_type(sync_module, tmp_path, folder, kind):
    identifier = "P_20261231_1148_local-example"
    fields = {"id": identifier, "author_pending": True}
    if kind:
        fields["type"] = kind
    path = write_doc(tmp_path, f"{folder}/{identifier}.md", "---\n" + yaml.safe_dump(fields) + "---\n# Plan\n")
    identity = document_identity(sync_module, "Editor")
    if kind is None:
        sync_module.synchronize(tmp_path, identity, paths=[path.relative_to(tmp_path).as_posix()])
        assert sync_module.read_document(path, tmp_path).metadata["type"] == "P"
    else:
        before = path.read_bytes()
        with pytest.raises(ValueError, match="development-plans"):
            sync_module.synchronize(tmp_path, identity, paths=[path.relative_to(tmp_path).as_posix()])
        assert path.read_bytes() == before

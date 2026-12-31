#!/usr/bin/env python3
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Maintain document metadata and regenerate navigation from frontmatter."""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from html.parser import HTMLParser
import html
import stat
from types import MappingProxyType
from typing import TYPE_CHECKING
import unicodedata
from urllib.parse import unquote, urlsplit
import os
from functools import cache
from pathlib import Path, PurePosixPath
import re
import sys

sys.dont_write_bytecode = True

import yaml

import generate_index
import feature_records
import module_indexes
import lib_frontmatter
from document_identity import GitIdentity, IdentitySource, author_fields, git_identity, public_author, valid_email

if TYPE_CHECKING:
    from markdown_it import MarkdownIt
    from markdown_it.token import Token

_FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|$)", re.S)
_SECTIONS = ("architecture", "designs", "features", "feature-impl", "bugfix", "specs", "development-plans")
_NAMES = {"designs": "设计 D", "features": "实施与决策 F", "feature-impl": "实施与决策 F", "bugfix": "故障修复 B", "specs": "当前规约 S", "development-plans": "开发计划 P"}
_TYPES = {"designs": "D", "features": "F", "feature-impl": "F", "bugfix": "B", "specs": "S", "development-plans": "P"}
_MODULE_PREFIX = ""


@dataclass
class Document:
    """Store one source document and its parsed metadata."""

    path: Path
    text: str
    metadata: dict
    body: str
    section: str


def read_document(path: Path, root: Path, *, text: str | None = None) -> Document:
    """Parse frontmatter while retaining the original body and header text."""
    text = lib_frontmatter.read_text(path) if text is None else text
    match = _FRONTMATTER.match(text)
    data = lib_frontmatter.load_yaml(match.group(1)) if match else {}
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: frontmatter must be a mapping")
    body = text[match.end():] if match else text
    parts = path.relative_to(root).parts
    section = "testing" if "testing" in parts else (parts[0] if parts[0] in _SECTIONS else "reference")
    if parts[0] == "designs" and lib_frontmatter.uses_display_layout(root / "designs"):
        section = "designs" if path.name == "design.md" else "reference"
    if section == "designs" and len(parts) == 2 and data.get("type") == "reference":
        section = "reference"
    if section == "architecture" and path.name not in ("overview.md", "architecture.md"):
        section = "reference"
    if section == "feature-impl" and ("assets" in parts or (data.get("type") == "reference" and not path.name.startswith("F_"))):
        section = "reference"
    return Document(path, text, data, body, section)


def list_value(value: object, path: Path, field: str) -> list[str]:
    """Read a declared string list without silently coercing invalid values."""
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f"{path}: {field} must be a list of strings or null")
    return value


def _updated_header(doc: Document, header: str, metadata: dict) -> str:
    """Edit actual YAML fields by source marks, preserving unrelated text."""
    root = yaml.compose(header, Loader=yaml.BaseLoader)
    if root is None:
        return yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False).rstrip() + "\n" + header
    # Only normalize simple generated index mappings. The caller verifies the parsed result.
    if (isinstance(root, yaml.MappingNode) and root.flow_style and doc.path.name == "INDEX.md"
            and metadata.get("generated") is True and not any(mark in header for mark in "#&*!")):
        return yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False).rstrip("\n")
    if not isinstance(root, yaml.MappingNode) or root.flow_style:
        raise ValueError(f"{doc.path}: cannot safely edit a non-mapping or flow-root header; reconcile explicitly")
    edits: list[tuple[int, int, str]] = []
    additions = {key: value for key, value in metadata.items() if key not in doc.metadata}

    def scalar_span(key, value) -> tuple[int, int]:
        if not isinstance(value, yaml.ScalarNode) or value.start_mark.index < key.end_mark.index:
            raise ValueError(f"{doc.path}: cannot safely edit non-scalar or aliased attribution fields; reconcile explicitly")
        return key.start_mark.index, value.end_mark.index

    fields = {key.value: (index, key, value) for index, (key, value) in enumerate(root.value) if isinstance(key, yaml.ScalarNode)}
    removed_last_line = False
    for removed in ("owner", "owner_email", "author_pending"):
        if removed not in doc.metadata or removed in metadata:
            continue
        if removed not in fields:
            raise ValueError(f"{doc.path}: cannot safely migrate inherited {removed}; reconcile explicitly")
        _, key_node, value = fields[removed]
        start, end = scalar_span(key_node, value)
        line_start = header.rfind("\n", 0, start) + 1
        if header[line_start:start].strip():
            raise ValueError(f"{doc.path}: cannot safely edit an explicit attribution key; reconcile explicitly")
        # Consume only the removed field's own line. Keep trailing comments and blank separators.
        if not header[start:end].endswith("\n"):
            line_end = header.find("\n", end)
            if line_end < 0:
                line_end = len(header)
            if not header[end:line_end].strip():
                start = line_start
                if line_end == len(header):
                    removed_last_line = True
                end = min(line_end + 1, len(header))
        edits.append((start, end, ""))
    for key in ("author", "author_email", "author_note", "title", "generated"):
        if key not in doc.metadata or metadata.get(key) == doc.metadata[key]:
            continue
        replacement = yaml.safe_dump(metadata[key], allow_unicode=True, default_flow_style=True).removesuffix("...\n").rstrip()
        if key in fields:
            _, key_node, value = fields[key]
            scalar_span(key_node, value)
            edits.append((value.start_mark.index, value.end_mark.index, replacement))
        else:
            # Override an inherited value without expanding its merge or anchor.
            additions[key] = metadata[key]
    unique = sorted(set(edits))
    if any(left[1] > right[0] for left, right in zip(unique, unique[1:])):
        raise ValueError(f"{doc.path}: cannot safely edit overlapping YAML fields; reconcile explicitly")
    for start, end, replacement in reversed(unique):
        header = header[:start] + replacement + header[end:]
    if removed_last_line:
        header = header.removesuffix("\n")
    if additions:
        # Appending would change the value of a terminal literal/folded scalar.
        prefix = yaml.safe_dump(additions, allow_unicode=True, sort_keys=False).rstrip()
        header = prefix + "\n" + header if header else prefix
    return header


def updated_text(doc: Document, metadata: dict) -> str:
    """Prepare a semantic-checked header edit without changing body or delimiters."""
    try:
        if metadata == doc.metadata:
            return doc.text
    except RecursionError as exc:
        raise ValueError(f"{doc.path}: cannot safely edit cyclic YAML aliases; reconcile explicitly") from exc
    match = _FRONTMATTER.match(doc.text)
    if not match:
        header = yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False).rstrip()
        return f"---\n{header}\n---\n\n{doc.body}"
    header = _updated_header(doc, match.group(1), metadata)
    try:
        actual = lib_frontmatter.load_yaml(header)
    except yaml.YAMLError as exc:
        raise ValueError(f"{doc.path}: cannot safely update YAML metadata: {exc}") from exc
    try:
        if actual != metadata:
            raise ValueError(f"{doc.path}: cannot safely update YAML metadata without changing its structure; reconcile explicitly")
    except RecursionError as exc:
        raise ValueError(f"{doc.path}: cannot safely edit cyclic YAML aliases; reconcile explicitly") from exc
    return doc.text[:match.start(1)] + header + doc.text[match.end(1):]


def migrate_attribution(doc: Document) -> dict:
    """Move historical owner fields without substituting the current editor."""
    data = dict(doc.metadata)
    legacy_email = data.pop("owner_email", None)
    if legacy_email is not None and not isinstance(legacy_email, str):
        raise ValueError(f"{doc.path}: legacy owner_email must be a string or null")
    if legacy_email and legacy_email.strip():
        if data.get("author_email") not in (None, legacy_email):
            raise ValueError(f"{doc.path}: author_email conflicts with historical owner_email")
        data["author_email"] = legacy_email
    legacy_author = data.pop("owner", None)
    if legacy_author:
        if not isinstance(legacy_author, str):
            raise ValueError(f"{doc.path}: legacy owner must be an author string")
        if data.get("author") not in (None, legacy_author):
            raise ValueError(f"{doc.path}: author conflicts with historical owner; reconcile explicitly before migration")
        if data.get("author") is None:
            data["author"] = legacy_author
            if not data.get("author_note"):
                data["author_note"] = "由历史 owner 字段原值迁移"
    return data


def attribution_findings(docs: Sequence[Document]) -> list[str]:
    """Flag unresolved template placeholders without guessing a historical creator."""
    issues = []
    for doc in docs:
        data = doc.metadata
        if data.get("author_pending") is True:
            issues.append(f"{doc.path}: pending creator attribution; synchronize with --document or --scope")
        elif data.get("author") is None and not str(data.get("author_note") or "").strip():
            issues.append(
                f"{doc.path}: unresolved author and author_email; use --document for a new file "
                "or document unknown historical attribution in author_note"
            )
    return issues


def prepare_metadata(
    doc: Document, identity: IdentitySource | None, current: Path | None, adopt: bool,
    *, preview: bool = False,
) -> dict:
    """Prepare selected source metadata while preserving historical attribution."""
    data = migrate_attribution(doc)
    if doc.section == "development-plans" and data.get("author_pending") is True:
        # Existing plans retain their original IDs and date precision.
        match = re.fullmatch(r"P_(\d{8}_\d{4})_[a-z0-9]+(?:-[a-z0-9]+)*", doc.path.stem)
        if (doc.path.parent.name != "development-plans" or not match
                or data.get("id") != doc.path.stem or data.get("type", "P") != "P"):
            raise ValueError(f"{doc.path}: expected development-plans/P_YYYYMMDD_HHMM_<topic>.md with matching id")
        datetime.strptime(match.group(1), "%Y%m%d_%H%M")
    if doc.section == "features" and data.get("author_pending") is True:
        legacy_root = next((parent for parent in doc.path.parents if parent.name == "features"), None)
        if legacy_root is not None and (legacy_root.parent / "feature-impl").is_dir():
            raise ValueError(f"{doc.path}: create new F in feature-impl, not the legacy features layout")
    if doc.section == "feature-impl":
        if not isinstance(doc.metadata.get("id"), str) or not doc.metadata["id"].strip():
            raise ValueError(f"{doc.path}: a new F requires an explicit stable id")
    title = re.search(r"^#\s+(.+)$", doc.body, re.M)
    data.setdefault("title", title.group(1).strip() if title else doc.path.stem)
    author = data.get("author")
    if author is not None and (not isinstance(author, str) or not author.strip()):
        raise ValueError(f"{doc.path}: author must be a non-empty name or null for unconfirmed history")
    pending = "author_pending" in data
    if pending and data["author_pending"] is not True:
        raise ValueError(f"{doc.path}: author_pending must be true until attribution is complete")
    completing = pending and not preview
    if completing:
        if data.get("author_note") or "owner" in doc.metadata or "owner_email" in doc.metadata:
            raise ValueError(f"{doc.path}: reconcile historical attribution before removing author_pending")
        del data["author_pending"]
    creating = doc.path == current or completing
    if author is None and (adopt or (creating and not data.get("author_note"))):
        if identity is None:
            raise ValueError(f"{doc.path}: missing creator identity")
        fields = author_fields(identity)
        if data.get("author_email") not in (None, fields["author_email"]):
            raise ValueError(f"{doc.path}: declared email conflicts with the creator")
        data.update(fields)
    elif "author" not in data and not pending:
        data["author"] = None
        if not data.get("author_note"):
            data["author_note"] = "历史作者待确认；缺少原 owner 和可靠创建署名"
    if completing and not valid_email(data.get("author_email")):
        raise ValueError(f"{doc.path}: supply the declared creator's valid author_email")
    if doc.section in _SECTIONS:
        if doc.section != "architecture":
            data.setdefault("id", doc.path.stem)
        data.setdefault("type", doc.path.stem if doc.section == "architecture" else _TYPES[doc.section])
        if "modules" not in data:
            parent = doc.path.parent.name
            data["modules"] = [f"openjiuwen/{parent}"] if doc.section != "architecture" and parent in ("harness", "agent_teams") else []
        data.setdefault("files", [])
        list_value(data["modules"], doc.path, "modules")
        list_value(data["files"], doc.path, "files")
    if doc.section in ("features", "feature-impl", "bugfix"):
        if "designs" not in data:
            data["designs"] = None
            data["design_note"] = "历史设计关联待核实，不等同于没有关联设计"
        list_value(data["designs"], doc.path, "designs")
        if data["designs"] == [] and not str(data.get("design_note", "")).strip():
            raise ValueError(f"{doc.path}: an empty designs list requires design_note explaining why")
        if creating and data["designs"] is None:
            raise ValueError(f"{doc.path}: declare designs explicitly; use [] with design_note when no design applies")
    return data


def cell(value: object) -> str:
    """Escape table cells and keep multiline metadata on one row."""
    if value is None or value == "" or value == []:
        return "—"
    if isinstance(value, list):
        value = ", ".join(str(item) for item in value)
    return str(value).replace("|", "\\|").replace("\n", " ")


def relative_link(path: Path, parent: Path) -> str:
    """Render portable Markdown links, including paths containing spaces."""
    target = Path(os.path.relpath(path, parent)).as_posix()
    return f"<{target}>" if " " in target else target


def design_links(doc: Document, parent: Path, designs: dict[str, Document]) -> str:
    """Show explicit local, cross-repository or unresolved design relationships."""
    declared = doc.metadata.get("designs")
    if declared is None:
        return "待核实"
    if declared == []:
        return "无独立 D：" + cell(doc.metadata.get("design_note"))
    result = []
    for identifier in declared:
        target = designs.get(identifier)
        result.append(f"[{cell(identifier)}]({relative_link(target.path, parent)})" if target else cell(identifier) + "（非本仓或待定位）")
    return "<br>".join(result)


def document_modules(doc: Document) -> list[str]:
    """Group declared modules consistently with the repository design index."""
    names: list[str] = []
    for declared in list_value(doc.metadata.get("modules"), doc.path, "modules"):
        name = declared.strip().rstrip("/")
        if _MODULE_PREFIX:
            name = name.removeprefix(_MODULE_PREFIX)
        if name and name not in names:
            names.append(name)
    return names or [generate_index.UNCLASSIFIED]


def index_row(doc: Document, parent: Path, designs: dict[str, Document]) -> str:
    """Render one source document without altering author or design metadata.

    Category indexes supply the module through their group heading. The root
    mapping view adds logical modules and declared code scope before these fields.
    """
    data = doc.metadata
    label = cell(data.get("id", doc.path.stem))
    stated_author = data.get("author") or data.get("owner")
    author = cell(public_author(stated_author)) if isinstance(stated_author, str) and stated_author else "待确认"
    relation = design_links(doc, parent, designs) if doc.section in ("features", "feature-impl", "bugfix", "development-plans") else "—"
    fields = [
        f"[{label}]({relative_link(doc.path, parent)})",
        cell(data.get("type", "说明")),
        cell(data.get("title")),
        author,
        relation,
    ]
    return "| " + " | ".join(fields) + " |"


def render_index(path: Path, title: str, docs: list[Document], designs: dict[str, Document], identity: IdentitySource | None) -> str:
    """Generate module navigation and document listings without global totals.

    Args:
        path: Target INDEX.md path; links are rendered relative to its directory.
        title: Index title used for both frontmatter and heading.
        docs: Source documents to list.
        designs: Design documents keyed by id, used to resolve design links.
    """
    unique_docs = list({doc.path: doc for doc in docs}.values())
    grouped: dict[str, list[Document]] = {}
    for doc in unique_docs:
        for name in document_modules(doc):
            grouped.setdefault(name, []).append(doc)
    names = sorted(grouped, key=lambda name: (name == generate_index.UNCLASSIFIED, name))
    columns = ["ID / 文档", "类型", "标题", "作者", "关联 D"]
    lines = [
        generate_index.index_header(title, path, identity).rstrip(), "", f"# {title}", "",
        "由 sync_documents.py 从文档 frontmatter 自动生成；请修改源文档后重新生成，不手工维护。", "",
        "按模块分组；跨模块文档在各相关分组展示。", "",
        "## 模块导航", "", "| 模块 |", "|---|",
    ]
    for name in names:
        lines.append(f"| [{cell(name)}](#{generate_index.module_anchor(name)}) |")
    if not names:
        lines.extend(["| — |", "", "暂无文档。"])
    else:
        lines.append("")
    type_order = {"D": 0, "F": 1, "B": 2, "S": 3}
    for name in names:
        lines.extend([
            f'<a id="{generate_index.module_anchor(name)}"></a>', "", f"## {cell(name)}", "",
            "| " + " | ".join(columns) + " |",
            "|" + "|".join(["---"] * len(columns)) + "|",
        ])
        ordered = sorted(grouped[name], key=lambda doc: (
            type_order.get(str(doc.metadata.get("type")), 4),
            str(doc.metadata.get("id", doc.path.stem)),
            doc.path.as_posix(),
        ))
        lines.extend(index_row(doc, path.parent, designs) for doc in ordered)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


@lib_frontmatter.validation_operation
def planned_outputs(
    root: Path, identity: IdentitySource | None, current_document: Path | None = None,
    adopt_legacy_author: bool = False, *, metadata_paths: Sequence[Path] | None = None,
    index_sections: set[str] | None = None, preview: bool = False,
) -> tuple[list[Document], dict[Path, str]]:
    """Prepare all changes before writing metadata or replacing generated indexes."""
    root = root.resolve()
    current = current_document.resolve() if current_document else None
    if current and (not current.is_relative_to(root) or not current.is_file()):
        raise ValueError("The selected document must exist inside the managed document root")
    # Only the repository's managed F directory has been retired. Standalone
    # historical snapshots and module-local docs/features keep their layouts.
    managed_root = root.match(".agents/agent-docs")
    if managed_root:
        for path in (root / "features").rglob("*"):
            if path.suffix.lower() == ".md" and path.is_file():
                raise ValueError(f"{path}: retired features layout, use feature-impl instead")
    paths = source_document_paths(root)
    docs = [read_document(path, root) for path in paths]
    selected = None if metadata_paths is None else {path.resolve() for path in metadata_paths}
    writes: dict[Path, str] = {}
    for doc in docs:
        if selected is None or doc.path in selected:
            if (doc.section == "development-plans" and doc.metadata.get("author_pending") is True
                    and doc.path.parent != root / "development-plans"):
                raise ValueError(f"{doc.path}: new plans belong directly in development-plans")
            metadata = prepare_metadata(doc, identity, current, adopt_legacy_author, preview=preview)
            writes[doc.path] = updated_text(doc, metadata)
            doc.metadata = metadata
    designs: dict[str, Document] = {}
    for doc in docs:
        if doc.section == "designs" and doc.path.name == "design.md":
            identifier = doc.metadata.get("id")
            if not isinstance(identifier, str) or not identifier:
                continue
            if identifier in designs:
                raise ValueError(f"Duplicate design id: {identifier}")
            designs[identifier] = doc
    for doc in list(designs.values()):
        for alias in lib_frontmatter.legacy_identifiers(doc.metadata):
            if alias in designs and designs[alias] is not doc:
                raise ValueError(f"Ambiguous design alias: {alias}")
            designs[alias] = doc
    def needs_index(section: str, path: Path, has_sources: bool) -> bool:
        # Preserve empty navigation targets on first creation, even for a scoped sync.
        return index_sections is None or section in index_sections or (not has_sources and not path.exists())

    for section in ("features", "feature-impl", "bugfix", "specs", "development-plans"):
        if section == "features" and managed_root:
            continue
        if section == "features" and (root / "feature-impl").is_dir() and not any(doc.section == "features" for doc in docs):
            continue
        if section in ("feature-impl", "development-plans") and not (root / section).is_dir():
            continue
        path = root / section / "INDEX.md"
        section_docs = [doc for doc in docs if doc.section == section]
        if not needs_index(section, path, bool(section_docs)):
            continue
        writes[path] = render_index(path, _NAMES[section] + "索引", section_docs, designs, identity)
    root_docs = [doc for doc in docs if doc.section != "testing"
                 and not (doc.section == "reference" and doc.metadata.get("type") == "reference")]
    root_index = root / "INDEX.md"
    if needs_index("root", root_index, bool(root_docs)):
        if (root / "architecture/MODULES.yaml").is_file():
            writes[root_index] = module_indexes.render_document_mapping(root_index, root_docs, designs, identity)
        else:
            writes[root_index] = render_index(root_index, "D/F/B/S/P 文档总索引", root_docs, designs, identity)
    design_root = root / "designs"
    has_designs = any(doc.section == "designs" for doc in docs)
    if design_root.is_dir() and needs_index("designs", design_root / "INDEX.md", has_designs):
        records = lib_frontmatter.iter_docs(design_root)
        by_path = {doc.path: doc for doc in docs}
        for record in records:
            if record.path in by_path:
                record.fm = by_path[record.path].metadata
                record.parse_error = None
        writes[design_root / "INDEX.md"] = generate_index.render_design_index(records, design_root / "INDEX.md", identity)
    writes.update(module_indexes.planned_indexes(root, docs, designs, identity, index_sections))
    if root_index in writes and root / "architecture/INDEX.md" in writes:
        writes[root_index] += "\n[模块概览与架构](architecture/INDEX.md)\n"
    return docs, writes


def metadata_selection(
    root: Path, current_document: Path | None, paths: Sequence[str | Path] | None,
) -> tuple[set[Path], bool]:
    """Resolve explicit metadata scopes without expanding them to other assets."""
    root = _protection_root(root)
    if paths is not None and (isinstance(paths, (str, bytes)) or not isinstance(paths, Sequence)):
        raise ValueError("Metadata scopes must be a sequence of relative file or directory paths")
    sources = set(source_document_paths(root))
    selected: set[Path] = set()
    refresh_all = False
    declarations = list(paths or ())
    if current_document is not None:
        current = current_document.absolute()
        if not current.is_relative_to(root):
            raise ValueError("The selected document must exist inside the managed document root")
        declarations.append(current.relative_to(root))
    for value in declarations:
        raw = os.fspath(value)
        key = "." if raw == "." else _protection_key(root, value)
        target = root / key
        if not target.exists() and not target.is_symlink():
            raise ValueError(f"Metadata scope does not exist: {value}")
        cursor = target
        while cursor != root:
            if cursor.is_symlink() or getattr(cursor.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError(f"Metadata scopes must not contain links: {cursor}")
            cursor = cursor.parent
        matches = {path for path in sources if path == target or target.is_dir() and path.is_relative_to(target)}
        if not matches:
            raise ValueError(f"Metadata scope contains no managed source documents: {value}")
        selected.update(matches)
        refresh_all = refresh_all or target == root
    return selected, refresh_all


@lib_frontmatter.validation_operation
def synchronize(
    root: Path, identity: IdentitySource, current_document: Path | None = None,
    adopt_legacy_author: bool = False, *, paths: Sequence[str | Path] | None = None,
) -> int:
    """Write selected metadata and applicable indexes after incremental preflight."""
    root = _protection_root(root)
    selected, refresh_all = metadata_selection(root, current_document, paths)
    creating_paths = {path for path in selected if read_document(path, root).metadata.get("author_pending") is True}
    if adopt_legacy_author and not selected:
        raise ValueError("Author adoption requires an explicit --document or --scope")
    sections = None
    if selected and not refresh_all:
        sections = {read_document(path, root).section for path in selected}
        if sections - {"testing"}:
            sections.add("root")
        if "designs" in sections:
            sections.update(("features", "feature-impl", "bugfix", "development-plans"))
    docs, writes = planned_outputs(
        root, identity, current_document, adopt_legacy_author,
        metadata_paths=selected, index_sections=sections,
    )
    attribution = attribution_findings([doc for doc in docs if doc.path in selected])
    if attribution:
        raise ValueError("\n".join(attribution))
    semantic = feature_records.findings(root, docs, current_document=current_document, creating_paths=creating_paths)
    # Existing errors in untouched F sources remain visible in --check. Selected
    # sources and new effects in any consumer are enforced by the preflight below.
    if selected:
        semantic = [issue for issue in semantic if any(issue.startswith(f"{path}:") for path in selected)]
    if semantic:
        raise ValueError("\n".join(semantic))
    issues = write_preflight_findings(root, docs, writes, selected)
    if issues:
        raise ValueError("Document reference validation failed:\n" + "\n".join(merge_diagnostics(("candidate", issues))))
    for path, content in writes.items():
        if not path.exists() or path.read_text(encoding="utf-8") != content:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
    return len(selected)


@dataclass(frozen=True)
class ProtectionSnapshot:
    """Keep a byte-exact baseline in memory without interpreting historical metadata."""

    root: Path
    files: Mapping[str, bytes]
    paths: tuple[str, ...] = ("",)
    occupied_paths: Mapping[str, bool] | None = None


def _protection_root(root: Path) -> Path:
    root = Path(root)
    if root.is_symlink() or getattr(root.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"Protection root must not be a link: {root}")
    resolved = root.resolve()
    if not resolved.is_dir():
        raise ValueError(f"Protection root must be a directory: {root}")
    return resolved


def _read_protected_files(root: Path, paths: tuple[str, ...], *, require_paths: bool) -> dict[str, bytes]:
    files, seen = {}, {""}

    def fail(error: OSError) -> None:
        raise error

    def included(path: str) -> bool:
        return any(not scope or path == scope or path.startswith(scope + "/") for scope in paths)

    for directory, directories, names in os.walk(root, followlinks=False, onerror=fail):
        parent = Path(directory)
        relevant = []
        for name in sorted(directories):
            path = parent / name
            key = path.relative_to(root).as_posix()
            if included(key) or any(scope.startswith(key + "/") for scope in paths):
                relevant.append(name)
        directories[:] = relevant
        selected = [parent / name for name in names if included((parent / name).relative_to(root).as_posix())]
        for path in [*(parent / name for name in relevant), *selected]:
            if path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError(f"Protected paths must not be links: {path}")
            if not path.resolve().is_relative_to(root):
                raise ValueError(f"Protected path escapes root: {path}")
            seen.add(path.relative_to(root).as_posix())
        for path in sorted(selected):
            if not path.is_file():
                raise ValueError(f"Protected path must be a regular file: {path}")
            files[path.relative_to(root).as_posix()] = path.read_bytes()
    if require_paths:
        missing = sorted(set(paths) - seen)
        if missing:
            raise ValueError(f"Protected scopes do not exist with this spelling: {', '.join(missing)}")
    return files


def _protection_identity(path: str) -> str:
    """Use the host platform's case rules for namespace collisions."""
    return os.path.normcase(path).replace("\\", "/")


def _protection_inventory(root: Path) -> Mapping[str, bool]:
    """Record root-wide names and ordinary directories without reading unselected bytes."""
    entries = {}

    def fail(error: OSError) -> None:
        raise error

    for directory, directories, names in os.walk(root, followlinks=False, onerror=fail):
        parent = Path(directory)
        descend = []
        for name in sorted(directories):
            path = parent / name
            linked = path.is_symlink() or (
                getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            )
            entries[_protection_identity(path.relative_to(root).as_posix())] = not linked
            if not linked:
                descend.append(name)
        directories[:] = descend
        for name in names:
            key = (parent / name).relative_to(root).as_posix()
            entries[_protection_identity(key)] = False
    return MappingProxyType(entries)


def capture_protection(root: Path, *, paths: Sequence[str | Path] | None = None) -> ProtectionSnapshot:
    """Read selected files/subtrees into memory without interpreting historical metadata."""
    root = _protection_root(root)
    if isinstance(paths, (str, bytes)):
        raise ValueError("Protected paths must be a sequence of relative file or directory paths")
    scopes = ("",) if paths is None else tuple(
        "" if os.fspath(path) == "." else _protection_key(root, path) for path in paths
    )
    if not scopes:
        raise ValueError("At least one protected path is required")
    files = _read_protected_files(root, scopes, require_paths=True)
    return ProtectionSnapshot(root, MappingProxyType(files), scopes, _protection_inventory(root))


def _protection_key(root: Path, value: str | Path) -> str:
    """Normalize a declared file path while refusing absolute or escaping targets."""
    try:
        raw = os.fspath(value)
    except TypeError as exc:
        raise ValueError("Protected file paths must be text paths") from exc
    if not isinstance(raw, str):
        raise ValueError("Protected file paths must be text")
    path = PurePosixPath(raw.replace("\\", "/"))
    if not path.parts or path.is_absolute() or ":" in raw or ".." in path.parts:
        raise ValueError(f"Protected file path must be relative and stay within root: {raw!r}")
    if not (root / path).resolve().is_relative_to(root):
        raise ValueError(f"Protected file path escapes root: {raw!r}")
    return path.as_posix()


def _protected_replacement(content: bytes, pairs: Sequence[tuple[bytes, bytes]], path: str) -> bytes:
    """Apply unique, nonoverlapping literals against the original bytes, never new text."""
    if not isinstance(pairs, Sequence) or isinstance(pairs, (str, bytes)):
        raise ValueError(f"{path}: replacements must be a sequence of byte pairs")
    spans = []
    for pair in pairs:
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            raise ValueError(f"{path}: replacements must be pairs of bytes")
        old, new = pair
        if not isinstance(old, bytes) or not old or not isinstance(new, bytes):
            raise ValueError(f"{path}: replacements require nonempty old bytes and new bytes")
        start = content.find(old)
        if start < 0 or content.find(old, start + 1) >= 0:
            raise ValueError(f"{path}: each replacement must match exactly once in the baseline")
        spans.append((start, start + len(old), new))
    result, cursor = [], 0
    for start, end, new in sorted(spans):
        if start < cursor:
            raise ValueError(f"{path}: protected replacements overlap")
        result.extend((content[cursor:start], new))
        cursor = end
    result.append(content[cursor:])
    return b"".join(result)


def _check_protection_destinations(snapshot: ProtectionSnapshot, moves: Mapping[str, str]) -> None:
    """Refuse occupied destinations unless this same plan explicitly vacates them."""
    inventory = getattr(snapshot, "occupied_paths", None)
    known = {_protection_identity(path) for path in snapshot.files}
    occupied = inventory if inventory is not None else {path: False for path in known}
    vacated = {
        _protection_identity(source)
        for source, target in moves.items()
        if _protection_identity(source) != _protection_identity(target)
    }
    for source, target in moves.items():
        original, destination = _protection_identity(source), _protection_identity(target)
        if inventory is None:
            if destination not in known:
                raise ValueError("Protection snapshot lacks destination inventory; capture a new baseline before migration")
        if destination in occupied and destination != original and destination not in vacated:
            raise ValueError(f"Protected rename target collision: {target} existed in the baseline")
        for parent in PurePosixPath(target).parents:
            if parent == PurePosixPath("."):
                break
            key = _protection_identity(parent.as_posix())
            if key in occupied and not occupied[key] and key not in vacated:
                raise ValueError(f"Protected rename parent collision: {parent} was not a directory in the baseline")


def check_protection(
    snapshot: ProtectionSnapshot,
    *,
    renames: Mapping[str, str] | None = None,
    replacements: Mapping[str, Sequence[tuple[bytes, bytes]]] | None = None,
) -> list[str]:
    """Compare a tree with its in-memory baseline and explicitly declared byte edits."""
    if renames is not None and not isinstance(renames, Mapping):
        raise ValueError("Protected renames must be a mapping")
    if replacements is not None and not isinstance(replacements, Mapping):
        raise ValueError("Protected replacements must be a mapping")
    moves, edits = {}, {}
    for declarations, result in ((renames or {}, moves), (replacements or {}, edits)):
        for source, value in declarations.items():
            key = _protection_key(snapshot.root, source)
            if key not in snapshot.files:
                raise ValueError(f"Unknown protected source: {key}")
            if key in result:
                raise ValueError(f"Duplicate protected source: {key}")
            result[key] = value
    moves = {source: _protection_key(snapshot.root, target) for source, target in moves.items()}
    _check_protection_destinations(snapshot, moves)
    expected, targets = {}, set()
    for source, content in snapshot.files.items():
        target = _protection_key(snapshot.root, moves[source]) if source in moves else source
        identity = _protection_identity(target)
        if identity in targets:
            raise ValueError(f"Protected rename target collision: {target}")
        targets.add(identity)
        expected[target] = _protected_replacement(content, edits.get(source, ()), source)
    if _protection_root(snapshot.root) != snapshot.root:
        raise ValueError("Protection root changed location")
    scopes = tuple(dict.fromkeys((*snapshot.paths, *(_protection_key(snapshot.root, target) for target in moves.values()))))
    current = _read_protected_files(snapshot.root, scopes, require_paths=False)
    findings = [f"Missing protected file: {path}" for path in sorted(expected.keys() - current.keys())]
    findings += [f"Unexpected file: {path}" for path in sorted(current.keys() - expected.keys())]
    findings += [
        f"Unexpected content change: {path}"
        for path in sorted(expected.keys() & current.keys())
        if expected[path] != current[path]
    ]
    return findings


def mask_markdown(text: str, inline: bool = True) -> str:
    """Hide examples and comments while preserving offsets for diagnostics."""
    def blank(value: str) -> str:
        return "".join("\n" if char == "\n" else " " for char in value)

    text = _FRONTMATTER.sub(lambda match: blank(match[0]), text, count=1)
    lines = []
    fence = None
    indented = False
    previous_blank = True
    list_indent = None
    for line in text.splitlines(keepends=True):
        match = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line.rstrip("\r\n"))
        indentation = len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip(" "))
        marker = re.match(r"^( *)(?:[-+*]|\d+[.)])[ \t]+", line)
        if fence:
            lines.append(blank(line))
            if match and match[1][0] == fence[0] and len(match[1]) >= fence[1] and not match[2].strip():
                fence = None
            previous_blank = False
        elif match:
            fence = (match[1][0], len(match[1]))
            lines.append(blank(line))
            previous_blank = False
        elif not line.strip():
            lines.append(line)
            previous_blank = True
        elif indentation >= 4 and (indented or previous_blank and list_indent is None):
            lines.append(blank(line))
            indented = True
        else:
            lines.append(line)
            indented = False
            if marker:
                list_indent = len(marker[1]) if list_indent is None else min(list_indent, len(marker[1]))
            elif list_indent is not None and indentation <= list_indent:
                list_indent = None
            previous_blank = False
    text = "".join(lines)
    if inline:
        runs = list(re.finditer(r"`+", text))
        chunks = []
        cursor = index = 0
        while index < len(runs):
            opening = runs[index]
            closing = next((j for j in range(index + 1, len(runs))
                            if len(runs[j][0]) == len(opening[0])
                            and not re.search(r"\n[ \t]*\n", text[opening.end():runs[j].start()])), None)
            if closing is None:
                index += 1
                continue
            end = runs[closing].end()
            chunks.extend((text[cursor:opening.start()], blank(text[opening.start():end])))
            cursor, index = end, closing + 1
        chunks.append(text[cursor:])
        text = "".join(chunks)
    return re.sub(r"<!--.*?-->", lambda match: blank(match[0]), text, flags=re.S)


def inline_links(visible: str) -> list[tuple[int, int, str, str]]:
    """Read inline destinations with balanced parentheses and optional link titles."""
    links = []
    for match in re.finditer(r"(?<!\\)!?\[([^\]\n]*)\]\(\s*", visible):
        start = position = match.end()
        if position < len(visible) and visible[position] == "<":
            end = re.search(r"(?<!\\)>", visible[position + 1:])
            if end is None:
                continue
            position += end.end() + 1
        else:
            depth = 0
            while position < len(visible):
                char = visible[position]
                if char == "\\":
                    position += 2
                    continue
                if char.isspace() or char == ")" and depth == 0:
                    break
                if char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
                position += 1
            if depth:
                continue
        closing = re.match(r'''\s*(?:(?:"[^"\n]*"|'[^'\n]*'|\([^\n]*?\))\s*)?\)''', visible[position:])
        if closing:
            links.append((match.start(), position + closing.end(), match[1], visible[start:position]))
    return links


def markdown_references(text: str) -> list[tuple[int, str]]:
    """Find active inline, image, reference-definition and HTML links."""
    visible = mask_markdown(text)
    patterns = (
        r'^ {0,3}\[[^\]\n]+\]:\s*(<[^>\n]+>|[^\s]+)',
        r'<(?:a|img)\b[^>]*?\b(?:href|src)=["\']([^"\']+)["\']',
    )
    references = [(start, target) for start, _, _, target in inline_links(visible)]
    references.extend((match.start(), match[1]) for pattern in patterns for match in re.finditer(pattern, visible, re.M | re.I))
    return sorted(references)


def _markdown_parser() -> MarkdownIt:
    from markdown_it import MarkdownIt

    return lib_frontmatter.cached_validation(
        "markdown-parser", (), lambda: MarkdownIt("commonmark", {"store_labels": True}).enable("table"),
    )


def _parsed_markdown(text: str, parser: MarkdownIt):
    """Share tokens/environment for equal bodies without sharing source line offsets."""
    def parse():
        env: dict = {}
        return parser.parse(text, env), env
    return lib_frontmatter.cached_validation("markdown", (id(parser), text), parse)


class _HTMLReferences(HTMLParser):
    """Read URL attributes and real fragment targets from an HTML token."""

    def __init__(self, content: str) -> None:
        super().__init__()
        self.links: list[tuple[int, str, bool]] = []
        self.anchors: set[str] = set()
        self.feed(content)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        anchor = attributes.get("id")
        if anchor:
            self.anchors.add(anchor)
        if tag == "a":
            name = attributes.get("name")
            if name:
                self.anchors.add(name)
            href = attributes.get("href")
            if href:
                self.links.append((self.getpos()[0] - 1, href, True))
        elif tag == "img":
            src = attributes.get("src")
            if src:
                self.links.append((self.getpos()[0] - 1, src, False))


def markdown_body_references(doc: Document, parser: MarkdownIt) -> list[tuple[int, str, bool]]:
    """Find rendered references and distinguish navigation from images and definitions."""
    blocks, env = _parsed_markdown(doc.body, parser)
    line_offset = doc.text.count("\n", 0, len(doc.text) - len(doc.body)) + 1
    references: list[tuple[int, str, bool]] = []
    used_labels = set()
    for block in blocks:
        if block.map is None:
            continue
        line = line_offset + block.map[0]
        for token in block.children or (block,):
            if token.type in ("link_open", "image"):
                is_link = token.type == "link_open"
                target = token.attrGet("href" if is_link else "src")
                if target:
                    references.append((line, target, is_link))
                    label = token.meta.get("label")
                    if label:
                        used_labels.add(label)
            elif token.type in ("html_inline", "html_block"):
                references.extend((line + offset, target, is_link)
                                  for offset, target, is_link in _HTMLReferences(token.content).links)
    definitions = [value for label, value in env.get("references", {}).items() if label not in used_labels]
    definitions.extend(env.get("duplicate_refs", ()))
    references.extend((line_offset + item["map"][0], item["href"], False) for item in definitions)
    return references


def _heading_text(tokens: list[Token]) -> str:
    """Keep rendered heading text, including code literals, without Markdown delimiters."""
    parts = []
    for token in tokens:
        if token.type in ("text", "code_inline"):
            parts.append(token.content)
        elif token.type in ("softbreak", "hardbreak"):
            parts.append("\n")
        elif token.type == "image":
            parts.append(_heading_text(token.children or []))
    return "".join(parts)


def markdown_body_anchors(text: str, parser: MarkdownIt) -> set[str]:
    """Resolve rendered headings and explicit fragment targets for the read-only check."""
    match = _FRONTMATTER.match(text)
    blocks, _ = _parsed_markdown(text[match.end():] if match else text, parser)
    anchors: set[str] = set()
    for block in blocks:
        for token in block.children or (block,):
            if token.type in ("html_inline", "html_block"):
                anchors.update(_HTMLReferences(token.content).anchors)
    headings = [_heading_text(body.children or [])
                for heading, body in zip(blocks, blocks[1:]) if heading.type == "heading_open"]
    return anchors | _heading_slugs(headings)


def markdown_anchors(text: str) -> set[str]:
    """Resolve heading slugs and explicit IDs using the plan preflight rules."""
    visible = mask_markdown(text, inline=False)
    anchors = set(re.findall(r'<[^>]+\b(?:id|name)=["\']([^"\']+)["\']', mask_markdown(text), re.I))
    labels = {" ".join(value.split()).casefold() for value in re.findall(r"^ {0,3}\[([^\]\n]+)\]:", visible, re.M)}
    lines = visible.splitlines()
    headings = []
    for index, line in enumerate(lines):
        atx = re.match(r"^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$", line)
        if atx:
            headings.append(atx[1])
        elif line.strip() and index + 1 < len(lines) and re.fullmatch(r" {0,3}(?:=+|-+)[ \t]*", lines[index + 1]):
            headings.append(line.strip())
    return anchors | heading_anchors(headings, labels)


def heading_anchors(headings: list[str], labels: set[str]) -> set[str]:
    """Normalize legacy plan heading markup before applying the shared slug rules."""
    plain_headings = []
    for heading in headings:
        for start, end, label, _ in reversed(inline_links(heading)):
            heading = heading[:start] + label + heading[end:]
        heading = re.sub(r"!?\[([^\]]*)\]\[([^\]]*)\]", lambda match: match[1]
                         if " ".join((match[2] or match[1]).split()).casefold() in labels else match[0], heading)
        heading = re.sub(r"(`+)(.+?)\1", lambda match: html.escape(match[2]), heading)
        plain_headings.append(html.unescape(re.sub(r"<[^>]+>", "", heading)))
    return _heading_slugs(plain_headings)


def _heading_slugs(headings: list[str]) -> set[str]:
    """Apply the same slug and duplicate numbering rules to plain heading text."""
    used: set[str] = set()
    for heading in headings:
        base = "".join(char for char in heading.lower()
                       if char in "_-" or char.isspace() or unicodedata.category(char)[0] in "LN")
        base = re.sub(r"\s", "-", base)
        slug, number = base, 0
        while slug in used:
            number += 1
            slug = f"{base}-{number}"
        used.add(slug)
    return used


def local_reference(source: Path, target: str, *, parsed: bool = False) -> tuple[Path, str, bool] | None:
    """Resolve a local URL, decoding lexical Markdown/HTML escapes only once."""
    raw = target
    if not parsed:
        raw = html.unescape(raw.strip("<>"))
        raw = re.sub(r"\\([()\\ ])", r"\1", raw)
    if raw.startswith("//") or re.match(r"^[a-zA-Z][\w+.-]*:", raw):
        return None
    location = unquote(re.split(r"[#?]", raw, maxsplit=1)[0])
    if any(char in location for char in "<>{}"):
        return None  # Unfilled template examples are not document targets.
    destination = lib_frontmatter.resolve_path(source.parent / location) if location else source
    fragment = unquote(raw.split("#", 1)[1]) if "#" in raw else ""
    return destination, fragment, bool(location)


def merge_diagnostics(*groups: tuple[str, list[str]]) -> list[str]:
    """Group identical findings across views, retaining every reported source line."""
    entries: dict[tuple[str, ...], tuple[str, dict[str, set[int]]]] = {}
    for origin, findings in groups:
        for finding in findings:
            located = re.fullmatch(
                r"(.+?):(\d+): ((?:missing target |missing anchor |cross-repository document link ).*)",
                finding,
            )
            key = ("located", located[1], located[3]) if located else ("plain", finding)
            first, locations = entries.setdefault(key, (finding, {}))
            lines = locations.setdefault(origin, set())
            if located:
                lines.add(int(located[2]))
    result = []
    for first, locations in entries.values():
        labels = []
        for origin, lines in locations.items():
            label = origin
            if lines:
                label += " lines " + ",".join(str(line) for line in sorted(lines))
            labels.append(label)
        result.append(first + " [" + "; ".join(labels) + "]")
    return result


@lib_frontmatter.validation_operation
def reference_findings(
    root: Path, sources: list[Document], overrides: dict[Path, str] | None = None,
) -> tuple[int, int, list[str]]:
    """Validate live or planned Markdown with the same navigation and historical rules."""
    root = lib_frontmatter.resolve_path(root)
    issues: list[str] = []
    # The normal root also covers skill links and the repository's entrypoint.
    scope = root.parent if root.name == "agent-docs" and root.parent.name == ".agents" else root
    paths = sorted(path for path in scope.rglob("*.md") if lib_frontmatter.is_file(path) and not path.is_symlink() and lib_frontmatter.resolve_path(path).is_relative_to(scope))
    entrypoint = scope.parent / "AGENTS.md"
    if scope.name == ".agents" and lib_frontmatter.is_file(entrypoint):
        paths.append(entrypoint)
    texts = {lib_frontmatter.resolve_path(path): lib_frontmatter.read_text(path) for path in paths}
    texts.update({lib_frontmatter.resolve_path(path): text for path, text in (overrides or {}).items()})
    candidates = []
    for doc in sources:
        text = texts.get(doc.path, doc.text)
        if doc.path.is_relative_to(root):
            candidates.append(read_document(doc.path, root, text=text))
        else:
            match = _FRONTMATTER.match(text)
            metadata = lib_frontmatter.load_yaml(match[1]) if match else {}
            if not isinstance(metadata, dict):
                raise ValueError(f"{doc.path}: frontmatter must be a mapping")
            candidates.append(Document(doc.path, text, metadata, text[match.end():] if match else text, doc.section))
    parser = _markdown_parser()
    relationship_docs = {doc.path: doc for doc in candidates if doc.section in ("designs", "features", "feature-impl")}
    anchors: dict[Path, set[str]] = {}
    outgoing: dict[Path, set[Path]] = {}
    reference_count = anchor_count = 0
    for path, text in texts.copy().items():
        doc = relationship_docs.get(path)
        if doc is None:
            references = [(text.count("\n", 0, offset) + 1, target, False)
                          for offset, target in markdown_references(text)]
        else:
            references = markdown_body_references(doc, parser)
        for line, target, is_link in references:
            reference = local_reference(path, target, parsed=doc is not None)
            if reference is None:
                continue
            destination, fragment, has_location = reference
            if has_location:
                reference_count += 1
            if destination not in texts and not lib_frontmatter.file_exists(destination):
                issues.append(f"{path}:{line}: missing target {target}")
                continue
            if fragment and (destination in texts or lib_frontmatter.is_file(destination)) and destination.suffix.lower() in (".md", ".markdown"):
                anchor_count += 1
                if destination not in anchors:
                    if destination not in texts:
                        texts[destination] = lib_frontmatter.read_text(destination)
                    anchors[destination] = markdown_body_anchors(texts[destination], parser)
                if fragment not in anchors[destination]:
                    issues.append(f"{path}:{line}: missing anchor {target}")
                    continue
            if is_link and destination in relationship_docs:
                outgoing.setdefault(path, set()).add(destination)
    issues.extend(feature_records.findings(root, candidates, outgoing))
    return reference_count, anchor_count, issues


@lib_frontmatter.validation_operation
def check_documents(root: Path, identity: IdentitySource | None) -> tuple[int, int, int, list[str]]:
    """Report pending metadata/indexes and actual/candidate links without writing."""
    root = lib_frontmatter.resolve_path(root)
    if not root.is_dir():
        raise ValueError(f"Document root does not exist: {root}")
    docs, writes = planned_outputs(root, identity, preview=True)
    pending = [path for path, content in writes.items()
               if not lib_frontmatter.is_file(path) or lib_frontmatter.read_text(path) != content]
    issues = [f"Needs synchronization: {path}" for path in pending]
    issues.extend(attribution_findings(docs))
    references, anchors, live = reference_findings(root, docs)
    candidate = reference_findings(root, docs, writes)[2] if pending else []
    return sum(path.name == "INDEX.md" for path in writes), references, anchors, merge_diagnostics(("disk", issues + live), ("candidate", candidate))


@lib_frontmatter.validation_operation
def write_preflight_findings(
    root: Path, docs: list[Document], writes: dict[Path, str],
    selected: Sequence[Path] | set[Path] = (),
) -> list[str]:
    """Reject selected-source errors and newly broken references in any source."""
    baseline = reference_findings(root, docs)[2]
    candidate = reference_findings(root, docs, writes)[2]
    required = {path.resolve() for path in selected}
    required.update(
        path.resolve() for path, content in writes.items()
        if not lib_frontmatter.is_file(path) or lib_frontmatter.read_text(path) != content
    )

    def identity(finding: str) -> tuple[Path | None, str]:
        located = re.fullmatch(r"(.+?):\d+: (.+)", finding)
        if located is None:
            return None, finding
        return Path(located[1]).resolve(), located[2]

    known = {identity(finding) for finding in baseline}

    def blocks_write(finding: str) -> bool:
        path, message = identity(finding)
        if path is None or path in required or (path, message) not in known:
            return True
        # Selecting either end of a D/F pair also requires its reverse link.
        prefix = "missing D/F body link to "
        return message.startswith(prefix) and (root / message[len(prefix):]).resolve() in required

    return [finding for finding in candidate if blocks_write(finding)]


@lib_frontmatter.validation_operation
def design_index_findings(design_root: Path, content: str) -> list[str]:
    """Validate a standalone D index before writing, using the existing layout."""
    design_root = lib_frontmatter.resolve_path(design_root)
    root = design_root.parent if design_root.name == "designs" else design_root
    docs = [read_document(path, root) for path in source_document_paths(root)]
    issues = write_preflight_findings(root, docs, {design_root / "INDEX.md": content})
    return merge_diagnostics(("candidate", issues))


def source_document_paths(root: Path) -> list[Path]:
    """Discover managed sources while leaving evidence attachments opaque."""
    return [path for path in sorted(root.rglob("*"))
            if path.suffix.lower() == ".md" and path.name != "INDEX.md" and path.relative_to(root).parts[0] != "history"
            and not (path.relative_to(root).parts[0] == "feature-impl" and "assets" in path.relative_to(root).parts)
            and not (path.relative_to(root).parts[0] == "designs"
                     and lib_frontmatter.uses_display_layout(root / "designs")
                     and "assets" in path.relative_to(root).parts)
            and lib_frontmatter.is_file(path) and not path.is_symlink()
            and lib_frontmatter.resolve_path(path).is_relative_to(root)]



def main(argv: list[str] | None = None) -> int:
    """Synchronize metadata and all managed indexes from the repository identity."""
    repo = Path(__file__).resolve().parents[4]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=repo / ".agents/agent-docs")
    parser.add_argument("--document", type=Path, help="Document inside --root; use an absolute path or a path relative to the current working directory")
    parser.add_argument("--adopt-legacy-author", action="store_true", help="Explicitly attribute existing unattributed documents to the current Git account")
    parser.add_argument("--scope", type=Path, action="append", help="Explicit metadata scope relative to --root, repeatable; '.' selects all source documents")
    parser.add_argument("--check", action="store_true", help="Read-only: report pending metadata/indexes, local references and Markdown anchors; exit 0/1/2 for clean/findings/error")
    args = parser.parse_args(argv)
    if args.check and (args.document or args.adopt_legacy_author or args.scope):
        parser.error("--check cannot be combined with --document, --scope or --adopt-legacy-author")
    try:
        identity_root = args.root.resolve()
        while not identity_root.is_dir() and identity_root.parent != identity_root:
            identity_root = identity_root.parent
        if args.check:
            indexes, references, anchors, issues = check_documents(args.root, None)
            for issue in issues:
                print(issue, file=sys.stderr)
            print(f"Checked {indexes} indexes, {references} local file references and {anchors} Markdown anchors; {len(issues)} findings")
            return 1 if issues else 0
        @cache
        def creator() -> GitIdentity:
            return git_identity(identity_root)

        count = synchronize(args.root, creator, args.document, args.adopt_legacy_author, paths=args.scope)
        print(f"Synchronized {count} selected source documents and applicable indexes")
        return 0
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"Document synchronization failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

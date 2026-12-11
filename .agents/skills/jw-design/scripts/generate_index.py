#!/usr/bin/env python3
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""由各 design.md 的 frontmatter 生成 INDEX.md（INDEX.md 的唯一写入者）。

用法：
    python .agents/skills/jw-design/scripts/generate_index.py            # 重新生成 INDEX.md
    python .agents/skills/jw-design/scripts/generate_index.py --check    # 仅检查是否过期（不写文件）

退出码：
    生成模式：0 成功 / 2 内部失败。
    --check ：0 已是最新 / 1 过期需重新生成 / 2 内部失败。
"""

from __future__ import annotations

import argparse
import re
import sys

sys.dont_write_bytecode = True
from pathlib import Path

import lib_frontmatter as lib
from document_identity import IdentitySource, author_fields, git_identity
import yaml

UNCLASSIFIED = "未分类"
_ANCHOR_UNSAFE = re.compile(r"[^A-Za-z0-9_]+")

# 索引内分组：标题 + 该组包含的 (stage, status) 过滤条件
STAGE_GROUPS = (
    ("开发前 (proposals)", "proposals", ("draft", "in-review", "changes-requested", "approved")),
    ("开发中 (active)", "active", ("in-development", "on-hold")),
    ("开发后 (archive)", "archive", ("shipped", "superseded", "abandoned")),
    ("已否决 (rejected)", "proposals", ("rejected",)),
)

_COLUMNS = ("ID", "标题", "状态", "作者", "领域", "更新日期")


def module_anchor(name: str) -> str:
    """Derive a navigation anchor from the module name alone.

    Anchors must not depend on a module's position in the sorted list: positional
    anchors renumber every later module whenever one is added, which turns a
    one-line index change into a merge conflict across the whole file.
    """
    if name == UNCLASSIFIED:
        return "module-unclassified"
    return "module-" + _ANCHOR_UNSAFE.sub("-", name).strip("-")


def index_header(title: str, path: Path, identity: IdentitySource | None) -> str:
    """Attribute a new index once and preserve historical attribution on refresh."""
    metadata = {"title": title}
    if path.is_file():
        import sync_documents

        try:
            doc = sync_documents.read_document(path, path.parent)
            metadata = {**sync_documents.migrate_attribution(doc), "title": title, "generated": True}
            raw, _ = lib.split_frontmatter(doc.text)
            if raw is None and doc.text.lstrip().startswith("---"):
                raise ValueError("unterminated index frontmatter")
            updated = sync_documents.updated_text(doc, metadata)
            raw, _ = lib.split_frontmatter(updated)
            if raw is None:
                raise ValueError("missing index frontmatter")
            return "---\n" + raw + "\n---\n"
        except (ValueError, yaml.YAMLError) as exc:
            raise ValueError(
                f"{path}: cannot refresh index safely ({exc}). Restore the original attribution, "
                "repair the header as a block YAML mapping, then regenerate this index."
            ) from exc
    if identity is not None:
        metadata.update(author_fields(identity))
    metadata["generated"] = True
    return "---\n" + yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False).rstrip() + "\n---\n"


def _cell(value) -> str:
    """单元格文本：None/空 → '—'，并转义竖线。"""
    if value in (None, "", []):
        return "—"
    return lib.coerce_str(value).replace("|", "\\|")


def _row(rec: lib.DocRecord) -> str:
    fm = rec.fm
    doc_id = lib.coerce_str(fm.get("id") or rec.folder_id or "?")
    id_link = f"[{doc_id}]({rec.rel_path})"
    cells = (
        id_link,
        _cell(fm.get("title")),
        _cell(fm.get("status")),
        _cell(fm.get("author") or "待确认"),
        _cell(fm.get("domain")),
        _cell(fm.get("updated")),
    )
    return "| " + " | ".join(cells) + " |"


def _status_sort_key(rec: lib.DocRecord, status_order: tuple[str, ...]):
    status = lib.coerce_str(rec.fm.get("status", ""))
    rank = status_order.index(status) if status in status_order else len(status_order)
    return (rank, rec.folder)


def _module_names(rec: lib.DocRecord) -> list[str]:
    """Return declared module directories without inferring ownership from domain."""
    declared = rec.fm.get("modules", [])
    if isinstance(declared, str):
        declared = [declared]
    if not isinstance(declared, list):
        raise ValueError(f"{rec.rel_path}: modules must be a string or list of strings")
    names: list[str] = []
    for value in declared:
        if not isinstance(value, str):
            raise ValueError(f"{rec.rel_path}: modules entries must be strings")
        name = value.strip()
        if name and name not in names:
            names.append(name)
    return names or [UNCLASSIFIED]


def build_index(records: list[lib.DocRecord]) -> str:
    """Render the design index body; output depends only on the source frontmatter."""
    valid = [r for r in records if not r.parse_error]
    skipped = [r for r in records if r.parse_error]

    # Group documents by lifecycle for display within each module.
    grouped: dict[str, list[lib.DocRecord]] = {}
    for title, stage_dir, statuses in STAGE_GROUPS:
        rows = [
            r
            for r in valid
            if r.stage_dir == stage_dir and lib.coerce_str(r.fm.get("status", "")) in statuses
        ]
        rows.sort(key=lambda r: _status_sort_key(r, statuses))
        grouped[title] = rows

    out: list[str] = []
    out.append("<!-- 本文件由 .agents/skills/jw-design/scripts/generate_index.py 自动生成，请勿手改。重新生成：python .agents/skills/jw-design/scripts/generate_index.py -->")
    out.append("")
    out.append("# 设计文档索引 (INDEX)")
    out.append("")
    out.append("按模块目录分组，组内按生命周期展示；跨模块设计在各相关模块下列出。")
    out.append("")

    modules: dict[str, list[lib.DocRecord]] = {}
    for rec in valid:
        for name in _module_names(rec):
            modules.setdefault(name, []).append(rec)
    names = sorted(modules, key=lambda name: (name == UNCLASSIFIED, name))

    out.extend(["## 模块目录", "", "| 模块 |", "|---|"])
    for name in names:
        out.append(f"| [{_cell(name)}](#{module_anchor(name)}) |")
    if not names:
        out.append("| — |")
    out.append("")

    header = "| " + " | ".join(_COLUMNS) + " |"
    sep = "|" + "|".join(["---"] * len(_COLUMNS)) + "|"

    for name in names:
        out.extend([f'<a id="{module_anchor(name)}"></a>', "", f"## {_cell(name)}", ""])
        module_paths = {rec.rel_path for rec in modules[name]}
        for title, _stage_dir, _statuses in STAGE_GROUPS:
            rows = [rec for rec in grouped[title] if rec.rel_path in module_paths]
            if not rows:
                continue
            out.append(f"### {title}")
            out.append("")
            out.append(header)
            out.append(sep)
            out.extend(_row(r) for r in rows)
            out.append("")

    displayed = {record.rel_path for rows in grouped.values() for record in rows}
    unclassified = [rec for rec in valid if rec.rel_path not in displayed]
    if unclassified:
        out.extend(["## 生命周期状态待核实", "", header, sep])
        out.extend(_row(rec) for rec in unclassified)
        out.append("")

    if skipped:
        out.append("## ⚠ 无法解析（已跳过，请运行 validate 修复）")
        out.append("")
        for r in skipped:
            out.append(f"- `{r.rel_path}` — {r.parse_error}")
        out.append("")

    return "\n".join(out).rstrip() + "\n"


def render_design_index(records: list[lib.DocRecord], path: Path, identity: IdentitySource | None) -> str:
    """Render the complete designs/INDEX.md including its fixed frontmatter."""
    content = f"{index_header('设计文档索引', path, identity)}\n{build_index(records)}"
    if path.parent.name == "designs" and (path.parent.parent / "feature-designs").is_dir():
        content += "\n[现行设计索引（按稳定 ID 查阅）](../feature-designs/INDEX.md)\n"
    return content


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="由 frontmatter 生成 INDEX.md")
    parser.add_argument("--root", type=Path, default=None, help="设计资产根目录（默认 .agents/agent-docs/feature-designs）")
    parser.add_argument("--check", action="store_true", help="仅检查是否过期，不写文件")
    args = parser.parse_args(argv)

    try:
        root = args.root or lib.repo_root()
        records = lib.iter_docs(root, None)
        index_path = root / lib.INDEX_FILE
        identity = None if args.check or index_path.exists() else git_identity(root)
        content = render_design_index(records, index_path, identity)

        import sync_documents
        issues = sync_documents.design_index_findings(root, content)
        if issues:
            for issue in issues:
                print(issue, file=sys.stderr)
            return 1 if args.check else 2

        if args.check:
            if not index_path.is_file():
                print("INDEX.md 不存在，需要生成。", file=sys.stderr)
                return 1
            current = index_path.read_text(encoding="utf-8")
            if current == content:
                print("✓ INDEX.md 已是最新。")
                return 0
            print("✗ INDEX.md 已过期，请运行：python .agents/skills/jw-design/scripts/generate_index.py", file=sys.stderr)
            return 1

        index_path.write_text(content, encoding="utf-8")
        print(f"✓ 已生成 {lib.INDEX_FILE}（{len([r for r in records if not r.parse_error])} 篇文档）。")
        return 0
    except Exception as exc:  # noqa: BLE001 - 顶层兜底
        print(f"内部错误：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

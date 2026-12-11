# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Validate module ownership and generate focused architecture navigation."""
from __future__ import annotations

from pathlib import Path
import re

import generate_index
import module_registry


def render_document_mapping(path, docs, designs, identity):
    """List each document once, retaining the provenance of its declared scope."""
    import sync_documents as sync

    registry = module_registry.module_registry(path.parent / "architecture/MODULES.yaml")
    legacy_path = path.parent / "architecture/LEGACY_MODULE_MAP.yaml"
    legacy, documents, renames = module_registry.legacy_module_mappings(legacy_path, registry)

    def code(value):
        fence = "`" * (max((len(run) for run in re.findall(r"`+", value)), default=0) + 1)
        return fence + sync.cell(value) + fence

    def target_label(target, contract=None):
        target = renames.get(target, target)
        if target in registry.modules:
            return registry.label(target)
        module_registry.validate_document_target(registry, target, contract)
        return target

    def associations(doc):
        logical = []
        history = list(sync.list_value(doc.metadata.get("legacy_module_refs"), doc.path, "legacy_module_refs"))
        declared = sync.list_value(doc.metadata.get("modules"), doc.path, "modules")
        reviewed = documents.get(doc.path.relative_to(path.parent).as_posix())
        source_decisions = {}
        if doc.path.is_relative_to(path.parent / "feature-designs"):
            source_decisions = doc.metadata.get("legacy_module_decisions", {})
            if not isinstance(source_decisions, dict):
                raise ValueError(f"{doc.path}: legacy_module_decisions must be a mapping")
            for reference, decision in source_decisions.items():
                if not isinstance(reference, str) or not isinstance(decision, dict):
                    raise ValueError(f"{doc.path}: invalid legacy module decision")
                disposition = decision.get("disposition")
                targets = decision.get("targets")
                if (disposition not in ("mapped", "not-applicable", "external")
                        or not isinstance(targets, list)
                        or bool(targets) != (disposition == "mapped")
                        or not isinstance(decision.get("reason"), str)
                        or not decision["reason"].strip()):
                    raise ValueError(f"{doc.path}: invalid legacy module decision for {reference}")
                for target in targets:
                    target_label(target, decision.get("source_contracts", {}).get(target))
                if disposition == "external":
                    owner, scope = decision.get("external_repository"), decision.get("external_scope")
                    if (not isinstance(owner, str) or not module_registry.SLUG_RE.fullmatch(owner)
                            or owner == registry.repository or not isinstance(scope, str) or not scope.strip()):
                        raise ValueError(f"{doc.path}: external legacy decision requires repository and scope")

        def apply_review(reference):
            decision = source_decisions.get(reference)
            if decision is None:
                if not reviewed or reference not in reviewed["references"]:
                    return False
                if module_registry.document_fingerprint(doc.text) != reviewed["source_sha256"]:
                    logical.append("待映射（文档已变更，需复核；原声明：" + code(reference) + "）")
                    return True
                decision = reviewed["references"][reference]
            if decision["disposition"] == "not-applicable":
                logical.append("不适用（辅助/治理范围）")
            elif decision["disposition"] == "external":
                logical.append("外仓引用（" + code(decision["external_repository"]) + "；范围：" + code(decision["external_scope"]) + "）")
            else:
                contracts = decision.get("source_contracts", {})
                targets = [target_label(target, contracts.get(target)) for target in decision["targets"]]
                logical.extend(code(target) + "（文档级关联）" for target in targets)
            return True

        if doc.path == path.parent / "feature-designs/migration-references.md" and not declared:
            logical.append("不适用（迁移导航）")
        if not declared:
            apply_review("<未声明>")
        if (reviewed or source_decisions) and doc.path.is_relative_to(path.parent / "feature-designs"):
            for reference in history:
                if reference not in declared:
                    apply_review(reference)
        for value in declared:
            key = value.strip().rstrip("/")
            repository, separator, identifier = key.partition("/")
            local = identifier if separator and repository == registry.repository else key
            if key in registry.modules:
                logical.append(code(registry.label(key)))
            elif apply_review(key):
                history.append(value)
            elif local in registry.modules:
                logical.append(code(registry.label(local)))
            elif local in renames and (not separator or repository == registry.repository):
                logical.append(code(target_label(local)) + "（逻辑模块更名）")
                history.append(value)
            elif key in legacy:
                entry = legacy[key]
                targets = [target_label(target) for target in entry["targets"]]
                if len(targets) == 1:
                    logical.append(code(targets[0]) + "（历史登记映射）")
                else:
                    candidates = "、".join(code(target) for target in sorted(targets))
                    logical.append("待映射（有歧义；原声明：" + code(value) + "；候选：" + candidates + "）")
                history.append(value)
            elif separator and repository in registry.imports and module_registry.SLUG_RE.fullmatch(identifier):
                # Preserve the qualified ID before and after the peer is delivered.
                logical.append(code(key) + "（外仓声明）")
            else:
                logical.append("待映射（原声明：" + code(value) + "）")
                history.append(value)
        if reviewed and reviewed.get("associations"):
            if module_registry.document_fingerprint(doc.text) != reviewed["source_sha256"]:
                logical.append("待映射（文档已变更，补充关联需复核）")
            else:
                for association in reviewed["associations"]:
                    logical.extend(code(target_label(target)) + "（文档级补充关联）" for target in association["targets"])
        scope = [code(value) + "（files）" for value in dict.fromkeys(sync.list_value(doc.metadata.get("files"), doc.path, "files"))]
        scope.extend(code(value) + "（历史模块声明）" for value in dict.fromkeys(history))
        return "<br>".join(dict.fromkeys(logical)) or "待映射（未声明）", "<br>".join(scope) or "—（未声明）"

    title = "文档总索引"
    lines = [generate_index.index_header(title, path, identity).rstrip(), "", "# " + title, "",
             "由 sync_documents.py 从源文档元数据自动生成；请修改源文档后重新生成，不手工维护。", "",
             "逻辑模块来自 modules，代码范围来自 files。历史模块声明保留旧名称或路径，不代表已核实的当前代码范围；待映射不按目录推断归属。", "",
             "每篇文档仅列一次，多模块与多路径表示该文档的关联范围，不推导路径的唯一所属模块。", "",
             "## 文档映射", "",
             "| 逻辑模块 | 代码路径及来源 | ID / 文档 | 类型 | 标题 | 作者 | 关联 D |",
             "|---|---|---|---|---|---|---|"]
    if legacy or documents:
        note = "旧声明的明确关系复用[历史登记映射](architecture/LEGACY_MODULE_MAP.yaml)，保留固定 Git 来源、原登记依据与歧义候选；不代表当前代码归属。"
        if documents:
            note += " 文档级关联、补充关联、不适用与外仓引用按具体文档记录，保留原文、代码路径及历史声明；源文档变化后需重新核对，不推广为目录全局别名。外仓未提供模块登记时只注明来源范围；跨仓新模块仅兼容已核实的旧登记版本。"
        if renames:
            note += " 已确认的逻辑模块更名由 module_renames 承接旧 ID，不改写冻结映射与源文档；具体文档的已核实职责关联优先。"
        lines[12:12] = [note, ""]
    unique_docs = {doc.path: doc for doc in docs}
    seen_anchors = set()
    for doc in sorted(unique_docs.values(), key=lambda item: item.path.relative_to(path.parent).as_posix()):
        logical, scope = associations(doc)
        # Existing links into root module groups still locate a related row.
        names = sync.document_modules(doc)
        for value in sync.list_value(doc.metadata.get("legacy_module_refs"), doc.path, "legacy_module_refs"):
            name = value.strip().rstrip("/")
            if sync._MODULE_PREFIX:
                name = name.removeprefix(sync._MODULE_PREFIX)
            if name:
                names.append(name)
        anchors = []
        for name in names:
            anchor = generate_index.module_anchor(name)
            if anchor not in seen_anchors:
                anchors.append(f'<a id="{anchor}"></a>')
                seen_anchors.add(anchor)
        logical = "".join(anchors) + logical
        lines.append("| " + logical + " | " + scope + " | " + sync.index_row(doc, path.parent, designs)[2:])
    if not unique_docs:
        lines.extend(["", "暂无文档。"])
    metadata = sync.read_document(path, path.parent).metadata if path.is_file() else {}
    historical = sync.list_value(metadata.get("legacy_module_anchors"), path, "legacy_module_anchors")
    if any(not re.fullmatch(r"module-[A-Za-z0-9_-]+", anchor) for anchor in historical):
        raise ValueError(f"{path}: legacy_module_anchors must contain module anchor IDs")
    unmatched = sorted(set(historical) - seen_anchors)
    if unmatched:
        lines.extend(["", "## 历史模块入口", "", "以下旧模块分组已无对应源条目，仅保留历史链接的定位入口，不补造文档或代码归属。", ""])
        lines.extend(f'<a id="{anchor}"></a>历史入口：{code(anchor)}。' for anchor in unmatched)
    return "\n".join(lines).rstrip() + "\n"


def planned_indexes(root, docs, designs, identity, sections=None):
    """Render only M navigation; existing indexes own the full document catalog."""
    import sync_documents as sync

    registry_path = root / "architecture/MODULES.yaml"
    if not registry_path.is_file():
        return {}
    registry = module_registry.module_registry(registry_path)
    grouped = {identifier: [] for identifier in registry.modules}
    for doc in docs:
        kind = doc.metadata.get("type")
        in_architecture = doc.path.relative_to(root).parts[0] == "architecture"
        is_main = in_architecture and (kind in ("overview", "architecture") or doc.path.name.casefold() in ("overview.md", "architecture.md"))
        declared = sync.list_value(doc.metadata.get("modules"), doc.path, "modules")
        if is_main:
            if not declared:
                raise ValueError(f"{doc.path}: M requires a registered local owner in modules[0]")
            owner = registry.resolve(declared[0])
            if owner not in registry.modules:
                raise ValueError(f"{doc.path}: M owner must belong to this repository")
            expected_kind = doc.path.stem.casefold() if doc.path.name.casefold() in ("overview.md", "architecture.md") else kind
            expected = root / "architecture" / Path(*registry.filename_chain(owner)) / (expected_kind + ".md")
            if doc.path.parts != expected.parts:
                raise ValueError(f"{doc.path}: architecture path does not match {expected}")
            if kind not in (None, expected_kind):
                raise ValueError(f"{doc.path}: M type must be {expected_kind}")
            if any(key in doc.metadata for key in ("stage", "status")):
                raise ValueError(f"{doc.path}: M does not enter the D lifecycle")
        if is_main:
            grouped[owner].append(doc)
        if doc.section == "testing":
            continue
        if doc.section == "reference" and not is_main and kind not in ("D", "F", "S", "B", "P", "development-plan"):
            continue
        for value in dict.fromkeys(declared):
            try:
                registry.resolve(value)
            except module_registry.UnavailableRegistryError:
                # Keep local validation available while the peer is still on develop.
                continue
            except module_registry.UnknownModuleError:
                if is_main:
                    raise
                # Existing D/F/S/P/B metadata migrates with its own type batch.
                continue
    if sections is not None and not sections.intersection({"architecture", "root"}):
        return {}
    m_index = root / "architecture/INDEX.md"
    lines = [generate_index.index_header("模块概览与架构索引", m_index, identity).rstrip(), "", "# 模块概览与架构索引", "",
             "仅列出模块概览与架构文档；完整文档按模块查阅[总索引](../INDEX.md)。", ""]
    for identifier in sorted(registry.modules):
        if not grouped[identifier]:
            continue
        title = registry.label(identifier)
        lines.extend([f"## {sync.cell(title)}", "", "| 文档 | 类型 | 标题 | 作者 |", "|---|---|---|---|"])
        for doc in sorted(grouped[identifier], key=lambda item: item.path.as_posix()):
            data = doc.metadata
            lines.append("| " + " | ".join([
                f"[{sync.cell(data.get('id', doc.path.stem))}]({sync.relative_link(doc.path, m_index.parent)})",
                sync.cell(data.get("type", doc.section)), sync.cell(data.get("title")),
                sync.cell(sync.public_author(data.get("author") or data.get("owner"))) if isinstance(data.get("author") or data.get("owner"), str) else "—",
            ]) + " |")
        lines.append("")
    return {m_index: "\n".join(lines).rstrip() + "\n"}

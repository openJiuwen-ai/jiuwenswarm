#!/usr/bin/env python3
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""校验所有 design.md 的 frontmatter 与命名 / 位置不变量（只读，绝不写文件）。

用法：
    python .agents/skills/jw-design/scripts/validate_frontmatter.py            # 校验全仓
    python .agents/skills/jw-design/scripts/validate_frontmatter.py --stage active
    python .agents/skills/jw-design/scripts/validate_frontmatter.py --json     # 机器可读输出（供 AI / 钩子）
    python .agents/skills/jw-design/scripts/validate_frontmatter.py --document <新 D 主文档>

默认检查既有资料的已声明事实，历史缺失字段仅告警；--document 仅对选定新 D 严格要求完整字段。

退出码：0 = 无 ERROR（可能有 WARN）；1 = 存在 ERROR；2 = 内部失败。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# Read-only imports must not create cache files beside the shared helpers.
sys.dont_write_bytecode = True

import lib_frontmatter as lib
from module_registry import module_registry, UnknownModuleError, UnavailableRegistryError
from document_identity import valid_email


class Finding:
    __slots__ = ("rel_path", "level", "code", "message")

    def __init__(self, rel_path: str, level: str, code: str, message: str):
        self.rel_path = rel_path
        self.level = level  # "ERROR" | "WARN"
        self.code = code
        self.message = message

    def as_dict(self) -> dict[str, str]:
        return {
            "file": self.rel_path,
            "level": self.level,
            "code": self.code,
            "message": self.message,
        }


def _check_doc(
    rec: lib.DocRecord, all_ids: set[str] | dict[str, dict], findings: list[Finding],
    strict: bool = False, root: Path | None = None,
    external_designs: dict[Path, dict[str, dict]] | None = None,
) -> None:
    """对单个文档累加 findings。"""

    def err(code: str, msg: str) -> None:
        findings.append(Finding(rec.rel_path, "ERROR", code, msg))

    def warn(code: str, msg: str) -> None:
        findings.append(Finding(rec.rel_path, "WARN", code, msg))

    missing = err if strict else warn
    flat_history = rec.path.parent.name == rec.stage_dir
    # 文件夹命名
    if rec.folder_id is None and not (flat_history and not strict):
        err("folder-name", f"文件夹名 '{rec.folder}' 不符合类型、原时间和主题组成的 D 目录或有证据的历史 D/SDD 规范")

    # 解析失败则无法继续逐字段校验
    if rec.parse_error:
        err("frontmatter", rec.parse_error)
        return

    fm = rec.fm
    original = None
    if not strict and root is not None:
        try:
            original = lib.historical_design_source(rec.path, fm, root)
        except (ValueError, TypeError) as exc:
            err("historical-migration", str(exc))
    source_history = original is not None

    def preserved_reference(target: object, field: str) -> bool:
        declared = original.get(field, []) if original is not None else []
        return isinstance(target, str) and target in (declared if isinstance(declared, list) else [declared])
    try:
        lib.validate_display_name_topic(rec.folder, "D")
    except ValueError as exc:
        err("topic-content", str(exc))
    try:
        modules = fm.get("modules")
        if modules is None:
            modules = []
        if not isinstance(modules, list):
            raise ValueError("modules must be a list of registered logical module references")
        if not modules:
            warn("modules-missing", "D 可不关联模块；未声明关联，不推断模块归属")
        registry = module_registry()
        for module in modules:
            try:
                registry.resolve(module)
            except (UnknownModuleError, UnavailableRegistryError) as exc:
                historical_modules = original.get("modules", []) if original is not None else []
                preserved = (isinstance(module, str) and isinstance(historical_modules, list)
                             and module in historical_modules)
                report = warn if preserved else err
                report("modules-registry", str(exc))
    except ValueError as exc:
        err("modules-registry", str(exc))

    def declared_text(key: str) -> str:
        value = fm.get(key)
        if value is None:
            return ""
        if not isinstance(value, str):
            err(f"{key}-format", f"{key} 必须为字符串；历史未知值使用 null")
            return ""
        return value

    # 必填字段
    required_fields = (*lib.REQUIRED_FIELDS, "type") if strict else lib.REQUIRED_FIELDS
    for key in required_fields:
        if key == "author" and fm.get("author") is None and fm.get("author_note") and not strict:
            continue
        if key not in fm or fm[key] in (None, "", []):
            report = err if key in ("id", "title") else missing
            report("missing-field", f"缺少字段 '{key}'；历史未知值不补造")

    if fm.get("type") is not None and fm["type"] != "D":
        err("type-format", "type 必须为 D；历史未记录的类型不补造")
    title = fm.get("title")
    if title is not None and (not isinstance(title, str) or not title.strip()):
        err("title-format", "title 必须为非空标题字符串")
    # id
    doc_id = declared_text("id")
    migrated_history = source_history and not flat_history
    legacy_id = (flat_history or migrated_history) and not strict and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", doc_id)
    if doc_id and not (lib.ID_RE.fullmatch(doc_id) or legacy_id):
        err("id-format", f"id '{doc_id}' 不符合历史 SDD、分钟标识或保留的原日级标识规范")
    if strict:
        try:
            original_minute = lib.identifier_minute(doc_id, "D")
        except ValueError:
            original_minute = None
        if original_minute is None or len(original_minute) != 12:
            err("id-format", "新 D 必须使用 D-YYYYMMDD-HHMM-<slug>")
    if strict and doc_id.startswith("D-"):
        try:
            topic = lib.declared_path_topic(fm) or lib.identifier_topic(doc_id, "D")
            expected = f"D_{original_minute[:8]}_{original_minute[8:]}_{topic}" if original_minute else None
            historical_fields = ("path_date", "path_date_note", "path_time", "path_time_note", "renamed_at")
            if (fm.get("id_time_basis") == "normalization" or any(key in fm for key in historical_fields)
                    or rec.folder != expected):
                err("folder-name", "新 D 必须使用真实创建分钟和主题组成的目录，模块关联在 modules 声明，不使用历史迁移例外")
        except (TypeError, ValueError) as exc:
            err("folder-name", str(exc))
    elif "path_topic" in fm:
        try:
            lib.declared_path_topic(fm)
            if flat_history or not rec.folder.startswith("D_") or (
                root is not None and not lib.design_path_matches(rec.path, fm, root)
            ):
                err("folder-name", "D 目录须与声明的 path_topic 及原时间来源一致；模块关联独立校验")
        except (TypeError, ValueError) as exc:
            err("folder-name", str(exc))
    if doc_id.startswith("D-"):
        try:
            lib.identifier_minute(doc_id, "D")
        except ValueError:
            err("id-format", "D 标识包含非法日历时间")
    if doc_id and rec.folder_id and doc_id != rec.folder_id:
        err("id-folder", f"frontmatter id '{doc_id}' 与文件夹号 '{rec.folder_id}' 不一致")

    # slug
    slug = declared_text("slug")
    if slug and not lib.SLUG_RE.match(slug):
        err("slug-format", f"slug '{slug}' 不符合 kebab-case 规范")
    if slug and rec.folder_slug and slug != rec.folder_slug:
        err("slug-folder", f"frontmatter slug '{slug}' 与文件夹 slug '{rec.folder_slug}' 不一致")

    # stage（必须等于所在目录）
    stage = declared_text("stage")
    if stage and stage not in lib.STAGES:
        err("stage-value", f"stage '{stage}' 非法（应为 {'/'.join(lib.STAGES)}）")
    if stage and stage != rec.stage_dir:
        err("stage-dir", f"stage '{stage}' 与所在目录 '{rec.stage_dir}' 不一致")

    # status（必须属于该 stage）
    status = declared_text("status")
    historical_status = (source_history and status == original.get("status")
                         and fm.get("stage") == original.get("stage"))
    if status and status not in lib.ALL_STATUSES:
        report = warn if historical_status else err
        report("status-value", f"status '{status}' 不是已知状态，保留原稿记录")
    elif status and rec.stage_dir in lib.STATUS_BY_STAGE:
        allowed = lib.STATUS_BY_STAGE[rec.stage_dir]
        if status not in allowed:
            report = warn if historical_status else err
            report(
                "status-stage",
                f"status '{status}' 不允许出现在 {rec.stage_dir}/（允许：{', '.join(allowed)}）",
            )

    # 日期
    dates = {}
    for key in ("created", "updated", "approved-date", "archived-date"):
        dates[key] = lib.as_date(fm.get(key))
        if fm.get(key) not in (None, "") and dates[key] is None:
            err("date-format", f"{key} 不是合法的 YYYY-MM-DD 日期")
    created, updated = dates["created"], dates["updated"]
    if created and updated and updated < created:
        err("date-order", f"updated ({updated}) 早于 created ({created})")

    # Preserve optional version fields in legacy documents; new reviews use dates.
    if fm.get("version") is not None:
        version = fm["version"]
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            err("version", f"version 必须为 ≥1 的整数，当前为 {version!r}")

    # domain
    domain = declared_text("domain")
    if domain and domain not in lib.DOMAINS:
        err("domain", f"domain '{domain}' 不在受控词表内（{', '.join(lib.DOMAINS)}）")

    # Author identifies the Git account that created the document.
    if "author_pending" in fm:
        err("pending-author", "请先运行文档同步，确认创建者署名并完成模板填写")
    email = fm.get("author_email")
    if strict and not email:
        err("missing-author-email", "新建设计文档须填写创建者的 author_email")
    elif email is not None and not valid_email(email):
        err("author-email-format", "author_email 应为有效邮箱，历史未知时可留空为 null")
    author = fm.get("author")
    if author is not None and (not isinstance(author, str) or not author.strip()):
        err("author-format", "author 必须为非空 Git 账号；历史未知作者使用 null 并说明原因")

    # A missing historical fact differs from an explicitly malformed declaration.
    reviewers = fm.get("reviewers")
    if reviewers is not None and (
        not isinstance(reviewers, list)
        or any(not isinstance(person, str) or not person.strip() for person in reviewers)
    ):
        err("reviewers-format", "reviewers 必须为真实参与者的非空字符串列表或 null")
    elif status in lib.REVIEWERS_REQUIRED_STATUSES and not reviewers:
        missing("reviewers", f"status '{status}' 缺少真实 reviewers；历史缺口不补造")

    # approved-date：已批准，或已进入 active/archive，必须有合法 approved-date
    needs_approved = status == "approved" or rec.stage_dir in ("active", "archive")
    if needs_approved:
        if fm.get("approved-date") in (None, ""):
            missing("approved-date", "缺少实际 approved-date；不从目录或实现推断审批日期")

    # Archival metadata is shared; implementation facts belong to feature records.
    if rec.stage_dir == "archive":
        if fm.get("archived-date") in (None, ""):
            missing("archived-date", "缺少 archived-date；历史日期不补造")

        impl = fm.get("implementation")
        if isinstance(impl, dict):
            impl_status = impl.get("status")
            if impl_status is not None and not isinstance(impl_status, str):
                err("implementation", "implementation.status 必须为字符串或 null")
                impl_status = None
            if not impl_status:
                missing("implementation", "历史 implementation.status 未记录")
            elif impl_status not in lib.IMPLEMENTATION_STATUSES:
                err(
                    "implementation",
                    f"implementation.status '{impl_status}' 非法（{', '.join(lib.IMPLEMENTATION_STATUSES)}）",
                )


    # Resolve local identities and explicitly qualified repositories without network access.
    def check_reference(target: object, field: str) -> None:
        try:
            lookup = target
            preserved = preserved_reference(target, field)
            if preserved and target.startswith("jiuwenclaw/"):
                lookup = "jiuwenswarm/" + target.split("/", 1)[1]
            exists = lib.design_reference_exists(lookup, all_ids, root, external_designs)
            # Old unqualified links can denote a peer's preserved identity.
            # New documents still require explicit repository qualification.
            if preserved and exists is False and isinstance(lookup, str) and "/" not in lookup:
                for repository_name in ("agent-core", "jiuwenswarm"):
                    if lib.design_reference_exists(
                        repository_name + "/" + lookup, all_ids, root, external_designs
                    ) is True:
                        exists = True
                        break
        except ValueError as exc:
            err("ref-format", f"{field}: {exc}")
            return
        if exists is False:
            report = warn if preserved else err
            report("ref-missing", f"{field} 指向的 {target} 在可读设计资产中不存在")
        elif exists is None:
            warn("ref-external", f"{field} 的外仓目标 {target} 尚未在当前可读版本交付")

    for key in ("supersedes", "superseded-by"):
        try:
            references = lib.replacement_references(fm, key)
        except ValueError as exc:
            err("ref-format", str(exc))
            continue
        for target in references:
            check_reference(target, key)
    related = fm.get("related")
    if related is not None:
        if not isinstance(related, list):
            err("ref-format", "related 必须为 id 列表")
        else:
            for target in related:
                check_reference(target, "related")


def _section_is_empty(body: str, heading_keyword: str) -> bool:
    """判断正文中含 heading_keyword 的章节到下一个 ## 之间是否为空 / 仅占位。"""
    lines = body.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.lstrip().startswith("#") and heading_keyword in line:
            start = i + 1
            break
    if start is None:
        return True  # 连章节都没有
    content: list[str] = []
    for line in lines[start:]:
        if line.lstrip().startswith("## "):
            break
        stripped = line.strip()
        # 跳过空行、子标题、占位符（<...> / TODO / 待填）
        if not stripped or stripped.startswith("#"):
            continue
        if re.fullmatch(r"[<（(].*[>）)]", stripped):
            continue
        if re.search(r"TODO|待填|待补充|TBD", stripped, re.IGNORECASE):
            continue
        content.append(stripped)
    return not content


def _check_repo(records: list[lib.DocRecord], findings: list[Finding], root: Path | None) -> None:
    """跨文档校验：id 唯一性 + REGISTRY 对账。"""
    # id 唯一性（按 frontmatter id；解析失败的文档跳过）
    seen: dict[str, str] = {}
    for rec in records:
        if rec.parse_error:
            continue
        doc_id = lib.coerce_str(rec.fm.get("id", "")) if "id" in rec.fm else ""
        if not doc_id:
            continue
        if doc_id in seen:
            prev = seen[doc_id]
            findings.append(
                Finding(
                    rec.rel_path,
                    "ERROR",
                    "id-duplicate",
                    f"id '{doc_id}' 与 {prev} 重复",
                )
            )
        else:
            seen[doc_id] = rec.rel_path

    designs = {rec.fm["id"]: rec.fm for rec in records
               if not rec.parse_error and isinstance(rec.fm.get("id"), str)}
    try:
        lib.design_identity_catalog(designs)
    except ValueError as exc:
        findings.append(Finding("INDEX.md", "ERROR", "design-alias", str(exc)))
    else:
        for identifier, message in lib.replacement_link_findings(designs, root):
            findings.append(Finding(seen[identifier], "ERROR", "replacement-link", message))

    # REGISTRY 对账
    registry_ids, reg_warns = lib.load_registry(root)
    for w in reg_warns:
        findings.append(Finding(lib.REGISTRY_FILE, "WARN", "registry", w))
    if registry_ids:
        # 台账内部：无重复 + 单调递增
        if len(set(registry_ids)) != len(registry_ids):
            findings.append(
                Finding(lib.REGISTRY_FILE, "ERROR", "registry-dup", "台账存在重复 id")
            )
        nums = [int(i.split("-")[1]) for i in registry_ids]
        if nums != sorted(nums):
            findings.append(
                Finding(lib.REGISTRY_FILE, "ERROR", "registry-order", "台账 id 未严格升序排列")
            )
        # 每个文件夹 id 必须已登记
        reg_set = set(registry_ids)
        for rec in records:
            fid = rec.folder_id
            if fid and fid.startswith("SDD-") and fid not in reg_set:
                historical = root is not None and lib.historical_design_migration(rec.path, rec.fm, root)
                findings.append(
                    Finding(rec.rel_path, "WARN" if historical else "ERROR", "registry-missing",
                            f"{fid} 未登记在冻结的历史编号台账；不自动补号")
                )


@lib.validation_operation
def run(root: Path | None, stage: str | None, document: Path | None = None):
    module_registry()
    # 始终基于全仓扫描计算 id 集合与跨仓校验，避免 --stage 过滤导致误判
    root = (root or lib.repo_root()).resolve()
    all_records = lib.iter_docs(root, None)
    selected = document.resolve() if document else None
    if selected and (not selected.is_relative_to(root) or selected not in {r.path.resolve() for r in all_records}):
        raise ValueError("--document must select a managed D inside the design root")
    all_ids = {record.fm["id"]: record.fm for record in all_records
               if not record.parse_error and isinstance(record.fm.get("id"), str)}
    records = all_records if stage is None else [r for r in all_records if r.stage_dir == stage]
    if selected and selected not in {r.path.resolve() for r in records}:
        raise ValueError("--document is outside the selected --stage")
    findings: list[Finding] = []
    external_designs: dict[Path, dict[str, dict]] = {}
    for rec in records:
        _check_doc(rec, all_ids, findings, rec.path.resolve() == selected, root, external_designs)
    _check_repo(all_records, findings, root)
    return records, findings

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""swarm-design-docs 共享库：扫描 / 解析 design.md 的 frontmatter，并集中定义 Schema 常量。

被 validate_frontmatter.py 与 generate_index.py 复用。无副作用、仅依赖标准库 + PyYAML。
All document paths are relative to the design asset root, overridable with --root.
"""

from __future__ import annotations

import datetime as _dt
from contextvars import ContextVar
from copy import deepcopy
from functools import wraps
import re
import subprocess

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_VALIDATION_CACHE: ContextVar[dict | None] = ContextVar("document_validation_cache", default=None)


def cached_validation(namespace: str, key: object, compute):
    """Reuse successful reads/derivations only inside an active preflight."""
    cache = _VALIDATION_CACHE.get()
    if cache is None:
        return compute()
    identity = (namespace, key)
    if identity not in cache:
        cache[identity] = compute()
    return cache[identity]


def validation_operation(function):
    """Bound caches to one operation, including exceptional exits."""
    @wraps(function)
    def run(*args, **kwargs):
        if _VALIDATION_CACHE.get() is not None:
            return function(*args, **kwargs)
        token = _VALIDATION_CACHE.set({})
        try:
            return function(*args, **kwargs)
        finally:
            _VALIDATION_CACHE.reset(token)
    return run


def _path_key(path: Path) -> str:
    # Preserve spelling/casing for path diagnostics and include cwd for relative paths.
    return str(path.absolute())


def resolve_path(path: Path) -> Path:
    return cached_validation("resolve", _path_key(path), path.resolve)


def read_text(path: Path) -> str:
    return cached_validation("text", _path_key(path), lambda: path.read_text(encoding="utf-8"))


def file_exists(path: Path) -> bool:
    return cached_validation("exists", _path_key(path), path.exists)


def is_file(path: Path) -> bool:
    return cached_validation("is-file", _path_key(path), path.is_file)


class UniqueKeySafeLoader(yaml.SafeLoader):
    """Reject duplicate explicit keys while preserving aliases and merge overrides."""

    def __init__(self, stream):
        super().__init__(stream)
        self._checked_mappings: set[yaml.MappingNode] = set()

    def flatten_mapping(self, node):
        # Merge expansion mutates nodes, including referenced anchors. Check each
        # original mapping once, before inherited keys are added by SafeLoader.
        if node not in self._checked_mappings:
            self._checked_mappings.add(node)
            seen = {}
            for key_node, _ in node.value:
                key = "<<" if key_node.tag == "tag:yaml.org,2002:merge" else self.construct_object(key_node)
                try:
                    duplicate = key in seen
                    seen[key] = key_node
                except TypeError:
                    continue  # SafeLoader reports unsupported, unhashable keys.
                if duplicate:
                    raise yaml.constructor.ConstructorError(
                        "while constructing a mapping", node.start_mark,
                        f"duplicate YAML key {key!r}", key_node.start_mark,
                    )
        super().flatten_mapping(node)

    def construct_yaml_timestamp(self, node):
        try:
            if not self.timestamp_regexp.match(node.value):
                raise ValueError("expected an ISO date or timestamp")
            return super().construct_yaml_timestamp(node)
        except (ValueError, OverflowError) as exc:
            raise yaml.constructor.ConstructorError(
                "while constructing a timestamp", node.start_mark,
                f"invalid YAML timestamp {node.value!r}: {exc}", node.start_mark,
            ) from exc


UniqueKeySafeLoader.add_constructor("tag:yaml.org,2002:timestamp", UniqueKeySafeLoader.construct_yaml_timestamp)


def load_yaml(text: str) -> Any:
    """Load metadata without silently replacing an explicitly repeated field."""
    if _VALIDATION_CACHE.get() is None:
        return yaml.load(text, Loader=UniqueKeySafeLoader)
    return deepcopy(cached_validation("yaml", text, lambda: yaml.load(text, Loader=UniqueKeySafeLoader)))


# --------------------------------------------------------------------------- #
# Schema 常量（与 plan / CONTRIBUTING.md 的 Frontmatter Schema 一一对应）
# --------------------------------------------------------------------------- #

STAGES: tuple[str, ...] = ("proposals", "active", "archive")

# status 枚举 ↔ stage 映射（顺序即索引内的展示顺序）
STATUS_BY_STAGE: dict[str, tuple[str, ...]] = {
    "proposals": ("draft", "in-review", "changes-requested", "approved", "rejected"),
    "active": ("in-development", "on-hold"),
    "archive": ("shipped", "superseded", "abandoned"),
}

ALL_STATUSES: tuple[str, ...] = tuple(
    s for stage in STAGES for s in STATUS_BY_STAGE[stage]
)

# 顶部必填字段（implementation / *-date 等为「条件必填」，在校验器内按规则单独判断）
REQUIRED_FIELDS: tuple[str, ...] = (
    "id",
    "title",
    "slug",
    "status",
    "stage",
    "author",
    "created",
    "updated",
    "domain",
)

# draft 之外的所有状态都已进入评审，要求 reviewers 非空
REVIEWERS_REQUIRED_STATUSES: frozenset[str] = frozenset(
    s for s in ALL_STATUSES if s != "draft"
)

DOMAINS: tuple[str, ...] = (
    "memory",
    "scheduler",
    "messaging",
    "protocol",
    "harness",
    "security",
    "observability",
    "core",
    "tooling",
)

IMPLEMENTATION_STATUSES: tuple[str, ...] = (
    "not-started",
    "in-progress",
    "shipped",
    "partially-shipped",
    "abandoned",
)

ID_RE = re.compile(r"^(?:SDD-\d{4}|D-\d{8}-\d{4}-[a-z0-9]+(?:-[a-z0-9]+)*)$")
SLUG_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
FOLDER_RE = re.compile(r"^(SDD-\d{4}|D-\d{8}-\d{4})-([a-z0-9]+(?:-[a-z0-9]+)*)$")

REGISTRY_FILE = "REGISTRY.md"
INDEX_FILE = "INDEX.md"
DESIGN_FILE = "design.md"

# 各 stage 目录对应的文档文件名
DOC_FILE_BY_STAGE: dict[str, str] = {
    "proposals": DESIGN_FILE,
    "active": DESIGN_FILE,
    "archive": DESIGN_FILE,
}

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*(?:\n|$)", re.DOTALL)


# --------------------------------------------------------------------------- #
# 数据结构
# --------------------------------------------------------------------------- #


@dataclass
class DocRecord:
    """Store the scan result for a single design document."""

    path: Path  # 文档绝对路径
    rel_path: str  # 相对仓库根（用于报告 / 索引链接），始终用 "/" 分隔
    stage_dir: str  # 所在顶层目录名（proposals/active/archive）
    folder: str  # Stable legacy or timestamp-based design folder name.
    folder_id: str | None  # New IDs include the topic to distinguish same-minute designs.
    folder_slug: str | None  # 由文件夹名解析出的 slug；不合规则为 None
    doc_file: str  # Design document filename.
    body: str = ""  # frontmatter 之后的正文
    fm: dict[str, Any] = field(default_factory=dict)  # 解析出的 frontmatter
    parse_error: str | None = None  # 解析失败原因；非 None 时 fm 不可信


# --------------------------------------------------------------------------- #
# 解析 / 扫描
# --------------------------------------------------------------------------- #


def repo_root() -> Path:
    """Return the integrated design asset root independently of the working directory."""
    return Path(__file__).resolve().parents[3] / "agent-docs/designs"



def uses_display_layout(root: Path) -> bool:
    """Distinguish normalized D directories from supported legacy layouts."""
    return any(root.glob("*/D_*/design.md"))


def split_frontmatter(text: str) -> tuple[str | None, str]:
    """拆出 (frontmatter 原文, 正文)。无 frontmatter 时返回 (None, 全文)。"""
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return None, text
    return m.group(1), text[m.end():]


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str, str | None]:
    """解析 frontmatter 文本。

    返回 (fm_dict, body, error)。error 非 None 时 fm_dict 为空。
    """
    raw, body = split_frontmatter(text)
    if raw is None:
        return {}, body, "缺少 YAML frontmatter（文件需以 '---' 开头）"
    try:
        data = load_yaml(raw)
    except yaml.YAMLError as exc:  # noqa: BLE001 - 转成可读消息
        return {}, body, f"frontmatter YAML 解析失败：{exc}"
    if data is None:
        return {}, body, "frontmatter 为空"
    if not isinstance(data, dict):
        return {}, body, "frontmatter 顶层必须是键值映射"
    return data, body, None


def iter_docs(root: Path | None = None, stage: str | None = None) -> list[DocRecord]:
    """Read legacy and D-prefixed designs from the supported lifecycle stages.

    A supplied stage restricts discovery to that stage. Each folder contains
    design.md, and results are ordered by stage and folder name.
    """
    root = root or repo_root()
    stages = (stage,) if stage else STAGES
    records: list[DocRecord] = []
    for stage_dir in stages:
        base = root / stage_dir
        if not base.is_dir():
            continue
        doc_file = DOC_FILE_BY_STAGE.get(stage_dir, DESIGN_FILE)
        for folder_path in sorted(p for p in base.iterdir() if p.is_dir()):
            doc_path = folder_path / doc_file
            if not doc_path.is_file():
                # 没有对应文档文件的文件夹由校验器单独报告，这里跳过非候选目录
                if not folder_path.name.startswith(("SDD-", "D-", "D_")):
                    continue
            folder = folder_path.name
            fm_match = FOLDER_RE.match(folder)
            folder_id = None
            if fm_match:
                folder_id = folder if folder.startswith("D-") else fm_match.group(1)
            folder_slug = fm_match.group(2) if fm_match else None
            rec = DocRecord(
                path=doc_path,
                rel_path=str(doc_path.relative_to(root)).replace("\\", "/"),
                stage_dir=stage_dir,
                folder=folder,
                folder_id=folder_id,
                folder_slug=folder_slug,
                doc_file=doc_file,
            )
            if not doc_path.is_file():
                rec.parse_error = f"文件夹缺少 {doc_file}"
            else:
                text = doc_path.read_text(encoding="utf-8")
                fm, body, err = parse_frontmatter(text)
                rec.fm, rec.body, rec.parse_error = fm, body, err
                if root.name == "designs" and not err:
                    try:
                        matches = design_path_matches(doc_path, fm, root)
                    except ValueError:
                        matches = False
                    if matches:
                        rec.folder_id = fm.get("id")
                        rec.folder_slug = fm.get("slug")
            records.append(rec)
    records.sort(key=lambda r: (STAGES.index(r.stage_dir), r.folder))
    return records


def load_registry(root: Path | None = None) -> tuple[list[str], list[str]]:
    """解析 REGISTRY.md 的 id 列。

    返回 (ids_in_file_order, warnings)。文件缺失返回 ([], [warning])。
    仅提取每行第一列中匹配 ^SDD-\\d{4}$ 的单元格，对表格写法宽容。
    """
    root = root or repo_root()
    path = root / REGISTRY_FILE
    history = root.parent / "history/document-governance/sdd-id-registry.md"
    if root.name == "designs" and history.is_file():
        path = history
    if not path.is_file():
        return [], [f"未找到 {REGISTRY_FILE}（历史台账缺失；新文档使用分钟时间标识）"]
    ids: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        first = line.strip("|").split("|", 1)[0].strip().strip("`")
        if ID_RE.match(first):
            ids.append(first)
    return ids, []


def as_date(value: Any) -> _dt.date | None:
    """把 frontmatter 中的日期（PyYAML 可能已解析为 date，或仍是字符串）转为 date。

    非法返回 None。
    """
    if isinstance(value, _dt.date) and not isinstance(value, _dt.datetime):
        return value
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, str):
        try:
            return _dt.date.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def coerce_str(value: Any) -> str:
    """把标量安全转为字符串用于正则比较（日期等会被还原为 ISO 文本）。"""
    if isinstance(value, _dt.date):
        return value.isoformat()
    return str(value)


RETIRED_REPOSITORIES = {"jiuwenclaw": "jiuwenswarm"}


def legacy_identifiers(metadata: dict[str, Any]) -> list[str]:
    """Expose preserved document and directory identities without treating them as current IDs."""
    identifiers = []
    for key in ("legacy_id", "legacy_directory_id"):
        value = metadata.get(key)
        if value in (None, ""):
            continue
        if not isinstance(value, str):
            raise ValueError(f"{key} must be a string or null")
        if value not in identifiers:
            identifiers.append(value)
    return identifiers


def reference_parts(identifier: str) -> tuple[str | None, str]:
    """Parse a local or repository-qualified current/legacy design identifier."""
    if not isinstance(identifier, str):
        raise ValueError("design reference must be a string")
    parts = identifier.split("/")
    valid = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
    if len(parts) not in (1, 2) or any(not valid.fullmatch(part) for part in parts):
        raise ValueError(f"invalid design reference {identifier!r}")
    if len(parts) == 2 and parts[0].casefold() in RETIRED_REPOSITORIES:
        current = RETIRED_REPOSITORIES[parts[0].casefold()]
        raise ValueError(
            f"retired repository qualifier {parts[0]!r}; use {current + '/' + parts[1]!r} "
            "in active design references and preserve the original in legacy fields"
        )
    return (None, parts[0]) if len(parts) == 1 else (parts[0], parts[1])


def design_identity_catalog(designs: dict[str, dict]) -> dict[str, dict]:
    """Resolve current IDs and historical aliases to one unambiguous document."""
    identities = {}
    for name, metadata in designs.items():
        identifier = metadata.get("id", name)
        for alias in [name, identifier, *legacy_identifiers(metadata)]:
            if not isinstance(alias, str) or not alias:
                raise ValueError("design identity must be a nonempty string")
            if alias in identities and identities[alias] is not metadata:
                previous = identities[alias].get("id", alias)
                raise ValueError(f"ambiguous design identity {alias!r}: {previous!r} and {identifier!r}")
            identities[alias] = metadata
    return identities


def design_reference_catalog(
    identifier: str, local_designs: set[str] | dict[str, dict], design_root: Path | None = None,
    external_designs: dict[Path, dict[str, dict]] | None = None,
) -> tuple[str, set[str] | dict[str, dict] | None]:
    """Find the target and its repository catalog, or None for unavailable history."""
    repository, target = reference_parts(identifier)

    def resolve(catalog):
        if isinstance(catalog, dict):
            document = design_identity_catalog(catalog).get(target)
            if document is not None:
                return document.get("id", target), catalog
        return target, catalog

    if repository is None:
        return resolve(local_designs)
    if design_root is None:
        return target, None
    design_root = resolve_path(design_root)
    conventional = design_root.parts[-3:] == (".agents", "agent-docs", "designs")
    repo = design_root.parents[2] if conventional else design_root.parent
    if repository == repo.name:
        return resolve(local_designs)
    external_root = repo.parent / repository / ".agents/agent-docs/designs"
    if not external_root.is_dir():
        return target, None
    cache = external_designs if external_designs is not None else {}
    if external_root not in cache:
        catalog = {}
        for record in iter_docs(external_root):
            if record.parse_error:
                raise ValueError(f"{record.path}: {record.parse_error}")
            record_id = record.fm.get("id")
            if record.fm.get("type", "D") != "D" or not isinstance(record_id, str):
                continue
            identifiers = [record_id, *legacy_identifiers(record.fm)]
            if not uses_display_layout(external_root):
                identifiers.append(record.folder)
            for name in identifiers:
                if name in catalog and catalog[name] is not record.fm:
                    raise ValueError(f"{external_root}: ambiguous design identity {name}")
                catalog[name] = record.fm
        cache[external_root] = catalog
    return resolve(cache[external_root])


def design_reference_exists(
    identifier: str, local_ids: set[str] | dict[str, dict], design_root: Path | None = None,
    external_designs: dict[Path, dict[str, dict]] | None = None,
) -> bool | None:
    """Resolve available local checkouts; None means an external checkout is unavailable."""
    target, catalog = design_reference_catalog(identifier, local_ids, design_root, external_designs)
    return None if catalog is None else target in catalog


def replacement_references(metadata: dict[str, Any], field_name: str) -> list[str]:
    """Read scalar history and multi-design replacements without rewriting either form."""
    value = metadata.get(field_name)
    if value is None or value == "":
        return []
    values = [value] if isinstance(value, str) else value
    if not isinstance(values, list) or any(
        not isinstance(item, str) or not item for item in values
    ):
        raise ValueError(f"{field_name} must be a full design identity, a list of identities or null")
    for identifier in values:
        try:
            reference_parts(identifier)
        except ValueError as exc:
            raise ValueError(f"{field_name}: {exc}") from exc
    if len(values) != len(set(values)):
        raise ValueError(f"{field_name} contains duplicate design identities")
    return values


def replacement_link_findings(
    designs: dict[str, dict], design_root: Path | None,
    external_designs: dict[Path, dict[str, dict]] | None = None,
) -> list[tuple[str, str]]:
    """Check local reciprocal replacement edges; field and target checks stay with callers."""
    issues = []
    external_designs = external_designs if external_designs is not None else {}
    for identifier, metadata in designs.items():
        for field_name, reverse in (("supersedes", "superseded-by"), ("superseded-by", "supersedes")):
            try:
                references = replacement_references(metadata, field_name)
            except ValueError:
                continue  # The field validator reports malformed or duplicate references.
            seen_targets = set()
            for reference in references:
                try:
                    target, catalog = design_reference_catalog(reference, designs, design_root, external_designs)
                except ValueError:
                    continue  # The target validator reports unreadable or ambiguous catalogs.
                if catalog is not None and target in catalog:
                    identity = (id(catalog), target)
                    if identity in seen_targets:
                        issues.append((identifier, f"{field_name} contains duplicate design target {target!r} through aliases"))
                        continue
                    seen_targets.add(identity)
                if catalog is not designs or target not in designs:
                    continue  # External or missing targets follow the existing reference checks.
                if target == identifier:
                    issues.append((identifier, f"{field_name} must not replace the same design {identifier!r}"))
                    continue
                try:
                    backlinks = replacement_references(designs[target], reverse)
                    resolved = [
                        design_reference_catalog(backlink, designs, design_root, external_designs)
                        for backlink in backlinks
                    ]
                except ValueError:
                    continue  # The target's own field validator reports this malformed value.
                if not any(key == identifier and owner is designs for key, owner in resolved):
                    issues.append((
                        identifier,
                        f"{field_name} target {target!r} must declare {reverse} backlink to {identifier!r}",
                    ))
    return issues


def identifier_minute(identifier: str, kind: str) -> str | None:
    """Read minute IDs and preserved historical day IDs without changing either."""
    pattern = (
        r"D-(\d{8})-(?:(\d{4})-)?[a-z0-9]+(?:-[a-z0-9]+)*"
        if kind == "D" else rf"{kind}_(\d{{8}})_(?:(\d{{4}})_)?[a-z0-9]+(?:-[a-z0-9]+)*"
    )
    match = re.fullmatch(pattern, identifier)
    if not match:
        return None
    value = match[1] + (match[2] or "")
    _dt.datetime.strptime(value, "%Y%m%d%H%M" if match[2] else "%Y%m%d")
    return value


def identifier_topic(identifier: str, kind: str) -> str:
    """Read the topic from either stable ID generation."""
    if identifier_minute(identifier, kind) is None:
        raise ValueError("expected a dated stable identity")
    separator = "-" if kind == "D" else "_"
    parts = identifier.split(separator, 3)
    return parts[3] if len(parts) == 4 and parts[2].isdigit() and len(parts[2]) == 4 else separator.join(parts[2:])


def declared_path_topic(metadata: dict[str, Any]) -> str | None:
    if "path_topic" not in metadata:
        return None
    topic = metadata["path_topic"]
    if not isinstance(topic, str) or not SLUG_RE.fullmatch(topic):
        raise ValueError("path_topic must be a nonempty kebab-case theme")
    return topic


def original_source_minutes(*sources: Any) -> set[str]:
    """Read valid wall-clock minutes from explicitly identified original sources."""
    minutes: set[str] = set()
    for source in sources:
        text = str(source)
        for match in re.finditer(r"[DFSPB][_-]([0-9]{8})[_-]([0-9]{4})[_-]", text):
            try:
                moment = _dt.datetime.strptime(match[1] + match[2], "%Y%m%d%H%M")
            except ValueError:
                continue
            minutes.add(moment.strftime("%Y%m%d%H%M"))
        for match in re.finditer(
            r"(?<![0-9])([0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}"
            r"(?::[0-9]{2}(?:\.[0-9]+)?)?(?:Z|[+-][0-9]{2}:[0-9]{2})?)(?![0-9:+-])", text,
        ):
            try:
                moment = _dt.datetime.fromisoformat(match[1].replace("Z", "+00:00"))
            except ValueError:
                continue
            minutes.add(moment.strftime("%Y%m%d%H%M"))
    return minutes


def historical_date_suffix(metadata: dict[str, Any]) -> str:
    """Render only the original date/time precision supported by explicit source evidence."""
    note = metadata.get("path_date_note")
    if not isinstance(note, str) or not note.strip():
        raise ValueError("path_date requires a source explanation in path_date_note")
    value = metadata["path_date"]
    if value is None:
        if "path_time" in metadata:
            raise ValueError("path_time requires a known original path_date")
        return ""
    day = str(value)
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
        raise ValueError("path_date must be an original YYYY-MM-DD date or null")
    suffix = "_" + _dt.date.fromisoformat(day).strftime("%Y%m%d")
    if "path_time" in metadata:
        clock = metadata["path_time"]
        if not isinstance(clock, str) or not re.fullmatch(r"[0-9]{2}:[0-9]{2}", clock):
            raise ValueError("path_time must be the evidenced original HH:MM")
        if not isinstance(metadata.get("path_time_note"), str) or not metadata["path_time_note"].strip():
            raise ValueError("path_time requires a source explanation in path_time_note")
        _dt.datetime.strptime(clock, "%H:%M")
        sources = [metadata.get(key, "") for key in ("legacy_id", "legacy_path", "path_date_note", "source_date_note")]
        if metadata.get("id_time_basis") != "normalization":
            sources.append(metadata.get("id", ""))
        expected = day.replace("-", "") + clock.replace(":", "")
        matches = original_source_minutes(*sources)
        if {value for value in matches if value.startswith(day.replace("-", ""))} != {expected}:
            raise ValueError("path_time requires an original source clock, not a registration time")
        suffix += "_" + clock.replace(":", "")
    return suffix


def path_time_suffix(minute: str, metadata: dict[str, Any]) -> str:
    if "path_date" in metadata:
        return historical_date_suffix(metadata)
    if metadata.get("id_time_basis") == "normalization":
        return ""
    return f"_{minute[:8]}_{minute[8:]}" if len(minute) == 12 else f"_{minute}"


def historical_design_path_name(metadata: dict[str, Any]) -> str | None:
    """Display a preserved, undated legacy ID using an explicitly declared topic."""
    identifier, slug = metadata.get("id"), metadata.get("slug")
    if not isinstance(identifier, str) or identifier.startswith("D-") or slug is None:
        return None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", identifier):
        raise ValueError("invalid historical design identity")
    if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
        raise ValueError("historical design slug must be kebab-case")
    suffix = historical_date_suffix(metadata) if "path_date" in metadata else ""
    return "D" + suffix + "_" + (declared_path_topic(metadata) or slug)



def validate_display_name_topic(name: str, kind: str) -> None:
    match = re.fullmatch(r"D_(?:[0-9]{8}_(?:[0-9]{4}_)?)?(.+)", name)
    if match and match[1] in {"design", "feature-design", "design-document"}:
        raise ValueError("design path requires a concrete topic")


def display_path_name(identifier, kind, modules, metadata):
    minute = identifier_minute(identifier, "D")
    if minute is None:
        return historical_design_path_name(metadata)
    topic = declared_path_topic(metadata) or identifier_topic(identifier, "D")
    return "D" + path_time_suffix(minute, metadata) + "_" + topic


def design_path_matches(path, metadata, root):
    ident = metadata.get("id")
    if not isinstance(ident, str) or path.name != "design.md":
        return False
    if path.parent.parent.parent != root or path.parent.parent.name not in STAGES:
        return False
    if ident.startswith("SDD-") and "path_topic" not in metadata:
        return path.parent.name == ident + "-" + metadata.get("slug", "")
    return path.parent.name == display_path_name(ident, "D", metadata.get("modules"), metadata)


def historical_design_source(path, metadata, root):
    """Read original fields only after verifying the fixed Git path, blob and ID."""
    source = metadata.get("legacy_path")
    if (not isinstance(source, str) or not source.startswith(".agents/agent-docs/designs/")
            or ".." in Path(source).parts or not design_path_matches(path, metadata, root)):
        return None
    conventional = root.parts[-3:] == (".agents", "agent-docs", "designs")
    repository = root.parents[2] if conventional else root.parent
    revision, blob = metadata.get("legacy_revision"), metadata.get("legacy_blob")
    if (not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision)
            or not isinstance(blob, str) or not re.fullmatch(r"[0-9a-f]{40}", blob)
            or not (repository / ".git").exists()):
        return None

    def read_source():
        result = subprocess.run(
            ["git", "rev-parse", "--verify", revision + ":" + source],
            cwd=repository, capture_output=True, text=True, check=False,
        )
        if result.returncode != 0 or result.stdout.strip() != blob:
            return None
        original = subprocess.run(
            ["git", "show", blob], cwd=repository,
            capture_output=True, text=True, encoding="utf-8", check=False,
        )
        if original.returncode != 0:
            return None
        fields, _, error = parse_frontmatter(original.stdout)
        return fields if error is None and fields.get("id") == metadata.get("id") else None

    key = (str(repository), revision, source, blob, metadata.get("id"))
    return cached_validation("historical-design-source", key, read_source)


def historical_design_migration(path, metadata, root):
    """Recognize preserved history without trusting current-file history claims."""
    return historical_design_source(path, metadata, root) is not None

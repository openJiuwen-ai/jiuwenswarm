# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Validate F paths, fixed migration sources and local design relationships."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import subprocess

import lib_frontmatter as lib


def _repository_root(root):
    """Follow platform path semantics for the managed document layout."""
    return root.parents[1] if root.match(".agents/agent-docs") else root



def design_catalog(docs):
    """Resolve current and preserved D identities, including old-format D files."""
    result = {}
    for doc in docs:
        if doc.section != "designs" or doc.metadata.get("type", "D") != "D" or doc.path.name != "design.md":
            continue
        for key in ("id", "legacy_id", "legacy_directory_id"):
            value = doc.metadata.get(key)
            if isinstance(value, str) and value.strip():
                if value in result and result[value].path != doc.path:
                    raise ValueError(f"Ambiguous design identity: {value}")
                result[value] = doc
    return result


def owners(record, designs, repository, *, history=False):
    """Read explicit local ownership; background links never establish an owner."""
    result = {}
    for value in record.metadata.get("designs") or []:
        if history and value.startswith("jiuwenclaw/"):
            continue
        if history and re.match(r"^[a-z0-9-]+:(?:D-|SDD-)", value):
            qualifier, identity = value.split(":", 1)
            if qualifier != repository:
                continue
            value = qualifier + "/" + identity
        owner, identifier = lib.reference_parts(value)
        if owner not in (None, repository):
            if history:
                continue
            raise ValueError("F ownership must reference a local D; cross-repository cooperation belongs to D.related")
        if identifier not in designs:
            if history:
                continue  # A byte-verified original declaration stays unresolved, never inferred.
            raise ValueError(f"no current owning D: {value}")
        design = designs[identifier]
        result[design.path] = design
    return list(result.values())


# Native feature-impl records which already existed when the ownership rule landed.
# Require the exact repository path and immutable Git blob, never just an ID or date.
_PRE_RULE_REVISION = "ea763e3300f2e20d90fc483e4128d4f0468e6f5e"
_PRE_RULE_BLOBS = {
    "F_20261223_1045_custom-model-discovery.md": "ad3657e7d8c02717f2037eda0fed75266e926e07",
    "F_20261223_1231_extension-skill-register.md": "d12a87e524b8e1688ad19935f4482493b94255b5",
    "F_20261223_2119_extension-rail-register.md": "414f0d7dd9a791e47f0ede1d0d436627245f025d",
}


def pre_rule_source(root, record, objects):
    """Recognize a pre-rule declaration only while its source fields are preserved."""
    blob = _PRE_RULE_BLOBS.get(record.path.name)
    if not blob or record.path.parent != root / "feature-impl":
        return False
    source = record.path.relative_to(_repository_root(root)).as_posix()
    original = objects.get(_PRE_RULE_REVISION + ":" + source)
    if not original or original[0] != blob:
        return False
    fields, _, error = lib.parse_frontmatter(original[1].decode("utf-8"))
    keys = ("id", "type", "designs", "design_note", "author", "author_email", "modules", "files")
    return not error and all(record.metadata.get(key) == fields.get(key) for key in keys)


def source_objects(root, docs):
    """Read fixed originals in one Git operation, scoped to this validation view."""
    repository = _repository_root(root)
    requests = set()
    for doc in docs:
        if doc.section == "feature-impl" and doc.path.name in _PRE_RULE_BLOBS:
            requests.add(_PRE_RULE_REVISION + ":" + doc.path.relative_to(repository).as_posix())
        data = doc.metadata
        revision, source = data.get("migration_revision"), data.get("migration_source")
        if (doc.section == "feature-impl" and isinstance(revision, str)
                and re.fullmatch(r"[0-9a-f]{40}", revision) and isinstance(source, str)
                and not any(char in source for char in "\r\n")):
            requests.add(revision + ":" + source)
    requests = tuple(sorted(requests))

    def read():
        if not requests:
            return {}
        result = subprocess.run(["git", "cat-file", "--batch"], cwd=repository,
                                input=("\n".join(requests) + "\n").encode("utf-8"), capture_output=True, check=False)
        if result.returncode:
            raise ValueError("F migration source objects are unavailable")
        objects = {}
        cursor = 0
        for request in requests:
            end = result.stdout.find(b"\n", cursor)
            if end < 0:
                raise ValueError("incomplete F source object response")
            header = result.stdout[cursor:end].decode("utf-8")
            cursor = end + 1
            if header.endswith(" missing"):
                continue
            blob, kind, size = header.split()
            size = int(size)
            if kind != "blob" or len(result.stdout) < cursor + size + 1:
                raise ValueError("invalid F source object response")
            objects[request] = (blob, result.stdout[cursor:cursor + size])
            cursor += size + 1
        return objects

    return lib.cached_validation("F-source-objects", (str(repository), requests), read)



def historical_source(root, record, objects):
    """Verify fixed Git provenance before accepting a migrated historical exception."""
    data = record.metadata
    fields = ("migration_source", "migration_revision", "migration_blob", "migration_sha256")
    if not any(key in data for key in fields):
        return False
    source, revision, blob, digest = (data.get(key) for key in fields)
    if (not isinstance(source, str) or Path(source).is_absolute() or ".." in Path(source).parts
            or not source.endswith(".md") or not isinstance(revision, str)
            or re.fullmatch(r"[0-9a-f]{40}", revision) is None
            or not isinstance(blob, str) or re.fullmatch(r"[0-9a-f]{40}", blob) is None
            or not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None):
        raise ValueError("invalid fixed F migration source")
    repository = _repository_root(root)

    def read():
        original = objects.get(revision + ":" + source)
        if original is None or original[0] != blob:
            raise ValueError("F migration source blob is unavailable or differs")
        raw = original[1]
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("F migration source SHA256 differs")
        metadata, _, error = lib.parse_frontmatter(raw.decode("utf-8"))
        if error and not raw.startswith(b"---"):
            metadata = {}
        elif error:
            raise ValueError("F migration source frontmatter is invalid")
        identifier = metadata.get("id", Path(source).stem)
        if ("id" in metadata and data.get("id") != identifier) or (
                "id" not in metadata and data.get("id") != identifier and data.get("legacy_id") != identifier):
            raise ValueError("F migration changes the original identity without preserving it")
        original_day = data.get("path_date")
        if original_day is not None:
            day = str(original_day)
            identity = str(metadata.get("id", "")) if metadata.get("id_time_basis") != "normalization" else ""
            if (day not in raw.decode("utf-8") and day.replace("-", "") not in source
                    and not identity.startswith("F_" + day.replace("-", "") + "_")):
                raise ValueError("F display date has no original source evidence")
        original_precision(source, metadata, data)
        for field in ("author", "author_email", "designs", "modules", "files"):
            if field in metadata and data.get(field) != metadata[field]:
                raise ValueError(f"F migration changes original {field}")
        return True

    key = (str(repository), source, revision, blob, digest, repr(data))
    return lib.cached_validation("historical-F", key, read)



def original_precision(source, original, current):
    """Do not turn an original creation minute into a day or a registration date."""
    if original.get("id_time_basis") == "normalization":
        return
    stamp = re.match(r"^F[_-]([0-9]{8})(?:[_-]([0-9]{4}))?[_-]", Path(source).stem)
    if stamp is None:
        identifier = original.get("id", "")
        stamp = re.match(r"^F_([0-9]{8})(?:_([0-9]{4}))?_", identifier) if isinstance(identifier, str) else None
    if stamp is None:
        return
    import datetime
    day, clock = stamp.groups()
    datetime.datetime.strptime(day + (clock or ""), "%Y%m%d%H%M" if clock else "%Y%m%d")
    if "path_date" in current:
        actual_day = str(current["path_date"]).replace("-", "")
        actual_clock = str(current.get("path_time") or "").replace(":", "")
    else:
        minute = lib.identifier_minute(current.get("id"), "F") or ""
        actual_day, actual_clock = minute[:8], minute[8:]
    if actual_day != day or (clock is not None and actual_clock != clock):
        raise ValueError("F migration must retain the original date and minute precision")
    if clock is None and actual_clock:
        evidence = lib.original_source_minutes(original.get("created", ""), original.get("date", ""))
        if day + actual_clock not in evidence:
            raise ValueError("F migration cannot invent an original minute")



def migration_endpoints(root, required_sources):
    """Require direct, unique, existing endpoints for the actual migrated F sources."""
    repository = _repository_root(root)
    mappings = {}
    for path in (root / "feature-impl").rglob("migration-map.json"):
        text = lib.read_text(path)
        if not isinstance(json.loads(text), dict):
            raise ValueError(f"{path}: migration map must be an object")
        pairs = json.loads(text, object_pairs_hook=list)
        for source, target in pairs:
            relevant = (source in required_sources if isinstance(source, str) else False)
            relevant = relevant or (isinstance(source, str) and source.startswith(".agents/agent-docs/features/"))
            relevant = relevant or (isinstance(target, str) and target.startswith(".agents/agent-docs/feature-impl/"))
            if not relevant:
                continue
            if (not isinstance(source, str) or not isinstance(target, str)
                    or Path(source).is_absolute() or Path(target).is_absolute()
                    or ".." in Path(source).parts or ".." in Path(target).parts):
                raise ValueError(f"{path}: invalid migration endpoint")
            if source in mappings:
                raise ValueError(f"{path}: duplicate migration source {source}")
            destination = (repository / target).resolve()
            if not destination.is_relative_to(repository.resolve()) or not destination.is_file():
                raise ValueError(f"{path}: missing migration target {target}")
            mappings[source] = target
    return mappings



def expected_name(data, design=None):
    """Use the original precision for history and owning D theme for new records."""
    identifier = data.get("id")
    if not isinstance(identifier, str):
        raise ValueError("F requires an explicit stable id")
    if "path_date" in data:
        suffix = lib.historical_date_suffix(data)
    else:
        minute = lib.identifier_minute(identifier, "F")
        if minute is None or len(minute) != 12:
            raise ValueError("a new F requires a minute-based stable id")
        suffix = "_" + minute[:8] + "_" + minute[8:]
    topic = data.get("path_topic") or lib.identifier_topic(identifier, "F")
    if not isinstance(topic, str) or re.fullmatch(r"[a-z0-9]+(?:[-_][a-z0-9]+)*", topic) is None:
        raise ValueError("F requires a concrete implementation topic")
    if design is not None:
        theme = design.metadata.get("path_topic") or design.metadata.get("slug")
        if not isinstance(theme, str) or lib.SLUG_RE.fullmatch(theme) is None:
            raise ValueError("owning D requires a concrete display theme")
        topic = theme if topic == theme else theme + "_" + topic
    return "F" + suffix + "_" + topic + ".md"


def findings(root, docs, outgoing=None, current_document=None, *, creating_paths=()):
    """Check naming, explicit ownership and both body links before any write."""
    root = root.resolve()
    current_document = current_document.resolve() if current_document is not None else None
    records = [doc for doc in docs if doc.section == "feature-impl"]
    if not records:
        return []
    registry = root / "architecture/MODULES.yaml"
    modules = None
    if registry.is_file():
        import module_registry
        modules = module_registry.module_registry(registry)
        repository = modules.repository
    else:
        repository = _repository_root(root).name
    try:
        designs = design_catalog(docs)
        mappings = migration_endpoints(root, {doc.metadata.get("migration_source") for doc in records
                                             if isinstance(doc.metadata.get("migration_source"), str)})
        originals = source_objects(root, docs)
    except (ValueError, OSError) as exc:
        return [f"{record.path}:1: {exc}" for record in records]
    identities = {}
    for doc in docs:
        if doc.section not in ("features", "feature-impl") or doc.metadata.get("type", "F") != "F":
            continue
        identifier = doc.metadata.get("id", doc.path.stem)
        if isinstance(identifier, str) and identifier.strip():
            identities.setdefault(identifier, set()).add(doc.path)
    issues = []
    for record in records:
        try:
            data = record.metadata
            if data.get("type") != "F":
                raise ValueError("implementation records require type: F")
            identifier = data.get("id")
            if isinstance(identifier, str) and len(identities.get(identifier, ())) > 1:
                raise ValueError(f"duplicate F identity at multiple live paths: {identifier}")
            declared = data.get("designs")
            if declared is not None and (not isinstance(declared, list) or any(not isinstance(i, str) for i in declared)):
                raise ValueError("designs must be a list of stable local D identities or null")
            history = historical_source(root, record, originals)
            if history:
                checkout = _repository_root(root)
                target = mappings.get(data["migration_source"])
                if target is None or (checkout / target).resolve() != record.path.resolve():
                    raise ValueError("F requires its original source key mapped directly to the current file")
                if (checkout / data["migration_source"]).is_file():
                    raise ValueError("F migration source still exists as a current record")
            pending = record.path in creating_paths or data.get("author_pending") is True
            pre_rule = not history and pre_rule_source(root, record, originals)
            legacy = not pending and (pre_rule or (history and record.path != current_document))
            if pre_rule and ("path_date" in data or "path_time" in data):
                raise ValueError("native F cannot override the original minute")
            resolved = owners(record, designs, repository, history=legacy)
            if not legacy:
                if "path_date" in data or "path_time" in data:
                    raise ValueError("new F cannot override its original minute with historical path_date/path_time")
                if not isinstance(declared, list) or len(declared) != 1 or len(resolved) != 1:
                    raise ValueError("a new F requires exactly one owning local D")
                declared_modules = data.get("modules")
                if not isinstance(declared_modules, list) or not declared_modules or any(
                        not isinstance(i, str) or not i.strip() for i in declared_modules):
                    raise ValueError("a new F requires declared business modules")
                if modules is not None:
                    for reference in declared_modules:
                        modules.resolve(reference)
            if record.path.parent != root / "feature-impl":
                raise ValueError("F records must be flat in feature-impl")
            expected = expected_name(data, None if legacy else resolved[0])
            if record.path.name != expected:
                raise ValueError(f"F filename must be {expected}")
            if declared == [] and not str(data.get("design_note") or "").strip():
                raise ValueError("historical empty ownership requires design_note")
            if outgoing is not None:
                for design in resolved:
                    for source, target in ((record, design), (design, record)):
                        if target.path not in outgoing.get(source.path, ()):
                            relative = target.path.relative_to(root).as_posix()
                            issues.append(f"{source.path}:1: missing D/F body link to {relative}")
        except (ValueError, TypeError) as exc:
            issues.append(f"{record.path}:1: {exc}")
    return issues

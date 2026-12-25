# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Resolve independently owned business modules and their declared hierarchy."""
from __future__ import annotations
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
import hashlib
import json
from lib_frontmatter import resolve_path, read_text, load_yaml, SLUG_RE

MODULE_REGISTRY_PATH = resolve_path(Path(__file__)).parents[3] / "agent-docs" / "architecture" / "MODULES.yaml"


class UnknownModuleError(ValueError):
    """A historical declaration has not been migrated to a registered module."""


class UnavailableRegistryError(ValueError):
    """A paired repository has not delivered its registry yet."""


@dataclass(frozen=True)
class ModuleRegistry:
    """Own local business modules; resolve cross-repository references at their source."""

    repository: str
    modules: dict[str, dict]
    aliases: dict[str, list[str]]
    imports: dict[str, Path]

    def _local(self, value: str) -> str | None:
        if value in self.modules:
            return value
        choices = self.aliases.get(value, [])
        if len(choices) > 1:
            raise ValueError(f"ambiguous module path {value!r}; use a stable module identifier from MODULES.yaml")
        return choices[0] if choices else None

    def _external(self, repository: str) -> ModuleRegistry:
        registry = module_registry(self.imports[repository])
        if registry.repository != repository:
            raise ValueError(f"MODULES.yaml: import {repository!r} points to repository {registry.repository!r}")
        return registry

    def resolve(self, value: str) -> str:
        key = value.strip().rstrip("/") if isinstance(value, str) else ""
        local = self._local(key)
        if local is not None:
            return local
        repository, separator, identifier = key.partition("/")
        if separator and repository == self.repository:
            local = self._local(identifier)
            if local is not None:
                return local
        if separator and repository in self.imports:
            external = self._external(repository)
            target = external._local(identifier) or external._local(key)
            if target is not None:
                return f"{repository}/{target}"
        raise UnknownModuleError(f"unregistered module {value!r}; update the owning repository MODULES.yaml for its document association")

    def reference(self, value: str) -> tuple[ModuleRegistry, str]:
        identifier = self.resolve(value)
        if identifier in self.modules:
            return self, identifier
        repository, _, target = identifier.partition("/")
        return self._external(repository), target

    def chain(self, identifier: str) -> list[str]:
        result = []
        while identifier is not None:
            result.append(identifier)
            identifier = self.modules[identifier]["parent"]
        return list(reversed(result))

    def label(self, value: str) -> str:
        owner, identifier = self.reference(value)
        label = "/".join(owner.modules[key]["name"] for key in owner.chain(identifier))
        return label if owner.repository == self.repository else f"{owner.repository}/{label}"

    def filename_chain(self, identifier: str) -> list[str]:
        return [self.modules[key]["name"] for key in self.chain(identifier)]


@lru_cache(maxsize=8)
def _parse_module_registry(text: str, source: str) -> ModuleRegistry:
    data = load_yaml(text)
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1 or not isinstance(data.get("modules"), dict) or not data["modules"]:
        raise ValueError("MODULES.yaml requires version: 1 and a nonempty modules mapping")
    if set(data) - {"version", "repository", "imports", "modules"}:
        raise ValueError("MODULES.yaml supports independent business modules, not scopes or namespace nodes")
    repository = data.get("repository")
    if not isinstance(repository, str) or not SLUG_RE.fullmatch(repository):
        raise ValueError("MODULES.yaml requires a repository identifier")
    imports = data.get("imports", {})
    if not isinstance(imports, dict):
        raise ValueError("MODULES.yaml: imports must map repository identifiers to registry files")
    imported = {}
    for name, path in imports.items():
        if not isinstance(name, str) or not SLUG_RE.fullmatch(name) or name == repository or not isinstance(path, str) or not path.strip():
            raise ValueError("MODULES.yaml: invalid external repository import")
        imported[name] = resolve_path(Path(source).parent / path)
    modules = data["modules"]
    aliases = {}
    siblings = set()
    reserved = {repository, *imported}
    for identifier, node in modules.items():
        if not isinstance(identifier, str) or not SLUG_RE.fullmatch(identifier) or identifier in reserved:
            raise ValueError(f"MODULES.yaml: invalid business module identifier {identifier!r}")
        # Read the previous registry shape during staged delivery; new registries
        # contain logical definitions only and keep code scope in document files.
        if not isinstance(node, dict) or not {"name", "parent"}.issubset(node) or set(node) - {"name", "parent", "paths", "legacy_ids", "legacy_names", "description", "parent_note"}:
            raise ValueError(f"MODULES.yaml: {identifier} requires name and parent")
        name, parent, paths = node["name"], node["parent"], node.get("paths", [])
        for field_name in ("description", "parent_note"):
            if field_name in node and (not isinstance(node[field_name], str) or not node[field_name].strip()):
                raise ValueError(f"MODULES.yaml: invalid {field_name} for {identifier}")
        if not isinstance(name, str) or not SLUG_RE.fullmatch(name):
            raise ValueError(f"MODULES.yaml: invalid name for {identifier}")
        if parent is not None and (not isinstance(parent, str) or parent not in modules):
            raise ValueError(f"MODULES.yaml: unknown local parent for {identifier}")
        if (parent, name) in siblings:
            raise ValueError(f"MODULES.yaml: duplicate sibling name {name!r}")
        siblings.add((parent, name))
        if not isinstance(paths, list):
            raise ValueError(f"MODULES.yaml: {identifier} paths must be a list")
        old_ids = node.get("legacy_ids", [])
        old_names = node.get("legacy_names", [])
        if not isinstance(old_names, list) or any(not isinstance(value, str) or not SLUG_RE.fullmatch(value) for value in old_names):
            raise ValueError(f"MODULES.yaml: {identifier} legacy_names must contain historical naming aliases")
        if not isinstance(old_ids, list):
            raise ValueError(f"MODULES.yaml: {identifier} legacy_ids must be a list")
        seen_paths = set()
        for path in paths + old_ids:
            if not isinstance(path, str) or not path or path != path.strip() or "\\" in path or ":" in path or any(part in ("", ".", "..") for part in path.split("/")):
                raise ValueError(f"MODULES.yaml: unsafe module path {path!r}")
            if path in seen_paths:
                # A former module ID may also have been its actual code path.
                if path in paths and path in old_ids and paths.count(path) == old_ids.count(path) == 1:
                    continue
                raise ValueError(f"MODULES.yaml: duplicate module path {path!r} in {identifier}")
            if (path in modules and path != identifier) or path in reserved:
                raise ValueError(f"MODULES.yaml: path {path!r} conflicts with a registered identifier")
            seen_paths.add(path)
            aliases.setdefault(path, []).append(identifier)
    for identifier in modules:
        seen = set()
        current = identifier
        while current is not None:
            if current in seen:
                raise ValueError(f"MODULES.yaml: cyclic parent hierarchy at {identifier}")
            seen.add(current)
            current = modules[current]["parent"]
    return ModuleRegistry(repository, modules, aliases, imported)


def module_registry(path: Path | None = None) -> ModuleRegistry:
    """Read only the selected registry; imported repositories keep their own definitions."""
    source = resolve_path(path or MODULE_REGISTRY_PATH)
    try:
        return _parse_module_registry(read_text(source), str(source))
    except FileNotFoundError as exc:
        raise UnavailableRegistryError(f"cannot read MODULES.yaml: {exc}") from exc
    except OSError as exc:
        raise ValueError(f"cannot read MODULES.yaml: {exc}") from exc


def document_fingerprint(text: str) -> str:
    """Identify reviewed document content independently of checkout newlines."""
    return hashlib.sha256(text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")).hexdigest()


def definition_fingerprint(node: dict) -> str:
    """Freeze only the source module's logical contract, not its code paths."""
    logical = {key: node.get(key) for key in ("name", "parent", "description")}
    return hashlib.sha256(json.dumps(logical, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def validate_document_target(registry: ModuleRegistry, target: str, contract: dict | None = None) -> None:
    """Permit a reviewed earlier peer while rejecting unknown or broken peers."""
    if target in registry.modules:
        return
    try:
        owner, identifier = registry.reference(target)
    except UnavailableRegistryError:
        return
    except UnknownModuleError:
        repository = target.partition("/")[0]
        if contract and document_fingerprint(read_text(registry.imports[repository])) in contract["prior_registry_sha256"]:
            return
        raise
    if contract and definition_fingerprint(owner.modules[identifier]) != contract["definition_sha256"]:
        raise ValueError(f"document source module changed: {target!r}; review its logical contract")


def legacy_module_mappings(path: Path, registry: ModuleRegistry) -> tuple[dict, dict, dict]:
    """Read frozen global and document-specific decisions without reading a peer."""
    try:
        data = load_yaml(read_text(path))
    except FileNotFoundError:
        return {}, {}, {}
    except OSError as exc:
        raise ValueError(f"cannot read DOCUMENT_MODULE_MAP.yaml: {exc}") from exc
    required = {"version", "repository", "sources", "mappings"}
    if not isinstance(data, dict) or not required.issubset(data) or set(data) - (required | {"documents", "module_renames"}) or type(data["version"]) is not int or data["version"] != 1 or data["repository"] != registry.repository:
        raise ValueError(f"{path}: invalid legacy mapping version or repository")
    sources = data["sources"]
    if not isinstance(sources, dict) or registry.repository not in sources:
        raise ValueError(f"{path}: legacy mappings require fixed Git sources")
    for owner, source in sources.items():
        if owner not in {registry.repository, *registry.imports} or not isinstance(source, dict) or set(source) != {"revision", "path", "sha256"}:
            raise ValueError(f"{path}: invalid legacy mapping source {owner!r}")
        if source["path"] != ".agents/agent-docs/architecture/MODULES.yaml" or not isinstance(source["revision"], str) or not re.fullmatch(r"[0-9a-f]{40}", source["revision"]) or not isinstance(source["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", source["sha256"]):
            raise ValueError(f"{path}: legacy mapping sources require a commit and SHA256")
    mappings = data["mappings"]
    if not isinstance(mappings, dict):
        raise ValueError(f"{path}: mappings must be a mapping")
    renamed = data.get("module_renames", {})
    if not isinstance(renamed, dict):
        raise ValueError(f"{path}: module_renames must be a mapping")
    historical_ids = {
        target for entry in mappings.values()
        if isinstance(entry, dict) and entry.get("source") == registry.repository
        and isinstance(entry.get("targets"), list)
        for target in entry["targets"] if isinstance(target, str) and SLUG_RE.fullmatch(target)
    }
    renames = {}
    for old, decision in renamed.items():
        if (not isinstance(old, str) or not SLUG_RE.fullmatch(old)
                or old in {registry.repository, *registry.imports, *registry.modules}
                or old not in historical_ids or not isinstance(decision, dict)
                or set(decision) != {"target", "reason"}
                or not isinstance(decision["target"], str) or decision["target"] not in registry.modules
                or not isinstance(decision["reason"], str) or not decision["reason"].strip()):
            raise ValueError(f"{path}: module renames require a historical local ID, current target and reason")
        renames[old] = decision["target"]
    for reference, entry in mappings.items():
        if not isinstance(reference, str) or not reference or reference != reference.strip().rstrip("/") or not isinstance(entry, dict) or not {"targets", "source", "basis", "match"}.issubset(entry) or set(entry) - {"targets", "source", "basis", "match", "tree_path"}:
            raise ValueError(f"{path}: invalid legacy reference {reference!r}")
        targets = entry["targets"]
        if not isinstance(targets, list) or not targets or any(not isinstance(target, str) for target in targets) or len(set(targets)) != len(targets):
            raise ValueError(f"{path}: legacy targets must be distinct module IDs")
        if not isinstance(entry["source"], str) or entry["source"] not in sources or not isinstance(entry["basis"], str) or not entry["basis"] or entry["match"] not in ("exact", "directory"):
            raise ValueError(f"{path}: legacy mappings require their registered basis")
        if entry["match"] == "directory" and (not isinstance(entry.get("tree_path"), str) or not entry["tree_path"]):
            raise ValueError(f"{path}: directory mappings require a fixed Git tree path")
        for target in targets:
            owner, separator, identifier = target.partition("/")
            if separator:
                valid = owner in registry.imports and owner == entry["source"] and bool(SLUG_RE.fullmatch(identifier))
            else:
                valid = renames.get(target, target) in registry.modules and entry["source"] == registry.repository
            if not valid:
                raise ValueError(f"{path}: invalid legacy target {target!r}")
    documents = data.get("documents", {})
    if not isinstance(documents, dict):
        raise ValueError(f"{path}: documents must map relative paths to reviewed decisions")
    for relative, document in documents.items():
        if not isinstance(relative, str) or not relative.endswith(".md") or relative.startswith("/") or "\\" in relative or ":" in relative or any(part in ("", ".", "..") for part in relative.split("/")) or Path(relative).name == "INDEX.md":
            raise ValueError(f"{path}: invalid document decision path {relative!r}")
        if not isinstance(document, dict) or not {"source_sha256", "references"}.issubset(document) or set(document) - {"source_sha256", "references", "associations"} or not isinstance(document["source_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", document["source_sha256"]):
            raise ValueError(f"{path}: document decisions require a reviewed source SHA256")
        references = document["references"]
        associations = document.get("associations", [])
        if not isinstance(references, dict) or not isinstance(associations, list) or not (references or associations):
            raise ValueError(f"{path}: document decisions require explicit references")
        for association in associations:
            if not isinstance(association, dict) or set(association) != {"targets", "reason"} or not isinstance(association["reason"], str) or not association["reason"].strip():
                raise ValueError(f"{path}: invalid document supplemental association")
            targets = association["targets"]
            if not isinstance(targets, list) or not targets or any(not isinstance(target, str) or renames.get(target, target) not in registry.modules for target in targets) or len(set(targets)) != len(targets):
                raise ValueError(f"{path}: document supplemental targets must be local module IDs")
        for reference, decision in references.items():
            required = {"disposition", "targets", "reason"}
            if not isinstance(reference, str) or not reference or reference != reference.strip().rstrip("/") or not isinstance(decision, dict) or not required.issubset(decision):
                raise ValueError(f"{path}: invalid document reference decision")
            disposition = decision["disposition"]
            optional = {"source_contracts"} if disposition == "mapped" else {"external_repository", "external_scope"} if disposition == "external" else set()
            if set(decision) - (required | optional) or disposition not in ("mapped", "not-applicable", "external") or not isinstance(decision["reason"], str) or not decision["reason"].strip():
                raise ValueError(f"{path}: document decisions require a disposition and reason")
            targets = decision["targets"]
            if not isinstance(targets, list) or any(not isinstance(target, str) for target in targets) or len(set(targets)) != len(targets) or bool(targets) != (decision["disposition"] == "mapped"):
                raise ValueError(f"{path}: document decision targets do not match disposition")
            for target in targets:
                owner, separator, identifier = target.partition("/")
                valid = owner in registry.imports and bool(SLUG_RE.fullmatch(identifier)) if separator else renames.get(target, target) in registry.modules
                if not valid:
                    raise ValueError(f"{path}: invalid document decision target {target!r}")
            if disposition == "external":
                repository, scope = decision.get("external_repository"), decision.get("external_scope")
                if not isinstance(repository, str) or not SLUG_RE.fullmatch(repository) or repository == registry.repository or not isinstance(scope, str) or not scope.strip() or scope != scope.strip() or "\n" in scope or "\r" in scope:
                    raise ValueError(f"{path}: document external reference requires a foreign repository and scope")
            contracts = decision.get("source_contracts", {})
            if not isinstance(contracts, dict):
                raise ValueError(f"{path}: invalid document source contracts")
            for target, contract in contracts.items():
                if target not in targets or "/" not in target or not isinstance(contract, dict) or set(contract) != {"definition_sha256", "prior_registry_sha256"}:
                    raise ValueError(f"{path}: document source contracts require an imported target")
                prior = contract["prior_registry_sha256"]
                digests = [contract["definition_sha256"], *prior] if isinstance(prior, list) else []
                if not isinstance(prior, list) or not prior or any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for value in digests) or len(set(prior)) != len(prior):
                    raise ValueError(f"{path}: document source contracts require reviewed SHA256 values")
    return mappings, documents, renames


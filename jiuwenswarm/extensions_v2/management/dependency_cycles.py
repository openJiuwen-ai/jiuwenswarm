# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Group a real preflight failure with its dependency cycle and blocked consumers."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from openjiuwen.core.extension import Manifest
from openjiuwen.core.extension.conflicts import ConflictIssue, detect_conflicts
from openjiuwen.core.extension.versions import specifier_matches

_READ_ONLY = {"disabled", "builtin", "running"}


def _bundle_scope(row: Mapping[str, str | bool]) -> tuple[str | bool, ...]:
    return row["id"], row["version"], row["staged"]


@dataclass(frozen=True)
class CycleContext:
    """Selected copies and pending operations from one host scan. Never enumerate the install directory here."""

    roots: Mapping[str, Path]
    reserved: frozenset[str]
    running: Mapping[str, tuple[str, Path]]
    pending: Mapping[str, str]
    staged: Mapping[Path, str]

    def state(self, item: Manifest) -> str:
        key = item.package_id
        root = self.roots.get(key)
        if root is None or key in self.reserved:
            return "builtin"
        if not item.enable:
            return "disabled"
        if self.running.get(key) == (item.version, root):
            return "running"
        if self.pending.get(key) == item.version:
            return "enabling"
        if root in self.staged:
            return "installing"
        return "enabled"


@dataclass(frozen=True)
class CyclePlan:
    """The dialog and the server-side authorization for exactly the same set of copies."""

    issue: ConflictIssue
    members: tuple[str, ...]
    states: dict[str, str]
    versions: dict[str, str]
    retained: dict[str, str]
    dependencies: dict[str, list[str]]
    sources: tuple[str, ...]

    def public(self, locale: str) -> dict[str, Any]:
        result = self.issue.public(locale)
        result["cycle"] = {
            "members": list(self.members), "states": self.states, "versions": self.versions,
            "retained": self.retained, "dependencies": self.dependencies,
        }
        return result

    def actions(self, uninstall: Sequence[str]) -> list[tuple[str, str]]:
        """One uninstall per selected container, even when several members belong to this cycle."""
        remove = set(uninstall)
        if len(remove) != len(uninstall) or not remove.issubset(self.issue.options):
            raise ValueError("Invalid dependency cycle selection")
        bundles = self.issue.bundles
        removed = {_bundle_scope(bundles[key]) for key in remove if key in bundles}
        actions = []
        handled = set()
        for key in reversed(self.issue.options):
            bundle = bundles.get(key)
            scope = _bundle_scope(bundle) if bundle else None
            if scope in removed:
                if key not in remove or scope in handled:
                    continue
                handled.add(scope)
            actions.append((key, "uninstall" if key in remove else "disable"))
        return actions


def _edges(
    context: CycleContext, selected: Mapping[str, Manifest],
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Keep the real edges for display, but exclude consumers that can use an existing version."""
    edges = {}
    consumers: dict[str, list[str]] = defaultdict(list)
    for key in sorted(selected):
        item = selected[key]
        providers = set()
        for requirement in item.requires_packages:
            target = selected.get(requirement.package_id)
            if target is None or not specifier_matches(target.version, requirement.version):
                continue
            providers.add(target.package_id)
            fallback = context.running.get(target.package_id)
            if fallback and specifier_matches(fallback[0], requirement.version):
                continue
            consumers[target.package_id].append(key)
        edges[key] = sorted(providers)
    return edges, consumers


def _affected(
    members: Sequence[str], consumers: Mapping[str, list[str]], states: Mapping[str, str],
    protected: set[str],
) -> list[str]:
    """Walk outward through enabled consumers. Do not merge independent cycles."""
    queue = list(members)
    seen = set(protected)
    for provider in queue:
        if states[provider] in _READ_ONLY:
            continue
        for key in consumers.get(provider, ()):
            if key in seen or states[key] in _READ_ONLY:
                continue
            seen.add(key)
            queue.append(key)
    return queue


def _plan(
    context: CycleContext, selected: Mapping[str, Manifest], states: Mapping[str, str],
    cycle: ConflictIssue, packages: list[str], edges: Mapping[str, list[str]], sources: tuple[str, ...],
    bundles: Mapping[str, Mapping[str, str | bool]],
) -> CyclePlan | None:
    options = tuple(key for key in packages if states[key] not in _READ_ONLY)
    if not options:
        return None
    versions = {key: selected[key].version for key in packages}
    retained = {key: context.running[key][0] for key in options if key in context.running}
    containers = {key: bundles[key] for key in options if key in bundles}
    included = set(packages)
    links = {}
    for key in packages:
        links[key] = [dep for dep in edges[key] if dep in included]
    # Bind the decision to each exact version, operation and uninstall scope, never to translated names.
    facts = [
        (key, versions[key], selected[key].domain, states[key], str(context.roots.get(key)), links[key])
        for key in packages
    ]
    scope = [(key, _bundle_scope(row)) for key, row in containers.items()]
    identity = (cycle.issue_id, facts, scope, retained, sources)
    digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()[:24]
    names = tuple((key, selected[key].display_name or key) for key in packages)
    english = tuple((key, selected[key].display_name_en) for key in packages if selected[key].display_name_en)
    issue = replace(
        cycle, issue_id=digest, package_ids=tuple(packages), options=options,
        package_names=names, package_names_en=english, bundles=containers,
        message_zh="这些插件存在循环依赖，调整开启顺序也无法解决。请更换已修复依赖关系的版本。",
        message_en="These plugins have a dependency cycle. Changing the order will not help. "
                   "Use versions that fix the cycle.",
    )
    return CyclePlan(issue, cycle.options, {key: states[key] for key in packages}, versions, retained, links, sources)


def cycle_plans(
    context: CycleContext, manifests: Sequence[Manifest], issues: Sequence[ConflictIssue],
    bundles: Mapping[str, Mapping[str, str | bool]],
) -> list[CyclePlan]:
    """Only explain existing failures. Closed plugins alone never create a new conflict.

    Core checks version-compatible edges between enabled packages. A second, metadata-only pass
    also follows the edges of disabled copies so that a mutual dependency is not mistaken for an
    ordinary missing switch. Never use this projection to load, stage or enable a package.
    """
    if not any(len(issue.package_ids) > 1 for issue in issues):
        return []
    projected = [replace(item, enable=True, requires_host=None) for item in manifests]
    cycles = [issue for issue in detect_conflicts(projected, {}) if len(issue.options) > 1]
    if not cycles:
        return []
    selected = {item.package_id: item for item in manifests}
    states = {key: context.state(item) for key, item in selected.items()}
    edges, consumers = _edges(context, selected)
    protected = {key for cycle in cycles for key in cycle.options}
    result = []
    for cycle in cycles:
        members = set(cycle.options)
        sources = tuple(sorted(
            issue.issue_id for issue in issues
            if len(issue.package_ids) > 1 and members.issuperset(issue.package_ids)
        ))
        if not sources:
            continue
        packages = _affected(cycle.options, consumers, states, protected)
        plan = _plan(context, selected, states, cycle, packages, edges, sources, bundles)
        if plan is not None:
            result.append(plan)
    return result

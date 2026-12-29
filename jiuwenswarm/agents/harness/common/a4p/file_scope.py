# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Path constraints for A4P native file and discovery tools.

Read and recursive scopes require absolute paths: the permission host and an
isolated tool worker need not share a current directory. Legacy relative write
and edit constraints stay relative.
These checks supplement token verification; they are not a filesystem sandbox.
"""

from __future__ import annotations

import fnmatch
import os
from pathlib import Path
from typing import Any

from a4p.intent.scope import params_match_intent_scope


FILE_PATH_FIELDS = {
    "read_file": "file_path",
    "write_file": "file_path",
    "edit_file": "file_path",
    "list_files": "path",
    "glob": "path",
    "grep": "path",
}
_GLOB_CHARS = frozenset("*?[")
_WRITE_TOOLS = {"write_file", "edit_file"}
_RECURSIVE_PATH = "recursivePath"


def _is_fixed_recursive_root(root: Path) -> bool:
    """Require a literal absolute directory below the filesystem root."""
    return root.is_absolute() and root != root.parent and _GLOB_CHARS.isdisjoint(str(root))


def is_valid_recursive_root(root: Path) -> bool:
    """Check a resolved scope root, including a directory that has yet to be created."""
    return _is_fixed_recursive_root(root) and (not root.exists() or root.is_dir())


def _recursive_parts(action: str, raw: str) -> tuple[Path, str]:
    """Parse a fixed absolute root followed by ** and an optional filename."""
    path = Path(raw)
    if path.name == "**":
        root, filename = path.parent, ""
    elif path.parent.name == "**" and action != "list_files":
        root, filename = path.parent.parent, path.name
    else:
        raise ValueError(f"Invalid recursive path for {action}")
    invalid_pattern = action in {"glob", "grep"} or "**" in filename
    invalid_separator = os.name != "nt" and "\\" in raw
    invalid_path = invalid_separator or ".." in path.parts or raw.endswith(("/", "\\", "/.", "\\."))
    if invalid_pattern or invalid_path or not _is_fixed_recursive_root(root):
        raise ValueError(f"{action} requires a fixed absolute directory before **")
    return root, filename


def _recursive_constraint(action: str, raw: str) -> dict[str, str]:
    root, filename = _recursive_parts(action, raw)
    root = root.resolve()
    if not is_valid_recursive_root(root):
        raise ValueError(f"Invalid recursive root for {action}")
    # The SDK matches nested objects exactly. An old string ending in /** was
    # a filename glob and must never acquire recursive rights after an upgrade.
    return {_RECURSIVE_PATH: str(root / "**" / filename)}


def display_path_action(action: dict[str, Any]) -> dict[str, Any]:
    """Expose the requested pattern to the card and model, keeping the signed action intact."""
    field = FILE_PATH_FIELDS.get(action.get("name"))
    params = action.get("params")
    value = params.get(field) if field and isinstance(params, dict) else None
    if isinstance(value, dict) and _RECURSIVE_PATH in value:
        return {**action, "params": {**params, field: value[_RECURSIVE_PATH]}}
    if field == "file_path" and isinstance(value, str) and Path(value).name == "**":
        # Old tokens used ** as a one-level filename glob. Avoid telling a
        # scheduled agent that it can traverse subdirectories with that grant.
        return {**action, "params": {**params, field: str(Path(value).with_name("*"))}}
    return action


def normalize_path_params(
    action: str, params: dict[str, Any], *, scope: bool = False,
) -> dict[str, Any]:
    """Validate paths and encode recursive constraints only at authorization time."""
    field = FILE_PATH_FIELDS.get(action)
    if field is None:
        return dict(params)
    raw = params.get(field)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{action} requires an explicit {field}")
    path = Path(raw)
    if scope and "**" in raw.replace("\\", "/").split("/"):
        return {**params, field: _recursive_constraint(action, raw)}
    if action in _WRITE_TOOLS:
        directory, separator, filename = raw.strip().replace("\\", "/").rpartition("/")
        pattern = any(c in filename for c in _GLOB_CHARS)
        invalid_pattern = pattern and (not scope or not separator)
        if not filename or any(c in directory for c in _GLOB_CHARS) or invalid_pattern:
            raise ValueError(f"{action}.file_path requires a filename under a fixed directory")
        if pattern and path.is_absolute():
            return {**params, field: str(path.parent.resolve() / path.name)}
        return dict(params)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(f"{action}.{field} must be absolute and contain no '..' segments")
    has_glob = any(char in raw for char in _GLOB_CHARS)
    if has_glob:
        if not (scope and action == "read_file") or any(
            char in str(path.parent) for char in _GLOB_CHARS
        ):
            raise ValueError(f"{action}.{field} only permits a filename glob for read_file authorization")
        canonical = path.parent.resolve() / path.name
    else:
        canonical = path.resolve()
    if action == "read_file" and (raw.endswith(("/", "\\")) or canonical.is_dir()):
        raise ValueError("read_file.file_path must identify a file, not a directory")
    if action in {"list_files", "glob"} and canonical.exists() and not canonical.is_dir():
        raise ValueError(f"{action}.path must identify a directory")
    result = dict(params)
    result[field] = str(canonical)
    return result


def _search_stays_inside(root: Path) -> bool:
    """Fail closed for outward links, including grep's recursive fallback.

    Do not cache this result: directory contents can change between cron runs.
    A filesystem sandbox is still needed against concurrent link replacement.
    """
    if not root.is_dir():
        return True

    def fail(error: OSError) -> None:
        raise error

    for directory, dirs, files in os.walk(root, followlinks=False, onerror=fail):
        for name in dirs + files:
            entry = Path(directory) / name
            if entry.is_symlink() and not entry.resolve().is_relative_to(root):
                return False
    return True


def _matches_recursive_path(action: str, raw: str, actual: Path) -> bool:
    root, filename = _recursive_parts(action, raw)
    if not actual.is_absolute() or ".." in actual.parts:
        return False
    # Resolve the target afresh, including existing parents of a new file.
    # Never re-resolve the signed root, which may since have been replaced.
    target = actual.resolve() if action in _WRITE_TOOLS else actual
    if not target.is_relative_to(root):
        return False
    if action == "list_files":
        return True
    return target != root and not target.is_dir() and fnmatch.fnmatchcase(target.name, filename or "*")


def _matches_flat_path(action: str, constraint: str, actual: Path) -> bool:
    if action in {"list_files", "glob", "grep"}:
        return str(actual) == constraint
    # SDK fnmatch lets '*' span separators. A plain filename pattern may
    # only match one component, including for legacy write/edit grants.
    approved = Path(constraint)
    return actual.parent == approved.parent and fnmatch.fnmatchcase(actual.name, approved.name)


def path_verification_params(
    token: dict[str, Any], action: str, params: dict[str, Any],
) -> dict[str, Any] | None:
    """Bind the concrete path to one candidate for subsequent SDK verification."""
    field = FILE_PATH_FIELDS[action]
    params = normalize_path_params(action, params)
    actual = Path(params[field])
    intent = token.get("intent")
    if not isinstance(intent, dict) or not isinstance(intent.get("actions"), list):
        return None
    actions = intent["actions"]
    for item in actions:
        if not isinstance(item, dict) or item.get("name") != action or not isinstance(item.get("params"), dict):
            continue
        constraint = item["params"].get(field)
        if isinstance(constraint, dict) and set(constraint) == {_RECURSIVE_PATH}:
            if not isinstance(constraint[_RECURSIVE_PATH], str):
                continue
            if not _matches_recursive_path(action, constraint[_RECURSIVE_PATH], actual):
                continue
            expected = {**params, field: constraint}
        elif isinstance(constraint, str):
            expected = params
            target = actual
            if action in _WRITE_TOOLS and actual.is_absolute() and any(c in constraint for c in _GLOB_CHARS):
                if ".." in actual.parts:
                    continue
                target = actual.resolve()
                expected = {**params, field: str(target)}
            if not _matches_flat_path(action, constraint, target):
                continue
        else:
            continue
        # Match other parameters on this same action. The caller must still
        # verify the original token, identity and expiry with the SDK.
        matches, _ = params_match_intent_scope({"actions": [item]}, action=action, params=expected)
        if matches:
            return expected
    return None


def search_stays_inside(action: str, params: dict[str, Any]) -> bool:
    """Check recursive search behavior only after SDK verification."""
    if action == "glob":
        pattern = params.get("pattern")
        # GlobTool expands braces before rglob; reject traversal in any branch.
        if not isinstance(pattern, str) or not pattern:
            return False
        if ".." in pattern or "\\" in pattern:
            return False
        if any(part.startswith("/") or ":" in part for part in pattern.replace("{", ",").split(",")):
            return False
    return _search_stays_inside(Path(params["path"]))

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Resolve document authors from repository-effective Git configuration."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import subprocess


@dataclass(frozen=True)
class GitIdentity:
    """Identify the account writing a document."""

    name: str


_EMAIL = re.compile(r"[\w.!#$%&'*+/=?^`{|}~-]+@(?:[\w-]+\.)+[\w-]+")


def public_author(value: str) -> str | None:
    """Keep stated names/handles without deriving an account from an address."""
    if not _EMAIL.search(value):
        return value
    return _EMAIL.sub("", value).replace("<>", "").strip(" <>(),;，；") or None


def author_metadata(value, _memo=None):
    """Drop attribution email fields while preserving YAML aliases and cycles."""
    if not isinstance(value, (list, dict)):
        return value
    memo = {} if _memo is None else _memo
    if id(value) in memo:
        return memo[id(value)]
    if isinstance(value, list):
        result = []
        memo[id(value)] = result
        result.extend(author_metadata(item, memo) for item in value)
        return result
    result = {}
    memo[id(value)] = result
    for key, item in value.items():
        if str(key).lower().replace("-", "_") not in ("author_email", "owner_email"):
            result[key] = author_metadata(item, memo)
    for key in ("author", "owner"):
        if isinstance(result.get(key), str):
            previous = result[key]
            result[key] = public_author(previous)
            if result[key] is None and previous:
                result.setdefault("author_note", "原署名仅含邮箱，已按要求移除；姓名或平台账户待核实")
    return result


def git_identity(repo: Path) -> GitIdentity:
    """Read repository-effective Git identity without changing configuration."""
    values = []
    for key in ("user.name",):
        result = subprocess.run(
            ["git", "-C", str(repo), "config", "--get", key],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode or not result.stdout.strip():
            raise ValueError(f"Git {key} is missing; configure an actual identity before writing documents")
        values.append(result.stdout.strip())
    name = public_author(values[0])
    if not name:
        raise ValueError("Git user.name must provide a public name or platform account, not only an email")
    return GitIdentity(name)



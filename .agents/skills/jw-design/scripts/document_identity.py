# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Resolve document attribution from repository-effective Git configuration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import re
import subprocess


@dataclass(frozen=True)
class GitIdentity:
    """Identify a document creator without inferring a historical identity."""

    name: str
    email: str = ""


IdentitySource = GitIdentity | Callable[[], GitIdentity]
_DOMAIN_LABEL = re.compile(r"[^\W_](?:[^\W_]|-){0,61}[^\W_]|[^\W_]")
_INLINE_EMAIL = re.compile(r"[\w.!#$%&'*+/=?^`{|}~-]+@(?:[\w-]+\.)+[\w-]+")


def public_author(value: str) -> str | None:
    """Keep stated names/handles without deriving an account from an address."""
    if not _INLINE_EMAIL.search(value):
        return value
    return _INLINE_EMAIL.sub("", value).replace("<>", "").strip(" <>(),;，；") or None


def valid_email(value: object) -> bool:
    """Check mailbox syntax without inferring or contacting the owner."""
    if not isinstance(value, str):
        return False
    local, _, domain = value.strip().partition("@")
    if not local.isascii() or not re.fullmatch(r"[\w.!#$%&'*+/=?^`{|}~-]+", local) or "" in local.split("."):
        return False
    return "." in domain and all(_DOMAIN_LABEL.fullmatch(label) for label in domain.split("."))


def author_fields(identity: IdentitySource) -> dict:
    """Require a real supplied creator email instead of fabricating one."""
    if callable(identity):
        identity = identity()
    name = public_author(identity.name.strip())
    if not name:
        raise ValueError("Git user.name must provide a name or known platform account")
    if not valid_email(identity.email):
        raise ValueError("Git user.email must have an ASCII local part and a dotted domain")
    return {"author": name, "author_email": identity.email.strip()}


def git_identity(repo: Path) -> GitIdentity:
    """Read effective name and email without changing Git configuration."""
    values = []
    for key in ("user.name", "user.email"):
        result = subprocess.run(
            ["git", "-C", str(repo), "config", "--get", key],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode or not result.stdout.strip():
            raise ValueError(f"Git {key} is missing; configure an actual identity before writing documents")
        values.append(result.stdout.strip())
    fields = author_fields(GitIdentity(values[0], values[1]))
    return GitIdentity(fields["author"], fields["author_email"])

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Path-bound secrets for workspace files. Never resolve a user-supplied record id."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

import portalocker

from jiuwenswarm.common.config_persistence import atomic_write
from jiuwenswarm.common.utils import get_user_workspace_dir


def _open_vault(directory: Path) -> Any:
    """Return a context manager yielding the vault for ``directory``.

    Delegates to the security-gateway handle cache: the vault library allows
    one open handle per database per process, so a second ``Vault.open()``
    while the model api_key vault is open fails with "this database is already
    open in this process".
    """
    from jiuwenswarm.common.security.security_gateway import open_vault_at

    return open_vault_at(directory)


class WorkspaceSecret:
    """Bind a vault entry to one purpose and canonical workspace path."""

    def __init__(self, path: Path, kind: str) -> None:
        configured = os.getenv("JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR", "").strip()
        self.directory = (
            Path(configured).expanduser() if configured else get_user_workspace_dir() / "security-gateway" / "vault"
        ).resolve()
        canonical = os.path.normcase(str(path.parent.resolve() / path.name))
        digest = hashlib.sha256(os.fsencode(canonical)).hexdigest()
        self.kind = kind
        self.record_id = f"jiuwenswarm/{kind}/{digest}"
        self.reference = ("dpapi://" if os.name == "nt" else "sg://") + self.record_id
        self._protected = self.directory / "dpapi" / kind / digest
        self._lock = self.directory / "workspace-locks" / kind / digest

    def lock(self) -> portalocker.Lock:
        if os.name == "nt":
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        else:
            from security_gateway.vault.keys import mkdir_all_secure

            mkdir_all_secure(str(self._lock.parent), mode=0o700)
        return portalocker.Lock(str(self._lock), mode="a+", timeout=10)

    def read(self) -> bytes | None:
        """Only a genuinely absent record returns None."""
        if os.name == "nt":
            import win32crypt

            try:
                blob = self._protected.read_bytes()
            except FileNotFoundError:
                return None
            return win32crypt.CryptUnprotectData(blob, self.record_id.encode(), None, None, 1)[1]

        from security_gateway.vault import NotFoundError

        with _open_vault(self.directory) as vault:
            try:
                record = vault.get(self.record_id)
            except NotFoundError:
                return None
            return record.get("secret").as_bytes()

    def write(self, value: bytes) -> None:
        """Persist before publishing a reference. Never fall back to plaintext."""
        if os.name == "nt":
            # openjiuwen-security requires Unix fcntl. Use current-user DPAPI on Windows.
            import win32crypt

            blob = win32crypt.CryptProtectData(value, None, self.record_id.encode(), None, None, 1)
            atomic_write(self._protected, blob)
        else:
            from security_gateway.vault import Record, Value

            record = Record(id=self.record_id)
            record.set("secret", Value.new_bytes(value))
            record.set("kind", Value.new_string(self.kind))
            record.set("meta", Value.new_bytes(b"{}"))
            with _open_vault(self.directory) as vault:
                vault.put(record)
        if self.read() != value:
            raise RuntimeError("Workspace secret verification failed")

    def delete(self) -> None:
        if os.name == "nt":
            self._protected.unlink(missing_ok=True)
            return

        from security_gateway.vault import NotFoundError

        try:
            with _open_vault(self.directory) as vault:
                vault.delete(self.record_id)
        except NotFoundError:
            pass

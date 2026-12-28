# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Explicit, non-destructive recovery of pre-hash session paths.

Run with the service stopped: python -m jiuwenswarm.common.session_path_recovery
--session-id ID [--workspace-owner ID]. Originals are retained for rollback.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

import portalocker

from jiuwenswarm.common.paths import (
    get_agent_sessions_dir,
    get_default_project_workspace_dir,
    get_runtime_state_path,
)


def _publish_copy(source: Path, target: Path) -> str:
    """Publish a complete copy once, refusing to overwrite existing data."""
    if not source.exists():
        return "absent"
    if target.exists():
        if source.is_file() and target.is_file() and source.read_bytes() == target.read_bytes():
            return "already_recovered"
        raise FileExistsError(f"Recovery target already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".session-recovery-", dir=target.parent) as staging:
        temporary = Path(staging) / "payload"
        if source.is_dir():
            shutil.copytree(source, temporary, symlinks=True)
            # Do not replace a target another writer has created since preflight.
            if target.exists():
                raise FileExistsError(f"Recovery target already exists: {target}")
            temporary.rename(target)
        else:
            shutil.copy2(source, temporary)
            os.link(temporary, target)
    return "recovered"


def recover_legacy_session_paths(session_id: str, *, workspace_owner: str | None = None) -> dict[str, str]:
    """Recover identity-stamped profiles and an explicitly attributed workspace.

    Callers must stop writers first. A workspace has no identity stamp, so its
    owner must be supplied explicitly and known colliding sessions are rejected.
    All original paths survive successful recovery and failed/retried operations.
    """
    sid = session_id.strip()
    if not sid:
        raise ValueError("session_id is required")
    runtime = get_runtime_state_path(sid)
    old_stem = re.sub(r"[^A-Za-z0-9_.-]", "_", sid)[:128] or "default"
    digest = hashlib.sha256(sid.encode("utf-8", errors="surrogatepass")).hexdigest()[:16]
    old_profile = runtime.with_name(f"{old_stem}.{digest}.skill-retrieval.json")
    new_profile = runtime.with_name(f"{runtime.stem}.{digest}.skill-retrieval.json")
    result: dict[str, str] = {}
    runtime.parent.mkdir(parents=True, exist_ok=True)
    with portalocker.Lock(str(runtime) + ".recovery.lock", timeout=10):
        if old_profile != new_profile and old_profile.exists():
            profile = json.loads(old_profile.read_text(encoding="utf-8"))
            checksum = profile.get("profile_checksum")
            unsigned = {key: value for key, value in profile.items() if key != "profile_checksum"}
            computed = hashlib.sha256(json.dumps(unsigned, ensure_ascii=True, sort_keys=True,
                                                 separators=(",", ":")).encode("utf-8")).hexdigest()
            if profile.get("session_id") != sid or checksum != computed:
                raise ValueError("Legacy profile ownership or checksum is invalid")
            result["skill_profile"] = _publish_copy(old_profile, new_profile)
        legacy_component = re.sub(r"[^A-Za-z0-9_.-]+", "_", sid).strip("._-")
        if not legacy_component or legacy_component == sid:
            return result
        legacy_workspace = get_default_project_workspace_dir() / legacy_component
        if not legacy_workspace.exists():
            return result
        if workspace_owner != sid:
            result["workspace"] = "requires_explicit_owner"
            return result
        # A known session collision is evidence of shared data, even if an operator
        # supplied one owner. Do not guess which files belong to which session.
        sessions = get_agent_sessions_dir()
        for root in (sessions, sessions.with_name("sessions_archived")):
            for metadata in root.glob("*/metadata.json"):
                payload = json.loads(metadata.read_text(encoding="utf-8"))
                other = str(payload.get("session_id") or metadata.parent.name)
                component = re.sub(r"[^A-Za-z0-9_.-]+", "_", other).strip("._-")
                if other != sid and component == legacy_component:
                    raise ValueError("Ambiguous legacy workspace: multiple sessions share this path")
        suffix = hashlib.sha1(sid.encode("utf-8")).hexdigest()[:8]
        target = legacy_workspace.with_name(f"{legacy_component}-{suffix}")
        result["workspace"] = _publish_copy(legacy_workspace, target)
    return result


def main() -> None:
    """Expose recovery without altering the source data or running services."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--workspace-owner", help="Explicitly attest ownership of the unstamped legacy workspace")
    args = parser.parse_args()
    result = recover_legacy_session_paths(args.session_id, workspace_owner=args.workspace_owner)
    parser.exit(message=json.dumps(result, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()

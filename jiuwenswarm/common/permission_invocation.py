"""Read-only selection and accepted-round persistence for request permissions."""

from dataclasses import dataclass
import logging
import os
from pathlib import Path
from typing import Any

from jiuwenswarm.common.project_workspace import (
    checked_project_directory, desktop_cron_directory, desktop_registered_directory, desktop_workspace_request,
)
from jiuwenswarm.common.permission_profile import normalize_permission_profile
from jiuwenswarm.common.security_runtime_views import REQUEST_PROFILES

logger = logging.getLogger(__name__)


class PermissionProfileError(ValueError):
    """Stable rejection reason without changing a live round or saved default."""

    def __init__(self, reason: str, message: str):
        self.reason = reason
        super().__init__(f"{reason}: {message}")


def explicit_permission_profile(params: dict[str, Any]) -> str | None:
    """The new field accepts exact English values; legacy aliases stay separate."""
    if "permission_profile" not in params:
        return None
    value = params["permission_profile"]
    if not isinstance(value, str) or value not in REQUEST_PROFILES:
        raise PermissionProfileError(
            "INVALID_PERMISSION_PROFILE", "permission_profile must be default/auto_approve/full_access"
        )
    return value


def _absolute_directory(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip() or any(ord(char) < 32 for char in value):
        return None
    path = Path(value.strip()).expanduser()
    if not path.is_absolute():
        return None
    return str(path.resolve(strict=False))


def managed_permission_policy() -> bool:
    from jiuwenswarm.common.config import get_config

    return ((get_config().get("permissions") or {}).get("composition") or {}).get("schema_version") == 2


def registered_permission_project_dir(request: Any, saved=None, *, candidate=None) -> str | None:
    """Resolve authority before a chat can lock a new directory into metadata."""
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata
    from jiuwenswarm.server.runtime.session.project_store import get_project_by_id

    params = request.params if isinstance(request.params, dict) else {}
    if saved is None:
        saved = get_session_metadata(str(request.session_id or ""), cache_bust=True, enable_writeback=False)
    saved = saved if isinstance(saved, dict) else {}
    raw = saved.get("project_dir")
    requested = candidate if candidate is not None else params.get("project_dir")
    cron_id = saved.get("cron_id") or params.get("cron_id")
    cron_root = desktop_cron_directory(cron_id) if cron_id else None
    if cron_root is not None:
        if requested and Path(requested) != cron_root:
            raise PermissionProfileError("UNAUTHORIZED_PROJECT_DIR", "cron workspace binding mismatch")
        return str(cron_root)
    if desktop_workspace_request(request):
        # Recheck historical session locks against the current host registry.
        # A stale path on disk cannot establish a new grant after an upgrade.
        requested = raw or requested
        raw = None
    if not raw:
        pid = saved.get("project_id") or params.get("project_id")
        project = get_project_by_id(pid, cache_bust=True) if isinstance(pid, str) and pid else None
        raw = project.project_dir if project is not None and not project.hidden else None
        if not cron_id and requested and not raw:
            desktop = desktop_registered_directory(requested)
            if desktop is not None:
                raw = str(desktop)
        if requested and (not raw or Path(requested) != Path(raw)):
            raise PermissionProfileError("UNAUTHORIZED_PROJECT_DIR", "project_dir requires an existing visible project binding")
    root = _absolute_directory(raw)
    if os.name == "nt" and root:
        lexical = Path(raw).expanduser()
        if lexical != Path(root):
            raise PermissionProfileError("UNAUTHORIZED_PROJECT_DIR", "registered project directory is redirected")
        if lexical.exists():
            try:
                checked_project_directory(lexical)
            except (OSError, ValueError) as exc:
                raise PermissionProfileError("UNAUTHORIZED_PROJECT_DIR", "invalid registered project directory") from exc
    if raw and root is None:
        raise PermissionProfileError("UNAUTHORIZED_PROJECT_DIR", "registered project directory is invalid")
    if root is not None and managed_permission_policy():
        # Stored roots must already be canonical: a later junction redirect is not a new grant.
        lexical = os.path.abspath(os.path.expanduser(raw.strip()))
        if os.path.normcase(lexical) != os.path.normcase(root) or (Path(root).exists() and not Path(root).is_dir()):
            raise PermissionProfileError("UNAUTHORIZED_PROJECT_DIR", "registered directory is redirected or is not a directory")
    return root


@dataclass(frozen=True)
class PermissionInvocation:
    profile: str | None
    project_dir: str | None
    is_new_round: bool
    trusted_dirs: tuple[str, ...] = ()
    save_default: bool = False
    legacy_profile: bool = False

    def metadata(self) -> dict[str, Any]:
        return {
            "permission_profile": self.profile,
            "permission_profile_bound": True,
            "permission_project_dir": self.project_dir,
            "permission_trusted_dirs": list(self.trusted_dirs),
            "permission_profile_legacy": self.legacy_profile,
        }

    def round_record(self, request_id):
        return {
            "request_id": request_id, "profile": self.profile, "project_dir": self.project_dir,
            "trusted_dirs": list(self.trusted_dirs), "legacy_profile": self.legacy_profile,
        }


def prepare_permission_invocation(request: Any, *, is_new_round: bool) -> PermissionInvocation:
    """Select a round's context without writing metadata or global configuration."""
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    params = request.params if isinstance(request.params, dict) else {}
    explicit = explicit_permission_profile(params)
    sid = str(request.session_id or "").strip()
    from jiuwenswarm.common.permission_round_store import read_permission_round

    receipt = read_permission_round(sid)
    if not is_new_round and receipt is not None and receipt["status"] != "committed":
        raise PermissionProfileError("ROUND_COMMIT_PENDING", "accepted round persistence is unfinished; resume is blocked")
    saved = get_session_metadata(sid, cache_bust=True, enable_writeback=False) if sid else {}
    saved = saved if isinstance(saved, dict) else {}
    profile = receipt.get("default_profile", saved.get("permission_profile")) if receipt else saved.get("permission_profile")
    if not isinstance(profile, str) or profile not in REQUEST_PROFILES:
        if profile is not None:
            raise PermissionProfileError("INVALID_PERMISSION_PROFILE", "saved session permission profile is invalid")
        profile = None
    legacy = None
    if str(request.channel_id or "").lower() in {"xiaoyi", "a2a"}:
        legacy = normalize_permission_profile((request.metadata or {}).get("xiaoyi_permission_profile"))
    requested = explicit if explicit is not None else legacy
    legacy_profile = explicit is None and legacy is not None
    previous_round = receipt["round"] if receipt and receipt["status"] == "committed" else saved.get("permission_round")
    if not is_new_round:
        frozen = previous_round.get("profile") if isinstance(previous_round, dict) else profile
        if frozen is not None and (not isinstance(frozen, str) or frozen not in REQUEST_PROFILES):
            raise PermissionProfileError("INVALID_PERMISSION_PROFILE", "saved round permission profile is invalid")
        if requested is not None and requested != frozen:
            raise PermissionProfileError(
                "INVOCATION_PROFILE_CONFLICT", "resume must keep the original round's permission profile"
            )
        profile = frozen
        if isinstance(previous_round, dict):
            legacy_profile = previous_round.get("legacy_profile", legacy_profile) is True
    elif requested is not None:
        profile = requested
    if (
        explicit is not None
        and params.get("project_dir") is not None
        and _absolute_directory(params["project_dir"]) is None
    ):
        raise PermissionProfileError("INVALID_PROJECT_DIR", "project_dir must be an absolute directory")
    project_dir = registered_permission_project_dir(request, saved)
    directories = params.get("trusted_dirs") or []
    if not is_new_round and isinstance(previous_round, dict):
        directories = previous_round.get("trusted_dirs", directories)
        if "project_dir" in previous_round:
            frozen_root = _absolute_directory(previous_round["project_dir"])
            if managed_permission_policy() and frozen_root != project_dir:
                raise PermissionProfileError("UNAUTHORIZED_PROJECT_DIR", "saved round root no longer matches its registered binding")
            project_dir = frozen_root
    if managed_permission_policy() and directories:
        if not is_new_round:
            raise PermissionProfileError("UNVERIFIED_TRUSTED_DIRS", "resume contains unverified directory grants; start a new round")
        logger.warning("UNVERIFIED_TRUSTED_DIRS: ignoring request directory grants for managed session %s", sid)
        directories = []
    if isinstance(directories, str):
        directories = [directories]
    trusted = (
        tuple(dict.fromkeys(root for value in directories if (root := _absolute_directory(value)) is not None))
        if isinstance(directories, (list, tuple))
        else ()
    )
    return PermissionInvocation(
        profile=profile,
        project_dir=project_dir,
        is_new_round=is_new_round,
        trusted_dirs=trusted,
        save_default=explicit is not None,
        legacy_profile=legacy_profile,
    )


def persist_accepted_permission_invocation(request: Any, binding: PermissionInvocation) -> None:
    """Call only after Core accepted send_input, never during read/prepare/admission."""
    from jiuwenswarm.server.runtime.session.session_metadata import update_session_metadata

    sid = str(request.session_id or "").strip()
    if not sid or not binding.is_new_round:
        return
    update_session_metadata(
        session_id=sid,
        permission_profile=binding.profile if binding.save_default else None,
        permission_round=binding.round_record(request.request_id),
        touch_last_message_at=False,
        sync_write=True,
    )
    from jiuwenswarm.common.permission_round_store import commit_permission_round

    commit_permission_round(request, binding)


def current_permission_workspace() -> Path | None:
    """Use the locked project root carried by the executing worker, never cwd."""
    from jiuwenswarm.common.invocation_context import get_current_invocation_context

    invocation = get_current_invocation_context()
    if invocation is None:
        return None
    if "permission_project_dir" in invocation.metadata:
        root = _absolute_directory(invocation.metadata["permission_project_dir"])
        return Path(root) if root else None
    # Old workers have no new binding. A saved project root is still authoritative.
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    metadata = get_session_metadata(invocation.session_id, enable_writeback=False) if invocation.session_id else {}
    root = _absolute_directory(metadata.get("project_dir")) if isinstance(metadata, dict) else None
    return Path(root) if root else None

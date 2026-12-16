"""A durable admission receipt prevents recovery under a stale permission round."""

import json
from copy import deepcopy
from pathlib import PureWindowsPath

from jiuwenswarm.common.config import dump_json_atomic
from jiuwenswarm.common.permission_invocation import PermissionProfileError


def _path(session_id):
    from jiuwenswarm.server.runtime.session.session_metadata import get_agent_sessions_dir
    from jiuwenswarm.common.utils import is_persistable_session_id

    sid = str(session_id or "").strip()
    if sid in {".", ".."} or any(c in sid for c in "/\\:") or any(ord(c) < 32 for c in sid):
        raise PermissionProfileError("INVALID_SESSION_ID", "permission round requires a plain session identifier")
    if not is_persistable_session_id(sid):
        return None
    if PureWindowsPath(sid).name != sid:
        raise PermissionProfileError("INVALID_SESSION_ID", "invalid session identifier")
    base = get_agent_sessions_dir().resolve()
    directory = base / sid
    path = directory / "permission-round.json"
    if directory.resolve() != directory or path.is_symlink():
        raise PermissionProfileError("INVALID_SESSION_ID", "session permission storage cannot be redirected")
    return path


def read_permission_round(session_id):
    path = _path(session_id)
    if path is None or not path.exists():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(value, dict) or value.get("schema_version") != 1
                or value.get("status") not in ("pending", "committed")
                or not isinstance(value.get("request_id"), str) or not value["request_id"]
                or not isinstance(value.get("round"), dict)):
            raise ValueError("invalid round receipt")
        return value
    except (ValueError, OSError) as exc:
        raise PermissionProfileError("ROUND_COMMIT_PENDING", "permission round receipt is unreadable; recovery is blocked") from exc


def begin_permission_round(request, binding):
    path = _path(request.session_id)
    if path is None or not binding.is_new_round:
        return None
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    previous = read_permission_round(request.session_id)
    saved = get_session_metadata(str(request.session_id), cache_bust=True, enable_writeback=False)
    default = (previous or {}).get("default_profile", saved.get("permission_profile"))
    path.parent.mkdir(parents=True, exist_ok=True)
    dump_json_atomic(path, {
        "schema_version": 1, "status": "pending", "request_id": request.request_id,
        "round": binding.round_record(request.request_id), "default_profile": default,
    })
    return previous


def restore_rejected_permission_round(request, previous):
    path = _path(request.session_id)
    if path is None:
        return
    current = read_permission_round(request.session_id)
    if current is None or current["request_id"] != request.request_id or current["status"] != "pending":
        raise PermissionProfileError("ROUND_COMMIT_PENDING", "round receipt changed during admission")
    if previous is None:
        path.unlink()
    else:
        dump_json_atomic(path, previous)


def commit_permission_round(request, binding):
    path = _path(request.session_id)
    if path is None or not binding.is_new_round:
        return
    current = read_permission_round(request.session_id)
    if current is not None and current["request_id"] != request.request_id:
        raise PermissionProfileError("ROUND_COMMIT_PENDING", "cannot commit another round's receipt")
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    saved = get_session_metadata(str(request.session_id), cache_bust=True, enable_writeback=False)
    default = binding.profile if binding.save_default else (current or {}).get("default_profile", saved.get("permission_profile"))
    path.parent.mkdir(parents=True, exist_ok=True)
    dump_json_atomic(path, {
        "schema_version": 1, "status": "committed", "request_id": request.request_id,
        "round": deepcopy(binding.round_record(request.request_id)), "default_profile": default,
    })

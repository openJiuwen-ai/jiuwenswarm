# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Current-session labels for a creation attempt or an existing session."""

from collections.abc import Mapping
from contextlib import contextmanager
from typing import Iterator

from openjiuwen.core.events import SessionContext

from jiuwenswarm.extensions_v2.event_types.session_tags import (
    MAX_SESSION_TAGS, SessionTagError, SessionTagInput, SessionTagResult, TagAction, normalize_tag_input, valid_tags,
)
from jiuwenswarm.server.runtime.session import lifecycle
from jiuwenswarm.server.runtime.session.session_history import resolve_session_dir
from jiuwenswarm.server.runtime.session.session_history_ops import require_session_id


def _check_identity(context: SessionContext, metadata: Mapping[str, object]) -> None:
    for key in ("channel_id", "user_id"):
        if (context.metadata.get(key) or None) != (metadata.get(key) or None):
            raise SessionTagError("TAG_ACCESS_DENIED")


def pending_tags(context: SessionContext) -> list[str] | None:
    """Resolve the host-owned label list for this creation, if any."""
    from jiuwenswarm.server.runtime.session.create_events import pending_metadata

    pending = pending_metadata(context.session_id)
    if pending is None:
        return None
    _check_identity(context, pending.context.metadata)
    return pending.tags


def _metadata(context: SessionContext) -> tuple:
    session_id = require_session_id(context.session_id)
    directory, error = resolve_session_dir(session_id, create=False)
    if error or directory is None:
        raise SessionTagError("TAG_ACCESS_DENIED")
    if not directory.is_dir():
        raise SessionTagError("TAG_SESSION_NOT_FOUND")
    path = directory / "metadata.json"
    try:
        path.resolve().relative_to(directory.resolve())
    except ValueError:
        raise SessionTagError("TAG_ACCESS_DENIED") from None
    if not path.is_file():
        raise SessionTagError("TAG_SESSION_NOT_FOUND")
    value = lifecycle.read_json(path)
    if not value or value.get("session_id", session_id) != session_id:
        raise SessionTagError("TAG_BINDING_MISMATCH")
    _check_identity(context, value)
    return path, value


@contextmanager
def _locked_metadata(context: SessionContext) -> Iterator[tuple]:
    """Use the existing project-before-session lock order; recheck any rebind."""
    path, initial = _metadata(context)
    project_id = lifecycle.project_id_for(initial)
    with lifecycle.resource_lock("project", project_id), lifecycle.resource_lock("session", context.session_id):
        path, current = _metadata(context)
        if lifecycle.project_id_for(current) != project_id:
            raise SessionTagError("TAG_BINDING_MISMATCH")
        lifecycle.guard(context.session_id, project_id)
        yield path, current


def _labels(metadata: dict) -> list[str]:
    value = metadata.get("tags", [])
    if not valid_tags(value):
        raise SessionTagError("TAG_DATA_INVALID")
    return list(value)


def session_tag_snapshot(context: SessionContext) -> tuple[list[str], int]:
    """Capture labels and the existing lifecycle generation under one fence."""
    try:
        with _locked_metadata(context) as (_, metadata):
            return _labels(metadata), lifecycle.state("session", context.session_id).get("generation", 0)
    except SessionTagError:
        raise
    except lifecycle.LifecycleError:
        raise SessionTagError("TAG_LIFECYCLE_BLOCKED") from None
    except Exception:
        raise SessionTagError("TAG_READ_FAILED") from None


def read_session_tags(context: SessionContext) -> list[str]:
    """Read independent labels; missing fields are empty, missing Sessions fail."""
    return session_tag_snapshot(context)[0]


def apply_session_tag(tags: list[str], arguments: SessionTagInput) -> SessionTagResult:
    """Apply one validated operation in place and return an independent view."""
    tag = arguments["tag"]
    action = arguments["action"]
    if action == "rename":
        if tag not in tags:
            raise SessionTagError("TAG_NOT_FOUND")
        target = arguments["new_tag"]
        changed = tag != target
        if changed:
            if target in tags:
                raise SessionTagError("TAG_ALREADY_EXISTS")
            tags[tags.index(tag)] = target
    elif action == "add":
        changed = tag not in tags
        if changed:
            if len(tags) >= MAX_SESSION_TAGS:
                raise SessionTagError("TAG_LIMIT_EXCEEDED")
            tags.append(tag)
    else:
        changed = tag in tags
        if changed:
            tags.remove(tag)
    return {"tags": list(tags), "changed": changed}


def update_session_tag(
    context: SessionContext, tag: str, action: TagAction, generation: int | None = None,
    *, new_tag: str | None = None,
) -> SessionTagResult:
    """Apply one idempotent set operation under the normal persistence fences."""
    from jiuwenswarm.server.runtime.session.session_metadata import (
        _MetadataWriteOptions, _write_metadata_unfenced, invalidate_session_metadata_view,
    )

    arguments = normalize_tag_input(tag, action, new_tag=new_tag)
    try:
        with _locked_metadata(context) as (_, metadata):
            lifecycle.write_guard(context.session_id, generation)
            tags = _labels(metadata)
            result = apply_session_tag(tags, arguments)
            if result["changed"]:
                # Only labels change; activity, counters and all other fields retain their values.
                # Reuse the metadata writer's partial merge and bounded Windows
                # replacement retry; lifecycle.atomic_json alone has no such retry.
                _write_metadata_unfenced(
                    context.session_id, {"tags": tags},
                    _MetadataWriteOptions(merge_fields=frozenset({"tags"}), owns_tags=True),
                )
                invalidate_session_metadata_view(context.session_id)
            return result
    except SessionTagError:
        raise
    except lifecycle.LifecycleError:
        raise SessionTagError("TAG_LIFECYCLE_BLOCKED") from None
    except Exception:
        raise SessionTagError("TAG_WRITE_FAILED") from None

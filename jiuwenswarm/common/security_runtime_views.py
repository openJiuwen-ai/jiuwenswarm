"""Compile detached per-profile views from one published policy revision."""

from copy import deepcopy
from typing import Any

from jiuwenswarm.common.permission_profile import permission_profile_config_patch
from jiuwenswarm.common.security_config_compose import compose_candidate, ensure_composition_supported


REQUEST_PROFILES = ("default", "auto_approve", "full_access")
RUNTIME_VIEWS_KEY = "runtime_permission_views"


def compile_runtime_views(
    settings: dict[str, Any],
    sources: dict[str, dict[str, Any]],
    revision: str,
    *, product_defaults: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Select presets/actions before composition; explicit policy keeps priority.

    The returned bundle is derived data published atomically with permissions.
    No source files are read by an individual tool check.
    """
    profiles = {}
    for profile in REQUEST_PROFILES:
        configured = deepcopy(settings)
        permissions = configured.setdefault("permissions", {})
        patch = permission_profile_config_patch(profile)
        permissions.update(enabled=patch["enabled"], permission_mode=patch["permission_mode"])
        permissions.setdefault("file_guard", {}).setdefault("defaults", {}).update(
            read=patch["file_guard_read"],
            write=patch["file_guard_write"],
            exec=patch["file_guard_exec"],
        )
        selected_sources = deepcopy(sources)
        group_profile = "full_access" if profile == "full_access" else "default"
        for owner, source in selected_sources.items():
            if owner == "builtin":
                continue
            for rule in source.get("permissions", {}).get("rules", []):
                actions = rule.pop("profile_actions", None)
                if isinstance(actions, dict) and group_profile in actions:
                    rule["action"] = actions[group_profile]
        from jiuwenswarm.common.security_product_defaults import selected_default_manifest

        manifest = selected_default_manifest(product_defaults, sources.get("user", {}), selected_sources.get("user", {}))
        native = compose_candidate(
            configured, selected_sources, revision, group_profile=group_profile, product_defaults=manifest,
        )
        # Preset tools are only the fallback for names absent from explicit sources.
        # Do not overwrite a user/cloud/builtin ask or deny after composition.
        native["composition"]["tool_fallbacks"] = {
            name: value for name, value in patch["tools"].items() if name not in native["tools"]
        }
        native["tools"] = {**patch["tools"], **native["tools"]}
        if native["composition"]["schema_version"] == 1:
            workspace = native.get("file_guard", {}).get("workspace")
            if isinstance(workspace, dict) and workspace:
                # A legacy independent workspace had implicit ASK on omitted
                # axes. Keep it when the request view gains v2 metadata.
                native["file_guard"]["workspace"] = {
                    axis: workspace.get(axis, "ask") for axis in ("read", "write", "exec")
                }
        native["composition"]["resolved_permission_profile"] = profile
        ensure_composition_supported(native)
        profiles[profile] = native
    return {
        "schema_version": 1,
        "revision": revision,
        "profiles": profiles,
        "instance_permissions": compose_candidate(settings, sources, revision, product_defaults=product_defaults),
    }


def select_runtime_view(config: dict[str, Any], profile: str | None) -> dict[str, Any] | None:
    """Return a detached published view; refuse stale/missing requested views."""
    if profile is None:
        return None
    bundle = (config.get("security") or {}).get(RUNTIME_VIEWS_KEY)
    composition = (config.get("permissions") or {}).get("composition") or {}
    if bundle is None:
        if composition.get("schema_version") == 2:
            raise RuntimeError("requested runtime permission views are unavailable")
        return None  # Legacy, unmanaged configuration keeps its original path.
    if (
        not isinstance(bundle, dict)
        or bundle.get("schema_version") != 1
        or bundle.get("revision") != composition.get("revision")
    ):
        raise RuntimeError("runtime permission views do not match the published revision")
    if config.get("permissions") != bundle.get("instance_permissions"):
        raise RuntimeError("runtime permission views do not match the published permissions")
    view = (bundle.get("profiles") or {}).get(profile)
    if (
        not isinstance(view, dict)
        or (view.get("composition") or {}).get("revision") != bundle["revision"]
        or (view.get("composition") or {}).get("resolved_permission_profile") != profile
    ):
        raise RuntimeError("requested runtime permission view is unavailable")
    return deepcopy(view)

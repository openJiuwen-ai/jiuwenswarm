#!/usr/bin/env python3
"""Register a local agent_template package in marketplace.json.

Reads manifest from plugins/agent_templates/local/<agent-name>/ and upserts
an entry into plugins/agent_templates/marketplace.json.

Usage:
    register_template.py <agent-name>                  # create mode, no bump
    register_template.py <path-to-package-dir> --bump # update mode, bump patch

``--bump`` is for update mode. When the marketplace entry for this package
already has ``installed=true``, it increments the manifest ``version`` patch
segment (1.2.3 -> 1.2.4) and writes it back before upserting. The runtime
equip handle compares ``(name, version)`` to decide reload; without a version
change an in-place update of an installed expert would keep running the old
package. If ``installed`` is false or the entry is missing, ``--bump`` only
upserts marketplace metadata and leaves ``manifest.json`` version unchanged.
create mode omits ``--bump`` and registers ``1.0.0`` as installed.

Exit code: 0 success, 1 failure.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any


def write_stdout(text: str) -> None:
    """CLI product output to fd 1 (avoid print/sys.stdout for G.LOG.02)."""
    os.write(1, text.encode("utf-8"))

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")


from workspace_paths import get_agent_workspace_dir


def get_agent_templates_local_dir() -> Path:
    return get_agent_workspace_dir() / "plugins" / "agent_templates" / "local"


def _infer_marketplace_path(pkg_dir: Path) -> Path | None:
    """Derive marketplace.json from .../agent_templates/local/<name> layout."""
    parts = pkg_dir.resolve().parts
    try:
        local_idx = parts.index("local")
    except ValueError:
        return None
    if local_idx < 1 or parts[local_idx - 1] != "agent_templates":
        return None
    return Path(*parts[:local_idx]) / "marketplace.json"


def get_marketplace_path(pkg_dir: Path | None = None) -> Path:
    if pkg_dir is not None:
        inferred = _infer_marketplace_path(pkg_dir)
        if inferred is not None:
            return inferred
    return get_agent_workspace_dir() / "plugins" / "agent_templates" / "marketplace.json"


def resolve_pkg(arg: str) -> Path:
    p = Path(arg).expanduser()
    if p.is_dir():
        return p.resolve()
    local = get_agent_templates_local_dir() / arg
    if local.is_dir():
        return local.resolve()
    raise FileNotFoundError(
        f"Package directory not found: {arg} (also checked {get_agent_templates_local_dir()})"
    )


def _bump_patch(version: str) -> str:
    """Increment the patch segment of a semver-ish string (1.2.3 -> 1.2.4).

    Falls back to appending ``+1`` when the value is not ``X.Y.Z`` digits, so a
    hand-edited non-semver version still changes rather than silently no-op.
    """
    parts = version.split(".")
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        return f"{parts[0]}.{parts[1]}.{int(parts[2]) + 1}"
    return f"{version}+1"


def _maybe_bump_version(
    pkg_dir: Path, manifest: dict[str, Any], *, bump: bool
) -> str:
    """Return the effective version, bumping the manifest on disk when asked.

    create (``bump=False``): keep the manifest version as-is, defaulting to
    ``1.0.0`` when missing/empty. update (``bump=True``): always bump patch and
    write the new version back to manifest.json before the marketplace upsert.
    """
    raw = manifest.get("version")
    cur = raw.strip() if isinstance(raw, str) and raw.strip() else "1.0.0"
    if not bump:
        return cur
    new = _bump_patch(cur)
    manifest["version"] = new
    (pkg_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return new


def _entry_from_manifest(manifest: dict[str, Any], package_id: str) -> dict[str, Any]:
    manifest_name = str(manifest.get("name") or "").strip()
    if manifest_name != package_id:
        raise ValueError(
            f"manifest.json: name ({manifest_name!r}) must match the package directory ({package_id!r})"
        )
    return {
        "id": package_id,
        "source": "local",
        "installed": True,
    }


def _slim_marketplace_entry(entry: dict[str, Any]) -> dict[str, Any]:
    slim: dict[str, Any] = {"id": entry.get("id")}
    source = entry.get("source")
    if isinstance(source, str) and source:
        slim["source"] = source
    slim["installed"] = bool(entry.get("installed", False))
    return slim


def _read_marketplace_plugins(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot parse marketplace.json: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("marketplace.json must contain a JSON object at the top level")
    plugins = data.get("plugins")
    if plugins is None:
        return []
    if not isinstance(plugins, list):
        raise ValueError("marketplace.json: plugins must be an array")
    return [entry for entry in plugins if isinstance(entry, dict)]


def _upsert_plugin_entry(
    plugins: list[dict[str, Any]], entry: dict[str, Any]
) -> None:
    package_id = entry["id"]
    for index, existing in enumerate(plugins):
        if existing.get("id") != package_id:
            continue
        merged = _slim_marketplace_entry(entry)
        if existing.get("installed") is True:
            merged["installed"] = True
        plugins[index] = merged
        return
    plugins.append(_slim_marketplace_entry(entry))


def register_package(pkg_dir: Path, *, bump: bool = False) -> dict[str, Any]:
    package_id = pkg_dir.name
    if len(package_id) < 2 or not NAME_RE.match(package_id):
        raise ValueError(f"Package directory name {package_id!r} must use kebab-case")

    manifest_path = pkg_dir / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError(f"Missing manifest.json: {manifest_path}")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot parse manifest.json: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ValueError("manifest.json must contain a JSON object at the top level")
    if manifest.get("package_type") != "agent_template":
        raise ValueError(
            f"package_type must be 'agent_template', got {manifest.get('package_type')!r}"
        )

    marketplace_path = get_marketplace_path(pkg_dir)
    plugins = [
        _slim_marketplace_entry(item)
        for item in _read_marketplace_plugins(marketplace_path)
    ]
    existing = next(
        (item for item in plugins if item.get("id") == package_id),
        None,
    )
    should_bump = (
        bump
        and existing is not None
        and existing.get("installed") is True
    )

    # Bump mutates manifest.json in place; marketplace only stores id/source/installed.
    effective_version = _maybe_bump_version(pkg_dir, manifest, bump=should_bump)
    if "[TODO" in json.dumps(manifest, ensure_ascii=False):
        raise ValueError(
            "Replace the remaining [TODO] placeholders in the manifest and run validate_template.py"
        )
    entry = _entry_from_manifest(manifest, package_id)
    _upsert_plugin_entry(plugins, entry)
    marketplace_path.parent.mkdir(parents=True, exist_ok=True)
    marketplace_path.write_text(
        json.dumps({"plugins": plugins}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    final = dict(next(item for item in plugins if item.get("id") == package_id))
    final["_bump_skipped"] = bump and not should_bump
    final["_version"] = effective_version
    return final


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="Register a local agent_template package in marketplace.json."
    )
    parser.add_argument(
        "target",
        help="Absolute package path or agent name under local/",
    )
    parser.add_argument(
        "--bump",
        action="store_true",
        help="For updates only. Increment the manifest patch version before registration "
        "if the marketplace entry has installed=true. Otherwise register without "
        "changing the version. Omit this flag for new packages.",
    )
    args = parser.parse_args()

    try:
        pkg_dir = resolve_pkg(args.target)
        entry = register_package(pkg_dir, bump=args.bump)
    except (FileNotFoundError, ValueError) as exc:
        write_stdout(f"Error: {exc}\n")
        return 1

    marketplace_path = get_marketplace_path(pkg_dir)
    write_stdout(f"Registered agent_template: {entry['id']}\n")
    write_stdout(f"  Package:     {pkg_dir}\n")
    write_stdout(f"  Marketplace: {marketplace_path}\n")
    write_stdout(f"  Version:     {entry.pop('_version', '')}\n")
    write_stdout(
        f"  installed:   {entry['installed']}  source: {entry['source']}\n"
    )
    if entry.pop("_bump_skipped", False):
        write_stdout("  bump:        skipped (not installed, version unchanged)\n")
    write_stdout("\nNEXT:   Registration complete. Start a new chat and equip the expert.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

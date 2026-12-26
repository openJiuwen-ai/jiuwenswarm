"""Install-time migration for the bundled capability catalog."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
from pathlib import Path
import tempfile

logger = logging.getLogger(__name__)
BUILTIN_CATALOG_NAME = "workswarm-builtin"
_APP_BUILDER_SKILL = "references/capabilities/workswarm-app-builder/SKILL.md"
_APP_BUILDER_GUIDES = ("ai-roles.md", "single-npc.md")
_CATALOG_NAVIGATION = ("SKILL.md", "references/catalog.md")
_PLUGIN_DEV = "jiuwen-system-plugin-dev"
_LEGACY_PLUGIN_CONVERTER = "deepseek-harness-plugin-converter"


def _catalog_name_conflict(skills_dir: Path, name: str, *, include_catalog: bool) -> str | None:
    """Return a conflict with the installed catalog and optionally its own name."""
    if not name or name in {".", ".."} or any(char in name for char in ("/", "\\", ":")):
        return None
    catalog = skills_dir / BUILTIN_CATALOG_NAME
    try:
        if not (catalog / "SKILL.md").is_file():
            return None
        catalog_root = catalog.resolve()
        if catalog_root.parent != skills_dir.resolve():
            return None
        if (skills_dir / name).resolve() == catalog_root:
            return f"技能 {name} 是内置总目录，不可覆盖" if include_catalog else None
        capability = catalog / "references" / "capabilities" / name
        if not (capability / "SKILL.md").is_file() or not capability.resolve().is_relative_to(catalog_root):
            return None
    except (OSError, RuntimeError):
        return None
    if include_catalog:
        # 安装语境：内置能力已可用且不应被改名副本遮蔽，给出可执行的引导。
        return builtin_capability_install_hint(name)
    # 成员语境（总目录成员不可复制为独立技能）：保留原始限制文案。
    return f"技能 {name} 与内置子技能重名，请更换名称后安装"


def builtin_capability_install_hint(name: str) -> str:
    """Friendly, actionable hint for installing over a builtin capability.

    The legacy conflict text ("请更换名称后安装") misleads users: builtin
    capabilities are already usable through the catalog and must not be
    shadowed by a renamed copy, so the right action is to use the capability
    directly instead of installing anything.
    """
    return f"技能 {name} 是平台内置能力，无需安装，可直接在对话中使用"


def builtin_catalog_name_conflict(skills_dir: Path, name: str) -> str | None:
    """Return a conflict with the installed catalog or one of its capabilities."""
    return _catalog_name_conflict(skills_dir, name, include_catalog=True)


def builtin_catalog_member_conflict(skills_dir: Path, name: str) -> str | None:
    """Return a conflict only when name belongs to the installed catalog.

    Installing the catalog entry itself stays allowed so the catalog can be
    materialized; catalog members must be used through that entry.
    """
    return _catalog_name_conflict(skills_dir, name, include_catalog=False)


def list_installed_catalog_capabilities(catalog_dir: Path) -> list[str]:
    """Return capability directory names shipped inside an installed catalog."""
    names: list[str] = []
    root = catalog_dir / "references" / "capabilities"
    try:
        if not root.is_dir():
            return []
        catalog_root = catalog_dir.resolve()
        for child in root.iterdir():
            if not child.is_dir() or child.is_symlink():
                continue
            if not (child / "SKILL.md").is_file():
                continue
            if not child.resolve().is_relative_to(catalog_root):
                continue
            names.append(child.name)
    except (OSError, RuntimeError, ValueError):
        return []
    return sorted(names)


def catalog_capability_available(skills_dir: Path, name: str) -> bool:
    """The installed catalog already contains this capability directory."""
    candidate = str(name or "").strip()
    if not candidate or candidate in {".", ".."} or any(char in candidate for char in ("/", "\\", ":")):
        return False
    catalog = skills_dir / BUILTIN_CATALOG_NAME
    try:
        if not (catalog / "SKILL.md").is_file():
            return False
        if catalog.resolve().parent != skills_dir.resolve():
            return False
    except (OSError, RuntimeError, ValueError):
        return False
    return candidate in list_installed_catalog_capabilities(catalog)


def is_builtin_catalog_capability(skills_dir: Path, name: str) -> bool:
    """Return whether ``name`` is an installed leaf inside the builtin catalog."""
    if not name or name in {".", ".."} or any(char in name for char in ("/", "\\", ":")):
        return False
    catalog = skills_dir / BUILTIN_CATALOG_NAME
    try:
        if not (catalog / "SKILL.md").is_file():
            return False
        catalog_root = catalog.resolve()
        if catalog_root.parent != skills_dir.resolve():
            return False
        capability = catalog / "references" / "capabilities" / name
        if not (capability / "SKILL.md").is_file():
            return False
        return capability.resolve().is_relative_to(catalog_root)
    except (OSError, RuntimeError):
        return False


def with_builtin_catalog(skills: list[str], skills_dir: Path) -> list[str]:
    """Keep explicit capability names and add the builtin catalog entry point."""
    if not skills or not (skills_dir / BUILTIN_CATALOG_NAME / "SKILL.md").is_file():
        return skills
    migrated: set[str] = set()
    state_file = skills_dir / "skills_state.json"
    if state_file.is_file():
        try:
            state = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            state = None
        if isinstance(state, dict):
            raw_migrated = state.get("builtin_catalog_migrated", [])
            if isinstance(raw_migrated, list):
                migrated = {item for item in raw_migrated if isinstance(item, str)}
    if any(
        not (skills_dir / name).exists()
        and (name in migrated or is_builtin_catalog_capability(skills_dir, name))
        for name in skills
    ):
        return list(dict.fromkeys([BUILTIN_CATALOG_NAME, *skills]))
    return skills


def skill_tree_digest(directory: Path) -> str:
    """Hash resource paths and bytes without including runtime Python caches."""
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*"), key=lambda item: item.relative_to(directory).as_posix()):
        if "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        if path.is_symlink():
            raise ValueError(f"Refusing to migrate a linked skill resource: {path}")
        if path.is_file():
            digest.update(path.relative_to(directory).as_posix().encode("utf-8"))
            digest.update(b"\0")
            content = path.read_bytes()
            try:
                content.decode("utf-8")
            except UnicodeDecodeError:
                pass
            else:
                content = content.replace(b"\r\n", b"\n")
            digest.update(hashlib.sha256(content).digest())
    return digest.hexdigest()


def _install_missing_catalog_capabilities(builtin_dir: Path, catalog: Path) -> None:
    """Publish new bundled capabilities without replacing any existing leaf."""
    source_root = builtin_dir / BUILTIN_CATALOG_NAME / "references" / "capabilities"
    if not source_root.is_dir():
        return
    destination_root = catalog / "references" / "capabilities"
    if destination_root.is_symlink() or not destination_root.resolve().is_relative_to(catalog.resolve()):
        raise ValueError("Catalog capability directory escapes workspace")
    destination_root.mkdir(parents=True, exist_ok=True)
    for source in sorted(source_root.iterdir()):
        if not source.is_dir() or source.is_symlink() or not (source / "SKILL.md").is_file():
            continue
        target = destination_root / source.name
        if target.exists() or target.is_symlink():
            continue
        # The caller holds the install lock. Publish the complete leaf on the
        # same filesystem so interrupted copies never become discoverable.
        with tempfile.TemporaryDirectory(prefix=".builtin-capability-", dir=destination_root) as directory:
            staged = Path(directory) / source.name
            shutil.copytree(source, staged)
            staged.rename(target)


def _replace_catalog_file(target: Path, content: bytes) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=".catalog-file-", dir=target.parent)
    try:
        try:
            stream = os.fdopen(descriptor, "wb")
        except Exception:
            os.close(descriptor)
            raise
        with stream:
            stream.write(content)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _install_app_builder_guides(source: Path, target: Path, catalog: Path) -> bool:
    """Place new guides before switching the trusted instructions that link to them."""
    pending = []
    for name in _APP_BUILDER_GUIDES:
        guide = target.parent / "references" / name
        content = (source.parent / "references" / name).read_bytes()
        if guide.is_symlink() or not guide.resolve().is_relative_to(catalog.resolve()):
            return False
        if guide.exists():
            if not guide.is_file() or guide.read_bytes().replace(b"\r\n", b"\n") != content.replace(b"\r\n", b"\n"):
                return False
        else:
            pending.append((guide, content))
    for guide, content in pending:
        guide.parent.mkdir(parents=True, exist_ok=True)
        _replace_catalog_file(guide, content)
    return True


def _known_version(versions: dict, name: str, digest: str) -> bool:
    """Match only recorded hashes of shipped files or complete capability trees."""
    return any(
        isinstance(item, dict) and item.get("digest") == digest
        for item in versions.get(name, [])
    )


def _refresh_catalog_files(
    builtin_dir: Path,
    catalog: Path,
    versions: dict,
    preserve: frozenset[str],
) -> None:
    """Refresh bundled files that exactly match a known shipped version."""
    for name in (*_CATALOG_NAVIGATION, "skill_display.md", _APP_BUILDER_SKILL):
        if name in preserve:
            continue
        target = catalog / name
        source = builtin_dir / BUILTIN_CATALOG_NAME / name
        if not target.resolve().is_relative_to(catalog.resolve()):
            raise ValueError("Catalog file escapes workspace")
        if not target.is_file() or not source.is_file() or target.is_symlink():
            continue
        previous = target.read_bytes()
        replacement = source.read_bytes()
        if previous.replace(b"\r\n", b"\n") == replacement.replace(b"\r\n", b"\n"):
            continue
        digest = hashlib.sha256(previous.replace(b"\r\n", b"\n")).hexdigest()
        if not _known_version(versions.get("_catalog_files", {}), name, digest):
            continue
        if name == _APP_BUILDER_SKILL and not _install_app_builder_guides(source, target, catalog):
            continue
        backup = catalog / ".legacy" / "catalog-files" / f"{name}-{digest[:12]}"
        if not backup.resolve().is_relative_to(catalog.resolve()):
            raise ValueError("Catalog file archive escapes workspace")
        backup.parent.mkdir(parents=True, exist_ok=True)
        if backup.exists() and backup.read_bytes() != previous:
            raise ValueError("Conflicting catalog file archive")
        backup.write_bytes(previous)
        _replace_catalog_file(target, replacement)


def _capability_backup(catalog: Path, name: str, digest: str) -> Path:
    """Choose a fresh archive path for a replaced or merged catalog entry."""
    root = catalog / ".legacy" / "catalog-capabilities"
    if not root.resolve().is_relative_to(catalog.resolve()):
        raise ValueError("Catalog capability archive escapes workspace")
    root.mkdir(parents=True, exist_ok=True)
    backup = root / f"{name}-{digest[:12]}"
    suffix = 0
    while backup.exists() or backup.is_symlink():
        suffix += 1
        backup = root / f"{name}-{digest[:12]}-{suffix}"
    return backup


def _refresh_catalog_capabilities(
    builtin_dir: Path,
    catalog: Path,
    versions: dict,
    preserve: frozenset[str],
) -> None:
    """Refresh unmodified catalog leaves and preserve user-customized copies."""
    source_root = builtin_dir / BUILTIN_CATALOG_NAME / "references" / "capabilities"
    target_root = catalog / "references" / "capabilities"
    if not source_root.is_dir() or not target_root.is_dir():
        return
    for source in sorted(source_root.iterdir()):
        target = target_root / source.name
        if source.name in preserve or not source.is_dir() or source.is_symlink():
            continue
        if not target.is_dir() or target.is_symlink():
            continue
        try:
            source_digest = skill_tree_digest(source)
            target_digest = skill_tree_digest(target)
        except (OSError, ValueError) as exc:
            logger.warning("Preserving unreadable catalog capability %s: %s", source.name, exc)
            continue
        if source_digest == target_digest:
            continue
        if not _known_version(versions, source.name, target_digest):
            continue

        backup = _capability_backup(catalog, source.name, target_digest)
        with tempfile.TemporaryDirectory(prefix=".builtin-capability-refresh-", dir=target_root) as directory:
            staged = Path(directory) / source.name
            shutil.copytree(source, staged)
            target.rename(backup)
            try:
                staged.rename(target)
            except Exception:
                if not target.exists() and backup.exists():
                    backup.rename(target)
                raise


def _plugin_route_ready(seed: Path, catalog: Path, *, upgrades: dict | None = None) -> bool:
    """Check the installed route, optionally accounting for pending trusted upgrades."""
    versions = upgrades or {}
    relative = Path("references/capabilities") / _PLUGIN_DEV
    source, target = seed / relative, catalog / relative
    if not target.is_dir() or target.resolve() != target.parent.resolve() / target.name:
        return False
    if source.is_symlink() or not (source / "SKILL.md").is_file() or not (source / "tasks/dsh-convert.md").is_file():
        return False
    digest = skill_tree_digest(target)
    if digest != skill_tree_digest(source) and not _known_version(versions, _PLUGIN_DEV, digest):
        return False
    link = f"{_PLUGIN_DEV}/SKILL.md".encode()
    for name in _CATALOG_NAVIGATION:
        page = catalog / name
        if page.is_symlink() or not page.is_file() or not page.resolve().is_relative_to(catalog.resolve()):
            return False
        content = page.read_bytes().replace(b"\r\n", b"\n")
        digest = hashlib.sha256(content).hexdigest()
        if _known_version(versions.get("_catalog_files", {}), name, digest):
            content = (seed / name).read_bytes()
        if _LEGACY_PLUGIN_CONVERTER.encode() in content or link not in content:
            return False
    return True


def _legacy_converter_digest(converter: Path, versions: dict) -> str | None:
    """Return the shipped digest only for a regular, unmodified legacy directory."""
    if not converter.is_dir() or converter.resolve() != converter.parent.resolve() / converter.name:
        return None
    digest = skill_tree_digest(converter)
    return digest if _known_version(versions, converter.name, digest) else None


def _refresh_installed_catalog(builtin_dir: Path, catalog: Path, versions: dict) -> None:
    """Keep the old developer guides and their callers together during the merge."""
    seed = builtin_dir / BUILTIN_CATALOG_NAME
    relative = Path("references/capabilities") / _LEGACY_PLUGIN_CONVERTER
    converter = catalog / relative
    preserve: frozenset[str] = frozenset()
    archive_digest = None
    if (converter.exists() or converter.is_symlink()) and not (seed / relative).exists():
        # A customized converter still links to files removed from the new developer.
        try:
            digest = _legacy_converter_digest(converter, versions)
            if digest and _plugin_route_ready(seed, catalog, upgrades=versions):
                archive_digest = digest
        except (OSError, RuntimeError, ValueError) as exc:
            logger.warning("Preserving legacy plugin skills: %s", exc)
        if not archive_digest:
            preserve = frozenset((_PLUGIN_DEV, *_CATALOG_NAVIGATION, "skill_display.md"))

    _refresh_catalog_capabilities(builtin_dir, catalog, versions, preserve)
    _refresh_catalog_files(builtin_dir, catalog, versions, preserve)
    if not archive_digest:
        return
    try:
        # Recheck what was published, without allowing any pending upgrades.
        if _plugin_route_ready(seed, catalog) and _legacy_converter_digest(converter, versions) == archive_digest:
            converter.rename(_capability_backup(catalog, converter.name, archive_digest))
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("Preserving legacy plugin converter: %s", exc)


def migrate_builtin_catalog(builtin_dir: Path, skills_dir: Path) -> None:
    """Archive unchanged, source-confirmed legacy installs after catalog install.

    Modified or unregistered copies stay in place. Archives live below the
    catalog's SKILL.md boundary, so neither discovery implementation expands
    them into independent skills. State is committed only after each move;
    retries recognize an archive left by an interrupted migration.
    """
    catalog = skills_dir / BUILTIN_CATALOG_NAME
    if not (catalog / "SKILL.md").is_file():
        return
    state_file = skills_dir / "skills_state.json"
    if not state_file.is_file():
        return
    state = json.loads(state_file.read_text(encoding="utf-8"))
    if not isinstance(state, dict):
        raise ValueError("Skill state must be an object")
    hashes = json.loads((builtin_dir / BUILTIN_CATALOG_NAME / "legacy_hashes.json").read_text(encoding="utf-8"))
    versions_file = builtin_dir / BUILTIN_CATALOG_NAME / "legacy_versions.json"
    versions = json.loads(versions_file.read_text(encoding="utf-8")) if versions_file.is_file() else {}
    _install_missing_catalog_capabilities(builtin_dir, catalog)
    _refresh_installed_catalog(builtin_dir, catalog, versions)
    plugins = state.get("installed_plugins", [])
    configs = state.get("skill_configs", {})
    if not isinstance(plugins, list) or not isinstance(configs, dict):
        raise ValueError("Invalid legacy skill state")
    local_names = {item.get("name") for item in state.get("local_skills", []) if isinstance(item, dict)}
    migrated = set(state.get("builtin_catalog_migrated", []))
    disabled = set(state.get("builtin_catalog_disabled", []))
    customized = set(state.get("builtin_catalog_customized", []))
    retained = []
    for plugin in plugins:
        name = plugin.get("name") if isinstance(plugin, dict) else None
        if (name not in hashes or name in local_names
                or plugin.get("source", plugin.get("marketplace")) != "builtin"):
            retained.append(plugin)
            continue
        source = skills_dir / name
        archive = catalog / ".legacy" / name
        expected = {hashes[name]}
        for item in versions.get(name, []):
            if isinstance(item, dict) and item.get("digest"):
                expected.add(item["digest"])
        try:
            if source.is_symlink() or archive.is_symlink():
                raise ValueError("Linked legacy skill")
            if source.exists():
                digest = skill_tree_digest(source)
                if digest not in expected:
                    logger.warning("Preserving customized legacy builtin as a local skill: %s", name)
                    customized.add(name)
                    retained.append({**plugin, "source": "local", "marketplace": "local", "legacy_builtin": True})
                    continue
                # A previously archived copy must not prevent a verified old
                # install from being migrated again. Preserve both copies.
                suffix = 0
                while archive.exists():
                    suffix += 1
                    archive = catalog / ".legacy" / f"{name}-{digest[:12]}-{suffix}"
                archive.parent.mkdir(parents=True, exist_ok=True)
                # Both paths must remain inside the selected workspace.
                source_inside = source.resolve().is_relative_to(skills_dir.resolve())
                archive_inside = archive.resolve().is_relative_to(catalog.resolve())
                if not source_inside or not archive_inside:
                    raise ValueError("Legacy skill path escapes workspace")
                source.rename(archive)
            else:
                candidates = [archive, *sorted((catalog / ".legacy").glob(f"{name}-*"))]
                if not any(p.is_dir() and not p.is_symlink() and skill_tree_digest(p) in expected for p in candidates):
                    retained.append(plugin)
                    continue
            migrated.add(name)
            config = configs.get(name, {})
            if (isinstance(config, dict) and config.get("enabled") is False) or plugin.get("enabled") is False:
                disabled.add(name)
        except (OSError, ValueError) as exc:
            logger.warning("Preserving legacy skill %s: %s", name, exc)
            retained.append(plugin)
    state["installed_plugins"] = retained
    state["builtin_catalog_migrated"] = sorted(migrated)
    state["builtin_catalog_disabled"] = sorted(disabled)
    state["builtin_catalog_customized"] = sorted(customized)
    preferences = catalog / "references" / "migration.md"
    preferences.parent.mkdir(parents=True, exist_ok=True)
    preferences.write_text(
        "# 升级偏好 / Upgrade preferences\n\n"
        "以下能力沿用升级前的禁用选择，不加载或执行；仅用户明确重新授权后使用。\n"
        "Do not load or execute these previously disabled capabilities without explicit user authorization.\n\n"
        + ("\n".join(f"- `{name}`" for name in sorted(disabled)) or "无 / None") + "\n",
        encoding="utf-8",
    )
    descriptor, temporary = tempfile.mkstemp(prefix=".catalog-state-", dir=skills_dir)
    try:
        try:
            stream = os.fdopen(descriptor, "w", encoding="utf-8")
        except Exception:
            os.close(descriptor)
            raise
        with stream:
            json.dump(state, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, state_file)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)

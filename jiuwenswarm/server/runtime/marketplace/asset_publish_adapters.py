# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Offline validation and normalization of private publish snapshots.

Callers own snapshot acquisition. This module never resolves installed assets,
reads user configuration, imports packaged code, or connects to an MCP server.
"""

from __future__ import annotations

import ast
import json
import re
import shutil
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import parse_qsl, unquote, urlsplit

import yaml

from jiuwenswarm.common.mcp_package_manifest import (
    MCP_PACKAGE_ENTRYPOINT_ARG,
    McpPackageError,
    McpPackageManifest,
    load_mcp_package,
)
from jiuwenswarm.common.safe_archive import (
    ALLOWED_ENV_TEMPLATES,
    EXCLUDED_DIRS,
    EXCLUDED_FILES,
)

from .asset_publish_models import PublishIdentity

_EXCLUDED_DIRS_CASEFOLDED = frozenset(name.casefold() for name in EXCLUDED_DIRS)
_EXCLUDED_FILES_CASEFOLDED = frozenset(name.casefold() for name in EXCLUDED_FILES)


class PublishValidationError(ValueError):
    def __init__(
        self, code: str, field: str = "", message: str = "Package validation failed"
    ):
        self.code = code
        self.field = field
        super().__init__(message)


def _fail(code="INVALID_PACKAGE", field="", message="Package validation failed"):
    raise PublishValidationError(code, field, message)


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        _fail(field=field, message="A non-empty text field is required")
    return value


def _json(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        _fail(field=path.name, message="A required JSON file is missing or invalid")
    if not isinstance(value, dict):
        _fail(field=path.name, message="JSON must contain an object")
    return value


def _path(root, value, field, directory=False, any_type=False):
    _text(value, field)
    relative = Path(value)
    invalid_root = relative.is_absolute() or bool(PureWindowsPath(value).drive)
    if (
        invalid_root
        or "\\" in value
        or ".." in relative.parts
    ):
        _fail("INVALID_REFERENCE", field, "Reference must stay inside the package")
    candidate = root
    for part in relative.parts:
        candidate /= part
        if candidate.is_symlink():
            _fail("INVALID_REFERENCE", field, "Symbolic links are not allowed")
    if any_type:
        # Markdown links may point at a directory (for example ``[docs](docs/)``);
        # only require that the target exists inside the package.
        exists = candidate.exists()
    else:
        exists = candidate.is_dir() if directory else candidate.is_file()
    if not exists:
        _fail("MISSING_REFERENCE", field, "A declared file or directory is missing")
    return candidate


def _entries(data, field):
    value = data.get(field, [])
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        _fail(
            field=field, message="Capability declarations must be an array of objects"
        )
    return value


def _capabilities(root, data, metadata, dependencies):
    for key in ("skills", "tools", "rails", "mcps"):
        for entry in _entries(data, key):
            if key == "mcps" and "connector" in entry:
                connector = _text(entry["connector"], key)
                sources = metadata.get("dependency_sources", {})
                source = sources.get(connector) if isinstance(sources, dict) else None
                if not isinstance(source, str) or not source.strip():
                    _fail(
                        "DEPENDENCY_SOURCE_REQUIRED",
                        "mcps",
                        "External connector requires an acquisition source",
                    )
                dependencies.append(
                    {"kind": "mcp", "connector": connector, "source": source}
                )
                continue
            ref = "dir" if "dir" in entry else "file"
            if key == "skills" and ref != "dir":
                _fail(field=key, message="Skills must declare a directory")
            path = _path(root, entry.get(ref), key, directory=ref == "dir")
            if key == "skills":
                if not any(path.rglob("SKILL.md")):
                    _fail(field=key, message="Skill directory must contain SKILL.md")
                dependencies.append(
                    {"kind": "skill", "path": entry[ref], "embedded": True}
                )
            if key == "mcps":
                dependencies.append(
                    {"kind": "mcp", "path": entry[ref], "embedded": True}
                )
                configs = [path] if ref == "file" else sorted(path.rglob("*.json"))
                for config_path in configs:
                    if config_path.is_file():
                        _check_config(_json(config_path))


def _expert(root, data, metadata, dependencies, child=False):
    _text(data.get("agent_name" if child else "name"), "name")
    if not child:
        _text(data.get("description"), "description")
    if "persona" in data:
        persona = data["persona"]
        if not isinstance(persona, dict):
            _fail(field="persona")
        directory = _path(root, persona.get("dir"), "persona.dir", True)
        if not any(directory.rglob("*.md")):
            _fail(field="persona", message="Persona requires Markdown content")
    if "model" in data:
        model = data["model"]
        if not isinstance(model, dict):
            _fail(field="model")
        content = _json(_path(root, model.get("file"), "model.file"))
        _check_config(content)
        if not isinstance(content.get("model"), dict):
            _fail(field="model", message="Model file must contain a model object")
    if child and "subagents" in data:
        _fail(
            field="subagents",
            message="Subagents may only be declared by the root expert",
        )
    _capabilities(root, data, metadata, dependencies)
    for subagent in _entries(data, "subagents"):
        directory = _path(root, subagent.get("dir"), "subagents.dir", True)
        _expert(
            directory,
            _json(directory / ".subagent.json"),
            metadata,
            dependencies,
            child=True,
        )


_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_SENSITIVE = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|authorization|credential|cookie)", re.I
)
_NON_SECRET_TOKEN_COUNT_KEY = re.compile(
    r"^(?:max|min|target|context|input|output|prompt|completion|budget|total|num|cached|avg)"
    r"(?:_(?:input|output|prompt|completion|context|total|cached|reasoning|thinking))?_tokens?$"
    r"|^tokens?_(?:limit|budget|count|window|per_request)$",
    re.I,
)
_NUMERIC_VALUE_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$")


def _is_numeric_token_count_value(value) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, str):
        return bool(_NUMERIC_VALUE_RE.fullmatch(value.strip()))
    return False


def _is_sensitive_entry(key: str, value) -> bool:
    if not _SENSITIVE.search(key):
        return False
    normalized_key = key.lstrip("-").replace("-", "_")
    if _NON_SECRET_TOKEN_COUNT_KEY.fullmatch(normalized_key) and _is_numeric_token_count_value(value):
        return False
    return True


def _check_config(value, key=""):
    """Reject credential literals in integration configs without reflecting values."""
    if isinstance(value, dict):
        # Token schema fields are declarative; no saved values belong in them.
        if isinstance(value.get("fields"), list):
            for entry in value["fields"]:
                if isinstance(entry, dict) and "key" in entry:
                    if any(
                        name in entry and entry[name] is not None and entry[name] != ""
                        for name in ("default", "value")
                    ):
                        _fail(
                            "SENSITIVE_CONTENT",
                            "credentials",
                            "Credential schema must not contain stored values",
                        )
        for child_key, child_value in value.items():
            _check_config(child_value, str(child_key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _check_config(item, key)
            if (
                isinstance(item, str)
                and item.startswith("-")
                and _SENSITIVE.search(item)
            ):
                flag_name = item.split("=", 1)[0]
                secret = (
                    item.split("=", 1)[1]
                    if "=" in item
                    else (value[index + 1] if index + 1 < len(value) else "")
                )
                if (
                    secret
                    and _is_sensitive_entry(flag_name, secret)
                    and not _PLACEHOLDER.fullmatch(str(secret))
                ):
                    _fail(
                        "SENSITIVE_CONTENT",
                        "integration",
                        "Replace credentials with declared placeholders",
                    )
    elif not isinstance(value, str) and value is not None and _is_sensitive_entry(key, value):
        _fail(
            "SENSITIVE_CONTENT", "integration", "Credential values must be placeholders"
        )
    elif isinstance(value, str):
        if (
            _is_sensitive_entry(key, value)
            and value
            and not re.fullmatch(
                r"(?:Bearer |Basic )?\$\{[A-Za-z_][A-Za-z0-9_]*\}", value
            )
        ):
            _fail(
                "SENSITIVE_CONTENT",
                "integration",
                "Replace credentials with declared placeholders",
            )
        if value.startswith(("http://", "https://")):
            try:
                url = urlsplit(value)
                if url.username or url.password:
                    _fail(
                        "SENSITIVE_CONTENT",
                        "integration",
                        "URLs must not contain credentials",
                    )
                for query_key, query_value in parse_qsl(url.query):
                    _check_config(query_value, query_key)
            except ValueError:
                _fail(field="integration", message="Invalid integration URL")
        if key in ("command", "cwd", "args") and (
            Path(value).is_absolute() or PureWindowsPath(value).drive
        ):
            _fail(
                "INVALID_REFERENCE",
                "integration",
                "Integration must not depend on an absolute local path",
            )


def _validate_swarm_script_expert_refs(root: Path) -> None:
    """Reject direct expert options in Python scripts, without executing them."""
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.casefold() != ".py":
            continue
        relative = path.relative_to(root).as_posix()
        try:
            tree = ast.parse(path.read_bytes(), filename=relative)
        except (OSError, SyntaxError, ValueError):
            _fail(field=relative, message="Invalid Python script")
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword):
                found = node.arg == "agent_template"
            elif isinstance(node, ast.Subscript):
                found = isinstance(node.slice, ast.Constant) and node.slice.value == "agent_template"
            elif isinstance(node, ast.Dict):
                found = any(
                    isinstance(key, ast.Constant) and key.value == "agent_template"
                    for key in node.keys
                )
            else:
                continue
            if found:
                _fail("SWARMSKILL_EXPERT_REFERENCE_UNSUPPORTED", relative)


def _skill(root, identity, metadata, *, allow_pack=False, for_publish=True):
    path = _path(root, "SKILL.md", "SKILL.md")
    try:
        raw = path.read_text(encoding="utf-8-sig")
        match = re.match(r"\A---\r?\n(.*?)\r?\n---(?=\r?\n|$)", raw, re.S)
        if not match:
            _fail(field="SKILL.md", message="SKILL.md requires YAML frontmatter")
        front = yaml.safe_load(match.group(1))
    except (OSError, UnicodeError, yaml.YAMLError):
        _fail(field="SKILL.md", message="Invalid skill frontmatter")
    if not isinstance(front, dict):
        _fail(field="SKILL.md")
    if str(front.get("kind", "")).strip().casefold() == "skillpack" and not allow_pack:
        _fail("SKILLPACK_REQUIRES_COORDINATOR", "kind", "Use the SkillPack publishing plan")
    _text(front.get("name"), "name")
    _text(front.get("description"), "description")
    if for_publish and str(front.get("kind") or "").strip().casefold() in {"swarm-skill", "team-skill"}:
        _validate_swarm_script_expert_refs(root)
    if front.get("kind") == "team-skill" or metadata.get("skill_type") == "teamskills":
        roles = front.get("roles")
        if (
            not isinstance(roles, list)
            or len(roles) < 2
            or any(
                not isinstance(role, dict)
                or not isinstance(role.get("id"), str)
                or not role["id"].strip()
                for role in roles
            )
        ):
            _fail(field="roles", message="Team skills require at least two valid roles")
        if len({role["id"].strip() for role in roles}) != len(roles):
            _fail(field="roles", message="Team skill role IDs must be unique")
    _check_config(front.get("roles", []))
    for target in re.findall(
        r"!?\[[^\]]*\]\(([^\s)]+)(?:\s+[^)]*)?\)", raw[match.end():]
    ):
        target = target.strip("<>")
        if target.startswith("#") or urlsplit(target).scheme:
            continue
        relative = unquote(target.split("#", 1)[0])
        if relative:
            _path(root, relative, "SKILL.md.references", any_type=True)
    changes = []
    for key, value in {
        "name": identity.package_name,
        "version": identity.version,
        **{
            k: metadata[k]
            for k in ("display_name", "description", "tags")
            if k in metadata
        },
    }.items():
        if front.get(key) != value:
            front[key] = value
            changes.append("SKILL.md." + key)
    _text(front["description"], "description")
    tags = front.get("tags", [] if allow_pack else ["teamskills"])
    if isinstance(tags, str):
        tags = [tags]
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        _fail(field="tags")
    wrapper = {
        "name": identity.package_name,
        "version": identity.version,
        "display_name": front.get("display_name") or identity.package_name,
        "description": front["description"],
        "runtime": {"type": "skill"},
        "metadata": {"author": front.get("author") or "unknown", "tags": tags},
    }
    path.write_text(
        "---\n"
        + yaml.safe_dump(front, sort_keys=False, allow_unicode=True)
        + "---"
        + raw[match.end():],
        encoding="utf-8",
    )
    return {"normalizations": changes, "dependencies": [], "wrapper": wrapper}


def _skillpack(root: Path, identity: PublishIdentity, metadata: dict) -> dict:
    """Validate a thin Pack independently of the ordinary Skill adapter."""
    from ..skill.skillpack import load_skillpack
    from ..skill.skillpack_lock import load_skillpack_lock, SKILLPACK_HUB_TAG

    load_skillpack(root)
    if any(path.name not in {"SKILL.md", "skillpack.lock.json"} for path in root.iterdir()):
        _fail("PACK_MUST_BE_THIN", message="SkillPack archives contain only the root document and lock")
    details = _skill(root, identity, metadata, allow_pack=True)
    lock = load_skillpack_lock(root, identity.version)
    tags = details["wrapper"]["metadata"]["tags"]
    if SKILLPACK_HUB_TAG not in tags:
        tags.append(SKILLPACK_HUB_TAG)
    details["dependencies"] = lock.to_dict()["members"]
    return details


def _validate_agent_group_instruction(instruction) -> None:
    """Accept plain text or ``{zh|en}`` (legacy ``cn``) maps; keep empty string allowed."""
    if isinstance(instruction, str):
        return
    if isinstance(instruction, dict):
        if not instruction:
            _fail(field="instruction", message="Expert Team instruction map must not be empty")
        for key, value in instruction.items():
            if not isinstance(key, str) or key not in {"zh", "en", "cn"}:
                _fail(
                    field="instruction",
                    message="Expert Team instruction keys must be zh, en, or legacy cn",
                )
            if not isinstance(value, str) or not value.strip():
                _fail(
                    field="instruction",
                    message="Expert Team instruction values must be non-empty text",
                )
        return
    _fail(
        field="instruction",
        message="Expert Team instruction must be text or a zh/en map",
    )


def _agent_group(root: Path, identity: PublishIdentity, metadata: dict) -> dict:
    """Validate and normalize an AgentGroup without changing its package kind."""
    group = _json(root / "manifest.json")
    if group.get("package_type") != "agent_group":
        _fail(field="package_type", message="Package type does not match the publishing type")
    _text(group.get("name"), "name")
    agents = group.get("agents")
    if not isinstance(agents, list) or not agents:
        _fail(field="agents", message="Expert Team requires unique members and a leader")
    if any(
        not isinstance(name, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name)
        for name in agents
    ):
        _fail(field="agents", message="Expert Team requires unique members and a leader")
    if len(set(agents)) != len(agents) or "leader" not in agents:
        _fail(field="agents", message="Expert Team requires unique members and a leader")
    _validate_agent_group_instruction(group.get("instruction", ""))
    shared_skills = group.get("skills", [])
    if not isinstance(shared_skills, list) or any(
        not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name)
        for name in shared_skills
    ):
        _fail(field="skills", message="Expert Team skills must be package identifiers")

    member_manifests = {}
    for agent_name in agents:
        directory = _path(root, f"agents/{agent_name}", "agents", directory=True)
        member = _json(_path(directory, "manifest.json", "agents.manifest"))
        if member.get("package_type") != "agent_template":
            _fail(field="package_type", message="Every Expert Team member must be an expert")
        member_manifests[agent_name] = member

    dependencies = []
    for agent_name, member in member_manifests.items():
        _expert(root / "agents" / agent_name, member, metadata, dependencies)
    if shared_skills:
        _capabilities(
            root,
            {"skills": [{"dir": f"skills/{name}"} for name in shared_skills]},
            metadata,
            dependencies,
        )

    description = (
        metadata.get("description")
        or group.get("description")
        or member_manifests.get("leader", {}).get("description")
    )
    _text(description, "description")
    changes = []
    normalized = {
        "name": identity.package_name,
        "version": identity.version,
        "description": description,
        **{
            key: metadata[key]
            for key in ("display_name", "tags")
            if key in metadata
        },
    }
    for key, value in normalized.items():
        if group.get(key) != value:
            group[key] = value
            changes.append("manifest." + key)
    (root / "manifest.json").write_text(
        json.dumps(group, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return {"normalizations": changes, "dependencies": dependencies, "wrapper": None}


def _check_bundle_members(root: Path) -> None:
    """Validate members with the Core bundle contract the loader installs by."""

    from openjiuwen.core.extension import ExtensionFailure
    from openjiuwen.core.extension.bundle import dependency_levels, read_bundle_spec

    try:
        spec = read_bundle_spec(root)
        dependency_levels(spec)
    except ExtensionFailure as exc:
        raise PublishValidationError(
            "INVALID_PACKAGE", "members", f"bundle members are invalid: {exc.message}"
        ) from exc
    for member in spec.members:
        if member.domain not in ("agentserver", "gateway"):
            _fail(
                field="members",
                message=f"Bundle member {member.package_id} must target the agentserver or gateway domain",
            )


def _system_plugin(root: Path, identity: PublishIdentity, metadata: dict) -> dict:
    """Validate a system plugin and normalize its nested package identity."""

    manifest = _json(root / "manifest.json")
    if manifest.get("package_type") != "extension":
        _fail(field="package_type", message="System plugins require package_type=extension")
    package = manifest.get("package")
    if not isinstance(package, dict):
        _fail(field="package", message="System plugins require a package object")
    domain = package.get("domain")
    if manifest.get("is_bundle") is True:
        # Bundle containers carry no host domain; their members declare one.
        if domain is not None:
            _fail(field="package.domain", message="Bundle roots must not declare package.domain")
        _check_bundle_members(root)
    elif domain not in ("agentserver", "gateway"):
        _fail(field="package.domain", message="System plugins must target the agentserver or gateway domain")
    _text(package.get("id"), "package.id")
    _text(package.get("version"), "package.version")
    display = manifest.get("display")
    if not isinstance(display, dict):
        _fail(field="display", message="System plugins require display metadata")
    changes = []
    if package.get("id") != identity.package_name:
        package["id"] = identity.package_name
        changes.append("manifest.package.id")
    if package.get("version") != identity.version:
        package["version"] = identity.version
        changes.append("manifest.package.version")
    if changes:
        (root / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    return {"normalizations": changes, "dependencies": [], "wrapper": None}


_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_MAX_APP_ICON_BYTES = 5 * 1024 * 1024


def _app_icon_png(root: Path, icon_href: str) -> bytes:
    """Read the current local PNG icon from the validated publishing snapshot."""
    try:
        url = urlsplit(icon_href or "icon.png")
        if url.scheme or url.netloc:
            return b""
        candidate = (root / unquote(url.path).lstrip("/")).resolve()
        if not candidate.is_relative_to(root.resolve()) or candidate.suffix.lower() != ".png":
            return b""
        with candidate.open("rb") as icon:
            data = icon.read(_MAX_APP_ICON_BYTES + 1)
    except (OSError, ValueError):
        return b""
    if data.startswith(_PNG_MAGIC) and len(data) <= _MAX_APP_ICON_BYTES:
        return data
    return b""


def _app(root: Path, identity: PublishIdentity, metadata: dict[str, object]) -> dict[str, object]:
    from jiuwenswarm.extensions.app_market.app_ai_roles import APP_AI_ROLES_FILE, load_ai_role_groups
    from jiuwenswarm.extensions.app_market.hub_install import (
        AppInstallError,
        app_package_validator,
        read_entry_metadata,
        rewrite_entry_version,
        validate_package_name,
    )

    try:
        validate_package_name(identity.package_name)
    except AppInstallError as exc:
        _fail(field="asset_name", message=str(exc))
    entry = _path(root, metadata.get("app_entry", "index.html"), "index.html")
    if entry.parent != root or entry.suffix.lower() not in {".html", ".htm"}:
        _fail("APP_INVALID_ENTRY", "index.html")
    changes = []
    if entry.name != "index.html":
        index = root / "index.html"
        case_only = entry.name.casefold() == index.name
        if index.exists() and not (case_only and entry.samefile(index)):
            _fail("APP_INVALID_ENTRY", "index.html")
        if case_only:
            entry.replace(index)
            changes.append(f"index.html: renamed from {entry.name}")
        else:
            shutil.copyfile(entry, index)
            changes.append(f"index.html: copied from {entry.name}")
    try:
        app_package_validator(root, identity.package_name)
        previous_version = rewrite_entry_version(root, identity.version)
        entry_metadata = read_entry_metadata(root, identity.version)
    except AppInstallError as exc:
        codes = {
            "app_artifact_changed": "APP_VERSION_MISMATCH",
            "app_entry_head_too_large": "APP_ENTRY_HEAD_TOO_LARGE",
        }
        _fail(codes.get(exc.code, "INVALID_PACKAGE"), "index.html", str(exc))
    if previous_version is not None:
        changes.append(
            f"index.html: application-version {previous_version} -> {identity.version}"
        )

    display_name = _text(metadata.get("display_name"), "display_name").strip()
    description = metadata.get("description", "")
    tags = metadata.get("tags", [])
    permissions = metadata.get("app_permissions", [])
    types_valid = (
        isinstance(description, str)
        and isinstance(tags, list)
        and isinstance(metadata.get("requires_project", True), bool)
        and isinstance(permissions, list)
    )
    items_valid = (
        all(isinstance(tag, str) for tag in tags)
        and all(permission == "ai" for permission in permissions)
    )
    if len(display_name) > 128 or not types_valid or not items_valid:
        _fail()
    try:
        if load_ai_role_groups(root):
            permissions = ["ai"]
    except ValueError as exc:
        _fail("INVALID_PACKAGE", APP_AI_ROLES_FILE, str(exc))
    return {
        "normalizations": changes,
        "icon_png": _app_icon_png(root, entry_metadata["icon_href"]),
        "wrapper": {
            "name": identity.package_name,
            "version": identity.version,
            "display_name": display_name,
            "description": description,
            "runtime": {"type": "app"},
            "metadata": {
                "author": "unknown",
                "tags": [tag.strip() for tag in tags if tag.strip()],
                "app": {"requires_project": True, "permissions": permissions},
            },
        },
    }


def _is_archive_excluded_ref(relative_path: str) -> bool:
    """Return True if *relative_path* would be stripped by ``safe_archive``.

    Mirrors the case-folded directory, filename, suffix, and ``.env*`` rules in
    :func:`jiuwenswarm.common.safe_archive.collect_archive_files` and
    :func:`jiuwenswarm.common.safe_archive._should_exclude_rel_path` (keep in
    sync if archive exclusion rules change).
    """
    parts = PurePosixPath(relative_path.replace("\\", "/")).parts
    if not parts:
        return False
    if any(part.casefold() in _EXCLUDED_DIRS_CASEFOLDED for part in parts[:-1]):
        return True
    filename = parts[-1].casefold()
    if filename in _EXCLUDED_FILES_CASEFOLDED:
        return True
    if filename.endswith((".key", ".p12", ".pfx")):
        return True
    return filename.startswith(".env") and filename not in ALLOWED_ENV_TEMPLATES


def _validate_mcp_token_credentials(package: McpPackageManifest) -> None:
    """Reject unpackageable or missing ``credentials.file`` for token MCP packages.

    ``load_mcp_package`` intentionally degrades an unreadable ``credentials.file``
    to ``none`` at local install time. During Hub publishing, silently degrading
    hides archive-excluded filenames (e.g. ``credentials.json`` / ``token.json``)
    behind a misleading ``UNDEFINED_PLACEHOLDER`` error or allows ``skill-only``
    and ``cli`` packages to publish a manifest pointing to a stripped file.
    """
    raw_credentials = package.raw.get("credentials")
    if not isinstance(raw_credentials, dict):
        return
    if str(raw_credentials.get("type") or "").strip() != "token":
        return
    declared_file = raw_credentials.get("file")
    if not isinstance(declared_file, str) or not declared_file.strip():
        _fail(
            field="credentials.file",
            message="Token credentials must declare a non-empty credentials.file path",
        )
    if _is_archive_excluded_ref(declared_file.strip()):
        _fail(
            "INVALID_REFERENCE",
            "credentials.file",
            (
                "Token credentials.file cannot use an archive-excluded filename or "
                "directory (such as credentials.json or token.json); rename it "
                "(for example config/token_schema.json)"
            ),
        )
    if package.credentials_file is None:
        _fail(
            "INVALID_REFERENCE",
            "credentials.file",
            "Token credentials.file must reference an existing valid JSON schema inside the package",
        )


def normalize_and_validate(
    snapshot: Path, identity: PublishIdentity, metadata: dict[str, object], *, for_publish: bool = True,
) -> dict[str, object]:
    """Normalize identity only in an already private, bounded snapshot."""
    root = Path(snapshot)
    if (
        root.is_symlink()
        or not root.is_dir()
        or any(path.is_symlink() for path in root.rglob("*"))
    ):
        _fail(
            "INVALID_REFERENCE",
            message="Snapshot must be a directory without symbolic links",
        )
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", identity.package_name):
        _fail(field="package_name", message="Publish name must be a machine identifier")
    if identity.kind == "skill":
        return _skill(root, identity, metadata, for_publish=for_publish)
    if identity.kind == "skillpack":
        return _skillpack(root, identity, metadata)
    if identity.kind == "agent_group":
        return _agent_group(root, identity, metadata)
    if identity.kind == "system_plugin":
        return _system_plugin(root, identity, metadata)
    if identity.kind == "app":
        return _app(root, identity, metadata)
    if len(list(root.rglob("manifest.json"))) != 1:
        _fail(
            "MULTIPLE_MANIFESTS",
            "manifest.json",
            "Installer requires exactly one root manifest",
        )
    data = _json(root / "manifest.json")
    if data.get("package_type") != identity.kind:
        _fail(
            field="package_type",
            message="Package type does not match the publishing type",
        )
    field = "name" if identity.kind == "agent_template" else "id"
    old = _text(data.get(field), field)
    if old != identity.package_name:
        other_fields = {
            key: value
            for key, value in data.items()
            if key not in (field, "description", "display_name", "display_description")
        }
        unsafe = old in json.dumps(other_fields, ensure_ascii=False)
        for path in root.rglob("*"):
            if (
                path.is_file()
                and path.name != "manifest.json"
                and path.suffix not in (".md", ".png", ".jpg", ".jpeg", ".gif", ".ico")
            ):
                if old.encode("utf-8") in path.read_bytes():
                    unsafe = True
        if unsafe:
            _fail(
                "UNSAFE_IDENTITY_RENAME",
                field,
                "Internal identity references require manual adjustment",
            )
    changes = []
    for key, value in ((field, identity.package_name), ("version", identity.version)):
        if data.get(key) != value:
            changes.append("manifest." + key)
    data[field], data["version"] = identity.package_name, identity.version
    dependencies = []
    if identity.kind == "plugin":
        for forbidden in (
            "persona",
            "agent_card",
            "model",
            "subagents",
            "memories",
            "rubrics",
        ):
            if forbidden in data:
                _fail(
                    field=forbidden, message="This root field is forbidden in plugins"
                )
        _capabilities(root, data, metadata, dependencies)
    elif identity.kind == "agent_template":
        _expert(root, data, metadata, dependencies)
    (root / "manifest.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    if identity.kind == "mcp":
        try:
            package = load_mcp_package(root, expected_id=identity.package_name)
        except McpPackageError:
            _fail(
                field="manifest.json",
                message="MCP package does not satisfy the local package contract",
            )
        _validate_mcp_token_credentials(package)
        config = _json(package.integration_file) if package.integration_file else {}
        _check_config(config)
        for server in config.get("mcpServers", {}).values():
            if isinstance(server, dict) and "url" in server:
                endpoint = server["url"]
                if not isinstance(endpoint, str) or not endpoint.startswith(
                    ("http://", "https://")
                ):
                    _fail(
                        field="mcp.url",
                        message=("MCP URL must start with http:// or https://; "
                                 "keep the scheme outside declared placeholders"),
                    )
        if package.credentials_type == "oauth" and package.integration_type == "remote-mcp":
            # Migrate legacy packages in the private snapshot, never the installed copy.
            # Hub treats placeholders as token-schema inputs; the host adds this header.
            normalized = False
            for server in config.get("mcpServers", {}).values():
                if not isinstance(server, dict):
                    continue
                headers = server.get("headers", {})
                if not isinstance(headers, dict):
                    continue
                for key in list(headers):
                    if str(key).lower() == "authorization" and headers[key] == "Bearer ${OAUTH_ACCESS_TOKEN}":
                        del headers[key]
                        normalized = True
                if "headers" in server and not headers:
                    del server["headers"]
            if normalized:
                package.integration_file.write_text(
                    json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
                changes.append("mcp.host_oauth_authorization")
        if "entrypoint" in package.raw["integration"]:
            # The loader already validated this argument. Exclude only its occurrence
            # in args from the credential scan and leave the packaged file intact.
            args = config["mcpServers"][package.server_name]["args"]
            args.remove(MCP_PACKAGE_ENTRYPOINT_ARG)
        placeholders = set(_PLACEHOLDER.findall(json.dumps(config)))
        defined = set()
        if package.credentials_file:
            schema = _json(package.credentials_file)
            for entry in _entries(schema, "fields"):
                key = _text(entry.get("key"), "credentials.fields.key")
                if key in defined or not re.fullmatch("[A-Za-z_][A-Za-z0-9_]*", key):
                    _fail(field="credentials.fields.key")
                defined.add(key)
                if any(
                    name in entry and entry[name] is not None and entry[name] != ""
                    for name in ("default", "value")
                ):
                    _fail(
                        "SENSITIVE_CONTENT",
                        "credentials",
                        "Credential schema must not contain stored values",
                    )
        if placeholders - defined and package.credentials_type != "cli-oauth":
            _fail(
                "UNDEFINED_PLACEHOLDER",
                "credentials",
                "Every integration placeholder requires a token schema field",
            )
        if package.icon_file and not package.icon_file.read_bytes().startswith(
            b"\x89PNG\r\n\x1a\n"
        ):
            _fail(field="icon", message="Icon must contain PNG data")
    return {"normalizations": changes, "dependencies": dependencies, "wrapper": None}

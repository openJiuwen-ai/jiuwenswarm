"""Pin release dependencies to official Git commits, exact PyPI versions, or locked HTTPS wheels."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import tomllib

from packaging.requirements import Requirement
from packaging.utils import InvalidWheelFilename, canonicalize_name, parse_wheel_filename
from packaging.version import InvalidVersion, Version


_GATEWAY_REPOSITORIES = frozenset({
    "https://gitcode.com/openJiuwen/agent-gateway.git",
    "https://github.com/openJiuwen-ai/agent-gateway.git",
})
_OFFICIAL_REPOSITORIES = {
    "openjiuwen": frozenset({
        "https://gitcode.com/openJiuwen/agent-core.git",
        "https://github.com/openJiuwen-ai/agent-core.git",
    }),
    "agent-gateway": _GATEWAY_REPOSITORIES,
    "openjiuwen-agent-gateway": _GATEWAY_REPOSITORIES,
}
_RELEASE_WHEEL_PACKAGES = {"openjiuwen", "openjiuwen-agent-gateway"}
_PYPI_REGISTRY = "https://pypi.org/simple"

_HTTPS_WHEEL = re.compile(
    r"https://[^/?#@\\\s]+/(?:[^/?#\\\s]+/)*"
    r"(?P<filename>(?P<distribution>openjiuwen(?:_agent_gateway)?)-[^/?#\\\s]+-py3-none-any\.whl)"
    r"(?:#sha256=(?P<digest>[0-9a-f]{64}))?"
)


def _https_wheel(name: str, url: str) -> re.Match[str]:
    wheel = _HTTPS_WHEEL.fullmatch(url)
    if wheel is None or canonicalize_name(wheel["distribution"]) != name:
        raise ValueError(f"Release blocked: expected a versioned HTTPS wheel for {name}.")
    return wheel


def _check_https_wheel_lock(name: str, package: dict, wheel: re.Match[str]) -> None:
    url = wheel.string.partition("#")[0]
    if package.get("source") != {"url": url}:
        raise ValueError(f"Release blocked: uv.lock must match the HTTPS wheel source URL for {name}.")
    try:
        _, expected, _, _ = parse_wheel_filename(wheel["filename"])
        locked_version = package.get("version")
        locked = Version(locked_version if isinstance(locked_version, str) else "")
    except (InvalidWheelFilename, InvalidVersion) as exc:
        raise ValueError(f"Release blocked: expected a valid HTTPS wheel and lock version for {name}.") from exc
    if locked != expected:
        raise ValueError(f"Release blocked: uv.lock must match the HTTPS wheel version for {name}.")

    digest = wheel["digest"]
    if digest is None:
        return
    artifacts = package.get("wheels")
    if not isinstance(artifacts, list) or len(artifacts) != 1 or not isinstance(artifacts[0], dict):
        raise ValueError(f"Release blocked: uv.lock must contain exactly one HTTPS wheel record for {name}.")
    artifact = artifacts[0]
    if artifact.get("url") != url or artifact.get("hash") != "sha256:" + digest:
        raise ValueError(f"Release blocked: uv.lock must match the HTTPS wheel URL and SHA-256 for {name}.")


def _official_pin(name: str, repository: str, revision: str, location: str) -> tuple[str, str]:
    if repository not in _OFFICIAL_REPOSITORIES[name] or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError(
            f"Release blocked: {location} must pin {name} to an official repository "
            "and a full commit SHA. Merge the dependency change upstream, update every "
            "reference and regenerate uv.lock before building a release. "
            "Use an editable install to test the candidate."
        )
    return repository, revision


def _pypi_pin(requirement: Requirement, location: str) -> tuple[str, Version]:
    specifiers = list(requirement.specifier)
    if len(specifiers) != 1 or specifiers[0].operator != "==" or "*" in specifiers[0].version:
        raise ValueError(f"Release blocked: {location} must pin {requirement.name} to one exact PyPI version.")
    return _PYPI_REGISTRY, Version(specifiers[0].version)


def validate_release_dependencies(project_root: Path) -> None:
    """Reject candidate dependencies before wheel, sdist, or frozen builds."""
    with (project_root / "pyproject.toml").open("rb") as source:
        config = tomllib.load(source)
    project = config["project"]
    uv = config.get("tool", {}).get("uv", {})
    uv_sources = uv.get("sources", {})
    uv_source_names = {canonicalize_name(name) for name in uv_sources}
    groups = {"project.dependencies": project.get("dependencies", [])}
    for name, requirements in project.get("optional-dependencies", {}).items():
        groups[f"project.optional-dependencies.{name}"] = requirements
    groups["tool.uv.override-dependencies"] = uv.get("override-dependencies", [])

    pins: dict[str, set[tuple[str, str | Version]]] = {}
    https_wheels: dict[str, re.Match[str]] = {}
    https_locked: set[str] = set()
    for location, requirements in groups.items():
        for raw in requirements:
            requirement = Requirement(raw)
            name = canonicalize_name(requirement.name)
            if name not in _OFFICIAL_REPOSITORIES:
                continue
            if not requirement.url:
                # Only direct requirements without a separate uv source declare PyPI pins.
                if location != "project.dependencies" or name in uv_source_names:
                    continue
                if name not in _RELEASE_WHEEL_PACKAGES:
                    raise ValueError(f"Release blocked: {name} has no supported PyPI distribution.")
                pins.setdefault(name, set()).add(_pypi_pin(requirement, location))
                continue
            if name in _RELEASE_WHEEL_PACKAGES and requirement.url.startswith("https://"):
                wheel = _https_wheel(name, requirement.url)
                if location == "project.dependencies" and requirement.marker is None:
                    https_wheels[name] = wheel
                elif name not in https_wheels or wheel.string != https_wheels[name].string:
                    raise ValueError(
                        f"Release blocked: declare the pinned HTTPS wheel for {name} in project.dependencies."
                    )
                pins.setdefault(name, set()).add((wheel.string, wheel["digest"] or ""))
                continue
            direct_reference = urlsplit((requirement.url or "").removeprefix("git+"))
            repository, _, revision = direct_reference._replace(query="", fragment="").geturl().rpartition("@")
            pins.setdefault(name, set()).add(_official_pin(name, repository, revision, location))

    for source_name, sdk_source in uv_sources.items():
        name = canonicalize_name(source_name)
        if name not in _OFFICIAL_REPOSITORIES:
            continue
        if not isinstance(sdk_source, dict):
            raise ValueError(f"Release blocked: {name} must have one pinned official uv source.")
        if name in https_wheels:
            if sdk_source != {"url": https_wheels[name].string}:
                raise ValueError(f"Release blocked: the HTTPS uv source for {name} must contain only the pinned URL.")
            continue
        url = sdk_source.get("url")
        if name in _RELEASE_WHEEL_PACKAGES and isinstance(url, str) and sdk_source == {"url": url}:
            wheel = _https_wheel(name, url)
            https_wheels[name] = wheel
            pins.setdefault(name, set()).add((url, wheel["digest"] or ""))
            continue
        pins.setdefault(name, set()).add(
            _official_pin(name, sdk_source.get("git", ""), sdk_source.get("rev", ""), "tool.uv.sources")
        )

    pypi_pins = {name for name, refs in pins.items() if any(source == _PYPI_REGISTRY for source, _ in refs)}
    pypi_locked = set()
    lock_path = project_root / "uv.lock"
    if lock_path.is_file():
        with lock_path.open("rb") as source:
            lock = tomllib.load(source)
        for package in lock.get("package", []):
            name = canonicalize_name(package["name"])
            if name not in _OFFICIAL_REPOSITORIES:
                continue
            source_config = package.get("source", {})
            if name in https_wheels:
                _check_https_wheel_lock(name, package, https_wheels[name])
                https_locked.add(name)
                continue
            if "registry" in source_config:
                if name not in _RELEASE_WHEEL_PACKAGES or source_config["registry"].rstrip("/") != _PYPI_REGISTRY:
                    raise ValueError(f"Release blocked: {name} must use a supported distribution from official PyPI.")
                pins.setdefault(name, set()).add((_PYPI_REGISTRY, Version(package["version"])))
                pypi_locked.add(name)
                continue
            parsed = urlsplit(source_config.get("git", ""))
            repository = parsed._replace(query="", fragment="").geturl()
            revision = parse_qs(parsed.query).get("rev", [""])[0]
            pin = _official_pin(name, repository, revision, "uv.lock")
            if parsed.fragment != revision:
                raise ValueError(f"Release blocked: {name} lock commit does not match its pinned revision.")
            pins.setdefault(name, set()).add(pin)

    missing_https_wheels = https_wheels.keys() - https_locked
    if missing_https_wheels:
        names = ", ".join(sorted(missing_https_wheels))
        raise ValueError(f"Release blocked: the pinned HTTPS wheels must be present in uv.lock: {names}.")
    if pypi_pins - pypi_locked:
        raise ValueError("Release blocked: exact PyPI pins must also be present in uv.lock.")
    if "openjiuwen" not in pins or any(len(revisions) != 1 for revisions in pins.values()):
        raise ValueError(
            "Release blocked: each protected dependency must use one consistent PyPI version or Git revision."
        )

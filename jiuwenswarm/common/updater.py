from __future__ import annotations

import os
import signal
import sys
import threading
import time

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from jiuwenswarm.common._build_config import PACKAGE_NAME
from jiuwenswarm.common.config import get_config_raw, get_updater_config_raw
from jiuwenswarm.common.version import get_runtime_build_date, get_runtime_version
from jiuwenswarm.common.upgrade_executor import create_executor
from jiuwenswarm.common.version_source import (
    PYPI_INDEX_URL,
    GitHubReleasesSource,
    GitCodeReleasesSource,
    PyPIVersionSource,
    ReleaseAsset,
    ReleaseInfo,
    is_newer_distribution_version,
    normalize_pypi_index_url,
    pypi_project_url,
    release_timestamp_key,
    strip_build_suffix,
)
from jiuwenswarm.common.paths import get_user_workspace_dir

# Snapshot the default loader so unit tests monkeypatching updater.get_config_raw
# keep intercepting _load_config() instead of reading config-gateway.yaml on disk.
_DEFAULT_GET_CONFIG_RAW = get_config_raw

DEFAULT_RELEASE_API_GITCODE = "https://api.gitcode.com/api/v5/repos/{owner}/{repo}/releases/latest"
DEFAULT_RELEASE_API_GITHUB = "https://api.github.com/repos/{owner}/{repo}/releases/latest"
DEFAULT_ASSET_PATTERN_LINUX = "JiuwenSwarm-{version}.tar.gz"
DEFAULT_TIMEOUT_SECONDS = 20
DEFAULT_TEXT = "WbrW92Yn6jif-4Ks3kvzhWVv"
DESKTOP_ENV_FLAG = "JIUWENSWARM_DESKTOP"
DESKTOP_INSTALLER_SUFFIXES = (".exe", ".dmg", ".tar.gz")

DEFAULT_SOURCE_CONFIG: dict[str, Any] = {
    "desktop_release_api_type": "gitcode",
    "repo_owner": "openJiuwen",
    "repo_name": "jiuwenswarm",
    "package_name": PACKAGE_NAME,
    "release_api_url": "",
    "pypi_mirror": "https://mirrors.aliyun.com/pypi/simple/",
    "asset_name_pattern": "",
    "asset_name_pattern_windows": "",
    "asset_name_pattern_macos": "",
    "asset_name_pattern_linux": DEFAULT_ASSET_PATTERN_LINUX,
}


def get_access_token() -> str:
    return os.getenv("GITCODE_TOKEN", "").strip() or DEFAULT_TEXT


def _is_newer_version(candidate: str, current: str) -> bool:
    """Return True when *candidate* is a newer release than *current*.

    Pre-release rules (consistent with :func:`release_sort_key`):
    - Base version compared numerically first (``0.2.3`` > ``0.2.2``).
    - A stable release is always newer than a pre-release with the same base
      version (``0.2.3`` > ``0.2.3.beta1``).
    - Among pre-releases at the same base, the type decides first:
      dev < alpha < beta < rc < pre.
    - Within the same type, a larger pre-release number is newer
      (``0.2.3.beta2`` > ``0.2.3.beta1``).

    Build-date suffixes are normalized on both sides so a daily channel can
    offer the next day's build while never ranking a daily build below the
    release it was cut from (#6849).
    """
    return is_newer_distribution_version(candidate, current)


def _is_newer_release(candidate_published_at: str, current_published_at: str) -> bool:
    """Compare desktop releases by publication time, independent of their names."""
    return release_timestamp_key(candidate_published_at) > release_timestamp_key(
        current_published_at
    )


def _detect_install_mode() -> str:
    desktop_env = os.getenv(DESKTOP_ENV_FLAG, "").strip().lower()
    if desktop_env in {"1", "true", "yes", "on"}:
        return "desktop"
    return "desktop" if getattr(sys, "frozen", False) else "pip"


def _platform_asset_key() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


@dataclass
class UpdateStatus:
    current_version: str
    current_build_date: str = ""
    latest_version: str = ""
    state: str = "idle"
    has_update: bool = False
    install_mode: str = ""
    release_notes: str = ""
    published_at: str = ""
    source_type: str = ""
    asset_name: str = ""
    matched_asset: str = ""
    download_url: str = ""
    downloaded_path: str = ""
    downloaded_bytes: int = 0
    total_bytes: int = 0
    error: str = ""
    checked_at: float = 0.0
    installing: bool = False
    restart_command: str = ""


class UpdaterService:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        # Separate from _lock (which _update_status re-acquires, so it must
        # never be held across start_download's body): serializes the
        # check-state -> set-state -> spawn-thread critical section so two
        # concurrent WS calls cannot both start an executor writing the
        # same .part download file.
        self._start_lock = threading.Lock()
        self._download_thread: threading.Thread | None = None
        self._status = UpdateStatus(
            current_version=get_runtime_version(),
            current_build_date=get_runtime_build_date(),
            install_mode=_detect_install_mode(),
        )

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            status = asdict(self._status)
        status["platform"] = sys.platform
        status["platform_supported"] = True
        return status

    def get_runtime_config(self) -> dict[str, Any]:
        config = self._load_config()
        return {
            "enabled": config["enabled"],
            "desktop_release_api_type": config["desktop_release_api_type"],
            "release_api_type": config["release_api_type"],
            "install_mode": config["install_mode"],
            "repo_owner": config["repo_owner"],
            "repo_name": config["repo_name"],
            "release_api_url": config["release_api_url"],
            "asset_name_pattern": config["asset_name_pattern_windows"],
            "asset_name_pattern_windows": config["asset_name_pattern_windows"],
            "asset_name_pattern_macos": config["asset_name_pattern_macos"],
            "asset_name_pattern_linux": config["asset_name_pattern_linux"],
            "timeout_seconds": config["timeout_seconds"],
            "pypi_mirror": config["pypi_mirror"],
            "access_token": self._mask_token(config["access_token"]),
        }

    @staticmethod
    def _mask_token(token: str) -> str:
        if len(token) <= 8:
            return token[:2] + "****" + token[-2:] if len(token) > 4 else "****"
        return token[:4] + "****" + token[-4:]

    def check(self, manual: bool = False) -> dict[str, Any]:
        # An in-flight download must not be disturbed: check() would
        # overwrite state="downloading"/"upgrading" with "checking", and
        # once the check finished, start_download's state guard no longer
        # saw an active download and spawned a second executor thread for
        # the same .part file (observed on macOS: check while downloading,
        # then click download again).
        status = self.get_status()
        if status["state"] in ("downloading", "upgrading"):
            return status

        config = self._load_config()
        if not config["enabled"]:
            self._update_status(state="disabled", error="Updater is disabled.")
            return self.get_status()

        self._update_status(state="checking", error="")
        try:
            self._check(config)
        except Exception as exc:
            # Preserve the last-known release metadata so the UI can still
            # show what version / timestamp we saw on the previous successful
            # check. Invalidate action fields so a stale download URL cannot be
            # used after the current run failed.
            self._update_status(
                has_update=False,
                asset_name="",
                matched_asset="",
                download_url="",
                state="error",
                error=f"Update check failed: {exc}",
                checked_at=time.time(),
            )
        return self.get_status()

    def start_download(self) -> dict[str, Any]:
        with self._start_lock:
            status = self.get_status()
            install_mode = status.get("install_mode", "desktop")

            if status["state"] in ("downloading", "upgrading"):
                return status

            # The state guard alone misses one window: a check() that ran
            # before the state was fixed could have reset it mid-download.
            # Belt-and-suspenders: if the previous download thread is still
            # alive, never spawn a second executor for the same .part file,
            # and restore the active state in case another path reset it.
            thread = self._download_thread
            if thread is not None and thread.is_alive():
                self._update_status(
                    state="upgrading" if install_mode == "pip" else "downloading",
                    error="",
                )
                return self.get_status()

            if not status.get("has_update"):
                self._update_status(
                    state="error",
                    error="No update available. Please run an update check first.",
                )
                return self.get_status()

            if install_mode == "desktop" and not status.get("download_url"):
                self._update_status(
                    state="error",
                    error="No download URL resolved. Please run an update check first.",
                )
                return self.get_status()

            config = self._load_config()
            executor = create_executor(
                install_mode,
                {**config, **status},
                self._executor_callback,
            )

            pip_state = "upgrading" if install_mode == "pip" else "downloading"
            self._update_status(
                state=pip_state,
                error="",
                downloaded_bytes=0,
                total_bytes=0,
                installing=False,
            )

            thread = threading.Thread(
                target=executor.install,
                daemon=True,
                name="JiuwenSwarm-Updater-download",
            )
            self._download_thread = thread
            thread.start()
            return self.get_status()

    def start_upgrade(self) -> dict[str, Any]:
        status = self.get_status()
        install_mode = status.get("install_mode", "desktop")

        # Desktop installs are driven by the desktop app via the pywebview
        # install_update API (it owns the window and can close it).  This WS
        # method only handles pip-mode restarts.
        if install_mode != "pip":
            self._update_status(
                state="error",
                error=(
                    "Desktop upgrades are handled by the desktop app via "
                    "install_update. This method is only for pip mode."
                ),
            )
            return self.get_status()

        config = self._load_config()
        executor = create_executor(
            install_mode,
            {**config, **status},
            self._executor_callback,
        )

        self._update_status(
            state="restarting",
            installing=True,
            error="",
        )

        try:
            executor.upgrade()
        except Exception as exc:
            self._update_status(
                state="error",
                error=f"Upgrade failed: {exc}",
            )
            return self.get_status()

        threading.Timer(3.0, os.kill, args=[os.getpid(), signal.SIGTERM]).start()

        return self.get_status()

    def _executor_callback(self, updates: dict[str, Any]) -> None:
        self._update_status(**updates)

    @staticmethod
    def _create_version_source(config: dict[str, Any]) -> Any:
        api_type = config["release_api_type"]
        timeout = config["timeout_seconds"]
        api_url = config["release_api_url"]

        creators = {
            "github": lambda: GitHubReleasesSource(
                owner=config["repo_owner"],
                repo=config["repo_name"],
                token=os.getenv("GITHUB_TOKEN", ""),
                api_url=api_url,
                timeout_seconds=timeout,
            ),
            "gitcode": lambda: GitCodeReleasesSource(
                owner=config["repo_owner"],
                repo=config["repo_name"],
                access_token=config["access_token"],
                api_url=api_url,
                timeout_seconds=timeout,
            ),
            "pypi": lambda: PyPIVersionSource(
                package=config["package_name"],
                mirror=config["pypi_mirror"],
                timeout_seconds=timeout,
            ),
        }

        creator = creators.get(api_type)
        if creator is None:
            raise ValueError(f"Unsupported release_api_type: {api_type}")
        return creator()

    def _check(self, config: dict[str, Any]) -> None:
        source = self._create_version_source(config)
        # Compare against the installed distribution version, the same value the
        # status reports as current_version. Daily wheel builds can carry a
        # distribution version that differs from the packaged source version,
        # and comparing different bases made the panel advertise an "upgrade" to
        # an older release (#6849).
        current_version = get_runtime_version()
        # A dated build suffix (``0.2.9.beta5.dev20261119``) identifies the
        # artifact, not a newer release; ordering it raw ranks the installed
        # build below an obsolete pre-release of the same base.
        comparison_version = strip_build_suffix(current_version)
        try:
            release = source.fetch_latest(comparison_version)
        except Exception as exc:
            raise RuntimeError(
                f"Failed to fetch latest release from {config['release_api_type']}: {exc}"
            ) from exc

        latest_version = release.version
        if not latest_version:
            raise RuntimeError("Latest release version is missing.")

        install_mode = _detect_install_mode()
        timestamp_desktop = install_mode == "desktop" and sys.platform in {
            "darwin",
            "win32",
        }
        if timestamp_desktop:
            if not release.current_release_published_at:
                raise RuntimeError(
                    "Current desktop release timestamp is missing for version "
                    f"{current_version}."
                )
            has_update = _is_newer_release(
                release.published_at,
                release.current_release_published_at,
            )
        else:
            has_update = _is_newer_version(latest_version, current_version)

        if not has_update:
            if install_mode == "desktop":
                self._cleanup_obsolete_desktop_installers()
            self._update_status(
                latest_version=latest_version,
                has_update=False,
                install_mode=install_mode,
                release_notes=release.release_notes,
                published_at=release.published_at,
                source_type=release.source_type,
                matched_asset="",
                checked_at=time.time(),
                state="up_to_date",
                error="",
                installing=False,
            )
            return

        if install_mode == "desktop":
            self._resolve_desktop_asset(config, release)
        else:
            self._resolve_pip_asset(config, release)

    def _resolve_desktop_asset(self, config: dict[str, Any], release: ReleaseInfo) -> None:
        platform_key = _platform_asset_key()
        desktop_suffix = {
            "windows": ".exe",
            "macos": ".dmg",
        }.get(platform_key)

        if desktop_suffix:
            candidates = []
            for asset in release.assets:
                if not asset.download_url:
                    continue
                if "/" in asset.name or "\\" in asset.name:
                    continue
                if asset.name.lower().endswith(desktop_suffix):
                    candidates.append(asset)
            if not candidates:
                raise RuntimeError(
                    f"No {platform_key} desktop installer ({desktop_suffix}) found "
                    "in the latest release."
                )
            if len(candidates) > 1:
                preferred_name = (
                    f"{PACKAGE_NAME}-{release.version}-{platform_key}{desktop_suffix}"
                ).lower()
                exact_matches = [
                    asset
                    for asset in candidates
                    if asset.name.lower() == preferred_name
                ]
                compatible_matches = [
                    asset
                    for asset in candidates
                    if PACKAGE_NAME.lower() in asset.name.lower()
                ]
                if len(exact_matches) == 1:
                    matched = exact_matches[0]
                elif len(compatible_matches) == 1:
                    matched = compatible_matches[0]
                else:
                    names = ", ".join(asset.name for asset in candidates)
                    raise RuntimeError(
                        f"Multiple {platform_key} desktop installers "
                        f"({desktop_suffix}) found in the latest release: {names}"
                    )
            else:
                matched = candidates[0]
            asset_name = matched.name
        else:
            # Linux desktop updates are outside the rename adaptation and keep
            # the existing versioned filename contract.
            asset_name_pattern = (
                config.get("asset_name_pattern_linux")
                or DEFAULT_ASSET_PATTERN_LINUX
            )
            asset_name = asset_name_pattern.format(version=release.version)
            matched = next(
                (asset for asset in release.assets if asset.name == asset_name),
                None,
            )
            if not matched:
                raise RuntimeError(f"Desktop installer not found: {asset_name}")

        downloaded_path, downloaded_bytes = self._downloaded_desktop_asset(matched)
        self._cleanup_obsolete_desktop_installers(asset_name)
        state = "downloaded" if downloaded_path else "update_available"
        self._update_status(
            latest_version=release.version,
            has_update=True,
            install_mode="desktop",
            release_notes=release.release_notes,
            published_at=release.published_at,
            source_type=release.source_type,
            asset_name=asset_name,
            matched_asset=asset_name,
            download_url=matched.download_url,
            downloaded_path=downloaded_path,
            downloaded_bytes=downloaded_bytes,
            total_bytes=downloaded_bytes,
            checked_at=time.time(),
            state=state,
            error="",
            installing=False,
        )

    @staticmethod
    def _downloaded_desktop_asset(asset: ReleaseAsset) -> tuple[str, int]:
        path = Path(get_user_workspace_dir()) / ".updates" / asset.name
        try:
            if not path.is_file():
                return "", 0
            size = path.stat().st_size
        except OSError:
            return "", 0

        if size <= 0 or (asset.size > 0 and size != asset.size):
            return "", 0
        return str(path), size

    @staticmethod
    def _cleanup_obsolete_desktop_installers(keep_name: str = "") -> None:
        updates_dir = Path(get_user_workspace_dir()) / ".updates"
        if not updates_dir.is_dir():
            return

        case_insensitive_names = sys.platform in {"win32", "darwin"}
        keep_name_key = keep_name.casefold() if case_insensitive_names else keep_name

        try:
            paths = tuple(updates_dir.iterdir())
        except OSError:
            return

        for path in paths:
            path_name_key = path.name.casefold() if case_insensitive_names else path.name
            if path_name_key == keep_name_key:
                continue
            if not path.name.lower().endswith(DESKTOP_INSTALLER_SUFFIXES):
                continue
            try:
                path.unlink(missing_ok=True)
            except OSError:
                continue

    def _resolve_pip_asset(self, config: dict[str, Any], release: ReleaseInfo) -> None:
        whl = next((a for a in release.assets if a.name.endswith(".whl")), None)
        if not whl:
            raise RuntimeError(
                "No .whl package found in the release assets. "
                "For pip installations the release must include a .whl file."
            )

        self._update_status(
            latest_version=release.version,
            has_update=True,
            install_mode="pip",
            release_notes=release.release_notes,
            published_at=release.published_at,
            source_type=release.source_type,
            asset_name=whl.name,
            matched_asset=whl.name,
            download_url=whl.download_url,
            checked_at=time.time(),
            state="update_available",
            error="",
            installing=False,
        )

    @staticmethod
    def _load_config() -> dict[str, Any]:
        raw = (
            get_updater_config_raw()
            if get_config_raw is _DEFAULT_GET_CONFIG_RAW
            else get_config_raw()
        ) or {}
        updater = raw.get("updater") or {}

        api_type = str(updater.get("desktop_release_api_type") or "gitcode").strip().lower()
        desktop_api_type = api_type
        if _detect_install_mode() != "desktop":
            api_type = "pypi"
        owner = str(updater.get("repo_owner") or "openJiuwen").strip()
        repo = str(updater.get("repo_name") or "jiuwenswarm").strip()
        package = PACKAGE_NAME
        pypi_mirror = str(updater.get("pypi_mirror") or "").strip()
        if api_type == "pypi":
            pypi_mirror = normalize_pypi_index_url(pypi_mirror)
        release_api_url = str(updater.get("release_api_url") or "").strip()
        if not release_api_url:
            if api_type == "github":
                release_api_url = DEFAULT_RELEASE_API_GITHUB.format(owner=owner, repo=repo)
            elif api_type == "pypi":
                release_api_url = pypi_project_url(pypi_mirror or PYPI_INDEX_URL, package)
            else:
                release_api_url = DEFAULT_RELEASE_API_GITCODE.format(owner=owner, repo=repo)
        timeout_seconds = updater.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
        try:
            timeout_seconds = max(5, int(timeout_seconds))
        except (TypeError, ValueError):
            timeout_seconds = DEFAULT_TIMEOUT_SECONDS

        global_asset_name_pattern = updater.get("asset_name_pattern")

        return {
            "enabled": bool(updater.get("enabled", True)),
            "desktop_release_api_type": desktop_api_type,
            "release_api_type": api_type,
            "install_mode": _detect_install_mode(),
            "repo_owner": owner,
            "repo_name": repo,
            "package_name": package,
            "release_api_url": release_api_url,
            "asset_name_pattern_windows": str(
                updater.get("asset_name_pattern_windows")
                or global_asset_name_pattern
                or ""
            ),
            "asset_name_pattern_macos": str(
                updater.get("asset_name_pattern_macos")
                or global_asset_name_pattern
                or ""
            ),
            "asset_name_pattern_linux": str(
                updater.get("asset_name_pattern_linux")
                or global_asset_name_pattern
                or DEFAULT_ASSET_PATTERN_LINUX
            ),
            "timeout_seconds": timeout_seconds,
            "access_token": get_access_token(),
            "pypi_mirror": pypi_mirror,
        }

    def _update_status(self, **updates: Any) -> None:
        with self._lock:
            for key, value in updates.items():
                setattr(self._status, key, value)

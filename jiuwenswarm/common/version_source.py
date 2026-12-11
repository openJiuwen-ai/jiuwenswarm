from __future__ import annotations

import json
import logging
import re
import socket
import time

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from jiuwenswarm.common.version import __version__

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 20
RELEASES_PER_PAGE = 100
MAX_RELEASE_PAGES = 100
GITHUB_API = "https://api.github.com/repos/{owner}/{repo}/releases/latest"
GITCODE_API = "https://api.gitcode.com/api/v5/repos/{owner}/{repo}/releases/latest"
PYPI_INDEX_URL = "https://pypi.org/simple/"
PYPI_VERSION_JSON_API = "https://pypi.org/pypi/{package}/{version}/json"

#: Total budget for the best-effort publish-time lookup in
#: ``PyPIVersionSource._fetch_publish_time``.  The release check has already
#: fetched the simple index, so a hanging supplementary endpoint (e.g. upstream
#: PyPI when a mirror serves the index without timestamps) must not stack
#: another full per-request timeout on top and push the whole check past the
#: web client's request timeout.  On budget exhaustion the lookup gives up and
#: returns an empty timestamp, keeping the release info already resolved.
PYPI_PUBLISH_TIME_TOTAL_TIMEOUT_SECONDS = 10.0

# Matches pre-release markers: 0.2.0-beta1, 0.2.0.beta.1, 0.2.0alpha, 0.2.0rc2, 0.2.0.dev0, etc.
_PRERELEASE_PATTERN = re.compile(
    r"\d[.\-_]?(?:alpha|beta|rc|dev|pre|a|b)(?:\.?\d+)?(?:\b|$)",
    re.IGNORECASE,
)


def is_prerelease_version(version: str) -> bool:
    """Return True when *version* looks like a pre-release (alpha / beta / rc / dev)."""
    return bool(_PRERELEASE_PATTERN.search((version or "").strip().lstrip("vV")))


def strip_prerelease_suffix(version: str) -> str:
    """Remove the pre-release suffix so that ``0.2.0.beta1`` becomes ``0.2.0``."""
    normalized = (version or "").strip().lstrip("vV")
    # Capture the base numeric version (e.g. 0.2.0) and discard the optional
    # pre-release tail (e.g. .beta1, -rc.2, rc2, alpha, etc.).
    m = re.match(
        r"(\d+(?:\.\d+)*)"
        r"(?:[.\-_]?(?:alpha|beta|rc|dev|pre|a|b)(?:[.\-_]?\d+)?)*"
        r"$",
        normalized,
        re.IGNORECASE,
    )
    if m:
        return m.group(1)
    return normalized


# Daily wheels keep the release version and append the build time, e.g.
# ``0.2.9.beta5.dev20261119`` or ``0.2.9+local.20261119``.
_BUILD_SUFFIX_PATTERN = re.compile(
    r"^(?P<version>.+?)"
    r"(?:\+[0-9a-z]+(?:[.\-_][0-9a-z]+)*|[.\-_]?(?:dev|post)[.\-_]?\d{8,})$",
    re.IGNORECASE,
)


# The build date travels either inside a ``dev``/``post`` segment or in the
# PEP 440 local version daily builds use (``0.2.9+local.20261119``).
_BUILD_DATE_PATTERN = re.compile(
    r"(?:(?:dev|post)[.\-_]?|\+?local[.\-_]?)(\d{8,})(?!\d)",
    re.IGNORECASE,
)


def strip_build_suffix(version: str) -> str:
    """Drop the build-time suffix daily wheel builds append to the version.

    The suffix (a date such as ``.dev20261119`` or a ``+local`` segment) only
    identifies the artifact, not a newer release.  Ordering the raw metadata
    version makes an installed daily build rank below an obsolete pre-release
    of the same base (``0.2.9.beta5.dev20261119`` vs ``0.2.9b3``), so
    comparisons use the release version itself (#6849).
    """
    stripped = (version or "").strip()
    while True:
        m = _BUILD_SUFFIX_PATTERN.match(stripped)
        if m is None:
            return stripped
        stripped = m.group("version")


def build_date_suffix(version: str) -> int:
    """Return the daily-build date number (``20261119``) or 0 when absent.

    Daily wheels carry the date in a ``dev``/``post`` segment
    (``0.2.9.beta5.dev20261119``) or in the PEP 440 local part
    (``0.2.9+local.20261119``); both forms identify the build.
    """
    m = _BUILD_DATE_PATTERN.search((version or "").strip())
    return int(m.group(1)) if m else 0


def distribution_sort_key(version: str) -> tuple[tuple[int, ...], int, tuple[int, ...], int, int]:
    """Ordering key for distribution metadata versions.

    Release semantics come from :func:`release_sort_key` after the build suffix
    is stripped from both sides of a comparison.  When two artifacts share the
    same release key, a clean release outranks a dated build of that release,
    and a later build date outranks an earlier one.
    """
    build_date = build_date_suffix(version)
    return (
        *release_sort_key(strip_build_suffix(version)),
        1 if build_date == 0 else 0,
        build_date,
    )


def is_newer_distribution_version(candidate: str, current: str) -> bool:
    """Return True when *candidate* is a newer artifact than *current*.

    Build suffixes identify the artifact rather than a newer release, so both
    sides are normalized before ordering.  When the normalized release versions
    are equal, only two dated builds of that release are comparable; the later
    build date wins.  A dated build and its clean release are equivalent, which
    keeps an installed daily build from being "upgraded" to the same release.
    """
    candidate_release = release_sort_key(strip_build_suffix(candidate))
    current_release = release_sort_key(strip_build_suffix(current))
    if candidate_release != current_release:
        return candidate_release > current_release
    candidate_date = build_date_suffix(candidate)
    current_date = build_date_suffix(current)
    if candidate_date == 0 or current_date == 0:
        return False
    return candidate_date > current_date


def is_newer_runtime_version_label(candidate_label: str, previous_label: str) -> bool:
    """Order application version stamps, including dated builds of the same release."""
    from packaging.version import Version

    candidate, _, candidate_day = candidate_label.partition(" · ")
    previous, _, previous_day = previous_label.partition(" · ")
    try:
        candidate_release = Version(strip_build_suffix(candidate))
        previous_release = Version(strip_build_suffix(previous))
        if candidate_release != previous_release:
            return candidate_release > previous_release
        candidate_build = build_date_suffix(candidate)
        previous_build = build_date_suffix(previous)
        if not candidate_build and candidate_day:
            candidate_build = int(date.fromisoformat(candidate_day).strftime("%Y%m%d"))
        if not previous_build and previous_day:
            previous_build = int(date.fromisoformat(previous_day).strftime("%Y%m%d"))
    except ValueError:
        return False
    return candidate_build > previous_build


def release_sort_key(version: str) -> tuple[tuple[int, ...], int, tuple[int, ...]]:
    """Total-order key so that newer versions sort higher.

    Ordering rules:
    - Base version compared numerically first (``0.2.3`` > ``0.2.2``).
    - At the same base, a stable release ranks above any pre-release
      (``0.2.3`` > ``0.2.3.beta1``).
    - Among pre-releases at the same base, the pre-release type decides first:
      dev < alpha < beta < rc < pre (``0.2.3.alpha2`` < ``0.2.3.beta1``).
    - Within the same pre-release type, a larger number is newer
      (``0.2.3.beta2`` > ``0.2.3.beta1``).

    Build suffixes name the artifact, not the release
    (``0.2.3.beta2.dev20261119`` is still a beta2), so they are dropped before
    the pre-release type is detected. Reading the ``dev`` inside the suffix as
    the channel would rank a daily build below earlier betas of the same base.
    """
    normalized = strip_build_suffix((version or "").strip().lstrip("vV"))
    base = strip_prerelease_suffix(normalized)
    base_key = tuple(int(n) for n in re.findall(r"\d+", base)) or (0,)
    is_pre = is_prerelease_version(normalized)
    # Stable (5) outranks any pre-release at the same base.
    pre_type_rank = 5 if not is_pre else _PRERELEASE_TYPE_ORDER.get(
        _detect_prerelease_type(normalized), 0
    )
    pre_num: tuple[int, ...] = (0,)
    if is_pre:
        m = re.search(
            r"(?:alpha|beta|rc|dev|pre|a|b)\D*(\d+)",
            normalized,
            re.IGNORECASE,
        )
        if m:
            pre_num = (int(m.group(1)),)
    return (base_key, pre_type_rank, pre_num)


def release_timestamp_key(value: str) -> datetime:
    """Parse an ISO 8601 release timestamp and normalize it to UTC."""
    normalized = (value or "").strip()
    if normalized.endswith(("Z", "z")):
        normalized = normalized[:-1] + "+00:00"
    if not normalized:
        raise ValueError("Release timestamp is missing.")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"Invalid release timestamp: {value}") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"Release timestamp must include a timezone: {value}")
    return parsed.astimezone(timezone.utc)


def _detect_prerelease_type(version: str) -> str:
    """Return the lowercase pre-release type marker found in *version*.

    Returns one of ``"dev"``, ``"alpha"``, ``"beta"``, ``"rc"``, ``"pre"``
    or ``""`` when the single-letter forms ``a``/``b`` are used.
    """
    lowered = (version or "").lower()
    for marker in ("dev", "alpha", "beta", "rc", "pre"):
        if marker in lowered:
            return marker
    if re.search(r"(?<![a-z])a(?=\d|[.\-_])", lowered):
        return "alpha"
    if re.search(r"(?<![a-z])b(?=\d|[.\-_])", lowered):
        return "beta"
    return ""


# Pre-release type ordering: dev < alpha < beta < rc < pre < stable.
_PRERELEASE_TYPE_ORDER: dict[str, int] = {
    "dev": 0,
    "alpha": 1,
    "beta": 2,
    "rc": 3,
    "pre": 4,
    "": 0,
}


def _is_draft_entry(data: dict) -> bool:
    """Return True when a release dict is an unpublished draft."""
    return bool(data.get("draft"))


def _is_prerelease_entry(data: dict) -> bool:
    """Return True when a release dict is a pre-release or draft."""
    return bool(
        data.get("prerelease")
        or data.get("is_prerelease")
        or data.get("draft")
    )


def _unwrap_list(raw: Any) -> list | None:
    """Normalise a list-API response that may be wrapped in a dict.

    Some hosts return ``{"data": [...]}`` or ``{"items": [...]}`` instead of a
    bare JSON array.  Returns the unwrapped list, or *raw* if it is already a
    list.  Returns None when the shape is unrecognised.
    """
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ("data", "items", "releases", "results", "value"):
            candidate = raw.get(key)
            if isinstance(candidate, list):
                return candidate
    return None


def _with_query_params(url: str, **params: str | int) -> str:
    """Return *url* with query parameters added without dropping existing ones."""
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.update({key: str(value) for key, value in params.items()})
    return urlunsplit(parts._replace(query=urlencode(query)))


@dataclass
class ReleaseAsset:
    name: str
    download_url: str
    size: int = 0


@dataclass
class ReleaseInfo:
    version: str
    release_notes: str = ""
    published_at: str = ""
    assets: list[ReleaseAsset] = field(default_factory=list)
    source_type: str = ""
    prerelease: bool = False
    current_release_published_at: str = ""


class VersionSource(ABC):
    def __init__(self, name: str = "", timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS) -> None:
        self._timeout = timeout_seconds
        self._name = name

    @abstractmethod
    def fetch_latest(self, current_version: str = "") -> ReleaseInfo:
        ...

    def fetch_assets(self) -> list[ReleaseAsset]:
        return self.fetch_latest().assets

    @staticmethod
    def _clean_version(raw: str) -> str:
        cleaned = (raw or "").strip().lstrip("vV")
        # Match the full version including any pre-release suffix (e.g.
        # "0.2.3.beta1") so beta releases keep their suffix for asset matching
        # and version comparison.
        match = re.search(
            r"\d+(?:\.\d+)*(?:[.\-_]?(?:alpha|beta|rc|dev|pre|a|b)(?:\.?\d+)?)*",
            cleaned,
            re.IGNORECASE,
        )
        return match.group() if match else ""

    @classmethod
    def _best_version_from_texts(cls, values: list[str]) -> str:
        versions = [cls._clean_version(value) for value in values]
        versions = [version for version in versions if version]
        if not versions:
            return ""
        return max(versions, key=release_sort_key)

    @classmethod
    def _best_version_from_release_data(cls, data: dict, assets_raw: list) -> str:
        """Resolve a release version while treating release metadata as canonical.

        Product and installer names are allowed to change independently of the
        release version.  Prefer the first explicit tag/version field so digits
        in arbitrary asset names cannot override the Release identity.  The
        release name and asset names remain last-resort compatibility fallbacks
        for hosts that omit all explicit version metadata.
        """
        for key in ("tag_name", "tag", "version"):
            version = cls._clean_version(str(data.get(key) or ""))
            if version:
                return version

        release_name_version = cls._clean_version(str(data.get("name") or ""))
        if release_name_version:
            return release_name_version

        asset_names = [
            str(item.get("name") or "")
            for item in assets_raw
            if isinstance(item, dict)
        ]
        return cls._best_version_from_texts(asset_names)

    def _fetch_newest_from_list(
        self,
        list_url: str,
        headers: dict[str, str],
        current_version: str = "",
    ) -> ReleaseInfo | None:
        """Fetch the releases list and return the newest entry (incl. pre-releases).

        Drafts are skipped; pre-releases are included so that beta channels are
        detected. Releases are ordered only by their publication timestamps.
        The installed version is used only to find its corresponding timestamp.
        Returns None when the list cannot be fetched or has no timestamped entry.
        """
        best: ReleaseInfo | None = None
        best_key: datetime | None = None
        current_key: datetime | None = None
        current_published_at = ""
        normalized_current = self._clean_version(current_version)
        for page in range(1, MAX_RELEASE_PAGES + 1):
            page_url = _with_query_params(
                list_url,
                per_page=RELEASES_PER_PAGE,
                page=page,
            )
            try:
                raw = self._fetch_json(page_url, headers)
            except Exception as exc:
                logger.warning(
                    "Failed to fetch releases list from %s (falling back to "
                    "/latest, which excludes pre-releases): %s",
                    page_url,
                    exc,
                )
                if best is not None:
                    best.current_release_published_at = current_published_at
                return best
            entries = _unwrap_list(raw)
            if entries is None:
                if best is not None:
                    best.current_release_published_at = current_published_at
                return best
            for entry in entries:
                if not isinstance(entry, dict) or _is_draft_entry(entry):
                    continue
                release = self._parse_release(entry)
                if release is None:
                    continue
                try:
                    key = release_timestamp_key(release.published_at)
                except ValueError as exc:
                    logger.warning("Skipping release without a valid timestamp: %s", exc)
                    continue
                if best is None or best_key is None or key > best_key:
                    best = release
                    best_key = key
                if normalized_current and release.version == normalized_current:
                    if current_key is None or key > current_key:
                        current_key = key
                        current_published_at = release.published_at
            if len(entries) < RELEASES_PER_PAGE:
                break
        if best is not None:
            best.current_release_published_at = current_published_at
        return best

    def _fetch_release_timestamp_by_tag(
        self,
        releases_url: str,
        headers: dict[str, str],
        current_version: str,
    ) -> str:
        """Find the installed Release timestamp when list pagination cannot."""
        normalized = self._clean_version(current_version)
        if not normalized:
            return ""
        for tag in (normalized, f"v{normalized}", f"release_{normalized}"):
            try:
                data = self._fetch_json(
                    f"{releases_url}/tags/{quote(tag, safe='')}",
                    headers,
                )
            except Exception as exc:
                logger.debug("Failed to fetch release tag %s: %s", tag, exc)
                data = None
            if not isinstance(data, dict):
                continue
            release = self._parse_release(data)
            if release is None or release.version != normalized:
                continue
            try:
                release_timestamp_key(release.published_at)
            except ValueError:
                continue
            return release.published_at
        return ""

    def _parse_release(self, data: dict) -> ReleaseInfo | None:
        """Parse a single release dict.  Override in subclasses."""
        raise NotImplementedError

    def _fetch_json(self, url: str, headers: dict[str, str] | None = None) -> Any:
        return json.loads(self._fetch_text(url, headers))

    def _fetch_text(self, url: str, headers: dict[str, str] | None = None) -> str:
        request = Request(url, headers=headers or {})
        try:
            with urlopen(request, timeout=self._timeout) as response:
                return response.read().decode("utf-8")
        except HTTPError as exc:
            raise RuntimeError(f"HTTP {exc.code} when requesting {url}") from exc
        except socket.timeout as exc:
            raise RuntimeError(
                f"Timeout ({self._timeout}s) when requesting {url}"
            ) from exc
        except URLError as exc:
            raise RuntimeError(
                f"Network error when requesting {url}: {exc.reason}"
            ) from exc


class GitHubReleasesSource(VersionSource):
    def __init__(
        self,
        owner: str,
        repo: str,
        token: str = "",
        api_url: str = "",
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        super().__init__(name=repo, timeout_seconds=timeout_seconds)
        self._api_url = api_url or GITHUB_API.format(owner=owner, repo=repo)
        self._token = token
        # Derive the releases-list URL from the latest-release URL so that
        # pre-releases are also discoverable (the /latest endpoint excludes them).
        self._list_url = _with_query_params(
            self._api_url.removesuffix("/latest"),
            per_page=100,
        )

    def fetch_latest(self, current_version: str = "") -> ReleaseInfo:
        headers = self._build_headers()
        release = self._fetch_newest_from_list(
            self._list_url,
            headers,
            current_version,
        )
        if release is not None:
            if current_version and not release.current_release_published_at:
                release.current_release_published_at = (
                    self._fetch_release_timestamp_by_tag(
                        self._api_url.removesuffix("/latest"),
                        headers,
                        current_version,
                    )
                )
            return release

        # Fallback to /latest (stable-only) when the list endpoint is unusable.
        data = self._fetch_json(self._api_url, headers)
        release = self._parse_release(data)
        if release is None:
            raise RuntimeError("GitHub release tag_name is missing or empty.")
        if release.version == self._clean_version(current_version):
            release.current_release_published_at = release.published_at
        elif current_version:
            release.current_release_published_at = self._fetch_release_timestamp_by_tag(
                self._api_url.removesuffix("/latest"),
                headers,
                current_version,
            )
        return release

    def _parse_release(self, data: dict) -> ReleaseInfo | None:
        published_at = str(data.get("published_at") or data.get("created_at") or "")
        body = str(data.get("body") or "")
        prerelease = _is_prerelease_entry(data)
        assets_raw = data.get("assets") or []
        version = self._best_version_from_release_data(data, assets_raw)
        if not version:
            return None
        assets = [
            ReleaseAsset(
                name=str(item.get("name", "")),
                download_url=str(item.get("browser_download_url", "")),
                size=int(item.get("size", 0)),
            )
            for item in assets_raw
            if isinstance(item, dict) and item.get("name")
        ]
        return ReleaseInfo(
            version=version,
            release_notes=body,
            published_at=published_at,
            assets=assets,
            source_type="github",
            prerelease=prerelease,
        )

    def _build_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {
            "Accept": "application/json",
            "User-Agent": f"{self._name}-Updater/{__version__}",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers


class GitCodeReleasesSource(VersionSource):
    def __init__(
        self,
        owner: str,
        repo: str,
        access_token: str = "",
        api_url: str = "",
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        super().__init__(name=repo, timeout_seconds=timeout_seconds)
        self._api_url = api_url or GITCODE_API.format(owner=owner, repo=repo)
        self._access_token = access_token
        # Derive the releases-list URL from the latest-release URL.
        self._list_url = _with_query_params(
            self._api_url.removesuffix("/latest"),
            per_page=100,
        )

    def fetch_latest(self, current_version: str = "") -> ReleaseInfo:
        headers = self._build_headers()
        release = self._fetch_newest_from_list(
            self._list_url,
            headers,
            current_version,
        )
        if release is not None:
            if current_version and not release.current_release_published_at:
                release.current_release_published_at = (
                    self._fetch_release_timestamp_by_tag(
                        self._api_url.removesuffix("/latest"),
                        headers,
                        current_version,
                    )
                )
            return release

        # Fallback to the /latest endpoint when the list endpoint is unusable.
        data = self._fetch_json(self._api_url, headers)
        if not isinstance(data, dict):
            raise RuntimeError(f"Unexpected GitCode API response type: {type(data)}")
        release = self._parse_release(data)
        if release is None:
            raise RuntimeError("GitCode release tag_name is missing or empty.")
        if release.version == self._clean_version(current_version):
            release.current_release_published_at = release.published_at
        elif current_version:
            release.current_release_published_at = self._fetch_release_timestamp_by_tag(
                self._api_url.removesuffix("/latest"),
                headers,
                current_version,
            )
        return release

    def _parse_release(self, data: dict) -> ReleaseInfo | None:
        release_notes = str(data.get("body") or data.get("description") or "")
        published_at = str(
            data.get("published_at")
            or data.get("created_at")
            or ""
        )
        prerelease = _is_prerelease_entry(data)

        assets_raw = data.get("assets") or []
        version = VersionSource._best_version_from_release_data(data, assets_raw)
        if not version:
            return None
        assets = [
            ReleaseAsset(
                name=str(item.get("name", "")),
                download_url=str(item.get("url") or item.get("browser_download_url", "")),
                size=int(item.get("size", 0)),
            )
            for item in assets_raw
            if isinstance(item, dict) and item.get("name")
        ]

        return ReleaseInfo(
            version=version,
            release_notes=release_notes,
            published_at=published_at,
            assets=assets,
            source_type="gitcode",
            prerelease=prerelease,
        )

    def _build_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {
            "Accept": "application/json",
            "User-Agent": f"{self._name}-Updater/{__version__}",
        }
        if self._access_token:
            headers["PRIVATE-TOKEN"] = self._access_token
        return headers


def normalize_pypi_index_url(mirror: str) -> str:
    """Migrate the old Aliyun mirror base and preserve explicit index URLs."""
    mirror = mirror.strip()
    if not mirror:
        return ""

    parts = urlsplit(mirror)
    if (
        parts.scheme in {"http", "https"}
        and parts.netloc.lower() == "mirrors.aliyun.com"
        and parts.path in {"/pypi", "/pypi/"}
    ):
        return urlunsplit(parts._replace(path="/pypi/simple/"))
    return mirror


def pypi_project_url(index_url: str, package: str) -> str:
    """Append the package to the configured index path."""
    parts = urlsplit(index_url)
    path = f"{parts.path.removesuffix('/')}/{package}/"
    return urlunsplit(parts._replace(path=path))


class PyPIVersionSource(VersionSource):
    def __init__(
        self,
        package: str = "jiuwenswarm",
        mirror: str = "",
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        super().__init__(name=package, timeout_seconds=timeout_seconds)
        index_url = normalize_pypi_index_url(mirror) or PYPI_INDEX_URL
        self._api_url = pypi_project_url(index_url, package)
        self._base_url = urljoin(self._api_url, "../../")

    def fetch_latest(self, current_version: str = "") -> ReleaseInfo:
        del current_version
        data = self._fetch_simple_json()
        if data is None:
            raise RuntimeError("Failed to fetch PyPI simple API response.")
        files = data.get("files") or []
        if not isinstance(files, list):
            files = []

        whl_entries = [
            f for f in files
            if isinstance(f, dict) and f.get("filename", "").endswith(".whl")
        ]
        if not whl_entries:
            raise RuntimeError("No .whl files found in PyPI simple API response.")

        versions_by_filename: dict[str, str] = {}
        for entry in whl_entries:
            fn = str(entry.get("filename", ""))
            m = re.match(
                rf"{re.escape(self._name)}-"
                r"([\d.]+(?:[.\-_]?(?:alpha|beta|rc|dev|pre|a|b)(?:\.?\d+)?)*"
                r"(?:\+[0-9a-z]+(?:\.[0-9a-z]+)*)?)-",
                fn,
                re.IGNORECASE,
            )
            if m:
                versions_by_filename[fn] = m.group(1)
        if not versions_by_filename:
            raise RuntimeError("Could not parse any version from .whl filenames.")

        # Pick the newest version overall, including pre-releases (beta channel).
        # Daily builds share the release version once their dated suffix is
        # stripped, so the artifact order must break that tie by build date.
        latest_version = max(
            set(versions_by_filename.values()), key=distribution_sort_key
        )
        # The simple index lists every upload of the project, oldest first, so
        # only the files whose parsed version equals the newest one belong to
        # this release. Substring matching would also let 0.2.9 claim 0.2.9b3.
        latest_whls = [
            entry
            for entry in whl_entries
            if versions_by_filename.get(str(entry.get("filename", ""))) == latest_version
        ]
        latest_whl = latest_whls[-1]

        published_at = str(latest_whl.get("upload-time") or "")
        if not published_at:
            # Simple-index mirrors (e.g. aliyun) often only serve the HTML
            # index, which carries no timestamps. Fall back to the JSON API for
            # the release upload time so the UI can display it.
            published_at = self._fetch_publish_time(latest_version)
        assets = [
            ReleaseAsset(
                name=str(e.get("filename", "")),
                download_url=self._resolve_url(str(e.get("url", ""))),
                size=int(e.get("size", 0)),
            )
            for e in latest_whls
        ]

        return ReleaseInfo(
            version=latest_version,
            published_at=published_at,
            assets=assets,
            source_type="pypi",
        )

    def _fetch_simple_json(self) -> Any:
        req = Request(self._api_url)
        req.add_header("Accept", "application/vnd.pypi.simple.v1+json")
        try:
            with urlopen(req, timeout=self._timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (URLError, json.JSONDecodeError):
            return self._fetch_simple_html()

    def _fetch_simple_html(self) -> Any:
        raw = self._fetch_text(self._api_url)
        links = re.findall(
            r'<a\s+(?:[^>]*?\s+)?href="([^"]*)"[^>]*>([^<]+)</a>',
            raw,
        )
        files = []
        for href, text in links:
            filename = text.strip()
            if not filename:
                continue
            files.append({
                "filename": filename,
                "url": href,
            })
        return {"files": files}

    def _fetch_publish_time(self, version: str) -> str:
        """Best-effort lookup of a release's upload time via the PyPI JSON API.

        The simple index only exposes filenames and URLs, so mirrors that serve
        just the HTML index cannot provide a publish time. Query the
        version-scoped JSON API (mirror first, then upstream PyPI) to recover
        it without downloading metadata for every release.

        The whole lookup is bounded by
        ``PYPI_PUBLISH_TIME_TOTAL_TIMEOUT_SECONDS``: each candidate request only
        gets the remaining budget as its socket timeout, and once the budget is
        exhausted the lookup gives up and returns an empty timestamp (the
        caller keeps the release info already fetched) instead of letting a
        hanging endpoint delay the check past the web client's timeout.
        """
        candidates = [
            urljoin(self._base_url, f"pypi/{self._name}/{version}/json")
        ]
        default_url = PYPI_VERSION_JSON_API.format(
            package=self._name,
            version=version,
        )
        if default_url not in candidates:
            candidates.append(default_url)
        deadline = time.monotonic() + PYPI_PUBLISH_TIME_TOTAL_TIMEOUT_SECONDS
        for url in candidates:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                req = Request(url)
                req.add_header("Accept", "application/json")
                with urlopen(req, timeout=min(self._timeout, remaining)) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
            except (OSError, ValueError):
                continue
            entries = None
            if isinstance(payload, dict):
                releases = payload.get("releases")
                if isinstance(releases, dict):
                    entries = releases.get(version)
                if not entries and isinstance(payload.get("urls"), list):
                    entries = payload["urls"]
            timestamps = [
                str(entry.get("upload_time_iso_8601") or entry.get("upload_time") or "")
                for entry in (entries or [])
                if isinstance(entry, dict)
            ]
            timestamps = [stamp for stamp in timestamps if stamp]
            if timestamps:
                return min(timestamps)
        return ""

    def _resolve_url(self, url: str) -> str:
        return urljoin(self._api_url, url)

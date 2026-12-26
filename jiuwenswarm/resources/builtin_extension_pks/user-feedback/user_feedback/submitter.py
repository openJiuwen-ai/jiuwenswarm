"""Assemble a feedback submission and forward it to the feedback cloud service.

The submission is the same multipart the WorkSwarm core proxy used to send
(``POST /api/v1/feedback``): user input, environment fields injected here, the
installation's device id and, for bug reports, recent application logs. Log
parts are gzip-compressed when that makes them smaller; the cloud inflates
them again in its background worker.
"""

from __future__ import annotations

import gzip
import json
import os
import platform
import secrets
import socket
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from jiuwenswarm.common import paths

from .logs import collect_logs

FORWARD_PATH = "/api/v1/feedback"
API_BASE_URL_ENV = "FEEDBACK_API_BASE_URL"
# Default cloud service: the feedback service's public domain, so a fresh
# install works without touching WorkSwarm's config. Deployments point
# elsewhere through the environment variable above (WorkSwarm loads
# ~/.jiuwenswarm/config/.env at startup).
DEFAULT_API_BASE_URL = "https://feedback-openjiuwen.com"
# Hosts a report may still be posted to over plain ``http``: a trial server
# on this machine. Every other address has to be ``https``.
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
FORWARD_TIMEOUT_SECONDS = 60.0
# The cloud service accepts request bodies up to 100MB; logs take at most 60MB.
MAX_BODY_BYTES = 90 * 1024 * 1024
# Text logs shrink about tenfold with gzip (roughly 10ms per MB at this level),
# which cuts the upload time far more than the compression costs.
LOG_COMPRESSION_LEVEL = 6
GZIP_SUFFIX = ".gz"
GZIP_CONTENT_TYPE = "application/gzip"
DEVICE_ID_FILE = "feedback-device-id"
# Remembers the contact address of the last successful submission so the next
# dialog can pre-fill it (design: 记住上次填写的邮箱可预填).
LAST_CONTACT_FILE = "feedback-last-contact"
MAX_CONTACT_CHARS = 256
# The desktop (Electron) build sets this flag for its backend process.
DESKTOP_ENV_FLAG = "JIUWENSWARM_DESKTOP"

TYPE_FEATURE = "feature"
TYPE_BUG = "bug"

_device_lock = threading.Lock()


@dataclass(frozen=True)
class SubmitResult:
    """Outcome of one submission; ``code`` names the cloud or network error."""

    ok: bool = False
    code: str = ""
    retry_after: int = 0


def _configured_base_url() -> str:
    """The configured address without a trailing slash."""

    return (os.environ.get(API_BASE_URL_ENV, "").strip() or DEFAULT_API_BASE_URL).rstrip("/")


def resolve_api_base_url() -> str:
    """Return the cloud base URL; empty means feedback cannot be submitted.

    A report carries what the user wrote, the contact address and this
    machine's logs, so it only travels over ``https``. Plain ``http`` is
    accepted for this machine alone, for a trial server run locally.
    """

    base_url = _configured_base_url()
    parsed = urlparse(base_url)
    if parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in LOCAL_HOSTS):
        return base_url
    return ""


def api_base_url_problem() -> str:
    """Why ``resolve_api_base_url`` is empty: the code shown in the dialog."""

    if urlparse(_configured_base_url()).scheme == "http":
        return "insecure_address"
    return "not_configured"


def get_device_id(workspace_dir: Path) -> str:
    """Stable per-installation device id; generated and persisted on first use."""

    path = Path(workspace_dir) / DEVICE_ID_FILE
    with _device_lock:
        try:
            existing = path.read_text(encoding="utf-8").strip()
            if existing and len(existing) <= 64:
                return existing
        except OSError:
            pass
        device_id = secrets.token_hex(16)
        try:
            path.write_text(device_id + "\n", encoding="utf-8")
        except OSError:
            # Unwritable workspace degrades to a fresh id per submission.
            pass
        return device_id


def load_last_contact() -> str:
    """Return the contact address remembered on this installation, if any."""

    try:
        value = (paths.get_user_workspace_dir() / LAST_CONTACT_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return value if 0 < len(value) <= MAX_CONTACT_CHARS else ""


def remember_contact(contact: str) -> None:
    """Persist the contact address of a successful submission; blank is ignored."""

    value = contact.strip()[:MAX_CONTACT_CHARS]
    if not value:
        return
    try:
        (paths.get_user_workspace_dir() / LAST_CONTACT_FILE).write_text(value + "\n", encoding="utf-8")
    except OSError:
        pass


def build_env_parts(workspace_dir: Path) -> list[tuple[str, str]]:
    """Environment metadata gathered on this machine, never in the browser."""

    from jiuwenswarm.common.runtime_platform import get_runtime_os
    from jiuwenswarm.common.version import get_runtime_build_date, get_runtime_version

    desktop = os.environ.get(DESKTOP_ENV_FLAG, "").strip().lower() in {"1", "true", "yes", "on"}
    install_mode = "desktop" if desktop else "pip"
    return [
        ("app_version", get_runtime_version()),
        ("build_date", get_runtime_build_date()),
        ("platform", get_runtime_os()),
        ("client_type", "desktop" if desktop else "web"),
        ("install_mode", install_mode),
        ("os_version", f"{platform.system()} {platform.release()} {platform.version()}".strip()),
        ("cpu_arch", platform.machine()),
        ("device_id", get_device_id(workspace_dir)),
    ]


def _serialize_part(boundary: bytes, part: dict[str, Any]) -> bytes:
    """Serialize one form part; ``value`` entries are fields, others files."""

    chunks: list[bytes] = [b"--" + boundary + b"\r\n"]
    name = str(part["name"])
    if "value" in part:
        chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
        chunks.append(str(part["value"]).encode("utf-8"))
    else:
        filename = str(part["filename"])
        content_type = str(part.get("content_type") or "application/octet-stream")
        chunks.append(
            f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'.encode("utf-8")
        )
        chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
        data = part["data"]
        chunks.append(data if isinstance(data, bytes) else bytes(data))
    chunks.append(b"\r\n")
    return b"".join(chunks)


def build_multipart_body(
    fields: list[tuple[str, str]],
    files: list[tuple[str, str, bytes, str]],
) -> tuple[bytes, str]:
    """Build a multipart body from ``(name, value)`` fields and file parts.

    File parts are ``(field_name, filename, data, content_type)``.
    """

    boundary = secrets.token_hex(16).encode("ascii")
    chunks: list[bytes] = []
    for name, value in fields:
        chunks.append(_serialize_part(boundary, {"name": name, "value": value}))
    for name, filename, data, content_type in files:
        chunks.append(
            _serialize_part(
                boundary,
                {"name": name, "filename": filename, "data": data, "content_type": content_type},
            )
        )
    chunks.append(b"--" + boundary + b"--\r\n")
    body = b"".join(chunks)
    content_type = f'multipart/form-data; boundary="{boundary.decode("ascii")}"'
    return body, content_type


def _parse_json(payload: bytes) -> dict[str, Any]:
    if not payload:
        return {}
    try:
        parsed = json.loads(payload.decode("utf-8", errors="replace"))
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _retry_after(value: str | None) -> int:
    try:
        seconds = int(value or "")
    except ValueError:
        return 0
    return max(0, seconds)


def _log_part(name: str, data: bytes) -> tuple[str, bytes, str]:
    """Return ``(filename, payload, content_type)`` for one log part.

    Parts that do not get smaller as gzip keep their plain name and bytes, so
    the cloud can always tell the two apart by the file name and the gzip
    header.
    """

    if data:
        packed = gzip.compress(data, compresslevel=LOG_COMPRESSION_LEVEL)
        if len(packed) < len(data):
            return name + GZIP_SUFFIX, packed, GZIP_CONTENT_TYPE
    return name, data, "text/plain"


def submit_feedback(
    *,
    feedback_type: str,
    description: str,
    feature_name: str = "",
    contact: str = "",
    include_logs: bool = True,
    workspace_dir: Path | None = None,
) -> SubmitResult:
    """Collect logs and environment, then post one submission to the cloud.

    Feature requests never upload files: logs and screenshots are left out
    whatever the caller asks for.
    """

    base_url = resolve_api_base_url()
    if not base_url:
        return SubmitResult(ok=False, code=api_base_url_problem())

    from urllib.error import HTTPError, URLError
    from urllib.request import Request, urlopen

    workspace = Path(workspace_dir) if workspace_dir is not None else paths.get_user_workspace_dir()
    is_feature = feedback_type == TYPE_FEATURE
    fields: list[tuple[str, str]] = [
        ("type", feedback_type),
        ("description", description),
        ("client_request_id", str(uuid.uuid4())),
    ]
    if is_feature and feature_name.strip():
        fields.append(("feature_name", feature_name.strip()))
    if contact.strip():
        fields.append(("contact", contact.strip()))
    if not is_feature:
        # The cloud keeps whether the user ticked "upload application logs"
        # next to the record, even when no log file was collected.
        fields.append(("include_logs", "true" if include_logs else "false"))
    fields.extend(build_env_parts(workspace))

    files: list[tuple[str, str, bytes, str]] = []
    if not is_feature and include_logs:
        for name, data in collect_logs(workspace):
            filename, payload, content_type = _log_part(name, data)
            files.append(("logs", filename, payload, content_type))
    body, content_type = build_multipart_body(fields, files)
    if len(body) > MAX_BODY_BYTES:
        return SubmitResult(ok=False, code="payload_too_large")

    request = Request(
        f"{base_url}{FORWARD_PATH}",
        data=body,
        method="POST",
        headers={
            "Content-Type": content_type,
            "Accept": "application/json",
            "User-Agent": "jiuwenswarm-user-feedback",
        },
    )
    try:
        with urlopen(request, timeout=FORWARD_TIMEOUT_SECONDS) as response:
            status, payload, retry_after = response.status, response.read(), response.headers.get("Retry-After")
    except HTTPError as error:
        try:
            payload = error.read()
        except Exception:  # noqa: BLE001 - the error body is optional
            payload = b""
        status, retry_after = error.code, error.headers.get("Retry-After")
    except socket.timeout:
        return SubmitResult(ok=False, code="timeout")
    except (URLError, OSError):
        return SubmitResult(ok=False, code="network")

    if 200 <= status < 300:
        return SubmitResult(ok=True)
    parsed = _parse_json(payload)
    error = parsed.get("error")
    code = str(error.get("code") or "") if isinstance(error, dict) else ""
    return SubmitResult(ok=False, code=code or f"http_{status}", retry_after=_retry_after(retry_after))

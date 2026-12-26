# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""Sandbox data models."""

from __future__ import annotations

import enum
import hashlib
import os
import re
import uuid
from datetime import datetime
from pathlib import Path

from pydantic import AliasChoices, BaseModel, Field, field_serializer, field_validator
from jiuwenbox.server.runtime.errors import InvalidJobIdError, InvalidSandboxIdError
from jiuwenbox.supervisor.daemon_ipc import SANDBOX_IP_ENV

SANDBOX_ID_MIN_LEN = 4
SANDBOX_ID_MAX_LEN = 40
CUSTOM_SANDBOX_ID_RE = re.compile(
    rf"^[0-9a-z_-]{{{SANDBOX_ID_MIN_LEN},{SANDBOX_ID_MAX_LEN}}}$"
)

SANDBOX_ID_FORMAT_MESSAGE = (
    f"sandbox_id must be {SANDBOX_ID_MIN_LEN}-{SANDBOX_ID_MAX_LEN} characters "
    "and contain only lowercase letters, digits, hyphens, and underscores "
    "(e.g. my-sb_01)"
)




JOB_ID_MIN_LEN = 4
JOB_ID_MAX_LEN = 40
CUSTOM_JOB_ID_RE = re.compile(
    rf"^[0-9a-z_-]{{{JOB_ID_MIN_LEN},{JOB_ID_MAX_LEN}}}$"
)

JOB_ID_FORMAT_MESSAGE = (
    f"job_id must be {JOB_ID_MIN_LEN}-{JOB_ID_MAX_LEN} characters and contain "
    "only lowercase letters, digits, hyphens, and underscores (e.g. http-srv)"
)




ENV_WORKER_INDEX = "JIUWENBOX_WORKER_INDEX"
ENV_WORKER_COUNT = "JIUWENBOX_WORKERS"
_WORKER_PREFIX_RE = re.compile(r"^w(\d+)-")


def configured_worker_count() -> int:
    """How many server processes share this host. Unset means one."""
    raw = os.environ.get(ENV_WORKER_COUNT, "")
    if not raw.strip():
        return 1
    try:
        return max(1, int(raw.strip()))
    except ValueError:
        return 1


def configured_worker_index() -> int | None:
    """This process's index, or None when it is not one of a worker group."""
    raw = os.environ.get(ENV_WORKER_INDEX, "")
    if not raw.strip():
        return None
    try:
        index = int(raw.strip())
    except ValueError:
        return None
    if index < 0:
        return None
    return index


def generate_sandbox_id() -> str:
    """Generate a sandbox id using the existing uuid4[:12] scheme.

    A worker process prefixes ``w{index}-`` so a router can send later
    requests back to the process that created the sandbox.
    """
    body = str(uuid.uuid4())[:12]
    index = configured_worker_index()
    if index is None:
        return body
    return f"w{index}-{body}"


def worker_for_sandbox_id(sandbox_id: str, worker_count: int) -> int:
    """Pick the process that owns ``sandbox_id``.

    Generated ids carry ``w{index}-``. Any other id, including a custom id,
    uses a stable hash so every router agrees without storing a map.
    """
    count = max(1, worker_count)
    if count == 1:
        return 0
    match = _WORKER_PREFIX_RE.match(sandbox_id)
    if match:
        index = int(match.group(1))
        if 0 <= index < count:
            return index
    digest = hashlib.sha256(sandbox_id.encode()).digest()
    return int.from_bytes(digest[:8], "big") % count


def validate_custom_sandbox_id(value: str) -> str:
    """Validate a user-supplied sandbox_id; return it unchanged on success."""
    if not CUSTOM_SANDBOX_ID_RE.fullmatch(value):
        raise InvalidSandboxIdError(SANDBOX_ID_FORMAT_MESSAGE)
    return value


def generate_job_id() -> str:
    return str(uuid.uuid4())[:12]


def validate_custom_job_id(value: str) -> str:
    if not CUSTOM_JOB_ID_RE.fullmatch(value):
        raise InvalidJobIdError(JOB_ID_FORMAT_MESSAGE)
    return value


class SandboxPhase(str, enum.Enum):
    PROVISIONING = "provisioning"
    READY = "ready"
    STOPPED = "stopped"
    ERROR = "error"
    DELETING = "deleting"


class PolicyMode(str, enum.Enum):
    OVERRIDE = "override"
    APPEND = "append"


class SandboxSpec(BaseModel):
    """Specification for creating a sandbox."""

    env: dict[str, str] = Field(default_factory=dict)
    sandbox_id: str | None = None
    sandbox_runtime: str | None = None
    stdout: str = ""
    stderr: str = ""

    @field_validator("stdout", "stderr")
    @classmethod
    def validate_redirect_path(cls, value: str) -> str:
        if value and (not Path(value).is_absolute() or any(c in value for c in "\r\n\x00")):
            raise ValueError("stdout/stderr must be absolute host paths or empty")
        return value


class SandboxRef(BaseModel):
    """Reference to an existing sandbox."""

    id: str
    phase: SandboxPhase = SandboxPhase.PROVISIONING
    runtime: str = Field(default="process", validation_alias=AliasChoices("runtime", "sandbox_runtime"))

    stdout: str = ""
    stderr: str = ""
    pid: int | None = None
    created_at: datetime = Field(default_factory=datetime.now)
    started_at: datetime | None = None
    last_active_at: datetime | None = None
    error_message: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    # Snapshot of the sandbox IPv4 confirmed after the last successful
    # create/start. Isolated mode uses the veth address; host mode uses the
    # shared network-namespace egress address. None when not yet known.
    ip_address: str | None = None

    @field_serializer("created_at", "started_at", "last_active_at")
    def _serialize_local_time(self, value: datetime | None) -> datetime | None:
        """Emit the same local wall clock as ``created_at``.

        ``created_at`` is a naive local timestamp. Aware values (historically
        UTC) are converted to that same local clock and stripped of the
        offset so ``sandbox ls`` does not show an 8-hour gap.
        """
        if value is None or value.tzinfo is None:
            return value
        return value.astimezone().replace(tzinfo=None)


class ExecResult(BaseModel):
    """Result of executing a command in a sandbox."""

    exit_code: int
    stdout: str = ""
    stderr: str = ""


class BackgroundExecRequest(BaseModel):
    command: list[str]
    job_id: str | None = None
    workdir: str | None = None
    env: dict[str, str | None] | None = None
    stdin: str | None = None
    timeout_seconds: int | None = None

    @field_validator("env")
    @classmethod
    def reject_reserved_environment(
        cls,
        value: dict[str, str | None] | None,
    ) -> dict[str, str | None] | None:
        if value is not None and SANDBOX_IP_ENV in value:
            raise ValueError(f"{SANDBOX_IP_ENV} is reserved by the sandbox runtime")
        return value


class BackgroundExecResult(BaseModel):
    started: bool
    job_id: str | None = None
    pid: int | None = None
    command: list[str] = Field(default_factory=list)
    running: bool | None = None
    exit_code: int | None = None
    error_message: str | None = None
    stdout_redirected: bool = False
    stderr_redirected: bool = False


class BackgroundJobSummary(BaseModel):
    job_id: str
    pid: int | None
    command: list[str]
    running: bool
    exit_code: int | None
    started_at: datetime
    finished_at: datetime | None


class BackgroundJobStatus(BaseModel):
    job_id: str
    sandbox_id: str
    command: list[str]
    pid: int | None
    running: bool
    exit_code: int | None
    started_at: datetime
    finished_at: datetime | None
    # Background output is discarded or written to host files, never captured here.
    stdout: str = ""
    stderr: str = ""
    workdir: str | None = None


class KillBackgroundJobRequest(BaseModel):
    signal: int = 15


class KillBackgroundJobResult(BaseModel):
    job_id: str
    killed: bool
    reason: str
    exit_code: int | None = None

# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""SkillManager - 管理 skills 的加载、安装、卸载与 marketplace 操作."""

from __future__ import annotations

import errno
import logging
import asyncio
import threading
import hashlib
import io
import json
import os
import re
import sys
import shutil
import ssl
import stat
import tarfile
import tempfile
import time
import uuid
from contextlib import contextmanager
from functools import wraps
import zipfile
from datetime import datetime, date, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Awaitable, Callable, Iterator
from urllib.parse import quote, urlparse
import yaml
import portalocker
import urllib3
import httpx
import requests
from filelock import Timeout as InventoryLockTimeout
from requests.adapters import HTTPAdapter
from urllib3.util.ssl_ import create_urllib3_context

from openjiuwen.agent_evolving.checkpointing.evolution_store import (
    EvolutionLog as EvolutionFile,
    EvolutionRecord as EvolutionEntry,
)
from jiuwenswarm.common.builtin_skills import (
    BUILTIN_CATALOG_NAME,
    builtin_catalog_member_conflict,
    builtin_catalog_name_conflict,
    catalog_capability_available,
    list_installed_catalog_capabilities,
)
from jiuwenswarm.common.paths import (
    get_agent_root_dir,
    get_agent_skills_dir,
    get_builtin_skills_dir,
)
from jiuwenswarm.common.utils import is_package_installation
from jiuwenswarm.enterprise import is_enterprise
from jiuwenswarm.extensions.sdk.skill_source import (
    ArtifactDescriptor,
    DownloadPolicy,
    InstalledArtifact,
    ProviderInvocationContext,
    SkillArtifactVerificationError,
    SkillCandidate,
    SkillDownloadError,
    SkillRef,
    SkillSearchRequest,
    SkillSourceProvider,
    SkillVerificationResult,
    SourceConfig,
    SkillSourceExtension,
)
from jiuwenswarm.server.runtime.skill.skill_state_lock import (
    skill_state_lock,
)
from jiuwenswarm.server.runtime.skill.archive_store import (
    ARCHIVE_DIRNAME,
    CHECKSUM_ALGO_VERSION,
    ERROR_VERSION_NOT_FOUND,
    SkillArchiveError,
    build_versions_list_payload,
    compute_content_checksum,
    get_current_version,
    get_installed_asset_id,
    get_last_published_version,
    resolve_version_content_root,
    touch_version_metadata,
    update_publish_remote_metadata,
    version_content_dir,
    write_skillhub_first_install_index,
)
from jiuwenswarm.server.runtime.skill.skilldev.state_utils import (
    get_registered_skill_names,
    get_skill_enabled,
    get_state_file,
    list_disabled_skills,
    list_execution_disabled_skills,
    normalize_local_skills,
    normalize_skill_configs,
    remove_skill_config,
    set_skill_enabled,
)
from jiuwenswarm.server.runtime.skill.source_registry import (
    SourceRegistry,
    SourceRegistryError,
)
from jiuwenswarm.server.runtime.skill.skill_files import (
    DEFAULT_TEXT_PREVIEW_MAX_BYTES,
    SkillFilesError,
    guess_mime_type,
    is_text_previewable,
    list_skill_workspace_files,
    read_text_preview,
    resolve_skill_relative_file,
)
from jiuwenswarm.server.runtime.skill.skill_type import (
    SKILL_TYPE_SKILL,
    SKILL_TYPE_SKILLPACK,
    SKILL_TYPE_SWARM,
    detect_skill_type,
)
from jiuwenswarm.server.runtime.skill.skillpack import (
    SkillPackDefinition,
    SkillPackService,
    SkillPackStatus,
    SkillPackValidationError,
    compute_skillpack_status,
    container_members_root,
    container_pack_description,
    container_pack_members,
    find_container_member_dir,
    is_container_skillpack,
    is_skillpack,
    load_skillpack,
    member_backup_dir,
    project_skillpack,
    read_container_pack_body,
    referencing_skillpacks,
    unavailable_skillpacks,
)
from jiuwenswarm.server.runtime.marketplace.hub_client import (
    DEFAULT_HUB_BASE_URL,
    HttpHubTransport,
    HubNotFoundError,
)
from jiuwenswarm.server.runtime.marketplace.hub_models import HubArtifact
from jiuwenswarm.server.runtime.skill.skillpack_install import inventory_mutation, inventory_mutex
from jiuwenswarm.server.runtime.marketplace.hub_package_downloader import (
    HubPackageDownloader,
)


def _get_ssl_verify() -> bool:
    """延迟导入以规避循环依赖：ssl_config 所在的 tools 包 __init__ 会回引本模块。"""
    from jiuwenswarm.agents.harness.common.tools.ssl_config import get_ssl_verify

    return get_ssl_verify()

logger = logging.getLogger(__name__)

ERROR_SKILL_NOT_FOUND = "SKILL_NOT_FOUND"
ERROR_SKILL_DOWNLOAD_TOKEN_INVALID = "SKILL_DOWNLOAD_TOKEN_INVALID"
ERROR_SKILL_INVALID_PACKAGE = "SKILL_INVALID_PACKAGE"
ERROR_SKILL_INVALID_METADATA = "SKILL_INVALID_METADATA"
ERROR_SKILL_RESERVED_PATH = "SKILL_RESERVED_PATH"
ERROR_SKILL_IMPORT_OVERWRITE_REQUIRED = "SKILL_IMPORT_OVERWRITE_REQUIRED"
ERROR_SKILL_BUILTIN_READ_ONLY = "SKILL_BUILTIN_READ_ONLY"
ERROR_SKILL_ALREADY_EXISTS = "SKILL_ALREADY_EXISTS"
ERROR_SKILL_NAME_CONFLICT = "SKILL_NAME_CONFLICT"
ERROR_SKILL_IS_BUILTIN = "SKILL_IS_BUILTIN"
ERROR_SKILL_REMOVE_FAILED = "SKILL_REMOVE_FAILED"
BATCH_UNINSTALL_LIMIT = 50
# 开源未纳管技能统一写 origin=local，项目技能写 project。它们不是唯一安装身份。
_NAME_ONLY_BATCH_ORIGINS = frozenset({"local", "project"})


def _batch_lookup_origin(origin: str) -> str:
    """把共享占位来源当成未传 origin，批量卸载改按名称删除。"""
    if origin in _NAME_ONLY_BATCH_ORIGINS:
        return ""
    return origin
ERROR_SKILL_UNSAFE_PATH = "SKILL_UNSAFE_PATH"
ERROR_SKILL_FILE_TOO_LARGE = "SKILL_FILE_TOO_LARGE"
ERROR_SKILL_KNOWLEDGE_INPUT_CONFLICT = "SKILL_KNOWLEDGE_INPUT_CONFLICT"
ERROR_SKILL_PUBLISH_VERSION_CONFLICT = "SKILL_PUBLISH_VERSION_CONFLICT"
ERROR_SKILLHUB_INSTALL_FAILED = "SKILLHUB_INSTALL_FAILED"
ERROR_SKILLHUB_PUBLISH_FAILED = "SKILLHUB_PUBLISH_FAILED"
ERROR_SKILLHUB_DETAIL_NOT_FOUND = "SKILLHUB_DETAIL_NOT_FOUND"
ERROR_SKILLHUB_DETAIL_FAILED = "SKILLHUB_DETAIL_FAILED"
ERROR_SKILL_OPERATION_UNSUPPORTED = "SKILL_OPERATION_UNSUPPORTED"

_DETAIL_KEY_SKILLHUB_DETAIL_NOT_FOUND = "skills.swarmskillshub.errors.detailNotFound"
_DETAIL_KEY_SKILLHUB_DETAIL_FAILED = "skills.swarmskillshub.errors.detailFailed"
# 广场详情从产物回填 detail_desc 时的正文长度上限（字符）
_SKILLHUB_DETAIL_DESC_MAX_CHARS = 200 * 1024

# ZIP 解包配额（防 zip bomb）
SKILL_ZIP_MAX_UPLOAD_BYTES = 50 * 1024 * 1024
_SKILL_ZIP_MAX_TOTAL_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
_SKILL_ZIP_MAX_FILE_COUNT = 5000
_SKILL_ZIP_MAX_SINGLE_FILE_BYTES = 32 * 1024 * 1024
_SKILL_ZIP_MAX_PATH_DEPTH = 20


def format_size_mb(num_bytes: int) -> str:
    """Format byte counts for i18n detail_params (one decimal MB)."""
    return f"{max(0, int(num_bytes)) / (1024 * 1024):.1f}"


def _discard_uploaded_skill_zip(src: Path) -> None:
    """删除两阶段上传留下的临时 zip（仅限上传专属目录，best-effort）。"""
    from jiuwenswarm.server.runtime.skill.skills_multipart_http import (
        discard_skill_upload,
    )

    discard_skill_upload(str(src))


# ---------------------------------------------------------------------------
# 技能同步（Server / Client 分离部署）
# ---------------------------------------------------------------------------

ERROR_SKILL_SYNC_DISABLED = "SKILL_SYNC_DISABLED"
ERROR_SKILL_SYNC_UNAUTHORIZED = "SKILL_SYNC_UNAUTHORIZED"
ERROR_SKILL_SYNC_INVALID_PAYLOAD = "SKILL_SYNC_INVALID_PAYLOAD"
ERROR_SKILL_SYNC_CHECKSUM_MISMATCH = "SKILL_SYNC_CHECKSUM_MISMATCH"
ERROR_SKILL_SYNC_CHECKSUM_ALGO_MISMATCH = "SKILL_SYNC_CHECKSUM_ALGO_MISMATCH"
ERROR_SKILL_SYNC_EMPTY_PACKAGE = "SKILL_SYNC_EMPTY_PACKAGE"
ERROR_SKILL_SYNC_FILE_TOO_LARGE = "SKILL_SYNC_FILE_TOO_LARGE"
ERROR_SKILL_SYNC_PACKAGE_TOO_LARGE = "SKILL_SYNC_PACKAGE_TOO_LARGE"
ERROR_SKILL_SYNC_INSTALL_FAILED = "SKILL_SYNC_INSTALL_FAILED"
ERROR_SKILL_SYNC_PACKAGE_FAILED = "SKILL_SYNC_PACKAGE_FAILED"

# 归一化分类（原始来源串保留在 SkillDigest.source）
CATEGORY_BUILTIN = "builtin"
CATEGORY_LOCAL = "local"
CATEGORY_MARKETPLACE = "marketplace"
CATEGORY_ONLINE = "online"
CATEGORY_PROJECT = "project"
CATEGORY_UNKNOWN = "unknown"

# 在线源（安装链路写入 local_skills.source 的固定值）
_ONLINE_SYNC_SOURCES = frozenset({"skillnet", "clawhub", "teamskillshub"})

STATUS_SERVER_ONLY = "server_only"
STATUS_CLIENT_ONLY = "client_only"
STATUS_IN_SYNC = "in_sync"
STATUS_VERSION_MISMATCH = "version_mismatch"
STATUS_CONTENT_MISMATCH = "content_mismatch"

# 同步打包排除口径与 compute_content_checksum 一致（决策 6）
_SYNC_PACKAGE_EXCLUDED_DIRNAMES = frozenset({"__pycache__"})
_SYNC_PACKAGE_EXCLUDED_FILE_SUFFIXES = frozenset({".pyc"})

# package 批量配额（设计 5.3）
_SKILL_SYNC_MAX_SKILLS_PER_BATCH = 100
_SKILL_SYNC_MAX_BATCH_FILE_COUNT = 5000
_SKILL_SYNC_MAX_ZIP_BYTES = 50 * 1024 * 1024


def normalize_sync_category(source: str) -> str:
    """开放来源串归一化为同步分类枚举.

    marketplace 安装的 source 为仓库名（任意串）；skillnet / clawhub /
    teamskillshub 为在线源固定值；builtin / local / project 为本地语义，
    其余未知串归入 marketplace 之外保留为 unknown（不误归 marketplace）。
    """
    text = str(source or "").strip()
    if not text:
        return CATEGORY_UNKNOWN
    lowered = text.lower()
    if text == "builtin" or lowered.startswith("builtin:"):
        return CATEGORY_BUILTIN
    if text in {"local", "project"}:
        return CATEGORY_LOCAL if text == "local" else CATEGORY_PROJECT
    if text in _ONLINE_SYNC_SOURCES:
        return CATEGORY_ONLINE
    # 其余非保留串：来源为 marketplace 仓库名（如 "baoyu"）
    return CATEGORY_MARKETPLACE


def compare_version(a: str, b: str) -> int | None:
    """按 '.' 分段比较版本；任一段不可比较返回 None（降级人工决策）.

    段内为纯数字时按整数值（忽略前导零）；非纯数字段按字符串字典序；
    段数不等时短侧缺失段按 '0' 补齐。带预发布后缀（如 '1.0.0-rc1'）
    的段非纯数字，按字典序比较仍可返回方向；无法判定语义的复杂段
    返回 None。client SDK 需实现同一函数。
    """
    sa = str(a or "").strip()
    sb = str(b or "").strip()
    if not sa or not sb:
        return None
    parts_a = sa.split(".")
    parts_b = sb.split(".")
    length = max(len(parts_a), len(parts_b))
    parts_a += ["0"] * (length - len(parts_a))
    parts_b += ["0"] * (length - len(parts_b))
    for pa, pb in zip(parts_a, parts_b):
        result = _compare_version_segment(pa, pb)
        if result is None:
            return None
        if result != 0:
            return result
    return 0


def _compare_version_segment(pa: str, pb: str) -> int | None:
    """比较单个版本段：纯数字按整数值，否则按字典序；无法比较返回 None."""
    if pa == pb:
        return 0
    a_digit = pa.isdigit()
    b_digit = pb.isdigit()
    if a_digit and b_digit:
        ia, ib = int(pa), int(pb)
        return -1 if ia < ib else (1 if ia > ib else 0)
    if a_digit or b_digit:
        # 一侧数字一段非数字：含预发布后缀等复杂段，不自动决策
        return None
    if pa < pb:
        return -1
    if pa > pb:
        return 1
    return 0


def compare_sync_status(
    server: dict[str, Any], client: dict[str, Any]
) -> str:
    """diff 状态机：按 in_sync → version_mismatch → content_mismatch 判定."""
    server_checksum = str(server.get("content_checksum") or "")
    client_checksum = str(client.get("content_checksum") or "")
    if server_checksum and server_checksum == client_checksum:
        return STATUS_IN_SYNC
    server_version = str(server.get("version") or "")
    client_version = str(client.get("version") or "")
    if server_version and client_version and server_version != client_version:
        direction = compare_version(server_version, client_version)
        if direction is not None:
            return STATUS_VERSION_MISMATCH
    return STATUS_CONTENT_MISMATCH


class SkillNameConflictError(ValueError):
    """同名但不同来源的 Skill 安装冲突。"""


class SkillRpcError(Exception):
    """Skill RPC 稳定业务错误（带 code，供前端/网关透传）."""

    code: str
    message: str
    detail_key: str
    detail_params: dict[str, Any]

    def __init__(
        self,
        code: str,
        message: str,
        *,
        detail_key: str = "",
        detail_params: dict[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.message = message
        # 前端按 detail_key 走 i18n 渲染；message 保留完整文案做兜底。
        self.detail_key = detail_key
        self.detail_params = detail_params or {}
        super().__init__(message)


def _inventory_busy_result() -> dict[str, Any]:
    return {
        "success": False, "code": "SKILL_INVENTORY_BUSY",
        "detail_key": "skills.inventoryBusy",
        "detail": "技能目录正在被其他操作占用，请稍后重试。",
    }


# skills.toggle 在工作线程里等待这把锁。连续拨开关或与安装/卸载重叠时
# 排队完成，而不是 timeout=0 立刻失败。事件循环上的其他调用仍用 timeout=0。
_SKILL_TOGGLE_LOCK_TIMEOUT_SECONDS = 5.0
# skills.import_* / create_from_knowledge 在工作线程里等待这把锁，避免并发导入立刻撞锁失败。
_SKILL_IMPORT_LOCK_TIMEOUT_SECONDS = 5.0

# skills.rebuild 的静默改写可能超过 Gateway 的 600 秒非流式上限。任务状态写在
# 技能目录里。进程内集合只说明本进程还有任务；多 pod 共享 workspace 时，
# 别的进程靠任务文件里的 heartbeat_at 判断是否仍在跑，避免把别人的 running
# 改成失败。
_REBUILD_JOB_FILENAME = "rebuild-job.json"
_REBUILD_INTERRUPTED_DETAIL = "重建任务已中断，请重试。"
_REBUILD_HEARTBEAT_INTERVAL_SECONDS = 20.0
_REBUILD_STALE_AFTER_SECONDS = 90.0
_LIVE_REBUILD_IDS: set[str] = set()
_REBUILD_JOBS_BY_ID: dict[str, dict[str, Any]] = {}
_REBUILD_TASKS: dict[str, asyncio.Task[None]] = {}
_REBUILD_FILE_LOCK = threading.Lock()
_AGENT_DATA_WRITE_LOCK = threading.Lock()
_LOCAL_STATE_LOCKS_GUARD = threading.Lock()
_LOCAL_STATE_LOCKS: dict[str, threading.RLock] = {}


def _get_local_state_lock(state_file: Path) -> threading.RLock:
    """Return a per-state-file reentrant lock for in-process SkillManager state mutations."""
    key = str(state_file.resolve())
    with _LOCAL_STATE_LOCKS_GUARD:
        lock = _LOCAL_STATE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _LOCAL_STATE_LOCKS[key] = lock
        return lock


def note_rebuild_live(rebuild_id: str, live: bool) -> None:
    if live:
        _LIVE_REBUILD_IDS.add(rebuild_id)
    else:
        _LIVE_REBUILD_IDS.discard(rebuild_id)


def rebuild_is_live(rebuild_id: str) -> bool:
    return rebuild_id in _LIVE_REBUILD_IDS


def remember_rebuild_task(rebuild_id: str, task: asyncio.Task[None]) -> None:
    _REBUILD_TASKS[rebuild_id] = task


def pop_rebuild_task(rebuild_id: str) -> None:
    _REBUILD_TASKS.pop(rebuild_id, None)


async def wait_rebuild_task(rebuild_id: str) -> None:
    task = _REBUILD_TASKS.get(rebuild_id)
    if task is not None:
        await task


def get_rebuild_job(rebuild_id: str) -> dict[str, Any] | None:
    job = _REBUILD_JOBS_BY_ID.get(rebuild_id)
    return dict(job) if isinstance(job, dict) else None


def _rebuild_job_path(skill_dir: Path) -> Path:
    return skill_dir / ARCHIVE_DIRNAME / _REBUILD_JOB_FILENAME


def read_rebuild_job(skill_dir: Path) -> dict[str, Any] | None:
    path = _rebuild_job_path(skill_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def rebuild_heartbeat_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _store_rebuild_job(skill_dir: Path | None, job: dict[str, Any]) -> None:
    stored = dict(job)
    if skill_dir is not None:
        stored["skill_dir"] = str(skill_dir)
    rebuild_id = str(stored.get("rebuild_id") or "")
    if rebuild_id:
        _REBUILD_JOBS_BY_ID[rebuild_id] = stored
    if skill_dir is None:
        return
    path = _rebuild_job_path(skill_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(stored, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def write_rebuild_job(skill_dir: Path | None, job: dict[str, Any]) -> None:
    with _REBUILD_FILE_LOCK:
        _store_rebuild_job(skill_dir, job)


def _parse_rebuild_timestamp(raw: str) -> datetime | None:
    text = raw.strip()
    if not text:
        return None
    try:
        seen = datetime.fromisoformat(text)
    except ValueError:
        return None
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    return seen.astimezone(timezone.utc)


def rebuild_heartbeat_fresh(job: dict[str, Any]) -> bool:
    """心跳还在有效期内，说明持有任务的进程仍在刷新，不能当成中断。"""
    seen = _parse_rebuild_timestamp(str(job.get("heartbeat_at") or ""))
    if seen is None:
        return False
    age = (datetime.now(timezone.utc) - seen).total_seconds()
    return age <= _REBUILD_STALE_AFTER_SECONDS


def _latest_rebuild_job(job: dict[str, Any], skill_dir: Path | None) -> dict[str, Any]:
    rebuild_id = str(job.get("rebuild_id") or "")
    if skill_dir is not None and rebuild_id:
        disk = read_rebuild_job(skill_dir)
        if isinstance(disk, dict) and str(disk.get("rebuild_id") or "") == rebuild_id:
            return disk
    if rebuild_id:
        cached = _REBUILD_JOBS_BY_ID.get(rebuild_id)
        if isinstance(cached, dict):
            return cached
    return job


def rebuild_job_is_active(job: dict[str, Any], skill_dir: Path | None) -> bool:
    """本进程仍持有任务，或共享目录上的心跳还新鲜。"""
    if job.get("status") != "running":
        return False
    rebuild_id = str(job.get("rebuild_id") or "")
    if rebuild_id and rebuild_is_live(rebuild_id):
        return True
    latest = _latest_rebuild_job(job, skill_dir)
    return latest.get("status") == "running" and rebuild_heartbeat_fresh(latest)


def touch_rebuild_heartbeat(skill_dir: Path | None, rebuild_id: str) -> bool:
    """只在任务仍是 running 时刷新心跳，避免盖掉已经写完的 done/failed。"""
    with _REBUILD_FILE_LOCK:
        current: dict[str, Any] | None = None
        if skill_dir is not None:
            disk = read_rebuild_job(skill_dir)
            if isinstance(disk, dict):
                current = disk
        if current is None:
            cached = _REBUILD_JOBS_BY_ID.get(rebuild_id)
            if isinstance(cached, dict):
                current = cached
        if not isinstance(current, dict):
            return False
        if str(current.get("rebuild_id") or "") != rebuild_id:
            return False
        if current.get("status") != "running":
            return False
        updated = dict(current)
        updated["heartbeat_at"] = rebuild_heartbeat_now()
        _store_rebuild_job(skill_dir, updated)
        return True


async def pulse_rebuild_heartbeat(
    rebuild_id: str,
    skill_dir: Path | None,
    stop: asyncio.Event,
) -> None:
    """后台改写期间定期刷新心跳，让其他 pod 看到任务还活着。"""
    while True:
        try:
            await asyncio.wait_for(stop.wait(), _REBUILD_HEARTBEAT_INTERVAL_SECONDS)
            return
        except TimeoutError:
            if not touch_rebuild_heartbeat(skill_dir, rebuild_id):
                return


def lookup_rebuild_job(
    rebuild_id: str,
    skill_dir: Path | None,
) -> dict[str, Any] | None:
    if skill_dir is not None:
        job = read_rebuild_job(skill_dir)
        if isinstance(job, dict) and str(job.get("rebuild_id") or "") == rebuild_id:
            _REBUILD_JOBS_BY_ID[rebuild_id] = job
            return dict(job)
    cached = _REBUILD_JOBS_BY_ID.get(rebuild_id)
    if isinstance(cached, dict):
        return dict(cached)
    return None


def reconcile_stale_rebuild(
    job: dict[str, Any],
    skill_dir: Path | None,
) -> dict[str, Any]:
    """心跳过期且本进程没有任务时，把磁盘上的 running 改成失败。"""
    if job.get("status") != "running":
        return job
    if rebuild_job_is_active(job, skill_dir):
        return _latest_rebuild_job(job, skill_dir)
    latest = _latest_rebuild_job(job, skill_dir)
    failed = {
        **latest,
        "status": "failed",
        "success": False,
        "code": "SKILL_REBUILD_FAILED",
        "detail": _REBUILD_INTERRUPTED_DETAIL,
    }
    target = skill_dir
    raw = str(latest.get("skill_dir") or "")
    if target is None and raw:
        candidate = Path(raw)
        if candidate.is_dir():
            target = candidate
    write_rebuild_job(target, failed)
    return failed


def rebuild_job_payload(job: dict[str, Any]) -> dict[str, Any]:
    rebuild_id = str(job.get("rebuild_id") or "")
    status = str(job.get("status") or "failed")
    if status == "running":
        return {
            "success": True,
            "status": "running",
            "pending": True,
            "rebuild_id": rebuild_id,
        }
    if status == "done":
        return {
            "success": True,
            "status": "done",
            "pending": False,
            "rebuild_id": rebuild_id,
            "result": {"success": True},
        }
    return {
        "success": False,
        "status": "failed",
        "pending": False,
        "rebuild_id": rebuild_id,
        "code": str(job.get("code") or "SKILL_REBUILD_FAILED"),
        "detail": str(job.get("detail") or "技能重建失败。"),
    }


def take_active_rebuild(skill_dir: Path, name: str) -> dict[str, Any] | None:
    """同一技能已有活着的重建时返回原任务，避免再清一次 evolutions。"""
    existing = read_rebuild_job(skill_dir)
    if not isinstance(existing, dict) or existing.get("status") != "running":
        return None
    rebuild_id = str(existing.get("rebuild_id") or "")
    if rebuild_job_is_active(existing, skill_dir):
        return {
            "success": True,
            "pending": True,
            "status": "running",
            "rebuild_id": rebuild_id,
            "name": name,
        }
    reconcile_stale_rebuild(existing, skill_dir)
    return None


def _skillpack_validation_result(exc: SkillPackValidationError) -> dict[str, Any]:
    changed = exc.code == "SKILLPACK_PLAN_CHANGED"
    return {
        "success": False, "code": exc.code,
        "detail_key": "skillPackInstall.changed" if changed else "skillPackInstall.validationFailed",
        "detail": "安装计划已失效，请重新确认。" if changed else "技能包校验失败，请重新下载并检查成员状态。",
    }

_SKILLNET_DOWNLOAD_TIMEOUT: int = int(os.environ.get("SKILLNET_DOWNLOAD_TIMEOUT", "60"))
_SKILLNET_MAX_RETRIES: int = int(os.environ.get("SKILLNET_MAX_RETRIES", "3"))
# SkillNet 异步安装 job 必须跨 SkillManager 实例共享：skills.* 无状态 RPC 在
# AgentManager 缓存未命中时会临时 new JiuWenSwarm()，install 与 install_status
# 可能落到不同实例；若 job 仅存实例内存会误报「安装会话已过期」。
_SKILLNET_INSTALL_JOBS: dict[str, dict[str, Any]] = {}
_FREE_SEARCH_PROXY_URL_ENV = "FREE_SEARCH_PROXY_URL"
_FREE_SEARCH_SSL_VERIFY_ENV = "FREE_SEARCH_SSL_VERIFY"
_SKILLNET_PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)
_SKILLNET_NO_PROXY_ENV_KEYS = ("NO_PROXY", "no_proxy")
_FREE_SEARCH_DEFAULT_NO_PROXY = "127.0.0.1,.huawei.com,localhost,local,.local,10.155.97.247,.myhuaweicloud.com"

# Team Skills Hub（仅 TEAM_SKILLS_HUB_* 环境变量）
_TEAM_SKILLS_HUB_MARKET_TIMEOUT: float = float(os.environ.get("TEAM_SKILLS_HUB_TIMEOUT", "60"))
_TEAM_SKILLS_HUB_BASE_URL_DEFAULT = DEFAULT_HUB_BASE_URL
_TEAM_SKILLS_HUB_DEFAULT_ALLOWED_DOWNLOAD_HOSTS: tuple[str, ...] = (
    "openjiuwen-market.obs.*.myhuaweicloud.com",
    "openjiuwen-market-test.obs.*.myhuaweicloud.com",
    "127.0.0.1",
    "localhost",
)
_IMPORT_LOCAL_REMOTE_TIMEOUT: float = float(os.environ.get("IMPORT_LOCAL_REMOTE_TIMEOUT", "60"))
_IMPORT_LOCAL_DEFAULT_ALLOWED_DOWNLOAD_HOSTS: tuple[str, ...] = ("*.obs.*.myhuaweicloud.com",)
# 本地导入源的基础黑名单追加入口（逗号分隔绝对路径，只收紧不放宽）。
_IMPORT_LOCAL_FORBIDDEN_DIRS_ENV = "IMPORT_LOCAL_FORBIDDEN_DIRS"
# 本地导入结构校验：SKILL.md 开头（仅允许前置空行）必须是 --- frontmatter。
_SKILL_FRONTMATTER_RE = re.compile(r"^(?:\s*\n)*---\s*\n(.*?)\n---\s*\n?(.*)", re.DOTALL)


class SkillFrontmatterError(ValueError):
    """SKILL.md frontmatter 解析失败的结构化错误（#8130）。

    ``reason`` 供入口层映射独立 i18n detail_key，避免中文原文经
    ``skills.errors.invalidMetadata`` 的 {{error}} 插值泄漏到英文界面；
    message 保留原中文文案用于日志与兜底。继承 ValueError，既有
    ``except ValueError`` 调用方兼容。
    """

    def __init__(self, reason: str, message: str) -> None:
        self.reason = reason
        super().__init__(message)


# frontmatter 解析失败 reason → 前端独立本地化 key（zh/en 文案见 locales）。
_FRONTMATTER_ERROR_DETAIL_KEYS = {
    "missing_header": "skills.errors.frontmatterMissingHeader",
    "invalid_yaml": "skills.errors.frontmatterInvalidYaml",
    "not_object": "skills.errors.frontmatterNotObject",
}


def parse_skill_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """SKILL.md frontmatter 的解析实现与公开入口（跨模块复用）。

    开头必须是 ``---`` frontmatter（仅允许前置空行），YAML 解析为 dict；
    SkillManager 内的同名静态方法委托本函数，语义一致。
    """
    match = _SKILL_FRONTMATTER_RE.match(text)
    if not match:
        raise SkillFrontmatterError("missing_header", "SKILL.md 开头必须是 --- frontmatter（仅允许前置空行）")
    try:
        metadata = yaml.safe_load(match.group(1))
    except (yaml.YAMLError, RecursionError) as exc:
        raise SkillFrontmatterError("invalid_yaml", "SKILL.md frontmatter YAML 无效") from exc
    if not isinstance(metadata, dict):
        raise SkillFrontmatterError("not_object", "SKILL.md frontmatter 必须是 YAML 对象")
    return metadata, match.group(2).strip()
_ONLINE_SEARCH_RRF_K = 60
_ONLINE_SEARCH_SOURCE_ORDER = {"skillnet": 0, "teamskillshub": 1, "clawhub": 2}
_ONLINE_SEARCH_SOURCE_TIMEOUT = 30.0
_TEAM_SKILL_PLUGIN_TYPES = {"swarmskill", "swarm-skill", "teamskills", "team-skill"}
_SINGLE_SKILL_PLUGIN_TYPES = {"skill", "skillpack"}

_SKILL_DISPLAY_FILENAME = "skill_display.md"
_BUILTIN_CATALOG_NAME = "workswarm-builtin"
_BUILTIN_CATALOG_CAPABILITIES = ("references", "capabilities")
# 个人版 UI 白名单：扁平内置技能 + 迁移后的 workswarm-builtin 目录技能。
_BUILTIN_SKILL_UI_WHITELIST = frozenset(
    {
        "advanced-daily-report",
        "gitcode-api",
        "financial-document-parser",
        "skill-gen-4-enterprise-doc",
        "skill-creator",
        "swarmskill-creator",
        "workswarm-builtin",
    }
)
# 企业场景内置技能范围（个人版 UI 白名单不变）：对应 builtin_skills_catalog 第 1/2/3 类。
# 企业版启动时按这份名单自动安装内置技能；设置了下方的跳过开关后不再安装，
# 名单只用于启动清理时保留对应的 builtin 记录。
_ENTERPRISE_CREATOR_BUILTIN_SKILLS = frozenset(
    {
        "skill-creator",
        "skill-creator-normal",
        "swarmskill-creator",
        "skill-omni-creation",
        "skill-gen-4-enterprise-doc",
        "agent-creator",
        "agent-group-creator",
        "plugin-creator",
    }
)
_ENTERPRISE_OFFICE_BUILTIN_SKILLS = frozenset(
    {
        "docx-pro",
        "xlsx",
        "pptx-generator",
        "ppt-creation",
        "pdf-extraction",
        "local-doc-ocr",
        "financial-document-parser",
    }
)
_ENTERPRISE_KNOWLEDGE_BUILTIN_SKILLS = frozenset(
    {
        "openJiuwen-DeepSearch",
        "llm-wiki",
        "cross-channel-history-retrieval",
        "advanced-daily-report",
        "dynamic-memory-cli",
    }
)
_ENTERPRISE_BUILTIN_AUTO_INSTALL = (
    _ENTERPRISE_CREATOR_BUILTIN_SKILLS
    | _ENTERPRISE_OFFICE_BUILTIN_SKILLS
    | _ENTERPRISE_KNOWLEDGE_BUILTIN_SKILLS
)
# 企业版启动时是否跳过自动安装内置技能：不设置（默认）照旧安装，取肯定值才跳过。
_ENTERPRISE_SKIP_BUILTIN_AUTO_INSTALL_ENV = "JIUWENSWARM_SKIP_BUILTIN_SKILLS_AUTO_INSTALL"
_SKILL_DISPLAY_KEYS = (
    "display_name_zh",
    "description_zh",
    "display_name_en",
    "description_en",
)

# 自研内置技能名单（内置技能目录下 _proprietary_skills.json）。名单内的内置技能标记
# proprietary=true（自研），名单外的内置技能一律视为三方下载——不配置即默认三方。
_PROPRIETARY_SKILLS_FILENAME = "_proprietary_skills.json"
_PROPRIETARY_NAMES_CACHE: frozenset[str] | None = None
 
 
def _load_proprietary_builtin_names() -> frozenset[str]:
    """加载自研内置技能名单，进程级缓存；文件缺失/损坏时返回空集合（默认三方）."""
    global _PROPRIETARY_NAMES_CACHE
    if _PROPRIETARY_NAMES_CACHE is not None:
        return _PROPRIETARY_NAMES_CACHE
    try:
        data = json.loads(
            (get_builtin_skills_dir() / _PROPRIETARY_SKILLS_FILENAME).read_text(encoding="utf-8")
        )
        names = data.get("proprietary") if isinstance(data, dict) else None
        if isinstance(names, list):
            _PROPRIETARY_NAMES_CACHE = frozenset(str(n).strip() for n in names if str(n).strip())
        else:
            _PROPRIETARY_NAMES_CACHE = frozenset()
    except Exception:
        logger.debug("加载自研内置技能名单失败，按默认三方处理", exc_info=True)
        _PROPRIETARY_NAMES_CACHE = frozenset()
    return _PROPRIETARY_NAMES_CACHE


def _maybe_disable_insecure_warning() -> None:
    """关闭证书校验时同步静默 urllib3 的 InsecureRequestWarning。

    历史实现为模块导入即全局 disable_warnings，导致即便开启证书校验也仍静默
    警告；改为按开关条件触发，开启校验时保留警告输出。
    """
    if not _get_ssl_verify():
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


class _ImportLocalTLSAdapter(HTTPAdapter):
    """仅在 ssl_verify=false 时挂载，跳过证书/主机名校验。

    开启证书校验（get_ssl_verify() 为 True）时不应 mount 本 Adapter，
    而是走 requests 默认校验逻辑——调用方负责条件判断。
    """

    def init_poolmanager(self, *args, **kwargs):
        ctx = create_urllib3_context(ssl_version=ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        kwargs["ssl_context"] = ctx
        return super().init_poolmanager(*args, **kwargs)


# ---------------------------------------------------------------------------
# 默认路径
# ---------------------------------------------------------------------------
_EVOLUTION_FILENAME = "evolutions.json"


def _has_effective_evolutions(skill_dir: Path | None) -> bool:
    """是否存在可展示/可应用的有效经验（文件存在且 entries 非空）."""
    if skill_dir is None or not _is_dir_long(skill_dir):
        return False
    evo_path = skill_dir / _EVOLUTION_FILENAME
    if not _is_file_long(evo_path):
        return False
    try:
        raw = json.loads(_read_text_long(evo_path))
    except Exception:
        return False
    if not isinstance(raw, dict):
        return False
    entries = raw.get("entries")
    return isinstance(entries, list) and len(entries) > 0


def _clear_evolutions_file(skill_dir: Path | None) -> None:
    """删除目录下的 evolutions.json（rebuild 消耗经验后隐藏经验入口）."""
    if skill_dir is None or not _is_dir_long(skill_dir):
        return
    evo_path = skill_dir / _EVOLUTION_FILENAME
    if _is_file_long(evo_path):
        try:
            _unlink_long(evo_path)
        except OSError:
            logger.warning("删除 evolutions.json 失败: path=%s", evo_path)


def _get_agent_root_dir() -> "Path":
    return get_agent_root_dir()


def _get_marketplace_dir() -> "Path":
    return get_agent_skills_dir() / "_marketplace"


def _get_state_file() -> "Path":
    return get_state_file()


def _knowledge_skill_language() -> str:
    """Return ``"en"`` or ``"zh"`` for Skill display, Knowledge-to-Skill prompts and errors.

    Uses the same preferred_language resolution as chat tools; failures → ``en``.
    """
    try:
        from jiuwenswarm.enterprise.config.preferred_language import (
            resolve_preferred_language,
        )

        return resolve_preferred_language()
    except Exception:  # noqa: BLE001 - language lookup must never break the flow
        return "en"


_KNOWLEDGE_SKILL_MISSING_SKILL_MD = {
    "zh": "未在输出目录找到有效 Skill（缺少 SKILL.md）",
    "en": "No valid Skill was found in the output directory (SKILL.md is missing)",
}


class SkillNetEmptyDownloadError(Exception):
    """skillnet-ai ``download()`` returned None; 前端用 detail_key 做多语言。"""

    def __init__(self, *, github_context: str = "") -> None:
        self.github_context = (github_context or "").strip()
        self.detail_key = "skills.skillNet.errors.emptyDownloadResult"
        hint = f"\n{self.github_context[:800]}" if self.github_context else ""
        self.detail_params = {"hint": hint}
        super().__init__(self.github_context or "empty download path")


class SkillNetInstallError(Exception):
    """安装失败，携带 i18n detail_key 供前端本地化。"""

    def __init__(
        self,
        detail_key: str,
        *,
        detail: str = "",
        detail_params: dict[str, Any] | None = None,
    ) -> None:
        self.detail_key = detail_key
        self.detail = (detail or "").strip()
        self.detail_params = detail_params or {}
        super().__init__(self.detail or detail_key)


def _map_github_api_error(exc: Exception) -> SkillNetInstallError:
    """将 GitHubAPIError 按状态码映射为可本地化的 detail_key，原始报错留在 detail。"""
    status = getattr(exc, "status_code", None)
    raw = str(exc).strip()
    if status == 404:
        return SkillNetInstallError("skills.skillNet.errors.githubNotFound", detail=raw)
    if status == 403:
        return SkillNetInstallError("skills.skillNet.errors.githubRateLimited", detail=raw)
    if status == 401:
        return SkillNetInstallError("skills.skillNet.errors.githubUnauthorized", detail=raw)
    if status in (0, None):
        return SkillNetInstallError("skills.skillNet.errors.githubNetwork", detail=raw)
    message = getattr(exc, "message", "") or raw
    return SkillNetInstallError(
        "skills.skillNet.errors.githubApiError",
        detail=raw,
        detail_params={"status": str(status), "message": message},
    )


def _is_valid_http_mirror_url(url: str) -> bool:
    """Return True if url is a plausible http(s) mirror base (for SkillDownloader)."""
    s = url.strip()
    if not s or len(s) > 2048:
        return False
    parsed = urlparse(s)
    if parsed.scheme not in ("http", "https"):
        return False
    if not parsed.netloc:
        return False
    return True


def _env_bool(name: str, default: bool = True) -> bool:
    raw = str(os.environ.get(name, "") or "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on", "enabled"}


def _get_free_search_proxy_url() -> str:
    return str(os.environ.get(_FREE_SEARCH_PROXY_URL_ENV, "") or "").strip()


def _free_search_ssl_verify() -> bool:
    return _env_bool(_FREE_SEARCH_SSL_VERIFY_ENV, default=False)


def _disable_insecure_request_warning() -> None:
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


def _skillnet_proxy_mapping() -> dict[str, str]:
    proxy_url = _get_free_search_proxy_url()
    if not proxy_url:
        return {}
    return {"http": proxy_url, "https": proxy_url}


def _configure_skillnet_requests_session(session: Any) -> None:
    proxies = _skillnet_proxy_mapping()
    if proxies:
        session.proxies.update(proxies)
    verify = _free_search_ssl_verify()
    session.verify = verify
    if verify is False:
        _disable_insecure_request_warning()


@contextmanager
def _skillnet_network_context():
    """Expose the configured proxy to third-party SkillNet clients during one call."""
    proxy_url = _get_free_search_proxy_url()
    env_keys = (*_SKILLNET_PROXY_ENV_KEYS, *_SKILLNET_NO_PROXY_ENV_KEYS)
    previous = {key: os.environ.get(key) for key in env_keys}
    try:
        if proxy_url:
            for key in _SKILLNET_PROXY_ENV_KEYS:
                os.environ[key] = proxy_url
            if not os.environ.get("NO_PROXY") and not os.environ.get("no_proxy"):
                for key in _SKILLNET_NO_PROXY_ENV_KEYS:
                    os.environ[key] = _FREE_SEARCH_DEFAULT_NO_PROXY
        if _free_search_ssl_verify() is False:
            _disable_insecure_request_warning()
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _safe_path_name(value: Any, label: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        raise ValueError(f"invalid {label} name")
    path_value = Path(raw)
    invalid_name_checks = (
        raw in (".", ".."),
        "/" in raw,
        "\\" in raw,
        path_value.is_absolute(),
        PureWindowsPath(raw).is_absolute(),
    )
    if any(invalid_name_checks):
        raise ValueError(f"invalid {label} name: {raw}")
    return raw


# A skill name is also its directory name inside the single global library, so a
# name that could never be such a directory can never match a real skill. These
# are the characters no filesystem this runtime targets accepts in a name:
# Windows rejects them outright, and ``:`` additionally spells a drive or an NTFS
# alternate data stream.
_INVALID_SKILL_NAME_CHARS = frozenset('<>:"|?*')

# Windows device names, reserved whatever the extension is.
_RESERVED_SKILL_NAME_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{index}" for index in range(1, 10)}
    | {f"LPT{index}" for index in range(1, 10)}
)

# Generous upper bound: real names are dashes-and-words slugs, while most
# filesystems stop accepting a single component well before this.
_MAX_SKILL_NAME_LENGTH = 128


def _validate_skill_name(name: str) -> str:
    """Validate one skill name before it is persisted into visibility metadata.

    Visibility names are compared against library directory names and are never
    joined onto a path, so an odd name is not a traversal today. It would still
    be written to disk forever, and a later reader that does resolve it as a
    directory would inherit the problem; reject it at the door instead.

    The rule stays deliberately permissive — letters of any script, digits,
    dots, dashes, underscores and spaces all pass, because a skill name is
    simply the name of its library directory — so that a legitimately named
    skill is never silently dropped.

    Args:
        name: Stripped, non-empty candidate name.

    Returns:
        The accepted name.

    Raises:
        ValueError: The name is not usable as a skill name.
    """
    safe = _safe_path_name(name, "skill")
    if len(safe) > _MAX_SKILL_NAME_LENGTH:
        raise ValueError(f"invalid skill name: longer than {_MAX_SKILL_NAME_LENGTH} characters")
    # "..." and friends: relative-path lookalikes that no installer produces.
    if set(safe) <= {"."}:
        raise ValueError(f"invalid skill name: {safe}")
    # A leading dot marks sidecar state (the ".<name>.lock" files the visibility
    # writer creates, ".git", ...), not a skill a user meant to authorize.
    if safe.startswith("."):
        raise ValueError(f"invalid skill name: {safe}")
    # Windows silently drops a trailing dot from a filename, so such a name
    # could never round-trip to the directory it claims to address.
    if safe.endswith("."):
        raise ValueError(f"invalid skill name: {safe}")
    if _INVALID_SKILL_NAME_CHARS.intersection(safe):
        raise ValueError(f"invalid skill name: {safe}")
    # Control characters only. A plain space is legal: a skill name is whatever
    # its library directory is called, and directories may contain spaces.
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in safe):
        raise ValueError("invalid skill name: contains a control character")
    if safe.split(".", 1)[0].upper() in _RESERVED_SKILL_NAME_STEMS:
        raise ValueError(f"invalid skill name: {safe}")
    return safe


def _coerce_skill_name_list(raw: Any, field_label: str) -> list[str]:
    """Normalize an RPC-supplied skill-name list.

    Accepts a list/tuple/set of names or a single name, drops blanks,
    non-string entries and names :func:`_validate_skill_name` rejects, and
    preserves nothing else: the visibility writer sorts and de-duplicates what
    it receives. A rejected name is logged and skipped rather than raised, so
    one bad entry never aborts an otherwise valid authorization change.

    Args:
        raw: Raw ``allow`` / ``deny`` value from the request params.
        field_label: Parameter name reported in the rejection warning.

    Returns:
        Cleaned list of skill names; empty when nothing usable was supplied.
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        candidates: list[Any] = [raw]
    elif isinstance(raw, (list, tuple, set)):
        candidates = list(raw)
    else:
        return []
    names: list[str] = []
    for item in candidates:
        if not isinstance(item, str):
            continue
        name = item.strip()
        if not name:
            continue
        try:
            names.append(_validate_skill_name(name))
        except ValueError as exc:
            _log_rejected_name(f"skills.visibility.{field_label}", "skill", item, exc)
    return names


def _compose_workspace_skill_visibility(
    member_path: Path | None,
    member_id: str,
    team_path: Path | None,
    team_id: str,
) -> tuple[set[str], set[str]]:
    """Compose the effective skill allow / deny sets of one team workspace.

    The composition rule is owned by openJiuWen's team skill layer:
    ``enabled = member.allow UNION team.allow`` and
    ``disabled = member.deny UNION team.deny UNION globally disabled skills``.

    An empty enabled set means "inherit the whole library", never "deny
    everything" — substituting the full name set would freeze the view against
    Skills installed later.

    Args:
        member_path: Member ``skills-visibility.json`` path; None when the
            request addresses a team document only.
        member_id: Member name recorded as the document id.
        team_path: Team ``skills-visibility.json`` path, or None.
        team_id: Team name recorded as the team document id.

    Returns:
        Tuple of (enabled skill names, disabled skill names).
    """
    from openjiuwen.agent_teams.skill.visibility import (
        SCOPE_MEMBER,
        SCOPE_TEAM,
        SkillVisibility,
        compose_skill_visibility,
        read_skill_visibility,
    )

    from jiuwenswarm.server.runtime.skill.skilldev.state_utils import load_execution_disabled_skills

    if member_path is None:
        member = SkillVisibility(scope=SCOPE_MEMBER, id=member_id)
    else:
        member = read_skill_visibility(member_path, scope=SCOPE_MEMBER, entity_id=member_id)
    team = None
    if team_path is not None:
        team = read_skill_visibility(team_path, scope=SCOPE_TEAM, entity_id=team_id)
    return compose_skill_visibility(member, team, load_execution_disabled_skills())


def _safe_child_path(base: Path, name: Any, label: str) -> Path:
    safe_name = _safe_path_name(name, label)
    base_resolved = base.resolve()
    candidate = (base / safe_name).resolve()
    try:
        candidate.relative_to(base_resolved)
    except ValueError as exc:
        raise ValueError(f"invalid {label} path: {safe_name}") from exc
    return candidate


def _log_rejected_name(operation: str, label: str, value: Any, exc: ValueError) -> None:
    logger.warning(
        "rejected invalid %s name: operation=%s value=%r error=%s",
        label,
        operation,
        value,
        exc,
    )


def _long_path(path: Path | str) -> Path:
    r"""返回 Windows 长路径（\\?\ 前缀）形式，绕过 MAX_PATH(260) 限制。

    非 Windows 原样返回；Windows 给绝对路径加 ``\\?\`` 前缀（NTFS 支持）。
    路径须为绝对路径（调用方保证），且分隔符统一为 ``\\``。
    """
    p = str(path)
    if os.name != "nt" or p.startswith("\\\\?\\"):
        return Path(p)
    # 路径组装走 os.path.join（G.FIO.05）：拆盘符后以相对片段合成。片段必须
    # lstrip 前导分隔符——join 遇根组件（\dir）或盘符组件（D:）都会重置丢弃
    # 设备前缀（实测 ntpath.join(r"\\?\", "D:") == "D:"）。
    drive, tail = os.path.splitdrive(p.replace("/", "\\"))
    if drive.startswith("\\\\"):
        # UNC（\\server\share）须转成 \\?\UNC\server\share 设备命名空间形式；
        # 走盘符分支会拼出非法的 \\?\\\server\share，兜底在网络共享上失效。
        return Path(os.path.join("\\\\?\\UNC\\", drive.lstrip("\\"), tail.lstrip("\\")))
    # 盘符分支的设备盘符（\\?\D:）没有库函数可合成：join/pathlib 对带盘符组件
    # 一律重置丢弃前缀，这里只能把 splitdrive 拆出的盘符原子接到固定设备锚上
    # （命名空间转换而非路径拼接）。锚必须以分隔符收尾：无根的裸设备盘符
    # （\\?\D:）会被 join 当作盘符相对语义而省略分隔符，拼出 \\?\D:deep\x。
    return Path(os.path.join("".join(("\\\\?\\", drive, "\\")), tail.lstrip("\\")))


def _parse_team_skills_force_flag(value: Any) -> bool:
    """Parse the TeamSkills init force flag without truthiness coercion."""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1"}:
            return True
        if normalized in {"false", "0", ""}:
            return False
    raise ValueError("force must be a boolean")


def _exists_long(p: Path) -> bool:
    r"""存在性探测，Windows 上用长路径形式规避超长路径的 exists() 假阴性。

    Path.exists() 内部走普通 Win32 调用，路径超 MAX_PATH(260) 时恒返回
    False。安装链路的守卫（已安装判断、残留清理、错误清理）必须与
    _copytree_long/_safe_rmtree 的长路径兜底同一套语义：探测、清理、拷贝
    对"目标是否存在"的判定一致，否则会出现"探测说不存在、拷贝却报目标
    已存在"的自相矛盾，force 覆盖安装也无法完成。
    """
    if os.name != "nt":
        return p.exists()
    return _long_path(p).exists()


def _is_dir_long(p: Path) -> bool:
    r"""目录判定，与 _exists_long 同理走长路径形式。

    x.exists() and x.is_dir() 这类复合守卫若只改一半（exists 长路径化、
    is_dir 仍是普通调用），超长路径下 is_dir() 假阴性 False 仍会让守卫
    失效——清理、已安装判定照旧漏判，与长路径兜底语义不一致。
    """
    if os.name != "nt":
        return p.is_dir()
    return _long_path(p).is_dir()


def _is_file_long(p: Path) -> bool:
    r"""文件判定，与 _is_dir_long 同理走长路径形式。

    覆盖/保存前的备份判定若仍是普通调用，超长路径下 is_file() 假阴性
    会跳过备份而写入照常成功，旧内容在无备份的情况下被覆盖。
    """
    if os.name != "nt":
        return p.is_file()
    return _long_path(p).is_file()


def _mkdir_long(p: Path) -> None:
    r"""mkdir，超长路径用 \\?\ 兜底（仅 Windows）。

    技能包目录层级深 + 文件名长时，普通路径可能超过 MAX_PATH(260)，
    mkdir/write 直接报 FileNotFoundError；失败时加 \\?\ 前缀重试。
    """
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError:
        if os.name != "nt":
            raise
        _long_path(p).mkdir(parents=True, exist_ok=True)


def _write_bytes_long(p: Path, data: bytes) -> None:
    r"""write_bytes，超长路径用 \\?\ 兜底（仅 Windows）。"""
    try:
        p.write_bytes(data)
    except OSError:
        if os.name != "nt":
            raise
        _long_path(p).write_bytes(data)


def _write_text_long(p: Path, text: str, encoding: str = "utf-8") -> None:
    r"""write_text，超长路径用 \\?\ 兜底（仅 Windows）。

    与 _mkdir_long 同操作混用时必须成对长路径化：建目录成功、写盘仍走
    普通调用，超长路径下会留下"深层空目录 + 写入失败"的半成品。
    """
    try:
        p.write_text(text, encoding=encoding)
    except OSError:
        if os.name != "nt":
            raise
        _long_path(p).write_text(text, encoding=encoding)


def _read_text_long(p: Path, encoding: str = "utf-8") -> str:
    r"""read_text，超长路径用 \\?\ 兜底（仅 Windows）。

    覆盖前的备份读取与写入须同一套长路径语义：写入长路径化而备份读取
    仍是普通调用，超长路径下读失败 → 备份丢失而覆盖照常进行。
    """
    try:
        return p.read_text(encoding=encoding)
    except OSError:
        if os.name != "nt":
            raise
        return _long_path(p).read_text(encoding=encoding)


def _unlink_long(p: Path) -> None:
    r"""unlink，超长路径用 \\?\ 兜底（仅 Windows）。"""
    try:
        p.unlink()
    except OSError:
        if os.name != "nt":
            raise
        _long_path(p).unlink()


def _is_max_path_failure(exc: BaseException) -> bool:
    r"""判定异常是否为路径过长类失败（WinError 3/206，仅 Windows）。

    超长失败的形态随 API 层不同：底层 makedirs 报结构化 winerror(3/206)，
    部分封装只保留 "[WinError N]" 文本前缀，两类都要认。文本形态按
    "[WinError N]" 整段匹配，避免裸子串把 WinError 32/39、2067 等以
    3/206 为前缀的其他错误码误判成路径过长。
    """
    if getattr(exc, "winerror", None) in (3, 206):
        return True
    return re.search(r"\[WinError (?:3|206)\]", str(exc)) is not None


def _copytree_long(src: Path, dst: Path, **kwargs: Any) -> None:
    r"""copytree，超长路径用 \\?\ 兜底（仅 Windows）。

    解压成功不等于安装成功：解压到 staging 后，安装链路还要 copytree 到
    skills 目录，普通路径在 >260 时同样抛 WinError 3/206。先按原参数尝试
    （保留 ignore/symlinks 等全部语义），失败且为 Windows 时两侧加 \\?\ 前缀
    重试——copytree 内部 join 会保留前缀，遍历与元数据复制均可用。首次尝试
    可能已部分拷贝，重试需 dirs_exist_ok 覆盖续拷。
    """
    dirs_exist_ok = kwargs.pop("dirs_exist_ok", False)
    existed = _long_path(dst).exists() if os.name == "nt" else False
    try:
        shutil.copytree(src, dst, dirs_exist_ok=dirs_exist_ok, **kwargs)
        return
    except OSError as exc:
        if os.name != "nt":
            raise
        if isinstance(exc, FileExistsError):
            # 目标目录本就存在：保持 copytree 报错语义。若兜底带 dirs_exist_ok
            # 续拷，会把新包静默合并进残留旧目录（已删文件残留、新旧混合态）。
            raise
        if not dirs_exist_ok and existed and _is_max_path_failure(exc):
            # 目标已存在且超长时，首轮 copytree 探不到存在性，第一步 makedirs
            # 抛 WinError 3/206（#6130 的两种错误码）而非 FileExistsError，
            # 上面的 isinstance 守卫探不到。仅对这两个路径类错误码还原拒绝
            # 语义；源缺失（WinError 2）、权限不足等其余 OSError 原样上抛，
            # 避免被误包装成"目标已存在"。
            raise FileExistsError(
                errno.EEXIST, "Destination already exists", str(dst)
            ) from exc
        # 兜底重试：两侧加 \?\ 前缀续拷（首轮可能已部分拷贝）。在 except 内
        # 执行，重试自身的异常会自动链到首轮异常，半拷贝上下文不丢失。
        shutil.copytree(
            str(_long_path(src)),
            str(_long_path(dst)),
            dirs_exist_ok=True,
            **kwargs,
        )


def _safe_rmtree(path: Path) -> bool:
    """安全地删除目录树，处理 Windows 上的 git 文件锁定问题."""
    if not path.exists():
        # Windows 上顶层路径本身超过 MAX_PATH(260) 时 exists() 同样返回 False，
        # 不能据此当作"目录已不存在"报成功。用长路径形式复查，仍在则继续走
        # 下方 rmtree 流程：普通路径删除失败后由 \\?\ 前缀兜底接管。
        if os.name != "nt":
            return True
        try:
            if not _long_path(path).exists():
                return True
        except OSError:
            return True

    max_retries = 3
    retry_delay = 0.2

    for attempt in range(max_retries):
        try:
            shutil.rmtree(path)
            return True
        except OSError as exc:
            # Windows MAX_PATH(260) 兜底：超长路径用 \\?\ 前缀重试。
            if os.name == "nt":
                try:
                    shutil.rmtree(_long_path(path))
                    return True
                except OSError:
                    pass

            logger.debug("删除目录失败（尝试 %d/%d）: %s", attempt + 1, max_retries, exc)

            # 最后一次尝试失败，直接返回 False
            if attempt == max_retries - 1:
                logger.warning("删除目录失败（已重试 %d 次）: %s", max_retries, path)
                return False

            # 检查是否是 Windows 上的权限问题
            # 尝试修改文件权限
            if os.name == "nt":
                try:
                    # 尝试递归修改权限；顶层超 MAX_PATH 时普通路径 walk 不到任何
                    # 内容，用长路径形式遍历（正常路径加前缀后 API 同样可用）
                    for root, dirs, files in os.walk(_long_path(path)):
                        for name in files + dirs:
                            filepath = Path(root) / name
                            try:
                                # 移除只读属性
                                if os.name == "nt":
                                    os.chmod(filepath, stat.S_IWRITE)
                                elif os.name == "posix":
                                    os.chmod(filepath, 0o777)
                                # 对目录，尝试删除其中的文件
                                if filepath.is_dir():
                                    try:
                                        shutil.rmtree(filepath)
                                    except OSError:
                                        pass  # 忽略子目录删除失败，外层会重试
                                elif filepath.is_file():
                                    try:
                                        os.unlink(filepath)
                                    except PermissionError:
                                        pass  # 忽略文件删除失败
                                # 小延迟
                                time.sleep(0.01)
                            except OSError:
                                pass  # 忽略权限修改失败
                except Exception:
                    pass  # 忽略其他异常

            # 等待后重试
            time.sleep(retry_delay)
            retry_delay *= 2

    return False


def _handle_copy_error(
    exc: BaseException,
    dest: Path,
    logger_prefix: str,
    src: Path | None = None,
    *,
    cleanup_dest: bool = True,
) -> dict[str, Any]:
    """处理文件/目录复制失败的统一错误处理函数.
    
    Args:
        exc: 捕获到的 OSError 异常（包括 shutil.Error）
        dest: 目标路径
        logger_prefix: 日志前缀（用于区分不同操作）
        src: 源路径（可选，用于日志记录）
        cleanup_dest: 是否清理目标目录。新建半成品可清；覆盖已有 Skill 时必须为 False。
    
    Returns:
        错误响应字典
    """
    # 记录错误日志
    if src:
        logger.error("[SkillManager] %s copy failed: src=%s dest=%s error=%s", logger_prefix, src, dest, exc)
    else:
        logger.error("[SkillManager] %s copy failed: dest=%s error=%s", logger_prefix, dest, exc)
    
    # 仅清理新建过程中的半成品；绝不能删除已有 Skill
    if cleanup_dest and _exists_long(dest):
        _safe_rmtree(dest)
    
    # 获取错误消息字符串（支持普通 OSError 和 shutil.Error）
    error_msg = str(exc)    
    # 检查是否是路径太长错误 (WinError 206)
    if "WinError 206" in error_msg or "206" in error_msg:
        return {
            "success": False,
            "detail": (
                "文件名或路径过长：可能是skill 内部子文件路径过长"
                "或当前工作路径过长，请尝试缩短 skill 名称，"
                "使用更短的目录路径，或者开启windows长路径支持"
            ),
        }

    # 检查是否是路径不存在错误 (WinError 3)
    if "WinError 3" in error_msg or "系统找不到指定的路径" in error_msg:
        return {
            "success": False,
            "detail": (
                "路径不存在：可能是skill 内部子文件路径过长"
                "或当前工作路径过长，请尝试缩短 skill 名称，"
                "使用更短的目录路径，或者开启windows长路径支持"
            ),
        }

    # 返回通用错误信息
    return {
        "success": False,
        "detail": error_msg if error_msg else f"复制失败 ({type(exc).__name__})",
    }


def _state_transactional(method: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a synchronous SkillManager mutation in the workspace lock.

    The outer-most wrapper reloads the authoritative skills_state.json from
    disk before the body runs, so cross-pod AgentServer instances sharing one
    workspace never overwrite each other's writes (last-writer-wins bug for
    enterprise skill state). Nested wrappers reuse the same transaction and do
    not reload, preserving inner helper mutations. Async handlers must call a
    decorated synchronous helper through ``asyncio.to_thread`` so waiting for
    the cross-process file lock never blocks the event-loop thread.
    """
    if asyncio.iscoroutinefunction(method):
        raise TypeError("_state_transactional only supports synchronous methods")

    @wraps(method)
    def sync_wrapper(self, *args: Any, **kwargs: Any) -> Any:
        with self.state_transaction():
            return method(self, *args, **kwargs)

    return sync_wrapper


_LIST_PAGE_DEFAULT_PAGE = 1
_LIST_PAGE_DEFAULT_SIZE = 20
_LIST_PAGE_MAX_SIZE = 100
_LIST_PAGE_QUERY_MAX = 200
_LIST_PAGE_INT_MAX_DIGITS = 18
_LIST_PAGE_INT_TEXT = re.compile(r"[0-9]+")
_LIST_PAGE_SKILL_TYPES = frozenset({"skill", "swarm_skill", "multimodal_skill", "skillpack"})
_LIST_PAGE_SOURCES = frozenset({"builtin", "prebuilt", "local", "user"})


def _reject_list_page(field: str) -> None:
    raise SkillRpcError("invalid_params", f"参数不合法: {field}")


def _parse_list_page_int(
    params: dict[str, Any],
    key: str,
    *,
    default: int,
    minimum: int,
    maximum: int | None,
) -> int:
    if key not in params:
        return default
    value = params[key]
    if isinstance(value, int) and not isinstance(value, bool):
        number = value
    elif isinstance(value, str) and _LIST_PAGE_INT_TEXT.fullmatch(value.strip()):
        digits = value.strip()
        if len(digits) > _LIST_PAGE_INT_MAX_DIGITS:
            _reject_list_page(key)
        number = int(digits)
    else:
        _reject_list_page(key)
        return default
    if number < minimum or (maximum is not None and number > maximum):
        _reject_list_page(key)
    return number


def _parse_list_page_enum(params: dict[str, Any], key: str, allowed: frozenset[str]) -> str | None:
    if key not in params:
        return None
    value = params[key]
    if not isinstance(value, str) or value.strip() not in allowed:
        _reject_list_page(key)
    return value.strip()


def _parse_list_page_query(params: dict[str, Any]) -> str | None:
    if "query" not in params:
        return None
    value = params["query"]
    if not isinstance(value, str):
        _reject_list_page("query")
    text = value.strip()
    if len(text) > _LIST_PAGE_QUERY_MAX:
        _reject_list_page("query")
    return text or None


def _parse_skills_list_page(params: dict[str, Any]) -> dict[str, Any]:
    """校验分页参数。失败时抛出 SkillRpcError，调用方不得继续扫描。"""
    order = _parse_list_page_enum(params, "order", frozenset({"asc", "desc"})) or "asc"
    _parse_list_page_enum(params, "sort", frozenset({"name"}))
    return {
        "page": _parse_list_page_int(
            params,
            "page",
            default=_LIST_PAGE_DEFAULT_PAGE,
            minimum=1,
            maximum=None,
        ),
        "page_size": _parse_list_page_int(
            params,
            "page_size",
            default=_LIST_PAGE_DEFAULT_SIZE,
            minimum=1,
            maximum=_LIST_PAGE_MAX_SIZE,
        ),
        "query": _parse_list_page_query(params),
        "skill_type": _parse_list_page_enum(params, "skill_type", _LIST_PAGE_SKILL_TYPES),
        "source": _parse_list_page_enum(params, "source", _LIST_PAGE_SOURCES),
        "order": order,
    }


def _list_page_field(skill: dict, key: str) -> str:
    return str(skill.get(key) or "").strip()


def _is_local_list_source(skill: dict) -> bool:
    source = _list_page_field(skill, "source")
    origin = _list_page_field(skill, "origin")
    return source == "local" or origin == "local" or origin.startswith("local:")


def _matches_list_page_source(skill: dict, source: str) -> bool:
    source_type = _list_page_field(skill, "source_type")
    raw_source = _list_page_field(skill, "source")
    if source == "builtin":
        if source_type == "builtin":
            return True
        return raw_source == "builtin" and source_type not in {"user", "prebuilt"}
    if source == "prebuilt":
        return source_type == "prebuilt"
    if source == "local":
        return _is_local_list_source(skill)
    if source == "user":
        return source_type == "user" and not _is_local_list_source(skill)
    return False


def _matches_list_page_skill_type(skill: dict, skill_type: str) -> bool:
    raw = _list_page_field(skill, "skill_type")
    if skill_type == "skill":
        return raw in {"", "skill"}
    return raw == skill_type


def _matches_list_page_query(skill: dict, query: str) -> bool:
    needle = query.casefold()
    for key in ("name", "display_name", "description"):
        if needle in str(skill.get(key) or "").casefold():
            return True
    return False


def _skill_matches_list_page(skill: dict, parsed: dict[str, Any]) -> bool:
    source = parsed.get("source")
    if source and not _matches_list_page_source(skill, source):
        return False
    skill_type = parsed.get("skill_type")
    if skill_type and not _matches_list_page_skill_type(skill, skill_type):
        return False
    query = parsed.get("query")
    if query and not _matches_list_page_query(skill, query):
        return False
    return True


def _list_page_sort_key(skill: dict) -> tuple[str, str, str, str]:
    display_name = _list_page_field(skill, "display_name")
    name = str(skill.get("name") or "")
    primary = display_name if display_name else name
    return (
        primary.casefold(),
        name.casefold(),
        str(skill.get("origin") or "").casefold(),
        str(skill.get("path") or "").casefold(),
    )


class SkillManager:
    """Skill 管理器，对应 skills.* 请求方法."""

    def __init__(
        self,
        workspace_dir: str | None = None,
        *,
        persist_skills_state: bool = True,
        service_id: str | None = None,
        agent_id: str | None = None,
    ) -> None:
        self._persist_skills_state = bool(persist_skills_state)
        self._service_id = str(service_id or "").strip() or None
        self._agent_id = str(agent_id or "").strip() or None
        self._source_registry = SourceRegistry()
        self._enterprise_source_ensure_lock = asyncio.Lock()
        self._enterprise_skill_source_fingerprint: str | None = None
        self._applied_skill_source_signature: str | None = None
        self._skill_source_apply_lock = asyncio.Lock()
        began = time.monotonic()
        from jiuwenswarm.agents.harness.team.bootstrap import TeamStoragePreparation

        self._team_storage_preparation = TeamStoragePreparation()
        # 若传入 workspace_dir（harness adapter 使用），优先通过 Workspace/WorkspaceNode
        # 解析 skills 路径；否则使用全局默认路径（react adapter 或无参数时）。
        if workspace_dir is not None:
            try:
                from openjiuwen.harness.workspace.workspace import Workspace, WorkspaceNode

                workspace = Workspace(root_path=workspace_dir)
                skills_path = workspace.get_node_path(WorkspaceNode.SKILLS)
                self._skills_dir: Path = (
                    skills_path if skills_path is not None else Path(workspace_dir) / WorkspaceNode.SKILLS.value
                )
            except ImportError:
                self._skills_dir = Path(workspace_dir) / "skills"
            self._agent_root: Path = Path(workspace_dir)
            self._marketplace_dir: Path = self._skills_dir / "_marketplace"
            self._state_file: Path = self._skills_dir / "skills_state.json"
        else:
            self._agent_root = _get_agent_root_dir()
            self._skills_dir = get_agent_skills_dir()
            self._marketplace_dir = _get_marketplace_dir()
            self._state_file = _get_state_file()
        _mkdir_long(self._skills_dir)
        self._state: dict[str, Any] = self._load_state()
        if _is_dir_long(self._skills_dir / ".skillpack/transactions"):
            self._skillpack_installer(self._get_team_skills_hub_base_url()).recover()
            self.reload_state()
        self._skillpacks = SkillPackService(
            self._skills_dir,
            enabled_for=self.get_skill_enabled,
            resolve_skill_dir=self._resolve_local_skill_dir,
        )
        # 把手动拷入 skills 目录、未经任何安装流程登记的本地技能，自动补登记到
        # local_skills，使其与"导入本地技能"完全等价（可展示/卸载/查看详情/禁用）。
        self._register_unmanaged_local_skills()
        try:
            self._register_builtin_skill_sources()
        except Exception:  # noqa: BLE001
            logger.debug("[SkillManager] builtin skill source registration skipped", exc_info=True)
        if is_enterprise():
            if _env_bool(_ENTERPRISE_SKIP_BUILTIN_AUTO_INSTALL_ENV, default=False):
                # 企业版不自动安装内置技能：逐个拷进共享卷上的租户工作区会让新用户的
                # 首条请求多等数秒。已装的不动，非白名单旧 builtin 账本仍清理。
                self._remove_enterprise_builtin_skills(
                    keep_names=_ENTERPRISE_BUILTIN_AUTO_INSTALL
                )
            else:
                # 白名单内置自动装进租户工作区；非白名单旧 builtin 账本仍清理。
                self._sync_enterprise_builtin_skills()
            self._register_unmanaged_local_skills()
        # SkillNet 异步安装：install 立即返回 install_id，后台下载；完成后调用 hook 重载 Agent
        self._skillnet_install_complete_hook: Callable[[], Awaitable[None]] | None = None
        logger.info("[Worker] preparation stage=skill_discovery duration_ms=%.3f",
                    (time.monotonic() - began) * 1000)

    @property
    def _skillnet_install_jobs(self) -> dict[str, dict[str, Any]]:
        """进程级共享的 SkillNet 安装任务表（见模块常量 ``_SKILLNET_INSTALL_JOBS``）."""
        return _SKILLNET_INSTALL_JOBS

    def set_skillnet_install_complete_hook(self, hook: Callable[[], Awaitable[None]] | None) -> None:
        """安装成功落盘后回调（通常为重载 Agent 实例）."""
        self._skillnet_install_complete_hook = hook

    # -----------------------------------------------------------------------
    # 公开 handler
    # -----------------------------------------------------------------------

    async def handle_skills_list(self, params: dict) -> dict:
        """返回所有可用 skill（本地 + marketplace 中未安装的）.

        params:
            refresh_marketplaces: bool (可选, 默认 False)
                为 True 时，先对已配置 marketplace 执行 clone/pull，再扫描列表。
            with_installed: bool (可选, 默认 False)
                为 True 时，同一次响应中附带 plugins（与 skills.installed 一致），
                避免网关串行处理两次 RPC 导致列表刷新超时或排队过久。
        """
        refresh_marketplaces = bool(params.get("refresh_marketplaces", False))
        out: dict[str, Any] = {
            "skills": await self._collect_listed_skills(refresh_marketplaces=refresh_marketplaces),
        }
        if bool(params.get("with_installed", False)):
            installed = await self.handle_skills_installed(params)
            out["plugins"] = installed.get("plugins") or []
        return out

    async def handle_skills_list_page(self, params: dict) -> dict:
        """按页返回与 skills.list 相同的候选集。

        不刷新市场仓库，也不附带 plugins。参数不合法时在扫描前失败。
        """
        if not isinstance(params, dict):
            raise SkillRpcError("invalid_params", "参数不合法: params")
        parsed = _parse_skills_list_page(params)
        skills = await self._collect_listed_skills(refresh_marketplaces=False)
        filtered = [skill for skill in skills if _skill_matches_list_page(skill, parsed)]
        filtered.sort(key=_list_page_sort_key, reverse=parsed["order"] == "desc")
        total = len(filtered)
        start = (parsed["page"] - 1) * parsed["page_size"]
        return {
            "skills": filtered[start:start + parsed["page_size"]],
            "total": total,
            "page": parsed["page"],
            "page_size": parsed["page_size"],
        }

    async def _collect_listed_skills(self, *, refresh_marketplaces: bool) -> list[dict]:
        """扫描 skills.list 使用的候选集。分页查询固定传入 refresh_marketplaces=False。"""
        # 企业版不消费 marketplace，跳过 git clone/pull，避免列表被同步拖住。
        if refresh_marketplaces and not is_enterprise():
            await self._sync_marketplace_repos()
        # Startup migration may have been followed by a stale manager write or
        # a legacy installer. Reconcile against disk before projecting the UI.
        from jiuwenswarm.common.builtin_skills import migrate_builtin_catalog

        if (self._skills_dir / BUILTIN_CATALOG_NAME / "SKILL.md").is_file():
            self.reload_state()
            if any(p.get("name") == BUILTIN_CATALOG_NAME and p.get("source") == "builtin"
                   for p in self._get_installed_plugins()):
                try:
                    with portalocker.Lock(str(self._skills_dir / ".builtin-catalog.lock"), timeout=30):
                        migrate_builtin_catalog(get_builtin_skills_dir(), self._skills_dir)
                except (OSError, ValueError, portalocker.exceptions.LockException) as exc:
                    logger.warning("Builtin catalog reconciliation failed; preserving skills: %s", exc)
                self.reload_state()
        # 每次列举前，把手动拷入 skills 目录、尚未登记的本地技能补登记为 local，
        # 使其无需重启 server、刷新"我的技能"即可显示（与导入本地技能一致）。
        # 始终放到后台线程，避免文件锁或索引扫描阻塞事件循环。
        await asyncio.to_thread(self._register_unmanaged_local_skills)
        language = _knowledge_skill_language()
        local = self._scan_local_skills(language=language)
        # 企业版：工作区里已有的内置技能由 local 扫描带出；未安装的包内目录技能
        # 不直接挂到列表（与可执行集一致）。
        builtin = [] if is_enterprise() else self._scan_builtin_skills(language=language)
        marketplace = [] if is_enterprise() else self._scan_marketplace_skills(language=language)
        items = local + builtin + marketplace
        scan_root_ids = None
        scan_cfg = None
        try:
            from jiuwenswarm.common.asset_scan import resolve_scan_config, skill_scan_root_ids

            scan_root_ids = skill_scan_root_ids()
            scan_cfg = resolve_scan_config()
        except Exception:  # noqa: BLE001
            scan_root_ids = None
            scan_cfg = None
        for item in items:
            self._attach_skill_scan_fields(
                item, root_ids=scan_root_ids, cfg=scan_cfg, include_risks=False
            )
        return items

    @staticmethod
    def _attach_skill_scan_fields(
        meta: dict[str, Any],
        *,
        root_ids: tuple[str, ...] | None = None,
        cfg: Any = None,
        root_id: str | None = None,
        include_risks: bool = True,
    ) -> dict[str, Any]:
        """Expose monitor-mode scan fields on a skill list/detail payload."""
        try:
            from jiuwenswarm.common.asset_scan import (
                ASSET_KIND_SKILL,
                ASSET_KIND_SWARMSKILL,
                attach_asset_scan_fields,
                skill_scan_root_ids,
            )

            kind = ASSET_KIND_SWARMSKILL if meta.get("skill_type") == SKILL_TYPE_SWARM else ASSET_KIND_SKILL
            name = str(meta.get("name") or "")
            effective_roots = root_ids if root_ids is not None else skill_scan_root_ids()
            attach_asset_scan_fields(
                meta,
                kind,
                name,
                root_ids=effective_roots,
                cfg=cfg,
                root_id=root_id,
                include_risks=include_risks,
            )
        except Exception:  # noqa: BLE001 - scan metadata must never break list/detail
            logger.debug("[skills] attach asset scan fields failed", exc_info=True)
        return meta

    @staticmethod
    def _notify_asset_scan_operation() -> None:
        try:
            from jiuwenswarm.common.asset_scan import schedule_asset_scan_reconcile

            schedule_asset_scan_reconcile("operation")
        except Exception:  # noqa: BLE001
            pass

    async def handle_skills_installed(self, params: dict) -> dict:
        """返回已安装的 marketplace 插件列表.

        版本不再来自 ``installed_plugins[].version``，而是从各 Skill
        根目录 ``.archive/versions/index.json`` 读取。
        """
        raw_plugins = self._get_installed_plugins()
        plugins = []
        for p in raw_plugins:
            p = self._normalize_plugin(p)
            if str(p.get("source_type") or "").strip() in {"prebuilt", "user", "builtin"}:
                continue
            name = str(p.get("name") or "").strip()
            marketplace_raw = p.get("marketplace")
            if isinstance(marketplace_raw, str) and marketplace_raw.strip():
                marketplace: str | None = marketplace_raw.strip()
            else:
                marketplace = None

            raw_spec = p.get("spec")
            spec: dict[str, Any] | None
            if isinstance(raw_spec, dict):
                spec = raw_spec
            else:
                # 契约为 object|null；历史字符串 spec 不再回传
                spec = None

            installed_raw = p.get("installed_at")
            if isinstance(installed_raw, str) and installed_raw.strip():
                installed_at: str | None = installed_raw.strip()
            else:
                installed_at = None

            commit_raw = p.get("commit")
            if commit_raw is None:
                commit_raw = p.get("git_commit")
            if isinstance(commit_raw, str) and commit_raw.strip():
                git_commit: str | None = commit_raw.strip()
            else:
                git_commit = None

            raw_skills = p.get("skills")
            if not isinstance(raw_skills, list) or not raw_skills:
                raw_skills = [name] if name else []
            skills_out: list[dict[str, Any]] = []
            for item in raw_skills:
                if isinstance(item, dict):
                    skill_name = str(item.get("name") or "").strip()
                else:
                    skill_name = str(item or "").strip()
                if not skill_name:
                    continue
                skill_dir = self._resolve_local_skill_dir(skill_name)
                try:
                    version = get_current_version(skill_dir)
                except SkillArchiveError:
                    version = None
                skills_out.append({"name": skill_name, "version": version})
            plugin = {
                "plugin_name": name,
                "marketplace": marketplace,
                "spec": spec,
                "installed_at": installed_at,
                "git_commit": git_commit,
                "enabled": self.get_skill_enabled(name),
                "skills": skills_out,
            }
            plugins.append(plugin)
        skills = [
            self._skill_installation_dto(record)
            for record in self.list_skill_installations()
            if str(record.get("source_type") or "").strip() in {"prebuilt", "user", "builtin"}
        ]
        return {"plugins": plugins, "skills": skills}

    async def handle_skills_get(self, params: dict) -> dict:
        """获取单个 skill 详情（name 必填）.

        可选 ``version``：传入时只读 ``.archive`` 完整版本副本，不回退 workspace，
        也不修改 workspace / 默认版本。
        """
        name = params.get("name")
        if not name:
            raise ValueError("缺少参数: name")
        try:
            name = _safe_path_name(str(name), "skill")
        except ValueError as exc:
            _log_rejected_name("skills.get", "skill", name, exc)
            raise ValueError(str(exc)) from exc

        version_param = params.get("version")
        version_requested: str | None = None
        if version_param is not None and str(version_param).strip():
            version_requested = str(version_param).strip()

        skill_dir, base_meta = self._locate_skill_for_get(name)
        if skill_dir is None or base_meta is None:
            raise SkillRpcError(ERROR_SKILL_NOT_FOUND, f"未找到 skill: {name}")

        read_root = skill_dir
        response_version: str | None
        if version_requested is not None:
            try:
                read_root = resolve_version_content_root(skill_dir, version_requested)
            except SkillArchiveError as exc:
                raise SkillRpcError(exc.code, exc.message) from exc
            response_version = version_requested
        else:
            try:
                response_version = get_current_version(skill_dir)
            except SkillArchiveError as exc:
                raise SkillRpcError(exc.code, exc.message) from exc
            # 企业版：无本地产品版本档案时，回落到安装账本 version / version_id。
            # 单机版保持原行为，不读账本补 version。
            if is_enterprise() and response_version is None:
                installation = self._find_skill_installation(name=name)
                ledger_ver = self._enterprise_ledger_version(installation)
                if ledger_ver:
                    response_version = ledger_ver

        md = self._try_find_skill_file(read_root)
        if md is None:
            if version_requested is not None:
                raise SkillRpcError(
                    "SKILL_VERSION_NOT_FOUND",
                    f"版本副本缺少 SKILL.md: {version_requested}",
                )
            # 容器型技能包：无根 SKILL.md，直接构建容器详情（含成员投影）
            if base_meta.get("container_pack"):
                container_meta = self._build_container_pack_meta(
                    skill_dir,
                    include_members=True,
                )
                container_meta["name"] = name
                container_meta["content"] = read_container_pack_body(skill_dir)
                container_meta["file_path"] = ""
                # 单机版容器详情仍固定 version=None；企业版可带当前/账本版本
                container_meta["version"] = response_version if is_enterprise() else None
                self._copy_skill_installation_identity(container_meta, base_meta)
                session_id = str(
                    params.get("_session_id") or params.get("session_id") or ""
                ).strip()
                try:
                    from jiuwenswarm.server.runtime.skill.skill_content_images import (
                        rewrite_skill_markdown_images,
                    )

                    container_meta["content"] = rewrite_skill_markdown_images(
                        str(container_meta.get("content") or ""),
                        skill_name=name,
                        version=None,
                        content_root=read_root,
                        session_id=session_id,
                    )
                except Exception:
                    logger.debug(
                        "[skills.get] 图片改写失败，返回原文: skill=%s", name, exc_info=True
                    )
                self._attach_skill_scan_fields(container_meta)
                return container_meta
            raise SkillRpcError(ERROR_SKILL_NOT_FOUND, f"未找到 skill: {name}")

        meta = self._parse_skill_md(md)
        if meta is None:
            if version_requested is not None:
                raise SkillRpcError(
                    "SKILL_VERSION_CONTENT_INVALID",
                    f"版本副本 SKILL.md 无法解析: {version_requested}",
                )
            raise SkillRpcError(ERROR_SKILL_NOT_FOUND, f"未找到 skill: {name}")

        # 展示身份仍以 workspace/登记信息为准；正文来自 read_root
        meta["name"] = base_meta.get("name") or name
        if meta.get("name") == md.stem:
            meta["name"] = skill_dir.name if version_requested is None else name
        meta["content"] = meta.pop("body", "")
        meta["file_path"] = meta.pop("path", "")
        meta["source"] = base_meta.get("source") or self._resolve_skill_source(name)
        meta["display_name"] = base_meta.get("display_name") or self._resolve_skill_display_name(name)
        meta["is_builtin"] = bool(base_meta.get("is_builtin", False))
        meta["is_builtin_source"] = bool(base_meta.get("is_builtin_source", False))
        meta["proprietary"] = bool(base_meta.get("proprietary", False))
        if "installed" in base_meta:
            meta["installed"] = bool(base_meta.get("installed"))
        if "marketplace" in base_meta:
            meta["marketplace"] = base_meta.get("marketplace")
        # 列表扫描写入的安装账本字段（source_type/origin 等）需带回详情，
        # 否则前端无法识别企业预置/内置身份（编辑卸载与启停展示依赖）。
        self._copy_skill_installation_identity(meta, base_meta)
        meta["has_evolutions"] = _has_effective_evolutions(
            skill_dir if version_requested is None else read_root
        )
        self._apply_enabled_config(meta, str(meta.get("name") or name))
        meta["version"] = response_version
        meta["skill_type"] = detect_skill_type(skill_dir if version_requested is None else read_root)
        if meta["skill_type"] == SKILL_TYPE_SKILLPACK:
            try:
                self._apply_skillpack_projection(
                    meta,
                    read_root,
                    include_members=True,
                    expected_name=str(meta.get("name") or name),
                )
            except SkillPackValidationError as exc:
                raise SkillRpcError(ERROR_SKILL_INVALID_METADATA, str(exc)) from exc

        self._apply_skill_display(meta, read_root)

        # 返回前改写本地相对图片为受控预览 URL（不改磁盘）
        session_id = str(params.get("_session_id") or params.get("session_id") or "").strip()
        try:
            from jiuwenswarm.server.runtime.skill.skill_content_images import (
                rewrite_skill_markdown_images,
            )

            meta["content"] = rewrite_skill_markdown_images(
                str(meta.get("content") or ""),
                skill_name=str(meta.get("name") or name),
                version=response_version if version_requested is not None else None,
                # workspace 查询时 version 字段可能是 current_version，但图片根仍是 workspace
                content_root=read_root,
                session_id=session_id,
            )
        except Exception:
            logger.debug(
                "[skills.get] 图片改写失败，返回原文: skill=%s", name, exc_info=True
            )
        self._attach_skill_scan_fields(meta)
        return meta

    async def handle_skills_versions_list(self, params: dict) -> dict:
        """列出指定 Skill 的本地产品版本（只读 ``.archive``，不访问 SkillHub）."""
        name = str((params or {}).get("name") or "").strip()
        if not name:
            raise ValueError("缺少参数: name")
        try:
            name = _safe_path_name(name, "skill")
        except ValueError as exc:
            _log_rejected_name("skills.versions.list", "skill", name, exc)
            raise ValueError(str(exc)) from exc

        skill_dir = self._resolve_local_skill_dir(name)
        if skill_dir is None:
            raise SkillRpcError(ERROR_SKILL_NOT_FOUND, f"未找到 skill: {name}")

        try:
            return build_versions_list_payload(name, skill_dir)
        except SkillArchiveError as exc:
            raise SkillRpcError(exc.code, exc.message) from exc

    async def handle_skills_files_list(self, params: dict) -> dict:
        """列出 Skill workspace 工作副本文件树（隐藏 ``.archive``）."""
        params = params or {}
        if "version" in params and params.get("version") is not None:
            raise ValueError("skills.files.list 不接受 version 参数，仅列出 workspace 工作副本")
        name = str(params.get("name") or "").strip()
        if not name:
            raise ValueError("缺少参数: name")
        try:
            name = _safe_path_name(name, "skill")
        except ValueError as exc:
            _log_rejected_name("skills.files.list", "skill", name, exc)
            raise ValueError(str(exc)) from exc

        skill_dir = self._resolve_local_skill_dir(name)
        if skill_dir is None:
            raise SkillRpcError(ERROR_SKILL_NOT_FOUND, f"未找到 skill: {name}")
        try:
            files = list_skill_workspace_files(skill_dir)
        except SkillFilesError as exc:
            raise SkillRpcError(exc.code, exc.message) from exc
        return {"name": name, "files": files}

    async def handle_skills_files_get(self, params: dict) -> dict:
        """预览 Skill workspace 中的单个文件."""
        params = params or {}
        if "version" in params and params.get("version") is not None:
            raise ValueError("skills.files.get 不接受 version 参数，仅预览 workspace 工作副本")
        name = str(params.get("name") or "").strip()
        rel_path = str(params.get("path") or "").strip()
        if not name:
            raise ValueError("缺少参数: name")
        if not rel_path:
            raise ValueError("缺少参数: path")
        try:
            name = _safe_path_name(name, "skill")
        except ValueError as exc:
            _log_rejected_name("skills.files.get", "skill", name, exc)
            raise ValueError(str(exc)) from exc

        skill_dir = self._resolve_local_skill_dir(name)
        if skill_dir is None:
            raise SkillRpcError(ERROR_SKILL_NOT_FOUND, f"未找到 skill: {name}")

        try:
            file_path, normalized = resolve_skill_relative_file(skill_dir, rel_path)
        except SkillFilesError as exc:
            raise SkillRpcError(exc.code, exc.message) from exc

        mime_type = guess_mime_type(file_path)
        try:
            size = int(file_path.stat().st_size)
        except OSError as exc:
            raise SkillRpcError(ERROR_SKILL_NOT_FOUND, f"无法读取文件: {normalized}") from exc

        out: dict[str, Any] = {
            "name": name,
            "path": normalized,
            "type": "file",
            "mime_type": mime_type,
            "size": size,
        }

        preview: str | None = None
        if is_text_previewable(file_path, mime_type):
            try:
                preview = read_text_preview(file_path, max_bytes=DEFAULT_TEXT_PREVIEW_MAX_BYTES)
            except SkillFilesError as exc:
                raise SkillRpcError(exc.code, exc.message) from exc

        if preview is not None:
            out["encoding"] = "utf-8"
            out["content"] = preview
            return out

        # session_id 仅用于签发短期 download_url，不属于业务契约字段
        session_id = str(params.get("session_id") or "").strip()
        from jiuwenswarm.agents.harness.common.tools.web_file_download import build_file_download_info

        download_info = build_file_download_info(
            str(file_path),
            file_path.name,
            session_id,
            expires_in=600,
        )
        out["download_url"] = download_info["download_url"]
        return out

    async def handle_skills_rebuild(self, params: dict) -> dict:
        """将现有经验应用到无版本 workspace 或指定本地版本副本.

        逻辑与 ``/evolve_rebuild`` 对齐：领域准备（归档 + 过滤 + 清空
        evolutions + 拼 Agent prompt），由上层触发 Agent follow-up 改写
        ``SKILL.md``。实现位于本类，不依赖 evolution_slash 模块。
        """
        params = params or {}
        rebuild_id = str(params.get("rebuild_id") or "").strip()
        if rebuild_id:
            return await self.handle_skills_rebuild_status(params)
        if "version" not in params:
            raise ValueError("缺少参数: version（本地无版本 Skill 请显式传 null）")
        name = str(params.get("name") or "").strip()
        if not name:
            raise ValueError("缺少参数: name")
        try:
            name = _safe_path_name(name, "skill")
        except ValueError as exc:
            _log_rejected_name("skills.rebuild", "skill", name, exc)
            raise ValueError(str(exc)) from exc

        version_raw = params.get("version")
        if version_raw is None:
            version = None
        elif isinstance(version_raw, str) and not version_raw.strip():
            raise ValueError("version 为空时请传 null")
        else:
            version = str(version_raw).strip()

        user_intent = params.get("user_intent")
        if user_intent is not None:
            user_intent = str(user_intent).strip() or None
        language = str(params.get("language") or "cn").strip() or "cn"

        skill_dir = self._resolve_local_skill_dir(name)
        if skill_dir is None:
            raise SkillRpcError(ERROR_SKILL_NOT_FOUND, f"未找到 skill: {name}")
        active = take_active_rebuild(skill_dir, name)
        if active is not None:
            return active
        self._ensure_skillpack_operation_supported(name, "skills.rebuild")
        if self._is_builtin_skill(name, self._get_installed_plugins(), skill_dir):
            raise SkillRpcError("SKILL_BUILTIN_READ_ONLY", f"内置 Skill 不可 rebuild: {name}")

        try:
            return await self._rebuild_skill_with_evolutions(
                name,
                skill_dir,
                version,
                user_intent=user_intent,
                language=language,
            )
        except SkillRpcError:
            raise
        except SkillArchiveError as exc:
            raise SkillRpcError(exc.code, exc.message) from exc
        except Exception as exc:
            logger.warning("[SkillManager] skills.rebuild failed: skill=%s error=%s", name, exc)
            raise SkillRpcError("SKILL_REBUILD_FAILED", f"rebuild 失败: {exc}") from exc

    async def handle_skills_rebuild_status(self, params: dict) -> dict:
        """查询一次后台重建。任务文件还写着 running、进程里却没有任务时记为失败。"""
        params = params or {}
        rebuild_id = str(params.get("rebuild_id") or "").strip()
        if not rebuild_id:
            return {
                "success": False,
                "status": "failed",
                "code": "SKILL_REBUILD_FAILED",
                "detail": "缺少参数: rebuild_id",
            }
        name = str(params.get("name") or "").strip()
        skill_dir: Path | None = None
        if name:
            try:
                name = _safe_path_name(name, "skill")
                skill_dir = self._resolve_local_skill_dir(name)
            except (ValueError, SkillRpcError):
                skill_dir = None
        job = lookup_rebuild_job(rebuild_id, skill_dir)
        if job is None:
            return {
                "success": False,
                "status": "failed",
                "code": "SKILL_REBUILD_FAILED",
                "detail": "重建任务不存在或已过期。",
                "rebuild_id": rebuild_id,
            }
        return rebuild_job_payload(reconcile_stale_rebuild(job, skill_dir))

    async def handle_skills_toggle(self, params: dict) -> dict:
        """切换已安装本地 skill 的 enabled 状态。

        支持 ``dry_run=True`` 探测：不落任何状态，仅返回该技能当前
        关联的技能包列表（parent_skillpacks）。前端在成员技能切换前
        先探测一次，以服务端实时结果决定是否弹出二次确认，避免依赖
        页面缓存的列表数据。调用发生在工作线程里，会短暂等待技能目录锁，
        让连续开关和安装/卸载错开而不是立刻失败。企业版在 workspace 锁里
        重载账本后再写，避免并发安装被旧内存覆盖。
        """
        try:
            return await asyncio.to_thread(self._toggle_skills_locked, params)
        except InventoryLockTimeout:
            return _inventory_busy_result()

    async def handle_skills_rescan(self, params: dict) -> dict:
        """Manually force a scan for an installed local skill/swarmskill."""
        raw_name = params.get("name")
        if not raw_name or not str(raw_name).strip():
            return {"success": False, "code": "invalid_params", "error_code": "invalid_params", "detail": "缺少参数: name"}
        try:
            name = _safe_path_name(str(raw_name).strip(), "skill")
        except ValueError as exc:
            _log_rejected_name("skills.rescan", "skill", raw_name, exc)
            return {"success": False, "code": "invalid_params", "error_code": "invalid_params", "detail": str(exc)}
        try:
            from jiuwenswarm.common.asset_scan import (
                flatten_scan_summary,
                get_scan_service,
                resolve_scan_config,
                skill_rescan_root_ids,
            )
        except Exception:  # noqa: BLE001
            return {
                "success": False,
                "code": "scan_unavailable",
                "error_code": "scan_unavailable",
                "scan_status": "unavailable",
                "scan_reason": "skillscan_not_configured",
                "detail": "扫描模块不可用",
            }
        if not resolve_scan_config().enabled:
            return {
                "success": False,
                "code": "scan_disabled",
                "error_code": "scan_disabled",
                "scan_status": "untracked",
                "scan_reason": "scan_monitor_disabled",
                "detail": "当前未开启安全扫描（仅 AgentOS 部署可开启）",
            }
        skill_dir = await asyncio.to_thread(self._resolve_local_skill_dir, name)
        root_ids = skill_rescan_root_ids()
        result = await get_scan_service().rescan_asset(
            name,
            root_ids=root_ids,
            target_path=skill_dir,
        )
        if not result.get("success"):
            if skill_dir is None and result.get("error_code") == "scan_target_not_found":
                return {
                    "success": False,
                    "code": "skill_not_found",
                    "error_code": "skill_not_found",
                    "detail": f"未找到本地技能: {name}",
                }
            return result
        summary = result.pop("scan", None) or {}
        payload = dict(result)
        payload.update(flatten_scan_summary(summary))
        return payload

    def _toggle_skills_locked(self, params: dict) -> dict:
        with inventory_mutex(self.skills_dir).acquire(
            timeout=_SKILL_TOGGLE_LOCK_TIMEOUT_SECONDS,
        ):
            self.reload_state()
            return self._toggle_skills_after_lock(params)

    def _toggle_skills_after_lock(self, params: dict) -> dict:
        blocked = self._managed_skill_toggle_blocked(params)
        if blocked is not None:
            return blocked
        if is_enterprise():
            return self._handle_enterprise_skills_toggle(params)
        return self._toggle_skill_body(params)

    def _managed_skill_toggle_blocked(self, params: dict) -> dict | None:
        """单机版仅拦截预置（prebuilt）启停；内置与用户技能可启停（与 develop 一致）。

        企业版预置/内置均可启停（仍不可卸载），此处直接放行。
        """
        name = str(params.get("name") or "")
        origin = str(params.get("origin") or "").strip() or None
        if not name or params.get("dry_run") or is_enterprise():
            return None
        installation = self._find_skill_installation(name=name, origin=origin)
        if installation is None:
            return None
        source_type = str(installation.get("source_type") or "").strip()
        if source_type == "prebuilt":
            return {
                "success": False,
                "error_code": "prebuilt_not_toggleable",
                "error_message": "prebuilt skill toggle is not allowed in personal edition",
                "detail": "预置技能在单机版不可启停。",
            }
        return None

    @_state_transactional
    def _handle_enterprise_skills_toggle(self, params: dict) -> dict:
        # 单机版 prebuilt 拦截已由 handle_skills_toggle → _managed_skill_toggle_blocked 完成。
        name = str(params.get("name") or "")
        origin = str(params.get("origin") or "").strip() or None
        result = self._toggle_skill_body(params)
        if result.get("success") and isinstance(params.get("enabled"), bool):
            self._set_plugin_enabled(str(result.get("name") or name), params["enabled"], origin=origin)
        return result

    def _toggle_skill_body(self, params: dict) -> dict:
        name = params.get("name", "")
        enabled = params.get("enabled")
        if not name:
            return {"success": False, "detail": "缺少参数: name"}
        if not isinstance(enabled, bool):
            return {"success": False, "detail": "缺少参数: enabled (bool)"}
        try:
            name = _safe_path_name(name, "skill")
        except ValueError as exc:
            _log_rejected_name("skills.toggle", "skill", name, exc)
            return {"success": False, "detail": str(exc)}

        # 探测模式：仅报告关联技能包，不修改任何状态
        if params.get("dry_run"):
            return {
                "success": True,
                "name": name,
                "enabled": enabled,
                "parent_skillpacks": referencing_skillpacks(self._skills_dir, name),
            }

        skill_dir = self._resolve_local_skill_dir(name)
        is_pack = is_skillpack(skill_dir)
        affected = referencing_skillpacks(self._skills_dir, name)
        if is_pack and skill_dir is not None:
            try:
                load_skillpack(skill_dir, expected_name=name)
            except SkillPackValidationError as exc:
                raise SkillRpcError(ERROR_SKILL_INVALID_METADATA, str(exc)) from exc
        # 整包启用校验：包含缺失/损坏成员的技能包禁止启用，需重新下载完整技能包
        if enabled and skill_dir is not None:
            blocked_detail = self._skillpack_enable_blocked_detail(
                skill_dir,
                is_standard_pack=is_pack,
                expected_name=name,
            )
            if blocked_detail:
                return {"success": False, "detail": blocked_detail}
        self.set_skill_enabled(name, enabled)
        result: dict[str, Any] = {
            "success": True,
            "name": name,
            "enabled": enabled,
            "config": {"enabled": enabled},
            "detail": "配置已更新；下次 reload / rebuild / 新会话后执行面生效。",
        }
        if is_pack and skill_dir is not None:
            try:
                self._apply_skillpack_projection(
                    result,
                    skill_dir,
                    include_members=False,
                    expected_name=name,
                )
            except SkillPackValidationError as exc:
                raise SkillRpcError(ERROR_SKILL_INVALID_METADATA, str(exc)) from exc
        if affected:
            logger.info(
                "[SkillPack] member state changed: member=%s affected=%s",
                name,
                self._skillpack_impacts(affected),
            )
        return result

    def _skillpack_enable_blocked_detail(
        self,
        skill_dir: Path,
        *,
        is_standard_pack: bool,
        expected_name: str,
    ) -> str | None:
        """整包启用前的阻塞校验。

        成员被卸载（missing/invalid）时聚合状态已自动禁用整包
        （enabled = requested_enabled 且无阻塞成员）；此处兜底拒绝显式
        启用请求，提示重新下载完整技能包。disabled 成员不阻塞，与
        list/get 的聚合语义一致。
        """
        if is_standard_pack:
            try:
                _, status = self._skillpack_definition_status(
                    skill_dir,
                    expected_name=expected_name,
                )
            except SkillPackValidationError:
                return None  # 元数据损坏由既有 load_skillpack 校验路径报错
            blocked = [dict(item) for item in status.blocked_members]
        else:
            blocked = list(
                self._build_container_pack_meta(skill_dir).get("blocked_members") or []
            )
        if not blocked:
            return None
        names = "、".join(str(item.get("name")) for item in blocked if item.get("name"))
        suffix = f"（{names}）" if names else ""
        reasons = {str(item.get("reason")) for item in blocked}
        if reasons <= {"disabled"}:
            return f"技能包包含已禁用的技能{suffix}，请先在「包含技能」中启用后再启用技能包"
        return f"技能包包含未安装的技能{suffix}，请先在「包含技能」中安装，或重新下载完整技能包后再启用"

    def _resolve_skill_visibility_target(self, params: dict) -> tuple[str, str, Path] | dict:
        """Resolve the visibility document addressed by an RPC request.

        Args:
            params: RPC parameters carrying ``scope``, ``team_name`` and, for the
                member scope, ``member_name``.

        Returns:
            Tuple of (scope, entity id, metadata path), or an error payload dict
            when the request is malformed.
        """
        from openjiuwen.agent_teams.paths import (
            member_skill_visibility_path,
            team_skill_visibility_path,
        )
        from openjiuwen.agent_teams.skill.visibility import SCOPE_MEMBER, SCOPE_TEAM

        scope = str(params.get("scope") or SCOPE_MEMBER).strip()
        if scope not in (SCOPE_MEMBER, SCOPE_TEAM):
            return {"success": False, "detail": f"无效参数: scope={scope}（应为 member 或 team）"}
        try:
            team_name = _safe_path_name(params.get("team_name"), "team")
        except ValueError as exc:
            _log_rejected_name("skills.visibility", "team", params.get("team_name"), exc)
            return {"success": False, "detail": str(exc)}

        if scope == SCOPE_TEAM:
            with self._team_storage_preparation.activate():
                return SCOPE_TEAM, team_name, team_skill_visibility_path(team_name)

        try:
            member_name = _safe_path_name(params.get("member_name"), "member")
        except ValueError as exc:
            _log_rejected_name("skills.visibility", "member", params.get("member_name"), exc)
            return {"success": False, "detail": str(exc)}
        with self._team_storage_preparation.activate():
            return SCOPE_MEMBER, member_name, member_skill_visibility_path(team_name, member_name)

    def _compose_skill_visibility_for_params(self, params: dict, scope: str) -> tuple[set[str], set[str]]:
        """Compose against this request's prepared SDK directory bindings."""
        with self._team_storage_preparation.activate():
            return self._compose_prepared_skill_visibility(params, scope)

    @staticmethod
    def _compose_prepared_skill_visibility(params: dict, scope: str) -> tuple[set[str], set[str]]:
        """Compose the effective allow / deny sets addressed by an RPC request.

        Args:
            params: RPC parameters already validated by
                :meth:`_resolve_skill_visibility_target`.
            scope: Resolved scope, ``member`` or ``team``.

        Returns:
            Tuple of (enabled skill names, disabled skill names).
        """
        from openjiuwen.agent_teams.paths import (
            member_skill_visibility_path,
            team_skill_visibility_path,
        )
        from openjiuwen.agent_teams.skill.visibility import SCOPE_MEMBER

        team_name = str(params.get("team_name") or "").strip()
        team_path = team_skill_visibility_path(team_name)
        if scope != SCOPE_MEMBER:
            # A team document has no member half; compose it against itself so
            # the team's own deny list and the global disabled set still apply.
            return _compose_workspace_skill_visibility(
                member_path=None,
                member_id="",
                team_path=team_path,
                team_id=team_name,
            )
        member_name = str(params.get("member_name") or "").strip()
        return _compose_workspace_skill_visibility(
            member_path=member_skill_visibility_path(team_name, member_name),
            member_id=member_name,
            team_path=team_path,
            team_id=team_name,
        )

    async def handle_skills_visibility_get(self, params: dict) -> dict:
        """读取某个 member/team 的 skill 可见性 metadata.

        params:
            scope: "member" 或 "team"
            team_name: 团队名
            member_name: 成员名（scope=member 时必填）

        Returns:
            allow / deny 名单，以及合成后的 enabled / disabled 生效集合。
            metadata 不存在时返回一份空文档（空 allow 表示继承全库）。
        """
        from openjiuwen.agent_teams.skill.visibility import read_skill_visibility

        target = await asyncio.to_thread(self._resolve_skill_visibility_target, params)
        if isinstance(target, dict):
            return target
        scope, entity_id, path = target

        visibility = await asyncio.to_thread(
            read_skill_visibility,
            path,
            scope=scope,
            entity_id=entity_id,
        )
        enabled, disabled = await asyncio.to_thread(
            self._compose_skill_visibility_for_params,
            params,
            scope,
        )
        return {
            "success": True,
            "scope": scope,
            "id": entity_id,
            "path": str(path),
            "allow": visibility.allow,
            "deny": visibility.deny,
            "bootstrapped_from": visibility.bootstrapped_from,
            "enabled_skills": sorted(enabled),
            "disabled_skills": sorted(disabled),
        }

    async def handle_skills_visibility_set(self, params: dict) -> dict:
        """设置某个 member/team 的 skill 可见性 metadata.

        全量替换 allow 与 deny 两份名单。空 allow 表示继承全库而非全禁；
        deny 无条件优先于 allow。写入经跨进程文件锁 + 原子替换落盘。

        params:
            scope: "member" 或 "team"
            team_name: 团队名
            member_name: 成员名（scope=member 时必填）
            allow: skill 名列表，缺省或空表示继承全库
            deny: skill 名列表，缺省或空表示不禁用

        Returns:
            落盘后的 allow / deny 名单与合成后的生效集合。
        """
        from openjiuwen.agent_teams.skill.file_lock import FileLockTimeout
        from openjiuwen.agent_teams.skill.visibility import set_skill_visibility

        target = await asyncio.to_thread(self._resolve_skill_visibility_target, params)
        if isinstance(target, dict):
            return target
        scope, entity_id, path = target

        allow = _coerce_skill_name_list(params.get("allow"), "allow")
        deny = _coerce_skill_name_list(params.get("deny"), "deny")
        try:
            visibility = await asyncio.to_thread(
                set_skill_visibility,
                path,
                scope=scope,
                entity_id=entity_id,
                allow=allow,
                deny=deny,
            )
        except FileLockTimeout as exc:
            logger.warning("[SkillVisibility] lock timeout: path=%s error=%s", path, exc)
            return {"success": False, "detail": "可见性文件被占用，请稍后重试。"}
        except OSError as exc:
            logger.warning("[SkillVisibility] write failed: path=%s error=%s", path, exc)
            return {"success": False, "detail": f"写入可见性配置失败: {exc}"}

        enabled, disabled = await asyncio.to_thread(
            self._compose_skill_visibility_for_params,
            params,
            scope,
        )
        return {
            "success": True,
            "scope": scope,
            "id": entity_id,
            "path": str(path),
            "allow": visibility.allow,
            "deny": visibility.deny,
            "enabled_skills": sorted(enabled),
            "disabled_skills": sorted(disabled),
        }

    async def handle_skills_visibility_update(self, params: dict) -> dict:
        """增量修改某个 member/team 的 skill 可见性 metadata.

        与全量 set 的区别在于「读-改-写」发生在**同一次持锁内**：两个客户端
        并发授权时互不覆盖，各自的增删都会保留。语义仍为空 allow 表示继承全库，
        deny 无条件优先于 allow。

        params:
            scope: "member" 或 "team"
            team_name: 团队名
            member_name: 成员名（scope=member 时必填）
            add_allow: 追加到 allow 名单的 skill 名列表
            remove_allow: 从 allow 名单移除的 skill 名列表
            add_deny: 追加到 deny 名单的 skill 名列表
            remove_deny: 从 deny 名单移除的 skill 名列表

        Returns:
            落盘后的 allow / deny 名单与合成后的生效集合。
        """
        from openjiuwen.agent_teams.skill.file_lock import FileLockTimeout
        from openjiuwen.agent_teams.skill.visibility import update_skill_visibility

        target = await asyncio.to_thread(self._resolve_skill_visibility_target, params)
        if isinstance(target, dict):
            return target
        scope, entity_id, path = target

        add_allow = _coerce_skill_name_list(params.get("add_allow"), "add_allow")
        remove_allow = _coerce_skill_name_list(params.get("remove_allow"), "remove_allow")
        add_deny = _coerce_skill_name_list(params.get("add_deny"), "add_deny")
        remove_deny = _coerce_skill_name_list(params.get("remove_deny"), "remove_deny")
        try:
            visibility = await asyncio.to_thread(
                update_skill_visibility,
                path,
                scope=scope,
                entity_id=entity_id,
                add_allow=add_allow,
                remove_allow=remove_allow,
                add_deny=add_deny,
                remove_deny=remove_deny,
            )
        except FileLockTimeout as exc:
            logger.warning("[SkillVisibility] lock timeout: path=%s error=%s", path, exc)
            return {"success": False, "detail": "可见性文件被占用，请稍后重试。"}
        except OSError as exc:
            logger.warning("[SkillVisibility] update failed: path=%s error=%s", path, exc)
            return {"success": False, "detail": f"写入可见性配置失败: {exc}"}

        enabled, disabled = await asyncio.to_thread(
            self._compose_skill_visibility_for_params,
            params,
            scope,
        )
        return {
            "success": True,
            "scope": scope,
            "id": entity_id,
            "path": str(path),
            "allow": visibility.allow,
            "deny": visibility.deny,
            "enabled_skills": sorted(enabled),
            "disabled_skills": sorted(disabled),
        }

    @staticmethod
    def _skill_taxonomy_runtime(*, model=None):
        from jiuwenswarm.common.symphony_config import configured_skill_roots, load_symphony_config
        from jiuwenswarm.agents.harness.common.tools.skill_retrieval_toolkits import (
            disabled_skills_from_directories, skill_sources_from_directories,
        )
        from jiuwenswarm.runtime.symphony.skill_retrieval import SkillTaxonomyRuntime

        policy = load_symphony_config()
        roots = configured_skill_roots(policy)
        return SkillTaxonomyRuntime(
            config=policy, model=model,
            disabled_capability_ids=lambda: disabled_skills_from_directories(roots),
            source_by_id=lambda: skill_sources_from_directories(roots),
        )

    @staticmethod
    def _skill_retrieval_mode() -> str:
        from jiuwenswarm.common.symphony_config import load_symphony_config

        return "auto" if load_symphony_config().retrieval.use_existing_index else "flat"

    async def handle_skills_retrieval_status(self, params: dict) -> dict:
        """Return the live flat/indexed directory and optional build status."""

        params = params if isinstance(params, dict) else {}
        session_profile = params.get("_session_profile")
        session_profile = session_profile if isinstance(session_profile, dict) else None
        from contextlib import nullcontext
        from types import SimpleNamespace

        from openjiuwen.symphony import SymphonyRuntime
        from openjiuwen.symphony.discovery import CAPABILITY_SEARCH_TOOL_NAME
        from jiuwenswarm.common.config import get_config
        from jiuwenswarm.common.symphony_config import configured_skill_roots, load_symphony_config
        from jiuwenswarm.agents.harness.common.tools.skill_retrieval_toolkits import (
            disabled_skills_from_directories,
            resolve_skill_retrieval_strategy, skill_sources_from_directories,
        )

        config = get_config() or {}

        policy = load_symphony_config(config)
        roots = configured_skill_roots(policy)
        configured_enabled = policy.retrieval.enabled
        enabled = configured_enabled
        settings = policy.retrieval
        visible_documents = ()
        all_count = 0
        installed_enabled_count = 0
        snapshot = SimpleNamespace(estimated_candidate_tokens=0,
                                   candidate_budget_tokens=settings.prompt.candidate_budget_tokens,
                                   all_candidates_included=True)
        artifact = SimpleNamespace(layout="flat", index_state="missing")
        candidate_scale = "small"
        if enabled:
            from jiuwenswarm.runtime.symphony.skill_retrieval.runtime import read_bound_catalog
            from jiuwenswarm.server.runtime.session.history_io import run_history_io

            runtime = SymphonyRuntime(None, policy)

            def read_directory():
                with getattr(runtime.retrieval, "search_initialization", nullcontext)():
                    flat_config = settings.model_copy(update={"use_existing_index": False})
                    complete = runtime.retrieval.bind_search(config=flat_config)
                    total = len(complete.artifact.inventory.items)
                    directory = runtime.retrieval.bind_search(
                        config=flat_config,
                        disabled_capability_ids=lambda: disabled_skills_from_directories(roots),
                        source_by_id=lambda: skill_sources_from_directories(roots),
                    )
                    documents = directory.artifact.inventory.items
                    prompt = directory.prompt_snapshot(refresh=False)
                    scale = "small" if prompt.all_candidates_included else "large"
                    if scale == "large" and settings.use_existing_index:
                        directory = runtime.retrieval.bind_search(
                            config=settings,
                            disabled_capability_ids=lambda: disabled_skills_from_directories(roots),
                            source_by_id=lambda: skill_sources_from_directories(roots),
                        )
                return total, documents, prompt, scale, directory.artifact

            try:
                all_count, visible_documents, snapshot, candidate_scale, artifact = await run_history_io(
                    read_bound_catalog, runtime.retrieval.artifact_root, read_directory,
                )
                installed_enabled_count = len(visible_documents)
            finally:
                await runtime.aclose()
        else:
            from jiuwenswarm.server.runtime.skill.skilldev.state_utils import load_skill_state

            def count_disabled_directory() -> tuple[int, int]:
                identifiers = set()
                for root in roots:
                    state = load_skill_state(skills_dir=root)
                    for key in ("local_skills", "installed_plugins"):
                        items = state.get(key)
                        for item in items if isinstance(items, list) else []:
                            if isinstance(item, dict):
                                identifier = str(
                                    item.get("worker_id") or item.get("dir_name") or item.get("name") or "",
                                ).strip()
                                if identifier:
                                    identifiers.add(identifier)
                return len(identifiers), len(identifiers - set(disabled_skills_from_directories(roots)))

            all_count, installed_enabled_count = await asyncio.to_thread(count_disabled_directory)
        build = await asyncio.to_thread(self._skill_taxonomy_runtime().status,
                                        build_id=str(params.get("build_id") or "") or None)
        profile_scope = "default"
        profile_session_id = ""
        profile_model_name = ""
        pinned_index_revision = ""
        estimated_candidate_tokens = snapshot.estimated_candidate_tokens
        candidate_budget_tokens = snapshot.candidate_budget_tokens
        layout = artifact.layout
        index_state = artifact.index_state
        searchable_count = len(visible_documents)
        profile_recovery_error = ""
        if session_profile is not None:
            profile_scope = "session"
            profile_session_id = str(session_profile.get("session_id") or "")
            profile_model_name = str(session_profile.get("model_name") or "")
            pinned_index_revision = str(
                session_profile.get("pinned_index_revision") or ""
            )
            enabled = configured_enabled and bool(session_profile.get("enabled"))
            if session_profile.get("candidate_scale") in {"small", "large"}:
                candidate_scale = str(session_profile["candidate_scale"])
            estimated_candidate_tokens = max(
                0,
                int(
                    session_profile.get("estimated_candidate_tokens")
                    or estimated_candidate_tokens
                ),
            )
            candidate_budget_tokens = max(
                1,
                int(
                    session_profile.get("candidate_budget_tokens")
                    or candidate_budget_tokens
                ),
            )
            if session_profile.get("layout") in {"flat", "tree"}:
                layout = str(session_profile["layout"])
            if session_profile.get("index_state") in {
                "missing",
                "fresh",
                "stale",
                "not-required",
            }:
                index_state = str(session_profile["index_state"])
            searchable_count = max(
                0,
                int(session_profile.get("searchable_count") or searchable_count),
            )
            profile_recovery_error = str(
                session_profile.get("profile_recovery_error") or ""
            )
        else:
            models = config.get("models") if isinstance(config, dict) else {}
            defaults = models.get("defaults") if isinstance(models, dict) else None
            if isinstance(defaults, list):
                entry = next(
                    (
                        item
                        for item in defaults
                        if isinstance(item, dict) and item.get("is_default") is True
                    ),
                    next((item for item in defaults if isinstance(item, dict)), {}),
                )
                client = entry.get("model_client_config") or {}
                if isinstance(client, dict):
                    profile_model_name = str(client.get("model_name") or "")
        public_index_state = (
            "not-required" if enabled and candidate_scale == "small" else index_state
        )
        requested_strategy = (
            str(session_profile.get("effective_strategy") or "")
            if session_profile is not None
            else ""
        )
        effective_strategy = "legacy"
        if enabled:
            effective_strategy = (
                requested_strategy
                if requested_strategy
                in {"small_full", "large_flat", "indexed", "indexed_stale"}
                else resolve_skill_retrieval_strategy(
                    enabled=True,
                    candidate_scale=candidate_scale,
                    layout=layout,
                    index_state=public_index_state,
                )
            )
        logs = build.get("logs") if isinstance(build.get("logs"), list) else []
        return {
            "enabled": enabled,
            "index_enabled": enabled and settings.use_existing_index,
            "mode": self._skill_retrieval_mode(),
            "candidate_scale": candidate_scale,
            "estimated_candidate_tokens": estimated_candidate_tokens,
            "candidate_budget_tokens": candidate_budget_tokens,
            "effective_strategy": effective_strategy,
            "layout": layout,
            "index_state": public_index_state,
            "index_required": False,
            "index_recommended": False,
            "build_supported": bool(build.get("build_supported")),
            "build_status": str(build.get("status") or "idle"),
            "build_stage": str(build.get("stage") or ""),
            "build_progress": float(build.get("progress") or 0.0),
            "build_message": str(build.get("message") or ""),
            "build_error": str(build.get("error") or ""),
            "build_id": str(build.get("build_id") or ""),
            "core_build_id": str(build.get("core_build_id") or ""),
            "version": str(build.get("version") or ""),
            "build_logs": logs[-50:],
            "index_exists": bool(build.get("index_exists")),
            "fresh": bool(build.get("fresh")),
            "indexed_count": int(build.get("indexed_skill_count", build.get("indexed_count")) or 0),
            "installed_count": all_count,
            "installed_enabled_count": installed_enabled_count,
            "searchable_count": searchable_count,
            "tool_name": CAPABILITY_SEARCH_TOOL_NAME,
            "profile_scope": profile_scope,
            "profile_session_id": profile_session_id,
            "profile_model_name": profile_model_name,
            "pinned_index_revision": pinned_index_revision,
            "profile_recovery_error": profile_recovery_error,
        }

    async def handle_skills_retrieval_index_build(self, params: dict) -> dict:
        """Explicitly start Symphony's background taxonomy builder."""

        status = await self.handle_skills_retrieval_status(params)
        from jiuwenswarm.common.config import get_config
        from jiuwenswarm.agents.harness.common.tools.skill_retrieval_toolkits import (
            is_skill_retrieval_enabled,
        )

        config = get_config() or {}
        if not is_skill_retrieval_enabled(config):
            return {
                "success": False,
                "error_code": "skill_retrieval_disabled",
                "effective_strategy": "legacy",
                "build_status": status["build_status"],
                "detail": "Enable Skill retrieval before building its taxonomy.",
            }
        # In-flight checks deliberately omit the budget to avoid a second catalog scan.
        pending = status["build_status"] == "running" and status["build_stage"] in {"queued", "checking"}
        if not pending and not status["build_supported"]:
            return {
                "success": False,
                "error_code": "skill_index_not_needed",
                "effective_strategy": status["effective_strategy"],
                "build_status": status["build_status"],
                "detail": (
                    "The combined Skill and expert metadata fits below the configured "
                    "threshold; no taxonomy build is needed."
                ),
            }

        raw_force = (params or {}).get("force", False)
        force = (
            raw_force.strip().lower() in {"1", "true", "yes", "on"}
            if isinstance(raw_force, str)
            else bool(raw_force)
        )
        try:
            from jiuwenswarm.common.symphony_config import load_symphony_config
            from jiuwenswarm.runtime.symphony.service import get_swarm_symphony_service

            if pending:
                payload = self._skill_taxonomy_runtime().start_build(force=force, pending_id=status["build_id"])
            else:
                model = None
                try:
                    model = get_swarm_symphony_service().runtime().model
                except (RuntimeError, ValueError):
                    if not load_symphony_config(config).retrieval.index_build.task.allow_fallback_tree:
                        raise
                payload = self._skill_taxonomy_runtime(model=model).start_build(force=force)
        except Exception as exc:
            logger.exception("Unable to start Skill taxonomy build")
            return {
                "success": False,
                "mode": self._skill_retrieval_mode(),
                "effective_strategy": status["effective_strategy"],
                "build_status": "failed",
                "detail": str(exc),
            }
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        return {
            "success": bool(payload.get("success")),
            "background": bool(payload.get("success")),
            "mode": self._skill_retrieval_mode(),
            "effective_strategy": status["effective_strategy"],
            "build_status": str(data.get("state") or "running"),
            "build_id": str(data.get("build_id") or ""),
            "detail": str(payload.get("result") or ""),
        }

    async def handle_skills_retrieval_index_cancel(self, params: dict) -> dict:
        """Cancel the taxonomy builder without touching its previous index.

        Cancellation remains available after either switch is disabled because
        it is cleanup, not taxonomy construction or consumption.
        """

        build_id = str((params or {}).get("build_id") or "").strip() or None
        try:
            payload = await self._skill_taxonomy_runtime().cancel(build_id=build_id)
        except Exception as exc:
            logger.exception("Unable to cancel Skill taxonomy build")
            return {
                "success": False,
                "mode": self._skill_retrieval_mode(),
                "build_status": "failed",
                "build_id": build_id or "",
                "detail": str(exc),
            }
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        return {
            "success": bool(payload.get("success")),
            "mode": self._skill_retrieval_mode(),
            "build_status": str(data.get("state") or "idle"),
            "build_id": str(data.get("build_id") or ""),
            "detail": str(payload.get("result") or ""),
        }

    async def handle_skills_retrieval_search(self, params: dict) -> dict:
        """Search installed Skills through the same directory Tool used by Agents."""
        from jiuwenswarm.agents.harness.common.tools.skill_retrieval_toolkits import (
            SkillRetrievalToolkit, disabled_skills_from_directories,
            skill_sources_from_directories,
        )

        query = str((params or {}).get("query") or "").strip()
        if not query:
            return {
                "success": False,
                "mode": self._skill_retrieval_mode(),
                "detail": "query must not be empty",
                "matches": [],
            }
        from jiuwenswarm.common.config import get_config
        from jiuwenswarm.common.symphony_config import configured_skill_roots, load_symphony_config

        config = get_config() or {}

        policy = load_symphony_config(config)
        if not policy.retrieval.enabled:
            return {"success": False, "mode": self._skill_retrieval_mode(),
                    "error_code": "skill_retrieval_disabled", "matches": [],
                    "detail": "Enable Skill retrieval before searching its directory."}
        roots = configured_skill_roots(policy)
        toolkit = await SkillRetrievalToolkit.create_async(
            lambda: SkillRetrievalToolkit(
                skill_directories=roots, config_base=config,
                disabled_skills=lambda: disabled_skills_from_directories(roots),
                source_by_name=lambda: skill_sources_from_directories(roots),
            )
        )
        try:
            result = await toolkit.runtime.retrieval.search(query=query, type="skill", top_k=10)
        finally:
            await toolkit.aclose()
        diagnostics = dict(result.detailed_output)
        return {
            "success": not bool(diagnostics.get("error")),
            "mode": self._skill_retrieval_mode(),
            "query": query,
            "result": str(result),
            "detailed_output": diagnostics,
        }

    async def handle_skills_retrieval_tree(self, params: dict) -> dict:
        """Keep the legacy tree-view RPC closed; Agents browse with list."""

        del params
        return {
            "success": False,
            "mode": self._skill_retrieval_mode(),
            "unsupported": True,
            "tree_supported": False,
            "nodes": [],
            "detail": 'Browse the Skill taxonomy with capability_search, type=["skill"] and operation=list.',
        }

    @staticmethod
    async def handle_skills_graph_build(params: dict) -> dict:
        """Start a background Skill Graph build."""
        from jiuwenswarm.runtime.symphony.service import get_swarm_symphony_service

        value = (params or {}).get("force", False)
        force = (
            value.strip().lower() in {"1", "true", "yes", "on"}
            if isinstance(value, str)
            else bool(value)
        )
        return await get_swarm_symphony_service().start_refresh_graph(force=force)

    @staticmethod
    async def handle_skills_graph_status(params: dict) -> dict:
        """Return build progress, including graph freshness unless progress_only is true."""
        from jiuwenswarm.runtime.symphony.service import get_swarm_symphony_service

        service = get_swarm_symphony_service()
        if (params or {}).get("progress_only") is True:
            return await service.graph_build_progress()
        return await service.graph_status()

    @staticmethod
    async def handle_skills_graph_get(params: dict) -> dict:
        """Return the current published Skill Graph."""
        from jiuwenswarm.runtime.symphony.service import get_swarm_symphony_service

        del params
        return await get_swarm_symphony_service().graph()

    @staticmethod
    async def handle_skills_graph_cancel(params: dict) -> dict:
        """Cancel the active Skill Graph build while retaining checkpoints."""
        from jiuwenswarm.runtime.symphony.service import get_swarm_symphony_service

        del params
        return await get_swarm_symphony_service().cancel_build()

    @staticmethod
    async def handle_skills_experience_list(params: dict) -> dict:
        """List retained Symphony experience candidates."""
        from jiuwenswarm.runtime.symphony.service import get_swarm_symphony_service

        del params
        return get_swarm_symphony_service().list_experience_candidates()

    @staticmethod
    async def handle_skills_experience_request(params: dict) -> dict:
        """Re-open one retained candidate through the normal approval prompt."""
        from jiuwenswarm.runtime.symphony.experience import _parse_recipe_reference
        from jiuwenswarm.runtime.symphony.service import get_swarm_symphony_service

        allowed = {
            "recipe_id",
            "recipe_version",
            "_session_id",
            "_channel_id",
        }
        if any(key not in allowed for key in params):
            return {"success": False, "reason": "invalid_parameters"}
        try:
            recipe_id, recipe_version = _parse_recipe_reference(
                params.get("recipe_id"), params.get("recipe_version")
            )
        except ValueError as exc:
            return {"success": False, "reason": str(exc)}
        return await get_swarm_symphony_service().request_experience_candidate(
            recipe_id=recipe_id,
            recipe_version=recipe_version,
            session_id=str(params.get("_session_id") or ""),
            channel_id=str(params.get("_channel_id") or "") or None,
        )

    async def handle_skills_evolution_status(self, params: dict) -> dict:
        """检查某个 skill 是否存在 evolutions.json."""
        name = str(params.get("name") or "").strip()
        if not name:
            raise ValueError("缺少参数: name")
        try:
            name = _safe_path_name(name, "skill")
        except ValueError as exc:
            _log_rejected_name("skills.evolution.status", "skill", name, exc)
            raise ValueError(str(exc)) from exc
        self._ensure_skillpack_operation_supported(name, "skills.evolution.status")
        evo_path = self._get_skill_evolution_path(name)
        skill_dir = evo_path.parent if evo_path is not None else None
        return {
            "name": name,
            "exists": _has_effective_evolutions(skill_dir),
        }

    async def handle_skills_evolution_get(self, params: dict) -> dict:
        """获取某个 skill 的 evolutions.json 内容（重点返回 entries）."""
        name = str(params.get("name") or "").strip()
        if not name:
            raise ValueError("缺少参数: name")
        try:
            name = _safe_path_name(name, "skill")
        except ValueError as exc:
            _log_rejected_name("skills.evolution.get", "skill", name, exc)
            raise ValueError(str(exc)) from exc

        self._ensure_skillpack_operation_supported(name, "skills.evolution.get")

        evo_path = self._get_skill_evolution_path(name)
        if evo_path is None or not _is_file_long(evo_path):
            return self._normalize_evolution_get_payload(
                name=name,
                exists=False,
                valid=True,
                raw=None,
            )

        try:
            raw = json.loads(_read_text_long(evo_path))
            evo_file = EvolutionFile.from_dict(raw)
            return self._normalize_evolution_get_payload(
                name=name,
                exists=True,
                valid=True,
                raw=evo_file.to_dict(),
            )
        except Exception as exc:
            logger.warning("读取 evolutions.json 失败: skill=%s error=%s", name, exc)
            return self._normalize_evolution_get_payload(
                name=name,
                exists=True,
                valid=False,
                raw=None,
                detail="evolutions.json 格式错误或读取失败",
            )

    @staticmethod
    def _normalize_evolution_get_payload(
        *,
        name: str,
        exists: bool,
        valid: bool,
        raw: dict[str, Any] | None,
        detail: str | None = None,
    ) -> dict[str, Any]:
        """规范化 EvolutionLog 响应字段."""
        data = dict(raw) if isinstance(raw, dict) else {}
        skill_id = data.get("skill_id")
        if not isinstance(skill_id, str) or not skill_id.strip():
            skill_id = name
        else:
            skill_id = skill_id.strip()

        version_raw = data.get("version")
        # version 为 EvolutionLog 数据结构版本，须为非空字符串；缺省/非法时回落为 "1.0.0"
        if isinstance(version_raw, str) and version_raw.strip():
            version = version_raw.strip()
        else:
            version = "1.0.0"

        updated_at_raw = data.get("updated_at")
        updated_at = (
            str(updated_at_raw).strip()
            if isinstance(updated_at_raw, str) and updated_at_raw.strip()
            else ""
        )

        entries_out: list[dict[str, Any]] = []
        entries = data.get("entries")
        if isinstance(entries, list):
            for item in entries:
                if not isinstance(item, dict):
                    continue
                try:
                    entry = EvolutionEntry.from_dict(item).to_dict()
                except Exception:
                    continue
                # 可选字段仅非空时保留
                for opt_key in ("skill_version", "summary"):
                    val = entry.get(opt_key)
                    if val is None or (isinstance(val, str) and not val.strip()):
                        entry.pop(opt_key, None)
                change = entry.get("change")
                if isinstance(change, dict):
                    for opt_key in (
                        "skip_reason",
                        "merge_target",
                        "script_filename",
                        "script_language",
                        "script_purpose",
                    ):
                        val = change.get(opt_key)
                        if val is None or (isinstance(val, str) and not str(val).strip()):
                            change.pop(opt_key, None)
                usage = entry.get("usage_stats")
                if isinstance(usage, dict):
                    for opt_key in ("last_presented_at", "last_evaluated_at"):
                        val = usage.get(opt_key)
                        if val is None or (isinstance(val, str) and not str(val).strip()):
                            usage.pop(opt_key, None)
                entries_out.append(entry)

        out: dict[str, Any] = {
            "name": name,
            "exists": bool(exists),
            "valid": bool(valid),
            "skill_id": skill_id,
            "version": version,
            "updated_at": updated_at,
            "entries": entries_out,
        }
        if detail:
            out["detail"] = detail
        elif not valid and "detail" not in out:
            out["detail"] = "evolutions.json 格式错误或读取失败"
        return out

    async def handle_skills_evolution_save(self, params: dict) -> dict:
        """保存某个 skill 的 evolutions.json 条目列表.

        无版本 Skill 只写 workspace；存在默认版本时，同一可回滚流程中同步
        更新默认版本副本中的 ``evolutions.json``，不改变产品版本号。
        """
        name = str(params.get("name") or "").strip()
        if not name:
            raise ValueError("缺少参数: name")
        try:
            name = _safe_path_name(name, "skill")
        except ValueError as exc:
            _log_rejected_name("skills.evolution.save", "skill", name, exc)
            raise ValueError(str(exc)) from exc

        self._ensure_skillpack_operation_supported(name, "skills.evolution.save")

        skill_dir = self._resolve_local_skill_dir(name)
        if skill_dir is None:
            raise SkillRpcError(ERROR_SKILL_NOT_FOUND, f"未找到 skill: {name}")
        if self._is_builtin_skill(name, self._get_installed_plugins(), skill_dir):
            raise SkillRpcError("SKILL_BUILTIN_READ_ONLY", f"内置 Skill 不可保存经验: {name}")

        entries = params.get("entries")
        if not isinstance(entries, list):
            raise ValueError("参数 entries 必须是数组")

        normalized_entries: list[EvolutionEntry] = []
        for idx, item in enumerate(entries):
            if not isinstance(item, dict):
                raise ValueError(f"entries[{idx}] 必须是对象")
            entry_id = str(item.get("id") or "").strip()
            content = item.get("change", {}).get("content") if isinstance(item.get("change"), dict) else None
            if not entry_id:
                raise ValueError(f"entries[{idx}].id 不能为空")
            if not isinstance(content, str):
                raise ValueError(f"entries[{idx}].change.content 必须是字符串")
            normalized_entries.append(EvolutionEntry.from_dict(item))

        evo_path = skill_dir / _EVOLUTION_FILENAME
        evo_file = EvolutionFile.empty(skill_id=name)
        if _is_file_long(evo_path):
            try:
                current = json.loads(_read_text_long(evo_path))
                evo_file = EvolutionFile.from_dict(current)
            except Exception as exc:
                logger.warning("读取原 evolutions.json 失败，将以新内容覆盖: skill=%s error=%s", name, exc)

        evo_file.entries = normalized_entries
        evo_file.updated_at = datetime.now(timezone.utc).isoformat()
        if not evo_file.skill_id:
            evo_file.skill_id = name

        payload_text = json.dumps(evo_file.to_dict(), ensure_ascii=False, indent=2)
        default_version = None
        try:
            default_version = get_current_version(skill_dir)
        except SkillArchiveError as exc:
            raise SkillRpcError(exc.code, exc.message) from exc

        workspace_backup: str | None = None
        version_evo_path: Path | None = None
        version_backup: str | None = None
        version_existed = False

        try:
            if _is_file_long(evo_path):
                workspace_backup = _read_text_long(evo_path)
            _mkdir_long(evo_path.parent)
            _write_text_long(evo_path, payload_text)

            if default_version:
                content_root = resolve_version_content_root(skill_dir, default_version)
                version_evo_path = content_root / _EVOLUTION_FILENAME
                version_existed = _is_file_long(version_evo_path)
                if version_existed:
                    version_backup = _read_text_long(version_evo_path)
                _mkdir_long(version_evo_path.parent)
                _write_text_long(version_evo_path, payload_text)
                touch_version_metadata(skill_dir, default_version)
        except Exception as exc:
            # 可回滚：恢复 workspace 与默认版本副本
            try:
                if workspace_backup is None:
                    if _exists_long(evo_path):
                        _unlink_long(evo_path)
                else:
                    _write_text_long(evo_path, workspace_backup)
                if version_evo_path is not None:
                    if not version_existed:
                        if _exists_long(version_evo_path):
                            _unlink_long(version_evo_path)
                    elif version_backup is not None:
                        _write_text_long(version_evo_path, version_backup)
            except Exception:
                logger.warning("evolution.save 回滚失败: skill=%s", name, exc_info=True)
            if isinstance(exc, SkillArchiveError):
                raise SkillRpcError(exc.code, exc.message) from exc
            raise RuntimeError(f"保存经验失败: {exc}") from exc

        self._notify_asset_scan_operation()
        return {
            "success": True,
            "name": name,
            "entry_count": len(evo_file.entries),
            "updated_at": evo_file.updated_at,
        }

    async def handle_skills_marketplace_list(self, params: dict) -> dict:
        """列出已配置的 marketplace 源.

        返回格式符合前端期望：name, url, install_location?, last_updated?
        """
        marketplaces = self._get_marketplaces()
        # 为每个 marketplace 添加前端期望的可选字段
        result = []
        for m in marketplaces:
            item = {
                "name": m.get("name", ""),
                "url": m.get("url", ""),
                "enabled": bool(m.get("enabled", True)),
                "install_location": m.get("install_location"),
                "last_updated": m.get("last_updated"),
            }
            result.append(item)
        return {"marketplaces": result}

    async def handle_skills_install(self, params: dict) -> dict:
        """安装 marketplace 中的 skill.

        params:
            spec: "plugin_name@marketplace_name"
            force: bool (可选, 默认 False)
        """
        spec = params.get("spec", "")
        force = params.get("force", False)

        if "@" not in spec:
            # Bare skill name — check if it matches a builtin skill
            try:
                safe_name = _safe_path_name(spec, "skill")
            except ValueError as exc:
                _log_rejected_name("skills.install", "skill", spec, exc)
                return {"success": False, "detail": str(exc)}
            if self._resolve_builtin_skill_source_dir(safe_name) is not None:
                return await self.handle_skills_install_builtin({"name": safe_name})
            return {"success": False, "detail": "spec 格式应为 skill@marketplace，内置技能可直接使用名称安装"}

        plugin_name, marketplace_name = spec.rsplit("@", 1)
        if not plugin_name or not marketplace_name:
            return {"success": False, "detail": "plugin 或 marketplace 名称为空"}
        try:
            plugin_name = _safe_path_name(plugin_name, "plugin")
            marketplace_name = _safe_path_name(marketplace_name, "marketplace")
        except ValueError as exc:
            _log_rejected_name("skills.install", "plugin/marketplace", spec, exc)
            return {"success": False, "detail": str(exc)}

        if marketplace_name == "builtin":
            return await self.handle_skills_install_builtin({"name": plugin_name})

        conflict = builtin_catalog_name_conflict(self._skills_dir, plugin_name)
        if conflict:
            return {
                "success": False,
                "code": ERROR_SKILL_IS_BUILTIN,
                "detail": conflict,
                "detail_key": "skills.errors.builtinCapability",
                "detail_params": {"name": plugin_name},
            }

        # 查找 marketplace 配置
        marketplace = None
        for m in self._get_marketplaces():
            if m.get("name") == marketplace_name:
                marketplace = m
                break
        if marketplace is None:
            return {"success": False, "detail": f"未找到 marketplace: {marketplace_name}"}

        git_url = marketplace.get("url", "")
        if not git_url:
            return {"success": False, "detail": f"marketplace {marketplace_name} 缺少 url"}

        # 确保 marketplace 仓库已 clone
        repo_dir = _safe_child_path(self._marketplace_dir, marketplace_name, "marketplace")
        if _exists_long(repo_dir):
            await self._git_pull(repo_dir)
        else:
            commit = await self._git_clone(git_url, repo_dir)
            if commit is None:
                return {"success": False, "detail": f"git clone 失败: {git_url}"}

        # 在仓库中查找 plugin 目录
        plugin_src = repo_dir / "skills" / plugin_name

        # 兼容单skill模式
        if not _is_dir_long(plugin_src):
            plugin_src = repo_dir
        if not _is_dir_long(plugin_src):
            return {"success": False, "detail": f"在 marketplace 仓库中未找到 plugin: {plugin_name}"}

        md = self._try_find_skill_file(plugin_src)
        if md is None:
            return {"success": False, "detail": f"plugin {plugin_name} 缺少 SKILL.md"}

        conflict = builtin_catalog_name_conflict(self._skills_dir, plugin_name)
        if conflict:
            return {
                "success": False,
                "code": ERROR_SKILL_IS_BUILTIN,
                "detail": conflict,
                "detail_key": "skills.errors.builtinCapability",
                "detail_params": {"name": plugin_name},
            }

        # 复制到本地 skills 目录
        dest = _safe_child_path(self._skills_dir, plugin_name, "skill")
        if _exists_long(dest):
            if not force:
                return {"success": False, "detail": f"skill {plugin_name} 已存在"}
            _safe_rmtree(dest)
        _copytree_long(plugin_src, dest)

        # 解析元数据并记录（添加 installed_at 时间戳）
        meta = self._parse_skill_md(self._try_find_skill_file(dest)) or {}
        commit_hash = await self._git_get_commit(repo_dir)
        self._add_installed_plugin(
            {
                "name": plugin_name,
                "marketplace": marketplace_name,
                "version": meta.get("version", ""),
                "commit": commit_hash or "",
                "source": marketplace_name,
                "installed_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        await self._refresh_agent_data_indexes_async()
        self._notify_asset_scan_operation()

        return {"success": True}

    async def handle_skills_install_builtin(self, params: dict) -> dict:
        """安装内置技能.

        params:
            name: skill 名称
        """
        name = params.get("name", "")
        if not name:
            return {"success": False, "detail": "缺少参数: name"}
        try:
            name = _safe_path_name(name, "skill")
        except ValueError as exc:
            _log_rejected_name("skills.install_builtin", "skill", name, exc)
            return {"success": False, "detail": str(exc)}

        # 内置安装只能安装总目录或其顶层内置技能。总目录成员必须通过
        # workswarm-builtin 使用，不能复制成独立技能；企业版自动安装直接
        # 调用 _install_builtin_skill_sync，不受此入口限制。
        ready = self._catalog_capability_ready(self._skills_dir, name)
        if ready is not None:
            return ready
        conflict = builtin_catalog_member_conflict(self._skills_dir, name)
        if conflict is None:
            conflict = builtin_catalog_member_conflict(get_builtin_skills_dir(), name)
        if conflict:
            return {
                "success": False,
                "code": ERROR_SKILL_IS_BUILTIN,
                "detail": conflict,
                "detail_key": "skills.errors.builtinCapability",
                "detail_params": {"name": name},
            }

        return await asyncio.to_thread(self._install_builtin_skill_sync, name)

    @staticmethod
    def _catalog_capability_ready(skills_dir: Path, name: str) -> dict[str, Any] | None:
        """Return success when the installed catalog already provides this capability."""
        if not catalog_capability_available(skills_dir, name):
            return None
        return {
            "success": True,
            "already_available": True,
            "skill": {"name": BUILTIN_CATALOG_NAME, "capability": name},
        }

    @staticmethod
    def _normalize_online_search_identifier(source: str, identifier: str) -> str:
        """Build a source-scoped identity key for conservative deduplication."""
        value = str(identifier or "").strip()
        if not value:
            return f"{source}:"
        parsed = urlparse(value)
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            scheme = "https" if parsed.hostname and parsed.hostname.lower() == "github.com" else parsed.scheme.lower()
            host = parsed.netloc.lower()
            path = parsed.path.rstrip("/") or "/"
            return f"{source}:url:{scheme}://{host}{path}"
        return f"{source}:{value.casefold()}"

    @staticmethod
    def _classify_team_skill_plugin_type(plugin_type: Any) -> bool | None:
        """Map source-specific plugin types to the stable API classification."""
        normalized = str(plugin_type or "").strip().casefold()
        if normalized in _TEAM_SKILL_PLUGIN_TYPES:
            return True
        if normalized in _SINGLE_SKILL_PLUGIN_TYPES:
            return False
        return None

    @staticmethod
    def _normalize_online_search_item(source: str, item: dict[str, Any], rank: int) -> dict[str, Any]:
        if source == "skillnet":
            name = str(item.get("skill_name") or item.get("name") or "").strip()
            display_name = str(item.get("display_name") or name).strip() or name
            description = str(item.get("skill_description") or item.get("description") or "").strip()
            identifier = str(item.get("skill_url") or item.get("url") or "").strip()
            version = ""
            author = str(item.get("author") or "").strip()
            native_score = item.get("score")
            if native_score is None:
                native_score = item.get("stars")
            category = str(item.get("category") or "").strip()
            updated_at = 0
            is_team_skill = False
        elif source == "clawhub":
            name = str(item.get("slug") or item.get("name") or "").strip()
            display_name = str(item.get("display_name") or name).strip() or name
            description = str(item.get("summary") or "").strip()
            identifier = str(item.get("slug") or "").strip()
            version = str(item.get("version") or "").strip()
            owner_handle = str(item.get("owner_handle") or "").strip()
            # ClawHub download needs ownerHandle when the same slug has multiple publishers.
            author = owner_handle
            native_score = item.get("score")
            category = ""
            updated_at = item.get("updated_at") or 0
            is_team_skill = False
        elif source == "teamskillshub":
            identifier = str(item.get("asset_id") or item.get("identifier") or "").strip()
            name = str(item.get("name") or identifier).strip() or identifier
            display_name = str(item.get("display_name") or name).strip() or name
            description = str(item.get("summary") or item.get("description") or "").strip()
            version = str(item.get("version") or item.get("latest_version") or "").strip()
            author = str(item.get("author") or item.get("publisher_name") or "").strip()
            native_score = item.get("native_score")
            if native_score is None:
                native_score = item.get("install_count")
            category = str(item.get("category") or item.get("category_name") or "").strip()
            updated_at = item.get("updated_at") or item.get("update_time") or 0
            raw_team_skill = item.get("is_team_skill")
            if isinstance(raw_team_skill, bool):
                is_team_skill = raw_team_skill
            else:
                classified = SkillManager._classify_team_skill_plugin_type(item.get("plugin_type"))
                if classified is None:
                    raise ValueError(
                        "unsupported teamskillshub plugin_type: "
                        f"{item.get('plugin_type')!r}"
                    )
                is_team_skill = classified
        else:
            raise ValueError(f"unsupported online search source: {source}")

        normalized: dict[str, Any] = {
            "source": source,
            "name": name,
            "display_name": display_name,
            "description": description,
            "identifier": identifier,
            "version": version,
            "author": author,
            "is_team_skill": is_team_skill,
            "native_score": native_score,
            "category": category,
            "updated_at": updated_at,
            "source_rank": rank,
            "fusion_score": 1.0 / (_ONLINE_SEARCH_RRF_K + rank),
            "matched_sources": [
                {
                    "source": source,
                    "identifier": identifier,
                    "source_rank": rank,
                }
            ],
        }
        if source == "clawhub":
            normalized["owner_handle"] = owner_handle
            if owner_handle:
                normalized["matched_sources"][0]["owner_handle"] = owner_handle
        if source == "teamskillshub" and item.get("skill_type") == "skillpack":
            normalized["skill_type"] = "skillpack"
        return normalized

    @staticmethod
    def _online_search_native_score_value(item: dict[str, Any]) -> float:
        raw = item.get("native_score")
        if raw is None:
            return float("-inf")
        try:
            return float(raw)
        except (TypeError, ValueError):
            return float("-inf")

    @classmethod
    def _online_search_item_preferred(
        cls,
        candidate: dict[str, Any],
        incumbent: dict[str, Any],
    ) -> bool:
        """Prefer better source_rank, then higher native_score; keep incumbent on ties."""
        cand_rank = int(candidate.get("source_rank") or 0)
        inc_rank = int(incumbent.get("source_rank") or 0)
        if cand_rank != inc_rank:
            return cand_rank < inc_rank
        cand_score = cls._online_search_native_score_value(candidate)
        inc_score = cls._online_search_native_score_value(incumbent)
        if cand_score != inc_score:
            return cand_score > inc_score
        return False

    @staticmethod
    def _online_search_presentation_key(item: dict[str, Any]) -> str | None:
        """Collapse key for visually identical plaza cards (same title + blurb)."""
        display = str(item.get("display_name") or item.get("name") or "").strip().casefold()
        description = str(item.get("description") or "").strip().casefold()
        if not display or not description:
            return None
        return f"{display}\0{description}"

    @classmethod
    def _online_search_presentation_preferred(
        cls,
        candidate: dict[str, Any],
        incumbent: dict[str, Any],
    ) -> bool:
        cand_fs = float(candidate.get("fusion_score") or 0.0)
        inc_fs = float(incumbent.get("fusion_score") or 0.0)
        if cand_fs != inc_fs:
            return cand_fs > inc_fs
        return cls._online_search_item_preferred(candidate, incumbent)

    @classmethod
    def _merge_online_search_duplicate(
        cls,
        existing: dict[str, Any],
        item: dict[str, Any],
        *,
        prefer_presentation: bool = False,
    ) -> dict[str, Any]:
        fusion_score = float(existing["fusion_score"]) + float(item["fusion_score"])
        matched_sources = list(existing["matched_sources"]) + list(item["matched_sources"])
        source_rank = min(int(existing["source_rank"]), int(item["source_rank"]))
        preferred = (
            cls._online_search_presentation_preferred(item, existing)
            if prefer_presentation
            else cls._online_search_item_preferred(item, existing)
        )
        winner = item if preferred else existing
        winner["fusion_score"] = fusion_score
        winner["matched_sources"] = matched_sources
        winner["source_rank"] = source_rank
        return winner

    @classmethod
    def _collapse_online_search_by_presentation(
        cls,
        items: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Fold cards that share the same display_name + description (any identifier/source)."""
        collapsed: dict[str, dict[str, Any]] = {}
        passthrough: list[dict[str, Any]] = []
        for item in items:
            key = cls._online_search_presentation_key(item)
            if key is None:
                passthrough.append(item)
                continue
            existing = collapsed.get(key)
            if existing is None:
                collapsed[key] = item
                continue
            collapsed[key] = cls._merge_online_search_duplicate(
                existing, item, prefer_presentation=True
            )
        return list(collapsed.values()) + passthrough

    @classmethod
    def _aggregate_online_search_results(
        cls,
        query: str,
        source_results: dict[str, list[dict[str, Any]]],
        limit: int,
    ) -> list[dict[str, Any]]:
        merged: dict[str, dict[str, Any]] = {}
        for source in sorted(source_results, key=lambda value: _ONLINE_SEARCH_SOURCE_ORDER.get(value, 99)):
            for rank, raw_item in enumerate(source_results[source], start=1):
                if not isinstance(raw_item, dict):
                    continue
                try:
                    item = cls._normalize_online_search_item(source, raw_item, rank)
                except ValueError as exc:
                    logger.warning("忽略无法归一化的在线技能结果: source=%s error=%s", source, exc)
                    continue
                if not item["identifier"] and not item["name"]:
                    continue
                # ClawHub: collapse same slug across publishers; keep best owner for install.
                identity_value = item["identifier"] or item["name"]
                identity = cls._normalize_online_search_identifier(source, identity_value)
                existing = merged.get(identity)
                if existing is None:
                    merged[identity] = item
                    continue
                merged[identity] = cls._merge_online_search_duplicate(existing, item)

        items = cls._collapse_online_search_by_presentation(list(merged.values()))
        normalized_query = query.strip().casefold()
        for item in items:
            item["exact_match"] = normalized_query in {
                str(item.get("name") or "").strip().casefold(),
                str(item.get("display_name") or "").strip().casefold(),
                str(item.get("identifier") or "").strip().casefold(),
            }
            item["matched_source_count"] = len(
                {entry.get("source") for entry in item.get("matched_sources", []) if entry.get("source")}
            )

        items.sort(
            key=lambda item: (
                not bool(item.get("exact_match")),
                -float(item.get("fusion_score") or 0.0),
                -int(item.get("matched_source_count") or 0),
                int(item.get("source_rank") or 0),
                _ONLINE_SEARCH_SOURCE_ORDER.get(str(item.get("source") or ""), 99),
                str(item.get("identifier") or ""),
            )
        )
        return items[:limit]

    async def handle_skills_online_search(self, params: dict) -> dict:
        """Search every currently available third-party source for Skills Marketplace."""
        params = params or {}
        query = str(params.get("query") if params.get("query") is not None else params.get("q", "")).strip()
        if not query:
            return {
                "success": False,
                "partial": False,
                "items": [],
                "sources": [],
                "detail": "缺少参数: query",
            }
        try:
            limit = int(params.get("limit", 20))
        except (TypeError, ValueError):
            return {
                "success": False,
                "partial": False,
                "items": [],
                "sources": [],
                "detail": "参数 limit 必须是整数",
            }
        limit = min(max(limit, 1), 50)
        calls: list[tuple[str, Awaitable[dict[str, Any]]]] = [
            (
                "teamskillshub",
                self.handle_skills_team_skills_hub_search(
                    {
                        "q": query,
                        "limit": limit,
                        "cache_mode": params.get("cache_mode"),
                        "refresh": params.get("refresh", False),
                    }
                ),
            )
        ]
        source_statuses: list[dict[str, Any]] = []
        if self._get_clawhub_token():
            calls.append(
                (
                    "clawhub",
                    self.handle_skills_clawhub_search({"q": query, "limit": limit}),
                )
            )
        else:
            source_statuses.append(
                {
                    "source": "clawhub",
                    "status": "skipped",
                    "count": 0,
                    "detail_key": "skills.clawhub.errors.tokenNotConfigured",
                }
            )

        payloads = await asyncio.gather(
            *(asyncio.wait_for(call, timeout=_ONLINE_SEARCH_SOURCE_TIMEOUT) for _, call in calls),
            return_exceptions=True,
        )
        hub_cache = None
        source_results: dict[str, list[dict[str, Any]]] = {}
        for (source, _), payload in zip(calls, payloads):
            if isinstance(payload, asyncio.CancelledError):
                raise payload
            if isinstance(payload, Exception):
                logger.error("在线技能聚合搜索失败: source=%s error=%s", source, payload)
                status: dict[str, Any] = {"source": source, "status": "error", "count": 0}
                if isinstance(payload, TimeoutError):
                    status["detail_key"] = "skills.onlineSearch.sourceTimeout"
                else:
                    status["detail"] = str(payload)[:500]
                source_statuses.append(status)
                continue
            if source == "teamskillshub" and payload.get("cache") is not None:
                hub_cache = payload["cache"]
            if not payload.get("success"):
                source_statuses.append(
                    {
                        "source": source,
                        "status": "error",
                        "count": 0,
                        "detail": str(payload.get("detail") or "")[:500],
                        "detail_key": payload.get("detail_key"),
                    }
                )
                continue
            skills = [item for item in payload.get("skills", []) if isinstance(item, dict)]
            source_results[source] = skills
            source_statuses.append({"source": source, "status": "success", "count": len(skills)})

        source_statuses.sort(key=lambda item: _ONLINE_SEARCH_SOURCE_ORDER.get(str(item.get("source") or ""), 99))
        any_success = any(item.get("status") == "success" for item in source_statuses)
        any_error = any(item.get("status") == "error" for item in source_statuses)
        return {
            "success": any_success or not any_error,
            "partial": any_success and any_error,
            "query": query,
            "items": self._aggregate_online_search_results(query, source_results, limit),
            "sources": source_statuses,
            **({"cache": hub_cache} if hub_cache is not None else {}),
        }

    async def handle_skills_online_search_install(self, params: dict) -> dict:
        """统一安装在线搜索/广场结果：按 source 转发到既有安装实现.

        params:
            source: teamskillshub | clawhub | skillnet；缺省按 teamskillshub
            identifier: hub asset_id / clawhub slug / skillnet url
            force: bool
            owner_handle: clawhub 可选
            display_name: teamskillshub / clawhub 可选（市场展示名，写入 local_skills）
            url: skillnet 可选；缺省用 identifier
        """
        params = params or {}
        source = str(params.get("source") or "teamskillshub").strip().casefold()
        identifier = str(
            params.get("identifier")
            if params.get("identifier") is not None
            else params.get("asset_id") or params.get("slug") or params.get("url") or ""
        ).strip()
        if not identifier:
            return {"success": False, "detail": "缺少参数: identifier"}

        force = bool(params.get("force", False))
        if source in {"teamskillshub", "swarmskillshub"}:
            hub_payload: dict[str, Any] = {
                "asset_id": identifier,
                "force": force,
            }
            if params.get("version") is not None:
                hub_payload["version"] = params["version"]
            if params.get("market_url") is not None:
                hub_payload["market_url"] = params["market_url"]
            for key in ("plan_id", "confirmed", "expected_skill_type"):
                if key in params:
                    hub_payload[key] = params[key]
            display_name = str(params.get("display_name") or "").strip()
            if display_name:
                hub_payload["display_name"] = display_name
            return await self.handle_skills_team_skills_hub_install(hub_payload)
        if source == "clawhub":
            payload: dict[str, Any] = {
                "slug": identifier,
                "force": force,
            }
            owner_handle = str(params.get("owner_handle") or "").strip()
            display_name = str(params.get("display_name") or "").strip()
            if owner_handle:
                payload["owner_handle"] = owner_handle
            if display_name:
                payload["display_name"] = display_name
            if params.get("version") is not None:
                payload["version"] = params.get("version")
            if params.get("tag") is not None:
                payload["tag"] = params.get("tag")
            return await self.handle_skills_clawhub_download(payload)
        if source == "skillnet":
            url = str(params.get("url") or identifier).strip()
            skillnet_params: dict[str, Any] = {"url": url, "force": force}
            if params.get("mirror_url") is not None:
                skillnet_params["mirror_url"] = params.get("mirror_url")
            return await self.handle_skills_skillnet_install(skillnet_params)
        return {
            "success": False,
            "detail": f"不支持的 source: {source}",
            "detail_key": "skills.onlineSearch.unsupportedSource",
        }

    async def handle_skills_skillnet_search(self, params: dict) -> dict:
        """在线搜索 SkillNet 技能."""
        query = str(params.get("q", "")).strip()
        if not query:
            return {"success": False, "detail": "缺少参数: q"}

        # 尽量与 SkillNet API 对齐，便于前端透传。
        search_kwargs: dict[str, Any] = {"q": query}

        mode = params.get("mode")
        if mode in ("keyword", "vector"):
            search_kwargs["mode"] = mode
        else:
            search_kwargs["mode"] = "keyword"

        if params.get("category"):
            search_kwargs["category"] = params.get("category")
        if params.get("limit") is not None:
            try:
                search_kwargs["limit"] = int(params.get("limit"))
            except Exception:
                return {"success": False, "detail": "参数 limit 必须是整数"}
        if params.get("page") is not None:
            try:
                search_kwargs["page"] = int(params.get("page"))
            except Exception:
                return {"success": False, "detail": "参数 page 必须是整数"}
        if params.get("min_stars") is not None:
            try:
                search_kwargs["min_stars"] = int(params.get("min_stars"))
            except Exception:
                return {"success": False, "detail": "参数 min_stars 必须是整数"}
        if params.get("sort_by"):
            search_kwargs["sort_by"] = params.get("sort_by")
        if params.get("threshold") is not None:
            try:
                search_kwargs["threshold"] = float(params.get("threshold"))
            except Exception:
                return {"success": False, "detail": "参数 threshold 必须是数字"}

        try:
            raw_results = await asyncio.to_thread(self._skillnet_search_sync, search_kwargs)
        except Exception as exc:
            logger.error("SkillNet 搜索失败: %s", exc)
            raw = str(exc).strip()
            if raw:
                return {"success": False, "detail": raw}
            return {
                "success": False,
                "detail": "搜索失败，请稍后重试。",
                "detail_key": "skills.skillNet.errors.searchFailedFallback",
            }

        normalized: list[dict[str, Any]] = []
        for item in raw_results:
            if hasattr(item, "dict"):
                try:
                    item = item.dict()
                except Exception:
                    item = vars(item)
            elif not isinstance(item, dict):
                item = vars(item)

            normalized.append(
                {
                    "skill_name": item.get("skill_name", item.get("name", "")),
                    "skill_description": item.get("skill_description", item.get("description", "")),
                    "author": item.get("author", ""),
                    "stars": item.get("stars", 0),
                    "skill_url": item.get("skill_url", item.get("url", "")),
                    "category": item.get("category", ""),
                }
            )

        return {
            "success": True,
            "query": query,
            "count": len(normalized),
            "skills": normalized,
        }

    async def handle_skills_skillnet_install(self, params: dict) -> dict:
        """从 SkillNet URL 异步安装：立即返回 install_id，不阻塞网关队列.

        前端应轮询 skills.skillnet.install_status 直至 status 为 done/failed。
        """
        skill_url = str(params.get("url", "")).strip()
        force = bool(params.get("force", False))
        if not skill_url:
            return {"success": False, "detail": "缺少参数: url"}

        mirror_url: str | None = None
        raw_mirror = params.get("mirror_url")
        if raw_mirror is not None:
            ms = str(raw_mirror).strip()
            if ms:
                if not _is_valid_http_mirror_url(ms):
                    return {
                        "success": False,
                        "detail": "mirror_url 不是有效的 http(s) 地址",
                        "detail_key": "skills.skillNet.errors.invalidMirrorUrl",
                    }
                mirror_url = ms

        install_id = uuid.uuid4().hex
        self._skillnet_install_jobs[install_id] = {"status": "pending"}
        asyncio.create_task(
            self._skillnet_install_background(install_id, skill_url, force, mirror_url),
            name=f"skillnet_install_{install_id[:8]}",
        )
        return {
            "success": True,
            "pending": True,
            "install_id": install_id,
        }

    async def handle_skills_skillnet_install_status(self, params: dict) -> dict:
        """查询 SkillNet 异步安装状态."""
        install_id = str(params.get("install_id", "")).strip()
        if not install_id:
            return {"success": False, "detail": "缺少参数: install_id"}
        job = self._skillnet_install_jobs.get(install_id)
        if job is None:
            return {
                "success": False,
                "detail": "安装会话已过期，请重新点击安装。",
                "detail_key": "skills.skillNet.errors.sessionExpired",
            }

        status = job.get("status", "pending")
        if status == "pending":
            return {"success": True, "status": "pending"}
        if status == "failed":
            out: dict[str, Any] = {
                "success": False,
                "status": "failed",
                "detail": job.get("detail", "安装失败"),
            }
            if "detail_key" in job:
                out["detail_key"] = job["detail_key"]
            if "detail_params" in job:
                out["detail_params"] = job["detail_params"]
            if "code" in job:
                out["code"] = job["code"]
            return out
        # done
        return {
            "success": True,
            "status": "done",
            "skill": job.get("skill"),
        }

    @staticmethod
    async def handle_skills_skillnet_evaluate(params: dict) -> dict:
        """使用 skillnet-ai 的 evaluate，LLM 配置复用 react.model_client_config + model_name."""
        skill_url = str(params.get("url", "")).strip()
        if not skill_url:
            return {"success": False, "detail": "缺少参数: url"}

        try:
            out = await asyncio.to_thread(SkillManager._skillnet_evaluate_sync, skill_url)
        except Exception as exc:
            logger.error("SkillNet 评估失败: %s", exc)
            raw = str(exc).strip()
            return {
                "success": False,
                "detail": raw or "评估失败，请稍后重试。",
                "detail_key": "skills.skillNet.errors.evaluateFailedFallback",
            }

        if not out.get("ok"):
            detail = str(out.get("detail", "")).strip() or "评估失败，请稍后重试。"
            resp: dict[str, Any] = {"success": False, "detail": detail}
            if out.get("detail_key"):
                resp["detail_key"] = out["detail_key"]
            return resp

        return {"success": True, "evaluation": out.get("evaluation")}

    async def handle_skills_clawhub_get_token(self, params: dict) -> dict:
        """获取 ClawHub CLI token（已掩码）."""
        token = self._get_clawhub_token()
        return {
            "success": True,
            "token": self._mask_clawhub_token(token),
            "has_token": bool(token),
        }

    async def handle_skills_clawhub_set_token(self, params: dict) -> dict:
        """设置 ClawHub CLI token."""
        token = str(params.get("token", "")).strip()
        self._set_clawhub_token(token)
        return {
            "success": True,
            "token": self._mask_clawhub_token(token),
        }

    async def handle_skills_clawhub_search(self, params: dict) -> dict:
        """从 ClawHub 搜索技能.

        params:
            q: 搜索查询字符串 (必需)
            limit: 结果数量限制 (可选)
        """
        query = str(params.get("q", "")).strip()
        if not query:
            return {"success": False, "detail": "缺少参数: q"}

        token = self._get_clawhub_token()
        if not token:
            return {
                "success": False,
                "detail": "未配置 ClawHub CLI token，请先配置",
                "detail_key": "skills.clawhub.errors.tokenNotConfigured",
            }

        limit = params.get("limit")
        if limit is not None:
            try:
                limit = int(limit)
            except Exception:
                return {"success": False, "detail": "参数 limit 必须是整数"}

        try:
            base_url = "https://clawhub.ai"
            search_url = f"{base_url}/api/v1/search"

            headers = {}
            if token:
                headers["Authorization"] = f"Bearer {token}"

            search_params = {"q": query}
            if limit is not None:
                search_params["limit"] = limit

            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.get(
                    search_url,
                    params=search_params,
                    headers=headers,
                )
                response.raise_for_status()
                data = response.json()

                results = data.get("results", [])
                normalized = []
                for item in results:
                    normalized.append(
                        {
                            "slug": item.get("slug", ""),
                            "display_name": item.get("displayName", ""),
                            "summary": item.get("summary", ""),
                            "version": item.get("version", ""),
                            "updated_at": item.get("updatedAt", 0),
                            "owner_handle": item.get("ownerHandle", ""),
                        }
                    )

                return {
                    "success": True,
                    "query": query,
                    "count": len(normalized),
                    "skills": normalized,
                }
        except httpx.HTTPStatusError as exc:
            logger.error("ClawHub 搜索 HTTP 错误: %s", exc)
            detail = f"HTTP {exc.response.status_code}: {exc.response.text[:200]}"
            return {
                "success": False,
                "detail": detail,
                "detail_key": "skills.clawhub.errors.httpError",
            }
        except Exception as exc:
            logger.error("ClawHub 搜索失败: %s", exc)
            return {
                "success": False,
                "detail": str(exc)[:500],
                "detail_key": "skills.clawhub.errors.searchFailed",
            }

    async def handle_skills_clawhub_download(self, params: dict) -> dict:
        """从 ClawHub 下载技能.

        params:
            slug: skill slug (必需)
            owner_handle: 发布者标识 (可选，slug 有多个发布者时必需)
            display_name: 目录展示名 (可选；用于保留 ClawHub 大小写，避免安装后 Weather→weather)
            version: 版本号 (可选，默认 latest)
            tag: 标签 (可选，如 latest)
            force: 强制覆盖 (可选，默认 False)
        """
        slug = str(params.get("slug", "")).strip()
        if not slug:
            return {"success": False, "detail": "缺少参数: slug"}
        try:
            slug = _safe_path_name(slug, "skill")
        except ValueError as exc:
            _log_rejected_name("skills.clawhub.download", "skill", slug, exc)
            return {"success": False, "detail": str(exc)}

        conflict = builtin_catalog_name_conflict(self._skills_dir, slug)
        if conflict:
            return {
                "success": False,
                "code": ERROR_SKILL_IS_BUILTIN,
                "detail": conflict,
                "detail_key": "skills.errors.builtinCapability",
                "detail_params": {"name": slug},
            }

        token = self._get_clawhub_token()
        if not token:
            return {
                "success": False,
                "detail": "未配置 ClawHub CLI token，请先配置",
                "detail_key": "skills.clawhub.errors.tokenNotConfigured",
            }

        owner_handle = str(params.get("owner_handle") or "").strip()
        display_name = str(params.get("display_name") or "").strip()
        version = params.get("version")
        tag = params.get("tag")
        force = bool(params.get("force", False))

        # 检查 skill 是否已安装
        dest = _safe_child_path(self._skills_dir, slug, "skill")
        if _exists_long(dest) and not force:
            return {
                "success": False,
                "detail": f"技能 {slug} 已安装",
                "detail_key": "skills.clawhub.errors.skillAlreadyInstalled",
            }

        try:
            base_url = "https://clawhub.ai"
            download_url = f"{base_url}/api/v1/download"

            headers = {}
            if token:
                headers["Authorization"] = f"Bearer {token}"

            download_params = {"slug": slug}
            if owner_handle:
                download_params["ownerHandle"] = owner_handle
            if version:
                download_params["version"] = version
            if tag:
                download_params["tag"] = tag

            async with httpx.AsyncClient(timeout=120.0) as client:
                response = await client.get(
                    download_url,
                    params=download_params,
                    headers=headers,
                )
                response.raise_for_status()

                # 解压并安装下载的内容（后台线程执行，避免阻塞事件循环）
                def _extract_and_install_clawhub() -> dict[str, Any]:
                    with tempfile.TemporaryDirectory(prefix="jiuwenclari_clawhub_") as tmpdir:
                        tmp_path = Path(tmpdir)

                        self._safe_extract_zip_bytes_to_dir(response.content, tmp_path)

                        # 查找 skill 目录
                        skill_dir = self._locate_skill_dir(tmp_path)
                        if skill_dir is None:
                            return {
                                "success": False,
                                "detail": "下载内容不完整，未找到 SKILL.md",
                                "detail_key": "skills.clawhub.errors.skillMdNotFound",
                            }

                        # 安装前校验原始元数据，不使用展示兜底。
                        md = self._try_find_skill_file(skill_dir)
                        meta = self._assert_skill_package_safe(skill_dir)

                        conflict = builtin_catalog_name_conflict(self._skills_dir, slug)
                        if conflict:
                            raise SkillRpcError(
                                ERROR_SKILL_IS_BUILTIN,
                                conflict,
                                detail_key="skills.errors.builtinCapability",
                                detail_params={"name": slug},
                            )

                        # 删除已存在的
                        if _exists_long(dest):
                            if not force:
                                return {
                                    "success": False,
                                    "detail": f"技能 {slug} 已安装",
                                    "detail_key": "skills.clawhub.errors.skillAlreadyInstalled",
                                }
                            _safe_rmtree(dest)

                        # 复制到 skills 目录
                        _copytree_long(skill_dir, dest)
                        self._normalize_skill_permissions(dest)
                        for mirror_root in self._get_mirror_skills_dirs():
                            mirror_dest = _safe_child_path(mirror_root, slug, "skill")
                            if _exists_long(mirror_dest):
                                if not force:
                                    continue
                                _safe_rmtree(mirror_dest)
                            _mkdir_long(mirror_root)
                            _copytree_long(skill_dir, mirror_dest)
                            self._normalize_skill_permissions(mirror_dest)

                        # ClawHub 登记名必须与磁盘目录名（slug）一致：多个包常共用 SKILL.md
                        # frontmatter name（如都叫 weather），若按 parsed name 登记会互相覆盖
                        # local_skills / installed_plugins，导致广场 origin 错绑。
                        # 展示名仍用市场 display_name（或 SKILL.md name）承载。
                        parsed_name = str(meta.get("name") or "").strip()
                        stem = md.stem if md else ""
                        skill_name = slug
                        if display_name:
                            resolved_display_name = display_name
                        elif parsed_name and parsed_name != stem:
                            resolved_display_name = parsed_name
                        else:
                            resolved_display_name = slug

                        with self.state_transaction():
                            self._add_local_skill(
                                {
                                    "name": skill_name,
                                    "display_name": resolved_display_name,
                                    "origin": (
                                        f"clawhub:{owner_handle}/{slug}"
                                        if owner_handle
                                        else f"clawhub:{slug}"
                                    ),
                                    "source": "clawhub",
                                    "installed_at": datetime.now(timezone.utc).isoformat(),
                                }
                            )
                            self._add_installed_plugin(
                                {
                                    "name": skill_name,
                                    "display_name": resolved_display_name,
                                    "marketplace": "clawhub",
                                    "version": meta.get("version", ""),
                                    "commit": "",
                                    "source": "clawhub",
                                    "installed_at": datetime.now(timezone.utc).isoformat(),
                                }
                            )
                        self._refresh_agent_data_indexes()
                        _safe_rmtree(skill_dir)
                        return {
                            "success": True,
                            "skill": {
                                "name": skill_name,
                                "display_name": resolved_display_name,
                                "source": "clawhub",
                            },
                        }

                clawhub_result = await asyncio.to_thread(_extract_and_install_clawhub)
                if isinstance(clawhub_result, dict) and clawhub_result.get("success"):
                    self._notify_asset_scan_operation()
                return clawhub_result

        except SkillRpcError as exc:
            result = {"success": False, "detail": str(exc), "code": exc.code}
            if exc.detail_key:
                result["detail_key"] = exc.detail_key
                if exc.detail_params:
                    result["detail_params"] = exc.detail_params
            return result
        except httpx.HTTPStatusError as exc:
            logger.error("ClawHub 下载 HTTP 错误: %s", exc)
            detail = f"HTTP {exc.response.status_code}: {exc.response.text[:200]}"
            return {
                "success": False,
                "detail": detail,
                "detail_key": "skills.clawhub.errors.httpError",
            }
        except Exception as exc:
            logger.error("ClawHub 下载失败: %s", exc)
            return {
                "success": False,
                "detail": str(exc)[:500],
                "detail_key": "skills.clawhub.errors.downloadFailed",
            }

    async def handle_skills_team_skills_hub_init(self, params: dict) -> dict:
        """初始化 TeamSkills 模板目录（最小可用脚手架）。"""
        name_raw = str(params.get("name") or "").strip()
        if not name_raw:
            return {"success": False, "detail": "缺少参数: name"}
        try:
            skill_name = _safe_path_name(name_raw, "skill")
        except ValueError as exc:
            _log_rejected_name("skills.teamskillshub.init", "skill", name_raw, exc)
            return {"success": False, "detail": str(exc)}

        parent_raw = str(params.get("path") or ".").strip() or "."
        skill_type = str(
            params.get("skill_type")
            or params.get("plugin_type")
            or params.get("type")
            or "teamskills"
        ).strip().lower()
        if skill_type not in {"teamskills", "skill"}:
            return {"success": False, "detail": "type 仅支持: teamskills 或 skill"}
        try:
            force = _parse_team_skills_force_flag(params.get("force", False))
        except ValueError as exc:
            return {
                "success": False,
                "error_code": "invalid_params",
                "detail": str(exc),
            }
        # 安全：path 仅允许为 skills 目录内的相对路径，禁止绝对路径与目录穿越。
        # skill_name 已由 _safe_path_name 校验，此处对父目录 path 收敛边界，
        # 避免 path 传入绝对路径（含 ~ 展开后的家目录）而在任意目录创建子目录
        # 并写入固定模板 SKILL.md。
        if parent_raw == "~" or parent_raw.startswith(("~/", "~\\")):
            return {
                "success": False,
                "detail": "path 仅支持相对路径（限制在 skills 目录内）",
            }
        parent_path_raw = Path(parent_raw)
        if parent_path_raw.is_absolute() or PureWindowsPath(parent_raw).is_absolute():
            return {
                "success": False,
                "detail": "path 仅支持相对路径（限制在 skills 目录内）",
            }
        skills_root = self._skills_dir.resolve()
        try:
            parent_dir = (self._skills_dir / parent_raw).resolve()
        except (ValueError, OSError) as exc:
            return {"success": False, "detail": f"path 无效: {exc}"}
        try:
            parent_dir.relative_to(skills_root)
        except ValueError:
            return {"success": False, "detail": "path 越界：仅允许在 skills 目录内创建"}
        if not _is_dir_long(parent_dir):
            return {"success": False, "detail": f"path 不是有效目录: {parent_dir}"}

        # target_dir 双保险：skill_name 已校验，仍确认最终落点不逃逸 skills 目录。
        target_dir = (parent_dir / skill_name).resolve()
        try:
            target_dir.relative_to(skills_root)
        except ValueError:
            return {"success": False, "detail": "目标路径越界：仅允许在 skills 目录内创建"}
        try:
            if _exists_long(target_dir):
                if not _is_dir_long(target_dir):
                    return {"success": False, "detail": f"目标路径不是目录: {target_dir}"}
                if any(target_dir.iterdir()):
                    if not force:
                        return {"success": False, "detail": f"目标目录非空: {target_dir}"}
                    if not _safe_rmtree(target_dir) or _exists_long(target_dir):
                        logger.warning(
                            "Team Skills Hub init failed to clear target directory: %s",
                            target_dir,
                        )
                        return self._skill_remove_failed_result(skill_name)
            _mkdir_long(target_dir)
            skill_file = target_dir / "SKILL.md"
            if _exists_long(skill_file) and not force:
                return {"success": False, "detail": f"文件已存在: {skill_file}"}
            if skill_type == "teamskills":
                content = (
                    "---\n"
                    f"name: {skill_name}\n"
                    'description: "TODO: describe this team skill."\n'
                    "kind: team-skill\n"
                    "roles:\n"
                    "  - id: role_01\n"
                    "    purpose: role_01_purpose\n"
                    "  - id: role_02\n"
                    "    purpose: role_02_purpose\n"
                    "---\n\n"
                    f"# {skill_name}\n\n"
                    "## Instructions\n\n"
                    "TODO: add step-by-step guidance.\n"
                )
            else:
                content = (
                    "---\n"
                    f"name: {skill_name}\n"
                    'description: "TODO: describe this skill."\n'
                    "---\n\n"
                    f"# {skill_name}\n\n"
                    "## Instructions\n\n"
                    "TODO: add step-by-step guidance.\n"
                )

            _write_text_long(skill_file, content)
            await self._refresh_agent_data_indexes_async()
            return {"success": True, "path": str(target_dir)}
        except Exception as exc:
            logger.error("Team Skills Hub init 失败: %s", exc)
            return {"success": False, "detail": str(exc)[:500]}

    async def handle_skills_team_skills_hub_validate(self, params: dict) -> dict:
        """校验 TeamSkills 目录结构与 SKILL.md 内容。"""
        path_raw = str(params.get("path") or "").strip()
        if not path_raw:
            return {"success": False, "detail": "缺少参数: path"}
        try:
            self._assert_import_local_source_safe(path_raw)
        except ValueError as exc:
            return {"success": False, "detail": str(exc)}

        skill_root = Path(path_raw).expanduser().resolve()
        if not _exists_long(skill_root) or not _is_dir_long(skill_root):
            return {"success": False, "detail": f"path 不是有效目录: {skill_root}"}
        try:
            self._validate_local_skill_source(skill_root)
        except ValueError as exc:
            return {"success": False, "detail": str(exc)}

        skill_md = self._try_find_skill_file(skill_root)
        if skill_md is None:
            return {"success": False, "detail": f"目录中未找到 SKILL.md: {skill_root}"}
        meta = self._parse_skill_md(skill_md)
        if meta is None:
            return {"success": False, "detail": f"无法解析 SKILL.md: {skill_md}"}

        skill_type = str(
            params.get("skill_type") or params.get("plugin_type") or params.get("type") or ""
        ).strip().lower()
        if skill_type not in {"teamskills", "skill"}:
            skill_type = "teamskills" if str(meta.get("kind", "")).strip() == "team-skill" else "skill"

        errors: list[str] = []
        if skill_type == "teamskills":
            roles = meta.get("roles", [])
            if not isinstance(roles, list) or not roles:
                errors.append("frontmatter `roles` must be a non-empty list")
            else:
                role_ids: list[str] = []
                for i, role in enumerate(roles):
                    if not isinstance(role, dict):
                        errors.append(f"roles[{i}] must be an object")
                        continue
                    if "id" not in role:
                        errors.append(f"roles[{i}] missing required field `id`")
                        continue
                    role_id = role.get("id")
                    if not isinstance(role_id, str) or not role_id.strip():
                        errors.append(f"roles[{i}] `id` must be a non-empty string")
                    else:
                        role_ids.append(role_id.strip())

                if len(role_ids) < 2:
                    errors.append(
                        "frontmatter `roles` must list at least 2 entries "
                        "with valid `id` (team-skill multi-role contract)."
                    )
                elif len(role_ids) != len(set(role_ids)):
                    errors.append("frontmatter `roles` must not repeat the same `id`")

        if errors:
            return {
                "success": False,
                "detail": "TeamSkills roles 校验失败" if skill_type == "teamskills" else "校验失败",
                "errors": errors,
            }

        return {
            "success": True,
            "path": str(skill_root),
            "skill_file": str(skill_md),
            "skill_type": skill_type,
            "name": str(meta.get("name", "")).strip(),
            "warnings": [],
        }

    async def handle_skills_team_skills_hub_pack(self, params: dict) -> dict:
        """将 TeamSkills 目录打包为 zip（含 plugin.yaml，排除根级 ``.archive/``）."""
        path_raw = str(params.get("path") or "").strip()
        if not path_raw:
            return {"success": False, "detail": "缺少参数: path"}
        try:
            self._assert_import_local_source_safe(path_raw)
        except ValueError as exc:
            return {"success": False, "detail": str(exc)}

        skill_root = Path(path_raw).expanduser().resolve()
        if not _exists_long(skill_root) or not _is_dir_long(skill_root):
            return {"success": False, "detail": f"path 不是有效目录: {skill_root}"}
        try:
            self._validate_local_skill_source(skill_root)
        except ValueError as exc:
            return {"success": False, "detail": str(exc)}

        skill_dir = self._locate_skill_dir(skill_root) or skill_root
        skill_md = self._try_find_skill_file(skill_dir)
        if skill_md is None:
            return {"success": False, "detail": f"目录中未找到 SKILL.md: {skill_root}"}
        meta = self._parse_skill_md(skill_md)
        if meta is None:
            return {"success": False, "detail": "无法解析 SKILL.md"}
        skill_name = str(params.get("skill_name") or meta.get("name") or "").strip()
        description = str(meta.get("description") or "").strip()
        if not skill_name or not description:
            return {
                "success": False,
                "detail": "SKILL.md YAML 须包含非空 name 与 description",
                "code": ERROR_SKILL_INVALID_METADATA,
            }
        # 前端可传 version/display_name 覆盖 SKILL.md 值
        plugin_version = str(params.get("version") or "").strip() or "1.0.0"
        display_name = str(params.get("display_name") or meta.get("display_name") or "").strip() or skill_name
        output_raw = str(params.get("output") or "out").strip() or "out"
        output_path = Path(output_raw).expanduser()
        if output_path.is_absolute():
            out_dir = output_path.resolve()
        else:
            out_dir = (skill_root / output_path).resolve()
        _mkdir_long(out_dir)

        zip_path = out_dir / f"{skill_root.name}.zip"
        try:
            from jiuwenswarm.server.runtime.marketplace.asset_package_builder import build_asset_package
            from jiuwenswarm.server.runtime.marketplace.asset_publish_models import PublishIdentity

            # Build outside the source, then retain the legacy downloadable result path.
            with tempfile.TemporaryDirectory(prefix="teamskills-pack-") as staging:
                package = await asyncio.to_thread(
                    build_asset_package, skill_dir,
                    PublishIdentity("skill", skill_name, plugin_version),
                    {"description": description, "display_name": display_name}, Path(staging),
                    exclude_paths=(zip_path,),
                    for_publish=False,
                )
                shutil.copyfile(package.artifact_path, zip_path)
                checksum = package.artifact_sha256
            return {"success": True, "path": str(zip_path), "checksum_sha256": checksum}
        except Exception as exc:
            logger.error("Team Skills Hub pack 失败: %s", exc)
            return {"success": False, "detail": str(exc)[:500]}

    async def handle_skills_team_skills_hub_info(self, params: dict) -> dict:
        """查询 Team Skills Hub 技能版本详情（/api/v1/artifacts/{asset_id}）。"""
        asset_id = str(params.get("asset_id", "")).strip()
        if not asset_id:
            return {"success": False, "detail": "缺少参数: asset_id"}
        version = str(params.get("version", "")).strip()
        if not version:
            return {"success": False, "detail": "缺少参数: version"}
        base_url = self._get_team_skills_hub_base_url(str(params.get("market_url") or "").strip() or None)
        try:
            detail = await self._team_skills_hub_http_get_data(
                f"/api/v1/artifacts/{asset_id}",
                params={"version": version},
                timeout=_TEAM_SKILLS_HUB_MARKET_TIMEOUT,
                base_url=base_url,
            )
            if not isinstance(detail, dict):
                return {"success": False, "detail": "marketplace 返回数据格式错误"}
            return {"success": True, "asset_id": asset_id, "version": version, "data": detail}
        except Exception as exc:
            logger.error("Team Skills Hub 详情查询失败: %s", exc)
            return {"success": False, "detail": str(exc)[:500]}

    async def handle_skills_team_skills_hub_search(self, params: dict) -> dict:
        """从 Team Skills Hub 搜索技能（/api/v1/plugins）。"""
        query = str(params.get("q", "")).strip()

        page_size_raw = params.get("page_size", params.get("limit", 20))
        try:
            page_size = max(1, min(int(page_size_raw), 100))
        except Exception:
            return {"success": False, "detail": "参数 page_size 必须是整数"}

        page = params.get("page", 1)
        try:
            page = max(1, int(page))
        except Exception:
            return {"success": False, "detail": "参数 page 必须是整数"}

        skill_type = str(params.get("skill_type") or params.get("plugin_type") or "").strip()
        author = str(params.get("author", "")).strip()
        search_asset_id = str(params.get("search_asset_id", "")).strip()
        search_asset_type = str(params.get("search_asset_type", "")).strip()
        search_publisher_id = str(params.get("search_publisher_id", "")).strip()
        order_by = str(params.get("order_by", "install_count")).strip() or "install_count"
        desc_raw = params.get("desc", True)
        desc = str(desc_raw).strip().lower() in {"1", "true", "yes", "on"}
        base_url = self._get_team_skills_hub_base_url(str(params.get("market_url") or "").strip() or None)

        try:
            query_params: dict[str, Any] = {
                "page": page,
                "page_size": page_size,
                "order_by": order_by,
                "desc": str(desc).lower(),
            }
            if query:
                query_params["search_keyword"] = query
            if skill_type:
                query_params["plugin_type"] = skill_type
            if author:
                query_params["publisher_name"] = author
            if search_asset_id:
                query_params["asset_id"] = search_asset_id
            if search_asset_type:
                query_params["asset_type"] = search_asset_type
            if search_publisher_id:
                query_params["publisher_id"] = search_publisher_id
            if params.get("cache_mode") == "prefer_cache" and not search_publisher_id:
                from jiuwenswarm.server.runtime.marketplace.hub_catalog_cache import get_hub_catalog_cache
                effective = {k: v for k, v in params.items() if k not in {"cache_mode", "refresh"}}
                # Earlier catalog snapshots stripped skill_type (and search cards
                # do not retain tags), so they cannot safely identify Pack cards.
                key = json.dumps([base_url, "skill", "search", query_params, "typed-v1"], sort_keys=True)
                effective["_catalog_load"] = True

                async def load_search():
                    result = await self.handle_skills_team_skills_hub_search(effective)
                    if not result.get("success"):
                        raise ValueError("Hub search failed")
                    yield {**result, "complete": True, "has_more": False}
                data, state = get_hub_catalog_cache().read(
                    key, load_search, refresh=bool(params.get("refresh")), kind="skill"
                )
                return {**(data or {"success": True, "query": query, "skills": [], "count": 0}), "cache": state}
            data = await self._team_skills_hub_http_get_data(
                "/api/v1/plugins",
                params=query_params,
                timeout=_TEAM_SKILLS_HUB_MARKET_TIMEOUT,
                base_url=base_url,
            )
            items = data.get("items", []) if isinstance(data, dict) else []
            normalized: list[dict[str, Any]] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                asset_id = str(item.get("asset_id", "")).strip()
                name = str(item.get("name", "")).strip() or asset_id
                plugin_type = str(item.get("plugin_type", "")).strip().casefold()
                is_team_skill = self._classify_team_skill_plugin_type(plugin_type)
                if is_team_skill is None:
                    logger.warning(
                        "忽略未知类型的 Team Skills Hub 搜索结果: asset_id=%s plugin_type=%r",
                        asset_id,
                        plugin_type,
                    )
                    continue
                normalized.append(
                    {
                        "asset_id": asset_id,
                        "name": name,
                        "display_name": str(item.get("display_name", "")).strip() or name,
                        "summary": str(item.get("short_desc", "")).strip(),
                        "version": str(item.get("latest_version", "")).strip(),
                        "author": str(item.get("publisher_name", "")).strip(),
                        "category": str(item.get("category_name", "")).strip(),
                        "native_score": item.get("install_count"),
                        "updated_at": int(item.get("update_time") or 0),
                        "plugin_type": plugin_type,
                        "is_team_skill": is_team_skill,
                        "skill_type": self._hub_skill_type_hint(item),
                    }
                )
            return {
                "success": True,
                "query": query,
                "count": len(normalized),
                "skills": normalized,
            }
        except Exception as exc:
            if params.get("_catalog_load"):
                raise
            logger.error("Team Skills Hub 搜索失败: %s", exc)
            return {
                "success": False,
                "detail": str(exc)[:500],
                "detail_key": "skills.teamskillshub.errors.searchFailed",
            }

    async def handle_skills_swarm_skills_hub_recommend(self, params: dict) -> dict:
        """转发 Swarm Skills Hub 个性化推荐（POST /api/v1/recommend）。

        有效 token / system_token（含环境变量）时带鉴权头，走个性化召回。
        缺凭证时仍 POST、不带鉴权头：SkillHub 按空 user_id 走 Redis 下载量 TopK。
        无效 Bearer 同样由 SkillHub 视为匿名冷启动，不再 401。

        SkillHub 已完成可见性过滤与卡片 hydrate；转发层只透传鉴权/请求字段并映射展示字段。
        plugin_type / skill_type 规范化后写入 POST body（空则不传）。
        enrich 已废弃：保留入参以免旧调用方报错，但不再 GET /plugins。
        """
        if params.get("cache_mode") == "prefer_cache":
            auth = {} if params.get("_catalog_anonymous") else self._resolve_teamskills_hub_auth_with_env(params)
            # Configured server credentials have one process-memory scope. Explicit
            # user credentials/context additionally require a session boundary.
            context_fields = {
                k: params[k] for k in ("user_id", "request_id", "timestamp", "publisher_id") if params.get(k)
            }
            explicit_context = bool(context_fields or params.get("token") or params.get("system_token"))
            session = str(params.get("_session_id") or params.get("session_id") or "")
            private = bool(explicit_context or auth.get("token") or auth.get("system_token"))
            if not explicit_context or session:
                from jiuwenswarm.server.runtime.marketplace.hub_catalog_cache import (
                    get_hub_catalog_cache,
                    catalog_memory_scope,
                )
                effective = {k: v for k, v in params.items() if k not in {"cache_mode", "refresh"}}
                base = self._get_team_skills_hub_base_url(str(params.get("market_url") or "").strip() or None)
                effective.setdefault("top_k", effective.get("limit", 10))
                try:
                    normalized_top_k = max(1, min(int(effective.get("top_k", 10)), 500))
                except (TypeError, ValueError):
                    return {
                        "success": False,
                        "detail": "参数 top_k 必须是整数",
                        "detail_key": "skills.swarmskillshub.errors.recommendFailed",
                    }
                key_params = {
                    "top_k": normalized_top_k,
                    "category_id": str(effective.get("category_id") or "").strip(),
                    "plugin_type": ",".join(
                        self._parse_hub_plugin_types(
                            str(effective.get("plugin_type") or effective.get("skill_type") or "").strip()
                        )
                    ),
                    "language": str(effective.get("language") or effective.get("locale") or ""),
                }
                identity = catalog_memory_scope(
                    base, {k: auth.get(k, "") for k in ("token", "system_token")},
                    {"session": session, **context_fields} if explicit_context else None,
                ) if private else base
                key = json.dumps(
                    [identity, "skill", "recommend", key_params, "typed-v1"], sort_keys=True, default=str
                )
                effective["_catalog_load"] = True

                async def load_recommendation():
                    result = await self.handle_skills_swarm_skills_hub_recommend(effective)
                    if not result.get("success"):
                        raise ValueError("Hub recommendation failed")
                    # Signed OBS icon_uri is stripped by safe_metadata; convert to data URL
                    # before _put (same pattern as cached_asset_catalog) so prefer_cache hits
                    # still render avatars instead of letter fallbacks.
                    skills = [s for s in (result.get("skills") or []) if isinstance(s, dict)]
                    needs_images = any(s.get("icon_uri") for s in skills)
                    yield {**result, "complete": not needs_images, "has_more": False}
                    if needs_images:
                        await get_hub_catalog_cache().avatars.fill(skills)
                        yield {**result, "complete": True, "has_more": False}

                data, state = get_hub_catalog_cache().read(
                    key, load_recommendation, public=not private, refresh=bool(params.get("refresh")), kind="skill"
                )
                return {**(data or {"success": True, "skills": [], "items": [], "count": 0}), "cache": state}

        top_k_raw = params.get("top_k", params.get("limit", 10))
        try:
            top_k = max(1, min(int(top_k_raw), 500))
        except Exception:
            return {
                "success": False,
                "detail": "参数 top_k 必须是整数",
                "detail_key": "skills.swarmskillshub.errors.recommendFailed",
            }

        user_id = str(params.get("user_id") or "").strip()
        request_id = str(params.get("request_id") or "").strip()
        category_id = str(params.get("category_id") or "").strip()
        timestamp = params.get("timestamp")
        plugin_type_raw = str(params.get("plugin_type") or params.get("skill_type") or "").strip()
        plugin_types = self._parse_hub_plugin_types(plugin_type_raw)
        plugin_type = ",".join(plugin_types)
        base_url = self._get_team_skills_hub_base_url(str(params.get("market_url") or "").strip() or None)

        auth = {} if params.get("_catalog_anonymous") else self._resolve_teamskills_hub_auth_with_env(params)
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if not auth.get("error"):
            if auth.get("system_token"):
                headers["X-System-Token"] = str(auth["system_token"])
            elif auth.get("token"):
                headers["Authorization"] = f"Bearer {auth['token']}"
        # No auth header: SkillHub cold-starts with source=topk_install (Redis), not MySQL install_count.

        body: dict[str, Any] = {
            "user_id": user_id,
            "request_id": request_id,
            "top_k": top_k,
            "category_id": category_id,
        }
        if plugin_type:
            body["plugin_type"] = plugin_type
        if timestamp is not None:
            body["timestamp"] = timestamp

        try:
            data = await self._team_skills_hub_http_post_data(
                "/api/v1/recommend",
                json_body=body,
                headers=headers,
                timeout=_TEAM_SKILLS_HUB_MARKET_TIMEOUT,
                base_url=base_url,
            )
            raw_items = data.get("items", []) if isinstance(data, dict) else []
            skills: list[dict[str, Any]] = []
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                mapped = self._map_swarmskills_recommend_item(item)
                if mapped is not None:
                    skills.append(mapped)
            skills = skills[:top_k]

            hub_user_id = "" if not isinstance(data, dict) else str(data.get("user_id") or "")
            return {
                "success": True,
                "request_id": str((data or {}).get("request_id") or request_id),
                "user_id": hub_user_id,
                "source": str((data or {}).get("source") or ""),
                "category_id": str((data or {}).get("category_id") or category_id),
                "plugin_type": plugin_type,
                "count": len(skills),
                "skills": skills,
                "items": skills,
            }
        except Exception as exc:
            if params.get("_catalog_load"):
                raise
            logger.error("Swarm Skills Hub 推荐失败: %s", exc)
            return {
                "success": False,
                "detail": str(exc)[:500],
                "detail_key": "skills.swarmskillshub.errors.recommendFailed",
            }

    async def handle_skills_team_skills_hub_install(self, params: dict) -> dict:
        """从 Team Skills Hub 安装技能（首次安装落盘完整版本副本）."""
        asset_id = str(params.get("asset_id", "")).strip()
        if not asset_id:
            return {"success": False, "detail": "缺少参数: asset_id"}

        from jiuwenswarm.server.runtime.skill.skillpack_config import skillpack_productization_enabled

        if params.get("plan_id"):
            if not skillpack_productization_enabled() or params.get("confirmed") is not True:
                return {"success": False, "detail": "SkillPack 安装需要用户确认且功能已启用"}
            installer = self._skillpack_installer(
                self._get_team_skills_hub_base_url(params.get("market_url"))
            )
            try:
                result = await installer.commit(
                    str(params["plan_id"]), on_committed=self._register_skillpack_install,
                    expected_asset_id=asset_id,
                )
                self._notify_asset_scan_operation()
                return result
            except SkillPackValidationError as exc:
                return _skillpack_validation_result(exc)
            except InventoryLockTimeout:
                return _inventory_busy_result()
            finally:
                self.reload_state()

        force = bool(params.get("force", False))
        version = params.get("version")
        version_str = str(version).strip() if version is not None else ""
        # 市场展示名（可选）；与 ClawHub 一致，仅新安装时写入 local_skills
        requested_display_name = str(params.get("display_name") or "").strip()

        existing = self._find_skill_dir_by_installed_asset_id(asset_id)
        installed_local = (
            existing is not None
            and not is_skillpack(existing)
            and not skillpack_productization_enabled()
        )
        installed_version = ""
        if installed_local:
            try:
                installed_version = get_current_version(existing) or ""
            except SkillArchiveError:
                installed_version = ""
        if installed_local and version_str and installed_version == version_str:
            # 显式指定版本且与已装一致：零网络幂等短路。
            return {
                "success": True,
                "skill": {
                    "name": existing.name,
                    "source": "teamskillshub",
                    "asset_id": asset_id,
                    "path": str(existing),
                },
            }

        try:
            base_url = self._get_team_skills_hub_base_url(
                str(params.get("market_url") or "").strip() or None
            )
            # 页面不传 version 时取远端最新；兼容内部诊断传 version
            artifact_data = await self._team_skills_hub_http_get_data(
                f"/api/v1/artifacts/{asset_id}",
                params={"version": version_str, "is_cli_download": True} if version_str else {"is_cli_download": True},
                timeout=_TEAM_SKILLS_HUB_MARKET_TIMEOUT,
                base_url=base_url,
            )
            if not isinstance(artifact_data, dict):
                raise SkillRpcError(
                    ERROR_SKILLHUB_INSTALL_FAILED,
                    "marketplace 返回数据格式错误",
                )

            if installed_local:
                # 同一资产的重装/升级以 existing 为锚点，仅凭远端元数据
                # 版本就地决策：不下载制品，也不按包内 name 生成第二个
                # 安装目标（改名重发同 asset_id 时不落重复目录/记录）。
                remote_version = str(artifact_data.get("version") or "").strip()
                if remote_version and installed_version == remote_version:
                    return {
                        "success": True,
                        "skill": {
                            "name": existing.name,
                            "source": "teamskillshub",
                            "asset_id": asset_id,
                            "path": str(existing),
                        },
                    }
                version_note = (
                    f"本地版本 v{installed_version}" if installed_version else "本地版本未知"
                )
                market_note = (
                    f"市场版本 v{remote_version}" if remote_version else "市场版本未知"
                )
                raise SkillRpcError(
                    ERROR_SKILL_NAME_CONFLICT,
                    f"本地已安装 Skill: {existing.name}（{version_note}，{market_note}），"
                    "请先卸载后重新安装以升级",
                )

            download_url = str(artifact_data.get("download_url", "")).strip()
            if not download_url:
                raise SkillRpcError(
                    ERROR_SKILLHUB_INSTALL_FAILED,
                    "marketplace 未返回 download_url",
                )
            self._assert_team_skills_hub_download_url_allowed(download_url)
            checksum_sha256 = str(artifact_data.get("checksum_sha256", "")).strip()

            artifact_bytes = await self._download_zip_and_verify(
                download_url, checksum_sha256=checksum_sha256
            )

            with tempfile.TemporaryDirectory(prefix="jiuwenswarm_team_skills_hub_") as tmpdir:
                tmp_path = Path(tmpdir)

                def _extract_and_detect_pack() -> tuple[Path, bool]:
                    self._safe_extract_zip_bytes_to_dir(artifact_bytes, tmp_path)
                    located = self._locate_skill_dir(tmp_path)
                    if located is None:
                        raise SkillRpcError(
                            ERROR_SKILL_INVALID_PACKAGE,
                            "下载内容不完整，未找到 SKILL.md",
                        )
                    from jiuwenswarm.server.runtime.skill.skillpack_lock import has_skillpack_wrapper_tag

                    detected = is_skillpack(located) or _exists_long(located / "skillpack.lock.json")
                    if not detected:
                        detected = (
                            has_skillpack_wrapper_tag(tmp_path)
                            or artifact_data.get("plugin_type") == "skillpack"
                        )
                    return located, detected

                skill_dir, pack_detected = await asyncio.to_thread(_extract_and_detect_pack)
                if pack_detected:
                    if not skillpack_productization_enabled():
                        raise SkillRpcError(ERROR_SKILL_OPERATION_UNSUPPORTED, "SkillPack 安装尚未启用")
                    if params.get("output"):
                        raise SkillRpcError(ERROR_SKILL_OPERATION_UNSUPPORTED, "SkillPack 必须安装到当前技能目录")
                    artifact = HubArtifact.from_payload(artifact_data)
                    if artifact.asset_id != asset_id or (version_str and artifact.version != version_str):
                        raise SkillRpcError(ERROR_SKILL_INVALID_PACKAGE, "Hub 制品身份不一致")
                    return await self._skillpack_installer(base_url).prepare(artifact, artifact_bytes)

                if params.get("expected_skill_type") == "skillpack":
                    raise SkillPackValidationError("Expected a SkillPack when refreshing its install plan")

                meta = self._assert_skill_package_safe(skill_dir)
                # 触发类型识别（与导入路径一致）
                detect_skill_type(skill_dir)

                skill_name = meta["name"]

                product_version = (
                    str(artifact_data.get("version") or "").strip()
                    or str(meta.get("version") or "").strip()
                )
                if not product_version:
                    raise SkillRpcError(
                        ERROR_SKILLHUB_INSTALL_FAILED,
                        "marketplace 未返回可用版本号",
                    )

                output_raw = str(params.get("output", "")).strip()
                use_custom_output = bool(output_raw)
                install_root = (
                    Path(output_raw).expanduser().resolve()
                    if use_custom_output
                    else self._skills_dir
                )

                def _commit_install() -> dict[str, Any]:
                    with inventory_mutex(install_root):
                        self.reload_state()
                        conflict = builtin_catalog_name_conflict(install_root, skill_name)
                        if conflict:
                            ready = self._catalog_capability_ready(install_root, skill_name)
                            if ready is not None and not use_custom_output:
                                return ready
                            raise SkillRpcError(
                                ERROR_SKILL_IS_BUILTIN,
                                conflict,
                                detail_key="skills.errors.builtinCapability",
                                detail_params={"name": skill_name},
                            )
                        _mkdir_long(install_root)
                        dest = install_root / skill_name

                        if _exists_long(dest):
                            # 即使 force=true 也不得覆盖同名本地 Skill
                            installed_same = get_installed_asset_id(dest) == asset_id
                            if installed_same:
                                try:
                                    installed_version = get_current_version(dest) or ""
                                except SkillArchiveError:
                                    installed_version = ""
                                if installed_version == product_version:
                                    return {
                                        "success": True,
                                        "skill": {
                                            "name": skill_name,
                                            "source": "teamskillshub",
                                            "asset_id": asset_id,
                                            "path": str(dest),
                                        },
                                    }
                                # 同一资产的新版本：不覆盖落盘，明确告知版本差
                                # 并引导先卸载，替代原先"下载完也不装还报成功"。
                                version_note = (
                                    f"本地版本 v{installed_version}"
                                    if installed_version
                                    else "本地版本未知"
                                )
                                raise SkillRpcError(
                                    ERROR_SKILL_NAME_CONFLICT,
                                    f"本地已安装同名 Skill: {skill_name}（{version_note}，"
                                    f"市场版本 v{product_version}），请先卸载后重新安装以升级",
                                )
                            raise SkillRpcError(
                                ERROR_SKILL_NAME_CONFLICT,
                                f"本地已存在同名 Skill: {skill_name}",
                            )
                        # force 仅保留兼容字段，本期禁止用于删除覆盖
                        _ = force

                        self._install_teamskills_hub_first_copy(
                            skill_dir=skill_dir,
                            dest=dest,
                            asset_id=asset_id,
                            product_version=product_version,
                        )

                        from jiuwenswarm.server.runtime.skill.archive_store import atomic_write_json
                        from jiuwenswarm.server.runtime.skill.skillpack_install import PROVENANCE_PATH

                        atomic_write_json(dest / PROVENANCE_PATH, {
                            "hub_url": base_url.rstrip("/"), "asset_id": asset_id,
                            "version": product_version, "artifact_sha256": checksum_sha256,
                            "content_sha256": compute_content_checksum(dest), "kind": "skill",
                        })

                        resolved_display_name = requested_display_name or skill_name

                        if use_custom_output:
                            self._notify_asset_scan_operation()
                            return {
                                "success": True,
                                "skill": {
                                    "name": skill_name,
                                    "display_name": resolved_display_name,
                                    "source": "teamskillshub",
                                    "asset_id": asset_id,
                                    "path": str(dest),
                                },
                            }

                        for mirror_root in self._get_mirror_skills_dirs():
                            mirror_dest = mirror_root / skill_name
                            if _exists_long(mirror_dest):
                                continue
                            _mkdir_long(mirror_root)
                            _copytree_long(
                                skill_dir,
                                mirror_dest,
                                ignore=shutil.ignore_patterns(ARCHIVE_DIRNAME),
                            )
                            self._normalize_skill_permissions(mirror_dest)

                        installed_at = datetime.now(timezone.utc).isoformat()
                        with self.state_transaction():
                            self._add_local_skill(
                                {
                                    "name": skill_name,
                                    "display_name": resolved_display_name,
                                    "origin": f"teamskillshub:{asset_id}",
                                    "source": "teamskillshub",
                                    "installed_at": installed_at,
                                }
                            )
                            self._add_installed_plugin(
                                {
                                    "name": skill_name,
                                    "display_name": resolved_display_name,
                                    "marketplace": "teamskillshub",
                                    "commit": "",
                                    "source": "teamskillshub",
                                    "installed_at": installed_at,
                                }
                            )
                        self._refresh_agent_data_indexes()
                        self._notify_asset_scan_operation()
                        return {
                            "success": True,
                            "skill": {
                                "name": skill_name,
                                "display_name": resolved_display_name,
                                "source": "teamskillshub",
                                "asset_id": asset_id,
                                "path": str(dest),
                            },
                        }

                return await asyncio.to_thread(_commit_install)
        except SkillPackValidationError as exc:
            return _skillpack_validation_result(exc)
        except InventoryLockTimeout:
            return _inventory_busy_result()
        except SkillRpcError:
            raise
        except Exception as exc:
            logger.error("Team Skills Hub 安装失败: %s", exc)
            return {
                "success": False,
                "detail": str(exc)[:500],
                "detail_key": "skills.teamskillshub.errors.installFailed",
                "code": ERROR_SKILLHUB_INSTALL_FAILED,
            }

    def _skillpack_installer(self, base_url: str):
        from jiuwenswarm.server.runtime.marketplace.hub_client import HubClient
        from jiuwenswarm.server.runtime.skill.skillpack_install import SkillPackInstaller

        self.reload_state()
        return SkillPackInstaller(
            self._skills_dir, base_url,
            HubClient(transport=HttpHubTransport(base_url=base_url)),
            state_files=(self._state_file, self._agent_root / "agent-data.json"),
            enabled_for=self._skillpack_live_enabled,
        )

    def _skillpack_live_enabled(self, name: str) -> bool:
        """Read enabled state after network waits without mutating or repairing it."""
        if not self._state_file.exists():
            return True
        state = json.loads(self._state_file.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            raise ValueError("Invalid local skill state")
        return get_skill_enabled(state, name)

    def _register_skillpack_install(self, records: list[dict[str, Any]]) -> None:
        """Register a transaction without hiding index generation failures."""
        from jiuwenswarm.server.runtime.skill.archive_store import atomic_write_json

        with _get_local_state_lock(self._state_file):
            self.reload_state()
            new_names = {record["name"] for record in records if record["action"] == "download"}
            local = [item for item in self._state.get("local_skills", []) if item.get("name") not in new_names]
            plugins = [item for item in self._state.get("installed_plugins", []) if item.get("name") not in new_names]
            for record in records:
                if record["action"] != "download":
                    continue
                local.append({
                    "name": record["name"], "source": "teamskillshub",
                    "origin": f"teamskillshub:{record['asset_id']}",
                    "installed_at": datetime.now(timezone.utc).isoformat(),
                })
                plugins.append({
                    "name": record["name"], "source": "teamskillshub",
                    "marketplace": "teamskillshub", "commit": "", "enabled": True,
                })
            self._state["local_skills"] = local
            self._state["installed_plugins"] = plugins
            atomic_write_json(self._state_file, self._state)
        self._generate_agent_data_for_workspace(self._agent_root)

    async def handle_skills_team_skills_hub_publish(self, params: dict) -> dict:
        """发布 TeamSkills；成功后仅写入本地远端发布元数据."""
        from jiuwenswarm.server.runtime.marketplace.asset_publish_adapters import PublishValidationError

        auth = self._resolve_teamskills_hub_auth(params)
        if auth.get("error"):
            return {"success": False, "detail": str(auth["error"])}

        plugin_version = str(params.get("version") or "").strip()
        if not plugin_version:
            return {"success": False, "detail": "缺少参数: version"}

        plugin_id = str(params.get("skill_id") or "").strip() or None
        version_desc = str(params.get("version_desc") or "").strip()
        force = bool(params.get("force", False))
        base_url = self._get_team_skills_hub_base_url(str(params.get("market_url") or "").strip() or None)

        path_raw = str(params.get("path") or "").strip()
        file_raw = str(params.get("file") or "").strip()
        if not path_raw and not file_raw:
            return {"success": False, "detail": "缺少参数: path 或 file"}

        local_skill_dir = self._resolve_teamskills_publish_local_skill_dir(
            path_raw=path_raw, file_raw=file_raw
        )
        if local_skill_dir is not None:
            last_published = get_last_published_version(local_skill_dir)
            if (
                last_published is not None
                and last_published == plugin_version
                and not force
            ):
                raise SkillRpcError(
                    ERROR_SKILL_PUBLISH_VERSION_CONFLICT,
                    f"发布版本与最近已发布版本冲突: {plugin_version}",
                )

        try:
            with tempfile.TemporaryDirectory(prefix="jiuwenswarm_teamskills_publish_") as tmpdir:
                zip_path = self._prepare_teamskills_publish_zip(
                    path_raw=path_raw,
                    file_raw=file_raw,
                    plugin_version=plugin_version,
                    tmpdir=Path(tmpdir),
                )
                artifact_bytes = zip_path.read_bytes()
                checksum_sha256 = hashlib.sha256(artifact_bytes).hexdigest().lower()
                response_data = await self._teamskills_hub_publish_request(
                    base_url=base_url,
                    zip_path=zip_path,
                    checksum_sha256=checksum_sha256,
                    plugin_id=plugin_id,
                    plugin_version=plugin_version,
                    version_desc=version_desc,
                    force=force,
                    token=auth.get("token"),
                    system_token=auth.get("system_token"),
                )
                skill_id = str(
                    response_data.get("asset_id")
                    or response_data.get("plugin_id")
                    or plugin_id
                    or ""
                ).strip()
                name = str(response_data.get("name") or "").strip()
                version = str(response_data.get("version") or plugin_version).strip() or plugin_version

                meta_dir = local_skill_dir
                if meta_dir is None and name:
                    candidate = self._skills_dir / name
                    if _is_dir_long(candidate):
                        meta_dir = candidate
                if meta_dir is not None and _is_dir_long(meta_dir) and skill_id:
                    update_publish_remote_metadata(
                        meta_dir,
                        remote_asset_id=skill_id,
                        last_published_version=version,
                    )
                    self._notify_asset_scan_operation()

                payload: dict[str, Any] = {
                    "success": True,
                    "skill_id": skill_id,
                    "name": name,
                    "version": version,
                }
                return payload
        except SkillRpcError:
            raise
        except Exception as exc:
            logger.error("Team Skills Hub 发布失败: %s", exc)
            if isinstance(exc, PublishValidationError) and exc.code == "SWARMSKILL_EXPERT_REFERENCE_UNSUPPORTED":
                from jiuwenswarm.common.i18n import resolved_runtime_language, t

                return {
                    "success": False,
                    "detail": t("skills.publish.expert_reference_unsupported", language=resolved_runtime_language()),
                    "detail_key": "assetPublish.errors.swarmSkillExpertReference",
                    "code": exc.code,
                }
            return {
                "success": False,
                "detail": str(exc)[:500],
                "detail_key": "skills.teamskillshub.errors.publishFailed",
                "code": ERROR_SKILLHUB_PUBLISH_FAILED,
            }

    async def handle_skills_team_skills_hub_delete(self, params: dict) -> dict:
        """删除 TeamSkills（对齐 jiuwen-teamskills 的 DELETE /api/v1/plugins/...）。"""
        skill_id = str(params.get("skill_id") or "").strip()
        if not skill_id:
            return {"success": False, "detail": "缺少参数: skill_id"}

        auth = self._resolve_teamskills_hub_auth(params)
        if auth.get("error"):
            return {"success": False, "detail": str(auth["error"])}

        version = str(params.get("version") or "all").strip() or "all"
        base_url = self._get_team_skills_hub_base_url(str(params.get("market_url") or "").strip() or None)
        try:
            await self._teamskills_hub_delete_request(
                base_url=base_url,
                skill_id=skill_id,
                version=version,
                token=auth.get("token"),
                system_token=auth.get("system_token"),
            )
            return {"success": True, "skill_id": skill_id, "version": version}
        except Exception as exc:
            logger.error("Team Skills Hub 删除失败: %s", exc)
            return {
                "success": False,
                "detail": str(exc)[:500],
                "detail_key": "skills.teamskillshub.errors.deleteFailed",
            }

    async def handle_skills_swarm_skills_hub_detail(self, params: dict) -> dict:
        """按 asset_id 查询 SkillHub 最新公开版本详情（skills.swarmskillshub.detail）."""
        try:
            asset_id = _safe_path_name(str(params.get("asset_id") or ""), "asset_id")
        except ValueError as exc:
            _log_rejected_name("skills.swarmskillshub.detail", "asset_id", params.get("asset_id"), exc)
            return {
                "success": False,
                "detail": "asset_id 无效",
                "detail_key": _DETAIL_KEY_SKILLHUB_DETAIL_FAILED,
                "code": ERROR_SKILLHUB_DETAIL_FAILED,
            }

        # 普通页面不得覆盖 market_url / token；统一使用后端 Team Skills Hub 配置。
        base_url = self._get_team_skills_hub_base_url()
        auth = self._resolve_teamskills_hub_server_auth()
        try:
            plugin_item = await self._team_skills_hub_get_public_plugin_item(
                asset_id,
                base_url=base_url,
                token=auth.get("token"),
                system_token=auth.get("system_token"),
            )
            # 广场搜索可能返回尚无 public_latest_version 的资产（官网仍用 latest_version 展示）。
            resolved_version = (
                str(plugin_item.get("public_latest_version") or "").strip()
                or str(plugin_item.get("latest_version") or "").strip()
            )
            if not resolved_version:
                return {
                    "success": False,
                    "detail": "SkillHub 资产无公开版本",
                    "detail_key": _DETAIL_KEY_SKILLHUB_DETAIL_NOT_FOUND,
                    "code": ERROR_SKILLHUB_DETAIL_NOT_FOUND,
                }

            version_detail = await self._team_skills_hub_get_version_detail(
                asset_id,
                resolved_version,
                base_url=base_url,
                token=auth.get("token"),
                system_token=auth.get("system_token"),
            )
            resp_asset_id = str(version_detail.get("asset_id") or "").strip()
            resp_version = str(version_detail.get("version") or "").strip()
            if resp_asset_id != asset_id or resp_version != resolved_version:
                return {
                    "success": False,
                    "detail": "SkillHub 版本详情与解析结果不一致",
                    "detail_key": _DETAIL_KEY_SKILLHUB_DETAIL_FAILED,
                    "code": ERROR_SKILLHUB_DETAIL_FAILED,
                }

            data = self._merge_skillhub_public_detail(plugin_item, version_detail)
            if not str(data.get("detail_desc") or "").strip():
                hydrated = await self._hydrate_skillhub_detail_desc_from_artifact(
                    asset_id,
                    resolved_version,
                    base_url=base_url,
                    token=auth.get("token"),
                    system_token=auth.get("system_token"),
                )
                if hydrated:
                    data["detail_desc"] = hydrated
            return {
                "success": True,
                "asset_id": asset_id,
                "version": resolved_version,
                "data": data,
            }
        except SkillRpcError as exc:
            detail_key = (
                _DETAIL_KEY_SKILLHUB_DETAIL_NOT_FOUND
                if exc.code == ERROR_SKILLHUB_DETAIL_NOT_FOUND
                else _DETAIL_KEY_SKILLHUB_DETAIL_FAILED
            )
            return {
                "success": False,
                "detail": str(exc.message)[:300],
                "detail_key": detail_key,
                "code": exc.code,
            }
        except Exception as exc:
            logger.error("SkillHub 详情查询失败: %s", exc)
            return {
                "success": False,
                "detail": "SkillHub 详情请求失败",
                "detail_key": _DETAIL_KEY_SKILLHUB_DETAIL_FAILED,
                "code": ERROR_SKILLHUB_DETAIL_FAILED,
            }

    async def _hydrate_skillhub_detail_desc_from_artifact(
        self,
        asset_id: str,
        version: str,
        *,
        base_url: str | None = None,
        token: str | None = None,
        system_token: str | None = None,
    ) -> str:
        """detail_desc 为空时，从公开版产物包提取 README/SKILL.md 正文（仅展示，不安装）.

        临时目录在 with 结束时自动删除。失败返回空串，不抬升为 detail 失败。
        """
        version_str = str(version or "").strip()
        try:
            artifact_data = await self._team_skills_hub_http_get_data(
                f"/api/v1/artifacts/{asset_id}",
                params={"version": version_str} if version_str else None,
                timeout=_TEAM_SKILLS_HUB_MARKET_TIMEOUT,
                base_url=base_url,
                token=token,
                system_token=system_token,
            )
            if not isinstance(artifact_data, dict):
                return ""
            download_url = str(artifact_data.get("download_url", "")).strip()
            if not download_url:
                return ""
            self._assert_team_skills_hub_download_url_allowed(download_url)
            checksum_sha256 = str(artifact_data.get("checksum_sha256", "")).strip()
            artifact_bytes = await self._download_zip_and_verify(
                download_url, checksum_sha256=checksum_sha256
            )
            with tempfile.TemporaryDirectory(prefix="jiuwenswarm_skillhub_detail_") as tmpdir:
                tmp_path = Path(tmpdir)
                self._safe_extract_zip_bytes_to_dir(artifact_bytes, tmp_path)
                skill_dir = self._locate_skill_dir(tmp_path)
                text = self._extract_skillhub_detail_desc_from_package(
                    tmp_path, skill_dir=skill_dir
                )
                if not text:
                    return ""
                if len(text) > _SKILLHUB_DETAIL_DESC_MAX_CHARS:
                    return text[:_SKILLHUB_DETAIL_DESC_MAX_CHARS]
                return text
        except Exception as exc:
            logger.warning(
                "SkillHub 详情从产物回填 detail_desc 失败: asset_id=%s version=%s error=%s",
                asset_id,
                version_str,
                exc,
            )
            return ""

    @classmethod
    def _read_text_file_limited(cls, path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    @classmethod
    def _find_readme_files(cls, root: Path) -> list[Path]:
        """在解压根下查找 README.md（大小写不敏感），浅路径优先."""
        if not root.is_dir():
            return []
        found: list[Path] = []
        for path in root.rglob("*"):
            if path.is_file() and path.name.lower() == "readme.md":
                found.append(path)
        found.sort(key=lambda p: (len(p.relative_to(root).parts), str(p).lower()))
        return found

    @classmethod
    def _extract_skillhub_detail_desc_from_package(
        cls,
        package_root: Path,
        *,
        skill_dir: Path | None,
    ) -> str:
        """优先包内 README，否则 SKILL.md body；不回退 short_desc."""
        # 1) skill 目录内 README
        if skill_dir is not None and skill_dir.is_dir():
            for path in cls._find_readme_files(skill_dir):
                text = cls._read_text_file_limited(path)
                if text:
                    return text
        # 2) 整个解压树内 README（官网常见放在包根）
        for path in cls._find_readme_files(package_root):
            text = cls._read_text_file_limited(path)
            if text:
                return text
        # 3) SKILL.md 正文（去掉 frontmatter）
        if skill_dir is None:
            return ""
        skill_md = skill_dir / "SKILL.md"
        if not skill_md.is_file():
            for md in skill_dir.glob("*.md"):
                if md.name.lower() == "skill.md":
                    skill_md = md
                    break
            else:
                return ""
        parsed = cls._parse_skill_md(skill_md)
        if not parsed:
            return ""
        return str(parsed.get("body") or "").strip()

    async def _skillnet_install_background(
        self,
        install_id: str,
        skill_url: str,
        force: bool,
        mirror_url: str | None = None,
    ) -> None:
        try:
            result = await asyncio.to_thread(self._skillnet_install_files_sync, skill_url, force, mirror_url)
        except InventoryLockTimeout:
            self._skillnet_install_jobs[install_id] = {
                **_inventory_busy_result(), "status": "failed",
            }
            return
        except Exception as exc:
            logger.error("SkillNet 后台安装异常: %s", exc)
            raw = str(exc).strip()
            self._skillnet_install_jobs[install_id] = {
                "status": "failed",
                "detail": raw or "安装失败，请重试。",
                **(
                    {}
                    if raw
                    else {
                        "detail_key": "skills.skillNet.errors.installFailedFallback",
                    }
                ),
            }
            return

        if not result.get("ok"):
            job_entry: dict[str, Any] = {
                "status": "failed",
                "detail": result.get("detail", "安装失败，请重试。"),
            }
            if result.get("detail_key"):
                job_entry["detail_key"] = result["detail_key"]
            if result.get("detail_params") is not None:
                job_entry["detail_params"] = result["detail_params"]
            if result.get("code"):
                job_entry["code"] = result["code"]
            self._skillnet_install_jobs[install_id] = job_entry
            return

        skill_name = result["skill_name"]
        self._notify_asset_scan_operation()
        hook = self._skillnet_install_complete_hook
        if hook is not None:
            try:
                await hook()
            except Exception as exc:
                logger.error("SkillNet 安装完成后 hook 失败: %s", exc)
                self._skillnet_install_jobs[install_id] = {
                    "status": "failed",
                    "detail": "技能已安装，请手动刷新页面生效。",
                    "detail_key": "skills.skillNet.errors.reloadRequired",
                }
                return

        self._skillnet_install_jobs[install_id] = {
            "status": "done",
            "skill": {"name": skill_name, "source": "skillnet"},
        }

    def _skillnet_install_files_sync(
        self, skill_url: str, force: bool, mirror_url: str | None = None
    ) -> dict[str, Any]:
        """下载不占库存锁；在同一锁内完成文件落盘及状态登记。"""
        try:
            with tempfile.TemporaryDirectory(prefix="jiuwenswarm_skillnet_") as tmpdir:
                tmp_path = Path(tmpdir)
                download_path_str = self._skillnet_download_sync(skill_url, str(tmp_path), mirror_url)
                download_path = Path(download_path_str).resolve()
                if not download_path.exists():
                    return {
                        "ok": False,
                        "detail": "下载失败，请重试。",
                        "detail_key": "skills.skillNet.errors.downloadFailed",
                    }

                # 库在部分文件下载失败时仍会返回路径，只有找到 SKILL.md 才视为下载完整，才继续后续逻辑
                skill_dir = self._locate_skill_dir(download_path)
                if skill_dir is None:
                    return {
                        "ok": False,
                        "detail": "下载未完成或内容不完整，未找到 SKILL.md，请重试。",
                        "detail_key": "skills.skillNet.errors.skillMdNotFound",
                    }

                meta = self._assert_skill_package_safe(skill_dir)
                skill_name = meta["name"]
                return self._commit_skillnet_install(skill_dir, skill_name, meta, skill_url, force=force)
        except InventoryLockTimeout:
            return {**_inventory_busy_result(), "ok": False}
        except SkillRpcError as exc:
            return {"ok": False, "detail": str(exc), "code": exc.code}
        except SkillNetEmptyDownloadError as exc:
            logger.error("SkillNet 下载失败: %s", exc)
            out: dict[str, Any] = {
                "ok": False,
                "detail_key": exc.detail_key,
                "detail": "",
            }
            out["detail_params"] = exc.detail_params
            return out
        except SkillNetInstallError as exc:
            logger.error("SkillNet 安装失败: %s", exc.detail or exc.detail_key)
            out2: dict[str, Any] = {
                "ok": False,
                "detail_key": exc.detail_key,
                "detail": exc.detail,
            }
            if exc.detail_params:
                out2["detail_params"] = exc.detail_params
            return out2
        except Exception as exc:
            logger.error("SkillNet 下载失败: %s", exc)
            raw = str(exc).strip()
            detail = raw or "安装失败，请重试。"
            extra: dict[str, Any] = {}
            if not raw:
                extra["detail_key"] = "skills.skillNet.errors.installFailedFallback"
            return {"ok": False, "detail": detail, **extra}

    def _commit_skillnet_install(
        self, skill_dir: Path, skill_name: str, meta: dict[str, Any], skill_url: str, *, force: bool,
    ) -> dict[str, Any]:
        """Serialize the worker's inventory write with Pack install/recovery."""
        with inventory_mutex(self._skills_dir):
            self.reload_state()
            conflict = builtin_catalog_name_conflict(self._skills_dir, skill_name)
            if conflict:
                return {"ok": False, "code": ERROR_SKILL_IS_BUILTIN, "detail": conflict,
                "detail_key": "skills.errors.builtinCapability",
                "detail_params": {"name": skill_name}}
            dest = _safe_child_path(self._skills_dir, skill_name, "skill")
            if _exists_long(dest):
                if not force:
                    return {
                        "ok": False,
                        "detail": "该技能已安装。",
                        "detail_key": "skills.skillNet.errors.skillAlreadyInstalled",
                    }
                protected_packs = [
                    pack for pack in referencing_skillpacks(self._skills_dir, skill_name)
                    if is_skillpack(self._skills_dir / pack)
                ]
                if protected_packs:
                    return {
                        "ok": False, "code": "SKILL_REFERENCED_BY_PACK",
                        "detail": f"该 Skill 仍被 SkillPack 引用，不能覆盖：{', '.join(protected_packs)}",
                    }
                _safe_rmtree(dest)

            _copytree_long(skill_dir, dest)
            self._normalize_skill_permissions(dest)
            for mirror_root in self._get_mirror_skills_dirs():
                mirror_dest = _safe_child_path(mirror_root, skill_name, "skill")
                if _exists_long(mirror_dest):
                    if not force:
                        continue
                    _safe_rmtree(mirror_dest)
                _mkdir_long(mirror_root)
                _copytree_long(skill_dir, mirror_dest)
                self._normalize_skill_permissions(mirror_dest)
            try:
                self._add_local_skill({
                    "name": skill_name, "origin": skill_url, "source": "skillnet",
                    "installed_at": datetime.now(timezone.utc).isoformat(),
                })
                self._add_installed_plugin({
                    "name": skill_name, "marketplace": "skillnet", "version": meta.get("version", ""),
                    "commit": "", "source": "skillnet",
                    "installed_at": datetime.now(timezone.utc).isoformat(),
                })
                self._refresh_agent_data_indexes()
            except Exception as exc:
                logger.error("SkillNet 写入状态失败: %s", exc)
                return {
                    "ok": False, "detail": "安装完成但保存配置失败，请刷新页面重试。",
                    "detail_key": "skills.skillNet.errors.saveConfigFailed",
                }
            return {"ok": True, "skill_name": skill_name, "meta": meta, "skill_url": skill_url}

    async def handle_skills_uninstall(self, params: dict) -> dict:
        """卸载已安装的 skill.

        params:
            name: skill 名称
            origin: 可选。企业版按 origin 精确删除，避免同名另一条被清掉。
        """
        try:
            result = await asyncio.to_thread(self._handle_skills_uninstall, params)
            if isinstance(result, dict) and result.get("success"):
                self._notify_asset_scan_operation()
            return result
        except InventoryLockTimeout:
            return _inventory_busy_result()

    async def handle_skills_uninstall_batch(self, params: dict) -> dict:
        """Uninstall several skills, reusing the single-skill uninstall for each item.

        The request is rejected before any delete when its shape or size is invalid.
        Skill packs run before other items. A member that disappears with a pack
        removed in this same request is reported as success.
        """
        prepared, rejected = self._prepare_uninstall_batch(params.get("items"))
        if rejected is not None:
            return rejected
        classified = [self._classify_uninstall_batch_item(item) for item in prepared]
        order = [index for index, info in enumerate(classified) if info["is_pack"]]
        order.extend(index for index, info in enumerate(classified) if not info["is_pack"])
        results: list[dict | None] = [None] * len(prepared)
        removed_packs: set[str] = set()
        for index in order:
            item = prepared[index]
            info = classified[index]
            result = await self._run_uninstall_batch_item(item)
            if info["is_pack"] and result.get("success") and info["pack_name"]:
                removed_packs.add(info["pack_name"])
            covered = info["covered_packs"]
            if (
                not result.get("success")
                and result.get("error_code") == "not_found"
                and any(pack_name in removed_packs for pack_name in covered)
            ):
                result = {
                    "name": item["name"],
                    "origin": item["origin"],
                    "success": True,
                    "removed_with_pack": True,
                }
            results[index] = result
        finished = [item for item in results if item is not None]
        succeeded = sum(1 for item in finished if item.get("success"))
        return {
            "success": succeeded == len(finished),
            "total": len(finished),
            "succeeded_count": succeeded,
            "failed_count": len(finished) - succeeded,
            "results": finished,
        }

    def _prepare_uninstall_batch(
        self,
        items: object,
    ) -> tuple[list[dict[str, str]], dict | None]:
        """Validate and dedupe a batch. A returned error means nothing was deleted."""
        if not isinstance(items, list):
            return [], self._reject_uninstall_batch("invalid_params", "items must be a list")
        prepared: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for item in items:
            if not isinstance(item, dict):
                return [], self._reject_uninstall_batch("invalid_params", "each item must be an object")
            name_raw = item.get("name")
            if not isinstance(name_raw, str) or not name_raw.strip():
                return [], self._reject_uninstall_batch(
                    "invalid_params",
                    "name must be a non-empty string",
                )
            if "origin" in item and item.get("origin") is not None and not isinstance(item.get("origin"), str):
                return [], self._reject_uninstall_batch("invalid_params", "origin must be a string")
            origin_raw = item.get("origin")
            origin = origin_raw.strip() if isinstance(origin_raw, str) else ""
            name = name_raw.strip()
            identity = (name, _batch_lookup_origin(origin))
            if identity in seen:
                continue
            seen.add(identity)
            prepared.append({"name": name, "origin": origin})
        if not prepared:
            return [], self._reject_uninstall_batch("invalid_params", "items must not be empty")
        if len(prepared) > BATCH_UNINSTALL_LIMIT:
            return [], self._reject_uninstall_batch(
                "batch_too_large",
                f"at most {BATCH_UNINSTALL_LIMIT} skills can be uninstalled at once",
            )
        return prepared, None

    @staticmethod
    def _reject_uninstall_batch(error_code: str, message: str) -> dict:
        return {
            "success": False,
            "total": 0,
            "succeeded_count": 0,
            "failed_count": 0,
            "error_code": error_code,
            "error_message": message,
            "results": [],
        }

    def _batch_resolve_directory(self, name: str, origin: str) -> tuple[str, Path | None]:
        """Locate one batch item without changing the installation."""
        resolved_name = name
        origin = _batch_lookup_origin(origin)
        if origin:
            installation = self._find_web_uninstall_installation(name=name, origin=origin)
            if installation is None:
                return name, None
            resolved_name = str(installation.get("name") or name).strip() or name
            entity = str(installation.get("entity_dir") or "").strip()
            if entity:
                try:
                    entity_name = _safe_path_name(entity, "skill")
                    dest = _safe_child_path(self._skills_dir, entity_name, "skill")
                except ValueError:
                    dest = None
                else:
                    if _is_dir_long(dest):
                        return resolved_name, dest
            return resolved_name, self._resolve_local_skill_dir(resolved_name)
        return name, self._resolve_local_skill_dir(name)

    @staticmethod
    def _batch_directory_inside(child: Path, parent: Path) -> bool:
        try:
            child.resolve().relative_to(parent.resolve())
        except (OSError, ValueError):
            return False
        return child.resolve() != parent.resolve()

    def _classify_uninstall_batch_item(self, item: dict[str, str]) -> dict:
        """Read whether the item is a pack and which packs physically contain it."""
        name = item["name"]
        resolved_name, dest = self._batch_resolve_directory(name, item.get("origin") or "")
        is_pack = bool(
            dest is not None
            and _is_dir_long(dest)
            and (is_skillpack(dest) or is_container_skillpack(dest))
        )
        referencing = list(referencing_skillpacks(self._skills_dir, resolved_name))
        if resolved_name != name:
            for pack_name in referencing_skillpacks(self._skills_dir, name):
                if pack_name not in referencing:
                    referencing.append(pack_name)
        covered: list[str] = []
        if dest is not None:
            for pack_name in referencing:
                pack_dir = self._skills_dir / pack_name
                if self._batch_directory_inside(dest, pack_dir):
                    covered.append(pack_name)
        return {
            "is_pack": is_pack,
            "pack_name": dest.name if is_pack and dest is not None else "",
            "covered_packs": covered,
        }

    async def _run_uninstall_batch_item(self, item: dict[str, str]) -> dict:
        name = item["name"]
        reported_origin = item.get("origin") or ""
        origin = _batch_lookup_origin(reported_origin)
        if origin:
            installation = self._find_web_uninstall_installation(name=name, origin=origin)
            if installation is None:
                return self._normalize_uninstall_batch_result(
                    name,
                    reported_origin,
                    {
                        "success": False,
                        "error_code": "not_found",
                        "error_message": f"skill `{name}` is not installed",
                    },
                )
            call = {
                "name": str(installation.get("name") or name).strip() or name,
                "origin": str(installation.get("origin") or origin).strip() or origin,
            }
        else:
            call = {"name": name}
        raw = await self.handle_skills_uninstall(call)
        if not isinstance(raw, dict):
            raw = {"success": False, "detail": "uninstall failed"}
        return self._normalize_uninstall_batch_result(name, reported_origin, raw)

    @staticmethod
    def _normalize_uninstall_batch_result(name: str, origin: str, raw: dict) -> dict:
        """Map one existing uninstall payload onto the batch item contract."""
        if raw.get("success"):
            return {
                "name": name,
                "origin": origin,
                "success": True,
                "removed_with_pack": False,
            }
        known = {
            "prebuilt_not_removable",
            "SKILL_REFERENCED_BY_PACK",
            "SKILL_REMOVE_FAILED",
            "SKILL_INVENTORY_BUSY",
            "not_found",
        }
        code = str(raw.get("error_code") or raw.get("code") or "").strip()
        detail = str(raw.get("detail") or raw.get("error_message") or "")
        if code not in known:
            code = "not_found" if detail.startswith("未找到 skill:") else "uninstall_failed"
        result: dict[str, Any] = {
            "name": name,
            "origin": origin,
            "success": False,
            "error_code": code,
            "error_message": str(raw.get("error_message") or raw.get("detail") or ""),
            "removed_with_pack": False,
        }
        detail_key = str(raw.get("detail_key") or "").strip()
        if detail_key:
            result["detail_key"] = detail_key
        packs = raw.get("referencing_skillpacks")
        if isinstance(packs, list) and packs:
            result["referencing_skillpacks"] = packs
        return result

    @inventory_mutation
    @_state_transactional
    def _handle_skills_uninstall(self, params: dict) -> dict:
        name_raw = params.get("name")
        # name=[] / 非字符串曾被 str(...) 或 Gateway 编成 "%5B%5D"，校验失败应在门口拒绝（#169）。
        if name_raw is not None and not isinstance(name_raw, str):
            return {
                "success": False,
                "error_code": "invalid_params",
                "error_message": "name must be a string",
                "detail": "name must be a string",
            }
        # origin={} 等假值非字符串曾被 `or ""` 当成缺省，退化成按 name 误删。
        origin_raw = params.get("origin")
        if origin_raw is not None and not isinstance(origin_raw, str):
            return {
                "success": False,
                "error_code": "invalid_params",
                "error_message": "origin must be a string",
                "detail": "origin must be a string",
            }
        raw_name = str(name_raw or "").strip()
        raw_origin = str(origin_raw or "").strip() or None
        # 有 origin 时复用 web/batch 兼容解析（含 local_skills 旧账本）；
        # 未命中不得回退按 name 误删同名安装（#8297）。
        if not raw_name:
            installation = None
        elif raw_origin:
            installation = self._find_web_uninstall_installation(
                name=raw_name, origin=raw_origin
            )
            if installation is None:
                return {
                    "success": False,
                    "error_code": "not_found",
                    "error_message": f"skill `{raw_name}` is not installed",
                    "detail": f"未找到 skill: {raw_name}",
                }
            raw_name = str(installation.get("name") or raw_name).strip() or raw_name
            raw_origin = str(installation.get("origin") or raw_origin).strip() or None
            params = {**params, "name": raw_name, "origin": raw_origin or ""}
        else:
            installation = self._find_skill_installation(name=raw_name)
        # 预置与内置在各版本都不可卸载。内置安装副本和源码目录一样不能删；
        # 账本已标明 user/prebuilt 的同名技能仍按原记录卸载。
        source_type = (
            str(installation.get("source_type") or "").strip()
            if installation is not None
            else ""
        )
        if installation is not None and self._is_builtin_installation_record(installation):
            return {
                "success": False,
                "error_code": "prebuilt_not_removable",
                "error_message": "内置技能不允许删除",
                "detail": "内置技能不允许删除",
            }
        if source_type == "prebuilt":
            return {
                "success": False,
                "error_code": "prebuilt_not_removable",
                "error_message": "prebuilt skill is managed by administrator",
                "detail": "企业预置技能由管理员统一管理，不允许卸载。",
            }
        if installation is not None and installation.get("entity_dir"):
            try:
                entity_name = _safe_path_name(str(installation.get("entity_dir")), "skill")
                logical_name = _safe_path_name(
                    str(installation.get("name") or raw_name),
                    "skill",
                )
            except ValueError as exc:
                return {"success": False, "detail": str(exc)}
            dest = _safe_child_path(self._skills_dir, entity_name, "skill")
            if not _is_dir_long(dest):
                return {"success": False, "detail": f"未找到 skill: {logical_name}"}
            protected = self._referenced_member_uninstall_error(entity_name, logical_name)
            if protected is not None:
                return protected
            removed = self._remove_skill_copies(dest)
            if not removed:
                return self._skill_remove_failed_result(logical_name)
            origin = str(installation.get("origin") or raw_origin or "").strip() or None
            self._remove_installed_plugin(logical_name, origin=origin)
            self._remove_local_skill(logical_name, origin=origin)
            self.remove_skill_config(logical_name)
            self._refresh_agent_data_indexes()
            return {"success": True, "name": logical_name}
        return self._uninstall_skill_body(params)

    def _referenced_member_uninstall_error(self, *names: str) -> dict | None:
        referenced_packs = set()
        for name in names:
            referenced_packs.update(referencing_skillpacks(self._skills_dir, name))
        protected_packs = sorted(pack for pack in referenced_packs if is_skillpack(self._skills_dir / pack))
        if not protected_packs:
            return None
        return {
            "success": False, "code": "SKILL_REFERENCED_BY_PACK",
            "detail": f"该 Skill 仍被 SkillPack 引用，不能卸载：{', '.join(protected_packs)}",
            "referencing_skillpacks": protected_packs,
        }

    def _remove_skill_copies(self, dest: Path) -> bool:
        """Remove the primary skill directory and mirror copies.

        The primary copy is authoritative: if it cannot be removed, the mirror
        copies are left alone and the caller must report the uninstall as
        failed. Mirror failures are logged but do not keep an already removed
        primary skill registered.
        """
        if not _safe_rmtree(dest):
            logger.warning("[SkillManager] failed to remove skill directory: %s", dest)
            return False
        failed: list[str] = []
        for mirror_root in self._get_mirror_skills_dirs():
            mirror_dest = _safe_child_path(mirror_root, dest.name, "skill")
            if _is_dir_long(mirror_dest) and not _safe_rmtree(mirror_dest):
                failed.append(str(mirror_dest))
        if failed:
            logger.warning("[SkillManager] failed to remove mirrored skill copies: %s", failed)
        return True

    @staticmethod
    def _skill_remove_failed_result(skill_name: str) -> dict[str, Any]:
        detail = "技能目录删除失败，文件可能正在被占用或权限不足。请关闭占用该技能文件的程序后重试。"
        return {
            "success": False,
            "name": skill_name,
            "error_code": ERROR_SKILL_REMOVE_FAILED,
            "error_message": detail,
            "detail": detail,
        }

    def _uninstall_skill_body(self, params: dict) -> dict:
        raw_name = params.get("name", "")
        # 先类型后判空：name=[] 等假值非字符串不得落成「缺少参数」。
        if raw_name is not None and raw_name != "" and not isinstance(raw_name, str):
            return {
                "success": False,
                "error_code": "invalid_params",
                "error_message": "name must be a string",
                "detail": "name must be a string",
            }
        if not isinstance(raw_name, str) or not raw_name.strip():
            return {"success": False, "detail": "缺少参数: name"}
        origin_raw = params.get("origin")
        if origin_raw is not None and not isinstance(origin_raw, str):
            return {
                "success": False,
                "error_code": "invalid_params",
                "error_message": "origin must be a string",
                "detail": "origin must be a string",
            }
        try:
            name = _safe_path_name(raw_name, "skill")
        except ValueError as exc:
            # name 含不安全字符（如 /），从 local_skills 的 origin 提取 slug
            slug = ""
            for ls in self._state.get("local_skills", []):
                if isinstance(ls, dict) and ls.get("name") == raw_name:
                    origin = str(ls.get("origin", ""))
                    if ":" in origin:
                        slug = origin.rsplit(":", 1)[-1]
                    break
            if slug:
                try:
                    name = _safe_path_name(slug, "skill")
                except ValueError:
                    _log_rejected_name("skills.uninstall", "skill", raw_name, exc)
                    return {"success": False, "detail": str(exc)}
            else:
                _log_rejected_name("skills.uninstall", "skill", raw_name, exc)
                return {"success": False, "detail": str(exc)}

        # 显式 origin 须经兼容解析命中后再删目录，避免未知来源按名称误删（#8297）。
        origin = str(origin_raw or "").strip() or None
        if origin is not None:
            lookup_name = str(raw_name or name).strip()
            if self._find_web_uninstall_installation(name=lookup_name, origin=origin) is None:
                return {
                    "success": False,
                    "error_code": "not_found",
                    "error_message": f"skill `{lookup_name}` is not installed",
                    "detail": f"未找到 skill: {lookup_name}",
                }

        # 使用 _resolve_local_skill_dir 正确解析技能目录（处理 name 与文件夹名称不一致的情况）
        dest = self._resolve_local_skill_dir(name)
        if dest is None:
            return {"success": False, "detail": f"未找到 skill: {name}"}
        affected_skillpacks = referencing_skillpacks(self._skills_dir, name)
        protected = self._referenced_member_uninstall_error(name)
        if protected is not None:
            return protected

        # 检查是否为真正的内置技能（源码目录中的，不允许删除）
        builtin_dir = get_builtin_skills_dir()
        if _exists_long(builtin_dir):
            # 检查 builtin 技能目录中是否有该技能
            builtin_skill_path = None
            direct_builtin = _safe_child_path(builtin_dir, name, "skill")
            if _is_dir_long(direct_builtin):
                builtin_skill_path = direct_builtin
            else:
                # 遍历 builtin 目录，通过解析 SKILL.md 查找匹配的技能
                for child in builtin_dir.iterdir():
                    if not _is_dir_long(child) or child.name.startswith("_"):
                        continue
                    md = self._try_find_skill_file(child)
                    if md is None:
                        continue
                    meta = self._parse_skill_md(md)
                    if meta and meta.get("name") == name:
                        builtin_skill_path = child
                        break

            if builtin_skill_path:
                if dest.resolve() == builtin_skill_path.resolve():
                    return {"success": False, "detail": "内置技能不允许删除"}

        # 内置技能拒绝校验通过后才备份，避免拒绝路径留下无意义备份文件
        member_backup = self._capture_container_member_backup(name, dest)

        removed = self._remove_skill_copies(dest)
        if not removed:
            return self._skill_remove_failed_result(name)

        self._remove_installed_plugin(str(name or raw_name), origin=origin)
        self._remove_local_skill(str(name or raw_name), origin=origin)
        # 卸载时一并清掉该 skill 的 enabled 配置，避免重装同名 skill 时沿用旧的禁用状态。
        self.remove_skill_config(raw_name)
        self._refresh_agent_data_indexes()
        if affected_skillpacks:
            logger.info(
                "[SkillPack] member uninstalled: member=%s affected=%s",
                name,
                self._skillpack_impacts(affected_skillpacks),
            )
        return {"success": True, "restorable": member_backup is not None}

    def _locate_pack_for_member(self, member_name: str, member_dir: Path) -> Path | None:
        """找到包含 member_dir 的技能包目录（标准包或容器包）。"""
        for child in self._skills_dir.iterdir():
            if not _is_dir_long(child) or child.name.startswith("_"):
                continue
            if is_container_skillpack(child):
                resolved_member = find_container_member_dir(child, member_name)
                if resolved_member is not None and resolved_member.resolve() == member_dir.resolve():
                    return child
                continue
            if not is_skillpack(child):
                continue
            if child.resolve() == member_dir.parent.resolve():
                return child
        return None

    def _capture_container_member_backup(self, member_name: str, member_dir: Path) -> Path | None:
        """卸载技能包成员前把成员目录备份到包内。

        备份让「卸载成员」可被单个「安装」操作从本地恢复，无需重新
        下载完整技能包。备份目录以 ``_`` 开头，不会被成员扫描列出。
        """
        pack_dir = self._locate_pack_for_member(member_name, member_dir)
        if pack_dir is None:
            return None
        backup_root = member_backup_dir(pack_dir)
        backup_dest = backup_root / member_dir.name
        try:
            if _exists_long(backup_dest):
                _safe_rmtree(backup_dest)
            _mkdir_long(backup_root)
            _copytree_long(member_dir, backup_dest)
        except OSError:
            logger.warning(
                "[SkillPack] member backup failed: member=%s pack=%s",
                member_name,
                pack_dir.name,
                exc_info=True,
            )
            return None
        logger.info(
            "[SkillPack] member backup captured: member=%s pack=%s",
            member_name,
            pack_dir.name,
        )
        return backup_dest

    async def handle_skills_pack_member_install(self, params: dict) -> dict:
        """从包内备份恢复一个已卸载的技能包成员。

        params:
            pack: 技能包名称
            name: 成员技能名称
        """
        pack_name = str(params.get("pack") or "").strip()
        member_name = str(params.get("name") or "").strip()
        if not pack_name or not member_name:
            return {"success": False, "detail": "缺少参数: pack/name"}
        try:
            pack_name = _safe_path_name(pack_name, "skill")
        except ValueError as exc:
            _log_rejected_name("skills.pack_member.install", "pack", pack_name, exc)
            return {"success": False, "detail": str(exc)}
        try:
            member_name = _safe_path_name(member_name, "skill")
        except ValueError as exc:
            _log_rejected_name("skills.pack_member.install", "skill", member_name, exc)
            return {"success": False, "detail": str(exc)}

        try:
            pack_dir = _safe_child_path(self._skills_dir, pack_name, "skill")
        except ValueError as exc:
            return {"success": False, "detail": str(exc)}
        if not _is_dir_long(pack_dir) or not (is_skillpack(pack_dir) or is_container_skillpack(pack_dir)):
            return {"success": False, "detail": f"未找到技能包: {pack_name}"}

        backup_src = member_backup_dir(pack_dir) / member_name
        if not _is_dir_long(backup_src):
            return {"success": False, "detail": f"未找到技能 {member_name} 的本地备份"}

        dest = pack_dir / member_name if is_skillpack(pack_dir) else container_members_root(pack_dir) / member_name

        def _restore_member_and_refresh() -> dict[str, Any] | None:
            try:
                if _exists_long(dest):
                    _safe_rmtree(dest)
                _copytree_long(backup_src, dest)
            except OSError as exc:
                logger.warning(
                    "[SkillPack] member restore failed: member=%s pack=%s error=%s",
                    member_name,
                    pack_name,
                    exc,
                )
                return {"success": False, "detail": f"恢复失败: {exc}"}

            # 恢复后自动登记（若未登记），使「我的技能」立即可见。
            self._register_unmanaged_local_skills()
            self._refresh_agent_data_indexes()
            return None

        failure = await asyncio.to_thread(_restore_member_and_refresh)
        if failure is not None:
            return failure
        logger.info(
            "[SkillPack] member restored: member=%s pack=%s",
            member_name,
            pack_name,
        )
        self._notify_asset_scan_operation()
        return {"success": True, "name": member_name, "pack": pack_name}

    async def handle_skills_import_local(self, params: dict) -> dict:
        """从 download_token、本地路径或远程归档 URL 导入 skill.

        ``download_token`` 与 ``path`` 必须且只能提供一个。
        """
        params = params or {}
        download_token = str(params.get("download_token") or "").strip()
        raw_path = params.get("path")
        path_str = str(raw_path).strip() if raw_path is not None else ""
        force = bool(params.get("force", False))
        checksum_sha256 = str(params.get("checksum_sha256", "") or "").strip()
        session_id = str(
            params.get("_session_id") or params.get("session_id") or ""
        ).strip()

        has_token = bool(download_token)
        has_path = bool(path_str)
        if has_token == has_path:
            raise SkillRpcError(
                ERROR_SKILL_INVALID_PACKAGE,
                "download_token 与 path 必须且只能提供一个",
            )

        logger.info(
            "[SkillManager] import_local called: token=%s path=%r force=%s remote=%s",
            bool(download_token),
            path_str if has_path else "",
            force,
            self._is_http_download_target(path_str) if has_path else False,
        )

        if has_token:
            result = await self._import_local_from_download_token(
                download_token,
                force=force,
                session_id=session_id,
            )
            if isinstance(result, dict) and result.get("success"):
                self._notify_asset_scan_operation()
            return result

        if self._is_http_download_target(path_str):
            try:
                result = await self._import_skill_from_remote_archive(
                    download_url=path_str,
                    force=force,
                    checksum_sha256=checksum_sha256,
                )
                if isinstance(result, dict) and result.get("success"):
                    self._notify_asset_scan_operation()
                return result
            except SkillRpcError:
                raise
            except Exception as exc:
                logger.error("remote archive import failed: %s", exc)
                return {"success": False, "detail": str(exc)[:500]}

        try:
            result = await asyncio.to_thread(
                self._import_local_from_path,
                Path(path_str).expanduser(),
                force=force,
                origin=path_str,
            )
            if isinstance(result, dict) and result.get("success"):
                self._notify_asset_scan_operation()
            return result
        except InventoryLockTimeout:
            return _inventory_busy_result()

    async def _import_local_from_download_token(
        self,
        download_token: str,
        *,
        force: bool,
        session_id: str,
    ) -> dict[str, Any]:
        """通过 send_file_to_user 签发的短期令牌导入 Skill 包."""
        from jiuwenswarm.agents.harness.common.tools.web_file_download import (
            validate_file_download_token,
        )

        if not session_id:
            raise SkillRpcError(
                ERROR_SKILL_DOWNLOAD_TOKEN_INVALID,
                "缺少会话信息，无法校验 download_token",
            )

        from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

        enterprise = is_enterprise()
        if enterprise:
            from jiuwenswarm.common.obs_files import AttachmentStore

            tenant = TenantContext.current_tenant_key()
            if not tenant:
                raise SkillRpcError(ERROR_SKILL_DOWNLOAD_TOKEN_INVALID, "download_token 租户不匹配")
            try:
                store = AttachmentStore.from_env()
                key = store.download_key(download_token, tenant)
            except (ValueError, RuntimeError) as exc:
                raise SkillRpcError(ERROR_SKILL_DOWNLOAD_TOKEN_INVALID, "download_token 租户不匹配或对象存储不可用") from exc
            payload = {"name": Path(key).name}
        else:
            payload = validate_file_download_token(download_token, session_id=session_id, check_expiry=True)
            if not payload:
                raise SkillRpcError(ERROR_SKILL_DOWNLOAD_TOKEN_INVALID, "download_token 无效、已过期或会话不匹配")

        with tempfile.TemporaryDirectory(prefix="jiuwenswarm_import_token_") as tmpdir:
            tmp_path = Path(tmpdir)
            if enterprise:
                src = tmp_path / payload["name"]
                try:
                    data = await asyncio.to_thread(store.read_download, download_token, tenant, session_id)
                    src.write_bytes(data)
                except Exception as exc:
                    raise SkillRpcError(
                        ERROR_SKILL_DOWNLOAD_TOKEN_INVALID, "无法读取交付对象或文件校验失败"
                    ) from exc
            else:
                file_path_raw = str(payload.get("path") or "").strip()
                if not file_path_raw:
                    raise SkillRpcError(ERROR_SKILL_DOWNLOAD_TOKEN_INVALID, "download_token 未绑定有效文件路径")
                try:
                    src = Path(file_path_raw).resolve(strict=True)
                except (OSError, RuntimeError) as exc:
                    raise SkillRpcError(
                        ERROR_SKILL_DOWNLOAD_TOKEN_INVALID, f"令牌指向的文件不存在: {file_path_raw}"
                    ) from exc
            if not self._is_skill_package_file(src):
                raise SkillRpcError(ERROR_SKILL_DOWNLOAD_TOKEN_INVALID, "令牌文件不是可识别的 .skill 或 Skill zip 包")

            def _extract_and_install_token() -> dict[str, Any]:
                try:
                    skill_dir = self._extract_skill_package_file(src, tmp_path)
                except SkillRpcError:
                    raise
                except Exception as exc:
                    logger.warning("[SkillManager] token package extract failed: %s", exc)
                    raise SkillRpcError(
                        ERROR_SKILL_INVALID_PACKAGE,
                        f"无法解包 Skill 文件: {exc}",
                    ) from exc
                return self._install_imported_skill_dir(
                    skill_dir,
                    force=force,
                    origin=f"download_token:{src.name}",
                )

            try:
                return await asyncio.to_thread(_extract_and_install_token)
            except InventoryLockTimeout:
                return _inventory_busy_result()

    @staticmethod
    def _is_skill_package_file(path: Path) -> bool:
        """判断是否为可导入的 Skill 包文件（``.skill`` / ``.zip``）."""
        if not _is_file_long(path):
            return False
        name = path.name.lower()
        return (
            name.endswith(".zip")
            or name.endswith(".skill")
            or name.endswith(".skill.zip")
        )

    def _extract_skill_package_file(self, src: Path, dest_dir: Path) -> Path:
        """安全解包 Skill 包文件，返回含 SKILL.md 的根目录."""
        try:
            self._safe_extract_zip_to_dir(src, dest_dir)
        except zipfile.BadZipFile as exc:
            raise SkillRpcError(
                ERROR_SKILL_INVALID_PACKAGE,
                "不是有效的 Skill zip/.skill 包",
                detail_key="skills.errors.uploadUnpackFailed",
                detail_params={"error": str(exc)},
            ) from exc
        except SkillRpcError:
            raise
        except Exception as exc:
            msg = str(exc)
            lower = msg.lower()
            path_related = "路径" in msg or "path" in lower
            zip_or_link = "zip" in lower or "symlink" in lower
            if path_related or zip_or_link:
                raise SkillRpcError(
                    ERROR_SKILL_UNSAFE_PATH,
                    msg,
                    detail_key="skills.errors.uploadUnsafePath",
                ) from exc
            raise

        skill_dir = self._locate_skill_dir(dest_dir)
        if skill_dir is None:
            raise SkillRpcError(
                ERROR_SKILL_INVALID_PACKAGE,
                "包内未找到 SKILL.md，不是有效 Skill 包",
                detail_key="skills.errors.uploadMissingSkillMd",
            )
        self._assert_skill_package_safe(skill_dir)
        return skill_dir

    async def handle_skills_import_upload(self, params: dict) -> dict:
        """浏览器上传的本地 ``.zip`` Skill 包安装到 workspace.

        仅接受 ``.zip``；``overwrite=false`` 且同名已存在时返回 ``SKILL_ALREADY_EXISTS``。
        """
        params = params or {}
        path_str = str(params.get("path") or "").strip()
        overwrite = self._parse_overwrite(params.get("overwrite", False))
        if not path_str:
            raise SkillRpcError(
                ERROR_SKILL_INVALID_PACKAGE,
                "缺少上传文件路径",
                detail_key="skills.errors.uploadMissingPath",
            )

        src = Path(path_str)
        try:
            src = src.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise SkillRpcError(
                ERROR_SKILL_INVALID_PACKAGE,
                f"上传文件不存在: {path_str}",
                detail_key="skills.errors.uploadFileMissing",
                detail_params={"path": path_str},
            ) from exc

        try:
            if not src.is_file():
                raise SkillRpcError(
                    ERROR_SKILL_INVALID_PACKAGE,
                    "上传内容不是文件",
                    detail_key="skills.errors.uploadMustBeFile",
                )
            name_lower = src.name.lower()
            if name_lower.endswith(".skill") or name_lower.endswith(".skill.zip"):
                raise SkillRpcError(
                    ERROR_SKILL_INVALID_PACKAGE,
                    "仅接受 .zip 文件",
                    detail_key="skills.errors.uploadSkillZipRejected",
                )
            if not name_lower.endswith(".zip"):
                raise SkillRpcError(
                    ERROR_SKILL_INVALID_PACKAGE,
                    "仅接受 .zip 文件",
                    detail_key="skills.errors.uploadZipOnly",
                )

            size = src.stat().st_size
            if size > SKILL_ZIP_MAX_UPLOAD_BYTES:
                raise SkillRpcError(
                    ERROR_SKILL_FILE_TOO_LARGE,
                    f"上传包超过限制（{SKILL_ZIP_MAX_UPLOAD_BYTES} 字节）",
                    detail_key="skills.errors.skillPackageTooLarge",
                    detail_params={
                        "sizeMB": format_size_mb(size),
                        "limitMB": format_size_mb(SKILL_ZIP_MAX_UPLOAD_BYTES),
                    },
                )

            def _extract_and_install() -> dict[str, Any]:
                with tempfile.TemporaryDirectory(prefix="jiuwenswarm_import_upload_") as tmpdir:
                    skill_dir = self._extract_skill_package_file(src, Path(tmpdir))
                    return self._install_imported_skill_dir(
                        skill_dir,
                        force=overwrite,
                        origin="file-api:upload",
                        conflict_code=ERROR_SKILL_ALREADY_EXISTS,
                    )

            result = await asyncio.to_thread(_extract_and_install)
        except InventoryLockTimeout:
            # 技能目录锁超时：保留上传文件并返回结构化忙碌错误，允许用户重试。
            return _inventory_busy_result()
        except SkillRpcError as exc:
            # 同名冲突时保留上传文件，等待前端覆盖确认后的二次导入。
            if exc.code not in (
                ERROR_SKILL_ALREADY_EXISTS,
                ERROR_SKILL_IMPORT_OVERWRITE_REQUIRED,
            ):
                _discard_uploaded_skill_zip(src)
            raise
        except Exception:  # noqa: BLE001 - 清理后仍向上抛出原始异常
            _discard_uploaded_skill_zip(src)
            raise
        _discard_uploaded_skill_zip(src)
        if isinstance(result, dict) and result.get("success"):
            self._notify_asset_scan_operation()
        return result

    async def handle_skills_create_from_knowledge(self, params: dict) -> dict:
        """知识转 Skill：校验输入并准备隔离临时目录与 Agent follow-up.

        由上层静默跑主 Agent 后，再调用 ``finalize_create_from_knowledge`` 安装。
        历史同名时仅提示已存在，不提供覆盖安装路径。
        """
        params = params or {}
        link = str(params.get("link") or "").strip()
        file_path = str(params.get("file_path") or "").strip()
        skill_description = str(params.get("skill_description") or "").strip()
        preferred_name = str(params.get("skill_name") or "").strip()

        has_link = bool(link)
        has_file = bool(file_path)
        if has_link == has_file:
            raise SkillRpcError(
                ERROR_SKILL_KNOWLEDGE_INPUT_CONFLICT,
                "link 与 file 必须且只能提供一个",
            )

        if has_file:
            src = Path(file_path)
            try:
                src = src.resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                raise SkillRpcError(
                    ERROR_SKILL_INVALID_PACKAGE,
                    f"知识文档不存在: {file_path}",
                ) from exc
            if not src.is_file():
                raise SkillRpcError(ERROR_SKILL_INVALID_PACKAGE, "知识文档不是文件")
            size = src.stat().st_size
            if size > SKILL_ZIP_MAX_UPLOAD_BYTES:
                raise SkillRpcError(
                    ERROR_SKILL_FILE_TOO_LARGE,
                    f"知识文档超过限制（{SKILL_ZIP_MAX_UPLOAD_BYTES} 字节）",
                )
            file_path = str(src)

        occupied = self.list_installed_skill_dir_names()
        early_name = self._match_existing_knowledge_skill_name(
            preferred_name=preferred_name,
            link=link,
            file_path=file_path if has_file else "",
            occupied=occupied,
        )
        if early_name:
            return {
                "success": False,
                "code": ERROR_SKILL_ALREADY_EXISTS,
                "detail": f"skill {early_name} 已存在",
                "skill_name": early_name,
            }

        output_dir = Path(tempfile.mkdtemp(prefix="jiuwenswarm_skill_from_knowledge_"))
        skills = ["workswarm-builtin"]
        prompt_parts = [
            "请根据以下知识来源生成一个完整、可安装的 Skill，并写入指定输出目录。",
            f"输出目录（必须在此目录内生成含 SKILL.md 的 Skill 根目录）: {output_dir}",
            "请先读取内置能力目录，再读取 skill-creator；链接来源按该入口选择 skill-omni-creation。",
            "要求：",
            "1. SKILL.md 必须含有效 YAML front matter，name 与 description 均为非空字符串；",
            "2. 不得创建根级 .archive/；",
            "3. 不要调用 send_file_to_user；不要打包投递给用户；",
            "4. 最终 Skill 根目录只能写在上述输出目录内；禁止写入 workspace/skills/<name>（系统随后统一安装）；",
            "5. skill-omni-creation 仅允许用 scripts/work/<slug>/ 做中间缓存，完成后不要再复制到 workspace/skills；",
            "6. 若来源是文档/示例页且无需可执行脚本，跳过 code-writer/code-verifier，直接写 SKILL.md（可含 references），以缩短耗时；",
            "7. 生成后确保输出目录内可唯一定位 Skill 根目录。",
            "8. Skill 的 name 不得与已安装名称重复；若冲突请自动换一个未占用的 name（可加后缀）。",
        ]
        if occupied:
            preview = ", ".join(sorted(occupied)[:80])
            more = "…" if len(occupied) > 80 else ""
            prompt_parts.append(f"已安装 Skill 名称（禁止复用）: {preview}{more}")
        if preferred_name:
            prompt_parts.append(
                f"用户期望的 Skill name（若未被占用则必须使用）: {preferred_name}"
            )
        if skill_description:
            prompt_parts.append(
                f"用户对目标 Skill 的补充约束（不得当作 Skill 名称直接使用）: {skill_description}"
            )
        if has_link:
            prompt_parts.append(f"知识来源链接: {link}")
        else:
            prompt_parts.append(f"知识来源本地文档绝对路径: {file_path}")
        if _knowledge_skill_language() == "en":
            prompt_parts = self._knowledge_skill_prompt_parts_en(
                output_dir=output_dir,
                occupied=occupied,
                preferred_name=preferred_name,
                skill_description=skill_description,
                link=link if has_link else "",
                file_path=file_path if has_file else "",
            )

        return {
            "success": True,
            "result_type": "followup",
            "action": "run_create_from_knowledge",
            "followup_prompt": "\n".join(prompt_parts),
            "skills": skills,
            "output_dir": str(output_dir),
            "input_file": file_path if has_file else "",
            "link": link if has_link else "",
            "skill_description": skill_description,
            "trusted_dirs": [str(output_dir)]
            + ([str(Path(file_path).parent)] if has_file else []),
        }

    @staticmethod
    def _knowledge_skill_prompt_parts_en(
        *,
        output_dir: Path,
        occupied: set[str],
        preferred_name: str,
        skill_description: str,
        link: str,
        file_path: str,
    ) -> list[str]:
        """English counterpart of the Knowledge-to-Skill follow-up prompt."""
        parts = [
            "Generate a complete, installable Skill from the knowledge source below "
            "and write it into the specified output directory.",
            "Output directory (the Skill root containing SKILL.md must be created "
            f"inside this directory): {output_dir}",
            "Read the WorkSwarm built-in capability catalog first, then read "
            "skill-creator; for link sources choose skill-omni-creation through "
            "that entry.",
            "Requirements:",
            "1. SKILL.md must contain valid YAML front matter whose name and "
            "description are both non-empty strings;",
            "2. Do not create a root-level .archive/;",
            "3. Do not call send_file_to_user; do not package or deliver anything to the user;",
            "4. The final Skill root may only be written inside the output directory above; "
            "never write to workspace/skills/<name> (the system installs it afterwards);",
            "5. skill-omni-creation may only use scripts/work/<slug>/ as an intermediate "
            "cache and must not copy the result into workspace/skills afterwards;",
            "6. If the source is a document/example page that needs no executable scripts, "
            "skip code-writer/code-verifier and write SKILL.md directly (references are "
            "allowed) to save time;",
            "7. After generation, make sure the Skill root can be located unambiguously "
            "inside the output directory.",
            "8. The Skill name must not duplicate an installed name; on conflict, pick an "
            "unused name automatically (a suffix is fine).",
        ]
        if occupied:
            preview = ", ".join(sorted(occupied)[:80])
            more = "…" if len(occupied) > 80 else ""
            parts.append(f"Installed Skill names (do not reuse): {preview}{more}")
        if preferred_name:
            parts.append(
                f"Skill name requested by the user (must be used if not taken): {preferred_name}"
            )
        if skill_description:
            parts.append(
                "Additional user constraints for the target Skill (do not use them "
                f"directly as the Skill name): {skill_description}"
            )
        if link:
            parts.append(f"Knowledge source link: {link}")
        else:
            parts.append(f"Absolute path of the local knowledge document: {file_path}")
        return parts

    @property
    def skills_dir(self) -> Path:
        """已安装 skills 的 workspace 根目录（公开只读访问）。"""
        return self._skills_dir

    @staticmethod
    def _parse_overwrite(raw: Any) -> bool:
        """与 HTTP multipart 入口一致：仅显式真值才视为覆盖。"""
        if isinstance(raw, bool):
            return raw
        text = str(raw or "").strip().lower()
        return text in {"1", "true", "yes", "on"}

    def list_installed_skill_dir_names(self) -> set[str]:
        if not _is_dir_long(self._skills_dir):
            return set()
        return {
            p.name
            for p in self._skills_dir.iterdir()
            if _is_dir_long(p) and not p.name.startswith(("_", "."))
        }

    @staticmethod
    def _knowledge_skill_name_candidates(
        *,
        preferred_name: str = "",
        link: str = "",
        file_path: str = "",
    ) -> list[str]:
        """推导可能的目标 skill 名，用于跑 Agent 前的同名早检。"""
        names: list[str] = []
        preferred = str(preferred_name or "").strip()
        if preferred:
            names.append(preferred)
        if file_path:
            stem = Path(file_path).stem.strip()
            if stem:
                names.append(stem)
        link_value = str(link or "").strip()
        if link_value:
            try:
                path = urlparse(link_value).path.rstrip("/")
            except Exception:
                path = ""
            segment = path.rsplit("/", 1)[-1] if path else ""
            if segment:
                stem = Path(segment).stem.strip() or segment.strip()
                if stem:
                    names.append(stem)
        out: list[str] = []
        seen: set[str] = set()
        for raw in names:
            try:
                safe = _safe_path_name(raw, "skill")
            except ValueError:
                continue
            if safe in seen:
                continue
            seen.add(safe)
            out.append(safe)
        return out

    def _match_existing_knowledge_skill_name(
        self,
        *,
        preferred_name: str = "",
        link: str = "",
        file_path: str = "",
        occupied: set[str] | None = None,
    ) -> str:
        occupied_names = (
            occupied if occupied is not None else self.list_installed_skill_dir_names()
        )
        for name in self._knowledge_skill_name_candidates(
            preferred_name=preferred_name,
            link=link,
            file_path=file_path,
        ):
            if name in occupied_names:
                return name
        return ""

    def finalize_create_from_knowledge(
        self,
        output_dir: str | Path,
        *,
        workspace_candidates: list[str | Path] | None = None,
        existing_skill_names: set[str] | None = None,
    ) -> dict[str, Any]:
        """校验生成结果并安装到 workspace.

        - 运行前不存在同名：直接安装/登记成功。
        - 运行前已存在同名：不覆盖，仅返回已存在提示。
        """
        skill_dir: Path | None = None
        root = Path(output_dir) if str(output_dir or "").strip() else None
        if root is not None and _is_dir_long(root):
            skill_dir = self._locate_skill_dir(root)
        if skill_dir is None:
            for raw in workspace_candidates or []:
                candidate = Path(raw)
                if not _is_dir_long(candidate):
                    continue
                try:
                    candidate.resolve().relative_to(self._skills_dir.resolve())
                except ValueError:
                    continue
                located = self._locate_skill_dir(candidate)
                if located is not None:
                    skill_dir = located
                    break
        if skill_dir is None:
            raise SkillRpcError(
                ERROR_SKILL_INVALID_PACKAGE,
                _KNOWLEDGE_SKILL_MISSING_SKILL_MD[_knowledge_skill_language()],
            )

        meta = self._assert_skill_package_safe(skill_dir)
        raw_skill_name = str(meta.get("name") or "").strip()
        try:
            skill_name = _safe_path_name(raw_skill_name, "skill")
        except ValueError as exc:
            _log_rejected_name(
                "skills.create_from_knowledge", "skill", raw_skill_name, exc
            )
            raise SkillRpcError(ERROR_SKILL_INVALID_METADATA, str(exc)) from exc

        if existing_skill_names is not None:
            occupied = {str(n).strip() for n in existing_skill_names if str(n).strip()}
        else:
            occupied = self.list_installed_skill_dir_names()

        dest = _safe_child_path(self._skills_dir, skill_name, "skill")
        try:
            same_workspace_target = (
                _exists_long(dest) and skill_dir.resolve() == dest.resolve()
            )
        except OSError:
            same_workspace_target = False

        historically_exists = skill_name in occupied
        if historically_exists:
            return {
                "success": False,
                "code": ERROR_SKILL_ALREADY_EXISTS,
                "detail": f"skill {skill_name} 已存在",
                "skill_name": skill_name,
            }

        if same_workspace_target:
            if self._is_builtin_skill(skill_name, self._get_installed_plugins(), dest):
                raise SkillRpcError(
                    ERROR_SKILL_BUILTIN_READ_ONLY,
                    f"内置 Skill 不可覆盖: {skill_name}",
                )
            installed = self._register_existing_workspace_skill(
                dest,
                meta=meta,
                origin="file-api:create-from-knowledge",
            )
        else:
            try:
                installed = self._install_imported_skill_dir(
                    skill_dir,
                    force=False,
                    origin="file-api:create-from-knowledge",
                    conflict_code=ERROR_SKILL_ALREADY_EXISTS,
                )
            except InventoryLockTimeout:
                return _inventory_busy_result()
        if not installed.get("success"):
            return installed
        skill = dict(installed.get("skill") or {})
        workspace_path = str(skill.get("workspace_path") or "")
        content = ""
        if workspace_path:
            md = Path(workspace_path) / "SKILL.md"
            if _is_file_long(md):
                content = _read_text_long(md)
        skill["content"] = content
        skill["version"] = None
        skill["source"] = "local"
        self._cleanup_omni_work_slug(skill_name)
        self._notify_asset_scan_operation()
        return {"success": True, "skill": skill}

    def _register_existing_workspace_skill(
        self,
        dest: Path,
        *,
        meta: dict[str, Any],
        origin: str,
    ) -> dict[str, Any]:
        """将已存在于 workspace 的 Skill 登记进 local_skills."""
        skill_name = dest.name
        existing_record = next(
            (
                s
                for s in self._state.get("local_skills", [])
                if isinstance(s, dict) and s.get("name") == skill_name
            ),
            None,
        )
        record = {
            "name": skill_name,
            "origin": origin,
            "source": (
                existing_record.get("source")
                if isinstance(existing_record, dict) and existing_record.get("source")
                else "local"
            ),
        }
        if isinstance(existing_record, dict) and existing_record.get("display_name"):
            record["display_name"] = existing_record.get("display_name")
        self._add_local_skill(record)
        self._refresh_agent_data_indexes()
        try:
            preserved_version = get_current_version(dest)
        except SkillArchiveError:
            preserved_version = None
        return {
            "success": True,
            "skill": {
                "name": skill_name,
                "description": str(meta.get("description") or "").strip(),
                "version": preserved_version,
                "skill_type": detect_skill_type(dest),
                "source": self._resolve_display_source_for_import(skill_name),
                "workspace_path": str(dest),
            },
        }

    def _cleanup_omni_work_slug(self, skill_name: str) -> None:
        """清理 skill-omni-creation 流水线残留的 scripts/work/<slug>."""
        name = str(skill_name or "").strip()
        if not name or name in {".", ".."}:
            return
        if "/" in name or "\\" in name:
            return
        work_dir = (
            self._skills_dir / "skill-omni-creation" / "scripts" / "work" / name
        )
        if _is_dir_long(work_dir):
            shutil.rmtree(work_dir, ignore_errors=True)

    @staticmethod
    def _parse_skill_frontmatter(text: str) -> tuple[dict[str, Any], str]:
        """解析原始 frontmatter，不填充展示默认值（委托公开模块函数）。"""
        return parse_skill_frontmatter(text)

    @staticmethod
    def validate_skill_archive_metadata(path: Path) -> None:
        """Check the packaged manifest before delivery without extracting other files.

        Raises:
            SkillRpcError: The manifest fails the importer's metadata checks.
            ValueError: The manifest is missing or exceeds the import size limit.
        """
        with zipfile.ZipFile(path) as archive:
            manifests = []
            for entry in archive.infolist():
                member = PurePosixPath(entry.filename.replace("\\", "/"))
                if not entry.is_dir() and member.name.lower() == "skill.md":
                    manifests.append((member, entry.filename))
            if not manifests:
                raise ValueError("missing SKILL.md")
            # Match import's preference for a root SKILL.md over bundled references.
            _, name = min(manifests, key=lambda item: (item[0].name != "SKILL.md", len(item[0].parts)))
            limit = _SKILL_ZIP_MAX_SINGLE_FILE_BYTES
            if archive.getinfo(name).file_size > limit:
                raise ValueError("SKILL.md exceeds the import size limit")
            with archive.open(name) as src:
                data = src.read(limit + 1)
            if len(data) > limit:
                raise ValueError("SKILL.md exceeds the import size limit")
            SkillManager._validate_skill_metadata(data)

    @staticmethod
    def _validate_skill_metadata(source: Path | bytes) -> dict[str, Any]:
        """在展示兜底前校验所有导入来源的元数据。"""
        try:
            if isinstance(source, bytes):
                # Match the universal newlines used by the file-based importer.
                text = source.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
            else:
                text = _read_text_long(source)
            metadata, _ = SkillManager._parse_skill_frontmatter(text)
        except (OSError, ValueError) as exc:
            # 已知的 frontmatter 解析失败走独立本地化 key，不透传中文原文（#8130）。
            frontmatter_key = _FRONTMATTER_ERROR_DETAIL_KEYS.get(getattr(exc, "reason", ""))
            if frontmatter_key:
                raise SkillRpcError(
                    ERROR_SKILL_INVALID_METADATA,
                    str(exc),
                    detail_key=frontmatter_key,
                ) from exc
            raise SkillRpcError(
                ERROR_SKILL_INVALID_METADATA,
                str(exc),
                detail_key="skills.errors.invalidMetadata",
                detail_params={"error": str(exc)},
            ) from exc
        name = metadata.get("name")
        if not isinstance(name, str) or not name.strip():
            raise SkillRpcError(
                ERROR_SKILL_INVALID_METADATA,
                "SKILL.md YAML 须明确包含非空字符串 name",
                detail_key="skills.errors.invalidMetadataName",
            )
        description = metadata.get("description")
        if not isinstance(description, str) or not description.strip():
            raise SkillRpcError(
                ERROR_SKILL_INVALID_METADATA,
                "SKILL.md YAML 须明确包含非空字符串 description",
                detail_key="skills.errors.invalidMetadataDescription",
            )
        try:
            metadata["name"] = _validate_skill_name(name.strip())
        except ValueError as exc:
            raise SkillRpcError(
                ERROR_SKILL_INVALID_METADATA,
                str(exc),
                detail_key="skills.errors.invalidMetadata",
                detail_params={"error": str(exc)},
            ) from exc
        metadata["description"] = description.strip()
        return metadata

    def _assert_skill_package_safe(
        self,
        skill_dir: Path,
        *,
        allow_skillpack: bool = False,
    ) -> dict[str, Any]:
        """校验包结构和元数据：拒根级 .archive，要求有效 name 与 description。"""
        if _exists_long(skill_dir / ARCHIVE_DIRNAME):
            raise SkillRpcError(
                ERROR_SKILL_RESERVED_PATH,
                "Skill 包不得包含根级 .archive/",
                detail_key="skills.errors.reservedArchivePath",
            )
        md = skill_dir / "SKILL.md"
        if not _is_file_long(md):
            # locate 可能找到子目录
            found = self._try_find_skill_file(skill_dir)
            if found is None:
                raise SkillRpcError(
                    ERROR_SKILL_INVALID_PACKAGE,
                    "缺少 SKILL.md",
                    detail_key="skills.errors.uploadMissingSkillMd",
                )
            md = found
        declared = self._validate_skill_metadata(md)
        meta = self._parse_skill_md(md)
        if meta is None:
            raise SkillRpcError(
                ERROR_SKILL_INVALID_METADATA,
                "无法解析 SKILL.md",
                detail_key="skills.errors.invalidMetadataUnparsable",
            )
        if str(meta.get("kind") or "").strip().casefold() == "skillpack":
            if not allow_skillpack:
                raise SkillRpcError(
                    ERROR_SKILL_OPERATION_UNSUPPORTED,
                    "暂不支持导入 SkillPack",
                )
            try:
                load_skillpack(skill_dir)
            except SkillPackValidationError as exc:
                raise SkillRpcError(
                    ERROR_SKILL_INVALID_METADATA,
                    str(exc),
                    detail_key="skills.errors.invalidMetadata",
                    detail_params={"error": str(exc)},
                ) from exc
        meta["name"] = declared["name"]
        meta["description"] = declared["description"]
        return meta

    def _install_imported_skill_dir(
        self,
        src: Path,
        *,
        force: bool,
        origin: str,
        conflict_code: str = ERROR_SKILL_IMPORT_OVERWRITE_REQUIRED,
        allow_skillpack: bool = False,
    ) -> dict[str, Any]:
        """把已校验的 Skill 目录安装到 workspace，并返回约定的 skill 字段."""
        with inventory_mutex(self._skills_dir).acquire(
            timeout=_SKILL_IMPORT_LOCK_TIMEOUT_SECONDS,
        ):
            self.reload_state()
            return self._install_imported_skill_dir_locked(
                src, force=force, origin=origin,
                conflict_code=conflict_code, allow_skillpack=allow_skillpack,
            )

    def _install_imported_skill_dir_locked(
        self,
        src: Path,
        *,
        force: bool,
        origin: str,
        conflict_code: str,
        allow_skillpack: bool,
    ) -> dict[str, Any]:
        meta = self._assert_skill_package_safe(
            src,
            allow_skillpack=allow_skillpack,
        )
        skill_name = meta["name"]

        conflict = builtin_catalog_name_conflict(self._skills_dir, skill_name)
        if conflict:
            raise SkillRpcError(
                ERROR_SKILL_IS_BUILTIN,
                conflict,
                detail_key="skills.errors.builtinCapability",
                detail_params={"name": skill_name},
            )
        dest = _safe_child_path(self._skills_dir, skill_name, "skill")
        existing = _exists_long(dest)
        preserved_source = "local"
        preserved_version: str | None = None

        # 企业版：import_local 会同步写入 source_type=user 安装账本；
        # 禁止覆盖 prebuilt/builtin，避免把管理面/内置身份改写成用户自装。
        if is_enterprise():
            installation = self._find_skill_installation(name=skill_name)
            if installation is not None:
                existing_type = str(installation.get("source_type") or "").strip()
                if existing_type == "prebuilt":
                    raise SkillRpcError(
                        ERROR_SKILL_NAME_CONFLICT,
                        f"skill `{skill_name}` is prebuilt and cannot be overwritten",
                        detail_key="skills.errors.prebuiltReadOnly",
                        detail_params={"name": skill_name},
                    )
                if existing_type == "builtin":
                    raise SkillRpcError(
                        ERROR_SKILL_BUILTIN_READ_ONLY,
                        f"内置 Skill 不可覆盖: {skill_name}",
                        detail_key="skills.errors.builtinReadOnly",
                        detail_params={"name": skill_name},
                    )

        if existing:
            if self._is_builtin_skill(skill_name, self._get_installed_plugins(), dest):
                raise SkillRpcError(
                    ERROR_SKILL_BUILTIN_READ_ONLY,
                    f"内置 Skill 不可覆盖: {skill_name}",
                    detail_key="skills.errors.builtinReadOnly",
                    detail_params={"name": skill_name},
                )
            if not force:
                raise SkillRpcError(
                    conflict_code or ERROR_SKILL_IMPORT_OVERWRITE_REQUIRED,
                    f"skill {skill_name} 已存在，需确认覆盖",
                    detail_key="skills.errors.importOverwriteRequired",
                    detail_params={"name": skill_name},
                )
            preserved_source = self._resolve_display_source_for_import(skill_name)
            try:
                preserved_version = get_current_version(dest)
            except SkillArchiveError:
                preserved_version = None
            try:
                self._overwrite_skill_workspace_preserving_archive(dest, src)
            except OSError as exc:
                # 覆盖失败时绝不能删除原 Skill；shutil.Error 继承 OSError
                return _handle_copy_error(
                    exc,
                    dest,
                    "local import overwrite",
                    src,
                    cleanup_dest=False,
                )
        else:
            try:
                _copytree_long(
                    src,
                    dest,
                    ignore=shutil.ignore_patterns(ARCHIVE_DIRNAME),
                )
            except OSError as exc:
                return _handle_copy_error(exc, dest, "local import dir", src)

        # 上传包解压/目录导入的源根常为 0700（TemporaryDirectory 默认），
        # copytree 会保留根目录 mode；沙箱 daemon 以 app(1000) 遍历工作区
        # 技能目录会 EACCES（表现为 read_file/download 409 Permission denied）。
        self._normalize_skill_permissions(dest)

        # 新建时不把包内 version 当作产品版本；覆盖时保留原 current_version
        if not existing:
            preserved_version = None

        existing_record = next(
            (
                s
                for s in self._state.get("local_skills", [])
                if isinstance(s, dict) and s.get("name") == skill_name
            ),
            None,
        )
        if is_enterprise():
            # 企业版只写安装账本（与技能源/web install 一致），不双写 local_skills。
            existing_installation = self._find_skill_installation(name=skill_name)
            source_value = preserved_source
            if isinstance(existing_installation, dict):
                prev_source = str(existing_installation.get("source") or "").strip()
                if prev_source:
                    source_value = prev_source
            elif isinstance(existing_record, dict):
                prev_source = str(existing_record.get("source") or "").strip()
                if prev_source:
                    source_value = prev_source
            display_name = ""
            if isinstance(existing_installation, dict):
                display_name = str(
                    existing_installation.get("market_display_name") or ""
                ).strip()
            if not display_name and isinstance(existing_record, dict):
                display_name = str(existing_record.get("display_name") or "").strip()
            try:
                self.record_skill_installation(
                    name=skill_name,
                    source_type="user",
                    source=str(source_value or "local"),
                    origin=origin,
                    version=str(preserved_version or ""),
                    entity_dir=skill_name,
                    market_display_name=display_name or None,
                    replace_by_name=True,
                )
            except SkillNameConflictError as exc:
                raise SkillRpcError(ERROR_SKILL_NAME_CONFLICT, str(exc)) from exc
            # 清掉同名 local_skills，避免与安装账本双口径残留。
            self._remove_local_skill(skill_name)
        else:
            with self.state_transaction():
                existing_record = next(
                    (
                        s
                        for s in self._state.get("local_skills", [])
                        if isinstance(s, dict) and s.get("name") == skill_name
                    ),
                    None,
                )
                record = {
                    "name": skill_name,
                    "origin": origin,
                    "source": (
                        existing_record.get("source")
                        if isinstance(existing_record, dict) and existing_record.get("source")
                        else preserved_source
                    ),
                }
                if isinstance(existing_record, dict) and existing_record.get("display_name"):
                    record["display_name"] = existing_record.get("display_name")
                self._add_local_skill(record)
        self._refresh_agent_data_indexes()

        skill_type = detect_skill_type(dest)
        description = str(meta.get("description") or "").strip()
        source = self._resolve_display_source_for_import(skill_name)
        logger.info(
            "[SkillManager] import_local done: skill=%s origin=%s dest=%s overwrite=%s",
            skill_name,
            origin,
            dest,
            existing,
        )
        return {
            "success": True,
            "skill": {
                "name": skill_name,
                "description": description,
                "version": preserved_version,
                "skill_type": skill_type,
                "source": source,
                "workspace_path": str(dest),
            },
        }

    def install_symphony_skill_artifact(
        self,
        artifact_dir: str | Path,
        *,
        expected_root: str | Path,
        package_id: str,
        integrity: str,
    ) -> dict[str, Any]:
        """Install a server-resolved reviewed Symphony Skill artifact."""

        source = Path(artifact_dir).resolve()
        root = Path(expected_root).resolve()
        try:
            source.relative_to(root)
        except ValueError as exc:
            raise SkillRpcError(
                ERROR_SKILL_INVALID_PACKAGE,
                "Symphony Skill 产物不在受控目录内",
            ) from exc
        if not package_id or not integrity or not _is_dir_long(source):
            raise SkillRpcError(
                ERROR_SKILL_INVALID_PACKAGE,
                "Symphony Skill 产物凭据无效",
            )
        try:
            definition = load_skillpack(source)
            status = compute_skillpack_status(
                definition,
                skills_dir=self._skills_dir,
                enabled_for=self.get_skill_enabled,
            )
        except SkillPackValidationError as exc:
            raise SkillRpcError(ERROR_SKILL_INVALID_METADATA, str(exc)) from exc
        hard_blockers = list(status.blocked_members)
        if hard_blockers:
            disabled = [item["name"] for item in hard_blockers if item["reason"] == "disabled"]
            unavailable = [item["name"] for item in hard_blockers if item["reason"] != "disabled"]
            reasons = []
            if disabled:
                reasons.append(f"请先启用成员 {', '.join(disabled)}，再重新确认安装")
            if unavailable:
                reasons.append(f"请检查缺失或无效成员 {', '.join(unavailable)}")
            raise SkillRpcError(
                ERROR_SKILL_INVALID_PACKAGE,
                "Symphony SkillPack 成员不可安装：" + "；".join(reasons),
            )
        return self._install_imported_skill_dir(
            source,
            force=False,
            origin=f"symphony:{package_id}",
            conflict_code=ERROR_SKILL_ALREADY_EXISTS,
            allow_skillpack=True,
        )

    def recover_symphony_skill_install(
        self,
        artifact_dir: str | Path,
        *,
        package_id: str,
        integrity: str,
    ) -> dict[str, Any] | None:
        """Recognize a fully copied Symphony Skill after receipt-write failure."""

        source = Path(artifact_dir).resolve()
        if not package_id or not integrity or not _is_dir_long(source):
            return None
        try:
            meta = self._assert_skill_package_safe(
                source,
                allow_skillpack=True,
            )
            definition = load_skillpack(source)
            status = compute_skillpack_status(
                definition,
                skills_dir=self._skills_dir,
                enabled_for=self.get_skill_enabled,
            )
            if any(
                item.get("reason") in {"missing", "invalid"}
                for item in status.blocked_members
            ):
                return None
            skill_name = _safe_path_name(str(meta.get("name") or "").strip(), "skill")
            destination = _safe_child_path(self._skills_dir, skill_name, "skill")
        except (SkillRpcError, ValueError):
            return None
        if not _is_dir_long(destination):
            return None
        if compute_content_checksum(source) != compute_content_checksum(destination):
            return None
        record = None
        for item in self._state.get("local_skills", []):
            if isinstance(item, dict) and item.get("name") == skill_name:
                record = item
                break
        expected_origin = f"symphony:{package_id}"
        if record is None:
            self._add_local_skill(
                {
                    "name": skill_name,
                    "origin": expected_origin,
                    "source": "local",
                }
            )
        else:
            origin = str(record.get("origin") or "")
            if origin != expected_origin:
                if origin not in {"", "local", "project"}:
                    return None
                self._remove_local_skill(skill_name)
                self._add_local_skill(
                    {
                        "name": skill_name,
                        "origin": expected_origin,
                        "source": record.get("source") or "local",
                    }
                )
        return {
            "success": True,
            "skill": {
                "name": skill_name,
                "description": str(meta.get("description") or "").strip(),
                "version": get_current_version(destination),
                "skill_type": detect_skill_type(destination),
                "source": self._resolve_display_source_for_import(skill_name),
                "workspace_path": str(destination),
            },
            "recovered": True,
        }

    def _resolve_display_source_for_import(self, skill_name: str) -> str:
        """覆盖导入时保留已有展示来源；新建默认为 local."""
        for local_skill in self._state.get("local_skills", []):
            if isinstance(local_skill, dict) and local_skill.get("name") == skill_name:
                src = local_skill.get("source")
                if isinstance(src, str) and src.strip():
                    return src.strip()
        resolved = self._resolve_skill_source(skill_name)
        return resolved if resolved else "local"

    def _overwrite_skill_workspace_preserving_archive(
        self, dest: Path, src: Path
    ) -> None:
        """用新内容覆盖 workspace，保留 ``.archive``；若有默认版本则同步该版本副本.

        先在旁路拼装完整新目录，再原子替换；任一步失败都回滚，不破坏原 Skill。
        """
        archive_dir = dest / ARCHIVE_DIRNAME
        default_version: str | None = None
        try:
            default_version = get_current_version(dest)
        except SkillArchiveError:
            default_version = None

        staged = dest.with_name(f".{dest.name}.new_import_{uuid.uuid4().hex[:8]}")
        if _exists_long(staged):
            _safe_rmtree(staged)

        try:
            # 旁路准备新内容，不动原目录
            _copytree_long(
                src,
                staged,
                ignore=shutil.ignore_patterns(ARCHIVE_DIRNAME),
            )
            # 把原 .archive 拷进 staged（拷贝而非挪走，失败时原目录仍完整）
            if _exists_long(archive_dir):
                _copytree_long(archive_dir, staged / ARCHIVE_DIRNAME)

            # 原子替换；内部失败会把 backup 恢复为 dest
            self.atomic_replace_dir(dest, staged)
        except Exception:
            if _exists_long(staged):
                _safe_rmtree(staged)
            raise

        if default_version:
            try:
                content_root = resolve_version_content_root(dest, default_version)
            except SkillArchiveError:
                content_root = None
            if content_root is not None:
                self.copy_workspace_business_to_version(dest, content_root)
                touch_version_metadata(dest, default_version)

    def _import_local_from_path(
        self,
        src: Path,
        *,
        force: bool,
        origin: str,
        source_trusted: bool = False,
    ) -> dict[str, Any]:
        logger.info(
            "[SkillManager] import_local_from_path start: src=%s origin=%s force=%s trusted=%s",
            src,
            origin,
            force,
            source_trusted,
        )
        if not source_trusted:
            try:
                self._assert_import_local_source_safe(str(src))
            except ValueError as exc:
                logger.warning(
                    "[SkillManager] import_local_from_path rejected source: src=%s origin=%s error=%s",
                    src,
                    origin,
                    exc,
                )
                return {"success": False, "detail": str(exc)}

        if not _exists_long(src):
            return {"success": False, "detail": f"路径不存在: {origin}"}

        # HEAD: 支持 .skill / .zip 包文件导入
        if _is_file_long(src) and self._is_skill_package_file(src):
            with tempfile.TemporaryDirectory(prefix="jiuwenswarm_import_pkg_") as tmpdir:
                try:
                    skill_dir = self._extract_skill_package_file(src, Path(tmpdir))
                except SkillRpcError as exc:
                    return {"success": False, "detail": str(exc), "code": exc.code}
                return self._install_imported_skill_dir(
                    skill_dir, force=force, origin=origin
                )

        try:
            skill_name = self._validate_local_skill_source(src)
        except ValueError as exc:
            logger.warning(
                "[SkillManager] import_local_from_path rejected skill: src=%s origin=%s error=%s",
                src,
                origin,
                exc,
            )
            return {"success": False, "detail": str(exc), "code": ERROR_SKILL_INVALID_METADATA}

        if _is_file_long(src):
            meta = self._parse_skill_md(src)
            if meta is None:
                return {"success": False, "detail": "无法解析 skill 文件"}
            if str(meta.get("kind") or "").strip().casefold() == "skillpack":
                raise SkillRpcError(
                    ERROR_SKILL_OPERATION_UNSUPPORTED,
                    "暂不支持导入 SkillPack",
                )
            description = meta["description"].strip()
            conflict = builtin_catalog_name_conflict(self._skills_dir, skill_name)
            if conflict:
                raise SkillRpcError(
                    ERROR_SKILL_IS_BUILTIN,
                    conflict,
                    detail_key="skills.errors.builtinCapability",
                    detail_params={"name": skill_name},
                )
            dest = _safe_child_path(self._skills_dir, skill_name, "skill")
            if _exists_long(dest):
                if self._is_builtin_skill(skill_name, self._get_installed_plugins(), dest):
                    raise SkillRpcError(
                        ERROR_SKILL_BUILTIN_READ_ONLY,
                        f"内置 Skill 不可覆盖: {skill_name}",
                    )
                if not force:
                    raise SkillRpcError(
                        ERROR_SKILL_IMPORT_OVERWRITE_REQUIRED,
                        f"skill {skill_name} 已存在，需确认覆盖（force=true）",
                    )
                # 单文件覆盖：保留 .archive，仅替换该 md
                preserved_version = None
                try:
                    preserved_version = get_current_version(dest)
                except SkillArchiveError:
                    preserved_version = None
                _mkdir_long(dest)
                try:
                    shutil.copy2(src, dest / src.name)
                except OSError as exc:
                    return _handle_copy_error(
                        exc, dest, "local import file", src, cleanup_dest=False
                    )
                self._normalize_skill_permissions(dest)
                self._add_local_skill(
                    {
                        "name": skill_name,
                        "origin": origin,
                        "source": self._resolve_display_source_for_import(skill_name),
                    }
                )
                self._refresh_agent_data_indexes()
                return {
                    "success": True,
                    "skill": {
                        "name": skill_name,
                        "description": description,
                        "version": preserved_version,
                        "skill_type": detect_skill_type(dest),
                        "source": self._resolve_display_source_for_import(skill_name),
                        "workspace_path": str(dest),
                    },
                }
            try:
                _mkdir_long(dest)
                shutil.copy2(src, dest / src.name)
            except OSError as exc:
                return _handle_copy_error(exc, dest, "local import file", src)
            self._normalize_skill_permissions(dest)
            self._add_local_skill(
                {
                    "name": skill_name,
                    "origin": origin,
                    "source": "local",
                }
            )
            self._refresh_agent_data_indexes()
            return {
                "success": True,
                "skill": {
                    "name": skill_name,
                    "description": description,
                    "version": None,
                    "skill_type": detect_skill_type(dest),
                    "source": "local",
                    "workspace_path": str(dest),
                },
            }

        if _is_dir_long(src):
            md = self._try_find_skill_file(src)
            if md is None:
                return {"success": False, "detail": f"目录中未找到 SKILL.md: {origin}"}
            # 统一走安装路径（保留 .archive / skill_type 等）。
            try:
                return self._install_imported_skill_dir(
                    src,
                    force=force,
                    origin=origin,
                )
            except SkillRpcError as exc:
                # 兼容旧调用方：部分路径场景仍返回 success=false
                if exc.code in {
                    ERROR_SKILL_INVALID_METADATA,
                    ERROR_SKILL_RESERVED_PATH,
                    ERROR_SKILL_INVALID_PACKAGE,
                }:
                    raise
                raise

        return {"success": False, "detail": f"不支持的路径类型: {origin}"}

    async def _import_skill_from_remote_archive(
        self,
        *,
        download_url: str,
        force: bool,
        checksum_sha256: str = "",
    ) -> dict[str, Any]:
        """Download archive by URL, extract by type, then reuse local import flow."""
        self._assert_import_local_download_url_allowed(download_url)
        timeout = max(30.0, _IMPORT_LOCAL_REMOTE_TIMEOUT)
        logger.info(
            "[SkillManager] remote import start: url=%s force=%s timeout=%s",
            download_url,
            force,
            timeout,
        )

        def _download_with_requests() -> bytes:
            ssl_verify = _get_ssl_verify()
            _maybe_disable_insecure_warning()
            with requests.Session() as session:
                # 仅在关闭证书校验时挂载跳过校验的 Adapter；开启时走 requests 默认校验。
                if not ssl_verify:
                    session.mount("https://", _ImportLocalTLSAdapter())
                logger.info(
                    "[SkillManager] remote import downloading: url=%s ssl_verify=%s",
                    download_url,
                    ssl_verify,
                )
                with session.get(
                    download_url.strip(),
                    timeout=timeout,
                    stream=True,
                    allow_redirects=False,
                    verify=ssl_verify,
                ) as response:
                    response.raise_for_status()
                    chunks: list[bytes] = []
                    for chunk in response.iter_content(chunk_size=8192):
                        if chunk:
                            chunks.append(chunk)
                    body = b"".join(chunks)
            logger.info(
                "[SkillManager] remote import downloaded: url=%s bytes=%s",
                download_url,
                len(body),
            )
            if not body:
                raise RuntimeError("下载内容为空")

            expected = checksum_sha256.strip().lower()
            if expected:
                digest = hashlib.sha256(body).hexdigest().lower()
                if digest != expected:
                    raise RuntimeError("下载文件校验失败（SHA256 不匹配）")
            return body

        def _run_remote_import() -> dict[str, Any]:
            artifact_bytes = _download_with_requests()

            with tempfile.TemporaryDirectory(prefix="jiuwenswarm_import_local_") as tmpdir:
                tmp_path = Path(tmpdir)
                logger.info("[SkillManager] remote import extracting: url=%s tmpdir=%s", download_url, tmp_path)
                self._extract_archive_bytes_to_dir(artifact_bytes, tmp_path)
                skill_dir = self._locate_skill_dir(tmp_path)
                if skill_dir is None:
                    return {"success": False, "detail": "下载内容不完整，未找到 SKILL.md"}
                logger.info("[SkillManager] remote import extracted: url=%s skill_dir=%s", download_url, skill_dir)
                return self._import_local_from_path(
                    skill_dir,
                    force=force,
                    origin=download_url,
                    source_trusted=True,
                )

        try:
            return await asyncio.to_thread(_run_remote_import)
        except InventoryLockTimeout:
            return _inventory_busy_result()


    async def handle_skills_marketplace_add(self, params: dict) -> dict:
        """添加 marketplace 源.

        params:
            name: marketplace 名称
            url: git 仓库 URL
        """
        name = params.get("name", "")
        url = params.get("url", "")
        if not name or not url:
            return {"success": False, "detail": "缺少参数: name 和 url"}
        try:
            name = _safe_path_name(name, "marketplace")
        except ValueError as exc:
            _log_rejected_name("skills.marketplace.add", "marketplace", name, exc)
            return {"success": False, "detail": str(exc)}

        # 检查是否已存在
        for m in self._get_marketplaces():
            if m.get("name") == name:
                return {"success": False, "detail": f"marketplace 已存在: {name}"}

        # 新增源默认禁用，避免未经确认就触发远程同步。
        self._add_marketplace({"name": name, "url": url, "enabled": False})
        return {"success": True}

    async def handle_skills_marketplace_remove(self, params: dict) -> dict:
        """删除 marketplace 源.

        params:
            name: marketplace 名称
            remove_cache: 是否删除本地仓库缓存（可选，默认 True）
        """
        name = params.get("name", "")
        remove_cache = params.get("remove_cache", True)
        if not name:
            return {"success": False, "detail": "缺少参数: name"}
        try:
            name = _safe_path_name(name, "marketplace")
        except ValueError as exc:
            _log_rejected_name("skills.marketplace.remove", "marketplace", name, exc)
            return {"success": False, "detail": str(exc)}

        removed = self._remove_marketplace(name)
        if not removed:
            return {"success": False, "detail": f"marketplace 不存在: {name}"}

        cache_removed = False
        if bool(remove_cache):
            repo_dir = _safe_child_path(self._marketplace_dir, name, "marketplace")
            if _exists_long(repo_dir) and _is_dir_long(repo_dir):
                try:
                    _safe_rmtree(repo_dir)
                    cache_removed = True
                except Exception as exc:
                    logger.warning("删除 marketplace 缓存失败: %s", exc)

        return {
            "success": True,
            "name": name,
            "cache_removed": cache_removed,
        }

    async def handle_skills_marketplace_toggle(self, params: dict) -> dict:
        """启用或禁用 marketplace 源.

        params:
            name: marketplace 名称
            enabled: 目标状态
        """
        name = params.get("name", "")
        enabled = params.get("enabled")
        if not name:
            return {"success": False, "detail": "缺少参数: name"}
        if not isinstance(enabled, bool):
            return {"success": False, "detail": "缺少参数: enabled (bool)"}
        try:
            name = _safe_path_name(name, "marketplace")
        except ValueError as exc:
            _log_rejected_name("skills.marketplace.toggle", "marketplace", name, exc)
            return {"success": False, "detail": str(exc)}

        marketplace = next(
            (m for m in self._get_marketplaces() if m.get("name") == name),
            None,
        )
        if marketplace is None:
            return {"success": False, "detail": f"marketplace 不存在: {name}"}

        if enabled:
            repo_dir = _safe_child_path(self._marketplace_dir, name, "marketplace")
            url = marketplace.get("url", "")
            if not url:
                return {"success": False, "detail": f"marketplace {name} 缺少 url"}

            detail = "已启用"
            if _exists_long(repo_dir):
                commit = await self._git_pull(repo_dir)
                if commit is None:
                    return {"success": False, "name": name, "enabled": False, "detail": "git pull 失败"}
                detail = "已启用并执行 git pull"
            else:
                commit = await self._git_clone(url, repo_dir)
                if commit is None:
                    return {"success": False, "name": name, "enabled": False, "detail": "git clone 失败"}
                detail = "已启用并执行 git clone"

            self._set_marketplace_enabled(name, True)
            self._set_marketplace_last_updated(name)
            return {"success": True, "name": name, "enabled": True, "detail": detail}

        # 禁用：删除本地缓存目录，不卸载已安装 skill。
        repo_dir = _safe_child_path(self._marketplace_dir, name, "marketplace")
        cache_removed = False
        if _exists_long(repo_dir) and _is_dir_long(repo_dir):
            cache_removed = _safe_rmtree(repo_dir)
            if not cache_removed:
                return {"success": False, "name": name, "enabled": True, "detail": "删除本地缓存失败"}

        self._set_marketplace_enabled(name, False)
        self._set_marketplace_last_updated(name)
        return {
            "success": True,
            "name": name,
            "enabled": False,
            "cache_removed": cache_removed,
            "detail": "已禁用并删除本地缓存" if cache_removed else "已禁用（无本地缓存）",
        }

    # -----------------------------------------------------------------------
    # SKILL.md 解析
    # -----------------------------------------------------------------------

    @staticmethod
    def _coerce_scalar(val: Any) -> str:
        """Coerce a scalar frontmatter field to a string.

        YAML allows scalar fields like ``description`` to be written as a
        mapping or list; such values must never reach the frontend as-is or
        React rendering crashes with "Objects are not valid as a React child".
        Mappings and lists carry no single meaningful text, so they collapse
        to an empty string.
        """
        if isinstance(val, str):
            return val
        if isinstance(val, (dict, list)) or val is None:
            return ""
        return str(val)

    @staticmethod
    def _coerce_str_list(val: Any) -> list[str]:
        """frontmatter 里 tags/allowed_tools 可能是逗号分隔字符串，统一为 list[str]."""
        if val is None:
            return []
        if isinstance(val, list):
            return [str(x).strip() for x in val if str(x).strip()]
        if isinstance(val, str):
            s = val.strip()
            if not s:
                return []
            if "," in s:
                return [p.strip() for p in s.split(",") if p.strip()]
            return [s]
        return [str(val)]

    @staticmethod
    def _convert_yaml_date(obj: Any) -> Any:
        if isinstance(obj, dict):
            return {k: SkillManager._convert_yaml_date(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [SkillManager._convert_yaml_date(item) for item in obj]
        if isinstance(obj, date) and not isinstance(obj, datetime):
            return obj.isoformat()
        return obj

    @staticmethod
    def _read_skill_metadata(path: Path) -> dict | None:
        from jiuwenswarm.server.runtime.skill.metadata_index import read_metadata

        return read_metadata(path, SkillManager._parse_skill_md_uncached)

    @staticmethod
    def _parse_skill_md(path: Path) -> dict | None:
        from jiuwenswarm.runtime.kernel import KernelIdentity, ResourceKey, identity_reference, process_kernel
        try:
            content = _read_text_long(path)
        except OSError:
            return SkillManager._parse_skill_md_uncached(path)
        identity = KernelIdentity.for_agent(project_dir=str(path.parent), work_mode="skill-index",
            definition="skill-frontmatter", capabilities="metadata-v1", configuration=content)
        key = ResourceKey(identity, "skill-index", str(path.resolve()), "", "", identity_reference(content))
        # Serialized immutable metadata is shared; callers retain independent
        # mutable snapshots and the established session selection semantics.
        encoded = process_kernel().recipe(key, lambda: json.dumps(
            SkillManager._parse_skill_md_uncached(path, text=content), ensure_ascii=False, default=str))
        return json.loads(encoded)

    @staticmethod
    def _parse_skill_md_uncached(path: Path, *, text: str | None = None) -> dict | None:
        """解析 SKILL.md，提取 YAML frontmatter 和正文.

        支持两种格式:
        1. 有 frontmatter（--- 分隔的 YAML 头 + 正文）
        2. 无 frontmatter（整个文件作为 body，name 从文件名推断）
        """
        try:
            if text is None:
                text = _read_text_long(path)
        except Exception:
            logger.warning("无法读取文件: %s", path)
            return None

        meta: dict[str, Any] = {}
        body = text

        # 尝试解析 frontmatter
        fm_match = _SKILL_FRONTMATTER_RE.match(text)
        if fm_match:
            fm_text = fm_match.group(1)
            body = fm_match.group(2).strip()
            # 优先完整 YAML（支持 description: >- 多行、嵌套等），与 Team Skills Hub register_skill 一致
            try:
                loaded, body = SkillManager._parse_skill_frontmatter(text)
                loaded = SkillManager._convert_yaml_date(loaded)
                meta = {str(k): v for k, v in loaded.items()}
            except Exception:
                meta = {}
            if not meta:
                # 回退：逐行 key: value（旧逻辑，无 PyYAML 语义）
                for line in fm_text.splitlines():
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    m = re.match(r"^(\w[\w_-]*)\s*:\s*(.*)", line)
                    if m:
                        key = m.group(1)
                        val = m.group(2).strip()
                        if val.startswith("[") and val.endswith("]"):
                            inner = val[1:-1]
                            val = [v.strip().strip("'\"") for v in inner.split(",") if v.strip()]
                        elif val.startswith(("'", '"')) and val.endswith(("'", '"')):
                            val = val[1:-1]
                        meta[key] = val

        # 如果没有 name，从文件名推断
        if "name" not in meta:
            meta["name"] = path.stem

        # 默认字段；标量字段统一规整为字符串，避免 YAML 把标量写成 mapping/list 后
        # 原样下发前端导致 React 渲染崩溃（Objects are not valid as a React child）。
        if not isinstance(meta.get("name"), str):
            meta["name"] = SkillManager._coerce_scalar(meta.get("name")) or path.stem
        meta["description"] = SkillManager._coerce_scalar(meta.get("description"))
        meta["version"] = SkillManager._coerce_scalar(meta.get("version"))
        meta["author"] = SkillManager._coerce_scalar(meta.get("author"))
        if "display_name" in meta:
            meta["display_name"] = SkillManager._coerce_scalar(meta.get("display_name"))
        meta["tags"] = SkillManager._coerce_str_list(meta.get("tags"))
        meta["allowed_tools"] = SkillManager._coerce_str_list(meta.get("allowed_tools"))

        meta["body"] = body
        meta["path"] = str(path)

        return meta

    @staticmethod
    def _parse_skill_display_md(skill_dir: Path) -> dict[str, str]:
        """解析 skill_display.md，提取展示用中英文字段.

        Returns:
            仅包含非空展示字段的 dict；文件不存在或解析失败时返回空 dict.
        """
        path = skill_dir / _SKILL_DISPLAY_FILENAME
        if not _is_file_long(path):
            return {}
        try:
            text = _read_text_long(path)
        except Exception:
            logger.warning("无法读取文件: %s", path)
            return {}

        fm_match = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)", text, re.DOTALL)
        if not fm_match:
            return {}
        try:
            loaded = yaml.safe_load(fm_match.group(1))
        except Exception:
            logger.warning("无法解析 skill_display.md: %s", path)
            return {}
        if not isinstance(loaded, dict):
            return {}

        out: dict[str, str] = {}
        for key in _SKILL_DISPLAY_KEYS:
            val = loaded.get(key)
            if val is None:
                continue
            text_val = str(val).strip()
            if text_val:
                out[key] = text_val
        return out

    @staticmethod
    def _apply_skill_display(
        meta: dict, skill_dir: Path, *, language: str | None = None,
    ) -> None:
        """Apply UI metadata in the configured preferred language, in place.

        Keep both language variants in the response. Missing selected-language
        fields preserve the original display name and description. Older local
        installs can reuse display metadata from the corresponding builtin skill.
        """
        display = SkillManager._parse_skill_display_md(skill_dir)
        if not display:
            try:
                builtin_dir = get_builtin_skills_dir()
                builtin_skill = builtin_dir / skill_dir.name
                if (
                    _is_dir_long(builtin_skill)
                    and builtin_skill.resolve() != Path(skill_dir).resolve()
                ):
                    display = SkillManager._parse_skill_display_md(builtin_skill)
            except OSError as exc:
                logger.debug(
                    "跳过内置 skill_display 回退 %s: %s",
                    skill_dir,
                    exc,
                )

        skill_name = str(meta.get("name") or "").strip()
        skill_description = str(meta.get("description") or "").strip()

        zh_name = display.get("display_name_zh", "")
        zh_desc = display.get("description_zh", "")
        meta["display_name_zh"] = zh_name or skill_name
        meta["description_zh"] = zh_desc or skill_description
        meta["display_name_en"] = display.get("display_name_en", "")
        meta["description_en"] = display.get("description_en", "")

        if not display:
            return

        if language is None:
            language = _knowledge_skill_language()
        display_name = display.get(f"display_name_{language}", "")
        description = display.get(f"description_{language}", "")
        if display_name:
            meta["display_name"] = display_name
        if description:
            meta["description"] = description

    @staticmethod
    def _try_find_skill_file(directory: Path) -> Path | None:
        """在目录中查找 skill 文件.

        优先查找 SKILL.md，其次查找任意 .md 文件（排除 skill_display.md）.
        """
        skill_md = directory / "SKILL.md"
        if _is_file_long(skill_md):
            return skill_md

        # 兼容：查找任意 .md 文件（排除展示元数据文件）
        md_files = [
            p
            for p in directory.glob("*.md")
            if p.name.lower() != _SKILL_DISPLAY_FILENAME.lower()
        ]
        if md_files:
            return md_files[0]

        return None

    # -----------------------------------------------------------------------
    # 内置技能判断
    # -----------------------------------------------------------------------

    def _is_builtin_skill(self, skill_name: str, installed_plugins: list[dict], skill_path: Path | None = None) -> bool:
        """判断技能是否为内置技能.

        内置技能的判断标准：
        1. 不在 local_skills 中（用户本地导入）
        2. 不在 installed_plugins 中（marketplace安装）
        3. 实际路径在源码内置路径下（通过 skill_path 参数判断）

        注意：如果 skill_path 不为 None，则直接判断该路径是否在 builtin_dir 下，
        这比仅通过 skill_name 判断更准确，避免名称冲突导致的误判。
        """
        try:
            # 检查是否在 local_skills 中（用户本地导入或SkillNet下载）
            for local_skill in self._state.get("local_skills", []):
                if local_skill.get("name") == skill_name:
                    return False

            # 检查是否在 installed_plugins 中记录（marketplace安装的）
            for plugin in installed_plugins:
                if plugin.get("name") == skill_name:
                    return False

            # 如果提供了 skill_path，直接判断该路径是否在 builtin_dir 下
            if skill_path is not None:
                builtin_dir = get_builtin_skills_dir()
                if _exists_long(builtin_dir):
                    return skill_path.resolve().parent == builtin_dir.resolve()
                return False

            # 没有提供 skill_path 时，回退到通过 skill_name 判断（兼容旧代码）
            builtin_dir = get_builtin_skills_dir()
            if _exists_long(builtin_dir):
                builtin_skill_path = _safe_child_path(builtin_dir, skill_name, "skill")
                return _exists_long(builtin_skill_path) and _is_dir_long(builtin_skill_path)
            return False
        except Exception:
            return False

    # -----------------------------------------------------------------------
    # 目录扫描
    # -----------------------------------------------------------------------

    def _scan_local_skills(self, *, language: str | None = None) -> list[dict]:
        """扫描 agent/skills/ 下的本地 skill（跳过 _marketplace）.

        Connector-bundled skills under <workspace>/mcp/skills/<name>/ are NOT
        included: they belong to the connector and reach agent runs only via
        the session's selected MCPs, never through skill management.
        """
        results: list[dict] = []

        if language is None:
            language = _knowledge_skill_language()

        if _exists_long(self._skills_dir):
            for child in self._skills_dir.iterdir():
                if not _is_dir_long(child) or child.name.startswith("_"):
                    continue
                meta = self._scan_one_skill_dir(child, language=language)
                if meta is not None:
                    results.append(meta)

        return results

    def _scan_one_skill_dir(
        self, child: Path, *, source_default: str = "project", language: str | None = None,
    ) -> dict[str, Any] | None:
        """Scan a single skill directory -> meta dict, or None if not a skill."""
        md = self._try_find_skill_file(child)
        if md is None:
            # 容器型技能包：zip 原样解压形态（根下无 SKILL.md，skills/ 子目录内含成员技能）
            if is_container_skillpack(child):
                return self._build_container_pack_meta(child, source_default)
            return None
        meta = self._read_skill_metadata(md)
        if meta is None:
            return None

        registered_name = self._resolve_skill_name(child, md, meta)
        # 工作区技能身份以目录名为准，避免 frontmatter name 与目录不一致时
        # （如 skill-creator-normal 仍写 name: skill-creator）产生重复列表项。
        meta["name"] = child.name

        # 判断 source 类型；企业源 / prebuilt 等以 installed_plugins 为权威账本。
        installed = self._get_installed_plugins()
        source = source_default
        matched_plugin: dict[str, Any] | None = None
        for p in installed:
            if not isinstance(p, dict):
                continue
            if p.get("name") == meta.get("name"):
                matched_plugin = p
                source = p.get("source", source_default)
                if source == source_default and p.get("marketplace"):
                    source = p.get("marketplace", source_default)
                break
        if matched_plugin is not None:
            # 把 origin / source_id / skill_id 等账本字段并入 skills.list，
            # 供前端 installedSkillOrigins 与企业源卡片身份对齐。
            self._apply_skill_installation_meta(meta, matched_plugin)
        # 检查是否通过 import_local / SkillNet / ClawHub 等写入 local_skills。
        # 优先按目录名精确匹配，避免多个目录共用同一 frontmatter name 时错挂 origin。
        # 安装账本已有 origin 时不再被 local_skills 覆盖。
        matched_local: dict[str, Any] | None = None
        for ls in self._state.get("local_skills", []):
            if not isinstance(ls, dict):
                continue
            if ls.get("name") == meta.get("name"):
                matched_local = ls
                break
        if matched_local is None:
            for ls in self._state.get("local_skills", []):
                if not isinstance(ls, dict):
                    continue
                if ls.get("name") == registered_name:
                    matched_local = ls
                    break
        if matched_local is not None:
            source = matched_local.get("source", source_default) or source_default
            if not str(meta.get("origin") or "").strip():
                origin = matched_local.get("origin")
                if isinstance(origin, str) and origin.strip():
                    meta["origin"] = origin.strip()
            # Hub / ClawHub / 本地导入写入的 display_name 优先于企业源 market 名。
            display_name = matched_local.get("display_name")
            if isinstance(display_name, str) and display_name.strip():
                meta["display_name"] = display_name.strip()

        meta["source"] = source
        # Display-name priority (standalone-safe):
        # local_skills/Hub display_name → ledger display_name / market_display_name
        # → registered slug. Promote before slug fallback so enterprise plaza
        # titles never briefly collapse to the English package id.
        self._promote_market_display_name(meta)
        if not str(meta.get("display_name") or "").strip():
            meta["display_name"] = registered_name
        meta["installed"] = True
        meta["enabled"] = self.get_skill_enabled(meta.get("name", ""))
        # 判断是否为内置技能（传入 child 路径，通过实际路径判断）
        meta["is_builtin"] = self._is_builtin_skill(meta.get("name", ""), self._get_installed_plugins(), child)
        builtin_dir = get_builtin_skills_dir()
        if _exists_long(builtin_dir):
            builtin_skill_path = builtin_dir / child.name
            meta["is_builtin_source"] = _exists_long(builtin_skill_path) and _is_dir_long(builtin_skill_path)
        else:
            meta["is_builtin_source"] = False
        # 企业账本已标明 user/prebuilt 时，不以「同名内置目录存在」覆盖安装来源语义，
        # 否则技能广场自装（如 swarmskillhub）会在前端被误标成内置。
        installed_source_type = str(meta.get("source_type") or "").strip()
        if installed_source_type in {"user", "prebuilt"}:
            meta["is_builtin"] = False
            meta["is_builtin_source"] = False
        # 自研判定：内置（含已安装副本/仅源码存在的内置技能）且名单内为自研；其余（本地导入、
        # marketplace/SkillNet 安装、MCP 捆绑、用户自建等）一律三方——不配置默认三方。
        meta["proprietary"] = bool(
            (meta.get("is_builtin") or meta.get("is_builtin_source"))
            and str(meta.get("name") or "") in _load_proprietary_builtin_names()
        )
        meta["has_evolutions"] = _has_effective_evolutions(child)
        if child.name == BUILTIN_CATALOG_NAME:
            meta["catalog_capabilities"] = list_installed_catalog_capabilities(child)
        self.apply_archive_version_and_type(meta, child)
        # 企业版：无 .archive 时保留安装账本 version / version_id（不回退 YAML）。
        # 单机版不补账本 version，避免列表/详情字段语义变化。
        if is_enterprise() and not meta.get("version") and matched_plugin is not None:
            ledger_ver = self._enterprise_ledger_version(matched_plugin)
            if ledger_ver:
                meta["version"] = ledger_ver
        if meta["skill_type"] == SKILL_TYPE_SKILLPACK:
            try:
                self._apply_skillpack_projection(
                    meta,
                    child,
                    include_members=False,
                    expected_name=child.name,
                )
            except SkillPackValidationError as exc:
                logger.warning(
                    "[SkillPack] skip invalid package: name=%s error=%s",
                    child.name,
                    exc,
                )
                return None
            meta["has_evolutions"] = False
        self._apply_skill_display(meta, child, language=language)
        # skill_display 只在有语言字段时覆盖；若结果仍是 slug，再回填广场名。
        self._promote_market_display_name(meta)
        # 不在列表中返回 body
        meta.pop("body", None)
        return meta

    def _build_container_pack_meta(
        self,
        child: Path,
        source_default: str | None = None,
        *,
        include_members: bool = False,
    ) -> dict[str, Any]:
        """构建容器型技能包（zip 解压形态）的 skills.list / skills.get 条目。

        容器根下无 SKILL.md，成员为容器 ``skills/`` 子目录内的技能；
        聚合状态语义与标准 SkillPack 对齐：requested_enabled 取容器自身
        配置，enabled = requested_enabled 且无阻塞成员（含 disabled 成员，
        与标准包一致：任一成员禁用则整包禁用）。
        """
        name = child.name
        members = container_pack_members(child, enabled_for=self.get_skill_enabled)
        blocked = [
            member
            for member in members
            if member.get("blocking_reason") not in (None, "")
        ]
        requested_enabled = self.get_skill_enabled(name)
        meta: dict[str, Any] = {
            "name": name,
            "display_name": self._resolve_skill_display_name(name) or name,
            "description": container_pack_description(child),
            "source": self._resolve_skill_source(name)
            if source_default is None
            else source_default,
            "installed": True,
            "enabled": requested_enabled and not blocked,
            "is_builtin": False,
            "is_builtin_source": False,
            "has_evolutions": False,
            "skill_type": SKILL_TYPE_SKILLPACK,
            "member_count": len(members),
            "requested_enabled": requested_enabled,
            "blocked_members": [
                {"name": member.get("name"), "reason": member.get("blocking_reason")}
                for member in blocked
            ],
            "config": {"enabled": requested_enabled},
        }
        if include_members:
            meta["skillpack"] = {
                "workflow_graph": None,
                "members": members,
            }
        return meta

    def _scan_builtin_skills(self, *, language: str | None = None) -> list[dict]:
        """扫描内置技能目录中尚未安装到用户目录的技能.

        返回的技能列表仅包含那些存在于内置目录但尚未在用户目录中的技能。
        仅白名单内的内置技能会展示。
        """
        results: list[dict] = []
        builtin_dir = get_builtin_skills_dir()
        user_skills_dir = get_agent_skills_dir()

        if not _is_dir_long(builtin_dir):
            return results

        if language is None:
            language = _knowledge_skill_language()

        for child in builtin_dir.iterdir():
            if not _is_dir_long(child) or child.name.startswith("_"):
                continue

            # 检查该技能是否已经在用户目录中安装
            user_skill_path = user_skills_dir / child.name
            if _exists_long(user_skill_path) and _is_dir_long(user_skill_path):
                continue  # 已安装，跳过

            md = self._try_find_skill_file(child)
            if md is None:
                continue
            meta = self._read_skill_metadata(md)
            if meta is None:
                continue

            # 设置内置技能的标记
            meta["name"] = self._resolve_skill_name(child, md, meta)
            if meta["name"] not in _BUILTIN_SKILL_UI_WHITELIST:
                continue
            meta["source"] = "builtin"
            meta["source_type"] = "builtin"
            meta["is_builtin"] = True
            meta["is_builtin_source"] = True
            # 名单内的内置技能为自研，其余内置技能视为三方（不配置默认三方）
            meta["proprietary"] = str(meta.get("name") or "") in _load_proprietary_builtin_names()
            meta["installed"] = False
            meta["has_evolutions"] = False
            self._apply_enabled_config(meta, meta.get("name", ""))
            self.apply_archive_version_and_type(meta, child)
            self._apply_skill_display(meta, child, language=language)
            # 不在列表中返回 body
            meta.pop("body", None)
            results.append(meta)

        return results

    def _resolve_skill_source(self, skill_name: str) -> str:
        """解析 skill 来源（local / project / marketplace 名称）."""
        if not skill_name:
            return "project"

        for plugin in self._get_installed_plugins():
            if plugin.get("name") == skill_name:
                source = plugin.get("source")
                marketplace = plugin.get("marketplace")
                if source == "project" and isinstance(marketplace, str) and marketplace:
                    return marketplace
                if isinstance(source, str) and source:
                    return source
                if isinstance(marketplace, str) and marketplace:
                    return marketplace
                return "project"

        for local_skill in self._state.get("local_skills", []):
            if local_skill.get("name") == skill_name:
                return "local"

        return "project"

    def _resolve_skill_display_name(self, skill_name: str) -> str:
        """解析 skill 展示名（优先 local_skills/installed_plugins 记录的 display_name）."""
        if not skill_name:
            return skill_name
        for local_skill in self._state.get("local_skills", []):
            if local_skill.get("name") == skill_name:
                display_name = str(local_skill.get("display_name") or "").strip()
                if display_name:
                    return display_name
                break
        for plugin in self._get_installed_plugins():
            if plugin.get("name") == skill_name:
                display_name = str(plugin.get("display_name") or "").strip()
                if display_name:
                    return display_name
                # 企业技能源安装把广场中文名落在 market_display_name。
                market_name = str(plugin.get("market_display_name") or "").strip()
                if market_name:
                    return market_name
                break
        return skill_name

    def _resolve_local_skill_dir(self, skill_name: str) -> Path | None:
        """根据 skill name 定位本地技能目录（仅 agent/skills 下）.

        优先精确匹配目录名；仅当不存在同名目录时，才回退到 SKILL.md
        frontmatter name（或容器包成员名），避免多个包共用 frontmatter name
        时绑错目录。
        """
        try:
            direct = _safe_child_path(self._skills_dir, skill_name, "skill")
        except ValueError:
            return None
        if _is_dir_long(direct):
            return direct

        if not _exists_long(self._skills_dir):
            return None

        for child in self._skills_dir.iterdir():
            if not _is_dir_long(child) or child.name.startswith("_"):
                continue
            # 容器型技能包：成员技能目录在容器内部，按名定位成员目录
            if is_container_skillpack(child):
                member_dir = find_container_member_dir(child, skill_name)
                if member_dir is not None:
                    return member_dir
                continue
            md = self._try_find_skill_file(child)
            if md is None:
                continue
            meta = self._parse_skill_md(md)
            if meta is None:
                continue
            if self._resolve_skill_name(child, md, meta) == skill_name:
                return child
        return None

    def _skill_dir_get_payload(
        self, child: Path, *, request_name: str
    ) -> tuple[Path, dict[str, Any]] | None:
        """为已选定的本地技能目录构建 skills.get 展示元数据."""
        md = self._try_find_skill_file(child)
        if md is None:
            if request_name == child.name and is_container_skillpack(child):
                return child, {
                    "name": child.name,
                    "source": self._resolve_skill_source(child.name),
                    "display_name": child.name,
                    "is_builtin": False,
                    "is_builtin_source": False,
                    "container_pack": True,
                }
            if is_container_skillpack(child):
                member_dir = find_container_member_dir(child, request_name)
                if member_dir is not None:
                    return member_dir, {
                        "name": request_name,
                        "source": self._resolve_skill_source(request_name),
                        "display_name": request_name,
                        "is_builtin": False,
                        "is_builtin_source": False,
                    }
            return None
        meta = self._parse_skill_md(md)
        if meta is None:
            return None
        registered_name = self._resolve_skill_name(child, md, meta)
        listed_meta = self._scan_one_skill_dir(child)
        if listed_meta is None:
            if is_skillpack(child):
                return child, {
                    "name": child.name,
                    "source": self._resolve_skill_source(child.name),
                    "display_name": registered_name,
                    "is_builtin": False,
                    "is_builtin_source": False,
                }
            return None
        base = {
            "name": listed_meta.get("name", child.name),
            "source": listed_meta.get("source", "project"),
            "display_name": listed_meta.get("display_name", registered_name),
            "is_builtin": bool(listed_meta.get("is_builtin", False)),
            "is_builtin_source": bool(listed_meta.get("is_builtin_source", False)),
            "proprietary": bool(listed_meta.get("proprietary", False)),
        }
        # 列表扫描经 _apply_skill_installation_meta 写入的账本身份字段
        # （source_type/origin/version_id 等）须进入 get 的 base，否则
        # handle_skills_get 里 _copy_skill_installation_identity 为空操作。
        self._copy_skill_installation_identity(base, listed_meta)
        if "installed" in listed_meta:
            base["installed"] = bool(listed_meta.get("installed"))
        if "marketplace" in listed_meta:
            base["marketplace"] = listed_meta.get("marketplace")
        return child, base

    @staticmethod
    def apply_archive_version_and_type(meta: dict, skill_dir: Path | None) -> None:
        """用 ``.archive`` 当前版本覆盖 YAML version，并写入 skill_type."""
        try:
            meta["version"] = get_current_version(skill_dir)
        except SkillArchiveError:
            # 列表接口不应因单个损坏索引失败；详情/版本列表再严格报错
            meta["version"] = None
        meta["skill_type"] = detect_skill_type(skill_dir)

    async def _prepare_evolve_rebuild_followup(
        self,
        store: Any,
        skill_name: str,
        *,
        user_intent: str | None = None,
        language: str = "cn",
        subject: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """复用 ``/evolve_rebuild`` 领域准备逻辑，生成 Agent follow-up prompt.

        与 ``evolution_slash._handle_evolve_rebuild`` 核心步骤一致（不含 slash
        参数校验 / 可见性校验）：``ExperienceRebuildService.prepare_rebuild_context``
        + ``build_rebuild_command_prompt``。
        """
        from openjiuwen.agent_evolving.experience.rebuild import ExperienceRebuildService
        from openjiuwen.harness.rails.evolution.commands import build_rebuild_command_prompt

        skill_name = str(skill_name or "").strip()
        if not skill_name:
            return {
                "result_type": "error",
                "output": "请指定 Skill 名称",
            }

        resolved_subject = subject or self._evolution_subject_for_skill(
            skill_name, Path(store.base_dir) / skill_name
        )
        rebuild_service = ExperienceRebuildService(store=store)
        try:
            rebuild_context = await rebuild_service.prepare_rebuild_context(
                resolved_subject,
                user_intent=user_intent,
            )
        except Exception as exc:
            logger.warning("[SkillManager] skills.rebuild prepare failed: %s", exc)
            return {"result_type": "error", "output": f"重建失败：{exc}"}

        if rebuild_context is None:
            return {
                "result_type": "error",
                "output": f"Skill '{skill_name}' 未生成可执行的重建指令。",
            }

        archive_error = rebuild_context.get("archive_error")
        if archive_error is not None:
            return {
                "result_type": "error",
                "output": (
                    f"重建失败：无法归档 Skill '{skill_name}' 的旧版本：{archive_error}"
                ),
            }
        if not rebuild_context.get("archive_pair"):
            return {
                "result_type": "error",
                "output": f"重建失败：无法归档 Skill '{skill_name}' 的旧版本。",
            }

        prompt = build_rebuild_command_prompt(
            subject=resolved_subject,
            user_intent=user_intent,
            rebuild_context=rebuild_context,
            language=language,
        )
        return {
            "result_type": "followup",
            "action": "run_rebuild_followup",
            "followup_prompt": prompt,
            "skill_name": skill_name,
        }

    async def _rebuild_skill_with_evolutions(
        self,
        name: str,
        skill_dir: Path,
        version: str | None,
        *,
        user_intent: str | None = None,
        language: str = "cn",
    ) -> dict[str, Any]:
        """与 ``/evolve_rebuild`` 相同：领域准备 + 拼 Agent follow-up prompt.

        版本约束：
        - ``version=null``：在无版本 workspace 上执行；
        - ``version`` 非空：在临时目录对版本副本 prepare，再写回版本副本；
          默认版本同步到 workspace，供 Agent 按 skill 名改写；非默认版本由上层
          在 Agent 运行前后做 workspace 临时切换。
        """
        from openjiuwen.agent_evolving.checkpointing.evolution_store import EvolutionStore

        evo_path = skill_dir / _EVOLUTION_FILENAME
        if not _is_file_long(evo_path):
            raise SkillRpcError("SKILL_REBUILD_FAILED", "无 evolutions.json，无法 rebuild")

        try:
            evo_raw = json.loads(_read_text_long(evo_path))
        except Exception as exc:
            raise SkillRpcError("SKILL_REBUILD_FAILED", f"evolutions.json 无效: {exc}") from exc
        entries = evo_raw.get("entries") if isinstance(evo_raw, dict) else None
        if not isinstance(entries, list) or not entries:
            raise SkillRpcError("SKILL_REBUILD_FAILED", "没有可应用的待固化经验")

        default_version = get_current_version(skill_dir)
        subject = self._evolution_subject_for_skill(name, skill_dir)

        if version is None:
            if default_version is not None:
                raise SkillRpcError(
                    "SKILL_REBUILD_FAILED",
                    "该 Skill 已有产品版本，请传入 version；本地无版本时才传 null",
                )
            store = EvolutionStore(str(self._skills_dir))
            prepare_result = await self._prepare_evolve_rebuild_followup(
                store,
                name,
                user_intent=user_intent,
                language=language,
                subject=subject,
            )
            payload = self._rebuild_followup_to_payload(
                prepare_result,
                version=None,
                is_default=False,
                skill_dir=skill_dir,
                content_root=None,
                swap_workspace=False,
            )
            # 经验已消费：删除 evolutions，使 has_evolutions=false，详情不再展示经验入口
            _clear_evolutions_file(skill_dir)
            return payload

        content_root = resolve_version_content_root(skill_dir, version)
        is_default = default_version is not None and version == default_version

        with tempfile.TemporaryDirectory(prefix="skill-rebuild-") as tmp:
            tmp_root = Path(tmp)
            work_copy = tmp_root / "content"
            _copytree_long(
                content_root,
                work_copy,
                ignore=shutil.ignore_patterns(ARCHIVE_DIRNAME),
                dirs_exist_ok=False,
            )
            shutil.copy2(evo_path, work_copy / _EVOLUTION_FILENAME)

            staging_skills = tmp_root / "skills"
            staging_skills.mkdir(parents=True, exist_ok=True)
            staged = staging_skills / name
            if _exists_long(staged):
                _safe_rmtree(staged)
            shutil.move(str(work_copy), str(staged))

            staging_store = EvolutionStore(str(staging_skills))
            prepare_result = await self._prepare_evolve_rebuild_followup(
                staging_store,
                name,
                user_intent=user_intent,
                language=language,
                subject=subject,
            )
            if prepare_result.get("result_type") == "error":
                return self._rebuild_followup_to_payload(
                    prepare_result,
                    version=version,
                    is_default=is_default,
                    skill_dir=skill_dir,
                    content_root=content_root,
                    swap_workspace=False,
                )

            # prepare 后 mid-state 可能仍留空 evolutions.json；写回前去掉，避免 has_evolutions 误判
            _clear_evolutions_file(staged)
            self.atomic_replace_dir(content_root, staged)

            if is_default:
                self.sync_workspace_from_version_content(skill_dir, content_root)

        touch_version_metadata(skill_dir, version)
        # workspace 侧经验已用于本次 rebuild，统一清除，列表/详情 has_evolutions=false
        _clear_evolutions_file(skill_dir)
        _clear_evolutions_file(content_root)

        return self._rebuild_followup_to_payload(
            prepare_result,
            version=version,
            is_default=is_default,
            skill_dir=skill_dir,
            content_root=content_root,
            swap_workspace=bool(version) and not is_default,
        )

    @staticmethod
    def _rebuild_followup_to_payload(
        prepare_result: dict[str, Any],
        *,
        version: str | None,
        is_default: bool,
        skill_dir: Path,
        content_root: Path | None,
        swap_workspace: bool,
    ) -> dict[str, Any]:
        """把 rebuild 领域准备结果转为 skills.rebuild 载荷."""
        if prepare_result.get("result_type") == "error":
            detail = str(prepare_result.get("output") or "evolve_rebuild 失败")
            raise SkillRpcError("SKILL_REBUILD_FAILED", detail)

        if prepare_result.get("result_type") != "followup":
            raise SkillRpcError("SKILL_REBUILD_FAILED", "evolve_rebuild 未生成 follow-up")

        prompt = str(prepare_result.get("followup_prompt") or "").strip()
        if not prompt:
            raise SkillRpcError("SKILL_REBUILD_FAILED", "evolve_rebuild follow-up prompt 为空")

        return {
            "success": True,
            "result_type": "followup",
            "action": prepare_result.get("action") or "run_rebuild_followup",
            "followup_prompt": prompt,
            "skill_name": prepare_result.get("skill_name"),
            "rebuild_target": {
                "version": version,
                "is_default": is_default,
                "skill_dir": str(skill_dir),
                "content_root": str(content_root) if content_root is not None else None,
                "swap_workspace": swap_workspace,
            },
        }

    @staticmethod
    def _evolution_subject_for_skill(name: str, skill_dir: Path) -> dict[str, str]:
        """构造 evolve_rebuild 所需的 subject 信封."""
        skill_type = detect_skill_type(skill_dir)
        kind = "swarm-skill" if skill_type == SKILL_TYPE_SWARM else "skill"
        return {"kind": kind, "name": name}

    def copy_workspace_business_to_version(self, skill_dir: Path, content_root: Path) -> None:
        """把 workspace 业务内容覆盖到版本副本."""
        _mkdir_long(content_root.parent)
        with tempfile.TemporaryDirectory(prefix="skill-ver-sync-", dir=str(content_root.parent)) as tmp:
            staged = Path(tmp) / "content"
            _copytree_long(
                skill_dir,
                staged,
                ignore=shutil.ignore_patterns(ARCHIVE_DIRNAME),
            )
            self.atomic_replace_dir(content_root, staged)

    @staticmethod
    def atomic_replace_dir(dest: Path, src: Path) -> None:
        """用 src 目录内容替换 dest；优先同父目录 rename，失败则 copy+清理."""
        _mkdir_long(dest.parent)
        backup = dest.with_name(dest.name + ".bak_rebuild")
        staged = dest.with_name(dest.name + ".new_rebuild")
        if _exists_long(backup):
            _safe_rmtree(backup)
        if _exists_long(staged):
            _safe_rmtree(staged)

        # 先落到 dest 同父目录，避免跨盘 rename 失败
        try:
            src.rename(staged)
        except OSError:
            _copytree_long(src, staged)
            _safe_rmtree(src)

        replaced = False
        try:
            if _exists_long(dest):
                dest.rename(backup)
                replaced = True
            staged.rename(dest)
            if _exists_long(backup):
                _safe_rmtree(backup)
        except Exception:
            if replaced and _exists_long(backup) and not _exists_long(dest):
                backup.rename(dest)
            if _exists_long(staged):
                _safe_rmtree(staged)
            raise

    @staticmethod
    def sync_workspace_from_version_content(skill_dir: Path, content_root: Path) -> None:
        """将版本副本业务内容同步到 workspace，保留根级 ``.archive``."""
        archive_dir = skill_dir / ARCHIVE_DIRNAME
        archive_backup: Path | None = None
        with tempfile.TemporaryDirectory(prefix="skill-ws-sync-", dir=str(skill_dir.parent)) as tmp:
            tmp_path = Path(tmp)
            staged = tmp_path / "workspace"
            _copytree_long(
                content_root,
                staged,
                ignore=shutil.ignore_patterns(ARCHIVE_DIRNAME),
            )
            if _exists_long(archive_dir):
                archive_backup = tmp_path / ARCHIVE_DIRNAME
                shutil.move(str(archive_dir), str(archive_backup))

            # 清空 workspace 非 archive 内容
            for child in list(skill_dir.iterdir()):
                if child.name == ARCHIVE_DIRNAME:
                    continue
                if _is_dir_long(child) and not child.is_symlink():
                    _safe_rmtree(child)
                else:
                    child.unlink(missing_ok=True)

            for child in staged.iterdir():
                target = skill_dir / child.name
                shutil.move(str(child), str(target))

            if archive_backup is not None and _exists_long(archive_backup):
                if _exists_long(archive_dir):
                    _safe_rmtree(archive_dir)
                shutil.move(str(archive_backup), str(archive_dir))

    def _locate_skill_for_get(self, name: str) -> tuple[Path | None, dict | None]:
        """定位 skills.get 所需的 workspace/marketplace 目录及展示元数据.

        与 ``_resolve_local_skill_dir`` 对齐：优先精确匹配目录名，仅当不存在
        同名目录时才回退 frontmatter name / 容器成员名。
        """
        if _exists_long(self._skills_dir):
            try:
                direct = _safe_child_path(self._skills_dir, name, "skill")
            except ValueError:
                direct = None
            else:
                if _is_dir_long(direct):
                    exact = self._skill_dir_get_payload(direct, request_name=name)
                    if exact is not None:
                        return exact

            for child in self._skills_dir.iterdir():
                if child.name.startswith("_") or not _is_dir_long(child):
                    continue
                if direct is not None and child.resolve() == direct.resolve():
                    continue
                md = self._try_find_skill_file(child)
                if md is None:
                    # 无根 SKILL.md：仅尝试容器成员按名定位（目录精确匹配已在上面处理）
                    if is_container_skillpack(child):
                        member_dir = find_container_member_dir(child, name)
                        if member_dir is not None:
                            return member_dir, {
                                "name": name,
                                "source": self._resolve_skill_source(name),
                                "display_name": name,
                                "is_builtin": False,
                                "is_builtin_source": False,
                            }
                    continue
                meta = self._parse_skill_md(md)
                if meta is None:
                    continue
                registered_name = self._resolve_skill_name(child, md, meta)
                # 回退阶段只认 frontmatter 规范名，避免与「精确目录优先」语义打架
                if name != registered_name:
                    continue
                matched = self._skill_dir_get_payload(child, request_name=name)
                if matched is not None:
                    return matched

        # marketplace 未安装副本（只支持读 workspace 语义，无本地产品版本）
        if _exists_long(self._marketplace_dir):
            for repo_dir in self._marketplace_dir.iterdir():
                if not _is_dir_long(repo_dir):
                    continue
                skills_dir = repo_dir / "skills"
                scan_roots = [skills_dir] if _is_dir_long(skills_dir) else [repo_dir]
                for scan_root in scan_roots:
                    for plugin_dir in scan_root.iterdir():
                        if not _is_dir_long(plugin_dir) or plugin_dir.name.startswith((".", "_")):
                            continue
                        md = self._try_find_skill_file(plugin_dir)
                        if md is None:
                            continue
                        meta = self._parse_skill_md(md)
                        if meta is None:
                            continue
                        if meta.get("name") == md.stem:
                            meta["name"] = plugin_dir.name
                        if meta.get("name") != name:
                            continue
                        return plugin_dir, {
                            "name": meta.get("name", name),
                            "source": repo_dir.name,
                            "marketplace": repo_dir.name,
                            "display_name": meta.get("name", name),
                            "is_builtin": False,
                            "is_builtin_source": False,
                        }

        # 未安装的内置技能（白名单内）
        builtin_dir = get_builtin_skills_dir()
        if _exists_long(builtin_dir) and _is_dir_long(builtin_dir):
            for child in builtin_dir.iterdir():
                if not _is_dir_long(child) or child.name.startswith("_"):
                    continue
                md = self._try_find_skill_file(child)
                if md is None:
                    continue
                meta = self._parse_skill_md(md)
                if meta is None:
                    continue
                resolved_name = self._resolve_skill_name(child, md, meta)
                if resolved_name != name:
                    continue
                if resolved_name not in _BUILTIN_SKILL_UI_WHITELIST:
                    continue
                return child, {
                    "name": resolved_name,
                    "source": "builtin",
                    "display_name": resolved_name,
                    "is_builtin": True,
                    "is_builtin_source": True,
                    "proprietary": resolved_name in _load_proprietary_builtin_names(),
                    "installed": False,
                }
        return None, None

    def _get_skill_evolution_path(self, skill_name: str) -> Path | None:
        skill_dir = self._resolve_local_skill_dir(skill_name)
        if skill_dir is None:
            return None
        return skill_dir / _EVOLUTION_FILENAME

    def _scan_marketplace_skills(self, *, language: str | None = None) -> list[dict]:
        """扫描 _marketplace/ 下已 clone 的仓库中未安装的 skill.

        扫描路径：_marketplace/{marketplace_name}/skills/{plugin_name}
        """
        results: list[dict] = []
        if not _exists_long(self._marketplace_dir):
            return results

        if language is None:
            language = _knowledge_skill_language()
        installed_names = {p.get("name") for p in self._get_installed_plugins()}

        enabled_marketplaces = {
            m.get("name") for m in self._get_marketplaces() if bool(m.get("enabled", True)) and m.get("name")
        }

        for repo_dir in self._marketplace_dir.iterdir():
            if not _is_dir_long(repo_dir):
                continue
            marketplace_name = repo_dir.name
            if marketplace_name not in enabled_marketplaces:
                continue

            # 检查 skills 子目录是否存在
            skills_dir = repo_dir / "skills"
            # 单skill兼容
            is_skills_dir = True
            if not _exists_long(skills_dir) or not _is_dir_long(skills_dir):
                # 如果没有 skills 子目录，尝试直接扫描 repo_dir（兼容旧结构）
                skills_dir = repo_dir
                is_skills_dir = False

            for plugin_dir in skills_dir.iterdir():
                if not is_skills_dir and plugin_dir != repo_dir:
                    continue
                if not _is_dir_long(plugin_dir):
                    continue
                # 跳过 git 元数据和以 _ 开头的目录
                if plugin_dir.name.startswith((".", "_")):
                    continue
                md = self._try_find_skill_file(plugin_dir)
                if md is None:
                    continue
                meta = self._parse_skill_md(md)
                if meta is None:
                    continue

                # 跳过已安装的
                if meta.get("name") in installed_names:
                    continue

                # source 直接返回 marketplace 名称，便于前端安装时自动拼接 spec
                meta["source"] = marketplace_name
                meta["marketplace"] = marketplace_name
                meta["is_builtin"] = False
                meta["installed"] = False
                meta["has_evolutions"] = False
                self._apply_enabled_config(meta, meta.get("name", ""))
                self.apply_archive_version_and_type(meta, plugin_dir)
                self._apply_skill_display(meta, plugin_dir, language=language)
                meta.pop("body", None)
                results.append(meta)

        return results

    def _get_mirror_skills_dirs(self) -> list[Path]:
        """返回需要镜像同步的 skills 目录（不包含当前运行目录）.

        注意：开发模式下不返回源码目录作为镜像目标，避免用户下载的
        skill被复制到源码目录，重启后被误判为内置skill。
        """
        mirrors: list[Path] = []
        if is_package_installation():
            return []
        try:
            source_repo_root = Path(__file__).resolve().parents[2]
            source_resources_skills_dir = source_repo_root / "jiuwenswarm" / "resources" / "agent" / "skills"
            # 开发模式下不将源码目录作为镜像目标
            # 这样用户下载的skill只保存在用户目录，不会污染源码目录
            if (
                source_resources_skills_dir.exists()
                and source_resources_skills_dir.resolve() != self._skills_dir.resolve()
                and source_resources_skills_dir.resolve() != get_builtin_skills_dir().resolve()
            ):
                mirrors.append(source_resources_skills_dir)
        except Exception:
            return []
        return mirrors

    @staticmethod
    def _normalize_lang_suffix(name: str) -> str:
        """将 xxxx_zh.MD / xxxx_en.MD 规范为 xxxx.MD（去除 _zh/_en 后缀）。"""
        stem, suffix = name.rpartition(".")[0], name.rpartition(".")[2]
        suffix_lower = suffix.lower()
        if suffix_lower in ("md", "mdx"):
            stem_lower = stem.lower()
            if stem_lower.endswith("_zh"):
                stem = stem[:-3]
            elif stem_lower.endswith("_en"):
                stem = stem[:-3]
        return f"{stem}.{suffix}" if stem else name

    @staticmethod
    def _generate_agent_data_for_workspace(workspace_root: Path) -> None:
        """Generate agent/workspace/agent-data.json from agent tree."""
        agent_root = workspace_root.resolve()
        output_path = (agent_root / "agent-data.json").resolve()
        root_folder_key = "__root__"

        if not _exists_long(agent_root) or not _is_dir_long(agent_root):
            return

        folder_data: dict[str, list[dict[str, str | bool]]] = {}
        seen_paths: dict[str, set[str]] = {}
        walk_root = _long_path(agent_root)
        for dirpath, dirnames, filenames in os.walk(
            walk_root,
            topdown=True,
            followlinks=False,
        ):
            # Prune hidden directories (e.g., .archive, .agent_history, .git)
            # in place so os.walk never descends into them.
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            if not filenames:
                continue
            rel_dir = Path(dirpath).relative_to(walk_root)
            current_dir = agent_root if rel_dir == Path(".") else agent_root / rel_dir
            relative_folder_path = current_dir.relative_to(agent_root.parent).as_posix()
            folder_key = root_folder_key if relative_folder_path == "." else relative_folder_path
            seen = seen_paths.setdefault(folder_key, set())

            for filename in sorted(filenames):
                if filename.startswith("."):
                    continue
                entry = current_dir / filename
                if not _is_file_long(entry):
                    continue
                display_name = SkillManager._normalize_lang_suffix(filename)
                display_path = (
                    f"agent/{relative_folder_path}/{display_name}".replace("/.", "/").replace("//", "/")
                    if relative_folder_path != "."
                    else f"agent/{display_name}"
                )
                if display_path in seen:
                    continue
                seen.add(display_path)

                folder_data.setdefault(folder_key, []).append(
                    {
                        "name": display_name,
                        "path": display_path,
                        "isMarkdown": entry.suffix.lower() in {".md", ".mdx"},
                    }
                )

        sorted_folder_data = {
            folder_key: sorted(files, key=lambda item: item["path"])
            for folder_key, files in sorted(folder_data.items(), key=lambda item: item[0])
        }
        payload = json.dumps(sorted_folder_data, ensure_ascii=False, indent=2)
        _mkdir_long(output_path.parent)
        # Write to a hidden unique temp file so concurrent scans ignore it,
        # then serialize atomic replace for cross-platform (Windows) safety.
        tmp_path = (
            output_path.parent
            / f".agent-data.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp"
        )
        try:
            _long_path(tmp_path).write_text(payload, encoding="utf-8")
            with _AGENT_DATA_WRITE_LOCK:
                os.replace(_long_path(tmp_path), _long_path(output_path))
        except Exception:
            try:
                _long_path(tmp_path).unlink(missing_ok=True)
            except OSError as cleanup_exc:
                logger.debug(
                    "清理临时 agent-data 文件失败: path=%s error=%s",
                    tmp_path,
                    cleanup_exc,
                )
            raise

    def _refresh_agent_data_indexes(self) -> None:
        """Refresh agent-data.json for runtime and mirror workspaces."""
        workspace_roots: set[Path] = {self._agent_root.resolve()}
        for mirror_root in self._get_mirror_skills_dirs():
            try:
                # mirror_root = .../agent/skills → agent 根目录为其 parent
                workspace_roots.add(mirror_root.parent.resolve())
            except Exception:
                continue
        for workspace_root in workspace_roots:
            try:
                self._generate_agent_data_for_workspace(workspace_root)
            except Exception as exc:
                logger.warning("重建 agent-data.json 失败: agent_root=%s error=%s", workspace_root, exc)

    async def _refresh_agent_data_indexes_async(self) -> None:
        """Offload workspace agent-data.json index refresh off the asyncio event loop."""
        await asyncio.to_thread(self._refresh_agent_data_indexes)

    @staticmethod
    def _locate_skill_dir(path: Path) -> Path | None:
        """定位包含 SKILL.md 的目录（优先当前目录，再向下递归）；文件名大小写不敏感."""
        if _is_file_long(path) and path.name.lower() == "skill.md":
            return path.parent
        if _is_dir_long(path):
            direct = path / "SKILL.md"
            if _is_file_long(direct):
                return path
            for md in path.rglob("SKILL.md"):
                if _is_file_long(md):
                    return md.parent
            # 兼容小写 skill.md（如 Linux 下仓库命名）
            for md in path.rglob("*.md"):
                if _is_file_long(md) and md.name.lower() == "skill.md":
                    return md.parent
        return None

    @staticmethod
    def _get_team_skills_hub_base_url(override_url: str | None = None) -> str:
        raw = (override_url or os.getenv("TEAM_SKILLS_HUB_BASE_URL") or _TEAM_SKILLS_HUB_BASE_URL_DEFAULT).strip()
        return raw.rstrip("/")

    @staticmethod
    def _resolve_teamskills_hub_auth(params: dict[str, Any]) -> dict[str, str]:
        token = str(params.get("token") or "").strip()
        system_token = str(params.get("system_token") or "").strip()
        has_user = bool(token)
        has_system = bool(system_token)
        if has_user == has_system:
            return {"error": "请且仅请提供一种鉴权：token 或 system_token"}
        if has_system:
            return {"system_token": system_token}
        return {"token": token}

    @staticmethod
    def _resolve_teamskills_hub_auth_with_env(params: dict[str, Any]) -> dict[str, str]:
        """推荐等需鉴权接口：params 优先；否则回落环境变量（优先 system token）。"""
        token = str(params.get("token") or "").strip()
        system_token = str(params.get("system_token") or "").strip()
        if token or system_token:
            return SkillManager._resolve_teamskills_hub_auth(params)

        env_system = str(os.getenv("TEAM_SKILLS_HUB_SYSTEM_TOKEN") or "").strip()
        if env_system:
            return {"system_token": env_system}
        env_user = str(os.getenv("TEAM_SKILLS_HUB_USER_TOKEN") or "").strip()
        if env_user:
            return {"token": env_user}
        return {
            "error": (
                "未配置 Team Skills Hub 鉴权：请提供 token 或 system_token，"
                "或设置 TEAM_SKILLS_HUB_SYSTEM_TOKEN / TEAM_SKILLS_HUB_USER_TOKEN"
            )
        }

    @staticmethod
    def _resolve_teamskills_hub_server_auth() -> dict[str, str]:
        """从后端环境读取 Team Skills Hub 认证；不接受前端覆盖."""
        system_token = (os.getenv("TEAM_SKILLS_HUB_SYSTEM_TOKEN") or "").strip()
        if system_token:
            return {"system_token": system_token}
        user_token = (os.getenv("TEAM_SKILLS_HUB_USER_TOKEN") or "").strip()
        if user_token:
            return {"token": user_token}
        return {}

    @staticmethod
    def _teamskills_hub_auth_headers(
        *,
        token: str | None = None,
        system_token: str | None = None,
    ) -> dict[str, str]:
        headers: dict[str, str] = {}
        system = str(system_token or "").strip()
        user = str(token or "").strip()
        if system:
            headers["X-System-Token"] = system
        elif user:
            headers["Authorization"] = f"Bearer {user}"
        return headers

    @staticmethod
    def _skillhub_nullable_str(raw: Any) -> str | None:
        if raw is None:
            return None
        return str(raw)

    @staticmethod
    def _skillhub_required_str(raw: Any) -> str:
        if raw is None:
            return ""
        return str(raw)

    @staticmethod
    def _skillhub_count(raw: Any) -> int:
        if raw is None or raw == "":
            return 0
        try:
            return int(raw)
        except Exception:
            return 0

    @staticmethod
    def _skillhub_str_list(raw: Any) -> list[str]:
        if raw is None:
            return []
        if not isinstance(raw, list):
            return []
        return [str(item) for item in raw]

    @staticmethod
    def _skillhub_review_summary(raw: Any) -> dict[str, Any] | None:
        if isinstance(raw, dict):
            return raw
        return None

    @staticmethod
    def _skillhub_review_sections(raw: Any) -> list[Any]:
        if raw is None:
            return []
        if isinstance(raw, list):
            return raw
        return []

    @staticmethod
    def _skillhub_average_rating(raw: Any) -> float | int | None:
        if raw is None or raw == "":
            return None
        if isinstance(raw, bool):
            return None
        if isinstance(raw, (int, float)):
            return raw
        try:
            return float(raw)
        except Exception:
            return None

    @classmethod
    def _merge_skillhub_public_detail(
        cls,
        plugin_item: dict[str, Any],
        version_detail: dict[str, Any],
    ) -> dict[str, Any]:
        """按设计白名单合并资产列表字段与版本详情字段，禁止整体透传."""
        return {
            "asset_id": cls._skillhub_required_str(version_detail.get("asset_id")),
            "version": cls._skillhub_required_str(version_detail.get("version")),
            "asset_type": cls._skillhub_nullable_str(version_detail.get("asset_type")),
            "plugin_type": cls._skillhub_nullable_str(version_detail.get("plugin_type")),
            "name": cls._skillhub_required_str(version_detail.get("name")),
            "display_name": cls._skillhub_required_str(version_detail.get("display_name")),
            "short_desc": cls._skillhub_required_str(version_detail.get("short_desc")),
            "detail_desc": cls._skillhub_required_str(version_detail.get("detail_desc")),
            "icon_uri": cls._skillhub_nullable_str(version_detail.get("icon_uri")),
            "publisher_id": cls._skillhub_nullable_str(version_detail.get("publisher_id")),
            "publisher_name": cls._skillhub_nullable_str(version_detail.get("publisher_name")),
            "tags": cls._skillhub_str_list(version_detail.get("tags")),
            "category_id": cls._skillhub_nullable_str(version_detail.get("category_id")),
            "category_name": cls._skillhub_nullable_str(version_detail.get("category_name")),
            "certification": cls._skillhub_nullable_str(version_detail.get("certification")),
            "changelog": cls._skillhub_nullable_str(version_detail.get("changelog")),
            "install_count": cls._skillhub_count(version_detail.get("install_count")),
            "view_count": cls._skillhub_count(version_detail.get("view_count")),
            # 交互计数与创建时间来自资产列表接口
            "like_count": cls._skillhub_count(plugin_item.get("like_count")),
            "star_count": cls._skillhub_count(plugin_item.get("star_count")),
            "review_count": cls._skillhub_count(plugin_item.get("review_count")),
            "average_rating": cls._skillhub_average_rating(plugin_item.get("average_rating")),
            "create_time": plugin_item.get("create_time")
            if plugin_item.get("create_time") is not None
            else None,
            "update_time": version_detail.get("update_time")
            if version_detail.get("update_time") is not None
            else None,
            "review_summary": cls._skillhub_review_summary(version_detail.get("review_summary")),
            "review_sections": cls._skillhub_review_sections(version_detail.get("review_sections")),
        }

    async def _team_skills_hub_get_public_plugin_item(
        self,
        asset_id: str,
        *,
        base_url: str | None = None,
        token: str | None = None,
        system_token: str | None = None,
    ) -> dict[str, Any]:
        """按 asset_id 精确查询资产列表项，用于解析 public_latest_version."""
        data = await self._team_skills_hub_http_get_data(
            "/api/v1/plugins",
            params={"asset_id": asset_id, "page": 1, "page_size": 1},
            timeout=_TEAM_SKILLS_HUB_MARKET_TIMEOUT,
            base_url=base_url,
            token=token,
            system_token=system_token,
        )
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise SkillRpcError(ERROR_SKILLHUB_DETAIL_FAILED, "SkillHub 资产列表响应格式错误")
        matched: dict[str, Any] | None = None
        for item in items:
            if not isinstance(item, dict):
                continue
            if str(item.get("asset_id") or "").strip() == asset_id:
                matched = item
                break
        if matched is None:
            raise SkillRpcError(ERROR_SKILLHUB_DETAIL_NOT_FOUND, "SkillHub 资产不存在")
        return matched

    async def _team_skills_hub_get_version_detail(
        self,
        asset_id: str,
        version: str,
        *,
        base_url: str | None = None,
        token: str | None = None,
        system_token: str | None = None,
    ) -> dict[str, Any]:
        """查询指定公开版本详情（原生 /plugins/{asset_id}/versions/{version}）."""
        path = (
            f"/api/v1/plugins/{quote(asset_id, safe='')}"
            f"/versions/{quote(version, safe='')}"
        )
        data = await self._team_skills_hub_http_get_data(
            path,
            timeout=_TEAM_SKILLS_HUB_MARKET_TIMEOUT,
            base_url=base_url,
            token=token,
            system_token=system_token,
            not_found_code=ERROR_SKILLHUB_DETAIL_NOT_FOUND,
        )
        if not isinstance(data, dict):
            raise SkillRpcError(ERROR_SKILLHUB_DETAIL_FAILED, "SkillHub 版本详情响应格式错误")
        return data

    def _prepare_teamskills_publish_zip(
        self,
        *,
        path_raw: str,
        file_raw: str,
        plugin_version: str,
        tmpdir: Path,
    ) -> Path:
        """对齐 jiuwen-teamskills：上传前规范化 zip，确保包含合法 plugin.yaml."""
        if file_raw:
            src_zip = Path(file_raw).expanduser().resolve()
            if not _is_file_long(src_zip):
                raise RuntimeError(f"zip 文件不存在: {src_zip}")
            if src_zip.suffix.lower() != ".zip":
                raise RuntimeError("file 必须是 .zip 文件")
            stage_dir = tmpdir / "zip_stage"
            stage_dir.mkdir(parents=True, exist_ok=True)
            try:
                self._safe_extract_zip_to_dir(src_zip, stage_dir)
            except zipfile.BadZipFile as exc:
                raise RuntimeError(f"zip 文件损坏或格式非法: {src_zip}") from exc
            return self._build_teamskills_publish_zip_from_root(stage_dir, plugin_version, tmpdir)

        root = Path(path_raw).expanduser().resolve()
        if not _exists_long(root) or not _is_dir_long(root):
            raise RuntimeError(f"path 不是有效目录: {root}")
        return self._build_teamskills_publish_zip_from_root(root, plugin_version, tmpdir)

    def _build_teamskills_publish_zip_from_root(
        self,
        root: Path,
        plugin_version: str,
        tmpdir: Path,
    ) -> Path:
        skill_dir = self._locate_skill_dir(root)
        if skill_dir is None:
            raise RuntimeError("发布目录中未找到 SKILL.md")
        skill_md = skill_dir / "SKILL.md"
        meta = self._parse_skill_md(skill_md)
        if not meta:
            raise RuntimeError("SKILL.md 解析失败")

        skill_name = str(meta.get("name") or "").strip()
        if not skill_name:
            raise RuntimeError("SKILL.md frontmatter 缺少 name")
        from jiuwenswarm.server.runtime.marketplace.asset_package_builder import build_asset_package
        from jiuwenswarm.server.runtime.marketplace.asset_publish_models import PublishIdentity

        with tempfile.TemporaryDirectory(prefix="teamskills-normalize-") as staging:
            package = build_asset_package(
                skill_dir, PublishIdentity("skill", skill_name, plugin_version), {}, Path(staging),
            )
            zip_path = tmpdir / "teamskills_publish_normalized.zip"
            shutil.copyfile(package.artifact_path, zip_path)
        return zip_path

    def _find_skill_dir_by_installed_asset_id(self, asset_id: str) -> Path | None:
        """按 ``installed_asset_id`` 查找本地 Skill 目录."""
        target = str(asset_id or "").strip()
        if not target or not _is_dir_long(self._skills_dir):
            return None
        for child in self._skills_dir.iterdir():
            if not _is_dir_long(child) or child.name.startswith("."):
                continue
            if get_installed_asset_id(child) == target:
                return child
        return None

    @staticmethod
    def _install_teamskills_hub_first_copy(
        *,
        skill_dir: Path,
        dest: Path,
        asset_id: str,
        product_version: str,
    ) -> None:
        """首次安装：workspace 工作副本 + ``.archive`` 完整版本副本."""
        storage_id = f"ver-{uuid.uuid4().hex[:12]}"
        _mkdir_long(dest.parent)
        # 先落工作副本（不含包内根级 .archive，校验阶段已拒绝）
        _copytree_long(
            skill_dir,
            dest,
            ignore=shutil.ignore_patterns(ARCHIVE_DIRNAME),
        )
        content_root = version_content_dir(dest, storage_id)
        _mkdir_long(content_root.parent)
        _copytree_long(
            skill_dir,
            content_root,
            ignore=shutil.ignore_patterns(ARCHIVE_DIRNAME),
        )
        # 沙箱 daemon 以非 root uid 读取技能文件，统一归一化以规避 409。
        SkillManager._normalize_skill_permissions(dest)
        checksum = compute_content_checksum(content_root)
        write_skillhub_first_install_index(
            dest,
            version=product_version,
            asset_id=asset_id,
            storage_id=storage_id,
            checksum_sha256=checksum,
        )

    def _resolve_teamskills_publish_local_skill_dir(
        self,
        *,
        path_raw: str,
        file_raw: str,
    ) -> Path | None:
        """解析发布请求对应的本地 Skill 根目录（用于读写发布元数据）."""
        if path_raw:
            root = Path(path_raw).expanduser().resolve()
            if _is_dir_long(root):
                located = self._locate_skill_dir(root)
                return located or root
            return None
        # 仅 file 时无法可靠定位本地 workspace；发布成功后再按 name 回落
        _ = file_raw
        return None

    @staticmethod
    def _is_under_skill_archive(skill_root: Path, path: Path) -> bool:
        """路径是否位于 Skill 根级 ``.archive/`` 下."""
        try:
            rel = path.resolve().relative_to(skill_root.resolve())
        except ValueError:
            return False
        return bool(rel.parts) and rel.parts[0] == ARCHIVE_DIRNAME

    @staticmethod
    def _normalize_teamskills_hub_updated_at(raw: Any) -> str | None:
        """将 Hub 的 update_time 规范为 ISO 字符串或 null."""
        if raw is None or raw == "":
            return None
        if isinstance(raw, (int, float)):
            ts = int(raw)
            if ts <= 0:
                return None
            # Hub 可能返回秒或毫秒
            if ts > 10_000_000_000:
                ts = ts // 1000
            return (
                datetime.fromtimestamp(ts, tz=timezone.utc)
                .isoformat()
                .replace("+00:00", "Z")
            )
        text = str(raw).strip()
        return text or None

    @staticmethod
    def _normalize_teamskills_hub_http_error(resp: httpx.Response) -> str:
        detail = (resp.text or "").strip()[:300]
        if not detail:
            return f"Team Skills Hub API 错误 HTTP {resp.status_code}"
        return f"Team Skills Hub API 错误 HTTP {resp.status_code}: {detail}"

    async def _teamskills_hub_publish_request(
        self,
        *,
        base_url: str,
        zip_path: Path,
        checksum_sha256: str,
        plugin_id: str | None,
        plugin_version: str,
        version_desc: str,
        force: bool,
        token: str | None,
        system_token: str | None,
    ) -> dict[str, Any]:
        req_url = f"{base_url}/api/v1/plugins"
        headers: dict[str, str] = {"X-Checksum-SHA256": checksum_sha256}
        if system_token:
            headers["X-System-Token"] = system_token
        else:
            headers["Authorization"] = f"Bearer {token}"

        data: dict[str, str] = {
            "force": "true" if force else "false",
            "version_desc": version_desc,
            "plugin_version": plugin_version,
        }
        if plugin_id:
            data["plugin_id"] = plugin_id
        files = {"file": (zip_path.name, zip_path.read_bytes(), "application/zip")}

        async with httpx.AsyncClient(timeout=120.0, follow_redirects=False) as client:
            resp = await client.post(req_url, data=data, files=files, headers=headers)
        if not resp.is_success:
            raise RuntimeError(self._normalize_teamskills_hub_http_error(resp))
        payload = resp.json()
        if not isinstance(payload, dict):
            raise RuntimeError("Team Skills Hub API 响应格式错误")
        code = payload.get("code", 200)
        if int(code) != 200:
            message = str(payload.get("message") or "").strip() or "Team Skills Hub API 返回失败"
            raise RuntimeError(message)
        data_payload = payload.get("data")
        if isinstance(data_payload, dict):
            return data_payload
        if data_payload is None:
            return {}
        raise RuntimeError("Team Skills Hub API 响应 data 格式错误")

    async def _teamskills_hub_delete_request(
        self,
        *,
        base_url: str,
        skill_id: str,
        version: str,
        token: str | None,
        system_token: str | None,
    ) -> None:
        req_url = f"{base_url}/api/v1/plugins/{quote(skill_id, safe='')}/versions/{quote(version, safe='')}"
        headers: dict[str, str] = {}
        if system_token:
            headers["X-System-Token"] = system_token
        else:
            headers["Authorization"] = f"Bearer {token}"
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=False) as client:
            resp = await client.delete(req_url, headers=headers)
        if not resp.is_success:
            raise RuntimeError(self._normalize_teamskills_hub_http_error(resp))

    @staticmethod
    def _get_team_skills_hub_allowed_download_hosts() -> list[str]:
        raw = (os.getenv("TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS") or "").strip()
        if not raw:
            return list(_TEAM_SKILLS_HUB_DEFAULT_ALLOWED_DOWNLOAD_HOSTS)
        hosts: list[str] = []
        for token in raw.split(","):
            host = token.strip().lower()
            if not host:
                continue
            hosts.append(host)
        return hosts or list(_TEAM_SKILLS_HUB_DEFAULT_ALLOWED_DOWNLOAD_HOSTS)

    @staticmethod
    def _get_import_local_allowed_download_hosts() -> list[str]:
        raw = (os.getenv("IMPORT_LOCAL_ALLOWED_DOWNLOAD_HOSTS") or "").strip()
        if not raw:
            return list(_IMPORT_LOCAL_DEFAULT_ALLOWED_DOWNLOAD_HOSTS)
        hosts: list[str] = []
        for token in raw.split(","):
            host = token.strip().lower()
            if not host:
                continue
            hosts.append(host)
        return hosts or list(_IMPORT_LOCAL_DEFAULT_ALLOWED_DOWNLOAD_HOSTS)

    @staticmethod
    def _skill_allowed_download_hosts_configured() -> bool:
        raw = (os.getenv("SKILL_ALLOWED_DOWNLOAD_HOSTS") or "").strip()
        return any(token.strip() for token in raw.split(","))

    @staticmethod
    def _get_skill_allowed_download_hosts() -> list[str]:
        raw = (os.getenv("SKILL_ALLOWED_DOWNLOAD_HOSTS") or "").strip()
        hosts: list[str] = []
        for token in raw.split(","):
            host = token.strip().lower()
            if not host:
                continue
            hosts.append(host)
        return hosts

    @staticmethod
    def _assert_team_skills_hub_download_url_allowed(download_url: str) -> None:
        parsed = urlparse(download_url)
        if parsed.scheme not in {"http", "https"}:
            raise RuntimeError("Team Skills Hub download_url 必须使用 HTTP 或 HTTPS")
        host = (parsed.hostname or "").strip().lower()
        if not host:
            raise RuntimeError("Team Skills Hub download_url 缺少主机名")
        for rule in SkillManager._get_team_skills_hub_allowed_download_hosts():
            # 支持 .example.com 后缀匹配与 * 单段通配（如 a.*.c.com）。
            if rule.startswith("."):
                if host.endswith(rule):
                    return
                continue
            if SkillManager._team_skills_hub_host_matches_rule(host, rule):
                return
        raise RuntimeError(f"Team Skills Hub download_url host 不在白名单: {host}")

    @staticmethod
    def _assert_import_local_download_url_allowed(download_url: str) -> None:
        parsed = urlparse(download_url)
        if parsed.scheme != "https":
            raise RuntimeError("远程导入 URL 必须使用 HTTPS")
        host = (parsed.hostname or "").strip().lower()
        if not host:
            raise RuntimeError("远程导入 URL 缺少主机名")
        for rule in SkillManager._get_import_local_allowed_download_hosts():
            if rule.startswith("."):
                if host.endswith(rule):
                    return
                continue
            if SkillManager._team_skills_hub_host_matches_rule(host, rule):
                return
        raise RuntimeError(f"远程导入 URL host 不在白名单: {host}")

    @staticmethod
    def _assert_legacy_skill_download_url_allowed(download_url: str) -> None:
        """旧环境未配置 SKILL_ALLOWED_DOWNLOAD_HOSTS 时，沿用 import-local / TeamSkillsHub 白名单。"""
        errors: list[str] = []
        for checker in (
            SkillManager._assert_import_local_download_url_allowed,
            SkillManager._assert_team_skills_hub_download_url_allowed,
        ):
            try:
                checker(download_url)
                return
            except RuntimeError as exc:
                errors.append(str(exc))
        host = (urlparse(download_url).hostname or "").strip().lower() or "unknown"
        raise RuntimeError(
            f"skill 下载 URL 主机不在白名单: {host}"
            + (f" ({errors[0]})" if errors else "")
            + "，请在 SKILL_ALLOWED_DOWNLOAD_HOSTS 中配置该主机"
        )

    @staticmethod
    def _assert_skill_env_download_url_allowed(download_url: str) -> None:
        if not SkillManager._skill_allowed_download_hosts_configured():
            SkillManager._assert_legacy_skill_download_url_allowed(download_url)
            return
        parsed = urlparse(str(download_url or "").strip())
        if parsed.scheme != "https":
            raise RuntimeError("skill 下载 URL 必须使用 HTTPS")
        host = (parsed.hostname or "").strip().lower()
        if not host:
            raise RuntimeError("skill 下载 URL 缺少主机名")
        if parsed.username or parsed.password:
            raise RuntimeError("skill 下载 URL 不能包含用户信息")
        for rule in SkillManager._get_skill_allowed_download_hosts():
            if rule.startswith("."):
                if host.endswith(rule):
                    return
                continue
            if SkillManager._team_skills_hub_host_matches_rule(host, rule):
                return
        raise RuntimeError(
            f"skill 下载 URL 主机不在白名单: {host}"
            "，请在 SKILL_ALLOWED_DOWNLOAD_HOSTS 中配置该主机"
        )

    @staticmethod
    def _get_import_local_forbidden_roots() -> list[Path]:
        """本地导入源的基础黑名单（高危根目录）。

        黑名单只作兜底，主防线是 :meth:`_validate_local_skill_source` 的结构校验，
        符号链接拒绝（:meth:`_assert_import_local_source_safe`）是黑名单的主要补强。
        按运行平台计算：Unix-like 系统根、Windows 系统根、家目录敏感子目录。
        运维可通过 ``IMPORT_LOCAL_FORBIDDEN_DIRS`` env 追加（只收紧不放宽）。
        """
        roots: list[Path] = []
        if os.name == "nt":
            # Windows：不黑名单整盘根或 Users 根，避免锁死用户目录下的本地导入；
            # 单独禁止系统目录与 Users 下的 Default / Public 公共配置。
            system_drive = Path(os.environ.get("SystemDrive", "C:") + os.sep)
            for name in ("Windows", "Program Files", "Program Files (x86)", "ProgramData"):
                roots.append(system_drive / name)
            users_root = system_drive / "Users"
            roots.extend((users_root / "Default", users_root / "Public"))
        else:
            for p in (
                "/etc",
                "/proc",
                "/sys",
                "/dev",
                "/boot",
                "/root",
                "/usr",
                "/bin",
                "/sbin",
                "/lib",
                "/var",
                "/run",
                "/srv",
            ):
                roots.append(Path(p))
            if sys.platform == "darwin":
                roots.extend(Path(p) for p in ("/System", "/Library"))
        home = Path.home()
        for name in (
            ".ssh",
            ".aws",
            ".gnupg",
            ".config",
            ".git",
            ".gradle",
            ".m2",
            ".cache",
            ".local",
            ".pki",
            ".kube",
            ".docker",
        ):
            roots.append(home / name)
        raw = (os.getenv(_IMPORT_LOCAL_FORBIDDEN_DIRS_ENV) or "").strip()
        for token in raw.split(","):
            token = token.strip()
            if not token:
                continue
            try:
                extra = Path(token).expanduser()
                if extra.is_absolute():
                    roots.append(extra)
            except (OSError, ValueError, RuntimeError) as exc:
                logger.warning(
                    "[SkillManager] %s 忽略无效项 %r: %s",
                    _IMPORT_LOCAL_FORBIDDEN_DIRS_ENV,
                    token,
                    exc,
                )
        seen: set[str] = set()
        unique: list[Path] = []
        for root in roots:
            key = os.path.normcase(str(root))
            if key not in seen:
                seen.add(key)
                unique.append(root)
        return unique

    @staticmethod
    def _path_is_link_or_junction(path: Path) -> bool:
        """判断路径是否为符号链接；Windows 上再补 junction/reparse point 判断。

        ``Path.is_junction`` 自 Python 3.12 才存在，3.11 兼容下回退为仅符号链接判断。
        """
        if path.is_symlink():
            return True
        if os.name == "nt":
            is_junction = getattr(path, "is_junction", None)
            if is_junction is not None:
                return bool(is_junction())
        return False

    @staticmethod
    def _path_is_within_root(path: Path, root: Path) -> bool:
        """按文件系统对象身份判断 path 是否位于已存在的 root 下。"""
        try:
            resolved_root = root.resolve(strict=True)
        except (OSError, ValueError, RuntimeError):
            return False
        for candidate in (path, *path.parents):
            try:
                if candidate.samefile(resolved_root):
                    return True
            except (OSError, ValueError):
                continue
        return False

    @staticmethod
    def _path_is_in_process_temp(path: Path) -> bool:
        """判断路径是否位于当前进程的标准临时目录内。"""
        try:
            return SkillManager._path_is_within_root(path, Path(tempfile.gettempdir()))
        except (OSError, ValueError, RuntimeError):
            return False

    def _assert_import_local_source_safe(self, raw_path: str) -> None:
        """拒绝符号链接、URL 协议与落在基础黑名单根下的本地导入源。

        必须在任何 ``exists()`` / 读取之前调用，否则读取本身即构成任意文件读取。
        ``~/...`` 按 JiuwenClaw 服务进程用户的 home 展开后再校验。
        绝对路径判定按服务端平台进行：Unix-like 拒绝非绝对与 Windows 风格路径；
        Windows 拒绝非绝对、drive-relative（``C:foo``）与无盘符 root-relative
        （``\\Windows\\...``），接受 ``C:\\...``、``D:\\...`` 与 UNC。
        """
        raw = str(raw_path or "").strip()
        if not raw:
            raise ValueError("缺少参数: path")
        if "://" in raw.lower():
            raise ValueError("仅支持本地文件路径，不支持 URL 协议")
        if "\0" in raw:
            raise ValueError("path 包含非法字符")
        expanded = Path(raw).expanduser()
        if os.name == "nt":
            if not expanded.is_absolute():
                raise ValueError("path 仅支持绝对路径")
            if not PureWindowsPath(raw).drive:
                raise ValueError("path 必须包含盘符或 UNC 根")
        else:
            if not expanded.is_absolute():
                raise ValueError("path 仅支持绝对路径")
            if PureWindowsPath(raw).is_absolute() or re.match(r"^[A-Za-z]:", raw):
                raise ValueError("path 不支持 Windows 风格路径")
        if self._path_is_link_or_junction(expanded):
            raise ValueError(f"path 不支持符号链接: {raw}")
        try:
            resolved = expanded.resolve()
        except (OSError, ValueError, RuntimeError) as exc:
            raise ValueError(f"path 无效: {exc}") from exc
        # macOS 的进程临时目录位于 /private/var 下；放行该目录避免正常的
        # 上传/解压暂存文件被 /var 基础黑名单误判。显式运维黑名单仍优先。
        allow_process_temp = (
            not os.getenv(_IMPORT_LOCAL_FORBIDDEN_DIRS_ENV)
            and self._path_is_in_process_temp(resolved)
        )
        for root in self._get_import_local_forbidden_roots():
            if allow_process_temp and root == Path("/var"):
                continue
            if self._path_is_within_root(resolved, root):
                raise ValueError(f"path 位于禁止导入的目录: {raw}")
        if _is_dir_long(resolved):
            for dirpath, dirnames, filenames in os.walk(resolved, followlinks=False):
                for name in dirnames + filenames:
                    if self._path_is_link_or_junction(Path(dirpath) / name):
                        raise ValueError(f"path 目录内不允许包含符号链接: {raw}")

    @staticmethod
    def _validate_local_skill_source(src: Path) -> str:
        """对本地导入源做结构校验，返回校验通过的技能名。

        主防线：目录必须含精确 ``SKILL.md``（单文件则文件本身必须是合法
        ``SKILL.md``），且文件开头（仅允许前置空行）必须是含 ``name`` 与
        ``description`` 的 YAML frontmatter；``name`` 再通过
        :func:`_validate_skill_name` 校验。失败抛 ``ValueError``。
        """
        if _is_dir_long(src):
            skill_file = src / "SKILL.md"
            if not _is_file_long(skill_file):
                raise ValueError(f"目录中未找到 SKILL.md: {src}")
        elif _is_file_long(src):
            skill_file = src
        else:
            raise ValueError(f"不支持的路径类型: {src}")
        try:
            metadata = SkillManager._validate_skill_metadata(skill_file)
        except SkillRpcError as exc:
            raise ValueError(str(exc)) from exc
        return metadata["name"]

    @staticmethod
    def _team_skills_hub_host_matches_rule(host: str, rule: str) -> bool:
        host_parts = host.split(".")
        rule_parts = rule.split(".")
        if len(host_parts) != len(rule_parts):
            return False
        for host_part, rule_part in zip(host_parts, rule_parts):
            if rule_part == "*":
                continue
            if host_part != rule_part:
                return False
        return True

    @staticmethod
    def _is_http_download_target(value: str) -> bool:
        parsed = urlparse(str(value or "").strip())
        return parsed.scheme in {"http", "https"} and bool(parsed.netloc)

    async def _team_skills_hub_http_get_data(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        timeout: float = _TEAM_SKILLS_HUB_MARKET_TIMEOUT,
        base_url: str | None = None,
        token: str | None = None,
        system_token: str | None = None,
        not_found_code: str | None = None,
    ) -> Any:
        transport = HttpHubTransport(
            base_url=base_url or self._get_team_skills_hub_base_url(),
            timeout=timeout,
            token=token,
            system_token=system_token,
        )
        try:
            return await transport.get_data(path, params=params)
        except HubNotFoundError as exc:
            if not_found_code:
                raise SkillRpcError(not_found_code, "SkillHub 资源不存在") from exc
            raise RuntimeError("Team Skills Hub API 错误 HTTP 404") from exc

    async def _team_skills_hub_http_post_data(
        self,
        path: str,
        *,
        json_body: dict[str, Any],
        headers: dict[str, str] | None = None,
        timeout: float = _TEAM_SKILLS_HUB_MARKET_TIMEOUT,
        base_url: str | None = None,
    ) -> Any:
        base_url = (base_url or self._get_team_skills_hub_base_url()).rstrip("/")
        rel_path = path if path.startswith("/") else f"/{path}"
        req_url = f"{base_url}{rel_path}"
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
                resp = await client.post(req_url, json=json_body, headers=headers or {})
        except Exception as exc:
            raise RuntimeError(f"无法连接 Team Skills Hub: {exc}") from exc

        if not resp.is_success:
            detail = (resp.text or "").strip()[:300]
            error = RuntimeError(f"Team Skills Hub API 错误 HTTP {resp.status_code}: {detail}")
            error.status_code = resp.status_code
            error.retry_after = resp.headers.get("Retry-After")
            raise error
        try:
            payload = resp.json()
        except Exception as exc:
            raise RuntimeError(f"Team Skills Hub API 响应不是合法 JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("Team Skills Hub API 响应格式错误")

        code = payload.get("code", 200)
        if int(code) != 200:
            message = str(payload.get("message", "")).strip() or "Team Skills Hub API 返回失败"
            raise RuntimeError(message)

        data = payload.get("data")
        if not isinstance(data, dict):
            raise RuntimeError("Team Skills Hub API 响应 data 格式错误")
        return data


    @staticmethod
    def _normalize_hub_plugin_type(raw: str) -> str:
        """Align with SkillHub: teamskills is an alias of swarmskill."""
        normalized = (raw or "").strip().lower()
        return "swarmskill" if normalized == "teamskills" else normalized

    @classmethod
    def _parse_hub_plugin_types(cls, raw: str) -> list[str]:
        """Parse plugin_type / skill_type (comma-separated) into normalized list."""
        out: list[str] = []
        for part in str(raw or "").split(","):
            normalized = cls._normalize_hub_plugin_type(part)
            if normalized and normalized not in out:
                out.append(normalized)
        return out

    @classmethod
    def _map_swarmskills_recommend_item(cls, item: dict[str, Any]) -> dict[str, Any] | None:
        """Map SkillHub RecommendItemOut (PluginListItem + score) to the RPC card subset."""
        asset_id = str(item.get("asset_id") or "").strip()
        if not asset_id:
            return None
        name = str(item.get("name") or "").strip() or asset_id
        display_name = str(item.get("display_name") or "").strip() or name
        short_desc = str(item.get("short_desc") or "").strip()
        latest_version = str(item.get("latest_version") or "").strip()
        publisher_name = str(item.get("publisher_name") or "").strip()
        plugin_type = cls._normalize_hub_plugin_type(str(item.get("plugin_type") or ""))
        try:
            score = float(item.get("score", 0.0))
        except Exception:
            score = 0.0
        try:
            updated_at = int(item.get("update_time") or 0)
        except Exception:
            updated_at = 0

        def _count(key: str) -> int:
            try:
                return int(item.get(key) or 0)
            except Exception:
                return 0

        return {
            "asset_id": asset_id,
            "name": name,
            "display_name": display_name,
            "summary": short_desc,
            "short_desc": short_desc,
            "version": latest_version,
            "latest_version": latest_version,
            "updated_at": updated_at,
            "plugin_type": plugin_type,
            "skill_type": cls._hub_skill_type_hint(item),
            "tags": cls._coerce_str_list(item.get("tags")),
            "score": score,
            "publisher_name": publisher_name,
            "author": publisher_name,
            "install_count": _count("install_count"),
            "like_count": _count("like_count"),
            "view_count": _count("view_count"),
            "icon_uri": str(item.get("icon_uri") or "").strip(),
            "category_id": str(item.get("category_id") or "").strip(),
            "category_name": str(item.get("category_name") or "").strip(),
        }

    @staticmethod
    def _hub_skill_type_hint(item: dict[str, Any]) -> str:
        """Only a display hint; installation always validates the actual root and lock."""
        from jiuwenswarm.server.runtime.skill.skillpack_lock import SKILLPACK_HUB_TAG

        tags = item.get("tags")
        if item.get("plugin_type") == "skillpack":
            return "skillpack"
        if item.get("plugin_type") == "skill" and isinstance(tags, list) and SKILLPACK_HUB_TAG in tags:
            return "skillpack"
        return "swarm_skill" if item.get("plugin_type") in _TEAM_SKILL_PLUGIN_TYPES else "skill"

    @staticmethod
    def _safe_extract_zip_members_into(zf: zipfile.ZipFile, dest_root: Path) -> None:
        """将已打开的 ZIP 成员解压到 dest_root（须为 resolve() 后的目录），拒绝 Zip Slip。

        同时限制解包总大小、文件数量、单文件大小和目录深度。
        """
        # zipfile 会在 NUL 处截断文件名，须在写入任何成员前检查原始名称和路径。
        for info in zf.infolist():
            if "\0" in info.orig_filename:
                raise SkillRpcError(
                    ERROR_SKILL_UNSAFE_PATH,
                    "ZIP 包含非法文件名",
                    detail_key="skills.errors.uploadUnsafePath",
                )
            raw = info.orig_filename.replace("\\", "/")
            if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw) or ".." in PurePosixPath(raw).parts:
                raise RuntimeError("ZIP 包含非法路径")
        file_count = 0
        total_uncompressed = 0
        for info in zf.infolist():
            raw = (info.filename or "").replace("\\", "/")
            if not raw or raw.startswith("/"):
                continue
            is_dir = raw.endswith("/") or info.is_dir()
            rel_str = raw.rstrip("/")
            if not rel_str:
                continue
            rel = PurePosixPath(rel_str)
            if rel.is_absolute() or ".." in rel.parts:
                raise RuntimeError("ZIP 包含非法路径")
            if len(rel.parts) > _SKILL_ZIP_MAX_PATH_DEPTH:
                raise SkillRpcError(
                    ERROR_SKILL_FILE_TOO_LARGE,
                    f"ZIP 目录深度超过限制（{_SKILL_ZIP_MAX_PATH_DEPTH}）",
                    detail_key="skills.errors.uploadZipDepthExceeded",
                    detail_params={"limit": _SKILL_ZIP_MAX_PATH_DEPTH},
                )
            dest_path = dest_root.joinpath(*rel.parts)
            try:
                dest_path = dest_path.resolve()
                dest_path.relative_to(dest_root)
            except ValueError as exc:
                raise RuntimeError("ZIP 路径越界") from exc
            if is_dir:
                _mkdir_long(dest_path)
                continue
            file_count += 1
            if file_count > _SKILL_ZIP_MAX_FILE_COUNT:
                raise SkillRpcError(
                    ERROR_SKILL_FILE_TOO_LARGE,
                    f"ZIP 文件数量超过限制（{_SKILL_ZIP_MAX_FILE_COUNT}）",
                    detail_key="skills.errors.uploadZipFileCountExceeded",
                    detail_params={"limit": _SKILL_ZIP_MAX_FILE_COUNT},
                )
            declared = int(getattr(info, "file_size", 0) or 0)
            if declared > _SKILL_ZIP_MAX_SINGLE_FILE_BYTES:
                raise SkillRpcError(
                    ERROR_SKILL_FILE_TOO_LARGE,
                    f"ZIP 单文件超过限制（{_SKILL_ZIP_MAX_SINGLE_FILE_BYTES} 字节）",
                    detail_key="skills.errors.skillPackageSingleFileTooLarge",
                    detail_params={
                        "fileName": rel_str,
                        "sizeMB": format_size_mb(declared),
                        "limitMB": format_size_mb(_SKILL_ZIP_MAX_SINGLE_FILE_BYTES),
                    },
                )
            if total_uncompressed + max(declared, 0) > _SKILL_ZIP_MAX_TOTAL_UNCOMPRESSED_BYTES:
                raise SkillRpcError(
                    ERROR_SKILL_FILE_TOO_LARGE,
                    f"ZIP 解包总大小超过限制（{_SKILL_ZIP_MAX_TOTAL_UNCOMPRESSED_BYTES} 字节）",
                    detail_key="skills.errors.skillPackageUncompressedTooLarge",
                    detail_params={
                        "limitMB": format_size_mb(_SKILL_ZIP_MAX_TOTAL_UNCOMPRESSED_BYTES),
                    },
                )
            # 越界校验已在上方完成，此处仅处理超长路径的落盘兜底
            _mkdir_long(dest_path.parent)
            with zf.open(info, "r") as src:
                data = src.read(_SKILL_ZIP_MAX_SINGLE_FILE_BYTES + 1)
            if len(data) > _SKILL_ZIP_MAX_SINGLE_FILE_BYTES:
                raise SkillRpcError(
                    ERROR_SKILL_FILE_TOO_LARGE,
                    f"ZIP 单文件超过限制（{_SKILL_ZIP_MAX_SINGLE_FILE_BYTES} 字节）",
                    detail_key="skills.errors.skillPackageSingleFileTooLargeStreaming",
                    detail_params={
                        "fileName": rel_str,
                        "limitMB": format_size_mb(_SKILL_ZIP_MAX_SINGLE_FILE_BYTES),
                    },
                )
            total_uncompressed += len(data)
            if total_uncompressed > _SKILL_ZIP_MAX_TOTAL_UNCOMPRESSED_BYTES:
                raise SkillRpcError(
                    ERROR_SKILL_FILE_TOO_LARGE,
                    f"ZIP 解包总大小超过限制（{_SKILL_ZIP_MAX_TOTAL_UNCOMPRESSED_BYTES} 字节）",
                    detail_key="skills.errors.skillPackageUncompressedTooLarge",
                    detail_params={
                        "limitMB": format_size_mb(_SKILL_ZIP_MAX_TOTAL_UNCOMPRESSED_BYTES),
                    },
                )
            _write_bytes_long(dest_path, data)

    @staticmethod
    def _safe_extract_zip_bytes_to_dir(data: bytes, dest_dir: Path) -> None:
        """将 ZIP 字节解压到 dest_dir（不落盘 staging zip，与 ClawHub extractall 语义一致）。"""
        dest_root = dest_dir.resolve()
        _mkdir_long(dest_root)
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            SkillManager._safe_extract_zip_members_into(zf, dest_root)

    @staticmethod
    def _safe_extract_zip_to_dir(zip_path: Path, dest_dir: Path) -> None:
        """将 ZIP 文件解压到 dest_dir，拒绝 Zip Slip（..、绝对路径、写出目标目录外）。"""
        dest_root = dest_dir.resolve()
        _mkdir_long(dest_root)
        with zipfile.ZipFile(zip_path, "r") as zf:
            SkillManager._safe_extract_zip_members_into(zf, dest_root)

    @staticmethod
    def _safe_extract_tar_to_dir(tar_path: Path, dest_dir: Path) -> None:
        """Extract TAR/TAR.GZ/TGZ safely into dest_dir."""
        dest_root = dest_dir.resolve()
        _mkdir_long(dest_root)
        with tarfile.open(tar_path, "r:*") as tf:
            for member in tf.getmembers():
                raw = (member.name or "").replace("\\", "/")
                if not raw or raw.startswith("/"):
                    continue
                if "\0" in raw:
                    raise RuntimeError("归档包含非法文件名")
                rel = PurePosixPath(raw.rstrip("/"))
                if not rel.parts:
                    continue
                if rel.is_absolute() or ".." in rel.parts:
                    raise RuntimeError("归档包含非法路径")
                if member.islnk() or member.issym():
                    raise RuntimeError("归档包含链接文件，已拒绝导入")
                dest_path = dest_root.joinpath(*rel.parts)
                try:
                    dest_path = dest_path.resolve()
                    dest_path.relative_to(dest_root)
                except ValueError as exc:
                    raise RuntimeError("归档路径越界") from exc
                if member.isdir():
                    _mkdir_long(dest_path)
                    continue
                extracted = tf.extractfile(member)
                if extracted is None:
                    continue
                _mkdir_long(dest_path.parent)
                with extracted:
                    _write_bytes_long(dest_path, extracted.read())

    @staticmethod
    def _detect_archive_format(body: bytes) -> str:
        if len(body) >= 4 and body.startswith(b"PK"):
            return "zip"
        try:
            with tarfile.open(fileobj=io.BytesIO(body), mode="r:*"):
                return "tar"
        except tarfile.TarError:
            pass
        return ""

    def _extract_archive_bytes_to_dir(self, body: bytes, dest_dir: Path) -> None:
        archive_format = self._detect_archive_format(body)
        logger.info(
            "[SkillManager] extract archive: format=%s bytes=%s dest_dir=%s",
            archive_format or "unknown",
            len(body),
            dest_dir,
        )
        if archive_format == "zip":
            archive_path = dest_dir / "artifact.zip"
            archive_path.write_bytes(body)
            self._safe_extract_zip_to_dir(archive_path, dest_dir)
            return
        if archive_format == "tar":
            archive_path = dest_dir / "artifact.tar"
            archive_path.write_bytes(body)
            self._safe_extract_tar_to_dir(archive_path, dest_dir)
            return
        raise RuntimeError("下载内容不是受支持的归档格式，目前仅支持 zip/tar/tar.gz/tgz")

    async def _download_remote_archive_and_verify(
        self,
        download_url: str,
        *,
        checksum_sha256: str = "",
        timeout: float | None = None,
    ) -> bytes:
        timeout = max(30.0, timeout or _IMPORT_LOCAL_REMOTE_TIMEOUT)
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            resp = await client.get(download_url)
            resp.raise_for_status()
            body = resp.content or b""

        if not body:
            raise RuntimeError("下载内容为空")

        expected = checksum_sha256.strip().lower()
        if expected:
            digest = hashlib.sha256(body).hexdigest().lower()
            if digest != expected:
                raise RuntimeError("下载文件校验失败（SHA256 不匹配）")

        archive_format = self._detect_archive_format(body)
        if archive_format == "zip":
            try:
                with zipfile.ZipFile(io.BytesIO(body), "r") as zf:
                    if zf.testzip() is not None:
                        raise RuntimeError("下载 ZIP 文件已损坏")
            except zipfile.BadZipFile as exc:
                raise RuntimeError("下载内容不是有效 ZIP 文件") from exc
            return body
        if archive_format == "tar":
            try:
                with tarfile.open(fileobj=io.BytesIO(body), mode="r:*"):
                    pass
            except tarfile.TarError as exc:
                raise RuntimeError("下载内容不是有效 TAR 归档") from exc
            return body
        raise RuntimeError("下载内容不是受支持的归档格式，目前仅支持 zip/tar/tar.gz/tgz")

    async def _download_zip_and_verify(
        self,
        download_url: str,
        *,
        checksum_sha256: str = "",
        timeout: float | None = None,
    ) -> bytes:
        downloader = HubPackageDownloader(
            allowed_download_hosts=tuple(
                self._get_team_skills_hub_allowed_download_hosts()
            ),
            timeout=max(30.0, timeout or _TEAM_SKILLS_HUB_MARKET_TIMEOUT),
        )
        return await downloader.download_bytes(
            HubArtifact(
                asset_id="skill-download",
                plugin_type="skill",
                version="unknown",
                download_url=download_url,
                checksum_sha256=checksum_sha256,
            )
        )

    @staticmethod
    def _get_github_token() -> str:
        return (os.getenv("GITHUB_TOKEN") or "").strip()

    @staticmethod
    def _skillnet_eval_llm_params() -> dict[str, str | None]:
        """与主对话一致的 API Key / Base URL / 模型名（config.yaml react 段）."""
        try:
            from jiuwenswarm.common.config import get_config
        except Exception:
            return {
                "api_key": (os.getenv("API_KEY") or "").strip() or None,
                "base_url": (os.getenv("API_BASE") or "").strip() or None,
                "model": (os.getenv("MODEL_NAME") or "gpt-4o").strip(),
            }

        cfg = get_config() or {}
        react = cfg.get("react") or {}
        mcc = react.get("model_client_config") or {}
        api_key = (mcc.get("api_key") or os.getenv("API_KEY") or "").strip()
        base_url = (mcc.get("api_base") or os.getenv("API_BASE") or "").strip()
        model = (react.get("model_name") or os.getenv("MODEL_NAME") or "gpt-4o").strip()
        if base_url.endswith("/chat/completions"):
            base_url = base_url.rsplit("/chat/completions", 1)[0]
        return {
            "api_key": api_key or None,
            "base_url": base_url or None,
            "model": model or "gpt-4o",
        }

    @staticmethod
    def _skillnet_evaluate_sync(skill_url: str) -> dict[str, Any]:
        """同步 evaluate，供 asyncio.to_thread 调用."""
        try:
            from skillnet_ai import SkillNetClient
            from skillnet_ai.client import SkillNetError
        except Exception:
            return {
                "ok": False,
                "detail": "未安装 skillnet-ai，请先安装依赖: pip install skillnet-ai",
                "detail_key": "skills.skillNet.errors.skillnetAiMissing",
            }

        llm = SkillManager._skillnet_eval_llm_params()
        if not llm.get("api_key"):
            return {
                "ok": False,
                "detail": "",
                "detail_key": "skills.skillNet.errors.evaluateNoApiKey",
            }

        kwargs: dict[str, Any] = {
            "api_key": llm["api_key"],
            "base_url": llm["base_url"],
            "github_token": SkillManager._get_github_token() or None,
        }
        try:
            with _skillnet_network_context():
                client = SkillNetClient(**kwargs)
                result = client.evaluate(target=skill_url, model=str(llm["model"]))
        except SkillNetError as exc:
            return {"ok": False, "detail": str(exc).strip() or "评估失败。"}
        except Exception as exc:
            logger.exception("SkillNet evaluate 异常")
            return {"ok": False, "detail": str(exc).strip() or "评估失败。"}

        if not isinstance(result, dict):
            return {"ok": True, "evaluation": result}
        return {"ok": True, "evaluation": result}

    @staticmethod
    def _skillnet_search_sync(search_kwargs: dict[str, Any]) -> list[Any]:
        """同步调用 skillnet-ai search，供 asyncio.to_thread 使用."""
        try:
            from skillnet_ai.searcher import SkillNetSearcher
        except Exception as exc:
            raise RuntimeError("未安装 skillnet-ai，请先安装依赖: pip install skillnet-ai") from exc

        with _skillnet_network_context():
            searcher = SkillNetSearcher()
            _configure_skillnet_requests_session(searcher.session)
            results = searcher.search(**search_kwargs)
        if results is None:
            return []
        if isinstance(results, list):
            return results
        return list(results)

    @staticmethod
    def _github_skillnet_install_error_context(skill_url: str) -> str:
        """下载失败时拉 GitHub Contents 与 rate_limit，把官方 message 等拼给前端."""
        try:
            from skillnet_ai.downloader import SkillDownloader
        except ImportError:
            return ""

        dl = SkillDownloader(api_token=SkillManager._get_github_token())
        _configure_skillnet_requests_session(dl.session)
        # Match SkillNet's owner/repo/tree-or-blob/ref/path layout for diagnostics.
        segments = skill_url.rstrip("/").split("/")
        if len(segments) < 7:
            return ""

        owner, repo, ref = segments[3], segments[4], segments[6]
        dir_path = "/".join(segments[7:])
        api = f"https://api.github.com/repos/{owner}/{repo}/contents/{dir_path}?ref={ref}"
        try:
            with _skillnet_network_context():
                r = dl.session.get(api, timeout=_SKILLNET_DOWNLOAD_TIMEOUT)
        except Exception as exc:
            logger.debug("SkillNet 安装错误上下文: GitHub Contents 请求失败: %s", exc)
            return ""

        parts: list[str] = []
        if r.status_code != 200:
            try:
                body = r.json()
                msg = body.get("message")
                if isinstance(msg, str) and msg.strip():
                    parts.append(msg.strip()[:800])
                else:
                    raw = (r.text or "").strip()[:500]
                    if raw:
                        parts.append(f"HTTP {r.status_code}: {raw}")
            except Exception as exc:
                logger.debug("SkillNet 安装错误上下文: 解析 GitHub 错误 JSON 失败: %s", exc)
                raw = (r.text or "").strip()[:500]
                if raw:
                    parts.append(f"HTTP {r.status_code}: {raw}")

            if r.status_code == 403 or any("rate limit" in p.lower() for p in parts):
                try:
                    with _skillnet_network_context():
                        rl = dl.session.get("https://api.github.com/rate_limit", timeout=12)
                    if rl.status_code == 200:
                        core = rl.json().get("resources", {}).get("core") or {}
                        rem, lim = core.get("remaining"), core.get("limit")
                        if rem is not None and lim is not None:
                            parts.append(
                                f"GitHub 核心 API 剩余 {rem}/{lim}，"
                                "可在配置页「第三方服务」填写 github_token（GITHUB_TOKEN）提高额度"
                            )
                except Exception as exc:
                    logger.debug(
                        "SkillNet 安装错误上下文: GitHub rate_limit 请求失败: %s",
                        exc,
                    )

        return " | ".join(parts) if parts else ""

    @staticmethod
    def _skillnet_download_sync(skill_url: str, target_dir: str, mirror_url: str | None = None) -> str:
        """同步调用 skillnet-ai download；失败时附带 GitHub API 返回说明（如前端的限流文案）。"""
        try:
            from skillnet_ai.downloader import SkillDownloader, GitHubAPIError
        except Exception as exc:
            raise RuntimeError("未安装 skillnet-ai，请先安装依赖: pip install skillnet-ai") from exc

        token = SkillManager._get_github_token()
        dl_kwargs: dict[str, Any] = {
            "api_token": token,
            "timeout": _SKILLNET_DOWNLOAD_TIMEOUT,
            "max_retries": _SKILLNET_MAX_RETRIES,
        }
        if mirror_url:
            dl_kwargs["mirror_url"] = mirror_url
        with _skillnet_network_context():
            downloader = SkillDownloader(**dl_kwargs)
            _configure_skillnet_requests_session(downloader.session)
            try:
                local_path = downloader.download(folder_url=skill_url, target_dir=target_dir)
            except GitHubAPIError as exc:
                raise _map_github_api_error(exc) from exc
            except Exception as exc:
                ctx = SkillManager._github_skillnet_install_error_context(skill_url)
                if ctx:
                    raise RuntimeError(f"{exc} | {ctx}") from exc
                raise
        if not local_path:
            # skillnet-ai 在多种情况下会无异常地返回 None：URL 无效、目录下列表为空、
            # 或 Contents API 成功但拉 raw 文件全部失败（超时/网络）等，库未区分原因。
            ctx = SkillManager._github_skillnet_install_error_context(skill_url)
            raise SkillNetEmptyDownloadError(github_context=ctx)
        return str(local_path)

    async def _git_clone(self, url: str, dest: Path) -> str | None:
        """浅克隆 git 仓库，返回 commit hash 或 None."""
        _mkdir_long(dest.parent)
        try:
            proc = await asyncio.create_subprocess_exec(
                "git",
                "clone",
                "--depth",
                "1",
                url,
                str(dest),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await proc.communicate()
            if proc.returncode != 0:
                logger.error("git clone 失败: %s", stderr.decode(errors="replace"))
                return None
            return await self._git_get_commit(dest)
        except Exception as exc:
            logger.error("git clone 异常: %s", exc)
            return None

    async def _git_pull(self, repo_path: Path) -> str | None:
        """拉取最新代码，返回 commit hash 或 None."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "git",
                "-C",
                str(repo_path),
                "pull",
                "--ff-only",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await proc.communicate()
            if proc.returncode != 0:
                logger.warning("git pull 失败: %s", stderr.decode(errors="replace"))
                return None
            return await self._git_get_commit(repo_path)
        except Exception as exc:
            logger.warning("git pull 异常: %s", exc)
            return None

    @staticmethod
    async def _git_get_commit(repo_path: Path) -> str | None:
        """获取当前 HEAD commit hash."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "git",
                "-C",
                str(repo_path),
                "rev-parse",
                "HEAD",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            if proc.returncode != 0:
                return None
            return stdout.decode().strip()
        except Exception:
            return None

    async def _sync_marketplace_repos(self) -> None:
        """同步所有已配置 marketplace 到本地目录（存在则 pull，不存在则 clone）."""
        marketplaces = [m for m in self._get_marketplaces() if bool(m.get("enabled", True))]
        if not marketplaces:
            return

        _mkdir_long(self._marketplace_dir)

        for marketplace in marketplaces:
            name = marketplace.get("name", "")
            url = marketplace.get("url", "")
            if not name or not url:
                continue
            try:
                repo_dir = _safe_child_path(self._marketplace_dir, name, "marketplace")
            except ValueError as exc:
                _log_rejected_name("skills.marketplace.sync", "marketplace", name, exc)
                continue
            try:
                if _exists_long(repo_dir):
                    await self._git_pull(repo_dir)
                else:
                    await self._git_clone(url, repo_dir)
            except Exception as exc:
                logger.warning(
                    "同步 marketplace 失败: name=%s url=%s error=%s",
                    name,
                    url,
                    exc,
                )

    # -----------------------------------------------------------------------
    # Plugin handlers (plugins.*)
    # -----------------------------------------------------------------------

    async def handle_plugins_list(self, params: dict) -> dict:
        """列出所有已安装插件（含启用/禁用状态）."""
        raw = self._get_installed_plugins()
        plugins = []
        for p in raw:
            p = self._normalize_plugin(p)
            name = p.get("name", "")
            marketplace = p.get("marketplace", "")
            spec = f"{name}@{marketplace}" if marketplace else name
            plugins.append({
                "plugin_name": name,
                "marketplace": marketplace,
                "spec": spec,
                "version": p.get("version", ""),
                "installed_at": p.get("installed_at", ""),
                "git_commit": p.get("commit", ""),
                "skills": p.get("skills", [name] if name else []),
                "enabled": p.get("enabled", True),
            })
        return {"plugins": plugins}

    async def handle_plugins_install(self, params: dict) -> dict:
        """安装插件，支持 marketplace spec 或本地路径/URL."""
        spec = params.get("spec", "")
        if not spec:
            return {"success": False, "detail": "缺少参数: spec"}

        # 检测本地路径或 URL
        is_local = spec.startswith("/") or spec.startswith("./") or spec.startswith("../") or spec.startswith("~")
        is_url = spec.startswith("http://") or spec.startswith("https://")

        if is_local or is_url:
            # 使用 import_local 流程，然后注册为 plugin
            result = await self.handle_skills_import_local({"path": spec, "force": params.get("force", False)})
            if result.get("success"):
                # 从返回结果中提取 plugin name 并设为 enabled
                skill_name = result.get("skill", {}).get("name", "") if isinstance(result.get("skill"), dict) else ""
                if not skill_name:
                    # fallback: 从路径提取名称
                    skill_name = os.path.basename(spec.rstrip("/").rstrip(".git"))
                # 确保在 installed_plugins 中有记录
                existing = [p for p in self._get_installed_plugins() if p.get("name") == skill_name]
                if not existing:
                    self._add_installed_plugin({
                        "name": skill_name,
                        "marketplace": "",
                        "version": "",
                        "commit": "",
                        "source": "local",
                        "installed_at": datetime.now(timezone.utc).isoformat(),
                        "skills": [skill_name],
                    })
                self._set_plugin_enabled(skill_name, True)
            return result

        # marketplace install
        result = await self.handle_skills_install(params)
        if result.get("success"):
            plugin_name = spec.rsplit("@", 1)[0] if "@" in spec else spec
            self._set_plugin_enabled(plugin_name, True)
        return result

    async def handle_plugins_uninstall(self, params: dict) -> dict:
        """卸载插件，复用 skills.uninstall 逻辑."""
        name = params.get("name", "")
        if name:
            try:
                safe_name = _safe_path_name(name, "plugin")
                disabled_dir = self._skills_dir / "_disabled_plugins" / safe_name
                if _exists_long(disabled_dir):
                    _safe_rmtree(disabled_dir)
            except ValueError:
                pass
        return await self.handle_skills_uninstall(params)

    async def handle_plugins_enable(self, params: dict) -> dict:
        """启用插件."""
        name = params.get("name", "")
        if not name:
            return {"success": False, "detail": "缺少参数: name"}
        ok = self._set_plugin_enabled(name, True)
        if not ok:
            return {"success": False, "detail": f"未找到插件: {name}"}
        return {"success": True, "detail": f"插件 {name} 已启用，请执行 /reload-plugins 使其生效"}

    async def handle_plugins_disable(self, params: dict) -> dict:
        """禁用插件."""
        name = params.get("name", "")
        if not name:
            return {"success": False, "detail": "缺少参数: name"}
        ok = self._set_plugin_enabled(name, False)
        if not ok:
            return {"success": False, "detail": f"未找到插件: {name}"}
        return {"success": True, "detail": f"插件 {name} 已禁用，请执行 /reload-plugins 使其生效"}

    async def handle_plugins_reload(self, params: dict) -> dict:
        """重载插件：根据 enabled 状态物理移动技能目录，然后统计摘要."""
        # 规范化所有插件记录并在锁内快照，避免与工作线程状态写竞争
        with _get_local_state_lock(self._state_file):
            for p in self._get_installed_plugins():
                self._normalize_plugin(p)
            self._save_state()
            all_plugins = [dict(p) for p in self._get_installed_plugins()]

        # 根据 enabled 状态物理移动技能目录
        disabled_cache = self._skills_dir / "_disabled_plugins"

        for p in all_plugins:
            name = p.get("name", "")
            if not name:
                continue
            skill_dir = self._skills_dir / name
            cached_dir = disabled_cache / name

            if p.get("enabled", True):
                # 启用状态：从 disabled 缓存恢复
                if _exists_long(cached_dir) and not _exists_long(skill_dir):
                    _mkdir_long(disabled_cache)
                    shutil.move(str(cached_dir), str(skill_dir))
            else:
                # 禁用状态：移动到 disabled 缓存
                if _exists_long(skill_dir):
                    _mkdir_long(disabled_cache)
                    if _exists_long(cached_dir):
                        _safe_rmtree(cached_dir)
                    shutil.move(str(skill_dir), str(cached_dir))

        # 统计
        enabled_plugins = [p for p in all_plugins if p.get("enabled", True)]
        disabled_plugins = [p for p in all_plugins if not p.get("enabled", True)]

        total_skills = 0
        for p in enabled_plugins:
            skills = p.get("skills", [])
            if not skills and p.get("name"):
                skills = [p["name"]]
            total_skills += len(skills)

        return {
            "success": True,
            "plugins_count": len(enabled_plugins),
            "disabled_count": len(disabled_plugins),
            "skills_count": total_skills,
            "detail": f"Reloaded: {len(enabled_plugins)} plugins · {total_skills} skills"
            + (f" ({len(disabled_plugins)} disabled)" if disabled_plugins else ""),
        }

    # -----------------------------------------------------------------------
    # 状态持久化
    # -----------------------------------------------------------------------

    def _load_state(self) -> dict[str, Any]:
        """加载 skills_state.json，失败时返回默认空状态."""
        try:
            if self._state_file.exists():
                state = json.loads(self._state_file.read_text(encoding="utf-8"))
                plugins_before = state.get("installed_plugins")
                had_plugin_version = isinstance(plugins_before, list) and any(
                    isinstance(p, dict)
                    and "version" in p
                    and str(p.get("source_type") or "").strip()
                    not in {"prebuilt", "user", "builtin"}
                    for p in plugins_before
                )
                self._normalize_state(state)
                if had_plugin_version:
                    # 立即落盘，避免旧 version 字段残留
                    try:
                        self._state_file.parent.mkdir(parents=True, exist_ok=True)
                        self._state_file.write_text(
                            json.dumps(state, ensure_ascii=False, indent=2),
                            encoding="utf-8",
                        )
                    except Exception:
                        logger.warning("迁移移除 installed_plugins.version 后写回失败")
                return state
        except Exception:
            logger.warning("加载 skills_state.json 失败，使用默认空状态")
        default_state = {"marketplaces": [], "installed_plugins": [], "local_skills": []}
        self._normalize_state(default_state)
        return default_state

    def _save_state(self) -> None:
        """持久化状态到 skills_state.json（唯一临时名 + ``os.replace`` 原子写）.

        直接 ``write_text`` 会留下半写状态且并发写互相截断；原子替换保证
        任一时刻磁盘上是完整版本。临时名带随机后缀避免并发写碰撞，失败时
        清理残留。
        """
        if not getattr(self, "_persist_skills_state", True):
            return
        tmp: Path | None = None
        try:
            with _get_local_state_lock(self._state_file):
                self._state_file.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._state_file.with_name(
                    f".{self._state_file.name}.{uuid.uuid4().hex[:8]}.tmp"
                )
                tmp.write_text(
                    json.dumps(self._state, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                os.replace(tmp, self._state_file)
                tmp = None
        except Exception:
            logger.error("保存 skills_state.json 失败")
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    def _get_marketplaces(self) -> list[dict]:
        with _get_local_state_lock(self._state_file):
            marketplaces = self._state.get("marketplaces", [])
            normalized = self.normalize_marketplaces(marketplaces)
            # 仅当结构发生变化时写回，避免每次读取都触盘。
            if normalized != marketplaces:
                self._state["marketplaces"] = normalized
                self._save_state()
            return normalized

    def _add_marketplace(self, marketplace: dict) -> None:
        with _get_local_state_lock(self._state_file):
            self._state.setdefault("marketplaces", []).append(marketplace)
            self._state["marketplaces"] = self.normalize_marketplaces(self._state.get("marketplaces", []))
            self._save_state()

    def _remove_marketplace(self, name: str) -> bool:
        with _get_local_state_lock(self._state_file):
            marketplaces = self._state.get("marketplaces", [])
            kept = [m for m in marketplaces if m.get("name") != name]
            if len(kept) == len(marketplaces):
                return False
            self._state["marketplaces"] = self.normalize_marketplaces(kept)
            self._save_state()
            return True

    def _set_marketplace_enabled(self, name: str, enabled: bool) -> bool:
        with _get_local_state_lock(self._state_file):
            marketplaces = self.normalize_marketplaces(self._state.get("marketplaces", []))
            updated = False
            for marketplace in marketplaces:
                if marketplace.get("name") == name:
                    marketplace["enabled"] = bool(enabled)
                    updated = True
                    break
            if updated:
                self._state["marketplaces"] = marketplaces
                self._save_state()
            return updated

    def _set_marketplace_last_updated(self, name: str) -> bool:
        with _get_local_state_lock(self._state_file):
            marketplaces = self.normalize_marketplaces(self._state.get("marketplaces", []))
            updated = False
            for marketplace in marketplaces:
                if marketplace.get("name") == name:
                    marketplace["last_updated"] = datetime.now(timezone.utc).isoformat()
                    updated = True
                    break
            if updated:
                self._state["marketplaces"] = marketplaces
                self._save_state()
            return updated

    @staticmethod
    def normalize_marketplaces(raw_marketplaces: Any) -> list[dict]:
        normalized: list[dict] = []
        if not isinstance(raw_marketplaces, list):
            return normalized
        for item in raw_marketplaces:
            if not isinstance(item, dict):
                continue
            name = item.get("name", "")
            url = item.get("url", "")
            if not name or not url:
                continue
            normalized.append(
                {
                    **item,
                    "name": name,
                    "url": url,
                    "enabled": bool(item.get("enabled", True)),
                }
            )
        return normalized

    def _normalize_state(self, state: dict[str, Any]) -> None:
        state.setdefault("marketplaces", [])
        state.setdefault("installed_plugins", [])
        state.setdefault("local_skills", [])
        state.setdefault("skill_configs", {})
        state["marketplaces"] = self.normalize_marketplaces(state.get("marketplaces"))
        # 产品版本迁出到 .archive/versions/index.json，迁移时删除旧字段
        plugins = state.get("installed_plugins")
        if isinstance(plugins, list):
            migrated = False
            for p in plugins:
                if (
                    isinstance(p, dict)
                    and "version" in p
                    and str(p.get("source_type") or "").strip()
                    not in {"prebuilt", "user", "builtin"}
                ):
                    p.pop("version", None)
                    migrated = True
            if migrated:
                state["installed_plugins"] = plugins
        state["local_skills"] = normalize_local_skills(
            state.get("local_skills"),
            self._collect_existing_local_skill_names(),
        )
        state["skill_configs"] = normalize_skill_configs(state.get("skill_configs"))

    def _get_installed_plugins(self) -> list[dict]:
        return self._state.get("installed_plugins", [])

    # MCP-bundled skills live under <workspace>/mcp/skills/<name>/<skill>/,
    # physically isolated from user skills. The list is derived from
    # state.json's connected records (see state_store.connected_mcp_skill_dirs)
    # — an MCP's skills surface only while it is connected. This feeds the
    # per-session agent skill scan (adapter._skill_scan_dirs), not skills.list.

    @staticmethod
    def _mcp_skills_dirs() -> list[dict[str, str]]:
        """MCP skills dirs for per-session agent runs, from connected records.

        Returns ``[{"name", "dir"}]`` for each connected MCP whose
        ``mcp/skills/<name>/`` dir exists on disk.
        """
        try:
            from jiuwenswarm.server.runtime.mcp.state_store import (
                connected_mcp_skill_dirs,
            )
            return connected_mcp_skill_dirs()
        except Exception:  # noqa: BLE001
            return []

    # -----------------------------------------------------------------------
    # 供 AgentServer 内部其它组件复用的轻量公开查询接口
    # -----------------------------------------------------------------------

    def get_installed_plugins(self) -> list[dict]:
        """返回已安装插件记录的拷贝。"""
        return list(self._get_installed_plugins())

    def get_local_skills(self) -> list[dict]:
        """返回本地技能安装记录的拷贝。"""
        return list(self._state.get("local_skills", []))

    @staticmethod
    def _resolve_skill_name(child: Path, md: Path, meta: dict) -> str:
        """Canonical skill name for a folder: parsed name, or folder name as fallback.

        ``_parse_skill_md`` degrades ``name`` to the markdown file stem (e.g.
        "SKILL") when there is no frontmatter; in that case the folder name is the
        authoritative name used at runtime. Keep this consistent everywhere that
        derives a skill name from disk.
        """
        parsed_name = str(meta.get("name") or "").strip()
        if parsed_name in ("", md.stem):
            return child.name
        return parsed_name

    def _collect_existing_local_skill_names(self) -> set[str]:
        """磁盘上仍存在的本地技能名集合（以目录名为准，与列表 / ClawHub 登记一致）。"""
        names: set[str] = set()
        if not _exists_long(self._skills_dir):
            return names

        for child in self._skills_dir.iterdir():
            if not _is_dir_long(child) or child.name.startswith("_"):
                continue
            md = self._try_find_skill_file(child)
            if md is None:
                # 容器型技能包无根 SKILL.md，仍按目录名计入，避免误删登记
                if is_container_skillpack(child):
                    names.add(child.name)
                continue
            meta = self._read_skill_metadata(md)
            if not isinstance(meta, dict):
                continue
            names.add(child.name)
        return names

    @_state_transactional
    def _register_unmanaged_local_skills(self) -> None:
        """Auto-register skills that exist on disk but were never recorded.

        A skill folder manually copied into the skills dir (or otherwise present
        without going through any install flow) has no entry in installed_plugins
        nor local_skills. Such skills run fine but are treated as ``source=project``
        by the UI and are excluded from the registry, so they can't be shown in
        "我的技能", uninstalled, or disabled the same way imported skills are.

        Here we give each of them a local_skills record (identical shape to the
        one ``import_local`` writes), making them fully equivalent to skills
        imported via the UI. Built-in skills (folders that also exist under the
        package builtin dir) are deliberately excluded so their source/behavior
        is preserved.

        登记名使用目录名（与 skills.list / ClawHub slug 一致），避免多个目录
        共用同一 frontmatter name 时互相覆盖或误删登记。
        """
        if not _exists_long(self._skills_dir):
            return

        registered = get_registered_skill_names(self._state)
        builtin_dir = get_builtin_skills_dir()
        builtin_exists = _exists_long(builtin_dir)
        changed = False

        for child in self._skills_dir.iterdir():
            if not _is_dir_long(child) or child.name.startswith("_"):
                continue
            md = self._try_find_skill_file(child)
            if md is None:
                continue
            meta = self._read_skill_metadata(md)
            if not isinstance(meta, dict):
                continue
            name = child.name
            if not name or name in registered:
                continue
            # 排除内置技能（用户目录下与 builtin 目录同名的文件夹），避免改变其来源/行为。
            if builtin_exists and _is_dir_long(builtin_dir / child.name):
                continue
            origin = f"local:{child.name}" if is_enterprise() else "local"
            self._add_local_skill({"name": name, "origin": origin, "source": "local"})
            registered.add(name)
            changed = True

        if changed:
            self._refresh_agent_data_indexes()

    def _apply_enabled_config(
        self,
        payload: dict[str, Any],
        skill_name: str,
        *,
        default_enabled: bool | None = None,
    ) -> None:
        enabled = (
            default_enabled
            if default_enabled is not None and not skill_name
            else self.get_skill_enabled(skill_name)
        )
        payload["enabled"] = enabled
        payload["config"] = {"enabled": enabled}

    def _skillpack_definition_status(
        self,
        skill_dir: Path,
        *,
        expected_name: str | None = None,
    ) -> tuple[SkillPackDefinition, SkillPackStatus]:
        definition = load_skillpack(skill_dir, expected_name=expected_name)
        status = compute_skillpack_status(
            definition,
            skills_dir=self._skills_dir,
            enabled_for=self.get_skill_enabled,
        )
        return definition, status

    def _apply_skillpack_projection(
        self,
        payload: dict[str, Any],
        skill_dir: Path,
        *,
        include_members: bool,
        expected_name: str | None = None,
    ) -> None:
        definition, status = self._skillpack_definition_status(
            skill_dir,
            expected_name=expected_name,
        )
        payload.update(
            project_skillpack(
                definition,
                status,
                include_members=include_members,
            )
        )

    def _ensure_skillpack_operation_supported(
        self,
        skill_name: str,
        operation: str,
    ) -> None:
        skill_dir = self._resolve_local_skill_dir(skill_name)
        if is_skillpack(skill_dir):
            raise SkillRpcError(
                ERROR_SKILL_OPERATION_UNSUPPORTED,
                f"SkillPack 暂不支持 {operation}: {skill_name}",
            )

    def _skillpack_impacts(self, skillpack_names: list[str]) -> list[dict[str, Any]]:
        impacts: list[dict[str, Any]] = []
        for skillpack_name in skillpack_names:
            skillpack_dir = self._resolve_local_skill_dir(skillpack_name)
            if skillpack_dir is None:
                continue
            try:
                _, status = self._skillpack_definition_status(
                    skillpack_dir,
                    expected_name=skillpack_name,
                )
            except SkillPackValidationError:
                impacts.append(
                    {
                        "name": skillpack_name,
                        "blocked_members": [
                            {"name": skillpack_name, "reason": "invalid"}
                        ],
                    }
                )
                continue
            impacts.append(
                {
                    "name": skillpack_name,
                    "blocked_members": [dict(item) for item in status.blocked_members],
                }
            )
        return impacts

    def get_skill_enabled(self, skill_name: str) -> bool:
        return get_skill_enabled(self._state, skill_name)

    def set_skill_enabled(self, skill_name: str, enabled: bool) -> None:
        with _get_local_state_lock(self._state_file):
            set_skill_enabled(self._state, skill_name, enabled)
            self._save_state()

    def remove_skill_config(self, skill_name: str) -> None:
        with _get_local_state_lock(self._state_file):
            if remove_skill_config(self._state, skill_name):
                self._save_state()

    def reload_state(self) -> None:
        """重新从 skills_state.json 加载状态。

        SkillManager 在 __init__ 时加载一次 _state，之后内存缓存。外部流程
        （如 MCP 连接器经独立 SkillManager 实例写 skill_configs）落盘后，本实例
        的 _state 仍是旧值——list_disabled_skills 看不到新 disabled 的 skill。
        refresh_skill_rails 调用本方法先重载再算 disabled_skills，确保磁盘最新值
        生效。
        """
        with _get_local_state_lock(self._state_file):
            self._state = self._load_state()

    def skillpack_inventory_snapshot(self, *, lock_timeout: float = 0) -> dict[str, Any]:
        """Return current typed inventory for confirmed SkillPack routing."""
        from jiuwenswarm.server.runtime.skill.skillpack_inventory import skillpack_inventory_snapshot

        with inventory_mutex(self._skills_dir).acquire(timeout=lock_timeout):
            return skillpack_inventory_snapshot(self._skills_dir, self._skillpack_live_enabled)

    def list_disabled_skills(self) -> list[str]:
        disabled = set(list_disabled_skills(self._state))
        disabled.update(
            unavailable_skillpacks(
                self._skills_dir,
                enabled_for=self.get_skill_enabled,
            )
        )
        return sorted(disabled)

    def list_execution_disabled_skills(self) -> list[str]:
        disabled = set(list_execution_disabled_skills(self._state))
        disabled.update(
            unavailable_skillpacks(
                self._skills_dir,
                enabled_for=self.get_skill_enabled,
            )
        )
        return sorted(disabled)

    def get_skill_meta(self, skill_name: str) -> dict[str, Any] | None:
        """返回本地 skill 的解析元数据，附带目录与 skill 文件路径。"""
        skill_dir = self._resolve_local_skill_dir(skill_name)
        if skill_dir is None:
            return None
        skill_file = self._try_find_skill_file(skill_dir)
        if skill_file is None:
            return None
        meta = self._parse_skill_md(skill_file)
        if meta is None:
            return None
        meta["skill_dir"] = str(skill_dir)
        meta["skill_file"] = str(skill_file)
        return meta

    def is_builtin_skill(self, skill_name: str) -> bool:
        """判断当前运行目录中的 skill 是否为真正的内置技能。"""
        if not skill_name:
            return False
        try:
            dest = _safe_child_path(self._skills_dir, skill_name, "skill")
        except ValueError:
            return False
        builtin_dir = get_builtin_skills_dir()
        if not _exists_long(builtin_dir):
            return False
        try:
            builtin_skill_path = _safe_child_path(builtin_dir, skill_name, "skill")
        except ValueError:
            return False
        if not _is_dir_long(builtin_skill_path):
            return False
        return _is_dir_long(dest) and dest.resolve() == builtin_skill_path.resolve()

    def _add_installed_plugin(self, plugin: dict) -> None:
        with _get_local_state_lock(self._state_file):
            plugins = self._state.setdefault("installed_plugins", [])
            plugin = self._normalize_plugin(plugin)
            key = self._record_identity_key(plugin)
            for i, p in enumerate(plugins):
                if self._record_identity_key(p) == key:
                    plugins[i] = plugin
                    self._save_state()
                    return
            plugins.append(plugin)
            self._save_state()

    def _remove_installed_plugin(self, name: str, origin: str | None = None) -> None:
        with _get_local_state_lock(self._state_file):
            plugins = self._state.get("installed_plugins", [])
            if origin is not None:
                self._state["installed_plugins"] = [
                    p for p in plugins
                    if not self._record_matches(p, name=name, origin=origin)
                ]
            else:
                self._state["installed_plugins"] = [p for p in plugins if p.get("name") != name]
            self._save_state()

    def _set_plugin_enabled(self, name: str, enabled: bool, origin: str | None = None) -> bool:
        """设置插件的启用/禁用状态。传入 origin 时按来源精确匹配。"""
        with _get_local_state_lock(self._state_file):
            plugins = self._state.get("installed_plugins", [])
            updated = False
            for p in plugins:
                if origin is not None:
                    rec_origin = str(p.get("origin") or "").strip()
                    if rec_origin and rec_origin == origin and p.get("name") == name:
                        p["enabled"] = bool(enabled)
                        updated = True
                        break
                elif p.get("name") == name:
                    p["enabled"] = bool(enabled)
                    updated = True
                    break
            if not updated:
                return False
            self._save_state()
            return True

    @staticmethod
    def _normalize_plugin(p: dict) -> dict:
        """规范化插件记录。企业安装账本保留 version；市场插件版本在 archive 里。"""
        p.setdefault("enabled", True)
        if str(p.get("source_type") or "").strip() not in {"prebuilt", "user", "builtin"}:
            p.pop("version", None)
        return p

    def _add_local_skill(self, skill: dict) -> None:
        with _get_local_state_lock(self._state_file):
            local = self._state.setdefault("local_skills", [])
            key = self._record_identity_key(skill)
            for i, s in enumerate(local):
                if self._record_identity_key(s) == key:
                    local[i] = skill
                    self._save_state()
                    return
            local.append(skill)
            self._save_state()

    def _remove_local_skill(self, name: str, origin: str | None = None) -> None:
        with _get_local_state_lock(self._state_file):
            local = self._state.get("local_skills", [])
            if origin is not None:
                self._state["local_skills"] = [
                    s for s in local
                    if not self._record_matches(s, name=name, origin=origin)
                ]
            else:
                self._state["local_skills"] = [s for s in local if s.get("name") != name]
            self._save_state()

    # -----------------------------------------------------------------------
    # ClawHub 相关方法
    # -----------------------------------------------------------------------

    def _get_clawhub_token(self) -> str:
        """获取 ClawHub CLI token."""
        return (self._state.get("clawhub", {}).get("token") or "").strip()

    def _set_clawhub_token(self, token: str) -> None:
        """设置 ClawHub CLI token（掩码处理）。"""
        with _get_local_state_lock(self._state_file):
            self._state.setdefault("clawhub", {})["token"] = token.strip() if token.strip() else ""
            self._save_state()

    @staticmethod
    def _mask_clawhub_token(token: str) -> str:
        """掩码处理 ClawHub token。"""
        if not token:
            return ""
        if len(token) <= 8:
            return "*" * len(token)
        return token[:4] + "*" * (len(token) - 8) + token[-4:]

    # -----------------------------------------------------------------------
    # 技能同步（Server / Client 分离部署，POST /skill-sync/*）
    # -----------------------------------------------------------------------

    def _scan_sync_local_skills(self) -> list[dict[str, Any]]:
        """扫描参与同步的用户技能目录技能（不含 MCP 捆绑，决策 8/9）."""
        results: list[dict] = []
        if not _exists_long(self._skills_dir):
            return results
        for child in self._skills_dir.iterdir():
            if not _is_dir_long(child) or child.name.startswith("_"):
                continue
            meta = self._scan_one_skill_dir(child)
            if meta is not None:
                results.append(meta)
        return results

    @staticmethod
    def _sync_frontmatter_name_mismatches(skill_dir: Path) -> bool:
        """目录名与 SKILL.md frontmatter name 是否不一致（apply 拒绝回推的同一口径）.

        扫描身份以目录名为准（``_scan_one_skill_dir``），而 apply 预检要求
        目录名 == frontmatter name——两者不一致的技能（如 skill-creator-normal
        目录写 name: skill-creator）能 diff / package 拉下来，却永远推不回
        （400）。diff 以本标记告知 client SDK 跳过推送。frontmatter 缺
        name 时按 ``_resolve_skill_name`` 口径回退目录名，不视为不一致。
        """
        md = SkillManager._try_find_skill_file(skill_dir)
        if md is None:
            return False
        meta = SkillManager._parse_skill_md(md)
        if meta is None:
            return False
        parsed = str(meta.get("name") or "").strip()
        if not parsed or parsed == md.stem:
            return False
        return parsed != skill_dir.name

    @staticmethod
    def _build_skill_digest(meta: dict[str, Any], skill_dir: Path) -> dict[str, Any]:
        """由扫描 meta 组装 SkillDigest（version 口径见决策 5：仅 .archive，缺失为 ""）."""
        # get_current_version 索引损坏时抛错——同步对比需要稳定口径，按缺失处理
        try:
            version = get_current_version(skill_dir) or ""
        except SkillArchiveError:
            version = ""
        try:
            checksum = compute_content_checksum(skill_dir)
        except OSError:
            checksum = ""
        try:
            updated_at = datetime.fromtimestamp(
                skill_dir.stat().st_mtime, tz=timezone.utc
            ).isoformat()
        except OSError:
            updated_at = ""
        return {
            "name": str(meta.get("name") or skill_dir.name),
            "category": normalize_sync_category(str(meta.get("source") or "")),
            "source": str(meta.get("source") or ""),
            "skill_type": str(meta.get("skill_type") or SKILL_TYPE_SKILL),
            "version": version,
            "content_checksum": checksum,
            "description": str(meta.get("description") or ""),
            "updated_at": updated_at,
            "builtin": bool(meta.get("is_builtin") or meta.get("is_builtin_source")),
            "name_mismatch": SkillManager._sync_frontmatter_name_mismatches(skill_dir),
        }

    @staticmethod
    def _resolve_sync_package_root(
        meta: dict[str, Any], skill_dir: Path, version: str
    ) -> Path:
        """解析打包根：缺省取 workspace 当前内容，指定版本取 .archive 副本."""
        target = str(version or "").strip()
        if not target:
            return skill_dir
        current = meta.get("version")
        if isinstance(current, str) and current == target:
            return skill_dir
        # resolve_version_content_root 缺失/损坏统一抛 SKILL_VERSION_NOT_FOUND
        return resolve_version_content_root(skill_dir, target)

    def _write_sync_skill_zip(
        self,
        zf: zipfile.ZipFile,
        *,
        name: str,
        root: Path,
        include_archive: bool,
        state: dict[str, int],
    ) -> None:
        """把单个技能目录写入同步 zip（排除派生产物与符号链接，路径经 ``name`` 前缀）."""
        base = _safe_path_name(name, "skill")
        for abs_path in self._iter_sync_package_files(root, include_archive=include_archive):
            rel = abs_path.relative_to(root)
            arcname = "/".join((base, *rel.parts))
            if "\\" in arcname or arcname.startswith("/"):
                raise SkillRpcError(ERROR_SKILL_UNSAFE_PATH, f"打包路径非法: {arcname}")
            if len(PurePosixPath(arcname).parts) > _SKILL_ZIP_MAX_PATH_DEPTH + 1:
                raise SkillRpcError(ERROR_SKILL_UNSAFE_PATH, f"打包路径过深: {arcname}")
            info = zipfile.ZipInfo(arcname)
            info.compress_type = zipfile.ZIP_DEFLATED
            mode = abs_path.stat().st_mode
            info.external_attr = (stat.S_IFREG | (0o755 if mode & 0o111 else 0o644)) << 16
            with abs_path.open("rb") as src, zf.open(info, "w") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
            state["file_count"] += 1
            state["total_bytes"] += abs_path.stat().st_size

    @staticmethod
    def _iter_sync_package_files(
        root: Path, *, include_archive: bool
    ) -> list[Path]:
        """遍历参与打包的文件：排除 ``__pycache__``/``*.pyc``/符号链接，非 regular file 拒绝."""
        files: list[Path] = []
        for current_root, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames.sort()
            keep: list[str] = []
            for dirname in dirnames:
                path = Path(current_root) / dirname
                if path.is_symlink():
                    continue
                if dirname in _SYNC_PACKAGE_EXCLUDED_DIRNAMES:
                    continue
                if dirname == ARCHIVE_DIRNAME and not include_archive:
                    continue
                keep.append(dirname)
            dirnames[:] = keep
            for filename in sorted(filenames):
                path = Path(current_root) / filename
                if path.is_symlink():
                    continue
                # 大小写不敏感与 compute_content_checksum 的 suffix.lower()
                # 口径一致（决策 6）：X.PYC 两端都排除，只是多传字节也会
                # 造成打包/校验排除面漂移。
                if filename.lower().endswith(
                    tuple(_SYNC_PACKAGE_EXCLUDED_FILE_SUFFIXES)
                ):
                    continue
                if not stat.S_ISREG(path.lstat().st_mode):
                    raise SkillRpcError(
                        ERROR_SKILL_UNSAFE_PATH,
                        f"打包路径不是常规文件: {path}",
                    )
                files.append(path)
        files.sort(key=lambda p: p.relative_to(root).as_posix())
        return files

    def _precheck_sync_apply_package(
        self, extract_root: Path, *, overwrite: bool
    ) -> list[dict[str, Any]]:
        """apply 阶段 1：根结构 + 逐技能包校验 + 名称一致 + 冲突/builtin 预检."""
        first_level = sorted(
            (p for p in extract_root.iterdir() if p.name != "."),
            key=lambda p: p.name,
        )
        if not first_level:
            raise SkillRpcError(ERROR_SKILL_SYNC_EMPTY_PACKAGE, "包内无有效技能目录")
        for entry in first_level:
            if not entry.is_dir():
                raise SkillRpcError(
                    ERROR_SKILL_SYNC_INVALID_PAYLOAD,
                    f"根级不允许文件条目: {entry.name}",
                )
            if entry.name == ARCHIVE_DIRNAME:
                raise SkillRpcError(
                    ERROR_SKILL_RESERVED_PATH,
                    "Skill 包不得包含根级 .archive/",
                )

        entries: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        for entry in first_level:
            # 目录名必须是合法技能名（与 _install_imported_skill_dir 的落盘名一致）
            try:
                safe_name = _safe_path_name(entry.name, "skill")
            except ValueError as exc:
                raise SkillRpcError(
                    ERROR_SKILL_SYNC_INVALID_PAYLOAD,
                    f"非法技能目录名: {entry.name}",
                ) from exc
            # 关键约束：目录名与 frontmatter name 必须一致（设计 5.4），
            # 不能沿用单包导入由 _locate_skill_dir 自动定位的宽松行为。
            meta = self._assert_skill_package_safe(entry)
            frontmatter_name = str(meta.get("name") or "").strip()
            if frontmatter_name != safe_name:
                raise SkillRpcError(
                    ERROR_SKILL_SYNC_INVALID_PAYLOAD,
                    f"技能目录名 {safe_name} 与 SKILL.md name {frontmatter_name} 不一致",
                )
            if safe_name in seen_names:
                raise SkillRpcError(
                    ERROR_SKILL_SYNC_INVALID_PAYLOAD,
                    f"包内重复技能: {safe_name}",
                )
            seen_names.add(safe_name)
            conflict = builtin_catalog_name_conflict(self._skills_dir, safe_name)
            if conflict:
                raise SkillRpcError(
                    ERROR_SKILL_IS_BUILTIN,
                    conflict,
                    detail_key="skills.errors.builtinCapability",
                    detail_params={"name": safe_name},
                )
            dest = _safe_child_path(self._skills_dir, safe_name, "skill")
            # builtin 判定用 is_builtin_source（builtin 目录存在同名技能），
            # 不用 _is_builtin_skill：自动登记会把用户目录副本补进
            # local_skills，使后者恒为 False（见 _register_unmanaged_local_skills）。
            builtin_source = False
            builtin_dir = get_builtin_skills_dir()
            if _exists_long(builtin_dir):
                builtin_source = _is_dir_long(builtin_dir / safe_name)
            entries.append(
                {
                    "name": safe_name,
                    "src": entry,
                    "dest": dest,
                    "existing": _exists_long(dest),
                    "builtin": bool(builtin_source),
                }
            )
        for item in entries:
            if item["existing"] and not overwrite:
                raise SkillRpcError(
                    ERROR_SKILL_ALREADY_EXISTS,
                    f"skill {item['name']} 已存在，需确认覆盖",
                )
            if item["builtin"]:
                raise SkillRpcError(
                    ERROR_SKILL_BUILTIN_READ_ONLY,
                    f"内置 Skill 不可覆盖: {item['name']}",
                )
        return entries

    def _precheck_sync_apply_one(
        self, item: dict[str, Any], *, overwrite: bool
    ) -> str | None:
        """best_effort 模式单条预检：返回跳过原因 code，通过返回 None."""
        try:
            meta = self._assert_skill_package_safe(item["src"])
        except SkillRpcError as exc:
            return exc.code
        frontmatter_name = str(meta.get("name") or "").strip()
        if frontmatter_name != item["name"]:
            return ERROR_SKILL_SYNC_INVALID_PAYLOAD
        if builtin_catalog_name_conflict(self._skills_dir, frontmatter_name):
            return ERROR_SKILL_IS_BUILTIN
        if item["builtin"]:
            return ERROR_SKILL_BUILTIN_READ_ONLY
        if item["existing"] and not overwrite:
            return ERROR_SKILL_ALREADY_EXISTS
        return None

    async def handle_skill_sync_diff(self, params: dict) -> dict:
        """POST /skill-sync/diff：client 上报清单，server 对比输出分类 diff."""
        params = params or {}
        client_id = str(params.get("client_id") or "").strip()
        # checksum 算法版本对齐：client 上报的 content_checksum 只有与 server
        # 同版本算法计算才可比。版本不符拒绝比对——显式失败优于全量误报
        # （算法失配会让所有含派生产物的技能被误判 content_mismatch）。
        # 缺省视为当前版本，向后兼容不带该字段的旧 client。
        algo_raw = params.get("checksum_algo_version")
        try:
            client_algo = int(algo_raw) if algo_raw is not None else CHECKSUM_ALGO_VERSION
        except (TypeError, ValueError) as exc:
            raise SkillRpcError(
                ERROR_SKILL_SYNC_INVALID_PAYLOAD,
                f"checksum_algo_version 必须为整数，收到: {algo_raw!r}",
            ) from exc
        if client_algo != CHECKSUM_ALGO_VERSION:
            raise SkillRpcError(
                ERROR_SKILL_SYNC_CHECKSUM_ALGO_MISMATCH,
                f"checksum 算法版本不一致: client=v{client_algo} server=v{CHECKSUM_ALGO_VERSION}，"
                f"请将 client SDK 升级到与 server 一致的版本后重试",
            )
        raw_skills = params.get("client_skills")
        if not isinstance(raw_skills, list):
            raise SkillRpcError(
                ERROR_SKILL_SYNC_INVALID_PAYLOAD, "client_skills 必须为 JSON 数组"
            )
        client_skills: dict[str, dict[str, Any]] = {}
        for item in raw_skills:
            if not isinstance(item, dict):
                raise SkillRpcError(
                    ERROR_SKILL_SYNC_INVALID_PAYLOAD, "client_skills 条目必须是对象"
                )
            # MCP 捆绑技能不参与 diff（决策 8），须在 name/checksum 必填与
            # 重名校验之前跳过：MCP 目录与用户技能目录可同名，且 MCP 条目
            # 不保证携带 content_checksum，前置可避免整单 400。
            if str(item.get("source") or "") == "mcp":
                continue
            name = str(item.get("name") or "").strip()
            checksum = str(item.get("content_checksum") or "").strip()
            if not name or not checksum:
                raise SkillRpcError(
                    ERROR_SKILL_SYNC_INVALID_PAYLOAD,
                    "client_skills 条目缺少 name / content_checksum",
                )
            if name in client_skills:
                raise SkillRpcError(
                    ERROR_SKILL_SYNC_INVALID_PAYLOAD, f"重复的技能名: {name}"
                )
            client_skills[name] = {
                "name": name,
                "category": str(item.get("category") or CATEGORY_UNKNOWN),
                "source": str(item.get("source") or ""),
                "skill_type": str(item.get("skill_type") or SKILL_TYPE_SKILL),
                "version": str(item.get("version") or ""),
                "content_checksum": checksum,
                "description": str(item.get("description") or ""),
                "updated_at": str(item.get("updated_at") or ""),
                "builtin": bool(item.get("builtin")),
            }

        raw_options = params.get("options")
        options = raw_options if isinstance(raw_options, dict) else {}
        include_builtin = bool(options.get("include_builtin", True))
        include_disabled = bool(options.get("include_disabled", True))
        categories_filter_raw = options.get("categories")
        categories_filter: set[str] | None = None
        if isinstance(categories_filter_raw, list):
            categories_filter = {
                str(c).strip() for c in categories_filter_raw if str(c).strip()
            }

        def _client_digest_accepted(digest: dict[str, Any]) -> bool:
            if not include_builtin and digest["builtin"]:
                return False
            if categories_filter is not None and digest["category"] not in categories_filter:
                return False
            return True

        # server 侧仅扫描用户技能目录（_scan_local_skills 口径，决策 9），
        # MCP 捆绑（source=mcp）不纳入。
        server_skills: dict[str, dict[str, Any]] = {}
        for meta in self._scan_sync_local_skills():
            if not include_disabled and not meta.get("enabled", True):
                continue
            skill_dir = self._skills_dir / str(meta.get("name") or "")
            digest = self._build_skill_digest(meta, skill_dir)
            if not include_builtin and digest["builtin"]:
                continue
            if categories_filter is not None and digest["category"] not in categories_filter:
                continue
            server_skills[digest["name"]] = digest

        categories: dict[str, dict[str, Any]] = {}

        def _category_group(category: str) -> dict[str, Any]:
            group = categories.setdefault(
                category,
                {
                    "category": category,
                    "summary": {
                        "server_only": 0,
                        "client_only": 0,
                        "in_sync": 0,
                        "version_mismatch": 0,
                        "content_mismatch": 0,
                        "total": 0,
                    },
                    "items": {
                        "server_only": [],
                        "client_only": [],
                        "in_sync": [],
                        "version_mismatch": [],
                        "content_mismatch": [],
                    },
                },
            )
            return group

        def _add_entry(
            category: str, status: str, entry: dict[str, Any]
        ) -> None:
            group = _category_group(category)
            group["summary"][status] += 1
            group["summary"]["total"] += 1
            group["items"][status].append(entry)

        for name in sorted(set(server_skills) | set(client_skills)):
            server = server_skills.get(name)
            client = client_skills.get(name)
            if server is not None and client is None:
                status = STATUS_SERVER_ONLY
            elif server is None and client is not None:
                if not _client_digest_accepted(client):
                    continue
                status = STATUS_CLIENT_ONLY
            else:
                status = compare_sync_status(server or {}, client or {})
            category = (
                server["category"] if server is not None else (client or {}).get("category", CATEGORY_UNKNOWN)
            )
            _add_entry(category, status, {
                "name": name,
                "category": category,
                "skill_type": (server or client or {}).get("skill_type", SKILL_TYPE_SKILL),
                "status": status,
                "server": server,
                "client": client,
            })

        summary = {
            "server_only": 0,
            "client_only": 0,
            "in_sync": 0,
            "version_mismatch": 0,
            "content_mismatch": 0,
            "total": 0,
        }
        for group in categories.values():
            for key in ("server_only", "client_only", "in_sync", "version_mismatch", "content_mismatch"):
                summary[key] += group["summary"][key]
            summary["total"] += group["summary"]["total"]

        result: dict[str, Any] = {
            "success": True,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "summary": summary,
            "categories": [categories[key] for key in sorted(categories)],
        }
        if client_id:
            result["client_id"] = client_id
        return result

    async def handle_skill_sync_package(self, params: dict) -> dict:
        """POST /skill-sync/package：批量打 zip（fail-fast，整包落临时文件）.

        返回 ``{"success": True, "zip_path", "sha256", "size"}``，由 HTTP 层
        写响应头后流式发送并负责清理。
        """
        params = params or {}
        raw_skills = params.get("skills")
        if not isinstance(raw_skills, list) or not raw_skills:
            raise SkillRpcError(ERROR_SKILL_SYNC_EMPTY_PACKAGE, "skills 不能为空")
        if len(raw_skills) > _SKILL_SYNC_MAX_SKILLS_PER_BATCH:
            raise SkillRpcError(
                ERROR_SKILL_SYNC_PACKAGE_TOO_LARGE,
                f"批量技能数超过限制（{_SKILL_SYNC_MAX_SKILLS_PER_BATCH}）",
            )
        include_archive = bool(params.get("include_archive", False))

        # 先完成全部解析与 fail-fast 校验，再进入 zip 构建（设计 5.3）
        requested: dict[str, str] = {}
        metas: dict[str, dict[str, Any]] = {}
        roots: dict[str, Path] = {}
        for item in raw_skills:
            if not isinstance(item, dict):
                raise SkillRpcError(ERROR_SKILL_SYNC_INVALID_PAYLOAD, "skills 条目必须是对象")
            name = str(item.get("name") or "").strip()
            if not name:
                raise SkillRpcError(ERROR_SKILL_SYNC_INVALID_PAYLOAD, "skills 条目缺少 name")
            if name in requested:
                raise SkillRpcError(ERROR_SKILL_SYNC_INVALID_PAYLOAD, f"重复的技能名: {name}")
            try:
                safe_name = _safe_path_name(name, "skill")
            except ValueError as exc:
                raise SkillRpcError(
                    ERROR_SKILL_NOT_FOUND, f"未找到技能: {name}"
                ) from exc
            meta = self._scan_one_skill_dir(self._skills_dir / safe_name)
            if meta is None:
                raise SkillRpcError(ERROR_SKILL_NOT_FOUND, f"未找到技能: {name}")
            version = str(item.get("version") or "").strip()
            version_label = f"{safe_name}@{version}" if version else safe_name
            try:
                root = self._resolve_sync_package_root(meta, self._skills_dir / safe_name, version)
            except SkillArchiveError as exc:
                raise SkillRpcError(ERROR_VERSION_NOT_FOUND, f"未找到本地版本: {version_label}") from exc
            requested[safe_name] = version
            metas[safe_name] = meta
            roots[safe_name] = root

        # 配额预检查（技能数已在入口限制）
        total_files = 0
        total_bytes = 0
        for safe_name, root in roots.items():
            for path in self._iter_sync_package_files(root, include_archive=include_archive):
                total_files += 1
                total_bytes += path.stat().st_size
                if total_files > _SKILL_SYNC_MAX_BATCH_FILE_COUNT:
                    raise SkillRpcError(
                        ERROR_SKILL_SYNC_PACKAGE_TOO_LARGE,
                        f"批量文件数超过限制（{_SKILL_SYNC_MAX_BATCH_FILE_COUNT}）",
                    )
                if total_bytes > _SKILL_ZIP_MAX_TOTAL_UNCOMPRESSED_BYTES:
                    raise SkillRpcError(
                        ERROR_SKILL_SYNC_PACKAGE_TOO_LARGE,
                        f"批量内容总量超过限制（{_SKILL_ZIP_MAX_TOTAL_UNCOMPRESSED_BYTES} 字节）",
                    )
        if total_files == 0:
            raise SkillRpcError(ERROR_SKILL_SYNC_EMPTY_PACKAGE, "打包内容为空")

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        tmpdir = tempfile.mkdtemp(prefix="jiuwenswarm_skill_sync_pkg_")
        zip_path = Path(tmpdir) / f"skills_sync_{stamp}.zip"
        state = {"file_count": 0, "total_bytes": 0}
        try:
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for safe_name in sorted(roots):
                    self._write_sync_skill_zip(
                        zf,
                        name=safe_name,
                        root=roots[safe_name],
                        include_archive=include_archive,
                        state=state,
                    )
                    if zip_path.stat().st_size > _SKILL_SYNC_MAX_ZIP_BYTES:
                        raise SkillRpcError(
                            ERROR_SKILL_SYNC_PACKAGE_TOO_LARGE,
                            f"响应 zip 超过限制（{_SKILL_SYNC_MAX_ZIP_BYTES} 字节）",
                        )
            digest = hashlib.sha256()
            with zip_path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            return {
                "success": True,
                "zip_path": str(zip_path),
                "filename": zip_path.name,
                "sha256": digest.hexdigest(),
                "size": zip_path.stat().st_size,
            }
        except BaseException:
            shutil.rmtree(tmpdir, ignore_errors=True)
            raise

    async def handle_skill_sync_apply(self, params: dict) -> dict:
        """POST /skill-sync/apply：批量上传安装（strict 预检闭环 / best_effort 分组）.

        params 由 HTTP 层组装：``zip_bytes``（已校验 sha256 的包内容）、
        ``overwrite``、``mode``、``origin``。
        """
        self.reload_state()
        params = params or {}
        zip_bytes = params.get("zip_bytes")
        if not isinstance(zip_bytes, (bytes, bytearray)) or not zip_bytes:
            raise SkillRpcError(ERROR_SKILL_SYNC_INVALID_PAYLOAD, "缺少 zip 包内容")
        overwrite = self._parse_overwrite(params.get("overwrite", False))
        mode = str(params.get("mode") or "strict").strip().lower()
        if mode not in {"strict", "best_effort"}:
            raise SkillRpcError(ERROR_SKILL_SYNC_INVALID_PAYLOAD, f"未知 mode: {mode}")
        origin = str(params.get("origin") or "sync_client").strip() or "sync_client"

        with tempfile.TemporaryDirectory(prefix="jiuwenswarm_skill_sync_apply_") as tmpdir:
            extract_root = Path(tmpdir) / "extracted"
            try:
                self._safe_extract_zip_bytes_to_dir(bytes(zip_bytes), extract_root)
            except zipfile.BadZipFile as exc:
                raise SkillRpcError(
                    ERROR_SKILL_INVALID_PACKAGE, "不是有效的 zip 包"
                ) from exc
            except RuntimeError as exc:
                # _safe_extract_zip_members_into 对 Zip-Slip / 非法路径 /
                # 非法文件名抛 RuntimeError（永久性坏包），须与 BadZipFile
                # 同样按 400 拒绝；置之不理会穿透为 500，客户端按服务端
                # 故障语义无限重试。
                raise SkillRpcError(
                    ERROR_SKILL_INVALID_PACKAGE, f"zip 包含非法路径: {exc}"
                ) from exc

            if mode == "strict":
                # strict：全部预检通过后才允许首个安装动作
                entries = self._precheck_sync_apply_package(
                    extract_root, overwrite=overwrite
                )
                applied: list[dict[str, Any]] = []
                skipped: list[dict[str, Any]] = []
                failed: list[dict[str, Any]] = []
                for item in entries:
                    result = self._install_imported_skill_dir(
                        item["src"],
                        force=overwrite,
                        origin=origin,
                        conflict_code=ERROR_SKILL_ALREADY_EXISTS,
                    )
                    skill = result.get("skill") if isinstance(result, dict) else None
                    if result.get("success") and isinstance(skill, dict):
                        applied.append(
                            {
                                "name": skill.get("name"),
                                "action": "overwritten" if item["existing"] else "installed",
                                "version": skill.get("version"),
                            }
                        )
                    else:
                        failed.append(
                            {
                                "name": item["name"],
                                "reason": ERROR_SKILL_SYNC_INSTALL_FAILED,
                                "detail": str(result.get("detail") or "磁盘写入失败"),
                            }
                        )
                return {
                    "success": not failed,
                    "applied": applied,
                    "skipped": skipped,
                    "failed": failed,
                }

            # best_effort：预检失败项跳过，安装阶段失败项落 failed，其余继续
            first_level = sorted(
                (p for p in extract_root.iterdir() if p.name != "."),
                key=lambda p: p.name,
            )
            if not first_level:
                raise SkillRpcError(ERROR_SKILL_SYNC_EMPTY_PACKAGE, "包内无有效技能目录")
            applied = []
            skipped = []
            failed = []
            seen_names: set[str] = set()
            for entry in first_level:
                if not entry.is_dir() or entry.name == ARCHIVE_DIRNAME:
                    skipped.append(
                        {
                            "name": entry.name,
                            "reason": ERROR_SKILL_SYNC_INVALID_PAYLOAD,
                            "detail": "根级条目必须为技能目录（不得为文件或根级 .archive）",
                        }
                    )
                    continue
                try:
                    safe_name = _safe_path_name(entry.name, "skill")
                except ValueError:
                    skipped.append(
                        {
                            "name": entry.name,
                            "reason": ERROR_SKILL_SYNC_INVALID_PAYLOAD,
                            "detail": f"非法技能目录名: {entry.name}",
                        }
                    )
                    continue
                if safe_name in seen_names:
                    skipped.append(
                        {
                            "name": safe_name,
                            "reason": ERROR_SKILL_SYNC_INVALID_PAYLOAD,
                            "detail": "包内重复技能",
                        }
                    )
                    continue
                seen_names.add(safe_name)
                dest = _safe_child_path(self._skills_dir, safe_name, "skill")
                builtin_source = False
                builtin_dir = get_builtin_skills_dir()
                if _exists_long(builtin_dir):
                    builtin_source = _is_dir_long(builtin_dir / safe_name)
                item = {
                    "name": safe_name,
                    "src": entry,
                    "dest": dest,
                    "existing": _exists_long(dest),
                    "builtin": bool(builtin_source),
                }
                skip_reason = self._precheck_sync_apply_one(item, overwrite=overwrite)
                if skip_reason is not None:
                    detail = {
                        ERROR_SKILL_ALREADY_EXISTS: "同名技能已存在且 overwrite=false",
                        ERROR_SKILL_BUILTIN_READ_ONLY: "内置 Skill 不可覆盖",
                        ERROR_SKILL_IS_BUILTIN: "与内置能力重名（无需安装，可直接使用）",
                        ERROR_SKILL_OPERATION_UNSUPPORTED: "暂不支持导入 SkillPack",
                    }.get(skip_reason, "包校验未通过")
                    skipped.append(
                        {"name": safe_name, "reason": skip_reason, "detail": detail}
                    )
                    continue
                result = self._install_imported_skill_dir(
                    item["src"],
                    force=overwrite,
                    origin=origin,
                    conflict_code=ERROR_SKILL_ALREADY_EXISTS,
                )
                skill = result.get("skill") if isinstance(result, dict) else None
                if result.get("success") and isinstance(skill, dict):
                    applied.append(
                        {
                            "name": skill.get("name"),
                            "action": "overwritten" if item["existing"] else "installed",
                            "version": skill.get("version"),
                        }
                    )
                else:
                    failed.append(
                        {
                            "name": safe_name,
                            "reason": ERROR_SKILL_SYNC_INSTALL_FAILED,
                            "detail": str(result.get("detail") or "磁盘写入失败"),
                        }
                    )
            return {
                "success": not failed,
                "applied": applied,
                "skipped": skipped,
                "failed": failed,
            }

    @staticmethod
    async def handle_skill_sync_reload(params: dict) -> dict:
        """WS ``skills.sync.reload``：HTTP apply 落盘后的进程间通知.

        web server 进程执行 ``/skill-sync/apply`` 落盘后经 AgentServer WS
        发来本通知；本 handler 在 AgentServer 进程内执行，返回的
        ``applied`` 非空时由 ``_handle_skills_request`` 的既有
        ``_reload_after_skills`` 分支重建 agent 实例。不做任何磁盘操作，
        仅校验并回显落盘清单。
        """
        params = params or {}
        raw = params.get("applied")
        if raw is None:
            raw = []
        if not isinstance(raw, list) or any(not isinstance(n, str) for n in raw):
            raise SkillRpcError(
                ERROR_SKILL_SYNC_INVALID_PAYLOAD, "applied 必须为字符串数组"
            )
        return {"success": True, "applied": [n for n in raw if n.strip()]}

    def _register_builtin_skill_sources(self) -> None:
        """Register extension-offered default sources; clients are started lazily."""
        self._register_default_sources(self._source_registry)

    @staticmethod
    def _register_default_sources(
        registry: SourceRegistry, *, skip: set[str] | None = None
    ) -> None:
        """Ask each registered Skill Source factory for its default source and bind it.

        是否提供默认源由扩展包自决（``default_source_config()`` 返回 None 即不注册）。
        扩展系统未运行（如单测直接构造 SkillManager）时无工厂可问，直接不注册。
        """
        try:
            from jiuwenswarm.extensions import ExtensionRegistry

            factories = ExtensionRegistry.get_instance().list_skill_source_extensions()
        except RuntimeError:
            factories = []
        skipped = skip or set()
        for factory in factories:
            try:
                config = factory.default_source_config()
            except Exception:  # noqa: BLE001
                logger.warning(
                    "skill source extension %s failed to provide default source config",
                    getattr(factory, "provider_type", "?"),
                    exc_info=True,
                )
                continue
            if config is None or config.source_id in skipped:
                continue
            try:
                registry.bind_extension(config, factory)
            except (SourceRegistryError, ValueError) as exc:
                logger.warning(
                    "default skill source %s rejected: %s", config.source_id, exc
                )

    @staticmethod
    def _get_skill_source_extension(provider_type: str) -> SkillSourceExtension | None:
        """Look up a registered Skill Source factory.

        Returns None when the extension system is not running (e.g. unit tests
        instantiating SkillManager directly).
        """
        try:
            from jiuwenswarm.extensions import ExtensionRegistry

            return ExtensionRegistry.get_instance().get_skill_source_extension(provider_type)
        except RuntimeError:
            return None

    @staticmethod
    def _source_config_custom_payload(record: dict[str, Any]) -> dict[str, Any] | None:
        raw = record.get("custom_config")
        if raw is None:
            raw = record.get("data")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise SourceRegistryError(
                    "source_misconfigured", "extension custom_config is not valid JSON"
                ) from exc
        return raw if isinstance(raw, dict) else None

    @staticmethod
    def _parse_source_config(raw: dict[str, Any]) -> SourceConfig:
        # trust_policy 已从管理面摘除：验签信任策略内聚到 Provider（由扩展工厂
        # 注入），管理面 dict 中的 trust_policy 键一律忽略。该键自 !5611 引入，
        # 无存量使用方；SourceConfig.trust_policy 字段本身保留（SDK 模型不动）。
        capabilities = raw.get("capabilities") or []
        if not isinstance(capabilities, list):
            raise SourceRegistryError("source_misconfigured", "capabilities must be an array")
        options = raw.get("options") or {}
        if not isinstance(options, dict):
            raise SourceRegistryError("source_misconfigured", "options must be an object")
        verify_ssl = raw.get("verify_ssl", True)
        if not isinstance(verify_ssl, bool):
            raise SourceRegistryError("source_misconfigured", "verify_ssl must be a boolean")
        allow_insecure_http = raw.get("allow_insecure_http", False)
        if not isinstance(allow_insecure_http, bool):
            raise SourceRegistryError(
                "source_misconfigured", "allow_insecure_http must be a boolean"
            )
        try:
            priority = int(raw.get("priority", 0))
        except (TypeError, ValueError) as exc:
            raise SourceRegistryError("source_misconfigured", "priority must be an integer") from exc
        download_raw = raw.get("download_policy")
        download_policy = DownloadPolicy()
        if isinstance(download_raw, dict):
            allowed_hosts = download_raw.get("allowed_hosts") or []
            if not isinstance(allowed_hosts, list):
                raise SourceRegistryError(
                    "source_misconfigured", "download_policy.allowed_hosts must be an array"
                )
            try:
                max_bytes = int(download_raw.get("max_bytes", 64 * 1024 * 1024))
                timeout_seconds = float(download_raw.get("timeout_seconds", 60.0))
            except (TypeError, ValueError) as exc:
                raise SourceRegistryError(
                    "source_misconfigured", "download policy limits must be numeric"
                ) from exc
            if max_bytes <= 0 or timeout_seconds <= 0:
                raise SourceRegistryError(
                    "source_misconfigured", "download policy limits must be positive"
                )
            download_policy = DownloadPolicy(
                allowed_hosts=tuple(str(item).strip().lower() for item in allowed_hosts if str(item).strip()),
                max_bytes=max_bytes,
                timeout_seconds=timeout_seconds,
            )
        return SourceConfig(
            source_id=str(raw.get("source_id") or "").strip(),
            provider_type=str(raw.get("provider_type") or "").strip(),
            enabled=bool(raw.get("enabled", True)),
            priority=priority,
            endpoint_ref=str(raw.get("endpoint_ref") or "").strip() or None,
            auth_ref=str(raw.get("auth_ref") or "").strip() or None,
            capabilities=frozenset(str(item) for item in capabilities),
            download_policy=download_policy,
            options=dict(options),
            verify_ssl=verify_ssl,
            allow_insecure_http=allow_insecure_http,
        )

    @staticmethod
    def _skill_source_entries_from_source_config(
        source_config: list[dict[str, Any]] | None,
    ) -> list[dict[str, Any]] | None:
        """Return enabled ``kind=skill`` entries from enterprise source_config.

        ``None`` means the skill kind is absent. A list (including empty) means
        apply that kind from the slot.
        """
        from jiuwenswarm.server.runtime.skill.enterprise_source_sync import (
            source_entries_from_source_config,
        )

        return source_entries_from_source_config(source_config, "skill")

    @staticmethod
    def _skill_sources_fingerprint(raw_sources: list[dict[str, Any]]) -> str:
        """Return a stable fingerprint for one bound ``skill_sources`` list."""
        return json.dumps(raw_sources, sort_keys=True, default=str)

    async def ensure_enterprise_skill_sources(self, request: Any) -> None:
        """Apply bound enterprise skill sources before plaza list/search/install.

        Session prewarm builds adapters without a request, so ``source_config``
        is otherwise applied only on the first chat. Source RPCs must not
        depend on that chat. When the bound-source fingerprint is unchanged,
        already-registered sources stay in place so a list call keeps live
        Providers. Chat and plaza callers share that fingerprint through
        ``apply_skill_source_configs``. A loaded snapshot with no skill-source
        slot clears previously applied sources.
        """
        if not is_enterprise() or request is None:
            return
        async with self._enterprise_source_ensure_lock:
            await self._ensure_enterprise_skill_sources_locked(request)

    async def _ensure_enterprise_skill_sources_locked(self, request: Any) -> None:
        try:
            from jiuwenswarm.enterprise.config.effective import (
                load_effective_enterprise_config,
            )
            from jiuwenswarm.enterprise.config.effective.schemas import (
                DEFAULT_AGENT_LOAD_SLOTS,
            )
            from jiuwenswarm.server.runtime.skill.enterprise_source_sync import (
                enterprise_skill_sources_to_apply,
            )

            loaded = await load_effective_enterprise_config(
                request, DEFAULT_AGENT_LOAD_SLOTS
            )
        except Exception:  # noqa: BLE001
            logger.warning(
                "[SkillManager] enterprise skill source load failed",
                exc_info=True,
            )
            return
        entries = enterprise_skill_sources_to_apply(loaded)
        if entries is None:
            return
        fingerprint = self._skill_sources_fingerprint(entries)
        if fingerprint == self._enterprise_skill_source_fingerprint:
            return
        try:
            await self.apply_skill_source_configs(
                [{"custom_config": {"skill_sources": entries}}]
            )
        except Exception:  # noqa: BLE001
            logger.error(
                "[SkillManager] enterprise skill source apply failed",
                exc_info=True,
            )
            return

    async def apply_skill_source_configs(
        self,
        extension_config: list[dict[str, Any]] | None,
    ) -> dict[str, Any]:
        """Atomically apply ``custom_config.skill_sources`` from effective policy.

        Distinguishes ``skill_sources`` absent (leave registry unchanged) from
        an explicit empty array (clear configured sources, keep defaults only).
        A successful apply records the bound-source fingerprint so chat and
        plaza callers skip rebuilding the same live Providers.
        """
        raw_sources: list[dict[str, Any]] = []
        # 任一 extension 显式带了 skill_sources 键（含 []）即视为本次要应用。
        skill_sources_present = False
        for record in extension_config or []:
            if not isinstance(record, dict):
                continue
            custom = self._source_config_custom_payload(record)
            if custom is None or "skill_sources" not in custom:
                continue
            skill_sources_present = True
            configured = custom.get("skill_sources")
            if not isinstance(configured, list):
                raise SourceRegistryError(
                    "source_misconfigured", "custom_config.skill_sources must be an array"
                )
            for item in configured:
                if not isinstance(item, dict):
                    raise SourceRegistryError(
                        "source_misconfigured", "skill_sources entries must be objects"
                    )
                raw_sources.append(item)
        if not skill_sources_present:
            return {
                "applied": False,
                "source_count": len(self._source_registry.list()),
            }

        signature = json.dumps(raw_sources, sort_keys=True, default=str)
        async with self._skill_source_apply_lock:
            if signature == self._applied_skill_source_signature:
                return {
                    "applied": True,
                    "source_count": len(self._source_registry.list()),
                    "unchanged": True,
                }

            configs = [self._parse_source_config(item) for item in raw_sources]
            candidate = SourceRegistry()
            configured_ids = {config.source_id for config in configs}
            # 默认源由扩展工厂自决是否提供（企业版内置源关闭），与配置源同表绑定。
            self._register_default_sources(candidate, skip=configured_ids)

            for config in configs:
                extension = self._get_skill_source_extension(config.provider_type)
                if extension is None:
                    raise SourceRegistryError(
                        "source_misconfigured",
                        f"provider_type is not registered: {config.provider_type}",
                    )
                try:
                    candidate.bind_extension(config, extension)
                except ValueError as exc:
                    raise SourceRegistryError("source_misconfigured", str(exc)) from exc

            previous = self._source_registry
            self._source_registry = candidate
            self._applied_skill_source_signature = signature
            self._enterprise_skill_source_fingerprint = self._skill_sources_fingerprint(
                raw_sources
            )
            await previous.close()
            return {"applied": True, "source_count": len(candidate.list())}

    def register_skill_source_provider(
        self,
        config: SourceConfig,
        provider: SkillSourceProvider,
        *,
        display_name: str | None = None,
    ) -> None:
        """Bind an extension-created Provider to this AgentServer runtime."""
        self._source_registry.register(config, provider, display_name=display_name)

    def bind_skill_source_extension(
        self,
        config: SourceConfig,
        extension: SkillSourceExtension,
        *,
        display_name: str | None = None,
    ) -> SkillSourceProvider:
        """Instantiate one configured source through a registered SPI factory."""
        return self._source_registry.bind_extension(
            config,
            extension,
            display_name=display_name,
        )

    @staticmethod
    def _source_error(code: str, message: str) -> dict[str, Any]:
        return {
            "success": False,
            "error_code": code,
            "error_message": str(message)[:500],
        }

    @staticmethod
    def _source_context(params: dict[str, Any]) -> ProviderInvocationContext:
        metadata = params.get("metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        return ProviderInvocationContext(
            request_id=str(params.get("request_id") or uuid.uuid4()),
            trace_id=str(metadata.get("trace_id") or "").strip() or None,
        )

    async def handle_skills_source_providers(self, params: dict) -> dict:
        """List configured sources without exposing endpoint or credentials."""
        del params
        return {
            "success": True,
            "providers": [item.to_dict() for item in self._source_registry.list()],
        }

    @staticmethod
    def _skill_candidate_to_host_card(candidate: SkillCandidate) -> dict[str, Any]:
        """Map SPI ``SkillCandidate`` onto the enterprise skills.source.search card.

        Keeps SPI display fields (``short_description`` / ``tags``) and lifts market
        extras from ``metadata`` to top-level for the UI. Does not emit legacy
        ``summary`` / ``labels`` aliases.
        """
        raw = candidate.to_dict()
        meta = dict(raw.get("metadata") or {})
        short_description = str(
            raw.get("short_description") or meta.get("summary") or meta.get("short_desc") or ""
        ).strip()
        tags = [str(tag).strip() for tag in (raw.get("tags") or ()) if str(tag).strip()]
        if not tags:
            raw_labels = meta.get("labels")
            if isinstance(raw_labels, list):
                for item in raw_labels:
                    if isinstance(item, dict):
                        label = str(item.get("name") or item.get("label") or "").strip()
                    else:
                        label = str(item or "").strip()
                    if label:
                        tags.append(label)
        card: dict[str, Any] = {
            **raw,
            "short_description": short_description or None,
            "tags": tags,
        }
        for key in (
            "namespace",
            "slug",
            "canonical_slug",
            "owner_display_name",
            "homepage",
            "rating_avg",
            "rating_count",
            "download_count",
            "updated_at",
            "previous_version",
            "fingerprint",
            "accessible",
            "asset_type",
        ):
            if key in card and card.get(key) not in (None, "", (), []):
                continue
            if key in meta and meta.get(key) not in (None, ""):
                card[key] = meta[key]
        return {key: value for key, value in card.items() if value is not None}

    async def handle_skills_source_search(self, params: dict) -> dict:
        """Dispatch a normalized search request to one Skill Source Provider."""
        source_id = str(params.get("source_id") or "").strip()
        if not source_id:
            return self._source_error("missing_params", "source_id is required")
        try:
            page = int(params.get("page", 1))
            page_size = int(params.get("page_size", 20))
        except (TypeError, ValueError):
            return self._source_error("invalid_params", "page and page_size must be integers")
        if page < 1 or not 1 <= page_size <= 100:
            return self._source_error("invalid_params", "page must be >= 1 and page_size must be 1..100")
        filters = params.get("filter", {})
        if filters is None:
            filters = {}
        if not isinstance(filters, dict):
            return self._source_error("invalid_params", "filter must be an object")
        blocked_filter_keys = {
            "token", "authorization", "password", "secret", "signature",
            "download_url", "user_id", "group_id", "bot_id", "service_id", "agent_id",
        }
        if any(str(key).strip().lower() in blocked_filter_keys for key in filters):
            return self._source_error("invalid_params", "filter contains a protected field")

        try:
            provider = await self._source_registry.get(source_id, "search")
            try:
                result = await provider.search(
                    SkillSearchRequest(
                        q=str(params.get("q") or "").strip(),
                        page=page,
                        page_size=page_size,
                        filters=filters,
                    ),
                    self._source_context(params),
                )
            except SourceRegistryError:
                raise
            except Exception as exc:
                self._reraise_public_source_error(exc)
                raise
            items: list[dict[str, Any]] = []
            seen: set[tuple[str, str]] = set()
            for candidate in result.items:
                if candidate.source_id != source_id:
                    raise SourceRegistryError(
                        "source_response_invalid", "provider returned a different source_id"
                    )
                if not candidate.skill_id or not candidate.version_id or not candidate.name:
                    raise SourceRegistryError(
                        "source_response_invalid", "provider returned an incomplete SkillCandidate"
                    )
                identity = (candidate.skill_id, candidate.version_id)
                if identity in seen:
                    raise SourceRegistryError(
                        "source_response_invalid", "provider returned a duplicate artifact"
                    )
                seen.add(identity)
                items.append(self._skill_candidate_to_host_card(candidate))
            return {
                "success": True,
                "source": source_id,
                "source_id": source_id,
                "items": items,
                "skills": items,
                "total": result.total,
                "page": page,
                "page_size": page_size,
                "count": len(items),
                "next_page": result.next_page,
            }
        except SourceRegistryError as exc:
            return self._source_error(exc.code, str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Skill Source search failed: source_id=%s error=%s", source_id, exc)
            return self._source_error("source_unavailable", str(exc))

    def _find_installation_by_skill_ref(
        self,
        source_id: str,
        skill_id: str,
    ) -> dict[str, Any] | None:
        for record in self._get_installed_plugins():
            if not isinstance(record, dict):
                continue
            if (
                str(record.get("source_id") or "").strip() == source_id
                and str(record.get("skill_id") or "").strip() == skill_id
            ):
                return record
        return None

    @staticmethod
    def _reraise_public_source_error(exc: Exception) -> None:
        """Promote a Provider error that already carries a stable public code."""
        code = str(getattr(exc, "code", "") or "").strip()
        if code in {
            "source_response_invalid",
            "artifact_descriptor_invalid",
            "artifact_download_failed",
            "artifact_checksum_mismatch",
            "invalid_package",
            "skill_name_conflict",
        }:
            raise SourceRegistryError(code, str(exc)) from exc

    @staticmethod
    def _source_error_from_download(exc: SkillDownloadError) -> SourceRegistryError | None:
        """Map SDK download codes onto the public install error codes."""
        public = {
            "invalid_download_url": "artifact_descriptor_invalid",
            "network_error": "artifact_download_failed",
            "redirect_forbidden": "artifact_download_failed",
            "content_too_large": "artifact_download_failed",
            "checksum_mismatch": "artifact_checksum_mismatch",
            "empty_content": "invalid_package",
            "not_zip": "invalid_package",
            "zip_corrupt": "invalid_package",
            "invalid_zip": "invalid_package",
        }.get(str(getattr(exc, "code", "") or ""))
        if not public:
            return None
        return SourceRegistryError(public, str(exc))

    @staticmethod
    def _validate_source_artifact(
        descriptor: ArtifactDescriptor,
        *,
        source_id: str,
        skill_id: str,
        version_id: str,
    ) -> None:
        if (
            str(descriptor.source_id or "").strip() != source_id
            or str(descriptor.skill_id or "").strip() != skill_id
            or str(descriptor.version_id or "").strip() != version_id
        ):
            raise SourceRegistryError(
                "source_response_invalid",
                "provider returned a different artifact identity",
            )
        content_sha = str(descriptor.content_sha256 or "").strip().lower()
        if content_sha and not re.fullmatch(r"[0-9a-f]{64}", content_sha):
            raise SourceRegistryError("source_response_invalid", "invalid artifact SHA-256")
        if not str(descriptor.download_url or "").strip():
            raise SourceRegistryError(
                "artifact_descriptor_invalid",
                "artifact descriptor is missing download_url",
            )

    async def _fetch_verified_source_artifact(
        self,
        *,
        source_id: str,
        skill_id: str,
        version_id: str,
        params: dict[str, Any],
    ) -> tuple[ArtifactDescriptor, bytes, dict[str, Any] | None]:
        """Fetch and verify one exact artifact for both install and update."""
        provider = await self._source_registry.get(source_id, "get_artifact")
        try:
            descriptor = await provider.get_artifact(
                SkillRef(source_id=source_id, skill_id=skill_id),
                version_id,
                self._source_context(params),
            )
        except SourceRegistryError:
            raise
        except Exception as exc:
            self._reraise_public_source_error(exc)
            raise
        self._validate_source_artifact(
            descriptor,
            source_id=source_id,
            skill_id=skill_id,
            version_id=version_id,
        )
        config = self._source_registry.get_config(source_id)
        download_policy = config.download_policy
        allowed_hosts = tuple(download_policy.allowed_hosts) if download_policy else ()
        if not allowed_hosts:
            # SPI 来源 fail-closed：经扩展工厂/管理面注册的来源必须持有显式下载
            # 主机白名单（管理面 download_policy 或 Provider 声明的默认白名单），
            # 空白名单直接拒绝，不回退 legacy 白名单（import_local/teamskillshub
            # 内置链路行为不变）。
            raise SourceRegistryError(
                "source_misconfigured",
                f"skill source {source_id} 未配置 download_policy.allowed_hosts，拒绝下载",
            )
        self._assert_skill_download_url_allowed(
            descriptor.download_url,
            allowed_hosts=allowed_hosts,
        )
        try:
            body = await provider.download_artifact(descriptor, download_policy)
        except SkillDownloadError as exc:
            mapped = self._source_error_from_download(exc)
            if mapped is not None:
                raise mapped from exc
            raise
        if descriptor.content_length is not None and len(body) != descriptor.content_length:
            raise SourceRegistryError(
                "artifact_download_failed", "artifact content length does not match"
            )
        try:
            verification = await provider.verify_artifact(descriptor, body)
        except SkillArtifactVerificationError as exc:
            raise SourceRegistryError(exc.code, str(exc)) from exc
        return descriptor, body, self._coerce_source_verification_audit(verification)

    @staticmethod
    def _coerce_source_verification_audit(verification: Any) -> dict[str, Any] | None:
        """Map Provider verify_artifact outcome to install ledger audit.

        SPI contract: ``None`` skips signature checks; success returns
        ``SkillVerificationResult(verified=True, ...)``; failures raise.
        Soft ``verified=False`` or unknown return types must not install.
        """
        if verification is None:
            return None
        if isinstance(verification, SkillVerificationResult):
            if verification.verified is not True:
                raise SourceRegistryError(
                    "artifact_signature_invalid",
                    "artifact verification did not succeed",
                )
            audit = {
                "verified": True,
                "artifact_sha256": verification.content_sha256,
                "content_sha256": verification.content_sha256,
                "algorithm": verification.algorithm,
                "scope": verification.scope,
                "key_id": verification.key_id,
                "verified_at": verification.verified_at,
            }
            return {k: v for k, v in audit.items() if v is not None}
        if isinstance(verification, dict):
            if verification.get("verified") is not True:
                raise SourceRegistryError(
                    "artifact_signature_invalid",
                    "artifact verification did not succeed",
                )
            return dict(verification)
        raise SourceRegistryError(
            "source_response_invalid",
            "provider verify_artifact returned an unsupported result",
        )

    @staticmethod
    def _resolve_source_skill_author(*sources: Any) -> str:
        """Pick the first non-empty author from descriptor metadata, SKILL.md, or a string."""
        for source in sources:
            if isinstance(source, dict):
                for key in ("author", "publisher_name", "owner_display_name"):
                    value = str(source.get(key) or "").strip()
                    if value:
                        return value[:200]
                continue
            value = str(source or "").strip()
            if value:
                return value[:200]
        return ""

    @_state_transactional
    def _commit_source_skill_entity(
        self,
        skill_dir: Path,
        *,
        skill_name: str,
        source_id: str,
        skill_id: str,
        version_id: str,
        version: str,
        force: bool,
        fingerprint: str | None = None,
        verification: dict[str, Any] | None = None,
        market_display_name: str = "",
        author: str = "",
        source_type: str = "user",
    ) -> dict[str, Any]:
        """Atomically replace the entity, then commit the JSON installation record."""
        normalized_source_type = str(source_type or "user").strip() or "user"
        if normalized_source_type not in {"user", "prebuilt"}:
            raise ValueError(f"invalid source_type for source install: {source_type}")
        existing_ref = self._find_installation_by_skill_ref(source_id, skill_id)
        existing_name = str((existing_ref or {}).get("name") or "").strip()
        if existing_ref is not None and not force:
            raise SourceRegistryError(
                "skill_already_installed",
                f"skill {existing_name or skill_name} is already installed from {source_id}",
            )
        name_conflict = self._find_skill_installation(name=skill_name)
        if name_conflict is not None and name_conflict is not existing_ref:
            raise SourceRegistryError(
                "skill_name_conflict", f"skill name already installed: {skill_name}"
            )
        entity_dir = str((existing_ref or {}).get("entity_dir") or existing_name or skill_name).strip()
        conflict = builtin_catalog_name_conflict(self._skills_dir, skill_name)
        if not conflict and entity_dir != skill_name:
            conflict = builtin_catalog_name_conflict(self._skills_dir, entity_dir)
        if conflict:
            raise SourceRegistryError("skill_is_builtin", conflict)
        dest = _safe_child_path(self._skills_dir, entity_dir, "skill")
        if _exists_long(dest) and existing_ref is None:
            raise SourceRegistryError(
                "skill_name_conflict", f"skill directory already exists: {skill_name}"
            )
        staging = _safe_child_path(
            self._skills_dir,
            f"_source_staging_{uuid.uuid4().hex}",
            "skill staging",
        )
        backup = _safe_child_path(
            self._skills_dir,
            f"_source_backup_{uuid.uuid4().hex}",
            "skill backup",
        )
        _copytree_long(skill_dir, staging)
        moved_old = False
        try:
            if _exists_long(dest):
                dest.rename(backup)
                moved_old = True
            staging.rename(dest)
            # source install / prebuilt 等经 zip 解压的技能在此统一归一化权限，
            # 避免沙箱 daemon（非 root uid）读 SKILL.md 时 EACCES
            self._normalize_skill_permissions(dest)
            record = self.record_skill_installation(
                name=skill_name,
                source_type=normalized_source_type,
                source=source_id,
                origin=f"{source_id}:{skill_id}",
                version=version,
                source_id=source_id,
                skill_id=skill_id,
                version_id=version_id,
                fingerprint=fingerprint,
                verification=verification,
                entity_dir=entity_dir,
                market_display_name=market_display_name,
                author=author,
                replace_by_name=normalized_source_type == "prebuilt",
            )
        except Exception:
            if _exists_long(dest):
                _safe_rmtree(dest)
            if moved_old and _exists_long(backup):
                backup.rename(dest)
            raise
        finally:
            if _exists_long(staging):
                _safe_rmtree(staging)
        if _exists_long(backup):
            _safe_rmtree(backup)
        self._refresh_agent_data_indexes()
        return self._skill_installation_dto(record)

    def lookup_skill_md_author(self, skill_name: str) -> str:
        """Read author from a local SKILL.md (prebuilt author backfill).

        Public entry so collaborating classes do not call ``_parse_skill_md``
        or ``_resolve_source_skill_author`` (G.CLS.11).
        """
        skill_name = str(skill_name or "").strip()
        if not skill_name:
            return ""
        skill_md = self._skills_dir / skill_name / "SKILL.md"
        parsed = self._parse_skill_md(skill_md) if _is_file_long(skill_md) else None
        if not isinstance(parsed, dict):
            return ""
        return self._resolve_source_skill_author(parsed)

    async def lookup_source_skill_author(
        self,
        *,
        source_id: str,
        skill_id: str,
    ) -> str:
        """Look up a catalogue publisher name for one skill (prebuilt author backfill).

        Download-install path only. Same-version reconcile stays on ledger /
        template / SKILL.md and must not call this.
        """
        source_id = str(source_id or "").strip()
        skill_id = str(skill_id or "").strip()
        if not source_id or not skill_id:
            return ""
        try:
            provider = await self._source_registry.get(source_id, "search")
            result = await provider.search(
                SkillSearchRequest(
                    q="",
                    page=1,
                    page_size=5,
                    filters={"asset_id": skill_id},
                ),
                self._source_context({}),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "source skill author lookup failed: source_id=%s skill_id=%s error=%s",
                source_id,
                skill_id,
                exc,
            )
            return ""
        for candidate in result.items:
            if str(getattr(candidate, "skill_id", "") or "").strip() != skill_id:
                continue
            metadata = dict(getattr(candidate, "metadata", None) or {})
            author = self._resolve_source_skill_author(
                {
                    **metadata,
                    "owner_display_name": (
                        getattr(candidate, "owner_display_name", None)
                        or metadata.get("owner_display_name")
                    ),
                }
            )
            if author:
                return author
        return ""

    async def install_prebuilt_from_provider(
        self,
        *,
        source_id: str,
        skill_id: str,
        version_id: str,
        force: bool = True,
        author: str = "",
    ) -> dict[str, Any]:
        """Install one Provider artifact as ``source_type=prebuilt`` (enterprise reconcile)."""
        source_id = str(source_id or "").strip()
        skill_id = str(skill_id or "").strip()
        version_id = str(version_id or "").strip()
        if not source_id or not skill_id or not version_id:
            return {
                "ok": False,
                "error_code": "missing_params",
                "detail": "source_id, skill_id and version_id are required",
            }
        try:
            descriptor, body, verification = await self._fetch_verified_source_artifact(
                source_id=source_id,
                skill_id=skill_id,
                version_id=version_id,
                params={},
            )
            with tempfile.TemporaryDirectory(prefix="jiuwenswarm_prebuilt_provider_") as tmpdir:
                tmp_path = Path(tmpdir)
                self._safe_extract_zip_bytes_to_dir(body, tmp_path)
                skill_dir = self._locate_skill_dir(tmp_path)
                if skill_dir is None:
                    raise SourceRegistryError(
                        "invalid_package", "downloaded content is missing SKILL.md"
                    )
                skill_md = self._try_find_skill_file(skill_dir)
                metadata = self._parse_skill_md(skill_md) if skill_md is not None else None
                if not isinstance(metadata, dict):
                    raise SourceRegistryError("invalid_package", "SKILL.md cannot be parsed")
                skill_name = _safe_path_name(
                    str(metadata.get("name") or skill_dir.name), "skill"
                )
                descriptor_metadata = dict(descriptor.metadata or {})
                version = str(
                    metadata.get("version")
                    or descriptor_metadata.get("version")
                    or version_id
                ).strip()
                author = self._resolve_source_skill_author(
                    descriptor_metadata, author, metadata
                )
                if not author:
                    author = await self.lookup_source_skill_author(
                        source_id=source_id,
                        skill_id=skill_id,
                    )
                record = await asyncio.to_thread(
                    self._commit_source_skill_entity,
                    skill_dir,
                    skill_name=skill_name,
                    source_id=source_id,
                    skill_id=skill_id,
                    version_id=version_id,
                    version=version,
                    force=force,
                    fingerprint=descriptor.fingerprint,
                    verification=verification,
                    author=author,
                    source_type="prebuilt",
                )
            self._notify_asset_scan_operation()
            return {
                "ok": True,
                "skill_name": str(record.get("name") or skill_name).strip(),
                "row": record,
                "version": version,
            }
        except SourceRegistryError as exc:
            return {"ok": False, "error_code": exc.code, "detail": str(exc)}
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "prebuilt provider install failed: source_id=%s skill_id=%s version_id=%s error=%s",
                source_id,
                skill_id,
                version_id,
                exc,
            )
            return {"ok": False, "error_code": "download_failed", "detail": str(exc)}

    async def handle_skills_source_install(self, params: dict) -> dict:
        """Install one exact Provider artifact through the common transaction."""
        for key in ("source_id", "skill_id", "version_id"):
            value = params.get(key)
            if value is not None and not isinstance(value, str):
                return self._source_error("invalid_params", f"{key} must be a string")
        source_id = str(params.get("source_id") or "").strip()
        skill_id = str(params.get("skill_id") or "").strip()
        version_id = str(params.get("version_id") or "").strip()
        if not source_id or not skill_id or not version_id:
            return self._source_error(
                "missing_params", "source_id, skill_id and version_id are required"
            )
        force = params.get("force", False)
        if not isinstance(force, bool):
            return self._source_error("invalid_params", "force must be a boolean")
        # 市场展示名（技能广场卡片名）透传落盘，让「我的技能」与技能广场同名显示
        market_display_name = str(params.get("display_name") or "").strip()[:200]
        market_version = str(params.get("version") or "").strip()[:100]
        market_author = str(params.get("author") or "").strip()[:200]
        try:
            descriptor, body, verification = await self._fetch_verified_source_artifact(
                source_id=source_id,
                skill_id=skill_id,
                version_id=version_id,
                params=params,
            )
            with tempfile.TemporaryDirectory(prefix="jiuwenswarm_source_install_") as tmpdir:
                tmp_path = Path(tmpdir)
                self._safe_extract_zip_bytes_to_dir(body, tmp_path)
                skill_dir = self._locate_skill_dir(tmp_path)
                if skill_dir is None:
                    raise SourceRegistryError(
                        "invalid_package", "downloaded content is missing SKILL.md"
                    )
                skill_md = self._try_find_skill_file(skill_dir)
                metadata = self._parse_skill_md(skill_md) if skill_md is not None else None
                if not isinstance(metadata, dict):
                    raise SourceRegistryError("invalid_package", "SKILL.md cannot be parsed")
                skill_name = _safe_path_name(
                    str(metadata.get("name") or skill_dir.name), "skill"
                )
                descriptor_metadata = dict(descriptor.metadata or {})
                version = str(
                    descriptor_metadata.get("version")
                    or market_version
                    or metadata.get("version")
                    or version_id
                ).strip()
                author = str(
                    descriptor_metadata.get("author")
                    or descriptor_metadata.get("publisher_name")
                    or descriptor_metadata.get("owner_display_name")
                    or market_author
                ).strip()[:200]
                record = await asyncio.to_thread(
                    self._commit_source_skill_entity,
                    skill_dir,
                    skill_name=skill_name,
                    source_id=source_id,
                    skill_id=skill_id,
                    version_id=version_id,
                    version=version,
                    force=force,
                    fingerprint=descriptor.fingerprint,
                    verification=verification,
                    market_display_name=market_display_name,
                    author=author,
                )
            skill_payload: dict[str, Any] = {}
            for key in (
                "installation_id", "name", "declared_name", "source_type",
                "source_id", "skill_id", "version_id", "version", "enabled",
                "installed", "removable", "consistency", "author",
                "market_display_name", "display_name",
            ):
                value = record.get(key)
                if value is not None:
                    skill_payload[key] = value
            self._promote_market_display_name(skill_payload)
            self._notify_asset_scan_operation()
            return {"success": True, "skill": skill_payload}
        except SkillNameConflictError as exc:
            return self._source_error("skill_name_conflict", str(exc))
        except SourceRegistryError as exc:
            return self._source_error(exc.code, str(exc))
        except ValueError as exc:
            return self._source_error("invalid_package", str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Skill Source install failed: source_id=%s skill_id=%s version_id=%s error=%s",
                source_id,
                skill_id,
                version_id,
                exc,
            )
            return self._source_error("source_install_failed", str(exc))

    async def handle_skills_update(self, params: dict) -> dict:
        """Update an installed SkillRef through the same verified install transaction."""
        for key in (
            "source_id",
            "skill_id",
            "target_version_id",
            "version_id",
            "expected_current_version_id",
        ):
            value = params.get(key)
            if value is not None and not isinstance(value, str):
                return self._source_error("invalid_params", f"{key} must be a string")
        source_id = str(params.get("source_id") or "").strip()
        skill_id = str(params.get("skill_id") or "").strip()
        target_version_id = str(
            params.get("target_version_id") or params.get("version_id") or ""
        ).strip()
        if not source_id or not skill_id or not target_version_id:
            return self._source_error(
                "missing_params",
                "source_id, skill_id and target_version_id are required",
            )
        existing = self._find_installation_by_skill_ref(source_id, skill_id)
        if existing is None:
            return self._source_error("skill_not_found", "installed SkillRef was not found")
        current_version_id = str(existing.get("version_id") or "").strip()
        # Already at target: treat as success before optimistic-lock check so a
        # stale expected_current_version_id (e.g. client timeout after a real
        # update succeeded) still retries idempotently.
        if target_version_id == current_version_id:
            return {"success": True, "skill": self._skill_installation_dto(existing)}
        expected = str(params.get("expected_current_version_id") or "").strip()
        if expected and expected != current_version_id:
            logger.warning(
                "Skill update version conflict: source_id=%s skill_id=%s "
                "expected=%s current=%s target=%s",
                source_id,
                skill_id,
                expected,
                current_version_id,
                target_version_id,
            )
            return self._source_error(
                "skill_version_conflict",
                f"expected {expected}, current version is {current_version_id}",
            )
        install_params = dict(params)
        install_params.update(
            {
                "source_id": source_id,
                "skill_id": skill_id,
                "version_id": target_version_id,
                "force": True,
            }
        )
        return await self.handle_skills_source_install(install_params)

    async def handle_skills_updates_check(self, params: dict) -> dict:
        """Check configured Providers and cache only non-sensitive update status."""
        raw_source_ids = params.get("source_ids")
        if raw_source_ids is not None and not isinstance(raw_source_ids, list):
            return self._source_error("invalid_params", "source_ids must be an array")
        requested_sources = {
            str(value).strip()
            for value in (raw_source_ids or [])
            if str(value or "").strip()
        }
        legacy_source_id = str(params.get("source_id") or "").strip()
        if legacy_source_id:
            requested_sources.add(legacy_source_id)
        grouped: dict[str, list[dict[str, Any]]] = {}
        for record in self._get_installed_plugins():
            if not isinstance(record, dict):
                continue
            source_id = str(record.get("source_id") or "").strip()
            skill_id = str(record.get("skill_id") or "").strip()
            version_id = str(record.get("version_id") or "").strip()
            if not source_id or not skill_id or not version_id:
                continue
            if requested_sources and source_id not in requested_sources:
                continue
            grouped.setdefault(source_id, []).append(record)

        items: list[dict[str, Any]] = []
        pending_updates: dict[str, dict[str, Any]] = {}
        checked_at = datetime.now(timezone.utc).isoformat()
        for source_id, records in grouped.items():
            try:
                provider = await self._source_registry.get(source_id, "check_updates")
                installed = tuple(
                    InstalledArtifact(
                        source_id=source_id,
                        skill_id=str(record.get("skill_id")),
                        version_id=str(record.get("version_id")),
                        version=str(record.get("version") or "") or None,
                        fingerprint=str(record.get("fingerprint") or "") or None,
                    )
                    for record in records
                )
                statuses = await provider.check_updates(
                    installed,
                    self._source_context(params),
                )
                by_ref = {
                    (status.skill_ref.source_id, status.skill_ref.skill_id): status
                    for status in statuses
                }
                for record in records:
                    identity = (source_id, str(record.get("skill_id")))
                    status = by_ref.get(identity)
                    if status is None:
                        raise SourceRegistryError(
                            "source_response_invalid",
                            "provider omitted an installed SkillRef",
                        )
                    public_status = {
                        "installation_id": record.get("installation_id"),
                        "name": record.get("name"),
                        "source_id": source_id,
                        "skill_id": status.skill_ref.skill_id,
                        "current_version_id": status.current_version_id,
                        "current_version": record.get("version"),
                        "latest_version_id": status.latest_version_id,
                        "latest_version": status.latest_version,
                        "has_update": bool(status.has_update),
                        "fingerprint_matched": status.fingerprint_matched,
                        "accessible": status.accessible,
                        "remote_status": status.remote_status,
                        "error_code": status.error_code,
                        "checked_at": checked_at,
                    }
                    items.append(
                        {key: value for key, value in public_status.items() if value is not None}
                    )
                    installation_id = str(
                        record.get("installation_id") or ""
                    ).strip()
                    if installation_id:
                        pending_updates[installation_id] = {
                            "updatable": bool(status.has_update),
                            "latest_version_id": status.latest_version_id,
                            "latest_version": status.latest_version,
                            "fingerprint_matched": status.fingerprint_matched,
                            "accessible": status.accessible,
                            "remote_status": status.remote_status,
                            "update_checked_at": checked_at,
                        }
            except Exception as exc:  # noqa: BLE001
                code = exc.code if isinstance(exc, SourceRegistryError) else "update_check_failed"
                logger.warning("Skill update check failed: source_id=%s error=%s", source_id, exc)
                for record in records:
                    items.append(
                        {
                            "installation_id": record.get("installation_id"),
                            "name": record.get("name"),
                            "source_id": source_id,
                            "skill_id": record.get("skill_id"),
                            "current_version_id": record.get("version_id"),
                            "has_update": False,
                            "remote_status": "unknown",
                            "error_code": code,
                            "checked_at": checked_at,
                        }
                    )
        await asyncio.to_thread(
            self._commit_skill_update_statuses,
            pending_updates,
        )
        return {"success": True, "items": items, "count": len(items)}

    def install_skill_sync(
        self,
        skill_url: str,
        force: bool = True,
        mirror_url: str | None = None,
        checksum_sha256: str = "",
        *,
        protected_source_types: frozenset[str] = frozenset(),
    ) -> dict[str, Any]:
        """同步安装 skill（线程安全，可在 ``asyncio.to_thread`` 中调用）.

        封装 ``_skillnet_install_files_sync``，供外部模块使用。
        ``checksum_sha256`` 非空时校验归档完整性（管理面预置链路）。
        """
        if protected_source_types or str(checksum_sha256 or "").strip():
            return self._install_protected_archive_sync(
                skill_url,
                checksum_sha256=checksum_sha256,
                protected_source_types=protected_source_types,
            )
        return self._skillnet_install_files_sync(skill_url, force, mirror_url)

    def _install_protected_archive_sync(
        self,
        skill_url: str,
        *,
        checksum_sha256: str = "",
        protected_source_types: frozenset[str] = frozenset(),
    ) -> dict[str, Any]:
        """Download one prebuilt archive and refuse to replace a protected install."""
        self._assert_skill_download_url_allowed(skill_url)
        body = self._download_http_archive_bytes_sync(skill_url)
        expected = str(checksum_sha256 or "").strip().lower()
        if expected:
            actual = hashlib.sha256(body).hexdigest()
            if actual != expected:
                return {
                    "ok": False,
                    "error_code": "checksum_mismatch",
                    "detail": "artifact sha256 does not match",
                }
        with tempfile.TemporaryDirectory(prefix="jiuwenswarm_prebuilt_") as tmpdir:
            tmp_path = Path(tmpdir)
            self._extract_archive_bytes_to_dir(body, tmp_path)
            skill_dir = self._locate_skill_dir(tmp_path)
            if skill_dir is None:
                return {"ok": False, "error_code": "invalid_package", "detail": "missing SKILL.md"}
            md = self._try_find_skill_file(skill_dir)
            meta = self._parse_skill_md(md) if md is not None else None
            meta = meta or {}
            raw_name = meta.get("name") or skill_dir.name
            skill_name = _safe_path_name(str(raw_name), "skill")
            conflict = builtin_catalog_name_conflict(self._skills_dir, skill_name)
            if conflict:
                return {"ok": False, "error_code": "skill_is_builtin", "detail": conflict, "skill_name": skill_name}
            existing = self._find_skill_installation(name=skill_name)
            existing_type = str((existing or {}).get("source_type") or "").strip()
            if existing is not None and existing_type in protected_source_types:
                return {
                    "ok": False,
                    "error_code": "skill_name_conflict",
                    "detail": f"skill name already installed: {skill_name}",
                    "skill_name": skill_name,
                }
            dest = _safe_child_path(self._skills_dir, skill_name, "skill")
            if _exists_long(dest):
                _safe_rmtree(dest)
            _copytree_long(skill_dir, dest)
            self._normalize_skill_permissions(dest)
        return {"ok": True, "skill_name": skill_name, "meta": meta}

    def _assert_skill_download_url_allowed(
        self,
        download_url: str,
        *,
        allowed_hosts: tuple[str, ...] | None = None,
    ) -> None:
        """校验 SkillHub / 远程归档下载 URL 的协议和主机白名单。

        传入 ``allowed_hosts`` 时按技能源 ``download_policy`` 校验（SPI）。
        未传入时优先按 ``SKILL_ALLOWED_DOWNLOAD_HOSTS`` 校验；该变量未配置时
        回落 import-local / TeamSkillsHub 白名单，兼容旧环境升级。
        """
        if allowed_hosts:
            parsed = urlparse(str(download_url or "").strip())
            host = (parsed.hostname or "").strip().lower()
            if parsed.scheme not in {"http", "https"}:
                raise RuntimeError("skill 下载 URL 必须使用 HTTP 或 HTTPS")
            if not host:
                raise RuntimeError("skill 下载 URL 缺少主机名")
            if parsed.username or parsed.password:
                raise RuntimeError("skill 下载 URL 不能包含用户信息")
            if not any(
                SkillManager._team_skills_hub_host_matches_rule(host, rule)
                for rule in allowed_hosts
            ):
                raise RuntimeError(
                    f"skill 下载 URL 主机不在来源白名单: {host}"
                    "，请在来源 download_policy.allowed_hosts 中配置该主机"
                )
            return
        self._assert_skill_env_download_url_allowed(download_url)

    @staticmethod
    def _normalize_skill_permissions(skill_dir: Path) -> None:
        """归一化技能目录权限（目录 0755、文件 0644），失败不阻断安装流程。

        mkdir/write_bytes 落地的文件 mode 受进程 umask 影响（umask 0077 时为
        0600/0700），jiuwenbox 沙箱 daemon 以非 root uid（app=1000）读取工作区
        技能文件会 EACCES（表现为 read_file/download 409 Permission denied）。
        内置技能走 copytree 保留包内 0644/0755 不受影响，因此各安装入口在实体
        落地后统一调用本方法归一化。symlink 条目跳过（不修改链接目标权限）。
        """
        if os.name != "posix" or not skill_dir.exists():
            return
        try:
            os.chmod(skill_dir, 0o755)
            for root, dirs, files in os.walk(skill_dir):
                for name in dirs:
                    path = os.path.join(root, name)
                    if not os.path.islink(path):
                        os.chmod(path, 0o755)
                for name in files:
                    path = os.path.join(root, name)
                    if not os.path.islink(path):
                        os.chmod(path, 0o644)
        except OSError as exc:
            logger.warning(
                "[SkillManager] normalize skill permissions failed: dir=%s error=%s",
                skill_dir,
                exc,
            )

    @contextmanager
    def state_transaction(self) -> Iterator[None]:
        """Reload and mutate enterprise Skill state under one workspace lock.

        Public transaction entry used by the ``_state_transactional`` decorator
        and by user-install / uninstall / whitelist paths that mutate
        ``skills_state.json``. Holds a cross-pod file lock (portalocker) on the
        workspace ledger so concurrent AgentServer pods sharing one workspace
        never lose each other's writes. Non-enterprise or non-persistent
        instances acquire the per-state-file RLock without reloading from disk;
        enterprise transactions also acquire that RLock inside ``skill_state_lock``
        so every in-process state writer serializes on one lock hierarchy.
        """
        if not is_enterprise() or not self._persist_skills_state:
            with _get_local_state_lock(self._state_file):
                yield
            return
        with skill_state_lock(self._state_file) as outermost:
            with _get_local_state_lock(self._state_file):
                if outermost:
                    self._state = self._load_state()
                yield

    def _download_http_archive_bytes_sync(self, download_url: str) -> bytes:
        """同步下载 HTTPS 直链 zip/tar 归档（预置 URL 路径）。"""
        timeout = max(30.0, _IMPORT_LOCAL_REMOTE_TIMEOUT)
        ssl_verify = _get_ssl_verify()
        _maybe_disable_insecure_warning()
        logger.info(
            "[SkillManager] skill archive download start: url=%s ssl_verify=%s",
            download_url,
            ssl_verify,
        )
        with requests.Session() as session:
            # 仅在关闭证书校验时挂载跳过校验的 Adapter；开启时走 requests 默认校验。
            if not ssl_verify:
                session.mount("https://", _ImportLocalTLSAdapter())
            with session.get(
                download_url.strip(),
                timeout=timeout,
                stream=True,
                allow_redirects=True,
                verify=ssl_verify,
            ) as response:
                response.raise_for_status()
                chunks: list[bytes] = []
                for chunk in response.iter_content(chunk_size=8192):
                    if chunk:
                        chunks.append(chunk)
                body = b"".join(chunks)
        if not body:
            raise RuntimeError("下载内容为空")
        if not self._detect_archive_format(body):
            raise RuntimeError("下载内容不是受支持的归档格式，目前仅支持 zip/tar/tar.gz/tgz")
        return body

    def list_skill_installations(self) -> list[dict[str, Any]]:
        """Return workspace installation records without exposing mutable state."""
        return [
            dict(record)
            for record in self._get_installed_plugins()
            if isinstance(record, dict)
        ]

    def find_skill_dir_by_identity(self, *, skill_id: str, version: str) -> str:
        """盘→账本回填定位：返回 SKILL.md 声明同 ``skill_id+version`` 的目录名，未命中返回空串."""
        sid = str(skill_id or "").strip()
        ver = str(version or "").strip()
        if not sid or not ver or not _exists_long(self._skills_dir):
            return ""
        for child in sorted(self._skills_dir.iterdir()):
            if not _is_dir_long(child) or child.name.startswith("_"):
                continue
            md = self._try_find_skill_file(child)
            if md is None:
                continue
            meta = self._parse_skill_md(md)
            if not isinstance(meta, dict):
                continue
            if str(meta.get("skill_id") or "").strip() != sid:
                continue
            if str(meta.get("version") or "").strip() != ver:
                continue
            return child.name
        return ""

    def _skill_installation_entity_ready(self, record: dict[str, Any]) -> bool:
        entity_dir = str(record.get("entity_dir") or record.get("name") or "").strip()
        if not entity_dir:
            return False
        try:
            entity_path = _safe_child_path(self._skills_dir, entity_dir, "skill")
        except ValueError:
            return False
        return _is_dir_long(entity_path) and _is_file_long(entity_path / "SKILL.md")

    def _installation_enabled(self, record: dict[str, Any]) -> bool:
        name = str(record.get("name") or "").strip()
        configs = self._state.get("skill_configs")
        if isinstance(configs, dict) and isinstance(configs.get(name), dict):
            return bool(configs[name].get("enabled", True))
        return bool(record.get("enabled", True))

    def _skill_installation_dto(self, record: dict[str, Any]) -> dict[str, Any]:
        dto = dict(record)
        ready = self._skill_installation_entity_ready(record)
        source_type = str(record.get("source_type") or "").strip()
        dto.update(
            {
                "installed": ready,
                "enabled": self._installation_enabled(record),
                "removable": source_type in ("", "user"),
                "consistency": "ok" if ready else "inconsistent",
            }
        )
        if source_type == "prebuilt":
            dto["sync_status"] = "synced" if ready else "failed"
        return dto

    @staticmethod
    def _enterprise_ledger_version(record: dict[str, Any] | None) -> str | None:
        """企业版无 .archive 时，从安装账本取展示用 version。

        优先 ``version``（产品展示号），空则回退 ``version_id``（技能源版本键）。
        """
        if not isinstance(record, dict):
            return None
        for key in ("version", "version_id"):
            value = str(record.get(key) or "").strip()
            if value:
                return value
        return None

    @staticmethod
    def _promote_market_display_name(payload: dict[str, Any]) -> None:
        """Fill display_name from market_display_name when the former is empty.

        Enterprise skill-source install persists the plaza Chinese title as
        ``market_display_name`` only. List/detail UIs read ``display_name``, so
        promote here so「我的技能」matches the plaza card without reinstall.
        Also replace when display_name is only the package slug (``name``).
        """
        market_name = str(payload.get("market_display_name") or "").strip()
        if not market_name:
            return
        current = str(payload.get("display_name") or "").strip()
        slug = str(payload.get("name") or "").strip()
        if not current or (slug and current == slug):
            payload["display_name"] = market_name

    @staticmethod
    def _copy_skill_installation_identity(
        payload: dict[str, Any],
        source_meta: dict[str, Any],
    ) -> None:
        """Copy installation-ledger identity fields onto a skills.get payload."""
        for key in (
            "installation_id",
            "source_type",
            "source_id",
            "skill_id",
            "version_id",
            "origin",
            "installed_at",
            "updated_at",
            "removable",
            "sync_status",
            "consistency",
            "market_display_name",
            "display_name",
            "author",
        ):
            if key in source_meta and source_meta[key] is not None:
                payload[key] = source_meta[key]
        SkillManager._promote_market_display_name(payload)

    def _apply_skill_installation_meta(
        self,
        payload: dict[str, Any],
        record: dict[str, Any],
    ) -> None:
        dto = self._skill_installation_dto(record)
        for key in (
            "installation_id",
            "source_type",
            "source_id",
            "skill_id",
            "version_id",
            "version",
            "origin",
            "installed_at",
            "updated_at",
            "installed",
            "enabled",
            "removable",
            "sync_status",
            "consistency",
            "market_display_name",
            "display_name",
            "author",
        ):
            if key in dto:
                payload[key] = dto[key]
        self._promote_market_display_name(payload)
        source = str(dto.get("source") or "").strip()
        if source:
            payload["source"] = source

    def _find_web_uninstall_installation(
        self,
        *,
        name: str,
        origin: str,
    ) -> dict[str, Any] | None:
        """定位网页卸载要删的安装记录。

        ``installed_plugins.origin`` 精确命中优先。旧 skillhub 记录把 origin
        只写在 ``local_skills`` 上，插件行没有 origin；这时仅当本地记录的 name
        与请求一致、且插件行 origin 为空时才认领，并带上本地 origin 供后续按身份删除。
        半安装脏数据可能只有 ``local_skills``、没有 ``installed_plugins``：在
        name+origin 已唯一命中本地记录时，合成一条 user 安装记录继续卸载。
        插件行已有别的 origin，或 origin 在两本账里都不存在时，不按 name 回退。
        """
        if not origin:
            return self._find_skill_installation(name=name)
        matches = [
            record for record in self.list_skill_installations()
            if str(record.get("origin") or "").strip() == origin
        ]
        if len(matches) == 1:
            return matches[0]
        if matches:
            return None
        local_matches = [
            record for record in self.get_local_skills()
            if isinstance(record, dict) and str(record.get("origin") or "").strip() == origin
        ]
        if len(local_matches) != 1:
            return None
        if str(local_matches[0].get("name") or "").strip() != name:
            return None
        # G.EXP.04: 多条件过滤不用跨行推导式，改为显式循环。
        candidates = []
        for record in self.list_skill_installations():
            record_name = str(record.get("name") or "").strip()
            record_origin = str(record.get("origin") or "").strip()
            if record_name == name and not record_origin:
                candidates.append(record)
        # 兼容 installed_plugins 无该 origin（甚至无同名空 origin 行）时，按 local_skills 兜底
        if not candidates:
            local = local_matches[0]
            resolved_name = str(local.get("name") or name).strip()
            resolved_origin = str(local.get("origin") or origin).strip()
            logger.warning(
                "only local_skills has skill: name=%s origin=%s",
                resolved_name,
                resolved_origin,
            )
            return {
                "name": resolved_name,
                "origin": resolved_origin,
                "source_type": "user",
            }
        if len(candidates) != 1:
            return None
        resolved = dict(candidates[0])
        resolved["origin"] = origin
        return resolved

    def _find_skill_installation(
        self,
        *,
        name: str,
        origin: str | None = None,
    ) -> dict[str, Any] | None:
        normalized_name = str(name or "").strip()
        normalized_origin = str(origin or "").strip()
        for record in self._get_installed_plugins():
            if not isinstance(record, dict):
                continue
            record_name = str(record.get("name") or "").strip()
            record_origin = str(record.get("origin") or "").strip()
            if normalized_origin:
                if record_origin == normalized_origin and record_name == normalized_name:
                    return record
                continue
            if record_name == normalized_name:
                return record
        return None

    @_state_transactional
    def record_skill_installation(
        self,
        *,
        name: str,
        source_type: str,
        origin: str = "",
        source: str = "",
        version: str = "",
        skill_id: str | None = None,
        source_id: str | None = None,
        version_id: str | None = None,
        installation_id: str | None = None,
        fingerprint: str | None = None,
        verification: dict[str, Any] | None = None,
        entity_dir: str | None = None,
        market_display_name: str | None = None,
        author: str | None = None,
        replace_by_name: bool = False,
    ) -> dict[str, Any]:
        """Create or update one managed installation in workspace JSON."""
        safe_name = _safe_path_name(name, "skill")
        normalized_type = str(source_type or "").strip()
        if normalized_type not in {"prebuilt", "user", "builtin"}:
            raise ValueError(f"invalid source_type: {source_type}")

        normalized_origin = str(origin or "").strip()
        normalized_source_id = str(source_id or "").strip()
        normalized_skill_id = str(skill_id or "").strip()
        existing = self._find_skill_installation(name=safe_name) if replace_by_name else None
        if existing is None and normalized_skill_id and not replace_by_name:
            for candidate in self._get_installed_plugins():
                if not isinstance(candidate, dict):
                    continue
                if str(candidate.get("skill_id") or "").strip() != normalized_skill_id:
                    continue
                candidate_source_id = str(candidate.get("source_id") or "").strip()
                if normalized_source_id and candidate_source_id not in {"", normalized_source_id}:
                    continue
                existing = candidate
                break
        if existing is None:
            existing = self._find_skill_installation(
                name=safe_name,
                origin=normalized_origin or None,
            )
        if existing is None or str(existing.get("name") or "").strip() != safe_name:
            # 全新记录，或按 skill_id 命中但名字已变（模板改名、skill_id 不变），
            # 都需确认不存在另一条 name == safe_name 的记录，避免出现两条同名。
            conflicting = self._find_skill_installation(name=safe_name)
            if conflicting is not None:
                conflict_origin = str(conflicting.get("origin") or "").strip()
                if conflict_origin != normalized_origin:
                    raise SkillNameConflictError(
                        f"skill name already installed: {safe_name}"
                    )

        now = datetime.now(timezone.utc).isoformat()
        record: dict[str, Any] = dict(existing or {})
        stable_entity_dir = _safe_path_name(
            str(record.get("entity_dir") or entity_dir or safe_name),
            "skill",
        )
        record.update(
            {
                "installation_id": str(
                    record.get("installation_id")
                    or installation_id
                    or uuid.uuid4()
                ),
                "name": safe_name,
                "declared_name": safe_name,
                "entity_dir": stable_entity_dir,
                "source_type": normalized_type,
                "source": str(source or "").strip(),
                "origin": normalized_origin,
                "version": str(version or "").strip(),
                "installed_at": str(record.get("installed_at") or now),
                "updated_at": now,
                "enabled": bool(record.get("enabled", True)),
            }
        )
        # Capture previous plaza title before overwriting market_display_name so
        # force reinstall / upgrade can refresh display_name when it still mirrors
        # the last market title (not a Hub / ClawHub custom name).
        previous_market = str(record.get("market_display_name") or "").strip()
        for key, value in (
            ("source_id", source_id),
            ("skill_id", skill_id),
            ("version_id", version_id),
            ("fingerprint", fingerprint),
            ("market_display_name", market_display_name),
            ("author", author),
        ):
            normalized = str(value or "").strip()
            if normalized:
                record[key] = normalized
        # Enterprise source installs: also persist display_name so list/detail
        # match the plaza title without relying only on read-time promote.
        # Refresh when empty, slug-only, or still equal to the previous plaza title.
        # Keep Hub / ClawHub custom display_name that differs from that title.
        market_title = str(record.get("market_display_name") or "").strip()
        current_display = str(record.get("display_name") or "").strip()
        is_empty_or_slug = not current_display or current_display == safe_name
        still_previous_title = bool(previous_market) and current_display == previous_market
        if market_title and (is_empty_or_slug or still_previous_title):
            record["display_name"] = market_title
        if isinstance(verification, dict):
            record["verification"] = dict(verification)

        if existing is None:
            self._add_installed_plugin(record)
        else:
            existing_type = str(existing.get("source_type") or "").strip()
            if existing_type and existing_type != normalized_type:
                raise SkillNameConflictError(
                    f"cannot overwrite {existing_type} skill with {normalized_type}: {safe_name}"
                )
            records = self._state.setdefault("installed_plugins", [])
            for index, candidate in enumerate(records):
                if candidate is existing:
                    records[index] = self._normalize_plugin(record)
                    break
            self._save_state()
        return dict(record)

    @_state_transactional
    def remove_skill_installation(
        self,
        *,
        name: str,
        origin: str | None = None,
        expected_source_type: str | None = None,
    ) -> bool:
        """Remove a matching workspace record, optionally guarded by source type."""
        record = self._find_skill_installation(name=name, origin=origin)
        if record is None:
            return False
        expected = str(expected_source_type or "").strip()
        if expected and str(record.get("source_type") or "").strip() != expected:
            return False
        records = self._state.get("installed_plugins", [])
        self._state["installed_plugins"] = [
            item for item in records if item is not record
        ]
        self._save_state()
        return True

    @_state_transactional
    def remove_skill_installation_entity(
        self,
        *,
        name: str,
        origin: str | None = None,
        expected_source_type: str,
    ) -> bool:
        """Atomically remove a guarded installation record and its skill entity.

        The record is reloaded and its source type is checked before touching
        disk. This prevents a stale prebuilt synchronizer from deleting a
        same-name user skill that another AgentServer pod has installed.
        """
        record = self._find_skill_installation(name=name, origin=origin)
        if record is None:
            return False
        expected = str(expected_source_type or "").strip()
        if not expected or str(record.get("source_type") or "").strip() != expected:
            return False

        entity_dir = _safe_path_name(
            str(record.get("entity_dir") or record.get("name") or name),
            "skill",
        )
        entity_path = _safe_child_path(self._skills_dir, entity_dir, "skill")
        if _is_dir_long(entity_path):
            _safe_rmtree(entity_path)
        for mirror_root in self._get_mirror_skills_dirs():
            mirror_path = _safe_child_path(mirror_root, entity_dir, "skill")
            if _is_dir_long(mirror_path):
                _safe_rmtree(mirror_path)

        return self.remove_skill_installation(
            name=name,
            origin=origin,
            expected_source_type=expected,
        )

    @_state_transactional
    def _commit_skill_update_statuses(
        self,
        updates: dict[str, dict[str, Any]],
    ) -> None:
        """Merge update-check results into the latest workspace ledger."""
        if not updates:
            return
        changed = False
        for record in self._get_installed_plugins():
            if not isinstance(record, dict):
                continue
            installation_id = str(record.get("installation_id") or "").strip()
            values = updates.get(installation_id)
            if values is None:
                continue
            record.update(values)
            changed = True
        if changed:
            self._save_state()

    def list_enabled_skill_names(self) -> list[str]:
        """Return enabled, disk-backed skill names for the current workspace."""
        names: list[str] = []
        seen: set[str] = set()
        for skill in self._scan_local_skills():
            name = str(skill.get("name") or "").strip()
            if not name or name in seen or skill.get("enabled") is False:
                continue
            seen.add(name)
            names.append(name)
        return names

    @staticmethod
    def _is_builtin_installation_record(record: dict[str, Any]) -> bool:
        """识别由旧企业版写入的 builtin 记录，避免误删其它来源。"""
        source_type = str(record.get("source_type") or "").strip().lower()
        if source_type in {"prebuilt", "user"}:
            return False
        if source_type == "builtin":
            return True
        if source_type:
            return False
        source = str(record.get("source") or "").strip().lower()
        marketplace = str(record.get("marketplace") or "").strip().lower()
        origin = str(record.get("origin") or "").strip().lower()
        return (
            source == "builtin"
            or marketplace == "builtin"
            or origin.startswith("builtin:")
        )

    @staticmethod
    def _installation_entity_dir(record: dict[str, Any]) -> str:
        """读取账本记录实际占用的目录名；无效值返回空串。"""
        entity_dir = str(record.get("entity_dir") or "").strip()
        if not entity_dir:
            origin = str(record.get("origin") or "").strip()
            origin_lower = origin.lower()
            if origin_lower.startswith(("builtin:", "local:")):
                entity_dir = origin.split(":", 1)[1].strip()
            elif origin_lower.startswith("clawhub:"):
                entity_dir = origin.rsplit("/", 1)[-1].split(":", 1)[-1].strip()
        if not entity_dir:
            entity_dir = str(record.get("name") or "").strip()
        try:
            return _safe_path_name(entity_dir, "skill")
        except ValueError:
            return ""

    def _collect_non_builtin_entities(
        self,
        records: list[dict[str, Any]],
    ) -> set[str]:
        """收集非 builtin 记录认领的目录，清理时必须保留。"""
        entities: set[str] = set()
        for record in records:
            if self._is_builtin_installation_record(record):
                continue
            entity_dir = self._installation_entity_dir(record)
            if entity_dir:
                entities.add(entity_dir)
        return entities

    def _remove_skill_entity_copies(self, entity_dir: str) -> bool:
        """删除当前 workspace 和镜像中的同一技能实体。"""
        removed = True
        roots = [self._skills_dir, *self._get_mirror_skills_dirs()]
        for root in roots:
            entity_path = _safe_child_path(root, entity_dir, "skill")
            if _is_dir_long(entity_path):
                removed = _safe_rmtree(entity_path) and removed
        return removed

    def _drop_builtin_state_records(
        self,
        removed_record_ids: set[int],
        removed_names: set[str],
    ) -> None:
        """从状态中删除已成功清理实体的 builtin 记录及孤立配置。"""
        plugins = self._state.get("installed_plugins", [])
        local_skills = self._state.get("local_skills", [])
        self._state["installed_plugins"] = [
            record for record in plugins if id(record) not in removed_record_ids
        ]
        self._state["local_skills"] = [
            record for record in local_skills if id(record) not in removed_record_ids
        ]
        remaining_records = [
            *self._state["installed_plugins"],
            *self._state["local_skills"],
        ]
        remaining_names = {
            str(record.get("name") or "").strip()
            for record in remaining_records
            if isinstance(record, dict)
        }
        configs = self._state.get("skill_configs")
        if isinstance(configs, dict):
            for name in removed_names - remaining_names:
                configs.pop(name, None)

    def _resolve_builtin_skill_source_dir(self, name: str) -> Path | None:
        """定位包内置技能源目录：顶层扁平布局，或 workswarm-builtin/capabilities。

        仓库资源已收敛为单一目录 Skill（``workswarm-builtin/references/capabilities/<name>``），
        显式安装仍按扁平名复制进工作区；二者都要能解析到源。
        """
        builtin_dir = get_builtin_skills_dir()
        if not _exists_long(builtin_dir):
            return None
        try:
            flat = _safe_child_path(builtin_dir, name, "skill")
            if _is_dir_long(flat) and self._try_find_skill_file(flat) is not None:
                return flat
            catalog_cap = builtin_dir.joinpath(
                _BUILTIN_CATALOG_NAME, *_BUILTIN_CATALOG_CAPABILITIES, name,
            )
            # 与 _safe_child_path 同等约束：必须落在 builtin_dir 下且含 SKILL.md。
            resolved = catalog_cap.resolve()
            if not resolved.is_relative_to(builtin_dir.resolve()) or resolved.is_symlink():
                return None
            if not _is_dir_long(resolved) or self._try_find_skill_file(resolved) is None:
                return None
            return resolved
        except (OSError, RuntimeError, ValueError):
            return None

    @_state_transactional
    def _install_builtin_skill_sync(self, name: str) -> dict[str, Any]:
        """将包内置技能复制到当前 workspace，并写入 builtin 安装账本。"""
        builtin_dir = get_builtin_skills_dir()
        if not _exists_long(builtin_dir):
            return {"success": False, "detail": "内置技能目录不存在"}

        src = self._resolve_builtin_skill_source_dir(name)
        if src is None:
            return {"success": False, "detail": f"未找到内置技能: {name}"}

        dest = _safe_child_path(self._skills_dir, name, "skill")
        if _is_dir_long(dest):
            return {"success": False, "detail": f"技能 {name} 已经安装"}

        try:
            _copytree_long(src, dest)
        except Exception as exc:
            logger.error("安装内置技能失败: %s", exc)
            return {"success": False, "detail": f"安装失败: {exc}"}

        meta = self._parse_skill_md(self._try_find_skill_file(dest)) or {}
        try:
            self.record_skill_installation(
                name=name,
                source_type="builtin",
                source="builtin",
                origin=f"builtin:{name}",
                version=str(meta.get("version") or ""),
                entity_dir=name,
            )
        except SkillNameConflictError as exc:
            _safe_rmtree(dest)
            return {"success": False, "detail": str(exc)}
        except Exception as exc:
            logger.error("登记内置技能失败: %s", exc)
            _safe_rmtree(dest)
            return {"success": False, "detail": f"安装失败: {exc}"}

        # 兼容旧字段：marketplace=builtin 仍被部分路径识别为内置来源。
        for record in self._get_installed_plugins():
            if (
                isinstance(record, dict)
                and str(record.get("name") or "").strip() == name
                and str(record.get("source_type") or "").strip() == "builtin"
            ):
                record.setdefault("marketplace", "builtin")
                break
        self._save_state()
        self._refresh_agent_data_indexes()
        self._notify_asset_scan_operation()
        return {"success": True}

    @_state_transactional
    def _sync_enterprise_builtin_skills(self) -> None:
        """企业版：清理非自动安装名单的旧 builtin，并装进租户工作区。

        自动安装范围 = 创作者/资产脚手架 ∪ 办公文档 ∪ 知识检索记忆。
        不覆盖已存在的 prebuilt/user/本地目录；仅补齐缺失副本。
        """
        if not is_enterprise():
            return

        self._remove_enterprise_builtin_skills(
            keep_names=_ENTERPRISE_BUILTIN_AUTO_INSTALL
        )

        builtin_dir = get_builtin_skills_dir()
        if not _is_dir_long(builtin_dir):
            return

        claimed_names = {
            str(record.get("name") or "").strip()
            for record in self.list_skill_installations()
            if isinstance(record, dict) and str(record.get("name") or "").strip()
        }
        for name in sorted(_ENTERPRISE_BUILTIN_AUTO_INSTALL):
            if name in claimed_names:
                continue
            # 源可能在扁平目录，也可能在 workswarm-builtin/capabilities。
            if self._resolve_builtin_skill_source_dir(name) is None:
                continue
            dest = _safe_child_path(self._skills_dir, name, "skill")
            if _is_dir_long(dest):
                # 目录已被其它来源或手工拷贝占用，不覆盖。
                continue
            result = self._install_builtin_skill_sync(name)
            if not result.get("success"):
                logger.warning(
                    "[SkillManager] 企业版白名单内置安装跳过: name=%s detail=%s",
                    name,
                    result.get("detail"),
                )

    @_state_transactional
    def _remove_enterprise_builtin_skills(
        self,
        *,
        keep_names: frozenset[str] | set[str] | None = None,
    ) -> None:
        """清理企业版 builtin 状态及其独占目录。

        仅来源明确为 builtin 的历史记录参与清理。``keep_names`` 内的白名单
        记录保留。若同一实体目录同时被 prebuilt/user/local 记录认领，则只
        移除 builtin 记录并保留目录。
        """
        if not is_enterprise():
            return

        keep = keep_names or frozenset()
        plugins = self._state.get("installed_plugins", [])
        local_skills = self._state.get("local_skills", [])
        records = [
            record
            for record in [*plugins, *local_skills]
            if isinstance(record, dict)
        ]
        builtin_records = []
        for record in records:
            if not self._is_builtin_installation_record(record):
                continue
            if str(record.get("name") or "").strip() in keep:
                continue
            builtin_records.append(record)
        if not builtin_records:
            return

        protected_entities = self._collect_non_builtin_entities(records)
        removed_record_ids: set[int] = set()
        removed_names: set[str] = set()
        for record in builtin_records:
            entity_dir = self._installation_entity_dir(record)
            owns_entity = entity_dir and entity_dir not in protected_entities
            if owns_entity:
                entity_path = _safe_child_path(self._skills_dir, entity_dir, "skill")
                md = self._try_find_skill_file(entity_path) if _is_dir_long(entity_path) else None
                meta = self._parse_skill_md(md) if md is not None else None
                declared = str((meta or {}).get("name") or "").strip()
                record_name = str(record.get("name") or "").strip()
                # 目录已被改成另一份技能（例如手工覆盖 SKILL.md）时只删 builtin 账，留目录。
                if declared and declared not in {"", record_name, md.stem if md is not None else ""}:
                    owns_entity = False
            if owns_entity and not self._remove_skill_entity_copies(entity_dir):
                logger.warning(
                    "[SkillManager] 企业版 builtin 目录清理失败，保留记录等待重试: %s",
                    entity_dir,
                )
                continue
            removed_record_ids.add(id(record))
            name = str(record.get("name") or "").strip()
            if name:
                removed_names.add(name)

        self._drop_builtin_state_records(removed_record_ids, removed_names)
        self._save_state()
        self._refresh_agent_data_indexes()

    @staticmethod
    def _record_identity_key(record: dict) -> str:
        """记录身份键：优先 origin（区分同名不同来源），origin 为空时回退 name.

        不同来源的两个技能可能 SKILL.md name 相同但 origin 不同（如
        ``clawhub:owner/slug-a`` 与 ``clawhub:owner/slug-b``）。用 origin 作身份键
        才能让两者并存于 local_skills / installed_plugins 而不互相覆盖。
        ``sync_client`` / ``local`` / ``project`` 等共享 origin 需再按 name 区分，
        否则并发 sync 或多目录本地技能会互相覆盖。
        """
        origin = str(record.get("origin", "") or "").strip()
        name = str(record.get("name", "") or "").strip()
        if origin and origin not in {"sync_client", "local", "project"}:
            return f"origin:{origin}"
        if origin:
            return f"name:{name}|origin:{origin}"
        return f"name:{name}"

    @classmethod
    def _record_matches(cls, record: dict, *, name: str, origin: str) -> bool:
        """判断记录是否匹配给定 name+origin 身份。origin 优先，name 作兜底.

        origin 形如 ``clawhub:owner/slug`` / ``clawhub:slug`` / ``teamskillshub:asset_id`` / URL。
        name 是 SKILL.md 里的技能名。
        """
        rec_origin = str(record.get("origin", "") or "").strip()
        rec_name = str(record.get("name", "") or "").strip()
        if rec_origin:
            return rec_origin == origin and (not name or rec_name == name)
        # 无 origin 的历史记录：按 name 兜底匹配（向后兼容）
        return bool(name) and rec_name == name

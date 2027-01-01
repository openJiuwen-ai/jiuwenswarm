"""项目存储模块 — projects.json 的持久化与 CRUD。

存储位置: ``get_agent_root_dir() / "projects.json"``(与 ``sessions/`` 目录同级)。

并发安全:
  - 文件级锁(跨进程): 使用 ``<file>.lock`` 伴生锁文件,Windows 用 ``msvcrt.locking``,
    Unix 用 ``fcntl.flock``。锁文件不被 ``os.replace`` 覆盖,保证跨进程互斥。
  - 原子写: 先写 ``.tmp`` 再 ``os.replace``(配合 ``fsync``),避免断电留下半文件。
  - 内存缓存(进程内): 读走缓存(快路径),``cache_bust=True`` 强制读盘用于跨进程同步;
    写在文件锁内重读磁盘 → 变更 → 原子写回 → 刷新缓存,保证多进程一致。

project_id 格式: ``proj_`` + 8 位 hex(由 ``secrets.token_hex`` 生成)。
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import sys
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar
from uuid import NAMESPACE_URL, uuid5

from agent_gateway.common.work_mode import (
    DEFAULT_PROJECT_ID_CODE,
    DEFAULT_PROJECT_ID_WORK,
    DEFAULT_TUI_WORK_MODE,
    DEFAULT_WEB_WORK_MODE,
    EXECUTION_WORK_MODES,
    SUPPORTED_WORK_MODES,
    is_default_project_id,
    normalize_work_mode,
    resolve_default_project_id,
)
from jiuwenswarm.common.paths import get_agent_root_dir
from jiuwenswarm.server.runtime.session.work_mode import (
    infer_legacy_project_work_mode,
)

logger = logging.getLogger(__name__)

_VERSION = 1
_PROJECT_ID_PREFIX = "proj_"
_PROJECT_ID_HEX_LEN = 8  # proj_ 后跟 8 位 hex

# 进程内缓存 + 锁
_CACHE: list[dict[str, Any]] | None = None
_CACHE_LOCK = threading.Lock()

# 跨平台文件锁(与 a2x ownership 一致的实现,自包含以避免跨模块耦合)
_LOCK_SUFFIX = ".lock"
_LOCK_TIMEOUT_SEC = 10.0

if sys.platform == "win32":
    import msvcrt

    def _acquire(fd: int, *, blocking: bool) -> None:
        # LK_LOCK retries once a second: a millisecond metadata write in
        # another process can otherwise delay admission by a full second.
        deadline = time.monotonic() + _LOCK_TIMEOUT_SEC
        while True:
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return
            except OSError as exc:
                import errno

                if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                if not blocking:
                    raise BlockingIOError("resource file lock is busy") from exc
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise OSError("timeout acquiring resource file lock") from exc
                time.sleep(min(0.005, remaining))

    def _release(fd: int) -> None:
        try:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass

else:
    import fcntl

    def _acquire(fd: int, *, blocking: bool) -> None:
        deadline = time.monotonic() + _LOCK_TIMEOUT_SEC
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError as exc:
                if not blocking:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    # 保留原始 BlockingIOError 的调用栈,便于排查锁竞争来源
                    raise OSError("timeout acquiring projects.json lock") from exc
                time.sleep(min(0.002, remaining))

    def _release(fd: int) -> None:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass


# Directories already created for lock or data files. Every file_lock() used to
# mkdir its parent again; on a per-turn hot path that is a metadata operation
# per lock that always ended in EEXIST. The cache is only a fast path: a
# directory removed behind our back makes open() fail with FileNotFoundError
# and the retry creates it again.
_ENSURED_DIRS: set[str] = set()
_ENSURED_DIRS_MAX = 4096
_ENSURED_DIRS_LOCK = threading.Lock()


def _ensure_directory(directory: Path) -> None:
    """mkdir -p, skipping the syscall once this process has seen it succeed."""
    key = str(directory)
    with _ENSURED_DIRS_LOCK:
        if key in _ENSURED_DIRS:
            return
    directory.mkdir(parents=True, exist_ok=True)
    with _ENSURED_DIRS_LOCK:
        if len(_ENSURED_DIRS) < _ENSURED_DIRS_MAX:
            _ENSURED_DIRS.add(key)


def _forget_directory(directory: Path) -> None:
    with _ENSURED_DIRS_LOCK:
        _ENSURED_DIRS.discard(str(directory))


@contextmanager
def _open_lock_file(lock_path: Path, parent: Path) -> Iterator[Any]:
    """Open the lock file, recreating its parent once if it disappeared."""
    entered = False
    try:
        with open(lock_path, "a+b") as handle:
            entered = True
            yield handle
    except FileNotFoundError:
        if entered:
            raise
        # The directory disappeared after it was ensured (archived session
        # cleanup, workspace reset). Recreate it once and retry.
        _forget_directory(parent)
        _ensure_directory(parent)
        with open(lock_path, "a+b") as handle:
            yield handle


@contextmanager
def file_lock(data_path: Path, *, blocking: bool = True) -> Iterator[None]:
    """跨进程文件锁。锁文件为 ``<data_path>.lock``,与数据文件分离,
    因此数据文件的原子替换不会破坏锁。
    """
    parent = data_path.parent
    _ensure_directory(parent)
    lock_path = data_path.with_suffix(data_path.suffix + _LOCK_SUFFIX)
    with _open_lock_file(lock_path, parent) as f:
        # Windows needs one byte before locking. Concurrent first openers may
        # race while that byte is created, so retry its initialization.
        deadline = time.monotonic() + _LOCK_TIMEOUT_SEC
        while os.fstat(f.fileno()).st_size == 0:
            try:
                f.seek(0)
                f.write(b"\x00")
                f.flush()
            except PermissionError:
                if not blocking or time.monotonic() >= deadline:
                    raise
                time.sleep(0.005)
        f.seek(0)
        _acquire(f.fileno(), blocking=blocking)
        try:
            yield
        finally:
            _release(f.fileno())


@dataclass
class Project:
    """项目实体(对应 projects.json 中单个项目记录)。"""

    project_id: str
    name: str
    project_dir: str
    pinned: bool = False
    pin_order: int = 0
    hidden: bool = False
    created_at: float = 0.0
    updated_at: float = 0.0
    # 工作模式："code" 或 "work"；旧数据兜底为 "work"
    work_mode: str = DEFAULT_WEB_WORK_MODE
    # Git 状态快照，由 ProjectGitService 写入，ProjectStore 不主动维护其内容
    # 子字段：enabled/repo_root/initialized_by_jiuwenswarm/detected_at/branch/status/error/is_dirty
    git: dict[str, Any] = field(default_factory=dict)
    additional_dirs: list[str] = field(default_factory=list)

    @property
    def edit_revision(self) -> str:
        """Identify the editable fields independently of pin and Git updates."""
        fields = json.dumps([self.name, self.project_dir, self.additional_dirs])
        return uuid5(NAMESPACE_URL, fields).hex

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Project":
        # work_mode：旧数据缺失时通过 infer_legacy_project_work_mode 兜底推断
        work_mode = infer_legacy_project_work_mode(d) if isinstance(d, dict) else DEFAULT_WEB_WORK_MODE
        # git：缺失时初始化为空 dict
        git_raw = d.get("git", {}) if isinstance(d, dict) else {}
        git = dict(git_raw) if isinstance(git_raw, dict) else {}
        return cls(
            project_id=str(d.get("project_id", "")),
            name=str(d.get("name", "")),
            project_dir=str(d.get("project_dir", "")),
            pinned=bool(d.get("pinned", False)),
            pin_order=int(d.get("pin_order", 0)),
            hidden=bool(d.get("hidden", False)),
            created_at=float(d.get("created_at", 0.0)),
            updated_at=float(d.get("updated_at", 0.0)),
            work_mode=work_mode,
            git=git,
            additional_dirs=list(d.get("additional_dirs") or []),
        )


@dataclass(frozen=True)
class CronProjectBinding:
    """Resolved project ownership for cron jobs."""

    project_id: str
    work_mode: str
    error: str | None = None
    code: str | None = None
    hidden: bool = False


# ── 内部读写(均在已持有文件锁时调用) ─────────────────────────────────────────


def _projects_file() -> Path:
    return get_agent_root_dir() / "projects.json"


def _now() -> float:
    return datetime.now(timezone.utc).timestamp()


def _gen_project_id() -> str:
    # token_hex(n) 返回 2n 位 hex 字符
    return f"{_PROJECT_ID_PREFIX}{secrets.token_hex(_PROJECT_ID_HEX_LEN // 2)}"


def _read_disk_locked(path: Path) -> list[dict[str, Any]]:
    """在文件锁内读取磁盘(调用方须已加锁)。文件缺失/损坏时返回空列表。"""
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(raw, dict):
        return []
    projects = raw.get("projects")
    if not isinstance(projects, list):
        return []
    return [p for p in projects if isinstance(p, dict)]


def _fsync_dir(directory: Path) -> None:
    """fsync 父目录,确保 ``os.replace`` 的目录项落盘(断电耐久性)。

    Windows 无法对目录 fsync(``os.open`` 目录语义不同),跳过;
    Unix 下打开目录 fd 并 fsync。
    """
    if sys.platform == "win32":
        return
    try:
        dir_fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


def _write_disk_locked(path: Path, projects: list[dict[str, Any]]) -> None:
    """在文件锁内原子写入(调用方须已加锁)。"""
    data = {"version": _VERSION, "projects": projects}
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=2))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, path)
    # fsync 父目录,确保 replace 的目录项持久化(断电后不丢文件)
    _fsync_dir(path.parent)


_T = TypeVar("_T")


def _mutate(fn: Callable[[list[dict[str, Any]]], _T], *, skip_unchanged: bool = False) -> _T:
    """在文件锁保护下: 重读磁盘 → 应用变更 → 原子写回 → 刷新缓存。

    重读磁盘确保拿到其他进程的最新写入,避免基于陈旧缓存做变更而丢失更新。
    """
    global _CACHE
    path = _projects_file()
    with file_lock(path):
        projects = _read_disk_locked(path)
        before = json.dumps(projects, sort_keys=True) if skip_unchanged else None
        result = fn(projects)
        if not skip_unchanged or json.dumps(projects, sort_keys=True) != before:
            _write_disk_locked(path, projects)
        with _CACHE_LOCK:
            _CACHE = [dict(p) for p in projects]
        return result


def _load_cache(cache_bust: bool = False) -> list[dict[str, Any]]:
    """读取缓存;``cache_bust=True`` 强制读盘(跨进程同步场景)。"""
    global _CACHE
    if not cache_bust:
        with _CACHE_LOCK:
            if _CACHE is not None:
                return [dict(p) for p in _CACHE]
    path = _projects_file()
    with file_lock(path):
        raw = _read_disk_locked(path)
        # 惰性迁移:为缺 work_mode 的老项目推断并写回磁盘。
        # from_dict 已能在读取时兜底,但持久化可避免后续每次读都重复推断,
        # 也保证磁盘 schema 统一(运维/跨进程/直接读文件场景看到的 schema 完整)。
        # git 字段缺省为 {} 由 from_dict 处理,无需写回(纯常量默认,非推断)。
        changed = False
        for p in raw:
            existing_wm = p.get("work_mode")
            if (
                isinstance(existing_wm, str)
                and existing_wm.strip().lower() in SUPPORTED_WORK_MODES
            ):
                continue
            # infer_legacy_project_work_mode 总是返回合法值(缺失/非法时回退 "work")
            p["work_mode"] = infer_legacy_project_work_mode(p)
            changed = True
        if changed:
            try:
                _write_disk_locked(path, raw)
            except (OSError, ValueError, TypeError) as exc:
                logger.warning(
                    "Project 惰性迁移写回 projects.json 失败: %s", exc
                )
    with _CACHE_LOCK:
        _CACHE = [dict(p) for p in raw]
    return [dict(p) for p in raw]


# ── 公共 CRUD 原语 ───────────────────────────────────────────────────────────


@dataclass
class _BindingSnapshot:
    entries: dict[tuple, Project] = field(default_factory=dict)
    active: bool = True


_binding_reads: ContextVar[_BindingSnapshot | None] = ContextVar("binding_reads", default=None)


@contextmanager
def project_binding_scope() -> Iterator[None]:
    """Share validated project reads only during one Worker request."""
    snapshot = _BindingSnapshot()
    token = _binding_reads.set(snapshot)
    try:
        yield
    finally:
        snapshot.active = False
        _binding_reads.reset(token)


def get_binding_project(project_id: str) -> Project | None:
    """Check the projects file generation before reusing a private binding snapshot."""
    snapshot = _binding_reads.get()
    if snapshot is None or not snapshot.active:
        return get_project_by_id(project_id, cache_bust=True)
    path = _projects_file()
    try:
        stat = path.stat()
    except OSError:
        return get_project_by_id(project_id, cache_bust=True)
    key = (path, project_id, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    reads = snapshot.entries
    if key not in reads:
        project = get_project_by_id(project_id, cache_bust=True)
        if project is None:
            return None
        reads[key] = project
    return deepcopy(reads[key])


def get_project_by_id(
    project_id: str, *, cache_bust: bool = False
) -> Project | None:
    """按 project_id 查找项目(默认项目不入库,不会命中)。"""
    for p in _load_cache(cache_bust):
        if p.get("project_id") == project_id:
            return Project.from_dict(p)
    return None


def get_project_by_dir(
    project_dir: str, *, cache_bust: bool = False
) -> Project | None:
    """按 project_dir 查找项目。

    .. deprecated::
        本函数按全局路径匹配,不区分 ``work_mode``,在跨模式项目隔离场景下
        会命中其他模式的项目,不应再用于新业务路径的归属判断。
        新代码请用 :func:`get_project_by_dir_and_mode`,或在需要 mode-aware
        查询时显式传入 ``work_mode``。本函数仅保留给 legacy/诊断路径。
    """
    for p in _load_cache(cache_bust):
        if p.get("project_dir") == project_dir:
            return Project.from_dict(p)
    return None


def _normalize_path_for_match(path: str) -> str:
    """规范化路径用于跨平台匹配(容忍尾部分隔符/大小写差异)。

    与 :func:`resolve_session_project_binding` 的路径比较保持一致。
    """
    return os.path.normcase(os.path.normpath(str(path or "")))


def _normalize_work_mode_value(work_mode: str) -> str:
    """规范化 work_mode 参数,非法值兜底为 ``"work"``。

    与 :func:`gateway.common.work_mode.normalize_work_mode` 一致,
    仅在 store 内部调用时兜底非法入参;公开入口应使用严格解析。
    """
    return normalize_work_mode(work_mode, default=DEFAULT_WEB_WORK_MODE)


def _wm(raw: dict[str, Any]) -> str:
    """归一化 raw dict 中的 work_mode，旧数据缺失时兜底为 ``"work"``。

    用于所有直接从 ``projects.json`` dict 读取 ``work_mode`` 做比较的场景，
    统一兜底逻辑,避免旧记录因缺 ``work_mode`` 字段而被 mode-aware 查询漏掉。
    """
    return normalize_work_mode(raw.get("work_mode"), default=DEFAULT_WEB_WORK_MODE)


def get_project_by_dir_and_mode(
    project_dir: str,
    work_mode: str,
    *,
    include_hidden: bool = False,
    cache_bust: bool = False,
) -> Project | None:
    """按 ``(work_mode, normalized project_dir)`` 查找项目。

    用于跨模式隔离场景下的归属判断与冲突检测。同一 ``project_dir`` 在
    ``code`` / ``work`` 两个模式下可分别对应不同 ``project_id``。

    同一模式内目录可被多个项目复用,此时多个项目都能命中。解析规则是
    **取 ``projects.json`` 中记录顺序最靠前的匹配项**,这是目录复用后 TUI
    目录解析与 cron 归属的 tie-break;调用方不传 ``project_id`` 时无法表达
    "选哪一个",因此把这条规则固定下来并加用例覆盖,而不是让它随记录顺序
    隐式漂移。

    ``hidden`` 项目默认不参与匹配:目录复用后同目录可能同时存在可见项目和
    已移除项目,若返回隐藏项,调用方(如 TUI 目录解析)拿到的 ``project_id``
    会被会话绑定判定为 ``NOT_FOUND``。需要诊断隐藏记录时显式传
    ``include_hidden=True``。

    Args:
        project_dir: 项目目录绝对路径。
        work_mode: 工作模式,``"code"`` / ``"work"``(非法值兜底为 ``"work"``)。
        include_hidden: 是否把已移除项目纳入匹配,默认 ``False``。
        cache_bust: 是否强制读盘。

    Returns:
        命中的 :class:`Project`,未命中返回 ``None``。
    """
    mode = _normalize_work_mode_value(work_mode)
    if not project_dir:
        return None
    norm = _normalize_path_for_match(project_dir)
    for p in _load_cache(cache_bust):
        if p.get("hidden") and not include_hidden:
            continue
        pdir = p.get("project_dir") or ""
        if not pdir:
            continue
        if (
            _wm(p) == mode
            and _normalize_path_for_match(pdir) == norm
        ):
            return Project.from_dict(p)
    return None


def get_project_by_name_and_mode(
    name: str,
    work_mode: str,
    *,
    cache_bust: bool = False,
) -> Project | None:
    """按 ``(work_mode, name)`` 查找项目。

    .. deprecated::
        项目名不再唯一,同 ``work_mode`` 下可能有多个同名项目。本函数只返回
        首个匹配项,不能再用于归属判定或冲突检测。归属判定应始终使用
        ``project_id``;``get_project_by_dir_and_mode`` 同样按记录返回首个
        匹配项,且目录复用后一个目录可对应多个项目,也不能作为唯一归属依据。
        保留给 legacy/诊断路径。

    Args:
        name: 项目展示名。
        work_mode: 工作模式,``"code"`` / ``"work"``(非法值兜底为 ``"work"``)。
        cache_bust: 是否强制读盘。

    Returns:
        命中的首个 :class:`Project`,未命中返回 ``None``。
    """
    mode = _normalize_work_mode_value(work_mode)
    for p in _load_cache(cache_bust):
        if p.get("name") == name and _wm(p) == mode:
            return Project.from_dict(p)
    return None


def resolve_session_project_binding(
    project_id: str, project_dir: str
) -> tuple[str, str, str | None, str | None]:
    """校验并解析 session.create 的 project_id / project_dir 绑定关系。

    规则:
      1. 两者皆空(或 project_id 为 ``"default"`` 且 path 为空)→ 默认项目,
         兼容旧版行为(无 project_id / path 的存量调用)。
      2. 传 project_id 时:未传 project_dir 则按项目记录自动补齐;传了则校验
         与项目绑定路径一致,不一致报错。
      3. 仅传 project_dir 而无有效 project_id(空或 ``"default"``)→ 拒绝,
         避免 session 有路径却无法归属到任何项目。

    Args:
        project_id: 调用方传入的 project_id(已 strip)。
        project_dir: 调用方传入的 project_dir(已 strip)。

    Returns:
        ``(resolved_project_id, resolved_project_dir, error, code)``:
        成功时 ``error``/``code`` 为 ``None``;失败时前两项无意义,
        ``error`` 为错误描述,``code`` 为错误码(``BAD_REQUEST``/``NOT_FOUND``)。
    """
    # project_dir 非空时必须为绝对路径
    if project_dir and not os.path.isabs(project_dir):
        return "", "", "project_dir must be an absolute path", "BAD_REQUEST"

    # 真实 project_id 判定扩展:空串 / "default" / "default_code" 均视为无项目
    # (旧实现只把 "default" 视为默认项目,引入 default_code 后必须同时识别)
    has_real_project_id = bool(project_id) and not is_default_project_id(project_id)

    # 规则3: 仅传 project_dir 而无有效 project_id → 拒绝
    if project_dir and not has_real_project_id:
        return "", "", "project_dir requires a matching project_id", "BAD_REQUEST"

    # 无有效 project_id → 默认项目(此处 project_dir 必为空,已由规则3保证)
    if not has_real_project_id:
        return project_id or "", "", None, None

    # project_id 非 default:必须对应存在且可见的项目
    proj = get_binding_project(project_id)
    if proj is None or proj.hidden:
        return "", "", "project not found", "NOT_FOUND"

    expected_dir = proj.project_dir or ""
    if not project_dir:
        # 规则2: 仅传 project_id → 自动补齐(可能为空路径项目)
        return project_id, expected_dir, None, None

    # 规则2: 同时传 → 校验一致性(规范化后比较,容忍尾部分隔符/大小写差异)
    if expected_dir:
        same = (
            os.path.normcase(os.path.normpath(project_dir))
            == os.path.normcase(os.path.normpath(expected_dir))
        )
    else:
        same = False
    if not same:
        return "", "", "project_dir does not match the project's bound path", "BAD_REQUEST"
    return project_id, expected_dir, None, None


def list_projects(
    *, include_hidden: bool = False, cache_bust: bool = False
) -> list[Project]:
    """列出项目。``include_hidden=False``(默认)时排除已软删除项目。"""
    result: list[Project] = []
    for p in _load_cache(cache_bust):
        if not include_hidden and p.get("hidden"):
            continue
        result.append(Project.from_dict(p))
    return result


def resolve_cron_project_id(
    project_dir: str, work_mode: str = DEFAULT_WEB_WORK_MODE
) -> str:
    """cron 侧独立实现的 ``(work_mode, project_dir) → project_id`` 解析。

    与 :func:`resolve_session_project_binding` 的路径规范化一致(容忍尾部分隔符 /
    大小写差异),但仅按 ``(work_mode, project_dir)`` 匹配可见项目,不接收
    ``project_id`` 入参。

    规则(设计文档 §6.1 + work_mode 隔离):
      1. ``project_dir`` 为空 → 返回 ``""``(默认项目,由调用方按 work_mode 映射)。
      2. ``project_dir`` 非空且非绝对路径 → 抛 ``ValueError``(调用方转 BAD_REQUEST)。
      3. ``project_dir`` 非空绝对路径 → 规范化后遍历全部项目(含隐藏),
         命中**同 work_mode 的可见项目**返回其 ``project_id``；
         命中隐藏项目 / 无命中返回 ``""``(默认项目兜底)。

    同目录存在多个可见项目时(目录复用后可达),取记录顺序最靠前的一个,与
    :func:`get_project_by_dir_and_mode` 的 tie-break 保持一致;调用方只给目录、
    无法指定项目,因此这条规则是确定且被用例固定的,而不是随创建先后漂移。

    Args:
        project_dir: 项目目录绝对路径。
        work_mode: 工作模式,``"code"`` / ``"work"``(非法值兜底为 ``"work"``)。
            默认 ``"work"`` 保持与旧调用方兼容(旧数据绝大多数为 work 模式)。
    """
    mode = _normalize_work_mode_value(work_mode)
    project_dir = str(project_dir or "").strip()
    if not project_dir:
        return ""
    if not os.path.isabs(project_dir):
        raise ValueError("project_dir must be an absolute path")
    norm = _normalize_path_for_match(project_dir)
    for p in list_projects(include_hidden=True, cache_bust=True):
        pdir = p.project_dir or ""
        if not pdir:
            continue
        if (
            p.work_mode == mode
            and _normalize_path_for_match(pdir) == norm
            and not p.hidden
        ):
            return p.project_id
    return ""


def resolve_cron_project_binding(
    project_id: Any,
    project_dir: Any,
    work_mode: str = DEFAULT_WEB_WORK_MODE,
) -> CronProjectBinding:
    """Resolve cron job project ownership from project_id/project_dir/work_mode.

    Rules are shared by agent-side cron tools and gateway cron controller:
      1. explicit default project ids map directly to their default work_mode;
      2. explicit real project ids must exist and be visible, then inject the
         project's stored work_mode;
      3. without project_id, resolve visible project by (work_mode, project_dir);
      4. empty/unmatched project_dir falls back to the default project of the
         caller's effective work_mode (``work``→``default``, ``code``→``default_code``).

    ``resolve_cron_project_id`` still owns absolute-path validation and raises
    ``ValueError`` for relative paths, preserving existing caller behavior.
    """
    input_mode = str(work_mode or DEFAULT_WEB_WORK_MODE).strip() or DEFAULT_WEB_WORK_MODE
    match_mode = _normalize_work_mode_value(work_mode)
    if input_mode not in EXECUTION_WORK_MODES:
        return CronProjectBinding(
            project_id="",
            work_mode=input_mode,
            error=f"cron is not supported for work_mode: {input_mode!r}",
            code="BAD_REQUEST",
        )
    raw_project_id = str(project_id or "").strip()
    if raw_project_id in (DEFAULT_PROJECT_ID_WORK, DEFAULT_PROJECT_ID_CODE):
        return CronProjectBinding(
            project_id=raw_project_id,
            work_mode=(
                DEFAULT_TUI_WORK_MODE
                if raw_project_id == DEFAULT_PROJECT_ID_CODE
                else DEFAULT_WEB_WORK_MODE
            ),
        )

    if raw_project_id:
        proj = get_project_by_id(raw_project_id, cache_bust=True)
        if proj is None:
            return CronProjectBinding(
                project_id="",
                work_mode=input_mode,
                error=f"project not found: {raw_project_id!r}",
                code="NOT_FOUND",
            )
        if proj.hidden:
            return CronProjectBinding(
                project_id="",
                work_mode=input_mode,
                error=f"project is hidden: {raw_project_id!r}",
                code="NOT_FOUND",
                hidden=True,
            )
        if proj.work_mode not in EXECUTION_WORK_MODES:
            return CronProjectBinding(
                project_id="",
                work_mode=proj.work_mode,
                error=f"cron is not supported for work_mode: {proj.work_mode!r}",
                code="BAD_REQUEST",
            )
        return CronProjectBinding(
            project_id=raw_project_id,
            work_mode=proj.work_mode or DEFAULT_WEB_WORK_MODE,
        )

    project_dir_val = str(project_dir or "").strip()
    resolved_project_id = resolve_cron_project_id(project_dir_val, match_mode)
    if is_default_project_id(resolved_project_id):
        # 手动未选项目 / 目录未命中：归属调用方 work_mode 的默认项目，让落库的
        # project_id 自描述，侧栏按 project_id 精确分组，不再依赖空串兜底。
        resolved_project_id = resolve_default_project_id(input_mode)
        return CronProjectBinding(
            project_id=resolved_project_id,
            work_mode=(
                DEFAULT_TUI_WORK_MODE
                if resolved_project_id == DEFAULT_PROJECT_ID_CODE
                else DEFAULT_WEB_WORK_MODE
            ),
        )
    resolved_work_mode = input_mode
    proj = get_project_by_id(resolved_project_id, cache_bust=True)
    if proj is not None:
        resolved_work_mode = proj.work_mode or DEFAULT_WEB_WORK_MODE
        if resolved_work_mode not in EXECUTION_WORK_MODES:
            return CronProjectBinding(
                project_id="",
                work_mode=resolved_work_mode,
                error=f"cron is not supported for work_mode: {resolved_work_mode!r}",
                code="BAD_REQUEST",
            )
    return CronProjectBinding(
        project_id=resolved_project_id,
        work_mode=resolved_work_mode,
    )


def resolve_cron_project_work_mode(
    project_id: Any,
    work_mode: str = DEFAULT_WEB_WORK_MODE,
) -> CronProjectBinding:
    """Resolve work_mode from a cron job project_id only."""
    return resolve_cron_project_binding(project_id, "", work_mode)


def resolve_cron_job_patch(
    patch: dict[str, Any],
    existing_work_mode: str,
    *,
    resolve_work_mode_fn: Any | None = None,
    channel_id: str | None = None,
) -> dict[str, Any]:
    """重解析 cron job patch 中的 work_mode / project_id / project_dir(共享 helper)。

    被 ``CronController.update_job`` 和 ``cron_tools.py update_job`` 共用,
    确保两条链路(Web RPC / AgentTool)的重解析逻辑一致。

    规则(设计文档 §5.3 + §5.4.4):
      1. 拒绝直接 patch work_mode 作为独立字段(剥离后忽略)
      2. work_mode 仅能伴随 project_dir/project_id 重解析生效;单独 patch
         work_mode → ValueError
      3. patch 含 project_dir → 按 (work_mode, project_dir) 重解析 project_id,
         从 patch 删除 project_dir,写入 project_id + work_mode
      4. patch 含 project_id(无 project_dir)→ 从 Project 记录注入 work_mode

    Args:
        patch: 待修改的 patch dict(原地修改并返回)。
        existing_work_mode: 现有 job 的 work_mode(用于 fallback)。
        resolve_work_mode_fn: 校验显式 work_mode 的函数,
            签名 ``(params, channel_id) -> (work_mode, error)``。
            若为 ``None`` 则使用 ``resolve_request_work_mode``。
        channel_id: 传给 ``resolve_work_mode_fn`` 的 channel_id。

    Returns:
        修改后的 patch dict。

    Raises:
        ValueError: work_mode 非法、单独 patch work_mode、或 project 绑定失败。
    """
    from jiuwenswarm.server.runtime.session.work_mode import resolve_request_work_mode

    if resolve_work_mode_fn is None:
        resolve_work_mode_fn = resolve_request_work_mode

    # 剥离直接 patch 的 work_mode(设计文档明确拒绝独立字段)
    explicit_work_mode = patch.pop("work_mode", None)
    if explicit_work_mode is not None and str(explicit_work_mode).strip():
        wm_val, wm_err = resolve_work_mode_fn(
            {"work_mode": explicit_work_mode}, channel_id=channel_id or "web",
        )
        if wm_err is not None:
            raise ValueError(f"invalid work_mode: {explicit_work_mode!r}")
        # work_mode 仅能伴随 project_dir/project_id 重解析生效;单独 patch
        # work_mode 无法确定项目归属,显式拒绝而非静默忽略
        if "project_dir" not in patch and "project_id" not in patch:
            raise ValueError(
                "work_mode cannot be patched alone; "
                "provide project_dir or project_id together"
            )
        effective_work_mode = wm_val
    else:
        effective_work_mode = existing_work_mode or DEFAULT_WEB_WORK_MODE

    if "project_dir" in patch:
        # project_dir 存在时,project_id 必须由解析产生,不允许直接传入
        patch.pop("project_id", None)
        pd_raw = patch.get("project_dir")
        pd_val = (
            str(pd_raw).strip()
            if isinstance(pd_raw, str) and pd_raw.strip()
            else ""
        )
        binding = resolve_cron_project_binding("", pd_val, effective_work_mode)
        if binding.error is not None:
            raise ValueError(binding.error)
        resolved_pid = binding.project_id
        effective_work_mode = binding.work_mode
        patch["project_id"] = resolved_pid
        del patch["project_dir"]
        patch["work_mode"] = effective_work_mode
    elif "project_id" in patch:
        # 允许直接 patch project_id(修改计划 §5.4.4):从 Project 记录注入 work_mode。
        raw_pid = patch.get("project_id")
        pid_val = str(raw_pid).strip() if isinstance(raw_pid, str) else ""
        binding = resolve_cron_project_work_mode(pid_val, effective_work_mode)
        if binding.error is not None:
            raise ValueError(binding.error)
        # 清空项目（空串）时同样物化默认项目 ID，避免重新产生空串归属。
        patch["project_id"] = binding.project_id
        effective_work_mode = binding.work_mode
        patch["work_mode"] = effective_work_mode

    return patch


def get_project_dir_by_id(project_id: str) -> str:
    """根据 project_id 反查 project_dir(调度器构造执行请求时用)。

    ``project_id`` 为空 → 返回 ``""``(默认项目)；非空 → 从全部项目(含隐藏)查
    ``project_id`` 命中项的 ``project_dir``；无命中返回 ``""``。
    """
    pid = str(project_id or "").strip()
    if not pid:
        return ""
    for p in list_projects(include_hidden=True, cache_bust=True):
        if p.project_id == pid:
            return p.project_dir or ""
    return ""


class ProjectDirConflict(Exception):
    """同一 ``work_mode`` 下已存在同名同目录的可见项目。

    目录本身可被多个项目复用,只有「同名 + 同目录 + 可见」才算重复创建同一个
    项目:创建、重命名、恢复路径都会抛本异常,避免侧边栏出现两条无法区分的
    条目。名称不同时复用目录不冲突。
    """


class ProjectNameConflict(Exception):
    """Legacy 名称冲突异常,保留以兼容既有 import。

    项目名已不再要求唯一:创建/重命名/恢复均不再抛出本异常,同名项目靠
    ``project_id`` 与各自的 ``project_dir`` 区分。
    """


def _gen_unique_project_id(existing_projects: list[dict[str, Any]]) -> str:
    """生成不与现有 ``project_id`` 冲突的 ID(须在文件锁内调用)。

    32 位熵下碰撞概率极低,此处查重+重生成仅为万无一失。
    """
    existing_ids = {p.get("project_id") for p in existing_projects}
    new_id = _gen_project_id()
    while new_id in existing_ids:
        new_id = _gen_project_id()
    return new_id


# 文件系统非法字符(Windows 禁止出现在目录名中;其他平台同样拒绝以保证跨平台一致)
_DIR_ILLEGAL_CHARS = frozenset('<>:"/\\|?*')
# Windows 保留设备名,不能作为目录名
_DIR_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def sanitize_project_dir_name(name: str, *, max_len: int = 80) -> str:
    """Turn an arbitrary prompt/title into a safe directory basename.

    Collapses newlines/control chars, strips Windows-illegal path characters,
    and truncates. Never raises — returns ``\"project\"`` if nothing usable remains.
    """
    import re

    s = str(name or "")
    # Prefer the first non-empty line (paste often includes a label + body).
    for line in s.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = line.strip()
        if line:
            s = line
            break
    else:
        s = s.strip()
    s = re.sub(r"[\x00-\x1f\x7f]", " ", s)
    for ch in _DIR_ILLEGAL_CHARS:
        s = s.replace(ch, " ")
    s = re.sub(r"\s+", " ", s).strip(" .")
    if len(s) > max_len:
        s = s[:max_len].rstrip(" .")
    upper = s.upper().rstrip(".")
    if not s or all(c in " ." for c in s) or upper in _DIR_RESERVED_NAMES:
        return "project"
    return s


def validate_project_dir_name(name: str) -> str:
    """校验项目名能否作为目录名;含非法字符或为保留名时抛 ``ValueError``。

    不对名称做任何转换(用户选择"拒绝创建"策略),仅校验。
    中文名 / 空格 / Unicode 字母数字均允许(各主流文件系统均支持)。

    Raises:
        ValueError: 名称含文件系统非法字符、为 Windows 保留设备名、
            全为点/空格、或长度超过 200 字符。
    """
    s = str(name or "").strip()
    if not s:
        raise ValueError("project name is required")
    if any(ord(c) < 32 or c == "\x7f" for c in s):
        raise ValueError(
            "project name contains control characters (newlines/tabs) "
            "which are illegal in directory names"
        )
    bad = _DIR_ILLEGAL_CHARS.intersection(s)
    if bad:
        raise ValueError(
            f"project name contains illegal characters for directory name: {''.join(sorted(bad))}"
        )
    upper = s.upper().rstrip(".")
    if upper in _DIR_RESERVED_NAMES:
        raise ValueError(f"project name is a reserved device name: {s}")
    if all(c in " ." for c in s):
        raise ValueError("project name must not be all dots or spaces")
    if len(s) > 200:
        raise ValueError("project name is too long for directory name (max 200)")
    return s


def resolve_default_project_dir(
    name: str, work_mode: str = DEFAULT_WEB_WORK_MODE
) -> str:
    """根据项目名 + work_mode 在默认工作区下生成工作目录绝对路径。

    创建项目未指定 ``project_dir`` 时,在
    ``~/.jiuwenswarm/agent/workspace/{code|work}/{name}`` 下按项目名生成工作目录。
    ``code`` 与 ``work`` 模式使用不同子目录,使默认创建路径与跨模式项目隔离
    目标一致,避免同名 code/work 项目默认创建落到同一路径。

    调用方负责 ``mkdir``;本函数仅返回路径并校验名称合法性。

    Args:
        name: 项目展示名(已 strip)。
        work_mode: 工作模式,``"code"`` / ``"work"``(非法值兜底为 ``"work"``)。
            默认 ``"work"`` 保持与旧调用方兼容。

    Returns:
        工作目录绝对路径字符串。

    Raises:
        ValueError: 名称含文件系统非法字符(详见 :func:`validate_project_dir_name`)。
    """
    dir_name = validate_project_dir_name(name)
    mode = _normalize_work_mode_value(work_mode)
    return str(get_agent_root_dir() / "workspace" / mode / dir_name)


def create_project(
    name: str,
    project_dir: str,
    work_mode: str = DEFAULT_WEB_WORK_MODE,
) -> Project:
    """新建项目并持久化(不做 ``project_dir`` 去重,供内部/测试使用)。

    ``project_id`` 在锁内查重+重生成,避免碰撞。生产路径请用
    :func:`create_project_checked`(原子完成查重/恢复/新建,无 TOCTOU 窗口)。

    Args:
        name: 项目展示名(已 strip)。
        project_dir: 项目目录绝对路径。
        work_mode: 工作模式,``"code"`` / ``"work"``(非法值兜底为 ``"work"``)。
            默认 ``"work"`` 保持与旧调用方兼容。
    """
    mode = _normalize_work_mode_value(work_mode)

    def _do(projects: list[dict[str, Any]]) -> Project:
        now = _now()
        proj = Project(
            project_id=_gen_unique_project_id(projects),
            name=name,
            project_dir=project_dir,
            created_at=now,
            updated_at=now,
            work_mode=mode,
        )
        projects.append(proj.to_dict())
        return proj

    return _mutate(_do)


def _find_visible_same_name_same_dir(
    projects: list[dict[str, Any]],
    name: str,
    project_dir: str,
    mode: str,
    exclude_id: str,
) -> dict[str, Any] | None:
    """Return a visible project in ``mode`` that already owns ``name`` + ``project_dir``.

    Used by rename/restore to keep the invariant enforced on create: a visible
    project and another visible project must not share both name and directory,
    otherwise the sidebar shows two entries that cannot be told apart.
    """
    if not project_dir:
        return None
    norm = _normalize_path_for_match(project_dir)
    for p in projects:
        if p.get("project_id") == exclude_id:
            continue
        if p.get("hidden") or _wm(p) != mode:
            continue
        if p.get("name") != name:
            continue
        pdir = p.get("project_dir") or ""
        if pdir and _normalize_path_for_match(pdir) == norm:
            return p
    return None


def create_project_checked(
    name: str,
    project_dir: str,
    work_mode: str = DEFAULT_WEB_WORK_MODE,
    *,
    additional_dirs: list[str] | None = None,
) -> tuple[Project, bool]:
    """原子创建或恢复项目；项目名可与已有项目重复,目录可复用。

    项目名:同 ``work_mode`` 下的同名不同目录项目可共存,靠 ``project_id`` 区分。
    项目目录:同一 ``project_dir`` 可被不同名称的项目复用(同 ``work_mode`` 内也是),
    此时新建一个独立项目——目录只是工作区,归属始终由 ``project_id`` 决定。

    - ``project_dir`` 为空时:跳过路径匹配/恢复,直接新建(允许多个空路径项目,
      靠 ``project_id`` + ``name`` + ``work_mode`` 区分,会话按 ``project_id`` 归属);
    - ``project_dir`` 非空时先收集同 work_mode、同目录的全部项目(含隐藏),
      再按名字分三类判断——目录复用后同目录可能同时存在多个项目,不能只看
      第一个匹配项;
    - 其中存在**可见的同名同目录项目** → 抛 :class:`ProjectDirConflict`
      (同一项目重复创建,无意义且无法在侧边栏区分);
    - 其中存在**已移除(隐藏)的同名同目录项目** → 恢复原项目(``restored=True``),
      让移除后重建能找回原项目的会话;
    - 同目录下只有其他名字的项目 → 复用该目录,新建项目;
    - ``name`` 含文件系统非法字符 / 为保留设备名 → 抛 ``ValueError``。

    整个操作在单次 ``_mutate`` 内完成,查重与写入同锁,无 check-then-use 窗口。

    Args:
        name: 项目展示名(已 strip)。
        project_dir: 项目目录绝对路径。
        work_mode: 工作模式,``"code"`` / ``"work"``(非法值兜底为 ``"work"``)。
            默认 ``"work"`` 保持与旧调用方兼容(旧数据绝大多数为 work 模式)。
    """
    # 统一校验 name 可作为目录名(所有创建入口的兜底,含非法字符/保留名时抛 ValueError)
    validate_project_dir_name(name)
    mode = _normalize_work_mode_value(work_mode)

    def _do(projects: list[dict[str, Any]]) -> tuple[Project, bool]:
        # 空 project_dir: 不做路径匹配/恢复,直接走新建分支(允许多个空路径项目)
        same_dir: list[dict[str, Any]] = []
        if project_dir:
            norm_pd = _normalize_path_for_match(project_dir)
            for p in projects:
                pdir = p.get("project_dir") or ""
                if not pdir:
                    continue
                # 同 work_mode + 规范化路径匹配（含隐藏项目，用于移除后重建恢复）
                if (
                    _wm(p) == mode
                    and _normalize_path_for_match(pdir) == norm_pd
                ):
                    same_dir.append(p)

        # 目录可被多个项目复用,因此命中同目录的项目可能不止一个;必须按名字
        # 挑出同名项再判断,否则「目录里已有差名项目」会让后面同名项目的
        # 恢复/冲突判断被跳过。
        same_name = [p for p in same_dir if p.get("name") == name]

        # 名称唯一性不约束:同名不同目录项目可共存,靠 project_id 区分。
        # 「同目录 + 同名 + 未移除」才是重复创建同一个项目,仍然拒绝,
        # 避免侧边栏出现两条无法区分的同名同目录项。
        visible = [p for p in same_name if not p.get("hidden")]
        if visible:
            raise ProjectDirConflict(project_dir)

        # 已移除的同名同目录项目 → 恢复原项目,让移除后重建能找回原有会话。
        # 同目录但改名则视为复用目录,继续走新建分支(旧项目保持隐藏)。
        hidden = [p for p in same_name if p.get("hidden")]
        if hidden:
            target = hidden[0]
            target["hidden"] = False
            if additional_dirs is not None:
                target["additional_dirs"] = _distinct_additional_dirs(project_dir, additional_dirs)
            target["updated_at"] = _now()
            return Project.from_dict(target), True

        # 无匹配或复用已有目录 → 新建
        now = _now()
        proj = Project(
            project_id=_gen_unique_project_id(projects),
            name=name,
            project_dir=project_dir,
            created_at=now,
            updated_at=now,
            work_mode=mode,
            additional_dirs=_distinct_additional_dirs(project_dir, additional_dirs or []),
        )
        projects.append(proj.to_dict())
        return proj, False

    return _mutate(_do)


def save_project(project: Project) -> Project:
    """更新已有项目(upsert: 按 project_id 匹配,命中则替换,未命中则追加)。

    刷新 ``updated_at``。调用方通常先 ``get_project_by_id`` 确认存在后再调用。
    """
    def _do(projects: list[dict[str, Any]]) -> Project:
        d = project.to_dict()
        d["updated_at"] = _now()
        for i, p in enumerate(projects):
            if p.get("project_id") == project.project_id:
                projects[i] = d
                return project
        projects.append(d)
        return project

    return _mutate(_do)


def update_project_git(project: Project) -> None:
    """Save only the Git snapshot for the directory that was probed."""
    def _do(projects: list[dict[str, Any]]) -> None:
        for record in projects:
            if record.get("project_id") == project.project_id and record.get("project_dir") == project.project_dir:
                record["git"] = project.git
                record["updated_at"] = _now()
                break

    _mutate(_do)


def set_project_pinned(project_id: str, pinned: bool) -> Project | None:
    """Update pin state without overwriting concurrent directory edits."""
    def _do(projects: list[dict[str, Any]]) -> Project | None:
        for record in projects:
            if record.get("project_id") == project_id and not record.get("hidden"):
                record["pinned"] = pinned
                if not pinned:
                    record["pin_order"] = 0
                record["updated_at"] = _now()
                return Project.from_dict(record)
        return None

    return _mutate(_do)


def _distinct_additional_dirs(primary: str, directories: list[str]) -> list[str]:
    seen = {_normalize_path_for_match(primary)} if primary else set()
    result = []
    for directory in directories:
        directory = str(directory)
        key = _normalize_path_for_match(directory)
        if key not in seen:
            seen.add(key)
            result.append(directory)
    return result


def project_workspace_snapshot(project: Project) -> dict[str, Any]:
    """Capture the saved order, including any folder currently offline."""
    return {"cwd": project.project_dir, "workspace_roots": [project.project_dir, *project.additional_dirs]}


def project_directories(project: Project) -> list[dict[str, Any]]:
    """Describe project directories using the same order as the execution scope."""
    primary = project.project_dir
    paths = ([primary] if primary else []) + project.additional_dirs
    directories = []
    seen: set[str] = set()
    for path in paths:
        canonical = _normalize_path_for_match(os.path.realpath(path))
        if canonical in seen:
            continue
        seen.add(canonical)
        available = os.path.isdir(path)
        directories.append({
            "directory_id": uuid5(NAMESPACE_URL, f"{project.project_id}/{canonical}").hex,
            "path": path,
            "name": Path(path).name or path,
            "is_primary": path == primary,
            "available": available,
        })
    return directories


class ProjectRevisionConflict(Exception):
    """The project changed after its editor opened."""


def rename_project(
    project_id: str,
    name: str,
    *,
    additional_dirs: list[str] | None = None,
    project_dir: str | None = None,
    expected_updated_at: float | None = None,
    expected_revision: str | None = None,
) -> Project | None:
    """原子地重命名项目(锁内完成名称冲突检测与写入,关闭 TOCTOU 窗口)。

    项目名不要求唯一:同 ``work_mode`` 下允许重命名为其他项目已使用的名称
    (同名项目靠 ``project_id`` 与各自的 ``project_dir`` 区分)。
    但可见项目不能改名成「同 ``work_mode`` + 同目录 + 同名」,否则与
    ``create_project_checked`` 拒绝的重复项目无法区分,此时抛
    :class:`ProjectDirConflict`。
    ``name`` 含文件系统非法字符 / 为保留设备名时抛 ``ValueError``。
    项目不存在时返回 ``None``(调用方通常已预检存在性)。
    """
    # 统一校验 name 可作为目录名(含非法字符/保留名时抛 ValueError)
    validate_project_dir_name(name)

    def _do(projects: list[dict[str, Any]]) -> Project | None:
        target = None
        for p in projects:
            if p.get("project_id") == project_id:
                target = p
                break
        if target is None:
            return None
        if expected_updated_at is not None and float(target.get("updated_at", 0)) != expected_updated_at:
            raise ProjectRevisionConflict(project_id)
        if expected_revision is not None and Project.from_dict(target).edit_revision != expected_revision:
            raise ProjectRevisionConflict(project_id)
        new_dir = str(project_dir) if project_dir is not None else target.get("project_dir") or ""
        directory_changed = new_dir != (target.get("project_dir") or "")
        if not target.get("hidden"):
            duplicate = _find_visible_same_name_same_dir(
                projects,
                name,
                new_dir,
                _wm(target),
                project_id,
            )
            if duplicate is not None:
                raise ProjectDirConflict(new_dir)
        if directory_changed:
            target["work_mode"] = _wm(target)
            target["project_dir"] = new_dir
            target["git"] = {}
        target["name"] = name
        if directory_changed or additional_dirs is not None:
            directories = target.get("additional_dirs", []) if additional_dirs is None else additional_dirs
            target["additional_dirs"] = _distinct_additional_dirs(target.get("project_dir", ""), directories)
        target["updated_at"] = _now()
        return Project.from_dict(target)

    return _mutate(_do)


def restore_project(project_id: str) -> Project | None:
    """原子地恢复已软删除项目(锁内完成写入,关闭 TOCTOU 窗口)。

    项目名不要求唯一,恢复不改变 ``name`` / ``project_dir``;但恢复后若同
    ``work_mode`` 下已存在同名同目录的可见项目,会制造两条无法区分的条目,
    此时抛 :class:`ProjectDirConflict`(由调用方决定提示或回退)。
    项目不存在或已是可见时返回 ``None``(调用方通常已预检存在性与隐藏状态)。
    """
    def _do(projects: list[dict[str, Any]]) -> Project | None:
        target = None
        for p in projects:
            if p.get("project_id") == project_id:
                target = p
                break
        if target is None:
            return None
        if not target.get("hidden"):
            return None
        duplicate = _find_visible_same_name_same_dir(
            projects,
            target.get("name") or "",
            target.get("project_dir") or "",
            _wm(target),
            project_id,
        )
        if duplicate is not None:
            raise ProjectDirConflict(target.get("project_dir") or "")
        target["hidden"] = False
        target["updated_at"] = _now()
        return Project.from_dict(target)

    return _mutate(_do, skip_unchanged=True)


def hide_project(project_id: str) -> Project | None:
    """原子地隐藏(软删除)项目(锁内完成 hidden 翻转与置顶取消,关闭 TOCTOU 窗口)。

    项目不存在或已是隐藏时返回 ``None``(调用方通常已预检存在性与可见状态)。
    隐藏时自动取消置顶(``pinned=False``, ``pin_order=0``)。
    """
    def _do(projects: list[dict[str, Any]]) -> Project | None:
        target = None
        for p in projects:
            if p.get("project_id") == project_id:
                target = p
                break
        if target is None:
            return None
        if target.get("hidden"):
            return None
        target["hidden"] = True
        # 隐藏项目自动取消置顶: 隐藏项目不应出现在置顶区
        if target.get("pinned"):
            target["pinned"] = False
            target["pin_order"] = 0
        target["updated_at"] = _now()
        return Project.from_dict(target)

    return _mutate(_do)


def purge_project(project_id: str) -> bool:
    """Remove a project created by an uncommitted server transaction.

    User-facing deletion remains soft deletion through :func:`hide_project`.
    This primitive is intentionally reserved for rollback before a project has
    ever been returned to a client.
    """
    def _do(projects: list[dict[str, Any]]) -> bool:
        original_count = len(projects)
        projects[:] = [
            project
            for project in projects
            if str(project.get("project_id") or "") != project_id
        ]
        return len(projects) != original_count

    return _mutate(_do)


def reindex_project_pin_orders() -> None:
    """对所有置顶(pinned=True)项目紧凑重编号为 1..N,消除间隙。

    按 ``pin_order`` 升序稳定排序后重新分配 1..N;非置顶项目置 ``pin_order=0``。
    保证反复置顶/取消后 ``pin_order`` 不会无限增长。
    """
    def _do(projects: list[dict[str, Any]]) -> None:
        pinned = [p for p in projects if p.get("pinned")]
        pinned.sort(key=lambda p: p.get("pin_order", 0))
        for idx, p in enumerate(pinned, start=1):
            p["pin_order"] = idx
            p["updated_at"] = _now()
        for p in projects:
            if not p.get("pinned"):
                p["pin_order"] = 0

    _mutate(_do)


def invalidate_cache() -> None:
    """清空进程内缓存(测试/特殊场景使用;正常流程下写操作会自动刷新缓存)。"""
    global _CACHE
    with _CACHE_LOCK:
        _CACHE = None


def find_or_create_code_project_for_dir(project_dir: str) -> Project | None:
    """TUI 前置归属解析:按 ``work_mode="code"`` 查找/创建目录对应的 code 项目。

    TUI 请求只携带 ``project_dir``/cwd,不携带真实 ``project_id``;而
    ``resolve_session_project_binding`` 会拒绝"仅传 project_dir 无真实
    project_id"的请求。因此 TUI 入口必须先固定 ``work_mode="code"`` 解析或
    创建 code 项目,再把真实 ``project_id`` 注入 ``session.create``。

    项目名不要求唯一,同名不同目录的 code 项目可以共存,无需为冲突加后缀。

    Args:
        project_dir: 候选项目目录;必须为非空绝对路径,否则返回 ``None``。

    Returns:
        解析/创建得到的 ``Project``;``project_dir`` 不可用时返回 ``None``。

    Raises:
        创建失败时向上抛出(目录冲突/非法名等),由调用方决定回退策略。
    """
    pd = str(project_dir or "").strip()
    if not pd or not os.path.isabs(pd):
        return None

    proj = get_project_by_dir_and_mode(
        pd, DEFAULT_TUI_WORK_MODE, cache_bust=True,
    )
    if proj is not None:
        return proj

    name = os.path.basename(pd.rstrip("/\\")) or "untitled"
    proj, restored = create_project_checked(
        name=name, project_dir=pd, work_mode=DEFAULT_TUI_WORK_MODE,
    )
    # TUI 会为当前工作目录隐式登记 code 项目。这不是用户显式创建项目的操作，
    # 因此只刷新 Git 快照，不得在空目录中自动执行 git init。
    from jiuwenswarm.server.runtime.session.project_git import get_project_git_service
    try:
        get_project_git_service().probe(proj)
    except Exception:  # noqa: BLE001
        logger.debug(
            "[ProjectStore] git probe failed for dir=%s restored=%s",
            pd, restored, exc_info=True,
        )
    return proj


def find_or_create_code_project_for_tui_params(params: dict[str, Any]) -> Project | None:
    """Find or create the code project for TUI session params."""
    if not isinstance(params, dict):
        return None
    candidate_dir = str(params.get("project_dir") or params.get("cwd") or "").strip()
    if not candidate_dir:
        return None
    return find_or_create_code_project_for_dir(candidate_dir)

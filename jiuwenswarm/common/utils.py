import atexit
import functools
# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Path management for JiuWenSwarm.

根目录见 ``JIUWENSWARM_DATA_DIR``（默认 ``~/.jiuwenswarm``；可由环境变量 ``JIUWENSWARM_DATA_DIR`` 指定绝对路径）。

Runtime layout:
- <root>/config/config.yaml
- <root>/config/.env
- <root>/agent/home
- <root>/agent/jiuwenclaw_workspace（DeepAgent 标准工作空间）
  - memory/
  - skills/
  - todo/
  - messages/
  - agents/
  - AGENT.md
  - IDENTITY.md
  - SOUL.md
  - HEARTBEAT.md
  - USER.md
- <root>/agent/sessions
- <root>/agent/.checkpoint
- <root>/agent/.logs（gateway.log / channel.log / agent_server.log / full.log）

内置模板位于包内 ``jiuwenswarm/resources/``（含 ``agent/`` 下各技能模板以及 ``skills_state.json``）。
"""

import asyncio
import copy
import ctypes
import json
import os
import re
import stat
import sys
import datetime
import shutil
import socket
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Hashable
from pathlib import Path
from dataclasses import dataclass, replace
from typing import Any, Literal, Optional
import logging
import queue as _queue
from jiuwenswarm.common.log_context import NO_SESSION_ID, current_log_session_id
from logging.handlers import BaseRotatingHandler, QueueHandler, QueueListener
from collections import OrderedDict
import yaml
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

from jiuwenswarm.edition import is_enterprise
from jiuwenswarm.common.path_provider import (
    PathCategory,
    current_path_context,
    get_path_provider,
)

# 尝试导入 pythonjsonlogger（用于 JSON 格式化输出，缺失时优雅降级为文本 Formatter）
try:
    from pythonjsonlogger import jsonlogger
except ImportError:
    jsonlogger = None

# read_file 工具：False 时不把图片字节注入主模型对话，改走 image_reading / VQA 等视觉工具。
# 仅用于无请求模型上下文的旁路装配（wiki_tools / auto_memory extraction_runner）；
# 主链路（deep/code/flash adapter）按当前模型能力逐请求解析，不读这个常量。
DEFAULT_ENABLE_READ_IMAGE_MULTIMODAL: bool = False

_LOG_FILE_MAX_BYTES = 20 * 1024 * 1024
_LOG_FILE_BACKUP_COUNT = 20


@dataclass
class CopyDiffResult:
    """Result of copy operation with diff tracking."""
    added_dirs: list[str]
    added_files: list[str]
    overwritten_files: list[str]


class TrackCopyDiff:
    """上下文管理器：自动追踪拷贝前后差异。

    支持文件和目录两种模式：
        # 目录模式（默认）
        with TrackCopyDiff(dest=dst_dir) as diff:
            shutil.copytree(src_dir, dst_dir)

        # 文件模式
        with TrackCopyDiff(dest=dst_file, is_file=True) as diff:
            shutil.copy2(src_file, dst_file)

        # 累积多次结果
        cumulative_diff = CopyDiffResult([], [], [])
        with TrackCopyDiff(dest=dst_dir1, cumulative=cumulative_diff):
            shutil.copytree(src1, dst_dir1)
        with TrackCopyDiff(dest=dst_dir2, cumulative=cumulative_diff):
            shutil.copytree(src2, dst_dir2)

        # overwrite 模式不统计差异
        with TrackCopyDiff(dest=dst_dir, overwrite=True) as diff:
            shutil.copytree(src_dir, dst_dir)

    追踪内容:
    - added_dirs: 新增文件所在的父目录列表（目录模式）
    - added_files: 新增的文件列表
    - overwritten_files: 被覆盖的文件列表（时间戳变化）
    """

    def __init__(
        self,
        dest: Path,
        cumulative: Optional[CopyDiffResult] = None,
        is_file: bool = False,
        overwrite: bool = False,
    ):
        self.dest = dest
        self.overwrite = overwrite
        self.before_files: dict[str, float] = {}
        self._is_file_mode = is_file
        self.diff = cumulative if cumulative else CopyDiffResult([], [], [])

    def __enter__(self) -> CopyDiffResult:
        # overwrite 模式不追踪
        if self.overwrite:
            return self.diff

        # 文件模式：只记录目标文件状态
        if self._is_file_mode:
            if self.dest.exists() and self.dest.is_file():
                self.before_files[""] = self.dest.stat().st_mtime
            return self.diff

        # 目录模式：记录目标目录文件状态
        if self.dest.exists():
            for f in self.dest.rglob("*"):
                if f.is_file():
                    full_path = str(f)
                    self.before_files[full_path] = f.stat().st_mtime
        return self.diff

    def __exit__(self, exc_type, exc_val, exc_tb):
        # overwrite 模式不追踪差异
        if self.overwrite:
            return False

        # 文件模式：统计单个文件变化
        if self._is_file_mode:
            if self.dest.exists() and self.dest.is_file():
                mtime = self.dest.stat().st_mtime
                if "" not in self.before_files:
                    # 新增文件
                    self.diff.added_files.append(str(self.dest))
                elif mtime != self.before_files[""]:
                    # 文件被覆盖
                    self.diff.overwritten_files.append(str(self.dest))
            return False

        # 目录模式：对比差异
        added_files: list[str] = []
        overwritten_files: list[str] = []
        added_dirs: set[str] = set()

        if self.dest.exists():
            for f in self.dest.rglob("*"):
                if f.is_file():
                    full_path = str(f)
                    mtime = f.stat().st_mtime
                    if full_path not in self.before_files:
                        # 新增文件
                        added_files.append(full_path)
                        # 父目录也使用全路径（与其他字段保持一致）
                        added_dirs.add(str(f.parent))
                    elif mtime != self.before_files[full_path]:
                        # 文件被覆盖（时间戳变化）
                        overwritten_files.append(full_path)

        # 累积到现有结果（而非替换）
        self.diff.added_dirs = sorted(set(self.diff.added_dirs) | added_dirs)
        self.diff.added_files = sorted(set(self.diff.added_files) | set(added_files))
        self.diff.overwritten_files = sorted(
            set(self.diff.overwritten_files) | set(overwritten_files)
        )
        return False  # 不抑制异常


@dataclass
class LoggingLevels:
    """Container for logging level configuration."""
    logger: int
    console: int
    gateway: int
    channel: int
    agent_server: int
    full: int


class SafeRotatingFileHandler(BaseRotatingHandler):
    """Safe rotating file handler"""

    def __init__(self, filename, maxBytes=0, backupCount=0, encoding=None,
                 delay=False, errors=None):
        """Initialize the handler."""
        super().__init__(filename, 'a', encoding, errors)
        self.max_bytes = maxBytes
        self.backup_count = backupCount
        self._current_filename = filename

        if delay:
            self.stream = None

    def shouldRollover(self, record):
        """
        Determine if rollover should occur.

        Returns True if the log file size exceeds maxBytes.
        """
        if self.stream is None:
            return False
        if self.max_bytes > 0:
            msg = "%s\n" % self.format(record)
            self.stream.seek(0, 2)  # Seek to end of file
            if self.stream.tell() + len(msg) >= self.max_bytes:
                return True
        return False

    def doRollover(self):
        """
        Perform log rotation to keep app.log as the active log file.
        """
        base_path = Path(self.baseFilename)

        timestamp = datetime.datetime.now(tz=datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
        backup_filename = base_path.parent / f"{base_path.stem}_{timestamp}{base_path.suffix}"

        try:
            if base_path.exists():
                shutil.copy2(base_path, backup_filename)
        except OSError as e:
            print(f"WARNING: Could not copy log file to backup: {e}", file=sys.stderr)

        # Clean up old backup files
        self._cleanup_old_backups()

        try:
            if self.stream:
                self.stream.seek(0)  # Seek to beginning
                self.stream.truncate(0)  # Truncate to 0 bytes
        except OSError as e:
            print(f"WARNING: Could not truncate log file: {e}", file=sys.stderr)

    def _cleanup_old_backups(self):
        """
        Remove old backup files if they exceed backupCount.

        Backup files are sorted by modification time (oldest first).
        """
        if self.backup_count <= 0:
            return

        try:
            base_path = Path(self.baseFilename)
            log_dir = base_path.parent

            backup_files = []
            for f in log_dir.glob(f"{base_path.stem}_*{base_path.suffix}"):
                if f.is_file() and f != base_path:
                    backup_files.append(f)

            # Sort by modification time (oldest first)
            backup_files.sort(key=lambda x: x.stat().st_mtime)

            # Remove excess files
            files_to_delete = len(backup_files) - self.backup_count
            if files_to_delete > 0:
                for f in backup_files[:files_to_delete]:
                    try:
                        f.unlink()
                    except OSError as e:
                        print(f"WARNING: Could not delete old log file {f}: {e}", file=sys.stderr)
        except Exception as e:
            print(f"WARNING: Error during backup cleanup: {e}", file=sys.stderr)


def _parse_log_level(name: str, default: int = logging.INFO) -> int:
    """Parse level name to logging module constant."""
    if not name or not isinstance(name, str):
        return default
    return getattr(logging, name.strip().upper(), default)


def _log_component_from_logger_name(name: str) -> str:
    """按 ``logging.getLogger(__name__)`` 的 logger 名划分 gateway / channel / agent_server / permissions（含 security）。"""
    if name.startswith("jiuwenswarm.channels"):
        return "channel"
    if name.startswith("jiuwenswarm.agents.harness.common.rails.permissions"):
        return "permissions"
    if name.startswith("openjiuwen.harness.security") or name.startswith("openjiuwen.harness.rails.security"):
        return "permissions"
    # W1a: agent_shield 判定日志进 permissions.log（permission.engine.decision / manager.*）
    if name.startswith("agent_shield"):
        return "permissions"
    if name.startswith("jiuwenswarm.agents") or name.startswith("jiuwenswarm.server"):
        return "agent_server"
    return "gateway"


class _ComponentNameFilter(logging.Filter):
    """仅放行指定组件（由 logger 名判定）的日志记录。"""

    def __init__(self, component: str) -> None:
        super().__init__()
        self.component = component

    def filter(self, record: logging.LogRecord) -> bool:
        return _log_component_from_logger_name(record.name) == self.component


def _is_diagnosis_record(record: logging.LogRecord) -> bool:
    """诊断日志判定：request_id 前缀（Gateway/AgentServer 跨进程一致）或
    诊断模块 logger 名（覆盖落盘/配置类无 request_id 的日志）。"""
    rid = getattr(record, "request_id", "")
    if isinstance(rid, str) and rid.startswith("diagnosis-"):
        return True
    return record.name.startswith("jiuwenswarm.observability.diagnosis")


class _DiagnosisLogFilter(logging.Filter):
    """按 include 参数放行或排除诊断日志（用于 diagnosis.log 与主日志隔离）。"""

    def __init__(self, *, include: bool) -> None:
        super().__init__()
        self.include = include

    def filter(self, record: logging.LogRecord) -> bool:
        return _is_diagnosis_record(record) == self.include


class _CompositeFilter(logging.Filter):
    """组合过滤器：filters 任一通过 + excludes 全部通过才放行"""

    def __init__(
        self,
        filters: list[logging.Filter],
        *excludes: logging.Filter,
    ) -> None:
        super().__init__()
        self.filters = filters
        self.excludes = excludes

    def filter(self, record: logging.LogRecord) -> bool:
        if not any(f.filter(record) for f in self.filters):
            return False
        return all(f.filter(record) for f in self.excludes)


# ---------------------------------------------------------------------------
# Sparse-override config merge utilities
# ---------------------------------------------------------------------------

def merge_template_with_override(
    template: dict[str, Any],
    override: dict[str, Any],
) -> dict[str, Any]:
    """模板默认值 + 用户 override；用户键覆盖模板。

    - override 中独有的顶层键**不会保留**，会被清理（与 migrate_config_from_template
      的 Remove 规则一致）。
    - 例外：``sandbox.<launcher_type>`` 插件参数块（键名由插件定义，模板无法预知）
      按当前 ``sandbox.launcher_type`` 保留。
    - 深度递归（上限 4 层）。
    """
    return _deep_merge(template, override, depth=0)


def active_sandbox_launcher_block(
    parent_key: str,
    override: dict[str, Any],
) -> str | None:
    """返回需要保留的 ``sandbox.<launcher_type>`` 插件参数块键名。

    ``sandbox.<launcher_type>`` 的键名由插件自定义、模板无法预知；如果按
    "override 独有键一律剔除"的规则处理，插件参数会在启动清理 / 运行时合并时
    被静默丢弃。因此只在 ``launcher_type`` 指向非内置载体且该键确实是 dict 时保留。
    """
    if parent_key != "sandbox" or not isinstance(override, dict):
        return None
    launcher = str(override.get("launcher_type") or "").strip().lower()
    if not launcher or launcher == "pre_deploy":
        return None
    return launcher if isinstance(override.get(launcher), dict) else None


def _deep_merge(
    template: dict[str, Any],
    override: dict[str, Any],
    depth: int = 0,
    parent_key: str = "",
) -> dict[str, Any]:
    """Recursively merge template with user override, cleaning deprecated fields.

    Rules:
    - Add: fields only in template → use template value
    - Keep: override values for fields that exist in template (preserve user settings)
    - Remove: fields only in override (deprecated config, cleanup)
    - Keep: ``sandbox.<launcher_type>`` 插件参数块（见 active_sandbox_launcher_block）
    - Max recursion depth: 4
    """
    if depth >= 4:
        return override

    result: dict[str, Any] = {}

    for key, tmpl_val in template.items():
        if key not in override:
            result[key] = copy.deepcopy(tmpl_val)
        elif isinstance(tmpl_val, dict) and isinstance(override.get(key), dict):
            # 模板空表（如 permissions.agents: {}）表示开放分桶，保留用户键。
            if not tmpl_val:
                result[key] = copy.deepcopy(override[key])
            else:
                result[key] = _deep_merge(tmpl_val, override[key], depth + 1, key)
        else:
            result[key] = override[key]

    launcher_block = active_sandbox_launcher_block(parent_key, override)
    if launcher_block and launcher_block not in template:
        result[launcher_block] = copy.deepcopy(override[launcher_block])

    return result


def fill_template_defaults(
    target: dict[str, Any],
    template: dict[str, Any],
    depth: int = 0,
) -> dict[str, Any]:
    """模板补缺型合并：以 target 为主体，模板仅补全 target 缺失的键。

    与 merge_template_with_override 不同：
    - target 独有的键（模板中没有）**原样保留**，不做清理；
    - target 显式设置的值不被模板覆盖；
    - 双方均为 dict 的键递归补缺（上限 4 层，与 merge_template_with_override 一致）。
    适用于外部传入的稀疏配置（如企业同步 spec.config）：补齐模板默认值
    （如 react.subagents）且不丢弃外部配置的任何键。
    """
    if depth >= 4:
        return target
    # Copy each branch once. Recursing into an already deep-copied mapping would
    # copy every descendant again at each level. Keep YAML aliases in separate
    # template branches independent even if they share the same source mapping.
    result = copy.copy(target)
    memo = {}
    for key, value in target.items():
        if isinstance(value, dict) and isinstance(template.get(key), dict) and depth < 3:
            result[key] = fill_template_defaults(value, template[key], depth + 1)
        else:
            result[key] = copy.deepcopy(value, memo)
    for key, tmpl_val in template.items():
        if key not in result:
            result[key] = copy.deepcopy(tmpl_val)
    return result


def load_yaml_dict(path: Path) -> dict[str, Any]:
    """安全读取 YAML 字典；缺失或非映射返回空字典，解析错误仍抛出。"""
    # 直接使用安全 C 解析器，避免通用反序列化入口；无 C 扩展时回退安全接口。
    loader_class = getattr(yaml, "CSafeLoader", None)
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        if loader_class is None:
            data = yaml.safe_load(f)
        else:
            loader = loader_class(f)
            try:
                data = loader.get_single_data()
            finally:
                loader.dispose()
    return data if isinstance(data, dict) else {}


def resolve_shipped_template_config_path() -> Path:
    """包内 shipped 模板：jiuwenswarm/resources/config.yaml。"""
    return Path(__file__).resolve().parent.parent / "resources" / "config.yaml"


def _read_template_version_value(template_path: Path) -> Any:
    """读取模板 config.yaml 顶层的 ``version``（缺省 ``1.0``）。"""
    if not template_path.exists():
        return 1.0
    try:
        rt = YAML()
        rt.preserve_quotes = True
        with open(template_path, "r", encoding="utf-8") as f:
            tpl = rt.load(f)
        if isinstance(tpl, dict) and tpl.get("version") is not None:
            return tpl["version"]
    except OSError as e:
        logger.warning("Failed to read template version from %s: %s", template_path, e)
    return 1.0


def _write_initial_user_override_config(template_src: Path, dest: Path) -> None:
    """首次初始化用户目录时写入稀疏 override（仅 ``version``，取自模板）。"""
    version_val = _read_template_version_value(template_src)
    rt = YAML()
    rt.preserve_quotes = True
    rt.default_flow_style = False
    rt.indent(mapping=2, sequence=4, offset=2)
    rt.width = 4096
    data = CommentedMap()
    data["version"] = version_val
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8") as f:
        rt.dump(data, f)


def migrate_legacy_user_config_if_needed() -> None:
    """无 ``version`` 的旧版完整 config 迁移为稀疏 override：仅保留 permissions + version。

    已有 ``version`` 的用户文件不修改。
    """
    cfg_path = get_config_file()
    if not cfg_path.exists():
        return
    try:
        rt = YAML()
        rt.preserve_quotes = True
        rt.default_flow_style = False
        rt.indent(mapping=2, sequence=4, offset=2)
        rt.width = 4096
        with open(cfg_path, "r", encoding="utf-8") as f:
            data = rt.load(f)
        if data is None:
            data = {}
        if not isinstance(data, dict):
            return
        ver = data.get("version")
        if ver is not None and str(ver).strip() != "":
            return

        package_root = _find_package_root()
        tpl_file = (package_root / "resources" / "config.yaml") if package_root else None
        version_val = _read_template_version_value(tpl_file) if tpl_file else 1.0

        new_data = CommentedMap()
        new_data["version"] = version_val
        if "permissions" in data:
            new_data["permissions"] = data["permissions"]

        with open(cfg_path, "w", encoding="utf-8") as f:
            rt.dump(new_data, f)
        logger.info(
            "[jiuwenswarm] migrated legacy config.yaml to sparse override (schema version %s)",
            version_val,
        )
    except OSError as e:
        logger.warning("[jiuwenswarm] legacy config migration failed: %s", e)


def _load_logging_config_from_yaml() -> dict[str, Any]:
    """读取合并后的 logging 段（包内模板 + 用户 config.yaml override）。

    仅用于 import-time ``setup_logger`` / 无 Repository 时的回退。
    PersistentStore 权威源请走 :func:`reload_logging_levels`（storage 装配后），
    避免在 ``utils`` 导入期拉起 ``gateway`` 包造成循环导入。
    """
    try:
        template = load_yaml_dict(resolve_shipped_template_config_path())
        override = load_yaml_dict(get_config_file())
        merged = merge_template_with_override(template, override)
        raw = merged.get("logging")
        if isinstance(raw, dict):
            return raw
    except Exception as e:
        logger.warning("load logging config failed, caused by=%s", e)
    return {}


def _resolve_logging_levels(
    log_level_override: Optional[str],
) -> LoggingLevels:
    """返回日志级别配置。"""
    cfg = _load_logging_config_from_yaml()
    base = _parse_log_level(str(cfg.get("level", "INFO")))

    def _coerce(key: str) -> int:
        if key in cfg and cfg[key] is not None:
            return _parse_log_level(str(cfg[key]), base)
        return base

    console = _coerce("console_level")
    gateway = _coerce("gateway")
    channel = _coerce("channel")
    agent_server = _coerce("agent_server")
    full = _coerce("full")

    env_log_level = os.getenv("LOG_LEVEL")
    if env_log_level:
        env_level = _parse_log_level(env_log_level, console)
        console = gateway = channel = agent_server = full = env_level

    if log_level_override is not None:
        v = _parse_log_level(log_level_override)
        console = gateway = channel = agent_server = full = v
        logger_level = v
    else:
        logger_level = min(gateway, channel, agent_server, full)

    return LoggingLevels(logger_level, console, gateway, channel, agent_server, full)


_user_home: Path | None = None
_workspace_base_dir: Path | None = None


def get_user_home() -> Path:
    """Get the current user home directory.

    Priority:
    1. Cached value (if already set via set_user_home or previous call)
    2. JIUWENSWARM_HOME environment variable
    3. System default Path.home()
    """
    global _user_home
    if _user_home is not None:
        return _user_home
    env_home = os.getenv("JIUWENSWARM_HOME")
    if env_home:
        _user_home = Path(env_home)
        return _user_home
    _user_home = Path.home()
    return _user_home


def set_user_home(path: Path, initialized: bool = False) -> None:
    """Set a custom user home directory.

    After calling this function, all path getters will return paths based on the new home directory.

    Args:
        path: The new user home directory path.
        initialized: If True, skip cache reset (use when paths are already initialized elsewhere).
    """
    global _user_home, _initialized, _config_dir, _workspace_dir, _root_dir
    _user_home = Path(path)
    if initialized:
        return
    _initialized = False
    _config_dir = None
    _workspace_dir = None
    _root_dir = None


def get_user_workspace_dir() -> Path:
    """Get the user workspace directory path (~/.jiuwenswarm or custom path).

    Priority:
    1. Cached value (if already set via set_user_workspace_dir or previous call)
    2. ``JIUWENSWARM_DATA_DIR`` (or relay ``JIUWENCLAW_DATA_DIR``) for isolation
    3. get_user_home() / ".jiuwenswarm" (default instance)

    Also performs one-time migration from ~/.jiuwenclaw/ to ~/.jiuwenswarm/ if needed.
    """
    global _workspace_base_dir
    if _workspace_base_dir is not None:
        return _workspace_base_dir
    env_workspace = (
        os.getenv("JIUWENSWARM_DATA_DIR") or os.getenv("JIUWENCLAW_DATA_DIR") or ""
    ).strip()
    if env_workspace:
        _workspace_base_dir = Path(env_workspace)
        return _workspace_base_dir

    # One-time migration from .jiuwenclaw to .jiuwenswarm
    _migrate_from_jiuwenclaw_root()

    _workspace_base_dir = get_user_home() / ".jiuwenswarm"
    return _workspace_base_dir


def _config_dir_from_env() -> Path | None:
    """显式覆盖：``JIUWENSWARM_CONFIG_DIR``，未设置返回 None。"""
    env_config_dir = os.getenv("JIUWENSWARM_CONFIG_DIR", "").strip()
    if env_config_dir:
        return Path(env_config_dir).expanduser()
    return None

# Cache for resolved paths
_config_dir: Path | None = None
_workspace_dir: Path | None = None
_root_dir: Path | None = None
_is_package: bool | None = None
_initialized: bool = False


def _detect_installation_mode() -> bool:
    """Detect if running from a package installation (whl) or PyInstaller bundle."""
    global _is_package
    if _is_package is not None:
        return _is_package

    # PyInstaller 打包后使用用户工作区路径
    if getattr(sys, "frozen", False):
        _is_package = True
        return True

    # Check if module is in site-packages
    module_file = Path(__file__).resolve()

    # Check if module file is in any site-packages directory
    for path in sys.path:
        site_packages = Path(path)
        if "site-packages" in str(site_packages) and site_packages in module_file.parents:
            _is_package = True
            return True

    _is_package = False
    return False


def _find_source_root() -> Path:
    """Find the repository root in development mode (contains jiuwenswarm/ package)."""
    current = Path(__file__).resolve().parent.parent
    jw_pkg = current / "jiuwenswarm"
    if (jw_pkg / "resources" / "agent").exists():
        return current
    parent = current.parent
    jw_pkg2 = parent / "jiuwenswarm"
    if (jw_pkg2 / "resources" / "agent").exists():
        return parent
    return current


@functools.lru_cache(maxsize=1)
def _find_package_root() -> Path | None:
    """Best-effort detection of the jiuwenswarm package root.

    In package mode (whl), __file__ is at site-packages/jiuwenswarm/common/utils.py,
    so parent.parent is site-packages/jiuwenswarm/.
    In editable / source mode, __file__ is at <project>/jiuwenswarm/common/utils.py,
    so parent.parent is <project>/jiuwenswarm/.
    """
    current = Path(__file__).resolve().parent.parent
    jw_pkg = current / "jiuwenswarm"
    if (jw_pkg / "resources").exists():
        return current
    return current


# 播种在冷启动时按租户逐次调用，每次都要重解析出厂模板，故按文件 mtime/size 缓存语言解析结果。
_PREFERRED_LANGUAGE_CACHE: dict[str, tuple[tuple[int, int], str | None]] = {}


def _read_preferred_language_cached(cfg_path: Path) -> str | None:
    """读取该路径声明的 zh/en；文件缺失、解析异常或值非法时返回 None。"""
    try:
        st = cfg_path.stat()
    except OSError:
        return None
    cache_key = str(cfg_path)
    stamp = (st.st_mtime_ns, st.st_size)
    cached = _PREFERRED_LANGUAGE_CACHE.get(cache_key)
    if cached is not None and cached[0] == stamp:
        # 缓存也记住“该路径无有效语言”，但解析异常不缓存，保持每次报错可见。
        return cached[1]
    value: str | None = None
    try:
        rt = YAML()
        with open(cfg_path, "r", encoding="utf-8") as f:
            data = rt.load(f) or {}
        lang = str(data.get("preferred_language") or "").strip().lower()
        if lang in ("zh", "en"):
            value = lang
    except Exception as e:
        logger.error(f"Failed to load config.yaml: {e}")
        return None
    _PREFERRED_LANGUAGE_CACHE[cache_key] = (stamp, value)
    return value


def _resolve_preferred_language(
    config_yaml_dest: Path, explicit: Optional[str]
) -> str:
    """确定初始化使用的语言：显式参数优先，否则读 override + 模板，默认 zh。"""
    if explicit is not None:
        lang = str(explicit).strip().lower()
        return lang if lang in ("zh", "en") else "zh"
    # 稀疏 override 模式：先读 override，再读模板
    for cfg_path in (config_yaml_dest, resolve_shipped_template_config_path()):
        lang = _read_preferred_language_cached(cfg_path)
        if lang is not None:
            return lang
    return "zh"


def _is_interactive() -> bool:
    """Check if stdin is connected to a terminal (interactive mode)."""
    try:
        return sys.stdin.isatty()
    except Exception:
        return False


def prompt_preferred_language() -> Optional[Literal["zh", "en"]]:
    """交互询问语言偏好。仅接受明确选项；空输入、不在列表或取消用语 → 返回 None（调用方应终止 init）。
    非交互环境（stdin非TTY）默认返回 'zh'。
    """
    if not _is_interactive():
        print("[jiuwenswarm-init] Non-interactive mode: using default language 'zh'")
        return "zh"
    print()
    print("[jiuwenswarm-init] ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print("[jiuwenswarm-init]  请选择默认语言 / Choose your default language")
    print("[jiuwenswarm-init] ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print("[jiuwenswarm-init]   [1] 中文（简体）")
    print("[jiuwenswarm-init]       → config: preferred_language: zh")
    print("[jiuwenswarm-init]   ────────────────────────────────────────────")
    print("[jiuwenswarm-init]   [2] English")
    print("[jiuwenswarm-init]       → config: preferred_language: en")
    print("[jiuwenswarm-init] ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print("[jiuwenswarm-init]  须明确选择：1 / 2 / zh / en（无默认语言）")
    print("[jiuwenswarm-init]  取消：no / n / q / cancel / 取消")
    print("[jiuwenswarm-init] ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    raw = input(
        "[jiuwenswarm-init] 请输入选项 (1, 2, zh, en) 或 no 取消: "
    ).strip().lower()
    if raw in ("no", "n", "q", "quit", "cancel", "取消"):
        return None
    if raw in ("1", "zh", "中文", "chinese"):
        return "zh"
    if raw in ("2", "en", "english", "e", "英文"):
        return "en"
    print("[jiuwenswarm-init] 无效选项；未选择有效语言，初始化已取消（与拒绝 yes/no 相同）。")
    return None


def _get_builtin_skill_names() -> set[str]:
    """Get the set of built-in skill names from package resources."""
    return get_builtin_skill_names()


_BUILTIN_SKILL_NAMES_CACHE: dict[str, tuple[int, frozenset[str]]] = {}


def get_builtin_skill_names() -> set[str]:
    """Return official package builtin skill directory names."""
    builtin_skills_dir = get_builtin_skills_dir()
    try:
        mtime_ns = builtin_skills_dir.stat().st_mtime_ns
    except OSError:
        return set()
    key = str(builtin_skills_dir)
    cached = _BUILTIN_SKILL_NAMES_CACHE.get(key)
    if cached is not None and cached[0] == mtime_ns:
        return set(cached[1])
    names = frozenset(item.name for item in builtin_skills_dir.iterdir() if item.is_dir())
    if len(_BUILTIN_SKILL_NAMES_CACHE) >= 16:
        _BUILTIN_SKILL_NAMES_CACHE.clear()
    _BUILTIN_SKILL_NAMES_CACHE[key] = (mtime_ns, names)
    return set(names)


def is_builtin_skill(skill_name: str) -> bool:
    """Whether *skill_name* is an official package builtin skill."""
    normalized = (skill_name or "").strip().lower()
    if not normalized:
        return False
    return normalized in {name.lower() for name in get_builtin_skill_names()}


def _update_skills_state_for_builtin(
    user_skills_dir: Path,
    skill_names: list[str],
) -> None:
    """更新 skills_state.json，记录默认安装的内置技能.

    Args:
        user_skills_dir: 用户技能目录路径
        skill_names: 已安装的技能名称列表
    """
    state_file = user_skills_dir / "skills_state.json"

    # 加载现有状态
    if state_file.exists():
        try:
            state = json.loads(state_file.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning(f"读取技能状态文件失败，将创建新文件: {e}")
            state = {"marketplaces": [], "installed_plugins": [], "local_skills": []}
    else:
        state = {"marketplaces": [], "installed_plugins": [], "local_skills": []}

    # 确保必要的字段存在
    if "installed_plugins" not in state:
        state["installed_plugins"] = []
    if not isinstance(state["installed_plugins"], list):
        state["installed_plugins"] = []

    # 获取已记录的技能名称
    existing_names = {
        item.get("name") for item in state["installed_plugins"]
        if isinstance(item, dict) and item.get("name")
    }

    # 添加新安装的技能记录
    installed_at = datetime.datetime.now(tz=datetime.timezone.utc).isoformat()
    for skill_name in skill_names:
        if skill_name not in existing_names:
            state["installed_plugins"].append({
                "name": skill_name,
                "marketplace": "builtin",
                "version": "",
                "commit": "",
                "source": "builtin",
                "installed_at": installed_at,
            })
            logger.info(f"已将默认技能记录到状态文件: {skill_name}")

    # 保存状态文件
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        logger.info(f"技能状态文件已更新: {state_file}")
    except Exception as e:
        logger.error(f"保存技能状态文件失败: {e}")


def _install_default_builtin_skills(
    builtin_dir: Path,
    user_skills_dir: Path,
    overwrite: bool,
    cumulative_diff: CopyDiffResult,
) -> None:
    """安装默认的内置技能到用户技能目录.

    默认安装的技能：
    - skill-creator: 技能创建助手
    - swarmskill-creator: Swarm技能创建助手

    Args:
        builtin_dir: 内置技能目录路径
        user_skills_dir: 用户技能目录路径
        overwrite: 是否覆盖已存在的技能
        cumulative_diff: 累积的文件变更追踪结果
    """
    # 定义默认安装的技能列表
    default_skills = ["skill-creator", "swarmskill-creator"]

    if not builtin_dir.exists() or not builtin_dir.is_dir():
        logger.warning(f"内置技能目录不存在，跳过默认技能安装: {builtin_dir}")
        return

    user_skills_dir.mkdir(parents=True, exist_ok=True)

    # 记录成功安装的技能，用于后续更新状态文件
    installed_skills = []

    for skill_name in default_skills:
        builtin_skill_path = builtin_dir / skill_name
        user_skill_path = user_skills_dir / skill_name

        # 检查内置技能是否存在
        if not builtin_skill_path.exists() or not builtin_skill_path.is_dir():
            logger.warning(f"内置技能不存在，跳过安装: {skill_name}")
            continue

        # 如果用户目录已存在该技能且不是覆盖模式，则跳过
        if user_skill_path.exists() and not overwrite:
            logger.info(f"技能已存在，跳过安装: {skill_name}")
            continue

        # 复制技能到用户目录
        try:
            with TrackCopyDiff(
                dest=user_skill_path,
                cumulative=cumulative_diff,
                overwrite=overwrite,
            ):
                if user_skill_path.exists() and overwrite:
                    shutil.rmtree(user_skill_path)
                shutil.copytree(builtin_skill_path, user_skill_path)
            logger.info(f"已安装默认技能: {skill_name}")
            installed_skills.append(skill_name)
        except Exception as e:
            logger.error(f"安装默认技能失败 {skill_name}: {e}")

    # 更新 skills_state.json，记录已安装的技能
    if installed_skills:
        _update_skills_state_for_builtin(user_skills_dir, installed_skills)


def _migrate_from_jiuwenclaw_root() -> bool:
    """Migrate from legacy ~/.jiuwenclaw/ to ~/.jiuwenswarm/.

    This is a one-time migration that moves the entire root directory.
    Called at startup before any workspace operations.

    Returns:
        True if migration was performed, False otherwise.
    """
    user_home = get_user_home()
    old_root = user_home / ".jiuwenclaw"
    new_root = user_home / ".jiuwenswarm"

    # No migration needed if old doesn't exist or new already exists
    if not old_root.exists():
        return False
    if new_root.exists():
        # New workspace exists, don't migrate
        print(f"[migration] Both .jiuwenclaw and .jiuwenswarm exist, skipping migration")
        return False

    print(f"[migration] Migrating from {old_root} to {new_root}")

    try:
        shutil.move(str(old_root), str(new_root))
        print(f"[migration] Migration completed: {old_root} -> {new_root}")
        return True
    except OSError as e:
        print(f"[migration] ERROR: Failed to migrate from .jiuwenclaw to .jiuwenswarm: {e}")
        return False


def _replace_path_prefix(value: str, prefixes: list[tuple[str, str]]) -> str:
    """替换字符串开头的旧工作区绝对路径前缀（分隔符边界感知）。

    前缀命中后必须紧跟路径分隔符或结尾，避免误伤
    ``.../agent/workspace_other`` 这类路径。旧/新前缀各自的分隔符风格
    （``\\`` / ``/``）都处理。
    """
    for old_s, new_s in prefixes:
        if value == old_s:
            return new_s
        if value.startswith(old_s) and value[len(old_s)] in ("\\", "/"):
            return new_s + value[len(old_s):]
    return value


def _rewrite_json_path_prefix(
    file_path: Path, prefixes: list[tuple[str, str]]
) -> bool:
    """重写 JSON 文件字符串值中的旧路径前缀；有变更并成功写回时返回 True。

    解析后按值替换（避免 JSON 转义导致的文本替换错位），原子写回。
    文件缺失/损坏时静默返回 False。
    """
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False

    changed = False

    def _rewrite(obj: Any) -> Any:
        nonlocal changed
        if isinstance(obj, str):
            new_value = _replace_path_prefix(obj, prefixes)
            if new_value != obj:
                changed = True
                obj = new_value
            return obj
        if isinstance(obj, list):
            return [_rewrite(item) for item in obj]
        if isinstance(obj, dict):
            return {key: _rewrite(value) for key, value in obj.items()}
        return obj

    new_data = _rewrite(data)
    if not changed:
        return False
    tmp_path = file_path.with_suffix(file_path.suffix + ".migration.tmp")
    try:
        tmp_path.write_text(
            json.dumps(new_data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        tmp_path.replace(file_path)
    except OSError as exc:
        tmp_path.unlink(missing_ok=True)
        logger.warning("重写 %s 中的旧路径前缀失败: %s", file_path, exc)
        return False
    return True


def _rewrite_legacy_project_dir_metadata(
    agent_root: Path, old_workspace: Path, new_workspace: Path
) -> None:
    """目录改名后同步重写持久化元数据中的旧工作区绝对路径。

    存量 ``projects.json``（``project_dir``）与 ``sessions/*/metadata.json``
    （``project_dir``、``channel_metadata.cwd`` 等）记录的是
    ``.../agent/workspace`` 绝对路径。若不重写，``validate_project_dir`` 会在
    旧路径上 mkdir 重建"僵尸目录"，下次重启又触发一轮合并迁移，且两次重启
    之间写入旧目录的项目文件对会话不可见。

    幂等：无旧前缀命中时不写盘，可安全重复调用（含并发迁移场景）。
    """
    old_s, new_s = str(old_workspace), str(new_workspace)
    posix_old, posix_new = old_workspace.as_posix(), new_workspace.as_posix()
    prefixes = [(old_s, new_s)]
    if posix_old != old_s:
        prefixes.append((posix_old, posix_new))

    projects_file = agent_root / "projects.json"
    if projects_file.is_file() and _rewrite_json_path_prefix(projects_file, prefixes):
        print(f"[migration] Rewrote legacy project_dir in {projects_file}")

    sessions_dir = agent_root / "sessions"
    if sessions_dir.is_dir():
        for entry in sessions_dir.iterdir():
            if not entry.is_dir():
                continue
            meta_file = entry / "metadata.json"
            if meta_file.is_file() and _rewrite_json_path_prefix(meta_file, prefixes):
                print(f"[migration] Rewrote legacy project_dir in {meta_file}")


def _migrate_workspace_to_jiuwenclaw_workspace(workspace_dir: Path) -> None:
    """Migrate from legacy workspace directory name to jiuwenclaw_workspace.

    Migration:
    - Old: <tenant_root>/agent/workspace/
    - New: <tenant_root>/agent/jiuwenclaw_workspace/

    Covers every tenant layout:
    - Personal: ``~/.jiuwenswarm/service_default/agent_default``
    - Multi-tenant: ``~/.jiuwenswarm/workspace_{key}`` for each key bucket
    - Legacy pre-tenant: ``~/.jiuwenswarm`` itself

    Args:
        workspace_dir: Path to workspace root (~/.jiuwenswarm).
    """
    # 企业版工作区由平台统一创建，不存在旧版个人目录布局，无需迁移检查。
    if is_enterprise():
        return

    def _merge_one(tenant_root: Path) -> None:
        agent_root = tenant_root / "agent"
        old_workspace = agent_root / "workspace"
        new_workspace = agent_root / "jiuwenclaw_workspace"
        if not old_workspace.exists():
            # 旧目录已不存在：可能是并发进程刚完成迁移（可能来不及重写元数据
            # 就崩溃），仍需重写元数据兜底（幂等，无命中不写盘）。
            _rewrite_legacy_project_dir_metadata(agent_root, old_workspace, new_workspace)
            return

        def _conflict_backup_dir() -> Path:
            """同名冲突时备份旧侧文件的目录（按时间戳隔离多次迁移）。

            放在 ``agent/`` 下的隐藏同级目录（与 ``.checkpoint``/``.logs``
            布局一致），不污染新工作区文件树。
            """
            backup_dir = agent_root / f".migration-backup-{int(time.time())}"
            backup_dir.mkdir(parents=True, exist_ok=True)
            return backup_dir

        try:
            if new_workspace.exists():
                # Both exist - merge carefully
                # 优先级方向统一为：新侧（jiuwenclaw_workspace）为胜者，旧侧独有内容并入；
                # 旧侧同名冲突文件一律备份到 agent/.migration-backup-{ts}/ 而非静默丢弃/覆盖。
                print(f"[migration] Both workspace and jiuwenclaw_workspace exist, merging...")
                backup_dir: Optional[Path] = None
                for item in old_workspace.iterdir():
                    dest = new_workspace / item.name
                    if item.is_dir():
                        if dest.exists():
                            # Merge directories, keeping new-side files on conflict
                            # (same priority direction as top-level files below).
                            for sub in item.rglob("*"):
                                dest_sub = dest / sub.relative_to(item)
                                if sub.is_dir():
                                    dest_sub.mkdir(parents=True, exist_ok=True)
                                elif not dest_sub.exists():
                                    shutil.copy2(sub, dest_sub)
                                else:
                                    # Conflict inside directory: back up old-side file
                                    if backup_dir is None:
                                        backup_dir = _conflict_backup_dir()
                                    backup_sub = backup_dir / item.name / sub.relative_to(item)
                                    backup_sub.parent.mkdir(parents=True, exist_ok=True)
                                    shutil.copy2(sub, backup_sub)
                                    logger.warning(
                                        "Both workspace and jiuwenclaw_workspace have %s; "
                                        "kept new version, old copy backed up to %s",
                                        sub.relative_to(item), backup_sub,
                                    )
                        else:
                            shutil.copytree(item, dest)
                    else:
                        if not dest.exists():
                            shutil.copy2(item, dest)
                        else:
                            # Conflict: back up old-side file instead of dropping it
                            if backup_dir is None:
                                backup_dir = _conflict_backup_dir()
                            backup_path = backup_dir / item.name
                            shutil.copy2(item, backup_path)
                            logger.warning(
                                "Both workspace and jiuwenclaw_workspace have %s; "
                                "kept new version, old copy backed up to %s",
                                item.name, backup_path,
                            )
                # Remove old after successful merge
                shutil.rmtree(old_workspace)
                print(f"[migration] Merged and removed: {old_workspace}")
            else:
                # Simple rename
                shutil.move(str(old_workspace), str(new_workspace))
                print(f"[migration] Renamed: {old_workspace} -> {new_workspace}")
        except FileNotFoundError:
            # 多进程/多 Pod 并发启动时，旧目录可能已被其他进程迁移/清理。
            # 此时迁移目标已达成，跳过而非崩溃。
            print(
                f"[migration] {old_workspace} already handled by another process, skipping"
            )
        # 无论迁移由本进程还是并发进程完成，都重写元数据中的旧路径前缀
        # （幂等，无命中不写盘）。
        _rewrite_legacy_project_dir_metadata(agent_root, old_workspace, new_workspace)

    tenant_roots = [workspace_dir / "service_default" / "agent_default"]
    if workspace_dir.is_dir():
        tenant_roots.extend(
            entry for entry in workspace_dir.iterdir()
            if entry.is_dir() and entry.name.startswith("workspace_")
        )
    for tenant_root in tenant_roots:
        if (tenant_root / "agent").is_dir():
            _merge_one(tenant_root)
    # Legacy pre-tenant layout: <root>/agent/workspace
    if (workspace_dir / "agent").is_dir():
        _merge_one(workspace_dir)


def _migrate_legacy_workspace(
    workspace_dir: Path,
    preferred_language: Optional[str] = None,
) -> None:
    """Migrate from legacy layout to new DeepAgent workspace layout.

    This handles VERY old layouts where skills, memory, and home were
    separate directories outside of the workspace.

    Migration:
    - Old: ~/.jiuwenswarm/agent/home/ (PRINCIPLE.md, TONE.md, HEARTBEAT.md)
    - Old: ~/.jiuwenswarm/agent/skills/
    - Old: ~/.jiuwenswarm/agent/memory/

    - New: ~/.jiuwenswarm/agent/jiuwenclaw_workspace/ (DeepAgent standard)

    Mapping:
    - agent/home/HEARTBEAT.md -> agent/jiuwenclaw_workspace/HEARTBEAT.md
    - agent/skills/ -> agent/jiuwenclaw_workspace/skills/
    - agent/memory/ -> agent/jiuwenclaw_workspace/memory/

    Note: workspace -> jiuwenclaw_workspace renaming is handled separately by
    _migrate_workspace_to_jiuwenclaw_workspace.

    Args:
        workspace_dir: Path to workspace root (~/.jiuwenswarm).
        preferred_language: Preferred language for config (zh/en).
    """
    logger.info(f"Migrating from legacy layout: {workspace_dir}")

    old_home = workspace_dir / "agent" / "home"
    old_skills = workspace_dir / "agent" / "skills"
    old_memory = workspace_dir / "agent" / "memory"

    new_workspace = workspace_dir / "agent" / "jiuwenclaw_workspace"
    new_workspace.mkdir(parents=True, exist_ok=True)

    # 1. Migrate old home files
    if old_home.exists():
        # HEARTBEAT.md -> HEARTBEAT.md (if not exists in new location)
        old_heartbeat = old_home / "HEARTBEAT.md"
        new_heartbeat = new_workspace / "HEARTBEAT.md"
        if old_heartbeat.exists() and not new_heartbeat.exists():
            shutil.copy2(old_heartbeat, new_heartbeat)
            logger.info("Migrated HEARTBEAT.md from home")

        # Merge PRINCIPLE.md and TONE.md into SOUL.md
        old_principle = old_home / "PRINCIPLE.md"
        old_tone = old_home / "TONE.md"
        new_soul = new_workspace / "SOUL.md"
        if not new_soul.exists() and (old_principle.exists() or old_tone.exists()):
            soul_content = ["# Agent Soul\n\n"]
            if old_principle.exists():
                principle_text = old_principle.read_text(encoding="utf-8")
                soul_content.append("## Principles\n\n")
                soul_content.append(principle_text)
                soul_content.append("\n\n")
            if old_tone.exists():
                tone_text = old_tone.read_text(encoding="utf-8")
                soul_content.append("## Tone\n\n")
                soul_content.append(tone_text)
                soul_content.append("\n\n")
            new_soul.write_text("".join(soul_content), encoding="utf-8")
            logger.info("Merged PRINCIPLE.md and TONE.md into SOUL.md")

    new_skills = new_workspace / "skills"
    if old_skills.exists():
        if new_skills.exists():
            shutil.rmtree(new_skills)
        shutil.copytree(old_skills, new_skills)
        logger.info(f"Migrated skills: {old_skills} -> {new_skills}")

        builtin_skill_names = _get_builtin_skill_names()
        for skill_dir in new_skills.iterdir():
            if skill_dir.is_dir() and (skill_dir.name in builtin_skill_names \
                 or skill_dir.name in ["daily-report", "skill-creation"]):
                shutil.rmtree(skill_dir)

    # 4. Migrate memory
    new_memory = new_workspace / "memory"
    new_memory.mkdir(parents=True, exist_ok=True)

    if old_memory.exists():
        # 4.1 Migrate USER.md to workspace root (not in memory/)
        old_user = old_memory / "USER.md"
        new_user = new_workspace / "USER.md"
        if old_user.exists() and not new_user.exists():
            shutil.copy2(old_user, new_user)
            logger.info("Migrated USER.md from memory/ to workspace root")

        # 4.2 Create daily_memory directory
        daily_memory = new_memory / "daily_memory"
        daily_memory.mkdir(parents=True, exist_ok=True)

        # 4.3 Merge memory files (skip if already exists)
        # Date pattern: YYYY-MM-DD.md (e.g., 2026-04-14.md)
        date_pattern = re.compile(r"^\d{4}-\d{2}-\d{2}\.md$")

        for item in old_memory.iterdir():
            if item.name == "USER.md":
                continue  # Already handled above
            if item.name == "MEMORY.md":
                dest = new_memory / "MEMORY.md"
                if not dest.exists():
                    shutil.copy2(item, dest)
                    logger.info("Migrated MEMORY.md")
            elif item.is_file():
                # Date-based memory files (YYYY-MM-DD.md) -> daily_memory/
                # Other files -> new_memory/ root
                dest = daily_memory / item.name if date_pattern.match(item.name) else new_memory / item.name
                if not dest.exists():
                    shutil.copy2(item, dest)
                    logger.info(f"Migrated memory file: {item.name}")
            elif item.is_dir():
                # Other directories (e.g., specific memory categories)
                dest = new_memory / item.name
                if not dest.exists():
                    shutil.copytree(item, dest)
                    logger.info(f"Migrated memory directory: {item.name}")

        logger.info(f"Migrated memory: {old_memory} -> {new_memory}")

    # 5. Migrate cron_jobs.json from old_home to gateway
    # This ensures cron jobs are not lost during migration
    old_cron_jobs = old_home / "cron_jobs.json"
    gateway_dir = workspace_dir / "gateway"
    new_cron_jobs = gateway_dir / "cron_jobs.json"
    if old_cron_jobs.exists():
        gateway_dir.mkdir(parents=True, exist_ok=True)
        try:
            # Read old cron jobs data
            old_data = json.loads(old_cron_jobs.read_text(encoding="utf-8"))
            # Add 'expired': false to each job if not present (schema migration)
            if "jobs" in old_data and isinstance(old_data["jobs"], list):
                for job in old_data["jobs"]:
                    if isinstance(job, dict) and "expired" not in job:
                        job["expired"] = False
            if not new_cron_jobs.exists():
                # Write migrated data to new location
                new_cron_jobs.write_text(
                    json.dumps(old_data, ensure_ascii=False, indent=2),
                    encoding="utf-8"
                )
                logger.info(f"Migrated cron_jobs.json: {old_cron_jobs} -> {new_cron_jobs}")
            else:
                # Both exist - backup old, log warning
                backup_cron = gateway_dir / f"cron_jobs.json.backup.{int(time.time())}"
                shutil.copy2(old_cron_jobs, backup_cron)
                logger.warning(
                    f"Both old and new cron_jobs.json exist. "
                    f"Kept new version, backed up old to {backup_cron}"
                )
        except (json.JSONDecodeError, IOError) as e:
            logger.error(f"Failed to migrate cron_jobs.json: {e}")

    # 6. Clean up old directories after successful migration
    try:
        if old_home.exists():
            shutil.rmtree(old_home)
            logger.info(f"Removed old home: {old_home}")
        if old_skills.exists():
            shutil.rmtree(old_skills)
            logger.info(f"Removed old skills: {old_skills}")
        if old_memory.exists():
            shutil.rmtree(old_memory)
            logger.info(f"Removed old memory: {old_memory}")
    except OSError as e:
        logger.warning(f"Failed to remove some old directories: {e}")

    logger.info(f"Migration completed: {new_workspace}")


def cleanup_team_files(workspace_dir: Path) -> None:
    """清理 Team 旧版本遗留的文件和目录.

    Legacy cleanup:
    - Old: {workspace_dir}/workspace/ (旧版本 team workspace)
    - Old: {workspace_dir}/agent/team_data/ (旧版本 team 数据库目录)
    - Old: {workspace_dir}/team.db (旧版本 team 数据库文件)
    - Old: {workspace_dir}/team.db-wal (旧版本 team WAL 文件)
    - Old: {workspace_dir}/team.db-shm (旧版本 team SHM 文件)
    - Old: {workspace_dir}/agent/team.db (旧版本 team 数据库文件)
    - Old: {workspace_dir}/agent/team.db-wal (旧版本 team WAL 文件)
    - Old: {workspace_dir}/agent/team.db-shm (旧版本 team SHM 文件)

    Args:
        workspace_dir: JiuWenSwarm 用户工作空间根目录 (~/.jiuwenswarm)
    """
    agent_dir = workspace_dir / "agent"

    # 清理 {workspace_dir}/workspace/ (旧版本 team workspace)
    legacy_workspace = workspace_dir / "workspace"
    if legacy_workspace.exists():
        try:
            shutil.rmtree(legacy_workspace)
            logger.info(f"[Cleanup] Removed legacy workspace directory: {legacy_workspace}")
        except OSError as e:
            logger.warning(f"[Cleanup] Failed to remove legacy workspace directory: {e}")

    # 清理 {workspace_dir}/agent/team_data/ (旧版本 team 数据库目录)
    legacy_team_data = agent_dir / "team_data"
    if legacy_team_data.exists():
        try:
            shutil.rmtree(legacy_team_data)
            logger.info(f"[Cleanup] Removed legacy team_data directory: {legacy_team_data}")
        except OSError as e:
            logger.warning(f"[Cleanup] Failed to remove legacy team_data directory: {e}")

    # 清理 {workspace_dir}/team.db* (旧版本 team 数据库文件)
    legacy_team_db_root = workspace_dir / "team.db"
    for suffix in ["", "-wal", "-shm"]:
        db_file = legacy_team_db_root.with_suffix(".db" + suffix)
        if db_file.exists():
            try:
                db_file.unlink()
                logger.info(f"[Cleanup] Removed legacy team database file: {db_file}")
            except OSError as e:
                logger.warning(f"[Cleanup] Failed to remove legacy team database file: {e}")

    # 清理 {workspace_dir}/agent/team.db* (旧版本 team 数据库文件)
    legacy_team_db_agent = agent_dir / "team.db"
    for suffix in ["", "-wal", "-shm"]:
        db_file = legacy_team_db_agent.with_suffix(".db" + suffix)
        if db_file.exists():
            try:
                db_file.unlink()
                logger.info(f"[Cleanup] Removed legacy team database file: {db_file}")
            except OSError as e:
                logger.warning(f"[Cleanup] Failed to remove legacy team database file: {e}")


def update_config() -> None:
    """稀疏 override 模式：迁移旧版全量 config（无 version 字段）并清理 override 中模板已删除的字段。

    - migrate_legacy_user_config_if_needed: 旧版全量 config → 稀疏 override
    - 清理 override 中模板已不存在的字段（Remove 规则）
    """
    migrate_legacy_user_config_if_needed()

    package_root = _find_package_root()
    if not package_root:
        raise RuntimeError("package root not found")

    workspace_dir = get_user_workspace_dir()
    workspace_dir.mkdir(parents=True, exist_ok=True)

    resources_dir = package_root / "resources"
    config_yaml_src_candidates = [
        resources_dir / "config.yaml",
        package_root / "config" / "config.yaml",
    ]
    config_yaml_src = next((p for p in config_yaml_src_candidates if p.exists()), None)
    if not config_yaml_src:
        raise RuntimeError(
            "config.yaml template not found; tried: "
            + ", ".join(str(p) for p in config_yaml_src_candidates)
        )

    config_yaml_dest = workspace_dir / "config" / "config.yaml"
    # 稀疏 override 模式：清理 override 中模板已删除的废弃字段
    from jiuwenswarm.common.config import cleanup_override_against_template

    cleanup_override_against_template(config_yaml_src, config_yaml_dest)


def prepare_workspace(
    overwrite: bool = True,
    preferred_language: Optional[str] = None,
    workspace_dir: Optional[Path] = None,
) -> CopyDiffResult:
    _prepare_t0 = time.perf_counter()
    package_root = _find_package_root()
    if not package_root:
        raise RuntimeError("package root not found")

    if workspace_dir is None:
        workspace_dir = get_user_workspace_dir()
    else:
        workspace_dir = Path(workspace_dir)

    # 初始化累积结果（用于追踪所有复制操作）
    cumulative_diff = CopyDiffResult([], [], [])
    workspace_dir.mkdir(parents=True, exist_ok=True)
    migrate_legacy_user_config_if_needed()

    # Migrate from legacy workspace directory name to jiuwenclaw_workspace
    _migrate_workspace_to_jiuwenclaw_workspace(workspace_dir)

    # Check for legacy workspace migration or cleanup (pre-DeepAgent layout)
    # These are even older layouts: agent/workspace, agent/home, agent/skills, agent/memory
    old_workspace = workspace_dir / "agent" / "workspace"
    old_home = workspace_dir / "agent" / "home"
    old_skills = workspace_dir / "agent" / "skills"
    old_memory = workspace_dir / "agent" / "memory"

    # Check for legacy directory migration (for start command, overwrite=False)
    # Migration triggers when ANY legacy directory exists, not just old_workspace
    legacy_dirs_exist = (
        old_home.exists() or old_skills.exists() or old_memory.exists()
    )

    if legacy_dirs_exist and not overwrite:
        _migrate_legacy_workspace(workspace_dir, preferred_language)
    # If overwrite (init command), clean up old legacy directories first
    elif overwrite:
        try:
            if old_home.exists():
                shutil.rmtree(old_home)
                logger.info(f"Removed old home: {old_home}")
            if old_skills.exists():
                shutil.rmtree(old_skills)
                logger.info(f"Removed old skills: {old_skills}")
            if old_memory.exists():
                shutil.rmtree(old_memory)
                logger.info(f"Removed old memory: {old_memory}")
        except OSError as e:
            logger.warning(f"Failed to remove some old directories: {e}")

    # ----- config: copy config.yaml -----
    resources_dir = package_root / "resources"
    config_yaml_src_candidates = [
        resources_dir / "config.yaml",
        package_root / "config" / "config.yaml",
    ]

    config_yaml_src = next((p for p in config_yaml_src_candidates if p.exists()), None)

    if not config_yaml_src:
        raise RuntimeError(
            "config.yaml template not found; tried: "
            + ", ".join(str(p) for p in config_yaml_src_candidates)
        )

    override = _config_dir_from_env()
    config_dest_dir = override if override is not None else (workspace_dir / "config")
    config_dest_dir.mkdir(parents=True, exist_ok=True)
    config_yaml_dest = config_dest_dir / "config.yaml"

    if overwrite or not config_yaml_dest.exists():
        _write_initial_user_override_config(config_yaml_src, config_yaml_dest)

    builtin_rules_src = resources_dir / "builtin_rules.yaml"
    builtin_rules_dest = config_dest_dir / "builtin_rules.yaml"
    if builtin_rules_src.is_file() and (overwrite or not builtin_rules_dest.exists()):
        with TrackCopyDiff(
            dest=builtin_rules_dest,
            is_file=True,
            cumulative=cumulative_diff,
            overwrite=overwrite,
        ):
            shutil.copy2(builtin_rules_src, builtin_rules_dest)

    resolved_lang = _resolve_preferred_language(config_yaml_dest, preferred_language)

    # ----- 内置模板根目录：<package>/resources（含 agent/、skills_state.json）-----
    template_root = resources_dir
    template_agent_dir = template_root / "agent"
    if not template_agent_dir.is_dir():
        raise RuntimeError(f"resources template missing agent dir: {template_agent_dir}")

    # ----- .env: copy from template to config/.env（仅个人版） -----
    # 企业版环境变量由部署侧注入（K8s envFrom），不产生也不读取 config/.env
    # （运行时守卫见 dotenv_early.load_dotenv_runtime）。
    if not is_enterprise():
        env_template_src_candidates = [
            resources_dir / ".env.template",
            package_root / ".env.template",
        ]
        env_template_src = next((p for p in env_template_src_candidates if p.exists()), None)
        if not env_template_src:
            raise RuntimeError(
                "env template source not found; tried: "
                + ", ".join(str(p) for p in env_template_src_candidates)
            )
        env_dest = config_dest_dir / ".env"
        if overwrite or not env_dest.exists():
            with TrackCopyDiff(
                dest=env_dest,
                is_file=True,
                cumulative=cumulative_diff,
                overwrite=overwrite,
            ):
                shutil.copy2(env_template_src, env_dest)

    # ----- copy runtime dirs (multi-tenant layout) -----
    service_root = get_service_root_dir()
    service_root.mkdir(parents=True, exist_ok=True)
    (service_root / ".logs").mkdir(parents=True, exist_ok=True)

    agent_workspace = get_multi_tenant_user_workspace_dir("default")
    agent_workspace.mkdir(parents=True, exist_ok=True)
    (agent_workspace / ".checkpoint").mkdir(parents=True, exist_ok=True)
    agent_root = agent_workspace / "agent"
    agent_root.mkdir(parents=True, exist_ok=True)
    agent_sessions = agent_root / "sessions"

    # ----- DeepAgent workspace (standard DeepAgents schema) -----
    deepagent_workspace = agent_root / "jiuwenclaw_workspace"
    default_project_workspace = deepagent_workspace / "projects"
    agent_skills = deepagent_workspace / "skills"
    agent_memory = deepagent_workspace / "memory"

    template_agent_workspace = template_agent_dir / "workspace"
    template_agent_memory = template_agent_dir / "workspace" / "memory"

    def copy_if_missing(src: str | Path, dst: str | Path) -> str | Path:
        """增量复制：目标已存在则跳过。

        Args:
            src: 源文件路径
            dst: 目标文件路径

        Returns:
            目标文件路径（已存在则直接返回，否则返回复制后的路径）
        """
        if os.path.exists(dst):
            return dst
        return shutil.copy2(src, dst)

    def _copy_dir(
        src_dir: Path,
        dst_dir: Path,
        ignore_patterns: tuple[str, ...] | None = None,
    ) -> None:
        if not src_dir.exists():
            return
        if overwrite and dst_dir.exists():
            shutil.rmtree(dst_dir)
        dst_dir.parent.mkdir(parents=True, exist_ok=True)

        if ignore_patterns:
            ignore = shutil.ignore_patterns(*ignore_patterns)
        else:
            ignore = None

        if not dst_dir.exists():
            shutil.copytree(src_dir, dst_dir, ignore=ignore)
        else:
            shutil.copytree(
                src_dir, dst_dir, dirs_exist_ok=True, ignore=ignore,
                copy_function=copy_if_missing,
            )

    # Copy DeepAgent workspace template (includes memory, skills, etc.)
    # Ignore _ZH.md and _EN.md files - they are handled separately
    if template_agent_workspace.exists():
        with TrackCopyDiff(
            dest=deepagent_workspace,
            cumulative=cumulative_diff,
            overwrite=overwrite,
        ):
            _copy_dir(
                template_agent_workspace,
                deepagent_workspace,
                ignore_patterns=("*_ZH.md", "*_EN.md", "skills"),
            )
    else:
        deepagent_workspace.mkdir(parents=True, exist_ok=True)
    with TrackCopyDiff(
        dest=agent_memory,
        cumulative=cumulative_diff,
        overwrite=overwrite,
    ):
        _copy_dir(template_agent_memory, agent_memory, ignore_patterns=("*_ZH.md", "*_EN.md"))

    # Copy multi-language files based on resolved language
    # Files with _ZH/_EN suffix are copied to the workspace without suffix
    suffix = "_ZH" if resolved_lang == "zh" else "_EN"
    multilang_files = [
        (f"AGENT{suffix}.md", "AGENT.md"),
        (f"HEARTBEAT{suffix}.md", "HEARTBEAT.md"),
        (f"IDENTITY{suffix}.md", "IDENTITY.md"),
        (f"SOUL{suffix}.md", "SOUL.md"),
        (f"memory/MEMORY{suffix}.md", "memory/MEMORY.md"),
    ]
    for src_name, dst_name in multilang_files:
        src_path = template_agent_workspace / src_name
        dst_path = deepagent_workspace / dst_name
        if src_path.exists() and not dst_path.exists():
            with TrackCopyDiff(
                dest=dst_path,
                is_file=True,
                cumulative=cumulative_diff,
                overwrite=overwrite,
            ):
                shutil.copy2(src_path, dst_path)

    # skills state: shipped under resources/
    skills_state_src = template_root / "skills_state.json"
    if skills_state_src.exists():
        agent_skills.mkdir(parents=True, exist_ok=True)
        dest_skill_state = agent_skills / "skills_state.json"
        if not dest_skill_state.exists():
            with TrackCopyDiff(
                dest=dest_skill_state,
                is_file=True,
                cumulative=cumulative_diff,
                overwrite=overwrite,
            ):
                shutil.copy2(skills_state_src, dest_skill_state)

    # sessions is runtime-only (template may not include it)
    agent_sessions.mkdir(parents=True, exist_ok=True)
    default_project_workspace.mkdir(parents=True, exist_ok=True)

    from jiuwenswarm.common.config import set_preferred_language_in_config_file

    # 企业版 config.yaml 由部署侧挂载（只读），不回写语言偏好
    if not is_enterprise():
        set_preferred_language_in_config_file(config_yaml_dest, resolved_lang)

    # ----- 默认安装内置技能: skill-creator 和 swarmskill-creator -----
    _install_default_builtin_skills(
        builtin_dir=get_builtin_skills_dir(),
        user_skills_dir=agent_skills,
        overwrite=overwrite,
        cumulative_diff=cumulative_diff,
    )

    _resolve_paths(force=True)

    # [startup] 归因：企业版首启/新 PVC 时本函数会整树拷贝资源，此前该阶段完全静默。
    logger.info(
        "[startup] prepare_workspace done: elapsed_ms=%.0f added_dirs=%d "
        "added_files=%d overwritten_files=%d overwrite=%s",
        (time.perf_counter() - _prepare_t0) * 1000.0,
        len(cumulative_diff.added_dirs),
        len(cumulative_diff.added_files),
        len(cumulative_diff.overwritten_files),
        overwrite,
    )
    return cumulative_diff


def _close_log_handlers() -> None:
    """Close all jiuwenswarm log handlers to release file locks.

    This is needed before deleting workspace directory in init -f mode,
    because setup_logger() runs at module import time and opens log files.
    """
    root = logging.getLogger("jiuwenswarm")
    for handler in root.handlers[:]:
        try:
            handler.close()
            root.removeHandler(handler)
        except Exception:
            pass  # Ignore errors during cleanup


def _print_diff_summary(diff_result: CopyDiffResult, overwrite: bool) -> None:
    """打印文件变更统计摘要。

    Args:
        diff_result: 包含 added_dirs, added_files, overwritten_files 的结果
        overwrite: 是否为覆盖模式（True 时不显示统计）
    """
    if overwrite:
        return

    total_files = len(diff_result.added_files) + len(diff_result.overwritten_files)
    if total_files == 0:
        print("[jiuwenswarm-init] 初始化完成：工作区已就绪，无新文件需创建 / Init complete: workspace ready, no new files needed")
        return

    print("[jiuwenswarm-init] 初始化完成，文件变更如下：/ Init complete, file changes:")
    if diff_result.added_files:
        print(f"  新增文件 / New files: {len(diff_result.added_files)}")
        for f in diff_result.added_files[:10]:
            print(f"    + {f}")
        if len(diff_result.added_files) > 10:
            print(f"    ...等 {len(diff_result.added_files) - 10} 个 / ...and {len(diff_result.added_files) - 10} more")
    if diff_result.overwritten_files:
        print(f"  更新文件 / Updated files: "
              f"{len(diff_result.overwritten_files)}")
        for f in diff_result.overwritten_files[:10]:
            print(f"    ~ {f}")
        if len(diff_result.overwritten_files) > 10:
            print(f"    ...等 {len(diff_result.overwritten_files) - 10} 个 / "
              f"...and {len(diff_result.overwritten_files) - 10} more")


def init_user_workspace(
    overwrite: bool = True, workspace_dir: Optional[Path] = None
) -> Path | Literal["cancelled"]:
    """Initialize ~/.jiuwenswarm from package or source resources.

    资源布局:
    - 模板配置:   <package_root>/resources/config.yaml
    - .env 模板: <package_root>/resources/.env.template
    - 数据模板:   <package_root>/resources/agent（含各技能模板）、skills_state.json

    上述内容会被复制到:
    - ~/.jiuwenswarm/config/config.yaml（含 preferred_language）
    - ~/.jiuwenswarm/config/builtin_rules.yaml（内置 shell 安全规则模板，与 config 同目录）
    - ~/.jiuwenswarm/config/.env
    - ~/.jiuwenswarm/agent/...

    注意：PRINCIPLE.md、TONE.md、HEARTBEAT.md 已被 SOUL.md 和新的心跳机制替代，
    不再由 JiuwenSwarm 复制到用户工作区。

    交互式 init 会先询问语言；首次启动 app 时非交互 prepare_workspace 则沿用模板 config 中的语言。

    Args:
        overwrite: True 时强制清理整个工作空间目录后初始化；
                   False 时保留原有数据，执行迁移合并逻辑。
        workspace_dir: 工作空间目录路径，若不指定则使用 get_user_workspace_dir() 获取。
    """
    if workspace_dir is None:
        workspace_dir = get_user_workspace_dir()
    else:
        workspace_dir = Path(workspace_dir)
    if workspace_dir.exists():
        if overwrite:
            # Force mode: explain both modes and ask for confirmation
            print(
                f"[jiuwenswarm-init] With -f/--force flag, "
                f"entire {workspace_dir} will be deleted for clean initialization."
            )
            print("[jiuwenswarm-init] WARNING: This will delete all historical configuration and memory information.")
            print("[jiuwenswarm-init] This action cannot be undone.")
            if _is_interactive():
                confirmation = input(
                    "[jiuwenswarm-init] Do you want to confirm reinitialization? (yes/no): "
                ).strip().lower()

                if confirmation not in ("yes", "y"):
                    print("[jiuwenswarm-init] Initialization cancelled. Exiting.")
                    return "cancelled"
            else:
                print("[jiuwenswarm-init] Non-interactive mode: proceeding with reinitialization.")

            # Close all log handlers to release file locks before deleting
            _close_log_handlers()

            # Delete entire workspace directory for clean initialization
            try:
                shutil.rmtree(workspace_dir)
                print(f"[jiuwenswarm-init] Removed workspace directory: {workspace_dir}")
            except OSError as e:
                print(f"[jiuwenswarm-init] ERROR: Failed to remove "
                  f"workspace: {e}")
                return "cancelled"
        else:
            # Merge mode: inform about preservation
            print("[jiuwenswarm-init] 增量初始化：只添加缺失文件，不覆盖已有文件 / "
              "Incremental init: only adds missing files, preserves existing")
            print("[jiuwenswarm-init] 此操作不可撤销 / This action cannot be undone.")
            if _is_interactive():
                confirmation = input("[jiuwenswarm-init] Do you want to continue? (yes/no): ").strip().lower()

                if confirmation not in ("yes", "y"):
                    print("[jiuwenswarm-init] Initialization cancelled. Exiting.")
                    return "cancelled"
            else:
                print("[jiuwenswarm-init] Non-interactive mode: proceeding with merge initialization.")

    lang = prompt_preferred_language()
    if lang is None:
        print("[jiuwenswarm-init] Initialization cancelled. Exiting.")
        return "cancelled"
    print(f"[jiuwenswarm-init] 将使用语言 / Language: {lang}")
    diff_result = prepare_workspace(overwrite, preferred_language=lang, workspace_dir=workspace_dir)
    _print_diff_summary(diff_result, overwrite)

    return workspace_dir


def _resolve_paths(force=False) -> None:
    """Resolve and cache all paths."""
    global _initialized, _config_dir, _workspace_dir, _root_dir

    if not force and _initialized:
        return

    workspace_dir = get_user_workspace_dir()

    # Migrate from legacy workspace directory name to jiuwenclaw_workspace
    _migrate_workspace_to_jiuwenclaw_workspace(workspace_dir)

    # 优先使用已初始化的用户工作区 (~/.jiuwenswarm)，
    # 保证源码运行与安装包运行后的读写路径完全一致。
    user_config_dir = workspace_dir / "config"
    # 租户默认工作区：个人版 service_default/agent_default；企业版 workspace_default
    multi_tenant_workspace = get_multi_tenant_user_workspace_dir("default")
    user_workspace_dir = multi_tenant_workspace / "agent" / "jiuwenclaw_workspace"
    if user_config_dir.exists():
        _root_dir = workspace_dir
        _config_dir = user_config_dir
        _workspace_dir = user_workspace_dir
    else:
        # 尚未初始化 ~/.jiuwenswarm：从包内 resources 直读配置，工作区指向包内 agent/workspace
        package_root = _find_package_root()
        if package_root and (package_root / "resources" / "config.yaml").exists():
            res = package_root / "resources"
            _root_dir = package_root.parent
            _config_dir = res
            _workspace_dir = res / "agent" / "workspace"
            _workspace_dir.mkdir(parents=True, exist_ok=True)
        else:
            source_root = _find_source_root()
            pkg = source_root / "jiuwenswarm"
            res = pkg / "resources"
            _root_dir = source_root
            _config_dir = res if (res / "config.yaml").exists() else source_root / "config"
            _workspace_dir = res / "agent" / "workspace"
            _workspace_dir.mkdir(parents=True, exist_ok=True)

    _initialized = True


def get_config_dir() -> Path:
    """Get the config directory path.

    ``JIUWENSWARM_CONFIG_DIR`` 优先级最高：设置时绕过缓存，每次按 env 返回；
    未设置时走默认缓存解析。
    """
    override = _config_dir_from_env()
    if override is not None:
        return override
    _resolve_paths()
    return _config_dir


def get_runtime_state_path(session_id: str | None = None) -> Path:
    """Per-session runtime_state.yaml path under config dir.

    每个 session 独占一份文件，避免心跳/定时/并发 session 共用单文件互相覆盖
    channel/mode/model/git 等字段。session_id 为空时回退到 ``default``。
    """
    sid = re.sub(r"[^A-Za-z0-9_.-]", "_", (session_id or "").strip())[:128] or "default"
    return get_config_dir() / "runtime_state" / f"{sid}.yaml"


def get_workspace_dir() -> Path:
    """Get the workspace directory path."""
    _resolve_paths()
    return _workspace_dir


def get_root_dir() -> Path:
    """Get the root directory path."""
    _resolve_paths()
    return _root_dir


def _dispatch_path(category, *, node=None, session_id=None, explicit=None):
    """Resolve optional overrides without displacing explicit tenant paths."""
    if explicit is not None:
        return None
    provider = get_path_provider()
    if provider is None:
        return None
    try:
        ctx = current_path_context(session_id=session_id)
        if category == PathCategory.SHARED_SKILLS_DIRS:
            paths = provider.resolve_path_list(category, ctx)
            if paths is None:
                return None
            resolved_paths = [Path(path) for path in paths]
            return resolved_paths
        path = provider.resolve_path(
            category, ctx, node=node, session_id=ctx.session_id,
        )
        if path is None:
            return None
        return Path(path)
    except Exception:
        logger.warning(
            "path provider resolve failed, fallback to default", exc_info=True
        )
        return None


def _dispatch_workspace_directories():
    """Resolve Workspace directory nodes from the path provider, if any."""
    provider = get_path_provider()
    if provider is None:
        return None
    try:
        return provider.build_workspace_directories(current_path_context())
    except Exception:
        logger.warning("path provider workspace build failed", exc_info=True)
        return None


def get_agent_workspace_dir() -> Path:
    """Get the agent workspace directory path.

    This is the DeepAgent standard workspace directory under the agent root.
    It contains standard nodes like skills, memory, todo, messages, etc.

    Returns:
        Path to agent workspace:
        ``~/.jiuwenswarm/workspace_default/agent/jiuwenclaw_workspace``
        (or the request-bound tenant workspace when ContextVar is set).
    """
    overridden = _dispatch_path(PathCategory.WORKSPACE)
    if overridden is not None:
        return overridden
    try:
        from jiuwenswarm.server.runtime.tenant_context import get_bound_jiuwenclaw_workspace

        bound = get_bound_jiuwenclaw_workspace()
        if bound is not None:
            return bound
    except ImportError:
        logger.debug("tenant_context unavailable for workspace bind", exc_info=True)
    return get_agent_root_dir() / "jiuwenclaw_workspace"


def get_default_project_workspace_dir() -> Path:
    """Get the fallback task workspace used when no project is bound.

    Agent-owned data such as memory, skills, todo, and sessions stays directly
    under ``get_agent_workspace_dir()``. This directory is only the default cwd
    / workspace boundary for user task artifacts when no project is selected.
    """
    overridden = _dispatch_path(PathCategory.PROJECT_WORKSPACE)
    if overridden is not None:
        return overridden
    return get_agent_workspace_dir() / "projects"


def _ensure_dir(path: Path) -> None:
    if not path.is_dir():
        path.mkdir(parents=True, exist_ok=True)


def get_default_project_session_workspace_dir(session_id: str | None = None) -> Path:
    """Get the no-project task workspace for a single conversation session.

    Layout:
        <agent-workspace>/projects/<session_id>

    ``session_id`` is used when available so the same conversation keeps a stable
    workspace. If it is missing during early adapter initialization, the shared
    projects root is returned so no throwaway session directory is created.
    """
    overridden = _dispatch_path(
        PathCategory.PROJECT_SESSION_WORKSPACE,
        session_id=session_id,
    )
    if overridden is not None:
        _ensure_dir(overridden)
        return overridden
    base = get_default_project_workspace_dir()
    raw_session = str(session_id or "").strip()
    if not raw_session:
        _ensure_dir(base)
        return base
    safe_session = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_session).strip("._-")
    if not safe_session:
        _ensure_dir(base)
        return base
    workspace = base / safe_session
    _ensure_dir(workspace)
    return workspace


_VALID_SESSION_ID_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,78}[A-Za-z0-9])?$"
)


def is_valid_session_id(session_id: str) -> bool:
    """Return whether a session id is safe to use as one path component."""

    return _VALID_SESSION_ID_RE.fullmatch(session_id) is not None


def get_prompt_attachment_dir() -> Path:
    """Return the legacy prompt-attachment path without creating it."""

    overridden = _dispatch_path(PathCategory.PROMPT_ATTACHMENT)
    if overridden is not None:
        return overridden
    return get_agent_workspace_dir() / "prompt_attachment"


def get_service_root_dir(service_id: str = "default") -> Path:
    """Get the service-level directory path.

    多租户架构下，service 级别存放共享数据（如日志）。
    Path: ``~/.jiuwenswarm/service_{service_id}/``
    """
    sid = str(service_id or "default").strip() or "default"
    return get_user_workspace_dir() / f"service_{sid}"


def get_agent_root_dir() -> Path:
    """Get the agent root directory path (multi-tenant default).

    Path:
    - 个人版: ``~/.jiuwenswarm/service_default/agent_default/agent/``
    - 企业版: ``~/.jiuwenswarm/workspace_default/agent/``
    （或请求绑定的 agent root ContextVar）。
    """
    overridden = _dispatch_path(PathCategory.AGENT_ROOT)
    if overridden is not None:
        return overridden
    try:
        from jiuwenswarm.server.runtime.tenant_context import get_bound_agent_root

        bound = get_bound_agent_root()
        if bound is not None:
            return bound
    except ImportError:
        logger.debug("tenant_context unavailable for agent root bind", exc_info=True)
    return get_multi_tenant_user_workspace_dir("default") / "agent"


def get_agent_root_relative_dir() -> Path:
    """Get the agent root relative path under a tenant workspace root."""
    return Path("agent")


def get_agent_workspace_relative_dir() -> Path:
    """Get the agent workspace relative path under a tenant workspace root."""
    return get_agent_root_relative_dir() / "jiuwenclaw_workspace"


_AGENT_WORKSPACE_DIR_NAMES = frozenset({"workspace", "jiuwenclaw_workspace"})


def collapse_nested_agent_workspace_dir(path: Path | str) -> Path:
    """Collapse ``.../workspace/workspace`` back to the agent workspace.

    The agent workspace is ``.../agent/workspace`` (legacy name) or
    ``.../agent/jiuwenclaw_workspace`` (current). PPT tooling historically
    used ``{cwd}/workspace`` as the session parent, which nests a second
    ``workspace`` directory when cwd is already the agent workspace.

    [PERF] 每轮回话都会以相同入参重复调用(_seed_runtime_cwd 等),resolve()
    是 real FS 调用(实测 cwd_seed 段 46-93ms/轮);同参结果按路径语义稳定,
    lru_cache 后重复调用近零成本。
    """
    return Path(_collapse_workspace_dir_cached(str(path)))


@functools.lru_cache(maxsize=8192)
def _collapse_workspace_dir_cached(path_str: str) -> str:
    resolved = Path(path_str).expanduser()
    try:
        resolved = resolved.resolve()
    except OSError:
        resolved = resolved.absolute()
    parent_name = resolved.parent.name.lower()
    if resolved.name.lower() == "workspace" and parent_name in _AGENT_WORKSPACE_DIR_NAMES:
        return str(resolved.parent)
    return str(resolved)


def get_agent_sessions_relative_dir() -> Path:
    """Get the agent sessions relative path under a tenant workspace root."""
    return get_agent_root_relative_dir() / "sessions"


def _normalize_tenant_id(value: str | None) -> str:
    return str(value or "").strip()


def _require_workspace_key(workspace_key: str | None) -> str:
    """Normalize and require non-empty ``workspace_key`` for ``workspace_{key}/`` paths."""
    from jiuwenswarm.common.local_env_config import normalize_env_ns_id

    wk = _normalize_tenant_id(workspace_key)
    if not wk:
        raise ValueError(f"workspace_key required: workspace_key={workspace_key!r}")
    return normalize_env_ns_id(wk, default=wk)


def _require_tenant_ids(service_id: str | None, agent_id: str | None) -> tuple[str, str]:
    """Require non-empty ``service_id`` and ``agent_id`` (env/routing，非磁盘根)."""
    sid = _normalize_tenant_id(service_id)
    aid = _normalize_tenant_id(agent_id)
    if not sid or not aid:
        raise ValueError(
            f"tenant id required: agent_id={agent_id!r}, service_id={service_id!r}"
        )
    return sid, aid


def _effective_workspace_key(workspace_key: str | None = None) -> str:
    """Explicit ``workspace_key`` > bound key > ``default``."""
    if workspace_key is not None:
        return _require_workspace_key(workspace_key)
    try:
        from jiuwenswarm.server.runtime.tenant_context import get_bound_workspace_key
    except ImportError:
        return "default"

    bound = get_bound_workspace_key()
    if bound is not None:
        return _require_workspace_key(bound)
    return "default"


def get_multi_tenant_user_workspace_dir(
    workspace_key: str | None = None,
    *,
    service_id: str | None = None,
    agent_id: str | None = None,
) -> Path:
    """租户工作区根目录（企业版 / 个人版隔离策略不同）。

    - 企业版: ``~/.jiuwenswarm/workspace_{workspace_key}``
    - 个人版: ``~/.jiuwenswarm/service_{service_id}/agent_{agent_id}``
      （显式 sid/aid > bound env_ns > ``default``/``default``）
    """
    if is_enterprise():
        wk = _require_workspace_key(
            workspace_key if workspace_key is not None else "default"
        )
        return get_user_workspace_dir() / f"workspace_{wk}"

    from jiuwenswarm.common.local_env_config import resolve_env_ns

    sid, aid = resolve_env_ns(service_id, agent_id)
    return get_user_workspace_dir() / f"service_{sid}" / f"agent_{aid}"


def get_tenant_agent_workspace_dir(workspace_key: str | None = None) -> Path:
    """DeepAgent 工作区：``<tenant_root>/agent/jiuwenclaw_workspace``.

    企业版 tenant_root 为 ``workspace_{key}``；个人版为 ``service_default/agent_default``。
    """
    wk = _effective_workspace_key(workspace_key)
    return get_multi_tenant_user_workspace_dir(wk) / get_agent_workspace_relative_dir()


def seed_tenant_agent_workspace(tenant_root: Path) -> None:
    """为租户工作区补种 DeepAgent 标准模板文件（幂等，已存在一律跳过）。
 
    ``prepare_workspace`` 只初始化默认租户（个人版 ``service_default/agent_default``），
    其余租户目录（个人版 ``service_{sid}/agent_{aid}``，如 officeclaw 渠道的
    agent_office）由 TenantAgentPool 懒创建，此前从未播种 AGENT/SOUL/IDENTITY/
    HEARTBEAT/USER/MEMORY.md 等模板。首次进入某租户请求时调用本函数补齐，
    使 write_memory/read_memory 等记忆工具有完整的工作区骨架。
    """
    workspace = Path(tenant_root) / get_agent_workspace_relative_dir()
    memory_dir = workspace / "memory"
    memory_dir.mkdir(parents=True, exist_ok=True)
 
    package_root = _find_package_root()
    if package_root is None:
        logger.warning("seed_tenant_agent_workspace: package root not found, skip seeding")
        return
    template_workspace = package_root / "resources" / "agent" / "workspace"
    if not template_workspace.is_dir():
        logger.warning(
            "seed_tenant_agent_workspace: template missing: %s, skip seeding", template_workspace,
        )
        return
 
    resolved_lang = _resolve_preferred_language(get_config_file(), None)
    suffix = "_ZH" if resolved_lang == "zh" else "_EN"
    # (模板内相对路径, 落盘相对路径)，多语言文件去掉 _ZH/_EN 后缀
    entries: list[tuple[str, str]] = [
        (f"AGENT{suffix}.md", "AGENT.md"),
        (f"HEARTBEAT{suffix}.md", "HEARTBEAT.md"),
        (f"IDENTITY{suffix}.md", "IDENTITY.md"),
        (f"SOUL{suffix}.md", "SOUL.md"),
        ("USER.md", "USER.md"),
        (f"memory/MEMORY{suffix}.md", "memory/MEMORY.md"),
    ]
    added: list[str] = []
    for src_rel, dst_rel in entries:
        src = template_workspace / src_rel
        if not src.is_file():
            continue
        dst = workspace / dst_rel
        if dst.exists():
            continue
        try:
            shutil.copy2(src, dst)
            added.append(dst_rel)
        except OSError as e:
            logger.warning("seed_tenant_agent_workspace: copy %s failed: %s", dst_rel, e)
    if added:
        logger.info(
            "seed_tenant_agent_workspace: %s -> %s", ", ".join(added), workspace,
        )


def get_tenant_agent_skills_dirs(workspace_key: str | None = None) -> list[Path]:
    """多租户 skills 目录（与 ``JiuWenSwarm`` / ``SkillManager`` 落盘路径一致）."""
    return [get_tenant_agent_workspace_dir(workspace_key) / "skills"]


def get_multi_tenant_skill_dirs(workspace_key: str | None = None) -> list[Path]:
    """Resolve the skills directory list for multi-tenant / single-tenant mode.

    - 显式提供 ``workspace_key``: ``[<tenant_root>/agent/jiuwenclaw_workspace/skills]``
      （企业版 tenant_root=``workspace_{key}``，个人版固定 ``service_default/agent_default``）。
    - 未提供: ``[get_agent_skills_dir()]``（不读 bound key，避免误进多租户树）.
    """
    if workspace_key is not None:
        return get_tenant_agent_skills_dirs(workspace_key)
    return [get_agent_skills_dir()]


def get_agent_home_dir() -> Path:
    return get_agent_root_dir() / "home"


def get_agent_memory_dir() -> Path:
    """Get the agent memory directory path.

    Uses DeepAgent standard workspace location for unified workspace.

    Returns:
        Path to memory directory: ~/.jiuwenswarm/agent/jiuwenclaw_workspace/memory
    """
    overridden = _dispatch_path(PathCategory.MEMORY)
    if overridden is not None:
        return overridden
    return get_agent_workspace_dir() / "memory"


def get_agent_skills_dir() -> Path:
    """Get the agent skills directory path.

    Uses DeepAgent standard workspace location for unified workspace.

    Returns:
        Path to skills directory: ~/.jiuwenswarm/agent/jiuwenclaw_workspace/skills
    """
    overridden = _dispatch_path(PathCategory.SKILLS)
    if overridden is not None:
        return overridden
    return get_agent_workspace_dir() / "skills"


JIUWENSWARM_SHARED_SKILLS_DIRS_ENV = "JIUWENSWARM_SHARED_SKILLS_DIRS"
# Relay still emits the legacy name; tip ingest remaps it to the canonical key.
JIUWENCLAW_SHARED_SKILLS_DIRS_ENV = "JIUWENCLAW_SHARED_SKILLS_DIRS"


def parse_shared_skills_dirs_raw(raw: str) -> list[Path]:
    """Parse SHARED_SKILLS_DIRS value into deduplicated absolute paths."""
    text = (raw or "").strip()
    if not text:
        return []

    dirs: list[Path] = []
    seen: set[str] = set()
    for part in [part.strip() for part in text.split(os.pathsep) if part.strip()]:
        path = Path(part).expanduser().resolve()
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        dirs.append(path)
    return dirs


def get_shared_agent_skills_dirs() -> list[Path]:
    """Read shared skill roots from tip/env (OfficeClaw ``office-claw-skills`` etc.).

    Reads canonical ``JIUWENSWARM_SHARED_SKILLS_DIRS``; ``read_env`` also
    resolves relay ``JIUWENCLAW_SHARED_SKILLS_DIRS`` via product-key aliasing.
    """
    from jiuwenswarm.common.local_env_config import read_env

    overridden = _dispatch_path(PathCategory.SHARED_SKILLS_DIRS)
    if overridden is not None:
        return overridden
    raw = read_env(JIUWENSWARM_SHARED_SKILLS_DIRS_ENV, "")
    if not raw or not raw.strip():
        return []
    return parse_shared_skills_dirs_raw(raw.strip())


def merge_shared_skills_trusted_dirs(
    trusted_dirs: list[str] | None = None,
) -> list[str]:
    """Union CLI ``trusted_dirs`` with shared skill roots for file_guard allow.

    Aligns GitCode !4622 ``file_guard.global`` whitelist: tip/overlay (via
    ``get_shared_agent_skills_dirs``) ∪ ``os.environ``, pathsep-split.
    ``PermissionInterruptRail.set_trusted_dirs`` replaces the list, so callers
    must re-merge on every hot update.
    """
    merged: list[str] = []
    seen: set[str] = set()

    def _add(raw: str) -> None:
        text = str(raw).strip()
        if not text:
            return
        try:
            text = str(Path(text).expanduser().resolve())
        except (OSError, RuntimeError, ValueError):
            pass
        if text in seen:
            return
        seen.add(text)
        merged.append(text)

    for item in trusted_dirs or []:
        if item:
            _add(str(item))
    for path in get_shared_agent_skills_dirs():
        _add(str(path))
    for key in (
        JIUWENSWARM_SHARED_SKILLS_DIRS_ENV,
        JIUWENCLAW_SHARED_SKILLS_DIRS_ENV,
    ):
        for path in parse_shared_skills_dirs_raw(os.environ.get(key, "") or ""):
            _add(str(path))
    return merged


def resolve_agent_registered_skill_dirs() -> list[Path]:
    """Resolve skill dirs: request-bound override, shared tip dirs, else workspace."""
    try:
        from jiuwenswarm.server.runtime.agent_adapter.session_skill_dirs import (
            get_session_registered_skill_dirs,
        )

        bound = get_session_registered_skill_dirs()
    except Exception:
        bound = None
    if bound:
        return [Path(p) for p in bound]
    shared = get_shared_agent_skills_dirs()
    if shared:
        return shared
    return [get_agent_skills_dir()]


def resolve_team_skill_library_dirs() -> list[Path]:
    """Skill library roots for team ``SkillUse`` / listings.

    Same ordered roots as DeepAdapter (:func:`resolve_agent_registered_skill_dirs`):
    request-bound dirs, else ``JIUWEN*_SHARED_SKILLS_DIRS``, else workspace skills.
    Team rails must scan this list so Ace SHARED tips are not pinned to an empty
    ``agent_* / skills`` workspace folder.
    """
    return list(resolve_agent_registered_skill_dirs())


def primary_team_skill_library_dir() -> Path:
    """Single-path pin for ``configure_global_skills_dir`` and write targets.

    Agent-core's ``global_skills_dir()`` is still one path. When tip registers
    multiple roots (Ace: official ``office-claw-skills`` then writable
    ``.office-claw/skills``), prefer the **last** so Hub / evolution / create
    land in the user library rather than the official tree. Pure Web with no
    SHARED tip keeps the single workspace skills directory.
    """
    dirs = resolve_agent_registered_skill_dirs()
    if not dirs:
        return get_agent_skills_dir()
    return dirs[-1]


def get_interactions_dir() -> Path:
    """Get the interactions directory for pending interaction contexts.

    Returns:
        Path to interactions directory: {workspace}/agent/jiuwenclaw_workspace/interactions
    """
    overridden = _dispatch_path(PathCategory.INTERACTIONS)
    if overridden is not None:
        return overridden
    return get_agent_workspace_dir() / "interactions"


def get_cron_jobs_path() -> Path:
    """Legacy global cron_jobs.json (pre-tenant Gateway). Prefer per-tenant helpers."""
    return get_agent_home_dir() / "cron_jobs.json"


def resolve_gateway_cron_jobs_path_template() -> str:
    """Absolute path template for Gateway cron PersistentStore / CronJobStore."""
    return str(
        (
            get_user_workspace_dir()
            / "gateway"
            / "cron"
            / "service_{service_id}"
            / "agent_{agent_id}"
            / "cron_jobs.json"
        ).resolve()
    )


def resolve_gateway_cron_jobs_path(
    service_id: str | None = None,
    agent_id: str | None = None,
) -> Path:
    """Gateway per-tenant cron store: ``gateway/cron/service_{sid}/agent_{aid}/cron_jobs.json``."""
    sid = str(service_id or "default").strip() or "default"
    aid = str(agent_id or "default").strip() or "default"
    return Path(
        resolve_gateway_cron_jobs_path_template().format(
            service_id=sid,
            agent_id=aid,
        )
    )


def resolve_tenant_agent_root_dir(
    workspace_key: str | None = None,
    *,
    service_id: str | None = None,
    agent_id: str | None = None,
) -> Path:
    """Resolve ``<tenant_root>/agent``.

    企业版 ``tenant_root`` 为 ``workspace_{key}``；个人版为
    ``service_{service_id}/agent_{agent_id}``。

    When all scope fields are omitted: bound agent root (request context) >
    bound ``workspace_key`` > ``default``.
    """
    if workspace_key is None and service_id is None and agent_id is None:
        try:
            from jiuwenswarm.server.runtime.tenant_context import get_bound_agent_root

            bound = get_bound_agent_root()
            if bound is not None:
                return bound
        except ImportError:
            pass
    wk = _effective_workspace_key(workspace_key)
    return get_multi_tenant_user_workspace_dir(
        wk,
        service_id=service_id,
        agent_id=agent_id,
    ) / "agent"


def resolve_tenant_agent_workspace_dir(
    workspace_key: str | None = None,
    *,
    service_id: str | None = None,
    agent_id: str | None = None,
) -> Path:
    """Resolve ``<tenant_root>/agent/jiuwenclaw_workspace``."""
    return resolve_tenant_agent_root_dir(
        workspace_key,
        service_id=service_id,
        agent_id=agent_id,
    ) / "jiuwenclaw_workspace"


def resolve_tenant_sessions_dir(
    workspace_key: str | None = None,
    *,
    service_id: str | None = None,
    agent_id: str | None = None,
) -> Path:
    """Resolve ``<tenant_root>/agent/sessions``."""
    return resolve_tenant_agent_root_dir(
        workspace_key,
        service_id=service_id,
        agent_id=agent_id,
    ) / "sessions"


def resolve_cron_tenant_scope(
    *,
    service_id: str | None = None,
    agent_id: str | None = None,
    metadata: dict | None = None,
    params: dict | None = None,
    log_prefix: str = "[Cron]",
) -> tuple[str, str]:
    """Resolve cron tenant ids; missing values fall back to default/default."""
    sid = service_id
    aid = agent_id
    if sid is None and isinstance(metadata, dict):
        sid = metadata.get("service_id")
    if aid is None and isinstance(metadata, dict):
        aid = metadata.get("agent_id")
    if sid is None and isinstance(params, dict):
        sid = params.get("service_id")
    if aid is None and isinstance(params, dict):
        aid = params.get("agent_id")
    sid_s = str(sid).strip() if sid is not None else ""
    aid_s = str(aid).strip() if aid is not None else ""
    if not sid_s or not aid_s:
        logger.warning(
            "%s missing service_id/agent_id; fallback to default/default (sid=%r aid=%r)",
            log_prefix,
            sid,
            aid,
        )
    return sid_s or "default", aid_s or "default"


def get_deepagent_todo_dir() -> Path:
    """Get the DeepAgent todo directory path.

    Returns:
        Path to todo directory: ~/.jiuwenswarm/agent/jiuwenclaw_workspace/todo
    """
    overridden = _dispatch_path(PathCategory.TODO)
    if overridden is not None:
        return overridden
    return get_agent_workspace_dir() / "todo"


def get_deepagent_messages_dir() -> Path:
    """Get the DeepAgent messages directory path.

    Returns:
        Path to messages directory: ~/.jiuwenswarm/agent/jiuwenclaw_workspace/messages
    """
    overridden = _dispatch_path(PathCategory.MESSAGES)
    if overridden is not None:
        return overridden
    return get_agent_workspace_dir() / "messages"


def get_deepagent_agents_dir() -> Path:
    """Get the DeepAgent agents (sub-agent) directory path.

    Returns:
        Path to agents directory: ~/.jiuwenswarm/agent/jiuwenclaw_workspace/agents
    """
    overridden = _dispatch_path(PathCategory.AGENTS)
    if overridden is not None:
        return overridden
    return get_agent_workspace_dir() / "agents"


def get_deepagent_heartbeat_path() -> Path:
    """Get the DeepAgent HEARTBEAT.md file path.

    Returns:
        Path to HEARTBEAT.md: ~/.jiuwenswarm/agent/jiuwenclaw_workspace/HEARTBEAT.md
    """
    overridden = _dispatch_path(PathCategory.WORKSPACE_MD, node="HEARTBEAT.md")
    if overridden is not None:
        return overridden
    return get_agent_workspace_dir() / "HEARTBEAT.md"


def get_deepagent_agent_md_path() -> Path:
    """Get the DeepAgent AGENT.md file path.

    Returns:
        Path to AGENT.md: ~/.jiuwenswarm/agent/jiuwenclaw_workspace/AGENT.md
    """
    overridden = _dispatch_path(PathCategory.WORKSPACE_MD, node="AGENT.md")
    if overridden is not None:
        return overridden
    return get_agent_workspace_dir() / "AGENT.md"


def get_deepagent_soul_md_path() -> Path:
    """Get the DeepAgent SOUL.md file path.

    Returns:
        Path to SOUL.md: ~/.jiuwenswarm/agent/jiuwenclaw_workspace/SOUL.md
    """
    overridden = _dispatch_path(PathCategory.WORKSPACE_MD, node="SOUL.md")
    if overridden is not None:
        return overridden
    return get_agent_workspace_dir() / "SOUL.md"


def get_deepagent_identity_md_path() -> Path:
    """Get the DeepAgent IDENTITY.md file path.

    Returns:
        Path to IDENTITY.md: ~/.jiuwenswarm/agent/jiuwenclaw_workspace/IDENTITY.md
    """
    overridden = _dispatch_path(PathCategory.WORKSPACE_MD, node="IDENTITY.md")
    if overridden is not None:
        return overridden
    return get_agent_workspace_dir() / "IDENTITY.md"


def get_deepagent_user_md_path() -> Path:
    """Get the DeepAgent USER.md file path.

    Returns:
        Path to USER.md: ~/.jiuwenswarm/agent/jiuwenclaw_workspace/USER.md
    """
    overridden = _dispatch_path(PathCategory.WORKSPACE_MD, node="USER.md")
    if overridden is not None:
        return overridden
    return get_agent_workspace_dir() / "USER.md"


def get_builtin_skills_dir() -> Path:
    """Get the built-in skills directory from package resources."""
    package_root = _find_package_root()
    # 优先检查 workspace/skills 目录（标准布局）
    primary_path = package_root / "resources" / "agent" / "workspace" / "skills"
    # is_dir() 不存在时即为 False，与原先 exists() and is_dir() 等价，少一次 stat
    if primary_path.is_dir():
        return primary_path
    # 回退到 skills 目录
    fallback_path = package_root / "resources" / "agent" / "skills"
    return fallback_path


def get_agent_sessions_dir() -> Path:
    """Get sessions directory (bound tenant or ``workspace_default``).

    Path: ``~/.jiuwenswarm/workspace_default/agent/sessions``
    (or the request-bound tenant sessions dir when ContextVar is set).
    """
    overridden = _dispatch_path(PathCategory.SESSIONS)
    if overridden is not None:
        return overridden
    return get_agent_root_dir() / "sessions"


def get_agent_evolution_trajectories_dir(workspace_key: str | None = None) -> Path:
    """Get the evolution execution trajectories directory.

    Path: ``workspace_{key}/agent/evolution_trajectories``
    """
    overridden = _dispatch_path(PathCategory.EVOLUTION_TRAJECTORIES, explicit=workspace_key)
    if overridden is not None:
        return overridden
    if workspace_key is not None:
        return resolve_tenant_agent_root_dir(workspace_key) / "evolution_trajectories"
    return get_agent_root_dir() / "evolution_trajectories"


# 当前 git 分支解析（带短 TTL 缓存），用于 /resume 按分支过滤会话。
# 对齐 Claude Code：非 git 目录 / detached HEAD / 任何失败一律返回 "HEAD" 哨兵值。
_GIT_BRANCH_CACHE: dict[str, tuple[float, str]] = {}
_GIT_BRANCH_TTL_SECONDS = 5.0


def resolve_git_branch(project_dir: str | None) -> str:
    """返回 ``project_dir`` 当前 git 分支，取不到时返回哨兵 ``"HEAD"``。

    结果按 ``project_dir`` 缓存数秒，避免在 session.list / 每次聊天请求时
    频繁 spawn git 进程。
    """
    if not project_dir or not os.path.isdir(project_dir):
        return "HEAD"
    now = time.time()
    cached = _GIT_BRANCH_CACHE.get(project_dir)
    if cached and now - cached[0] < _GIT_BRANCH_TTL_SECONDS:
        return cached[1]
    branch = "HEAD"
    git_bin = shutil.which("git")
    if git_bin:
        try:
            import subprocess

            result = subprocess.run(
                [git_bin, "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True,
                text=True,
                timeout=5,
                cwd=project_dir,
            )
            if result.returncode == 0:
                branch = result.stdout.strip() or "HEAD"
        except Exception:
            branch = "HEAD"
    _GIT_BRANCH_CACHE[project_dir] = (now, branch)
    return branch


def get_checkpoint_dir() -> Path:
    """Get the default checkpoint directory.

    Path:
    - 个人版: ``~/.jiuwenswarm/service_default/agent_default/.checkpoint``
    - 企业版: ``~/.jiuwenswarm/workspace_default/.checkpoint``

    Per-agent isolation uses ``set_checkpoint`` / ``get_multi_tenant_user_workspace_dir``.
    """
    overridden = _dispatch_path(PathCategory.CHECKPOINT)
    if overridden is not None:
        return overridden
    return get_multi_tenant_user_workspace_dir("default") / ".checkpoint"


def _resolve_logs_service_id(service_id: str | None = None) -> str:
    """Resolve service_id for logs: explicit > bound env_ns > default."""
    if service_id is not None:
        return str(service_id).strip() or "default"
    try:
        from jiuwenswarm.common.local_env_config import get_bound_agent_env_ns

        ns = get_bound_agent_env_ns()
        if ns is not None:
            return str(ns[0]).strip() or "default"
    except Exception:
        logger.debug("resolve logs service_id from bound env_ns failed", exc_info=True)
    return "default"


def get_logs_dir(service_id: str | None = None) -> Path:
    """Get the logs directory path (service-level).

    Path: ``~/.jiuwenswarm/service_{sid}/.logs``

    ``service_id`` 解析顺序：显式参数 > 当前 ``bind_agent_env_ns`` 的 sid > ``default``。
    进程启动时的 FileHandler（``setup_logger``）通常无 bind，仍落在 ``service_default/.logs``。
    """
    overridden = _dispatch_path(PathCategory.LOGS, explicit=service_id)
    if overridden is not None:
        return overridden
    log_root_path = os.getenv("LOG_ROOT_PATH", "").strip()
    if log_root_path:
        return Path(log_root_path).expanduser().resolve()
    sid = _resolve_logs_service_id(service_id)
    return get_service_root_dir(sid) / ".logs"


def get_xy_tmp_dir() -> Path:
    workspace_dir = get_user_workspace_dir()
    xy_tmp_dir = workspace_dir / "tmp" / "xiaoyi"
    xy_tmp_dir.mkdir(parents=True, exist_ok=True)
    return xy_tmp_dir


def get_env_file() -> Path:
    return get_config_dir() / ".env"


def reset_free_search_runtime_flags() -> None:
    """No-op: free-search engine defaults live in the Track B tip.

    历史上这里把两个开关写进 ``os.environ``，但唯一读者（``web_search/free.py``）
    经 ``read_env_if_set`` 只读 tip/overlay——写 ``os.environ`` 从不生效，反而把
    黑名单业务键驻留进进程环境（子进程 ``printenv`` 可见）。默认关闭由 sync
    下发的 ``FREE_SEARCH_*='false'`` 与 config UI 的 ``set_os_environ`` 承担。
    """
    logger.debug("reset_free_search_runtime_flags: no-op (free-search flags live in Track B tip)")


def get_config_file() -> Path:
    """Get the config.yaml file path."""
    return get_config_dir() / "config.yaml"


def is_package_installation() -> bool:
    """Check if running from package installation."""
    return _detect_installation_mode()


# 日志文本脱敏统一走 infrastructure.log_masking（Filter + 引擎内置/库规则）。
from jiuwenswarm.infrastructure.log_masking import SensitiveDataFilter  # noqa: E402

# LogMaskingEngine 调用失败计数（避免在日志热路径上静默吞异常）。
_sanitize_engine_fallback_failures = 0


def _sanitize_log_text(text: str) -> str:
    """对自由文本做敏感信息脱敏，统一委托 ``LogMaskingEngine``。"""
    if not text:
        return text
    try:
        from jiuwenswarm.infrastructure.log_masking.engine import LogMaskingEngine

        return LogMaskingEngine.get_instance().sanitize(text)
    except Exception as exc:
        # 不能走 logging：可能被 Filter / source masking 调用，写日志会递归。
        global _sanitize_engine_fallback_failures
        _sanitize_engine_fallback_failures += 1
        if _sanitize_engine_fallback_failures == 1:
            print(
                "[jiuwenswarm] LogMaskingEngine sanitize failed, "
                f"returning unsanitized text: {exc!r}",
                file=sys.stderr,
            )
        return text


def mask_sensitive(text: Any) -> str:
    """对任意文本做敏感信息脱敏，返回脱敏后的字符串。

    作为对外稳定接口：调用方（如 ``agent_ws_server`` 打印模型配置/环境变量）
    应统一走本函数，避免各自硬编码键名匹配（例如只命中 ``API_KEY``、漏掉
    ``OPENAI_API_KEY`` / ``VISION_API_KEY`` 等带前缀变体）造成明文泄露。
    """
    if text is None:
        return ""
    return _sanitize_log_text(str(text))


def build_log_identity(record: logging.LogRecord) -> str:
    """从 record.user_id/domain_id/app_id 拼文本 identity 片段（null 输出 ``null``）。"""
    parts = []
    for field in ("user_id", "domain_id", "app_id"):
        v = getattr(record, field, None)
        parts.append(f"{field}={v if v is not None else 'null'}")
    return " " + " ".join(parts) + " "


class JsonOnlyFormatter(logging.Formatter):
    """只输出message内容，不添加任何前缀（时间戳、级别、logger名）"""

    def format(self, record: logging.LogRecord) -> str:
        return record.getMessage()


# 源头脱敏是否已安装（全局，避免重复设置 LogRecordFactory）。
_source_record_masking_installed = False
# 源头脱敏失败计数（脱敏异常时递增；运维可通过此值监控脱敏失效，避免静默泄露）。
_source_masking_failures = 0


def install_source_record_masking() -> None:
    """在 LogRecord 创建层（``logging.setLogRecordFactory``）安装源头脱敏。

    这是比 handler 上挂 ``SensitiveDataFilter`` 更彻底的兜底层：无论哪个 logger
    发出的 record——包括 **jiuwenswarm 命名空间之外**的第三方库（openjiuwen /
    openai / httpx / urllib3 等，它们自带 handler、不 propagate 到 jiuwenswarm
    根 logger），在 LogRecord **创建瞬间**就被脱敏 message 与 traceback，
    保证任何来源的 api_key 都不明文落盘。

    覆盖场景：
    - ``app_agentserver.py`` 用 ``logging.getLogger("openjiuwen.harness.security")``
      等 openjiuwen 命名空间 logger；
    - clawee（yuanrong faas）拉起的 AgentServer 内 openjiuwen SDK 自有 logger；
    - httpx/openai SDK 在 DEBUG 级别打印请求头（含 Authorization）。

    复用 ``_sanitize_log_text``（委托 LogMaskingEngine），与 handler 层
    ``SensitiveDataFilter`` 共存为双保险。幂等，重复调用安全。
    """
    global _source_record_masking_installed
    if _source_record_masking_installed:
        return

    old_factory = logging.getLogRecordFactory()

    def _sanitizing_record_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = old_factory(*args, **kwargs)
        try:
            # request_id 注入（与 agent-core ContextFilter 同源 ContextVar），
            # 供诊断证据按 request_id 精确过滤日志。失败时留空，不阻断日志。
            try:
                from openjiuwen.extensions.observability.span_context import (
                    get_current_request_id,
                )

                record.request_id = get_current_request_id()
            except Exception:
                record.request_id = ""
            # request_id 展示片段：空时不留 [req=]（避免每行带空标签噪音），
            # 非空时为 "[req=xxx] "。原始 record.request_id 保留供
            # _is_diagnosis_record 精确匹配（diagnosis- 前缀）。
            record.req_tag = f"[req={record.request_id}] " if record.request_id else ""
            # message 脱敏（含 %s/format 格式化后的最终文本）。
            msg = record.getMessage()
            record.msg = _sanitize_log_text(msg)
            record.args = ()
            # traceback 脱敏：traceback 由 Formatter.formatException 从
            # record.exc_text 单独渲染，getMessage 覆盖不到。此处提前渲染并脱敏，
            # 清空 exc_info 使 Formatter 复用已脱敏的 exc_text。
            exc_info = record.exc_info
            if exc_info and not record.exc_text:
                import traceback as _tb

                formatted = "".join(_tb.format_exception(exc_info[1]))
                record.exc_text = _sanitize_log_text(formatted)
                record.exc_info = None
            elif record.exc_text:
                record.exc_text = _sanitize_log_text(record.exc_text)
        except Exception:
            # 永不因脱敏失败而阻断日志输出。但记录失败（计数 + 首次 stderr 提示），
            # 避免静默吞掉异常导致 api_key 在无感知下明文泄露。
            global _source_masking_failures
            _source_masking_failures += 1
            if _source_masking_failures == 1:
                # 仅首次打 stderr（不用 logging，避免自循环），提示运维脱敏失效。
                # 后续仅靠计数器累积，避免高频失败刷屏。
                print(
                    "[jiuwenswarm] source record masking failed — secrets may be "
                    "exposed in logs; check _source_masking_failures counter",
                    file=sys.stderr,
                )
        return record

    logging.setLogRecordFactory(_sanitizing_record_factory)
    _source_record_masking_installed = True


def _resolve_logging_format() -> str:
    """解析日志格式（text/json/dual）。优先级 env > config.yaml > default(text)。"""
    env_format = os.getenv("JIUWENSWARM_LOG_FORMAT")
    if env_format:
        v = env_format.strip().lower()
        if v in ("text", "json", "dual"):
            return v
        logger.warning("无效的 JIUWENSWARM_LOG_FORMAT: '%s'，使用默认 'text'", env_format)
    try:
        cfg = _load_logging_config_from_yaml()
        if cfg:
            v = cfg.get("format")
            if v and v in ("text", "json", "dual"):
                return v
            # 向后兼容：dual_output.enabled=true -> dual
            dual = cfg.get("dual_output")
            if isinstance(dual, dict) and dual.get("enabled") is True:
                logger.warning("检测到旧配置 dual_output.enabled=true，已映射为 format=dual")
                return "dual"
    except Exception as e:
        logger.warning("加载 config.yaml 的 logging.format 失败: %s", e)
    return "text"


def _resolve_output_switches() -> dict[str, bool]:
    """解析 console_enabled/file_enabled。优先级 env > config.yaml > default(True)。"""
    result = {"console_enabled": True, "file_enabled": True}

    def _env_bool(env_name: str) -> bool | None:
        raw = os.getenv(env_name)
        if raw is None:
            return None
        v = raw.strip().lower()
        if v in ("true", "1", "yes", "on"):
            return True
        if v in ("false", "0", "no", "off"):
            return False
        logger.warning("无效的 %s: '%s'，使用默认 true", env_name, raw)
        return None

    ce = _env_bool("JIUWENSWARM_LOG_CONSOLE_ENABLED")
    fe = _env_bool("JIUWENSWARM_LOG_FILE_ENABLED")
    try:
        cfg = _load_logging_config_from_yaml()
    except Exception:
        cfg = {}
    if ce is None and cfg:
        ce = cfg.get("console_enabled")
    if fe is None and cfg:
        fe = cfg.get("file_enabled")
    if isinstance(ce, bool):
        result["console_enabled"] = ce
    elif ce is not None:
        logger.warning("config.yaml logging.console_enabled 非布尔: %s，使用默认 true", ce)
    if isinstance(fe, bool):
        result["file_enabled"] = fe
    elif fe is not None:
        logger.warning("config.yaml logging.file_enabled 非布尔: %s，使用默认 true", fe)
    return result


def _validate_json_config(config: dict) -> dict:
    """验证 logging.json.* 字段。"""
    if config.get("timestamp_format") not in ("text", "iso8601"):
        logger.warning("无效 logging.json.timestamp_format，使用默认 'text'")
        config["timestamp_format"] = "text"
    if "include_component" in config and not isinstance(config["include_component"], bool):
        logger.warning("无效 logging.json.include_component，使用默认 True")
        config["include_component"] = True
    if "sanitize_sensitive_data" in config and not isinstance(config["sanitize_sensitive_data"], bool):
        logger.warning("无效 logging.json.sanitize_sensitive_data，使用默认 True")
        config["sanitize_sensitive_data"] = True
    if config.get("exc_info_style", "simple") not in ("simple", "full"):
        config["exc_info_style"] = "simple"
    return config


def _resolve_json_config() -> dict[str, Any]:
    """解析 logging.json 子段（带默认值 + 验证）。"""
    default = {
        "timestamp_format": "text",
        "include_component": True,
        "sanitize_sensitive_data": True,
        "exc_info_style": "simple",
    }
    cfg = _load_logging_config_from_yaml()
    if not cfg:
        return default
    json_cfg = cfg.get("json", {})
    if not isinstance(json_cfg, dict):
        return default
    result = default.copy()
    result.update(json_cfg)
    return _validate_json_config(result)


class JsonUserVisibleFormatter(jsonlogger.JsonFormatter if jsonlogger else logging.Formatter):
    """JSON 格式化日志输出。

    继承 pythonjsonlogger.JsonFormatter（缺失时降级为 logging.Formatter）。
    字段顺序：timestamp → process → session_id → level → user_tag →
    user_id/domain_id/app_id → logger → lineno → message → component → user_visible。
    身份字段始终输出（null 便于聚合）。复用 dev-stable 的 _log_component_from_logger_name 与 _sanitize_log_text。
    """

    _FIELD_RENAME_MAP = {"asctime": "timestamp", "levelname": "level", "name": "logger"}

    def __init__(self, timestamp_format: str = "text", include_component: bool = True,
                 sanitize_sensitive_data: bool = True, exc_info_style: str = "simple", *args, **kwargs):
        if jsonlogger is None:
            fmt = kwargs.pop("fmt", "%(asctime)s %(levelname)s %(name)s %(message)s")
            datefmt = kwargs.pop("datefmt", "%Y-%m-%d %H:%M:%S")
            super().__init__(fmt, datefmt)
        else:
            fmt = "%(asctime)s %(levelname)s %(name)s %(message)s"
            datefmt = "%Y-%m-%d %H:%M:%S"
            kwargs["json_ensure_ascii"] = False
            super().__init__(fmt, datefmt, *args, **kwargs)
        self.timestamp_format = timestamp_format
        self.include_component = include_component
        self.sanitize_sensitive_data = sanitize_sensitive_data
        self.exc_info_style = exc_info_style

    def add_fields(self, log_record: dict, record: logging.LogRecord, message_dict: dict) -> None:
        if jsonlogger is None:
            return
        super().add_fields(log_record, record, message_dict)
        if "user_visible" in log_record:
            del log_record["user_visible"]
        for old, new in self._FIELD_RENAME_MAP.items():
            if old in log_record:
                log_record[new] = log_record.pop(old)
        if "timestamp" in log_record and self.timestamp_format == "text":
            ts = log_record["timestamp"]
            if isinstance(ts, str):
                try:
                    dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
                    log_record["timestamp"] = dt.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
                except (ValueError, TypeError):
                    log_record["timestamp"] = ts  # 解析失败保留原 ISO 字符串
        ordered: OrderedDict = OrderedDict()
        if "timestamp" in log_record:
            ordered["timestamp"] = log_record["timestamp"]
        ordered["process"] = record.process
        ordered["session_id"] = getattr(record, "session_id", None) or NO_SESSION_ID
        if "level" in log_record:
            ordered["level"] = log_record["level"]
        user_tag = getattr(record, "user_tag", None)
        if user_tag:
            ordered["user_tag"] = user_tag
        ordered["user_id"] = getattr(record, "user_id", None)
        ordered["domain_id"] = getattr(record, "domain_id", None)
        ordered["app_id"] = getattr(record, "app_id", None)
        if "logger" in log_record:
            ordered["logger"] = log_record["logger"]
        ordered["lineno"] = record.lineno
        if "message" in log_record:
            ordered["message"] = log_record["message"]
        for k, v in log_record.items():
            if k not in ordered:
                ordered[k] = v
        log_record.clear()
        log_record.update(ordered)
        if self.include_component:
            log_record["component"] = _log_component_from_logger_name(record.name)
        uv = getattr(record, "user_visible", None)
        if uv in ("critical", "progress"):
            log_record["user_visible"] = uv
        elif uv is not None:
            logger.warning("无效 user_visible 值: '%s'，期望 'critical'/'progress'", uv)
        if self.sanitize_sensitive_data and "message" in log_record:
            log_record["message"] = _sanitize_log_text(log_record["message"])
        if "exc_info" in log_record and log_record["exc_info"] and self.exc_info_style == "simple":
            ei = log_record["exc_info"]
            if isinstance(ei, tuple) and len(ei) >= 2:
                log_record["exc_info"] = f"{ei[0].__name__}: {ei[1]}"


class LoggingTagConfig:
    """用户可见性 Tag 配置。env > config.yaml > default(True)。"""

    user_visible: bool = True
    user_progress_visible: bool = True
    _env_prefix: str = "JIUWENSWARM_LOG_"
    _skip_env_load: bool = False

    def __init__(self, skip_env_load: bool = False):
        self._skip_env_load = skip_env_load
        self._load_config()

    def _load_config(self) -> None:
        if self._skip_env_load:
            self.user_visible = True
            self.user_progress_visible = True
            return
        base_uv = True
        base_upv = True
        self.user_visible = self._load_from_env("USER_VISIBLE", base_uv)
        self.user_progress_visible = self._load_from_env("USER_PROGRESS_VISIBLE", base_upv)
        if os.getenv(f"{self._env_prefix}USER_VISIBLE") is None:
            self.user_visible = self._load_from_yaml("user_visible", self.user_visible)
        if os.getenv(f"{self._env_prefix}USER_PROGRESS_VISIBLE") is None:
            self.user_progress_visible = self._load_from_yaml("user_progress_visible", self.user_progress_visible)

    def _load_from_env(self, key: str, default: bool) -> bool:
        raw = os.getenv(f"{self._env_prefix}{key}")
        if raw is None:
            return default
        v = raw.strip().lower()
        if v in ("true", "1", "yes", "on"):
            return True
        if v in ("false", "0", "no", "off"):
            return False
        logger.warning("无效的 env %s: '%s'，使用默认 %s", f"{self._env_prefix}{key}", raw, default)
        return default

    @staticmethod
    def _load_from_yaml(key: str, default: bool) -> bool:
        try:
            cfg = _load_logging_config_from_yaml()
            if not cfg:
                return default
            tags = cfg.get("tags")
            v = tags.get(key) if isinstance(tags, dict) else None
            if v is None:
                return default
            if isinstance(v, bool):
                return v
            logger.warning("config.yaml logging.tags.%s 非布尔: %s，使用默认 %s", key, v, default)
            return default
        except Exception as e:
            logger.warning("加载 logging.tags.%s 失败: %s，使用默认 %s", key, e, default)
            return default

    def is_user_visible_enabled(self) -> bool:
        return self.user_visible

    def is_user_progress_visible_enabled(self) -> bool:
        return self.user_progress_visible


class UserVisibleTagFilter(logging.Filter):
    """按 record.user_visible 设 record.user_tag（[USER]/[USER_PROGRESS]/""）。从不丢日志，幂等。"""

    def __init__(self, tag_config: Optional[LoggingTagConfig] = None):
        super().__init__()
        self.tag_config = tag_config if tag_config is not None else LoggingTagConfig()

    def filter(self, record: logging.LogRecord) -> bool:
        uv = getattr(record, "user_visible", None)
        if uv == "critical" and self.tag_config.is_user_visible_enabled():
            record.user_tag = "[USER] "
        elif uv == "progress" and self.tag_config.is_user_progress_visible_enabled():
            record.user_tag = "[USER_PROGRESS] "
        else:
            record.user_tag = ""
        return True


class SessionIdFilter(logging.Filter):
    """从 ``log_session_id`` ContextVar 写入 ``record.session_id``。始终放行。

    须挂在 ``QueueHandler``（emit 调用线程）。挂到 ``QueueListener`` 目标
    handler 会在独立线程读到空上下文，全部变成 ``<nosid>``。
    """

    def filter(self, record: logging.LogRecord) -> bool:
        record.session_id = current_log_session_id()
        return True


class IdentityFieldFilter(logging.Filter):
    """从 IdentityStore 读身份，写入字段并预先拼好 ``record.identity``。始终放行。

    须挂在 ``SensitiveDataFilter`` **之前**，且必须在 **emit 调用线程**执行
    （例如 ``QueueHandler``）：``IdentityStore`` 基于 contextvars，挂到
    ``QueueListener`` 目标 handler 会在独立线程读到空身份。
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            from jiuwenswarm.extensions.identity_provider import IdentityStore
            identity = IdentityStore.get_identity()
        except Exception:
            identity = None
        if identity is not None:
            record.user_id = identity.user_id
            record.domain_id = identity.domain_id
            record.app_id = identity.app_id
        else:
            record.user_id = None
            record.domain_id = None
            record.app_id = None
        record.identity = build_log_identity(record)
        return True


class IdentityTextFormatter(logging.Formatter):
    """文本 Formatter：使用 Filter 阶段已写好的 ``record.identity`` 排版。

    若上游未挂 IdentityFieldFilter / SessionIdFilter（单测直调 Formatter），
    则按字段现场拼一份兜底 identity / session_id，不再在此处做脱敏。
    """

    def format(self, record: logging.LogRecord) -> str:
        if not isinstance(getattr(record, "identity", None), str):
            record.identity = build_log_identity(record)
        if not isinstance(getattr(record, "session_id", None), str):
            record.session_id = current_log_session_id()
        if not isinstance(getattr(record, "req_tag", None), str):
            rid = getattr(record, "request_id", "") or ""
            record.req_tag = f"[req={rid}] " if rid else ""
        return super().format(record)


_log_queue: _queue.SimpleQueue | None = None
_log_listener: QueueListener | None = None
# respect_handler_level is Python 3.12+; cache once for setup_logger.
_SUPPORTS_RESPECT_HANDLER_LEVEL: bool = sys.version_info >= (3, 12)


def _stop_log_listener() -> None:
    """Stop the QueueListener daemon thread at interpreter shutdown.

    setup_logger() starts a QueueListener daemon thread that blocks on queue.get().
    Without explicit stop, the thread survives to interpreter finalizing, where it
    races for the stderr BufferedWriter lock and triggers
    ``Fatal Python error: _enter_buffered_busy`` (exit code 134 / SIGABRT).
    """
    global _log_listener
    if _log_listener is None:
        return
    targets = list(_log_listener.handlers)
    _log_listener.stop()
    for handler in targets:
        try:
            handler.close()
        except Exception as exc:
            # listener 已停止，日志经 QueueHandler 会滞留队列无法输出；
            # 但 close 极少失败，此处使用 logging 模块以满足 G.LOG.02。
            logger.warning("[jiuwenswarm] log handler close failed during shutdown: %s", exc)
    _log_listener = None


def _iter_log_output_handlers() -> list[logging.Handler]:
    """Return handlers that actually write logs (listener targets when queued)."""
    if _log_listener is not None:
        return list(_log_listener.handlers)
    return list(logging.getLogger("jiuwenswarm").handlers)


def flush_queued_logs() -> None:
    """Block until queued log records are written (tests / graceful drain).

    Stops the ``QueueListener`` (which drains the queue through the sentinel),
    flushes target handlers, then restarts the listener so logging keeps working.
    """
    global _log_listener
    listener = _log_listener
    if listener is None or _log_queue is None:
        return
    targets = list(listener.handlers)
    listener.stop()
    for handler in targets:
        try:
            handler.flush()
        except OSError as exc:
            logger.warning(
                "[jiuwenswarm] log handler flush failed during drain: %s",
                exc,
            )
    if _SUPPORTS_RESPECT_HANDLER_LEVEL:
        _log_listener = QueueListener(
            _log_queue,
            *targets,
            respect_handler_level=True,
        )
    else:
        _log_listener = QueueListener(_log_queue, *targets)
    _log_listener.start()


def setup_logger(log_level: Optional[str] = None) -> logging.Logger:
    """配置 ``jiuwenswarm`` 根日志：控制台 + 分组件文件 + 汇总 full.log。

    扩展功能（迁移自 enterprise_dev）：
    - format（text/json/dual）：env JIUWENSWARM_LOG_FORMAT 或 config.yaml logging.format
    - console_enabled/file_enabled：输出开关
    - JSON：JsonUserVisibleFormatter（.json 文件）
    - 身份字段：IdentityFieldFilter（挂在 QueueHandler 上，emit 线程读取 contextvars）
    - user_visible Tag：UserVisibleTagFilter（text/dual）
    保留 dev-stable 既有的 SensitiveDataFilter + install_source_record_masking 双层脱敏。
    Filter 顺序（QueueHandler / 调用线程）：IdentityFieldFilter → SensitiveDataFilter。
    不可挂在 QueueListener 目标 handler 上：listener 在独立线程，读不到请求 contextvars，
    identity 会恒为 null。

    File/console handlers are served by a ``QueueListener`` thread so emit/flush
    I/O does not block the asyncio event loop. Source-record masking still runs
    on the caller thread (covers third-party loggers outside this root).
    """
    global _log_queue, _log_listener

    # Stop previous listener (supports repeated setup_logger calls).
    if _log_listener is not None:
        _log_listener.stop()
        for old_h in _log_listener.handlers:
            old_h.close()
        _log_listener = None
    _log_queue = _queue.SimpleQueue()
    listener_targets: list[logging.Handler] = []

    logs_root = get_logs_dir()
    logs_root.mkdir(parents=True, exist_ok=True)

    levels = _resolve_logging_levels(log_level)
    log_format = _resolve_logging_format()
    output_switches = _resolve_output_switches()
    console_enabled = output_switches["console_enabled"]
    file_enabled = output_switches["file_enabled"]

    root = logging.getLogger("jiuwenswarm")
    root.setLevel(levels.logger)
    root.propagate = False
    for handler in root.handlers[:]:
        handler.close()
        root.removeHandler(handler)

    json_config = _resolve_json_config() if log_format in ("json", "dual") else {}
    # 文本格式串（含 process/identity/user_tag/req_tag/lineno）。
    # req_tag 由 record factory 预拼为 "[req=xxx] " 或 ""（空 request_id 不留噪音）。
    text_fmt = (
        "%(asctime)s.%(msecs)03d [%(process)d] [%(session_id)s] %(levelname)s "
        "%(identity)s%(user_tag)s%(req_tag)s%(name)s:%(lineno)d: %(message)s"
    )

    if log_format in ("json", "dual"):
        json_formatter = JsonUserVisibleFormatter(
            timestamp_format=json_config.get("timestamp_format", "text"),
            include_component=json_config.get("include_component", True),
            sanitize_sensitive_data=json_config.get("sanitize_sensitive_data", True),
            exc_info_style=json_config.get("exc_info_style", "simple"),
        )
        text_formatter = IdentityTextFormatter(fmt=text_fmt, datefmt="%Y-%m-%d %H:%M:%S")
    else:
        text_formatter = IdentityTextFormatter(fmt=text_fmt, datefmt="%Y-%m-%d %H:%M:%S")
        json_formatter = None

    privacy_filter = SensitiveDataFilter()
    tag_config = LoggingTagConfig() if log_format in ("text", "dual", "json") else None
    identity_filter = IdentityFieldFilter()
    session_id_filter = SessionIdFilter()

    def _add_rotating(
        filename: str,
        level: int,
        name_filter: Optional[logging.Filter] = None,
        custom_formatter: Optional[logging.Formatter] = None,
        use_json: bool = False,
    ) -> None:
        if not file_enabled:
            return
        h = SafeRotatingFileHandler(
            filename=logs_root / filename,
            maxBytes=_LOG_FILE_MAX_BYTES,
            backupCount=_LOG_FILE_BACKUP_COUNT,
            encoding="utf-8",
        )
        h.setLevel(level)
        if custom_formatter is not None:
            h.setFormatter(custom_formatter)
        elif use_json and json_formatter is not None:
            h.setFormatter(json_formatter)
        else:
            h.setFormatter(text_formatter)
        # identity / 脱敏挂在 QueueHandler（调用线程），此处只挂与输出相关的 filter。
        if tag_config:
            h.addFilter(UserVisibleTagFilter(tag_config))
        if name_filter is not None:
            h.addFilter(name_filter)
        listener_targets.append(h)

    def _component_files(ext: str, use_json: bool) -> None:
        # 主日志文件排除诊断日志（隔离：诊断只落 diagnosis.log）
        _exclude_diagnosis = _DiagnosisLogFilter(include=False)
        _add_rotating(f"gateway.{ext}", levels.gateway,
                      _CompositeFilter([_ComponentNameFilter("gateway")], _exclude_diagnosis), use_json=use_json)
        _add_rotating(f"channel.{ext}", levels.channel,
                      _CompositeFilter([_ComponentNameFilter("channel")], _exclude_diagnosis), use_json=use_json)
        _add_rotating(f"agent_server.{ext}", levels.agent_server,
                      _CompositeFilter([_ComponentNameFilter("agent_server"),
                                        _ComponentNameFilter("permissions")], _exclude_diagnosis),
                      use_json=use_json)
        _add_rotating(f"full.{ext}", levels.full, _exclude_diagnosis, use_json=use_json)
        _add_rotating(f"diagnosis.{ext}", levels.full, _DiagnosisLogFilter(include=True), use_json=use_json)

    if log_format == "text":
        _component_files("log", use_json=False)
    elif log_format == "json":
        _component_files("json", use_json=True)
    elif log_format == "dual":
        _component_files("log", use_json=False)
        _component_files("json", use_json=True)

    # permissions.log 始终用 JsonOnlyFormatter
    _add_rotating("permissions.log", levels.agent_server,
                  _ComponentNameFilter("permissions"), JsonOnlyFormatter())

    # 控制台
    if console_enabled:
        stream_handler = logging.StreamHandler()
        stream_handler.setLevel(levels.console)
        if log_format == "json":
            stream_handler.setFormatter(json_formatter)
        else:
            stream_handler.setFormatter(text_formatter)
        if tag_config:
            stream_handler.addFilter(UserVisibleTagFilter(tag_config))
        listener_targets.append(stream_handler)

    # QueueHandler keeps file I/O / flush off the asyncio event-loop thread.
    if listener_targets:
        queue_handler = QueueHandler(_log_queue)
        queue_handler.setLevel(logging.NOTSET)
        # 必须在 emit 线程执行：IdentityStore / log_session_id 基于 contextvars，
        # listener 线程读不到。
        queue_handler.addFilter(identity_filter)
        queue_handler.addFilter(session_id_filter)
        queue_handler.addFilter(privacy_filter)
        root.addHandler(queue_handler)
        if _SUPPORTS_RESPECT_HANDLER_LEVEL:
            _log_listener = QueueListener(
                _log_queue,
                *listener_targets,
                respect_handler_level=True,
            )
        else:
            for target in listener_targets:
                target.addFilter(lambda record, handler=target: record.levelno >= handler.level)
            _log_listener = QueueListener(_log_queue, *listener_targets)
        _log_listener.start()
        # setup_logger 支持重复调用，先撤销旧注册避免 atexit 条目累积。
        atexit.unregister(_stop_log_listener)
        atexit.register(_stop_log_listener)

    # 保留 dev-stable 既有的源头脱敏（与 handler 层 SensitiveDataFilter 双保险）
    install_source_record_masking()
    return root


def wait_for_tcp_port(
    host: str,
    port: int,
    *,
    timeout: float = 15.0,
    max_attempts: int | None = None,
    initial_delay: float = 0.1,
    max_delay: float = 2.0,
    connect_timeout: float = 1.0,
    target_state: str = "connected",
) -> bool:
    """Wait for a TCP port to reach the desired state with exponential backoff.

    Args:
        host: Target host.
        port: Target port.
        timeout: Total wall-clock timeout in seconds.
        max_attempts: Maximum number of connection attempts (None = unlimited within timeout).
        initial_delay: Initial sleep interval between attempts (doubles each round).
        max_delay: Maximum sleep interval cap.
        connect_timeout: Per-attempt socket connect timeout.
        target_state: ``"connected"`` — wait until the port accepts a connection;
                      ``"disconnected"`` — wait until the port refuses connections.

    Returns:
        ``True`` if the target state is reached within limits, ``False`` otherwise.
    """
    deadline = time.monotonic() + timeout
    delay = initial_delay
    attempt = 0

    while time.monotonic() < deadline:
        if max_attempts is not None and attempt >= max_attempts:
            return False
        attempt += 1

        try:
            with socket.create_connection((host, port), timeout=connect_timeout):
                if target_state == "connected":
                    return True
        except OSError:
            if target_state == "disconnected":
                return True

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(delay, remaining))
        delay = min(delay * 2, max_delay)

    return False


def wait_for_pid_exit(pid: int, timeout: float = 60.0) -> None:
    """Wait for a process to exit, with a timeout and warning on failure.

    On Windows, ``os.kill(pid, 0)`` only checks PID existence via
    ``OpenProcess`` — it does NOT check whether the process is still running.
    We use ``WaitForSingleObject`` with a zero timeout instead, which
    reliably detects exited processes.
    """
    deadline = time.monotonic() + timeout
    if sys.platform == "win32":
        _synchronize = 0x00100000
        _kernel32 = ctypes.windll.kernel32
        _kernel32.OpenProcess.restype = ctypes.c_void_p
        _kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        _kernel32.WaitForSingleObject.restype = ctypes.c_ulong
        while time.monotonic() < deadline:
            handle = _kernel32.OpenProcess(_synchronize, False, pid)
            if not handle:
                return
            exited = _kernel32.WaitForSingleObject(handle, 0) == 0
            _kernel32.CloseHandle(handle)
            if exited:
                return
            time.sleep(0.5)
    else:
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except OSError:
                return
            time.sleep(0.5)
    logger.warning("process %d did not exit within %.1f seconds", pid, timeout)



_FILE_HANDLER_LEVEL_MAP: dict[str, str] = {
    "gateway.log": "gateway",
    "gateway.json": "gateway",
    "channel.log": "channel",
    "channel.json": "channel",
    "agent_server.log": "agent_server",
    "agent_server.json": "agent_server",
    "full.log": "full",
    "full.json": "full",
    "diagnosis.log": "full",
    "diagnosis.json": "full",
    "permissions.log": "agent_server",
}


def update_log_levels(
    log_level: Optional[str] = None,
    *,
    console_level: Optional[str] = None,
    gateway: Optional[str] = None,
    channel: Optional[str] = None,
    agent_server: Optional[str] = None,
    full: Optional[str] = None,
) -> logging.Logger:
    """运行时动态更新 ``jiuwenswarm`` 根日志及各 handler 的级别。

    企业版同时把解析后的 ``agent_server`` 级别写到 openjiuwen core。单机版不改
    core，避免覆盖 ``logging.yaml`` 或启动时的 INFO 默认。
    """
    levels = _resolve_logging_levels(log_level)

    if console_level is not None:
        levels = replace(levels, console=_parse_log_level(console_level, levels.console))
    if gateway is not None:
        levels = replace(levels, gateway=_parse_log_level(gateway, levels.gateway))
    if channel is not None:
        levels = replace(levels, channel=_parse_log_level(channel, levels.channel))
    if agent_server is not None:
        levels = replace(levels, agent_server=_parse_log_level(agent_server, levels.agent_server))
    if full is not None:
        levels = replace(levels, full=_parse_log_level(full, levels.full))

    logger_level = min(levels.gateway, levels.channel, levels.agent_server, levels.full)
    levels = replace(levels, logger=logger_level)

    root = logging.getLogger("jiuwenswarm")
    root.setLevel(levels.logger)

    # File/console handlers live on the QueueListener after setup_logger.
    for h in _iter_log_output_handlers():
        if isinstance(h, SafeRotatingFileHandler):
            fname = Path(h.baseFilename).name
            attr = _FILE_HANDLER_LEVEL_MAP.get(fname)
            if attr is not None:
                h.setLevel(getattr(levels, attr))
        elif isinstance(h, logging.StreamHandler):
            h.setLevel(levels.console)

    if is_enterprise():
        _sync_openjiuwen_log_level(levels.agent_server)
    return root


def _sync_openjiuwen_log_level(level: int) -> None:
    """Push the managed AgentServer level onto openjiuwen core loggers."""
    try:
        from jiuwenswarm.common.openjiuwen_logging import apply_openjiuwen_log_level
    except Exception as exc:  # noqa: BLE001
        logger.warning("[logging_config] openjiuwen level sync import failed: %s", exc)
        return
    try:
        apply_openjiuwen_log_level(level)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[logging_config] openjiuwen level sync failed: %s", exc)


_LOGGING_CONFIG_TABLE = "logging_config"


def _logging_config_row_to_dict(obj: dict[str, Any] | Any) -> dict[str, Any]:
    if isinstance(obj, dict):
        return {
            "level": obj.get("level", "INFO"),
            "console_level": obj.get("console_level"),
            "gateway": obj.get("gateway"),
            "channel": obj.get("channel"),
            "agent_server": obj.get("agent_server"),
            "full": obj.get("full"),
        }
    return {
        "level": getattr(obj, "level", "INFO"),
        "console_level": getattr(obj, "console_level", None),
        "gateway": getattr(obj, "gateway", None),
        "channel": getattr(obj, "channel", None),
        "agent_server": getattr(obj, "agent_server", None),
        "full": getattr(obj, "full", None),
    }


def apply_logging_config_payload(payload: dict[str, Any] | None) -> None:
    """将 DB 行 / WS payload 转为 :func:`update_log_levels` 调用。"""
    if not payload or payload.get("op") == "delete":
        update_log_levels()
        return

    kwargs: dict[str, Any] = {}
    if payload.get("level") is not None:
        kwargs["log_level"] = str(payload["level"])
    for key in ("console_level", "gateway", "channel", "agent_server", "full"):
        if payload.get(key) is not None:
            kwargs[key] = str(payload[key])
    update_log_levels(**kwargs)


async def reload_logging_levels() -> None:
    """从权威存储加载 logging 配置并刷新**本进程**日志级别。

    优先级：PersistentStore Repository → config.yaml（非 AgentRuntime）→ Gateway DB（企业 AgentServer）。
    """
    try:
        from jiuwenswarm.gateway.config.logging.access import (
            get_logging_body_in_config,
            get_logging_config_repository,
        )

        if get_logging_config_repository() is not None:
            body = await get_logging_body_in_config()
            apply_logging_config_payload(body if body else {"op": "delete"})
            _refresh_logging_dependent_snapshots(body)
            return
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[logging_config] repository reload failed: %s",
            exc,
            exc_info=True,
        )

    if not is_enterprise():
        update_log_levels()
        return
    try:
        from jiuwenswarm.server.runtime.enterprise_config import db_queries

        rows = await db_queries.list_records(_LOGGING_CONFIG_TABLE)
        row = rows[0] if rows else None
        body = _logging_config_row_to_dict(row) if row is not None else None
        apply_logging_config_payload(body)
        # 这一行的字段集只有 level / console_level / gateway / channel /
        # agent_server / full，**不含** request_summary 与 preview_user_content。
        # 按 partial 语义刷新：缺失键保留旧快照，避免把配置里已关闭的
        # 摘要日志 / 用户内容预览重新打开。
        _refresh_logging_dependent_snapshots(body, partial=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[logging_config_db] logging_config read failed: %s",
            exc,
            exc_info=True,
        )
        update_log_levels()


def _refresh_logging_dependent_snapshots(
    body: dict[str, Any] | None,
    *,
    partial: bool = False,
) -> None:
    """用已取到的 logging 段刷新各模块的进程内快照（零 IO）。

    这些快照让请求路径（尤其事件循环线程上的 ``finally`` 收尾与日志预览）
    完全不必同步读配置 —— 同步读配置会经 ``run_awaitable`` 的
    ``thread.join()`` 把主循环挂死（2026-12-15 事故 E-1215-1456-a84c）。

    ``partial=True``：body 不保证含全部键（企业库扁平行），缺失键保留旧值。
    """
    try:
        from jiuwenswarm.common.log_preview import refresh_preview_snapshot
        from jiuwenswarm.server.request_summary_log import (
            refresh_request_summary_snapshot,
        )

        refresh_request_summary_snapshot(body, partial=partial)
        refresh_preview_snapshot(body, partial=partial)
    except Exception:  # noqa: BLE001  快照失败不得影响日志级别刷新本身
        logger.debug("[logging_config] snapshot refresh failed", exc_info=True)



class AsyncLRUCache:
    """带过期时间的 LRU 缓存（异步并发安全）."""

    def __init__(self, max_size: int = 100, ttl_seconds: int = 600) -> None:
        self._cache: OrderedDict[str, tuple[Any, float]] = OrderedDict()
        self._max_size = max_size
        self._ttl = ttl_seconds
        self._lock = asyncio.Lock()

    async def get(self, key: str) -> Any | None:
        """获取缓存值，如果不存在或已过期则返回 None."""
        async with self._lock:
            if key not in self._cache:
                return None

            value, timestamp = self._cache[key]
            if time.time() - timestamp > self._ttl:
                self._cache.pop(key, None)
                return None

            self._cache.move_to_end(key)
            return value

    async def put(self, key: str, value: Any) -> None:
        """存入缓存值，如果超过容量则淘汰最久未使用的."""
        async with self._lock:
            if key in self._cache:
                self._cache.pop(key)
            elif len(self._cache) >= self._max_size:
                self._cache.popitem(last=False)

            self._cache[key] = (value, time.time())

    async def remove(self, key: str) -> None:
        """删除缓存项."""
        async with self._lock:
            self._cache.pop(key, None)

    async def clear(self) -> None:
        """清空缓存."""
        async with self._lock:
            self._cache.clear()

    def __len__(self) -> int:
        return len(self._cache)

    def values(self) -> list[Any]:
        """返回当前缓存值快照（同步，不做 TTL 清理）."""
        return [value for value, _ts in self._cache.values()]

    async def keys(self) -> list[str]:
        async with self._lock:
            now = time.time()
            expired_keys = [
                key for key, (_, timestamp) in self._cache.items()
                if now - timestamp > self._ttl
            ]
            for key in expired_keys:
                del self._cache[key]
            return list(self._cache.keys())


logger = logging.getLogger(__name__)
setup_logger()


_TOOL_ARGS_LOG_MAX_DEFAULT = 480


def _truncate_tool_args_log_fragment(text: str, *, full_detail: bool) -> str:
    if full_detail or len(text) <= _TOOL_ARGS_LOG_MAX_DEFAULT:
        return text
    return text[:_TOOL_ARGS_LOG_MAX_DEFAULT] + "..."


def _log_tool_args_repair_stage(
    *,
    stage: str,
    before_raw: str,
    outcome: Literal["success", "failed"],
    after_dict: Optional[dict] = None,
    error: Optional[str] = None,
) -> None:
    full_detail = logger.isEnabledFor(logging.DEBUG)
    before_shown = _truncate_tool_args_log_fragment(before_raw, full_detail=full_detail)
    if outcome == "success":
        after_raw = (
            json.dumps(after_dict, ensure_ascii=False)
            if isinstance(after_dict, dict)
            else ""
        )
        after_shown = _truncate_tool_args_log_fragment(after_raw, full_detail=full_detail)
        logger.info(
            "[fix_json_arguments] stage=%s outcome=success before=%s after=%s",
            stage,
            before_shown,
            after_shown,
        )
    else:
        err_shown = _truncate_tool_args_log_fragment(error or "", full_detail=full_detail)
        logger.warning(
            "[fix_json_arguments] stage=%s outcome=failed before=%s error=%s",
            stage,
            before_shown,
            err_shown,
        )


def _fix_missing_quotes(json_str: str) -> str:
    s = json_str.strip()

    s = re.sub(
        r':\s+([A-Za-z]:/[^\{\[]*?)(?=\s*[,\}\]])',
        lambda m: f': "{m.group(1)}"',
        s
    )

    s = re.sub(
        r':\s+(?!"|true|false|null|\d+|{|\[|:|"|[A-Za-z]:/)([^\s,\}\[\]""]+?)(?=\s*[,}\]])',
        lambda m: f': "{m.group(1)}"',
        s
    )

    s = re.sub(
        r'{\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*:',
        r'{"\1":',
        s
    )

    return s


def fix_json_arguments(arguments: str | dict) -> str | dict:
    if not isinstance(arguments, str):
        return arguments

    s = arguments.strip()

    if not s:
        return {}

    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass

    full_detail = logger.isEnabledFor(logging.DEBUG)

    try:
        import json_repair

        repaired = json_repair.loads(s)
    except Exception as exc:
        _log_tool_args_repair_stage(
            stage="json_repair",
            before_raw=s,
            outcome="failed",
            error=str(exc),
        )
    else:
        if isinstance(repaired, dict):
            _log_tool_args_repair_stage(
                stage="json_repair",
                before_raw=s,
                outcome="success",
                after_dict=repaired,
            )
            return repaired
        _log_tool_args_repair_stage(
            stage="json_repair",
            before_raw=s,
            outcome="failed",
            error=f"repaired_not_object:{type(repaired).__name__}",
        )

    fixed = _fix_missing_quotes(s)
    if fixed != s:
        try:
            result = json.loads(fixed)
        except json.JSONDecodeError as exc:
            _log_tool_args_repair_stage(
                stage="rule_fix",
                before_raw=s,
                outcome="failed",
                error=str(exc),
            )
        else:
            _log_tool_args_repair_stage(
                stage="rule_fix",
                before_raw=s,
                outcome="success",
                after_dict=result,
            )
            return result
    else:
        _log_tool_args_repair_stage(
            stage="rule_fix",
            before_raw=s,
            outcome="failed",
            error="no_structural_change_from_rules",
        )

    before_final = _truncate_tool_args_log_fragment(s, full_detail=full_detail)
    logger.warning(
        "[fix_json_arguments] outcome=failed_all_stages before=%s error=all_repair_attempts_exhausted",
        before_final,
    )
    return s


class AsyncLRUCache:
    """带可选过期时间与容量上限的 LRU 缓存（异步并发安全）.

    ``max_size=None`` / ``ttl_seconds=None`` 表示不启用对应限制。

    ``on_evict`` 在容量上限、TTL 过期，以及 ``put`` 用另一个对象覆盖同一键时回调，
    且发生在释放内部锁之后。显式 ``remove`` / ``clear`` / ``pop`` / ``put_if_absent`` 不触发。
    """

    def __init__(
        self,
        max_size: int | None = None,
        ttl_seconds: int | None = None,
        on_evict: Callable[[Hashable, Any], Awaitable[None] | None] | None = None,
    ) -> None:
        self._cache: OrderedDict[Hashable, tuple[Any, float]] = OrderedDict()
        self._max_size = max_size
        self._ttl = ttl_seconds
        self._on_evict = on_evict
        self._lock = asyncio.Lock()

    def _is_expired(self, timestamp: float) -> bool:
        if self._ttl is None:
            return False
        return time.time() - timestamp > self._ttl

    async def _notify_evicted(self, evicted: list[tuple[Hashable, Any]]) -> None:
        if not evicted or self._on_evict is None:
            return
        for key, value in evicted:
            try:
                result = self._on_evict(key, value)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                logging.getLogger(__name__).exception(
                    "[AsyncLRUCache] on_evict failed for key=%s", key
                )

    async def get(self, key: Hashable) -> Any | None:
        """获取缓存值，如果不存在或已过期则返回 None.

        命中时会刷新访问时间（滑动过期：自最后一次 get/put 起算 ttl）。
        """
        evicted: list[tuple[Hashable, Any]] = []
        async with self._lock:
            if key not in self._cache:
                return None

            value, timestamp = self._cache[key]
            if self._is_expired(timestamp):
                self._cache.pop(key, None)
                evicted.append((key, value))
                value = None
            else:
                # 刷新访问时间并移动到末尾（最近使用）
                self._cache[key] = (value, time.time())
                self._cache.move_to_end(key)

        await self._notify_evicted(evicted)
        return value

    async def put(self, key: Hashable, value: Any) -> None:
        """存入缓存值，如果超过容量则淘汰最久未使用的."""
        evicted: list[tuple[Hashable, Any]] = []
        async with self._lock:
            if key in self._cache:
                old_value, _old_ts = self._cache.pop(key)
                if old_value is not value:
                    evicted.append((key, old_value))
            elif self._max_size is not None and len(self._cache) >= self._max_size:
                # 淘汰最久未使用的（头部）
                evicted_key, (evicted_value, _ts) = self._cache.popitem(last=False)
                evicted.append((evicted_key, evicted_value))

            self._cache[key] = (value, time.time())

        await self._notify_evicted(evicted)

    async def put_if_absent(self, key: Hashable, value: Any) -> bool:
        """键空缺时写入并刷新时间戳。不淘汰其它项，不触发 ``on_evict``。

        在途实例被 TTL/容量摘下后放回缓存时使用，避免覆盖并发创建的新实例。
        """
        async with self._lock:
            if key in self._cache:
                return False
            self._cache[key] = (value, time.time())
            self._cache.move_to_end(key)
            return True

    async def touch_if_same(self, key: Hashable, value: Any) -> bool:
        """若 key 存在且缓存值与 value 为同一对象，则刷新访问时间.

        用于请求结束时续约 TTL，避免无条件 put 用旧实例覆盖并发创建的新实例。
        同一对象仍挂在 cache 上时，即使时间戳已过期也会续期（执行期间无 get 触达）。
        """
        async with self._lock:
            if key not in self._cache:
                return False

            cached_value, _timestamp = self._cache[key]
            if cached_value is not value:
                return False

            self._cache[key] = (value, time.time())
            self._cache.move_to_end(key)
            return True

    async def remove(self, key: Hashable) -> None:
        """删除缓存项（不触发 ``on_evict``）."""
        async with self._lock:
            self._cache.pop(key, None)

    async def pop(self, key: Hashable) -> Any | None:
        """删除并返回缓存值（不触发 ``on_evict``；不存在则返回 None）."""
        async with self._lock:
            entry = self._cache.pop(key, None)
            if entry is None:
                return None
            return entry[0]

    async def clear(self) -> None:
        """清空缓存（不触发 ``on_evict``）."""
        async with self._lock:
            self._cache.clear()

    def __len__(self) -> int:
        return len(self._cache)

    def snapshot_values_nowait(self) -> list[Any]:
        """Return cached values for sync callers (best-effort, no async lock).

        Entries are stored as ``(value, timestamp)``; malformed entries are skipped.
        """
        values: list[Any] = []
        for entry in self._cache.values():
            if not isinstance(entry, tuple) or len(entry) < 1:
                continue
            values.append(entry[0])
        return values

    def get_nowait(self, key: Hashable) -> Any | None:
        """Best-effort synchronous lookup for callers on the cache's event loop.

        Sync callers must not wait on this cache's async lock: when they run on
        the same loop the lock can never be released, so a blocking wait would
        stall every coroutine. This mirrors ``snapshot_values_nowait`` and
        treats expired entries as absent without refreshing the TTL.
        """
        entry = self._cache.get(key)
        if not isinstance(entry, tuple) or len(entry) < 2:
            return None
        value, timestamp = entry
        if self._is_expired(timestamp):
            return None
        return value

    async def keys(self) -> list[Hashable]:
        evicted: list[tuple[Hashable, Any]] = []
        async with self._lock:
            if self._ttl is not None:
                expired_keys = [
                    key
                    for key, (_, timestamp) in self._cache.items()
                    if self._is_expired(timestamp)
                ]
                for key in expired_keys:
                    value, _ts = self._cache.pop(key)
                    evicted.append((key, value))

        await self._notify_evicted(evicted)
        async with self._lock:
            return list(self._cache.keys())


def normalize_tenant_scope_id(value: str | None, *, default: str = "default") -> str:
    """Normalize and validate a tenant scope ID (service_id / agent_id)."""
    if value is None:
        return default
    text = str(value).strip()
    if not text:
        return default
    if "__" in text:
        raise ValueError(f"tenant scope ID must not contain '__': {text!r}")
    return text

_openjiuwen_skill_library: Path | None = None


def configure_skill_library() -> Path:
    """Register the primary JiuWenSwarm Skill library for agent-core single-path APIs.

    openJiuWen ``global_skills_dir()`` is one path (write / identity fallback).
    Without this override it falls back to ``~/.openjiuwen/workspace/skills``.
    Team *scan* roots use :func:`resolve_team_skill_library_dirs` (full SHARED
    list), declared on ``core.team.skill_use`` — same as DeepAdapter.

    Idempotent; safe to call from any startup path. Call it before assembling any
    team, member or rail so they all resolve the same physical directory.

    Returns:
        Path of the primary Skill library pin.
    """
    global _openjiuwen_skill_library
    skills_dir = primary_team_skill_library_dir()
    if _openjiuwen_skill_library == skills_dir:
        return skills_dir
    # Hard boundary: visibility / TeamSkillUse assume this pin. Soft-skipping
    # leaves assembly and RPC on different library roots.
    from openjiuwen.agent_teams.paths import configure_global_skills_dir

    configure_global_skills_dir(skills_dir)
    _openjiuwen_skill_library = skills_dir
    return skills_dir


def _is_directory_link(path: Path) -> bool:
    """Return whether a path entry is a symlink or a Windows reparse point.

    Windows directory junctions created by ``mklink /J`` are not symlinks: they
    show up as ordinary directories unless the reparse-point attribute is read.

    Args:
        path: Entry to inspect.

    Returns:
        True when the entry is a link rather than a real directory.
    """
    if path.is_symlink():
        return True
    if sys.platform != "win32":
        return False
    try:
        file_attributes = os.lstat(path).st_file_attributes
    except (AttributeError, OSError):
        return False
    return bool(file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _library_skill_names(library: Path) -> set[str]:
    """Return the names of every valid Skill directory in the shared library.

    Args:
        library: The single Skill library directory.

    Returns:
        Set of Skill directory names; empty when the library is missing.
    """
    names: set[str] = set()
    try:
        entries = list(library.iterdir())
    except OSError:
        return names
    for entry in entries:
        if entry.is_dir() and (entry / "SKILL.md").is_file():
            names.add(entry.name)
    return names


def _is_library_replica(entry: Path, libraries: list[Path]) -> bool:
    """Return whether a real directory is an untouched copy of a library Skill.

    Sandboxed runtimes (e.g. the HarmonyOS app sandbox) forbid ``symlink(2)``
    even inside the app's own files directory, so the legacy view layer fell back
    to copying the Skill directory. Those copies are indistinguishable from links
    except by content, and they are the only real directories the migration is
    allowed to delete.

    Args:
        entry: Real directory inside a legacy view directory.
        libraries: Skill library roots to compare against (Ace may have several
            SHARED roots; a replica may match any one of them).

    Returns:
        True when some library holds a Skill of the same name and the same
        ``SKILL.md`` bytes, meaning nothing would be lost by removing the copy.
    """
    entry_md = entry / "SKILL.md"
    if not entry_md.is_file():
        return False
    try:
        entry_bytes = entry_md.read_bytes()
    except OSError:
        return False
    for library in libraries:
        source_md = library / entry.name / "SKILL.md"
        if not source_md.is_file():
            continue
        try:
            if entry_bytes == source_md.read_bytes():
                return True
        except OSError:
            continue
    return False


def _read_skill_view_names(view_dir: Path) -> set[str]:
    """Return the Skill names a legacy view directory exposed.

    The scan reports every directory-shaped entry, including one a user dropped
    in by hand: the removal step needs to see those too, so it can keep them
    instead of deleting them. Names that do not exist in the shared library are
    filtered out again before anything is seeded from them, in
    :func:`_seed_visibility_from_view`.

    Args:
        view_dir: Legacy ``skills/`` directory of a team or member workspace.

    Returns:
        Set of Skill names, covering links, junctions and sandbox copies alike.
    """
    names: set[str] = set()
    try:
        entries = list(view_dir.iterdir())
    except OSError:
        return names
    for entry in entries:
        if entry.name.startswith(".") or entry.name.startswith("_"):
            continue
        if _is_directory_link(entry) or entry.is_dir():
            names.add(entry.name)
    return names


def _remove_skill_view_entry(entry: Path, libraries: list[Path]) -> bool:
    """Remove one legacy view entry, never content the user owns.

    Removable shapes:
    * POSIX symlink (``unlink``)
    * Windows junction / reparse point (``os.rmdir`` removes the link)
    * sandbox fallback copy that still matches a library root byte for byte
    * known scaffold marker files (``.workspace``) left by empty view dirs

    Any other real directory or ordinary file is kept — user-authored notes
    and packages must survive migration.

    Args:
        entry: Entry inside a legacy view directory.
        libraries: Skill library roots used for replica detection.

    Returns:
        True when the entry was removed.
    """
    try:
        if entry.is_symlink():
            entry.unlink()
            return True
        if _is_directory_link(entry):
            # Junction: rmdir detaches the link and leaves the target intact.
            os.rmdir(entry)
            return True
        if entry.is_file():
            # Only delete known workspace scaffold markers, never arbitrary
            # user files (README / notes / leftover schema dumps).
            if entry.name in {".workspace"}:
                entry.unlink()
                return True
            logger.warning(
                "[SkillViewMigration] kept user-owned file in legacy view: %s",
                entry,
            )
            return False
        if entry.is_dir() and _is_library_replica(entry, libraries):
            shutil.rmtree(entry)
            return True
    except OSError as exc:
        logger.warning("[SkillViewMigration] failed to remove legacy view entry %s: %s", entry, exc)
        return False
    logger.info("[SkillViewMigration] kept user-owned directory: %s", entry)
    return False


def _seed_visibility_from_view(
    metadata_path: Path,
    scope: str,
    entity_id: str,
    view_names: set[str],
    library_names: set[str],
) -> bool:
    """Seed a workspace visibility document from its legacy view directory.

    The seed is written at ``AUTHORITY_MIGRATION``, which ranks above the
    default/config seeds every assembly path writes: the view directory records
    what the workspace was *actually* allowed to see, a config seed only records
    a default. The rank — not the call order — is what decides the outcome, so a
    config-seeded document written earlier is replaced here instead of silently
    winning, and a document already carrying an explicit authorization
    (``AUTHORITY_EXPLICIT``) is never touched.

    Prefer an explicit allow snapshot over empty-allow inheritance. Empty
    ``allow`` means "inherit the whole library" at runtime, which would expand
    a historical soft-link view to every Skill installed later (OfficeAce
    members that previously had no skills declaration are especially exposed).
    Migrating to a frozen snapshot keeps the pre-upgrade grant set.

    Only names the library actually holds become a grant. A view directory can
    also contain a directory somebody put there by hand; such a name is dropped
    by intersecting with ``library_names``. When the intersection is empty there
    is no grant left to preserve — seed an empty allow list (inherit) only in
    that residual case so migration does not invent a deny-all contract the
    visibility schema does not yet express.

    If the view still lists skills but the library name set is empty, the scan
    failed or the wrong library root was used — skip seeding so we never confuse
    "library unresolved" with "every historical grant was removed".

    Args:
        metadata_path: Target ``skills-visibility.json`` path.
        scope: ``member`` or ``team``.
        entity_id: Member name or team name.
        view_names: Skill names the legacy view exposed.
        library_names: Skill names currently in the shared library.

    Returns:
        True when a visibility document was written (or already present at a
        higher authority); False when seeding was skipped.
    """
    from openjiuwen.agent_teams.skill.visibility import AUTHORITY_MIGRATION, bootstrap_skill_visibility

    if view_names and not library_names:
        logger.warning(
            "[SkillViewMigration] skip seed for %s/%s: view has %d name(s) but "
            "library name set is empty (unresolved library); leaving legacy view",
            scope,
            entity_id,
            len(view_names),
        )
        return False

    granted = view_names & library_names
    allow: list[str] = sorted(granted) if granted else []
    if view_names and not granted:
        logger.info(
            "[SkillViewMigration] %s/%s: view names %s intersect library empty; "
            "seeding allow=[] (inherit whole library)",
            scope,
            entity_id,
            sorted(view_names),
        )
    try:
        bootstrap_skill_visibility(
            metadata_path,
            scope=scope,
            entity_id=entity_id,
            allow=allow,
            bootstrapped_from="migration:symlinks",
            authority=AUTHORITY_MIGRATION,
        )
    except OSError as exc:
        logger.warning("[SkillViewMigration] failed to seed %s: %s", metadata_path, exc)
        return False
    return True


def _remove_empty_skill_view(view_dir: Path, libraries: list[Path]) -> None:
    """Drop a ``skills/`` directory that exposes no Skill.

    Older workspace schemas materialized an empty ``skills/`` directory in every
    team and member workspace, complete with a ``.workspace`` marker file. It
    grants nothing and no Skill lookup reads it, so it is removed rather than
    migrated. Only the shapes :func:`_remove_skill_view_entry` accepts are
    deleted, so a directory somebody put there by hand survives untouched and
    the removal is simply skipped.

    Args:
        view_dir: The ``skills/`` directory of a team or member workspace.
        libraries: Skill library roots used for replica detection.
    """
    try:
        entries = list(view_dir.iterdir())
    except OSError as exc:
        logger.warning("[SkillViewMigration] failed to scan %s: %s", view_dir, exc)
        return
    for entry in entries:
        if not _remove_skill_view_entry(entry, libraries):
            return
    try:
        view_dir.rmdir()
    except OSError as exc:
        logger.warning("[SkillViewMigration] failed to remove empty view dir %s: %s", view_dir, exc)


def _migrate_one_skill_view(
    *,
    view_dir: Path,
    metadata_path: Path,
    scope: str,
    entity_id: str,
    libraries: list[Path],
    library_names: set[str],
) -> int:
    """Migrate one legacy view directory into visibility metadata and drop it.

    Metadata is written before anything is deleted: a partial cleanup then leaves
    a correct document behind and the next run simply retries the removal.

    A directory that exposes no Skill at all is a bare scaffold, not a legacy
    view — older workspace schemas created an empty ``skills/`` in every team and
    member workspace. It is still removed, but nothing is seeded from it (there
    is no grant to preserve, and config bootstrap is the right source for such a
    workspace) and it is not counted as a migrated view, so an empty scaffold
    cannot keep reporting a migration that never happens.

    Args:
        view_dir: Legacy ``skills/`` directory of the workspace.
        metadata_path: Target ``skills-visibility.json`` path.
        scope: ``member`` or ``team``.
        entity_id: Member name or team name.
        libraries: Skill library roots (Ace SHARED may contribute several).
        library_names: Union of Skill names across ``libraries``.

    Returns:
        1 when the workspace still carried a legacy view directory, 0 otherwise.
    """
    if not view_dir.is_dir():
        return 0

    view_names = _read_skill_view_names(view_dir)
    if not view_names:
        _remove_empty_skill_view(view_dir, libraries)
        return 0

    if not _seed_visibility_from_view(
        metadata_path, scope, entity_id, view_names, library_names
    ):
        # Do not delete the legacy view when seeding was skipped (e.g. empty
        # library scan): retry on a later startup once the library is ready.
        return 0

    kept = 0
    try:
        entries = list(view_dir.iterdir())
    except OSError as exc:
        logger.warning("[SkillViewMigration] failed to scan %s: %s", view_dir, exc)
        return 1
    for entry in entries:
        if not _remove_skill_view_entry(entry, libraries):
            kept += 1
    if kept == 0:
        try:
            view_dir.rmdir()
        except OSError as exc:
            logger.warning("[SkillViewMigration] failed to remove empty view dir %s: %s", view_dir, exc)
    logger.info(
        "[SkillViewMigration] migrated %s view: names=%d kept=%d -> %s",
        scope,
        len(view_names),
        kept,
        metadata_path,
    )
    return 1


def _resolve_migration_library_roots(
    library_dir: Path | None = None,
    *,
    library_dirs: list[Path] | None = None,
) -> list[Path]:
    """Resolve the Skill library roots used for view→visibility migration.

    Prefer an explicit ``library_dirs`` list (tests / callers that already know
    every SHARED root). A single ``library_dir`` stays supported for unit tests
    that only materialize one library. Production default is the full
    :func:`resolve_team_skill_library_dirs` set so Ace official + user roots
    both participate in name intersection and replica detection — not just the
    writable primary pin used by ``configure_global_skills_dir``.
    """
    if library_dirs is not None:
        return [Path(item) for item in library_dirs]
    if library_dir is not None:
        return [Path(library_dir)]
    roots = list(resolve_team_skill_library_dirs())
    if roots:
        return roots
    return [primary_team_skill_library_dir()]


def migrate_team_skill_views(
    library_dir: Path | None = None,
    *,
    library_dirs: list[Path] | None = None,
) -> int:
    """Convert legacy per-workspace Skill view directories into visibility metadata.

    Teams used to materialize a ``skills/`` directory inside every team and
    member workspace, filled with directory links — or, on sandboxed runtimes
    that forbid ``symlink(2)``, real copies — pointing at the shared library.
    Skills now live in physical library root(s) and visibility is metadata,
    so each view directory is read once, turned into the workspace's initial
    allow list, and then removed. Single-agent workspaces are never scanned:
    only ``agent_teams`` homes ever carried these view directories.

    Idempotent: a second run writes no metadata, because the documents it wrote
    already carry ``AUTHORITY_MIGRATION`` and a seed never overwrites its own
    rank; it only retries removals that a user-owned directory kept alive.

    Must run after :func:`configure_skill_library` so home/path wiring is ready.
    Name intersection and replica checks use **all** team library roots (Ace
    SHARED tips), not only the writable primary pin. It does *not* have to run
    before team assembly: migrated allow lists win over config-seeded ones by
    rank rather than by ordering (see :func:`_seed_visibility_from_view`).

    Args:
        library_dir: Optional single library root (unit tests). Ignored when
            ``library_dirs`` is provided.
        library_dirs: Optional explicit multi-root list. Defaults to
            :func:`resolve_team_skill_library_dirs`.

    Returns:
        Number of workspaces that still carried a legacy view directory.
    """
    libraries = _resolve_migration_library_roots(
        library_dir, library_dirs=library_dirs
    )
    # Hard boundary: migration must write skills-visibility.json. Soft-returning
    # 0 after ImportError would look like "nothing to migrate" while legacy
    # views remain and later assembly assumes visibility APIs exist.
    from openjiuwen.agent_teams.paths import (
        get_agent_teams_home,
        member_skill_visibility_path,
        team_skill_visibility_path,
    )
    from openjiuwen.agent_teams.skill.visibility import SCOPE_MEMBER, SCOPE_TEAM

    teams_home = get_agent_teams_home()
    if not teams_home.is_dir():
        return 0

    library_names: set[str] = set()
    for library in libraries:
        library_names |= _library_skill_names(library)
    migrated = 0
    try:
        team_dirs = sorted(entry for entry in teams_home.iterdir() if entry.is_dir())
    except OSError as exc:
        logger.warning("[SkillViewMigration] failed to scan %s: %s", teams_home, exc)
        return 0

    for team_dir in team_dirs:
        team_name = team_dir.name
        migrated += _migrate_one_skill_view(
            view_dir=team_dir / "team-workspace" / "skills",
            metadata_path=team_skill_visibility_path(team_name),
            scope=SCOPE_TEAM,
            entity_id=team_name,
            libraries=libraries,
            library_names=library_names,
        )
        workspaces_root = team_dir / "workspaces"
        if not workspaces_root.is_dir():
            continue
        try:
            member_dirs = sorted(entry for entry in workspaces_root.iterdir() if entry.is_dir())
        except OSError as exc:
            logger.warning("[SkillViewMigration] failed to scan %s: %s", workspaces_root, exc)
            continue
        for member_ws in member_dirs:
            if not member_ws.name.endswith("_workspace"):
                continue
            member_name = member_ws.name[: -len("_workspace")]
            if not member_name:
                continue
            migrated += _migrate_one_skill_view(
                view_dir=member_ws / "skills",
                metadata_path=member_skill_visibility_path(team_name, member_name),
                scope=SCOPE_MEMBER,
                entity_id=member_name,
                libraries=libraries,
                library_names=library_names,
            )
    if migrated:
        logger.info("[SkillViewMigration] migrated %d legacy skill views", migrated)
    return migrated




def _normalize_zip_perms_enabled() -> bool:
    """Whether zipfile permission normalization is enabled.

    Controlled by ``JIUWENSWARM_NORMALIZE_ZIP_PERMS`` env var.
    Default is off (empty/0/false/no/off). Set to 1/true/yes/on to enable.
    """
    return os.environ.get(
        "JIUWENSWARM_NORMALIZE_ZIP_PERMS", ""
    ).strip().lower() in ("1", "true", "yes", "on")


def normalize_extracted_perms(root: str) -> int:
    """Normalize restrictive permissions after zipfile extraction.

    Fixes files with mode 0600 to 0644 and directories with mode 0700 to 0755.
    No-op when ``JIUWENSWARM_NORMALIZE_ZIP_PERMS`` is not set (default off).

    Args:
        root: Directory path to scan.

    Returns:
        Number of items fixed (0 if disabled or nothing to fix).
    """
    if not _normalize_zip_perms_enabled():
        return 0
    import stat as _stat
    fixed = 0
    for dirpath, dirnames, filenames in os.walk(root):
        for dname in dirnames:
            dpath = os.path.join(dirpath, dname)
            try:
                mode = _stat.S_IMODE(os.stat(dpath).st_mode)
                if mode == 0o700:
                    os.chmod(dpath, 0o755)
                    fixed += 1
            except OSError:
                continue
        for fname in filenames:
            fpath = os.path.join(dirpath, fname)
            try:
                mode = _stat.S_IMODE(os.stat(fpath).st_mode)
                if mode == 0o600:
                    os.chmod(fpath, 0o644)
                    fixed += 1
            except OSError:
                continue
    return fixed


def safe_extractall(zf, target) -> int:
    """Extractall wrapper with optional permission normalization.

    Calls ``zf.extractall(target)`` then normalizes permissions if
    ``JIUWENSWARM_NORMALIZE_ZIP_PERMS`` is enabled (default off).
    Use this instead of raw ``extractall`` everywhere in platform code.

    Args:
        zf: A ``zipfile.ZipFile`` instance (already opened).
        target: Extraction target path (str or Path).

    Returns:
        Number of permission fixes applied (0 if disabled).
    """
    zf.extractall(target)
    return normalize_extracted_perms(str(target))

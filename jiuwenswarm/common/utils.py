# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Path management for JiuWenSwarm.

根目录见 ``JIUWENSWARM_DATA_DIR``（默认 ``~/.jiuwenswarm``；可由环境变量 ``JIUWENSWARM_DATA_DIR`` 指定绝对路径）。

Runtime layout:
- <root>/config/config.yaml
- <root>/config/.env
- <root>/agent/home
- <root>/agent/workspace（DeepAgent 标准工作空间）
  - memory/
  - skills/
  - todo/
  - messages/
  - agents/
  - AGENT.md
  - IDENTITY.md
  - SOUL.md
  - USER.md
- <root>/agent/sessions
- <root>/agent/workspace/agent-data.json
- <root>/agent/.checkpoint
- <root>/logs（日志，一个服务一个目录，各目录由 ``common/paths.py`` 的 ``get_*_logs_dir`` 给出：
  launcher/ 启动器、gateway/ 网关进程、server/ AgentServer、worker/ Worker、channel/ 网页端、
  命令行和桌面端、video/ 全双工与语音、async_dump/ 现场快照。Runtime SDK 由各进程写到所属服务目录。
  gateway.log 默认在 logs/gateway/，可通过环境变量 AGENTOS_GATEWAY_LOG_DIR 指定独立目录，
  如 Linux 部署的 /var/log/agentos）

内置模板位于包内 ``jiuwenswarm/resources/``（含 ``agent/`` 下各技能模板以及 ``skills_state.json``）。
"""

import ctypes
import functools
import hashlib
import json
import os
import re
import sys
import uuid
import datetime
import shutil
import socket
import stat
import threading
import time
import zipfile
from pathlib import Path
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Any, Callable, Literal, Optional, Sequence
from weakref import WeakSet
import logging
from logging.handlers import RotatingFileHandler

from e2a.logging_config import (
    LOGGING_LEVEL_FIELDS,
    LOG_CONFIG_OP_DELETE,
    LOG_CONFIG_OP_FIELD,
)
from jiuwenswarm.common.agentos_runtime import is_agentos_runtime
from jiuwenswarm.common.log_context import correlation_keys
from jiuwenswarm.common.log_exception import format_log_exception
from jiuwenswarm.common.logging_yaml import normalize_logging_paths_yaml
from jiuwenswarm.common.runtime_log_filter import install_runtime_log_filter
from jiuwenswarm.common.windows_upgrade_config import (
    is_windows_installer_restore,
    is_windows_uninstall_helper,
)
from jiuwenswarm.enterprise import is_enterprise
from jiuwenswarm.common import paths as _paths
from jiuwenswarm.common.paths import logger

_LOG_FILE_MAX_BYTES = 20 * 1024 * 1024
_LOG_FILE_BACKUP_COUNT = 20
_JSONL_LOG_LOCK = threading.Lock()
_rotation_configured_handlers: WeakSet[RotatingFileHandler] = WeakSet()

# gateway 支持独立的日志目录（与其余组件日志分离），轮转归档文件同样落在该目录下。
# 默认 gateway.log 写在 logs/gateway/，由环境变量 AGENTOS_GATEWAY_LOG_DIR 可改到别处，
# Linux 部署脚本（deploy/adx/gateway_handler.sh）注入 /var/log/agentos。
_GATEWAY_LOG_DIR_ENV = "AGENTOS_GATEWAY_LOG_DIR"
_GATEWAY_CONFIG_DIR_ENV = "JIUWENSWARM_GATEWAY_CONFIG_DIR"
_STOCK_GATEWAY_EXTENSION_DIRS = "${EXTENSION_DIRS:-agent_gateway/extensions}"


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

    console: int
    gateway: int
    channel: int
    agent_server: int
    full: int
    # permissions.log has a level of its own in config.yaml; it follows agent_server when none is written.
    permissions: int
    permissions_own: bool = False

    @property
    def logger(self) -> int:
        return min(self.console, self.gateway, self.channel, self.agent_server, self.full, self.permissions)


def _parse_log_level(name: str, default: int = logging.INFO) -> int:
    """Parse level name to logging module constant."""
    if not name or not isinstance(name, str):
        return default
    return getattr(logging, name.strip().upper(), default)


# jiuwenswarm 的四个日志（gateway / channel / agent_server / permissions）。
# 它们的文件 handler 由 agentcore 的 LogManager 创建：四个日志登记为 LogManager 的类别，
# 各自带自己的文件路径；``jiuwenswarm`` logger 上每个日志有一个自己的 handler，按记录的类别分流，
# 写进 agentcore 建的文件 handler。
# 类别的名字只在代码里用，不出现在日志文件里；不能直接叫 gateway 等类别名，
# 因为同名的 logger 已经被别的代码占用，同名会让一行日志写两遍。
_JIUWEN_LOG_SINKS: dict[str, str] = {
    "gateway": "jiuwenswarm_log.gateway",
    "channel": "jiuwenswarm_log.channel",
    "agent_server": "jiuwenswarm_log.agent_server",
    "permissions": "jiuwenswarm_log.permissions",
}
_JIUWEN_LOG_SERVICES = {"gateway": "gateway", "channel": "channel", "agent_server": "server", "permissions": "server"}

# agentcore 的权限检查结果用名为 common 的 logger 打出，每行以这段文字开头。
_PERMISSION_ENGINE_PREFIX = "[PermissionEngine]"
# openjiuwen 每次建它自己的 common logger 时，都会清空名为 common 的 logger 上的 handler，permissions 的
# handler 不能挂在那个 logger 上：让名为 common 的 logger 把日志交给这个中转 logger，handler 挂在中转 logger 上。
# 名字里没有点，所以它和原来的 common 一样，上级是根 logger。
_OPENJIUWEN_COMMON_RELAY = "jiuwenswarm_openjiuwen_common"

# 所有主要日志统一的每行格式：时间.毫秒 | 级别 | logger | 关联键 | 消息。
# 关联键由 log_context.correlation_keys() 在创建日志记录时算好。
_LOG_LINE_FORMAT = "%(asctime)s.%(msecs)03d | %(levelname)s | %(name)s | %(jiuwen_context)s | %(message)s"
_LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
_CONSOLE_LOG_FORMAT = "%(asctime)s.%(msecs)03d %(levelname)s %(name)s: %(message)s"


def _log_categories_from_logger_name(name: str | None) -> tuple[str, ...]:
    """按 logger 名（``logging.getLogger(__name__)``）判断一条日志属于哪几个 jiuwenswarm 日志。

    未匹配的第三方日志不属于任何类别，返回空元组。
    """
    if not name:
        return ()
    if name.startswith("jiuwenswarm.channels"):
        return ("channel",)
    if name.startswith("jiuwenswarm.agents.harness.common.rails.permissions"):
        return ("permissions", "agent_server")
    if name.startswith("openjiuwen.harness.security") or name.startswith("openjiuwen.harness.rails.security"):
        return ("permissions", "agent_server")
    if name == "jiuwenswarm" or name.startswith("jiuwenswarm."):
        return ("agent_server",)
    if name in ("gateway", "agent_gateway") or name.startswith(("gateway.", "agent_gateway.")):
        return ("gateway",)
    return ()


def _stamp_log_categories(record: logging.LogRecord) -> None:
    """在创建日志记录时记下它属于哪些 jiuwenswarm 日志，之后的 handler 按它分流。"""
    categories = _log_categories_from_logger_name(record.name)
    message = record.msg
    if (
        "permissions" not in categories
        and isinstance(message, str)
        and message.startswith(_PERMISSION_ENGINE_PREFIX)
    ):
        categories = (*categories, "permissions")
    record.jiuwen_categories = frozenset(categories)


class _LogCategoryFilter(logging.Filter):
    """只放行属于指定 jiuwenswarm 日志的记录。"""

    def __init__(self, category: str) -> None:
        super().__init__()
        self.category = category

    def filter(self, record: logging.LogRecord) -> bool:
        return self.category in getattr(record, "jiuwen_categories", ())


def _load_logging_config_from_yaml() -> dict[str, Any]:
    """读取 ~/.jiuwenswarm/config/config.yaml 中的 logging 段（无则空）。"""
    try:
        cf = _paths.get_config_file()
        if not cf.exists():
            return {}
        # Logging reads values only. Round-trip comment preservation makes
        # importing this module parse the entire config on the Front startup path.
        return _paths.parse_logging_section(cf.read_text(encoding="utf-8"))
    except Exception as e:
        _paths.warn_logging_config("load logging config failed, caused by=%s", e)
    return {}


def _configured_log_rotation(
    service: str | None, *, path: Path | None = None, section: dict[str, Any] | None = None,
) -> dict[str, int]:
    from openjiuwen.core.common.logging import LogManager

    if path is not None:
        service = _paths.log_service_for_path(path, fallback=service)
    if section is None:
        section = _load_logging_config_from_yaml()
    return LogManager.resolve_file_rotation(section, service, warn=_paths.warn_logging_config)


def create_service_log_handler(
    path: Path,
    service: str,
    *,
    level: int | None = None,
    formatter: logging.Formatter | None = None,
) -> logging.FileHandler:
    """Use the application's file policy for a standard-library logger."""
    from openjiuwen.core.common.logging import LogManager

    if level is None:
        level = _paths.log_level_for_file(path, fallback=service)
    handler = LogManager.create_file_handler(
        path,
        level=level,
        formatter=formatter,
        lock_on_log_file=True,
        **_configured_log_rotation(service, path=path),
    )
    handler.addFilter(SensitiveDataFilter())
    return handler


def _resolve_logging_levels(
    log_level_override: Optional[str],
) -> LoggingLevels:
    """返回日志级别配置。

    每个日志的级别来自 config.yaml：单独写了用单独写的，没写用 ``level``；``permissions`` 没写时和
    ``agent_server`` 一样。``logger`` 是 jiuwenswarm 根 logger 的级别。四个日志的 handler 和控制台
    handler 都挂在它上面，所以它取这些级别里最低的：级别调高的日志只是不写进文件，控制台照常输出。
    """
    from jiuwenswarm.common.paths import resolve_log_levels

    configured = resolve_log_levels(_load_logging_config_from_yaml())

    console = configured.console
    env_console = os.getenv("LOG_LEVEL")
    if env_console:
        console = _parse_log_level(env_console, console)

    services = {
        category: _paths.log_service_for_path(path, fallback=_JIUWEN_LOG_SERVICES[category])
        for category, path in _jiuwen_log_files().items()
    }
    gateway = configured.of(services["gateway"], "gateway")
    channel = configured.of(services["channel"], "channel")
    agent_server = configured.of(services["agent_server"], "agent_server")
    permissions_key = (services["permissions"], "permissions")
    permissions_own = permissions_key in configured.levels
    permissions = configured.levels.get(permissions_key, configured.of(services["permissions"], "agent_server"))
    full = configured.default

    if log_level_override is not None:
        v = _parse_log_level(log_level_override)
        console = gateway = channel = agent_server = full = permissions = v
        permissions_own = False
    return LoggingLevels(console, gateway, channel, agent_server, full, permissions, permissions_own)






def set_user_home(path: Path, initialized: bool = False) -> None:
    """Set a custom user home directory.

    After calling this function, all path getters will return paths based on the new home directory.

    Args:
        path: The new user home directory path.
        initialized: If True, skip cache reset (use when paths are already initialized elsewhere).
    """
    # 路径解析真身在 paths（门面再导出）；此处委托，避免双份缓存各改各的。
    from jiuwenswarm.common.paths import set_user_home as _paths_set_user_home

    _paths_set_user_home(path, initialized=initialized)




def get_infra_data_dir() -> Path:
    """System-data root for code restored with enterprise team mode.

    Develop keeps one data root. Sockets, update files, and team-control
    paths stay under the user workspace instead of an ``infra/`` partition.
    """
    return _paths.get_user_workspace_dir()




# Cache for resolved paths
_is_package: bool | None = None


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








def _resolve_preferred_language(
    config_yaml_dest: Path, explicit: Optional[str]
) -> str:
    """确定初始化使用的语言：显式参数优先，否则读已复制的 config，默认 zh。"""
    from ruamel.yaml import YAML

    if explicit is not None:
        lang = str(explicit).strip().lower()
        return lang if lang in ("zh", "en") else "zh"
    if config_yaml_dest.exists():
        try:
            rt = YAML()
            with open(config_yaml_dest, "r", encoding="utf-8") as f:
                data = rt.load(normalize_logging_paths_yaml(f.read())) or {}
            lang = str(data.get("preferred_language") or "zh").strip().lower()
            if lang in ("zh", "en"):
                return lang
        except Exception as e:
            logger.error(f"Failed to load config.yaml: {e}")
    return "zh"


def _uses_jiuwen_memory(config_path: Path) -> bool:
    """Read the builtin memory provider during workspace bootstrap."""
    from ruamel.yaml import YAML
    from ruamel.yaml.error import YAMLError

    if not config_path.is_file():
        return False
    try:
        with config_path.open(encoding="utf-8") as config_file:
            config = YAML(typ="safe").load(normalize_logging_paths_yaml(config_file.read())) or {}
        return str(config["memory"]["builtin"]["provider"]).strip() == "jiuwen"
    except (KeyError, TypeError, ValueError, OSError, YAMLError):
        return False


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
    """Install the single catalog and migrate unchanged legacy builtin copies."""
    import portalocker

    from jiuwenswarm.common.builtin_skills import BUILTIN_CATALOG_NAME, migrate_builtin_catalog

    source = builtin_dir / BUILTIN_CATALOG_NAME
    target = user_skills_dir / BUILTIN_CATALOG_NAME
    if not source.is_dir():
        logger.warning("Builtin catalog not found: %s", source)
        return
    user_skills_dir.mkdir(parents=True, exist_ok=True)
    with portalocker.Lock(str(user_skills_dir / ".builtin-catalog.lock"), timeout=30):
        installed = False
        try:
            with TrackCopyDiff(dest=target, cumulative=cumulative_diff, overwrite=overwrite):
                if not target.exists():
                    import tempfile
                    with tempfile.TemporaryDirectory(prefix=".builtin-install-", dir=user_skills_dir) as directory:
                        staged = Path(directory) / BUILTIN_CATALOG_NAME
                        shutil.copytree(source, staged)
                        staged.rename(target)
                    installed = True
                elif overwrite:
                    # Preserve migration archives and preferences outside seed files.
                    shutil.copytree(source, target, dirs_exist_ok=True)
                    installed = True
            if installed:
                _update_skills_state_for_builtin(user_skills_dir, [BUILTIN_CATALOG_NAME])
            state_file = user_skills_dir / "skills_state.json"
            state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.is_file() else {}
            owned = any(
                isinstance(item, dict) and item.get("name") == BUILTIN_CATALOG_NAME
                and item.get("source", item.get("marketplace")) == "builtin"
                for item in state.get("installed_plugins", [])
            )
            if owned:
                migrate_builtin_catalog(builtin_dir, user_skills_dir)
        except (OSError, ValueError) as exc:
            logger.error("Builtin catalog installation/migration failed: %s", exc)


def ensure_default_builtin_skills() -> None:
    """Install the builtin catalog on startup without replacing user edits."""
    _install_default_builtin_skills(
        builtin_dir=_paths.get_builtin_skills_dir(),
        user_skills_dir=_paths.get_agent_skills_dir(),
        overwrite=False,
        cumulative_diff=CopyDiffResult([], [], []),
    )


def ensure_config_migrated_from_template(
    workspace_dir: Optional[Path] = None,
) -> bool:
    """将模板新增的配置项合并进用户 config.yaml（保留用户已有值）。

    AgentOS 配置由部署模板管理，跳过包内默认模板的结构同步。
    每次启动检查模板新增项；迁移成功后由 migrate_config_from_template
    把 config_version 写回应用版本与打包日期。版本号相同也不能证明模板内容未变化。

    合并只补齐模板新增项，不会删除用户 config.yaml 中
    模板里没有的配置项（模板是示例文档而非 schema，其中本就包含留给
    用户填写的开放式配置节）。因此本函数可以每次启动安全调用。

    Merges newly added template keys. Existing values and operator-added keys
    are preserved.
    """
    if is_agentos_runtime():
        return False

    import portalocker

    from jiuwenswarm.common.config import migrate_config_from_template
    from jiuwenswarm.common.version import get_runtime_version_label

    root = Path(workspace_dir) if workspace_dir else _paths.get_user_workspace_dir()
    config_path = root / "config" / "config.yaml"

    try:
        template_path = _paths.find_config_template_path()
    except RuntimeError as e:
        logger.warning(f"跳过配置迁移: {e}")
        return False

    # The migration skips a missing config file and writes only on change.
    try:
        migrated = migrate_config_from_template(template_path, config_path)
    except (TimeoutError, portalocker.exceptions.LockException) as exc:
        logger.warning("跳过配置迁移，获取配置写锁失败: %s", exc)
        return False
    if not migrated:
        return False

    logger.info(f"已同步配置模板: {config_path} (config_version = {get_runtime_version_label()})")
    return True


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
    # 数据根级 workspace 可能是迁移兼容链接（Windows Junction/符号链接，
    # 指向 profile 新数据）：绝不能 rmtree 链接目标，跳过链接本身
    legacy_workspace = workspace_dir / "workspace"
    if legacy_workspace.exists() and not _paths.is_migration_link(legacy_workspace):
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


def _is_windows_frozen_bundle() -> bool:
    """Return whether this process is a packaged Windows application."""
    return sys.platform == "win32" and bool(getattr(sys, "frozen", False))


def cleanup_stale_openjiuwen_descs() -> None:
    """Remove flat OpenJiuwen descriptions left by a layout migration.

    New OpenJiuwen releases store tool descriptions below domain directories,
    while an in-place upgrade can leave the former flat files beside them. The
    recursive description index treats both files as the same key and refuses
    to start. A flat file is removed only when a non-fragment nested file with
    the same stem exists, so flat-only layouts and fragment files remain intact.

    Windows frozen bundles skip runtime cleanup because their installer repairs
    the installed package data before offering to launch the application.

    Raises:
        RuntimeError: If a confirmed stale file cannot be removed.
    """
    if _is_windows_frozen_bundle():
        logger.info(
            "[Cleanup] Skipping OpenJiuwen description cleanup in frozen Windows "
            "bundle; the installer performs upgrade cleanup."
        )
        return

    loaded = sys.modules.get("openjiuwen")
    package_file = getattr(loaded, "__file__", None)
    if package_file is None:
        # Top-level package discovery does not execute the SDK's __init__.
        # Cleanup must still finish before any SDK description index is built.
        from importlib.util import find_spec

        try:
            spec = find_spec("openjiuwen")
        except ModuleNotFoundError as exc:
            if exc.name == "openjiuwen":
                return
            raise
        package_file = spec.origin if spec is not None else None
    if not package_file:
        return

    descs_dir = (
        Path(package_file).parent
        / "agent_teams"
        / "tools"
        / "locales"
        / "descs"
    )
    if not descs_dir.is_dir():
        return

    for lang_dir in sorted(path for path in descs_dir.iterdir() if path.is_dir()):
        nested_stems = set()
        for desc_path in lang_dir.rglob("*.md"):
            if desc_path.parent == lang_dir:
                continue
            if "fragments" in desc_path.relative_to(lang_dir).parts:
                continue
            nested_stems.add(desc_path.stem)

        for flat_md in sorted(lang_dir.glob("*.md")):
            if flat_md.stem not in nested_stems:
                continue
            try:
                flat_md.unlink()
                logger.info(
                    f"[Cleanup] Removed stale flat OpenJiuwen description: {flat_md}"
                )
            except FileNotFoundError:
                # Another process may have completed the same idempotent cleanup.
                continue
            except OSError as exc:
                raise RuntimeError(
                    "Failed to remove stale OpenJiuwen description "
                    f"'{flat_md}'. Ensure the Python environment is writable "
                    "or reinstall OpenJiuwen in a clean environment."
                ) from exc


def _read_previous_external_cli_state(config_path: Path) -> dict[str, Any]:
    """读取 config.yaml 里用户的三方 agent 配置。

    返回 external_cli_agents 列表、路径历史与 external_transport 节点。
    文件缺失（全新数据目录）返回不含 agent 的空态；**读取/解析失败抛异常**，
    由调用方区分"读取失败"与"确认无启用 agent"——旁路刷新不得把读取失败
    当成空态覆盖唯一的恢复备份（!10406 第五轮检视）。
    """
    if not config_path.exists():
        return {"agents": [], "histories": {}, "transport": None}
    import yaml

    with config_path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(normalize_logging_paths_yaml(handle.read())) or {}
    team = ((data.get("modes") or {}).get("team") or {}).get("jiuwen_team") or {}
    agents = team.get("external_cli_agents")
    histories = team.get("external_cli_path_histories")
    disabled_modes = team.get("external_cli_disabled_modes")
    disabled_state = disabled_modes if isinstance(disabled_modes, dict) else {}
    # agents 为空不代表空态：全部禁用时 disabled_modes 仍携带内置模式意图，
    # 覆盖式重部署必须把它带回新 config，否则重开回退本地 CLI（#6753 检视）。
    if not isinstance(agents, list) or not agents:
        return {"agents": [], "histories": {}, "transport": team.get("external_transport"),
                "disabled_modes": disabled_state}
    return {
        "agents": agents,
        "histories": histories if isinstance(histories, dict) else {},
        "transport": team.get("external_transport"),
        "disabled_modes": disabled_state,
    }


def _restore_previous_external_cli_state(config_path: Path, state: dict[str, Any]) -> None:
    """把覆盖前的三方 agent 配置写回新 config.yaml（ruamel round-trip 保格式）。

    直接对被覆盖的目标文件做节点级更新——不能用全局 CONFIG_YAML_PATH 的更新
    函数：prepare_workspace 可能带着与默认数据目录不同的 workspace_dir 被调用。
    条目按当前允许清单过滤：旧配置里已不被支持的 agent 若原样回写，会在后续
    配置归一化时抛 ValueError 导致保存失败。任一失败仅记录告警并保留模板
    默认值，不阻塞 init。
    """
    from ruamel.yaml import YAML

    try:
        from jiuwenswarm.common.config import _allowed_external_cli_agents

        allowed = set(_allowed_external_cli_agents())

        def _allowed_entry(item: Any) -> bool:
            if isinstance(item, dict):
                name = str(item.get("cli_agent") or "").strip()
            elif isinstance(item, str):
                name = item.strip()
            else:
                return False
            return bool(name) and name in allowed

        agents = [item for item in state["agents"] if _allowed_entry(item)]
        # disabled_modes 与 agents 无关（禁用者本就不在 agents 列表里）：
        # 全部禁用或条目全被过滤时，内置模式意图仍需恢复（#6753 检视）。
        disabled_modes = state.get("disabled_modes") or {}
        if isinstance(disabled_modes, dict):
            disabled_modes = {
                str(name).strip(): flag
                for name, flag in disabled_modes.items()
                if str(name).strip() in allowed and flag
            }
        else:
            disabled_modes = {}
        if not agents and not disabled_modes:
            logger.info("覆盖前没有仍受支持的三方 agent 配置可保留")
            return
        yaml_rt = YAML()
        yaml_rt.preserve_quotes = True
        with config_path.open("r", encoding="utf-8") as handle:
            data = yaml_rt.load(normalize_logging_paths_yaml(handle.read())) or {}
        modes = data.setdefault("modes", {})
        team = modes.setdefault("team", {})
        jiuwen_team = team.setdefault("jiuwen_team", {})
        if agents:
            jiuwen_team["external_cli_agents"] = agents
        histories = state.get("histories") or {}
        if histories:
            jiuwen_team["external_cli_path_histories"] = histories
        if disabled_modes:
            jiuwen_team["external_cli_disabled_modes"] = disabled_modes
        # 跨进程 transport 不变式随 agents 一起恢复：agents 需要跨进程而
        # transport 节点缺失时，后续配置归一化会直接抛错（!10406 第五轮）。
        transport = state.get("transport")
        if transport is not None:
            jiuwen_team["external_transport"] = transport
        # 原子写回：恢复写一半崩溃会留下半截 config.yaml，启动直接失败
        # （!10406 检视），与 config.py 的落盘出口保持同样的原子语义。
        tmp = config_path.with_name(f"{config_path.stem}.{uuid.uuid4().hex}.yaml.tmp")
        try:
            with tmp.open("w", encoding="utf-8") as handle:
                yaml_rt.dump(data, handle)
            os.replace(tmp, config_path)
        except BaseException:
            try:
                tmp.unlink()
            except FileNotFoundError:
                pass
            raise
        logger.info("已保留覆盖前的三方 agent 配置与路径历史")
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"保留覆盖前的三方 agent 配置失败: {exc}")


def external_cli_state_sidecar_path(workspace_dir: Path) -> Path:
    """三方 agent 启用状态的旁路文件路径（位于 .jiuwenswarm 数据目录之外）。

    数据目录被整体删除（重装/重置）后 config.yaml 不复存在，启用态无处
    保留；旁路文件落在用户级应用数据目录，重装不会清除，init 时用于恢复
    三方 agent 的启用配置。文件名按 workspace_dir 的摘要区分——项目支持
    多工作区/多实例（JIUWENSWARM_DATA_DIR），旁路不能互相串台。
    """
    try:
        from jiuwenswarm.common._build_config import DISPLAY_NAME as display_name
    except Exception:  # noqa: BLE001
        display_name = "WorkSwarm"
    identity = hashlib.sha1(str(Path(workspace_dir).resolve()).encode("utf-8")).hexdigest()[:10]
    if os.name == "nt":
        local_app_data = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return local_app_data / display_name / f"external_cli_state-{identity}.json"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / display_name / f"external_cli_state-{identity}.json"
    return Path.home() / ".config" / display_name / f"external_cli_state-{identity}.json"


def refresh_external_cli_state_sidecar(config_path: Path, workspace_dir: Path) -> None:
    """把 config.yaml 里的三方 agent 配置镜像到数据目录之外的旁路文件。

    配置里没有启用中的 agent 时写入空态，init 依据空态不做恢复。
    **读取失败与空态语义不同**：读取/解析失败时跳过刷新并保留既有旁路，
    避免瞬时读失败把唯一的恢复备份覆盖成空态（!10406 第五轮检视）；旁路
    本身用临时文件 + os.replace 原子写回，避免写一半截断恢复数据。
    """
    try:
        state = _read_previous_external_cli_state(config_path)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"读取三方 agent 配置失败，跳过旁路刷新（保留既有旁路）: {exc}")
        return
    payload = state or {"agents": [], "histories": {}, "transport": None, "disabled_modes": {}}
    sidecar = external_cli_state_sidecar_path(workspace_dir)
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    tmp = sidecar.with_name(f"{sidecar.stem}.{uuid.uuid4().hex}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        os.replace(tmp, sidecar)
    except BaseException:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        raise


def _read_external_cli_state_sidecar(workspace_dir: Path) -> Optional[dict[str, Any]]:
    """读取状态旁路文件；缺失/解析失败/确认空态时返回 None。

    agents 为空不代表空态：全部禁用时 disabled_modes 仍携带内置模式意图
    （#6753）——此时返回不含 agents 的恢复态，覆盖式重部署只回写该节点；
    只有 agents 与 disabled_modes 双双为空才是确认空态。
    """
    try:
        sidecar = external_cli_state_sidecar_path(workspace_dir)
        if not sidecar.exists():
            return None
        payload = json.loads(sidecar.read_text(encoding="utf-8"))
        agents = payload.get("agents") if isinstance(payload, dict) else None
        disabled_modes = payload.get("disabled_modes") if isinstance(payload, dict) else None
        disabled_state = disabled_modes if isinstance(disabled_modes, dict) else {}
        if not isinstance(agents, list) or not agents:
            if not disabled_state:
                return None
            return {"agents": [], "histories": {}, "transport": payload.get("transport"),
                    "disabled_modes": disabled_state}
        histories = payload.get("histories")
        return {
            "agents": agents,
            "histories": histories if isinstance(histories, dict) else {},
            "transport": payload.get("transport"),
            "disabled_modes": disabled_state,
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"读取三方 agent 状态旁路文件失败: {exc}")
        return None


def _load_yaml_mapping(path: Path) -> dict[str, Any]:
    from ruamel.yaml import YAML

    if not path.is_file():
        return {}
    data = YAML(typ="safe").load(normalize_logging_paths_yaml(path.read_text(encoding="utf-8")))
    return data if isinstance(data, dict) else {}


def _project_gateway_config(template: Any, legacy: Any) -> Any:
    """Keep only Gateway template keys while preserving user values."""
    if isinstance(template, dict):
        if not isinstance(legacy, dict):
            return deepcopy(template)
        result: dict[str, Any] = {}
        for key, default in template.items():
            result[key] = _project_gateway_config(default, legacy.get(key))
        return result
    if isinstance(template, list):
        return deepcopy(legacy if isinstance(legacy, list) else template)
    return deepcopy(legacy if legacy is not None else template)


def _merge_gateway_hooks(generated: dict[str, Any], legacy: dict[str, Any]) -> None:
    """Preserve legacy hooks owned by Gateway, excluding AgentServer hooks."""
    old_hooks = legacy.get("hooks")
    if not isinstance(old_hooks, dict):
        return
    target = generated.setdefault("hooks", {})
    if not isinstance(target, dict):
        return

    from agent_gateway.common.hooks_config import GATEWAY_HOOK_EVENTS

    for event in GATEWAY_HOOK_EVENTS:
        if event in old_hooks:
            target[event] = deepcopy(old_hooks[event])


_GATEWAY_OWNED_CONFIG_PATHS = (
    ("extensions", "install_dir"),
    ("extensions", "data_dir"),
    ("extensions", "install_report"),
    ("models", "login_model_settings"),
    ("modes", "team", "jiuwen_team", "swarmflow_budget"),
    ("modes", "team", "jiuwen_team", "external_cli_path_histories"),
    ("modes", "team", "jiuwen_team", "external_cli_disabled_modes"),
)


def _copy_gateway_owned_config(generated: dict[str, Any], legacy: dict[str, Any]) -> None:
    """Preserve Gateway-owned keys that are intentionally absent from the template."""
    for path in _GATEWAY_OWNED_CONFIG_PATHS:
        source: Any = legacy
        for key in path:
            if not isinstance(source, dict) or key not in source:
                source = None
                break
            source = source[key]
        if source is None:
            continue

        target = generated
        for key in path[:-1]:
            child = target.setdefault(key, {})
            if not isinstance(child, dict):
                child = {}
                target[key] = child
            target = child
        target[path[-1]] = deepcopy(source)


def _merge_existing_gateway_config(gateway_dest: Path, template_path: Path) -> None:
    """Add missing template defaults to an existing Gateway config."""
    from agent_gateway.common.config import migrate_config_from_template

    migrate_config_from_template(template_path, gateway_dest, prune=False)


_UPDATER_EXTENSION_NAME = "Updater"
_SWARM_EXTENSION_DIR = "jiuwenswarm/extensions"


def _has_swarm_extension_dir(extension_dirs: str) -> bool:
    for entry in extension_dirs.split(";"):
        normalized = entry.strip().replace("\\", "/").rstrip("/")
        if normalized == _SWARM_EXTENSION_DIR or normalized.endswith(f"/{_SWARM_EXTENSION_DIR}"):
            return True
    return False


def _include_swarm_gateway_extensions(config: Any) -> bool:
    """Ensure built-in Swarm extensions and the updater extension stay enabled."""
    extensions = config.get("extensions") if isinstance(config, dict) else None
    if not isinstance(extensions, dict):
        return False
    changed = False
    extension_dirs = extensions.get("extension_dirs")
    if isinstance(extension_dirs, str):
        if extension_dirs == "${EXTENSION_DIRS:-jiuwenswarm/extensions}":
            extensions["extension_dirs"] = "${EXTENSION_DIRS:-};jiuwenswarm/extensions"
            changed = True
        elif extension_dirs in ("${EXTENSION_DIRS:-}", _STOCK_GATEWAY_EXTENSION_DIRS):
            extensions["extension_dirs"] = f"{extension_dirs};{_SWARM_EXTENSION_DIR}"
            changed = True
        elif not _has_swarm_extension_dir(extension_dirs):
            extensions["extension_dirs"] = f"{extension_dirs};{_SWARM_EXTENSION_DIR}"
            changed = True
    enabled = extensions.get("enabled")
    if isinstance(enabled, list) and _UPDATER_EXTENSION_NAME not in {
        str(item).strip() for item in enabled
    }:
        enabled.append(_UPDATER_EXTENSION_NAME)
        changed = True
    return changed


_LEGACY_UPDATER_MIGRATED_KEY = "_legacy_migrated"
_DESKTOP_RELEASE_SOURCE_KEYS: frozenset[str] = frozenset({
    "desktop_release_api_type",
    "repo_owner",
    "repo_name",
    "release_api_url",
})


def _extract_updater_overrides(
    section: Any,
    template_updater: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Return known updater keys whose values differ from template defaults and any unknown keys."""
    overrides: dict[str, Any] = {}
    unknown_keys: list[str] = []
    if not isinstance(section, dict):
        return overrides, unknown_keys
    unknown_keys = sorted(
        str(key)
        for key in section
        if key not in template_updater and key != _LEGACY_UPDATER_MIGRATED_KEY
    )
    for key, default_value in template_updater.items():
        if key in section and section[key] is not None and section[key] != default_value:
            overrides[key] = deepcopy(section[key])
    return overrides, unknown_keys


def _is_updater_key_customized(
    section: dict[str, Any],
    key: str,
    default_value: Any,
) -> bool:
    return key in section and section[key] is not None and section[key] != default_value


def _compute_updater_merge(
    legacy_overrides: dict[str, Any],
    gateway_updater: dict[str, Any],
    template_updater: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Compute per-key updater merge with coupled release-source group precedence.

    Precedence rules:
    - The desktop release-source fields (``desktop_release_api_type``,
      ``repo_owner``, ``repo_name``, ``release_api_url``) are evaluated as a
      coupled group: if Gateway already customizes any field in that group,
      Gateway's release-source group wins as a whole so legacy source fields
      are not mixed into a different Gateway release target.
    - Independent settings (e.g. ``timeout_seconds``, ``pypi_mirror``,
      ``enabled``, ``asset_name_pattern*``) merge per key: a non-conflicting
      legacy override is preserved when Gateway still holds the template
      default, while a conflicting Gateway customization wins with a warning.
    """
    release_source_keys = _DESKTOP_RELEASE_SOURCE_KEYS & template_updater.keys()
    gateway_has_custom_release_source = any(
        _is_updater_key_customized(gateway_updater, key, template_updater[key])
        for key in release_source_keys
    )
    to_apply: dict[str, Any] = {}
    skipped_conflicts: list[str] = []
    for key, value in legacy_overrides.items():
        if key in release_source_keys and gateway_has_custom_release_source:
            if gateway_updater.get(key) != value:
                skipped_conflicts.append(key)
            continue
        if _is_updater_key_customized(gateway_updater, key, template_updater[key]):
            if gateway_updater.get(key) != value:
                skipped_conflicts.append(key)
            continue
        to_apply[key] = deepcopy(value)
    return to_apply, skipped_conflicts


def _diff_updater_window_changes(
    snapshot: dict[str, Any],
    current: Any,
    template_updater: dict[str, Any],
) -> dict[str, Any]:
    """Return known updater keys changed in ``current`` relative to ``snapshot``."""
    if not isinstance(current, dict):
        return {}
    changes: dict[str, Any] = {}
    for key in template_updater:
        if key not in current or current[key] is None:
            continue
        if key not in snapshot or current[key] != snapshot[key]:
            changes[key] = deepcopy(current[key])
    return changes


def _verify_gateway_updater_recoverable(
    gateway_dest: Path,
    expected_values: dict[str, Any],
    *,
    require_migrated_marker: bool,
) -> bool:
    """Verify persisted Gateway updater values and marker can be read back from disk."""
    from ruamel.yaml.error import YAMLError

    try:
        persisted = _load_yaml_mapping(gateway_dest)
    except (OSError, YAMLError) as exc:
        logger.warning(
            "Could not re-read Gateway config %s to verify migrated updater values: %s",
            gateway_dest,
            exc,
        )
        return False
    persisted_updater = persisted.get("updater")
    if not isinstance(persisted_updater, dict):
        logger.warning(
            "Gateway config %s is missing updater section after migration; keeping legacy section",
            gateway_dest,
        )
        return False
    if require_migrated_marker and persisted_updater.get(_LEGACY_UPDATER_MIGRATED_KEY) is not True:
        logger.warning(
            "Gateway config %s is missing updater migration marker after write; keeping legacy section",
            gateway_dest,
        )
        return False
    for key, expected in expected_values.items():
        if persisted_updater.get(key) != expected:
            logger.warning(
                "Gateway config %s did not persist migrated updater key %r; keeping legacy section",
                gateway_dest,
                key,
            )
            return False
    return True


def _write_gateway_updater_updates(
    gateway_dest: Path,
    template_updater: dict[str, Any],
    updates: dict[str, Any],
    *,
    mark_migrated: bool = True,
) -> bool:
    """Persist updater key updates into Gateway config under its write lock and verify."""
    from ruamel.yaml.error import YAMLError
    import portalocker
    from agent_gateway.common.config import (
        config_write_lock as gateway_config_write_lock,
        dump_yaml_round_trip as gateway_dump_yaml_round_trip,
        load_yaml_round_trip as gateway_load_yaml_round_trip,
    )

    try:
        with gateway_config_write_lock(config_path=gateway_dest):
            gateway_data = gateway_load_yaml_round_trip(gateway_dest)
            if not isinstance(gateway_data, dict):
                gateway_data = {}
            gateway_updater = gateway_data.get("updater")
            if not isinstance(gateway_updater, dict):
                gateway_updater = deepcopy(template_updater)
                gateway_data["updater"] = gateway_updater
            for key, value in updates.items():
                gateway_updater[key] = deepcopy(value)
            if mark_migrated:
                gateway_updater[_LEGACY_UPDATER_MIGRATED_KEY] = True
            gateway_dump_yaml_round_trip(gateway_dest, gateway_data)
            return _verify_gateway_updater_recoverable(
                gateway_dest,
                updates,
                require_migrated_marker=mark_migrated,
            )
    except (OSError, YAMLError, portalocker.exceptions.LockException) as exc:
        logger.warning(
            "Could not reconcile legacy updater updates into %s: %s",
            gateway_dest,
            exc,
        )
        return False


def _load_legacy_and_template_updater(
    legacy_config: Path,
    template_path: Path,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Load legacy config and Gateway template updater defaults, or None when skipped/unreadable."""
    from ruamel.yaml.error import YAMLError

    try:
        legacy_raw = _load_yaml_mapping(legacy_config)
    except (OSError, YAMLError) as exc:
        logger.warning(
            "Could not read legacy config %s for updater migration: %s",
            legacy_config,
            exc,
        )
        return None
    if "updater" not in legacy_raw:
        return None

    try:
        template_raw = _load_yaml_mapping(template_path)
    except (OSError, YAMLError) as exc:
        logger.warning(
            "Could not read Gateway template %s for updater migration: %s",
            template_path,
            exc,
        )
        return None
    template_updater = template_raw.get("updater")
    if not isinstance(template_updater, dict):
        return None
    return legacy_raw, template_updater


def _merge_legacy_overrides_locked(
    legacy_config: Path,
    gateway_dest: Path,
    template_updater: dict[str, Any],
    legacy_overrides: dict[str, Any],
) -> bool:
    """Apply legacy overrides into Gateway config while holding the Gateway write lock."""
    from agent_gateway.common.config import (
        dump_yaml_round_trip as gateway_dump_yaml_round_trip,
        load_yaml_round_trip as gateway_load_yaml_round_trip,
    )

    gateway_data = gateway_load_yaml_round_trip(gateway_dest)
    if not isinstance(gateway_data, dict):
        gateway_data = {}
    gateway_updater = gateway_data.get("updater")
    if isinstance(gateway_updater, dict) and gateway_updater.get(_LEGACY_UPDATER_MIGRATED_KEY) is True:
        logger.info(
            "Skipping legacy updater re-migration for %s (already marked migrated in %s)",
            legacy_config, gateway_dest,
        )
        return True
    if not isinstance(gateway_updater, dict):
        gateway_updater = deepcopy(template_updater)
        gateway_data["updater"] = gateway_updater
    to_apply, skipped_conflicts = _compute_updater_merge(
        legacy_overrides, gateway_updater, template_updater,
    )
    if skipped_conflicts:
        logger.warning(
            "Preserving existing Gateway updater settings in %s over conflicting legacy keys from %s: %s",
            gateway_dest, legacy_config, sorted(skipped_conflicts),
        )
    gateway_updater.update(to_apply)
    gateway_updater[_LEGACY_UPDATER_MIGRATED_KEY] = True
    gateway_dump_yaml_round_trip(gateway_dest, gateway_data)
    if not _verify_gateway_updater_recoverable(gateway_dest, to_apply, require_migrated_marker=True):
        return False
    if to_apply:
        logger.info(
            "Migrated legacy updater settings from %s to %s: %s",
            legacy_config, gateway_dest, sorted(to_apply),
        )
    return True


def _apply_legacy_overrides_to_gateway(
    legacy_config: Path,
    gateway_dest: Path,
    template_updater: dict[str, Any],
    legacy_overrides: dict[str, Any],
) -> bool:
    """Merge non-conflicting legacy overrides into Gateway config with a completion marker."""
    from ruamel.yaml.error import YAMLError
    import portalocker
    from agent_gateway.common.config import config_write_lock as gateway_config_write_lock

    try:
        with gateway_config_write_lock(config_path=gateway_dest):
            return _merge_legacy_overrides_locked(
                legacy_config,
                gateway_dest,
                template_updater,
                legacy_overrides,
            )
    except (OSError, YAMLError, portalocker.exceptions.LockException) as exc:
        logger.warning(
            "Could not migrate legacy updater settings to %s: %s",
            gateway_dest,
            exc,
        )
        return False


def _sync_legacy_updater_to_gateway(
    legacy_config: Path,
    gateway_dest: Path,
    template_updater: dict[str, Any],
    snapshot: dict[str, Any],
    *,
    prune_only: bool,
) -> bool:
    """Ensure legacy updater overrides are persisted and readable in Gateway config."""
    overrides, unknown_legacy_keys = _extract_updater_overrides(snapshot, template_updater)
    if prune_only:
        if not overrides:
            return True
        return _verify_gateway_updater_recoverable(
            gateway_dest,
            overrides,
            require_migrated_marker=True,
        )
    if unknown_legacy_keys:
        logger.info(
            "Dropping unrecognized legacy updater keys from %s: %s",
            legacy_config,
            unknown_legacy_keys,
        )
    if not overrides:
        return True
    return _apply_legacy_overrides_to_gateway(
        legacy_config,
        gateway_dest,
        template_updater,
        overrides,
    )


def _prune_legacy_updater_locked(
    legacy_config: Path,
    gateway_dest: Path,
    template_updater: dict[str, Any],
    snapshot: dict[str, Any],
) -> bool:
    """Reconcile concurrent legacy changes and remove ``updater`` while holding legacy lock."""
    from jiuwenswarm.common.config import (
        dump_yaml_round_trip as swarm_dump_yaml_round_trip,
        load_yaml_round_trip as swarm_load_yaml_round_trip,
    )

    legacy_rt = swarm_load_yaml_round_trip(legacy_config)
    if not isinstance(legacy_rt, dict) or "updater" not in legacy_rt:
        return True
    window_changes = _diff_updater_window_changes(
        snapshot, legacy_rt.get("updater"), template_updater,
    )
    if window_changes:
        logger.info(
            "Reconciling concurrent legacy updater changes from %s into %s before cleanup: %s",
            legacy_config,
            gateway_dest,
            sorted(window_changes),
        )
        if not _write_gateway_updater_updates(
            gateway_dest, template_updater, window_changes, mark_migrated=True,
        ):
            return False
    del legacy_rt["updater"]
    swarm_dump_yaml_round_trip(legacy_config, legacy_rt)
    logger.info(
        "Removed deprecated updater section from %s (managed in %s)",
        legacy_config,
        gateway_dest,
    )
    return True


def _reconcile_and_prune_legacy_updater(
    legacy_config: Path,
    gateway_dest: Path,
    template_updater: dict[str, Any],
    snapshot: dict[str, Any],
) -> bool:
    """Reconcile any concurrent legacy writes under lock, then remove legacy updater section."""
    from ruamel.yaml.error import YAMLError
    import portalocker
    from jiuwenswarm.common.config import config_write_lock as swarm_config_write_lock

    try:
        with swarm_config_write_lock(config_path=legacy_config):
            return _prune_legacy_updater_locked(
                legacy_config,
                gateway_dest,
                template_updater,
                snapshot,
            )
    except (OSError, YAMLError, portalocker.exceptions.LockException) as exc:
        logger.warning(
            "Could not remove deprecated updater section from %s: %s",
            legacy_config,
            exc,
        )
        return False


def _migrate_legacy_updater_config(
    legacy_config: Path | None,
    gateway_dest: Path,
    template_path: Path,
    *,
    prune_only: bool = False,
    migrated_snapshot: dict[str, Any] | None = None,
) -> bool:
    """Move legacy ``updater`` settings from AgentServer config to Gateway config."""
    if legacy_config is None or not legacy_config.is_file() or not gateway_dest.is_file():
        return False
    if legacy_config.resolve() == gateway_dest.resolve():
        return False

    loaded = _load_legacy_and_template_updater(legacy_config, template_path)
    if loaded is None:
        return False
    legacy_raw, template_updater = loaded
    raw_updater = legacy_raw.get("updater")
    snapshot = (
        deepcopy(migrated_snapshot)
        if migrated_snapshot is not None
        else (deepcopy(raw_updater) if isinstance(raw_updater, dict) else {})
    )
    if not _sync_legacy_updater_to_gateway(
        legacy_config,
        gateway_dest,
        template_updater,
        snapshot,
        prune_only=prune_only,
    ):
        return False
    return _reconcile_and_prune_legacy_updater(
        legacy_config,
        gateway_dest,
        template_updater,
        snapshot,
    )


def _mark_projected_legacy_updater(
    generated: dict[str, Any],
    template: dict[str, Any],
    legacy_updater_snapshot: dict[str, Any] | None,
    *,
    overwrite: bool,
) -> None:
    """Record the migration completion marker when projecting legacy overrides on initial install."""
    if overwrite or legacy_updater_snapshot is None:
        return
    template_updater = template.get("updater")
    generated_updater = generated.get("updater")
    if not isinstance(template_updater, dict) or not isinstance(generated_updater, dict):
        return
    projected_overrides, _ = _extract_updater_overrides(
        legacy_updater_snapshot,
        template_updater,
    )
    if projected_overrides:
        generated_updater[_LEGACY_UPDATER_MIGRATED_KEY] = True


def _build_initial_gateway_config(
    template: dict[str, Any],
    legacy: dict[str, Any],
    legacy_updater_snapshot: dict[str, Any] | None,
    *,
    overwrite: bool,
) -> dict[str, Any]:
    """Assemble the initial personal-edition Gateway config mapping from template and legacy."""
    generated = _project_gateway_config(template, legacy)
    _merge_gateway_hooks(generated, legacy)
    _copy_gateway_owned_config(generated, legacy)
    _mark_projected_legacy_updater(
        generated,
        template,
        legacy_updater_snapshot,
        overwrite=overwrite,
    )
    if not (os.getenv(_GATEWAY_CONFIG_DIR_ENV) or "").strip():
        _include_swarm_gateway_extensions(generated)
    return generated


def _install_gateway_config(
    workspace_dir: Path,
    legacy_config: Path | None,
    *,
    overwrite: bool,
    cumulative_diff: CopyDiffResult,
) -> None:
    """Create or merge personal-edition Gateway config and migrate deprecated updater settings."""
    from ruamel.yaml import YAML

    if is_agentos_runtime():
        return

    gateway_dest = _paths.get_gateway_config_file(workspace_dir)
    template_path = _paths.get_gateway_config_template()
    if gateway_dest.exists() and not overwrite:
        _merge_existing_gateway_config(gateway_dest, template_path)
        _migrate_legacy_updater_config(legacy_config, gateway_dest, template_path)
        return

    template = _load_yaml_mapping(template_path)
    legacy = _load_yaml_mapping(legacy_config) if legacy_config is not None else {}
    raw_legacy_updater = legacy.get("updater")
    legacy_updater_snapshot = (
        deepcopy(raw_legacy_updater) if isinstance(raw_legacy_updater, dict) else None
    )
    generated = _build_initial_gateway_config(
        template, legacy, legacy_updater_snapshot, overwrite=overwrite,
    )
    # 共享 config/ 目录可能尚未落位（prepare_workspace 先行创建是常规路径，
    # 但部署工具/迁移链路可能直呼本函数）
    gateway_dest.parent.mkdir(parents=True, exist_ok=True)
    with TrackCopyDiff(
        dest=gateway_dest,
        is_file=True,
        cumulative=cumulative_diff,
        overwrite=overwrite,
    ):
        yaml = YAML(typ="safe")
        with gateway_dest.open("w", encoding="utf-8") as stream:
            yaml.dump(generated, stream)

    if not overwrite and isinstance(template.get("updater"), dict):
        _migrate_legacy_updater_config(
            legacy_config,
            gateway_dest,
            template_path,
            prune_only=True,
            migrated_snapshot=legacy_updater_snapshot,
        )


def ensure_gateway_config(workspace_dir: Path | None = None) -> bool:
    """Ensure the personal Gateway config exists and has current template keys."""
    if is_agentos_runtime():
        return False

    workspace = Path(workspace_dir) if workspace_dir is not None else _paths.get_user_workspace_dir()
    gateway_dest = _paths.get_gateway_config_file(workspace_dir)
    legacy = workspace / "config" / "config.yaml"
    legacy_path = legacy if legacy.is_file() else None
    try:
        template_path = _paths.get_gateway_config_template()
        if gateway_dest.exists():
            _merge_existing_gateway_config(gateway_dest, template_path)
            _migrate_legacy_updater_config(legacy_path, gateway_dest, template_path)
            return True

        _install_gateway_config(
            workspace,
            legacy_path,
            overwrite=False,
            cumulative_diff=CopyDiffResult([], [], []),
        )
        return True
    except Exception:  # noqa: BLE001
        logger.warning("Gateway config ensure failed", exc_info=True)
        return False


def _merge_tree_keep_dir_metadata(
    src_dir: Path,
    dst_dir: Path,
    ignore: Optional[Callable[[str, list[str]], set[str]]] = None,
) -> None:
    """Merge ``src_dir`` into ``dst_dir``, adding only missing files and dirs.

    Drop-in replacement for ``shutil.copytree(..., dirs_exist_ok=True)`` on
    the workspace template path. ``copytree`` ends every visited directory
    with ``copystat``, which chmod/utime the destination directory even when
    it already existed and no new file was added. On a shared volume (an NFS
    PVC reused across deployments) those directories are often owned by
    another uid, so ``copystat`` fails with EPERM and aborts the whole
    workspace preparation although the content is already in place.

    Semantics:
    - pre-existing destination directories keep their own metadata;
    - newly created directories get template metadata on a best-effort basis;
    - missing files are copied with ``shutil.copyfile``; file metadata is
      best-effort and never fails the merge;
    - genuine copy failures — including unreadable source directories hit
      during traversal — are aggregated into ``shutil.Error`` the same way
      ``copytree`` does.

    Args:
        src_dir: Template directory to merge from.
        dst_dir: Destination directory, may already exist.
        ignore: ``shutil.ignore_patterns``-style callable receiving the
            current source directory and its entry names, returning the
            names to skip.
    """
    errors: list[tuple[str, str, str]] = []
    src_root = str(src_dir)

    def _record_walk_error(err: OSError) -> None:
        # os.walk silently skips directories it cannot list (onerror=None).
        # A template directory that fails to enumerate would otherwise yield
        # an incomplete workspace reported as ready, so aggregate the failure
        # into the same shutil.Error as genuine copy failures.
        failed = err.filename or src_root
        try:
            counterpart = dst_dir / os.path.relpath(failed, src_root)
        except ValueError:
            counterpart = dst_dir
        errors.append((failed, str(counterpart), str(err)))

    # followlinks mirrors copytree(symlinks=False), which descends into
    # symlinked directories and copies their content as real entries.
    for current_dir, dir_names, file_names in os.walk(
        src_root, followlinks=True, onerror=_record_walk_error,
    ):
        ignored = ignore(current_dir, dir_names + file_names) if ignore else set()
        dir_names[:] = [name for name in dir_names if name not in ignored]
        relative = os.path.relpath(current_dir, src_root)
        dst_current = dst_dir if relative == os.curdir else dst_dir / relative
        fresh_dir = not dst_current.exists()
        try:
            dst_current.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            errors.append((current_dir, str(dst_current), str(exc)))
            dir_names[:] = []
            continue
        if fresh_dir:
            # Only ever chmod/utime directories we just created ourselves.
            try:
                shutil.copystat(current_dir, dst_current)
            except OSError as exc:
                logger.warning(
                    "workspace template dir metadata not applied: %s -> %s: %s",
                    current_dir, dst_current, exc,
                )
        for name in file_names:
            if name in ignored:
                continue
            src_file = os.path.join(current_dir, name)
            dst_file = dst_current / name
            if dst_file.exists():
                continue
            try:
                shutil.copyfile(src_file, dst_file)
            except OSError as exc:
                errors.append((src_file, str(dst_file), str(exc)))
                continue
            try:
                shutil.copystat(src_file, dst_file)
            except OSError as exc:
                # Content is complete; a volume refusing chmod/utime on the
                # freshly written file must not fail workspace preparation.
                logger.warning(
                    "workspace template file metadata not applied: %s -> %s: %s",
                    src_file, dst_file, exc,
                )
    if errors:
        raise shutil.Error(errors)


def _filter_restorable_external_cli_state(state: dict[str, Any]) -> Optional[dict[str, Any]]:
    """按 cli_path 存在性校验旁路恢复条目（AI 检视 !10636）。

    - 字符串形式条目（配置层支持的合法形状）与 cli_path 为空（内置托管
      模式）的条目保留。
    - cli_path 指向的文件存在（含 expanduser 与 Windows 升级 preserved
      路径翻译）→ 保留。
    - 路径根不可达（盘符/共享离线）→ 视为暂时不可用，保留不剔除。
    - 路径根可达且文件确实不存在 → 丢弃（init -f 重置后不会出现
      "agent 已开启但路径不存在"）。全部条目被丢弃时返回 None（落回模板默认）。
    剔除结果不回写旁路：旁路保留原始恢复备份。
    """
    from jiuwenswarm.common.windows_cli_paths import resolve_preserved_cli_path

    agents = state.get("agents") if isinstance(state, dict) else None
    if not isinstance(agents, list):
        return None
    kept = []
    dropped = []
    for item in agents:
        if isinstance(item, str):
            if item.strip():
                kept.append(item)
            else:
                dropped.append(item)
            continue
        if not isinstance(item, dict):
            dropped.append(item)
            continue
        cli_path = str(item.get("cli_path") or "").strip()
        if not cli_path:
            kept.append(item)
            continue
        expanded = Path(cli_path).expanduser()
        translated = resolve_preserved_cli_path(str(expanded))
        candidate = Path(translated) if translated else expanded
        anchor = candidate.anchor
        if anchor and not Path(anchor).exists():
            # 盘符/共享暂不可达：视为暂时不可用，不剔除。
            kept.append(item)
            continue
        if candidate.is_file():
            kept.append(item)
        else:
            dropped.append(item)
    if dropped:
        # 剔除不静默：init 输出/日志明确列出被剔除的条目（AI 检视 !10636）。
        logger.warning(
            "init 恢复：剔除 cli_path 已失效的三方 agent 条目（旁路保留原始备份）: %s",
            [
                (str(d.get("cli_agent") or d), str(d.get("cli_path") or ""))
                for d in dropped
                if isinstance(d, dict)
            ],
        )
    if not kept:
        # 全部条目被丢弃时落回模板默认；全禁的 disabled_modes 仍要透传——
        # 内置模式意图不随条目校验丢失（#6753 检视）。
        if isinstance(state, dict) and state.get("disabled_modes"):
            return {**state, "agents": []}
        return None
    return {**state, "agents": kept}


def prepare_workspace(
    overwrite: bool = True,
    preferred_language: Optional[str] = None,
    workspace_dir: Optional[Path] = None,
    migrate_config: bool = True,
) -> CopyDiffResult:
    package_root = _paths.find_package_root()
    if not package_root:
        raise RuntimeError("package root not found")

    if workspace_dir is None:
        workspace_dir = _paths.get_user_workspace_dir()
    else:
        workspace_dir = Path(workspace_dir)

    # agent 子树落点：初始化数据根（缺省或显式传入数据根）时走租户感知 agent 根
    # （个人= profile/agent，企业未绑定= 默认租户根），与运行期读取同源，config/.env
    # 等系统态仍落数据根；显式独立工作区（CLI init 指定目录）沿用该目录下的 agent 根。
    is_current_workspace = workspace_dir.resolve() == _paths.get_user_workspace_dir().resolve()
    if is_current_workspace:
        agent_root = _paths.get_agent_root_dir()
        agent_group_root = _paths.get_agent_teams_dir() / "agent_groups"
    else:
        agent_root = workspace_dir / "agent"
        agent_group_root = workspace_dir / ".agent_teams" / "agent_groups"

    # 初始化累积结果（用于追踪所有复制操作）
    cumulative_diff = CopyDiffResult([], [], [])
    workspace_dir.mkdir(parents=True, exist_ok=True)

    # Create logs directory at workspace root (~/.jiuwenswarm/logs)
    (workspace_dir / "logs").mkdir(parents=True, exist_ok=True)

    # ----- config: copy config.yaml -----
    resources_dir = package_root / "resources"
    config_yaml_src = _paths.find_config_template_path()

    config_dest_dir = workspace_dir / "config"
    config_dest_dir.mkdir(parents=True, exist_ok=True)
    config_yaml_dest = config_dest_dir / "config.yaml"
    had_as_config = config_yaml_dest.exists()

    config_initialized = overwrite or not config_yaml_dest.exists()
    if config_initialized:
        # init/重新部署用模板覆盖 config.yaml——三方 agent 的启用配置不取自被
        # 覆盖的旧文件，而是从数据目录之外的状态旁路恢复（旁路在每次保存/清理
        # 时镜像，见 dump_yaml_round_trip 的挂接点）。无论强制重置（init -f /
        # overwrite）还是全新初始化，都从旁路恢复三方 agent 状态且保留旁路文件
        # （2026-11-19 语义调整：init 后保持已安装/已开启状态；旁路缺失或为空
        # 时自然落到模板默认；要彻底重置三方 agent，在 UI 里关闭对应 agent 并
        # 保存，旁路即同步为空态，后续 init 恢复为空）。
        pre_restore_state = _read_external_cli_state_sidecar(workspace_dir)
        if pre_restore_state is not None:
            # 强制重置/全新初始化都校验恢复条目：cli_path 已删除的安装被丢弃，
            # 避免 init -f 后"agent 已开启但路径不存在"（AI 检视 !10636）。
            pre_restore_state = _filter_restorable_external_cli_state(pre_restore_state)
        with TrackCopyDiff(
            dest=config_yaml_dest,
            is_file=True,
            cumulative=cumulative_diff,
            overwrite=overwrite,
        ):
            shutil.copy2(config_yaml_src, config_yaml_dest)
        if is_current_workspace and not had_as_config:
            # Refresh the resource fallback before the config module captures its path.
            _paths.reset_path_caches()
        if pre_restore_state is not None:
            _restore_previous_external_cli_state(config_yaml_dest, pre_restore_state)

    resolved_lang = _resolve_preferred_language(config_yaml_dest, preferred_language)

    # ----- 内置模板根目录：<package>/resources（含 agent/、skills_state.json）-----
    template_root = resources_dir
    template_agent_dir = template_root / "agent"
    if not template_agent_dir.is_dir():
        raise RuntimeError(f"resources template missing agent dir: {template_agent_dir}")

    # ----- .env: copy from template to config/.env -----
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
    env_dest = workspace_dir / "config" / ".env"
    if overwrite or not env_dest.exists():
        with TrackCopyDiff(
            dest=env_dest,
            is_file=True,
            cumulative=cumulative_diff,
            overwrite=overwrite,
        ):
            shutil.copy2(env_template_src, env_dest)

    # ----- Gateway config: separate file, never reuse AS config -----
    _install_gateway_config(
        workspace_dir,
        None if overwrite else (config_yaml_dest if had_as_config else None),
        overwrite=overwrite,
        cumulative_diff=cumulative_diff,
    )

    # ----- copy runtime dirs -----
    agent_sessions = agent_root / "sessions"
    (agent_root / ".checkpoint").mkdir(parents=True, exist_ok=True)

    # ----- DeepAgent workspace (standard DeepAgents schema) -----
    deepagent_workspace = agent_root / "workspace"
    default_project_workspace = deepagent_workspace / "projects"
    agent_skills = deepagent_workspace / "skills"
    agent_memory = deepagent_workspace / "memory"

    template_agent_workspace = template_agent_dir / "workspace"
    template_agent_memory = template_agent_dir / "workspace" / "memory"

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

        # Never copy directory metadata onto a pre-existing destination: a
        # workspace on a shared volume (PVC) can be owned by another uid,
        # where chmod/utime raise EPERM and would abort startup over content
        # that is already in place.
        _merge_tree_keep_dir_metadata(src_dir, dst_dir, ignore=ignore)

    # Copy DeepAgent workspace template (includes agent-data.json, memory, skills)
    # Ignore _ZH.md and _EN.md files - they are handled separately
    # Ignore mcp_builtins*.zip, plugins
    if template_agent_workspace.exists():
        with TrackCopyDiff(
            dest=deepagent_workspace,
            cumulative=cumulative_diff,
            overwrite=overwrite,
        ):
            _copy_dir(
                template_agent_workspace,
                deepagent_workspace,
                ignore_patterns=("*_ZH.md", "*_EN.md", "skills", "mcp_builtins*.zip", "plugins"),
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
        (f"IDENTITY{suffix}.md", "IDENTITY.md"),
        (f"SOUL{suffix}.md", "SOUL.md"),
    ]
    if not _uses_jiuwen_memory(config_yaml_dest):
        multilang_files.append((f"memory/MEMORY{suffix}.md", "memory/MEMORY.md"))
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

    # Single-Agent equipment remains in the DeepAgent workspace. AgentGroup
    # definitions are team-owned state and therefore live below .agent_teams.
    # Template copy ignores plugins/; package reconcile belongs to runtime equipment module.
    for kind in ("agent_templates", "plugin_packages"):
        kind_root = deepagent_workspace / "plugins" / kind
        (kind_root / "built_in").mkdir(parents=True, exist_ok=True)
        (kind_root / "local").mkdir(parents=True, exist_ok=True)
    (agent_group_root / "built_in").mkdir(parents=True, exist_ok=True)
    (agent_group_root / "local").mkdir(parents=True, exist_ok=True)

    from jiuwenswarm.common.config import migrate_config_from_template, set_preferred_language_in_config_file

    if migrate_config:
        migrate_config_from_template(config_yaml_src, config_yaml_dest)
    # Runtime MCP repairs must leave an existing AgentOS deployment config intact.
    # Fresh initialization and an explicit language choice can still set the language.
    if config_initialized or preferred_language is not None or not is_agentos_runtime():
        set_preferred_language_in_config_file(config_yaml_dest, resolved_lang)

    # ----- 默认安装内置技能: skill-creator 和 swarmskill-creator -----
    _install_default_builtin_skills(
        builtin_dir=_paths.get_builtin_skills_dir(),
        user_skills_dir=agent_skills,
        overwrite=overwrite,
        cumulative_diff=cumulative_diff,
    )

    # ----- 预置 MCP 包目录: 首次解压 zip 种子 / 版本升级覆盖 -----
    _ensure_mcp_builtins(
        template_agent_workspace=template_agent_workspace,
        mcp_builtins_dir=deepagent_workspace / "mcp" / "mcp_builtins",
        overwrite=overwrite,
        cumulative_diff=cumulative_diff,
    )

    return cumulative_diff


def _find_mcp_builtins_seed(template_agent_workspace: Path) -> Path | None:
    """定位打包进 resources 的预置 MCP 种子 zip。

    文件名形如 ``mcp_builtins_v0.1.zip``，用 glob 匹配
    ``mcp_builtins*.zip``；多个候选的排序依据是压缩包内部版本标记，
    文件名不作为版本真值。种子随 ``resources/**/*`` 打进 whl。
    """
    candidates = list(template_agent_workspace.glob("mcp_builtins*.zip"))
    return max(candidates, key=_mcp_seed_sort_key) if candidates else None


def _mcp_seed_sort_key(zip_path: Path) -> tuple[int, ...]:
    version = _read_mcp_builtins_seed_version(zip_path)
    if version is None:
        return ()
    try:
        return tuple(int(part) for part in version.removeprefix("v").split("."))
    except ValueError:
        return ()


def _read_mcp_builtins_seed_version(zip_path: Path) -> str | None:
    """Read the collection version declared inside a valid seed archive."""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            names = {info.filename.replace("\\", "/"): info for info in zf.infolist()}
            marker = names.get("mcp_builtins/.mcp_builtins_version")
            if marker is None:
                logger.warning(
                    "[mcp_builtins] seed %s has no internal version marker",
                    zip_path,
                )
                return None
            version = zf.read(marker).decode("utf-8").strip()
            return version or None
    except (OSError, UnicodeError, zipfile.BadZipFile) as exc:
        logger.warning("[mcp_builtins] read seed version failed: %s", exc)
        return None


def mcp_builtins_seed_update_needed(agent_workspace: Path | None = None) -> bool:
    """Return whether the bundled MCP seed must be installed or upgraded."""
    package_root = _paths.find_package_root()
    if package_root is None:
        return False

    seed_zip = _find_mcp_builtins_seed(
        package_root / "resources" / "agent" / "workspace"
    )
    if seed_zip is None:
        return False
    seed_version = _read_mcp_builtins_seed_version(seed_zip)
    if seed_version is None:
        return False

    if agent_workspace is None:
        agent_workspace = _paths.get_agent_workspace_dir()
    installed_dir = agent_workspace / "mcp" / "mcp_builtins"
    try:
        installed_version = (
            installed_dir / ".mcp_builtins_version"
        ).read_text(encoding="utf-8").strip()
    except OSError:
        return True
    return installed_version != seed_version


def _print_console_progress(message: str) -> None:
    """Print progress without letting a legacy console encoding abort startup."""
    try:
        print(message)
    except UnicodeEncodeError:
        escaped = message.encode("ascii", errors="backslashreplace").decode("ascii")
        print(escaped)


def _ensure_mcp_builtins(
    template_agent_workspace: Path,
    mcp_builtins_dir: Path,
    overwrite: bool,
    cumulative_diff: CopyDiffResult,
) -> None:
    """启动时保证预置 MCP 包目录就位（首次解压 / 版本更新覆盖）。

    规则：无 mcp_builtins 目录 → 解压种子；已有但目录内版本标记与种子内标记
    版本不一致 → 整目录覆盖解压（版本升级）；一致且非 overwrite → 跳过；
    overwrite=True（init -f）→ 无论版本一致都重新解压。种子 zip 缺失则
    跳过（开发期 resources 没打 zip 不应阻断启动）。
    """
    seed_zip = _find_mcp_builtins_seed(template_agent_workspace)
    if seed_zip is None:
        logger.debug("[mcp_builtins] no seed zip under %s; skip", template_agent_workspace)
        return

    seed_version = _read_mcp_builtins_seed_version(seed_zip)
    if seed_version is None:
        logger.error("[mcp_builtins] invalid seed without collection version: %s", seed_zip)
        return
    version_file = mcp_builtins_dir / ".mcp_builtins_version"
    local_version: str | None = None
    if mcp_builtins_dir.is_dir():
        try:
            local_version = version_file.read_text(encoding="utf-8").strip() or None
        except OSError:
            local_version = None

    # 首次安装（无目录）或版本不一致（升级）或强制覆盖 → 解压。
    need_extract = (
        not mcp_builtins_dir.exists()
        or (seed_version is not None and seed_version != local_version)
        or overwrite
    )
    if not need_extract:
        return

    action = "install" if not mcp_builtins_dir.exists() else (
        "upgrade" if local_version != seed_version else "reinstall"
    )
    logger.info(
        "[mcp_builtins] %s: seed=%s local=%s -> extract %s",
        action, seed_version, local_version, seed_zip.name,
    )
    _print_console_progress(
        f"[jiuwenswarm-init] MCP 预置包 {action} ({seed_version or '?'}) "
        f"<- {seed_zip.name}"
    )

    # 原子化覆盖：先解压到临时目录，成功后整体替换旧目录，避免解压中途
    # 失败留下「旧目录已删 + 新目录半残」的损坏状态。
    mcp_builtins_dir.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = mcp_builtins_dir.parent / f".{mcp_builtins_dir.name}.tmp.{os.getpid()}"
    # 残留的临时目录（上次崩溃遗留）先清掉。
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)

    try:
        with zipfile.ZipFile(seed_zip) as zf:
            # Normalize ZIP member paths to forward slashes and extract manually
            # to prevent extractall from flattening the directory tree on Linux
            # when backslashes are used.
            for info in zf.infolist():
                member = info.filename.replace("\\", "/")
                # Skip dir entries (trailing /)
                if member.endswith("/"):
                    continue
                # Guard against absolute / parent-traversal entries. A malformed
                # seed is rejected as a whole instead of silently dropping files.
                if (
                    not member.startswith("mcp_builtins/")
                    or member.startswith("/")
                    or ".." in member.split("/")
                ):
                    raise OSError(f"unsafe MCP seed member: {info.filename}")
                target = tmp_dir / member
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
        # A zip built under a wrapper dir would leave a nested mcp_builtins/
        # subdir; flatten so tmp_dir directly holds each package dir. Flat zips
        # are unaffected. 套在 try 内，move 失败也走回滚清理。
        nested = tmp_dir / "mcp_builtins"
        if nested.is_dir():
            for entry in nested.iterdir():
                shutil.move(str(entry), str(tmp_dir / entry.name))
            nested.rmdir()
        marker = tmp_dir / ".mcp_builtins_version"
        if marker.read_text(encoding="utf-8").strip() != seed_version:
            raise OSError("MCP seed collection version marker changed during extraction")
        unexpected_root_files = [
            path.name
            for path in tmp_dir.iterdir()
            if path.is_file() and path.name != ".mcp_builtins_version"
        ]
        if unexpected_root_files:
            raise OSError(
                "MCP seed contains unexpected root files: "
                + ", ".join(sorted(unexpected_root_files))
            )
        from jiuwenswarm.common.mcp_package_manifest import iter_mcp_packages

        package_dirs = [
            path for path in tmp_dir.iterdir()
            if path.is_dir() and not path.name.startswith(".")
        ]
        packages = iter_mcp_packages(tmp_dir)
        if len(packages) != len(package_dirs):
            raise OSError("MCP seed contains an invalid package manifest")
    except (OSError, zipfile.BadZipFile) as exc:
        logger.error("[mcp_builtins] extract %s failed: %s", seed_zip, exc)
        print(f"[jiuwenswarm-init] ERROR: extract MCP seed failed: {exc}")
        # 清理半残的临时目录，保留旧目录不动（下次启动可重试）。
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return

    # 解压完成且 flatten 后，原子替换旧目录。Windows 上 os.replace 对目录
    # 的支持依赖 Python 3.9+ 的可替代语义；失败时降级为 rmtree + rename。
    if mcp_builtins_dir.exists():
        try:
            shutil.rmtree(mcp_builtins_dir)
        except OSError as rmtree_exc:  # noqa: BLE001
            logger.warning(
                "[mcp_builtins] rmtree old dir failed (will retry rename): %s",
                rmtree_exc,
            )
            # Windows 文件占用：无法删旧目录时，退一步把临时目录 rename
            # 覆盖（shutil.move 跨目录 rename 失败会降级 copy+remove）。
            try:
                shutil.rmtree(mcp_builtins_dir, ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass
    try:
        os.replace(tmp_dir, mcp_builtins_dir)
    except OSError:
        shutil.move(str(tmp_dir), str(mcp_builtins_dir))
    with TrackCopyDiff(
        dest=mcp_builtins_dir,
        cumulative=cumulative_diff,
        overwrite=overwrite,
    ):
        pass  # 仅登记到 diff 摘要，文件已解压就位


def _migrate_local_gateway_extension_dirs(config_path: Path) -> None:
    """Add Swarm's built-ins to the old stock Gateway search path."""
    from ruamel.yaml.error import YAMLError
    import portalocker

    from agent_gateway.common.config import config_write_lock, dump_yaml_round_trip, load_yaml_round_trip

    try:
        with config_write_lock(config_path=config_path):
            config = load_yaml_round_trip(config_path)
            if _include_swarm_gateway_extensions(config):
                dump_yaml_round_trip(config_path, config)
    except (OSError, YAMLError, portalocker.exceptions.LockException) as exc:
        logger.warning("Could not migrate local Gateway extension directories in %s: %s", config_path, exc)


def prepare_local_gateway_config(env: dict[str, str]) -> None:
    """Prepare the effective Gateway config for a local Swarm launcher."""
    key = _GATEWAY_CONFIG_DIR_ENV
    gateway_config = _paths.get_gateway_config_file(env=env)
    if env.get(key, "").strip():
        env[key] = str(gateway_config.parent)
        if not is_agentos_runtime():
            if gateway_config.is_file():
                _migrate_local_gateway_extension_dirs(gateway_config)
        return
    if is_agentos_runtime():
        return

    if gateway_config.is_file():
        _migrate_local_gateway_extension_dirs(gateway_config)
        env[key] = str(gateway_config.parent)
        return
    env[key] = str(_paths.get_config_dir())

    # Gateway reads its own dotenv file even when using the instance's YAML.
    from dotenv import dotenv_values

    extension_dirs = dotenv_values(_paths.get_env_file(), encoding="utf-8-sig").get("EXTENSION_DIRS")
    if extension_dirs is not None:
        env["EXTENSION_DIRS"] = extension_dirs


def prepare_runtime_workspace(
    *,
    cleanup_stale_descs: bool = True,
    migrate_config: bool = True,
) -> None:
    """Perform the idempotent workspace work required before runtime children start.

    Desktop and the ``jiuwenswarm.app`` supervisor call this once before they
    launch AgentServer and Gateway.  The children can then skip the same disk
    work via ``JIUWENSWARM_RUNTIME_WORKSPACE_READY=1``.  Standalone child
    entrypoints intentionally retain this function as their fallback.

    AgentServer Front skips ``cleanup_stale_descs`` and ``migrate_config``
    because both import OpenJiuwen / ``common.config``. Runtime backend
    completes those steps after the port is listening.
    """
    if cleanup_stale_descs:
        cleanup_stale_openjiuwen_descs()

    # 分区布局迁移先于任何路径读取（幂等）
    _paths.migrate_profile_data_root_layout()

    workspace_dir = _paths.get_user_workspace_dir()
    config_file = workspace_dir / "config" / "config.yaml"
    agent_workspace = _paths.get_agent_workspace_dir()
    mcp_builtins_dir = agent_workspace / "mcp" / "mcp_builtins"

    cleanup_team_files(workspace_dir)

    config_missing = not config_file.exists()
    mcp_builtins_missing = not mcp_builtins_dir.is_dir()
    mcp_builtins_update_needed = mcp_builtins_seed_update_needed(agent_workspace)
    workspace_preparation_needed = any(
        (
            config_missing,
            mcp_builtins_missing,
            mcp_builtins_update_needed,
        )
    )
    if workspace_preparation_needed:
        prepare_workspace(overwrite=False, workspace_dir=workspace_dir, migrate_config=False)
        if config_missing and config_file.is_file():
            _paths.reset_path_caches()

    # config/runtime_state 兼容链补建：迁移建链时刻 config/ 尚未由 prepare_workspace
    # 播种（全新安装的唯一一次迁移先于本函数的播种步骤），而迁移进程内缓存与
    # READY=1 子进程跳过使"播种后的下一次迁移"不存在——打包桌面流中该兼容链
    # 会永久缺失。config 落地后在此显式补建（幂等：已指向正确时为 no-op），
    # 降级 0.2.10 后老版本按 config/runtime_state 读写会话运行态才不分叉。
    _paths.ensure_config_runtime_state_compat_link(workspace_dir)

    if migrate_config:
        ensure_config_migrated_from_template(workspace_dir)
    ensure_default_builtin_skills()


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
    - ~/.jiuwenswarm/config/.env
    - ~/.jiuwenswarm/agent/...

    注意：PRINCIPLE.md、TONE.md、HEARTBEAT.md 已被 SOUL.md 和新的心跳机制替代，
    不再由 JiuwenSwarm 复制到用户工作区。

    交互式 init 会先询问语言；首次启动 app 时非交互 prepare_workspace 则沿用模板 config 中的语言。

    Args:
        overwrite: True 时强制清理整个工作空间目录后初始化；
                   False 时保留原有数据，仅增量补齐缺失文件。
        workspace_dir: 工作空间目录路径，若不指定则使用 _paths.get_user_workspace_dir() 获取。
    """
    if workspace_dir is None:
        workspace_dir = _paths.get_user_workspace_dir()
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
            print(
                "[jiuwenswarm-init] NOTE: External CLI agent state is restored from the state sidecar; "
                "entries whose CLI path no longer exists are dropped."
            )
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


_openjiuwen_skill_library: Path | None = None


def configure_skill_library() -> Path:
    """Register the JiuWenSwarm Skill library as the process-wide single library.

    openJiuWen teams resolve every member / team / rail Skill lookup through
    ``openjiuwen.agent_teams.paths.global_skills_dir()``. Without this override it
    falls back to ``~/.openjiuwen/workspace/skills`` and the two runtimes read
    different libraries. Single-agent mode is unaffected: it already reads
    :func:`_paths.get_agent_skills_dir` directly.

    Idempotent; safe to call from any startup path. Call it before assembling any
    team, member or rail so they all resolve the same physical directory.

    Returns:
        Path of the single Skill library.
    """
    global _openjiuwen_skill_library
    skills_dir = _paths.get_agent_skills_dir()
    if _openjiuwen_skill_library == skills_dir:
        return skills_dir
    try:
        from openjiuwen.agent_teams.paths import configure_global_skills_dir
    except ImportError as exc:
        logger.warning("[SkillLibrary] openjiuwen paths unavailable, keeping default library: %s", exc)
        return skills_dir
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


def _is_link_stat(info: os.stat_result) -> bool:
    """Recognize links without following them, including Windows junctions."""
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


class TeamMigrationError(ValueError):
    """Team migration failure carrying a frontend i18n key.

    The message stays in English for logs, tests and non-Web consumers. The
    user-facing boundary forwards ``detail_key`` / ``detail_params`` so the Web
    UI can localize the failure without depending on the internal wording.
    """

    def __init__(self, detail_key: str, *, path: Path, message: str) -> None:
        self.detail_key = detail_key
        self.detail_params = {"path": str(path)}
        super().__init__(message)


def _safe_team_migration_path(path: Path, teams_home: Path, *, strict: bool) -> bool:
    """Allow Team links only while every component stays inside the resolved home."""
    try:
        # SDK metadata paths retain the configured spelling, including home aliases.
        root = teams_home.absolute()
        try:
            relative = path.absolute().relative_to(root)
        except ValueError:
            raise TeamMigrationError(
                "teams.errors.teamMigrationPathLeavesHome",
                path=path,
                message=f"Team migration path leaves its home: {path}",
            ) from None
        if ".." in relative.parts:
            raise TeamMigrationError(
                "teams.errors.teamMigrationPathLeavesHome",
                path=path,
                message=f"Team migration path leaves its home: {path}",
            )
        resolved_root = root.resolve()
        current = root
        for part in (None, *relative.parts):
            if part is not None:
                current /= part
            try:
                info = current.lstat()
            except FileNotFoundError:
                # A missing tail is safe to create; no descendant can exist yet.
                return True
            if _is_link_stat(info) and not current.resolve().is_relative_to(resolved_root):
                raise TeamMigrationError(
                    "teams.errors.teamMigrationLinkedPathUnsupported",
                    path=current,
                    message=f"linked Team migration path is not supported: {current}",
                )
        if not path.resolve().is_relative_to(resolved_root):
            raise TeamMigrationError(
                "teams.errors.teamMigrationPathLeavesHome",
                path=path,
                message=f"Team migration path leaves its home: {path}",
            )
        return True
    except (OSError, ValueError) as exc:
        if strict:
            raise
        logger.warning("[SkillViewMigration] kept unsafe path %s: %s", path, exc)
        return False


def _skill_tree_snapshot(root: Path) -> dict[str, tuple[str, str]] | None:
    """Fingerprint a complete ordinary tree, refusing links and special files."""
    info = root.lstat()
    if _is_link_stat(info) or not stat.S_ISDIR(info.st_mode):
        return None
    result: dict[str, tuple[str, str]] = {}
    pending = [root]
    while pending:
        directory = pending.pop()
        for child in directory.iterdir():
            child_info = child.lstat()
            if _is_link_stat(child_info):
                return None
            relative = child.relative_to(root).as_posix()
            if stat.S_ISDIR(child_info.st_mode):
                result[relative] = ("directory", "")
                pending.append(child)
            elif stat.S_ISREG(child_info.st_mode):
                digest = hashlib.sha256()
                with child.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
                result[relative] = ("file", digest.hexdigest())
            else:
                return None
    return result


def _library_skill_names(library: Path, *, strict: bool = False) -> set[str]:
    """Return the names of every valid Skill directory in the shared library.

    Args:
        library: The single Skill library directory.

    Returns:
        Set of Skill directory names; empty when the library is missing.
    """
    names: set[str] = set()
    try:
        entries = list(library.iterdir())
    except FileNotFoundError:
        return names
    except OSError:
        if strict:
            raise
        return names
    for entry in entries:
        if entry.is_dir() and (entry / "SKILL.md").is_file():
            names.add(entry.name)
    return names


def _is_library_replica(entry: Path, library: Path, *, strict: bool = False) -> bool:
    """Return whether a real directory is an untouched copy of a library Skill.

    Sandboxed runtimes (e.g. the HarmonyOS app sandbox) forbid ``symlink(2)``
    even inside the app's own files directory, so the legacy view layer fell back
    to copying the Skill directory. Those copies are indistinguishable from links
    except by content, and they are the only real directories the migration is
    allowed to delete.

    Args:
        entry: Real directory inside a legacy view directory.
        library: The single Skill library directory.

    Returns:
        True only when every file and directory matches the library copy.
        Links and special files are retained without traversing their targets.
    """
    source = library / entry.name
    try:
        source_tree = _skill_tree_snapshot(source)
        if source_tree is None or source_tree.get("SKILL.md", (None,))[0] != "file":
            return False
        return _skill_tree_snapshot(entry) == source_tree
    except FileNotFoundError:
        return False
    except OSError:
        if strict:
            raise
        return False


def _read_skill_view_names(view_dir: Path, *, strict: bool = False) -> set[str]:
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
        if strict:
            raise
        return names
    for entry in entries:
        if entry.name.startswith(".") or entry.name.startswith("_"):
            continue
        if _is_directory_link(entry) or entry.is_dir():
            names.add(entry.name)
    return names


def _remove_skill_view_entry(entry: Path, library: Path, *, strict: bool = False) -> bool:
    """Remove one legacy view entry, never a real directory the user owns.

    Only three shapes are removable: a POSIX symlink (``unlink``), a Windows
    junction / reparse point (``os.rmdir`` removes the link, not its target), and
    a sandbox fallback copy that still matches the library byte for byte. Any
    other real directory is a Skill somebody put there by hand and is kept —
    this judgement is the whole reason the legacy remover refused to ``rmtree``.

    Args:
        entry: Entry inside a legacy view directory.
        library: The single Skill library directory.

    Returns:
        True when the entry was removed.
    """
    try:
        if entry.is_symlink():
            if entry.is_dir():
                entry.unlink()
                return True
            return False
        if _is_directory_link(entry):
            # Junction: rmdir detaches the link and leaves the target intact.
            os.rmdir(entry)
            return True
        if entry.is_file() and entry.name == ".workspace" and entry.stat().st_size == 0:
            entry.unlink()
            return True
        if entry.is_dir() and _is_library_replica(entry, library, strict=strict):
            shutil.rmtree(entry)
            return True
    except OSError as exc:
        if strict:
            raise
        logger.warning("[SkillViewMigration] failed to remove legacy view entry %s: %s", entry, exc)
        return False
    logger.info("[SkillViewMigration] kept user-owned entry: %s", entry)
    return False


def _seed_visibility_from_view(
    metadata_path: Path,
    scope: str,
    entity_id: str,
    view_names: set[str],
    library_names: set[str],
    *,
    strict: bool = False,
) -> bool:
    """Seed a workspace visibility document from its legacy view directory.

    The seed is written at ``AUTHORITY_MIGRATION``, which ranks above the
    default/config seeds every assembly path writes: the view directory records
    what the workspace was *actually* allowed to see, a config seed only records
    a default. The rank — not the call order — is what decides the outcome, so a
    config-seeded document written earlier is replaced here instead of silently
    winning, and a document already carrying an explicit authorization
    (``AUTHORITY_EXPLICIT``) is never touched.

    A view that covered the whole library — the common case, since the legacy
    sync linked every valid Skill — is recorded as an empty allow list rather
    than a frozen snapshot: an empty allow list means "inherit the library", so
    Skills installed later stay visible.

    Only names the library actually holds become a grant. A view directory can
    also contain a directory somebody put there by hand, and such a name would
    otherwise be written into the allow list forever: it can never resolve to a
    Skill, but its presence turns the list from empty ("inherit the library")
    into a restriction, permanently narrowing what the workspace may see. When
    the intersection is empty there is no grant left to preserve and the
    document is seeded unrestricted, exactly like an empty view.

    Args:
        metadata_path: Target ``skills-visibility.json`` path.
        scope: ``member`` or ``team``.
        entity_id: Member name or team name.
        view_names: Skill names the legacy view exposed.
        library_names: Skill names currently in the shared library.

    Returns:
        Whether the visibility seed completed safely; failed seeds retain views.
    """
    from openjiuwen.agent_teams.skill.visibility import AUTHORITY_MIGRATION, bootstrap_skill_visibility

    granted = view_names & library_names
    unrestricted = not granted or granted >= library_names
    allow: list[str] = [] if unrestricted else sorted(granted)
    try:
        # SDK reads intentionally degrade unreadable/corrupt declarations to an
        # unrestricted document. Migration must not turn that fallback into a
        # successful authorization rewrite and delete its only legacy evidence.
        try:
            text = metadata_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            pass
        else:
            if not isinstance(json.loads(text), dict):
                raise TeamMigrationError(
                    "teams.errors.teamMigrationVisibilityNotObject",
                    path=metadata_path,
                    message=f"visibility declaration is not a JSON object: {metadata_path}",
                )
        bootstrap_skill_visibility(
            metadata_path,
            scope=scope,
            entity_id=entity_id,
            allow=allow,
            bootstrapped_from="migration:symlinks",
            authority=AUTHORITY_MIGRATION,
        )
    except (OSError, ValueError) as exc:
        if strict:
            raise
        logger.warning("[SkillViewMigration] failed to seed %s: %s", metadata_path, exc)
        return False
    return True


def _remove_empty_skill_view(view_dir: Path, library: Path, *, strict: bool = False) -> None:
    """Drop a ``skills/`` directory that exposes no Skill.

    Older workspace schemas materialized an empty ``skills/`` directory in every
    team and member workspace, complete with a ``.workspace`` marker file. It
    grants nothing and no Skill lookup reads it, so it is removed rather than
    migrated. Only the shapes :func:`_remove_skill_view_entry` accepts are
    deleted, so a directory somebody put there by hand survives untouched and
    the removal is simply skipped.

    Args:
        view_dir: The ``skills/`` directory of a team or member workspace.
        library: The single Skill library directory.
    """
    try:
        entries = list(view_dir.iterdir())
    except OSError as exc:
        if strict:
            raise
        logger.warning("[SkillViewMigration] failed to scan %s: %s", view_dir, exc)
        return
    for entry in entries:
        if not _remove_skill_view_entry(entry, library, strict=strict):
            return
    try:
        if view_dir.is_symlink():
            view_dir.unlink()
        else:
            view_dir.rmdir()
    except OSError as exc:
        if strict:
            raise
        logger.warning("[SkillViewMigration] failed to remove empty view dir %s: %s", view_dir, exc)


def _migrate_one_skill_view(
    *,
    view_dir: Path,
    metadata_path: Path,
    scope: str,
    entity_id: str,
    library: Path,
    library_names: set[str],
    teams_home: Path,
    strict: bool = False,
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
        library: The single Skill library directory.
        library_names: Skill names currently in the shared library.

    Returns:
        1 when the workspace still carried a legacy view directory, 0 otherwise.
    """
    if not _safe_team_migration_path(view_dir, teams_home, strict=strict):
        return 0
    if not _safe_team_migration_path(metadata_path, teams_home, strict=strict):
        return 0
    if not view_dir.is_dir():
        return 0

    view_names = _read_skill_view_names(view_dir, strict=strict)
    if not view_names:
        _remove_empty_skill_view(view_dir, library, strict=strict)
        return 0

    if not _seed_visibility_from_view(
        metadata_path, scope, entity_id, view_names, library_names, strict=strict,
    ):
        return 0

    kept = 0
    try:
        entries = list(view_dir.iterdir())
    except OSError as exc:
        if strict:
            raise
        logger.warning("[SkillViewMigration] failed to scan %s: %s", view_dir, exc)
        return 1
    for entry in entries:
        if not _remove_skill_view_entry(entry, library, strict=strict):
            kept += 1
    if kept == 0:
        try:
            if view_dir.is_symlink():
                view_dir.unlink()
            else:
                view_dir.rmdir()
        except OSError as exc:
            if strict:
                raise
            logger.warning("[SkillViewMigration] failed to remove empty view dir %s: %s", view_dir, exc)
    logger.info(
        "[SkillViewMigration] migrated %s view: names=%d kept=%d -> %s",
        scope,
        len(view_names),
        kept,
        metadata_path,
    )
    return 1


def migrate_team_skill_views(library_dir: Path | None = None, *, strict: bool = False) -> int:
    """Convert legacy per-workspace Skill view directories into visibility metadata.

    Teams used to materialize a ``skills/`` directory inside every team and
    member workspace, filled with directory links — or, on sandboxed runtimes
    that forbid ``symlink(2)``, real copies — pointing at the shared library.
    Skills now live in exactly one physical library and visibility is metadata,
    so each view directory is read once, turned into the workspace's initial
    allow list, and then removed. Single-agent workspaces are never scanned:
    only ``agent_teams`` homes ever carried these view directories.

    The configured Team home may itself be a compatibility link. Workspace
    links are supported when every linked component resolves inside that home;
    a link outside it is rejected before its view or visibility is touched.

    Idempotent: a second run writes no metadata, because the documents it wrote
    already carry ``AUTHORITY_MIGRATION`` and a seed never overwrites its own
    rank; it only retries removals that a user-owned directory kept alive.

    Must run after :func:`configure_skill_library`, which pins the library this
    scan compares against. It does *not* have to run before team assembly: the
    migrated allow lists win over config-seeded ones by rank rather than by
    ordering, so moving this call later can no longer silently widen a
    workspace's Skill view (see :func:`_seed_visibility_from_view`).

    Args:
        library_dir: The single Skill library. Defaults to
            :func:`_paths.get_agent_skills_dir`.
        strict: Propagate migration failures to a caller that caches success.
            A failed visibility write never proceeds to delete its legacy view.

    Returns:
        Number of workspaces that still carried a legacy view directory.
    """
    library = Path(library_dir) if library_dir is not None else _paths.get_agent_skills_dir()
    try:
        from openjiuwen.agent_teams.paths import (
            get_agent_teams_home,
            member_skill_visibility_path,
            team_skill_visibility_path,
        )
        from openjiuwen.agent_teams.skill.visibility import SCOPE_MEMBER, SCOPE_TEAM
    except ImportError as exc:
        if strict:
            raise
        logger.warning("[SkillViewMigration] openjiuwen skill visibility unavailable: %s", exc)
        return 0

    teams_home = get_agent_teams_home()
    if not _safe_team_migration_path(teams_home, teams_home, strict=strict):
        return 0
    if not teams_home.is_dir():
        return 0

    library_names = _library_skill_names(library, strict=strict)
    migrated = 0
    try:
        team_dirs = sorted(
            entry for entry in teams_home.iterdir()
            if _safe_team_migration_path(entry, teams_home, strict=strict) and entry.is_dir()
        )
    except OSError as exc:
        if strict:
            raise
        logger.warning("[SkillViewMigration] failed to scan %s: %s", teams_home, exc)
        return 0

    for team_dir in team_dirs:
        team_name = team_dir.name
        migrated += _migrate_one_skill_view(
            view_dir=team_dir / "team-workspace" / "skills",
            metadata_path=team_skill_visibility_path(team_name),
            scope=SCOPE_TEAM,
            entity_id=team_name,
            library=library,
            library_names=library_names,
            teams_home=teams_home,
            strict=strict,
        )
        workspaces_root = team_dir / "workspaces"
        if not _safe_team_migration_path(workspaces_root, teams_home, strict=strict):
            continue
        if not workspaces_root.is_dir():
            continue
        try:
            member_dirs = sorted(
                entry for entry in workspaces_root.iterdir()
                if _safe_team_migration_path(entry, teams_home, strict=strict) and entry.is_dir()
            )
        except OSError as exc:
            if strict:
                raise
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
                library=library,
                library_names=library_names,
                teams_home=teams_home,
                strict=strict,
            )
    if migrated:
        logger.info("[SkillViewMigration] migrated %d legacy skill views", migrated)
    return migrated


def get_interactions_dir() -> Path:
    """Get the interactions directory for pending interaction contexts.

    Returns:
        Path to interactions directory: {workspace}/agent/workspace/interactions
    """
    return _paths.get_agent_workspace_dir() / "interactions"








def get_deepagent_messages_dir() -> Path:
    """Get the DeepAgent messages directory path.

    Returns:
        Path to messages directory: ~/.jiuwenswarm/agent/workspace/messages
    """
    return _paths.get_agent_workspace_dir() / "messages"


def get_deepagent_agents_dir() -> Path:
    """Get the DeepAgent agents (sub-agent) directory path.

    Returns:
        Path to agents directory: ~/.jiuwenswarm/agent/workspace/agents
    """
    return _paths.get_agent_workspace_dir() / "agents"


def get_deepagent_agent_md_path() -> Path:
    """Get the DeepAgent AGENT.md file path.

    Returns:
        Path to AGENT.md: ~/.jiuwenswarm/agent/workspace/AGENT.md
    """
    return _paths.get_agent_workspace_dir() / "AGENT.md"


def get_deepagent_soul_md_path() -> Path:
    """Get the DeepAgent SOUL.md file path.

    Returns:
        Path to SOUL.md: ~/.jiuwenswarm/agent/workspace/SOUL.md
    """
    return _paths.get_agent_workspace_dir() / "SOUL.md"


def get_deepagent_identity_md_path() -> Path:
    """Get the DeepAgent IDENTITY.md file path.

    Returns:
        Path to IDENTITY.md: ~/.jiuwenswarm/agent/workspace/IDENTITY.md
    """
    return _paths.get_agent_workspace_dir() / "IDENTITY.md"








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
                encoding="utf-8",
                errors="replace",
                timeout=5,
                cwd=project_dir,
            )
            if result.returncode == 0:
                branch = result.stdout.strip() or "HEAD"
        except Exception:
            branch = "HEAD"
    _GIT_BRANCH_CACHE[project_dir] = (now, branch)
    return branch










def append_jsonl_log(
    path: Path,
    record: dict[str, Any],
    *,
    max_bytes: int = _LOG_FILE_MAX_BYTES,
    backup_count: int = _LOG_FILE_BACKUP_COUNT,
) -> None:
    """Append one JSON record with bounded backups and cross-process rotation.

    Use the same numbered rotation as Worker logs. Open and close the handler
    under the file lock so other processes cannot retain a rotated file handle.
    A single oversized record is kept intact and rotated on the next append.
    """
    import portalocker

    line = json.dumps(record, ensure_ascii=False, default=str, separators=(",", ":")) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with _JSONL_LOG_LOCK, portalocker.Lock(str(path) + ".lock", mode="a", timeout=1):
        handler = RotatingFileHandler(path, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8")
        try:
            size = path.stat().st_size
            added_bytes = len(line.encode("utf-8")) + len(os.linesep) - 1
            rotation_enabled = max_bytes > 0 and backup_count > 0
            if rotation_enabled and size and size + added_bytes > max_bytes:
                handler.doRollover()
            handler.stream.write(line)
            handler.flush()
        finally:
            handler.close()


def configure_openjiuwen_runtime_logging(*, service: Literal["server", "worker"]) -> None:
    """Write Runtime SDK and E2A records to the current service's runtime log."""
    try:
        from openjiuwen_runtime.foundation.log import setup_logging

        from jiuwenswarm.common.background_logging import unwrap_log_handlers, wrap_log_handlers

        setup_logging(log_file="disabled")
        runtime_logger = logging.getLogger("openjiuwen_runtime")
        e2a_logger = logging.getLogger("e2a")
        previous_handlers: list[logging.Handler] = []
        for handler in runtime_logger.handlers:
            for target in getattr(handler, "handlers", (handler,)):
                if target.get_name() == "openjiuwen_runtime.file":
                    previous_handlers.append(target)
        previous = tuple(previous_handlers)
        formatter = logging.Formatter(
            "%(asctime)s.%(msecs)03d | %(levelname)s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler = create_service_log_handler(_paths.get_runtime_log_file(service), service, formatter=formatter)
        handler.set_name("openjiuwen_runtime.file")
        for source in (runtime_logger, e2a_logger):
            unwrap_log_handlers(source, previous)
            source.addHandler(handler)
            if handler.level != logging.NOTSET and handler.level < source.getEffectiveLevel():
                source.setLevel(handler.level)
            wrap_log_handlers(source)
        for previous_handler in previous:
            previous_handler.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("openjiuwen runtime logging bootstrap failed: %s", exc)


def _jiuwen_log_files() -> dict[str, Path]:
    """Return the file of each of the four jiuwenswarm logs.

    ``gateway.log`` follows ``AGENTOS_GATEWAY_LOG_DIR``. When that directory
    cannot be created or written, the file goes to ``logs/gateway/`` instead.
    """
    gateway_dir = _paths.get_gateway_log_dir()
    if os.getenv(_GATEWAY_LOG_DIR_ENV, "").strip():
        fallback = _paths.get_gateway_logs_dir()
        try:
            gateway_dir.mkdir(parents=True, exist_ok=True)
            # The directory can exist and still not be writable.
            probe = gateway_dir / ".write_probe"
            probe.touch()
            probe.unlink()
        except OSError as exc:
            print(
                f"[jiuwenswarm] gateway log dir {gateway_dir} is not writable ({exc}); "
                f"falling back to {fallback}",
                file=sys.stderr,
            )
            gateway_dir = fallback
    return {
        "gateway": gateway_dir / "gateway.log",
        "channel": _paths.get_channel_logs_dir() / "channel.log",
        "agent_server": _paths.get_server_logs_dir() / "agent_server.log",
        "permissions": _paths.get_server_logs_dir() / "permissions.log",
    }


def _jiuwen_log_sink_entries() -> dict[str, dict[str, Any]]:
    """Return the four jiuwenswarm logs as openjiuwen logging categories, each with its own file."""
    settings = _load_logging_config_from_yaml()
    return {
        _JIUWEN_LOG_SINKS[category]: {
            "log_file": str(path),
            "output": ["file"],
            **_configured_log_rotation(_JIUWEN_LOG_SERVICES[category], path=path, section=settings),
        }
        for category, path in _jiuwen_log_files().items()
    }


def _packaged_core_logging_yaml() -> Path:
    """Return the path of the packaged logging defaults."""
    return _paths.find_package_root() / "resources" / "logging.yaml"


def get_user_core_logging_yaml() -> Path | None:
    """Return an existing user logging configuration, if any."""
    logging_yaml = _paths.get_config_dir() / "logging.yaml"
    if not logging_yaml.is_file() or logging_yaml.resolve() == _packaged_core_logging_yaml().resolve():
        return None
    return logging_yaml


def load_default_core_logging_config(overrides: dict[str, Any]) -> dict[str, Any]:
    """Load the packaged defaults and apply process-specific settings."""
    from ruamel.yaml import YAML

    content = _packaged_core_logging_yaml().read_text(encoding="utf-8")
    defaults = YAML(typ="safe").load(content)["logging"]
    return {**defaults, **overrides}


def _build_openjiuwen_log_config(
    log_dir: Path,
    *,
    log_file: str,
    output: Sequence[str],
    level: str | int,
    service: str | None = None,
) -> dict[str, Any]:
    """Return openjiuwen's logging configuration for this process.

    Include the four JiuwenSwarm log files and the active-file locking policy.
    """
    loggers = _jiuwen_log_sink_entries()
    browser_log = log_dir / "browser_agent.log"
    browser_level = _paths.log_level_for_file(browser_log, fallback=service)
    if browser_level is not None:
        loggers["browser_agent"] = {
            "level": browser_level,
            **_configured_log_rotation(service, path=browser_log),
        }
    return load_default_core_logging_config({
        "level": level,
        "log_path": f"{log_dir}/",
        "log_file": log_file,
        "output": list(output),
        **_configured_log_rotation(service, path=log_dir / log_file),
        "loggers": loggers,
        "lock_on_log_file": True,
    })


def _apply_openjiuwen_log_config(config: dict[str, Any]) -> None:
    """Apply a built-in openjiuwen logging configuration.

    Core versions that reject the file categories or locking keys use the
    default configuration. JiuwenSwarm then creates its four file handlers
    directly (see :func:`_jiuwen_file_handler`).
    """
    from openjiuwen.core.common.logging.log_config import configure_log_config

    try:
        configure_log_config(config)
    except Exception:  # noqa: BLE001 - retried without the keys an older openjiuwen rejects
        configure_log_config({
            key: value for key, value in config.items()
            if key not in ("lock_path", "lock_on_log_file", "loggers")
        })


def configure_openjiuwen_logging(
    log_dir: Path,
    *,
    service: str | None = None,
    log_file: str = "jiuwen.log",
    output: Sequence[str] = ("console", "file"),
    harness_level: str | None = None,
    suppress_level: int | None = None,
) -> bool:
    """Configure openjiuwen's logging for this process.

    Every place that configures openjiuwen's logging calls this function, so
    openjiuwen's own logs and the four jiuwenswarm logs are always configured
    together. The level rule is unchanged: a level assigned by the enterprise
    edition comes first, then ``config/logging.yaml`` when the user has one,
    otherwise the built-in configuration.

    Args:
        log_dir: Directory of openjiuwen's own logs in this process.
        service: Fallback service for a file outside the configured log directories.
        log_file: File name of openjiuwen's common category.
        output: Where openjiuwen's own logs go: any of ``console`` and ``file``.
        harness_level: Validated level from the service's enterprise logging policy.
        suppress_level: Level applied to openjiuwen's own loggers when neither
            the enterprise edition nor ``config/logging.yaml`` sets the level.

    Returns:
        True when the user's ``config/logging.yaml`` was applied.

    Only one thread runs this function at a time, and it does not interleave with
    building the file handlers at the first log line of the process
    (``_jiuwen_log_setup_lock``).
    """
    with _jiuwen_log_setup_lock:
        try:
            # Every reconfiguration of openjiuwen's logging rebuilds the file handlers below.
            _install_jiuwen_log_reset_guard()
        except Exception as exc:  # noqa: BLE001 - logging setup must not block the process
            logger.warning("openjiuwen logging is not available: %s", exc)
            return False
        logging_yaml = get_user_core_logging_yaml() if harness_level is None else None
        user_managed = False
        if logging_yaml is not None:
            try:
                from openjiuwen.core.common.logging.log_config import configure_log

                configure_log(str(logging_yaml))
                user_managed = True
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "openjiuwen logging.yaml config failed (%s); using built-in config: %s",
                    logging_yaml,
                    exc,
                )
        if not user_managed:
            try:
                _apply_openjiuwen_log_config(_build_openjiuwen_log_config(
                    log_dir, service=service, log_file=log_file, output=output, level=harness_level or "INFO",
                ))
            except Exception as exc:  # noqa: BLE001
                logger.warning("openjiuwen core logging bootstrap failed: %s", exc)
        if not user_managed and suppress_level is not None and harness_level is None:
            from openjiuwen.core.common.logging import LogManager

            jiuwen_sinks = set(_JIUWEN_LOG_SINKS.values())
            for core_logger in LogManager.get_all_loggers().values():
                if getattr(core_logger, "log_type", None) not in jiuwen_sinks:
                    core_logger.set_level(suppress_level)
        _set_openjiuwen_file_settings_of_existing_loggers()
        return user_managed


# Whether the file handlers of the four jiuwenswarm logs were built for the first line of the process.
_jiuwen_log_files_bound = False
# The thread that is building them right now, or None.
_jiuwen_log_files_building: Optional[int] = None

# The handler of each jiuwenswarm log on the ``jiuwenswarm`` logger, by category.
_jiuwen_log_handlers: dict[str, logging.Handler] = {}


class _JiuwenLogFileHandler(logging.Handler):
    """The handler of one jiuwenswarm log on the ``jiuwenswarm`` logger.

    Importing this module must not load openjiuwen: the AgentServer front and
    several tools import it without using openjiuwen at all. The file handlers
    are created by openjiuwen's LogManager, so the one of this log is built when
    the first line is written, and again whenever openjiuwen's logging is
    configured again. This handler is never taken off the logger, and the file
    handlers are replaced as one set: writing a line takes no lock and does not
    wait for a replacement, and the line is written exactly once also while the
    file handlers are being replaced.
    """

    def __init__(self, category: str) -> None:
        super().__init__(level=_jiuwen_log_levels[category])
        self.category = category
        self.addFilter(_LogCategoryFilter(category))
        self.addFilter(SensitiveDataFilter())

    def handle(self, record: logging.LogRecord) -> bool:
        if not self.filter(record):
            return False
        try:
            if not _jiuwen_log_files_bound:
                _wait_for_jiuwen_log_files()
            # The file handlers of one moment: the whole set from before, or the whole
            # set from after openjiuwen's logging was configured again.
            file_handler = _jiuwen_file_handlers.get(self.category)
            if file_handler is not None and record.levelno >= file_handler.level:
                # A file handler openjiuwen closed in the meantime, because its logging
                # was configured again, opens its file again for this line.
                file_handler.handle(record)
        except Exception:  # noqa: BLE001 - logging must not break the code that logs
            self.handleError(record)
        return True

    def close(self) -> None:
        """Keep this handler usable: it has nothing to close.

        openjiuwen closes every handler of the logger named ``common`` whenever it builds its
        own logger of that name. The handler of permissions.log is on that logger when the
        common category does not propagate (see :func:`_attach_jiuwen_file_handlers`).
        openjiuwen closes the file handlers.
        """


def _wait_for_jiuwen_log_files() -> None:
    """Make sure the file handlers of the four jiuwenswarm logs exist before a line is written to them.

    The first line written in the process builds them, which loads and configures
    openjiuwen. The other threads wait for that once per process. A line the
    building thread writes meanwhile goes on without waiting, so that building
    them cannot call itself.
    """
    global _jiuwen_log_files_bound, _jiuwen_log_files_building
    if threading.get_ident() == _jiuwen_log_files_building:
        return
    with _jiuwen_log_setup_lock:
        if _jiuwen_log_files_bound:
            return
        _jiuwen_log_files_building = threading.get_ident()
        try:
            _install_jiuwen_log_reset_guard()
            _configure_openjiuwen_at_startup()
        except Exception as exc:  # noqa: BLE001 - the console keeps working without the log files
            logger.warning(
                "openjiuwen logging could not be configured; jiuwenswarm logs go to the console only: %s", exc
            )
            _detach_jiuwen_file_handlers()
        finally:
            _jiuwen_log_files_building = None
            _jiuwen_log_files_bound = True


def configure_openjiuwen_core_logging(*, suppress_level: int | None = None) -> bool:
    """Point openjiuwen's logs at the Worker's log directory when the Worker starts."""
    return configure_openjiuwen_logging(_paths.get_worker_logs_dir(), service="worker", suppress_level=suppress_level)


# The file handler of each jiuwenswarm log, built by openjiuwen for that log, and the openjiuwen
# logger that owns it. The handler of the log on the ``jiuwenswarm`` logger writes to it.
_jiuwen_file_handlers: dict[str, logging.Handler] = {}
_jiuwen_sink_loggers: dict[str, Any] = {}
# Level of each jiuwenswarm log from config.yaml, applied to its handlers.
_jiuwen_log_levels: dict[str, int] = dict.fromkeys(_JIUWEN_LOG_SINKS, logging.INFO)
_jiuwen_log_level_workspace: Path | None = None

# Only one thread at a time sets up the four jiuwenswarm logs. A service can configure
# openjiuwen's logging from one thread while another thread writes the first
# log line of the process, and openjiuwen's logging is configured again while
# lines are being written (services do so when they start). Left alone, two
# threads each build their own file handlers and a line reaches its file twice.
# Writing a line does not take this lock: a line only reads the file handlers
# that are current, and they are replaced as one set.
_jiuwen_log_setup_lock = threading.RLock()


def _jiuwen_file_handler(sink: str) -> tuple[logging.Handler, Any]:
    """Return the file handler openjiuwen's LogManager has for one jiuwenswarm log.

    The handler comes from the logger openjiuwen built for the category, as long
    as that logger writes to the file the log has now and uses default archive
    names. Otherwise the logger is built directly with those settings.
    """
    from openjiuwen.core.common.logging import LogManager
    from openjiuwen.core.common.logging.log_config import get_log_config_snapshot, log_config

    category = next(name for name, configured_sink in _JIUWEN_LOG_SINKS.items() if configured_sink == sink)
    log_path = _jiuwen_log_files()[category]
    log_file = str(log_path)
    rotation = _configured_log_rotation(_JIUWEN_LOG_SERVICES[category], path=log_path)
    sink_logger = None
    handler = None
    config = get_log_config_snapshot()
    entry = (config.get("loggers") or {}).get(sink)
    if isinstance(entry, dict) and "log_file" in entry and not config.get("backup_file_pattern"):
        sink_logger = LogManager.get_logger(sink)
        handler = _file_handler_of(sink_logger)
    if handler is not None and os.path.normcase(os.path.abspath(handler.baseFilename)) == os.path.normcase(
        os.path.abspath(log_file)
    ):
        if isinstance(handler, RotatingFileHandler):
            handler.maxBytes = rotation["max_bytes"]
            handler.backupCount = rotation["backup_count"]
        return handler, sink_logger

    # Build the logger directly: either the active configuration cannot hold this
    # category (for example because it selects another logging backend or is an
    # older openjiuwen), or the logger openjiuwen built earlier still writes to
    # another file.
    from openjiuwen.core.common.logging.default.default_impl import DefaultLogger

    sink_logger = DefaultLogger(sink, log_config.get_logger_config(
        sink,
        backend="default",
        log_file=log_file,
        output=["file"],
        **rotation,
        lock_on_log_file=True,
        backup_file_pattern=None,
    ))
    LogManager.register_logger(sink, sink_logger)
    handler = _file_handler_of(sink_logger)
    if handler is None:
        raise RuntimeError(f"openjiuwen built no file handler for '{sink}'")
    return handler, sink_logger


def _file_handler_of(sink_logger: Any) -> Optional[logging.Handler]:
    """Return the file handler of an openjiuwen logger.

    openjiuwen wraps a logger's handlers when the Worker writes them from its
    background thread, so the file handler is also looked up inside that wrapper.
    """
    for handler in sink_logger.logger().handlers:
        for target in getattr(handler, "handlers", (handler,)):
            if isinstance(target, logging.FileHandler):
                return target
    return None


def _detach_jiuwen_file_handlers() -> None:
    """Forget the file handlers built so far for the four jiuwenswarm logs.

    The handlers of the four logs stay on the ``jiuwenswarm`` logger. Their
    lines are not written to files until file handlers are built again.
    """
    global _jiuwen_file_handlers, _jiuwen_sink_loggers
    _jiuwen_file_handlers = {}
    _jiuwen_sink_loggers = {}


def _attach_jiuwen_file_handlers() -> None:
    """Build the file handlers openjiuwen has for the four jiuwenswarm logs.

    From now on the handlers of the four logs on the ``jiuwenswarm`` logger
    write to these file handlers. The level of each log chosen at runtime, for
    example in the log panel, is applied to them.

    Only one thread does this at a time (``_jiuwen_log_setup_lock``). The new
    file handlers are built first and replace the previous ones in one step, so
    writing a line does not wait for this: a line is written either by the file
    handlers that were there before or by the new ones, never by both and never
    by none. A line that took the previous ones is still written, because a
    file handler openjiuwen closed in the meantime opens its file again.
    """
    global _jiuwen_file_handlers, _jiuwen_sink_loggers
    with _jiuwen_log_setup_lock:
        from jiuwenswarm.common.background_logging import unwrap_log_handlers, wrap_log_handlers

        line_format = logging.Formatter(_LOG_LINE_FORMAT, datefmt=_LOG_DATE_FORMAT)
        built: dict[str, logging.Handler] = {}
        owners: dict[str, Any] = {}
        for category, sink in _JIUWEN_LOG_SINKS.items():
            try:
                file_handler, sink_logger = _jiuwen_file_handler(sink)
                file_handler.setFormatter(line_format)
                file_handler.setLevel(_jiuwen_log_levels[category])
                sink_logger.set_level(file_handler.level)
                built[category] = file_handler
                owners[category] = sink_logger
            except Exception as exc:  # noqa: BLE001 - the other logs and the console keep working
                logger.warning("the jiuwenswarm %s log is not written to a file: %s", category, exc)

        # From now on lines go to the new file handlers. This one assignment replaces
        # the whole set, so a line being written in another thread is not affected.
        _jiuwen_file_handlers = built
        _jiuwen_sink_loggers = owners
        _set_openjiuwen_file_settings_of_existing_loggers()

        # openjiuwen 的权限检查结果打在名为 common 的 logger 上。openjiuwen 上面初始化时会重建这个 logger，
        # 所以在这里再把它挂到中转 logger 下面；permissions 的 handler 在中转 logger 上。
        common = logging.getLogger("common")
        common.parent = logging.getLogger(_OPENJIUWEN_COMMON_RELAY)
        permissions = _jiuwen_log_handlers.get("permissions")
        if permissions is not None and not common.propagate:
            # 只有配置了 common 类别不向上传递（propagate: false）时，它的日志才到不了中转 logger。
            # 这时 handler 挂在它自己身上；openjiuwen 每次重建这个 logger 都会把它拿掉，所以在这里再挂上。
            # Worker 里它要放进后台写日志的队列代理。
            if not any(permissions in getattr(h, "handlers", (h,)) for h in common.handlers):
                common.addHandler(permissions)
                wrap_log_handlers(common)
        elif permissions is not None:
            unwrap_log_handlers(common, (permissions,))


def _restore_jiuwen_log_sinks() -> None:
    """Put the four jiuwenswarm logs back after openjiuwen rebuilt its loggers.

    openjiuwen drops all of its loggers whenever its logging is configured again,
    and not every configuration comes from :func:`configure_openjiuwen_logging`
    (the gateway package has its own). The four categories are added back to
    the active configuration, then new file handlers are built for them.
    """
    try:
        from openjiuwen.core.common.logging.log_config import get_log_config_snapshot, log_config

        config = get_log_config_snapshot()
        if config.get("backend", "default") == "default":
            loggers = dict(config.get("loggers") or {})
            # The four logs always follow the directories of the current workspace.
            loggers.update(_jiuwen_log_sink_entries())
            if loggers != config.get("loggers") or config.get("lock_on_log_file") is not True:
                try:
                    log_config.load_from_dict({**config, "loggers": loggers, "lock_on_log_file": True})
                except Exception:  # noqa: BLE001 - an older openjiuwen rejects these keys
                    pass  # Its configuration stays as it is; the file handlers are built directly.
        _attach_jiuwen_file_handlers()
    except Exception as exc:  # noqa: BLE001
        logger.warning("jiuwenswarm log files could not be reattached after openjiuwen logging changed: %s", exc)


def _install_jiuwen_log_reset_guard() -> None:
    """Make the four jiuwenswarm logs survive every reconfiguration of openjiuwen's logging."""
    from openjiuwen.core.common.logging.manager import LogManager

    _install_openjiuwen_file_settings_guard()

    original_reset = LogManager.reset
    if getattr(original_reset, "jiuwen_log_sinks_guard", False):
        return

    @functools.wraps(original_reset)
    def reset(cls: type) -> None:
        # openjiuwen closes the file handlers of the four jiuwenswarm logs here.
        # Nothing else sets up the four logs until the new file handlers are in place.
        with _jiuwen_log_setup_lock:
            original_reset()
            _restore_jiuwen_log_sinks()

    reset.jiuwen_log_sinks_guard = True
    LogManager.reset = classmethod(reset)  # type: ignore[method-assign]


# The Worker keeps the results of permission checks out of the file of openjiuwen's common category:
# they belong to permissions.log only, as before the logs were split by service.
_permission_results_only_in_their_log = False


class _NotAPermissionResult(logging.Filter):
    """Keep the results of permission checks (lines that start with ``[PermissionEngine]``) out of a handler."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.msg
        return not (isinstance(message, str) and message.startswith(_PERMISSION_ENGINE_PREFIX))


def _keep_permission_results_out_of(core_logger: Any) -> None:
    """Put the filter on the file handler of openjiuwen's common logger, in a process that asked for it."""
    if not _permission_results_only_in_their_log:
        return
    try:
        handler = _file_handler_of(core_logger)
        if handler is not None and not any(isinstance(item, _NotAPermissionResult) for item in handler.filters):
            handler.addFilter(_NotAPermissionResult())
    except Exception:  # noqa: BLE001 - logging must not break the code that logs
        pass


def keep_permission_results_out_of_the_common_file() -> None:
    """The results of permission checks go to permissions.log only, not to the file of the common category.

    openjiuwen writes them through its logger of the common category, whose file handler writes the file
    of that category in this process (``worker\\jiuwen.log`` in the Worker). From now on that handler skips
    these lines, also when openjiuwen builds the logger again. The lines reach permissions.log through
    the jiuwenswarm log handlers (see ``_attach_jiuwen_file_handlers``).
    """
    global _permission_results_only_in_their_log
    _permission_results_only_in_their_log = True
    try:
        from openjiuwen.core.common.logging import LogManager

        if getattr(LogManager, "_initialized", False):
            _keep_permission_results_out_of(LogManager.get_all_loggers().get("common"))
    except Exception:  # noqa: BLE001
        logger.warning("the results of permission checks could not be kept out of jiuwen.log", exc_info=True)


def _set_openjiuwen_file_settings(log_type: str, core_logger: Any) -> None:
    """Apply the owner directory's policy to the actual Core file."""
    if log_type in _JIUWEN_LOG_SINKS.values():
        return
    try:
        handler = _file_handler_of(core_logger)
        if handler is None:
            return
        file_path = Path(handler.baseFilename)
        service = _paths.log_service_for_path(file_path)
        if service is None:
            return
        configured = _paths.configured_log_levels()
        level = configured.of(service, file_path.stem)
        if file_path.stem == "permissions":
            level = configured.levels.get((service, "permissions"), configured.of(service, "agent_server"))

        if isinstance(handler, RotatingFileHandler) and handler not in _rotation_configured_handlers:
            rotation = _configured_log_rotation(service)
            handler.maxBytes = rotation["max_bytes"]
            handler.backupCount = rotation["backup_count"]
            if getattr(handler, "_lock_on_log_file", False):
                handler.backup_file_pattern = None
            _rotation_configured_handlers.add(handler)

        # Management updates apply to every writer of the file in this workspace.
        if _jiuwen_log_level_workspace == _paths.get_user_workspace_dir():
            target = os.path.realpath(file_path)
            for category, shared in _jiuwen_file_handlers.items():
                if category in _jiuwen_log_handlers and os.path.realpath(shared.baseFilename) == target:
                    level = shared.level
                    break
        handler.setLevel(level)
        source = core_logger.logger()
        current_level = source.getEffectiveLevel()
        for sink in source.handlers:
            targets = getattr(sink, "handlers", None)
            for target_handler in (sink,) if targets is None else targets:
                if level < current_level and target_handler is not handler and isinstance(
                    target_handler, logging.StreamHandler,
                ):
                    target_handler.setLevel(max(current_level, target_handler.level))
            if targets:
                sink.setLevel(min(target_handler.level for target_handler in targets))
        if level < current_level:
            source.setLevel(level)
    except Exception:  # noqa: BLE001 - a log level must not keep a logger from working
        pass


def _install_openjiuwen_file_settings_guard() -> None:
    """Apply file settings to each openjiuwen logger when it is built.

    openjiuwen builds a logger the first time its category is used, so the levels cannot all be set when
    its logging is configured. ``LogManager.get_logger()`` is wrapped instead: the file handler gets its
    level right after it is built, also when openjiuwen's logging is configured again and the loggers are
    built anew. The loggers that exist already are handled here.
    """
    from openjiuwen.core.common.logging.manager import LogManager

    original = LogManager.get_logger.__func__
    if getattr(original, "jiuwen_file_settings_guard", False):
        return

    @functools.wraps(original)
    def get_logger(cls: type, log_type: str) -> Any:
        core_logger = original(cls, log_type)
        _set_openjiuwen_file_settings(log_type, core_logger)
        if log_type == "common":
            _keep_permission_results_out_of(core_logger)
        return core_logger

    get_logger.jiuwen_file_settings_guard = True
    LogManager.get_logger = classmethod(get_logger)  # type: ignore[method-assign]
    _set_openjiuwen_file_settings_of_existing_loggers()


def _set_openjiuwen_file_settings_of_existing_loggers() -> None:
    """Apply file settings to the openjiuwen loggers that already exist.

    Loggers are usually built through ``LogManager.get_logger()``. The ones openjiuwen built itself when it was
    initialized are handled here, so this runs after its logging was configured and when the guard is installed.

    ``get_all_loggers()`` initializes openjiuwen with the configuration active at that moment. When none has
    been applied yet that is its built-in default, whose files are created relative to the working directory.
    Loggers only exist once openjiuwen was initialized, so there is nothing to do until then.
    """
    from openjiuwen.core.common.logging.manager import LogManager

    if not getattr(LogManager, "_initialized", False):
        return
    try:
        for log_type, core_logger in LogManager.get_all_loggers().items():
            _set_openjiuwen_file_settings(log_type, core_logger)
    except Exception:  # noqa: BLE001 - a log level must not keep a logger from working
        pass


def _configure_openjiuwen_at_startup() -> None:
    """Configure openjiuwen's logging before openjiuwen is first used in this process.

    Left alone, openjiuwen's default configuration writes its first lines
    relative to the working directory of the process. A process that never
    says where openjiuwen's logs belong gets them on the console only; the
    entries that know call :func:`configure_openjiuwen_logging` with their
    directory.
    """
    from openjiuwen.core.common.logging.log_config import LogConfig, get_log_config_snapshot

    config = get_log_config_snapshot()
    if config == LogConfig().get_snapshot():
        _apply_openjiuwen_log_config(_build_openjiuwen_log_config(
            _paths.get_logs_dir(), log_file="jiuwen.log", output=("console",), level="INFO",
        ))
    else:
        # openjiuwen's logging was configured before this module was imported.
        _restore_jiuwen_log_sinks()


def get_xy_tmp_dir() -> Path:
    workspace_dir = _paths.get_user_workspace_dir()
    xy_tmp_dir = workspace_dir / "tmp" / "xiaoyi"
    xy_tmp_dir.mkdir(parents=True, exist_ok=True)
    return xy_tmp_dir




def env_url(name: str, default: str) -> str:
    """Read an endpoint URL from the environment, falling back when blank.

    ``os.environ.get(name, default)`` only falls back when the key is absent.
    The shipped ``.env`` template declares the endpoint overrides as empty
    values and documents "leave blank to use official default URLs", so a
    plain ``get`` would hand back an empty URL and the request would fail with
    a message-less transport error. Treat unset and blank alike.

    Args:
        name: Environment variable name holding the endpoint override.
        default: Official endpoint used when the variable is unset or blank.

    Returns:
        The configured endpoint URL, or ``default`` when unset or blank.
    """
    return os.environ.get(name, "").strip() or default


def apply_free_search_runtime_defaults() -> None:
    """Disable free-search engines for this process unless the flags are already set.

    A value from ``.env``, the config UI, or the shell environment wins, so an
    explicit opt-in survives process start.
    """
    os.environ.setdefault("FREE_SEARCH_DDG_ENABLED", "false")
    os.environ.setdefault("FREE_SEARCH_BING_ENABLED", "false")




def is_package_installation() -> bool:
    """Check if running from package installation."""
    return _detect_installation_mode()


# 统一敏感信息掩码值。
_SENSITIVE_MASK = "******"
_DATA_IMAGE_PATTERN = re.compile(
    r"data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/=]+"
)
# 常见认证方案词：非 authorization 键（如 ``token=Bearer ...``）只识别常见方案词，
# 避免把 ``api_key=sk-123 status=200`` 这类普通值误判成「方案 + 凭据」而吞掉相邻字段。
_KNOWN_AUTH_SCHEMES = r"(?:Bearer|Basic|Token|Digest|Negotiate|NTLM)"
_KNOWN_AUTH_SCHEME_PREFIX_PATTERN = re.compile(
    rf"^{_KNOWN_AUTH_SCHEMES}[ \t]+(.+)$", re.IGNORECASE
)
# 匹配常见敏感字段键值对（不要求值必须带引号），用于覆盖:
# - token=abc
# - api_key: sk-xxx
# - authorization = Bearer ...
# - token=Bearer abc123 / secret=Digest username="...", response="..."（方案 + 凭据）
# 分组说明：
# 1) 敏感键名；2) 分隔符及两侧空白（: 或 =，允许键与值跨行，如多行日志中的
#    ``token:\n  abc123``）；3) 可选起始引号；
# 4) 值本体（用于脱敏后附指纹）；5) 可选结束引号。
_KV_SENSITIVE_PATTERN = re.compile(
    r"(?i)(?<![A-Za-z0-9])"
    r"(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|"
    r"secret[_-]?key|access[_-]?token|refresh[_-]?token|authorization|"
    r"auth[_-]?code|auth[_-]?token|"
    r"user[_-]?id|userid|project[_-]?id|"
    r"amap[_-]?key|map[_-]?ak)"
    r"(?![A-Za-z0-9])(\s*[:=]\s*)([\"']?)("
    rf"{_KNOWN_AUTH_SCHEMES}[ \t]+"
    r"(?:[A-Za-z0-9_-]+[ \t]*=[ \t]*(?:\"[^\"\r\n]*\"|'[^'\r\n]*'|[^,\s\"'\}\]\{\[]+)"
    r"(?:[ \t]*,[ \t]*[A-Za-z0-9_-]+[ \t]*=[ \t]*(?:\"[^\"\r\n]*\"|'[^'\r\n]*'|[^,\s\"'\}\]\{\[]+))*"
    r"|\"[^\"\r\n]*\"|'[^'\r\n]*'|[^,\s\"'\}\]\{\[]+)"
    r"|[^,\s\"'\]\}]+)"
    r"([\"']?)"
)
# 匹配被引号包裹的通用键值对起点；键是否敏感在 Python 代码中判断。
#
# 旧实现把两个无界 ``[A-Za-z0-9_.-]*``、关键词分支、``.*?`` 与反向
# 引用组合在一个正则中。面对 10KB 连续标识符且最终不匹配时，Python ``re``
# 会从大量位置反复回溯，呈近似 O(n²) 退化。这里用左边界保证每个 key token
# 只尝试一次，并用单向扫描查找结束引号，避免日志输入阻塞事件循环。
# 与 upstream 1236f407 的 lookbehind 单正则修复等价地消除该回溯，并在其
# 之上额外修复未闭合引号场景的明文泄露——勿回退为单正则形态。
_NAMED_QUOTED_KV_START_PATTERN = re.compile(
    r"(?i)(?<![A-Za-z0-9_.-])"
    r"(?P<prefix>[\"']?(?P<key>[A-Za-z0-9_.-]+)[\"']?\s*[:=]\s*)"
    r"(?P<quote>[\"'])"
)
_NAMED_SENSITIVE_KEY_PATTERN = re.compile(
    r"(?i)(?:token|secret|password|passwd|pwd|api[_-]?key|access[_-]?key|"
    r"secret[_-]?key|authorization|auth[_-]?code|auth[_-]?token|"
    r"credential|private[_-]?key|user[_-]?id|userid|project[_-]?id|"
    r"amap[_-]?key|map[_-]?ak)"
)
# 匹配连接串 URL 内嵌凭据（scheme://user:password@host），仅掩码密码并保留
# scheme 和用户名；用户名可以为空（scheme://:password@host）。
# 用户/密码段排除空白和 URL 分隔符 : @ / ? #，其余字符（含引号、反斜杠、
# 方括号/花括号）允许出现。各段长度设上限，避免超长输入在每个起点回溯到串尾：
# scheme ≤ 32、用户名 ≤ 256、密码 ≤ 512。
# 分组：1) scheme://用户名（用户名可为空）；2) 密码本体（用于算指纹）。
_URL_CREDENTIAL_PATTERN = re.compile(
    r"(?i)(?<![A-Za-z0-9+.-])"
    r"([A-Za-z][A-Za-z0-9+.-]{0,31}://[^\s:@/?#]{0,256})"
    r":([^\s@/?#]{1,512})@"
)
# 在解析 JSON 片段前先对整段文本预脱敏，避免密码里的 JSON 样式片段（如 [1]）
# 被拆成独立 JSON 容器后 URL 不再连续。原始文本里引号/反斜杠可能属于 JSON
# 语法或转义：预扫描排除 JSON 转义起始的反斜杠，并排除形似 JSON 字符串边界的
# 引号序列；JSON 字符串值解码后再由完整规则处理。
_URL_CREDENTIAL_PRESCAN_PATTERN = re.compile(
    r"(?i)(?<![A-Za-z0-9+.-])"
    r"([A-Za-z][A-Za-z0-9+.-]{0,31}://"
    r"(?:\x5c(?![\x5c\"/bfnrtu])|[^\s:@/?#\"'\x5c]){0,256})"
    r":((?:\x5c(?![\x5c\"/bfnrtu])|(?![\"'][,}\]:])[^\s@/?#\x5c]){1,512})@"
)
# JSON 字符串值解码后已无原始转义，反斜杠按普通密码字符处理；仍避开形似 JSON
# 字符串边界的引号序列，防止字符串里嵌套的 JSON 文本被跨字段误匹配。
_URL_CREDENTIAL_DECODED_PATTERN = re.compile(
    r"(?i)(?<![A-Za-z0-9+.-])"
    r"([A-Za-z][A-Za-z0-9+.-]{0,31}://[^\s:@/?#\"']{0,256})"
    r":((?:(?![\"'][,}\]:])[^\s@/?#]){1,512})@"
)
# 匹配 Authorization Bearer 令牌，保留 "Bearer " 前缀，仅掩码后面的令牌值。
# 分组：1) "Bearer " 前缀；2) 令牌值本体（用于算指纹）。
_BEARER_SENSITIVE_PATTERN = re.compile(r"(?i)\b(Bearer\s+)([A-Za-z0-9\-._~+/]+=*)")
# 匹配 authorization 头的完整值：``Authorization: <scheme> <credential>``。
# 方案词按 RFC 7235 视为任意 token（Bearer/Basic/Token/Digest/Negotiate 等），
# 值未加引号时取到行尾——否则只掩码方案词，方案后的凭据（不透明令牌、base64、
# Digest 参数）会原样落盘。值整体加引号（``Authorization: "Bearer ..."``）时按
# 配对引号截断。指纹取方案后的凭据本体，与 _BEARER_SENSITIVE_PATTERN、前端
# vite.config.ts 的“仅令牌本体”口径一致，保证跨层指纹可关联。
_AUTH_HEADER_PATTERN = re.compile(
    r"(?i)(?<![A-Za-z0-9])([\"']?authorization[\"']?)([ \t]*[:=][ \t]*)"
)
# 认证方案头：行内 ``<scheme> `` 前缀，用于识别方案词与凭据的边界。
_AUTH_SCHEME_HEAD_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,31}[ \t]+")
# 认证方案前缀：``Bearer <credential>`` 中的方案词，仅用于把指纹归一到凭据本体。
_AUTH_SCHEME_PREFIX_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}[ \t]+(.+)$")
# 匹配命令行 flag 后跟明文凭证值（如 args=['--token', 'xxx', '--api-key', 'yyy']）：
# ``--token VALUE`` / ``--api-key VALUE`` 不是 KV 语法，KV 正则覆盖不到，单列一条。
# 覆盖三种形态：``--token VALUE``（空格）、``--token=VALUE``、``'--token', 'VALUE'``
# （pydantic repr 把 list 序列化成引号逗号分隔的元素）。
# 分组：1) flag 名 + 分隔（空白/= 或引号逗号引号）；2) 凭证值本体（用于算指纹）。
_CLI_FLAG_SENSITIVE_PATTERN = re.compile(
    r"(?i)(--(?:[a-z]+[_-])*(?:token|secret|password|passwd|pwd|api[_-]?key|"
    r"access[_-]?key|secret[_-]?key|auth[_-]?code|auth[_-]?token|"
    r"access[_-]?token|refresh[_-]?token|apikey|authorization)"
    r"(?:[a-z0-9_-]*)(?:\s*=|',\s*'|\s+))([A-Za-z0-9\-._~+/]+=*)"
)
_SENSITIVE_PATTERNS: list[re.Pattern[str]] = [
    # 匹配 JWT（header.payload.signature 三段式，常见以 eyJ 开头）。
    re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"),
    # 匹配 OpenAI 风格 key（sk- 前缀）。
    re.compile(r"\bsk-[A-Za-z0-9]{8,}\b"),
    # 匹配 GitHub Personal Access Token（ghp_ 前缀）。
    re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
    # 匹配 GitLab Personal Access Token（glpat- 前缀）。
    re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b"),
    # 匹配邮箱地址（避免日志中泄露个人身份信息）。
    # A word boundary retries after every '+'/'%' in a long non-email run.
    # Start only at the beginning of a complete local-part token.
    re.compile(r"(?<![a-zA-Z0-9._%+-])[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[A-Za-z]{2,}\b"),
    # 匹配中国大陆手机号（可带 +86 或 86 前缀，支持空格/短横线分隔）。
    re.compile(r"(?<!\d)(?:\+?86[-\s]?)?1[3-9]\d{9}(?!\d)"),
    # 匹配中国身份证号（18 位，最后一位可为 X/x）。
    # 两侧排除字母数字，避免 hex UUID（如 operation_id）中间连续 18 位数字误伤。
    re.compile(r"(?<![0-9A-Za-z])\d{17}[\dXx](?![0-9A-Za-z])"),
]
# PII / 非凭证类 pattern：掩码但不附指纹（关联意义不大，且避免引入额外可逆性顾虑）。
_SENSITIVE_PII_PATTERNS: tuple[re.Pattern[str], ...] = tuple(_SENSITIVE_PATTERNS[-3:])
# 凭证类 prefix pattern：掩码并附指纹（同 key 指纹一致可关联、不可逆）。
_SENSITIVE_CREDENTIAL_PATTERNS: tuple[re.Pattern[str], ...] = tuple(_SENSITIVE_PATTERNS[:4])
_SAFE_AUTHORIZATION_OUTCOME_PATTERN = re.compile(
    r'"authorization_outcome":"(?:allow|deny|block|cancel)"'
)


def _fingerprint(value: str) -> str:
    """返回 value 的 SHA256 前 4 字节（8 位 hex）指纹，用于脱敏后的关联。

    不可逆：拿到 ``fp:7f3a2c19`` 无法还原原值。同一 key 每次指纹一致，
    可在日志中把同一账号/会话的多次请求串起来排查；key 轮换后指纹自然变化。
    """
    if not value:
        return ""
    return hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:8]


# 已脱敏产物形态：纯 ****** 或 ******(fp:xxxxxxxx)。
# 用于在二次脱敏时识别"已是脱敏值"，跳过重算指纹，避免产生"指纹的指纹"
# 导致跨日志关联失效（如 stream_logger._mask_secrets 先脱敏，_write_raw 再脱敏）。
_ALREADY_MASKED_PATTERN = re.compile(rf"^{re.escape(_SENSITIVE_MASK)}(\(fp:[0-9a-f]{{8}}\))?$")


def _is_already_masked(value: Any) -> bool:
    """判断 value 是否已是脱敏产物（纯掩码或带指纹），避免重复脱敏。"""
    try:
        v = str(value) if value is not None else ""
    except Exception:
        return False
    return bool(v) and bool(_ALREADY_MASKED_PATTERN.match(v))


def _masked_with_fp(value: Any) -> str:
    """脱敏并附指纹：``******(fp:xxxxxxxx)``。value 为空或失败时退化为纯掩码。

    若 value 本身已是脱敏产物（``******`` 或 ``******(fp:..)``），原样返回，
    不重算指纹——避免对"指纹值"再算指纹导致跨日志关联失效。
    """
    try:
        v = str(value) if value is not None else ""
    except Exception:
        return _SENSITIVE_MASK
    if _is_already_masked(v):
        return v
    fp = _fingerprint(v)
    if not fp:
        return _SENSITIVE_MASK
    return f"{_SENSITIVE_MASK}(fp:{fp})"


def _mask_url_credentials(text: str, pattern: re.Pattern[str]) -> str:
    """Mask URL credential passwords, preserving scheme, username and host."""
    return pattern.sub(
        lambda m: f"{m.group(1)}:{_masked_with_fp(m.group(2))}@", text
    )


def _mask_named_sensitive_kv(text: str) -> str:
    """Mask quoted values whose key contains a sensitive keyword.

    The scan advances monotonically.  In particular, a long identifier that
    is not a quoted key/value pair is inspected once instead of being retried
    from every character position by a backtracking regular expression.
    The closing-quote lookup never crosses a newline: an unclosed quote masks
    only to the end of the current line, and scanning resumes on the next
    line so its sensitive pairs stay matchable and unrelated lines stay
    readable.
    """
    chunks: list[str] = []
    copy_from = 0
    search_from = 0

    while True:
        match = _NAMED_QUOTED_KV_START_PATTERN.search(text, search_from)
        if match is None:
            break
        search_from = match.end()
        if _NAMED_SENSITIVE_KEY_PATTERN.search(match.group("key")) is None:
            continue

        quote = match.group("quote")
        value_start = match.end()
        line_end = text.find("\n", value_start)
        if line_end < 0:
            line_end = len(text)
        value_end = text.find(quote, value_start, line_end)
        if value_end < 0:
            # A malformed quoted secret must not leak.  Mask the rest of the
            # current line and resume after the newline instead of swallowing
            # later lines: their quotes must remain available as value
            # boundaries for their own sensitive keys.
            chunks.append(text[copy_from:value_start])
            chunks.append(_masked_with_fp(text[value_start:line_end]))
            copy_from = line_end
            search_from = line_end
            continue

        chunks.append(text[copy_from:value_start])
        chunks.append(_masked_with_fp(text[value_start:value_end]))
        chunks.append(quote)
        copy_from = value_end + 1
        search_from = copy_from

    if not chunks:
        return text
    chunks.append(text[copy_from:])
    return "".join(chunks)


def _has_possible_json_container_prefix(text: str, start: int) -> bool:
    """Reject SDK/Python repr prefixes without constructing JSONDecodeError.

    Failed decoding computes line/column information over the entire prefix,
    which is expensive for many fragments in a large log. Only reject starts
    that cannot be JSON; let the decoder validate everything else. Bound the
    nested-container lookahead so deeply nested input stays the decoder's job.
    """
    position = start
    for _ in range(64):
        container = text[position]
        position += 1
        while position < len(text) and text[position] in " \t\r\n":
            position += 1
        if position == len(text):
            return False
        token = text[position]
        if container == "{":
            return token in '"}'
        if token in "[{":
            continue
        # JSONDecoder also accepts the nonstandard NaN/Infinity constants.
        return token in '"]-0123456789tfnNI'
    return True


def _sanitize_log_text(text: str) -> str:
    """Redact JSON by value, preserving numbers and valid serialization.

    Metrics can contain 18 decimal digits; applying an identity-number regex to
    serialized JSON corrupts them. Plain text retains the existing redaction.
    """
    # Mask URL credentials before JSON scanning so JSON-like password content is
    # kept inside the URL instead of being split out as a separate fragment.
    text = _mask_url_credentials(text, _URL_CREDENTIAL_PRESCAN_PATTERN)
    decoder = None
    start_pattern = re.compile(r'[\{\[]')
    # Repeated SDK diagnostics can contain thousands of identical fragments.
    # Keep these results local to one message so raw values do not outlive it.
    sanitize_plain = functools.lru_cache(maxsize=128)(_sanitize_plain_log_text)
    sanitized_json: dict[str, str] = {}
    chunks: list[str] = []
    copy_from = 0
    search_from = 0
    candidates = 0
    # Limit each unconsumed segment to 32 candidates, resetting after success.
    # Scan the original text iteratively so shallow fragments do not grow the
    # call stack or repeatedly scan and copy the remaining suffix.
    while candidates < 32:
        match = start_pattern.search(text, search_from)
        if match is None:
            break
        start = match.start()
        search_from = start + 1
        candidates += 1
        if not _has_possible_json_container_prefix(text, start):
            continue
        if decoder is None:
            decoder = json.JSONDecoder()
        try:
            value, end = decoder.raw_decode(text, start)
        except (ValueError, RecursionError):
            continue
        if not isinstance(value, (dict, list)):
            continue
        plain = text[copy_from:start]
        chunks.append(sanitize_plain(plain) if len(plain) <= 512 else _sanitize_plain_log_text(plain))
        fragment = text[start:end] if end - start <= 512 else None
        sanitized = sanitized_json.get(fragment) if fragment is not None else None
        if sanitized is None:
            sanitized = json.dumps(_sanitize_log_value(value), ensure_ascii=False, separators=(",", ":"))
            if fragment is not None and len(sanitized_json) < 128:
                sanitized_json[fragment] = sanitized
        chunks.append(sanitized)
        copy_from = end
        search_from = end
        candidates = 0
    chunks.append(_sanitize_plain_log_text(text[copy_from:]))
    return "".join(chunks)


_SAFE_AUTHORIZATION_OUTCOMES = ("allow", "deny", "block", "cancel")
_TOKEN_COUNT_KEYS = frozenset(
    {"input_tokens", "output_tokens", "total_tokens", "cached_tokens", "reasoning_tokens", "tokens_used"}
)


def _sanitize_log_value(value: Any, *, mask_values: bool = False) -> Any:
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            safe_outcome = key == "authorization_outcome" and item in _SAFE_AUTHORIZATION_OUTCOMES
            # Reuse the existing key classifier without letting quotes/escapes in
            # actual values change the matching boundaries.
            sensitive = mask_values or _NAMED_SENSITIVE_KEY_PATTERN.search(str(key)) is not None
            if sensitive and not safe_outcome and isinstance(item, str):
                if "authorization" in str(key).lower():
                    # 指纹只取方案词后的凭据本体，与 authorization 头路径保持一致。
                    scheme_prefix = _AUTH_SCHEME_PREFIX_PATTERN.match(item)
                    if scheme_prefix:
                        item = scheme_prefix.group(1)
                else:
                    # 非 authorization 键只剥离常见认证方案词，避免普通多词值改变指纹。
                    scheme_prefix = _KNOWN_AUTH_SCHEME_PREFIX_PATTERN.match(item)
                    if scheme_prefix:
                        item = scheme_prefix.group(1)
            if key in _TOKEN_COUNT_KEYS and _is_plain_number(item):
                sensitive = False
            result[_sanitize_plain_log_text(str(key))] = _sanitize_log_value(
                item, mask_values=sensitive and not safe_outcome
            )
        return result
    if isinstance(value, list):
        sanitized = []
        for index, item in enumerate(value):
            previous = value[index - 1] if index else None
            flag_value = isinstance(previous, str) and _CLI_FLAG_SENSITIVE_PATTERN.fullmatch(
                previous + " value"
            )
            sanitized.append(_sanitize_log_value(item, mask_values=mask_values or bool(flag_value)))
        return sanitized
    if mask_values:
        return _masked_with_fp(value)
    if isinstance(value, str):
        return _sanitize_log_text(
            _mask_url_credentials(value, _URL_CREDENTIAL_DECODED_PATTERN)
        )
    if _is_plain_int(value) and any(
        pattern.fullmatch(str(value)) for pattern in _SENSITIVE_PII_PATTERNS
    ):
        return _SENSITIVE_MASK
    return value


def _is_plain_int(value: Any) -> bool:
    # bool is an int subclass; True/False are never token counts or identity numbers.
    return isinstance(value, int) and not isinstance(value, bool)


def _is_plain_number(value: Any) -> bool:
    return _is_plain_int(value) or isinstance(value, float)


def _mask_authorization_value(text: str) -> str:
    """把 authorization 头的「方案 + 凭据」整体掩码，指纹取方案后的凭据本体。

    值未加引号时按行截断（header 风格日志一行一个头）；值整体加引号
    （``Authorization: "Bearer ..."``）时按同一行内的配对引号截断。未闭合引号
    只掩码到当前行尾，不跨行吞掉后续日志。方案词后没有凭据时跳过，留给 KV
    规则只掩码方案词，避免把下一行当成凭据。
    """
    chunks: list[str] = []
    copy_from = 0
    for match in _AUTH_HEADER_PATTERN.finditer(text):
        if match.start() < copy_from:
            continue
        cursor = match.end()
        if cursor >= len(text):
            continue
        line_end = text.find("\n", cursor)
        if line_end < 0:
            line_end = len(text)
        if text[cursor] in "\"'":
            quote = text[cursor]
            close = text.find(quote, cursor + 1, line_end)
            if close < 0:
                body = text[cursor + 1:line_end].rstrip("\r")
                value_end = line_end
            else:
                inner = text[cursor + 1:close]
                scheme = _AUTH_SCHEME_PREFIX_PATTERN.match(inner)
                body = scheme.group(1) if scheme else inner
                value_end = close + 1
        else:
            scheme_head = _AUTH_SCHEME_HEAD_PATTERN.match(text, cursor, line_end)
            if scheme_head is not None:
                value_start = scheme_head.end()
                if value_start >= line_end:
                    continue
                if text[value_start] in "\"'":
                    quote = text[value_start]
                    close = text.find(quote, value_start + 1, line_end)
                    if close < 0:
                        body = text[value_start + 1:line_end].rstrip("\r")
                        value_end = line_end
                    else:
                        body = text[value_start + 1:close]
                        value_end = close + 1
                else:
                    body = text[value_start:line_end].rstrip("\r")
                    value_end = line_end
            else:
                body = text[cursor:line_end].rstrip("\r")
                value_end = line_end
        if not body:
            continue
        chunks.append(text[copy_from:match.start()])
        chunks.append(f"{match.group(1)}{match.group(2)}{_masked_with_fp(body)}")
        copy_from = value_end
    if not chunks:
        return text
    chunks.append(text[copy_from:])
    return "".join(chunks)


def _mask_kv_sensitive_match(match: re.Match[str]) -> str:
    """KV 规则替换：方案 + 凭据的值指纹取方案后的凭据本体。"""
    value = match.group(4)
    scheme = _KNOWN_AUTH_SCHEME_PREFIX_PATTERN.match(value)
    if scheme:
        value = scheme.group(1)
    return f"{match.group(1)}{match.group(2)}{_masked_with_fp(value)}"


def _sanitize_plain_log_text(text: str) -> str:
    if not text:
        return text

    protected = text
    replacements: list[tuple[str, str]] = []
    for index, match in enumerate(
        tuple(_SAFE_AUTHORIZATION_OUTCOME_PATTERN.finditer(text))
    ):
        marker = f"__JIUWEN_SAFE_OUTCOME_{index}__"
        while marker in text:
            marker += "_"
        protected = protected.replace(match.group(0), marker, 1)
        replacements.append((marker, match.group(0)))

    masked = protected
    masked = _DATA_IMAGE_PATTERN.sub("data:image/*;base64,******", masked)
    # 连接串内嵌凭据先于 KV 正则处理，避免密码被后续规则当作普通文本或邮箱误伤。
    masked = _mask_url_credentials(masked, _URL_CREDENTIAL_PATTERN)
    # authorization 头先整体处理：方案词 + 凭据/参数一次掩码，避免 KV 规则只掩码方案词。
    masked = _mask_authorization_value(masked)
    # _KV_SENSITIVE_PATTERN: 组1=键名, 组2=分隔符, 组4=值（组3/5 为可选引号）。
    masked = _KV_SENSITIVE_PATTERN.sub(_mask_kv_sensitive_match, masked)
    masked = _mask_named_sensitive_kv(masked)
    # _BEARER_SENSITIVE_PATTERN: 组1=Bearer 前缀, 组2=令牌值。
    masked = _BEARER_SENSITIVE_PATTERN.sub(
        lambda m: f"{m.group(1)}{_masked_with_fp(m.group(2))}", masked
    )
    # _CLI_FLAG_SENSITIVE_PATTERN: 组1=flag 名+分隔, 组2=凭证值。
    masked = _CLI_FLAG_SENSITIVE_PATTERN.sub(
        lambda m: f"{m.group(1)}{_masked_with_fp(m.group(2))}", masked
    )
    # 凭证类 prefix key（JWT/sk-/ghp_/glpat-）：掩码并附指纹。
    for pattern in _SENSITIVE_CREDENTIAL_PATTERNS:
        masked = pattern.sub(lambda m, _p=pattern: _masked_with_fp(m.group(0)), masked)
    # PII（邮箱/手机/身份证）：纯掩码，不附指纹。
    for pattern in _SENSITIVE_PII_PATTERNS:
        masked = pattern.sub(_SENSITIVE_MASK, masked)
    for marker, original in replacements:
        masked = masked.replace(marker, original)
    return masked


def mask_sensitive(text: Any) -> str:
    """对任意文本做敏感信息脱敏，返回脱敏后的字符串。

    作为对外稳定接口：调用方（如 ``agent_ws_server`` 打印模型配置/环境变量）
    应统一走本函数，避免各自硬编码键名匹配（例如只命中 ``API_KEY``、漏掉
    ``OPENAI_API_KEY`` / ``VISION_API_KEY`` 等带前缀变体）造成明文泄露。
    """
    if text is None:
        return ""
    return _sanitize_log_text(str(text))


def _sanitize_log_record(record: logging.LogRecord) -> bool:
    """Replace failed diagnostics with safe summaries and release raw inputs."""
    successful = True
    try:
        record.msg = _sanitize_record_text(record.getMessage())
    except Exception:
        record.msg = "[log message omitted: redaction failed]"
        successful = False
    finally:
        record.args = ()

    try:
        if record.exc_info or record.exc_text:
            text = record.exc_text or format_log_exception(record.exc_info)
            text = _sanitize_record_text(text)
            if _record_text_exceeds_limit(text):
                text = "[exception diagnostics omitted: redacted output exceeds UTF-8 byte limit]"
            record.exc_text = text
    except Exception:
        record.exc_text = "[exception diagnostics omitted: formatting or redaction failed]"
        successful = False
    finally:
        # A handler must never retry formatting a raw exception after failure,
        # or retain its locals while a background sink is blocked.
        record.exc_info = None
    record.jiuwen_sensitive_sanitized = True
    return successful


class SensitiveDataFilter(logging.Filter):
    """Mask sensitive data in all log messages and tracebacks."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not getattr(record, "jiuwen_sensitive_sanitized", False):
            _sanitize_log_record(record)
        return True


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

    异常诊断只读取内存中的栈位置、异常链/组与备注，不查找源码行或捕获局部变量，
    避免业务线程在 handler 接收日志前触发 linecache / 文件系统 IO。

    覆盖场景：
    - ``app_agentserver.py`` 用 ``logging.getLogger("openjiuwen.harness.security")``
      等 openjiuwen 命名空间 logger；
    - clawee（yuanrong faas）拉起的 AgentServer 内 openjiuwen SDK 自有 logger；
    - httpx/openai SDK 在 DEBUG 级别打印请求头（含 Authorization）。

    复用带指纹的 ``_sanitize_log_text``，与 handler 层 ``SensitiveDataFilter``
    共存为双保险：若 record 已在源头脱敏，handler 层的 ``_is_already_masked``
    会跳过重算，不破坏指纹。幂等，重复调用安全。
    """
    global _source_record_masking_installed
    if _source_record_masking_installed:
        return

    old_factory = logging.getLogRecordFactory()

    def _sanitizing_record_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = old_factory(*args, **kwargs)
        if not _sanitize_log_record(record):
            global _source_masking_failures
            _source_masking_failures += 1
            # The record already carries fixed safe summaries. Do not retry
            # raw formatting or perform synchronous diagnostic IO here.
        # 在创建记录时算好它属于哪个日志、带上哪些关联键。Worker 的日志由后台
        # 线程写出，到那时已经取不到请求的上下文，所以不能等到写文件时再算。
        _stamp_log_categories(record)
        record.jiuwen_context = correlation_keys()
        return record

    logging.setLogRecordFactory(_sanitizing_record_factory)
    _source_record_masking_installed = True


_RECORD_BYTE_LIMIT = 64 * 1024


def _record_text_exceeds_limit(text: str) -> bool:
    return len(text) > _RECORD_BYTE_LIMIT or (
        not text.isascii() and len(text.encode("utf-8", errors="replace")) > _RECORD_BYTE_LIMIT
    )


def _sanitize_record_text(text: str) -> str:
    """Bound regex/JSON work per log record without truncating a credential.

    Oversized payloads belong in session history rather than operational logs.
    Omitting the whole payload also avoids breaking serialized JSON or exposing
    a partial credential at a truncation boundary. Public mask_sensitive keeps
    its full-text behavior.
    """
    # Short-circuit on characters to avoid encoding unbounded input.
    if _record_text_exceeds_limit(text):
        if text.lstrip().startswith(("{", "[")):
            return json.dumps({
                "log_payload_omitted": True,
                "original_characters": len(text),
                "character_limit": _RECORD_BYTE_LIMIT,  # Retain the previous summary field.
                "byte_limit": _RECORD_BYTE_LIMIT,
            }, separators=(",", ":"))
        return f"[log payload omitted: exceeds {_RECORD_BYTE_LIMIT} UTF-8 bytes]"
    return _sanitize_log_text(text)


def _reconfigure_stdio_utf8() -> None:
    """把 ``sys.stdout`` / ``sys.stderr`` 原地重配置为 UTF-8。

    Windows 控制台默认编码常为 cp1252，无法编码中文日志消息（例如扩展加载器的
    ``[ExtensionLoader] 开始搜索扩展路径``），会导致 ``logging.StreamHandler.emit``
    抛出 ``UnicodeEncodeError``；随后的 ``logging.handleError`` 想把异常栈打印到
    ``sys.stderr``，又因同一编码问题二次失败，连锁中断启动。这里在日志体系初始化前
    把标准流原地改为 UTF-8 + ``backslashreplace``，覆盖 emit / handleError / print 三个路径。
    """
    for _stream in (sys.stdout, sys.stderr):
        _reconfigure = getattr(_stream, "reconfigure", None)
        if not callable(_reconfigure):
            continue
        try:
            _reconfigure(encoding="utf-8", errors="backslashreplace")
        except (ValueError, OSError, RuntimeError):
            # 流已被使用 / 不支持重配置：忽略，保留原流，避免影响启动。
            pass


def setup_logger(log_level: Optional[str] = None) -> logging.Logger:
    """配置 ``jiuwenswarm`` 根日志：控制台，加上四个按类别分的日志文件。

    各模块应使用 ``logging.getLogger(__name__)``，按 logger 名分文件：
    - ``jiuwenswarm.channels.*`` → ``logs/channel/channel.log``
    - ``gateway``、``agent_gateway`` 及其子 logger → ``gateway.log``
    - 权限相关的日志 → ``logs/server/permissions.log``，同时写进 ``agent_server.log``
    - 其余 ``jiuwenswarm`` 及其子 logger → ``logs/server/agent_server.log``

    这四个文件的 handler 由 agentcore 的 LogManager 创建，写入 ``数据目录/logs/`` 下各自的
    目录；每个日志从空文件开始写，行格式和轮转规则与其他主要日志相同。
    ``gateway.log`` 可以通过环境变量 ``AGENTOS_GATEWAY_LOG_DIR`` 指定独立目录。

    级别由 ``config.yaml`` 的 ``logging`` 段控制；环境变量 ``LOG_LEVEL`` 仅覆盖**控制台**级别
    （``log_level`` 参数为 ``None`` 时）。若传入 ``log_level``（如单测），则控制台与各文件级别均为该值。
    """
    install_runtime_log_filter()
    # 必须在创建 StreamHandler 之前完成：cp1252 → UTF-8，否则中文日志会触发 UnicodeEncodeError。
    _reconfigure_stdio_utf8()
    levels = _resolve_logging_levels(log_level)

    root = logging.getLogger("jiuwenswarm")
    root.setLevel(levels.logger)
    from jiuwenswarm.common.eval_mode import is_eval_mode

    if is_eval_mode():
        # Keep errors, warnings, lifecycle telemetry and dedicated audit loggers.
        for name in (
            "jiuwenswarm.server.front.connection", "jiuwenswarm.server.front.protocol",
            "jiuwenswarm.server.runtime.agent_adapter.interface",
            "jiuwenswarm.server.runtime.agent_adapter.interface_deep",
            "jiuwenswarm.server.runtime.agent_adapter.interface_code",
        ):
            logging.getLogger(name).setLevel(max(logging.WARNING, levels.logger))
    root.propagate = False
    _detach_jiuwen_file_handlers()
    for handler in root.handlers[:]:
        handler.close()
        root.removeHandler(handler)
    from jiuwenswarm.common.background_logging import unwrap_log_handlers, wrap_log_handlers

    # 上一次设置留下的 permissions handler 也去掉，否则权限相关的日志会写多遍。
    previous = _jiuwen_log_handlers.get("permissions")
    if previous is not None:
        unwrap_log_handlers(logging.getLogger(_OPENJIUWEN_COMMON_RELAY), (previous,))
        unwrap_log_handlers(logging.getLogger("common"), (previous,))

    # gateway 已拆为独立包 agent_gateway，其模块 logger（``agent_gateway.*``）
    # 不在 ``jiuwenswarm`` 命名空间之下——std logging 无 reparent 机制，显式挂回
    # ``jiuwenswarm`` 树，保持 gateway.log / 控制台路由不变（否则日志全部丢失）。
    for gateway_logger_name in ("gateway", "agent_gateway"):
        gateway_logger = logging.getLogger(gateway_logger_name)
        gateway_logger.setLevel(logging.NOTSET)
        gateway_logger.propagate = True
        gateway_logger.parent = root

    # openjiuwen 的权限日志同样不在 ``jiuwenswarm`` 名下，挂到它名下才能写进 permissions.log。
    security_logger = logging.getLogger("openjiuwen.harness.security")
    security_logger.propagate = True
    security_logger.parent = root

    stream_handler = logging.StreamHandler()
    stream_handler.setLevel(levels.console)
    stream_handler.setFormatter(logging.Formatter(_CONSOLE_LOG_FORMAT, datefmt=_LOG_DATE_FORMAT))
    stream_handler.addFilter(SensitiveDataFilter())
    root.addHandler(stream_handler)

    # 源头脱敏：覆盖 jiuwenswarm 命名空间之外的第三方 logger（openjiuwen/openai/
    # httpx 等），在 LogRecord 创建时统一脱敏，保证任何来源的 api_key 都不明文落盘。
    install_source_record_masking()

    global _jiuwen_log_level_workspace
    _jiuwen_log_level_workspace = _paths.get_user_workspace_dir()
    _jiuwen_log_levels.update(
        gateway=levels.gateway,
        channel=levels.channel,
        agent_server=levels.agent_server,
        permissions=levels.permissions,
    )
    # 四个日志文件的 handler 由 agentcore 的 LogManager 创建，导入本模块时不能加载 agentcore。
    # 所以 logger 上每个日志放一个自己的 handler，进程写出第一条日志时才建写文件的那个；
    # 之后 agentcore 每被配置一次，写文件的 handler 换成新的，logger 上的 handler 不动。
    global _jiuwen_log_files_bound
    _jiuwen_log_files_bound = False
    _jiuwen_log_handlers.clear()
    for category in _JIUWEN_LOG_SINKS:
        handler = _JiuwenLogFileHandler(category)
        _jiuwen_log_handlers[category] = handler
        root.addHandler(handler)
    # openjiuwen 的权限检查结果打在名为 common 的 logger 上，不在 jiuwenswarm 名下。permissions 的 handler
    # 挂在中转 logger 上，再把 common 挂到它下面；这样 openjiuwen 清空 common 上的 handler 时不受影响。
    relay = logging.getLogger(_OPENJIUWEN_COMMON_RELAY)
    relay.addHandler(_jiuwen_log_handlers["permissions"])
    logging.getLogger("common").parent = relay

    # Worker 里日志文件由后台线程写。
    wrap_log_handlers(root)
    wrap_log_handlers(relay)
    return root


def _apply_jiuwen_log_levels(level_by_category: dict[str, int]) -> None:
    """Set the level of each jiuwenswarm log on its handler, its file handler and in openjiuwen's LogManager."""
    global _jiuwen_log_level_workspace
    _jiuwen_log_level_workspace = _paths.get_user_workspace_dir()
    for category, level in level_by_category.items():
        _jiuwen_log_levels[category] = level
        handler = _jiuwen_log_handlers.get(category)
        if handler is not None:
            handler.setLevel(level)
        file_handler = _jiuwen_file_handlers.get(category)
        if file_handler is not None:
            file_handler.setLevel(level)
        sink_logger = _jiuwen_sink_loggers.get(category)
        if sink_logger is not None:
            sink_logger.set_level(level)
    _set_openjiuwen_file_settings_of_existing_loggers()


def update_log_levels(
    log_level: Optional[str] = None,
    *,
    console_level: Optional[str] = None,
    gateway: Optional[str] = None,
    channel: Optional[str] = None,
    agent_server: Optional[str] = None,
    full: Optional[str] = None,
) -> logging.Logger:
    """运行时动态更新 ``jiuwenswarm`` 根日志及各 handler 的级别，无需重建 handler。"""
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
    if not levels.permissions_own:
        # permissions.log follows the agent_server level unless configured separately.
        levels = replace(levels, permissions=levels.agent_server)

    root = logging.getLogger("jiuwenswarm")
    root.setLevel(levels.logger)

    _apply_jiuwen_log_levels({
        "gateway": levels.gateway,
        "channel": levels.channel,
        "agent_server": levels.agent_server,
        "permissions": levels.permissions,
    })

    from jiuwenswarm.common.background_logging import _QueuedHandler

    def update_console_level(handler: logging.Handler) -> None:
        # The Worker wraps the console handler in its background queue, so look inside.
        if isinstance(handler, _QueuedHandler):
            for sink in handler.handlers:
                update_console_level(sink)
            # 后台写队列按它包着的 handler 中最低的级别放行记录。
            handler.setLevel(min(sink.level for sink in handler.handlers))
        elif not isinstance(handler, logging.FileHandler) and isinstance(handler, logging.StreamHandler):
            handler.setLevel(levels.console)

    for handler in root.handlers:
        update_console_level(handler)
    return root


def _logging_level_value(value: Any, key: str) -> Any:
    """The level a logging setting holds. When gateway or channel is written as its directory
    section, the level is inside that section, under the same key."""
    if isinstance(value, dict):
        return value.get(key)
    return value


def _logging_config_row_to_dict(obj: dict[str, Any] | Any) -> dict[str, Any]:
    if isinstance(obj, dict):
        return {
            key: _logging_level_value(obj.get(key, "INFO" if key == "level" else None), key)
            for key in LOGGING_LEVEL_FIELDS
        }
    return {
        key: getattr(obj, key, "INFO" if key == "level" else None)
        for key in LOGGING_LEVEL_FIELDS
    }


def apply_logging_config_payload(payload: dict[str, Any] | None) -> None:
    """将 DB 行 / WS payload 转为 :func:`update_log_levels` 调用。"""
    if not payload or payload.get(LOG_CONFIG_OP_FIELD) == LOG_CONFIG_OP_DELETE:
        update_log_levels()
        return

    kwargs: dict[str, Any] = {}
    for key in LOGGING_LEVEL_FIELDS:
        if payload.get(key) is None:
            continue
        # ``level`` 对应 ``update_log_levels`` 的 ``log_level`` 形参。
        kwargs["log_level" if key == "level" else key] = str(payload[key])
    update_log_levels(**kwargs)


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



# 多租户路径实现在 enterprise.tenant.tenant_paths；此处再导出以兼容既有调用方。
from jiuwenswarm.enterprise.tenant.tenant_paths import (  # noqa: E402
    build_tenant_key,
    get_agent_root_relative_dir,
    get_agent_sessions_relative_dir,
    get_agent_workspace_relative_dir,
    get_multi_tenant_user_workspace_dir,
    normalize_tenant_key_part,
    seed_tenant_agent_workspace,
)


def _normalize_zip_perms_enabled() -> bool:
    """Whether zipfile permission normalization is enabled.

    Controlled by ``JIUWENSWARM_NORMALIZE_ZIP_PERMS`` env var.
    Default is off (empty/0/false/no/off). Set to 1/true/yes/on to enable.
    """
    return os.environ.get(
        "JIUWENSWARM_NORMALIZE_ZIP_PERMS", ""
    ).strip().lower() in ("1", "true", "yes", "on")


def normalize_extracted_perms(root: str, members=None) -> int:
    """Normalize restrictive permissions after zipfile extraction.

    Fixes files with mode 0600 to 0644 and directories with mode 0700 to 0755.
    No-op when ``JIUWENSWARM_NORMALIZE_ZIP_PERMS`` is not set (default off).

    Args:
        root: Directory the archive was extracted into.
        members: Archive member names that were just extracted. When given,
            only those extracted paths (and their parent directories) are
            inspected, so pre-existing private files elsewhere under ``root``
            are never touched. ``None`` keeps the legacy whole-tree scan.

    Returns:
        Number of items fixed (0 if disabled or nothing to fix).
    """
    if not _normalize_zip_perms_enabled():
        return 0
    import stat as _stat
    root_abs = os.path.abspath(root)
    if members is not None:
        # Rebuild the exact on-disk paths zipfile wrote for these members
        # (it strips drive/leading separators and drops "."/".." components),
        # then keep only the ones that stayed inside root.
        candidates = set()
        for name in members:
            # 镜像 CPython zipfile._extract_member 的路径规整：'/' 转 os.sep
            # （POSIX 不把 '\' 当分隔符——反斜杠保留在文件名内）、去盘符、
            # 丢弃 "."/".." 段，保证候选路径与实际落盘一致。
            arcname = str(name).replace("/", os.sep)
            if os.path.altsep:
                arcname = arcname.replace(os.path.altsep, os.sep)
            arcname = os.path.splitdrive(arcname)[1]
            parts = [p for p in arcname.split(os.sep) if p and p not in (".", "..")]
            if not parts:
                continue
            path = root_abs
            for part in parts:
                path = os.path.join(path, part)
                candidates.add(path)
        candidates = {
            p for p in candidates
            if os.path.abspath(p).startswith(root_abs + os.sep)
        }
    else:
        candidates = None
    fixed = 0
    if candidates is not None:
        for path in candidates:
            try:
                mode = _stat.S_IMODE(os.stat(path).st_mode)
            except OSError:
                continue
            if os.path.isdir(path) and mode == 0o700:
                target_mode = 0o755
            elif not os.path.isdir(path) and mode == 0o600:
                target_mode = 0o644
            else:
                continue
            try:
                os.chmod(path, target_mode)
                fixed += 1
            except OSError:
                continue
        return fixed
    for dirpath, dirnames, filenames in os.walk(root_abs):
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
    Normalization is scoped to the members of this archive only, so unrelated
    pre-existing files under ``target`` keep their permissions.
    Adopted at platform zip-extraction sites covered by this fix
    (auto_harness service); other ``extractall`` sites may adopt it
    incrementally as needed.

    Args:
        zf: A ``zipfile.ZipFile`` instance (already opened).
        target: Extraction target path (str or Path).

    Returns:
        Number of permission fixes applied (0 if disabled).
    """
    zf.extractall(target)
    try:
        members = zf.namelist()
    except Exception:
        members = None
    return normalize_extracted_perms(str(target), members=members)


# Setup reports restore failures itself. Application logs may live behind
# a Windows junction that the installer process is not permitted to traverse —
# so the installer's restore helper never runs setup_logger (0.2.11 semantics).
# Uninstaller helper steps (external-CLI reset / Office add-in removal) must
# not migrate, but still initialize logging so their cleanup failures stay
# diagnosable (lastResort-only logging is invisible in frozen exes).
if is_windows_uninstall_helper():
    setup_logger()
elif not is_windows_installer_restore():
    # Migrate the legacy layout before logging creates any new directories.
    #
    # 启动器/桌面/app-supervisor（先行的迁移方）会为子进程设置
    # JIUWENSWARM_RUNTIME_WORKSPACE_READY=1；子进程不得重复迁移——并发
    # 重跑会撞上兄弟/父进程自身持有的日志等文件句柄（Windows WinError 32）。
    # 迁移失败由 _paths.migrate_profile_data_root_layout 内部记录 CRITICAL 日志并
    # 抛出 WorkspaceMigrationError：本次导入失败，入口进程以非零退出终止
    # （数据零丢失：迁移不成功绝不带病启动）。
    if os.environ.get("JIUWENSWARM_RUNTIME_WORKSPACE_READY") != "1":
        _paths.migrate_profile_data_root_layout()
    setup_logger()

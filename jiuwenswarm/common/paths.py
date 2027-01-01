# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""

JiuWenSwarm 路径管理。

数据根 ``JIUWENSWARM_DATA_DIR``（默认 ``~/.jiuwenswarm``）按数据所有权分层：
用户业务数据收敛到 ``profile/``（统一用户数据目录，跨 agent server 共享），
程序系统数据保持数据根原位（不共享、不迁移、不建链接）。

背景：企业版 agent server 作为资源池弹性伸缩，不与用户/agent 强绑定，不同
agent server 可能服务同一 agent 实例。原布局里业务数据与系统数据混居数据根：
config/ 内部"业务配置不该共享、会话运行态必须共享"的冲突无解；run/、runtime/
等锁与缓存目录多 Pod 共享实测异常；每新增一类数据都要重新评估共享与挂载。

划分依据是数据所有权，与部署形态无关：用户业务数据进 profile（企业版挂共享卷
PVC/NFS，跨 Pod 存活），系统数据留在数据根原位（企业版不挂私有卷：数据根
本身为 Pod 本地存储，仅 profile/ 经共享卷挂载，系统态随 Pod 生命周期）；
个人版两者均为普通子目录，代码路径一致、无开关。

数据根完整布局（真实目录/文件，迁移后的规范形态）：

    ├── profile/                        【通用】 统一用户数据目录：用户直接产生、需要留存
    │   ├── agent/                      【个人版专属】 agent 根：会话、检查点、任务、团队库
    │   │   ├── sessions/                        会话轨迹（含 sessions_archived/ 归档）
    │   │   ├── home/                            定时与心跳任务（懒创建）
    │   │   ├── lifecycle/              生命周期状态（operations/ owners/ resources/）
    │   │   ├── teams/                           团队控制库
    │   │   ├── session_messages.sqlite3         会话消息库
    │   │   ├── voice-agent-tasks.sqlite         语音 agent 任务库
    │   │   ├── organization-owner-inbox.sqlite3 组织所有者收件箱
    │   │   ├── .checkpoint/                     会话映射检查点
    │   │   └── workspace/                       DeepAgent 工作空间（企业版名 jiuwenclaw_workspace）
    │   │       ├── AGENT.md                    人设
    │   │       ├── SOUL.md                     灵魂
    │   │       ├── IDENTITY.md                 身份
    │   │       ├── USER.md                     用户
    │   │       ├── skills/                     技能库（skills_state.json）
    │   │       ├── memory/                     长期记忆
    │   │       ├── projects/                   项目工作区
    │   │       ├── todo/                       待办
    │   │       ├── messages/                   消息
    │   │       ├── agents/                     子代理
    │   │       ├── symphony/                   symphony 运行时状态（graph/、runtime/ 等）
    │   │       ├── extensions/                 rail 扩展（rail_manager 按 manifest 加载的运行面扩展）
    │   │       ├── interactions/               待交互上下文
    │   │       ├── mcp/                        MCP：credentials/ + mcp_builtins/
    │   │       ├── recommendation.db           推荐库（话题记录 + 同意状态）
    │   │       └── plugins/                    agent_templates/ 与 plugin_packages/
    │   │           └── {built_in,local}/   内置/本地两个来源桶
    │   ├── .agent_teams/               【个人版专属】 团队名册/任务/工作区
    │   ├── .agent_history/             【个人版专属】 工具历史
    │   ├── runtime_state/              【通用】每会话运行态快照（<sid>.yaml）+ 【个人版专属】 Electron 壳心跳
    │   ├── profile_{tk}/               【企业版专属】 企业版租户工作空间（租户隔离，内含各自的：）
    │   │   ├── agent/                          agent 根（结构与个人版 profile/agent/ 相同）
    │   │   ├── .agent_teams/                   该租户的团队名册/任务/工作区
    │   │   ├── .agent_history/                 该租户的工具历史
    │   │   └── runtime_state/                  该租户的会话运行态快照
    │   ├── application_plugins/        【通用】 运维部署的插件（运维资产，全租户共享，无需隔离）
    │   ├── app_market/                 【通用】 应用市场状态：apps/ 应用清单（manifest.json）、instances/
    │   │                                       应用实例、install_ops/ 安装事务、run_consents.json 运行同意
    │   ├── apps/                       【通用】 市场安装的应用工作区本体（hub 安装/本地发布的源码树，
    │   │                                       与 app_market/ 清单成对迁移成对留存）
    │   ├── .personal_context/          【通用】 个人上下文运行态（personal_context.yaml 配置 +
    │   │                                       workspace/ 采集的上下文图与来源元数据）
    │   ├── agents/                     【通用】 子代理会话种子
    │   ├── designer/                   【通用】 designer 图存储
    │   ├── sub_agents/                 【通用】 子代理状态
    │   ├── teams/                      【通用】 团队控制库
    │   ├── rsi/                        【通用】 RSI 优化工件
    │   ├── tasks/                      【通用】 任务
    │   ├── jiuwenmate/                 【通用】 JiuwenMate 服务数据（agents.sqlite3、agent_mail/、workspaces/ 等）
    │
    │   ── 以下为系统态：保持数据根原位（与 profile/ 同级）、不共享、不迁移 ──
    ├── .trace/                         【通用】 观测轨迹库（每会话 SQLite）
    ├── run/                            【通用】 运行期 IPC 与暂存（系统态，Pod 本地）：supervisor IPC socket 与锁、
    │   extension-cli-<domain>-<port>.json（扩展 CLI 注册）、runtime-attached（attached 模式 socket）
    ├── config/                         【通用】 业务配置
    │   ├── config.yaml                     AgentServer 配置
    │   └── config-gateway.yaml             Gateway 专属配置（gateway 子进程读取，与
    │                                       AgentServer config.yaml 同目录不同名）
    ├── logs/                           【通用】 系统日志区（企业版经 stdout 采集留存），一个服务一个目录
    │   ├── launcher/                           启动器：service_exits / jiuwen / recovery
    │   ├── gateway/                            网关进程：gateway / runtime / jiuwen / context_usage / faulthandler-gateway，
    │   │                                                  以及网关包自带 handler 的 agent_gateway/
    │   ├── server/                             AgentServer：agent_server（含 OpenJiuwen 通用日志）、
    │   │                                                  runtime / permissions / faulthandler-agentserver
    │   ├── worker/                             Worker：openjiuwen 全家族（jiuwen / llm / session / runner / server /
    │   │                                                  team / sys_operation / tool / memory / context_engine /
    │   │                                                  harness_providers）、runtime、jiuwen_memory、stderr 和故障诊断
    │   ├── channel/                            网页端、命令行、桌面端：channel，以及 web/ 与 desktop/
    │   ├── video/                              全双工扩展与语音诊断的 jsonl
    │   └── async_dump/                         各服务共用的现场快照（文件名带服务名）
    ├── runtime/                        【通用】 本机安装的运行时资产（含安装锁）
    │   ├── custom-agents/                      自定义 agent runtime（wheel + site-packages/）
    │   ├── npm/                                npm CLI（preserved/、installed/）
    │   ├── external-cli/                       外部 CLI 依赖（<cli>/site-packages/）
    │   ├── playwright-mcp/                     bundled Playwright MCP runtime（<version>/<hash>/，含 .extract.lock）
    │   └── upgrade-config/                     升级待办
    ├── extension/                      【通用】 extension_v2 插件子系统状态（数据根原位，不共享不迁移；
    │   │                                       与 agent workspace 的 extensions/ 复数目录无关）
    │   │                                       （common/extension_config.py 默认相对路径基于数据根解析，
    │   │                                       extensions 配置段与 EXTENSION_*_DIR 环境变量可覆盖）
    │   ├── store/                              插件包仓库（下载暂存）
    │   ├── state/                              插件运行状态
    │   ├── extension_install_report.yaml       跨进程安装报告（附 .lock 与 .locks/ 锁目录）
    │   ├── system_plugin_install_state.json    插件安装状态机（marketplace 扩展安装记录）
    │   └── system_plugin_recovery.json         系统插件恢复台账（附 .lock，独立恢复进程读；
    │                                           报告与台账为带锁的进程间协调文件，须落机器本地）
    ├── builtin_extension_pkgs/         Application-managed system plugins
    ├── extension_pkgs/                 【通用】 已安装插件包本体（extensions.install_dir 配置；
    │                                           随数据根按 Pod 生命周期留存）
    ├── tokenizers/                     【通用】 tokenizer 下载缓存
    ├── auth/                           【通用】 登录态凭据副本（机器域）
    ├── permission_audit/               【通用】 自动权限审批审计流水
    ├── .updates/                       【通用】 升级子系统暂存与状态（安装器下载、升级编排；系统态不迁移不共享）
    │   ├── *.exe/*.dmg/*.part              安装器成品与分片（updater / electron macos_update 下载并定期清理）
    │   ├── .restart_pending.json           gateway 升级重启标记（upgrade_executor.restart_pending_path）
    │   ├── web_process.json                web 前端进程登记 pid+argv（app_web 写、upgrade_executor 升级重启时读）
    │   └── shutdown-*.result               升级关闭回执（desktop_app / electron createShutdownReceipt，pending/ok/failed）
    ├── .browser/                       【通用】 maas skill 专用浏览器状态（机器态：不迁移不共享，新老版本同路径读写）
    │   ├── user-data/                      专用 Chromium user-data-dir（与用户日常浏览器隔离，CDP 调试用，含 SingletonLock 清理）
    │   └── profiles.json                   浏览器 profile 选择与 CDP 配置（历史运行时写入，现仅兼容读取）
    ├── instances.yaml                  【通用】 多实例注册表（仅本机启动流程消费，不可共享）
    └── *.lock/*.txt 等                  【通用】 散落系统态文件：.gateway.lock、last_file_picker_dir.txt

归类规则（按数据所有权，版别无关）：
   - 业务 = 用户直接产生、需要留存 → profile（新增路径一律经 ``get_profile_data_dir()``
     或 workspace 根 ``get_workspace_root_dir()`` 派生）；
   - 系统 = 程序自身维护的数据 → 保持数据根原位，不新增分层；

升级兼容（migrate_profile_data_root_layout，幂等）：
   - 版本初始化时，老目录结构存在（且非链接）→ 剪切迁移到 profile 新结构；
   - 迁移后创建老路径 → 新目录的兼容链接（仅目录；Windows 用 Junction，
     POSIX 用符号链接）：个人版安装新版本运行一段时间后再回滚老版本时，
     新数据都已落在 profile 下，老版本沿老路径经链接继续读写同一份数据；
     回滚期间老版本写入的数据同样经链接汇入 profile 新目录，之后再升级
     回新版本时无缝衔接——降级/升级双向均不丢不断；
   - Windows 选 Junction 而非符号链接：创建不经 SeCreateSymbolicLinkPrivilege
     （标准用户零提权即可建链，无 UAC 弹窗），也不受 Win11 24H2+ 对
     "不受信任挂载点"（非提升令牌创建的符号链接）防护的拦截；Junction
     只支持目录，散落 sqlite/json 状态文件不再出链——其真实落点均在
     agent 树内，随 agent 整树迁移、回滚经 agent 链读写同一份文件，
     无分叉；同名异内容残留归并以 ``.migrated`` 备份隔离、不自动合并
     （正本保护）；
   - 兼容链"目标存在才建链"（无数据不建链）；建链失败按数据零丢失原则
     报错中止，不静默降级；
   - 个人版迭代两个正式版本后删除链接创建逻辑。

兼容链接目录树（老版本回滚后沿这些路径访问 profile 新数据；仅目录出链，
config/runtime_state 由 ensure_config_runtime_state_compat_link 单独
建链，其余经 _LEGACY_COMPAT_LINKS 清单）：
    .jiuwenswarm/
    ├── config/
    │   └── runtime_state -> ../profile/runtime_state
    ├── workspace -> profile
    ├── agent -> profile/agent
    ├── application_plugins -> profile/application_plugins
    ├── .agent_teams -> profile/.agent_teams
    ├── .agent_history -> profile/.agent_history
    ├── rsi -> profile/rsi
    ├── agents -> profile/agents
    ├── designer -> profile/designer
    ├── sub_agents -> profile/sub_agents
    ├── teams -> profile/teams
    ├── apps -> profile/apps
    ├── app_market -> profile/app_market
    ├── tasks -> profile/tasks
    ├── jiuwenmate -> profile/jiuwenmate
    └── .personal_context -> profile/.personal_context

旧版本为日志建的兼容链接（profile/agent/.logs、profile/agent/process_cli_logs、
logs/logs）不再保留：启动时只删除链接本身，链接指向的旧文件留在原来的位置。
"""


from __future__ import annotations

import ctypes
import hashlib
import logging
import ntpath
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from ctypes import wintypes
from pathlib import Path
from typing import Any, Literal, TypeVar

import portalocker

from jiuwenswarm.common.filesystem_paths import extended_path

if sys.platform == "win32":
    # Junction 创建（免 SeCreateSymbolicLinkPrivilege，标准用户零提权）
    import _winapi

logger = logging.getLogger(__name__)

_T = TypeVar("_T")


# --- 目录名常量 ---
# 统一用户数据目录与工作空间命名（布局契约与迁移规则见模块 docstring）
_PROFILE_DIR_NAME = "profile"

# Relative to the data root before profile migration and the profile root afterwards.
PERSONAL_SKILLS_RELATIVE_PATH = Path("agent", "workspace", "skills")

# 企业版租户工作空间目录名：profile/{profile_{tk}}（tk = 租户键）
_ENTERPRISE_TENANT_DIR_PREFIX = "profile_"

# 个人上下文目录名（PersonalContext 运行态 home，挂 profile/ 下）
_PERSONAL_CONTEXT_DIR_NAME = ".personal_context"


# --- 用户主目录与数据根 ---
_user_home: Path | None = None

_workspace_base_dir: Path | None = None


def get_user_home() -> Path:
    """
    获取当前用户主目录。

    优先级：
    1. 缓存值（已通过 set_user_home 或先前调用设置）
    2. JIUWENSWARM_HOME 环境变量
    3. 系统默认 Path.home()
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
    """
    设置自定义用户主目录。

    调用后所有路径 getter 将基于新的主目录返回路径。

    Args:
        path: 新的用户主目录路径。
        initialized: 为 True 时跳过缓存重置（路径已在别处初始化时使用）。
    """

    global _user_home, _initialized, _config_dir, _workspace_dir, _root_dir
    global _workspace_base_dir
    _user_home = Path(path)
    if initialized:
        return
    _initialized = False
    _config_dir = None
    _workspace_dir = None
    _root_dir = None
    # _workspace_base_dir 缓存 ``<home>/.jiuwenswarm``，在首次路径查询时填充——
    # 该查询发生在导入期（经 setup_logger()，用的是真实 home）。若保留缓存值，
    # get_user_workspace_dir() 会直接返回缓存而不再询问 get_user_home()：
    # 重定向 home 的测试仍会解析到开发者自己的工作区，强制初始化还会
    # 删除真实的 ~/.jiuwenswarm/config 子目录。
    _workspace_base_dir = None
    _forget_log_dirs()


def get_user_workspace_dir() -> Path:
    """
    获取用户工作区目录路径（``~/.jiuwenswarm`` 或自定义路径）。

    优先级：
    1. 缓存值（已通过 set_user_workspace_dir 或先前调用设置）
    2. JIUWENSWARM_DATA_DIR 环境变量（多实例隔离）
    3. get_user_home() / ".jiuwenswarm"（默认实例）
    """

    global _workspace_base_dir
    if _workspace_base_dir is not None:
        return _workspace_base_dir
    env_workspace = os.getenv("JIUWENSWARM_DATA_DIR")
    if env_workspace:
        _workspace_base_dir = Path(env_workspace)
        return _workspace_base_dir

    _workspace_base_dir = get_user_home() / ".jiuwenswarm"
    return _workspace_base_dir


def reset_path_caches() -> None:
    """清除已解析的路径缓存，下次查询按当前 home/数据根重新解析。

    prepare_workspace 新建工作区（config/ 首次落位）后调用，使后续
    get_config_dir() / get_workspace_dir() 等看到新工作区，而不是命中
    解析失败时缓存下的空值。
    """
    global _initialized, _config_dir, _workspace_dir, _root_dir
    _initialized = False
    _config_dir = None
    _workspace_dir = None
    _root_dir = None
    _forget_log_dirs()


# --- 包资源定位 ---
def _find_source_root() -> Path:
    """
    源码形态下定位仓库根（其下包含 jiuwenswarm/ 包）。
    """
    current = Path(__file__).resolve().parent.parent
    jw_pkg = current / "jiuwenswarm"
    if (jw_pkg / "resources" / "agent").exists():
        return current
    parent = current.parent
    jw_pkg2 = parent / "jiuwenswarm"
    if (jw_pkg2 / "resources" / "agent").exists():
        return parent
    return current


def find_package_root() -> Path | None:
    """
    尽力探测 jiuwenswarm 包根。

    包安装形态（whl）下 __file__ 位于 site-packages/jiuwenswarm/common/paths.py，
    parent.parent 即 site-packages/jiuwenswarm/。
    源码/可编辑安装形态下 __file__ 位于 <project>/jiuwenswarm/common/paths.py，
    parent.parent 即 <project>/jiuwenswarm/。
    """

    current = Path(__file__).resolve().parent.parent
    jw_pkg = current / "jiuwenswarm"
    if (jw_pkg / "resources").exists():
        return current
    return current


def find_config_template_path() -> Path:
    """
    定位包内自带的 ``config.yaml`` 模板。
    """
    package_root = find_package_root()
    if not package_root:
        raise RuntimeError("package root not found")

    candidates = [
        package_root / "resources" / "config.yaml",
        package_root / "config" / "config.yaml",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise RuntimeError(
        "config.yaml template not found; tried: "
        + ", ".join(str(p) for p in candidates)
    )


# --- config 解析与环境 ---
_config_dir: Path | None = None

_workspace_dir: Path | None = None

_root_dir: Path | None = None

_initialized: bool = False


def _resolve_paths() -> None:
    """
    解析并缓存全部路径。
    """
    global _initialized, _config_dir, _workspace_dir, _root_dir

    if _initialized:
        return

    workspace_dir = get_user_workspace_dir()

    # 优先使用已初始化的用户工作区 (~/.jiuwenswarm)，
    # 保证源码运行与安装包运行后的读写路径完全一致。
    # 业务 config 属系统态，保持数据根原位；DeepAgent workspace 属业务态，
    # 落 profile/agent/workspace（见 get_agent_workspace_dir）。
    user_config_dir = workspace_dir / "config"
    user_workspace_dir = get_agent_workspace_dir()
    if user_config_dir.exists():
        _root_dir = workspace_dir
        _config_dir = user_config_dir
        _workspace_dir = user_workspace_dir
    else:
        # 尚未初始化 ~/.jiuwenswarm：从包内 resources 直读配置，工作区指向包内 agent/workspace
        package_root = find_package_root()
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
    """
    获取配置目录路径。
    """
    _resolve_paths()
    return _config_dir


def get_root_dir() -> Path:
    """
    获取根目录路径。
    """
    _resolve_paths()
    return _root_dir


def get_workspace_dir() -> Path:
    """
    获取工作区目录路径。
    """
    _resolve_paths()
    return _workspace_dir


def get_config_file() -> Path:
    """
    获取 config.yaml 文件路径。
    """
    return get_config_dir() / "config.yaml"


def get_env_file() -> Path:
    """
    获取 ``.env`` 文件路径（config 目录下）。
    """
    return get_config_dir() / ".env"


def get_gateway_config_dir(
    workspace_dir: Path | None = None, *, env: Mapping[str, str] | None = None,
) -> Path:
    """
    获取 Gateway 专属配置目录（与 AgentServer 同目录：``config/``）。

    - 默认 ``<数据根>/config``；
    - 环境变量 ``JIUWENSWARM_GATEWAY_CONFIG_DIR`` 覆盖（相对路径按 base 解析）；
    - 由 prepare_workspace 安装 gateway 模板、app.py 注入 env 供 gateway 子进程读取。
    """
    base = Path(workspace_dir) if workspace_dir is not None else get_user_workspace_dir()
    source = os.environ if env is None else env
    override = source.get("JIUWENSWARM_GATEWAY_CONFIG_DIR", "").strip()
    if override:
        path = Path(override).expanduser()
        if not path.is_absolute():
            path = base / "config" / path
        return path
    return base / "config"


def get_gateway_config_file(
    workspace_dir: Path | None = None, *, env: Mapping[str, str] | None = None,
) -> Path:
    """
    获取 Gateway 专属配置文件（``config/config-gateway.yaml``，系统态）。
    """
    return get_gateway_config_dir(workspace_dir, env=env) / "config-gateway.yaml"


def get_gateway_config_template() -> Path:
    """
    获取 agent-gateway 包内置的 Gateway 配置模板。
    """
    try:
        import agent_gateway
    except ImportError as exc:
        raise RuntimeError(
            "agent-gateway is not installed; cannot initialize the Gateway config"
        ) from exc
    template = Path(agent_gateway.__file__).resolve().parent / "resources" / "config.yaml"
    if not template.is_file():
        raise RuntimeError(f"agent-gateway config template not found: {template}")
    return template


# --- profile 与租户工作空间 ---
def get_profile_data_dir() -> Path:
    """
    获取统一用户数据目录（profile）：用户直接产生、需要留存、跨 agent
    server 共享的数据一律经此派生；
    - 企业版挂共享卷（PVC/NFS，跨 Pod 存活）
    - 个人版为普通子目录。
    """

    return get_user_workspace_dir() / _PROFILE_DIR_NAME


def iter_enterprise_tenant_profile_dirs() -> list[tuple[str, Path]]:
    """
    枚举已存在的企业版租户 profile 目录，返回 ``(tenant_key, 目录 Path)``。

    仅统计真实目录：跳过仅前缀同名的目录项、符号链接与非目录项，
    供启动期按租户遍历派生数据使用。
    """
    prefix = _ENTERPRISE_TENANT_DIR_PREFIX
    tenants: list[tuple[str, Path]] = []
    for directory in get_profile_data_dir().glob(f"{prefix}*"):
        key = directory.name[len(prefix):]
        if not key or directory.is_symlink() or not directory.is_dir():
            continue
        tenants.append((key, directory))
    return tenants


def get_application_plugins_dir() -> Path:
    """
    获取运维部署的应用插件目录（profile 下 ``application_plugins/``）。

    部署期由运维放入插件包、运行期经扩展加载器只读消费：部署期资产而非
    用户数据，全租户共享、不按租户隔离；企业版随 profile 共享卷跨 Pod
    存活（组件内各副本共享同一目录）。
    """

    return get_profile_data_dir() / "application_plugins"


def get_app_market_dir() -> Path:
    """
    获取应用市场状态目录（profile 下 ``app_market/``）。

    应用清单（apps/）、实例（instances/）、安装事务（install_ops/）与运行
    同意（run_consents.json）：用户经应用市场安装/发布应用的业务状态，随
    profile 共享卷跨 Pod 存活（组件内各副本共享同一目录）；写入一律
    tmp + os.replace 原子替换，无跨进程文件锁。
    """
    return get_profile_data_dir() / "app_market"


def get_market_apps_dir() -> Path:
    """
    获取市场安装的应用工作区根（profile 下 ``apps/``）。

    hub 安装与本地发布应用的源码树本体，与 :func:`get_app_market_dir` 的
    清单成对迁移、成对留存；环境变量 ``APP_MARKET_INSTALL_ROOT`` 与安装
    请求显式路径可覆盖默认落位。
    """
    return get_profile_data_dir() / "apps"


def get_personal_context_dir() -> Path:
    """
    获取个人上下文目录：``<profile>/.personal_context``。
    - PersonalContext 运行态 home，属用户业务数据，企业版随共享卷跨 Pod 存活；
    - AgentServer内唯一 Host 固定 home，不随租户隔离。
    """

    return get_profile_data_dir() / _PERSONAL_CONTEXT_DIR_NAME


def get_user_agents_dir() -> Path:
    """
    散落业务项 agents/（子代理会话种子；工作空间根级，租户隔离）。
    """
    return get_workspace_root_dir() / "agents"


def get_designer_dir() -> Path:
    """
    designer 图存储（工作空间根级 designer/：graphs/、runs/ 等）。
    """
    return get_agent_root_dir() / "designer"


def get_extensions_dir() -> Path:
    """
    Agent 扩展目录（agent workspace 下 ``extensions/``）。
    """
    return get_agent_workspace_dir() / "extensions"


def get_extension_data_dir() -> Path:
    """
    extension_v2 插件子系统状态根（数据根 ``extension/``）。

    安装报告与恢复台账是带锁的进程间协调文件，须落机器本地；插件包仓库与
    运行状态同根存放。 ``extensions.*`` 配置段与 ``EXTENSION_*_DIR`` 环境变量
    可覆盖默认落位，解析逻辑见 ``common/extension_config.py``。
    """
    return get_user_workspace_dir() / "extension"


def get_builtin_extension_pkgs_dir() -> Path:
    """Return the local, application-managed plugin directory."""
    return get_user_workspace_dir() / "builtin_extension_pkgs"


def get_extension_pkgs_dir() -> Path:
    """
    已安装插件包本体目录（数据根 ``extension_pkgs/``）。
    """
    return get_user_workspace_dir() / "extension_pkgs"


def get_lifecycle_dir() -> Path:
    """
    会话生命周期资源（agent 根下 lifecycle/）。
    """
    return get_agent_root_dir() / "lifecycle"


def get_sub_agents_dir() -> Path:
    """
    子代理状态（agent workspace 下 sub_agents/）。
    """
    return get_agent_workspace_dir() / "sub_agents"


def get_symphony_dir() -> Path:
    """
    symphony 运行时状态（agent workspace 下 symphony/）。
    """
    return get_agent_workspace_dir() / "symphony"


def get_teams_dir() -> Path:
    """
    团队绑定与控制（agent 根下 teams/）。
    """
    return get_agent_root_dir() / "teams"


def get_rsi_dir() -> Path:
    """
    RSI 优化工件（zone 级 profile/rsi/；当前数据模型无租户键，跨租户共享）。
    """
    return get_profile_data_dir() / "rsi"


def get_jiuwenmate_dir() -> Path:
    """
    JiuwenMate 服务数据目录（``profile/jiuwenmate/``：agents.sqlite3、agent_mail/、
    workspaces/ 等业务态数据；迁移自数据根 ``jiuwenmate/``）。
    """
    return get_profile_data_dir() / "jiuwenmate"


def get_workspace_root_dir() -> Path:
    """
    获取承载 agent 子树的工作空间根。
    """

    return get_agent_root_dir().parent


def get_agent_root_dir(tenant_key: str | None = None) -> Path:
    """
    获取 agent 根目录路径。

    ``tenant_key`` 显式传入时按该租户解析；未传时优先读 TenantContext
    绑定路径，再兜底 get_multi_tenant_user_workspace_dir()（个人版即
    get_user_workspace_dir()，企业版未绑定则为 default 三元组）。
    """
    if tenant_key is None:
        try:
            from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

            bound = TenantContext.current_agent_root()
            if bound is not None:
                return bound
        except ImportError:
            logger.debug(
                "tenant_context unavailable for agent root bind", exc_info=True
            )
    # 函数级导入，避免 paths 模块级依赖 enterprise。
    from jiuwenswarm.enterprise.tenant.tenant_paths import (
        get_multi_tenant_user_workspace_dir,
    )

    return get_multi_tenant_user_workspace_dir(tenant_key) / "agent"


def get_agent_history_dir() -> Path:
    """
    获取工具历史目录（``.agent_history``）。

    - file_ops_{agent_id}.json 的 agent_id 为常量，不含租户键，须随工作空间
      根隔离，避免企业版跨租户合并泄漏；旧位置由迁移与兼容链接覆盖
    """
    return get_workspace_root_dir() / ".agent_history"


def get_agent_teams_dir() -> Path:
    """
    获取团队名册/任务/工作区目录（``.agent_teams``）。

    - 未绑定租户兜底默认租户，与 agent 根一致——读操作可接受，
      写操作应走租户守卫 extension_package_manager._agent_group_home
    - core 内部对应 openjiuwen.agent_teams.paths.get_agent_teams_home
    """
    return get_workspace_root_dir() / ".agent_teams"


def get_updates_dir() -> Path:
    """
    升级子系统目录（数据根 ``.updates/``：安装器下载、升级编排状态）。
    """
    return get_user_workspace_dir() / ".updates"


def get_trace_dir() -> Path:
    """
    观测轨迹库目录（数据根 ``.trace/``：每会话 SQLite + WAL/SHM）。
    """
    return get_user_workspace_dir() / ".trace"


def get_runtime_state_dir() -> Path:
    """
    获取会话运行态目录（工作空间根下 ``runtime_state/``）。

    - 随租户绑定；未绑定的后台流落默认租户，与 agent 根兜底一致
    - 目录内容：每会话 <sid>.yaml、检索预算快照、Electron 桌面端
      发现心跳（机器本地态）
    """
    return get_workspace_root_dir() / "runtime_state"


def get_runtime_state_path(session_id: str | None = None) -> Path:
    """
    获取每会话运行态文件路径（``runtime_state/<sid>.yaml``）。

    - 每个 session 独占一份，避免心跳/定时/并发 session 共用单文件
      互相覆盖 channel/mode/model/git 等字段
    - session_id 为空时回退 ``default``
    - 会话态跟会话走（Pod 重建/重路由后可恢复）
    """

    raw_sid = (session_id or "").strip()
    sid = re.sub(r"[^A-Za-z0-9_.-]", "_", raw_sid)[:128] or "default"
    if raw_sid and sid != raw_sid:
        # 清洗是有损映射（``a/b`` 与 ``a:b`` 都会变成 ``a_b``），追加短哈希
        # 保证不同 session 独占一份，避免运行态互相覆盖。
        digest = hashlib.sha1(raw_sid.encode("utf-8")).hexdigest()[:8]
        sid = f"{sid[:119]}-{digest}"
    return get_runtime_state_dir() / f"{sid}.yaml"


# --- agent 树（按工作空间根隔离） ---
def get_agent_workspace_dir(tenant_key: str | None = None) -> Path:
    """
    获取 agent 工作区目录路径。

    即 agent 根下的 DeepAgent 标准工作区，含 skills、memory、todo、messages
    等标准节点。

    - 个人版: ``~/.jiuwenswarm/profile/agent/workspace``
    - 企业版: ``~/.jiuwenswarm/profile/profile_{tenant_key}/agent/workspace``

    ``tenant_key`` 可选：显式传入时按该租户解析；未传时优先读
    ``TenantContext`` 绑定路径，再兜底 ``get_agent_root_dir() / "workspace"``。
    """

    if tenant_key is None:
        try:
            from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

            bound = TenantContext.current_agent_workspace_root()
            if bound is not None:
                return bound
        except ImportError:
            logger.debug(
                "tenant_context unavailable for workspace bind", exc_info=True
            )
    return get_agent_root_dir(tenant_key) / "workspace"


def resolve_mcp_workspace_dir(
    personal_getter: Callable[[], Path] | None = None,
) -> Path:
    """Return the workspace root that owns ``mcp/``.

    Personal edition keeps the process workspace (``get_workspace_dir()``) so
    standalone installs and existing tests stay on the original layout.
    Enterprise edition follows the bound tenant workspace, so personal
    connectors cannot leak across organizations that share one AgentServer.

    ``personal_getter`` should be the caller module's ``get_workspace_dir``
    so unit tests that patch that name continue to isolate the personal path.

    Lives in ``common`` so gateway/common callers can resolve the MCP root
    without importing ``server`` (layering rule R1).
    """
    from jiuwenswarm.common.edition import is_enterprise

    if is_enterprise():
        return Path(get_agent_workspace_dir())
    getter = personal_getter if personal_getter is not None else get_workspace_dir
    return Path(getter())


def get_agent_sessions_dir() -> Path:
    """
    获取会话轨迹目录（agent 根下 ``sessions/``）。
    """
    return get_agent_root_dir() / "sessions"


def get_agent_sessions_index_dir() -> Path:
    """Return the tenant-local derived project query index."""
    return get_agent_root_dir() / "sessions_index"


def get_default_project_workspace_dir() -> Path:
    """
    获取未绑定项目时的默认任务工作区。

    memory、skills、todo、sessions 等 agent 数据始终直接位于
    ``get_agent_workspace_dir()`` 之下；本目录仅作为未选择项目时用户任务
    产物的默认 cwd / 工作区边界。
    """
    
    return get_agent_workspace_dir() / "projects"


def get_default_project_session_workspace_dir(session_id: str | None = None) -> Path:
    """
    获取单会话的无项目任务工作区。

    布局：
        <agent-workspace>/projects/<session_id>

    ``session_id`` 在可用时参与命名，使同一会话保持稳定的工作区。
    适配器早期初始化缺失该信息时，返回共享 projects 根，避免创建
    一次性会话目录。
    """

    base = get_default_project_workspace_dir()
    raw_session = str(session_id or "").strip()
    if not raw_session:
        base.mkdir(parents=True, exist_ok=True)
        return base
    safe_session = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_session).strip("._-")
    if not safe_session:
        base.mkdir(parents=True, exist_ok=True)
        return base
    if safe_session != raw_session:
        # 同 runtime_state：清洗后可能与另一个 session 重名，追加短哈希避免共用工作区。
        digest = hashlib.sha1(raw_session.encode("utf-8")).hexdigest()[:8]
        safe_session = f"{safe_session}-{digest}"
    workspace = base / safe_session
    workspace.mkdir(parents=True, exist_ok=True)
    return workspace


def get_agent_home_dir() -> Path:
    """
    获取定时与心跳任务目录（agent 根下 ``home/``）。
    """
    return get_agent_root_dir() / "home"


def get_agent_memory_dir() -> Path:
    """
    获取长期记忆目录（agent workspace 下 ``memory/``）。
    """
    return get_agent_workspace_dir() / "memory"


def get_agent_skills_dir() -> Path:
    """
    获取技能目录（agent workspace 下 ``skills/``）。
    """
    return get_agent_workspace_dir() / "skills"


def get_project_skills_dirs(project_dir: str | os.PathLike[str] | None) -> list[str]:
    """
    返回 *project_dir* 下的项目级 Skill 根。

    无论目录是否存在都返回：Skill rail 每次扫描跳过缺失根，会话中途
    创建的目录会在下次刷新时被拾取，无需重建 rail。
    """
    
    raw = str(project_dir or "").strip()
    if not raw:
        return []
    root = Path(raw).expanduser().resolve(strict=False)
    return [str(root.joinpath(*parts)) for parts in PROJECT_SKILL_DIR_NAMES]


PROJECT_SKILL_DIR_NAMES: tuple[tuple[str, str], ...] = (
    (".agents", "skills"),
    (".claude", "skills"),
)


def get_builtin_skills_dir() -> Path:
    """
    获取包资源内置技能目录。
    """
    package_root = find_package_root()
    # 优先检查 workspace/skills 目录（标准布局）
    primary_path = package_root / "resources" / "agent" / "workspace" / "skills"
    if primary_path.exists() and primary_path.is_dir():
        return primary_path
    # 回退到 skills 目录
    fallback_path = package_root / "resources" / "agent" / "skills"
    return fallback_path


def get_checkpoint_dir() -> Path:
    """
    获取会话映射检查点目录（agent 根下 ``.checkpoint/``）。
    """
    return get_agent_root_dir() / ".checkpoint"


def get_deepagent_todo_dir() -> Path:
    """
    获取 DeepAgent 待办目录（agent workspace 下 ``todo/``）。
    """
    return get_agent_workspace_dir() / "todo"


def get_deepagent_messages_dir() -> Path:
    """
    获取 DeepAgent 消息目录（agent workspace 下 ``messages/``）。
    """
    return get_agent_workspace_dir() / "messages"


def get_deepagent_agents_dir() -> Path:
    """
    获取 DeepAgent 子代理目录（agent workspace 下 ``agents/``）。
    """
    return get_agent_workspace_dir() / "agents"


def get_deepagent_agent_md_path() -> Path:
    """
    获取 DeepAgent AGENT.md 人设文件路径（agent workspace 下）。
    """
    return get_agent_workspace_dir() / "AGENT.md"


def get_deepagent_soul_md_path() -> Path:
    """
    获取 DeepAgent SOUL.md 灵魂文件路径（agent workspace 下）。
    """
    return get_agent_workspace_dir() / "SOUL.md"


def get_deepagent_identity_md_path() -> Path:
    """
    获取 DeepAgent IDENTITY.md 身份文件路径（agent workspace 下）。
    """
    return get_agent_workspace_dir() / "IDENTITY.md"


def get_deepagent_user_md_path() -> Path:
    """
    获取 DeepAgent USER.md 用户文件路径（agent workspace 下）。
    """
    return get_agent_workspace_dir() / "USER.md"


def get_interactions_dir() -> Path:
    """
    获取待交互上下文目录（agent workspace 下 ``interactions/``）。
    """
    return get_agent_workspace_dir() / "interactions"


def get_cron_jobs_path() -> Path:
    """Return the file-based Gateway cron store used by Swarm readers."""
    from agent_gateway.common.paths import get_cron_jobs_path as get_gateway_cron_jobs_path

    return get_gateway_cron_jobs_path()


def get_heartbeat_jobs_path() -> Path:
    """
    心跳任务文件（heartbeat_jobs.json）规范路径，位于 ``agent/home``。

    心跳任务路径由 Agent 持有，禁止在业务代码中硬编码该路径。
    """
    
    return get_agent_home_dir() / "heartbeat_jobs.json"


# --- 日志的位置 ---
# config.yaml 的 logging 段可以改日志的位置：unified_dir 是所有日志的目录；每个目录一段，
# 段名就是目录名，段里的 dir 是这个目录的位置。位置只在进程里读一次，改了要重启才生效。

# ``logs/`` 下各服务的目录，可在 logging 段中配置 ``dir``。
LOG_DIRECTORIES = ("launcher", "gateway", "server", "worker", "channel", "video")

# ``dir`` 的值不是一个位置：没有值、注释、""、''、~、null。
_NO_DIRECTORY = r"(?![ \t\r]*(?:$|#|[\"']{2}[ \t\r]*(?:$|#)|(?i:~|null)[ \t\r]*(?:$|#)))"

# logging 段里和日志位置有关的写法：``unified_dir`` 或 ``dir`` 写了位置，或者这一段是别的段的别名。
# 模板里这两个键的值都是空的，这样的配置不用解析 YAML。
_LOG_DIR_SETTING = re.compile(
    rf"(?m)(?<!\w)(?:unified_)?dir[\"']?\s*:\s*{_NO_DIRECTORY}\S|\*[A-Za-z0-9_]+"
)

_logging_section_lock = threading.RLock()
# (数据目录, logging 段给各个目录写的位置)；None 表示还没有读。换了数据目录就重新读。
_configured_dirs: tuple[Path, dict[str, Path | None]] | None = None
# 目录名 -> (数据目录, 这个目录最后用的位置)。
_log_dirs: dict[str, tuple[Path, Path]] = {}
# (数据目录, config.yaml 里设置的日志级别)；None 表示还没有读。换了数据目录就重新读。
_configured_levels: tuple[Path, ConfiguredLogLevels] | None = None


def _forget_log_dirs() -> None:
    """丢掉已经读到的日志位置和日志级别，下次取目录或取级别时重新读 config.yaml。"""
    global _configured_dirs, _configured_levels
    with _logging_section_lock:
        _configured_dirs = None
        _configured_levels = None
        _log_dirs.clear()


def _logging_section_text(content: str) -> str | None:
    """``config.yaml`` 的内容里 logging 段那一段文字；logging 没有单独成段时返回 None。"""
    section = re.search(r'(?m)^(?:logging|["\']logging["\'])\s*:', content)
    if section is None:
        # A valid flow mapping need not have a standalone logging section.
        return None
    boundary = re.search(r"(?m)^[^\s#]", content[section.end():])
    end = section.end() + boundary.start() if boundary else len(content)
    return content[section.start():end]


def parse_logging_section(content: str) -> dict[str, Any]:
    """``config.yaml`` 的内容里的 logging 段；没有这一段，或者它不是一个映射时，返回空字典。"""
    from ruamel.yaml import YAML

    from jiuwenswarm.common.logging_yaml import normalize_logging_paths_yaml

    section = _logging_section_text(content)
    if section is None:
        data = YAML(typ="safe").load(normalize_logging_paths_yaml(content)) or {}
    else:
        try:
            data = YAML(typ="safe").load(normalize_logging_paths_yaml(section)) or {}
        except Exception:
            # A logging alias may reference an anchor from another section.
            data = YAML(typ="safe").load(normalize_logging_paths_yaml(content)) or {}
    if not isinstance(data, dict):
        return {}
    raw = data.get("logging")
    return dict(raw) if isinstance(raw, dict) else {}


def warn_logging_config(message: str, *args: object) -> None:
    """Report configuration errors without calling handlers that resolve log paths."""
    config_logger = logging.Logger(f"{__name__}.logging_config", level=logging.WARNING)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("[jiuwenswarm] %(message)s"))
    config_logger.addHandler(handler)
    try:
        config_logger.warning(message, *args)
    finally:
        handler.close()


def _log_dir_path(value: Any, key: str) -> Path | None:
    """logging 段里写的一个位置；没写，或者写的不是字符串时，返回 None。相对路径接在数据目录后面。"""
    if value is None:
        return None
    if not isinstance(value, str):
        warn_logging_config("logging.%s in config.yaml must be a path; it is not used", key)
        return None
    value = value.strip()
    if not value:
        return None
    if "\x00" in value:
        warn_logging_config("logging.%s cannot be used (path contains a NUL byte)", key)
        return None
    try:
        location = Path(value).expanduser()
    except (OSError, RuntimeError, ValueError) as exc:
        warn_logging_config("logging.%s cannot be used (%s)", key, exc)
        return None
    return location if location.is_absolute() else get_user_workspace_dir() / location


def _read_configured_log_dirs() -> dict[str, Path | None]:
    """从 ``config/config.yaml`` 的 logging 段读出各个目录的位置，没写的是 None。"""
    dirs: dict[str, Path | None] = {"logs": None, **dict.fromkeys(LOG_DIRECTORIES)}
    config = get_user_workspace_dir() / "config" / "config.yaml"
    try:
        content = config.read_text(encoding="utf-8") if config.is_file() else ""
    except (OSError, UnicodeDecodeError) as exc:
        warn_logging_config("cannot read %s; logs go to the default directories (%s)", config, exc)
        return dirs
    section = _logging_section_text(content)
    if not _LOG_DIR_SETTING.search(section if section is not None else content):
        return dirs
    try:
        settings = parse_logging_section(content)
    except Exception as exc:
        warn_logging_config(
            "cannot read the logging section of %s; logs go to the default directories (%s)", config, exc,
        )
        return dirs
    dirs["logs"] = _log_dir_path(settings.get("unified_dir"), "unified_dir")
    for name in LOG_DIRECTORIES:
        entry = settings.get(name)
        if isinstance(entry, dict):
            dirs[name] = _log_dir_path(entry.get("dir"), f"{name}.dir")
    return dirs


def _configured_log_dirs() -> dict[str, Path | None]:
    """logging 段给各个目录写的位置。每个数据目录只读一次，换了数据目录就重新读。"""
    global _configured_dirs
    workspace = get_user_workspace_dir()
    with _logging_section_lock:
        if _configured_dirs is None or _configured_dirs[0] != workspace:
            _configured_dirs = (workspace, _read_configured_log_dirs())
        return _configured_dirs[1]


def _directory_usable(directory: Path) -> bool:
    """这个位置能不能建出目录、能不能在里面写文件。"""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / f".write_probe_{os.getpid()}"
        probe.touch()
        probe.unlink()
    except (OSError, ValueError):
        return False
    return True


def _log_dir(name: str, default: Path) -> Path:
    """这个日志目录在这个进程里用的位置。

    config.yaml 给了位置、这个位置又能用，就用它；否则用默认位置，并在控制台提示一句。
    """
    workspace = get_user_workspace_dir()
    with _logging_section_lock:
        cached = _log_dirs.get(name)
        if cached is None or cached[0] != workspace:
            location = default
            configured = _configured_log_dirs().get(name)
            if configured is not None:
                configured = Path(os.path.abspath(configured))
                if name in LOG_DIRECTORIES and os.path.normcase(Path(os.path.realpath(configured)).name) != name:
                    configured /= name
                if _directory_usable(configured):
                    location = configured
                else:
                    warn_logging_config(
                        "log directory %s cannot be used; logs go to %s instead", configured, default,
                    )
            _log_dirs[name] = cached = (workspace, location)
        return cached[1]


def get_default_logs_dir() -> Path:
    """数据目录下的 ``logs/``，不看 config.yaml。"""
    return get_user_workspace_dir() / "logs"


def get_logs_dir() -> Path:
    """
    日志的上级目录。

    默认是数据目录下的 ``logs/``。config.yaml 的 logging 段写了 ``unified_dir`` 时，
    是它指定的目录；一个服务一个目录，各目录由本模块的 ``get_*_logs_dir`` 函数给出。
    直接放在这个目录下的只有 async_dump/。运行日志为程序自维护数据：企业版
    容器内直接打印 stdout 由客户采集，文件副本放在这个目录（Pod 本地存储）按
    Pod 生命周期留存；个人版本机持久。
    """

    return _log_dir("logs", get_default_logs_dir())


def get_launcher_logs_dir() -> Path:
    """
    启动器的日志目录（``logs/launcher/``）。

    启动器 ``jiuwenswarm-app`` 写在这里。它拉起的系统插件还原页面和启动器一样，
    自己的运行日志在 ``logs/gateway/gateway.log`` 里；这里只有 service_exits.jsonl。
    config.yaml 的 logging 段里 ``launcher`` 一段的 ``dir`` 可以改它的位置。
    """
    return _log_dir("launcher", get_logs_dir() / "launcher")


def get_server_logs_dir() -> Path:
    """
    AgentServer 的日志目录（``logs/server/``）：agent_server、permissions、
    faulthandler-agentserver。AgentServer 进程里 openjiuwen 自己的日志也写进 agent_server.log，
    这个目录下没有单独的 jiuwen.log。
    config.yaml 的 logging 段里 ``server`` 一段的 ``dir`` 可以改它的位置。
    """
    return _log_dir("server", get_logs_dir() / "server")


def get_worker_logs_dir() -> Path:
    """
    Worker 的日志目录（``logs/worker/``）：openjiuwen 全家族日志、jiuwen.log、
    jiuwen_memory.log、原生输出和故障诊断文件。
    config.yaml 的 logging 段里 ``worker`` 一段的 ``dir`` 可以改它的位置。
    """
    return _log_dir("worker", get_logs_dir() / "worker")


def get_worker_output_logs_dir() -> Path:
    """Resolve the directory for Worker stderr, startup errors, and Supervisor dumps."""
    override = os.environ.get("JIUWEN_WORKER_LOG_DIR")
    return Path(override) if override else get_worker_logs_dir()


def get_channel_logs_dir() -> Path:
    """
    网页端、命令行、桌面端的日志目录（``logs/channel/``）：channel.log，
    网页端的在 ``web/`` 下，桌面端的在 ``desktop/`` 下。
    config.yaml 的 logging 段里 ``channel`` 一段的 ``dir`` 可以改它的位置。
    """
    return _log_dir("channel", get_logs_dir() / "channel")


def get_runtime_log_file(service: Literal["server", "worker"]) -> Path:
    """Return the Runtime SDK log file owned by Front or Worker."""
    return _LOGS_DIR_FUNCTIONS[service]() / "runtime.log"


def get_video_logs_dir() -> Path:
    """
    全双工扩展（video_duplex）和语音诊断日志的目录（``logs/video/``）。
    config.yaml 的 logging 段里 ``video`` 一段的 ``dir`` 可以改它的位置。
    """
    return _log_dir("video", get_logs_dir() / "video")


def get_runtime_dir() -> Path:
    """
    本机安装的运行时资产桶（数据根 ``runtime/``，系统态不共享）。

    子桶：custom-agents/（自定义 agent runtime）、npm/、external-cli/、
    playwright-mcp/（bundled Playwright MCP runtime，``<version>/<hash>/`` 含
    ``.extract.lock``）、upgrade-config/（升级待办）。各组件桶一律经本函数
    派生，不得自行拼接。
    """

    return get_user_workspace_dir() / "runtime"


def get_async_dump_dir() -> Path:
    """
    现场快照目录（``logs/async_dump/``）：启动器、网关、AgentServer、网页服务
    四个进程共用，靠文件名里的服务名区分。它不属于哪个服务，只跟着 ``unified_dir`` 走。
    """
    return get_logs_dir() / "async_dump"


def get_gateway_logs_dir() -> Path:
    """
    ``gateway.log`` 所在的目录（``logs/gateway/``），不看环境变量。
    config.yaml 的 logging 段里 ``gateway`` 一段的 ``dir`` 可以改它的位置。
    """
    return _log_dir("gateway", get_logs_dir() / "gateway")


def get_gateway_log_dir() -> Path:
    """
    获取 gateway 日志目录（数据根 ``logs/gateway/`` 桶）。

    可通过环境变量 ``AGENTOS_GATEWAY_LOG_DIR`` 指定独立目录（如 Linux 部署的
    ``/var/log/agentos``）；gateway.log 及其轮转归档都落在该目录。没设这个环境变量时，
    依次看 config.yaml 的 logging 段里 ``gateway`` 一段的 ``dir``、``unified_dir``，都没写时
    是 ``logs/gateway/``。
    """

    env_dir = os.getenv("AGENTOS_GATEWAY_LOG_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return get_gateway_logs_dir()


# --- 日志的级别 ---
_LOG_SERVICE_KEYS = {"dir", "level", "files", "max_bytes", "backup_count"}

# 以前的写法：gateway、channel、agent_server 的级别直接写在 logging 段的最外面，等价于写在各自的目录那一段里。
_LEGACY_LOG_LEVELS = {
    "gateway": ("gateway", "gateway"),
    "channel": ("channel", "channel"),
    "agent_server": ("server", "agent_server"),
}


class ConfiguredLogLevels:
    """config.yaml 的 logging 段里和级别有关的内容。

    ``default`` 是 ``level`` 这一项，是没有单独写级别的日志用的级别。
    ``console`` 是 ``console_level``，没写时和 ``default`` 相同。
    ``levels`` 是单独写了级别的日志，键是 (目录名, 文件名去掉后缀)。
    """

    def __init__(
        self,
        default: int = logging.INFO,
        console: int | None = None,
        levels: Mapping[tuple[str, str], int] | None = None,
        service_levels: Mapping[str, int] | None = None,
    ) -> None:
        self.default = default
        self.console = default if console is None else console
        self.levels: dict[tuple[str, str], int] = dict(levels or {})
        self.service_levels: dict[str, int] = dict(service_levels or {})

    def of(self, directory: str, name: str, *, fallback: int | None = None) -> int:
        """Return the file level, then the service default, then the global default."""
        default = self.service_levels.get(directory, self.default if fallback is None else fallback)
        return self.levels.get((directory, name), default)


def _log_level_of(value: Any) -> int | None:
    """一个写成级别名的值对应的级别；不是一个级别名时返回 None。"""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    if isinstance(value, int):
        return value
    level = logging.getLevelName(value.strip().upper())
    return level if isinstance(level, int) else None


def resolve_log_levels(section: Mapping[str, Any]) -> ConfiguredLogLevels:
    """从 logging 段的内容里读出级别设置。

    文件名可以带 .log 后缀，级别值无效时沿用上一级。
    """
    written = section.get("level")
    default = logging.INFO if written is None or written == "" else _log_level_of(written)
    if default is None:
        warn_logging_config("logging.level in config.yaml is not a log level; INFO is used")
        default = logging.INFO
    console = _log_level_of(section.get("console_level")) if section.get("console_level") not in (None, "") else None
    levels: dict[tuple[str, str], int] = {}
    service_levels: dict[str, int] = {}

    def take(directory: str, name: str, value: Any, key: str) -> None:
        level = _log_level_of(value)
        if level is None:
            warn_logging_config("logging.%s in config.yaml is not a log level; it is not used", key)
        else:
            levels[(directory, name.removesuffix(".log"))] = level

    for key, (directory, name) in _LEGACY_LOG_LEVELS.items():
        value = section.get(key)
        if value is not None and not isinstance(value, Mapping):
            take(directory, name, value, key)
    for directory in LOG_DIRECTORIES:
        entry = section.get(directory)
        if not isinstance(entry, Mapping):
            continue
        level = _log_level_of(entry.get("level"))
        if level is not None:
            service_levels[directory] = level
        for name, value in entry.items():
            if isinstance(name, str) and name not in _LOG_SERVICE_KEYS:
                take(directory, name, value, f"{directory}.{name}")
        files = entry.get("files")
        if isinstance(files, Mapping):
            for name, value in files.items():
                if isinstance(name, str):
                    take(directory, name, value, f"{directory}.files.{name}")
    return ConfiguredLogLevels(default, console, levels, service_levels)


def _read_configured_log_levels(workspace: Path) -> ConfiguredLogLevels:
    config = workspace / "config" / "config.yaml"
    try:
        content = config.read_text(encoding="utf-8") if config.is_file() else ""
    except (OSError, UnicodeDecodeError) as exc:
        warn_logging_config("cannot read %s; logs use the default levels (%s)", config, exc)
        return ConfiguredLogLevels()
    try:
        return resolve_log_levels(parse_logging_section(content))
    except Exception as exc:
        warn_logging_config(
            "cannot read the logging section of %s; logs use the default levels (%s)", config, exc,
        )
        return ConfiguredLogLevels()


def configured_log_levels() -> ConfiguredLogLevels:
    """数据目录的 config.yaml 里设置的日志级别。每个数据目录只读一次，换了数据目录就重新读。"""
    global _configured_levels
    workspace = get_user_workspace_dir()
    with _logging_section_lock:
        if _configured_levels is None or _configured_levels[0] != workspace:
            _configured_levels = (workspace, _read_configured_log_levels(workspace))
        return _configured_levels[1]


_LOGS_DIR_FUNCTIONS = {
    "launcher": get_launcher_logs_dir,
    "gateway": get_gateway_logs_dir,
    "server": get_server_logs_dir,
    "worker": get_worker_logs_dir,
    "channel": get_channel_logs_dir,
    "video": get_video_logs_dir,
}


def log_level_for_file(path: str | Path, *, fallback: str | None = None) -> int | None:
    """Find the file threshold in its owning service's section."""
    file = Path(path)
    service = log_service_for_path(file, fallback=fallback)
    return configured_log_levels().of(service, file.stem) if service is not None else None


def log_service_for_path(path: Path, *, fallback: str | None = None) -> str | None:
    """Use the closest service directory containing the physical log file."""
    target = Path(os.path.realpath(path))
    if path.name == "gateway.log" and target.parent == Path(os.path.realpath(get_gateway_log_dir())):
        return "gateway"
    matches = []
    for service, get_directory in _LOGS_DIR_FUNCTIONS.items():
        root = Path(os.path.realpath(get_directory()))
        if target.is_relative_to(root):
            matches.append((len(root.parts), os.path.normcase(root.name) == service, service))
    return max(matches)[2] if matches else fallback


def get_run_dir() -> Path:
    """
    运行期 IPC 目录（数据根 ``run/``：supervisor IPC socket 和相应的进程锁、
    扩展 CLI 注册文件；系统态，Pod 本地存储，不共享、不迁移）。
    """
    return get_user_workspace_dir() / "run"


def get_xy_tmp_dir() -> Path:
    """
    获取小艺临时目录（数据根 ``tmp/xiaoyi/``，懒创建）。
    """
    xy_tmp_dir = get_user_workspace_dir() / "tmp" / "xiaoyi"
    xy_tmp_dir.mkdir(parents=True, exist_ok=True)
    return xy_tmp_dir


def get_package_avatar_cache_dir() -> Path:
    """
    获取 HTTP 下发包头像的租户级缓存目录（agent workspace 下 ``.cache/package-avatars``）。
    """
    return get_agent_workspace_dir() / ".cache" / "package-avatars"


# --- 旧布局迁移 ---
_legacy_migration_done: bool = False

_partition_migration_done: bool = False


class WorkspaceMigrationError(RuntimeError):
    """工作区布局迁移/兼容链接建立失败。

    用户数据零丢失：迁移未成功绝不允许带病启动（否则页面配置、会话等
    用户数据可能整体缺失）。入口处捕获本异常后应打印醒目错误并退出进程。
    """


# --- Windows 迁移前置支持：占用进程清杀 + 符号链接权限 ---
# 迁移会剪切/删除老布局数据；Windows 上源文件被其他进程（如仍在运行的老版本）
# 以非 FILE_SHARE_DELETE 方式打开时 move/unlink 报 WinError 32/33/5。
_WIN32_LOCK_WINERRORS = frozenset({5, 32, 33})

# Restart Manager 单次注册的文件数上限（保守值，避免接口超限）
_RM_REGISTER_BATCH = 25

# 迁移前占用扫描的文件数上限（防御异常超大目录拖慢启动）
_RM_SCAN_FILE_LIMIT = 20000

# 外部工具绝对路径（G.EDV.05：不依赖 PATH 解析；仅 Windows 分支使用）
_WIN32_SYSTEM32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
_TASKKILL_EXE = str(_WIN32_SYSTEM32 / "taskkill.exe")


def _is_windows_lock_error(exc: BaseException) -> bool:
    """Return whether exc is a Windows sharing/lock violation (WinError 32/33/5)."""
    if sys.platform != "win32":
        return False
    winerror = getattr(exc, "winerror", None)
    return isinstance(winerror, int) and winerror in _WIN32_LOCK_WINERRORS


class RMUniqueProcess(ctypes.Structure):
    _fields_ = [
        ("dwProcessId", wintypes.DWORD),
        ("ProcessStartTime", wintypes.FILETIME),
    ]


class RMProcessInfo(ctypes.Structure):
    _fields_ = [
        ("Process", RMUniqueProcess),
        ("strAppName", wintypes.WCHAR * 256),
        ("strServiceShortName", wintypes.WCHAR * 64),
        ("ApplicationType", wintypes.DWORD),
        ("AppStatus", wintypes.ULONG),
        ("TSSessionId", wintypes.DWORD),
        ("bRestartable", wintypes.BOOL),
    ]


_rm_dll = None


def _restart_manager_dll():
    """Bind rstrtmgr signatures once; win32-only callers must guard first."""
    global _rm_dll
    if _rm_dll is None:
        rm = ctypes.windll.rstrtmgr
        rm.RmStartSession.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, wintypes.LPWSTR]
        rm.RmStartSession.restype = wintypes.DWORD
        rm.RmRegisterResources.argtypes = [
            wintypes.DWORD, wintypes.UINT, ctypes.POINTER(wintypes.LPCWSTR),
            wintypes.UINT, ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p,
        ]
        rm.RmRegisterResources.restype = wintypes.DWORD
        rm.RmGetList.argtypes = [
            wintypes.DWORD, ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT),
            ctypes.POINTER(RMProcessInfo), ctypes.POINTER(wintypes.DWORD),
        ]
        rm.RmGetList.restype = wintypes.DWORD
        rm.RmEndSession.argtypes = [wintypes.DWORD]
        rm.RmEndSession.restype = wintypes.DWORD
        _rm_dll = rm
    return _rm_dll


def _win32_processes_locking_files(paths: Sequence[Path]) -> list[tuple[int, str]]:
    """Return (pid, display name) of processes holding open handles to any path.

    通过 Windows Restart Manager 查询占用进程；尽力而为——任何 API 失败都
    返回空列表，由调用方保持既有的重试/报错行为。
    """
    if sys.platform != "win32":
        return []
    files = [str(extended_path(p)) for p in paths if p is not None]
    if not files:
        return []
    try:
        rm = _restart_manager_dll()
    except (AttributeError, OSError):
        return []
    session = wintypes.DWORD(0)
    session_key = ctypes.create_unicode_buffer(33)  # CCH_RM_SESSION_KEY + 1
    try:
        if rm.RmStartSession(ctypes.byref(session), 0, session_key) != 0:
            return []
    except OSError:
        return []
    try:
        for start in range(0, len(files), _RM_REGISTER_BATCH):
            batch = files[start:start + _RM_REGISTER_BATCH]
            batch_arr = (wintypes.LPCWSTR * len(batch))(*batch)
            try:
                rm.RmRegisterResources(session, len(batch), batch_arr, 0, None, 0, None)
            except OSError:
                continue
        needed = wintypes.UINT(0)
        count = wintypes.UINT(32)
        reasons = wintypes.DWORD(0)
        infos = (RMProcessInfo * count.value)()
        try:
            code = rm.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), infos, ctypes.byref(reasons))
            if code == 234:  # ERROR_MORE_DATA: 缓冲不足，按 needed 重新取
                count = wintypes.UINT(needed.value)
                infos = (RMProcessInfo * count.value)()
                code = rm.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), infos, ctypes.byref(reasons))
        except OSError:
            return []
        if code != 0 or count.value == 0:
            return []
        return [
            (int(infos[i].Process.dwProcessId), str(infos[i].strAppName))
            for i in range(count.value)
        ]
    finally:
        try:
            rm.RmEndSession(session)
        except OSError:
            pass


def _win32_protected_pids() -> set[int]:
    """PIDs that must never be killed: self, system idle/kernel, and ancestors."""
    protected = {0, 4, os.getpid()}
    try:
        import psutil

        current = psutil.Process(os.getpid())
        for _ in range(16):
            parent = current.parent()
            if parent is None or parent.pid in protected:
                break
            protected.add(parent.pid)
            current = parent
    except Exception:  # noqa: BLE001 - 尽力而为：psutil 不可用时仅保护自身
        pass
    return protected


def _win32_kill_process_tree(pid: int, name: str = "") -> bool:
    """Forcefully terminate pid and its child tree via taskkill /F /T."""
    try:
        result = subprocess.run(
            [_TASKKILL_EXE, "/F", "/T", "/PID", str(pid)],
            capture_output=True, text=True, timeout=15, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("[Migration] failed to terminate pid %d (%s): %s", pid, name or "unknown", exc)
        return False
    if result.returncode == 0:
        logger.warning(
            "[Migration] terminated process holding workspace data: %s (pid %d)",
            name or "unknown", pid,
        )
        return True
    logger.warning(
        "[Migration] failed to terminate pid %d (%s): %s",
        pid, name or "unknown", (result.stderr or result.stdout or "").strip(),
    )
    return False


_LEGACY_LAYOUT_MARKERS = (
    # 旧布局残留标志：任一项真实存在（非链接）说明仍有数据待迁移；
    # 注意 logs/ 是新布局本体目录，不在标志内。旧日志目录（数据根下的
    # .logs）不再迁移，也不算在内：算的话，留着它的机器每次启动都会先去
    # 结束占用数据目录里文件的进程（见 _win32_release_workspace_locks）。
    "workspace",
    "agent",
    "application_plugins",
    ".agent_teams",
    ".agent_history",
    "runtime_state",
    "config/runtime_state",
    ".checkpoint",
)

# 迁移单飞锁：并发入口（jiuwenswarm-start 的 app/web 兄弟子进程、双开的 exe）
# 串行化布局迁移与 Windows 清场，保证全树恰好一次。持锁进程退出时锁由 OS
# 自动释放；先行的迁移方完成搬迁后，后到进程重跑迁移命中幂等空操作。
_MIGRATION_LOCK_FILENAME = ".migration.lock"


def _has_unmigrated_legacy_layout(root: Path) -> bool:
    """Return whether root still carries real (non-link) legacy-layout entries."""
    if not root.is_dir():
        return False
    for name in _LEGACY_LAYOUT_MARKERS:
        candidate = root / name
        try:
            if not candidate.exists() or is_migration_link(candidate):
                continue
            if candidate.is_file() or _dir_has_real_entries(candidate, depth=8):
                return True
        except OSError:
            continue
    return False


def _dir_has_real_entries(directory: Path, depth: int) -> bool:
    """Return whether directory still holds any real (non-link) entry, recursively.

    兼容链接（symlink/junction）残留（目标已收敛 profile 侧）不算未迁移数据：全为链接
    的空壳目录视为已迁移，避免每次启动重复触发迁移清场（Windows 下清场会
    强杀持有数据根句柄的兄弟进程）。
    """
    try:
        entries = list(directory.iterdir())
    except OSError:
        return False
    for entry in entries:
        try:
            if is_migration_link(entry):
                continue
            if entry.is_file():
                return True
            if entry.is_dir() and depth > 0 and _dir_has_real_entries(entry, depth - 1):
                return True
        except OSError:
            continue
    return False


def _skip_link_like_entry(entry: os.DirEntry[str]) -> bool:
    """判断目录项是否为重解析点或迁移链接，命中则不再向下遍历。

    Windows 的 junction / 符号链接都带 ``FILE_ATTRIBUTE_REPARSE_POINT``；
    其他平台没有该属性（默认 0），退化为 ``is_migration_link`` 的 lstat 判断。
    """
    attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
    return bool(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT) or is_migration_link(
        Path(entry.path)
    )


def _iter_legacy_tree_files(root: Path, limit: int) -> list[Path]:
    """按扩展长度路径遍历旧布局树，遇到不可访问的子树跳过而不中止启动。

    ``Path.rglob`` 在 Windows 上不使用 ``\\\\?\\`` 前缀，历史团队工作区里
    超过 MAX_PATH 的目录会抛 ``WinError 3`` 让整个迁移失败。这里改用
    ``os.scandir`` 配合 ``extended_path``，并把单目录的 ``OSError`` 降级为
    告警（该子树不含本次启动必须迁移的文件，保留原位不影响一致性）。
    """
    if limit <= 0:
        return []
    files: list[Path] = []
    pending = [extended_path(root)]
    while pending and len(files) < limit:
        current = pending.pop()
        try:
            with os.scandir(current) as iterator:
                for entry in iterator:
                    if len(files) >= limit:
                        break
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if not _skip_link_like_entry(entry):
                                pending.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            if not _skip_link_like_entry(entry):
                                plain = entry.path
                                if plain.startswith("\\\\?\\UNC\\"):
                                    plain = ntpath.join("\\\\", plain[8:])
                                elif plain.startswith("\\\\?\\"):
                                    plain = plain[4:]
                                files.append(Path(plain))
                    except OSError:
                        logger.warning(
                            "[Migration] skip unreadable entry during lock scan: %s",
                            entry.path, exc_info=True,
                        )
        except OSError as exc:
            logger.warning(
                "[Migration] skip unreadable directory during lock scan: %s (%s), "
                "continuing without aborting startup",
                current, exc,
            )
    return files


def _win32_release_workspace_locks(root: Path) -> None:
    """迁移前清场：扫描数据根内被其他进程占用的文件并强杀占用进程。

    场景：老版本仍在后台运行时其日志/数据库句柄未释放，迁移 move/unlink
    必然失败。仅当仍存在待迁移旧布局时才扫描（已迁移完成的机器不增加启动
    开销）；自身进程及其祖先链上的进程绝不错杀。
    """
    if sys.platform != "win32" or not _has_unmigrated_legacy_layout(root):
        return
    # 只扫描仍为真实目录的旧布局路径——新版本进程只持有 profile 侧文件句柄，
    # 天然不在名单内，从根上排除并发迁移/兄弟进程被误杀的可能。
    files: list[Path] = []
    for name in _LEGACY_LAYOUT_MARKERS:
        legacy_dir = root / name
        try:
            if not legacy_dir.is_dir() or is_migration_link(legacy_dir):
                continue
        except OSError:
            continue
        for entry in _iter_legacy_tree_files(legacy_dir, _RM_SCAN_FILE_LIMIT - len(files)):
            files.append(entry)
        if len(files) >= _RM_SCAN_FILE_LIMIT:
            break
    if not files:
        return
    protected = _win32_protected_pids()
    victims: dict[int, str] = {}
    for start in range(0, len(files), _RM_REGISTER_BATCH):
        for pid, name in _win32_processes_locking_files(files[start:start + _RM_REGISTER_BATCH]):
            if pid not in protected:
                victims.setdefault(pid, name)
    if not victims:
        return
    summary = ", ".join(f"{name or 'unknown'}(pid {pid})" for pid, name in sorted(victims.items()))
    logger.warning("[Migration] workspace locked by other processes, terminating: %s", summary)
    for pid, name in victims.items():
        _win32_kill_process_tree(pid, name)
    # 等操作系统释放句柄后再进入搬迁
    time.sleep(0.5)


def _with_windows_lock_release(paths: Sequence[Path], op: Callable[[], _T]) -> _T:
    """Run op; on Windows sharing-violation errors kill lockers and retry.

    数据零丢失：move/unlink 因文件被占用而失败时，先查占用进程并结束之
    （自身及祖先链除外），再重试原操作；查不到占用进程（如杀毒软件瞬时
    扫描）则退避后重试，重试耗尽后按原异常抛出——由迁移上层报错退出。
    """
    attempts = 3
    for attempt in range(attempts):
        try:
            return op()
        except OSError as exc:
            if attempt >= attempts - 1 or not _is_windows_lock_error(exc):
                raise
            lock_paths: list[Path] = [p for p in paths if p is not None]
            exc_name = getattr(exc, "filename", None)
            if exc_name:
                try:
                    exc_path = Path(exc_name)
                    if exc_path not in lock_paths:
                        lock_paths.append(exc_path)
                except OSError:
                    pass
            lockers = _win32_processes_locking_files(lock_paths)
            protected = _win32_protected_pids()
            victims = [(pid, name) for pid, name in lockers if pid not in protected]
            if lockers and not victims:
                # 占用者全部是本栈自身进程（自身/祖先链，绝不能杀）：多半是
                # 迁移目标撞上了本版本活跃使用的文件——点名占用者后中止。
                holders = ", ".join(f"{name or 'unknown'}(pid {pid})" for pid, name in lockers)
                logger.error(
                    "[Migration] file locked by this application stack itself: %s (%s)",
                    exc.filename, holders,
                )
                raise WorkspaceMigrationError(
                    f"workspace file is held open by this application stack itself "
                    f"({holders}): {exc.filename}——迁移不得移动本版本正在写入的文件"
                ) from exc
            killed = False
            for pid, name in victims:
                logger.warning(
                    "[Migration] killed occupier of %s: %s (pid %d)",
                    exc.filename, name or "unknown", pid,
                )
                killed = _win32_kill_process_tree(pid, name) or killed
            if not killed:
                time.sleep(0.5 * (attempt + 1))
                continue
            time.sleep(0.3)
    raise AssertionError("unreachable")  # pragma: no cover


def _shutil_move_locked(old: Path, new: Path) -> None:
    """shutil.move with Windows lock-release retry."""
    _with_windows_lock_release([old, new], lambda: shutil.move(str(old), str(new)))


def _unlink_locked(path: Path) -> None:
    """unlink with Windows lock-release retry."""
    _with_windows_lock_release([path], path.unlink)


def _rmdir_locked(path: Path) -> None:
    """rmdir with Windows lock-release retry."""
    _with_windows_lock_release([path], path.rmdir)


def is_migration_link(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or (
        os.name == "nt" and getattr(info, "st_reparse_tag", None) == stat.IO_REPARSE_TAG_MOUNT_POINT
    )


def _same_migration_path(old: Path, new: Path) -> bool:
    try:
        return old.samefile(new)
    except FileNotFoundError:
        return False


def _migrate_absorb_file(old: Path, new: Path) -> None:
    """迁移归并的文件级处理：目标不存在剪切；同名同内容剪源；同名异内容源
    改名 ``.migrated`` 备份（正本不覆盖，不静默丢数据）。
    """
    if is_migration_link(old) or is_migration_link(new) or _same_migration_path(old, new):
        return
    if not new.exists():
        new.parent.mkdir(parents=True, exist_ok=True)
        try:
            _shutil_move_locked(old, new)
        except FileNotFoundError:
            pass
        return
    try:
        is_duplicate = (
            old.stat().st_size == new.stat().st_size
            and old.stat().st_size <= 32 * 1024 * 1024
            and old.read_bytes() == new.read_bytes()
        )
    except OSError:
        is_duplicate = False
    if is_duplicate:
        _unlink_locked(old)
        return
    migrated = new.with_name(f"{new.name}.migrated")
    index = 1
    while migrated.exists():
        index += 1
        migrated = new.with_name(f"{new.name}.migrated.{index}")
    new.parent.mkdir(parents=True, exist_ok=True)
    _shutil_move_locked(old, migrated)


def _migrate_absorb(old: Path, new: Path) -> None:
    """把 old 递归归并进 new（目录对目录；文件/符号链接按文件处理）。

    场景：目标骨架已先行建立（prepare_workspace 播种 / 并发部分迁移 / 上次
    迁移中断）时，``_move_if_absent`` 不能整体剪切——递归归并保证老数据
    合入新位置，避免幂等跳过导致数据永久滞留老布局。
    """
    if is_migration_link(old) or is_migration_link(new):
        return
    if old.is_dir() and new.is_dir():
        if _same_migration_path(old, new):
            return
        for entry in sorted(old.iterdir()):
            _migrate_absorb(entry, new / entry.name)
        try:
            remaining = list(old.iterdir())
        except OSError:
            return
        if not remaining:
            try:
                old.rmdir()
            except OSError:
                pass
        elif all(
            is_migration_link(entry) and _link_within_profile(entry, get_profile_data_dir())
            for entry in remaining
        ):
            # 剩余全部为迁移期创建、指向 profile 的兼容链接（目标已就位）：
            # 清掉空壳树，老位置才能被 compat 链接整体替换（解决纯链接
            # 残留导致的每次启动重复清场死锁）
            for entry in remaining:
                _unlink_locked(entry)
            try:
                old.rmdir()
            except OSError:
                pass
        return
    _migrate_absorb_file(old, new)


def _move_if_absent(old: Path, new: Path) -> None:
    """
    源路径存在时将其搬迁到目标位置（幂等 + 归并）。

    - 源或目标是链接（symlink/Windows 目录联接）→ 静默跳过；
    - 目标不存在 → 整体剪切（rename）；
    - 目标已存在（骨架先行 / 并发部分迁移 / 上次迁移中断）→ 递归归并：
      正本不覆盖，同名异内容源改名 ``.migrated`` 备份，源侧空树剪除——
      骨架先建时老数据不滞留老布局。并发进程抢先搬迁视为对方获胜。
    """
    if is_migration_link(old) or is_migration_link(new):
        return
    if not old.exists():
        return
    if new.exists():
        _migrate_absorb(old, new)
        return
    new.parent.mkdir(parents=True, exist_ok=True)
    try:
        _shutil_move_locked(old, new)
    except FileNotFoundError:
        pass


def migrate_profile_data_root_layout() -> None:
    """
    一次性迁移到 profile 布局。

    旧布局 → 新布局（业务数据收敛 ``profile/``，系统数据保持数据根原位），
    幂等 + 归并：目标不存在整体剪切；目标已存在（骨架先行 / 上次迁移中断 /
    并发部分迁移）递归归并，正本不覆盖，同名异内容源改名 ``.migrated`` 备份，
    可安全重复调用。覆盖两类起点：
    - 个人版旧数据根（config/runtime_state、agent/、application_plugins/、
      .agent_teams/、.agent_history/ 平铺在数据根；.trace 保持数据根原位
      不迁移——SQLite WAL 不上共享卷）；
    - 更早期商用布局（workspace/ 内含 agent、sessions 等）。

    迁移完成后创建老路径 → 新目录的兼容目录链接（见
    ``_ensure_legacy_compat_dir_links``），支撑已商用老版本对老目录的访问。
    数据零丢失：Windows 先强杀占用数据的进程（如仍在运行的老版本）；
    任一步骤失败即报错并抛出 :class:`WorkspaceMigrationError`
    由入口中止启动——绝不带病启动导致用户页面配置整体缺失。迁移幂等，
    修复外部条件后重启自动续跑。
    """

    from jiuwenswarm.enterprise.edition import is_enterprise

    if is_enterprise():
        # 企业版：容器弹性伸缩、无就地升级，数据卷由部署工具/运维迁移，
        # 代码不自迁移也不建兼容链接；个人版本机升级场景正常执行。
        return

    from jiuwenswarm.common.windows_upgrade_config import is_windows_uninstall_helper

    if is_windows_uninstall_helper():
        # 卸载助手（外部 CLI 配置重置/Office 加载项注销）不迁移数据根：卸载
        # 上下文迁移无意义，且可能因兼容链接遍历失败阻断卸载（Win11 24H2
        # 对不受信任装入点的防护，WinError 448）。
        return
    global _partition_migration_done
    if _partition_migration_done:
        return
    root = get_user_workspace_dir()
    if not root.is_dir():
        # 数据根尚不存在（首次安装）：无旧布局数据可迁移，也无需清场
        _partition_migration_done = True
        return
    lock_path = root / _MIGRATION_LOCK_FILENAME
    try:
        with portalocker.Lock(str(lock_path), timeout=300):
            if _partition_migration_done:
                return
            _partition_migration_done = True
            try:
                _do_migrate_profile_data_root_layout()
            except WorkspaceMigrationError:
                _partition_migration_done = False
                raise
            except Exception as exc:  # noqa: BLE001
                _partition_migration_done = False
                logger.critical(
                    "workspace profile migration failed; aborting startup instead of"
                    " continuing with a degraded layout",
                    exc_info=True,
                )
                raise WorkspaceMigrationError(f"workspace profile migration failed: {exc}") from exc
    except portalocker.exceptions.LockException as exc:
        raise WorkspaceMigrationError(
            f"workspace migration lock {lock_path} timed out"
            f" (another process may still be migrating): {exc}"
        ) from exc


def _link_within_profile(link: Path, profile: Path) -> bool:
    """Return whether link resolves into the profile tree（迁移期兼容链接）。

    只有指向 profile 侧的链接才是迁移自己创建的兼容链接，可随空壳树清场；
    用户自建的指向外部的链接是用户数据，必须保留。
    """
    try:
        resolved = link.resolve()
        profile_resolved = profile.resolve()
    except OSError:
        return False
    return resolved == profile_resolved or profile_resolved in resolved.parents


def _do_migrate_profile_data_root_layout() -> None:
    root = get_user_workspace_dir()

    # Windows 迁移前置（数据零丢失，均在搬动任何数据之前执行）：
    # 清场——结束仍占用数据根的其他进程（如后台运行的老版本）。
    # 兼容链接为目录 Junction，创建无需符号链接特权，标准用户零提权可完成。
    _win32_release_workspace_locks(root)

    _remove_stale_log_compat_links(root)
    # 旧平铺 .checkpoint 搬运（幂等）先于 profile 搬迁执行
    _migrate_legacy_checkpoint_and_logs()

    profile = get_profile_data_dir()
    if not root.exists():
        return

    def _move(old: Path, new: Path) -> None:
        _move_if_absent(old, new)

    # 迁移辅助：目录递归归并与空树剪除（symlink/junction 均视为兼容链接，
    # 跳过）。

    def _prune_empty_tree(top: Path) -> None:
        if is_migration_link(top) or not top.is_dir():
            return
        # 尽力而为：任一目录剪除失败（如并发写入）即放弃本轮，
        # 迁移幂等，下次启动重试
        try:
            for child in top.iterdir():
                if is_migration_link(child) and _link_within_profile(child, profile):
                    # 迁移期创建的兼容链接（目标已收敛 profile 侧）：随空壳树
                    # 一并清场，老位置才能被 compat 链接整体替换
                    _unlink_locked(child)
                else:
                    _prune_empty_tree(child)
            if not any(top.iterdir()):
                _rmdir_locked(top)
        except OSError:
            pass

    def _absorb_tree(old: Path, new: Path) -> None:
        if is_migration_link(old) or is_migration_link(new):
            return
        if not old.is_dir() or _same_migration_path(old, new):
            return
        for entry in sorted(old.iterdir()):
            _move_if_absent(entry, new / entry.name)
        _prune_empty_tree(old)

    # 1) 会话运行态：历史位置（electron 散落态与 config/runtime_state）
    #    → profile/runtime_state（目标已存在时跳过，正本不覆盖）。
    #    落位固定 zone 级（迁移期无租户上下文，不得用 get_runtime_state_dir——
    #    其企业版未绑定态落默认租户根，会破坏幂等）；与
    #    ensure_config_runtime_state_compat_link 的链目标严格配对。
    _move(root / "runtime_state", profile / "runtime_state")
    _move(root / "config" / "runtime_state", profile / "runtime_state")
    # 吸收后可能残留空目录（上次迁移中断 / 剪除失败 / 并发窗口）：剪除空树。
    # 老位置只要存在真实目录（哪怕空壳），compat 链接建链判定都会按
    # "老位置仍是真实路径" 跳过，链接永远建不上，降级即触发老版本冲突检查。
    _prune_empty_tree(root / "runtime_state")
    _prune_empty_tree(root / "config" / "runtime_state")

    # 2) 业务态：agent/、application_plugins/、团队库、观测轨迹、工具历史
    #    → profile/ 对应位置；agent 子树落个人版工作空间下。
    _move(root / "agent", profile / "agent")
    _move(root / "application_plugins", profile / "application_plugins")
    _move(root / ".agent_teams", profile / ".agent_teams")
    # .agent_history（文件工具操作审计）按工作空间根隔离：
    # 个人版 → profile/.agent_history；企业版租户随 profile_{tk}
    # 整树迁入，无需单独处理。
    _move(root / ".agent_history", profile / ".agent_history")

    # 2.2) zone 级散落业务项（不按租户隔离）：既有版本写在数据根、新方案挂在
    #      get_workspace_root_dir()（工作空间根）下的业务数据 → profile/ 同名。
    #      （这些目录/文件由既有版本按需创建，老环境存在则搬迁。）
    for name in ("agents", "designer", "sub_agents",
                 "teams", "apps", "app_market"):
        _move(root / name, profile / name)
    _move(root / "rsi", profile / "rsi")
    _move(root / "tasks", profile / "tasks")
    _move(root / "jiuwenmate", profile / "jiuwenmate")
    _move(root / "cli_trusted_dirs_state.json", profile / "cli_trusted_dirs_state.json")
    _move(root / _PERSONAL_CONTEXT_DIR_NAME, get_personal_context_dir())

    # 2.3) 旧 symphony 子目录搬入新版 runtime/ 根（agent 树迁入后执行）：
    #      agent/workspace/symphony/graph → symphony/runtime/graph。
    #      新版默认 storage.artifact_root = symphony/runtime
    #      （de8b221aa 适配 openjiuwen.symphony 接口引入）；不搬则图谱工件
    #      停在老位置、新版按 runtime/graph 读取为空。
    _migrate_legacy_symphony_layout()

    # 2.1) 企业版旧租户根：<root>/workspace_{tk} → profile/profile_{tk}
    #      （旧目录名 workspace_{tk} 在新方案下更名 profile_{tk}）
    for entry in sorted(root.glob("workspace_*")):
        if entry.is_dir() and not is_migration_link(entry):
            tenant_part = entry.name[len("workspace_"):]
            tenant_root = profile / (_ENTERPRISE_TENANT_DIR_PREFIX + tenant_part)
            _move(entry, tenant_root)
            # 租户内遗留运行态（workspace_{tk}/config/runtime_state）→ 租户根 runtime_state
            legacy_rs = tenant_root / "config" / "runtime_state"
            if legacy_rs.is_dir() and not is_migration_link(legacy_rs):
                _absorb_tree(legacy_rs, tenant_root / "runtime_state")
                _prune_empty_tree(legacy_rs)

    # 3) 更早期商用布局：workspace/ 内 agent、sessions 等平铺项
    #    吸收进 profile/（同名目录递归归并；agent/ 即新方案的 agent 根）。
    stray_workspace = root / "workspace"
    if stray_workspace.is_dir() and not is_migration_link(stray_workspace):
        for entry in sorted(stray_workspace.iterdir()):
            _absorb_tree(entry, profile / entry.name)
        _prune_empty_tree(stray_workspace)

    # 5) 老路径兼容目录链接（降级兼容，见 _ensure_legacy_compat_dir_links）
    # runtime_state 兼容链目标位先行确保：全新安装（无任何 legacy 数据、目标
    # 尚未建立）也必须建链，否则任意时点降级后老版本写入将分叉到数据根并
    # 触发老版本别名冲突检查拒绝启动。
    (profile / "runtime_state").mkdir(parents=True, exist_ok=True)
    _ensure_legacy_compat_dir_links(root)


def _migrate_legacy_checkpoint_and_logs() -> None:
    """
    迁移更早期平铺在数据根的 ``.checkpoint``。

    - ``.checkpoint``（业务态）→ ``profile/agent/``

    旧日志（数据根下的 ``.logs``、``agent\\.logs``）不搬迁，留在原来的位置。
    幂等：仅当旧路径存在且新路径不存在时搬迁；先于 profile 整体搬迁执行。
    """

    global _legacy_migration_done
    if _legacy_migration_done:
        return
    _legacy_migration_done = True

    workspace = get_user_workspace_dir()
    _move_if_absent(workspace / ".checkpoint", get_checkpoint_dir())


def _migrate_legacy_symphony_layout() -> None:
    """把旧版 ``agent/workspace/symphony/`` 子目录搬入新版 ``runtime/`` 根（幂等）。

    v0.2.9 的技能图谱工件存放在 ``agent/workspace/symphony/graph``（随 §2 的
    agent 树迁入 profile），新版默认 ``storage.artifact_root`` 是
    ``get_symphony_dir()/"runtime"``（de8b221aa 适配 openjiuwen.symphony
    引入），图谱面板按 ``symphony/runtime/graph`` 读取——不搬则工件滞留
    老位置。工件格式（``current.json`` + ``versions/<v>/``）两版兼容，
    整体剪切即可；``skill_retrieval`` 等其他旧子目录一并搬移。
    - 构建日志按新布局归位 ``symphony/runtime_jobs/graph/build_log.jsonl``；
    - 搬移后在老位置留 ``symphony/<name> -> runtime/<name>`` 兼容链接，
      回滚老版本经 agent 兼容链访问时读写不断；
    - ``runtime/`` 下已有同名目录（新版本已重建）时走归并：新工件为正本
      不覆盖，旧工件 ``.migrated`` 备份。
    注意：本步骤只保证工件位置正确；Core 的 orchestration 开关门禁与
    ``runtime.json`` 集合绑定由技能图谱读取侧负责（数据零丢失不受影响）。
    """
    symphony_dir = get_symphony_dir()
    if not symphony_dir.is_dir():
        return
    runtime_root = symphony_dir / "runtime"
    try:
        children = list(symphony_dir.iterdir())
    except OSError:
        return
    for child in sorted(children):
        if child.name in ("runtime", "runtime_jobs"):
            continue
        try:
            if is_migration_link(child):
                continue
            if not (child.is_dir() or child.is_file()):
                continue
        except OSError:
            continue
        was_dir = child.is_dir()
        _move_if_absent(child, runtime_root / child.name)
        if not was_dir:
            # 文件级条目不出链：Junction 仅支持目录（与散落状态文件的取舍
            # 一致），runtime/ 下内容经 agent 兼容链可达；判定须在搬移前做
            continue
        # 老路径兼容链接（回滚后老版本沿 agent 兼容链读写同一份数据）
        _ensure_compat_dir_link(symphony_dir / child.name, Path("runtime") / child.name)
    # 旧构建日志在 graph/ 内；新布局挂在 runtime_jobs/graph/ 下
    moved_log = runtime_root / "graph" / "build_log.jsonl"
    if moved_log.is_file():
        _move_if_absent(moved_log, symphony_dir / "runtime_jobs" / "graph" / "build_log.jsonl")


_LEGACY_COMPAT_LINKS = (
    # (数据根上的老路径, 相对数据根的新目标)；目标存在才建链。
    # 仅目录：Windows Junction 无法为文件出链。
    ("workspace", Path(_PROFILE_DIR_NAME)),
    ("agent", Path(_PROFILE_DIR_NAME) / "agent"),
    ("application_plugins", Path(_PROFILE_DIR_NAME) / "application_plugins"),
    (".agent_teams", Path(_PROFILE_DIR_NAME) / ".agent_teams"),
    (".agent_history", Path(_PROFILE_DIR_NAME) / ".agent_history"),
    # 会话运行态（0.2.10 及更早：electron 壳心跳 / sideview 发现态写在数据根
    # runtime_state/；持久会话快照原在 config/runtime_state，同样迁入该目标）。
    # 缺链则降级后老版本写入分叉到数据根，并触发老版本的 profile 别名冲突检查
    # （"Conflicting personal layout"）拒绝启动。
    ("runtime_state", Path(_PROFILE_DIR_NAME) / "runtime_state"),
    # §2.2 散落业务目录：迁移剪切进 profile/ 后，回滚老版本按老路径读写
    # 同一份数据（rsi/tasks/jiuwenmate 等与上面五大项同等对待，缺链则
    # 回滚后页面读空、新写入分叉到数据根）。散落 sqlite/json 状态文件
    # 不在本清单：其真实落点均在 agent 树内（session_messages/
    # voice-agent-tasks/organization-owner-inbox 在 agent/ 下，
    # recommendation.db/cli_trusted_dirs_state.json 在 agent/workspace/
    # 下），随 agent 整树迁移、回滚经 agent 链读写同一份文件，无分叉，
    # 无需根级出链；若出现同名异内容残留，归并以 ``.migrated`` 备份
    # 隔离、不自动合并（正本保护优先）。
    ("rsi", Path(_PROFILE_DIR_NAME) / "rsi"),
    ("agents", Path(_PROFILE_DIR_NAME) / "agents"),
    ("designer", Path(_PROFILE_DIR_NAME) / "designer"),
    ("sub_agents", Path(_PROFILE_DIR_NAME) / "sub_agents"),
    ("teams", Path(_PROFILE_DIR_NAME) / "teams"),
    ("apps", Path(_PROFILE_DIR_NAME) / "apps"),
    ("app_market", Path(_PROFILE_DIR_NAME) / "app_market"),
    ("tasks", Path(_PROFILE_DIR_NAME) / "tasks"),
    ("jiuwenmate", Path(_PROFILE_DIR_NAME) / "jiuwenmate"),
    (".personal_context", Path(_PROFILE_DIR_NAME) / ".personal_context"),
)


# --- 兼容链接 ---
def _ensure_legacy_compat_dir_links(workspace_dir: Path, *, require_target: bool = True) -> None:
    """
    按老路径创建指向 profile 新目录的兼容目录链接（降级/回滚兼容）。

    个人版安装新版本运行一段时间后回滚老版本：业务数据已剪切进 profile/，
    老版本仍按数据根平铺路径读写——在老位置放目录链接（Windows Junction、
    POSIX 符号链接），使新老两条路径指向同一份数据，回滚后老版本继续
    读写新数据不丢不断。规则：
    - 老位置存在真实目录/文件 → 不动（迁移未完成，链接会遮蔽数据）；
    - 老位置已是链接 → 仅在指向不一致时替换；
    - Windows Junction 创建无需 SeCreateSymbolicLinkPrivilege，标准用户
      零提权；建链失败按数据零丢失原则报错中止，不静默降级；
    - ``require_target=False``（prepare_workspace 新初始化路径）：目标目录尚
      未创建也建链（必要时先建空目录），悬挂链接由老版本首次写入时填实。
    config/runtime_state 的兼容链单独处理（config 本体保持真实目录，
    仅 runtime_state 子目录出链），见 ensure_config_runtime_state_compat_link。
    """

    profile = workspace_dir / _PROFILE_DIR_NAME
    if not profile.is_dir():
        if require_target:
            return
        profile.mkdir(parents=True, exist_ok=True)
    for old_name, target in _LEGACY_COMPAT_LINKS:
        tgt = workspace_dir / target
        if not tgt.is_dir():
            if require_target:
                continue
            tgt.mkdir(parents=True, exist_ok=True)
        _ensure_compat_dir_link(workspace_dir / old_name, target)
    ensure_config_runtime_state_compat_link(workspace_dir, require_target=require_target)


# 旧版本为日志建的三条兼容链接（相对数据根）。日志改按服务分目录后不再创建，
# 启动时把还留着的链接删掉；旧日志文件留在原来的位置。
_STALE_LOG_COMPAT_LINKS = (
    Path(_PROFILE_DIR_NAME) / "agent" / ".logs",
    Path(_PROFILE_DIR_NAME) / "agent" / "process_cli_logs",
    Path("logs") / "logs",
)


def _remove_stale_log_compat_links(root: Path) -> None:
    """
    删除旧版本留下的日志兼容链接。

    只删链接本身：这些位置上如果是真实的目录或文件，那是旧数据，不动。
    Windows 上的目录联接必须用 ``os.rmdir`` 删，递归删除目录会把它指向的
    目录里的文件一起删掉。
    """
    for relative in _STALE_LOG_COMPAT_LINKS:
        link = root / relative
        try:
            if not is_migration_link(link):
                continue
            if stat.S_ISDIR(link.lstat().st_mode):
                os.rmdir(link)
            else:
                os.unlink(link)
        except OSError as exc:
            logger.warning("[Compat] could not remove stale log link %s: %s", link, exc)
            continue
        logger.info("[Compat] removed stale log compat link: %s", link)


def _is_win32_junction(path: Path) -> bool:
    """Return whether path is an NTFS junction（目录挂载点 reparse point）。

    ``Path.is_symlink()`` 对 junction 恒为 False，须按 reparse tag 区分；
    判定方式与 ``is_migration_link`` 一致。
    """
    if os.name != "nt":
        return False
    try:
        info = path.lstat()
    except OSError:
        return False
    return getattr(info, "st_reparse_tag", None) == stat.IO_REPARSE_TAG_MOUNT_POINT


def _remove_dir_link(path: Path) -> None:
    """Remove a directory link itself（junction/symlink），never its target."""
    if _is_win32_junction(path):
        os.rmdir(path)  # junction 是目录 reparse point：rmdir 仅删链接本身
    else:
        path.unlink()


def _record_link_creation(link: Path, target_abs: Path, link_type: str) -> None:
    """把链接创建信息追加到 ``logs/link_inventory.txt``（路径从数据根起记，含数据根锚段）.

    背景：
    - 客户/测试把 ``.jiuwenswarm`` 打成 Zip 包送开发重现问题时，Zip 归档会把
      junction/symlink 展平成普通目录，链接拓扑随之丢失。
    - 这份清单位于 ``logs/`` 下，会随包一起带回来，开发侧据此还原打包时的链接布局。

    记录约定：
    - 路径从数据根自身开始，保留数据根名字本身作为锚段（通常是 ``.jiuwenswarm``）；
      锚段之前的客户目录一律不落盘，避免暴露客户目录信息。
    - 链接目标约定始终在数据根内；解析到数据根之外（含 Windows 跨盘符）即属异常：
      记作 ``(external)`` 并打 warning 日志。

    失败处理：
    - 记录失败一律吞掉，诊断绝不能破坏链接创建或迁移。
    """
    try:
        from datetime import datetime, timezone

        root = get_user_workspace_dir()
        real_root = root.resolve()

        def _rel(path: Path) -> str:
            canonical = Path(os.path.realpath(path.parent)) / path.name
            try:
                rel = os.path.relpath(str(canonical), str(real_root))
            except ValueError:
                # Windows 上目标与数据根不同盘符时 relpath 会抛 ValueError，视为数据根之外
                rel = None
            if rel is None or rel == ".." or rel.startswith(".." + os.sep):
                # 约定链接目标总在数据根内；外部即异常，warning 留痕并标记 (external)
                logger.warning(
                    "[Compat] link path resolves outside the data root: %s", path
                )
                return "(external)"
            return f"{root.name}/{rel.replace(os.sep, '/')}"

        line_format = "{0:<20} | {1:<8} | {2} -> {3}\n"
        line = line_format.format(
            datetime.now(tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ"),
            link_type,
            _rel(link),
            _rel(target_abs),
        )
        inventory = get_logs_dir() / "link_inventory.txt"
        inventory.parent.mkdir(parents=True, exist_ok=True)
        first = not inventory.exists()
        with portalocker.Lock(str(inventory), mode="a", timeout=2) as stream:
            if first:
                # 列名行与数据行共用同一格式串：前两列固定 20/8 列宽，天然左对齐
                stream.write(line_format.format("timestamp", "type", "link", "target"))
            stream.write(line)
    except Exception:  # noqa: BLE001 - diagnostics must never break migration
        logger.debug("link inventory record failed", exc_info=True)


def _ensure_compat_dir_link(link: Path, target: Path) -> None:
    """
    幂等创建/校正目录兼容链接：已指向目标则跳过，真实路径绝不覆盖。

    仅支持目录目标（Windows 用 Junction、POSIX 用符号链接；Junction 无法
    为文件出链，散落 sqlite/json 状态文件不再出链）。Windows Junction 经
    ``_winapi.CreateJunction`` 创建——不经 SeCreateSymbolicLinkPrivilege，
    标准用户零提权即可建链（无 UAC 弹窗），也不受 Win11 24H2+ 对"不受信任
    挂载点"（非提升令牌创建的符号链接）防护的拦截；Junction 目标须为已
    存在的绝对目录路径。POSIX 保持相对符号链接。替换旧链：POSIX 采用
    "临时名先行"两步换入（先在临时名下建新链，成功后才换入，避免先
    unlink 旧链再建新链失败导致老路径链接丢失）；Windows 目录链接不能经
    ``replace`` 换入，改为删旧原位重建，失败即报错中止（迁移幂等，下次
    启动重试）。建链失败一律抛 :class:`WorkspaceMigrationError`
    （数据零丢失：兼容链接缺失会让回滚后的老版本读写不到新数据，不允许
    静默降级）。
    """
    target_abs = (link.parent / target).resolve()
    if not target_abs.is_dir():
        # 仅目录契约（Windows Junction 无法为文件出链）：调用方传文件目标
        # 属编程错误，fail loud 而非静默生成按目录语义解析失败的坏挂载点
        raise WorkspaceMigrationError(
            f"compat link target is not a directory: {target_abs}"
        )

    def _points_to_target() -> bool:
        try:
            return bool(link.exists()) and link.resolve() == target_abs
        except OSError:
            return False

    if _points_to_target():
        return

    if sys.platform == "win32":
        if _is_win32_junction(link) or link.is_symlink():
            # 悬挂/错链的旧链接：删除链接本身（不动目标数据）后原位重建；
            # 老版本创建的符号链接也因此平滑升级为 Junction
            try:
                _remove_dir_link(link)
            except OSError as exc:
                raise WorkspaceMigrationError(
                    f"failed to remove stale compat link {link}: {exc}"
                ) from exc
        elif link.exists():
            # 老位置仍是真实路径：迁移未完成，链接会遮蔽数据
            return
        try:
            _winapi.CreateJunction(str(target_abs), str(link))
            logger.info("[Compat] linked legacy path: %s -> %s", link, target)
            _record_link_creation(link, target_abs, "junction")
        except (OSError, ValueError) as exc:
            raise WorkspaceMigrationError(
                f"failed to create compat junction {link} -> {target}: {exc}"
            ) from exc
        return

    # POSIX：符号链接两步换入（staged 建成后才替换，防止旧链丢失）
    if link.is_symlink():
        staged = link.with_name(f".{link.name}.compat-new")
        if staged.is_symlink():
            try:
                staged.unlink()
            except OSError as exc:
                raise WorkspaceMigrationError(
                    f"failed to clean stale staged compat link {staged}: {exc}"
                ) from exc
        elif staged.exists():
            # 临时名被真实路径占用（异常残留）：不动它，放弃本次校正
            return
        try:
            staged.symlink_to(target, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            raise WorkspaceMigrationError(
                f"failed to create staged compat link {staged} -> {target}: {exc}"
            ) from exc
        try:
            link.unlink()
        except OSError as exc:
            try:
                staged.unlink()
            except OSError:
                pass
            raise WorkspaceMigrationError(
                f"failed to replace stale compat link {link}: {exc}"
            ) from exc
        try:
            staged.replace(link)
        except OSError as exc:
            raise WorkspaceMigrationError(
                f"failed to swap in staged compat link {link}: {exc}"
            ) from exc
        _record_link_creation(link, target_abs, "symlink")
    elif link.exists():
        # 老位置仍是真实路径：迁移未完成，链接会遮蔽数据
        return
    else:
        try:
            link.symlink_to(target, target_is_directory=True)
            logger.info("[Compat] linked legacy path: %s -> %s", link, target)
            _record_link_creation(link, target_abs, "symlink")
        except (OSError, NotImplementedError) as exc:
            raise WorkspaceMigrationError(
                f"failed to create compat link {link} -> {target}: {exc}"
            ) from exc


def ensure_config_runtime_state_compat_link(workspace_dir: Path, *, require_target: bool = True) -> None:
    """
    config/runtime_state → profile/runtime_state 兼容链接。

    会话运行态快照迁移到 profile/runtime_state（跨 Pod 共享）；config 目录
    本体保持真实目录不迁移（业务配置不共享），仅 runtime_state 子目录出链，
    兼容按 <root>/config/runtime_state 定位的旧版本与外部脚本。
    链目标固定 zone 级、与迁移 §1 落位配对；运行期读写走
    get_runtime_state_dir()（个人版与本链目标一致，企业版随租户绑定落
    profile_{tk}，不经本链）。
    企业版不建兼容链接（容器弹性伸缩、无就地升级，数据卷由部署工具/运维
    管理），与 migrate_profile_data_root_layout 的企业版语义对齐；企业版
    worker 无 READY=1 时也会经 prepare_runtime_workspace 调到本函数，须避免
    在共享卷上无锁并发建链。
    """

    from jiuwenswarm.enterprise.edition import is_enterprise

    if is_enterprise():
        return

    profile_state = workspace_dir / _PROFILE_DIR_NAME / "runtime_state"
    profile_state.mkdir(parents=True, exist_ok=True)
    config_dir = workspace_dir / "config"
    if config_dir.is_dir() and not is_migration_link(config_dir):
        config_dir.mkdir(parents=True, exist_ok=True)
        _ensure_compat_dir_link(
            config_dir / "runtime_state",
            Path("..") / _PROFILE_DIR_NAME / "runtime_state",
        )


__all__ = [
    "WorkspaceMigrationError",
    "ensure_config_runtime_state_compat_link",
    "get_agent_history_dir",
    "get_agent_home_dir",
    "get_app_market_dir",
    "get_application_plugins_dir",
    "get_worker_logs_dir",
    "get_video_logs_dir",
    "get_async_dump_dir",
    "get_channel_logs_dir",
    "get_launcher_logs_dir",
    "get_server_logs_dir",
    "get_agent_memory_dir",
    "get_agent_root_dir",
    "get_agent_sessions_dir",
    "get_agent_skills_dir",
    "get_project_skills_dirs",
    "get_agent_teams_dir",
    "get_agent_workspace_dir",
    "get_builtin_skills_dir",
    "get_checkpoint_dir",
    "get_config_dir",
    "get_config_file",
    "get_cron_jobs_path",
    "get_default_project_session_workspace_dir",
    "get_default_project_workspace_dir",
    "get_deepagent_agent_md_path",
    "get_deepagent_identity_md_path",
    "get_deepagent_messages_dir",
    "get_deepagent_soul_md_path",
    "get_deepagent_todo_dir",
    "get_deepagent_user_md_path",
    "get_env_file",
    "get_gateway_config_dir",
    "get_gateway_config_file",
    "get_gateway_config_template",
    "get_gateway_log_dir",
    "get_heartbeat_jobs_path",
    "get_interactions_dir",
    "get_logs_dir",
    "get_jiuwenmate_dir",
    "get_designer_dir",
    "get_extension_data_dir",
    "get_builtin_extension_pkgs_dir",
    "get_extension_pkgs_dir",
    "get_extensions_dir",
    "get_jiuwenmate_dir",
    "get_lifecycle_dir",
    "get_market_apps_dir",
    "get_personal_context_dir",
    "get_rsi_dir",
    "get_sub_agents_dir",
    "get_symphony_dir",
    "get_teams_dir",
    "get_user_agents_dir",
    "get_profile_data_dir",
    "get_root_dir",
    "get_runtime_dir",
    "get_run_dir",
    "get_runtime_state_dir",
    "get_trace_dir",
    "get_updates_dir",
    "get_runtime_state_path",
    "get_user_home",
    "get_user_workspace_dir",
    "get_workspace_dir",
    "resolve_mcp_workspace_dir",
    "get_workspace_root_dir",
    "get_xy_tmp_dir",
    "find_config_template_path",
    "find_package_root",
    "is_migration_link",
    "migrate_profile_data_root_layout",
    "reset_path_caches",
    "set_user_home",
]

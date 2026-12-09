# coding: utf-8
"""agent-core spawn 出口剥离 Track B 业务键。

agent-core 组装子进程环境的已知出口有两条：
1. ``OperationUtils.prepare_environment``（``os.environ.copy()`` + custom_env）：
   ShellOperation/CodeOperation 全部 spawn 点的汇聚处；
2. worktree 的 ``_git_env``（``os.environ.copy()`` + git 凭证提示抑制）：WorktreeRail
   全部 git 子进程（``git worktree add`` 会执行仓库侧 post-checkout 钩子，env
   泄露面与 bash 工具同类）。

而 deep 适配器 ``create_instance`` 每次会话都会把 config/.env 灌回 os.environ
（会话配置插值依赖，不可删），两条 pop 清理路径又是事件触发、时机随同步行为
漂移——驻留污染不可根除，改为在出口按名单剥离：无论 os.environ 何时变脏、
脏多久，交给子进程的环境里绝无 Track B 业务键（``bash -c "printenv"`` 泄露
黑名单业务键的问题）。

分层约束：剥离名单（BUSINESS_MIRROR_KEYS）是 jiuwenswarm 产品概念，agent-core
不能反向依赖，故在产品侧 patch core 的类属性/模块函数（先例：context_read_patch）。
安装 fail-soft：core 符号漂移时仅告警放弃，不阻断启动（与 task_tool_debug_patch
的 unsupported_sdk 先例一致）。

安装点：app_agentserver 启动序列 + extensions/clawee.py（yuanrong FaaS 入口，
不经 app_agentserver）的初始化链。
"""
from __future__ import annotations

import logging
from functools import lru_cache
from typing import Callable, Dict, Optional

__all__ = [
    "apply_spawn_env_strip_patch",
    "remove_spawn_env_strip_patch",
]

_logger = logging.getLogger(__name__)

_PATCHED = False
_original_prepare_environment: Optional[Callable] = None
_original_git_env: Optional[Callable] = None


@lru_cache(maxsize=1)
def _track_b_child_env_blacklist() -> frozenset[str]:
    """Track B 业务键黑名单全集（含 JIUWENCLAW_*/JIUWENSWARM_* 产品别名）。

    惰性导入 local_env_config，避免补丁模块在启动早期被 import 时拉起
    循环依赖（同 command_tools._track_b_child_env_blacklist 先例）。
    """
    from jiuwenswarm.common.local_env_config import (
        BUSINESS_MIRROR_KEYS,
        env_keys_with_product_aliases,
    )

    return env_keys_with_product_aliases(BUSINESS_MIRROR_KEYS)


def _strip_keys(env: Dict[str, str]) -> Dict[str, str]:
    """就地剥离名单键（返回原 dict，便于链式使用）。"""
    for key in _track_b_child_env_blacklist():
        env.pop(key, None)
    return env


def _prepare_environment_strip(
    custom_env: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """先按名单剥离 os.environ 驻留的 Track B 业务键，再 merge custom_env。

    与 command_tools._build_subprocess_env 完全同序（先过滤驻留副本、再 merge
    显式传入）：skill 凭证注入等显式出口恒生效（凭证键往往同时驻留于 .env，
    若先 merge 后剥离会把显式值一并误剥）；驻留值绝不外泄。
    """
    env = _strip_keys(_original_prepare_environment(None))
    if custom_env:
        env.update(custom_env)
    return env


def _git_env_strip() -> Dict[str, str]:
    """worktree ``_git_env`` 同法剥离：git 子进程环境不携带驻留业务键。"""
    return _strip_keys(_original_git_env())


def apply_spawn_env_strip_patch() -> None:
    """安装补丁（fail-soft）。重复调用无效果。"""
    global _PATCHED, _original_prepare_environment, _original_git_env
    if _PATCHED:
        return

    # 出口 1：OperationUtils.prepare_environment（ShellOperation/CodeOperation 汇聚）
    try:
        from openjiuwen.core.sys_operation.local.utils import OperationUtils

        original = getattr(OperationUtils, "prepare_environment", None)
        if callable(original):
            _original_prepare_environment = original
            setattr(OperationUtils, "prepare_environment", staticmethod(_prepare_environment_strip))
            _logger.info("[SpawnEnvStrip] patch applied at prepare_environment outlet")
        else:
            _logger.warning(
                "[SpawnEnvStrip] OperationUtils.prepare_environment not found; "
                "prepare_environment outlet is NOT stripped"
            )
    except Exception as e:  # fail-soft：core 符号漂移仅告警放弃，不阻断启动
        _logger.warning("[SpawnEnvStrip] prepare_environment patch failed: %s", e)

    # 出口 2：worktree _git_env（WorktreeRail 全部 git 子进程）
    try:
        from openjiuwen.harness.tools.worktree import git as worktree_git

        original_git = getattr(worktree_git, "_git_env", None)
        if callable(original_git):
            _original_git_env = original_git
            setattr(worktree_git, "_git_env", _git_env_strip)
            _logger.info("[SpawnEnvStrip] patch applied at worktree _git_env outlet")
        else:
            _logger.warning(
                "[SpawnEnvStrip] worktree _git_env not found; _git_env outlet is NOT stripped"
            )
    except Exception as e:  # fail-soft：同上
        _logger.warning("[SpawnEnvStrip] _git_env patch failed: %s", e)

    _PATCHED = True


def remove_spawn_env_strip_patch() -> None:
    """卸下补丁。只给单测用。"""
    global _PATCHED, _original_prepare_environment, _original_git_env
    if _original_prepare_environment is not None:
        from openjiuwen.core.sys_operation.local.utils import OperationUtils

        setattr(OperationUtils, "prepare_environment", staticmethod(_original_prepare_environment))
        _original_prepare_environment = None
    if _original_git_env is not None:
        from openjiuwen.harness.tools.worktree import git as worktree_git

        setattr(worktree_git, "_git_env", _original_git_env)
        _original_git_env = None
    _PATCHED = False

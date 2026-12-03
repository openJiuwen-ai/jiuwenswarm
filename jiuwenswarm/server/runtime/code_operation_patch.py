# coding: utf-8
"""code 工具 Python 解释器解析补丁。

openjiuwen 的 CodeOperation 用 ``sys.executable`` 执行 Python 代码。开发环境
（venv 运行）没有问题；但在冻结打包环境（麒麟/Windows 桌面包）里
``sys.executable`` 指向 GUI 主程序，导致 code 工具实际执行
``主程序 -u -c "<code>"``，命中入口脚本的兜底分支静默退出——表现为
stdout/stderr 全空、exit_code=0。

本补丁在 agent server 启动时把 CodeOperation 的 Python 执行命令替换为解析出的
真实解释器：

1. 环境变量 ``JIUWENSWARM_CODE_PYTHON`` 显式指定（优先级最高）；
2. 非冻结环境：``sys.executable`` 就是真 Python，不动；
3. 冻结环境：随包 runtime 目录已加入 PATH（runtime/python-runtime），从 PATH
   找 ``python3`` / ``python``；都找不到则保持原样并告警。

幂等，可重复调用。
"""

from __future__ import annotations

import logging
import os
import shutil
import sys

logger = logging.getLogger("jiuwenswarm.code_operation_patch")

_PATCH_APPLIED = False

# G.CLS.11: reach the protected config dict via a name constant + getattr,
# never as a ``CodeOperation._member`` literal outside the class.
_LANG_CONFIG_ATTR = "_SUPPORT_LANGUAGE_CONFIG_DICT"


def resolve_python_executable() -> str | None:
    """解析用于执行用户代码的 Python 解释器。

    返回 None 表示非冻结环境或未找到更优候选，无需替换。
    """
    # 1. 显式环境变量
    explicit = os.environ.get("JIUWENSWARM_CODE_PYTHON", "").strip()
    if explicit:
        if os.path.isfile(explicit) or shutil.which(explicit):
            return explicit
        logger.warning(
            "[code_operation_patch] JIUWENSWARM_CODE_PYTHON=%s 不可用，继续自动解析",
            explicit,
        )

    # 2. 非冻结环境：sys.executable 就是真解释器
    if not getattr(sys, "frozen", False):
        return None

    # 3. 冻结环境：随包 runtime 已在 PATH 上。跳过 .bat/.cmd（pyenv shim 等），
    #    asyncio.create_subprocess_exec 无法直接执行批处理文件。
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found and os.path.splitext(found)[1].lower() not in (".bat", ".cmd"):
            return found

    logger.warning(
        "[code_operation_patch] 冻结环境下未在 PATH 找到 python3/python，"
        "code 工具将继续使用 sys.executable（可能误路由到主程序）"
    )
    return None


def apply_code_operation_patch() -> None:
    """替换 CodeOperation 的 Python 执行命令为真实解释器。幂等。"""
    global _PATCH_APPLIED
    if _PATCH_APPLIED:
        return

    try:
        from openjiuwen.core.sys_operation.local.code_operation import CodeOperation
    except Exception as exc:  # noqa: BLE001
        logger.warning("[code_operation_patch] 未能导入 CodeOperation，跳过补丁: %s", exc)
        return

    python_exe = resolve_python_executable()
    if python_exe is None:
        _PATCH_APPLIED = True
        return

    lang_config_dict = getattr(CodeOperation, _LANG_CONFIG_ATTR, None)
    lang_config = lang_config_dict.get("python") if isinstance(lang_config_dict, dict) else None
    if lang_config is None:
        logger.warning("[code_operation_patch] CodeOperation 不含 python 配置，跳过补丁")
        _PATCH_APPLIED = True
        return

    # Upstream stores these as lambdas in the language config; G.EXP.03
    # requires regular functions for variable assignments.
    def exec_cli(code: str) -> list:
        return [python_exe, "-u", "-c", code]

    def exec_file(path: str) -> list:
        return [python_exe, "-u", path]

    lang_config["exec_cli"] = exec_cli
    lang_config["exec_file"] = exec_file
    _PATCH_APPLIED = True
    logger.info("[code_operation_patch] code 工具 Python 解释器已替换为: %s", python_exe)

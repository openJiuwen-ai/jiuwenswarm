# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import logging
import os
import tempfile
from collections.abc import Iterable, MutableMapping
from pathlib import Path, PureWindowsPath

RUNTIME_DIR_VARS: tuple[tuple[str, str], ...] = (
    ("DEPLOY_DIR", "deploys"),
    ("DIST_DIR", "dist"),
)
_RUNTIME_SUBDIR = "openjiuwen-runtime"

_logger = logging.getLogger("jiuwenswarm.early")


def _default_candidate_roots(environ: MutableMapping[str, str]) -> list[Path]:
    roots: list[Path] = []
    try:
        roots.append(Path(tempfile.gettempdir()) / _RUNTIME_SUBDIR)
    except OSError:  # gettempdir raises FileNotFoundError when no temp dir is usable
        pass
    data_dir = (
        environ.get("JIUWENSWARM_DATA_DIR", "").strip()
        or environ.get("JIUWENCLAW_DATA_DIR", "").strip()
    )
    try:
        data_root = Path(data_dir) if data_dir else Path.home() / ".jiuwenswarm"
    except RuntimeError:  # Path.home() raises when no home directory can be determined
        return roots
    roots.append(data_root / ".runtime-tmp")
    return roots


def _needs_default(value: str) -> bool:
    value = value.strip()
    if not value:
        return True
    path = PureWindowsPath(value)
    return not path.is_absolute() and bool(path.drive or path.root)


def _try_create(root: Path, subdirs: Iterable[str]) -> bool:
    """候选根可用性判定：与显式值同一契约（mkdir + 写探测）。

    mkdir 通过≠可写（Windows ACL 拒写文件的场景 CreateDirectory 不报错），
    候选根若只做纯 mkdir 校验，回退终点仍可能落在一个不可写目录上。
    """
    return all(_is_writable_dir(root / sub) for sub in subdirs)


def _is_writable_dir(path: Path) -> bool:
    """探测目录可创建且可写：mkdir 通过后还要试写探测文件。

    Windows 上「已存在但无写权限」的目录，mkdir(exist_ok=True) 可能静默通过
    （ACL 拒绝写文件的场景 CreateDirectory 并不报错），必须实际写入一个探测
    文件才能暴露拒绝访问。BUG20261212437992 复现环境即此类：``D:\\tmp`` 已
    存在但当前用户无写权限，openjiwen_runtime Settings 在 import 期写该目录
    抛 PermissionError 炸掉 sidecar 进程（UI 呈现为 OA.05000050「服务不可用」）。
    """
    # 探测文件名带 pid：固定名会截断/删除目录内恰巧同名的既有文件
    probe = path / f".jiuwenswarm-write-probe-{os.getpid()}"
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe.write_text("", encoding="utf-8")
        return True
    except OSError:
        return False
    finally:
        try:
            probe.unlink(missing_ok=True)
        except OSError:
            pass


def ensure_runtime_work_dirs(
    environ: MutableMapping[str, str] | None = None,
    *,
    is_windows: bool | None = None,
    candidate_roots: Iterable[Path] | None = None,
) -> dict[str, str]:
    env = os.environ if environ is None else environ
    if is_windows is None:
        is_windows = os.name == "nt"
    if not is_windows:
        # On POSIX ``/tmp/...`` is a real absolute path. OHOS (read-only ``/``)
        # gets these variables from its launcher.
        return {}

    missing: list[tuple[str, str]] = []
    unwritable: set[str] = set()
    for key, sub in RUNTIME_DIR_VARS:
        value = env.get(key, "")
        if _needs_default(value):
            missing.append((key, sub))
            continue
        # 仅探测 Windows 语义下的绝对路径；普通相对路径由 openjiwen_runtime 按
        # 其项目根解析创建，在进程 cwd 试建目录既测不准又有副作用。
        if PureWindowsPath(value.strip()).is_absolute() and not _is_writable_dir(
            Path(value.strip())
        ):
            # 显式设置的绝对路径也可能不可写：openjiwen_runtime Settings 会在
            # import 期 mkdir 该目录，PermissionError 会炸掉整个 sidecar 进程
            # （BUG20261212437992：DEPLOY_DIR 指向无写权限的 D:\tmp）。这里先行
            # 拦截，改走候选根回退，让服务先起来。
            unwritable.add(key)
            missing.append((key, sub))
    if not missing:
        return {}

    roots = list(candidate_roots) if candidate_roots is not None else _default_candidate_roots(env)
    for root in roots:
        if _try_create(root, (sub for _, sub in missing)):
            applied = {key: str(root / sub) for key, sub in missing}
            for key, value in applied.items():
                original = env.get(key, "").strip()
                if not original:
                    continue
                if key in unwritable:
                    _logger.warning(
                        "[runtime_work_dirs] %s=%s 无写权限，已改用 %s；"
                        "请将该目录设置为当前用户可写的绝对路径，或修正对应环境变量后重启。",
                        key, original, value,
                    )
                else:
                    _logger.warning(
                        "[runtime_work_dirs] %s=%s 在 Windows 上不是绝对路径，会被解析到安装盘根目录，已改用 %s",
                        key, original, value,
                    )
            env.update(applied)
            return applied

    keys = " / ".join(key for key, _ in missing)
    tried = "；".join(str(r) for r in roots) or "（无可用候选）"
    _logger.error(
        "[runtime_work_dirs] 运行时工作目录不可写，智能体后端可能启动失败。已尝试：%s。"
        "请在环境变量中将 %s 设置为当前用户可写的绝对路径（例如 %%LOCALAPPDATA%%\\Temp\\%s\\deploys），"
        "或检查上述目录的磁盘权限后重启。",
        tried,
        keys,
        _RUNTIME_SUBDIR,
    )
    return {}

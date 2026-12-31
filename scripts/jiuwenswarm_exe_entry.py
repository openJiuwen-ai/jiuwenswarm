# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""PyInstaller 打包入口：根据参数分发到主应用或子命令。"""

from __future__ import annotations

import os
import sys
import ctypes
import logging
import subprocess
import traceback
from pathlib import Path

from jiuwenswarm.common._build_config import DISPLAY_NAME, ERROR_LOG_NAME
from jiuwenswarm.common.windows_upgrade_config import (
    RESTORE_CONFIG_FLAG,
    is_windows_installer_restore,
    is_windows_uninstall_helper,
)

_DESKTOP_STOP_BUNDLED_EMAIL_MCP = "--desktop-stop-bundled-email-mcp"


def _stop_bundled_email_mcp() -> int:
    """Release the bundled Node executable before Windows uninstall deletes it."""
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return 0

    import psutil

    node_path = Path(sys.executable).resolve().parent / "runtime" / "node-runtime" / "node.exe"
    entry_parts = ("node_modules", "@codefuturist", "email-mcp", "dist", "main.js")
    stopped = []
    failed = False
    for process in psutil.process_iter(["name"]):
        if (process.info["name"] or "").lower() != "node.exe":
            continue
        try:
            if Path(process.exe()) != node_path:
                continue
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        try:
            args = process.cmdline()
            # On Windows, npx launches the entry through node_modules\.bin\..
            if len(args) < 2 or Path(os.path.normcase(os.path.normpath(args[1]))).parts[-5:] != entry_parts:
                continue
            process.kill()
            stopped.append(process)
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            failed = True
    _, alive = psutil.wait_procs(stopped, timeout=3)
    return int(failed or bool(alive))


# Installer cleanup needs only the bundled Node path and must skip workspace setup.
_IS_EMAIL_MCP_CLEANUP = (
    __name__ == "__main__"
    and getattr(sys, "frozen", False)
    and os.name == "nt"
    and sys.argv[1:2] == [_DESKTOP_STOP_BUNDLED_EMAIL_MCP]
)


def _email_mcp_cleanup_exit_code() -> int:
    if len(sys.argv) != 2:
        return 2
    try:
        return _stop_bundled_email_mcp()
    except Exception:  # noqa: BLE001 - installer logs the exit code
        return 2


_ENTRY_ARGV = tuple(sys.argv)


def _dispatch_core_posix_command() -> str | None:
    """Handle Core's isolated exec helper before changing the command's cwd."""
    if os.name != "posix" or not getattr(sys, "frozen", False):
        return None
    if sys.argv[1:3] != ["-I", "-S"]:
        return None
    if len(sys.argv) < 4:
        return "Core POSIX command helper path is missing"
    requested_helper = Path(sys.argv[3])
    if requested_helper.name != "_posix_command.py":
        return None

    bundle_dir = getattr(sys, "_MEIPASS", None)
    if bundle_dir is None:
        return "Bundle directory for Core POSIX command helper is missing"
    helper = (Path(bundle_dir) / "openjiuwen/core/sys_operation" / requested_helper.name).resolve()
    if requested_helper.resolve() != helper:
        return "Unexpected path for bundled Core POSIX command helper"
    if not helper.is_file():
        return "Bundled Core POSIX command helper is missing"
    if len(sys.argv) < 5 or not sys.argv[4]:
        return "Core POSIX command helper requires an executable"

    import runpy

    sys.argv[:] = sys.argv[3:]
    runpy.run_path(str(helper), run_name="__main__")
    return "Core POSIX command helper returned without executing the command"


_CORE_POSIX_HELPER_ERROR = _dispatch_core_posix_command() if __name__ == "__main__" else None

# 调用方启动目录快照：仅在下方冻结门控块内被真实赋值（chdir 之前捕获）；非冻结
# 或特殊清理/恢复路径保持 None，冻结重入分发块据此跳过 cwd 恢复。
_ORIGINAL_CWD: str | None = None

# frozen（PyInstaller 打包）模式下，macOS 双击 .app 启动时 cwd 为 "/"，
# 导致 openjiuwen 的默认日志路径 "./logs/" 解析为 "/logs/"（只读）。
# 在任何业务 import 之前，将 cwd 切换到用户数据目录 ~/.jiuwenswarm，
# 让 openjiuwen 的相对日志路径落到 <data>/logs/，与项目其它运行时数据同根。
_CONFIGURE_FROZEN_RUNTIME = (
    getattr(sys, "frozen", False)
    and not is_windows_installer_restore()
    and not _IS_EMAIL_MCP_CLEANUP
)
if _CONFIGURE_FROZEN_RUNTIME and _CORE_POSIX_HELPER_ERROR is None:
    from jiuwenswarm.common.ptc_config import apply_ptc_bundle_marker

    apply_ptc_bundle_marker(sys.executable)

    # Skills may need to run bundled Python scripts on machines without an
    # external Python installation.  The frozen executable already supports
    # `jiuwenswarm.exe script.py ...` via the runpy branch below.
    os.environ["JIUWENSWARM_EXECUTABLE"] = str(Path(sys.executable).resolve())
    _ORIGINAL_CWD = os.getcwd()
    _data_dir_env = os.environ.get("JIUWENSWARM_DATA_DIR")
    if _data_dir_env:
        _target_cwd = Path(_data_dir_env).expanduser()
    else:
        _target_cwd = Path(os.path.expanduser("~")) / ".jiuwenswarm"
    try:
        _target_cwd.mkdir(parents=True, exist_ok=True)
        os.chdir(str(_target_cwd))
    except OSError:
        try:
            os.chdir(os.path.expanduser("~"))
        except OSError:
            pass

    # 设置 UTF-8 编码，避免 bash 操作乱码
    os.environ["PYTHONIOENCODING"] = "utf-8"
    os.environ["PYTHONUTF8"] = "1"
    if os.name == "nt":
        # Windows 控制台 UTF-8 模式
        os.environ["PYTHONLEGACYWINDOWSSTDIO"] = "utf-8"
        try:
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleCP(65001)
        except Exception:  # noqa: BLE001
            pass

    _frozen_exe_dir = Path(sys.executable).resolve().parent
    _frozen_internal_dir = Path(getattr(sys, "_MEIPASS", _frozen_exe_dir / "_internal")).resolve()
    _path_prefixes = [
        str(path)
        for path in (_frozen_exe_dir, _frozen_internal_dir)
        if path.exists()
    ]
    if _path_prefixes:
        _old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = os.pathsep.join([*_path_prefixes, _old_path] if _old_path else _path_prefixes)

    # macOS：把 .app 内置的 node-runtime/bin 前置到 PATH，使浏览器运行时
    # 优先命中内置 Node 22，用户无需单独安装 Node。入口脚本是所有冻结进程（主进程 + --desktop-run-*
    # 子进程）的共同入口，PATH 在每个进程启动时都会被前置，幂等且随子进程继承。
    if sys.platform == "darwin":
        # pywebview: Contents/MacOS/<exe>; Electron: Contents/Resources/backend/<exe>.
        _bundle_contents = next(
            (parent for parent in Path(sys.executable).resolve().parents
             if parent.name == "Contents" and parent.parent.suffix == ".app"),
            None,
        )
        _node_bin = (
            _bundle_contents / "Resources" / "node-runtime" / "bin"
            if _bundle_contents else _frozen_exe_dir / "runtime" / "node-runtime" / "bin"
        )
        if _node_bin.is_dir():
            _old_path = os.environ.get("PATH", "")
            os.environ["PATH"] = (
                f"{_node_bin}{os.pathsep}{_old_path}" if _old_path else str(_node_bin)
            )
    # Windows: prefer the Node runtime bundled by scripts/build-exe.ps1. The
    # healthy browser path invokes the packaged MCP CLI directly with node;
    # npm/npx are retained only for the prominently logged pinned fallback.
    elif os.name == "nt":
        _node_runtime = Path(sys.executable).resolve().parent / "runtime" / "node-runtime"
        if (_node_runtime / "node.exe").is_file():
            _old_path = os.environ.get("PATH", "")
            os.environ["PATH"] = (
                f"{_node_runtime}{os.pathsep}{_old_path}"
                if _old_path
                else str(_node_runtime)
            )
        # uvx-based stdio MCP servers: prefer the bundled
        # uv runtime so `uvx` resolves without a user-installed uv.
        _uv_runtime = Path(sys.executable).resolve().parent / "runtime" / "uv-runtime"
        if (_uv_runtime / "uvx.exe").is_file():
            _old_path = os.environ.get("PATH", "")
            os.environ["PATH"] = (
                f"{_uv_runtime}{os.pathsep}{_old_path}"
                if _old_path
                else str(_uv_runtime)
            )

        from jiuwenswarm.common.windows_cli_paths import configure_windows_npm_environment

        configure_windows_npm_environment()

    # Linux（麒麟 deb）：与 Windows 同约定，内置 Node 位于 <exe 目录>/runtime/node-runtime。
    # 由独立打包仓的 build-linux-deb.sh 落地（安装态布局 electron/resources/
    # backend/runtime/node-runtime/bin），浏览器技能与 MCP 子进程优先命中内置 Node 22。
    elif sys.platform.startswith("linux"):
        _node_bin = Path(sys.executable).resolve().parent / "runtime" / "node-runtime" / "bin"
        if _node_bin.is_dir():
            _old_path = os.environ.get("PATH", "")
            os.environ["PATH"] = (
                f"{_node_bin}{os.pathsep}{_old_path}" if _old_path else str(_node_bin)
            )

    # Windows: 防止 subprocess 弹出控制台窗口（console=False 编译时 git 等命令会弹出黑框）
    # Monkey-patch asyncio.create_subprocess_exec 和 subprocess.Popen，
    # 自动添加 CREATE_NO_WINDOW 标志
    if os.name == "nt":
        import asyncio

        _CREATE_NO_WINDOW = subprocess.CREATE_NO_WINDOW

        _original_create_subprocess_exec = asyncio.create_subprocess_exec

        def _patched_create_subprocess_exec(*args, creationflags=0, **kwargs):
            return _original_create_subprocess_exec(
                *args,
                creationflags=creationflags | _CREATE_NO_WINDOW,
                **kwargs,
            )

        asyncio.create_subprocess_exec = _patched_create_subprocess_exec

        _original_popen_init = subprocess.Popen.__init__

        def _patched_popen_init(self, *args, creationflags=0, **kwargs):
            _original_popen_init(self, *args, creationflags=creationflags | _CREATE_NO_WINDOW, **kwargs)

        subprocess.Popen.__init__ = _patched_popen_init

_DESKTOP_RUN_AGENT = "--desktop-run-agent"
_DESKTOP_RUN_GATEWAY = "--desktop-run-gateway"
_EXTENSION_RECOVERY_SIDECAR = "--extension-recovery-sidecar"
_DESKTOP_PREPARE_RUNTIME_WORKSPACE = "--desktop-prepare-runtime-workspace"
_DESKTOP_INSTALL_EXTERNAL_CLI = "--desktop-install-external-cli"
_DESKTOP_RESET_EXTERNAL_CLI_CONFIG = "--desktop-reset-external-cli-config"
_DESKTOP_REMOVE_OFFICE_ADDINS = "--desktop-remove-office-addins"

# 冻结体被当作解释器以 sys.executable 重入时，argv 携带的解释器开关一律剥掉：
# 冻结态没有独立的解释器配置，这些开关均为无操作；不剥掉会让后续
# script / -m / -c 分支全部失配，静默落入兜底退出。
_IGNORED_INTERPRETER_FLAGS = frozenset({"-u", "-I", "-S", "-E", "-s", "-B", "-q", "-O", "-OO"})

# 子进程 flag 集合，这些模式下需要将错误写入日志文件，
# 因为 console=False 的 PyInstaller exe 在 Windows 上无法通过 stderr 捕获错误。
_DESKTOP_INSTALL_UPDATE = "--desktop-install-update"


def _activate_external_cli_runtime_paths() -> None:
    """Expose optional CLI packages only in roles that can use them.

    Importing ``external_cli_runtime`` also imports its installer stack
    (HTTP client, certificate and locking dependencies).  The desktop shell
    and static Web server never import Claude/Codex SDKs, so doing this for
    every frozen child made their cold-start import path needlessly long.
    AgentServer executes those SDKs, so it activates the paths immediately
    before its business imports. Gateway only needs them while a user is
    configuring or installing an external CLI, where the handler activates
    them on demand.
    """
    if not getattr(sys, "frozen", False):
        return
    from jiuwenswarm.common.external_cli_runtime import activate_external_cli_runtime_paths

    activate_external_cli_runtime_paths()

_CHILD_FLAGS = {
    "--desktop-run-app",
    "--desktop-run-web",
    _DESKTOP_RUN_AGENT,
    _DESKTOP_RUN_GATEWAY,
    _EXTENSION_RECOVERY_SIDECAR,
    _DESKTOP_PREPARE_RUNTIME_WORKSPACE,
    _DESKTOP_INSTALL_EXTERNAL_CLI,
    _DESKTOP_RESET_EXTERNAL_CLI_CONFIG,
    _DESKTOP_REMOVE_OFFICE_ADDINS,
    _DESKTOP_INSTALL_UPDATE,
}

# Setup and shared-settings cleanup check these named mutexes. The legacy
# names are a stable upgrade protocol: installers using the existing AppId must
# still detect a running JiuwenSwarm process after the product rename. Every
# new frozen process holds both legacy and current names for its entire lifetime.
# The detached update helper is intentionally exempt: after the desktop process
# tree exits it must be able to launch the next installer.
_LEGACY_WINDOWS_APP_MUTEX_NAMES = (
    "JiuwenSwarm.App",
    r"Global\JiuwenSwarm.App",
)
_WINDOWS_APP_MUTEX_NAMES = (
    *_LEGACY_WINDOWS_APP_MUTEX_NAMES,
    f"{DISPLAY_NAME}.App",
    rf"Global\{DISPLAY_NAME}.App",
)
_WINDOWS_APP_MUTEX_HANDLES: list[int] = []


def _windows_app_running() -> bool:
    """Protect shared user settings when another frozen instance is still active."""
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    open_mutex = kernel32.OpenMutexW
    open_mutex.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    open_mutex.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    for name in _WINDOWS_APP_MUTEX_NAMES:
        handle = open_mutex(0x00100000, False, name)  # SYNCHRONIZE
        if handle:
            kernel32.CloseHandle(handle)
            return True
        error = ctypes.get_last_error()
        if error == 5:  # ERROR_ACCESS_DENIED: preserve shared settings across sessions.
            return True
        if error != 2:  # ERROR_FILE_NOT_FOUND
            raise ctypes.WinError(error)
    return False


def _should_hold_windows_app_mutex() -> bool:
    return (
        os.name == "nt"
        and getattr(sys, "frozen", False)
        and _DESKTOP_INSTALL_UPDATE not in sys.argv
        and _DESKTOP_INSTALL_EXTERNAL_CLI not in sys.argv
        and _DESKTOP_RESET_EXTERNAL_CLI_CONFIG not in sys.argv
        and _DESKTOP_REMOVE_OFFICE_ADDINS not in sys.argv
    )


def _acquire_windows_app_mutexes() -> None:
    """Advertise frozen Windows processes to installers and cleanup helpers."""
    if _WINDOWS_APP_MUTEX_HANDLES or not _should_hold_windows_app_mutex():
        return

    try:
        from ctypes import wintypes

        class _SecurityAttributes(ctypes.Structure):
            _fields_ = [
                ("nLength", wintypes.DWORD),
                ("lpSecurityDescriptor", wintypes.LPVOID),
                ("bInheritHandle", wintypes.BOOL),
            ]

        class _SecurityDescriptor(ctypes.Structure):
            _fields_ = [
                ("Revision", wintypes.BYTE),
                ("Sbz1", wintypes.BYTE),
                ("Control", wintypes.WORD),
                ("Owner", wintypes.LPVOID),
                ("Group", wintypes.LPVOID),
                ("Sacl", wintypes.LPVOID),
                ("Dacl", wintypes.LPVOID),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        initialize_security_descriptor = advapi32.InitializeSecurityDescriptor
        initialize_security_descriptor.argtypes = [wintypes.LPVOID, wintypes.DWORD]
        initialize_security_descriptor.restype = wintypes.BOOL
        set_security_descriptor_dacl = advapi32.SetSecurityDescriptorDacl
        set_security_descriptor_dacl.argtypes = [
            wintypes.LPVOID,
            wintypes.BOOL,
            wintypes.LPVOID,
            wintypes.BOOL,
        ]
        set_security_descriptor_dacl.restype = wintypes.BOOL
        create_mutex = kernel32.CreateMutexW
        create_mutex.argtypes = [
            ctypes.POINTER(_SecurityAttributes),
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        create_mutex.restype = wintypes.HANDLE

        # A null DACL lets an elevated uninstaller, or an uninstaller launched
        # from another user session, open the Global mutex for detection.
        security_descriptor = _SecurityDescriptor()
        security_attributes = None
        if initialize_security_descriptor(ctypes.byref(security_descriptor), 1):
            if set_security_descriptor_dacl(
                ctypes.byref(security_descriptor),
                True,
                None,
                False,
            ):
                security_attributes = _SecurityAttributes(
                    ctypes.sizeof(_SecurityAttributes),
                    ctypes.cast(
                        ctypes.pointer(security_descriptor),
                        wintypes.LPVOID,
                    ),
                    False,
                )

        security_attributes_ptr = (
            ctypes.byref(security_attributes) if security_attributes else None
        )
        for mutex_name in _WINDOWS_APP_MUTEX_NAMES:
            handle = create_mutex(security_attributes_ptr, False, mutex_name)
            if handle:
                # Intentionally keep each handle open for the process lifetime.
                # Windows closes process handles during final process teardown,
                # so Inno Setup cannot proceed while Python is still unloading
                # modules or running exit handlers.
                _WINDOWS_APP_MUTEX_HANDLES.append(int(handle))
    except (AttributeError, OSError, ValueError):
        # Mutex registration must never stop the application from starting.
        # The session-local mutex is attempted first, so it normally remains
        # available even if creation of the Global mutex is restricted.
        pass
# ── 单实例锁（在重量级 import 之前执行） ──────────────────────────
_SINGLE_INSTANCE_LOCK_FD: int | None = None


def _acquire_single_instance_lock() -> bool:
    """Try to acquire a single-instance lock.  Runs *before* any heavy imports."""
    global _SINGLE_INSTANCE_LOCK_FD
    lock_path = Path.home() / ".jiuwenswarm" / ".desktop.lock"
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, mode=0o644)
        os.set_inheritable(fd, False)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError:
                os.close(fd)
                return False
        else:
            import fcntl
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                return False
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        _SINGLE_INSTANCE_LOCK_FD = fd
        return True
    except OSError:
        return False


def _release_single_instance_lock() -> None:
    global _SINGLE_INSTANCE_LOCK_FD
    if _SINGLE_INSTANCE_LOCK_FD is None:
        return
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(_SINGLE_INSTANCE_LOCK_FD, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(_SINGLE_INSTANCE_LOCK_FD, fcntl.LOCK_UN)
        os.close(_SINGLE_INSTANCE_LOCK_FD)
    except OSError:
        pass
    _SINGLE_INSTANCE_LOCK_FD = None


def _show_already_running_message() -> None:
    msg = f"{DISPLAY_NAME} is already running. Please use the existing window."
    title = DISPLAY_NAME
    try:
        if os.name == "nt":
            ctypes.windll.user32.MessageBoxW(0, msg, title, 0x30)
        elif sys.platform == "darwin":
            import subprocess as _sp
            _sp.Popen(
                ["/usr/bin/osascript", "-e", f'display alert "{title}" message "{msg}" as informational'],
                stdout=_sp.DEVNULL,
                stderr=_sp.DEVNULL,
            )
    except Exception:  # noqa: BLE001
        pass



def _write_child_error(failure: BaseException | int) -> None:
    """将子进程的未捕获异常写入日志文件。"""
    try:
        from jiuwenswarm.common.startup_diagnostics import write_startup_failure

        write_startup_failure(failure, argv=_ENTRY_ARGV)
    except Exception:
        pass

    try:
        # The desktop error log belongs to the desktop logs: <data dir>/logs/channel/desktop. The desktop
        # shell passes where it keeps them (the location can be changed in config.yaml); without that, the
        # default location is used.
        log_dir = Path(
            os.environ.get("JIUWENSWARM_DESKTOP_LOG_DIR")
            or os.path.join(
                os.environ.get("JIUWENSWARM_DATA_DIR", Path.home() / ".jiuwenswarm"), "logs", "channel", "desktop",
            )
        )
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / ERROR_LOG_NAME
        with open(log_file, "a", encoding="utf-8", errors="replace") as f:
            f.write(f"{'=' * 60}\n")
            f.write(f"argv: {list(_ENTRY_ARGV)}\n")
            # 异常消息可能包含特殊字符，用 replace 处理编码问题
            error_type = "SystemExit" if isinstance(failure, int) else type(failure).__name__
            error_msg = f"{error_type}: {failure}"
            f.write(f"error: {error_msg}\n")
            tb = traceback.format_exc()
            f.write(tb)
            f.write(f"{'=' * 60}\n\n")
    except Exception:
        pass


def _is_desktop_child_invocation() -> bool:
    return any(flag in _ENTRY_ARGV for flag in _CHILD_FLAGS)


def _pop_flag(flag: str) -> bool:
    if flag not in sys.argv:
        return False
    sys.argv.remove(flag)
    return True


def main() -> int | str | None:
    if _CORE_POSIX_HELPER_ERROR is not None:
        return _CORE_POSIX_HELPER_ERROR
    if _IS_EMAIL_MCP_CLEANUP:
        return _email_mcp_cleanup_exit_code()

    _acquire_windows_app_mutexes()
    try:
        code = _dispatch()
    except KeyboardInterrupt:
        return 0
    except BaseException as exc:
        # A child-requested process exit carries its status on a BaseException.
        if not isinstance(exc, Exception) and hasattr(exc, "code"):
            if _is_desktop_child_invocation() and getattr(exc, "code", None) not in (None, 0):
                _write_child_error(exc)
            raise
        _write_child_error(exc)
        return 1

    if code and _is_desktop_child_invocation():
        _write_child_error(code)
    return code


def _find_bundled_binary(name: str) -> str | None:
    """Locate a bundled native binary (e.g. ruff) shipped with the frozen exe.

    The ``ruff`` PyPI package is a thin Python wrapper around a native
    binary; the wrapper module is not part of the frozen bundle, so
    ``-m ruff`` would raise ImportError. The exe entry instead forwards
    ``-m ruff`` to the binary found here.
    """
    suffix = ".exe" if os.name == "nt" else ""
    rels = [name + suffix, os.path.join("Scripts", name + suffix)]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        for rel in rels:
            cand = os.path.join(meipass, rel)
            if os.path.isfile(cand):
                return cand
    if sys.executable:
        exe_dir = os.path.dirname(sys.executable)
        for rel in rels:
            cand = os.path.join(exe_dir, rel)
            if os.path.isfile(cand):
                return cand
    if name == "ruff":
        env_bin = os.environ.get("JIUWENSWARM_RUFF_BIN")
        if env_bin and os.path.isfile(env_bin):
            return env_bin
    return None


def _forward_to_ruff_binary(ruff_args: list[str]) -> int:
    """Forward ``-m ruff ...`` to the bundled native ruff binary.

    Returns the binary's exit code. Output is written to OS-level fds
    (1/2) via ``os.write`` so it reaches PIPE-capturing callers
    (auto-harness) and attached consoles without relying on
    ``sys.stdout.write`` (the windowed exe's sys.stdout may be a
    devnull-backed stream that swallows output).
    """
    ruff_bin = _find_bundled_binary("ruff")
    if not ruff_bin:
        os.write(2, b"ruff binary not bundled in this exe\n")
        return 1
    completed = subprocess.run(
        [ruff_bin, *ruff_args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if completed.stdout:
        os.write(1, completed.stdout)
    if completed.stderr:
        os.write(2, completed.stderr)
    return completed.returncode


def _run_inline_code(code: str, extra_args: list[str]) -> int:
    """Execute ``python -c`` style code inside the frozen interpreter.

    core 的 code 工具(exec_cli)与 code_graph 预载以
    [sys.executable, "-u", "-c", code] 重入；冻结态此前静默 return 0，
    代码串根本没执行（表现为“成功但无输出、无副作用”）。

    命名空间与退出语义对齐真实 ``python -c``（命名空间不含 ``__file__``，
    cwd 位于 ``sys.path[0]``）：SystemExit 原样上抛，经 main() 的
    BaseException 通道传播后由解释器按原码退出（int 保值、None 为 0、
    str 打印 stderr 后为 1）；普通异常打印 traceback 并返回 1。入口文件
    契约禁止引用 SystemExit 名（test_exe_startup_error_reporting 钉住
    import 期安全），勿改回显式 except SystemExit 分支。
    """
    sys.argv = ["-c", *extra_args]
    # 真实 python -c 把 cwd 放在 sys.path[0] 供调用方目录的本地模块导入；整体前置
    # 并在 finally 还原（对齐 .py 分支），执行结束不泄漏给其他分支。
    original_sys_path = sys.path
    sys.path = [os.getcwd(), *original_sys_path]
    # 真实 python -c 命名空间六件套（无 __file__；__loader__ 是 BuiltinImporter 类，
    # 其余元信息为 None），缺键会让依赖内省的调用方行为与原生解释器不一致。
    import _frozen_importlib

    namespace = {
        "__name__": "__main__",
        "__doc__": None,
        "__package__": None,
        "__loader__": _frozen_importlib.BuiltinImporter,
        "__spec__": None,
        "__builtins__": __builtins__,
    }
    try:
        exec(compile(code, "<string>", "exec"), namespace)
    except BaseException as exc:
        # 真实 python -c 遇 KeyboardInterrupt 打印 traceback 并以 130 退出；若原样
        # 上抛会被 main() 的 except KeyboardInterrupt: return 0 吞成假成功（行评
        # 214873892）。SystemExit 仍走 re-raise 通道保值，勿并入此分支。
        if isinstance(exc, KeyboardInterrupt):
            traceback.print_exc()
            return 130
        if not isinstance(exc, Exception):
            raise
        traceback.print_exc()
        return 1
    finally:
        sys.path = original_sys_path
    return 0


def _ensure_stdio() -> None:
    """Rebind sys.stdout/stderr to real OS handles.

    The exe is built with console=False (windowed). When launched from a
    console (cmd) or captured via PIPE (auto-harness check_ruff), Python's
    sys.stdout/stderr may still be None/inactive, so output from runpy
    modules (pytest/mypy) and forwarded tools (ruff) would be lost. Rebind
    them to the OS-level fds; for direct cmd use, also try attaching the
    parent console.
    """
    def _rebind(fd: int, stream):
        if stream is not None and not getattr(stream, "closed", False):
            return stream
        try:
            return open(fd, "w", encoding="utf-8", errors="replace", buffering=1)
        except Exception:
            pass
        try:
            return open(os.devnull, "w", encoding="utf-8", errors="replace")
        except Exception:
            return stream
    sys.stdout = _rebind(1, sys.stdout)
    sys.stderr = _rebind(2, sys.stderr)
    if os.name == "nt" and (
        sys.stdout is None or getattr(sys.stdout, "closed", False)
    ):
        try:
            ctypes.windll.kernel32.AttachConsole(-1)  # ATTACH_PARENT_PROCESS
            # Close the previous (inactive) streams before replacing them.
            for _prev in (sys.stdout, sys.stderr):
                if _prev is not None and not getattr(_prev, "closed", False):
                    try:
                        _prev.close()
                    except Exception:
                        pass
            # These streams back sys.stdout/stderr for the process lifetime;
            # register close so the open/close pair stays balanced (G.PRM.03)
            # without prematurely closing them (which would break stdout).
            import atexit
            _conout_out = open(
                "CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1
            )
            _conout_err = open(
                "CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1
            )
            atexit.register(_conout_out.close)
            atexit.register(_conout_err.close)
            sys.stdout = _conout_out
            sys.stderr = _conout_err
        except OSError:
            pass


def _dispatch() -> int | None:
    """Resolve the requested entrypoint and return its process exit code."""
    # frozen exe (console=False) 主进程的 sys.stdout/stderr 可能为 None
    if getattr(sys, "frozen", False):
        _ensure_stdio()
    # doctor 必须在业务模块 import 和单实例锁之前运行。模块本身只依赖 stdlib，
    # 因而即使某个 Native 扩展无法加载，仍能生成结构化诊断结果。
    if len(sys.argv) >= 2 and sys.argv[1] in {"--doctor", "--doctor-worker"}:
        from jiuwenswarm.common.startup_diagnostics import (
            doctor_main,
            doctor_supervisor_main,
        )

        doctor_entry = (
            doctor_supervisor_main if sys.argv[1] == "--doctor" else doctor_main
        )
        return doctor_entry(sys.argv[1:])
    if _pop_flag(_DESKTOP_INSTALL_EXTERNAL_CLI):
        if len(sys.argv) != 3:
            raise ValueError("external CLI installation requires an agent name and artifact directory")
        cli_agent = sys.argv[1].strip().lower()
        artifact_directory = Path(sys.argv[2]).resolve()
        from jiuwenswarm.common.external_cli_runtime import install_external_cli_runtime_from_artifacts

        install_external_cli_runtime_from_artifacts(cli_agent, artifact_directory)
        return 0
    # Uninstall-helper flags must stay in sys.argv across the imports below:
    # the config/utils import-time hook calls is_windows_uninstall_helper()
    # to skip the data layout migration, and it inspects sys.argv. Popping
    # the flag first hid it, so uninstaller steps migrated anyway and aborted
    # on Win11 24H2 untrusted mount points (WinError 448).
    # Inno records UninstallRun checks at install time. Check live holders here.
    if len(sys.argv) == 2 and is_windows_uninstall_helper() and _windows_app_running():
        return 0
    if _DESKTOP_RESET_EXTERNAL_CLI_CONFIG in sys.argv:
        if len(sys.argv) != 2:
            raise ValueError("external CLI configuration reset does not accept arguments")
        from jiuwenswarm.common.config import reset_external_cli_agents_in_config

        reset_external_cli_agents_in_config()
        return 0
    if _DESKTOP_REMOVE_OFFICE_ADDINS in sys.argv:
        if len(sys.argv) != 2:
            raise ValueError("office add-in removal does not accept arguments")
        from jiuwenswarm.channels.desktop.office_addins import remove_all
        from jiuwenswarm.common.paths import get_user_workspace_dir

        return 0 if remove_all(get_user_workspace_dir()) else 1
    if RESTORE_CONFIG_FLAG in sys.argv[1:]:
        if len(sys.argv) != 2:
            raise ValueError("upgrade configuration restore does not accept arguments")
        from jiuwenswarm.common.windows_upgrade_config import restore_legacy_upgrade_config

        restore_legacy_upgrade_config()
        return 0
    if len(sys.argv) >= 2 and sys.argv[1].lower() == "presentation":
        from jiuwenswarm.channels.cli.presentation import main as presentation_main

        return presentation_main(sys.argv[2:])
    if len(sys.argv) >= 2 and sys.argv[1].lower() == "extension":
        from jiuwenswarm.channels.cli.extension import main as extension_main

        return extension_main(sys.argv[2:])
    # 已知子命令分发（不检查单实例锁）
    if len(sys.argv) >= 2 and sys.argv[1].lower() == "init":
        sys.argv.pop(1)
        from jiuwenswarm.init_workspace import main as init_main
        init_main()
        return None
    # 子命令：CLI 命令分发
    if len(sys.argv) >= 2 and sys.argv[1].lower() == "acp":
        from jiuwenswarm.channels.acp.app_acp import main as acp_main
        acp_main()
        return None
    if _pop_flag(_DESKTOP_PREPARE_RUNTIME_WORKSPACE):
        # Electron 启动器（无 Python 宿主）用一次性进程完成工作区迁移/补齐，
        # 之后 agent/gateway 通过 JIUWENSWARM_RUNTIME_WORKSPACE_READY=1 跳过。
        from jiuwenswarm.common.utils import (
            ensure_gateway_config,
            prepare_runtime_workspace,
        )

        from jiuwenswarm.extensions_v2.installation import prepare_for_launch

        prepare_runtime_workspace(cleanup_stale_descs=False)
        ensure_gateway_config()
        prepare_for_launch()
        return None
    if _pop_flag("--desktop-run-app"):
        from jiuwenswarm.app import main as app_main
        app_main()
        return None
    if _pop_flag(_EXTENSION_RECOVERY_SIDECAR):
        from jiuwenswarm.common.system_plugin_recovery_sidecar import main as recovery_main
        recovery_main()
        return None
    if _pop_flag("--desktop-run-web"):
        from jiuwenswarm.channels.web.app_web import main as web_main
        web_main()
        return None
    if _pop_flag("--desktop-run-worker-lifecycle"):
        from jiuwenswarm.server.supervisor.shutdown import main as lifecycle_main
        lifecycle_main()
        return None
    if _pop_flag(_DESKTOP_RUN_AGENT):
        _activate_external_cli_runtime_paths()
        from jiuwenswarm.server.app_agentserver import main as agent_main
        agent_main()
        return None
    if _pop_flag(_DESKTOP_RUN_GATEWAY):
        from jiuwenswarm.channels.desktop.gateway_entry import main as gateway_main
        gateway_main()
        return None
    if _DESKTOP_INSTALL_UPDATE in sys.argv:
        from jiuwenswarm.channels.desktop.desktop_app import main as desktop_main
        desktop_main()
        return None
    # 子进程模式：argv 有任何参数（.py 脚本或 -m 等），不检查单实例锁
    if getattr(sys, "frozen", False) and len(sys.argv) >= 2:
        while len(sys.argv) >= 2 and sys.argv[1] in _IGNORED_INTERPRETER_FLAGS:
            sys.argv.pop(1)
        if len(sys.argv) < 2:
            return 0
        # 恢复调用方工作目录（行评 207533809）：模块级 chdir 服务的是双击启动的
        # 日志落盘契约；重入执行的是调用方代码，相对路径语义必须与原生解释器一致
        # （cwd = 启动目录而非应用数据目录），故先于 -c/.py/-m 全部分支恢复。
        if _ORIGINAL_CWD:
            try:
                os.chdir(_ORIGINAL_CWD)
            except OSError:
                pass
        # -c 必须先于 .py 扫描判定：代码串本身可能以 .py 结尾，先扫描会误入 runpy。
        if sys.argv[1] == "-c" and len(sys.argv) >= 3:
            return _run_inline_code(sys.argv[2], sys.argv[3:])
        # -m 同理先于 .py 扫描：python -m foo x.py 的 x.py 是模块参数，
        # 先扫描会把它劫持为 runpy 执行（行评 214606064）。
        if sys.argv[1] == "-m" and len(sys.argv) >= 3:
            # ruff is a native binary; its Python wrapper module is not
            # bundled in the frozen exe. Forward `-m ruff ...` to the
            # bundled ruff binary, capturing its stdout/stderr and emitting
            # via the rebound stdio so callers receive it.
            if sys.argv[2] == "ruff":
                return _forward_to_ruff_binary(sys.argv[3:])
            import runpy
            module_name = sys.argv[2]
            original_argv = sys.argv
            # Match ``python -m module args``: the module must receive only its
            # own arguments. runpy temporarily replaces argv[0] with the module
            # path, but it does not remove the -m/module tokens for us.
            sys.argv = [module_name, *original_argv[3:]]
            try:
                runpy.run_module(module_name, run_name="__main__", alter_sys=True)
            except KeyboardInterrupt:
                # 真实 python -m 中断退出 130；上抛会被 main() 吞成 0 假成功，
                # 与 -c 分支同款特判（CR-11864-R12-001）。
                traceback.print_exc()
                return 130
            finally:
                sys.argv = original_argv
            return 0
        script_path = next((arg for arg in sys.argv[1:] if arg.endswith(".py") or arg.endswith(".pyw")), None)
        if script_path:
            import runpy
            script_abs = Path(script_path)
            if not script_abs.is_absolute() and _ORIGINAL_CWD:
                script_abs = (Path(_ORIGINAL_CWD) / script_path).resolve()
            else:
                script_abs = script_abs.resolve()
            if script_abs.exists():
                sys.argv.remove(script_path)
                sys.argv[0] = str(script_abs)
                # Match direct Python script execution for imports beside the script.
                original_sys_path = sys.path
                sys.path = [str(script_abs.parent), *original_sys_path]
                try:
                    runpy.run_path(str(script_abs), run_name="__main__")
                except KeyboardInterrupt:
                    # 真实 python script.py 中断同样退出 130（CR-11864-R12-001）。
                    traceback.print_exc()
                    return 130
                finally:
                    sys.path = original_sys_path
                return 0

        # 其他有参数的情况：未识别的重入形态。退出码保持 0 兼容旧行为，但必须在
        # stderr 留痕——静默空转比报错难排查得多（bash 工具冻结态假成功即被
        # 本分支吞掉：空输出、退出码 0、命令未执行）。冻结入口早于日志装配，
        # logging.error 经 lastResort handler 落 stderr 且为纯消息文本
        # （实测与原 print 字节一致），父进程 PIPE 仍可捕获（G.LOG.02）。
        try:
            logging.getLogger(__name__).error(
                "[entry] unhandled frozen re-invocation: %r", sys.argv[1:]
            )
        except Exception:
            pass
        return 0

    # 只有无参数时才检查单实例锁（双击启动桌面应用）
    if not _acquire_single_instance_lock():
        _show_already_running_message()
        return 0

    from jiuwenswarm.channels.desktop.desktop_app import main as desktop_main
    try:
        desktop_main()
    finally:
        _release_single_instance_lock()
    return None


if __name__ == "__main__":
    sys.exit(main())

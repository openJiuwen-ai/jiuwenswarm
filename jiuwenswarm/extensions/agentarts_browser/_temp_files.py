# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Controlled per-use ``--config`` credential temp files & safe orphan cleanup."""

from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import os
import shutil
import stat
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from openjiuwen.core.foundation.runtime_resource import (
    RuntimeResourceNonRetryableError,
)

from .config import EXTENSION_ID

logger = logging.getLogger(__name__)

_ROOT_DIR_NAME = "jiuwenswarm-agentarts-browser"
_OWNER_MARKER = ".owner"
_DELETE_BACKOFFS_S = (0.05, 0.15, 0.30)
_WINDOWS_DISALLOWED_ACL_PRINCIPALS = (
    "everyone",
    "builtin\\users",
    "nt authority\\authenticated users",
    "authenticated users",
    "anonymous logon",
)
_CACHED_WINDOWS_SID: str | None = None


def _resolve_windows_system_exe(name: str) -> str:
    """Resolve a Windows System32 executable to an absolute path."""
    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    candidate = Path(system_root) / "System32" / name
    if candidate.is_file():
        return str(candidate)
    found = shutil.which(name)
    if found:
        return found
    raise FileNotFoundError(f"Windows system executable not found: {name}")


def _get_current_windows_sid() -> str:
    """Return the current Windows user SID string (e.g. ``S-1-5-21-...``)."""
    global _CACHED_WINDOWS_SID
    if _CACHED_WINDOWS_SID:
        return _CACHED_WINDOWS_SID

    try:
        from ctypes import wintypes

        advapi32 = ctypes.windll.advapi32
        kernel32 = ctypes.windll.kernel32
        token_query = 0x0008
        token_user = 1

        handle = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(), token_query, ctypes.byref(handle)
        ):
            raise OSError("OpenProcessToken failed")
        try:
            length = wintypes.DWORD(0)
            advapi32.GetTokenInformation(
                handle, token_user, None, 0, ctypes.byref(length)
            )
            buf = ctypes.create_string_buffer(length.value)
            if not advapi32.GetTokenInformation(
                handle, token_user, buf, length.value, ctypes.byref(length)
            ):
                raise OSError("GetTokenInformation failed")
            sid_ptr = ctypes.c_void_p.from_buffer(buf)
            sid_str_ptr = wintypes.LPWSTR()
            if not advapi32.ConvertSidToStringSidW(sid_ptr, ctypes.byref(sid_str_ptr)):
                raise OSError("ConvertSidToStringSidW failed")
            try:
                sid = str(sid_str_ptr.value or "").strip()
            finally:
                kernel32.LocalFree(sid_str_ptr)
            if sid:
                _CACHED_WINDOWS_SID = sid
                return sid
        finally:
            kernel32.CloseHandle(handle)
    except (OSError, AttributeError, ValueError) as exc:
        logger.debug(
            "[AgentArtsBrowser] Win32 SID lookup fallback: err=%s",
            type(exc).__name__,
        )

    out = subprocess.check_output(
        [_resolve_windows_system_exe("whoami.exe"), "/user", "/fo", "csv", "/nh"],
        text=True,
        timeout=5.0,
    ).strip()
    parts = [p.strip().strip('"') for p in out.split(",")]
    if len(parts) >= 2 and parts[1].startswith("S-"):
        _CACHED_WINDOWS_SID = parts[1]
        return parts[1]
    raise OSError("Unable to resolve current Windows user SID")


def _apply_windows_private_acl(path: Path, *, is_dir: bool) -> None:
    sid = _get_current_windows_sid()
    grant = f"*{sid}:(OI)(CI)F" if is_dir else f"*{sid}:F"
    proc = subprocess.run(
        [
            _resolve_windows_system_exe("icacls.exe"),
            str(path),
            "/inheritance:r",
            "/grant:r",
            grant,
        ],
        capture_output=True,
        text=True,
        timeout=10.0,
        check=False,
    )
    if proc.returncode != 0:
        raise OSError(f"icacls grant failed (rc={proc.returncode})")


def _verify_windows_private_acl(path: Path) -> bool:
    if path.is_symlink():
        return False
    proc = subprocess.run(
        [_resolve_windows_system_exe("icacls.exe"), str(path)],
        capture_output=True,
        text=True,
        timeout=10.0,
        check=False,
    )
    if proc.returncode != 0:
        return False
    sid = _get_current_windows_sid().lower()
    user = (os.getenv("USERNAME") or "").strip().lower()
    path_prefix = str(path)
    saw_owner_grant = False
    for raw_line in proc.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.lower().startswith("successfully processed") or line.startswith(
            "已成功处理"
        ):
            continue
        if line.lower().startswith(path_prefix.lower()):
            prefix_len = len(path_prefix)
            line = line[prefix_len:].strip()
        if not line or ":" not in line:
            continue
        principal = line.split(":", 1)[0].strip().lower()
        if any(bad in principal for bad in _WINDOWS_DISALLOWED_ACL_PRINCIPALS):
            return False
        if sid in principal or (user and principal.endswith(f"\\{user}")):
            saw_owner_grant = True
        elif (
            "nt authority\\system" not in principal
            and "builtin\\administrators" not in principal
        ):
            return False
    return saw_owner_grant


def _verify_posix_mode(path: Path, expected_mode: int) -> bool:
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        return False
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return False
    return stat.S_IMODE(st.st_mode) == expected_mode


def is_process_definitely_dead(pid: int) -> bool:
    """Return True ONLY when OS positively confirms ``pid`` has exited."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        try:
            kernel32 = ctypes.windll.kernel32
            process_query_limited = 0x1000
            still_active = 259
            error_invalid_parameter = 87
            handle = kernel32.OpenProcess(process_query_limited, False, pid)
            if not handle:
                last_err = kernel32.GetLastError()
                return last_err == error_invalid_parameter
            try:
                exit_code = ctypes.c_ulong(0)
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return False
                return exit_code.value != still_active
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return False

    try:
        os.kill(pid, 0)
        return False
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    except OSError:
        return False


class ControlledTempConfigManager:
    """Manage per-process private directory and per-use ``--config`` JSON files."""

    def __init__(self, *, temp_root: str | Path | None = None) -> None:
        self._temp_root = Path(temp_root) if temp_root is not None else None
        self._boot_nonce = uuid.uuid4().hex[:12]
        self._base_dir: Path | None = None
        self._process_dir: Path | None = None
        self._pending_deletes: set[Path] = set()
        self._inflight_cancelled_writes: set[asyncio.Future[Path]] = set()
        self._bg_cleanup_tasks: set[asyncio.Task[Any]] = set()

    @property
    def base_dir(self) -> Path:
        if self._base_dir is None:
            root = (
                self._temp_root
                if self._temp_root is not None
                else Path(tempfile.gettempdir())
            )
            self._base_dir = root / _ROOT_DIR_NAME
        return self._base_dir

    @property
    def process_dir(self) -> Path | None:
        return self._process_dir

    @staticmethod
    def _secure_and_verify_dir(path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            _apply_windows_private_acl(path, is_dir=True)
            if not _verify_windows_private_acl(path):
                raise RuntimeResourceNonRetryableError(
                    "Refusing to write cloud browser credentials: "
                    "insecure temp directory permissions"
                )
        else:
            os.chmod(path, 0o700)
            if not _verify_posix_mode(path, 0o700):
                raise RuntimeResourceNonRetryableError(
                    "Refusing to write cloud browser credentials: "
                    "insecure temp directory permissions"
                )

    def initialize_sync(self) -> Path:
        """Create and secure this process's private temp directory."""
        base = self.base_dir
        base.mkdir(parents=True, exist_ok=True)
        proc_dir = base / f"p-{os.getpid()}-{self._boot_nonce}"
        self._secure_and_verify_dir(proc_dir)
        marker_path = proc_dir / _OWNER_MARKER
        marker_payload = {
            "plugin": EXTENSION_ID,
            "pid": os.getpid(),
            "boot_nonce": self._boot_nonce,
        }
        marker_path.write_text(json.dumps(marker_payload), encoding="utf-8")
        self._process_dir = proc_dir
        return proc_dir

    async def initialize(self) -> Path:
        return await asyncio.to_thread(self.initialize_sync)

    def sweep_orphans_sync(self) -> int:
        """Safely remove temp directories owned by confirmed-dead plugin processes."""
        base = self.base_dir
        if not base.exists() or base.is_symlink():
            return 0
        removed = 0
        for entry in base.iterdir():
            if not entry.name.startswith("p-"):
                continue
            if entry.is_symlink() or not entry.is_dir():
                continue
            marker = entry / _OWNER_MARKER
            if marker.is_symlink() or not marker.is_file():
                continue
            try:
                meta = json.loads(marker.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                logger.debug(
                    "[AgentArtsBrowser] skip unreadable orphan marker: dir=%s err=%s",
                    entry.name,
                    type(exc).__name__,
                )
                continue
            if not isinstance(meta, dict):
                continue
            if meta.get("plugin") != EXTENSION_ID:
                continue
            if meta.get("boot_nonce") == self._boot_nonce:
                continue
            pid = meta.get("pid")
            if not isinstance(pid, int) or isinstance(pid, bool):
                continue
            if not is_process_definitely_dead(pid):
                continue
            try:
                shutil.rmtree(entry)
                removed += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[AgentArtsBrowser] orphan temp dir sweep failed: dir=%s err=%s",
                    entry.name,
                    type(exc).__name__,
                )
        return removed

    async def sweep_orphans(self) -> int:
        return await asyncio.to_thread(self.sweep_orphans_sync)

    def write_config_file_sync(
        self,
        *,
        use_id: str,
        cdp_endpoint: str,
        auth_header: str,
        cloud_session_id: str,
    ) -> Path:
        """Exclusively create, verify perms, then write per-use ``--config`` JSON."""
        if self._process_dir is None:
            self.initialize_sync()
        proc_dir = self._process_dir
        if proc_dir is None:
            raise RuntimeResourceNonRetryableError(
                "Refusing to write cloud browser credentials: temp dir uninitialized"
            )

        filename = f"cfg-{uuid.uuid4().hex}-{use_id[-8:]}.json"
        target = proc_dir / filename

        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        fd = os.open(str(target), flags, 0o600)
        os.close(fd)

        try:
            if os.name == "nt":
                _apply_windows_private_acl(target, is_dir=False)
                secure = _verify_windows_private_acl(target)
            else:
                os.chmod(target, 0o600)
                secure = _verify_posix_mode(target, 0o600)
            if not secure:
                raise RuntimeResourceNonRetryableError(
                    "Refusing to write cloud browser credentials: "
                    "insecure temp file permissions"
                )
            payload: dict[str, Any] = {
                "browser": {
                    "cdpEndpoint": cdp_endpoint,
                    "cdpHeaders": {
                        "Authorization": auth_header,
                        "X-Hw-Agentarts-Browser-Session-Id": cloud_session_id,
                    },
                }
            }
            encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            with target.open("wb") as fh:
                fh.write(encoded)
            return target
        except Exception:
            try:
                target.unlink(missing_ok=True)
            except OSError as cleanup_exc:
                logger.debug(
                    "[AgentArtsBrowser] cleanup failed temp file skipped: err=%s",
                    type(cleanup_exc).__name__,
                )
            raise

    def track_pending_delete(self, path: Path) -> None:
        """Register a temp config file for guaranteed cleanup/reaper retry."""
        self._pending_deletes.add(path)

    def _schedule_bg_delete(self, path: Path) -> None:
        self._pending_deletes.add(path)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self.remove_file_with_retry(path))
        self._bg_cleanup_tasks.add(task)
        task.add_done_callback(self._bg_cleanup_tasks.discard)

    async def write_config_file(
        self,
        *,
        use_id: str,
        cdp_endpoint: str,
        auth_header: str,
        cloud_session_id: str,
    ) -> Path:
        loop = asyncio.get_running_loop()
        worker: asyncio.Future[Path] = loop.run_in_executor(
            None,
            lambda: self.write_config_file_sync(
                use_id=use_id,
                cdp_endpoint=cdp_endpoint,
                auth_header=auth_header,
                cloud_session_id=cloud_session_id,
            ),
        )
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            self._inflight_cancelled_writes.add(worker)

            def _on_cancelled_write_done(fut: asyncio.Future[Path]) -> None:
                self._inflight_cancelled_writes.discard(fut)
                if fut.cancelled() or fut.exception() is not None:
                    return
                self._schedule_bg_delete(fut.result())

            if worker.done():
                _on_cancelled_write_done(worker)
            else:
                worker.add_done_callback(_on_cancelled_write_done)
            raise

    async def _drain_cancelled_writes(
        self,
        *,
        deadline: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not self._inflight_cancelled_writes:
            return
        pending = tuple(self._inflight_cancelled_writes)
        if deadline is not None:
            remaining = deadline - clock()
            if remaining <= 0.02:
                return
            done, _ = await asyncio.wait(pending, timeout=remaining)
            targets = tuple(done)
        else:
            await asyncio.gather(*pending, return_exceptions=True)
            targets = pending
        for fut in targets:
            self._inflight_cancelled_writes.discard(fut)
            if not fut.cancelled() and fut.exception() is None:
                res = fut.result()
                if isinstance(res, Path):
                    self._pending_deletes.add(res)

    async def remove_file_with_retry(
        self,
        path: Path,
        *,
        deadline: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> bool:
        """Delete a temp file with bounded backoff retries within optional deadline."""
        for delay in (0.0, *_DELETE_BACKOFFS_S):
            if deadline is not None:
                remaining = deadline - clock()
                if remaining <= 0.02:
                    break
                if delay > 0:
                    await asyncio.sleep(min(delay, remaining))
            elif delay > 0:
                await asyncio.sleep(delay)
            try:
                await asyncio.to_thread(path.unlink, True)
                self._pending_deletes.discard(path)
                return True
            except OSError:
                continue
        self._pending_deletes.add(path)
        logger.warning(
            "[AgentArtsBrowser] failed to delete temp config file: name=%s",
            path.name,
        )
        return False

    async def remove_files_concurrent(
        self,
        paths: list[Path],
        *,
        deadline: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        max_concurrency: int = 8,
    ) -> None:
        """Remove multiple temp files concurrently under one shared deadline."""
        await self._drain_cancelled_writes(deadline=deadline, clock=clock)
        unique_paths = list(dict.fromkeys([*paths, *self._pending_deletes]))
        if not unique_paths:
            return
        sem = asyncio.Semaphore(max(1, max_concurrency))

        async def _remove_one(target: Path) -> None:
            if deadline is not None and deadline - clock() <= 0.02:
                self._pending_deletes.add(target)
                return
            async with sem:
                await self.remove_file_with_retry(
                    target, deadline=deadline, clock=clock
                )

        await asyncio.gather(
            *(_remove_one(p) for p in unique_paths),
            return_exceptions=True,
        )

    async def retry_pending_deletes(
        self,
        *,
        deadline: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        await self.remove_files_concurrent([], deadline=deadline, clock=clock)

    async def cleanup_process_dir(
        self,
        *,
        deadline: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        retry_pending: bool = True,
    ) -> None:
        """Remove remaining files and this process's temp dir within budget."""
        if retry_pending:
            has_budget = deadline is None or deadline - clock() > 0.05
            if has_budget:
                await self.retry_pending_deletes(deadline=deadline, clock=clock)
        if self._pending_deletes:
            logger.warning(
                "[AgentArtsBrowser] %d temp config file(s) deferred to orphan sweep",
                len(self._pending_deletes),
            )
        proc_dir = self._process_dir
        self._process_dir = None
        if proc_dir is None:
            return
        try:
            if deadline is not None:
                remaining = deadline - clock()
                rmtree_timeout = max(0.05, remaining)
                await asyncio.wait_for(
                    asyncio.to_thread(shutil.rmtree, proc_dir, True),
                    timeout=rmtree_timeout,
                )
            else:
                await asyncio.to_thread(shutil.rmtree, proc_dir, True)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[AgentArtsBrowser] cleanup process temp dir failed: err=%s",
                type(exc).__name__,
            )


__all__ = [
    "ControlledTempConfigManager",
    "is_process_definitely_dead",
]

# coding: utf-8
"""Force UTF-8 on openjiuwen's bash/sh shell calls (no package edit).

Why: on Chinese Windows, ``ShellOperation.execute_cmd`` / ``execute_cmd_stream``
inject ``LANG=C.GBK`` (via ``_detect_shell_encoding`` ->
``locale.getpreferredencoding() == cp936``) into the bash subprocess env. Git
bash's Cygwin runtime then re-encodes the wide-char argv to GBK per the
``.GBK`` codeset suffix, so a ``cat > file <<'EOF'`` heredoc writes Chinese as
GBK on disk -> garbled Markdown artifacts. This patch makes bash/sh go UTF-8
on BOTH ends (same-source) WITHOUT editing openjiuwen source — it survives
``pip install -U openjiuwen``.

Against the stock (un-patched) package:

1. ``_detect_shell_encoding()`` is overridden to return ``"utf-8"`` while a
   per-call force flag is set -> the stock nt branch sees
   ``system_encoding == "utf-8"``, skips the ``C.GBK`` injection (the
   ``not in ("utf-8", "utf8")`` guard), so our explicit
   ``environment["LANG"] = "C.UTF-8"`` survives in exec_env -> argv is UTF-8
   -> heredoc lands as UTF-8 (write side fixed).
2. ``options["encoding"] = "utf-8"`` -> the read side decodes bash stdout as
   UTF-8 (read side fixed, same-source with the write side).

Only bash/sh calls set the flag; cmd/powershell keep stock behavior.

Concurrency: the flag is a ``contextvars.ContextVar`` — asyncio copies context
per task, so a flag set inside one ``execute_cmd`` coroutine is invisible to a
concurrent cmd-branch call on the same loop. Idempotent (``_PATCHED`` guard).

Applied once per agent process from ``JiuWenSwarmDeepAdapter.__init__`` (same
spot as ``apply_mcp_call_timeout_patch``).
"""
from __future__ import annotations

import contextvars
import functools
import os
from typing import Optional, Tuple

from openjiuwen.core.common.logging import logger

_PATCHED = False
_FORCE_UTF8: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "ojw_shell_force_utf8", default=False
)

__all__ = ["apply_shell_utf8_patch"]

# G.CLS.11: protected members must never be reached as ``Class._member``
# literals outside the class — monkeypatch seams go through name constants +
# getattr/setattr (same convention as mcp_dynamic_token_patch).
_DETECT_ATTR = "_detect_shell_encoding"
_POSIX_DETECT_ATTR = "_looks_like_posix"


def _is_bash_or_sh(command: str, shell_type: str) -> bool:
    """Replicate shell_operation's own bash/sh detection."""
    from openjiuwen.core.sys_operation.local import shell_operation as _shell_op_mod
    from openjiuwen.core.sys_operation.shell import ShellType

    try:
        ste = ShellType.from_str(shell_type)
    except Exception:
        ste = ShellType.AUTO
    if ste in (ShellType.BASH, ShellType.SH):
        return True
    if ste != ShellType.AUTO:
        return False
    # Upstream helper is module-private and may move across versions; degrade
    # to "not bash" (no injection) instead of failing patch application.
    looks_posix = getattr(_shell_op_mod, _POSIX_DETECT_ATTR, None)
    return bool(looks_posix(command)) if callable(looks_posix) else False


def apply_shell_utf8_patch() -> None:
    """Force UTF-8 on bash/sh shell calls. Idempotent per process."""
    global _PATCHED
    if _PATCHED:
        return
    _PATCHED = True

    from openjiuwen.core.sys_operation.local.shell_operation import ShellOperation

    # ---- (1) Override _detect_shell_encoding with a force-utf-8 short-circuit.
    _orig_detect = getattr(ShellOperation, _DETECT_ATTR)

    @staticmethod
    def _patched_detect_shell_encoding() -> str:
        if _FORCE_UTF8.get():
            return "utf-8"
        return _orig_detect()

    setattr(ShellOperation, _DETECT_ATTR, _patched_detect_shell_encoding)

    # ---- (2) Wrap execute_cmd / execute_cmd_stream.
    _orig_execute = ShellOperation.execute_cmd
    _orig_stream = ShellOperation.execute_cmd_stream

    def _prepare(
        command: str,
        environment: Optional[dict],
        options: Optional[dict],
        shell_type: str,
    ) -> Tuple[Optional[dict], Optional[dict], Optional[contextvars.Token]]:
        if os.name == "nt" and _is_bash_or_sh(command, shell_type):
            env: Optional[dict] = dict(environment) if environment else {}
            env["LANG"] = "C.UTF-8"
            opts: Optional[dict] = dict(options) if options else {}
            opts.setdefault("encoding", "utf-8")
            return env, opts, _FORCE_UTF8.set(True)
        # Non-injecting paths must hand the caller's arguments through
        # unchanged — returning None here silently drops caller-supplied
        # environment/options (e.g. jiuwenmate passes JIUWENMATE_OUTPUT_DIR
        # via environment; Linux runs and cmd/powershell on Windows both hit
        # this path).
        return environment, options, None

    @functools.wraps(_orig_execute)
    async def _wrap_execute(
        self,
        command: str,
        *,
        cwd: Optional[str] = None,
        timeout: Optional[int] = 300,
        environment: Optional[dict] = None,
        options: Optional[dict] = None,
        shell_type: str = "auto",
    ):
        env, opts, token = _prepare(command, environment, options, shell_type)
        try:
            return await _orig_execute(
                self, command,
                cwd=cwd, timeout=timeout,
                environment=env, options=opts,
                shell_type=shell_type,
            )
        finally:
            if token is not None:
                _FORCE_UTF8.reset(token)

    @functools.wraps(_orig_stream)
    async def _wrap_stream(
        self,
        command: str,
        *,
        cwd: Optional[str] = None,
        timeout: Optional[int] = 300,
        environment: Optional[dict] = None,
        options: Optional[dict] = None,
        shell_type: str = "auto",
    ):
        env, opts, token = _prepare(command, environment, options, shell_type)
        try:
            async for chunk in _orig_stream(
                self, command,
                cwd=cwd, timeout=timeout,
                environment=env, options=opts,
                shell_type=shell_type,
            ):
                yield chunk
        finally:
            if token is not None:
                _FORCE_UTF8.reset(token)

    setattr(ShellOperation, "execute_cmd", _wrap_execute)
    setattr(ShellOperation, "execute_cmd_stream", _wrap_stream)

    logger.info(
        "[shell-utf8] patch applied (bash/sh -> LANG=C.UTF-8 + utf-8 read on nt); "
        "cmd/powershell unchanged"
    )

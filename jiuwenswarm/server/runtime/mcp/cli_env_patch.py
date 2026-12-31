# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Expose connector CLIs and credentials to the agent's sandbox shell.

The agent's BashTool executes inside the tool sandbox through an openjiuwen
``SysOperation``. That sandbox runs with ``HOME=/`` and a bare ``PATH``, and
its daemon does not inherit the AgentServer environment, so a CLI installed by
an MCP connector (under ``<workspace>/mcp/.cli_runtime``) and the token
injected into ``os.environ`` after connect are both invisible to the agent.

``install_shell_patch`` wraps ``SysOperation.shell`` for *sandbox* operations:
the returned shell operation prefixes each command with
:func:`jiuwenswarm.server.runtime.mcp.cli_sandbox.sandbox_shell_prefix` and the
connector's stored token-schema credentials. Nothing is written to disk —
tokens come from the ``CredentialStore`` (whose key lives in this process), so
disconnecting a connector stops the injection immediately.

The patch is process-wide by design: the agent may be built in the worker
process from a SysOperation card rather than the adapter's object, so a
per-instance wrap would silently miss it. It is installed only when
``is_agentos_runtime()`` is true and only touches ``OperationMode.SANDBOX``
operations; in any other deployment the process is left untouched.
"""

from __future__ import annotations

import logging
import re
import shlex
from pathlib import Path
from typing import Any, AsyncIterator

logger = logging.getLogger(__name__)

_SHELL_KEY = "shell"
_PATCHED = False


# The sandbox runs commands with a non-interactive, non-login ``/bin/sh -c``
# (ADX execd), which never reads ``~/.profile`` or ``~/.bashrc``. Source both
# explicitly so exports written by earlier tool calls remain visible, but do so
# in throwaway interactive child shells: rc files are writable from the sandbox,
# and their failures or side effects (``cd``, ``set -e``, ``exit``, syntax
# errors) must not affect the command itself. Bash cannot set ``-i`` with
# ``set``, so it is started as ``bash --norc -i`` to give ``$-`` an ``i``;
# POSIX sh uses ``sh -i`` (``ENV=`` avoids an unrelated startup file). A
# non-empty ``PS1`` handles ``[ -z "$PS1" ] && return`` guards. The child shell
# path is captured before rc files can change PATH, and an EXIT trap emits
# sanitized exports on a dedicated fd (3) even when rc calls ``exit``,
# redirects stdout, or sets its own EXIT trap. Only plain ``export`` statements
# are evaluated in the command shell (readonly attributes from ``export -p``
# are stripped), so connector overrides remain writable; cwd and shell options
# never leak and noise/failures are suppressed.
def _profile_source_snippet(filename: str) -> str:
    def child_script(dump_cmd: str, trap_guard: str) -> str:
        script = (
            '__jw_dump() { '
            'if [ "${__jw_dumped-}" = 1 ]; then return 0; fi; '
            '__jw_dumped=1; '
            'unset PWD OLDPWD SHLVL _ 2>/dev/null || :; '
            f'{dump_cmd}; '
            '}; '
            'exec 3>&1; PS1=1; '
            'trap "__jw_dump" 0; '
            f'{trap_guard}; '
            f'. "$HOME/{filename}" >/dev/null 2>&1 || :; '
            '__jw_dump'
        )
        return f"'{script}'"

    bash_script = child_script(
        'builtin compgen -e | while IFS= builtin read -r __jw_name; do '
        'case "$__jw_name" in [A-Za-z_]*) ;; *) continue ;; esac; '
        'case "$__jw_name" in *[!A-Za-z0-9_]*) continue ;; esac; '
        'builtin printf "export %s=%q\\n" "$__jw_name" "${!__jw_name}" >&3; '
        'done',
        'trap() { :; }',
    )
    sh_script = child_script(
        'export -p >&3',
        '__jw_guard_trap() { :; }; alias trap=__jw_guard_trap',
    )
    return (
        f'if [ -r "$__jw_home/{filename}" ]; then '
        'eval "$( if [ -n "${BASH_VERSION-}" ]; then '
        f'HOME="$__jw_home" "$__jw_child_shell" --norc -i -c {bash_script} '
        '</dev/null 2>/dev/null; '
        f'else HOME="$__jw_home" ENV= "$__jw_child_shell" -i -c {sh_script} '
        '</dev/null 2>/dev/null; fi )" >/dev/null 2>&1 || :; fi'
    )


_PROFILE_SOURCE_SNIPPET = (
    "__jw_home=$HOME; "
    'if [ -n "${BASH_VERSION-}" ]; then '
    '__jw_child_shell=$(command -v bash 2>/dev/null) || __jw_child_shell=/bin/bash; '
    'case "$__jw_child_shell" in /*) ;; *) __jw_child_shell=/bin/bash ;; esac; '
    '[ -x "$__jw_child_shell" ] || __jw_child_shell=/bin/bash; '
    'else '
    '__jw_child_shell=$(command -v sh 2>/dev/null) || __jw_child_shell=/bin/sh; '
    'case "$__jw_child_shell" in /*) ;; *) __jw_child_shell=/bin/sh ;; esac; '
    'fi; '
    + "; ".join(
        (
            _profile_source_snippet(".profile"),
            _profile_source_snippet(".bashrc"),
        )
    )
    + "; unset __jw_home __jw_child_shell"
)

# Credential keys come from a package's token-schema.json, which is
# marketplace-supplied data, so they must never be spliced into a shell
# statement unchecked. Only plain shell identifiers are exported.
_ENV_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _prefix() -> str:
    """Connector environment prefix (exports), or ``""`` when there is none.

    Credentials are also exported here so the wrapper does not depend on how
    the sandbox provider renders ``execute_cmd``'s ``environment`` argument.
    The wrapper applies this prefix after sourcing rc files so connector
    HOME/PATH/credentials override profile values.
    """
    parts: list[str] = []
    try:
        from jiuwenswarm.server.runtime.mcp import cli_sandbox

        parts.append(cli_sandbox.sandbox_shell_prefix())
    except Exception as exc:  # noqa: BLE001
        logger.debug("[mcp.cli_env] prefix unavailable: %s", exc)
    for key, value in _credential_env().items():
        if not _ENV_KEY_RE.fullmatch(key):
            logger.debug(
                "[mcp.cli_env] skip non-identifier credential key: %r", key,
            )
            continue
        parts.append(f"export {key}={shlex.quote(value)}")
    return "; ".join(part for part in parts if part)


def _credential_env() -> dict[str, str]:
    """Stored token-schema credentials of the installed CLI connectors.

    Only the keys declared by a connector's ``token-schema.json`` are read, and
    only for connectors with a credential file — the AgentServer environment
    (which also holds model API keys) is never forwarded.
    """
    try:
        from jiuwenswarm.common.paths import get_agent_workspace_dir
        from jiuwenswarm.server.runtime.mcp.credential import (
            CredentialStore,
            required_tokens_from_schema,
        )

        cred_dir = Path(get_agent_workspace_dir()) / "mcp" / "credentials"
        if not cred_dir.is_dir():
            return {}
        names = sorted(path.stem for path in cred_dir.glob("*.json"))
        store = CredentialStore()
    except Exception as exc:  # noqa: BLE001
        logger.debug("[mcp.cli_env] credentials unavailable: %s", exc)
        return {}
    env: dict[str, str] = {}
    for name in names:
        try:
            keys = required_tokens_from_schema(name)
            stored = store.get_all(name) if keys else {}
        except Exception:  # noqa: BLE001 — one bad file must not block the rest
            continue
        for key in keys:
            value = stored.get(key)
            if value is not None:
                env[key] = str(value)
    return env


class _CliEnvShellOperation:
    """Proxy adding the connector environment to sandbox shell calls."""

    def __init__(self, inner: Any) -> None:
        object.__setattr__(self, "_inner", inner)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    @staticmethod
    def _wrap(command: Any) -> Any:
        if not isinstance(command, str) or not command:
            return command
        # The sandbox provider may prepend ``cd <cwd> && export <env> && ...``.
        # Keep the whole wrapper in a single compound command so an upstream
        # ``&&`` condition still gates the target command instead of being
        # truncated by an internal ``;``.
        # Read rc files from the original HOME first, then apply connector
        # overrides (HOME/PATH/credentials) so profiles cannot shadow them.
        parts = ["true", _PROFILE_SOURCE_SNIPPET]
        prefix = _prefix()
        if prefix:
            parts.append(prefix)
        parts.append(command)
        return "{\n" + "\n".join(parts) + "\n}"

    async def execute_cmd(self, command: str, *args: Any, **kwargs: Any) -> Any:
        return await self._inner.execute_cmd(self._wrap(command), *args, **kwargs)

    async def execute_cmd_background(
        self, command: str, *args: Any, **kwargs: Any
    ) -> Any:
        return await self._inner.execute_cmd_background(
            self._wrap(command), *args, **kwargs
        )

    async def execute_cmd_stream(
        self, command: str, *args: Any, **kwargs: Any
    ) -> AsyncIterator[Any]:
        async for item in self._inner.execute_cmd_stream(
            self._wrap(command), *args, **kwargs
        ):
            yield item


def _should_wrap(sys_operation: Any) -> bool:
    """True for AgentOS sandbox operations only."""
    mode = getattr(sys_operation, "mode", None)
    if mode is not None and str(getattr(mode, "value", mode)).lower() != "sandbox":
        return False
    try:
        from jiuwenswarm.server.runtime.mcp import cli_sandbox

        return cli_sandbox.sandbox_cli_enabled()
    except Exception:  # noqa: BLE001
        return False


def wrap_shell_operation(sys_operation: Any, shell_operation: Any) -> Any:
    """Return *shell_operation*, wrapped when it belongs to a sandbox.

    Exposed for the patched ``SysOperation.shell`` and for tests; a failure
    here must never break tool construction, so it degrades to the raw object.
    """
    try:
        if isinstance(shell_operation, _CliEnvShellOperation):
            return shell_operation
        if not _should_wrap(sys_operation):
            return shell_operation
        wrapped = _CliEnvShellOperation(shell_operation)
        instances = getattr(sys_operation, "_instances", None)
        if isinstance(instances, dict):
            instances[_SHELL_KEY] = wrapped
        return wrapped
    except Exception as exc:  # noqa: BLE001
        logger.warning("[mcp.cli_env] wrap failed: %s", exc)
        return shell_operation


def install_shell_patch() -> None:
    """Route every sandbox ``SysOperation.shell()`` through the wrapper.

    Idempotent and best effort: any failure leaves openjiuwen untouched, so a
    provider/API change can never break agent startup. Both the AgentServer and
    the runtime worker call this at startup because agents may be built in
    either process.
    """
    global _PATCHED
    if _PATCHED:
        return
    try:
        from jiuwenswarm.common.agentos_runtime import is_agentos_runtime

        if not is_agentos_runtime():
            # Keep the process untouched outside AgentOS: the connector CLI
            # sandbox path (and this workaround) only exists there.
            return
        from openjiuwen.core.sys_operation import SysOperation

        original = SysOperation.shell

        def shell(self: Any) -> Any:
            return wrap_shell_operation(self, original(self))

        SysOperation.shell = shell  # type: ignore[method-assign]
        _PATCHED = True
        logger.info("[mcp.cli_env] sandbox shell patch installed")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[mcp.cli_env] install failed: %s", exc)


__all__ = ["install_shell_patch", "wrap_shell_operation"]

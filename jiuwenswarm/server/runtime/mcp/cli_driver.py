# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""CLI driver.

Orchestrates the lifecycle of a CLI-based MCP per its ``cli.json`` manifest:
install the runtime, check the version, run the OAuth auth steps, poll auth
status, and logout (unauth).

Manifest variants supported:
  * feishu-style: ``auth`` is a list of steps, ``status.statusMatchJson`` is a
    dict (exact field match).
  * awesun-style: ``auth`` is a single object, ``statusMatch`` is a substring,
    ``authUrlDomain``/``authWaitForExit`` live at the top level.
"""

from __future__ import annotations

import logging
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any, Callable

from jiuwenswarm.common.runtime_platform import is_harmony_runtime as _is_harmony_runtime
from jiuwenswarm.common.paths import get_workspace_dir  # re-export for test patches
from jiuwenswarm.server.runtime.mcp.paths import resolve_mcp_workspace_dir
from jiuwenswarm.server.runtime.mcp.package_manifest import resolve_mcp_package

logger = logging.getLogger(__name__)


def _mcp_workspace_dir() -> Path:
    return resolve_mcp_workspace_dir(get_workspace_dir)


def _packages_dir() -> Path:
    """Marketplace 包目录：<workspace>/mcp/mcp_builtins/."""
    return _mcp_workspace_dir() / "mcp" / "mcp_builtins"


def _hub_packages_dir() -> Path:
    return _mcp_workspace_dir() / "mcp" / "mcp_hub"


# Auth processes started in non-blocking mode (authWaitForExit). Keyed by MCP
# name; the value is the running Popen, or a cli_sandbox.DetachedAuthProcess
# when the login runs inside the AgentOS tool sandbox. Both expose
# ``poll()`` / ``kill()``. Pollable from complete_cli_auth.
_PENDING_AUTH_PROCS: dict[str, Any] = {}
# How many times each MCP's login was cancelled. Unlike the registry's cancel
# marker this is never reset, so a login that was still starting when the user
# cancelled notices it even after a reconnect cleared the marker.
_AUTH_CANCEL_COUNTS: dict[str, int] = {}
# Guards the two maps above. Never held while a process is started, probed or
# killed: those can block on sandbox I/O.
_AUTH_LOCK = threading.Lock()

# How long to watch an authWaitForExit CLI for the URL it prints before
# handing control back to the frontend.
_AUTH_URL_WAIT_S = 8.0
# Domain-only steps need the URL captured (the frontend opens it), so keep
# the old synchronous-runner cap.
_AUTH_URL_WAIT_DOMAIN_S = 120.0


def _track_auth_proc(proc: Any) -> None:
    """Remember a login process so Worker exit can stop it."""
    from jiuwenswarm.common.owned_subprocess import is_tracked_popen, register_owned_killer, register_popen

    pid = getattr(proc, "pid", None)
    if is_tracked_popen(proc):
        register_popen(proc, process_group=False, label="mcp-cli-auth")
        return
    if isinstance(pid, int) and not isinstance(pid, bool) and callable(getattr(proc, "kill", None)):
        register_owned_killer(pid, proc.kill, label="mcp-cli-auth")


def _kill_auth_proc(proc: Any) -> None:
    """Stop a login process started here (best effort)."""
    from jiuwenswarm.common.owned_subprocess import stop_owned_process

    pid = getattr(proc, "pid", None)
    if isinstance(pid, int) and not isinstance(pid, bool) and stop_owned_process(pid):
        return
    try:
        proc.kill()
    except Exception:  # noqa: BLE001
        pass


def _auth_cancel_count(name: str) -> int:
    with _AUTH_LOCK:
        return _AUTH_CANCEL_COUNTS.get(name, 0)


def _register_auth_proc(name: str, proc: Any, cancel_count: int) -> bool:
    """Make *proc* the pending login of *name*, replacing a stale one.

    Args:
        name: MCP name.
        proc: Login process that was just started.
        cancel_count: Cancel count read before the login was started.

    Returns:
        False when the login was cancelled in the meantime. *proc* is killed
        then; the pending login is left alone, it belongs to a newer connect.
    """
    _track_auth_proc(proc)
    with _AUTH_LOCK:
        accepted = _AUTH_CANCEL_COUNTS.get(name, 0) == cancel_count
        surplus = _PENDING_AUTH_PROCS.get(name) if accepted else proc
        if accepted:
            _PENDING_AUTH_PROCS[name] = proc
    if surplus is not None:
        _kill_auth_proc(surplus)
    return accepted


def _release_auth_proc(name: str, proc: Any) -> None:
    """Forget *proc* after it exited, unless a newer login took its place."""
    from jiuwenswarm.common.owned_subprocess import forget_owned_process

    with _AUTH_LOCK:
        if _PENDING_AUTH_PROCS.get(name) is not proc:
            return
        del _PENDING_AUTH_PROCS[name]
    forget_owned_process(getattr(proc, "pid", 0))
    discard_log = getattr(proc, "discard_log", None)
    if discard_log is not None:
        discard_log()


def cancel_pending_auth_proc(name: str) -> None:
    """Cancel the login of *name*: kill the pending proc, if any (idempotent).

    Lets the MCP registry abort a CLI OAuth flow the user cancelled
    (``mcp.cancel_connect``). A login that is still starting is not pending
    yet; it is stopped by :func:`_register_auth_proc` instead.
    """
    with _AUTH_LOCK:
        _AUTH_CANCEL_COUNTS[name] = _AUTH_CANCEL_COUNTS.get(name, 0) + 1
        proc = _PENDING_AUTH_PROCS.pop(name, None)
    if proc is not None:
        _kill_auth_proc(proc)


def _platform_key() -> str:
    sysname = platform.system()
    if sysname == "Windows":
        return "win32"
    if sysname == "Darwin":
        return "darwin"
    if sysname == "Linux":
        return "linux"
    return sysname.lower()


def _pick_per_platform(spec: Any) -> str | None:
    if isinstance(spec, str):
        return spec
    if not isinstance(spec, dict):
        return None
    pk = _platform_key()
    val = spec.get(pk) or spec.get("linux") or spec.get("darwin") or spec.get("win32")
    return val if isinstance(val, str) else None


CommandRunner = Callable[[str], "CommandResult"]


def _credential_env(
    env: dict[str, str] | None, keys: list[str]
) -> dict[str, str] | None:
    """Return the token-schema entries of *env* (never host-only keys).

    ``_build_cred_env`` starts from ``dict(os.environ)`` and adds the tokens
    declared by the connector's token-schema, so *keys* — not a diff against
    ``os.environ`` — identify the variables that have to follow the CLI into
    the sandbox. ``CliDriver.__init__`` also rewrites the host ``PATH`` after
    the snapshot is taken, which a diff would mistake for a credential and
    forward into the sandbox.
    """
    if not env:
        return None
    picked = {k: env[k] for k in keys if k in env}
    return picked or None


# Injector for authWaitForExit non-blocking start (tests). Returns (proc, initial_output).
ProcRunner = Callable[[str], tuple[Any, str]]


# Structured CommandResult failure kind. Empty string = unclassified.
# binary_not_found: executable/runtime not on PATH (FileNotFoundError / WinError 2
# / ENOENT), distinct from "ran but returned non-zero". Lets the connect flow
# tell the user "install node" instead of dumping WinError 2.
ERR_BINARY_NOT_FOUND = "binary_not_found"
# install_script_dep: the package's npm/gem install script could not find
# PowerShell (npm postinstall "spawn powershell.exe ENOENT"). Runtime exists;
# surface "enable/restore PowerShell" instead of the generic "version too low".
ERR_INSTALL_SCRIPT_DEP = "install_script_dep"


@dataclass
class CommandResult:
    command: str
    returncode: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    # Failure kind (see ERR_* constants). Set by default_runner; read by
    # CliDriver.install to map FileNotFoundError onto a user-actionable error.
    error_kind: str = ""

    @property
    def succeeded(self) -> bool:
        return self.returncode == 0 and not self.timed_out

    @property
    def combined_output(self) -> str:
        return f"{self.stdout}\n{self.stderr}".strip()


_SHELL_FORBIDDEN_FIRST = {"bash", "cmd", "/bin/sh", "sh"}
_SHELL_FORBIDDEN_SECOND = "-c"


def _is_binary_not_found(exc: BaseException) -> bool:
    """True when *exc* means the executable/runtime is missing from PATH.

    Matches on type (FileNotFoundError) and errno (ENOENT==2) rather than
    locale-dependent substrings, so classification is stable across
    Chinese/English Windows.
    """
    if isinstance(exc, FileNotFoundError):
        return True
    errno = getattr(exc, "errno", None)
    if errno == 2:  # errno.ENOENT
        return True
    return False


# Install-script output meaning the script needs PowerShell: npm postinstall's
# "spawn powershell.exe ENOENT", or cmd's "'powershell' is not recognized".
# Generic ENOENT/network text must NOT match (stays unclassified downstream).
_POWERSHELL_SCRIPT_DEP_RE = re.compile(
    r"spawn\s+\S*[Pp]owershell(?:\.exe)?\S*\s+ENOENT"
    r"|['\"]?[Pp]owershell(?:\.exe)?['\"]?\s+(?:is not recognized|not found)"
)


def _is_powershell_script_dep(output: str) -> bool:
    """True when a failed install's output shows its script needs PowerShell.
    Text-anchored only, so CLIs that don't depend on it are never misclassified."""
    return bool(_POWERSHELL_SCRIPT_DEP_RE.search(output or ""))


# Sandbox login shells start even when the CLI is missing, so the missing
# binary surfaces as shell text instead of the host runner's FileNotFoundError
# / ENOENT. Used to classify a detached login that exited without an auth URL.
_BINARY_NOT_FOUND_OUTPUT_RE = re.compile(
    r"command not found|: not found\b|: No such file or directory"
)


def _is_binary_not_found_output(output: str) -> bool:
    """True when the shell output says the command's binary does not exist."""
    return bool(_BINARY_NOT_FOUND_OUTPUT_RE.search(output or ""))


def _safe_split_command(command: str) -> list[str]:
    """Split a command string into an argv list for ``shell=False``.

    Enforces the two hard rules G.EDV.04 requires for shell=False to be safe:
    the first element must NOT be a shell binary (bash/cmd/sh/...), and the
    second must NOT be ``-c``. cli.json commands are trusted (bin name +
    args), but we assert this explicitly rather than relying on the data.

    On Windows, resolves a bare first arg (e.g. ``npm``) to its full path via
    ``shutil.which`` (which searches PATHEXT — finds ``npm.CMD``). CreateProcess
    does NOT do PATHEXT resolution, so a bare ``npm`` fails with WinError 2
    even though ``npm.CMD`` is on PATH. This is the price of ``shell=False``;
    the lookup here restores what the cmd shell used to do. HarmonyOS also
    resolves bare HNP executables because its Python posix_spawn path can
    return ENOENT even when PATH contains the executable. Other POSIX
    platforms retain the existing bare-command behavior. The shell-binary ban above runs on the
    bare name, before resolution, so ``cmd``/``sh`` are still refused.
    """
    parts = shlex.split(command)
    if not parts:
        raise ValueError("empty command")
    first = parts[0].lower()
    if first in _SHELL_FORBIDDEN_FIRST:
        raise ValueError(f"refusing to run shell binary '{first}' as first arg")
    if len(parts) > 1 and parts[1] == _SHELL_FORBIDDEN_SECOND:
        raise ValueError("refusing '-c' as second arg (shell invocation)")
    if (sys.platform == "win32" or _is_harmony_runtime()) and not os.path.dirname(parts[0]):
        resolved = shutil.which(parts[0])
        if resolved:
            parts[0] = resolved
    return parts


def _binary_dir_from_package() -> str | None:
    """Return a workspace staging dir where bare ``gitcode`` resolves to the
    gc_cli pre-built binary, else None.

    The ``gc_cli`` wheel ships its binary as ``gc-<os>-<arch>``, not as
    ``gitcode``, so adding its dir to PATH alone doesn't resolve the manifest's
    bare ``gitcode version``.  We create a thin ``gitcode``/``gitcode.bat``
    launcher there (mirroring the frozen-exe spec's rename to ``gitcode.exe``).
    """
    try:
        from gc_cli.wrapper import get_binary_path  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        binary = get_binary_path()
    except Exception:  # noqa: BLE001
        return None
    if not binary or not binary.is_file():
        return None

    staging = _mcp_workspace_dir() / "mcp" / ".cli_bin" / "gitcode"
    staging.mkdir(parents=True, exist_ok=True)

    if sys.platform == "win32":
        wrapper = staging / "gitcode.bat"
        wrapper.write_text(f'@"{binary}" %*\n', encoding="utf-8")
    else:
        wrapper = staging / "gitcode"
        wrapper.write_text(f'#!/bin/sh\nexec "{binary}" "$@"\n')
        wrapper.chmod(0o755)

    return str(staging)


def default_runner(command: str, timeout: float = 120.0, env: dict[str, str] | None = None) -> CommandResult:
    try:
        proc = subprocess.run(  # noqa: S603 - command from trusted cli.json
            _safe_split_command(command),
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
        )
        return CommandResult(
            command=command,
            returncode=proc.returncode,
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
        )
    except subprocess.TimeoutExpired as exc:
        return CommandResult(
            command=command,
            returncode=-1,
            stdout=(exc.stdout or "") if isinstance(exc.stdout, str) else "",
            stderr=(exc.stderr or "") if isinstance(exc.stderr, str) else "",
            timed_out=True,
        )
    except (OSError, ValueError) as exc:
        return CommandResult(
            command=command,
            returncode=-1,
            stderr=str(exc),
            error_kind=ERR_BINARY_NOT_FOUND if _is_binary_not_found(exc) else "",
        )


def _parse_version(text: str) -> str | None:
    if not text:
        return None
    match = re.search(r"(\d+\.\d+(?:\.\d+)*)", text)
    return match.group(1) if match else None


def _version_eq(a: str, b: str) -> bool:
    """Exact version equality, tolerant of a missing ``packaging``.

    A CLI manifest pins an exact version: its subcommand output (auth/status)
    is tied to that version, so a newer/older install is not interchangeable.
    Compare for equality rather than ``>=``.
    """
    try:
        from packaging.version import parse as _parse
        return _parse(a) == _parse(b)
    except Exception:  # noqa: BLE001
        return a == b


def _pin_init_command(init_cmd: str, min_version: str) -> str:
    """Fill the ``{version}`` placeholder in *init_cmd* with *min_version*.

    cli.json ``init`` commands pin the exact version via the placeholder
    (e.g. ``npm install -g @wecom/cli@{version}`` → ``...@0.1.9``) so the
    install produces the same version the manifest's subcommands were written
    against. Manifests without the placeholder are returned unchanged.
    """
    if not init_cmd or not min_version:
        return init_cmd
    return init_cmd.replace("{version}", min_version)


_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


def _extract_url(text: str, domain_hint: str = "") -> str | None:
    if not text:
        return None
    matches = _URL_RE.findall(text)
    if not matches:
        return None
    if domain_hint:
        for url in matches:
            if domain_hint in url:
                return url
    return matches[0]


@dataclass
class CliManifest:
    runtime_type: str = ""
    runtime_version: str = ""
    init_cmd: str = ""
    version_cmd: str = ""
    min_version: str = ""
    auth_steps: list[dict[str, Any]] = field(default_factory=list)
    unauth_cmd: str = ""
    status_cmd: str = ""
    status_match: dict[str, str] = field(default_factory=dict)
    status_match_str: str = ""
    # cli.json top-level ``authSuppressBrowser`` (bool): when true, the CLI
    # binary opens the browser itself (e.g. dingtalk's ``dws auth login -y``);
    # when false/absent, the CLI only prints the URL and the frontend must open
    # it. Used to decide whether to surface auth_url to the frontend.
    auth_suppress_browser: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CliManifest":
        runtime = data.get("runtime") or {}
        ver_check = data.get("versionCheck") or {}
        init = data.get("init") or {}
        auth = data.get("auth") or []
        unauth = data.get("unAuth") or {}
        status = data.get("status") or {}
        top_domain = str(data.get("authUrlDomain", "")).strip()
        top_wait = bool(data.get("authWaitForExit", False))
        # auth: list (feishu multi-step) or single object (awesun).
        if isinstance(auth, dict):
            auth = [
                {
                    **auth,
                    "authUrlDomain": auth.get("authUrlDomain", top_domain),
                    "authWaitForExit": auth.get("authWaitForExit", top_wait)
                }
            ]
        auth_steps = [s for s in auth if isinstance(s, dict)]
        # status: {plat: cmd} map or plain string.
        status_cmd = _pick_per_platform(status) \
            if isinstance(status, dict) else \
                (str(status) if isinstance(status, str) else "")
        # match: feishu statusMatchJson (dict, top-level) or awesun
        # statusMatch (substring). statusMatchJson lives at the cli.json top
        # level (sibling of ``status``), not inside the ``status`` object.
        sm = data.get("statusMatch") or (status.get("statusMatch") if isinstance(status, dict) else None)
        status_match_str = str(sm) if isinstance(sm, str) and sm else ""
        status_match_json = data.get("statusMatchJson") or {}
        if not isinstance(status_match_json, dict):
            status_match_json = {}
        return cls(
            runtime_type=str(runtime.get("type", "")).strip(),
            runtime_version=str(runtime.get("version", "")).strip(),
            init_cmd=_pick_per_platform(init) or "",
            version_cmd=_pick_per_platform(ver_check.get("command")) or "",
            min_version=str(ver_check.get("minVersion", "")).strip(),
            auth_steps=auth_steps,
            unauth_cmd=_pick_per_platform(unauth) or "",
            status_cmd=status_cmd,
            status_match=status_match_json,
            status_match_str=status_match_str,
            auth_suppress_browser=bool(data.get("authSuppressBrowser", False)),
        )


def load_cli_manifest(name: str) -> CliManifest | None:
    import json
    n = str(name or "").strip()
    if not n:
        return None
    package = resolve_mcp_package(n, _packages_dir(), _hub_packages_dir())
    if package is None or package.integration_type != "cli" or package.integration_file is None:
        return None
    path = package.integration_file
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("[cli_driver] failed to read %s: %s", path, exc)
        return None
    return CliManifest.from_dict(data if isinstance(data, dict) else {})


@dataclass
class InstallResult:
    name: str
    installed: bool
    version: str | None
    min_version: str
    version_ok: bool
    error: str = ""
    # Mirrors CommandResult.error_kind; set when a command's binary was missing
    # so _connect_cli raises MCP_RUNTIME_MISSING instead of a raw WinError string.
    error_kind: str = ""
    # True when the CLI's own versionCheck binary is missing (CLI not installed,
    # as opposed to npm/node missing); maps to MCP_CLI_INCOMPLETE + install_cmd.
    cli_binary_missing: bool = False
    # cli.json runtime.type (e.g. "node"/"python"), surfaced so the frontend
    # hint can name the missing dependency. Empty when the manifest has no runtime.
    runtime: str = ""
    # cli.json init command for the current platform, surfaced on incomplete
    # failures so the frontend can show the exact upgrade command.
    install_cmd: str = ""


@dataclass
class AuthStepResult:
    name: str
    step_index: int
    command: str
    succeeded: bool
    needs_user_action: bool
    auth_url: str | None = None
    auth_domain: str = ""
    output: str = ""
    error: str = ""
    # Mirrors CommandResult.error_kind; set when the auth command's binary was
    # missing so _connect_cli raises MCP_CLI_INCOMPLETE instead of a raw error.
    error_kind: str = ""


@dataclass
class StatusResult:
    name: str
    authenticated: bool
    matched: dict[str, str] = field(default_factory=dict)
    output: str = ""


class CliDriver:
    def __init__(
        self,
        name: str,
        manifest: CliManifest | None = None,
        runner: CommandRunner | None = None,
        proc_runner: "ProcRunner | None" = None,
    ) -> None:
        self.name = str(name or "").strip()
        self._auth_cancel_count = _auth_cancel_count(self.name)
        self.manifest = manifest or load_cli_manifest(self.name) or CliManifest()
        # token-schema keys whose values were merged into the environment;
        # kept so the sandbox receives exactly those variables.
        self._cred_keys: list[str] = []
        # Credential-derived env to inject into spawned CLI subprocesses. Some
        # CLI MCPs (gitcode) authenticate via an env-var token the CLI's own
        # ``auth status`` reads (gitcode reads GITCODE_TOKEN/GC_TOKEN from env)
        # — NOT via OAuth. token-schema.json declares the required env keys;
        # CliDriver merges the stored tokens into the subprocess env so
        # ``status``/``install`` run with the token visible, and the absent
        # ``auth login`` step never needs to run. None when the MCP has no
        # token-schema (feishu/dingtalk/wecom — pure OAuth) → env inherits the
        # parent process unchanged, so OAuth CLIs are unaffected.
        self._cred_env = self._build_cred_env()
        if runner is not None:
            # Test path: caller injects its own runner; don't touch env (tests
            # are pure logic and don't stand up a real workspace/credential store).
            self._runner = runner
        else:
            cred_env = self._cred_env
            # 将包内置的 gitcode 启动器目录注入 PATH，使 manifest 的裸命令
            # （如 ``gitcode version``）无需 pip install 即可找到。注入父进程
            # os.environ 而非仅 cred_env：Windows 的 CreateProcess 与
            # _safe_split_command 按父环境 PATH 解析裸可执行名。
            _bin_dir = _binary_dir_from_package()
            if _bin_dir:
                _cur = os.environ.get("PATH", "")
                _prefix = f"{_bin_dir}{os.pathsep}"
                if _cur:
                    os.environ["PATH"] = (
                        _cur if _cur.startswith(_prefix) else f"{_prefix}{_cur}"
                    )
                else:
                    os.environ["PATH"] = _bin_dir
                if cred_env is not None:
                    cred_env = dict(cred_env)
                    cred_env["PATH"] = (
                        f"{_prefix}{cred_env.get('PATH', _cur)}"
                    )
            self._runner = (
                (lambda cmd: default_runner(cmd, env=cred_env))
                if cred_env is not None
                else (lambda cmd: default_runner(cmd))
            )
        # AgentOS: the CLI must live where the agent will run it, i.e. in the
        # tool sandbox, not on the AgentServer filesystem. When that sandbox is
        # enabled every lifecycle command (versionCheck/init/status/auth/
        # unAuth) is routed there; see cli_sandbox.
        self._sandbox_env: dict[str, str] | None = None
        self._sandbox_runner: CommandRunner | None = None
        if runner is None:
            self._sandbox_runner = self._build_sandbox_runner(self._cred_env)
            if self._sandbox_runner is not None:
                self._runner = self._sandbox_runner
        # Optional injector for authWaitForExit start (tests); default uses real Popen.
        self._proc_runner = proc_runner

    def _build_sandbox_runner(self, cred_env: dict[str, str] | None) -> CommandRunner | None:
        """Return a runner that executes commands inside the tool sandbox.

        Returns ``None`` when this is not an AgentOS deployment or its tool
        sandbox is disabled, in which case every command keeps running on the
        AgentServer exactly as before.
        """
        try:
            from jiuwenswarm.server.runtime.mcp import cli_sandbox
        except Exception as exc:  # noqa: BLE001
            logger.warning("[cli_driver] sandbox runner unavailable: %s", exc)
            return None
        if not cli_sandbox.sandbox_cli_enabled():
            return None
        # Only the credential-derived keys travel into the sandbox; the rest of
        # the parent environ carries host paths that are meaningless there.
        self._sandbox_env = _credential_env(cred_env, self._cred_keys)
        logger.info(
            "[cli_driver] %s CLI lifecycle commands run inside the tool sandbox", self.name,
        )
        return lambda cmd: cli_sandbox.run_in_sandbox(cmd, extra_env=self._sandbox_env)

    def _build_cred_env(self) -> dict[str, str] | None:
        """Merge this MCP's CredentialStore tokens (keyed by its token-schema
        required fields) onto os.environ for the CLI subprocess.

        Returns None when the MCP has no token-schema (no env injection —
        OAuth CLIs) or the store is unreadable; None means "inherit parent
        env", the pre-existing behavior.
        """
        if not self.name:
            return None
        try:
            from jiuwenswarm.server.runtime.mcp.credential import (
                CredentialStore,
                required_tokens_from_schema,
            )
        except Exception:  # noqa: BLE001
            return None
        try:
            keys = required_tokens_from_schema(self.name)
        except Exception:  # noqa: BLE001
            return None
        if not keys:
            return None
        self._cred_keys = list(keys)
        try:
            stored = CredentialStore().get_all(self.name)
        except Exception:  # noqa: BLE001
            return None
        if not stored:
            return None
        env = dict(os.environ)
        for k in keys:
            v = stored.get(k)
            if v is not None:
                env[k] = str(v)
        return env

    def install(self) -> InstallResult:
        m = self.manifest
        err = ""
        version: str | None = None
        version_ok = True
        kind = ""
        cli_binary_missing = False
        # Pin the install command to the manifest's exact version: the CLI's
        # subcommand output (auth/status) is tied to that version, so installing
        # the latest would make statusMatch unreliable. `{version}` is filled
        # from versionCheck.minVersion; manifests without it are unchanged.
        init_cmd = _pin_init_command(m.init_cmd, m.min_version)
        # Version-check first: if the CLI is already installed at the exact
        # pinned version, skip the (potentially slow, network-bound) init step
        # entirely. Only fall back to init when the version mismatches or
        # cannot be parsed.
        if m.version_cmd:
            res = self._runner(m.version_cmd)
            version = _parse_version(res.combined_output)
            if m.min_version and version:
                version_ok = _version_eq(version, m.min_version)
                if not version_ok:
                    logger.warning("[cli_driver] %s version %s != required %s", self.name, version, m.min_version)
            elif m.min_version and not version:
                version_ok = False
                err = f"could not parse version from: {res.combined_output}"
            if res.error_kind == ERR_BINARY_NOT_FOUND:
                kind = ERR_BINARY_NOT_FOUND
                # The CLI itself is missing, not its package manager.
                cli_binary_missing = True
        if version_ok and version:
            # CLI already present at the pinned version — skip init.
            logger.info("[cli_driver] %s skip init (version %s ok)", self.name, version)
        elif init_cmd:
            res = self._runner(init_cmd)
            init_failed = not res.succeeded
            if init_failed:
                err = f"init failed (rc={res.returncode}): {res.combined_output}"
                logger.warning("[cli_driver] %s init failed: %s", self.name, err)
            if res.error_kind == ERR_BINARY_NOT_FOUND:
                kind = ERR_BINARY_NOT_FOUND
            elif init_failed and _is_powershell_script_dep(res.combined_output):
                # Package installer needs PowerShell; surface it instead of the
                # generic "version too low".
                kind = ERR_INSTALL_SCRIPT_DEP
            # re-check version after install (same runner: the binary the init
            # just produced is only visible where init ran)
            if m.version_cmd:
                res2 = self._runner(m.version_cmd)
                version = _parse_version(res2.combined_output)
                if m.min_version and version:
                    version_ok = _version_eq(version, m.min_version)
                elif m.min_version:
                    version_ok = False
                    err = (err + "; " if err else "") + f"could not parse version after init: {res2.combined_output}"
                if res2.error_kind == ERR_BINARY_NOT_FOUND and not kind:
                    # A failed init already diagnosed the cause; don't override it.
                    kind = ERR_BINARY_NOT_FOUND
        return InstallResult(
            name=self.name, installed=True,
            version=version, min_version=m.min_version,
            version_ok=version_ok, error=err, error_kind=kind,
            cli_binary_missing=cli_binary_missing,
            runtime=m.runtime_type, install_cmd=init_cmd,
        )

    def auth_step(self, index: int = 0) -> AuthStepResult:
        m = self.manifest
        steps = m.auth_steps
        if index < 0 or index >= len(steps):
            return AuthStepResult(
                name=self.name,
                step_index=index,
                command="",
                succeeded=False,
                needs_user_action=False,
                error=f"auth step {index} out of range (have {len(steps)})"
            )
        step = steps[index]
        # feishu: step = {"command": {plat:cmd}, "skipIf":...};
        # awesun: step itself is the {plat:cmd} map (no "command" key).
        cmd_spec = step.get("command") if "command" in step else step
        cmd = _pick_per_platform(cmd_spec) or ""
        if not cmd:
            return AuthStepResult(
                name=self.name, step_index=index, command="",
                succeeded=False, needs_user_action=False,
                error="no command for this platform"
            )
        skip_cmd = _pick_per_platform(step.get("skipIf")) or ""
        if skip_cmd:
            skip_res = self._runner(skip_cmd)
            if skip_res.succeeded:
                return AuthStepResult(
                    name=self.name, step_index=index, command=skip_cmd,
                    succeeded=True, needs_user_action=False,
                    output=skip_res.combined_output
                )
        domain = str(step.get("authUrlDomain", "")).strip()
        wait_for_exit = bool(step.get("authWaitForExit"))
        # authUrlDomain commands print a URL and then block for the user, so
        # they must start non-blocking even without authWaitForExit.
        if wait_for_exit or domain:
            return self._start_auth_proc(
                index, cmd, domain,
                url_wait_s=_AUTH_URL_WAIT_S if wait_for_exit else _AUTH_URL_WAIT_DOMAIN_S,
            )
        res = self._runner(cmd)
        url = _extract_url(res.combined_output, domain) if domain else None
        return AuthStepResult(
            name=self.name, step_index=index, command=cmd,
            succeeded=res.succeeded, needs_user_action=bool(domain),
            auth_url=url, auth_domain=domain,
            output=res.combined_output,
            error="" if res.succeeded else f"rc={res.returncode}: {res.combined_output}",
            error_kind=res.error_kind if not res.succeeded else "",
        )

    def _start_auth_proc(
        self, index: int, cmd: str, domain: str, *,
        url_wait_s: float | None = None,
    ) -> AuthStepResult:
        """Start a blocking auth command non-blocking, capture its auth URL.

        The subprocess keeps running (blocking until OAuth completes); we read
        stdout until the URL appears or the wait window closes, then return an
        auth_required sentinel. The proc is stashed in ``_PENDING_AUTH_PROCS``
        for :meth:`auth_proc_done` / :meth:`status` to poll.
        """
        if self._proc_runner is not None:
            # Test path: injector returns (proc, initial_output_string).
            proc, out = self._proc_runner(cmd)
            if not _register_auth_proc(self.name, proc, self._auth_cancel_count):
                return self._cancelled_auth_step(index, cmd)
            url = _extract_url(out, domain) if domain else None
            return AuthStepResult(
                name=self.name, step_index=index, command=cmd,
                succeeded=True, needs_user_action=True,
                auth_url=url, auth_domain=domain, output=out
            )
        if self._sandbox_runner is not None:
            return self._start_sandbox_auth_proc(index, cmd, domain, url_wait_s=url_wait_s)
        import time
        try:
            proc = subprocess.Popen(  # noqa: S603 - command from trusted cli.json
                _safe_split_command(cmd),
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._cred_env,
            )
        except (OSError, ValueError) as exc:
            return AuthStepResult(
                name=self.name, step_index=index, command=cmd,
                succeeded=False, needs_user_action=False,
                error=f"failed to start auth: {exc}",
                error_kind=ERR_BINARY_NOT_FOUND if _is_binary_not_found(exc) else "",
            )
        if not _register_auth_proc(self.name, proc, self._auth_cancel_count):
            return self._cancelled_auth_step(index, cmd)
        chunks: list[str] = []

        def _drain() -> None:
            try:
                chunks.extend(proc.stdout)
            except (OSError, ValueError):
                pass  # pipe closed during teardown

        drain: threading.Thread | None = None
        if proc.stdout is not None:
            # readline() would block past the deadline on a silent login.
            drain = threading.Thread(target=_drain, daemon=True)
            drain.start()
        deadline = time.time() + (_AUTH_URL_WAIT_S if url_wait_s is None else url_wait_s)
        url: str | None = None
        while time.time() < deadline:
            if domain:
                url = _extract_url("".join(chunks), domain)
            if url or proc.poll() is not None:
                break
            time.sleep(0.1)
        if drain is not None:
            drain.join(timeout=0.5)
        out = "".join(chunks)
        if domain:
            url = _extract_url(out, domain) or url
        return AuthStepResult(
            name=self.name, step_index=index, command=cmd,
            succeeded=True, needs_user_action=True,
            auth_url=url, auth_domain=domain, output=out
        )

    def _start_sandbox_auth_proc(
        self, index: int, cmd: str, domain: str, *,
        url_wait_s: float | None = None,
    ) -> AuthStepResult:
        """Start an authWaitForExit command detached inside the tool sandbox.

        A sandbox ``execute_cmd`` blocks until the process exits, so the login
        is launched with :func:`cli_sandbox.start_detached` (own session, pid
        file, log file) instead of being streamed. The auth URL is read back
        from the log within the wait window; liveness afterwards comes from the
        pid, which keeps :meth:`auth_proc_done` and the cancel path unchanged.
        """
        import time

        from jiuwenswarm.server.runtime.mcp import cli_sandbox

        paths = cli_sandbox.auth_paths(self.name)
        if paths is None:
            return AuthStepResult(
                name=self.name, step_index=index, command=cmd,
                succeeded=False, needs_user_action=False,
                error="failed to start auth: sandbox runtime dir unavailable",
            )
        pid_path, log_path = paths
        pid = cli_sandbox.start_detached(
            cmd, pid_path=pid_path, log_path=log_path, extra_env=self._sandbox_env,
        )
        if pid is None:
            return AuthStepResult(
                name=self.name, step_index=index, command=cmd,
                succeeded=False, needs_user_action=False,
                error="failed to start auth in the tool sandbox",
            )
        proc = cli_sandbox.DetachedAuthProcess(pid, log_path)
        if not _register_auth_proc(self.name, proc, self._auth_cancel_count):
            return self._cancelled_auth_step(index, cmd)
        url: str | None = None
        out = ""
        exited = False
        deadline = time.time() + (_AUTH_URL_WAIT_S if url_wait_s is None else url_wait_s)
        while time.time() < deadline:
            text = cli_sandbox.read_text(log_path)
            if text:
                out = text
                if domain:
                    url = _extract_url(text, domain)
                    if url:
                        break
            if proc.poll() is not None:
                # The login exited on its own (e.g. it opened the browser
                # itself); keep whatever the log holds and stop waiting.
                out = cli_sandbox.read_text(log_path) or out
                exited = True
                break
            time.sleep(0.5)
        if exited and url is None and _is_binary_not_found_output(out):
            # ``start_detached`` hands the command to the sandbox shell, which
            # starts fine even when the CLI is missing: the pid exists, but the
            # login is already gone and the log only holds "command not found".
            # Report the same binary_not_found the host Popen path gets from
            # ENOENT, otherwise the frontend shows an OAuth step with no URL.
            _release_auth_proc(self.name, proc)
            return AuthStepResult(
                name=self.name, step_index=index, command=cmd,
                succeeded=False, needs_user_action=False,
                error=f"auth command not found: {out.strip()[-500:]}",
                error_kind=ERR_BINARY_NOT_FOUND,
                output=out,
            )
        return AuthStepResult(
            name=self.name, step_index=index, command=cmd,
            succeeded=True, needs_user_action=True,
            auth_url=url, auth_domain=domain, output=out,
        )

    def _cancelled_auth_step(self, index: int, cmd: str) -> AuthStepResult:
        return AuthStepResult(
            name=self.name, step_index=index, command=cmd,
            succeeded=False, needs_user_action=False,
            error="auth cancelled by user",
        )

    def auth_cancelled(self) -> bool:
        """True when the user cancelled the login after this driver was created."""
        return _auth_cancel_count(self.name) != self._auth_cancel_count

    def auth_proc_done(self) -> bool | None:
        """True if the pending auth proc exited, False if still running, None if none."""
        proc = _PENDING_AUTH_PROCS.get(self.name)
        if proc is None:
            return None
        rc = proc.poll()
        if rc is None:
            return False
        _release_auth_proc(self.name, proc)
        return True

    def auth_steps_count(self) -> int:
        return len(self.manifest.auth_steps)

    def status(self) -> StatusResult:
        m = self.manifest
        if not m.status_cmd:
            return StatusResult(name=self.name, authenticated=False, output="no status command")
        res = self._runner(m.status_cmd)
        out = res.combined_output
        if m.status_match_str:
            # statusMatch in cli.json is a regex pattern (e.g.
            # "authenticated"\s*:\s*true for dingtalk, "id"\s*:\s*" for wecom).
            # Use re.search; fall back to literal `in` if the pattern isn't a
            # valid regex.
            import re as _re
            try:
                authenticated = _re.search(m.status_match_str, out) is not None
            except _re.error:
                authenticated = m.status_match_str in out
            return StatusResult(
                name=self.name, authenticated=authenticated,
                matched={"substring": m.status_match_str}, output=out
            )
        matched: dict[str, str] = {}
        authenticated = True
        if m.status_match:
            import json as _json
            payload: dict | None = None
            try:
                payload = _json.loads(out)
            except Exception:  # noqa: BLE001
                # CLI status output may have extra log lines/warnings mixed in
                # (stderr merged via combined_output). Try to extract the JSON
                # object substring (first { to last }) before giving up.
                start = out.find("{")
                end = out.rfind("}")
                if start >= 0 and end > start:
                    try:
                        payload = _json.loads(out[start:end + 1])
                    except Exception:  # noqa: BLE001
                        payload = None
                if payload is None:
                    logger.debug("[cli_driver] %s status JSON parse failed: %r", self.name, out[:200])
                    payload = {}
            if isinstance(payload, dict):
                for key, expected in m.status_match.items():
                    actual = payload.get(key)
                    matched[str(key)] = str(actual) if actual is not None else ""
                    # cli.json's statusMatchJson is a JSON object with string
                    # values (e.g. {"authenticated": "true"}), but the CLI's
                    # status JSON often has native booleans (authenticated:
                    # true). Normalize: compare lowercased string forms, and
                    # treat True/False as "true"/"false".

                    def _norm(v: Any) -> str:
                        if isinstance(v, bool):
                            return "true" if v else "false"
                        return str(v).strip().lower()
                    if _norm(actual) != _norm(expected):
                        authenticated = False
            else:
                authenticated = False
        else:
            authenticated = res.succeeded
        return StatusResult(name=self.name, authenticated=authenticated, matched=matched, output=out)

    def unauth(self) -> CommandResult:
        if not self.manifest.unauth_cmd:
            return CommandResult(command="", returncode=0, stdout="no unauth command")
        return self._runner(self.manifest.unauth_cmd)


__all__ = [
    "CliDriver",
    "CliManifest",
    "CommandResult",
    "CommandRunner",
    "InstallResult",
    "AuthStepResult",
    "StatusResult",
    "ERR_INSTALL_SCRIPT_DEP",
    "default_runner",
    "load_cli_manifest",
]

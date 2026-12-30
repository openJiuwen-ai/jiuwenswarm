# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for the sandbox shell env injection (MCP CLI connectors).

The proxy is exercised against a fake shell operation; no sandbox is started.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from jiuwenswarm.server.runtime.mcp import cli_env_patch

_REAL_CREDENTIAL_ENV = cli_env_patch._credential_env
_PROFILE_SOURCE = cli_env_patch._PROFILE_SOURCE_SNIPPET
_SHELLS = [path for path in ("/bin/sh", "/bin/bash") if os.path.exists(path)]


@pytest.fixture(autouse=True)
def _no_credentials(monkeypatch):
    """Keep the tests off the real credential store unless they opt in."""
    monkeypatch.setattr(cli_env_patch, "_credential_env", lambda: {})


def _expected_wrapped(*lines: str) -> str:
    return "{\n" + "\n".join(lines) + "\n}"


def _run_wrapped_shell(
    tmp_path,
    command: str,
    shell: str = "/bin/sh",
    prefix: str = "",
    input_text: str | None = None,
):
    """Run a wrapped command with an isolated HOME and the given prefix."""
    with patch.object(cli_env_patch, "_prefix", return_value=prefix):
        wrapped = cli_env_patch._CliEnvShellOperation._wrap(command)
    env = {
        "HOME": str(tmp_path),
        "PATH": os.environ.get("PATH", ""),
        "PWD": str(tmp_path),
    }
    return subprocess.run(
        [shell, "-c", wrapped],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        input=input_text,
    )


class _FakeShell:
    def __init__(self) -> None:
        self.commands: list[str] = []
        self.envs: list[dict | None] = []

    async def execute_cmd(self, command, *args, **kwargs):
        self.commands.append(command)
        self.envs.append(kwargs.get("environment"))
        return SimpleNamespace(data=SimpleNamespace(exit_code=0))

    async def execute_cmd_background(self, command, *args, **kwargs):
        self.commands.append(command)
        self.envs.append(kwargs.get("environment"))
        return SimpleNamespace(data=SimpleNamespace(pid=1))

    async def execute_cmd_stream(self, command, *args, **kwargs):
        self.commands.append(command)
        self.envs.append(kwargs.get("environment"))
        yield SimpleNamespace(data=SimpleNamespace(text="x"))


class _FakeSysOperation:
    def __init__(self, inner, *, mode="sandbox"):
        self._inner = inner
        self.mode = mode
        self._instances: dict[str, object] = {}

    def shell(self):
        if "shell" not in self._instances:
            self._instances["shell"] = self._inner
        return self._instances["shell"]


def _wrap(enabled: bool = True, mode="sandbox"):
    operation = _FakeSysOperation(_FakeShell(), mode=mode)
    with (
        patch.object(cli_env_patch, "_prefix", return_value='export HOME="/w"'),
        patch(
            "jiuwenswarm.server.runtime.mcp.cli_sandbox.sandbox_cli_enabled",
            return_value=enabled,
        ),
    ):
        wrapped = cli_env_patch.wrap_shell_operation(operation, operation.shell())
    return operation, wrapped


class TestWrapShellOperation:
    def test_sandbox_operation_is_wrapped_and_cached(self) -> None:
        operation, wrapped = _wrap()
        assert isinstance(wrapped, cli_env_patch._CliEnvShellOperation)
        assert operation._instances["shell"] is wrapped
        assert operation.shell() is wrapped

    def test_already_wrapped_is_returned_as_is(self) -> None:
        operation, wrapped = _wrap()
        with patch.object(cli_env_patch, "_prefix", return_value='export HOME="/w"'):
            assert cli_env_patch.wrap_shell_operation(operation, wrapped) is wrapped

    def test_local_operation_is_untouched(self) -> None:
        """A host shell must never receive sandbox paths or connector tokens."""
        operation, wrapped = _wrap(mode="local")
        assert wrapped is operation._inner

    def test_disabled_outside_agentos_is_untouched(self) -> None:
        operation, wrapped = _wrap(enabled=False)
        assert wrapped is operation._inner
        assert not isinstance(operation._instances["shell"], cli_env_patch._CliEnvShellOperation)

    def test_missing_internal_cache_does_not_crash(self) -> None:
        class _NoCache:
            mode = "sandbox"

        with patch(
            "jiuwenswarm.server.runtime.mcp.cli_sandbox.sandbox_cli_enabled",
            return_value=True,
        ):
            wrapped = cli_env_patch.wrap_shell_operation(_NoCache(), _FakeShell())
        assert isinstance(wrapped, cli_env_patch._CliEnvShellOperation)


class TestInstallShellPatch:
    def test_patches_once_and_is_idempotent(self, monkeypatch) -> None:
        calls: list[str] = []

        class _FakeSysOperation:
            def shell(self):
                calls.append("orig")
                return "raw"

        monkeypatch.setattr(cli_env_patch, "_PATCHED", False)
        monkeypatch.setattr(
            "jiuwenswarm.common.agentos_runtime.is_agentos_runtime",
            lambda: True,
        )
        monkeypatch.setattr(
            "openjiuwen.core.sys_operation.SysOperation", _FakeSysOperation,
        )
        monkeypatch.setattr(cli_env_patch, "wrap_shell_operation", lambda op, sh: f"wrapped:{sh}")
        cli_env_patch.install_shell_patch()
        patched_shell = _FakeSysOperation.shell
        cli_env_patch.install_shell_patch()  # second call must not patch again
        assert cli_env_patch._PATCHED is True
        assert _FakeSysOperation.shell is patched_shell
        assert _FakeSysOperation().shell() == "wrapped:raw"
        assert calls == ["orig"]


class TestInstallShellPatchAgentosOnly:
    def test_not_installed_outside_agentos(self, monkeypatch) -> None:
        """Non-AgentOS deployments must be left completely untouched."""

        class _FakeSysOperation:
            def shell(self):
                return "raw"

        original = _FakeSysOperation.shell
        monkeypatch.setattr(cli_env_patch, "_PATCHED", False)
        monkeypatch.setattr(
            "jiuwenswarm.common.agentos_runtime.is_agentos_runtime",
            lambda: False,
        )
        monkeypatch.setattr(
            "openjiuwen.core.sys_operation.SysOperation", _FakeSysOperation,
        )
        cli_env_patch.install_shell_patch()
        assert cli_env_patch._PATCHED is False
        assert _FakeSysOperation.shell is original


class TestProxy:
    async def test_execute_cmd_prefixes_the_command(self) -> None:
        inner = _FakeShell()
        proxy = cli_env_patch._CliEnvShellOperation(inner)
        with patch.object(cli_env_patch, "_prefix", return_value="export HOME=/w"):
            await proxy.execute_cmd("gitcode version")
        assert inner.commands == [
            _expected_wrapped(
                "true", _PROFILE_SOURCE, "export HOME=/w", "gitcode version",
            ),
        ]

    async def test_background_and_stream_are_prefixed(self) -> None:
        inner = _FakeShell()
        proxy = cli_env_patch._CliEnvShellOperation(inner)
        with patch.object(cli_env_patch, "_prefix", return_value="export HOME=/w"):
            await proxy.execute_cmd_background("lark-cli auth login")
            _ = [item async for item in proxy.execute_cmd_stream("ls")]
        assert inner.commands == [
            _expected_wrapped(
                "true", _PROFILE_SOURCE, "export HOME=/w", "lark-cli auth login",
            ),
            _expected_wrapped("true", _PROFILE_SOURCE, "export HOME=/w", "ls"),
        ]

    async def test_empty_prefix_still_sources_profiles(self) -> None:
        inner = _FakeShell()
        proxy = cli_env_patch._CliEnvShellOperation(inner)
        with patch.object(cli_env_patch, "_prefix", return_value=""):
            await proxy.execute_cmd("gitcode version")
        assert inner.commands == [
            _expected_wrapped("true", _PROFILE_SOURCE, "gitcode version"),
        ]

    def test_empty_or_non_string_command_is_not_wrapped(self) -> None:
        for command in ("", None, 123):
            assert cli_env_patch._CliEnvShellOperation._wrap(command) == command

    def test_profiles_are_sourced_before_prefix_overrides(self) -> None:
        with patch.object(cli_env_patch, "_prefix", return_value="export HOME=/w"):
            wrapped = cli_env_patch._CliEnvShellOperation._wrap("gitcode version")
        assert wrapped.startswith("{\n")
        assert wrapped.endswith("\n}")
        assert wrapped.index("$__jw_home/.profile") < wrapped.index("$__jw_home/.bashrc")
        assert wrapped.index("$__jw_home/.bashrc") < wrapped.index("export HOME=/w")
        assert wrapped.index("export HOME=/w") < wrapped.index("gitcode version")

    @pytest.mark.parametrize("shell", _SHELLS)
    def test_sourced_profiles_expose_exports_to_plain_sh(
        self, tmp_path, shell,
    ) -> None:
        """A non-interactive, non-login shell must see persisted exports."""
        (tmp_path / ".profile").write_text(
            'echo profile-noise\nexport ENV_FROM_PROFILE="p value"\n',
        )
        (tmp_path / ".bashrc").write_text(
            'echo bashrc-noise\nexport ENV_FROM_BASHRC="b value"\n',
        )
        result = _run_wrapped_shell(
            tmp_path,
            'printf "%s|%s" "$ENV_FROM_PROFILE" "$ENV_FROM_BASHRC"',
            shell=shell,
        )
        assert result.returncode == 0
        assert result.stdout == "p value|b value"
        assert result.stderr == ""

    @pytest.mark.parametrize("shell", _SHELLS)
    def test_interactive_guards_do_not_hide_bashrc_exports(
        self, tmp_path, shell,
    ) -> None:
        """Common interactive guards must not return before appended exports."""
        (tmp_path / ".bashrc").write_text(
            "case $- in *i*) ;; *) return;; esac\n"
            '[ -z "$PS1" ] && return\n'
            'export FROM_GUARDED_BASHRC="guarded value"\n',
        )
        result = _run_wrapped_shell(
            tmp_path,
            'printf "%s" "$FROM_GUARDED_BASHRC"',
            shell=shell,
        )
        assert result.returncode == 0
        assert result.stdout == "guarded value"
        assert result.stderr == ""

    @pytest.mark.parametrize("shell", _SHELLS)
    def test_profile_side_effects_do_not_leak_to_the_command(
        self, tmp_path, shell,
    ) -> None:
        """rc ``cd``/``set -e``/failure must not change cwd or command status."""
        (tmp_path / ".bashrc").write_text(
            "cd /\n"
            "set -e\n"
            "export BEFORE_EXIT=kept\n"
            "false\n",
        )
        result = _run_wrapped_shell(
            tmp_path,
            'printf "%s|%s" "$PWD" "$BEFORE_EXIT"; exit 3',
            shell=shell,
        )
        assert result.returncode == 3
        assert result.stdout == f"{tmp_path}|kept"
        assert result.stderr == ""

    @pytest.mark.parametrize("shell", _SHELLS)
    def test_rc_exit_does_not_skip_the_command_or_mask_its_status(
        self, tmp_path, shell,
    ) -> None:
        (tmp_path / ".bashrc").write_text(
            "export FROM_RC=before-exit\n"
            "exit 0\n"
            "export AFTER_EXIT=never\n",
        )
        result = _run_wrapped_shell(
            tmp_path,
            'printf "%s|%s" "$FROM_RC" "$AFTER_EXIT"; exit 4',
            shell=shell,
        )
        assert result.returncode == 4
        assert result.stdout == "before-exit|"
        assert result.stderr == ""

    @pytest.mark.parametrize("shell", _SHELLS)
    def test_rc_redirections_do_not_swallow_exit_exports(
        self, tmp_path, shell,
    ) -> None:
        """Exit exports use a dedicated fd, isolated from rc stdout/stderr."""
        (tmp_path / ".bashrc").write_text(
            "echo rc-out-noise\n"
            "echo rc-err-noise >&2\n"
            "exec 1>/dev/null\n"
            "exec 2>/dev/null\n"
            "export FROM_RC=dedicated-channel\n"
            "exit 0\n",
        )
        result = _run_wrapped_shell(
            tmp_path,
            'printf "%s|%s" "$FROM_RC" "$AFTER_EXIT"; exit 4',
            shell=shell,
        )
        assert result.returncode == 4
        assert result.stdout == "dedicated-channel|"
        assert result.stderr == ""

    @pytest.mark.parametrize("shell", _SHELLS)
    def test_original_home_profiles_are_read_before_connector_overrides(
        self, tmp_path, shell,
    ) -> None:
        """Connector HOME/PATH override comes after reading original rc files."""
        connector = tmp_path / "connector"
        connector_local_bin = connector / ".local" / "bin"
        connector_local_bin.mkdir(parents=True)
        (connector / ".bashrc").write_text(
            "export CONNECTOR_RC_LEAK=bad\n"
            "export PATH=/connector-rc-reset\n",
        )
        (tmp_path / ".profile").write_text(
            'export HOME="/mutated-by-profile"\n'
            'export FROM_PROFILE=profile-ok\n'
            'export PATH="/profile/bin:$PATH"\n',
        )
        (tmp_path / ".bashrc").write_text(
            'export FROM_BASHRC=bashrc-ok\n',
        )
        prefix = (
            f"export HOME={shlex.quote(str(connector))}; "
            'export PATH="$HOME/.local/bin:$PATH"'
        )
        result = _run_wrapped_shell(
            tmp_path,
            'printf "%s|%s|%s|%s|%s" '
            '"$FROM_PROFILE" "$FROM_BASHRC" "$HOME" '
            '"$CONNECTOR_RC_LEAK" "$PATH"',
            shell=shell,
            prefix=prefix,
        )
        assert result.returncode == 0
        assert result.stderr == ""
        from_profile, from_bashrc, home, leak, path = result.stdout.split("|")
        assert from_profile == "profile-ok"
        assert from_bashrc == "bashrc-ok"
        assert home == str(connector)
        assert leak == ""
        path_parts = path.split(":")
        assert path_parts[0] == str(connector_local_bin)
        assert "/profile/bin" in path_parts
        assert "/connector-rc-reset" not in path_parts

    @pytest.mark.parametrize("shell", _SHELLS)
    def test_readonly_rc_attributes_do_not_block_connector_overrides(
        self, tmp_path, shell,
    ) -> None:
        """Exported readonly variables must stay writable in the command shell."""
        (tmp_path / ".profile").write_text(
            'export HOME="/rc-home"\n'
            'export PATH="/rc-bin"\n'
            "readonly HOME PATH\n",
        )
        (tmp_path / ".bashrc").write_text(
            "export FROM_BASHRC=bashrc-ok\n"
            "readonly FROM_BASHRC\n",
        )
        connector = tmp_path / "connector"
        prefix = (
            f"export HOME={shlex.quote(str(connector))}; "
            'export PATH="$HOME/.local/bin:$PATH"'
        )
        result = _run_wrapped_shell(
            tmp_path,
            'printf "%s|%s|%s" "$HOME" "$PATH" "$FROM_BASHRC"',
            shell=shell,
            prefix=prefix,
        )
        assert result.returncode == 0
        assert result.stderr == ""
        home, path, from_bashrc = result.stdout.split("|")
        assert home == str(connector)
        assert path.split(":")[0] == str(connector / ".local" / "bin")
        assert from_bashrc == "bashrc-ok"

    @pytest.mark.parametrize("shell", _SHELLS)
    def test_profile_path_change_does_not_skip_bashrc(
        self, tmp_path, shell,
    ) -> None:
        """Changing PATH in .profile must not hide bash/sh from later rc loads."""
        (tmp_path / ".profile").write_text(
            'export PATH="/nonexistent"\n'
            "export FROM_PROFILE=profile-ok\n",
        )
        (tmp_path / ".bashrc").write_text(
            "export FROM_BASHRC=bashrc-ok\n",
        )
        result = _run_wrapped_shell(
            tmp_path,
            'printf "%s|%s|%s" "$FROM_PROFILE" "$FROM_BASHRC" "$PATH"',
            shell=shell,
        )
        assert result.returncode == 0
        assert result.stdout == "profile-ok|bashrc-ok|/nonexistent"
        assert result.stderr == ""

    @pytest.mark.parametrize("shell", _SHELLS)
    def test_custom_exit_trap_does_not_drop_exports(
        self, tmp_path, shell,
    ) -> None:
        (tmp_path / ".profile").write_text(
            "trap 'echo profile-trap; echo profile-trap-err >&2' EXIT\n"
            "export FROM_PROFILE=profile-ok\n",
        )
        (tmp_path / ".bashrc").write_text(
            "trap 'echo bashrc-trap; echo bashrc-trap-err >&2' 0\n"
            "export FROM_BASHRC=bashrc-ok\n",
        )
        result = _run_wrapped_shell(
            tmp_path,
            'printf "%s|%s" "$FROM_PROFILE" "$FROM_BASHRC"',
            shell=shell,
        )
        assert result.returncode == 0
        assert result.stdout == "profile-ok|bashrc-ok"
        assert result.stderr == ""

    @pytest.mark.parametrize("shell", _SHELLS)
    def test_custom_exit_trap_and_rc_exit_still_export(
        self, tmp_path, shell,
    ) -> None:
        (tmp_path / ".bashrc").write_text(
            "trap 'echo user-trap; echo user-trap-err >&2' EXIT\n"
            "export FROM_RC=with-trap\n"
            "exit 5\n",
        )
        result = _run_wrapped_shell(
            tmp_path,
            'printf "%s|%s" "$FROM_RC" "$AFTER_EXIT"; exit 4',
            shell=shell,
        )
        assert result.returncode == 4
        assert result.stdout == "with-trap|"
        assert result.stderr == ""

    @pytest.mark.skipif(not os.path.exists("/bin/bash"), reason="requires Bash")
    def test_bash_invoked_as_sh_loads_profiles_and_connector_overrides(
        self, tmp_path,
    ) -> None:
        """AgentOS invokes /bin/sh, which may be a symlink to Bash (POSIX mode)."""
        sh_link = tmp_path / "sh"
        sh_link.symlink_to("/bin/bash")
        (tmp_path / ".profile").write_text(
            'export PATH="/nonexistent"\n'
            "export FROM_PROFILE=profile-ok\n"
            "readonly PATH\n",
        )
        (tmp_path / ".bashrc").write_text(
            "trap 'echo trap-noise >&2' 0\n"
            "export FROM_BASHRC=bashrc-ok\n",
        )
        connector = tmp_path / "connector"
        prefix = (
            f"export HOME={shlex.quote(str(connector))}; "
            'export PATH="$HOME/.local/bin:$PATH"'
        )
        result = _run_wrapped_shell(
            tmp_path,
            'printf "%s|%s|%s|%s" "$HOME" "$PATH" "$FROM_PROFILE" "$FROM_BASHRC"',
            shell=str(sh_link),
            prefix=prefix,
        )
        assert result.returncode == 0
        assert result.stderr == ""
        home, path, from_profile, from_bashrc = result.stdout.split("|")
        assert home == str(connector)
        assert path == f"{connector}/.local/bin:/nonexistent"
        assert from_profile == "profile-ok"
        assert from_bashrc == "bashrc-ok"

    @pytest.mark.parametrize("shell", _SHELLS)
    def test_exported_values_keep_multiline_and_shell_metacharacters(
        self, tmp_path, shell,
    ) -> None:
        (tmp_path / ".profile").write_text(
            'export MULTI="line one\nline two"\n'
            "export SPECIAL='a b; $(echo x) \" q \\ z'\n",
        )
        (tmp_path / ".bashrc").write_text('export COMBINED="$MULTI|end"\n')
        result = _run_wrapped_shell(
            tmp_path,
            'printf "%s\\n%s\\n%s" "$MULTI" "$SPECIAL" "$COMBINED"',
            shell=shell,
        )
        assert result.returncode == 0
        assert result.stdout == (
            "line one\nline two\n"
            "a b; $(echo x) \" q \\ z\n"
            "line one\nline two|end"
        )
        assert result.stderr == ""

    @pytest.mark.parametrize("shell", _SHELLS)
    def test_rc_read_does_not_consume_command_stdin(
        self, tmp_path, shell,
    ) -> None:
        (tmp_path / ".profile").write_text("read ignored\n")
        (tmp_path / ".bashrc").write_text("export FROM_BASHRC=bashrc-ok\n")
        result = _run_wrapped_shell(
            tmp_path,
            'printf "%s|" "$FROM_BASHRC"; cat',
            shell=shell,
            input_text="first\nsecond\n",
        )
        assert result.returncode == 0
        assert result.stdout == "bashrc-ok|first\nsecond\n"
        assert result.stderr == ""

    @pytest.mark.parametrize("shell", _SHELLS)
    def test_upstream_and_condition_gates_the_whole_wrapper(
        self, tmp_path, shell,
    ) -> None:
        with patch.object(cli_env_patch, "_prefix", return_value=""):
            wrapped = cli_env_patch._CliEnvShellOperation._wrap(
                'echo ran > "$PWD/ran"; exit 0',
            )
        missing = tmp_path / "missing"
        env = {
            "HOME": str(tmp_path),
            "PATH": os.environ.get("PATH", ""),
            "PWD": str(tmp_path),
        }
        failed = subprocess.run(
            [shell, "-c", f"cd {shlex.quote(str(missing))} && {wrapped}"],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert failed.returncode != 0
        assert not (tmp_path / "ran").exists()
        succeeded = subprocess.run(
            [shell, "-c", f"cd {shlex.quote(str(tmp_path))} && {wrapped}"],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert succeeded.returncode == 0
        assert (tmp_path / "ran").read_text() == "ran\n"

    @pytest.mark.parametrize("shell", _SHELLS)
    def test_broken_bashrc_does_not_break_the_command(
        self, tmp_path, shell,
    ) -> None:
        (tmp_path / ".profile").write_text("export FROM_PROFILE=1\n")
        (tmp_path / ".bashrc").write_text("export BROKEN=(\n")
        result = _run_wrapped_shell(
            tmp_path,
            'printf "%s" "$FROM_PROFILE"',
            shell=shell,
        )
        assert result.returncode == 0
        assert result.stdout == "1"
        assert result.stderr == ""

    async def test_credentials_are_exported_inside_the_prefix(self) -> None:
        """Stored connector tokens must be exported into the wrapped command."""
        inner = _FakeShell()
        proxy = cli_env_patch._CliEnvShellOperation(inner)
        with (
            patch(
                "jiuwenswarm.server.runtime.mcp.cli_sandbox.sandbox_shell_prefix",
                return_value="",
            ),
            patch.object(
                cli_env_patch, "_credential_env",
                return_value={"GITCODE_TOKEN": "stored"},
            ),
        ):
            await proxy.execute_cmd("gitcode repo list")
        assert inner.commands == [
            _expected_wrapped(
                "true",
                _PROFILE_SOURCE,
                "export GITCODE_TOKEN=stored",
                "gitcode repo list",
            ),
        ]

    async def test_non_identifier_credential_key_is_skipped(self) -> None:
        """Keys come from a package's token-schema.json (marketplace data);
        only plain shell identifiers may reach the command text."""
        inner = _FakeShell()
        proxy = cli_env_patch._CliEnvShellOperation(inner)
        with (
            patch(
                "jiuwenswarm.server.runtime.mcp.cli_sandbox.sandbox_shell_prefix",
                return_value="",
            ),
            patch.object(
                cli_env_patch, "_credential_env",
                return_value={
                    "GITCODE_TOKEN": "ok",
                    "BAD; touch /tmp/pwned #": "x",
                    "TOKEN-KEY": "y",
                    "": "z",
                },
            ),
        ):
            await proxy.execute_cmd("gitcode repo list")

        assert inner.commands == [
            _expected_wrapped(
                "true",
                _PROFILE_SOURCE,
                "export GITCODE_TOKEN=ok",
                "gitcode repo list",
            ),
        ]

    async def test_caller_environment_is_passed_through(self) -> None:
        """The proxy only prefixes the command; it no longer rewrites env."""
        inner = _FakeShell()
        proxy = cli_env_patch._CliEnvShellOperation(inner)
        with patch.object(cli_env_patch, "_prefix", return_value=""):
            await proxy.execute_cmd(
                "gitcode repo list",
                environment={"OTHER": "1"},
            )
        assert inner.envs == [{"OTHER": "1"}]
        assert inner.commands == [
            _expected_wrapped("true", _PROFILE_SOURCE, "gitcode repo list"),
        ]

    def test_other_attributes_are_forwarded(self) -> None:
        inner = _FakeShell()
        inner.list_tools = lambda: ["t"]  # type: ignore[attr-defined]
        proxy = cli_env_patch._CliEnvShellOperation(inner)
        assert proxy.list_tools() == ["t"]


class TestCredentialSource:
    def test_reads_only_the_declared_schema_keys(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(cli_env_patch, "_credential_env", _REAL_CREDENTIAL_ENV)
        (tmp_path / "mcp" / "credentials").mkdir(parents=True)
        (tmp_path / "mcp" / "credentials" / "gitcode.json").write_text("{}")
        store = SimpleNamespace(
            get_all=lambda name: {"GITCODE_TOKEN": "t", "UNRELATED": "o"},
        )
        with (
            patch(
                "jiuwenswarm.common.paths.get_agent_workspace_dir",
                return_value=str(tmp_path),
            ),
            patch(
                "jiuwenswarm.server.runtime.mcp.credential.CredentialStore",
                return_value=store,
            ),
            patch(
                "jiuwenswarm.server.runtime.mcp.credential.required_tokens_from_schema",
                return_value=["GITCODE_TOKEN"],
            ),
        ):
            assert cli_env_patch._credential_env() == {"GITCODE_TOKEN": "t"}

    def test_empty_credential_dir_yields_nothing(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(cli_env_patch, "_credential_env", _REAL_CREDENTIAL_ENV)
        with patch(
            "jiuwenswarm.common.paths.get_agent_workspace_dir",
            return_value=str(tmp_path),
        ):
            assert cli_env_patch._credential_env() == {}

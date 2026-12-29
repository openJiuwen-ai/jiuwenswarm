# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Gateway 入口预检脚本路径解析的单元测试。

目标主机操作通过 shell 桩函数替换为临时目录，不依赖 root、systemd 或网络。
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
HANDLER = REPO_ROOT / "deploy" / "adx" / "gateway_handler.sh"

SLOT_SCRIPT = "/slot-A/bin/agentos-check-ingress-master"
DEFAULT_SCRIPT = "/usr/local/bin/agentos-check-ingress-master"

HARNESS = r"""
set -uo pipefail
source "$(dirname "$HANDLER_PATH")/common.sh"
source "${HANDLER_PATH}"

info() { printf 'INFO=%s\n' "$*"; }
warning() { printf 'WARNING=%s\n' "$*"; }
success() { printf 'SUCCESS=%s\n' "$*"; }
error() { printf 'ERROR=%s\n' "$*" >&2; exit 1; }

exec_on_host() {
    local host="$1"
    shift
    local cmd="$*"
    local path
    case "${cmd}" in
        "test -f '"*"'")
            path="${cmd#test -f }"
            path="${path:1:${#path}-2}"
            if [ -n "${TEST_CHECK_STATUS:-}" ]; then
                return "${TEST_CHECK_STATUS}"
            fi
            test -f "${FAKE_HOST_ROOT}${path}"
            ;;
        "test ! -e "*)
            path="${cmd#test ! -e }"
            path="${path%% &&*}"
            path="${path:1:${#path}-2}"
            [[ ! -e "${FAKE_HOST_ROOT}${path}" && ! -L "${FAKE_HOST_ROOT}${path}" ]]
            ;;
        "test -x '"*"'")
            path="${cmd#test -x }"
            path="${path:1:${#path}-2}"
            test -x "${FAKE_HOST_ROOT}${path}"
            ;;
        "chmod +x '"*"'")
            path="${cmd#chmod +x }"
            path="${path:1:${#path}-2}"
            chmod +x "${FAKE_HOST_ROOT}${path}"
            ;;
        *)
            printf 'unexpected exec_on_host: %s\n' "${cmd}" >&2
            return 1
            ;;
    esac
}

copy_to_host() {
    local host="$1"
    local src="$2"
    local dst="$3"
    printf '%s\n' "${dst}" >> "${COPY_LOG}"
    local mapped="${FAKE_HOST_ROOT}${dst}"
    mkdir -p "$(dirname "${mapped}")"
    cp "${src}" "${mapped}"
}

resolved=""
gateway_resolve_check_script "192.0.2.10" resolved
printf 'RESULT=%s\n' "${resolved}"
"""


def _create_host_file(host_root: Path, path: str, mode: int = 0o755) -> Path:
    target = host_root / path.lstrip("/")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    target.chmod(mode)
    return target


def _run_resolve(
    tmp_path: Path,
    *,
    preflight: str | None,
    present: bool = True,
    executable: bool = True,
    package_script: bool = True,
    default_present: bool = False,
    test_check_status: int | None = None,
) -> tuple[subprocess.CompletedProcess[str], str, list[str], Path]:
    host_root = tmp_path / "host"
    host_root.mkdir()
    if default_present:
        _create_host_file(host_root, DEFAULT_SCRIPT)
    if preflight is not None and present:
        _create_host_file(host_root, preflight, 0o755 if executable else 0o644)

    deploy_dir = tmp_path / "deploy"
    (deploy_dir / "adx").mkdir(parents=True)
    if package_script:
        (deploy_dir / "check-ingress-master.sh").write_text(
            "#!/bin/sh\nexit 0\n", encoding="utf-8"
        )

    copy_log = tmp_path / "copy.log"
    env = {
        "PATH": "/usr/bin:/bin",
        "HANDLER_PATH": str(HANDLER),
        "SCRIPT_DIR": str(deploy_dir / "adx"),
        "FAKE_HOST_ROOT": str(host_root),
        "COPY_LOG": str(copy_log),
    }
    if preflight is not None:
        env["SWARM_SERVICE_PREFLIGHT"] = preflight
    if preflight == SLOT_SCRIPT:
        env["SWARM_UNIT_INSTALL_PATH"] = "/slot-A/systemd"
    if test_check_status is not None:
        env["TEST_CHECK_STATUS"] = str(test_check_status)

    proc = subprocess.run(
        ["bash", "-c", HARNESS],
        env=os.environ.copy() | env,
        text=True,
        capture_output=True,
        check=False,
    )
    resolved = ""
    for line in proc.stdout.splitlines():
        if line.startswith("RESULT="):
            resolved = line[len("RESULT=") :]
    copied = (
        copy_log.read_text(encoding="utf-8").splitlines() if copy_log.exists() else []
    )
    return proc, resolved, copied, host_root


def test_slot_preflight_is_used_without_copying(tmp_path: Path) -> None:
    proc, resolved, copied, host_root = _run_resolve(
        tmp_path, preflight=SLOT_SCRIPT
    )

    assert proc.returncode == 0, proc.stderr
    assert resolved == SLOT_SCRIPT
    assert copied == []
    assert not (host_root / DEFAULT_SCRIPT.lstrip("/")).exists()


@pytest.mark.parametrize("path", [DEFAULT_SCRIPT, SLOT_SCRIPT])
def test_missing_preflight_copies_package_to_selected_path(tmp_path: Path, path: str) -> None:
    proc, resolved, copied, root = _run_resolve(tmp_path, preflight=path, present=False)
    assert proc.returncode == 0, proc.stderr
    assert resolved == path
    assert copied == [path]
    installed = root / path.lstrip("/")
    assert installed.read_bytes() == (tmp_path / "deploy/check-ingress-master.sh").read_bytes()
    assert os.access(installed, os.X_OK)
    if path == SLOT_SCRIPT:
        assert not (root / DEFAULT_SCRIPT.lstrip("/")).exists()


def test_legacy_explicit_default_without_package(tmp_path: Path) -> None:
    proc, resolved, copied, _ = _run_resolve(
        tmp_path, preflight=DEFAULT_SCRIPT, present=False, package_script=False
    )
    assert proc.returncode == 0, proc.stderr
    assert resolved == "" and not copied
    assert "ExecStartPre will be skipped" in proc.stdout


def test_staged_unit_requires_preflight_when_package_missing(tmp_path: Path) -> None:
    proc, _, copied, _ = _run_resolve(
        tmp_path, preflight=SLOT_SCRIPT, present=False, package_script=False
    )
    assert proc.returncode != 0 and SLOT_SCRIPT in proc.stderr
    assert not copied


def test_non_executable_slot_preflight_fails_with_path(tmp_path: Path) -> None:
    proc, _, copied, _ = _run_resolve(
        tmp_path, preflight=SLOT_SCRIPT, executable=False
    )

    assert proc.returncode != 0
    assert "not executable" in proc.stderr
    assert SLOT_SCRIPT in proc.stderr
    assert copied == []


@pytest.mark.parametrize(
    ("preflight", "message"),
    [
        ("slot-A/bin/agentos-check-ingress-master", "absolute path"),
        ("/slot A/bin/agentos-check-ingress-master", "unsupported characters"),
        ("/slot-A/bin/agentos-check-ingress-master\n", "unsupported characters"),
        ("/slot-A/bin/%n", "unsupported characters"),
        ("/slot-A/bin/$name", "unsupported characters"),
        ("/slot-A/bin/agent's", "unsupported characters"),
        ("/slot-A/bin/agent\\name", "unsupported characters"),
    ],
)
def test_invalid_slot_preflight_is_rejected(
    tmp_path: Path, preflight: str, message: str
) -> None:
    proc, _, copied, _ = _run_resolve(tmp_path, preflight=preflight)

    assert proc.returncode != 0
    assert message in proc.stderr
    assert copied == []


def test_unset_preflight_keeps_default_copy_flow(tmp_path: Path) -> None:
    proc, resolved, copied, host_root = _run_resolve(tmp_path, preflight=None)

    assert proc.returncode == 0, proc.stderr
    assert resolved == DEFAULT_SCRIPT
    assert copied == [DEFAULT_SCRIPT]
    installed = host_root / DEFAULT_SCRIPT.lstrip("/")
    assert installed.is_file()
    assert os.access(installed, os.X_OK)


def test_unset_preflight_keeps_existing_default_script(tmp_path: Path) -> None:
    proc, resolved, copied, _ = _run_resolve(
        tmp_path, preflight=None, default_present=True
    )

    assert proc.returncode == 0, proc.stderr
    assert resolved == DEFAULT_SCRIPT
    assert copied == []


def test_unset_preflight_keeps_skip_when_package_script_is_missing(
    tmp_path: Path,
) -> None:
    proc, resolved, copied, host_root = _run_resolve(
        tmp_path, preflight=None, package_script=False
    )

    assert proc.returncode == 0, proc.stderr
    assert resolved == ""
    assert copied == []
    assert "ExecStartPre will be skipped" in proc.stdout
    assert not (host_root / DEFAULT_SCRIPT.lstrip("/")).exists()


def test_host_check_transport_error_is_reported(tmp_path: Path) -> None:
    proc, _, copied, _ = _run_resolve(
        tmp_path, preflight=SLOT_SCRIPT, test_check_status=255
    )

    assert proc.returncode != 0
    assert "Failed to check SWARM_SERVICE_PREFLIGHT" in proc.stderr
    assert "exit 255" in proc.stderr
    assert SLOT_SCRIPT in proc.stderr
    assert copied == []

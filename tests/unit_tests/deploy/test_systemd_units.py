"""Exercise Gateway and Web with a temporary systemd tree and fake systemctl."""

import subprocess
from pathlib import Path

import pytest

ADX = Path(__file__).resolve().parents[3] / "deploy/adx"

HARNESS = r"""
source "$1/common.sh"
source "$1/gateway_handler.sh"
source "$1/web_handler.sh"
export PATH="$2/bin:$PATH" target="$2/host" trace="$2/trace"
mkdir -p "$2/bin" "$target"
for svc in jiuwenswarm-gateway jiuwenswarm-web; do
    touch "$2/bin/$svc"
    chmod +x "$2/bin/$svc"
done
cat > "$2/bin/systemctl" <<'STUB'
#!/bin/bash
echo "$*" >> "$trace"
if [[ $1 == enable ]]; then
    mkdir -p "$target/multi-user.target.wants"
    ln -sf "../$2.service" "$target/multi-user.target.wants/$2.service"
elif [[ $1 == stop && -n ${FAIL_STOP:-} ]]; then
    exit 1
fi
STUB
chmod +x "$2/bin/systemctl"
exec_on_host() {
    local cmd="${2//\/etc\/systemd\/system/$target}"
    bash -c "$cmd"
}
copy_to_host() {
    local dest="${3//\/etc\/systemd\/system/$target}"
    [[ "$dest" == "$target/"* || "$dest" == "$SWARM_UNIT_INSTALL_PATH/"* ]] || return 1
    cp "$2" "$dest"
}
service=jiuwenswarm-$3
unit=$service.service
SWARM_UNIT_INSTALL_PATH=$2/systemd
SWARM_SERVICE_PREFLIGHT=$2/bin/check
"""


def run(tmp_path: Path, script: str, role: str = "gateway") -> None:
    subprocess.run(["bash", "-ec", HARNESS + script, "test", str(ADX), str(tmp_path), role], check=True)


@pytest.mark.parametrize("role", ["gateway", "web"])
def test_slot_lifecycle(tmp_path: Path, role: str) -> None:
    run(tmp_path, r"""
swarm_stage_systemd_units
[[ ! -e "$trace" && ! -e "$target/$unit" ]]
mkdir -p "$SWARM_UNIT_INSTALL_PATH/$unit.d"
echo extra > "$SWARM_UNIT_INSTALL_PATH/$unit.d/zz-agentos.conf"
for value in first second; do
    swarm_install_systemd_unit local "$service" unused "$value"
    for suffix in '' .d/env.conf .d/zz-agentos.conf; do
        [[ "$(readlink "$target/$unit$suffix")" == "$SWARM_UNIT_INSTALL_PATH/$unit$suffix" ]]
    done
    [[ "$(cat "$target/$unit.d/env.conf")" == "$value" ]]
done
mkdir "$target/other.target.wants"
ln -s "$SWARM_UNIT_INSTALL_PATH/$unit" "$target/other.target.wants/$unit"
swarm_stop_systemd_unit local "$service"
swarm_stop_systemd_unit local "$service"
[[ ! -L "$target/$unit" && ! -d "$target/$unit.d" ]]
[[ ! -L "$target/multi-user.target.wants/$unit" && ! -L "$target/other.target.wants/$unit" ]]
[[ -s "$SWARM_UNIT_INSTALL_PATH/$unit.d/env.conf" ]]
""", role)
    units = tmp_path / "systemd"
    assert f"ExecStartPre={tmp_path}/bin/check" in (units / "jiuwenswarm-gateway.service").read_text()
    assert "--port ${SWARM_WEB_PORT}" in (units / "jiuwenswarm-web.service").read_text()
    assert (tmp_path / "trace").read_text().splitlines() == [
        "daemon-reload", f"enable jiuwenswarm-{role}", "daemon-reload", f"enable jiuwenswarm-{role}",
        f"stop jiuwenswarm-{role}.service", "daemon-reload",
    ]


@pytest.mark.parametrize("directory", ["", "/etc/systemd/system"])
def test_default_unit_location(tmp_path: Path, directory: str) -> None:
    run(tmp_path, f'SWARM_UNIT_INSTALL_PATH="{directory}"\n' + r"""
swarm_install_systemd_unit local "$service" base runtime
[[ -f "$target/$unit" && ! -L "$target/$unit" ]]
[[ "$(cat "$target/$unit.d/env.conf")" == runtime ]]
""")


def test_conflicts_and_stop_failure_preserve_links(tmp_path: Path) -> None:
    run(tmp_path, r"""
swarm_stage_systemd_units
mkdir "$target/$unit.d"
echo admin > "$target/$unit.d/env.conf"
if swarm_install_systemd_unit local "$service" unused runtime; then exit 1; fi
[[ ! -e "$trace" && ! -L "$target/$unit" ]]
mv "$target/$unit.d/env.conf" "$target/$unit.d/local.conf"
swarm_install_systemd_unit local "$service" unused runtime
if FAIL_STOP=1 swarm_stop_systemd_unit local "$service"; then exit 1; fi
[[ -L "$target/$unit" && -L "$target/multi-user.target.wants/$unit" ]]
swarm_stop_systemd_unit local "$service"
[[ -f "$target/$unit.d/local.conf" && ! -L "$target/$unit.d/env.conf" ]]
""")


def test_other_slot_cannot_replace_or_stop_service(tmp_path: Path) -> None:
    run(tmp_path, r"""
swarm_stage_systemd_units
swarm_install_systemd_unit local "$service" unused first
SWARM_UNIT_INSTALL_PATH=$2/other
swarm_stage_systemd_units
if swarm_install_systemd_unit local "$service" unused second; then exit 1; fi
swarm_stop_systemd_unit local "$service"
[[ "$(cat "$target/$unit.d/env.conf")" == first && -L "$target/multi-user.target.wants/$unit" ]]
""")
    assert "stop " not in (tmp_path / "trace").read_text()


@pytest.mark.parametrize("path", ["relative", "/slot/../etc", "/slot with spaces"])
def test_invalid_path(tmp_path: Path, path: str) -> None:
    run(tmp_path, f'SWARM_UNIT_INSTALL_PATH="{path}"\n' + r"""
if swarm_install_systemd_unit local "$service" base runtime; then exit 1; fi
[[ ! -e "$trace" ]]
""")


@pytest.mark.parametrize("slot", [False, True])
def test_web_repeated_up_skips_running_service(tmp_path: Path, slot: bool) -> None:
    setup = "" if slot else "unset SWARM_UNIT_INSTALL_PATH\n"
    run(tmp_path, setup + r"""
JIUWENSWARM_INSTANCE_NAME=0
DEPLOY_VARS=("")
web_resolve_host() { echo localhost; }
web_has_systemd() { return 0; }
gateway_check_jiuwenswarm_home() { return 0; }
exec_on_host() {
    [[ "$2" == "systemctl is-active --quiet jiuwenswarm-web" && -f "$target/active" ]]
}
web_start_systemd() {
    echo start >> "$trace"
    touch "$target/active"
}
web_deploy_process
web_deploy_process
rm "$target/active"
web_deploy_process
""", "web")
    assert (tmp_path / "trace").read_text().splitlines() == ["start", "start"]

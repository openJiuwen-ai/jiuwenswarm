# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise the packaged launcher with deterministic display probes."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "scripts/linux/workswarm-launcher.sh"
pytestmark = pytest.mark.skipif(os.name != "posix", reason="Linux shell launcher")


def test_minimum_matches_electron() -> None:
    main = (ROOT / "jiuwenswarm/channels/desktop/electron/main.cjs").read_text()
    window = main.split("async function createMainWindow()", 1)[1]
    for dimension in ("width", "height"):
        js_value = re.search(rf"min{dimension.title()}: (\d+)", window).group(1)
        assert f"min_{dimension}={js_value}\n" in LAUNCHER.read_text()


def run_launcher(
    tmp_path: Path, geometry: str, env: dict[str, str], args: list[str],
) -> subprocess.CompletedProcess[str]:
    for tool in ("awk", "dirname", "readlink"):
        (tmp_path / tool).symlink_to(shutil.which(tool))
    probes = {
        "systemd-detect-virt": 'echo "$VIRT"',
        "xrdb": 'echo "Xft.dpi: $DPI"',
        "gsettings": 'echo "$DEEPIN"',
        "xprop": 'case "$2" in _NET_CURRENT_DESKTOP) echo "desktop = 1";; '
                 '*) echo "workarea = 0, 0, 1920, 1080, 0, 0, $AREA";; esac',
        "xrandr": 'if [ -n "$XRANDR" ]; then printf "%b\\n" "$XRANDR"; '
                  'else echo "VGA connected 1920x1080+0+0"; echo "VM connected primary ${RANDR}+1920+0"; fi',
        "xdpyinfo": 'echo "dimensions: $DIMENSIONS pixels"',
    }
    if "RANDR" not in env and "XRANDR" not in env:
        del probes["xrandr"]
    if not geometry:
        del probes["xprop"]
        if not env:
            probes = {}
    probes["workswarm"] = 'printf "%s\\n" "$PATH" "$@"'
    for name, body in probes.items():
        tool = tmp_path / name
        tool.write_text(f"#!/bin/sh\n{body}\n")
        tool.chmod(0o755)
    launch = tmp_path / "launch"
    shutil.copyfile(LAUNCHER, launch)
    launch.chmod(0o755)
    return subprocess.run(
        [launch, *args], env={"PATH": str(tmp_path), "DISPLAY": ":0", "AREA": geometry, **env},
        capture_output=True, text=True, check=True,
    )


@pytest.mark.parametrize(("geometry", "env", "argument", "expected"), [
    ("1024, 728", {}, "", "0.93"),
    ("1366, 768", {}, "", ""),
    ("1366, 728", {}, "", "0.95"),
    ("1920, 1080", {}, "", ""),
    ("1920, 1080", {"QT_SCALE_FACTOR": "1.25"}, "", "1.25"),
    ("1920, 1080", {"GDK_SCALE": "1.15"}, "", "1.15"),
    ("1920, 1080", {"GDK_SCALE": "1.1599"}, "", "1.15"),
    # A 2x desktop clamped to 1.00 must say so, or Electron applies 2x itself.
    ("1100, 760", {"GDK_SCALE": "2"}, "", "1.00"),
    # The work area spans both monitors; only the primary one bounds the window.
    ("2048, 870", {"XRANDR": "DP-1 connected primary 1024x900+0+0\\nDP-2 connected 1024x900+1024+0"}, "", "0.93"),
    ("2048, 870", {"XRANDR": "DP-1 connected 1024x900+0+0\\nDP-2 connected 1024x900+1024+0"}, "", "0.93"),
    ("660, 456", {}, "", "0.60"),
    ("2560, 1440", {"GDK_SCALE": "2", "QT_SCALE_FACTOR": "1"}, "", "1.89"),
    ("2560, 1440", {"QT_SCALE_FACTOR": "2"}, "", "1.89"),
    ("2560, 1440", {"DPI": "192"}, "", "1.89"),
    ("2560, 1440", {"DEEPIN": "2"}, "", "1.89"),
    ("1024, 728", {"WORKSWARM_SCALE_FACTOR": "1.5"}, "--force-device-scale-factor=1.2", ""),
    ("1024, 728", {"WORKSWARM_SCALE_FACTOR": "1.25"}, "", "1.25"),
    ("1024, 728", {"WORKSWARM_SCALE_FACTOR": "off"}, "", ""),
    ("1024, 728", {"WORKSWARM_SCALE_FACTOR": "0"}, "", ""),
    ("1024, 728", {"DISPLAY": "", "WAYLAND_DISPLAY": "wayland-0"}, "", ""),
    ("500, 400", {}, "", ""),
    ("", {}, "", ""),
    ("", {"RANDR": "1024x768"}, "", "0.93"),
    ("", {"DIMENSIONS": "1000x700"}, "", "0.90"),
    ("1024, 728", {"VIRT": "vmware", "WORKSWARM_LAUNCHER_DEBUG": "1"}, "", "0.93"),
])
def test_launcher(
    tmp_path: Path, geometry: str, env: dict[str, str], argument: str, expected: str,
) -> None:
    args = [argument] if argument else []
    args.append("file with spaces")
    result = run_launcher(tmp_path, geometry, env, args)
    flags = ["--disable-gpu"] if env.get("VIRT") == "vmware" else []
    if expected:
        flags.append(f"--force-device-scale-factor={expected}")
    assert result.stdout.splitlines() == [f"{tmp_path}/resources/node-runtime/bin:{tmp_path}", *flags, *args]
    if env.get("WORKSWARM_LAUNCHER_DEBUG"):
        assert len(result.stderr.splitlines()) == 1
        assert f"added-factor={expected}" in result.stderr
    else:
        assert result.stderr == ""


@pytest.mark.parametrize(("desktop", "session", "geometry", "env", "args", "added", "ozone"), [
    ("Deepin", "wayland", "2880, 1839", {"DPI": "192"}, [], ["--ozone-platform=x11", "--force-device-scale-factor=2.00"], "deepin"),
    ("uos:dDe", "", "2880, 1839", {"WAYLAND_DISPLAY": "wayland-0", "DEEPIN": "2.0", "DPI": "96"}, [],
     ["--ozone-platform=x11", "--force-device-scale-factor=2.00"], "deepin"),
    ("Deepin", "wayland", "2880, 1839", {"WORKSWARM_OZONE_PLATFORM": "x11"}, ["--ozone-platform=wayland"], [], "argument"),
    ("Deepin", "wayland", "2560, 1440", {}, ["--ozone-platform", "wayland"], ["--force-device-scale-factor=1.89"], "argument"),
    ("Deepin", "wayland", "2880, 1839", {"WORKSWARM_OZONE_PLATFORM": "auto"}, [], [], "auto"),
    ("Deepin", "wayland", "2880, 1839", {"WORKSWARM_OZONE_PLATFORM": "wayland"}, [], ["--ozone-platform=wayland"], "override"),
    ("GNOME", "wayland", "2880, 1839", {}, [], [], "default"),
    ("GNOME", "wayland", "2880, 1839", {}, ["--ozone-platform", "x11"], ["--force-device-scale-factor=2.00"], "argument"),
    ("GNOME", "wayland", "2880, 1839", {"WORKSWARM_OZONE_PLATFORM": "x11"}, [],
     ["--ozone-platform=x11", "--force-device-scale-factor=2.00"], "override"),
    ("Deepin", "wayland", "2880, 1839", {"DISPLAY": ""}, [], [], "default"),
    ("Deepin", "wayland", "2880, 1839", {"WORKSWARM_SCALE_FACTOR": "off"}, [], ["--ozone-platform=x11"], "deepin"),
    ("Deepin", "wayland", "2880, 1839", {}, ["--force-device-scale-factor=1.5", "--ozone-platform=wayland"], [], "argument"),
])
def test_wayland_platform_and_scale(
    tmp_path: Path, desktop: str, session: str, geometry: str, env: dict[str, str],
    args: list[str], added: list[str], ozone: str,
) -> None:
    environment = {
        "XDG_CURRENT_DESKTOP": desktop, "XDG_SESSION_TYPE": session,
        "DPI": "192", "WORKSWARM_LAUNCHER_DEBUG": "1", **env,
    }
    result = run_launcher(tmp_path, geometry, environment, args)
    assert result.stdout.splitlines()[1:] == [*added, *args]
    assert f"ozone={ozone} " in result.stderr

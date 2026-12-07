# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise the Linux deb staging and maintainer-script shortcut logic."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LINUX = ROOT / "scripts/linux"
SHORTCUTS = LINUX / "desktop-shortcuts.sh"
ENTRY = "com.example.demo.desktop"
MARKER = f"X-Package-Shortcut={ENTRY}"
pytestmark = pytest.mark.skipif(os.name != "posix", reason="Linux maintainer scripts")


def shortcut_worker() -> str:
    """Return the per-user script the maintainer scripts run through runuser."""
    text = SHORTCUTS.read_text(encoding="utf-8")
    body = text.split("<<'SHORTCUT' || :\n", 1)[1]
    return body.split("\nSHORTCUT\n", 1)[0] + "\n"


def run_worker(action: str, home: Path, applications: Path) -> None:
    subprocess.run(
        ["/bin/sh", "-s", "--", action, str(home), ENTRY, str(applications)],
        input=shortcut_worker(), text=True, check=True,
    )


@pytest.fixture
def applications(tmp_path: Path) -> Path:
    directory = tmp_path / "applications"
    directory.mkdir()
    (directory / ENTRY).write_text("[Desktop Entry]\nName=Demo\n", encoding="utf-8")
    return directory


@pytest.fixture
def home(tmp_path: Path) -> Path:
    directory = tmp_path / "home"
    directory.mkdir()
    return directory


def stamp(home: Path) -> Path:
    return home / ".local/share/desktop-shortcuts" / ENTRY


def set_xdg_desktop(home: Path, value: str) -> None:
    config = home / ".config"
    config.mkdir(exist_ok=True)
    (config / "user-dirs.dirs").write_text(f'XDG_DESKTOP_DIR="{value}"\n', encoding="utf-8")


@pytest.mark.parametrize(("xdg", "existing", "expected"), [
    ("$HOME/工作台", ["工作台", "Desktop"], "工作台"),
    ("", ["Desktop", "桌面"], "Desktop"),
    ("", ["桌面"], "桌面"),
    ("$HOME/missing", ["桌面"], "桌面"),
])
def test_configure_creates_marked_shortcut_in_first_desktop(
    home: Path, applications: Path, xdg: str, existing: list[str], expected: str,
) -> None:
    if xdg:
        set_xdg_desktop(home, xdg)
    for name in existing:
        (home / name).mkdir()

    run_worker("configure", home, applications)

    shortcut = home / expected / ENTRY
    assert shortcut.read_text(encoding="utf-8") == f"[Desktop Entry]\nName=Demo\n{MARKER}\n"
    assert shortcut.stat().st_mode & 0o777 == 0o755
    assert [path for path in home.rglob(ENTRY) if path != stamp(home)] == [shortcut]
    assert stamp(home).exists()


def test_configure_accepts_absolute_xdg_desktop(tmp_path: Path, home: Path, applications: Path) -> None:
    desktop = tmp_path / "elsewhere"
    desktop.mkdir()
    set_xdg_desktop(home, str(desktop))

    run_worker("configure", home, applications)

    assert MARKER in (desktop / ENTRY).read_text(encoding="utf-8")


def test_upgrade_does_not_recreate_a_deleted_shortcut(home: Path, applications: Path) -> None:
    (home / "Desktop").mkdir()
    run_worker("configure", home, applications)
    (home / "Desktop" / ENTRY).unlink()

    run_worker("configure", home, applications)

    assert not (home / "Desktop" / ENTRY).exists()


def test_configure_without_desktop_leaves_no_stamp(home: Path, applications: Path) -> None:
    run_worker("configure", home, applications)
    assert not stamp(home).exists()

    (home / "Desktop").mkdir()
    run_worker("configure", home, applications)

    assert (home / "Desktop" / ENTRY).exists()


def test_configure_keeps_users_own_file_and_link(tmp_path: Path, home: Path, applications: Path) -> None:
    (home / "Desktop").mkdir()
    own = home / "Desktop" / ENTRY
    own.write_text("mine\n", encoding="utf-8")
    run_worker("configure", home, applications)
    assert own.read_text(encoding="utf-8") == "mine\n"

    own.unlink()
    stamp(home).unlink()
    elsewhere = tmp_path / "target"
    own.symlink_to(elsewhere)
    run_worker("configure", home, applications)

    assert own.is_symlink()
    assert not elsewhere.exists()


def test_remove_deletes_only_marked_shortcuts(tmp_path: Path, home: Path, applications: Path) -> None:
    for name in ("Desktop", "桌面"):
        (home / name).mkdir()
    run_worker("configure", home, applications)
    (home / "桌面" / ENTRY).write_text("mine\n", encoding="utf-8")

    run_worker("remove", home, applications)

    assert not (home / "Desktop" / ENTRY).exists()
    assert (home / "桌面" / ENTRY).read_text(encoding="utf-8") == "mine\n"
    assert not stamp(home).exists()


def test_remove_does_not_follow_a_link_to_a_marked_file(tmp_path: Path, home: Path, applications: Path) -> None:
    (home / "Desktop").mkdir()
    marked = tmp_path / "marked"
    marked.write_text(f"{MARKER}\n", encoding="utf-8")
    (home / "Desktop" / ENTRY).symlink_to(marked)

    run_worker("purge", home, applications)

    assert (home / "Desktop" / ENTRY).is_symlink()
    assert marked.exists()


def test_remove_finds_shortcut_after_desktop_directory_moved(home: Path, applications: Path) -> None:
    (home / "Desktop").mkdir()
    run_worker("configure", home, applications)
    (home / "新桌面").mkdir()
    set_xdg_desktop(home, "$HOME/新桌面")

    run_worker("remove", home, applications)

    assert not (home / "Desktop" / ENTRY).exists()


def test_remove_clears_stamp_without_any_desktop(home: Path, applications: Path) -> None:
    (home / "Desktop").mkdir()
    run_worker("configure", home, applications)
    shutil.rmtree(home / "Desktop")

    run_worker("remove", home, applications)

    assert not stamp(home).exists()


def test_maintainer_loop_runs_worker_for_desktop_users_only(tmp_path: Path) -> None:
    calls = tmp_path / "calls"
    stubs = {
        "getent": "\n".join([
            "echo 'root:x:0:0:root:/root:/bin/bash'",
            "echo 'daemon:x:1:1::/usr/sbin:/usr/sbin/nologin'",
            "echo 'service:x:1500:1500::/var/lib/service:/bin/sh'",
            "echo 'nobody:x:65534:65534::/home/nobody:/usr/sbin/nologin'",
            "echo 'system:x:999:999::/home/system:/bin/sh'",
            "echo 'broken:x:1000:1000::/home/broken:/bin/bash'",
            "echo 'alice:x:1001:1001::/home/alice:/bin/bash'",
        ]),
        # Record the call, consume the worker on stdin, and fail for one user.
        "runuser": f'printf "%s\\n" "$*" >> "{calls}"; cat > /dev/null; [ "$2" != broken ]',
    }
    for name, body in stubs.items():
        stub = tmp_path / name
        stub.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        stub.chmod(0o755)
    script = f'entry="{ENTRY}"\n' + SHORTCUTS.read_text(encoding="utf-8")

    result = subprocess.run(
        ["/bin/sh", "-c", script, "postinst", "configure"],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"}, capture_output=True, text=True,
    )

    assert result.returncode == 0, result.stderr
    assert calls.read_text(encoding="utf-8").splitlines() == [
        f"-u broken -- /bin/sh -s -- configure /home/broken {ENTRY} /usr/share/applications",
        f"-u alice -- /bin/sh -s -- configure /home/alice {ENTRY} /usr/share/applications",
    ]


@pytest.fixture
def staged(tmp_path: Path) -> Path:
    stage = tmp_path / "stage"
    for directory in ("opt/Demo", "usr/bin", "usr/share/applications", "DEBIAN"):
        (stage / directory).mkdir(parents=True)
    (stage / "opt/Demo/chrome-sandbox").write_bytes(b"")
    subprocess.run(
        ["bash", str(LINUX / "stage-desktop.sh"), str(stage), "Demo", "demo", "com.example.demo", "demo-pkg"],
        check=True,
    )
    return stage


def test_stage_points_launcher_at_package_executable(staged: Path) -> None:
    launch = staged / "opt/Demo/launch"
    text = launch.read_text(encoding="utf-8")
    assert 'exec "$app_dir/demo" "$@"' in text
    assert '"$app_dir/workswarm"' not in text
    assert launch.stat().st_mode & 0o777 == 0o755
    assert os.readlink(staged / "usr/bin/demo") == "../../opt/Demo/launch"
    assert (staged / "usr/bin/demo").resolve() == launch.resolve()


def test_stage_writes_menu_entry(staged: Path) -> None:
    entry = (staged / "usr/share/applications" / ENTRY).read_text(encoding="utf-8")
    assert "Name=Demo\n" in entry
    assert "Exec=/usr/bin/demo\n" in entry
    assert "Icon=demo-pkg\n" in entry


def test_stage_writes_valid_maintainer_scripts(staged: Path) -> None:
    postinst = staged / "DEBIAN/postinst"
    postrm = staged / "DEBIAN/postrm"
    for script in (postinst, postrm):
        assert script.stat().st_mode & 0o777 == 0o755
        subprocess.run(["/bin/sh", "-n", str(script)], check=True)
        text = script.read_text(encoding="utf-8")
        assert f'entry="{ENTRY}"\n' in text
        assert text.endswith(SHORTCUTS.read_text(encoding="utf-8"))
    assert 'chown root:root "/opt/Demo/chrome-sandbox" && chmod 4755 "/opt/Demo/chrome-sandbox" || exit 1' in (
        postinst.read_text(encoding="utf-8")
    )
    assert "case \"$1\" in remove|purge) ;; *) exit 0 ;; esac" in postrm.read_text(encoding="utf-8")

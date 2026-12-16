# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import importlib.util
import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import jiuwenswarm.runtime_work_dirs as runtime_work_dirs
from jiuwenswarm.runtime_work_dirs import RUNTIME_DIR_VARS, ensure_runtime_work_dirs

_KEYS = [key for key, _ in RUNTIME_DIR_VARS]


def test_posix_leaves_environment_untouched(tmp_path: Path) -> None:
    env: dict[str, str] = {}
    assert ensure_runtime_work_dirs(env, is_windows=False, candidate_roots=[tmp_path]) == {}
    assert env == {}
    assert not any(tmp_path.iterdir())


def test_windows_unset_vars_point_to_first_writable_root(tmp_path: Path) -> None:
    env: dict[str, str] = {}
    root = tmp_path / "rt"
    applied = ensure_runtime_work_dirs(env, is_windows=True, candidate_roots=[root])
    assert applied == {"DEPLOY_DIR": str(root / "deploys"), "DIST_DIR": str(root / "dist")}
    assert env == applied
    for value in applied.values():
        assert Path(value).is_absolute()
        assert Path(value).is_dir()


def test_explicit_values_are_kept(tmp_path: Path, monkeypatch) -> None:
    # 探测桩恒真：聚焦「探测通过 ⇒ 显式值原样保留」。显式值用 Windows 语义的伪盘符
    # 路径而非 str(tmp_path/...)——POSIX 的 /tmp/... 在 PureWindowsPath 下无盘符，
    # 会被判成盘根绑定值（Linux CI 上不能作为「绝对路径保留」用例的输入）。
    monkeypatch.setattr(runtime_work_dirs, "_is_writable_dir", lambda path: True)
    env = {"DEPLOY_DIR": "C:\\custom\\deploys", "DIST_DIR": "  "}
    applied = ensure_runtime_work_dirs(env, is_windows=True, candidate_roots=[tmp_path])
    assert applied == {"DIST_DIR": str(tmp_path / "dist")}
    assert env["DEPLOY_DIR"] == "C:\\custom\\deploys"
    assert not (tmp_path / "deploys").exists()


def test_unwritable_explicit_value_falls_back(tmp_path: Path, monkeypatch, caplog) -> None:
    # 显式值探测失败（mkdir 通过但写探测文件被拒，BUG20261212437992 本体场景）
    # → 回退候选根并 WARNING 带原值。探测桩仅放行候选根下的路径，
    # 链路覆盖「探测失败 ⇒ 回退 ⇒ 告警含原值」。
    good = tmp_path / "good"
    monkeypatch.setattr(
        runtime_work_dirs,
        "_is_writable_dir",
        lambda path: path.parent == good,
    )
    deploy = "C:\\custom\\deploys"
    env = {"DEPLOY_DIR": deploy}
    with caplog.at_level(logging.WARNING, logger="jiuwenswarm.early"):
        applied = ensure_runtime_work_dirs(env, is_windows=True, candidate_roots=[good])
    assert applied == {"DEPLOY_DIR": str(good / "deploys"), "DIST_DIR": str(good / "dist")}
    assert env["DEPLOY_DIR"] == str(good / "deploys")
    assert env["DIST_DIR"] == str(good / "dist")
    assert "无写权限" in caplog.text
    assert deploy in caplog.text


def test_probe_rejects_dir_that_only_mkdir_ok(tmp_path: Path, monkeypatch) -> None:
    # 探测本体单测：mkdir 可成功但写探测文件被拒（Windows ACL「可建目录拒写文件」
    # 的等价模拟）⇒ 判不可写，且探测文件无残留。若有人把探测退化为纯 mkdir 校验，
    # 此用例必红。
    target = tmp_path / "deploys"
    real_write_text = Path.write_text

    def denied_probe_write(self, *args, **kwargs):
        if self.parent == target:
            raise PermissionError(13, "Permission denied")
        return real_write_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", denied_probe_write)
    assert runtime_work_dirs._is_writable_dir(target) is False
    assert target.is_dir()
    assert not list(target.glob(".jiuwenswarm-write-probe*"))


@pytest.mark.parametrize("value", ["/tmp/deploys", "\\tmp\\deploys", "C:tmp\\deploys"])
def test_drive_root_bound_values_are_replaced(tmp_path: Path, value: str, monkeypatch, caplog) -> None:
    # 盘根绑定值（无盘符但有根/带盘符但非绝对）在 Windows 上会被解析到安装盘根
    # 目录，必须替换；DIST_DIR 用伪盘符显式值 + 探测桩恒真保持保留语义。
    monkeypatch.setattr(runtime_work_dirs, "_is_writable_dir", lambda path: True)
    env = {"DEPLOY_DIR": value, "DIST_DIR": "C:\\dist"}
    with caplog.at_level(logging.WARNING, logger="jiuwenswarm.early"):
        applied = ensure_runtime_work_dirs(env, is_windows=True, candidate_roots=[tmp_path])
    assert applied == {"DEPLOY_DIR": str(tmp_path / "deploys")}
    assert env["DIST_DIR"] == "C:\\dist"
    assert value in caplog.text


def test_plain_relative_value_is_kept(tmp_path: Path, monkeypatch) -> None:
    # 普通相对路径不做探测、原样保留（openjiwen_runtime 会按其项目根解析创建，
    # 进程 cwd 试建目录有副作用）；DIST_DIR 伪盘符显式值经探测桩保留。
    monkeypatch.setattr(runtime_work_dirs, "_is_writable_dir", lambda path: True)
    env = {"DEPLOY_DIR": "deploys", "DIST_DIR": "C:\\dist"}
    assert ensure_runtime_work_dirs(env, is_windows=True, candidate_roots=[tmp_path]) == {}
    assert env["DEPLOY_DIR"] == "deploys"
    assert env["DIST_DIR"] == "C:\\dist"


def test_dotenv_override_is_corrected_after_load(tmp_path: Path, monkeypatch) -> None:
    from jiuwenswarm import dotenv_early, runtime_work_dirs

    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text("DEPLOY_DIR=/tmp/deploys\n", encoding="utf-8")
    root = tmp_path / "rt"
    original = runtime_work_dirs.ensure_runtime_work_dirs
    monkeypatch.setattr(
        runtime_work_dirs,
        "ensure_runtime_work_dirs",
        lambda: original(is_windows=True, candidate_roots=[root]),
    )
    monkeypatch.setattr(dotenv_early, "is_enterprise", lambda: False)
    monkeypatch.setenv("DIST_DIR", str(tmp_path / "dist"))
    monkeypatch.delenv("DEPLOY_DIR", raising=False)
    dotenv_early.load_dotenv_runtime(dotenv_file, override=True)
    assert os.environ["DEPLOY_DIR"] == str(root / "deploys")


def test_falls_back_when_first_root_is_not_creatable(tmp_path: Path) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("a file where a directory is needed", encoding="utf-8")
    good = tmp_path / "good"
    env: dict[str, str] = {}
    applied = ensure_runtime_work_dirs(env, is_windows=True, candidate_roots=[blocked, good])
    assert applied["DEPLOY_DIR"] == str(good / "deploys")
    assert applied["DIST_DIR"] == str(good / "dist")


def test_all_roots_fail_logs_guidance_and_keeps_env(tmp_path: Path, caplog) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("x", encoding="utf-8")
    env: dict[str, str] = {}
    with caplog.at_level(logging.ERROR, logger="jiuwenswarm.early"):
        assert ensure_runtime_work_dirs(env, is_windows=True, candidate_roots=[blocked]) == {}
    assert env == {}
    message = caplog.text
    assert "DEPLOY_DIR / DIST_DIR" in message
    assert str(blocked) in message


def test_default_roots_prefer_temp_then_data_dir(tmp_path: Path) -> None:
    env = {"JIUWENSWARM_DATA_DIR": str(tmp_path / "data")}
    applied = ensure_runtime_work_dirs(env, is_windows=True)
    expected_root = Path(tempfile.gettempdir()) / "openjiuwen-runtime"
    assert applied["DEPLOY_DIR"] == str(expected_root / "deploys")


def test_undeterminable_home_does_not_raise(monkeypatch) -> None:

    def _no_home(cls) -> Path:
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "home", classmethod(_no_home))
    env: dict[str, str] = {}
    applied = ensure_runtime_work_dirs(env, is_windows=True)
    expected_root = Path(tempfile.gettempdir()) / "openjiuwen-runtime"
    assert applied["DEPLOY_DIR"] == str(expected_root / "deploys")


@pytest.mark.skipif(os.name != "nt", reason="drive-root join only happens on Windows")
@pytest.mark.skipif(
    importlib.util.find_spec("openjiuwen_runtime") is None, reason="openjiuwen_runtime not installed"
)
def test_runtime_settings_no_longer_resolve_to_drive_root() -> None:
    """End to end: importing jiuwenswarm first keeps runtime Settings off ``<drive>:\\tmp``."""
    env = {k: v for k, v in os.environ.items() if k not in _KEYS}
    code = (
        "import jiuwenswarm\n"
        "from openjiuwen_runtime.foundation.config import settings\n"
        "print(settings.DEPLOY_DIR); print(settings.DIST_DIR)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120, check=True
    ).stdout.split()
    expected_root = (Path(tempfile.gettempdir()) / "openjiuwen-runtime").resolve()
    for value in out[-2:]:
        path = Path(value)
        assert path.parent == expected_root
        assert path.parent != Path(path.anchor) / "tmp"

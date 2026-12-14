# coding: utf-8
"""验证 /proc 复用判据的作用域：仅 lite + user namespace 才 bind。"""

from __future__ import annotations

from jiuwenbox.models.policy import (
    FilesystemPolicy, NamespacePolicy, ProcessPolicy, SecurityPolicy,
)
from jiuwenbox.supervisor.bwrap import BwrapConfig


def _policy(runtime: str, user: bool) -> SecurityPolicy:
    return SecurityPolicy(
        name="t", runtime=runtime,
        filesystem_policy=FilesystemPolicy(),
        process=ProcessPolicy(),
        namespace=NamespacePolicy(user=user),
    )


def test_lite_with_userns_binds_proc():
    cfg = BwrapConfig.from_policy(_policy("lite", True), [])
    assert cfg.bind_proc is True
    args = cfg.to_args()
    # 精确断言 /proc 的 bind 参数序列相邻出现：
    # 其他目录存在 --bind 不能证明 /proc 确被复用，必须核对 --bind /proc /proc。
    hits = [i for i, a in enumerate(args) if a == "--bind"
            and args[i + 1:i + 3] == ["/proc", "/proc"]]
    assert hits, "no '--bind /proc /proc' sequence in %r" % args
    assert "--proc" not in args


def test_lite_without_userns_keeps_native_proc():
    cfg = BwrapConfig.from_policy(_policy("lite", False), [])
    assert cfg.bind_proc is False
    assert "--proc" in cfg.to_args()


def test_process_runtime_never_binds_proc():
    cfg = BwrapConfig.from_policy(_policy("process", True), [])
    assert cfg.bind_proc is False
    assert "--proc" in cfg.to_args()

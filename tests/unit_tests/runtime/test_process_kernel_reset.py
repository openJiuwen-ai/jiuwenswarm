# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""进程级 ResourceKernel 的受控重置契约。

背景：worker 宿主 shutdown 会 ``await process_kernel().close()``，把进程级单例永久
置为 closed；同一进程内（xdist 的同一 worker，或一个进程里先起后停再起）之后任何
走 ``canonical_path`` / ``session_paths`` 的调用都会连环抛
``RuntimeError: Kernel is closed``。此前测试侧只能直接替换私有全局
``kernel._PROCESS_KERNEL``，既摸私有状态，也无法拒绝「还有活跃租约时替换」这种会
丢资源的调用。

重置只允许发生在关闭之后：直接丢弃一个仍打开的 kernel 会跳过 ``close_entries``，
lifetime 服务（LSP 子进程、进程池）的关闭回调永不执行，同一 project 的 key 在新
kernel 上还会并存第二份「共享进程服务」实例。

每个用例都先换上一个自己拥有的 kernel 全局，不碰整份 worker 共享的那个：同一
xdist worker 里别的用例可能早在全局 kernel 上留了活跃租约，直接 ``close()`` 会报
"Kernel still has active resource leases"，跟这里要验的重置契约无关。
"""

import pytest

from jiuwenswarm.runtime import kernel as kernel_module
from jiuwenswarm.runtime.kernel import ResourceKernel, canonical_path, process_kernel


@pytest.fixture
def owned_kernel(monkeypatch):
    """把自己新建的 kernel 装成进程级单例，用完由 monkeypatch 还原。"""
    owned = ResourceKernel()
    monkeypatch.setattr(kernel_module, "_PROCESS_KERNEL", owned)
    return owned


@pytest.mark.asyncio
async def test_reset_replaces_closed_kernel(owned_kernel):
    """宿主关闭后可以拿回一个可用的新 kernel，而不是永久 closed。"""
    await owned_kernel.close()
    assert owned_kernel.is_closed()

    fresh = kernel_module.reset_process_kernel()

    assert fresh is not owned_kernel
    assert process_kernel() is fresh
    assert not fresh.is_closed()
    assert canonical_path("/tmp")


def test_reset_refuses_while_kernel_is_still_open(owned_kernel):
    """仍打开的 kernel 不许直接丢弃：close_entries 没跑过，lifetime 服务会漏。"""
    assert not owned_kernel.is_closed()

    with pytest.raises(RuntimeError, match="before its owner closed it"):
        kernel_module.reset_process_kernel()

    assert process_kernel() is owned_kernel


@pytest.mark.asyncio
async def test_reset_refuses_while_leases_are_active(owned_kernel, monkeypatch):
    """已关闭但仍有租约引用时同样拒绝：租约持有人的资源会随旧 kernel 消失。"""
    await owned_kernel.close()
    monkeypatch.setattr(owned_kernel, "_active_references", 1)
    assert owned_kernel.has_active_leases()

    with pytest.raises(RuntimeError, match="active resource lease"):
        kernel_module.reset_process_kernel()


@pytest.mark.asyncio
async def test_owner_shutdown_leaves_kernel_closed(owned_kernel):
    """关闭是终态：宿主停止后旧 kernel 不应还能服务。"""
    await owned_kernel.close()
    assert process_kernel().is_closed()


def test_next_consumer_survives_owner_shutdown():
    """上一个用例关掉进程 kernel 后，下一个用例仍能拿路径（conftest 自愈）。"""
    assert canonical_path("/tmp")

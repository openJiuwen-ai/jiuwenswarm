# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A closed process kernel must not poison the rest of the process (#8014)."""

from __future__ import annotations

import threading

import pytest

from jiuwenswarm.runtime import kernel as kernel_module
from jiuwenswarm.runtime.kernel import KernelIdentity, ResourceKey, process_kernel


def _key(tag: str = "probe") -> ResourceKey:
    identity = KernelIdentity("owner", "data", "", "work", "definition", "capabilities", "cfg")
    return ResourceKey(identity, "test-resource", tag, "", "", "recipe")


@pytest.fixture
def restore_process_kernel():
    """Leave a live kernel behind so the shared process state is not left closed."""
    yield
    kernel = kernel_module._PROCESS_KERNEL
    if kernel.closed:
        kernel_module._PROCESS_KERNEL = kernel_module.ResourceKernel()


@pytest.mark.asyncio
async def test_a_closed_kernel_is_replaced_by_a_working_one(restore_process_kernel) -> None:
    kernel = process_kernel()
    assert kernel.recipe(_key(), lambda: 42) == 42

    await kernel.close()

    replacement = process_kernel()
    assert replacement is not kernel
    assert not replacement.closed
    assert replacement.recipe(_key("after-shutdown"), lambda: 7) == 7


@pytest.mark.asyncio
async def test_close_stays_terminal_for_the_retired_instance(restore_process_kernel) -> None:
    kernel = process_kernel()
    await kernel.close()

    with pytest.raises(RuntimeError, match="Kernel is closed"):
        kernel.recipe(_key(), lambda: 1)


@pytest.mark.asyncio
async def test_concurrent_callers_share_one_replacement(restore_process_kernel) -> None:
    await process_kernel().close()

    seen: list[int] = []
    lock = threading.Lock()

    def grab() -> None:
        kernel = process_kernel()
        with lock:
            seen.append(id(kernel))

    threads = [threading.Thread(target=grab) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(set(seen)) == 1
    assert not process_kernel().closed
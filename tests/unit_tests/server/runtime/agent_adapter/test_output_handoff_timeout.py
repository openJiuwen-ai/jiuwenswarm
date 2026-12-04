# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""OutputHandoff.wait() 有界超时：读流方异常退出未 close 时不得永久挂死。"""

import asyncio
import unittest

from jiuwenswarm.server.runtime.agent_adapter.output_handoff import OutputHandoff


class _FakeStream:
    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration

    async def close(self, *, abort_active_round: bool = True) -> None:
        pass


class OutputHandoffTimeoutTest(unittest.TestCase):
    def test_wait_returns_after_close(self):
        async def run():
            handoff = OutputHandoff(object(), _FakeStream())
            closer = asyncio.create_task(asyncio.sleep(0.01))
            closer.add_done_callback(lambda _: handoff.drained.set())
            await handoff.wait(timeout=5)

        asyncio.run(asyncio.wait_for(run(), timeout=5))

    def test_wait_times_out_and_releases_barrier(self):
        async def run():
            handoff = OutputHandoff(object(), _FakeStream())
            with self.assertRaises(asyncio.TimeoutError):
                await handoff.wait(timeout=0.05)
            # 兜底：超时后 barrier 已释放，后续 wait 不再挂死
            await asyncio.wait_for(handoff.wait(timeout=1), timeout=2)

        asyncio.run(asyncio.wait_for(run(), timeout=5))

    def test_wait_close_error_still_raises(self):
        async def run():
            stream = _FakeStream()

            async def fail_close(**kwargs):
                raise RuntimeError("boom")

            stream.close = fail_close
            handoff = OutputHandoff(object(), stream)
            with self.assertRaises(RuntimeError):
                await handoff.close(abort_active_round=False)
            with self.assertRaises(RuntimeError):
                await handoff.wait(timeout=1)

        asyncio.run(asyncio.wait_for(run(), timeout=5))


if __name__ == "__main__":
    unittest.main()

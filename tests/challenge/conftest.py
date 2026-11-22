"""挑战层测试的会话级夹具。

``run_pow`` 每次调用都要与 forkserver 握手；首次握手约 250ms，之后约 20ms。
而运行时对单次 PoW 有 1000ms 硬上限（``MAX_TIMEOUT_MS``，对应源实现
``powProcess.ts`` 的 ``min(timeout, 1000)``），这个上限把**进程启动开销也算在内**。
全量测试并行跑满 CPU 时，握手本身就可能吃掉 1 秒，导致「搜索只需几次哈希」的
金标用例偶发超时。

生产侧不会遇到这个问题：``control.serve()`` 在开始服务前就调用 ``prewarm()``。
测试里补同样一次预热，让每个用例只付约 20ms 的握手成本。
"""

from __future__ import annotations

import pytest

from src.services.challenge.pow import prewarm


@pytest.fixture(scope="session", autouse=True)
def _prewarm_the_pow_worker() -> None:
    """整个测试会话只预热一次 forkserver，避免把启动开销算进 1 秒预算。"""
    prewarm()

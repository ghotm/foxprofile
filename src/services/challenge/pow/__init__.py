"""PoW 子进程运行时（移植自 trawl 的 ``powProcess.ts`` 约束）。

对外只有 :func:`run_pow` 一个入口：调用方把纯计算函数与 payload 交进来，
进程管理、硬超时、kill 与单槽排队都由这里负责，不 import playwright。

本包在 M4 里只服务 ALTCHA/Friendly 的本地求解，接线（REST/MCP）在后续批次，
因此暂不改动上层 ``challenge`` 包的导出。
"""

from __future__ import annotations

from .runtime import (
    MAX_PAYLOAD_BYTES,
    MAX_TIMEOUT_MS,
    PowError,
    PowTimeout,
    PowTooLarge,
    run_pow,
)

__all__ = [
    "MAX_PAYLOAD_BYTES",
    "MAX_TIMEOUT_MS",
    "PowError",
    "PowTimeout",
    "PowTooLarge",
    "run_pow",
]

"""PoW 子进程运行时（移植自 trawl 的 ``powProcess.ts`` 约束）。

对外只有 :func:`run_pow` 与 :func:`prewarm` 两个入口：调用方把纯计算函数与
payload 交进来，进程管理、硬超时、kill 与单槽排队都由这里负责，不 import
playwright。

本包在 M4 里服务 ALTCHA/Friendly 的本地求解；接线（REST/MCP）在后续批次，因此
包根只导出求解器与 ``prewarm``，不导出 ``run_pow`` 本身。

**接线约束：** :func:`run_pow` / :func:`prewarm` 都是同步阻塞调用（最坏约 3 秒），
async 层必须先用 ``loop.run_in_executor`` 卸载再 ``await``；不要直接在事件循环里
调用。
"""

from __future__ import annotations

from .runtime import (
    MAX_PAYLOAD_BYTES,
    MAX_TIMEOUT_MS,
    PowError,
    PowTimeout,
    PowTooLarge,
    prewarm,
    run_pow,
)

__all__ = [
    "MAX_PAYLOAD_BYTES",
    "MAX_TIMEOUT_MS",
    "PowError",
    "PowTimeout",
    "PowTooLarge",
    "prewarm",
    "run_pow",
]

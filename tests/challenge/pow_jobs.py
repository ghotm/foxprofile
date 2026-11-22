"""PoW 运行时测试用的任务函数。

刻意放在独立模块里、且不 import pytest：子进程会按模块名导入本文件，测试模块
若被一起导入就会把 pytest 也拖进来，白耗硬超时预算。
"""

from __future__ import annotations

import hashlib
import os
import signal
import time

# 比 MAX_PAYLOAD_BYTES 多一字节；不 import 运行时，保持本模块可被廉价导入。
OVERSIZE_BYTES = 16_385


def sha256(payload: bytes) -> bytes:
    """常规任务：结果可独立复算。"""
    return hashlib.sha256(payload).digest()


def write_pid_then_sleep(path: bytes) -> bytes:
    """先把自身 pid 落盘，再长睡；父进程超时后应把它杀掉。"""
    with open(path, "wb") as fh:
        fh.write(str(os.getpid()).encode())
        fh.flush()
    time.sleep(30)
    return b"never"


def sleep_forever(payload: bytes) -> bytes:
    time.sleep(30)
    return b"never"


def oversize_result(payload: bytes) -> bytes:
    return b"x" * OVERSIZE_BYTES


def ignore_sigterm_then_sleep(path: bytes) -> bytes:
    """忽略 SIGTERM 并长睡，用来逼出 terminate 之后的 kill 兜底。"""
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    with open(path, "wb") as fh:
        fh.write(str(os.getpid()).encode())
        fh.flush()
    time.sleep(30)
    return b"never"


def explode(payload: bytes) -> bytes:
    raise ValueError("boom")


def die_without_result(payload: bytes) -> bytes:
    """不写队列直接退出，模拟子进程崩溃/被外部杀掉。"""
    os._exit(3)


def stamp(payload: bytes) -> bytes:
    """把 [开始, 结束] 单调时间追加到文件，用于证明两次调用不重叠。"""
    path, delay_ms = payload.split(b"|")
    start = time.monotonic()
    time.sleep(int(delay_ms) / 1000)
    end = time.monotonic()
    with open(path, "ab") as fh:
        fh.write(f"{start:.6f},{end:.6f}\n".encode())
        fh.flush()
    return b"ok"

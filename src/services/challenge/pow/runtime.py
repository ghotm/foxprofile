"""在一次性子进程里执行 PoW 计算，并带一个不可突破的硬超时。

为什么必须是子进程而不是线程：ALTCHA/Friendly 的本地求解是几百万次哈希的
暴力搜索，一个有问题的参数就能让它跑上几分钟。``asyncio.to_thread`` 不释放
GIL、也无法中断，会把整个 API 服务拖死；子进程可以被 ``SIGKILL``，父进程最多
只损失等待的时间。

启动方式：POSIX 上用 ``forkserver``，其余平台退回 ``spawn``。

* ``fork`` 最快，但 API 服务跑在多线程服务器里；fork 会把其他线程当时持有的
  内部锁（导入锁、日志锁、SSL 锁）复制进子进程，子进程再碰这些锁就可能永久
  死锁，Python 3.12 起也会对这种用法发警告。因此不用 ``fork``。
* 纯 ``spawn`` 每次都要在新解释器里重新导入本模块所在的整条包链
  （``src.services.challenge`` 约 250ms），在 1000ms 硬上限里占比太大。
* ``forkserver`` 用一个由 ``spawn`` 启动的单线程服务器预加载本模块，之后每次
  调用只 fork 服务器（约 20ms）。子进程既不继承父进程的线程锁，也不用重复导入，
  是这里的折中。

``spawn``/``forkserver`` 都要求 ``job`` 是能在新进程里按模块名导入的顶层函数，
因此 lambda、闭包与 ``__main__`` 里的函数会被提前拒绝，而不是等到超时。
"""

from __future__ import annotations

import multiprocessing
import pickle
import queue as queue_module
import threading
import time
from collections.abc import Callable
from typing import Any

from src.core.logging import get_logger

logger = get_logger("challenge.pow")

# 请求与响应共用同一个上限：源实现按字符计，这里按字节计，严格不宽于源实现。
MAX_PAYLOAD_BYTES = 16_384

# 硬超时上限：调用方给得再大也不能超过它（对应 ``powProcess.ts`` 的 min(timeout, 1000)）。
MAX_TIMEOUT_MS = 1_000

# 子进程回传的异常消息只保留前若干字符，避免错误信息本身撑爆队列。
_MAX_MESSAGE_CHARS = 512

# 等待结果时的轮询间隔：既能让崩溃的子进程被尽早发现，又不会忙等。
_POLL_SECONDS = 0.05

# 全局单槽：同一时刻只允许一个 PoW 子进程，其余调用在锁上排队。
_POW_SLOT = threading.Lock()

# forkserver 预热用的极小任务与它的预算：只为了让服务器进程把本模块导入好。
_PREWARM_TIMEOUT_MS = 1_000

# 预热的幂等状态：模块级标志 + 锁，多次并发调用也只有第一次真的起进程。
_PREWARM_LOCK = threading.Lock()
_PREWARMED = False


def _select_start_method() -> str:
    """POSIX 用 forkserver（安全且便宜），Windows 只能用 spawn。"""
    available = multiprocessing.get_all_start_methods()
    return "forkserver" if "forkserver" in available else "spawn"


_START_METHOD = _select_start_method()

if _START_METHOD == "forkserver":
    # 预加载本模块，让 forkserver 的子进程不必每次重新导入整条包链。
    multiprocessing.set_forkserver_preload([__name__])


class PowError(Exception):
    """PoW 运行时的统一错误类型，子进程内抛出的异常也翻译成它。"""


class PowTimeout(PowError):
    """超过硬超时，子进程已被强制终止。"""


class PowTooLarge(PowError):
    """请求或返回值超过 :data:`MAX_PAYLOAD_BYTES`。"""


def run_pow(job: Callable[[bytes], bytes], payload: bytes, timeout_ms: int) -> bytes:
    """在一次性子进程里跑 ``job(payload)``，返回其结果字节。

    参数
    ----
    job:
        模块级可 pickle 的顶层函数，签名 ``(bytes) -> bytes``。子进程会按模块名
        重新导入它，因此 lambda、闭包以及定义在 ``__main__`` 里的函数都会以
        :class:`PowError` 拒绝（行为可预期，不会静默超时）。
    payload:
        请求字节，长度不得超过 :data:`MAX_PAYLOAD_BYTES`。
    timeout_ms:
        允许的毫秒数，最终会被钳到 ``min(timeout_ms, MAX_TIMEOUT_MS)``；子进程的
        启动时间也算在内，调用方无法通过传大值突破硬上限。

    异常
    ----
    :class:`PowTooLarge`
        请求或返回值超过上限；这两种情况都不会让大块数据通过队列传输。
    :class:`PowTimeout`
        超时。子进程按 ``terminate()`` → ``join(1)`` → ``kill()`` 的顺序清理。
    :class:`PowError`
        参数非法，或 ``job`` 在子进程内抛出任何异常。

    注意
    ----
    这是**同步阻塞**调用：预算最多 1 秒，清理阶段最多再加 2 秒（两次 ``join(1)``），
    最坏会占用调用线程约 3 秒。因此 async 层（REST/MCP 动作）必须先用
    ``loop.run_in_executor`` 卸载再 ``await``，绝不能直接在事件循环里调用。
    禁用 ``asyncio.to_thread`` 去**实现**本函数（线程不可 kill），但不禁止用
    executor **调用**本函数。
    """
    if not callable(job):
        raise PowError(f"job 必须可调用，实际是 {type(job).__name__}")
    data = _as_bytes(payload, "payload")
    if len(data) > MAX_PAYLOAD_BYTES:
        raise PowTooLarge(f"pow 请求 {len(data)} 字节，超过上限 {MAX_PAYLOAD_BYTES} 字节")
    _ensure_spawnable(job)

    try:
        limit_ms = min(max(int(timeout_ms), 0), MAX_TIMEOUT_MS)
    except (TypeError, ValueError) as exc:
        raise PowError(f"timeout_ms 必须是整数毫秒：{exc}") from None
    if limit_ms <= 0:
        raise PowTimeout("pow 超时预算为 0")

    with _POW_SLOT:
        return _run_in_child(job, data, limit_ms)


def prewarm() -> None:
    """预热 forkserver：让第一次真实 PoW 不必再付导入整条包链的启动成本。

    幂等：模块级标志 + 锁，并发调用也只有第一次真的起子进程。**永不抛异常**——
    预热失败只意味着首个求解会慢一些，不能让导航因此失败；失败也不重试，避免
    每次导航都再起一次注定失败的子进程。

    这是同步阻塞调用（最坏约 1 秒 + 清理时间），和 :func:`run_pow` 一样必须由
    async 调用方用 ``loop.run_in_executor`` 卸载。
    """
    global _PREWARMED
    with _PREWARM_LOCK:
        if _PREWARMED:
            return
        # 先置位再执行：失败也不重试，且避免并发调用各起一个子进程。
        _PREWARMED = True

    try:
        run_pow(_prewarm_job, b"", _PREWARM_TIMEOUT_MS)
    except Exception as exc:  # noqa: BLE001 - 预热失败绝不允许冒泡
        logger.debug("PoW forkserver 预热失败（首个求解会慢一些）：%s", exc)


def _prewarm_job(payload: bytes) -> bytes:
    """预热用的极小任务：必须是模块级函数，子进程按模块名重新导入它。"""
    return b""


def _run_in_child(job: Callable[[bytes], bytes], payload: bytes, limit_ms: int) -> bytes:
    """已经持有全局单槽时，真正启动并等待子进程。"""
    try:
        context = multiprocessing.get_context(_START_METHOD)
        channel: Any = context.Queue(maxsize=1)
        process = context.Process(
            target=_child_main,
            args=(job, payload, channel),
            daemon=True,
        )
    except Exception as exc:  # noqa: BLE001 - 上下文/队列创建失败也要翻成统一错误
        raise PowError(f"pow 子进程环境创建失败：{exc}") from None

    started = time.monotonic()
    try:
        try:
            process.start()
        except Exception as exc:  # noqa: BLE001 - 启动失败也要翻成统一错误
            raise PowError(f"pow 子进程启动失败：{exc}") from None

        message = _receive(channel, process, started, limit_ms)
        if message is None:
            raise PowTimeout(f"pow 子进程超过 {limit_ms}ms 未返回，已强制终止")
        result = _decode(message)

        # 子进程把结果放进队列后应立即退出；给它一小段收尾时间，避免泄漏。
        process.join(1)
        return result
    finally:
        if process.is_alive():
            _stop(process)
        channel.close()
        channel.cancel_join_thread()


def _receive(channel: Any, process: Any, started: float, limit_ms: int) -> Any | None:
    """在剩余预算内取一条消息；超时（或预算已耗尽）返回 ``None``。

    不能只用一个长 ``get``：子进程若不走队列直接崩溃，队列的写端在父进程里仍然
    开着，永远等不到 EOF；所以按 ``_POLL_SECONDS`` 轮询，顺带检查退出码。
    """
    deadline = started + limit_ms / 1000.0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        try:
            return channel.get(timeout=min(remaining, _POLL_SECONDS))
        except queue_module.Empty:
            if process.exitcode is not None:
                raise PowError(f"pow 子进程异常退出（exitcode={process.exitcode}）") from None
        except (EOFError, OSError) as exc:
            # 兜底：不要泄漏 multiprocessing 的原始异常类型。
            process.join(0.1)
            raise PowError(f"pow 子进程异常退出（exitcode={process.exitcode}）：{exc}") from None


def _decode(message: Any) -> bytes:
    """把子进程消息翻成结果或 :class:`PowError`。"""
    if not isinstance(message, tuple) or not message:
        raise PowError(f"pow 子进程返回了无法识别的消息：{message!r}")

    kind = message[0]
    if kind == "ok" and len(message) == 2 and isinstance(message[1], bytes):
        return message[1]
    if kind == "too_large" and len(message) == 2:
        raise PowTooLarge(f"pow 返回 {message[1]} 字节，超过上限 {MAX_PAYLOAD_BYTES} 字节")
    if kind == "error" and len(message) == 3:
        name, text = message[1], message[2]
        raise PowError(f"pow 任务抛出 {name}: {text}")
    raise PowError(f"pow 子进程返回了无法识别的消息：{kind!r}")


def _child_main(job: Callable[[bytes], bytes], payload: bytes, channel: Any) -> None:
    """子进程入口：唯一职责是执行任务并把结果/错误塞进队列。

    这个函数必须定义在模块顶层，``spawn``/``forkserver`` 才能在子进程里按名字
    导入它。
    """
    try:
        result = job(payload)
    except BaseException as exc:  # noqa: BLE001 - 子进程里任何异常都要回传给父进程
        channel.put(("error", type(exc).__name__, str(exc)[:_MAX_MESSAGE_CHARS]))
        return

    if not isinstance(result, (bytes, bytearray, memoryview)):
        channel.put(
            (
                "error",
                "TypeError",
                f"pow 任务必须返回 bytes，实际是 {type(result).__name__}",
            )
        )
        return

    data = bytes(result)
    if len(data) > MAX_PAYLOAD_BYTES:
        # 只回传长度，绝不把超大结果塞进队列。
        channel.put(("too_large", len(data)))
        return

    channel.put(("ok", data))


def _stop(process: Any) -> None:
    """按 terminate → join(1) → kill 的顺序清理子进程。"""
    process.terminate()
    process.join(1)
    if process.is_alive():
        process.kill()
        process.join(1)


def _ensure_spawnable(job: Any) -> None:
    """提前拒绝无法在新进程里重建的任务，而不是让父进程干等到超时。"""
    if getattr(job, "__module__", None) == "__main__":
        raise PowError("job 必须在可导入的模块里定义，不能来自 __main__：子进程会重新导入该模块")
    try:
        pickle.dumps(job)
    except Exception as exc:  # noqa: BLE001 - pickle 的失败类型随对象而异
        raise PowError(f"job 必须是可 pickle 的顶层函数：{exc}") from None


def _as_bytes(value: Any, name: str) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, (bytearray, memoryview)):
        return bytes(value)
    raise PowError(f"{name} 必须是 bytes，实际是 {type(value).__name__}")

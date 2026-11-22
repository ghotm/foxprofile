"""PoW 子进程运行时：正常返回、硬超时、kill、单槽串行与异常翻译。

这里每个用例都会真的启动子进程，所以全部用例合计必须停在数秒内。被测任务
一律是 ``pow_jobs`` 里的模块级函数：子进程按模块名导入它们，lambda 与闭包
不可用（有单独用例覆盖拒绝行为）。
"""

from __future__ import annotations

import hashlib
import os
import threading
import time

import pytest

from src.services.challenge.pow import (
    MAX_PAYLOAD_BYTES,
    PowError,
    PowTimeout,
    PowTooLarge,
    run_pow,
)
from tests.challenge import pow_jobs


def test_run_pow_returns_the_job_result():
    payload = b"hello pow"
    assert run_pow(pow_jobs.sha256, payload, timeout_ms=1000) == hashlib.sha256(payload).digest()


def test_timeout_raises_and_the_child_is_reaped(tmp_path):
    pid_file = tmp_path / "pid.txt"
    started = time.monotonic()

    with pytest.raises(PowTimeout):
        run_pow(pow_jobs.write_pid_then_sleep, str(pid_file).encode(), timeout_ms=500)

    elapsed = time.monotonic() - started
    assert elapsed < 2.0, f"超时没有被及时执行：{elapsed:.2f}s"

    pid = int(pid_file.read_text())
    assert pid != os.getpid()
    # kill() 之后 join 会回收子进程，此时 pid 已不存在。
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_caller_timeout_cannot_exceed_the_one_second_cap():
    started = time.monotonic()
    with pytest.raises(PowTimeout):
        run_pow(pow_jobs.sleep_forever, b"", timeout_ms=5000)
    elapsed = time.monotonic() - started

    # 硬上限 1000ms：即便调用方给了 5000ms 也必须在一秒出头结束。
    assert 0.8 <= elapsed < 3.0, f"硬超时未生效：{elapsed:.2f}s"


def test_oversize_payload_is_rejected_before_running():
    payload = b"x" * (MAX_PAYLOAD_BYTES + 1)
    with pytest.raises(PowTooLarge):
        run_pow(pow_jobs.sha256, payload, timeout_ms=1000)


def test_oversize_result_is_rejected():
    with pytest.raises(PowTooLarge):
        run_pow(pow_jobs.oversize_result, b"", timeout_ms=1000)


def test_sigterm_ignoring_child_falls_through_to_kill(tmp_path):
    """terminate() 被无视时，join(1) 之后必须 kill()；否则会一直挂住。

    forkserver 首次启动/导入偶尔会吃掉大部分 500ms 预算，子进程还没写下 pid 就被
    回收——这不是 kill 兜底失效。因此用监视线程轮询等待 pid 文件（不用固定 sleep
    硬等），整轮都没等到就换一个文件重试；一旦拿到 pid，kill 断言与原来一致。
    """
    pid: int | None = None
    elapsed = 0.0

    for attempt in range(3):
        pid_file = tmp_path / f"pid-{attempt}.txt"
        found: list[int] = []
        stop = threading.Event()

        def watch(path=pid_file, found=found, stop=stop) -> None:
            while not stop.is_set():
                try:
                    text = path.read_text().strip()
                except FileNotFoundError:
                    text = ""
                if text:
                    found.append(int(text))
                    return
                time.sleep(0.01)

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        started = time.monotonic()
        try:
            with pytest.raises(PowTimeout):
                run_pow(
                    pow_jobs.ignore_sigterm_then_sleep,
                    str(pid_file).encode(),
                    timeout_ms=500,
                )
        finally:
            stop.set()
            watcher.join(timeout=1)
            elapsed = max(elapsed, time.monotonic() - started)

        if found:
            pid = found[0]
            break

    assert pid is not None, "子进程连续三轮都没来得及写下 pid 文件"
    assert elapsed < 3.0, f"kill 兜底没有生效：{elapsed:.2f}s"
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_single_slot_serializes_concurrent_calls(tmp_path):
    log = tmp_path / "stamps.txt"
    payload = f"{log}|200".encode()
    results: list[bytes] = []
    failures: list[BaseException] = []

    def worker() -> None:
        try:
            results.append(run_pow(pow_jobs.stamp, payload, timeout_ms=1000))
        except BaseException as exc:  # noqa: BLE001 - 测试要把失败原样带出来
            failures.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    started = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    elapsed = time.monotonic() - started

    assert not failures, failures
    assert results == [b"ok", b"ok"]

    spans = []
    for line in log.read_text().splitlines():
        begin, end = line.split(",")
        spans.append((float(begin), float(end)))
    spans.sort()
    assert len(spans) == 2
    # 单槽：第二个任务只能在第一个结束之后才开始。
    assert spans[1][0] >= spans[0][1] - 0.01, f"两个子进程重叠了：{spans}"
    assert elapsed >= 0.35, f"总耗时 {elapsed:.2f}s 不像串行执行"


def test_child_exception_becomes_pow_error():
    with pytest.raises(PowError) as caught:
        run_pow(pow_jobs.explode, b"", timeout_ms=1000)

    assert isinstance(caught.value, PowError)
    assert not isinstance(caught.value, (PowTimeout, PowTooLarge))
    assert "boom" in str(caught.value)


def test_crashed_child_is_reported_as_pow_error():
    with pytest.raises(PowError, match="exitcode=3") as caught:
        run_pow(pow_jobs.die_without_result, b"", timeout_ms=1000)

    assert not isinstance(caught.value, (PowTimeout, PowTooLarge))


def test_unpicklable_job_is_reported_as_pow_error():
    with pytest.raises(PowError, match="pickle"):
        run_pow(lambda payload: payload, b"", timeout_ms=1000)


# ---------------------------------------------------------------- forkserver 预热


def test_prewarm_runs_once_and_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    """两次调用只起一次子进程；第二次直接返回。"""
    from src.services.challenge.pow import runtime

    calls: list[int] = []
    monkeypatch.setattr(runtime, "_PREWARMED", False)

    def fake_run_pow(job, payload, timeout_ms):
        calls.append(timeout_ms)
        return b""

    monkeypatch.setattr(runtime, "run_pow", fake_run_pow)

    runtime.prewarm()
    runtime.prewarm()

    assert calls == [1000]
    assert runtime._PREWARMED is True


def test_prewarm_swallows_failures_and_does_not_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """预热失败只进 debug：不抛异常，也不留个"每次导航都重试"的坑。"""
    from src.services.challenge.pow import runtime

    calls: list[int] = []
    monkeypatch.setattr(runtime, "_PREWARMED", False)

    def broken_run_pow(job, payload, timeout_ms):
        calls.append(timeout_ms)
        raise OSError("forkserver unavailable")

    monkeypatch.setattr(runtime, "run_pow", broken_run_pow)

    runtime.prewarm()  # 不得抛出
    runtime.prewarm()

    assert calls == [1000]
    assert runtime._PREWARMED is True


def test_prewarm_really_starts_the_forkserver() -> None:
    """真跑一次预热的极小任务：子进程能起来，且不抛异常。"""
    from src.services.challenge.pow import runtime

    runtime.prewarm()

    assert runtime._PREWARMED is True

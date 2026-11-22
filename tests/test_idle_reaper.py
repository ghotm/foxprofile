import asyncio
import contextlib
import time

from src.services.browser.idle import ActivityTracker, IdleReaper


class FakeLauncher:
    def __init__(self, names=("alice",), failing=()):
        self.names = set(names)
        self.failing = set(failing)
        self.stopped = []

    def running_profile_names(self):
        return set(self.names)

    def stop_profile(self, name):
        if name in self.failing:
            raise RuntimeError("stop failed")
        self.names.discard(name)
        self.stopped.append(name)
        return True


class FakeGatekeeper:
    def __init__(self):
        self.counts = {}

    def external_count(self, name):
        return self.counts.get(name, 0)


def build(minutes=60, names=("alice",), failing=()):
    tracker = ActivityTracker()
    launcher = FakeLauncher(names, failing)
    gatekeeper = FakeGatekeeper()
    reaper = IdleReaper(tracker, launcher, gatekeeper, lambda: minutes)
    return tracker, launcher, gatekeeper, reaper


def sweep(reaper, now):
    return asyncio.run(reaper.sweep_once(now=now))


def test_releases_a_profile_after_the_timeout():
    tracker, launcher, _, reaper = build()
    tracker.touch("alice")
    start = tracker.last("alice")

    assert sweep(reaper, start + 59 * 60) == []
    assert sweep(reaper, start + 60 * 60) == ["alice"]
    assert launcher.stopped == ["alice"]
    assert tracker.last("alice") is None


def test_keeps_a_profile_that_is_not_idle_yet():
    tracker, launcher, _, reaper = build()
    tracker.touch("alice")
    start = tracker.last("alice")

    assert sweep(reaper, start + 60 * 60 - 1) == []
    assert launcher.stopped == []


def test_zero_minutes_disables_release():
    tracker, launcher, _, reaper = build(minutes=0)
    tracker.touch("alice")
    start = tracker.last("alice")

    assert sweep(reaper, start + 24 * 60 * 60) == []
    assert launcher.stopped == []


def test_an_external_ws_client_keeps_the_profile_alive_and_resets_the_clock():
    tracker, launcher, gatekeeper, reaper = build()
    tracker.touch("alice")
    start = tracker.last("alice")
    gatekeeper.counts["alice"] = 1

    assert sweep(reaper, start + 10 * 60 * 60) == []
    assert launcher.stopped == []
    assert tracker.last("alice") >= start

    # Once the client is gone the clock runs again from the last touch.
    gatekeeper.counts["alice"] = 0
    assert sweep(reaper, tracker.last("alice") + 60 * 60) == ["alice"]


def test_a_novnc_viewer_keeps_the_profile_alive():
    tracker, launcher, _, reaper = build()
    tracker.touch("alice")
    start = tracker.last("alice")
    tracker.viewer_join("alice")

    assert sweep(reaper, start + 10 * 60 * 60) == []
    assert launcher.stopped == []

    tracker.viewer_leave("alice")
    assert sweep(reaper, tracker.last("alice") + 60 * 60) == ["alice"]


def test_a_running_profile_without_a_clock_is_touched_not_stopped():
    tracker, launcher, _, reaper = build()

    assert sweep(reaper, 10_000) == []
    assert launcher.stopped == []
    assert tracker.last("alice") is not None


def test_a_failing_stop_does_not_block_the_other_profiles():
    tracker, launcher, _, reaper = build(names=("alice", "bob"), failing=("alice",))
    tracker.touch("alice")
    tracker.touch("bob")
    now = max(tracker.last("alice"), tracker.last("bob")) + 60 * 60

    released = sweep(reaper, now)

    assert sorted(released) == ["alice", "bob"]
    assert launcher.stopped == ["bob"]
    assert tracker.last("alice") is None
    assert tracker.last("bob") is None


def test_a_slow_stop_does_not_block_the_event_loop():
    class SlowLauncher(FakeLauncher):
        def stop_profile(self, name):
            time.sleep(0.2)
            return super().stop_profile(name)

    tracker = ActivityTracker()
    launcher = SlowLauncher()
    reaper = IdleReaper(tracker, launcher, FakeGatekeeper(), lambda: 60)
    tracker.touch("alice")
    now = tracker.last("alice") + 60 * 60

    async def run_sweep():
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1

        task = asyncio.create_task(ticker())
        try:
            await asyncio.sleep(0.03)
            before = ticks
            released = await reaper.sweep_once(now=now)
            after = ticks
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        return released, before, after

    released, before, after = asyncio.run(run_sweep())

    assert released == ["alice"]
    assert launcher.stopped == ["alice"]
    assert after > before


def test_start_and_stop_are_idempotent():
    _, _, _, reaper = build()
    reaper._interval = 0.01

    async def cycle():
        await reaper.start()
        await reaper.start()
        await asyncio.sleep(0.03)
        await reaper.stop()
        await reaper.stop()

    asyncio.run(cycle())

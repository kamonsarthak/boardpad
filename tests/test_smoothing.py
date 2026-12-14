from boardpad.smoothing import LATE_MS, MAX_HOLD_MS, MotionSmoother
from boardpad.wifi import LowLatencyWifi


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make():
    applied, clock = [], Clock()
    return applied, clock, MotionSmoother(lambda dx, dy: applied.append((clock.t, dx, dy)), clock)


def test_on_time_moves_are_applied_immediately():
    applied, clock, m = make()
    for i in range(10):
        clock.t = 1000 + i * 16 + (i % 3) * 5  # ordinary Wi-Fi jitter
        m.move(1, 0, i * 16.0)
    assert len(applied) == 10 and all(a[0] == 1000 + i * 16 + (i % 3) * 5 for i, a in enumerate(applied))
    assert not m.queue and m.take_stats() == (0, 0.0)


def test_late_burst_is_replayed_smoothly_and_never_held_too_long():
    applied, clock, m = make()
    m.move(1, 0, 0.0)  # on time: sets the baseline
    clock.t += 16
    m.move(1, 0, 16.0)
    # Wi-Fi stalls for ~150 ms, then 9 moves arrive at once
    clock.t = 1000 + 16 + 160
    for i in range(2, 11):
        m.move(1, 0, i * 16.0)
    assert len(applied) == 3  # the first late one goes out, the rest are spread
    arrival = clock.t
    while m.replaying:
        wait = m.pump()
        assert wait is not None and wait >= 0
        clock.t += max(wait, 1.0)
        m.pump()
    times = [a[0] - arrival for a in applied[2:]]
    assert times == sorted(times)
    assert times[-1] <= MAX_HOLD_MS + 1  # bounded extra delay
    assert times[-1] >= 30  # but spread out, not one jump
    assert sum(a[1] for a in applied) == 11  # nothing lost
    n, worst = m.take_stats()
    assert n >= 1 and worst >= LATE_MS


def test_flush_applies_everything_before_a_click():
    applied, clock, m = make()
    m.move(1, 0, 0.0)
    clock.t += 200
    m.move(2, 0, 16.0)
    m.move(3, 0, 32.0)
    assert len(applied) == 2
    m.flush()
    assert [a[1] for a in applied] == [1, 2, 3] and not m.queue


def test_moves_without_a_timestamp_are_applied_directly():
    applied, clock, m = make()
    m.move(5, -5)
    assert applied == [(1000.0, 5, -5)]


def test_wifi_helper_never_raises():
    w = LowLatencyWifi()
    w.supported = False  # e.g. macOS / Linux: a no-op
    w.set(True)
    assert not w.active
    w.set(False)

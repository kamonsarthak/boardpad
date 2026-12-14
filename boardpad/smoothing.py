"""Smooth over Wi-Fi hiccups in pointer motion.

Wi-Fi sometimes holds packets back for a moment and then delivers them all at
once. Applied as they arrive, that is a freeze followed by a jump. The phone
stamps every move with its own clock, so we can tell when moves arrive late:
on-time moves are applied immediately (no added latency), and a late burst is
replayed quickly but smoothly (3x real time) instead of in one jump. No move is
ever held back more than MAX_HOLD_MS.
"""

from __future__ import annotations

import time
from collections import deque

LATE_MS = 40.0        # later than usual by this much = a hiccup
SPEED = 3.0           # replay a late burst at 3x the speed it was made
MAX_HOLD_MS = 50.0    # upper bound on the delay smoothing may add to any move
BASELINE_CREEP = 0.002  # ms per ms: lets the baseline follow clock drift and slower routes


def _now_ms() -> float:
    return time.perf_counter() * 1000.0


class MotionSmoother:
    def __init__(self, apply, clock=_now_ms):
        self.apply = apply  # apply(dx, dy)
        self.clock = clock
        self.queue: deque = deque()  # (phone_t, dx, dy, deadline)
        self._base = None            # smallest (arrival - phone_t) seen: the on-time delay
        self._base_at = 0.0
        self._head = 0.0             # replay position, in phone time
        self._head_at = 0.0
        self.replaying = False       # catching up after a hiccup
        self.hiccups = 0
        self.worst_ms = 0.0

    def move(self, dx: float, dy: float, t=None) -> None:
        now = self.clock()
        if not isinstance(t, (int, float)) or isinstance(t, bool):
            self.flush()
            self.apply(dx, dy)
            return
        offset = now - t
        if self._base is None or offset < self._base:
            self._base = offset
        else:
            self._base = min(offset, self._base + (now - self._base_at) * BASELINE_CREEP)
        self._base_at = now
        late = offset - self._base
        if late >= LATE_MS:
            self.hiccups += 1
            self.worst_ms = max(self.worst_ms, late)
        if not self.replaying:
            if late < LATE_MS:
                self.apply(dx, dy)  # the normal case: on time, no replay going on
                return
            self.replaying = True
            self._head, self._head_at = t, now
        self.queue.append((t, dx, dy, now + MAX_HOLD_MS))
        self.pump(now)

    def pump(self, now=None):
        """Apply the moves that are due. Returns ms until the next one is due, or None."""
        if not self.replaying:
            return None
        now = self.clock() if now is None else now
        head = self._head + (now - self._head_at) * SPEED
        q = self.queue
        while q and (q[0][0] <= head or q[0][3] <= now):
            t, dx, dy, _ = q.popleft()
            head = max(head, t)
            self.apply(dx, dy)
        self._head, self._head_at = head, now
        if not q:
            if head >= now - self._base - LATE_MS:
                self.replaying = False  # caught up with real time
                return None
            return (now - self._base - LATE_MS - head) / SPEED  # keep catching up

        t, _, _, deadline = q[0]
        return max(0.0, min((t - head) / SPEED, deadline - now))

    def flush(self) -> None:
        """Apply everything queued now: a click or key must land where the pointer was sent."""
        self.replaying = False
        while self.queue:
            _, dx, dy, _ = self.queue.popleft()
            self.apply(dx, dy)

    def clear(self) -> None:
        self.replaying = False
        self.queue.clear()

    def take_stats(self):
        """(hiccups, worst lateness in ms) since the last call."""
        stats = (self.hiccups, self.worst_ms)
        self.hiccups, self.worst_ms = 0, 0.0
        return stats

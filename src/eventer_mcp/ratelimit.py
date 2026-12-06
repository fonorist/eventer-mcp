"""Count recent failures per person and say when they must wait (a sliding window).

Used for wrong invite codes: after MAX wrong codes within WINDOW, that user waits until
the oldest one is older than WINDOW. Guessing an 8-character code is hopeless anyway
(~1 in 10^12); the limit mainly stops a stuck model or script from looping.

Kept IN MEMORY on purpose (decided 2026-12-07): no table, no migration. It resets when
the process restarts (a Render redeploy or wake-up) - fine, because someone hammering
the server keeps it awake. With several server processes each would count on its own;
we run one.
"""

import math
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable


class FailureLimiter:
    def __init__(
        self,
        max_failures: int,
        window_seconds: float,
        clock: Callable[[], float] = time.monotonic,  # tests pass a fake clock
    ) -> None:
        self._max = max_failures
        self._window = window_seconds
        self._clock = clock
        self._failures: defaultdict[str, deque[float]] = defaultdict(deque)
        # Tool calls run in worker threads: two at once must not corrupt the deques.
        self._lock = threading.Lock()

    def retry_after(self, key: str) -> int:
        """Seconds `key` must still wait; 0 = go ahead."""
        with self._lock:
            recent = self._recent(key)
            if len(recent) < self._max:
                return 0
            # Wait until the oldest failure that counts drops out of the window.
            return max(1, math.ceil(recent[0] + self._window - self._clock()))

    def record_failure(self, key: str) -> None:
        with self._lock:
            self._recent(key).append(self._clock())

    def _recent(self, key: str) -> deque[float]:
        """Failures still inside the window (older ones are dropped here)."""
        failures = self._failures[key]
        cutoff = self._clock() - self._window
        while failures and failures[0] <= cutoff:
            failures.popleft()
        return failures

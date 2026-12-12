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
from dataclasses import dataclass, field


@dataclass
class Attempt:
    """One try, already counted as a failure (see FailureLimiter.attempt).

    wait > 0: refused, try again in `wait` seconds (nothing was counted).
    wait == 0: go ahead; call succeeded() if it turns out not to be a failure.
    """

    wait: int
    _forget: Callable[[], None] = field(default=lambda: None, repr=False)
    _taken_back: bool = field(default=False, repr=False)

    def succeeded(self) -> None:
        """Not a failure after all (e.g. a real invite code): stop counting it.
        Only the first call counts: tries made at the same instant look alike, so a
        second call could otherwise take back someone else's real failure."""
        if self._taken_back:
            return
        self._taken_back = True
        self._forget()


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

    def attempt(self, key: str) -> Attempt:
        """Check the limit AND count this try, in one step under the lock.

        Counted up front on purpose: checking first and counting only after the code
        turned out wrong let N tries sent at the same moment all pass the check before
        any was counted. Now the 11th of them is refused; a try that wasn't a failure
        is taken back with Attempt.succeeded().
        """
        with self._lock:
            recent = self._recent(key)
            if len(recent) >= self._max:
                # Wait until the oldest failure that counts drops out of the window.
                return Attempt(wait=max(1, math.ceil(recent[0] + self._window - self._clock())))
            at = self._clock()
            recent.append(at)
        return Attempt(wait=0, _forget=lambda: self._forget(key, at))

    def _forget(self, key: str, at: float) -> None:
        with self._lock:
            # Already gone if it left the window meanwhile; equal times are interchangeable.
            if at in self._failures[key]:
                self._failures[key].remove(at)

    def _recent(self, key: str) -> deque[float]:
        """Failures still inside the window (older ones are dropped here)."""
        failures = self._failures[key]
        cutoff = self._clock() - self._window
        while failures and failures[0] <= cutoff:
            failures.popleft()
        return failures

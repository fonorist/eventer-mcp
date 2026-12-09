"""The sliding-window failure counter (ratelimit.py), with a fake clock."""

import threading

from pytest_check import check

from eventer_mcp.ratelimit import FailureLimiter


class FakeClock:
    """Time that only moves when the test says so."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_under_the_limit_no_waiting() -> None:
    # Arrange
    limiter = FailureLimiter(3, window_seconds=60, clock=FakeClock())
    limiter.attempt("dana")
    limiter.attempt("dana")

    # Act
    third = limiter.attempt("dana")

    # Assert
    assert third.wait == 0


def test_at_the_limit_wait_until_the_oldest_failure_expires() -> None:
    # Arrange - failures at t=1000, 1010, 1020; now t=1030
    clock = FakeClock()
    limiter = FailureLimiter(3, window_seconds=60, clock=clock)
    for _ in range(3):
        limiter.attempt("dana")
        clock.now += 10

    # Act
    fourth = limiter.attempt("dana")

    # Assert - the first one leaves the window at t=1060: 30 s from now
    assert fourth.wait == 30


def test_after_the_window_the_slate_is_clean() -> None:
    # Arrange
    clock = FakeClock()
    limiter = FailureLimiter(2, window_seconds=60, clock=clock)
    limiter.attempt("dana")
    limiter.attempt("dana")
    clock.now += 60

    # Act
    again = limiter.attempt("dana")

    # Assert
    assert again.wait == 0


def test_each_person_counts_separately() -> None:
    # Arrange
    limiter = FailureLimiter(1, window_seconds=60, clock=FakeClock())
    limiter.attempt("dana")

    # Act
    dana, alex = limiter.attempt("dana"), limiter.attempt("alex")

    # Assert
    with check:
        assert dana.wait > 0
    with check:
        assert alex.wait == 0


def test_a_try_that_succeeded_is_not_counted() -> None:
    # Arrange - 2 allowed; the first try turns out fine (e.g. a real invite code)
    limiter = FailureLimiter(2, window_seconds=60, clock=FakeClock())
    limiter.attempt("dana").succeeded()
    limiter.attempt("dana")

    # Act
    third = limiter.attempt("dana")

    # Assert - only one failure counted, so the third try may go ahead
    assert third.wait == 0


def test_a_refused_try_is_not_counted_either() -> None:
    # Arrange - at the limit, then two refused tries
    clock = FakeClock()
    limiter = FailureLimiter(1, window_seconds=60, clock=clock)
    limiter.attempt("dana")
    limiter.attempt("dana")
    limiter.attempt("dana")
    clock.now += 60  # the one real failure leaves the window

    # Act
    after = limiter.attempt("dana")

    # Assert - waiting didn't extend the wait
    assert after.wait == 0


def test_tries_sent_at_the_same_moment_cannot_all_slip_under_the_limit() -> None:
    """Review of PR #6: with "check, then count later", 30 parallel wrong codes all
    passed the check before any was counted. Counting in the same step lets 10 through."""
    # Arrange - 30 threads, released together
    limiter = FailureLimiter(10, window_seconds=3600)
    start = threading.Barrier(30)
    waits: list[int] = []
    waits_lock = threading.Lock()

    def guess() -> None:
        start.wait()
        attempt = limiter.attempt("dana")
        with waits_lock:
            waits.append(attempt.wait)

    threads = [threading.Thread(target=guess) for _ in range(30)]

    # Act
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    # Assert
    assert sum(1 for wait in waits if wait == 0) == 10


def test_calling_succeeded_twice_never_takes_back_someone_elses_try() -> None:
    """Review of 6.6: tries with the same timestamp are common (Windows' clock ticks every
    ~15 ms); a second succeeded() must not remove a different, real failure."""
    # Arrange - 3 allowed, all at the same instant: one real code, then a wrong one
    limiter = FailureLimiter(3, window_seconds=60, clock=FakeClock())
    real = limiter.attempt("dana")
    limiter.attempt("dana")  # a wrong code: stays counted
    real.succeeded()
    real.succeeded()  # by mistake, again

    # Act - two more wrong codes reach the limit of 3, so the next try must wait
    limiter.attempt("dana")
    limiter.attempt("dana")
    after = limiter.attempt("dana")

    # Assert
    assert after.wait > 0

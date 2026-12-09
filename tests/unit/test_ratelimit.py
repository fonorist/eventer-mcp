"""The sliding-window failure counter (ratelimit.py), with a fake clock."""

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
    limiter.record_failure("dana")
    limiter.record_failure("dana")

    # Act
    wait = limiter.retry_after("dana")

    # Assert
    assert wait == 0


def test_at_the_limit_wait_until_the_oldest_failure_expires() -> None:
    # Arrange - failures at t=1000, 1010, 1020; now t=1030
    clock = FakeClock()
    limiter = FailureLimiter(3, window_seconds=60, clock=clock)
    for _ in range(3):
        limiter.record_failure("dana")
        clock.now += 10

    # Act
    wait = limiter.retry_after("dana")

    # Assert - the first one leaves the window at t=1060: 30 s from now
    assert wait == 30


def test_after_the_window_the_slate_is_clean() -> None:
    # Arrange
    clock = FakeClock()
    limiter = FailureLimiter(2, window_seconds=60, clock=clock)
    limiter.record_failure("dana")
    limiter.record_failure("dana")
    clock.now += 60

    # Act
    wait = limiter.retry_after("dana")

    # Assert
    assert wait == 0


def test_each_person_counts_separately() -> None:
    # Arrange
    limiter = FailureLimiter(1, window_seconds=60, clock=FakeClock())
    limiter.record_failure("dana")

    # Act
    dana, alex = limiter.retry_after("dana"), limiter.retry_after("alex")

    # Assert
    with check:
        assert dana > 0
    with check:
        assert alex == 0

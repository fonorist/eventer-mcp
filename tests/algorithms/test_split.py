import pytest
from hypothesis import given
from hypothesis import strategies as st

from eventer_mcp.algorithms.split import split_by_weights


@pytest.mark.parametrize(
    ("total", "weights", "expected"),
    [
        (1000, [1, 1, 1], [334, 333, 333]),  # 1 leftover agora -> first part
        (12000, [1, 1, 1], [4000, 4000, 4000]),  # divides evenly
        (100, [2, 1], [67, 33]),  # 66.67 / 33.33 -> larger loss gets the agora
        (5, [1, 1, 1, 1, 1, 1], [1, 1, 1, 1, 1, 0]),
        (0, [3, 2], [0, 0]),
        (999, [0, 1], [0, 999]),  # a zero weight gets nothing
    ],
)
def test_known_splits(total: int, weights: list[int], expected: list[int]) -> None:
    # Act
    shares = split_by_weights(total, weights)

    # Assert
    assert shares == expected


@pytest.mark.parametrize(("total", "weights"), [(-1, [1]), (10, []), (10, [0, 0]), (10, [1, -1])])
def test_bad_input_is_refused(total: int, weights: list[int]) -> None:
    # Act + Assert
    with pytest.raises(ValueError):
        split_by_weights(total, weights)


@given(
    total=st.integers(min_value=0, max_value=10**9),
    weights=st.lists(st.integers(min_value=0, max_value=50), min_size=1, max_size=12).filter(
        lambda ws: sum(ws) > 0
    ),
)
def test_always_exact_and_within_one_agora_of_fair(total: int, weights: list[int]) -> None:
    # Act
    shares = split_by_weights(total, weights)

    # Assert - adds up exactly; each share within 1 of its exact proportion
    exact = [total * w / sum(weights) for w in weights]
    fair = all(abs(s - e) < 1 for s, e in zip(shares, exact, strict=True))
    assert (sum(shares), fair) == (total, True)

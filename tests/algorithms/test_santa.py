"""Secret Santa algorithms: one circle, exclusions respected, minimal repairs."""

import random
from itertools import permutations

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from eventer_mcp.algorithms.santa import (
    GUESS_CHECK_MAX,
    NoValidAssignment,
    draw_circle,
    easy_to_guess,
)

PEOPLE = ["anna", "ben", "chen", "dana", "eli", "fay"]


def is_one_circle(pairs: dict[str, str], people: list[str]) -> bool:
    """Following giver -> receiver from anyone visits everyone exactly once and returns."""
    if set(pairs) != set(people) or set(pairs.values()) != set(people):
        return False
    start, seen, current = people[0], [], people[0]
    for _ in people:
        seen.append(current)
        current = pairs[current]
    return current == start and len(set(seen)) == len(people)


def respects(pairs: dict[str, str], exclusions: set[frozenset[str]]) -> bool:
    return all(g != r and frozenset({g, r}) not in exclusions for g, r in pairs.items())


# --- draw_circle ------------------------------------------------------------------


def test_draw_makes_one_circle_without_excluded_pairs() -> None:
    # Arrange
    exclusions = {frozenset({"anna", "ben"}), frozenset({"chen", "dana"})}

    # Act
    pairs = draw_circle(PEOPLE, exclusions, random.Random(1))

    # Assert
    assert (is_one_circle(pairs, PEOPLE), respects(pairs, exclusions)) == (True, True)


def test_same_seed_gives_the_same_draw() -> None:
    # Act
    first = draw_circle(PEOPLE, set(), random.Random(42))
    second = draw_circle(PEOPLE, set(), random.Random(42))

    # Assert
    assert first == second


def test_two_people_simply_swap() -> None:
    # Act - the only possible circle with two people
    pairs = draw_circle(["anna", "ben"], set(), random.Random(0))

    # Assert
    assert pairs == {"anna": "ben", "ben": "anna"}


@pytest.mark.parametrize(
    ("people", "exclusions"),
    [
        ([], set()),
        (["anna"], set()),
        (["anna", "ben"], {frozenset({"anna", "ben"})}),
        # chen may only give to / receive from anna -> needs 2 allowed neighbours
        (["anna", "ben", "chen"], {frozenset({"ben", "chen"})}),
    ],
    ids=["nobody", "alone", "couple_only", "too_few_neighbours"],
)
def test_impossible_draws_are_refused_clearly(
    people: list[str], exclusions: set[frozenset[str]]
) -> None:
    # Act + Assert
    with pytest.raises(NoValidAssignment):
        draw_circle(people, exclusions, random.Random(0))


def test_impossible_large_draw_does_not_hang() -> None:
    # Arrange - 12 people; "zed" is excluded with everyone but one person
    people = [f"p{i}" for i in range(11)] + ["zed"]
    exclusions = {frozenset({"zed", p}) for p in people[1:11]}

    # Act + Assert - refused quickly (zed has only one allowed neighbour)
    with pytest.raises(NoValidAssignment):
        draw_circle(people, exclusions, random.Random(0))


def test_duplicate_participants_are_refused() -> None:
    # Act + Assert
    with pytest.raises(ValueError):
        draw_circle(["anna", "anna", "ben"], set(), random.Random(0))


@given(
    n=st.integers(min_value=2, max_value=9),
    excluded=st.sets(st.tuples(st.integers(0, 8), st.integers(0, 8)), max_size=6),
    seed=st.integers(0, 10_000),
)
def test_any_successful_draw_is_a_valid_circle(
    n: int, excluded: set[tuple[int, int]], seed: int
) -> None:
    # Arrange
    people = [f"p{i}" for i in range(n)]
    exclusions = {frozenset({f"p{a}", f"p{b}"}) for a, b in excluded if a != b and a < n and b < n}

    # Act
    try:
        pairs = draw_circle(people, exclusions, random.Random(seed))
    except NoValidAssignment:
        assume(False)  # impossible input: covered by the tests above
        return

    # Assert
    assert (is_one_circle(pairs, people), respects(pairs, exclusions)) == (True, True)


# --- hard inputs ------------------------------------------------------------------


def test_no_circle_even_though_everyone_has_two_options() -> None:
    # Arrange - a "bowtie": two triangles joined only at x. Everyone has 2+ allowed
    # neighbours, but every circle would have to pass through x twice.
    people = ["a", "b", "x", "d", "e"]
    exclusions = {frozenset(p) for p in [("a", "d"), ("a", "e"), ("b", "d"), ("b", "e")]}

    # Act + Assert
    with pytest.raises(NoValidAssignment, match="No circle is possible"):
        draw_circle(people, exclusions, random.Random(0))


def test_search_budget_stops_runaway_searches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange - pretend the budget is tiny, as if the input were pathological
    import eventer_mcp.algorithms.santa as santa

    monkeypatch.setattr(santa, "SEARCH_BUDGET", 1)

    # Act + Assert
    with pytest.raises(NoValidAssignment, match="tried several times"):
        draw_circle(PEOPLE, set(), random.Random(0))


def test_a_huge_event_does_not_hit_the_recursion_limit() -> None:
    # Arrange - more people than Python's default recursion limit (1000)
    people = [f"p{i:04}" for i in range(1500)]

    # Act
    pairs = draw_circle(people, set(), random.Random(0))

    # Assert
    assert is_one_circle(pairs, people)


def test_a_failed_attempt_is_retried_from_a_fresh_start(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange - the first attempt "runs out of steps"; the second is real
    import eventer_mcp.algorithms.santa as santa

    real_search = santa._search  # pyright: ignore[reportPrivateUsage]
    calls: list[int] = []

    def first_attempt_gives_up(*args: object, **kwargs: object) -> list[str] | str:
        calls.append(1)
        if len(calls) == 1:
            return santa._OUT_OF_STEPS  # pyright: ignore[reportPrivateUsage]
        return real_search(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(santa, "_search", first_attempt_gives_up)

    # Act
    pairs = draw_circle(PEOPLE, set(), random.Random(0))

    # Assert
    assert (len(calls), is_one_circle(pairs, PEOPLE)) == (2, True)


# --- easy_to_guess (small groups, decided 2026-12-01) --------------------------------


@pytest.mark.parametrize(
    ("people", "excluded", "expected"),
    [
        (["a", "b"], [], True),  # 2 people: obviously
        (["a", "b", "c"], [], True),  # 2 circles; your target tells you which
        (["a", "b", "c", "d"], [], False),  # 6 circles; every step is in 2 of them
        (["a", "b", "c", "d"], [("a", "c")], True),  # couple: only a-b-c-d and reverse
        (["a", "b", "c", "d", "e"], [], False),
        (["a", "b", "c", "d", "e"], [("a", "b")], False),
        # review example: p1 can only sit between p3 and p4, so "p3 -> p1" reveals "p1 -> p4"
        (
            ["p0", "p1", "p2", "p3", "p4", "p5"],
            [("p1", "p0"), ("p1", "p2"), ("p1", "p5")],
            True,
        ),
    ],
)
def test_easy_to_guess(people: list[str], excluded: list[tuple[str, str]], expected: bool) -> None:
    # Act
    result = easy_to_guess(people, {frozenset(e) for e in excluded})

    # Assert
    assert result is expected


def test_easy_to_guess_skips_big_groups() -> None:
    # Arrange - more people than are checked exactly
    people = [f"p{i}" for i in range(9)]

    # Act + Assert
    assert easy_to_guess(people, set()) is False


def _someone_learns_another_pair(people: list[str], exclusions: set[frozenset[str]]) -> bool:
    """Independent brute force (different from the production code): list every
    circle; a leak = a step s and another step t such that every circle with s has t."""
    n = len(people)
    circles: list[set[tuple[str, str]]] = []
    for order in permutations(people[1:]):
        ring = [people[0], *order]
        steps = {(ring[i], ring[(i + 1) % n]) for i in range(n)}
        if all(g != r and frozenset({g, r}) not in exclusions for g, r in steps):
            circles.append(steps)
    all_steps = {step for c in circles for step in c}
    return any(
        all(t in c for c in circles if s in c) for s in all_steps for t in all_steps if t != s
    )


@given(
    n=st.integers(min_value=2, max_value=GUESS_CHECK_MAX),
    data=st.data(),
)
def test_easy_to_guess_matches_brute_force(n: int, data: st.DataObject) -> None:
    # Arrange - any group of 2-7 with any exclusions
    people = [f"p{i}" for i in range(n)]
    possible = [frozenset({a, b}) for i, a in enumerate(people) for b in people[i + 1 :]]
    exclusions = set(data.draw(st.lists(st.sampled_from(possible), unique=True)))

    # Act
    result = easy_to_guess(people, exclusions)

    # Assert
    assert result == _someone_learns_another_pair(people, exclusions)

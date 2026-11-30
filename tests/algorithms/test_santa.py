"""Secret Santa algorithms: one circle, exclusions respected, minimal repairs."""

import random

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from eventer_mcp.algorithms.santa import (
    NoValidAssignment,
    draw_circle,
    insert_into_circle,
    remove_from_circle,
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


def changed(before: dict[str, str], after: dict[str, str]) -> set[str]:
    """Givers whose target changed (among people present in both)."""
    return {g for g in after if g in before and before[g] != after[g]}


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


# --- remove_from_circle -----------------------------------------------------------


def circle(*people: str) -> dict[str, str]:
    return {g: people[(i + 1) % len(people)] for i, g in enumerate(people)}


def test_leaving_changes_only_the_givers_target() -> None:
    # Arrange - anna -> ben -> chen -> dana -> anna; chen leaves
    before = circle("anna", "ben", "chen", "dana")

    # Act
    after = remove_from_circle(before, "chen", set(), random.Random(0))

    # Assert - only ben (who had chen) changes: he now has dana
    assert (after, changed(before, after)) == (
        {"anna": "ben", "ben": "dana", "dana": "anna"},
        {"ben"},
    )


def test_leaving_with_a_blocked_direct_repair_changes_about_three_people() -> None:
    # Arrange - ben may not give to dana (couple), so ben -> dana is impossible
    before = circle("anna", "ben", "chen", "dana", "eli", "fay")
    exclusions = {frozenset({"ben", "dana"})}

    # Act
    after = remove_from_circle(before, "chen", exclusions, random.Random(0))

    # Assert
    people = ["anna", "ben", "dana", "eli", "fay"]
    assert (
        is_one_circle(after, people),
        respects(after, exclusions),
        len(changed(before, after)) <= 3,
    ) == (
        True,
        True,
        True,
    )


def test_leaving_when_no_repair_exists_is_refused() -> None:
    # Arrange - 3 people; after chen leaves, anna and ben are a couple
    before = circle("anna", "ben", "chen")

    # Act + Assert
    with pytest.raises(NoValidAssignment):
        remove_from_circle(before, "chen", {frozenset({"anna", "ben"})}, random.Random(0))


def test_removing_someone_not_in_the_circle_is_refused() -> None:
    # Act + Assert
    with pytest.raises(ValueError):
        remove_from_circle(circle("anna", "ben"), "zed", set(), random.Random(0))


# --- insert_into_circle -----------------------------------------------------------


def test_joining_changes_only_one_givers_target() -> None:
    # Arrange
    before = circle("anna", "ben", "chen", "dana")

    # Act
    after = insert_into_circle(before, "eli", set(), random.Random(0))

    # Assert
    people = ["anna", "ben", "chen", "dana", "eli"]
    assert (is_one_circle(after, people), len(changed(before, after))) == (True, 1)


def test_joining_respects_exclusions() -> None:
    # Arrange - eli may only sit between anna and ben (excluded with chen and dana)
    before = circle("anna", "ben", "chen", "dana")
    exclusions = {frozenset({"eli", "chen"}), frozenset({"eli", "dana"})}

    # Act
    after = insert_into_circle(before, "eli", exclusions, random.Random(3))

    # Assert
    assert (after["anna"], after["eli"]) == ("eli", "ben")


def test_joining_with_no_possible_place_is_refused() -> None:
    # Arrange - eli is excluded with everyone but anna
    before = circle("anna", "ben", "chen")
    exclusions = {frozenset({"eli", "ben"}), frozenset({"eli", "chen"})}

    # Act + Assert
    with pytest.raises(NoValidAssignment):
        insert_into_circle(before, "eli", exclusions, random.Random(0))


def test_joining_twice_is_refused() -> None:
    # Act + Assert
    with pytest.raises(ValueError):
        insert_into_circle(circle("anna", "ben"), "anna", set(), random.Random(0))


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
    with pytest.raises(NoValidAssignment, match="Couldn't find a circle"):
        draw_circle(PEOPLE, set(), random.Random(0))


def test_leaving_a_circle_of_two_leaves_nobody_to_pair() -> None:
    # Act + Assert
    with pytest.raises(NoValidAssignment, match="at least 2"):
        remove_from_circle(circle("anna", "ben"), "ben", set(), random.Random(0))

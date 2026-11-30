from collections.abc import Callable

import pytest
from hypothesis import given
from hypothesis import strategies as st
from sqlmodel import Session

from eventer_mcp.errors import InvalidInput, NotFound
from eventer_mcp.services import items
from eventer_mcp.services.shopping import ShoppingList, _split_cost, shopping_list

NewUser = Callable[[str], str]
NewEvent = Callable[[str], str]
AddGuest = Callable[[str, str], None]


@pytest.fixture
def stocked(
    session: Session, new_user: NewUser, new_event: NewEvent, add_guest: AddGuest
) -> dict[str, str]:
    """George hosts. Items: wine x3 (₪120, Dana 1 + Alex 1, 1 open), salad (₪45, Dana,
    done), plates (no estimate, open, no category)."""
    george, dana, alex = new_user("George"), new_user("Dana"), new_user("Alex")
    event_id = new_event(george)
    add_guest(event_id, dana)
    add_guest(event_id, alex)

    def add(name: str, **kw: object) -> str:
        return items.add_item(session, george, event_id, name=name, **kw).item.id  # type: ignore[arg-type]

    wine = add("Wine", quantity=3, unit="bottles", category="Drinks", est_cost="120")
    salad = add("Salad", category="food", est_cost="45")
    add("Plates")
    items.claim_item(session, dana, wine, 1)
    items.claim_item(session, alex, wine, 1)
    items.claim_item(session, dana, salad)
    items.mark_item_done(session, dana, salad)
    return {"george": george, "dana": dana, "alex": alex, "event": event_id}


def table(result: ShoppingList) -> list[tuple[str, list[tuple[str, int, int | None]]]]:
    """Compact view for one-assert comparisons: (group, [(item, quantity, cost)])."""
    return [
        (g.label, [(line.name, line.quantity, line.est_cost_minor) for line in g.lines])
        for g in result.groups
    ]


def test_grouped_by_assignee_with_split_costs(session: Session, stocked: dict[str, str]) -> None:
    # Act
    result = shopping_list(session, stocked["george"], stocked["event"])

    # Assert - wine ₪120 over 3 bottles = ₪40 each; plates have no estimate
    assert table(result) == [
        ("Alex", [("Wine", 1, 4000)]),
        ("Dana", [("Wine", 1, 4000), ("Salad", 1, 4500)]),
        ("Unclaimed", [("Wine", 1, 4000), ("Plates", 1, None)]),
    ]
    assert (result.est_total_minor, result.unknown_costs, result.currency) == (16500, 1, "ILS")


def test_grouped_by_category_shows_who_brings_what(
    session: Session, stocked: dict[str, str]
) -> None:
    # Act
    result = shopping_list(session, stocked["dana"], stocked["event"], group_by="category")

    # Assert - categories alphabetical, "other" last
    lines = [
        (g.label, [(line.name, line.status, line.bringers) for line in g.lines])
        for g in result.groups
    ]
    assert lines == [
        ("drinks", [("Wine", "partly_claimed", ["Dana x1", "Alex x1"])]),
        ("food", [("Salad", "done", ["Dana x1"])]),
        ("other", [("Plates", "open", [])]),
    ]


def test_only_open_shows_what_still_needs_someone(
    session: Session, stocked: dict[str, str]
) -> None:
    # Act
    result = shopping_list(session, stocked["alex"], stocked["event"], only_open=True)

    # Assert - only unclaimed units; the done salad and claimed bottles are gone
    assert table(result) == [("Unclaimed", [("Wine", 1, 4000), ("Plates", 1, None)])]


def test_empty_list(session: Session, new_user: NewUser, new_event: NewEvent) -> None:
    # Arrange
    george = new_user("George")
    event_id = new_event(george)

    # Act
    result = shopping_list(session, george, event_id)

    # Assert
    assert (result.groups, result.est_total_minor, result.unknown_costs) == ([], 0, 0)


def test_non_member_cannot_see_the_list(
    session: Session, stocked: dict[str, str], new_user: NewUser
) -> None:
    # Arrange
    stranger = new_user("Stranger")

    # Act + Assert
    with pytest.raises(NotFound):
        shopping_list(session, stranger, stocked["event"])


def test_bad_group_by_is_rejected(session: Session, stocked: dict[str, str]) -> None:
    # Act + Assert
    with pytest.raises(InvalidInput, match="assignee' or 'category"):
        shopping_list(session, stocked["george"], stocked["event"], group_by="price")  # type: ignore[arg-type]


@given(
    est=st.integers(min_value=0, max_value=10**9),
    parts=st.lists(st.integers(min_value=1, max_value=50), min_size=1, max_size=10),
)
def test_split_cost_always_adds_up(est: int, parts: list[int]) -> None:
    # Act
    shares = _split_cost(est, sum(parts), parts)

    # Assert - exact total, and no share is negative
    assert (sum(s or 0 for s in shares), min(s or 0 for s in shares) >= 0) == (est, True)


def test_split_cost_unknown_estimate() -> None:
    # Act
    shares = _split_cost(None, 3, [1, 2])

    # Assert
    assert shares == [None, None]


def test_fully_claimed_item_is_marked_claimed(
    session: Session, new_user: NewUser, new_event: NewEvent
) -> None:
    # Arrange
    george = new_user("George")
    event_id = new_event(george)
    item_id = items.add_item(session, george, event_id, name="Ice", quantity=2).item.id
    items.claim_item(session, george, item_id)

    # Act
    result = shopping_list(session, george, event_id, group_by="category")

    # Assert
    assert [(line.name, line.status) for line in result.groups[0].lines] == [("Ice", "claimed")]

import pytest
from sqlmodel import Session

from eventer_mcp.errors import InvalidInput, NotFound
from eventer_mcp.services import items
from eventer_mcp.services.shopping import ShoppingList, shopping_list

from .helpers import NewEvent, NewUser, Party


@pytest.fixture
def stocked(session: Session, party: Party) -> Party:
    """Wine x3 (₪120, Dana 1 + Alex 1, 1 open), salad (₪45, Dana, done),
    plates (no estimate, open, no category)."""

    def add(
        name: str,
        quantity: int = 1,
        unit: str | None = None,
        category: str | None = None,
        est_cost: str | None = None,
    ) -> str:
        added = items.add_item(
            session,
            party["george"],
            party["event"],
            name=name,
            quantity=quantity,
            unit=unit,
            category=category,
            est_cost=est_cost,
        )
        return added.view.item.id

    wine = add("Wine", quantity=3, unit="bottles", category="Drinks", est_cost="120")
    salad = add("Salad", category="food", est_cost="45")
    add("Plates")
    items.claim_item(session, party["dana"], wine, 1)
    items.claim_item(session, party["alex"], wine, 1)
    items.claim_item(session, party["dana"], salad)
    items.mark_item_done(session, party["dana"], salad)
    return party


def table(result: ShoppingList) -> list[tuple[str, str, list[tuple[str, int, int | None]]]]:
    """Compact view for one-assert comparisons: (kind, label, [(item, quantity, cost)])."""
    return [
        (g.kind, g.label, [(line.name, line.quantity, line.est_cost_minor) for line in g.lines])
        for g in result.groups
    ]


def test_grouped_by_assignee_with_split_costs(session: Session, stocked: Party) -> None:
    # Act
    result = shopping_list(session, stocked["george"], stocked["event"])

    # Assert - wine ₪120 over 3 bottles = ₪40 each; plates have no estimate
    assert (table(result), result.est_total_minor, result.unknown_costs, result.open_items) == (
        [
            ("person", "Alex", [("Wine", 1, 4000)]),
            ("person", "Dana", [("Wine", 1, 4000), ("Salad", 1, 4500)]),
            ("unclaimed", "Unclaimed", [("Wine", 1, 4000), ("Plates", 1, None)]),
        ],
        16500,
        1,
        2,
    )


def test_grouped_by_category_shows_who_brings_what(session: Session, stocked: Party) -> None:
    # Act
    result = shopping_list(session, stocked["dana"], stocked["event"], group_by="category")

    # Assert - categories alphabetical, "other" last
    lines = [
        (
            g.label,
            [
                (line.name, line.status, [(b.display_name, b.quantity) for b in line.bringers])
                for line in g.lines
            ],
        )
        for g in result.groups
    ]
    assert lines == [
        ("drinks", [("Wine", "partly_claimed", [("Dana", 1), ("Alex", 1)])]),
        ("food", [("Salad", "done", [("Dana", 1)])]),
        ("other", [("Plates", "open", [])]),
    ]


def test_only_open_by_assignee(session: Session, stocked: Party) -> None:
    # Act
    result = shopping_list(session, stocked["alex"], stocked["event"], only_open=True)

    # Assert - only unclaimed units; the done salad and claimed bottles are gone
    assert table(result) == [("unclaimed", "Unclaimed", [("Wine", 1, 4000), ("Plates", 1, None)])]


def test_only_open_by_category_means_the_same(session: Session, stocked: Party) -> None:
    # Act
    result = shopping_list(
        session, stocked["alex"], stocked["event"], group_by="category", only_open=True
    )

    # Assert - remaining units and their share of the estimate, like the assignee view
    assert (table(result), result.open_items) == (
        [("category", "drinks", [("Wine", 1, 4000)]), ("category", "other", [("Plates", 1, None)])],
        2,
    )


def test_fully_claimed_item_is_marked_claimed(
    session: Session, new_user: NewUser, new_event: NewEvent
) -> None:
    # Arrange
    george = new_user("George")
    event_id = new_event(george)
    item_id = items.add_item(session, george, event_id, name="Ice", quantity=2).view.item.id
    items.claim_item(session, george, item_id)

    # Act
    result = shopping_list(session, george, event_id, group_by="category")

    # Assert
    assert [(line.name, line.status) for line in result.groups[0].lines] == [("Ice", "claimed")]


def test_empty_list(session: Session, new_user: NewUser, new_event: NewEvent) -> None:
    # Arrange
    george = new_user("George")
    event_id = new_event(george)

    # Act
    result = shopping_list(session, george, event_id)

    # Assert
    assert (result.groups, result.est_total_minor, result.unknown_costs, result.open_items) == (
        [],
        0,
        0,
        0,
    )


def test_non_member_cannot_see_the_list(
    session: Session, stocked: Party, new_user: NewUser
) -> None:
    # Arrange
    stranger = new_user("Stranger")

    # Act + Assert
    with pytest.raises(NotFound):
        shopping_list(session, stranger, stocked["event"])


def test_bad_group_by_is_rejected(session: Session, stocked: Party) -> None:
    # Act + Assert
    with pytest.raises(InvalidInput, match="assignee' or 'category"):
        shopping_list(session, stocked["george"], stocked["event"], group_by="price")  # type: ignore[arg-type]

"""The event at a glance (overview.py): one read gathering items, money, Santa, guests."""

from collections.abc import Callable

import pytest
from pytest_check import check
from sqlmodel import Session

from eventer_mcp.errors import NotFound
from eventer_mcp.services import expenses, guests, items, overview, santa

from .helpers import NewUser, Party


def test_overview_counts_items_and_money(session: Session, party: Party) -> None:
    # Arrange - 4 items, one in each state; one without an estimate; George paid ₪90
    george, dana, event = party["george"], party["dana"], party["event"]
    ids = [
        items.add_item(session, george, event, name=n, quantity=2, est_cost=c).view.item.id
        for n, c in (("A", "10"), ("B", "20"), ("C", "30"), ("D", None))
    ]
    items.claim_item(session, dana, ids[1], 1)  # partly claimed
    items.claim_item(session, dana, ids[2], 2)  # claimed
    items.mark_item_done(session, george, ids[3])  # done (the host closes it)
    expenses.add_expense(session, george, event, amount="90", description="Ice")

    # Act
    seen = overview.get_overview(session, dana, event)

    # Assert - split ₪90 three ways: Dana owes ₪30
    with check:
        assert seen.items == items.ItemStats(
            by_status={"open": 1, "partly_claimed": 1, "claimed": 1, "done": 1},
            est_total_minor=6000,
            unknown_costs=1,
        )
    with check:
        assert (seen.spent_minor, seen.my_net_minor) == (9000, -3000)
    with check:
        assert seen.santa == santa.santa_status(session, dana, event)
    with check:
        assert seen.details.member_count == 3


def test_overview_of_an_empty_list_counts_every_status_as_zero(
    session: Session, party: Party
) -> None:
    # Act
    seen = overview.get_overview(session, party["dana"], party["event"])

    # Assert - every status is there, in list order, even with no items
    assert seen.items == items.ItemStats(
        by_status={"open": 0, "partly_claimed": 0, "claimed": 0, "done": 0},
        est_total_minor=0,
        unknown_costs=0,
    )


def test_event_summary_adds_the_guests_as_the_caller_sees_them(
    session: Session, party: Party
) -> None:
    # Arrange
    dana, event = party["dana"], party["event"]

    # Act
    summary = overview.event_summary(session, dana, event)

    # Assert - same overview and same guest list (notes hidden the same way)
    assert summary == overview.EventSummary(
        overview=overview.get_overview(session, dana, event),
        guests=guests.list_guests(session, dana, event),
    )


@pytest.mark.parametrize("read", [overview.get_overview, overview.event_summary])
def test_strangers_get_not_found(
    session: Session, party: Party, new_user: NewUser, read: Callable[[Session, str, str], object]
) -> None:
    # Arrange
    stranger = new_user("Stranger")

    # Act + Assert
    with pytest.raises(NotFound):
        read(session, stranger, party["event"])

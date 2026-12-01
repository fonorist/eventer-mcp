"""Balances and settle-up (M4 task 4.3)."""

import pytest
from sqlmodel import Session

from eventer_mcp.errors import NotFound
from eventer_mcp.services import expenses, invites
from eventer_mcp.services.balances import SettleUp, settle_up
from eventer_mcp.services.guests import update_my_membership

from .helpers import NewUser, Party


def nets(result: SettleUp) -> dict[str, int]:
    """Net balance per person's NAME, for readable asserts."""
    return {b.name: b.net_minor for b in result.balances}


def plan(result: SettleUp) -> list[tuple[str, str, int]]:
    """Transfers as (payer, payee, agorot)."""
    return [(t.payer_name, t.payee_name, t.amount_minor) for t in result.transfers]


@pytest.fixture
def dinner_and_wine(session: Session, party: Party) -> Party:
    """George paid ₪300 dinner for all 3; Dana paid ₪120 wine; Alex doesn't drink.
    George +140 (paid 300, share 100 + 60), Dana -40 (paid 120, share 100 + 60), Alex -100."""
    update_my_membership(session, party["alex"], party["event"], excludes=["alcohol"])
    expenses.add_expense(
        session, party["george"], party["event"], amount="300", description="Dinner"
    )
    expenses.add_expense(
        session,
        party["dana"],
        party["event"],
        amount="120",
        description="Wine",
        contains=["alcohol"],
    )
    return party


def test_balances_and_the_plan(session: Session, dinner_and_wine: Party) -> None:
    # Act
    result = settle_up(session, dinner_and_wine["alex"], dinner_and_wine["event"])

    # Assert - biggest debtor pays biggest creditor first
    assert nets(result) == {"Alex": -10000, "Dana": -4000, "George": 14000}
    assert plan(result) == [("Alex", "George", 10000), ("Dana", "George", 4000)]


def test_each_balance_shows_how_it_was_made(session: Session, dinner_and_wine: Party) -> None:
    # Act
    result = settle_up(session, dinner_and_wine["george"], dinner_and_wine["event"])

    # Assert - Dana: paid 120, share 100 + 60
    dana = next(b for b in result.balances if b.name == "Dana")
    assert (dana.paid_minor, dana.share_minor, dana.sent_minor, dana.received_minor) == (
        12000,
        16000,
        0,
        0,
    )


def test_a_payment_settles_part_of_it(session: Session, dinner_and_wine: Party) -> None:
    # Arrange - Alex already sent George his ₪100
    expenses.record_payment(
        session,
        dinner_and_wine["alex"],
        dinner_and_wine["event"],
        to_user=dinner_and_wine["george"],
        amount="100",
    )

    # Act
    result = settle_up(session, dinner_and_wine["dana"], dinner_and_wine["event"])

    # Assert
    assert (nets(result)["Alex"], plan(result)) == (0, [("Dana", "George", 4000)])


def test_paying_too_much_reverses_the_debt(session: Session, dinner_and_wine: Party) -> None:
    # Arrange - Alex sent ₪150 instead of ₪100
    expenses.record_payment(
        session,
        dinner_and_wine["alex"],
        dinner_and_wine["event"],
        to_user=dinner_and_wine["george"],
        amount="150",
    )

    # Act
    result = settle_up(session, dinner_and_wine["alex"], dinner_and_wine["event"])

    # Assert - Alex is now owed ₪50: Dana's ₪40 goes to him, and George returns ₪10
    assert nets(result) == {"Alex": 5000, "Dana": -4000, "George": -1000}
    assert plan(result) == [("Dana", "Alex", 4000), ("George", "Alex", 1000)]


def test_everyone_is_listed_even_with_nothing(session: Session, party: Party) -> None:
    # Act
    result = settle_up(session, party["dana"], party["event"])

    # Assert
    assert (nets(result), plan(result)) == ({"Alex": 0, "Dana": 0, "George": 0}, [])


def test_someone_joining_later_starts_owing_their_share(
    session: Session, party: Party, new_user: NewUser
) -> None:
    # Arrange - ₪300 for 3; then Eli joins (decided: shares follow current members)
    expenses.add_expense(session, party["george"], party["event"], amount="300", description="Meat")
    code = invites.create_invite(session, party["george"], party["event"]).invite.code
    invites.join_event(session, new_user("Eli"), code)

    # Act
    result = settle_up(session, party["george"], party["event"])

    # Assert - ₪75 each now
    assert nets(result) == {"Alex": -7500, "Dana": -7500, "Eli": -7500, "George": 22500}


def test_balances_always_add_up_to_zero(session: Session, dinner_and_wine: Party) -> None:
    # Arrange - an awkward amount that doesn't divide evenly
    expenses.add_expense(
        session,
        dinner_and_wine["alex"],
        dinner_and_wine["event"],
        amount="10.01",
        description="Ice",
    )

    # Act
    result = settle_up(session, dinner_and_wine["alex"], dinner_and_wine["event"])

    # Assert
    assert sum(b.net_minor for b in result.balances) == 0


def test_strangers_get_not_found(session: Session, party: Party, new_user: NewUser) -> None:
    # Act + Assert
    with pytest.raises(NotFound):
        settle_up(session, new_user("Stranger"), party["event"])

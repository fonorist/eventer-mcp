"""Expenses and payments (M4 task 4.2): who pays, who shares, fixing mistakes."""

import contextlib
import threading

import pytest
from sqlalchemy import Engine, text
from sqlmodel import Session

from eventer_mcp.db import session_scope
from eventer_mcp.errors import Conflict, Forbidden, InvalidInput, NotFound
from eventer_mcp.models import Expense, Membership, Role
from eventer_mcp.services import balances, events, expenses, invites, items, shopping
from eventer_mcp.services.balances import settle_up
from eventer_mcp.services.events import create_event
from eventer_mcp.services.guests import remove_guest, update_my_membership
from eventer_mcp.services.users import create_user

from .helpers import AddGuest, NewUser, Party


def shares(view: expenses.ExpenseView) -> dict[str, int]:
    """Share per person's NAME, for readable asserts."""
    return {s.name: s.amount_minor for s in view.shares}


def doesnt_drink(session: Session, party: Party, who: str) -> None:
    update_my_membership(session, party[who], party["event"], excludes=["alcohol"])


# --- who shares an expense --------------------------------------------------------------


def test_everyone_shares_by_default(session: Session, party: Party) -> None:
    # Act - George paid ₪300 for dinner
    view = expenses.add_expense(
        session, party["george"], party["event"], amount="300", description="Dinner"
    )

    # Assert
    assert (view.payer_name, view.split, shares(view)) == (
        "George",
        "everyone",
        {"Alex": 10000, "Dana": 10000, "George": 10000},
    )


def test_people_who_dont_drink_dont_share_the_wine(session: Session, party: Party) -> None:
    # Arrange
    doesnt_drink(session, party, "dana")

    # Act
    view = expenses.add_expense(
        session,
        party["george"],
        party["event"],
        amount="120",
        description="Wine",
        contains=["alcohol"],
    )

    # Assert
    assert shares(view) == {"Alex": 6000, "George": 6000}


def test_pork_counts_as_meat(session: Session, party: Party) -> None:
    # Arrange - Dana is vegetarian
    update_my_membership(session, party["dana"], party["event"], excludes=["meat"])

    # Act
    view = expenses.add_expense(
        session, party["alex"], party["event"], amount="90", description="Bacon", contains=["pork"]
    )

    # Assert
    assert "Dana" not in shares(view)


def test_naming_people_overrides_labels(session: Session, party: Party) -> None:
    # Arrange - Dana doesn't drink, but this bottle is explicitly for George and Dana
    doesnt_drink(session, party, "dana")

    # Act
    view = expenses.add_expense(
        session,
        party["george"],
        party["event"],
        amount="80",
        description="Wine for two",
        contains=["alcohol"],
        split_among=[party["george"], party["dana"]],
    )

    # Assert
    assert (view.split, shares(view)) == ("only", {"Dana": 4000, "George": 4000})


def test_everyone_except(session: Session, party: Party) -> None:
    # Act
    view = expenses.add_expense(
        session,
        party["george"],
        party["event"],
        amount="200",
        description="Taxi",
        exclude=[party["alex"]],
    )

    # Assert
    assert (view.split, view.named, shares(view)) == (
        "except",
        ["Alex"],
        {"Dana": 10000, "George": 10000},
    )


def test_only_and_except_together_are_refused(session: Session, party: Party) -> None:
    # Act + Assert
    with pytest.raises(InvalidInput, match="either split_among"):
        expenses.add_expense(
            session,
            party["george"],
            party["event"],
            amount="10",
            description="x",
            split_among=[party["dana"]],
            exclude=[party["alex"]],
        )


def test_an_expense_nobody_can_share_is_refused(session: Session, party: Party) -> None:
    # Arrange - nobody drinks
    for who in ("george", "dana", "alex"):
        doesnt_drink(session, party, who)

    # Act + Assert
    with pytest.raises(InvalidInput, match="Nobody is left"):
        expenses.add_expense(
            session,
            party["george"],
            party["event"],
            amount="50",
            description="Beer",
            contains=["alcohol"],
        )


def test_naming_someone_outside_the_event_is_refused(
    session: Session, party: Party, new_user: NewUser
) -> None:
    # Arrange
    stranger = new_user("Stranger")

    # Act + Assert
    with pytest.raises(InvalidInput, match="isn't in this event"):
        expenses.add_expense(
            session,
            party["george"],
            party["event"],
            amount="10",
            description="x",
            split_among=[stranger],
        )


def test_leftover_agorot_go_in_user_id_order(session: Session, party: Party) -> None:
    # Act - ₪10 over 3 people: 334 + 333 + 333 agorot
    view = expenses.add_expense(
        session, party["george"], party["event"], amount="10", description="Ice"
    )

    # Assert - the extra agora goes to the smallest user id
    first = min(party["george"], party["dana"], party["alex"])
    assert {s.user_id: s.amount_minor for s in view.shares}[first] == 334


@pytest.mark.parametrize("amount", ["12,50", "0", "-5"])
def test_bad_amounts_are_refused(session: Session, party: Party, amount: str) -> None:
    # Act + Assert
    with pytest.raises(InvalidInput):
        expenses.add_expense(
            session, party["george"], party["event"], amount=amount, description="x"
        )


def test_a_description_or_item_is_needed(session: Session, party: Party) -> None:
    # Act + Assert
    with pytest.raises(InvalidInput, match="what it was for"):
        expenses.add_expense(session, party["george"], party["event"], amount="10")


# --- shares are FIXED when added (decided 2026-12-02, after review) ---------------------


def test_someone_joining_later_does_not_share_earlier_costs(
    session: Session, party: Party, new_user: NewUser
) -> None:
    # Arrange - ₪300 for 3 people, then Eli joins
    expenses.add_expense(session, party["george"], party["event"], amount="300", description="Meat")
    code = invites.create_invite(session, party["george"], party["event"]).invite.code
    invites.join_event(session, new_user("Eli"), code)

    # Act
    view = expenses.list_expenses(session, party["dana"], party["event"]).expenses[0]

    # Assert - still 3 ways: last month's hall deposit doesn't land on Eli
    assert shares(view) == {"Alex": 10000, "Dana": 10000, "George": 10000}


def test_redeciding_who_shares_includes_a_newcomer(
    session: Session, party: Party, new_user: NewUser
) -> None:
    # Arrange
    expense_id = expenses.add_expense(
        session, party["george"], party["event"], amount="300", description="Meat"
    ).expense.id
    code = invites.create_invite(session, party["george"], party["event"]).invite.code
    invites.join_event(session, new_user("Eli"), code)

    # Act - "split it with everyone again" = clear the except list
    view = expenses.update_expense(session, party["george"], expense_id, exclude=[])

    # Assert
    assert shares(view) == {"Alex": 7500, "Dana": 7500, "Eli": 7500, "George": 7500}


def test_changing_what_you_consume_later_keeps_old_shares(session: Session, party: Party) -> None:
    # Arrange
    expenses.add_expense(
        session,
        party["george"],
        party["event"],
        amount="120",
        description="Wine",
        contains=["alcohol"],
    )

    # Act - Dana says "no alcohol" after the wine was drunk
    doesnt_drink(session, party, "dana")

    # Assert - she can't dodge her share after the fact
    view = expenses.list_expenses(session, party["dana"], party["event"]).expenses[0]
    assert shares(view) == {"Alex": 4000, "Dana": 4000, "George": 4000}


def test_fixing_the_amount_keeps_the_same_people(
    session: Session, party: Party, new_user: NewUser
) -> None:
    # Arrange - typo ₪3000 for 3 people; then Eli joins
    expense_id = expenses.add_expense(
        session, party["george"], party["event"], amount="3000", description="Dinner"
    ).expense.id
    code = invites.create_invite(session, party["george"], party["event"]).invite.code
    invites.join_event(session, new_user("Eli"), code)

    # Act
    view = expenses.update_expense(session, party["george"], expense_id, amount="300")

    # Assert - fixing a typo never changes who pays
    assert shares(view) == {"Alex": 10000, "Dana": 10000, "George": 10000}


# --- linking to an item -------------------------------------------------------------------


def test_expense_for_an_item_takes_its_name_and_labels(session: Session, party: Party) -> None:
    # Arrange
    doesnt_drink(session, party, "dana")
    item_id = items.add_item(
        session, party["george"], party["event"], name="Red wine", quantity=3, contains=["alcohol"]
    ).view.item.id

    # Act - Alex bought his bottle
    view = expenses.add_expense(
        session, party["alex"], party["event"], amount="45", item_id=item_id
    )

    # Assert
    assert (view.expense.description, view.item_name, "Dana" in shares(view)) == (
        "Red wine",
        "Red wine",
        False,
    )


def test_item_from_another_event_is_refused(
    session: Session, party: Party, new_user: NewUser
) -> None:
    # Arrange
    other_host = new_user("Other")
    other_event = events.create_event(
        session, other_host, title="Other", event_date="2026-12-31"
    ).id
    foreign = items.add_item(session, other_host, other_event, name="Cake").view.item.id

    # Act + Assert
    with pytest.raises(NotFound, match="Item"):
        expenses.add_expense(session, party["george"], party["event"], amount="10", item_id=foreign)


def test_shopping_list_shows_what_was_paid(session: Session, party: Party) -> None:
    # Arrange - Dana brings 2 of 3 bottles and paid ₪95 for them
    item_id = items.add_item(
        session, party["george"], party["event"], name="Wine", quantity=3, est_cost="120"
    ).view.item.id
    items.claim_item(session, party["dana"], item_id, 2)
    expenses.add_expense(session, party["dana"], party["event"], amount="95", item_id=item_id)

    # Act
    by_person = shopping.shopping_list(session, party["george"], party["event"])
    by_category = shopping.shopping_list(
        session, party["george"], party["event"], group_by="category"
    )

    # Assert - her line shows her payment; the whole-item line shows the total
    dana_line = next(g for g in by_person.groups if g.label == "Dana").lines[0]
    assert (dana_line.est_cost_minor, dana_line.paid_minor) == (8000, 9500)
    assert by_category.groups[0].lines[0].paid_minor == 9500


def test_deleting_an_item_keeps_its_expenses(session: Session, party: Party) -> None:
    # Arrange
    item_id = items.add_item(session, party["george"], party["event"], name="Cake").view.item.id
    expense_id = expenses.add_expense(
        session, party["george"], party["event"], amount="60", item_id=item_id
    ).expense.id

    # Act
    items.delete_item(session, party["george"], item_id)

    # Assert - real money stays, just unlinked
    expense = session.get(Expense, expense_id)
    assert expense is not None and (expense.item_id, expense.description) == (None, "Cake")


# --- fixing mistakes ---------------------------------------------------------------------


def test_payer_fixes_a_wrong_amount(session: Session, party: Party) -> None:
    # Arrange - typed ₪3400 instead of ₪340
    expense_id = expenses.add_expense(
        session, party["dana"], party["event"], amount="3400", description="Meat"
    ).expense.id

    # Act
    view = expenses.update_expense(session, party["dana"], expense_id, amount="340")

    # Assert
    assert view.expense.amount_minor == 34000


def test_host_can_change_anyones_expense(session: Session, party: Party) -> None:
    # Arrange
    expense_id = expenses.add_expense(
        session, party["dana"], party["event"], amount="30", description="Ice"
    ).expense.id

    # Act
    view = expenses.update_expense(session, party["george"], expense_id, description="Ice cubes")

    # Assert
    assert view.expense.description == "Ice cubes"


@pytest.mark.parametrize("call", ["update_expense", "delete_expense"])
def test_other_guests_cannot_change_or_delete(session: Session, party: Party, call: str) -> None:
    # Arrange
    expense_id = expenses.add_expense(
        session, party["dana"], party["event"], amount="30", description="Ice"
    ).expense.id
    kwargs = {"amount": "1"} if call == "update_expense" else {}

    # Act + Assert
    with pytest.raises(Forbidden, match="whoever paid it or the host"):
        getattr(expenses, call)(session, party["alex"], expense_id, **kwargs)


def test_empty_list_goes_back_to_everyone(session: Session, party: Party) -> None:
    # Arrange
    expense_id = expenses.add_expense(
        session,
        party["george"],
        party["event"],
        amount="90",
        description="Taxi",
        split_among=[party["dana"]],
    ).expense.id

    # Act
    view = expenses.update_expense(session, party["george"], expense_id, split_among=[])

    # Assert
    assert (view.split, len(view.shares)) == ("everyone", 3)


def test_update_with_nothing_is_refused(session: Session, party: Party) -> None:
    # Arrange
    expense_id = expenses.add_expense(
        session, party["george"], party["event"], amount="9", description="x"
    ).expense.id

    # Act + Assert
    with pytest.raises(InvalidInput, match="Nothing to update"):
        expenses.update_expense(session, party["george"], expense_id)


def test_payer_deletes_an_expense(session: Session, party: Party) -> None:
    # Arrange
    expense_id = expenses.add_expense(
        session, party["dana"], party["event"], amount="9", description="x"
    ).expense.id

    # Act
    gone = expenses.delete_expense(session, party["dana"], expense_id)

    # Assert
    assert (
        gone.expense.description,
        expenses.list_expenses(session, party["dana"], party["event"]).expenses,
    ) == ("x", [])


def test_strangers_get_not_found(session: Session, party: Party, new_user: NewUser) -> None:
    # Arrange
    stranger = new_user("Stranger")
    expense_id = expenses.add_expense(
        session, party["george"], party["event"], amount="9", description="x"
    ).expense.id

    # Act + Assert - same answer as a missing expense
    with pytest.raises(NotFound, match="not found"):
        expenses.delete_expense(session, stranger, expense_id)
    with pytest.raises(NotFound, match="not found"):
        expenses.list_expenses(session, stranger, party["event"])


# --- payments ------------------------------------------------------------------------------


def test_payment_is_listed(session: Session, party: Party) -> None:
    # Act
    expenses.record_payment(
        session, party["dana"], party["event"], to_user=party["george"], amount="100"
    )

    # Assert
    payment = expenses.list_expenses(session, party["alex"], party["event"]).payments[0]
    assert (payment.from_name, payment.to_name, payment.payment.amount_minor) == (
        "Dana",
        "George",
        10000,
    )


def test_paying_yourself_or_a_stranger_is_refused(
    session: Session, party: Party, new_user: NewUser
) -> None:
    # Act + Assert
    with pytest.raises(InvalidInput, match="yourself"):
        expenses.record_payment(
            session, party["dana"], party["event"], to_user=party["dana"], amount="1"
        )
    with pytest.raises(InvalidInput, match="isn't in this event"):
        expenses.record_payment(
            session, party["dana"], party["event"], to_user=new_user("X"), amount="1"
        )


@pytest.mark.parametrize(
    ("who", "allowed"), [("dana", True), ("alex", True), ("george", True), ("eli", False)]
)
def test_sender_receiver_or_host_deletes_a_payment(
    session: Session, party: Party, new_user: NewUser, add_guest: AddGuest, who: str, allowed: bool
) -> None:
    # Arrange - Dana says she paid Alex; Eli has nothing to do with it
    people = {**party, "eli": new_user("Eli")}
    add_guest(party["event"], people["eli"])
    payment_id = expenses.record_payment(
        session, party["dana"], party["event"], to_user=party["alex"], amount="5"
    ).payment.id

    # Act + Assert - Alex (receiver) can delete a payment that never arrived
    if allowed:
        expenses.delete_payment(session, people[who], payment_id)
        assert expenses.list_expenses(session, party["dana"], party["event"]).payments == []
    else:
        with pytest.raises(Forbidden, match="whoever it was to"):
            expenses.delete_payment(session, people[who], payment_id)


# --- removing a guest (decided 2026-12-01) -----------------------------------------------------


def test_removed_guest_stays_in_the_books(session: Session, party: Party) -> None:
    """Review 2026-12-02: Dana paid back ₪100, then was removed - nobody pays twice."""
    # Arrange
    expenses.add_expense(
        session, party["george"], party["event"], amount="300", description="Dinner"
    )
    expenses.record_payment(
        session, party["dana"], party["event"], to_user=party["george"], amount="100"
    )

    # Act
    removal = remove_guest(session, party["george"], party["event"], party["dana"])

    # Assert - Dana is even and stays even; Alex still owes only his own ₪100
    result = settle_up(session, party["george"], party["event"])
    assert removal.net_minor == 0
    assert [(t.payer_name, t.payee_name, t.amount_minor) for t in result.transfers] == [
        ("Alex", "George", 10000)
    ]


def test_removed_guest_who_paid_is_still_owed(session: Session, party: Party) -> None:
    # Arrange - Alex paid ₪150 for meat everyone ate
    expenses.add_expense(session, party["alex"], party["event"], amount="150", description="Meat")

    # Act
    removal = remove_guest(session, party["george"], party["event"], party["alex"])

    # Assert - he's still owed his ₪100 above his own share, by name
    result = settle_up(session, party["george"], party["event"])
    alex = next(b for b in result.balances if b.name == "Alex")
    assert (removal.net_minor, alex.in_event, alex.net_minor) == (10000, False, 10000)


def test_removing_the_only_named_person_keeps_their_share(session: Session, party: Party) -> None:
    """Review bug #1: 'Dana's ticket' must not turn into 'everyone' when Dana leaves."""
    # Arrange
    expenses.add_expense(
        session,
        party["george"],
        party["event"],
        amount="100",
        description="Dana's ticket",
        split_among=[party["dana"]],
    )

    # Act
    remove_guest(session, party["george"], party["event"], party["dana"])

    # Assert - Dana still owes it; Alex owes nothing
    view = expenses.list_expenses(session, party["george"], party["event"]).expenses[0]
    assert (view.split, shares(view)) == ("only", {"Dana": 10000})


def test_paying_back_a_removed_guest(session: Session, party: Party) -> None:
    # Arrange - Alex paid ₪150 and was removed; George pays him back ₪50
    expenses.add_expense(session, party["alex"], party["event"], amount="150", description="Meat")
    remove_guest(session, party["george"], party["event"], party["alex"])

    # Act
    expenses.record_payment(
        session, party["george"], party["event"], to_user=party["alex"], amount="50"
    )

    # Assert
    result = settle_up(session, party["george"], party["event"])
    assert [(t.payer_name, t.payee_name, t.amount_minor) for t in result.transfers] == [
        ("Dana", "Alex", 5000)
    ]


def test_item_link_can_be_changed_and_removed(session: Session, party: Party) -> None:
    # Arrange
    item_id = items.add_item(session, party["george"], party["event"], name="Cake").view.item.id
    expense_id = expenses.add_expense(
        session, party["george"], party["event"], amount="60", description="Cake"
    ).expense.id

    # Act
    linked = expenses.update_expense(session, party["george"], expense_id, item_id=item_id)
    unlinked = expenses.update_expense(session, party["george"], expense_id, item_id="")

    # Assert
    assert (linked.item_name, unlinked.item_name) == ("Cake", None)


# --- currency rule now includes expenses -------------------------------------------------------


def test_currency_cannot_change_once_an_expense_exists(session: Session, party: Party) -> None:
    # Arrange
    expenses.add_expense(session, party["george"], party["event"], amount="9", description="x")

    # Act + Assert
    with pytest.raises(Conflict, match="Set the currency before adding prices"):
        events.update_event(session, party["george"], party["event"], currency="USD")


def test_currency_cannot_change_once_a_payment_exists(session: Session, party: Party) -> None:
    # Arrange
    expenses.record_payment(
        session, party["dana"], party["event"], to_user=party["george"], amount="5"
    )

    # Act + Assert
    with pytest.raises(Conflict, match="Set the currency before adding prices"):
        events.update_event(session, party["george"], party["event"], currency="USD")


def test_changing_the_labels_changes_who_shares(session: Session, party: Party) -> None:
    # Arrange - "Drinks" first entered without labels; Dana doesn't drink
    doesnt_drink(session, party, "dana")
    expense_id = expenses.add_expense(
        session, party["george"], party["event"], amount="90", description="Drinks"
    ).expense.id

    # Act
    view = expenses.update_expense(session, party["george"], expense_id, contains=["alcohol"])

    # Assert
    assert shares(view) == {"Alex": 4500, "George": 4500}


def test_unknown_payment_is_not_found(session: Session, party: Party) -> None:
    # Act + Assert
    with pytest.raises(NotFound, match="Payment 'pay_nope' not found"):
        expenses.delete_payment(session, party["george"], "pay_nope")


# --- second review (2026-12-02): removed guests and payments ------------------------------


def plan_of(session: Session, party: Party) -> list[tuple[str, str, int]]:
    result = settle_up(session, party["george"], party["event"])
    return [(t.payer_name, t.payee_name, t.amount_minor) for t in result.transfers]


def test_paying_back_a_removed_guest_who_only_sent_money(session: Session, party: Party) -> None:
    """N1: Dana sent George a ₪100 advance and was removed - George can pay it back."""
    # Arrange
    expenses.record_payment(
        session, party["dana"], party["event"], to_user=party["george"], amount="100"
    )
    remove_guest(session, party["george"], party["event"], party["dana"])

    # Act
    expenses.record_payment(
        session, party["george"], party["event"], to_user=party["dana"], amount="100"
    )

    # Assert
    assert plan_of(session, party) == []


def test_receiver_records_cash_from_a_removed_guest(session: Session, party: Party) -> None:
    """N5: Alex owed ₪100, was removed, then paid George in cash."""
    # Arrange
    expenses.add_expense(
        session, party["george"], party["event"], amount="300", description="Dinner"
    )
    remove_guest(session, party["george"], party["event"], party["alex"])

    # Act
    view = expenses.record_payment(
        session, party["george"], party["event"], from_user=party["alex"], amount="100"
    )

    # Assert - Alex is settled; only Dana's ₪100 is left
    assert (view.from_name, view.to_name) == ("Alex", "George")
    assert plan_of(session, party) == [("Dana", "George", 10000)]


@pytest.mark.parametrize("sides", [{}, {"to_user": "x", "from_user": "y"}])
def test_payment_needs_exactly_one_other_side(
    session: Session, party: Party, sides: dict[str, str]
) -> None:
    # Act + Assert
    with pytest.raises(InvalidInput, match="exactly one of to_user"):
        expenses.record_payment(session, party["george"], party["event"], amount="1", **sides)


def test_editing_labels_keeps_a_removed_guests_share(session: Session, party: Party) -> None:
    """N3: money never moves silently - Dana keeps her place after removal."""
    # Arrange - dinner for 3, then Dana is removed
    expense_id = expenses.add_expense(
        session, party["george"], party["event"], amount="300", description="Dinner"
    ).expense.id
    remove_guest(session, party["george"], party["event"], party["dana"])

    # Act - the host adds a label
    view = expenses.update_expense(session, party["george"], expense_id, contains=["meat"])

    # Assert
    assert shares(view) == {"Alex": 10000, "Dana": 10000, "George": 10000}


def test_host_can_take_a_removed_guest_out_by_hand(session: Session, party: Party) -> None:
    """N3: ...but the host can always fix it: exclude names a removed guest too."""
    # Arrange
    expense_id = expenses.add_expense(
        session, party["george"], party["event"], amount="300", description="Dinner"
    ).expense.id
    remove_guest(session, party["george"], party["event"], party["dana"])

    # Act
    view = expenses.update_expense(session, party["george"], expense_id, exclude=[party["dana"]])

    # Assert
    assert shares(view) == {"Alex": 15000, "George": 15000}


def test_only_list_of_a_removed_guest_survives_a_label_edit(session: Session, party: Party) -> None:
    """N3: an only-list naming only removed people no longer fails with 'Nobody is left'."""
    # Arrange
    expense_id = expenses.add_expense(
        session,
        party["george"],
        party["event"],
        amount="100",
        description="Dana's ticket",
        split_among=[party["dana"]],
    ).expense.id
    remove_guest(session, party["george"], party["event"], party["dana"])

    # Act
    view = expenses.update_expense(session, party["george"], expense_id, contains=["alcohol"])

    # Assert
    assert shares(view) == {"Dana": 10000}


# --- third review (2026-12-02): removed guests can only LOSE shares ---------------------------


def test_new_expense_cannot_charge_a_removed_guest(session: Session, party: Party) -> None:
    """R1: Dana was removed - nobody can add a ₪500 taxi to her name (she can't see it)."""
    # Arrange
    # Dana shared a dinner, so she's still in the books after removal
    expenses.add_expense(
        session, party["george"], party["event"], amount="300", description="Dinner"
    )
    remove_guest(session, party["george"], party["event"], party["dana"])

    # Act + Assert
    with pytest.raises(InvalidInput, match="is no longer in the event"):
        expenses.add_expense(
            session,
            party["alex"],
            party["event"],
            amount="500",
            description="Taxi",
            split_among=[party["dana"]],
        )


def test_editing_cannot_add_a_removed_guest_to_an_expense(session: Session, party: Party) -> None:
    """R1: ...nor through update_expense on your own expense."""
    # Arrange - Alex's taxi was only his; then Dana is removed
    expense_id = expenses.add_expense(
        session,
        party["alex"],
        party["event"],
        amount="500",
        description="Taxi",
        split_among=[party["alex"]],
    ).expense.id
    # Dana shared a dinner, so she's still in the books after removal
    expenses.add_expense(
        session, party["george"], party["event"], amount="300", description="Dinner"
    )
    remove_guest(session, party["george"], party["event"], party["dana"])

    # Act + Assert
    with pytest.raises(InvalidInput, match="is no longer in the event"):
        expenses.update_expense(session, party["alex"], expense_id, split_among=[party["dana"]])


def test_naming_a_removed_guest_who_already_shares_is_allowed(
    session: Session, party: Party
) -> None:
    """The host can re-state an only-list that includes someone already sharing it."""
    # Arrange
    expense_id = expenses.add_expense(
        session,
        party["george"],
        party["event"],
        amount="100",
        description="Tickets",
        split_among=[party["dana"], party["alex"]],
    ).expense.id
    remove_guest(session, party["george"], party["event"], party["dana"])

    # Act - Alex's ticket was refunded: only Dana's stays
    view = expenses.update_expense(
        session, party["george"], expense_id, split_among=[party["dana"]]
    )

    # Assert
    assert shares(view) == {"Dana": 10000}


def test_expense_deleted_meanwhile_says_not_found(session: Session, party: Party) -> None:
    """R3: if someone deletes it between loading and locking (Postgres), the caller gets
    the normal 'not found' message, not a generic error."""
    # Arrange - load it, then delete it behind the session's back
    expense = expenses.add_expense(
        session, party["george"], party["event"], amount="9", description="x"
    ).expense
    connection = session.connection()
    for table in ("expenseshare", "expensesplit"):
        connection.execute(text(f"DELETE FROM {table} WHERE expense_id = :id"), {"id": expense.id})
    connection.execute(text("DELETE FROM expense WHERE id = :id"), {"id": expense.id})

    # Act + Assert
    with pytest.raises(NotFound, match="not found"):
        expenses._lock(session, expense)  # pyright: ignore[reportPrivateUsage]


def test_item_deleted_meanwhile_says_not_found(session: Session, party: Party) -> None:
    # Arrange
    item = items.add_item(session, party["george"], party["event"], name="Cake").view.item
    session.connection().execute(text("DELETE FROM item WHERE id = :id"), {"id": item.id})

    # Act + Assert
    with pytest.raises(NotFound, match="not found"):
        items._lock(session, item)  # pyright: ignore[reportPrivateUsage]


# --- fourth review (2026-12-02): a removed guest's balance never gets worse ----------------


@pytest.fixture
def dinner_dana_removed(session: Session, party: Party) -> str:
    """Alex paid ₪300 dinner for 3; Dana was then removed owing ₪100. Returns the expense id."""
    expense_id = expenses.add_expense(
        session, party["alex"], party["event"], amount="300", description="Dinner"
    ).expense.id
    remove_guest(session, party["george"], party["event"], party["dana"])
    return expense_id


def test_raising_the_amount_doesnt_raise_a_removed_guests_share(
    session: Session, party: Party, dinner_dana_removed: str
) -> None:
    # Act - the payer (not the host) raises ₪300 to ₪3000
    view = expenses.update_expense(session, party["alex"], dinner_dana_removed, amount="3000")

    # Assert - Dana stays at ₪100; the rest goes to the current members
    assert shares(view) == {"Alex": 145000, "Dana": 10000, "George": 145000}


def test_only_list_of_a_removed_guest_cant_raise_her_share(
    session: Session, party: Party, dinner_dana_removed: str
) -> None:
    # Act + Assert - "only Dana" would make her owe the whole ₪300
    with pytest.raises(InvalidInput, match="would raise the share of Dana"):
        expenses.update_expense(
            session, party["alex"], dinner_dana_removed, split_among=[party["dana"]]
        )


def test_label_edit_doesnt_raise_a_removed_guests_share(
    session: Session, party: Party, dinner_dana_removed: str
) -> None:
    # Arrange - George doesn't drink, so an 'alcohol' label drops him
    update_my_membership(session, party["george"], party["event"], excludes=["alcohol"])

    # Act
    view = expenses.update_expense(
        session, party["alex"], dinner_dana_removed, contains=["alcohol"]
    )

    # Assert - Dana capped at ₪100, Alex takes the rest
    assert shares(view) == {"Alex": 20000, "Dana": 10000}


def test_paying_a_removed_guest_cant_create_a_debt(
    session: Session, party: Party, dinner_dana_removed: str
) -> None:
    # Act + Assert - Dana owes money, so "I paid Dana ₪500" can't be recorded
    with pytest.raises(InvalidInput, match="only pay back"):
        expenses.record_payment(
            session, party["alex"], party["event"], to_user=party["dana"], amount="500"
        )


def test_paying_back_a_removed_guest_up_to_what_they_are_owed(
    session: Session, party: Party
) -> None:
    # Arrange - Dana paid ₪300 for all 3 (owed ₪200), then was removed
    expenses.add_expense(session, party["dana"], party["event"], amount="300", description="Dinner")
    remove_guest(session, party["george"], party["event"], party["dana"])

    # Act - Alex pays back his ₪100: fine; ₪150 more would be too much
    expenses.record_payment(
        session, party["alex"], party["event"], to_user=party["dana"], amount="100"
    )

    # Assert
    with pytest.raises(InvalidInput, match=r"still owed \(₪100\.00\)"):
        expenses.record_payment(
            session, party["alex"], party["event"], to_user=party["dana"], amount="150"
        )


def test_host_can_still_fix_a_removed_guests_share(
    session: Session, party: Party, dinner_dana_removed: str
) -> None:
    # Act - the host may change anything by hand
    view = expenses.update_expense(session, party["george"], dinner_dana_removed, amount="3000")

    # Assert
    assert shares(view) == {"Alex": 100000, "Dana": 100000, "George": 100000}


# --- fifth review (2026-12-02): last paths that could worsen a removed guest ---------------


def test_receiver_cant_delete_a_removed_guests_payment(session: Session, party: Party) -> None:
    """R5: Dana paid Alex ₪100, then was removed - Alex can't wipe that out behind her back."""
    # Arrange
    payment_id = expenses.record_payment(
        session, party["dana"], party["event"], to_user=party["alex"], amount="100"
    ).payment.id
    remove_guest(session, party["george"], party["event"], party["dana"])

    # Act + Assert
    with pytest.raises(Forbidden, match="Dana is no longer in the event; only the host"):
        expenses.delete_payment(session, party["alex"], payment_id)


def test_host_can_delete_a_removed_guests_payment(session: Session, party: Party) -> None:
    # Arrange
    payment_id = expenses.record_payment(
        session, party["dana"], party["event"], to_user=party["alex"], amount="100"
    ).payment.id
    remove_guest(session, party["george"], party["event"], party["dana"])

    # Act
    gone = expenses.delete_payment(session, party["george"], payment_id)

    # Assert
    assert gone.from_name == "Dana"


def test_lowering_the_amount_lowers_a_removed_guests_share_too(
    session: Session, party: Party, dinner_dana_removed: str
) -> None:
    # Act - the payer fixes ₪300 to ₪150: Dana's share goes DOWN, which is always fine
    view = expenses.update_expense(session, party["alex"], dinner_dana_removed, amount="150")

    # Assert
    assert shares(view) == {"Alex": 5000, "Dana": 5000, "George": 5000}


def test_two_repayments_at_once_cant_overpay_a_removed_guest(
    race_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R6: Dana is owed ₪300; Alex and Maya each pay her ₪200 at the same moment.

    A barrier after "read what she's owed" makes both calls pass that check IF the code
    reads before locking. With lock-then-read, the second waits on her lock, the barrier
    times out, and it then sees only ₪100 owed and is refused.
    """
    # Arrange - Dana paid ₪400 for 4 people (owed ₪300), then was removed
    engine = race_engine  # a SQLite file, and Postgres too in CI (conftest)
    with session_scope(engine) as s:
        george, dana, alex, maya = (
            create_user(s, n).user.id for n in ("George", "Dana", "Alex", "Maya")
        )
        event_id = create_event(s, george, title="Party", event_date="2026-12-31").id
        for guest in (dana, alex, maya):
            s.add(Membership(event_id=event_id, user_id=guest, role=Role.GUEST))
        s.flush()
        expenses.add_expense(s, dana, event_id, amount="400", description="Dinner")
        remove_guest(s, george, event_id, dana)

    barrier = threading.Barrier(2, timeout=1)
    real_net_of = expenses.net_of

    def read_then_wait(session: Session, event: str, user: str) -> int:
        owed = real_net_of(session, event, user)
        with contextlib.suppress(threading.BrokenBarrierError):
            barrier.wait()  # both meet here only if neither is blocked by the lock
        return owed

    monkeypatch.setattr(expenses, "net_of", read_then_wait)
    results: list[str] = []

    def pay(user: str) -> None:
        try:
            with session_scope(engine) as s:
                expenses.record_payment(s, user, event_id, to_user=dana, amount="200")
            results.append("ok")
        except InvalidInput:
            results.append("refused")
        except Exception as error:  # noqa: BLE001 - anything else is the bug we look for
            results.append(type(error).__name__)

    threads = [threading.Thread(target=pay, args=(u,)) for u in (alex, maya)]

    # Act
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    # Assert - one repayment went through, the other was refused; Dana isn't overpaid
    with session_scope(engine) as s:
        dana_net = balances.net_of(s, event_id, dana)
    assert (sorted(results), dana_net) == (["ok", "refused"], 10000)


def test_two_edits_of_one_expense_at_once_keep_its_shares_adding_up(
    race_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PLAN 6.1/6.3: Alex (who paid) fixes ₪100 to ₪300 while George (host) changes who
    shares it - at the same moment. Both loaded the ₪100 version.

    A barrier after loading makes both edits start from that copy. With the row lock
    (expenses._lock: lock, THEN reload), the second waits for the first and works on
    fresh rows. Without it, the share edit splits the OLD ₪100 while the expense now says
    ₪300 - shares that don't add up. Only Postgres runs the two truly in parallel.
    """
    # Arrange - Alex paid ₪100 for George, Dana and himself
    engine = race_engine
    with session_scope(engine) as s:
        george, dana, alex = (create_user(s, n).user.id for n in ("George", "Dana", "Alex"))
        event_id = create_event(s, george, title="Party", event_date="2026-12-31").id
        for guest in (dana, alex):
            s.add(Membership(event_id=event_id, user_id=guest, role=Role.GUEST))
        s.flush()
        expense_id = expenses.add_expense(
            s, alex, event_id, amount="100", description="Ice"
        ).expense.id

    barrier = threading.Barrier(2, timeout=1)
    real_get = expenses._get_expense  # pyright: ignore[reportPrivateUsage]

    def load_then_wait(session: Session, actor_id: str, expense: str) -> tuple[Expense, Membership]:
        loaded = real_get(session, actor_id, expense)
        with contextlib.suppress(threading.BrokenBarrierError):
            barrier.wait()  # both edits hold the ₪100 copy here
        return loaded

    monkeypatch.setattr(expenses, "_get_expense", load_then_wait)
    errors: list[str] = []

    def edit(actor: str, change: dict[str, object]) -> None:
        try:
            with session_scope(engine) as s:
                expenses.update_expense(s, actor, expense_id, **change)  # type: ignore[arg-type]
        except Exception as error:  # noqa: BLE001 - collected, checked below
            errors.append(type(error).__name__)

    threads = [
        threading.Thread(target=edit, args=(alex, {"amount": "300"})),
        threading.Thread(target=edit, args=(george, {"split_among": [george, alex]})),
    ]

    # Act
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    # Assert - both edits landed, and the shares add up to the final amount
    with session_scope(engine) as s:
        view = expenses.list_expenses(s, george, event_id).expenses[0]
        total = sum(share.amount_minor for share in view.shares)
    assert (errors, view.expense.amount_minor, total) == ([], 30000, 30000)

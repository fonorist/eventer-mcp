"""Expenses and payments (M4 task 4.2): who pays, who shares, fixing mistakes."""

import pytest
from sqlmodel import Session

from eventer_mcp.errors import Conflict, Forbidden, InvalidInput, NotFound
from eventer_mcp.models import Expense
from eventer_mcp.services import events, expenses, invites, items, shopping
from eventer_mcp.services.guests import remove_guest, update_my_membership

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


# --- shares follow the CURRENT members (decided 2026-12-01) ------------------------------


def test_someone_joining_later_shares_everyone_expenses(
    session: Session, party: Party, new_user: NewUser
) -> None:
    # Arrange - ₪300 for 3 people, then Eli joins
    expense_id = expenses.add_expense(
        session, party["george"], party["event"], amount="300", description="Meat"
    ).expense.id
    code = invites.create_invite(session, party["george"], party["event"]).invite.code
    invites.join_event(session, new_user("Eli"), code)

    # Act
    view = next(
        e
        for e in expenses.list_expenses(session, party["dana"], party["event"]).expenses
        if e.expense.id == expense_id
    )

    # Assert - now 4 ways
    assert shares(view) == {"Alex": 7500, "Dana": 7500, "Eli": 7500, "George": 7500}


def test_changing_what_you_consume_changes_your_shares(session: Session, party: Party) -> None:
    # Arrange
    expenses.add_expense(
        session,
        party["george"],
        party["event"],
        amount="120",
        description="Wine",
        contains=["alcohol"],
    )

    # Act - Dana stops drinking after the wine was bought
    doesnt_drink(session, party, "dana")

    # Assert
    view = expenses.list_expenses(session, party["dana"], party["event"]).expenses[0]
    assert shares(view) == {"Alex": 6000, "George": 6000}


def test_when_nobody_is_left_the_payer_carries_it(session: Session, party: Party) -> None:
    # Arrange - wine for everyone who drinks; later nobody does
    expenses.add_expense(
        session,
        party["george"],
        party["event"],
        amount="120",
        description="Wine",
        contains=["alcohol"],
    )
    for who in ("george", "dana", "alex"):
        doesnt_drink(session, party, who)

    # Act
    view = expenses.list_expenses(session, party["george"], party["event"]).expenses[0]

    # Assert
    assert shares(view) == {"George": 12000}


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


@pytest.mark.parametrize(("who", "allowed"), [("dana", True), ("george", True), ("alex", False)])
def test_sender_or_host_deletes_a_payment(
    session: Session, party: Party, who: str, allowed: bool
) -> None:
    # Arrange
    payment_id = expenses.record_payment(
        session, party["dana"], party["event"], to_user=party["alex"], amount="5"
    ).payment.id

    # Act + Assert
    if allowed:
        expenses.delete_payment(session, party[who], payment_id)
        assert expenses.list_expenses(session, party["dana"], party["event"]).payments == []
    else:
        with pytest.raises(Forbidden):
            expenses.delete_payment(session, party[who], payment_id)


# --- removing a guest (decided 2026-12-01) -----------------------------------------------------


def test_removed_guests_money_goes_and_their_shares_move(
    session: Session, party: Party, add_guest: AddGuest, new_user: NewUser
) -> None:
    # Arrange - Alex paid for meat, sent Dana money; George's dinner is split 3 ways;
    # Dana's taxi names Alex explicitly
    expenses.add_expense(session, party["alex"], party["event"], amount="150", description="Meat")
    expenses.record_payment(
        session, party["alex"], party["event"], to_user=party["dana"], amount="80"
    )
    expenses.add_expense(
        session, party["george"], party["event"], amount="300", description="Dinner"
    )
    expenses.add_expense(
        session,
        party["dana"],
        party["event"],
        amount="60",
        description="Taxi",
        split_among=[party["dana"], party["alex"]],
    )

    # Act
    removal = remove_guest(session, party["george"], party["event"], party["alex"])

    # Assert
    listed = expenses.list_expenses(session, party["george"], party["event"])
    assert (removal.expenses_deleted, removal.payments_deleted, listed.payments) == (1, 1, [])
    assert {e.expense.description: shares(e) for e in listed.expenses} == {
        "Dinner": {"Dana": 15000, "George": 15000},
        "Taxi": {"Dana": 6000},
    }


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

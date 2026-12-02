"""Expense tools as Claude calls them - scenario 5 from the brief."""

import pytest

from .harness import Harness, assert_tool_error

pytestmark = pytest.mark.anyio


async def _party(app: Harness) -> str:
    """George hosts; Dana (vegetarian, doesn't drink) and Alex join. Returns the event id."""
    for name in ("George", "Dana", "Alex"):
        app.add_user(name)
    event = await app.ok("create_event", "George", title="New Year party", date="2026-12-31")
    event_id: str = event["event"]["id"]
    invite = await app.ok("create_invite", "George", event_id=event_id)
    await app.ok("join_event", "Dana", invite_code=invite["code"], excludes=["meat", "alcohol"])
    await app.ok("join_event", "Alex", invite_code=invite["code"])
    return event_id


async def test_scenario_5_meat_except_dana_then_who_owes_whom(app: Harness) -> None:
    """Scenario 5: "I paid ₪340 for meat, split between everyone except Dana."
    -> "Who owes whom? Minimum transfers." """
    # Arrange
    event_id = await _party(app)
    meat = await app.ok(
        "add_expense",
        "George",
        event_id=event_id,
        amount="340",
        description="Meat",
        exclude=[app.ids["Dana"]],
    )

    # Act
    plan = await app.ok("settle_up", "Dana", event_id=event_id)

    # Assert
    assert (
        meat["summary"]
        == "Recorded: George paid ₪340.00 for Meat, shared by Alex ₪170.00, George ₪170.00."
    )
    assert plan["summary"] == "To settle up: Alex pays George ₪170.00."
    assert {b["name"]: b["net"] for b in plan["balances"]} == {
        "Alex": "-₪170.00",
        "Dana": "₪0.00",
        "George": "₪170.00",
    }


async def test_labels_keep_dana_out_of_meat_and_wine(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)

    # Act - no exclude needed: Dana doesn't consume meat or alcohol
    added = await app.ok(
        "add_expense",
        "Alex",
        event_id=event_id,
        amount="90",
        description="Wine",
        contains=["alcohol"],
    )

    # Assert
    assert sorted(s["name"] for s in added["expense"]["shares"]) == ["Alex", "George"]


async def test_paying_back_settles_it(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)
    await app.ok("add_expense", "George", event_id=event_id, amount="300", description="Dinner")

    # Act - Dana and Alex each send George ₪100
    for name in ("Dana", "Alex"):
        await app.ok(
            "record_payment", name, event_id=event_id, to_user=app.ids["George"], amount="100"
        )
    plan = await app.ok("settle_up", "George", event_id=event_id)

    # Assert
    assert (plan["summary"], plan["transfers"]) == ("Everyone is even - nothing to settle.", [])


async def test_fixing_a_wrong_amount_and_permissions(app: Harness) -> None:
    # Arrange - Dana typed ₪3400 instead of ₪340
    event_id = await _party(app)
    added = await app.ok(
        "add_expense", "Dana", event_id=event_id, amount="3400", description="Cake"
    )
    expense_id = added["expense"]["id"]

    # Act
    by_alex = await app.call("update_expense", "Alex", expense_id=expense_id, amount="1")
    fixed = await app.ok("update_expense", "Dana", expense_id=expense_id, amount="340")

    # Assert
    assert_tool_error(by_alex, "whoever paid it or the host")
    assert fixed["expense"]["amount"] == "₪340.00"


async def test_delete_expense_and_payment(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)
    added = await app.ok("add_expense", "Dana", event_id=event_id, amount="20", description="Ice")
    paid = await app.ok(
        "record_payment", "Alex", event_id=event_id, to_user=app.ids["Dana"], amount="5"
    )

    # Act
    gone_expense = await app.ok("delete_expense", "George", expense_id=added["expense"]["id"])
    gone_payment = await app.ok("delete_payment", "Alex", payment_id=paid["payment"]["id"])
    listed = await app.ok("list_expenses", "Dana", event_id=event_id)

    # Assert
    assert gone_expense["summary"] == "Deleted the expense 'Ice' (₪20.00)."
    assert gone_payment["summary"] == "Deleted: Alex paid Dana ₪5.00."
    assert (listed["summary"], listed["expenses"], listed["payments"]) == (
        "No expenses yet.",
        [],
        [],
    )


async def test_item_expense_shows_on_the_shopping_list(app: Harness) -> None:
    # Arrange - Alex brings the wine and paid ₪95 for it
    event_id = await _party(app)
    item = await app.ok(
        "add_item",
        "George",
        event_id=event_id,
        name="Wine",
        quantity=2,
        est_cost="80",
        contains=["alcohol"],
    )
    item_id = item["item"]["id"]
    await app.ok("claim_item", "Alex", item_id=item_id)
    await app.ok("add_expense", "Alex", event_id=event_id, amount="95", item_id=item_id)

    # Act
    listed = await app.ok("shopping_list", "George", event_id=event_id)

    # Assert
    line = listed["groups"][0]["lines"][0]
    assert (line["est_cost"], line["paid"]) == ("₪80.00", "₪95.00")


async def test_removing_a_guest_says_what_they_still_owe(app: Harness) -> None:
    # Arrange - George paid ₪300 for all 3
    event_id = await _party(app)
    await app.ok("add_expense", "George", event_id=event_id, amount="300", description="Dinner")

    # Act
    removed = await app.ok("remove_guest", "George", event_id=event_id, user_id=app.ids["Alex"])
    plan = await app.ok("settle_up", "George", event_id=event_id)

    # Assert - Alex's ₪100 doesn't vanish
    assert "Alex still owes ₪100.00; it stays in settle_up." in removed["summary"]
    assert ("Alex", False) in [(b["name"], b["in_event"]) for b in plan["balances"]]


async def test_list_summary(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)
    await app.ok("add_expense", "George", event_id=event_id, amount="100", description="A")
    await app.ok("add_expense", "Alex", event_id=event_id, amount="50", description="B")

    # Act
    listed = await app.ok("list_expenses", "Dana", event_id=event_id)

    # Assert
    assert listed["summary"].startswith("2 expense(s), ₪150.00 in total; 0 payment(s).")


async def test_removed_guest_who_paid_is_still_owed(app: Harness) -> None:
    # Arrange - Alex paid ₪300 for all 3
    event_id = await _party(app)
    await app.ok("add_expense", "Alex", event_id=event_id, amount="300", description="Dinner")

    # Act
    removed = await app.ok("remove_guest", "George", event_id=event_id, user_id=app.ids["Alex"])

    # Assert
    assert "Alex is still owed ₪200.00; it stays in settle_up." in removed["summary"]


async def test_receiver_records_a_payment(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)
    await app.ok("add_expense", "George", event_id=event_id, amount="300", description="Dinner")

    # Act - George got ₪100 from Dana in cash
    got = await app.ok(
        "record_payment", "George", event_id=event_id, from_user=app.ids["Dana"], amount="100"
    )

    # Assert
    assert got["summary"] == "Recorded: Dana paid George ₪100.00."
